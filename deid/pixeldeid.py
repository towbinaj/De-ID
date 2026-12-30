"""Pixel De-ID: remove burned-in text from a set of images, and nothing else.

The standalone counterpart of the pixel steps in a profile, in two steps so the
user sees what will be blacked out before anything is written:

* :func:`find` looks at every file (OCR, optional known-region rules) and
  returns what it would black out. Nothing is written.
* :func:`write` writes the output: a redacted copy of each file with something
  to black out and, optionally, a byte-for-byte copy of the rest, so the output
  folder is the complete set. Every copy is made from the ORIGINAL file, so
  writing again after more edits gives exactly what is on screen.

A file whose pixels could not be checked is never passed off as clean: it is
listed in ``Found.problems`` and left out of the output. DICOM headers are not
de-identified here (De-ID a Copy does that). The study → series → image model
is the Pixel PHI Scan's (:mod:`deid.pixelscan`). Findings and paths can be PHI:
only counts are logged.
"""

from __future__ import annotations

import os
import shutil
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock
from typing import Callable

from pydicom import dcmread

from . import imagefile, pixelscan
from .engine import fileops, ocr, phimatch, pixelregions
from .engine.processing import neutralize_preamble
from .logging_setup import get_logger

log = get_logger("pixeldeid")

MODE_PHI = "phi"          # PHI found by OCR; name-like text goes to review
MODE_ALL = "all"          # every piece of text OCR reads
MODE_MANUAL = "manual"    # no OCR: only boxes the user draws (+ known regions)

CAT_REGION, CAT_TEXT = "region", "text"

_PIXEL_KEYWORDS = ("PixelData", "FloatPixelData", "DoubleFloatPixelData")
_HEADER_TAGS = ["SOPInstanceUID", "StudyInstanceUID", "SeriesInstanceUID",
                "SeriesNumber", "SeriesDescription", "Modality",
                "AccessionNumber", "PatientID", "InstanceNumber"]


@dataclass
class Found:
    studies: list = field(default_factory=list)
    problems: list = field(default_factory=list)     # [(path, reason)]
    not_reached: int = 0                             # stopped before these


def discover(paths, on_progress=None) -> tuple[list[Path], int]:
    """``(files, others)``: the DICOM and plain-image files among ``paths``
    (files, or folders searched recursively), and how many other files the
    folders hold (which will not be in the output)."""
    files: list[Path] = []
    others = 0
    for p in map(Path, paths):
        if not p.is_dir():
            files.append(p)
            continue
        dicom = fileops.find_dicom_files(p, on_progress=on_progress)
        known = set(dicom)
        files += dicom
        for _folder, listed in fileops.iter_files(p):
            for f in listed:
                if f in known:
                    continue
                if imagefile.is_image(f):
                    files.append(f)
                else:
                    others += 1
    return files, others


def _instance(f: Path, ds, findings: list) -> pixelscan.InstanceReport:
    s = pixelscan._s
    return pixelscan.InstanceReport(
        path=str(f), sop=s(ds, "SOPInstanceUID"),
        study_uid=s(ds, "StudyInstanceUID"),
        series_uid=s(ds, "SeriesInstanceUID"),
        series_number=s(ds, "SeriesNumber"),
        series_desc=s(ds, "SeriesDescription"), modality=s(ds, "Modality"),
        accession=s(ds, "AccessionNumber"), patient_id=s(ds, "PatientID"),
        instance_number=s(ds, "InstanceNumber"), findings=findings)


def _find_dicom(f: Path, mode: str, conf: float, rules):
    """``(InstanceReport | None, problem)`` for one DICOM file."""
    if mode == MODE_MANUAL and rules is None:
        # Only the tree is needed; the editor reads the pixels it shows.
        ds = dcmread(str(f), force=True, stop_before_pixels=True,
                     specific_tags=_HEADER_TAGS + ["Rows",
                                                   "EncapsulatedDocument"])
        has_pixels = "Rows" in ds
    else:
        ds = dcmread(str(f), force=True)
        has_pixels = any(k in ds for k in _PIXEL_KEYWORDS)
    if "EncapsulatedDocument" in ds:
        return None, "holds a document (e.g. a PDF), which is not checked"
    if "SOPInstanceUID" not in ds:
        return None, "is not a readable DICOM file"
    if not has_pixels:
        if "Rows" in ds:
            return None, "is an image with its pixels missing"
        return _instance(f, ds, []), ""        # SR, presentation state, ...
    regions = []
    if rules is not None:
        regions = [{"category": CAT_REGION, "text": "known burned-in region",
                    "conf": 100.0, "box": b, "line": ()}
                   for b in pixelregions.matching_boxes(ds, rules)]
    if mode == MODE_MANUAL:
        return _instance(f, ds, regions), ""
    try:
        ocr._ensure_transfer_syntax(ds)
        ds.pixel_array                         # cached for the OCR pass
    except Exception:  # noqa: BLE001
        return None, "the pixels could not be decoded"
    if regions:            # OCR sees the image with the regions already black
        ocr.redact_boxes(ds, [r["box"] for r in regions])
    errors: list = []
    if mode == MODE_ALL:
        found = ocr.find_all_text(ds, min_confidence=conf, errors=errors)
    else:
        found, _n = ocr.scan_and_redact(ds, phimatch.build_phi(ds),
                                        min_confidence=conf, errors=errors)
    if errors:
        return None, "the text reader (OCR) failed on it"
    return _instance(f, ds, regions + found), ""


def _find_image(f: Path, mode: str, conf: float):
    findings: list = []
    if mode != MODE_MANUAL:
        words = ocr._ocr_words(imagefile.load_gray(f), conf)
        findings = ([dict(w, category=CAT_TEXT) for w in words]
                    if mode == MODE_ALL
                    else ocr.classify_words(words, phimatch.PhiSet()))
    return pixelscan.InstanceReport(
        path=str(f), sop=f.name, study_uid=f"image:{f.parent}",
        series_uid=f"image:{f.parent}", series_number="",
        series_desc=f"(image) {f.parent.name}", modality="IMG",
        findings=findings), ""


def find(files, *, mode: str = MODE_PHI, min_confidence: float = 0.4,
         pixel_regions: bool = False, pixel_regions_script: str = "",
         should_cancel: Callable[[], bool] | None = None,
         on_item: Callable[[int, int], None] | None = None) -> Found:
    """Look at ``files`` and report what there is to black out (read-only).

    ``on_item(done, total)`` reports counts. Raises ``RuntimeError`` when
    ``mode`` needs OCR and no engine is available (rather than calling every
    file clean) and ``OSError`` when the region script can't be read.
    """
    if mode != MODE_MANUAL and not ocr.available():
        raise RuntimeError("No OCR engine (Tesseract) was found.")
    rules = None
    if pixel_regions:
        rules = (pixelregions.load_region_script(pixel_regions_script)
                 if pixel_regions_script else pixelregions.default_rules())
    files = [Path(f) for f in files]
    lock, done = Lock(), [0]

    def one(f: Path):
        if should_cancel and should_cancel():
            return None
        try:
            if imagefile.is_image(f) and not fileops.looks_like_dicom(f):
                got = _find_image(f, mode, min_confidence)
            else:
                got = _find_dicom(f, mode, min_confidence, rules)
        except Exception as exc:  # noqa: BLE001
            got = None, f"could not be read ({type(exc).__name__})"
        if on_item:
            with lock:
                done[0] += 1
                on_item(done[0], len(files))
        return got

    with ThreadPoolExecutor(max_workers=pixelscan._scan_workers(files)) as pool:
        results = list(pool.map(one, files))
    out, instances = Found(), []
    for f, got in zip(files, results):
        if got is None:
            out.not_reached += 1
        elif got[0] is None:
            out.problems.append((str(f), got[1]))
        else:
            instances.append(got[0])
    out.studies = pixelscan.build_studies(instances)
    log.info("Pixel De-ID: looked at %d file(s), %d could not be checked, "
             "%d not reached.", len(instances), len(out.problems),
             out.not_reached)
    return out


# -- decisions ---------------------------------------------------------------
def decision(st, se, f: dict, adjudications: dict) -> bool | None:
    """Is finding ``f`` blacked out? ``None`` = a suspect not decided yet."""
    if f.get("ignored"):
        return False
    if f["category"] != "suspect":
        return True
    d = adjudications.get(pixelscan.adjudication_key(
        st.study_uid, se.series_uid, "suspect", f["text"]))
    return {"phi": True, "ok": False}.get(d)


def boxes_for(st, se, inst, adjudications: dict, manual: dict) -> list:
    """Every box to black out on one image. ``manual`` maps a path to the
    editor's entry (``boxes`` / ``drop``). An undecided suspect stays visible:
    the caller asks about those first."""
    boxes = [f["box"] for f in inst.findings
             if decision(st, se, f, adjudications)]
    return boxes + list((manual.get(inst.path) or {}).get("boxes") or ())


# -- writing -----------------------------------------------------------------
def plan_outputs(paths, out_dir) -> dict[str, Path]:
    """Output path per input, mirroring the input layout. Inputs with no
    common folder (different drives) go in flat; a repeated name gets a
    number, so no file replaces another. Raises ``ValueError`` if the output
    would land on one of the originals."""
    out = Path(out_dir)
    base = pixelscan.mirror_base(paths)
    norm = lambda p: os.path.normcase(str(Path(p).resolve()))  # noqa: E731
    sources = {norm(p) for p in paths}
    taken: set[str] = set()
    plan: dict[str, Path] = {}
    for p in paths:
        first = dest = pixelscan._corrected_dest(Path(p), out, base)
        n = 1
        while norm(dest) in taken:
            n += 1
            dest = first.with_name(f"{first.stem}_{n}{first.suffix}")
        if norm(dest) in sources:
            raise ValueError("The output folder would overwrite the "
                             "originals. Choose a different folder.")
        taken.add(norm(dest))
        plan[str(p)] = dest
    return plan


def _redact_to(src: Path, boxes: list, dest: Path) -> bool:
    if imagefile.is_image(src) and not fileops.looks_like_dicom(src):
        return bool(imagefile.redact(src, boxes, dest))
    ds = dcmread(str(src), force=True)
    if not ocr.redact_boxes(ds, boxes):
        return False
    if "IconImageSequence" in ds:      # a thumbnail of the unredacted image
        del ds.IconImageSequence
    neutralize_preamble(ds)
    ds.save_as(str(dest), enforce_file_format=True)
    return True


def write(studies: list, out_dir, adjudications: dict | None = None,
          manual: dict | None = None, *, copy_rest: bool = True,
          should_cancel: Callable[[], bool] | None = None,
          on_item: Callable[[int, int], None] | None = None) -> dict:
    """Write the output set; returns counts: ``redacted``, ``copied``,
    ``unchanged`` (left out because ``copy_rest`` is off), ``excluded``,
    ``not_reached`` and ``failures`` ``[(path, reason)]``.

    A file is written under a temporary name first, so a failure never leaves
    a half-written or unredacted file. An older copy of a file that is now
    excluded, left out or failed is removed from ``out_dir``, if this scan
    wrote it there.
    """
    adjudications, manual = adjudications or {}, manual or {}
    items = [(st, se, i) for st in studies for se in st.series
             for i in se.instances]
    plan = plan_outputs([i.path for _st, _se, i in items], out_dir)
    Path(out_dir).mkdir(parents=True, exist_ok=True)
    res = {"redacted": 0, "copied": 0, "unchanged": 0, "excluded": 0,
           "not_reached": 0, "failures": []}

    def discard(inst):
        # Only at this output folder: a copy written elsewhere stays.
        if inst.out_path and Path(inst.out_path) == plan[inst.path]:
            Path(inst.out_path).unlink(missing_ok=True)
        inst.out_path, inst.redacted = "", 0
        for f in inst.findings:
            f["blanked"] = False

    for n, (st, se, inst) in enumerate(items, 1):
        if should_cancel and should_cancel():
            res["not_reached"] = len(items) - n + 1
            break
        dest = plan[inst.path]
        # Keeps the extension: imagefile picks the format from it.
        tmp = dest.with_name(f"{dest.stem}.part{dest.suffix}")
        try:
            boxes = boxes_for(st, se, inst, adjudications, manual)
            if (manual.get(inst.path) or {}).get("drop"):
                discard(inst)
                res["excluded"] += 1
            elif boxes:
                dest.parent.mkdir(parents=True, exist_ok=True)
                if not _redact_to(Path(inst.path), boxes, tmp):
                    raise ValueError("the pixels could not be changed")
                discard(inst)
                os.replace(tmp, dest)
                inst.out_path, inst.redacted = str(dest), len(boxes)
                for f in inst.findings:
                    f["blanked"] = bool(decision(st, se, f, adjudications))
                res["redacted"] += 1
            elif copy_rest:
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(inst.path, tmp)
                discard(inst)
                os.replace(tmp, dest)
                inst.out_path = str(dest)
                res["copied"] += 1
            else:
                discard(inst)
                res["unchanged"] += 1
        except Exception as exc:  # noqa: BLE001
            for undo in (lambda: tmp.unlink(missing_ok=True),
                         lambda: discard(inst)):
                try:
                    undo()
                except OSError:
                    pass
            reason = (str(exc) if type(exc) is ValueError
                      else type(exc).__name__)
            res["failures"].append((inst.path, reason))
        if on_item:
            on_item(n, len(items))
    log.info("Pixel De-ID: %d redacted, %d copied unchanged, %d left out, "
             "%d excluded, %d failed, %d not reached.", res["redacted"],
             res["copied"], res["unchanged"], res["excluded"],
             len(res["failures"]), res["not_reached"])
    return res
