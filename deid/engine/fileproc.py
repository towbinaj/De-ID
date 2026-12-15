"""Batch de-identification of local files to an output folder.

The core de-id loop shared by the De-ID a Copy view (local files) and, later, the
receive/export queue. One :class:`Processor` is reused across the whole batch so
UID remapping stays consistent within a study. Object/series drop rules run
first: matching objects are dropped (omitted from the output) or quarantined
(original copied aside), never de-identified. Progress is reported through an
``on_item(index, total, path, ok, detail)`` callback.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Callable


from .. import paths
from ..logging_setup import get_logger
from . import fileops, objectrules
from .processing import Processor, ReceiverConfig

log = get_logger("engine.fileproc")

OnItem = Callable[[int, int, Path, bool, str], None]


def _s(ds, kw: str) -> str:
    return str(getattr(ds, kw, "") or "").strip()


def _safe(component: str, default: str) -> str:
    """A filesystem-safe path component. UIDs and pseudonyms are already safe;
    this just guards against odd characters and empty values."""
    s = re.sub(r"[^A-Za-z0-9._-]", "_", str(component or "").strip())
    return s or default


def _out_relpath(ds, src: Path) -> Path:
    """Output path for a de-identified file, relative to the output folder.

    Organizes output by the (already de-identified) identifiers -
    ``<PatientID>/<StudyInstanceUID>/<SeriesInstanceUID>/<SOPInstanceUID>.dcm`` -
    so studies and series stay grouped without any original (PHI-bearing) folder
    or file names leaking into the shared output.
    """
    pid = _safe(_s(ds, "PatientID"), "unknown-patient")
    study = _safe(_s(ds, "StudyInstanceUID"), "unknown-study")
    series = _safe(_s(ds, "SeriesInstanceUID"), "unknown-series")
    sop = _safe(_s(ds, "SOPInstanceUID"), "") or _safe(src.stem, "object")
    return Path(pid) / study / series / f"{sop}.dcm"


def unique_relpath(rel: Path, taken: set) -> tuple[Path, bool]:
    """``rel``, or ``<name>_2.dcm`` / ``_3`` ... if this run already wrote
    that path (two objects sharing a SOP Instance UID would otherwise
    overwrite each other silently). Returns ``(path, was_duplicate)`` and
    records the path in ``taken``."""
    if rel not in taken:
        taken.add(rel)
        return rel, False
    n = 2
    while (alt := rel.with_name(f"{rel.stem}_{n}{rel.suffix}")) in taken:
        n += 1
    taken.add(alt)
    return alt, True


def _quarantine(src: Path, root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    dest = root / src.name
    i = 1
    while dest.exists():
        dest = root / f"{src.stem}_{i}{src.suffix}"
        i += 1
    fileops.copy_original(src, dest)


def _prescan_series(files: list[Path], series_rules) -> dict:
    """SeriesInstanceUID -> action for series any object of which matches."""
    drop: dict[str, str] = {}
    for f in files:
        try:
            hdr = fileops.read_dataset(f, stop_before_pixels=True)
        except Exception:  # noqa: BLE001
            continue
        m = objectrules.evaluate(hdr, series_rules)
        if m is not None:
            suid = str(getattr(hdr, "SeriesInstanceUID", "") or "")
            if suid and suid not in drop:
                drop[suid] = m.action
    return drop


def earliest_studies(files) -> dict:
    """PatientID -> earliest StudyDate (``date``) from a header-only pre-scan.
    Seeds the "day 0" date mode so day 0 is each patient's FIRST study."""
    from .dates import parse_da
    out: dict = {}
    for f in files:
        try:
            hdr = fileops.read_dataset(f, stop_before_pixels=True,
                          specific_tags=["PatientID", "StudyDate"])
        except Exception:  # noqa: BLE001
            continue
        pid, d = _s(hdr, "PatientID"), parse_da(_s(hdr, "StudyDate"))
        if pid and d and (pid not in out or d < out[pid]):
            out[pid] = d
    return out


def deidentify_files(files: list[Path], out_dir: str | Path,
                     cfg: ReceiverConfig, on_item: OnItem,
                     should_cancel: Callable[[], bool] | None = None,
                     processor: Processor | None = None,
                     pseudonymizer=None, drop_rules=None,
                     quarantine_root: str | Path | None = None,
                     checker=None) -> dict:
    """De-identify ``files`` into ``out_dir``.

    Returns {'ok','failed','dropped','quarantined','written','duplicates',
    'crosswalk'}; ``duplicates`` counts objects whose SOP Instance UID another
    object in this run already had (each is still written, as ``<uid>_2.dcm``). A ``pseudonymizer``
    enables the persistent pseudonym crosswalk; ``drop_rules`` (list of
    :class:`objectrules.DropRule` or dicts) drop/quarantine whole objects/series.
    A ``checker`` (:class:`phicheck.RunCheck`) compares every written object
    with its own original for surviving identity (the PHI check).
    """
    rules = objectrules.parse_rules(drop_rules)
    inst_rules, series_rules = objectrules.split_by_scope(rules)
    drop_series = _prescan_series(files, series_rules) if series_rules else {}
    qroot = Path(quarantine_root) if quarantine_root else paths.quarantine_dir()

    proc = processor or Processor(cfg, pseudonymizer=pseudonymizer)
    if proc._date_mode() == "first_study":
        proc.seed_date_anchors(earliest_studies(files))
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    total = len(files)
    ok = failed = dropped = quarantined = duplicates = 0
    written: list[str] = []
    taken: set = set()
    # Re-id crosswalk: one row per study (original -> new), deduped. PHI; the
    # caller writes it to the local crosswalks folder, never to ``out``.
    crosswalk: dict[tuple, dict] = {}

    for i, f in enumerate(files, 1):
        f = Path(f)
        if should_cancel and should_cancel():
            break
        try:
            ds = fileops.read_dataset(f)
            # Decide drop/quarantine: series scope first, then instance scope.
            suid = str(getattr(ds, "SeriesInstanceUID", "") or "")
            action = drop_series.get(suid)
            if action is None:
                m = objectrules.evaluate(ds, inst_rules)
                action = m.action if m is not None else None
            if action == "drop":
                dropped += 1
                on_item(i, total, f, True, "dropped by rule")
                continue
            if action == "quarantine":
                _quarantine(f, qroot)
                quarantined += 1
                on_item(i, total, f, True, "quarantined (original set aside)")
                continue

            # Capture originals before de-id blanks/remaps them.
            o_pid, o_name = _s(ds, "PatientID"), _s(ds, "PatientName")
            o_acc, o_sdate = _s(ds, "AccessionNumber"), _s(ds, "StudyDate")
            o_suid = _s(ds, "StudyInstanceUID")
            original = checker.capture(ds) if checker is not None else None

            proc.process(ds)
            rel, dup = unique_relpath(_out_relpath(ds, f), taken)
            duplicates += dup
            dest = out / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            ds.save_as(str(dest), enforce_file_format=True)
            written.append(str(dest))
            if checker is not None:
                checker.add(rel.as_posix(), original, ds)
            ok += 1
            on_item(i, total, f, True, "de-identified" + (
                " (duplicate SOP Instance UID - kept as a second file)"
                if dup else ""))

            key = (o_pid, o_suid or o_acc or str(f))
            if key not in crosswalk:
                crosswalk[key] = {
                    "original_patient_id": o_pid,
                    "new_patient_id": _s(ds, "PatientID"),
                    "original_accession": o_acc,
                    "new_accession": _s(ds, "AccessionNumber"),
                    "original_patient_name": o_name,
                    "original_study_date": o_sdate,
                    "original_study_uid": o_suid,
                    "new_study_uid": _s(ds, "StudyInstanceUID"),
                }
        except Exception as exc:  # noqa: BLE001 - report, keep going
            failed += 1
            # No file name or message in the log: either can hold PHI.
            log.warning("A file could not be de-identified (%s).",
                        type(exc).__name__)
            on_item(i, total, f, False, str(exc))

    fileops.close_zips()
    if duplicates:
        log.warning("%d object(s) shared a SOP Instance UID with another in "
                    "this run; each was kept as a separate file.", duplicates)
    return {"ok": ok, "failed": failed, "dropped": dropped,
            "quarantined": quarantined, "written": written,
            "duplicates": duplicates,
            "crosswalk": list(crosswalk.values())}
