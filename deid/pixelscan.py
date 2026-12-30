"""Burned-in PHI pixel scan: a study-level QA + correction pass.

OCRs each file's pixels and classifies the text against the file's own metadata
(see engine/phimatch.py), then rolls the findings up into a study → series →
instance report with a status per level:

* **pass**         - no PHI and no suspects.
* **corrected**    - metadata-matched PHI was found and redacted (needs the scan
  run with correction on); nothing left to review.
* **needs review** - pattern-based "suspects" (date-like / long-number / name-
  like text not matchable to this file's metadata) a human must check.

A study's status is the worst of its series; a series' is the worst of its
instances (review > corrected > pass).

With correction on, the metadata-matched boxes are blacked out and a corrected
copy of each changed file is written to the chosen output folder. This fixes
PIXELS only - run the metadata de-identification (De-ID a Copy) as well.

Findings and reports contain the burned-in text, i.e. PHI: reports are written
to the local, git-ignored pixelscan folder, shown in the UI but never logged.
"""

from __future__ import annotations

import csv
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

from pydicom import dcmread

from . import paths, imagefile
from .engine import fileops, machine, ocr, phimatch, pixelregions
from .engine.csvtext import excel_row
from .engine.processing import neutralize_preamble
from .logging_setup import get_logger

log = get_logger("pixelscan")

PHI_CATEGORIES = ("name", "id", "date")

STATUS_PASS = "pass"
STATUS_CORRECTED = "corrected"
STATUS_REVIEW = "needs review"
_RANK = {STATUS_PASS: 0, STATUS_CORRECTED: 1, STATUS_REVIEW: 2}


def worst(statuses) -> str:
    return max(statuses, key=lambda s: _RANK.get(s, 0), default=STATUS_PASS)


def instance_status(n_phi: int, n_suspects: int, redacted: int) -> str:
    """Status for one instance from its finding counts + whether PHI was fixed."""
    if n_suspects:
        return STATUS_REVIEW
    if n_phi:
        return STATUS_CORRECTED if redacted else STATUS_REVIEW
    return STATUS_PASS


def _s(ds, kw: str) -> str:
    return str(getattr(ds, kw, "") or "").strip()


@dataclass
class InstanceReport:
    path: str
    sop: str
    study_uid: str
    series_uid: str
    series_number: str
    series_desc: str
    modality: str
    accession: str = ""
    patient_id: str = ""
    instance_number: str = ""
    findings: list = field(default_factory=list)
    redacted: int = 0                 # regions blanked by OCR / metadata match
    region_redacted: int = 0          # rectangles blanked by a known-region rule
    out_path: str = ""
    dropped: bool = False

    @property
    def n_phi(self) -> int:
        return sum(1 for f in self.findings if f["category"] in PHI_CATEGORIES)

    @property
    def n_suspects(self) -> int:
        return sum(1 for f in self.findings if f["category"] == "suspect")

    @property
    def status(self) -> str:
        base = instance_status(self.n_phi, self.n_suspects, self.redacted)
        # A rule-blanked image with no OCR findings still produced a corrected
        # copy, so it is "corrected", not "pass".
        if base == STATUS_PASS and self.region_redacted:
            return STATUS_CORRECTED
        return base


@dataclass
class SeriesReport:
    series_uid: str
    series_number: str
    series_desc: str
    modality: str
    instances: list = field(default_factory=list)

    @property
    def n_phi(self) -> int:
        return sum(i.n_phi for i in self.instances)

    @property
    def n_suspects(self) -> int:
        return sum(i.n_suspects for i in self.instances)

    @property
    def n_redacted(self) -> int:
        return sum(i.redacted for i in self.instances)

    @property
    def n_region_redacted(self) -> int:
        return sum(i.region_redacted for i in self.instances)

    @property
    def status(self) -> str:
        return worst([i.status for i in self.instances])


@dataclass
class StudyReport:
    study_uid: str
    accession: str
    patient_id: str
    series: list = field(default_factory=list)

    @property
    def modalities(self) -> str:
        return ", ".join(sorted({s.modality for s in self.series if s.modality}))

    @property
    def n_series(self) -> int:
        return len(self.series)

    @property
    def n_instances(self) -> int:
        return sum(len(s.instances) for s in self.series)

    @property
    def n_phi(self) -> int:
        return sum(s.n_phi for s in self.series)

    @property
    def n_suspects(self) -> int:
        return sum(s.n_suspects for s in self.series)

    @property
    def n_redacted(self) -> int:
        return sum(s.n_redacted for s in self.series)

    @property
    def n_region_redacted(self) -> int:
        return sum(s.n_region_redacted for s in self.series)

    @property
    def status(self) -> str:
        return worst([s.status for s in self.series])


def build_studies(instances: list[InstanceReport]) -> list[StudyReport]:
    """Group instance reports into study → series, preserving first-seen order;
    each series' images are put in Instance Number order (then path), so the
    redaction editor's "image 5" is the series' fifth image."""
    studies: dict[str, StudyReport] = {}
    series_idx: dict[tuple, SeriesReport] = {}
    for inst in instances:
        st = studies.get(inst.study_uid)
        if st is None:
            st = StudyReport(inst.study_uid, inst.accession, inst.patient_id)
            studies[inst.study_uid] = st
        skey = (inst.study_uid, inst.series_uid)
        se = series_idx.get(skey)
        if se is None:
            se = SeriesReport(inst.series_uid, inst.series_number,
                              inst.series_desc, inst.modality)
            series_idx[skey] = se
            st.series.append(se)
        se.instances.append(inst)
    for se in series_idx.values():
        se.instances.sort(key=_instance_order)
    return list(studies.values())


def _instance_order(inst: InstanceReport) -> tuple:
    try:
        return (0, float(inst.instance_number), inst.path)
    except (TypeError, ValueError):
        return (1, 0.0, inst.path)


def mirror_base(files) -> Path | None:
    """The common parent directory of ``files``, used to mirror their layout
    under the output folder. ``None`` when they share no base (e.g. different
    drives) or the list is empty, in which case output falls back to flat names.
    """
    parents = []
    for f in files:
        try:
            parents.append(str(Path(f).resolve().parent))
        except OSError:
            continue
    if not parents:
        return None
    try:
        return Path(os.path.commonpath(parents))
    except ValueError:            # paths on different drives / mixed roots
        return None


def _corrected_dest(src: Path, out: Path, base: Path | None) -> Path:
    """Where a corrected copy of ``src`` goes under ``out``: its path relative to
    ``base`` (preserving the original folder structure and filename), or just the
    filename when it is not under ``base``.
    """
    rel = Path(src.name)
    if base is not None:
        try:
            rel = src.resolve().relative_to(base)
        except (ValueError, OSError):
            rel = Path(src.name)
    return out / rel


def _scan_image(f: Path, min_confidence: float, on_item, i: int,
                total: int) -> "InstanceReport | None":
    """OCR a plain image file. All detected text is a suspect (no metadata to
    match), grouped as a synthetic study/series keyed by its folder."""
    try:
        gray = imagefile.load_gray(f)
    except Exception as exc:  # noqa: BLE001
        log.warning("Pixel scan: cannot read image %s: %s", f.name, exc)
        if on_item:
            on_item(i, total, f, -1)
        return None
    findings = ocr.classify_words(ocr._ocr_words(gray, min_confidence),
                                  phimatch.PhiSet())
    inst = InstanceReport(
        path=str(f), sop=f.name, study_uid=f"image:{f.parent}",
        series_uid=f"image:{f.parent}", series_number="",
        series_desc=f"(image) {f.parent.name}", modality="IMG",
        accession="", patient_id="", findings=findings, redacted=0, out_path="")
    if on_item:
        on_item(i, total, f, len(findings))
    return inst


def _scan_workers(files) -> int:
    """Files to search at once. Each takes a Tesseract process and its decoded
    image, which for a big (compressed) cine is several times the file."""
    largest = 0
    for f in files:
        try:
            largest = max(largest, os.path.getsize(f))
        except OSError:
            continue
    return machine.workers(max(200 * machine.MB, 3 * largest), 12, usual=4)


def scan_studies(files, *, redact: bool = False, out_dir=None,
                 min_confidence: float = 0.4, modalities=None,
                 pixel_regions: bool = False, pixel_regions_script: str = "",
                 should_cancel: Callable[[], bool] | None = None,
                 on_item: Callable[[int, int, Path, int], None] | None = None
                 ) -> list[StudyReport]:
    """Scan ``files`` for burned-in PHI; optionally redact matches to copies.

    When ``redact`` and ``out_dir`` are set, metadata-matched boxes are blacked
    out and a corrected copy of each changed file is written under ``out_dir``,
    mirroring the input folder structure (relative to the files' common base).

    When ``pixel_regions`` is set, a fast known-region (CTP DicomPixelAnonymizer)
    pass blanks fixed rectangles for known devices BEFORE OCR, using
    ``pixel_regions_script`` (a CTP pixel script path) or the bundled MIRC CTP
    library when empty. Rule-blanked rectangles are counted separately from OCR.
    """
    files = [Path(f) for f in files]
    out = Path(out_dir) if out_dir else None
    if out:
        out.mkdir(parents=True, exist_ok=True)
    base = mirror_base(files) if out else None
    do_redact = bool(redact and out)
    # The known-region pass writes corrected copies, so it needs an output folder
    # but NOT the OCR-redact toggle (it is deterministic, no OCR).
    region_rules = None
    if pixel_regions and out is not None:
        try:
            region_rules = (pixelregions.load_region_script(pixel_regions_script)
                            if pixel_regions_script
                            else pixelregions.default_rules())
        except OSError as exc:
            log.warning("Pixel-region script %r unreadable (%s); using the "
                        "bundled library.", pixel_regions_script, exc)
            region_rules = pixelregions.default_rules()
    # Redaction is strictly per instance: a box is blanked only where it was
    # actually detected on that image. Boxes are NOT propagated across instances
    # of a series - a series can mix different images (e.g. a form among still
    # frames), and propagating one image's text positions onto another would
    # black out anatomy / scan text. Within a single multi-frame object the
    # overlay is static, so ocr blanks the matched boxes on every frame of it.
    total = len(files)
    done = 0
    lock = threading.Lock()

    def report(_i, tot, f, n):        # progress counts completed files
        nonlocal done
        with lock:
            done += 1
            on_item(done, tot, f, n)

    progress = report if on_item else None

    def scan_one(i: int, f: Path):
        if should_cancel and should_cancel():
            return None
        f = Path(f)
        # Plain image files (JPEG/PNG) have no metadata to match: OCR them and
        # flag everything as a suspect for the user to adjudicate + Clean.
        if imagefile.is_image(f) and not fileops.looks_like_dicom(f):
            return _scan_image(f, min_confidence, progress, i, total)
        try:
            ds = dcmread(str(f), force=True)
        except Exception as exc:  # noqa: BLE001
            log.warning("Pixel scan: cannot read %s: %s", f.name, exc)
            if progress:
                progress(i, total, f, -1)
            return None
        # Known-region pass runs first (deterministic, no OCR), so OCR then sees
        # the already-blanked image and the corrected copy carries both.
        region_redacted = 0
        if region_rules is not None:
            try:
                region_redacted = pixelregions.redact_known_regions(
                    ds, region_rules)
            except Exception as exc:  # noqa: BLE001
                log.warning("Known-region pass skipped for %s: %s", f.name, exc)
        phi = phimatch.build_phi(ds)
        findings, redacted = ocr.scan_and_redact(
            ds, phi, min_confidence=min_confidence, modalities=modalities,
            redact=do_redact)
        out_path = ""
        if (redacted or region_redacted) and out:
            dest = _corrected_dest(f, out, base)
            try:
                dest.parent.mkdir(parents=True, exist_ok=True)
                neutralize_preamble(ds)
                ds.save_as(str(dest), enforce_file_format=True)
                out_path = str(dest)
            except Exception as exc:  # noqa: BLE001
                log.warning("Pixel scan: cannot write corrected %s: %s",
                            f.name, exc)
        inst = InstanceReport(
            path=str(f), sop=_s(ds, "SOPInstanceUID"),
            study_uid=_s(ds, "StudyInstanceUID"),
            series_uid=_s(ds, "SeriesInstanceUID"),
            series_number=_s(ds, "SeriesNumber"),
            series_desc=_s(ds, "SeriesDescription"),
            modality=_s(ds, "Modality"),
            accession=_s(ds, "AccessionNumber"),
            patient_id=_s(ds, "PatientID"),
            instance_number=_s(ds, "InstanceNumber"), findings=findings,
            redacted=redacted, region_redacted=region_redacted,
            out_path=out_path)
        if progress:
            progress(i, total, f, len(findings))
        return inst

    # Tesseract runs as a subprocess, so threads scan files truly in parallel
    # (each process is single-threaded; see ocr._run_tsv). Results keep the
    # input order.
    with ThreadPoolExecutor(max_workers=_scan_workers(files)) as pool:
        found = list(pool.map(scan_one, range(1, total + 1), files))
    instances = [inst for inst in found if inst is not None]
    return build_studies(instances)


def _apply_drop(inst: InstanceReport, out: Path, base) -> None:
    """Exclude an instance from the output: remove any corrected copy we wrote
    for it (never the source) and mark it dropped in the report model."""
    dest = _corrected_dest(Path(inst.path), out, base)
    try:
        if (dest.exists() and out.resolve() in dest.resolve().parents
                and dest.resolve() != Path(inst.path).resolve()):
            dest.unlink()
    except OSError as exc:
        log.warning("Drop: could not remove corrected copy %s: %s", dest, exc)
    inst.dropped = True
    inst.out_path = ""
    inst.redacted = 0


def _pending_match(f: dict) -> bool:
    """PHI found but not yet blanked - unless the user chose to ignore it."""
    return (f["category"] in PHI_CATEGORIES and not f.get("cleaned")
            and not f.get("ignored"))


def pending_matched(studies: list) -> int:
    """Header-matched PHI findings found but not yet redacted."""
    return sum(1 for st in studies for se in st.series for inst in se.instances
               if not inst.dropped for f in inst.findings if _pending_match(f))


def redact_adjudicated(studies: list[StudyReport], adjudications: dict,
                       out_dir, base=None, *, manual: dict | None = None,
                       dropped: set | None = None) -> dict:
    """Black out confirmed-PHI regions and write corrected copies into
    ``out_dir`` (mirroring the input layout like the scan).

    Three sources are applied per instance:
    * ``adjudications`` - suspect findings a human marked ``"phi"`` (only boxes
      actually detected on THAT image are blanked, never positions carried from
      other instances, which could land on anatomy in a mixed series);
    * ``manual`` - ``{instance_path: [(y0,y1,x0,x1), ...]}`` boxes the user drew
      over PHI that OCR missed (incl. a whole-image box);
    * ``dropped`` - a set of instance paths to exclude from the output entirely.

    Each affected instance is read from its existing corrected copy if it has
    one (so regions stack on the metadata-matched redaction) else from the
    original. The report model is updated in place (``out_path`` / ``redacted`` /
    ``dropped``, cleaned suspect findings tagged ``cleaned``). Returns a summary.
    """
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    manual = manual or {}
    dropped = set(dropped or ())
    phi_texts: dict[tuple, set] = {}
    for key, decision in adjudications.items():
        if decision != "phi":
            continue
        study_uid, series_uid, category, text = key
        if category == "suspect":
            phi_texts.setdefault((study_uid, series_uid), set()).add(text)

    summary = {"instances": 0, "boxes": 0, "failed": 0, "failures": [],
               "dropped": 0}
    for st in studies:
        for se in st.series:
            texts = phi_texts.get((st.study_uid, se.series_uid), set())
            for inst in se.instances:
                if inst.path in dropped:
                    _apply_drop(inst, out, base)
                    summary["dropped"] += 1
                    continue
                # Strictly per instance: suspect boxes detected on THIS image
                # plus any boxes the user drew on it.
                # ...plus header-matched PHI not yet blanked (the scan only
                # redacts it when "Redact matched PHI" was on).
                boxes = [f["box"] for f in inst.findings
                         if _pending_match(f)
                         or (f["category"] == "suspect" and f["text"] in texts)]
                boxes += list(manual.get(inst.path, ()))
                if not boxes:
                    continue
                src = Path(inst.out_path or inst.path)
                dest = _corrected_dest(Path(inst.path), out, base)
                try:
                    if imagefile.is_image(inst.path):
                        n = imagefile.redact(src, boxes, dest)   # reads + writes
                    else:
                        ds = dcmread(str(src), force=True)
                        n = ocr.redact_boxes(ds, boxes)
                        if n:
                            dest.parent.mkdir(parents=True, exist_ok=True)
                            neutralize_preamble(ds)
                            ds.save_as(str(dest), enforce_file_format=True)
                    if not n:
                        summary["failed"] += 1
                        summary["failures"].append(
                            f"{src.name}: pixels could not be read/decoded")
                        log.warning("Clean: pixels not decodable for %s",
                                    src.name)
                        continue
                    inst.out_path = str(dest)
                    inst.redacted += n
                    for f in inst.findings:
                        if _pending_match(f) or (f["category"] == "suspect"
                                                 and f["text"] in texts):
                            f["cleaned"] = True
                    summary["instances"] += 1
                    summary["boxes"] += n
                except Exception as exc:  # noqa: BLE001
                    log.warning("Clean confirmed PHI failed for %s: %s",
                                src.name, exc)
                    summary["failed"] += 1
                    summary["failures"].append(f"{src.name}: {exc}")
    return summary


# -- adjudication --------------------------------------------------------
def adjudication_key(study_uid: str, series_uid: str, category: str,
                     text: str) -> tuple:
    """Stable key for one reviewable finding, shared by the review UI and the
    findings CSV so a human's decision on a de-duplicated review row maps to all
    the instances that share that (study, series, category, text)."""
    return (study_uid, series_uid, category, text)


# -- report writers ------------------------------------------------------
_OVERVIEW_COLS = ["study_uid", "accession", "patient_id", "modalities",
                  "series", "instances", "phi_hits", "suspects",
                  "ocr_redacted", "region_redacted", "status"]
_DETAIL_COLS = ["study_uid", "accession", "series_number", "series_desc",
                "sop_instance", "modality", "category", "text", "confidence",
                "box", "redacted", "corrected_file", "adjudicated"]


def write_overview_csv(studies: list[StudyReport], path) -> int:
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(_OVERVIEW_COLS)
        for st in studies:
            w.writerow(excel_row([
                st.study_uid, st.accession, st.patient_id, st.modalities,
                st.n_series, st.n_instances, st.n_phi, st.n_suspects,
                st.n_redacted, st.n_region_redacted, st.status]))
    return len(studies)


def write_findings_csv(studies: list[StudyReport], path,
                       adjudications: dict | None = None) -> int:
    """Write the per-finding detail CSV. ``adjudications`` maps an
    :func:`adjudication_key` to a human decision (e.g. ``"ok"`` / ``"phi"``),
    recorded in the ``adjudicated`` column."""
    adj = adjudications or {}
    n = 0
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(_DETAIL_COLS)
        for st in studies:
            for se in st.series:
                for inst in se.instances:
                    for f in inst.findings:
                        y0, y1, x0, x1 = f["box"]
                        is_phi = f["category"] in PHI_CATEGORIES
                        # "blanked" is set by Pixel De-ID, "cleaned" by the scan.
                        done = (f["blanked"] if "blanked" in f else
                                f.get("cleaned") or (is_phi and inst.redacted
                                                     and not f.get("ignored")))
                        key = adjudication_key(st.study_uid, se.series_uid,
                                               f["category"], f["text"])
                        w.writerow(excel_row([
                            st.study_uid, st.accession, se.series_number,
                            se.series_desc, inst.sop, inst.modality,
                            f["category"], f["text"], f"{f['conf']:.0f}",
                            f"{x0},{y0},{x1},{y1}",
                            "yes" if done else "",
                            inst.out_path, adj.get(key, "")]))
                        n += 1
    return n


def default_report_paths(when: datetime | None = None):
    """(overview_path, findings_path) in the local pixelscan folder, named
    after the tool (not the active profile, which a scan does not use)."""
    ts = (when or datetime.now()).strftime("%Y%m%d-%H%M%S")
    base = paths.pixelscan_dir()
    stem = "PixelPHIScan"
    return (base / f"{stem}_{ts}_overview.csv",
            base / f"{stem}_{ts}_findings.csv")
