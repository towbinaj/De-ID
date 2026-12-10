"""Re-clean: de-identify an existing folder of DICOM **in place**, study by study.

Built for very large folders (hundreds of thousands of objects):

* **Index pass (headers only).** The folder is walked once and every object's
  header is read up to ``StudyInstanceUID`` only (no pixel data) to group files
  into studies. Only relative paths are kept in memory.
* **One study at a time, one file at a time.** Each file of a study is read,
  de-identified with the project's *tag* profile, written to a temp file beside
  the original (``<name>.reclean-tmp``) and released before the next is read.
  Pixel steps (fixed-region blanking, known-region blanking, OCR) are always
  off here - they need human oversight and would be far too slow at this scale.
* **All-or-nothing per study.** Originals are untouched until every file of the
  study has succeeded. Then a small commit manifest is written and the temp
  files are swapped over the originals. If any file fails, the temp files are
  discarded and the whole study is *held for review* (left exactly as it was);
  the run moves on to the next study.
* **Crash-safe resume.** A study is never left half de-identified (which would
  double-shift dates and re-remap UIDs on a re-run). A crash before the commit
  leaves the originals intact (temp files are swept on resume); a crash during
  the commit is finished from the manifest on resume.
* **Log in the data folder.** ``De-ID_reclean_log.csv`` gets one row per study
  (complete / held) plus run start/stop rows. It holds **no original
  identifiers**: completed studies are keyed by their *post-clean*
  StudyInstanceUID (what is in the files now), held studies by a one-way hash.
  Resume skips every study whose current UID is logged complete.

PHI that a review needs (relative paths of a held study, error text) and the
re-id crosswalk go to the local data folder, never into the target folder.
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import shutil
import threading
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Callable

from pydicom import dcmread

from .. import paths
from ..logging_setup import get_logger
from . import objectrules
from .processing import Processor, ReceiverConfig

log = get_logger("engine.reclean")

LOG_NAME = "De-ID_reclean_log.csv"
WORK_DIR = ".deid-reclean"          # transient commit manifest lives here
MANIFEST = "commit.json"
TMP_SUFFIX = ".reclean-tmp"
LOG_COLUMNS = ["timestamp", "event", "seq", "study_uid", "files", "cleaned",
               "dropped", "quarantined", "renamed", "failed", "detail"]
_DICOM_EXTS = (".dcm", ".dicom", ".dic", ".ima")
_SKIP_EXTS = (".json", ".log", ".csv", ".txt", ".zip", TMP_SUFFIX)

OnEvent = Callable[[str, dict], None]


class Stopped(Exception):
    """Raised inside the run when the user stops it."""


class RunControl:
    """Pause / resume / stop, shared between the UI and the worker thread.

    Pause takes effect after the current *file* (safe: originals are untouched
    until a study commits). Stop abandons the current study (its temp files are
    removed, originals untouched) and ends the run. The commit swap itself is
    never interrupted.
    """

    def __init__(self) -> None:
        self._go = threading.Event()
        self._go.set()
        self._stop = False

    @property
    def paused(self) -> bool:
        return not self._go.is_set()

    @property
    def stopped(self) -> bool:
        return self._stop

    def pause(self) -> None:
        self._go.clear()

    def resume(self) -> None:
        self._go.set()

    def stop(self) -> None:
        self._stop = True
        self._go.set()

    def checkpoint(self) -> None:
        self._go.wait()
        if self._stop:
            raise Stopped()


# --------------------------------------------------------------------------
# Options / results
# --------------------------------------------------------------------------
@dataclass
class RecleanOptions:
    keep_originals: str | Path | None = None   # copy originals here first
    retry_held: bool = False                   # retry studies held last time
    fail_streak_limit: int = 5                 # auto-pause after N held in a row
    write_crosswalk: bool = True


@dataclass
class RecleanResult:
    studies_total: int = 0
    studies_skipped: int = 0           # already complete per the log
    studies_skipped_held: int = 0      # held last time, not retried
    studies_done: int = 0
    studies_held: int = 0
    files_cleaned: int = 0
    files_dropped: int = 0
    files_quarantined: int = 0
    files_renamed: int = 0
    stopped: bool = False
    recovered_commit: bool = False
    tmp_swept: int = 0
    crosswalk_path: str = ""
    review_path: str = ""


@dataclass
class Study:
    key: str                        # current StudyInstanceUID or "nouid:<dir>"
    files: list = field(default_factory=list)   # relative path strings


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------
def _s(ds, kw: str) -> str:
    return str(getattr(ds, kw, "") or "").strip()


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def hash_key(key: str) -> str:
    """One-way tag for a study whose identifier must not appear in the log."""
    return "h:" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:20]


def log_path(folder: Path) -> Path:
    return Path(folder) / LOG_NAME


def tag_only_config(cfg: ReceiverConfig) -> ReceiverConfig:
    """The project's config with every pixel step forced off."""
    return replace(cfg, ocr_enabled=False, pixel_regions_enabled=False,
                   remove_image_top=0, remove_image_left=0,
                   remove_image_top_modality=[], remove_image_left_modality=[])


def local_work_dir(folder: Path) -> Path:
    """Per-target-folder scratch space in the LOCAL data folder (PHI ok)."""
    tag = hashlib.sha256(str(Path(folder).resolve()).encode()).hexdigest()[:16]
    d = paths.data_dir() / "reclean" / tag
    d.mkdir(parents=True, exist_ok=True)
    return d


def _fsync_write(path: Path, text: str) -> None:
    """Write ``text`` durably and atomically (temp + replace)."""
    tmp = path.with_name(path.name + ".part")
    with open(tmp, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


# --------------------------------------------------------------------------
# Log
# --------------------------------------------------------------------------
class RecleanLog:
    """Append-only CSV in the target folder; every row is flushed + fsynced."""

    def __init__(self, folder: Path):
        self.path = log_path(folder)

    def append(self, event: str, **kw) -> None:
        new = not self.path.exists()
        row = {"timestamp": _now(), "event": event}
        row.update({k: kw.get(k, "") for k in LOG_COLUMNS[2:]})
        with open(self.path, "a", encoding="utf-8", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=LOG_COLUMNS)
            if new:
                w.writeheader()
            w.writerow(row)
            fh.flush()
            os.fsync(fh.fileno())

    def rows(self) -> list[dict]:
        if not self.path.exists():
            return []
        with open(self.path, encoding="utf-8", newline="") as fh:
            return list(csv.DictReader(fh))


@dataclass
class LogState:
    exists: bool = False
    completed: set = field(default_factory=set)    # post-clean study UIDs
    held: set = field(default_factory=set)         # hashed keys
    seq: int = 0
    project: str = ""
    finished: bool = False

    @property
    def resumable(self) -> bool:
        return self.exists and not self.finished


def read_log(folder: Path) -> LogState:
    st = LogState()
    rows = RecleanLog(folder).rows()
    st.exists = bool(rows) or log_path(folder).exists()
    for r in rows:
        ev = r.get("event", "")
        if ev == "run_start":
            st.project = r.get("detail", "")
            st.finished = False
        elif ev == "study_complete":
            st.completed.add(r.get("study_uid", ""))
            st.held.discard(r.get("detail", ""))   # a retried held study
        elif ev == "study_held":
            st.held.add(r.get("study_uid", ""))
        elif ev == "run_finished":
            st.finished = True
        try:
            st.seq = max(st.seq, int(r.get("seq") or 0))
        except ValueError:
            pass
    return st


def archive_log(folder: Path) -> Path | None:
    """Start fresh: rename an existing log aside (kept for audit)."""
    p = log_path(folder)
    if not p.exists():
        return None
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = p.with_name(f"De-ID_reclean_log_{ts}.csv")
    os.replace(p, dest)
    return dest


# --------------------------------------------------------------------------
# Index pass
# --------------------------------------------------------------------------
def _read_study_uid(path: str):
    """(is_dicom, StudyInstanceUID) from a header-only read of ``path``."""
    try:
        with open(path, "rb") as fh:
            fh.seek(128)
            if fh.read(4) != b"DICM":
                return False, ""
            fh.seek(0)
            ds = dcmread(fh, stop_before_pixels=True,
                         specific_tags=["StudyInstanceUID"])
            return True, _s(ds, "StudyInstanceUID")
    except Exception:  # noqa: BLE001 - unreadable header: let the study fail
        return True, ""


def index_folder(folder: Path, on_progress: Callable[[int], None] | None = None,
                 control: RunControl | None = None):
    """Group the DICOM files under ``folder`` into studies (headers only).

    Returns ``(studies, tmp_files)``: studies sorted by their first file path,
    and any stray ``*.reclean-tmp`` files left by an interrupted run.
    """
    folder = Path(folder)
    groups: dict[str, Study] = {}
    tmps: list[str] = []
    n = 0
    for root, dirs, files in os.walk(folder):
        dirs[:] = sorted(d for d in dirs if d != WORK_DIR)
        rel_root = os.path.relpath(root, folder)
        for name in sorted(files):
            if name.startswith("De-ID_reclean_log"):
                continue
            full = os.path.join(root, name)
            rel = name if rel_root == "." else os.path.join(rel_root, name)
            low = name.lower()
            if low.endswith(TMP_SUFFIX):
                tmps.append(rel)
                continue
            if low.endswith(_SKIP_EXTS):
                continue
            is_dcm, suid = _read_study_uid(full)
            if not is_dcm:
                continue
            key = suid or f"nouid:{rel_root}"
            st = groups.get(key)
            if st is None:
                st = groups[key] = Study(key)
            st.files.append(rel)
            n += 1
            if on_progress and n % 500 == 0:
                on_progress(n)
            if control is not None and n % 200 == 0:
                control.checkpoint()
    if on_progress:
        on_progress(n)
    studies = sorted(groups.values(), key=lambda s: s.files[0])
    return studies, tmps


# --------------------------------------------------------------------------
# Commit (manifest-driven, idempotent)
# --------------------------------------------------------------------------
def _manifest_path(folder: Path) -> Path:
    return Path(folder) / WORK_DIR / MANIFEST


def _apply_commit(folder: Path, manifest: dict) -> None:
    """Swap temp files over originals / delete dropped originals. Idempotent:
    safe to replay after a crash part-way through."""
    for op in manifest["ops"]:
        src = folder / op["src"]
        kind = op["op"]
        if kind == "replace":
            tmp = folder / op["tmp"]
            final = folder / op["final"]
            if tmp.exists():
                os.replace(tmp, final)
            if final != src and src.exists() and final.exists():
                src.unlink()
        elif kind in ("delete", "quarantine"):
            if src.exists():
                src.unlink()


def _append_crosswalk(path: Path, row: dict) -> None:
    from ..crosswalk import CROSSWALK_COLUMNS
    new = not path.exists()
    with open(path, "a", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        if new:
            w.writerow([h for _, h in CROSSWALK_COLUMNS])
        w.writerow([row.get(k, "") for k, _ in CROSSWALK_COLUMNS])


def _finish_commit(folder: Path, manifest: dict, rlog: RecleanLog,
                   local: Path, replay: bool = False) -> None:
    _apply_commit(folder, manifest)
    # Only a crash replay can have logged this study already; the normal path
    # skips the check (re-reading the log per study is quadratic on big runs).
    if not replay or manifest["study_uid"] not in read_log(folder).completed:
        rlog.append("study_complete", **manifest["log"])
    pending = local / "pending_crosswalk.json"
    if pending.exists():
        try:
            data = json.loads(pending.read_text(encoding="utf-8"))
            if data.get("crosswalk_path") and data.get("row"):
                _append_crosswalk(Path(data["crosswalk_path"]), data["row"])
        except (OSError, ValueError) as exc:
            log.warning("Re-clean: could not append crosswalk row: %s", exc)
        pending.unlink(missing_ok=True)
    _manifest_path(folder).unlink(missing_ok=True)


def recover(folder: Path, local: Path | None = None) -> bool:
    """Finish an interrupted commit, if any. Returns True when one was found."""
    folder = Path(folder)
    mp = _manifest_path(folder)
    if not mp.exists():
        return False
    manifest = json.loads(mp.read_text(encoding="utf-8"))
    _finish_commit(folder, manifest, RecleanLog(folder),
                   local or local_work_dir(folder), replay=True)
    log.info("Re-clean: finished an interrupted study commit.")
    return True


# --------------------------------------------------------------------------
# UID-map housekeeping (keeps memory flat across a huge run)
# --------------------------------------------------------------------------
def _anon_uid_dict():
    try:
        from dicomanonymizer import simpledicomanonymizer
        return simpledicomanonymizer.dictionary
    except Exception:  # noqa: BLE001
        return None


def _release_uid_maps(proc: Processor, before: set | None) -> None:
    """Forget UID mappings made while processing one study. UIDs only need to
    be consistent within a study here, and both maps otherwise grow by every
    UID of every file in the run."""
    proc._uid_map.clear()
    d = _anon_uid_dict()
    if d is not None and before is not None:
        from .processing import _ANON_LOCK
        with _ANON_LOCK:
            for k in [k for k in d if k not in before]:
                d.pop(k, None)


# --------------------------------------------------------------------------
# The run
# --------------------------------------------------------------------------
def _final_name(src: Path, orig_sop: str, new_sop: str) -> Path:
    """Rename a file named after its original SOPInstanceUID to the new one."""
    if not orig_sop or not new_sop or orig_sop == new_sop:
        return src
    name = src.name
    if name == orig_sop:
        return src.with_name(new_sop)
    for ext in _DICOM_EXTS:
        if name.lower() == (orig_sop + ext).lower():
            return src.with_name(new_sop + name[len(orig_sop):])
    return src


def _unique(p: Path, src: Path, taken: set) -> Path:
    if p == src:
        return p
    cand, i = p, 1
    while (cand.exists() and cand != src) or str(cand) in taken:
        cand = p.with_name(f"{p.name}_{i}")
        i += 1
    return cand


class _StudyFailed(Exception):
    pass


def run_reclean(folder: str | Path, cfg: ReceiverConfig, *,
                project_name: str = "", pseudonymizer=None, drop_rules=None,
                options: RecleanOptions | None = None,
                control: RunControl | None = None,
                on_event: OnEvent | None = None) -> RecleanResult:
    """De-identify ``folder`` in place, study by study (see module doc).

    ``on_event(kind, info)`` is called from the worker thread with kinds:
    ``index`` (files), ``plan``, ``study_start``, ``file``, ``study_done``,
    ``study_held``, ``streak`` (the run has auto-paused), ``finished``.
    """
    folder = Path(folder)
    opts = options or RecleanOptions()
    ctl = control or RunControl()
    emit = on_event or (lambda k, i: None)
    res = RecleanResult()
    local = local_work_dir(folder)
    rlog = RecleanLog(folder)

    backup = Path(opts.keep_originals) if opts.keep_originals else None
    if backup is not None:
        b, f = backup.resolve(), folder.resolve()
        if b == f or f in b.parents:
            raise ValueError("The keep-originals folder must be outside the "
                             "folder being re-cleaned.")
        backup.mkdir(parents=True, exist_ok=True)

    # 1) Finish an interrupted commit before anything else looks at the files.
    res.recovered_commit = recover(folder, local)

    # 2) Index (headers only) and sweep stray temp files from an interrupted,
    #    uncommitted study - its originals were never touched.
    studies, tmps = index_folder(folder, lambda n: emit("index", {"files": n}),
                                 ctl)
    for rel in tmps:
        try:
            (folder / rel).unlink()
            res.tmp_swept += 1
        except OSError:
            pass

    state = read_log(folder)
    res.studies_total = len(studies)
    todo: list[Study] = []
    for st in studies:
        if st.key in state.completed:
            res.studies_skipped += 1
        elif hash_key(st.key) in state.held and not opts.retry_held:
            res.studies_skipped_held += 1
        else:
            todo.append(st)
    emit("plan", {"studies": len(studies), "todo": len(todo),
                  "skipped": res.studies_skipped,
                  "skipped_held": res.studies_skipped_held,
                  "files": sum(len(s.files) for s in todo)})

    tcfg = tag_only_config(cfg)
    proc = Processor(tcfg, pseudonymizer=pseudonymizer)
    rules = objectrules.parse_rules(drop_rules)
    inst_rules, series_rules = objectrules.split_by_scope(rules)
    qroot = paths.quarantine_dir() / "reclean" / local.name
    if opts.write_crosswalk:
        from ..crosswalk import default_path
        res.crosswalk_path = str(default_path(
            f"{project_name or 'reclean'}_reclean"))
    review = local / f"held_{datetime.now():%Y%m%d-%H%M%S}.csv"
    res.review_path = str(review)

    rlog.append("run_start", seq=state.seq, detail=project_name,
                files=sum(len(s.files) for s in todo))
    seq = state.seq
    streak = 0
    try:
        for i, st in enumerate(todo, 1):
            ctl.checkpoint()
            seq += 1
            emit("study_start", {"index": i, "total": len(todo),
                                 "files": len(st.files)})
            try:
                info = _do_study(folder, st, proc, inst_rules, series_rules,
                                 qroot, backup, local, rlog, seq, res, ctl,
                                 emit, i, len(todo))
                streak = 0
                res.studies_done += 1
                emit("study_done", {"index": i, "total": len(todo), **info})
            except _StudyFailed as exc:
                failures = exc.args[0]
                res.studies_held += 1
                streak += 1
                rlog.append("study_held", seq=seq, study_uid=hash_key(st.key),
                            files=len(st.files), failed=len(failures),
                            detail="see local review report")
                _write_review(review, st, failures)
                emit("study_held", {"index": i, "total": len(todo),
                                    "failed": len(failures)})
                if opts.fail_streak_limit and streak >= opts.fail_streak_limit:
                    ctl.pause()
                    emit("streak", {"count": streak})
                    streak = 0
    except Stopped:
        res.stopped = True
        rlog.append("run_stopped", seq=seq, detail="stopped by user")
    else:
        rlog.append("run_finished", seq=seq,
                    detail=f"{res.studies_done} complete, "
                           f"{res.studies_held} held")
    emit("finished", {"stopped": res.stopped})
    return res


def _write_review(path: Path, st: Study, failures: list) -> None:
    """Held-study details (relative paths + error) - LOCAL data folder only."""
    new = not path.exists()
    with open(path, "a", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        if new:
            w.writerow(["study_key", "relative_path", "error"])
        for rel, err in failures:
            w.writerow([hash_key(st.key), rel, err])


def _do_study(folder: Path, st: Study, proc: Processor, inst_rules,
              series_rules, qroot: Path, backup: Path | None, local: Path,
              rlog: RecleanLog, seq: int, res: RecleanResult, ctl: RunControl,
              emit: OnEvent, s_index: int, s_total: int) -> dict:
    ops: list[dict] = []
    failures: list[tuple[str, str]] = []
    taken: set[str] = set()
    new_study_uid = ""
    xrow: dict = {}
    counts = {"cleaned": 0, "dropped": 0, "quarantined": 0, "renamed": 0}
    d = _anon_uid_dict()
    before = set(d) if d is not None else None

    def discard_tmps():
        for op in ops:
            if op["op"] == "replace":
                (folder / op["tmp"]).unlink(missing_ok=True)

    try:
        # Series-scope drop rules: decide per series from headers first.
        drop_series: dict[str, str] = {}
        if series_rules:
            for rel in st.files:
                try:
                    hdr = dcmread(str(folder / rel), stop_before_pixels=True)
                except Exception:  # noqa: BLE001
                    continue
                m = objectrules.evaluate(hdr, series_rules)
                if m is not None:
                    suid = _s(hdr, "SeriesInstanceUID")
                    if suid:
                        drop_series.setdefault(suid, m.action)

        for j, rel in enumerate(st.files, 1):
            ctl.checkpoint()
            src = folder / rel
            try:
                ds = dcmread(str(src))
                action = drop_series.get(_s(ds, "SeriesInstanceUID"))
                if action is None:
                    m = objectrules.evaluate(ds, inst_rules)
                    action = m.action if m is not None else None
                if action in ("drop", "quarantine"):
                    ops.append({"op": "delete" if action == "drop"
                                else "quarantine", "src": rel})
                    counts["dropped" if action == "drop" else "quarantined"] += 1
                    emit("file", {"index": j, "total": len(st.files),
                                  "ok": True})
                    continue
                o = {k: _s(ds, k) for k in (
                    "PatientID", "PatientName", "AccessionNumber",
                    "StudyDate", "StudyInstanceUID", "SOPInstanceUID")}
                proc.process(ds)
                final = _unique(_final_name(src, o["SOPInstanceUID"],
                                            _s(ds, "SOPInstanceUID")),
                                src, taken)
                taken.add(str(final))
                if final != src:
                    counts["renamed"] += 1
                tmp = src.with_name(src.name + TMP_SUFFIX)
                ds.save_as(str(tmp), enforce_file_format=True)
                ops.append({"op": "replace", "src": rel,
                            "tmp": os.path.relpath(tmp, folder),
                            "final": os.path.relpath(final, folder)})
                counts["cleaned"] += 1
                if not new_study_uid:
                    new_study_uid = _s(ds, "StudyInstanceUID")
                    xrow = {
                        "original_patient_id": o["PatientID"],
                        "new_patient_id": _s(ds, "PatientID"),
                        "original_accession": o["AccessionNumber"],
                        "new_accession": _s(ds, "AccessionNumber"),
                        "original_patient_name": o["PatientName"],
                        "original_study_date": o["StudyDate"],
                        "original_study_uid": o["StudyInstanceUID"],
                        "new_study_uid": new_study_uid,
                    }
                del ds   # release before the next file is read
                emit("file", {"index": j, "total": len(st.files), "ok": True})
            except Stopped:
                raise
            except Exception as exc:  # noqa: BLE001 - collect, hold study
                failures.append((rel, f"{type(exc).__name__}: {exc}"))
                log.warning("Re-clean: file failed (%s)", type(exc).__name__)
                emit("file", {"index": j, "total": len(st.files), "ok": False})
    except Stopped:
        discard_tmps()
        _release_uid_maps(proc, before)
        raise
    _release_uid_maps(proc, before)

    if failures:
        discard_tmps()
        raise _StudyFailed(failures)

    # Pre-commit: copies that must exist before any original is touched.
    try:
        for op in ops:
            if backup is not None:
                dest = backup / op["src"]
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(folder / op["src"], dest)
            if op["op"] == "quarantine":
                dest = qroot / op["src"]
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(folder / op["src"], dest)
    except OSError as exc:
        discard_tmps()
        raise _StudyFailed([("(pre-commit copy)",
                             f"{type(exc).__name__}: {exc}")])

    # A study with nothing de-identified (all dropped) keeps a hashed key.
    study_uid = new_study_uid or hash_key(st.key)
    log_row = {"seq": seq, "study_uid": study_uid, "files": len(st.files),
               "failed": 0, "detail": hash_key(st.key), **counts}
    manifest = {"study_uid": study_uid, "ops": ops, "log": log_row}
    if xrow and res.crosswalk_path:
        _fsync_write(local / "pending_crosswalk.json",
                     json.dumps({"crosswalk_path": res.crosswalk_path,
                                 "row": xrow}))
    (folder / WORK_DIR).mkdir(exist_ok=True)
    _fsync_write(_manifest_path(folder), json.dumps(manifest))
    _finish_commit(folder, manifest, rlog, local)

    res.files_cleaned += counts["cleaned"]
    res.files_dropped += counts["dropped"]
    res.files_quarantined += counts["quarantined"]
    res.files_renamed += counts["renamed"]
    return {"files": len(st.files), **counts}
