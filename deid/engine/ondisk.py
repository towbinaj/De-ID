"""De-ID in Place: de-identify an existing folder of DICOM **in place**, study by study.

Built for very large folders (hundreds of thousands of objects):

* **Index (headers only), saved locally.** The first run walks the folder and
  reads each object's header up to ``StudyInstanceUID`` (no pixel data) to group
  files into numbered studies. That index is saved in the LOCAL data folder
  (``ondisk/<run id>/index.json.gz``) - never in the target folder, because
  folder and file names often carry PHI. A resume only *lists* the folder (no
  files opened) and reads headers just for files that are new.
* **Run ID links the folder to its index.** Each run gets a random ID
  (``RC-<12 hex>``) written into the folder's log. Resume reads the ID from the
  folder's own log and loads exactly that index, so a renamed / moved folder
  still finds it and another folder can never pick it up. A consistency check
  (run ID, file + study counts, every pending file still present) guards it;
  any mismatch - or a missing index (other computer, cleaned up) - falls back
  to a full header rescan, which is slower but always correct.
* **One study at a time, one file at a time.** Each file is read, de-identified
  with the project's *tag* profile, written to a temp file beside the original
  (``<name>.ondisk-tmp``) and released before the next. Pixel steps (region
  blanking, known regions, OCR) are always off here.
* **All-or-nothing per study.** Originals are replaced only after every file of
  the study succeeded, via a small commit manifest (idempotent, replayed after
  a crash). Any failure holds the whole study unchanged for review and the run
  moves on.
* **Log in the data folder.** ``De-ID_ondisk_log.csv`` gets run rows and one
  row per study. It holds **no original identifiers**: completed studies carry
  their *post-clean* StudyInstanceUID, every study a one-way hash key.
* **Project lock.** A folder's log records the project; continuing with a
  different project is refused (use *Start fresh*), so profiles never mix.
* **Lifetime of local PHI.** The index is deleted automatically once every
  study is complete; it is kept while studies remain (unfinished / held). Any
  run folder untouched for :data:`STALE_DAYS` days - index and held-study
  review reports alike - is removed by :func:`cleanup_stale`.
"""

from __future__ import annotations

import csv
import gzip
import hashlib
import json
import os
import re
import secrets
import shutil
import threading
import time
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Callable

from pydicom import dcmread

from .. import paths
from ..logging_setup import get_logger
from . import objectrules
from .processing import Processor, ReceiverConfig

log = get_logger("engine.ondisk")

DATA_SUBDIR = "ondisk"
LOG_NAME = "De-ID_ondisk_log.csv"
WORK_DIR = ".deid-ondisk"          # transient commit manifest lives here
MANIFEST = "commit.json"
TMP_SUFFIX = ".ondisk-tmp"
STALE_DAYS = 30
INDEX_NAME = "index.json.gz"
DONE_NAME = "done.txt"              # final names of committed files
PENDING_XW = "pending_crosswalk.json"
LOG_COLUMNS = ["timestamp", "event", "run_id", "study", "study_uid", "key",
               "files", "cleaned", "dropped", "quarantined", "renamed",
               "failed", "studies", "detail"]
_RUN_ID = re.compile(r"^RC-[0-9a-f]{12}$")
_DICOM_EXTS = (".dcm", ".dicom", ".dic", ".ima")
_SKIP_EXTS = (".json", ".log", ".csv", ".txt", ".zip")

OnEvent = Callable[[str, dict], None]


class Stopped(Exception):
    """Raised inside the run when the user stops it."""


class ProjectMismatch(Exception):
    """The folder was de-identified on disk with a different project."""

    def __init__(self, logged: str, selected: str):
        super().__init__(f"This folder was de-identified on disk with profile "
                         f"“{logged}”, not “{selected}”.")
        self.logged = logged
        self.selected = selected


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
class OnDiskOptions:
    keep_originals: str | Path | None = None   # copy originals here first
    retry_held: bool = False                   # retry studies held last time
    fail_streak_limit: int = 5                 # auto-pause after N held in a row
    write_crosswalk: bool = True


@dataclass
class OnDiskResult:
    run_id: str = ""
    used_index: bool = False           # resumed from the saved local index
    index_note: str = ""               # why a rescan happened, if it did
    new_files: int = 0                 # files found since the index was made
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
    index_deleted: bool = False
    crosswalk_path: str = ""
    review_path: str = ""


@dataclass
class Study:
    key: str                         # one-way hash of the original grouping key
    files: list = field(default_factory=list)   # relative path strings
    n: int = 0                       # study number within the run
    uid: str = ""                    # current StudyInstanceUID (not saved)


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


def profile_fingerprint(cfg: ReceiverConfig) -> str:
    """One-way fingerprint of the settings a De-ID in Place applies (tag-only), so a
    resume can tell when the project's rules changed mid-folder."""
    from dataclasses import asdict
    blob = json.dumps(asdict(tag_only_config(cfg)), sort_keys=True,
                      default=str)
    return "p:" + hashlib.sha256(blob.encode()).hexdigest()[:16]


def new_run_id() -> str:
    return "RC-" + secrets.token_hex(6)


def valid_run_id(run_id: str) -> bool:
    # The ID comes from a file in the target folder: never let it steer a path.
    return bool(_RUN_ID.match(str(run_id or "")))


def runs_root() -> Path:
    d = paths.data_dir() / DATA_SUBDIR
    d.mkdir(parents=True, exist_ok=True)
    return d


def run_dir(run_id: str) -> Path:
    """LOCAL per-run folder: index, done list, held-study reports (PHI ok)."""
    if not valid_run_id(run_id):
        raise ValueError("invalid De-ID in Place run id")
    d = runs_root() / run_id
    d.mkdir(parents=True, exist_ok=True)
    return d


def _fsync_write(path: Path, data: str | bytes) -> None:
    """Write durably and atomically (temp + replace)."""
    tmp = path.with_name(path.name + ".part")
    mode = "wb" if isinstance(data, bytes) else "w"
    kw = {} if isinstance(data, bytes) else {"encoding": "utf-8", "newline": ""}
    with open(tmp, mode, **kw) as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


# --------------------------------------------------------------------------
# Log (in the target folder - no original identifiers)
# --------------------------------------------------------------------------
class OnDiskLog:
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
    run_id: str = ""                                # latest run
    project: str = ""                               # latest run's project
    finished: bool = False                          # latest run finished
    profile: str = ""                               # latest settings print
    completed_uids: set = field(default_factory=set)   # post-clean UIDs
    completed_keys: set = field(default_factory=set)
    held_keys: set = field(default_factory=set)
    run_counts: dict = field(default_factory=dict)  # run_id -> (files, studies)

    @property
    def completed(self) -> int:
        return len(self.completed_keys)

    @property
    def resumable(self) -> bool:
        return self.exists and not self.finished


def _int(v) -> int:
    try:
        return int(v or 0)
    except ValueError:
        return 0


def read_log(folder: Path) -> LogState:
    st = LogState()
    rows = OnDiskLog(folder).rows()
    st.exists = bool(rows) or log_path(folder).exists()
    for r in rows:
        ev = r.get("event", "")
        if ev in ("run_start", "run_resume"):
            rid = r.get("run_id", "")
            st.run_id = rid if valid_run_id(rid) else ""
            st.project = r.get("detail", "")
            st.profile = r.get("key", "")
            st.finished = False
            if st.run_id:
                st.run_counts[st.run_id] = (_int(r.get("files")),
                                            _int(r.get("studies")))
        elif ev == "study_complete":
            st.completed_uids.add(r.get("study_uid", ""))
            st.completed_keys.add(r.get("key", ""))
            st.held_keys.discard(r.get("key", ""))
        elif ev == "study_held":
            st.held_keys.add(r.get("key", ""))
        elif ev == "run_finished":
            st.finished = True
        elif ev == "run_stopped":
            st.finished = False
    st.completed_uids.discard("")
    st.completed_keys.discard("")
    return st


def archive_log(folder: Path) -> Path | None:
    """Start fresh: rename the log aside (kept for audit) and drop the old
    run's local index (its held-study reports are kept until cleanup)."""
    p = log_path(folder)
    if not p.exists():
        return None
    st = read_log(folder)
    if st.run_id:
        discard_index(st.run_id)
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = p.with_name(f"{Path(LOG_NAME).stem}_{ts}.csv")
    os.replace(p, dest)
    return dest


# --------------------------------------------------------------------------
# Local index
# --------------------------------------------------------------------------
def save_index(run_id: str, project: str, studies: list[Study],
               ignored: list[str]) -> None:
    data = {"version": 1, "run_id": run_id, "project": project,
            "created": _now(),
            "files": sum(len(s.files) for s in studies),
            "studies": [{"n": s.n, "k": s.key, "f": s.files} for s in studies],
            "ignored": list(ignored)}
    raw = gzip.compress(json.dumps(data, separators=(",", ":")).encode())
    _fsync_write(run_dir(run_id) / INDEX_NAME, raw)


def load_index(run_id: str) -> dict | None:
    if not valid_run_id(run_id):
        return None
    p = runs_root() / run_id / INDEX_NAME
    if not p.exists():
        return None
    try:
        return json.loads(gzip.decompress(p.read_bytes()).decode())
    except (OSError, ValueError, EOFError):
        return None


def discard_index(run_id: str) -> None:
    """Delete a run's index + bookkeeping; keep held-study review reports."""
    if not valid_run_id(run_id):
        return
    d = runs_root() / run_id
    for name in (INDEX_NAME, DONE_NAME, PENDING_XW):
        (d / name).unlink(missing_ok=True)
    try:
        d.rmdir()            # only if nothing (e.g. a review report) remains
    except OSError:
        pass


def _done_finals(run_id: str) -> set:
    p = runs_root() / run_id / DONE_NAME
    if not p.exists():
        return set()
    return {ln for ln in p.read_text(encoding="utf-8").splitlines() if ln}


def _newest_mtime(d: Path) -> float:
    newest = d.stat().st_mtime
    for p in d.rglob("*"):
        try:
            newest = max(newest, p.stat().st_mtime)
        except OSError:
            pass
    return newest


def _dir_bytes(d: Path) -> int:
    total = 0
    for p in d.rglob("*"):
        try:
            if p.is_file():
                total += p.stat().st_size
        except OSError:
            pass
    return total


def cleanup_stale(days: int = STALE_DAYS, keep=(),
                  now: float | None = None) -> tuple[int, int]:
    """Delete local De-ID in Place run folders untouched for ``days`` days.

    Removes indexes and held-study review reports alike. ``keep`` lists run IDs
    in use. Returns ``(folders removed, bytes freed)``.
    """
    root = paths.data_dir() / DATA_SUBDIR
    if not root.is_dir():
        return 0, 0
    cutoff = (now if now is not None else time.time()) - days * 86400
    removed = freed = 0
    for d in root.iterdir():
        if not d.is_dir() or d.name in keep:
            continue
        try:
            if _newest_mtime(d) >= cutoff:
                continue
            size = _dir_bytes(d)
            shutil.rmtree(d)
            removed += 1
            freed += size
        except OSError as exc:
            log.warning("De-ID in Place cleanup: could not remove a run folder (%s)",
                        type(exc).__name__)
    return removed, freed


def local_usage() -> tuple[int, int]:
    """(run folders, bytes) of local De-ID in Place data."""
    root = paths.data_dir() / DATA_SUBDIR
    if not root.is_dir():
        return 0, 0
    dirs = [d for d in root.iterdir() if d.is_dir()]
    return len(dirs), sum(_dir_bytes(d) for d in dirs)


def clear_local(keep=()) -> tuple[int, int]:
    """Delete every local De-ID in Place run folder except ``keep``."""
    return cleanup_stale(days=0, keep=keep, now=time.time() + 1)


# --------------------------------------------------------------------------
# Listing + header index
# --------------------------------------------------------------------------
def list_folder(folder: Path) -> tuple[list[str], list[str]]:
    """Relative paths of candidate files (no file opened), plus stray temp
    files from an interrupted study."""
    folder = Path(folder)
    rels: list[str] = []
    tmps: list[str] = []
    for root, dirs, files in os.walk(folder):
        dirs[:] = sorted(d for d in dirs if d != WORK_DIR)
        rel_root = os.path.relpath(root, folder)
        for name in sorted(files):
            if name.startswith(Path(LOG_NAME).stem):
                continue
            rel = name if rel_root == "." else os.path.join(rel_root, name)
            low = name.lower()
            if low.endswith(TMP_SUFFIX):
                tmps.append(rel)
            elif not low.endswith(_SKIP_EXTS):
                rels.append(rel)
    return rels, tmps


def _read_header(path: str):
    """(is_dicom, StudyInstanceUID, PatientID, StudyDate) - header-only."""
    try:
        with open(path, "rb") as fh:
            fh.seek(128)
            if fh.read(4) != b"DICM":
                return False, "", "", ""
            fh.seek(0)
            ds = dcmread(fh, stop_before_pixels=True,
                         specific_tags=["StudyInstanceUID", "PatientID",
                                        "StudyDate"])
            return (True, _s(ds, "StudyInstanceUID"), _s(ds, "PatientID"),
                    _s(ds, "StudyDate"))
    except Exception:  # noqa: BLE001 - unreadable header: let the study fail
        return True, "", "", ""


def _read_study_uid(path: str):
    """(is_dicom, StudyInstanceUID) from a header-only read of ``path``."""
    is_dcm, suid, _pid, _sd = _read_header(path)
    return is_dcm, suid


def index_files(folder: Path, rels: list[str],
                on_progress: Callable[[int], None] | None = None,
                control: RunControl | None = None,
                earliest: dict | None = None):
    """Header-read ``rels`` and group them into studies.

    Returns ``(studies, ignored)``: studies sorted by first path (unnumbered),
    and the non-DICOM files (so a resume need not look at them again). When
    ``earliest`` is given it is filled with PatientID -> earliest StudyDate
    (in memory only; seeds the "day 0" date mode).
    """
    from .dates import parse_da
    folder = Path(folder)
    groups: dict[str, Study] = {}
    ignored: list[str] = []
    for n, rel in enumerate(rels, 1):
        is_dcm, suid, pid, sdate = _read_header(str(folder / rel))
        if earliest is not None and pid:
            d = parse_da(sdate)
            if d and (pid not in earliest or d < earliest[pid]):
                earliest[pid] = d
        if not is_dcm:
            ignored.append(rel)
        else:
            raw = suid or f"nouid:{os.path.dirname(rel)}"
            st = groups.get(raw)
            if st is None:
                st = groups[raw] = Study(hash_key(raw), uid=suid)
            st.files.append(rel)
        if on_progress and n % 500 == 0:
            on_progress(n)
        if control is not None and n % 200 == 0:
            control.checkpoint()
    if on_progress:
        on_progress(len(rels))
    return sorted(groups.values(), key=lambda s: s.files[0]), ignored


def index_folder(folder: Path, on_progress=None, control=None):
    """Convenience: list + header-index a whole folder -> (studies, tmps)."""
    rels, tmps = list_folder(folder)
    studies, _ = index_files(folder, rels, on_progress, control)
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


def _finish_commit(folder: Path, manifest: dict, rlog: OnDiskLog,
                   replay: bool = False) -> None:
    _apply_commit(folder, manifest)
    run_id = manifest.get("run_id", "")
    local = run_dir(run_id) if valid_run_id(run_id) else None
    if local is not None:
        finals = [op["final"] for op in manifest["ops"]
                  if op["op"] == "replace" and op["final"] != op["src"]]
        if finals:
            with open(local / DONE_NAME, "a", encoding="utf-8") as fh:
                fh.write("\n".join(finals) + "\n")
    # Only a crash replay can have logged this study already; the normal path
    # skips the check (re-reading the log per study is quadratic on big runs).
    if not replay or manifest["log"]["key"] not in read_log(folder).completed_keys:
        rlog.append("study_complete", **manifest["log"])
    pending = local / PENDING_XW if local is not None else None
    if pending is not None and pending.exists():
        try:
            data = json.loads(pending.read_text(encoding="utf-8"))
            if data.get("crosswalk_path") and data.get("row"):
                _append_crosswalk(Path(data["crosswalk_path"]), data["row"])
        except (OSError, ValueError) as exc:
            log.warning("De-ID in Place: could not append crosswalk row: %s", exc)
        pending.unlink(missing_ok=True)
    _manifest_path(folder).unlink(missing_ok=True)


def recover(folder: Path) -> bool:
    """Finish an interrupted commit, if any. Returns True when one was found."""
    folder = Path(folder)
    mp = _manifest_path(folder)
    if not mp.exists():
        return False
    manifest = json.loads(mp.read_text(encoding="utf-8"))
    _finish_commit(folder, manifest, OnDiskLog(folder), replay=True)
    log.info("De-ID in Place: finished an interrupted study commit.")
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
# Planning: resume from the saved index, or (re)build it
# --------------------------------------------------------------------------
def _plan_from_index(folder: Path, state: LogState, rels: list[str],
                     res: OnDiskResult, emit: OnEvent,
                     ctl: RunControl, earliest: dict | None = None
                     ) -> list[Study] | None:
    """Studies for ``state.run_id`` from its saved index, or ``None`` (with
    ``res.index_note`` set) when the index is missing or doesn't match."""
    run_id = state.run_id
    idx = load_index(run_id)
    if idx is None:
        res.index_note = ("no saved index for this folder on this computer "
                          "(another computer, or cleaned up)")
        return None
    studies = [Study(s["k"], list(s["f"]), int(s["n"])) for s in idx["studies"]]
    if (idx.get("run_id") != run_id
            or state.run_counts.get(run_id) != (idx.get("files"),
                                                 len(studies))):
        res.index_note = "the saved index doesn't match this folder's log"
        return None
    cur = set(rels)
    for s in studies:
        if s.key not in state.completed_keys and any(
                f not in cur for f in s.files):
            res.index_note = ("files of an unfinished study are missing or "
                              "renamed since the index was made")
            return None

    known = {f for s in studies for f in s.files}
    known |= set(idx.get("ignored", []))
    known |= _done_finals(run_id)
    new = [r for r in rels if r not in known]
    if new:
        res.new_files = len(new)
        found, ignored = index_files(folder, new,
                                     lambda n: emit("index", {"files": n}),
                                     ctl, earliest)
        by_key = {s.key: s for s in studies}
        nxt = max((s.n for s in studies), default=0)
        for s in found:
            if s.uid in state.completed_uids or s.key in state.completed_keys:
                continue          # already-cleaned files that were moved here
            if s.key in by_key:   # more files of a study already in the index
                by_key[s.key].files.extend(s.files)
            else:
                nxt += 1
                s.n = nxt
                studies.append(s)
                by_key[s.key] = s
        save_index(run_id, idx.get("project", ""), studies,
                   list(idx.get("ignored", [])) + ignored)
    else:
        os.utime(run_dir(run_id) / INDEX_NAME)    # mark as in use (cleanup)
    res.used_index = True
    return studies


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


def check_project(folder: Path, project_name: str) -> None:
    """Raise :class:`ProjectMismatch` if the folder's log names another project."""
    st = read_log(folder)
    if st.exists and st.project and project_name and st.project != project_name:
        raise ProjectMismatch(st.project, project_name)


def run_ondisk(folder: str | Path, cfg: ReceiverConfig, *,
                project_name: str = "", pseudonymizer=None, drop_rules=None,
                options: OnDiskOptions | None = None,
                control: RunControl | None = None,
                on_event: OnEvent | None = None,
                checker=None) -> OnDiskResult:
    """De-identify ``folder`` in place, study by study (see module doc).

    ``on_event(kind, info)`` is called from the worker thread with kinds:
    ``index`` (files), ``plan``, ``study_start``, ``file``, ``study_done``,
    ``study_held``, ``streak`` (the run has auto-paused), ``finished``.
    Raises :class:`ProjectMismatch` before touching anything if the folder was
    de-identified on disk with another project. A ``checker``
    (:class:`phicheck.RunCheck`) gets the PHI check of every committed study.
    """
    folder = Path(folder)
    opts = options or OnDiskOptions()
    ctl = control or RunControl()
    emit = on_event or (lambda k, i: None)
    res = OnDiskResult()
    rlog = OnDiskLog(folder)

    check_project(folder, project_name)
    backup = Path(opts.keep_originals) if opts.keep_originals else None
    if backup is not None:
        b, f = backup.resolve(), folder.resolve()
        if b == f or f in b.parents:
            raise ValueError("The keep-originals folder must be outside the "
                             "folder being de-identified.")
        backup.mkdir(parents=True, exist_ok=True)

    # 1) Finish an interrupted commit before anything else looks at the files.
    res.recovered_commit = recover(folder)

    # 2) List the folder (no files opened) and sweep stray temp files from an
    #    interrupted, uncommitted study - its originals were never touched.
    rels, tmps = list_folder(folder)
    for rel in tmps:
        try:
            (folder / rel).unlink()
            res.tmp_swept += 1
        except OSError:
            pass

    # 3) Plan: resume from the saved local index, else (re)build it.
    state = read_log(folder)
    earliest: dict = {}     # PatientID -> first StudyDate (day-0 seeding)
    studies = (_plan_from_index(folder, state, rels, res, emit, ctl, earliest)
               if state.run_id else None)
    if studies is not None:
        run_id = state.run_id
        start_event = "run_resume"
    else:
        if state.run_id:
            discard_index(state.run_id)   # stale / mismatched: don't keep it
        run_id = new_run_id()
        start_event = "run_start"
        found, ignored = index_files(folder, rels,
                                     lambda n: emit("index", {"files": n}),
                                     ctl, earliest)
        studies = []
        for s in found:
            if s.uid in state.completed_uids or s.key in state.completed_keys:
                res.studies_skipped += 1
            else:
                s.n = len(studies) + 1
                studies.append(s)
        save_index(run_id, project_name, studies, ignored)
    res.run_id = run_id

    todo: list[Study] = []
    for st in studies:
        if st.key in state.completed_keys:
            res.studies_skipped += 1
        elif st.key in state.held_keys and not opts.retry_held:
            res.studies_skipped_held += 1
        else:
            todo.append(st)
    res.studies_total = res.studies_skipped + res.studies_skipped_held + len(todo)
    emit("plan", {"studies": res.studies_total, "todo": len(todo),
                  "skipped": res.studies_skipped,
                  "skipped_held": res.studies_skipped_held,
                  "files": sum(len(s.files) for s in todo),
                  "used_index": res.used_index, "note": res.index_note,
                  "new_files": res.new_files})

    tcfg = tag_only_config(cfg)
    proc = Processor(tcfg, pseudonymizer=pseudonymizer)
    if proc._date_mode() == "first_study":
        proc.seed_date_anchors(earliest)
    rules = objectrules.parse_rules(drop_rules)
    inst_rules, series_rules = objectrules.split_by_scope(rules)
    qroot = paths.quarantine_dir() / DATA_SUBDIR / run_id
    if opts.write_crosswalk:
        # One crosswalk per run: resumes append to the same file.
        from ..project import _slug
        res.crosswalk_path = str(
            paths.crosswalks_dir()
            / f"{_slug(project_name or 'ondisk')}_ondisk_{run_id}.csv")
    review = run_dir(run_id) / f"held_{datetime.now():%Y%m%d-%H%M%S}.csv"
    res.review_path = str(review)

    rlog.append(start_event, run_id=run_id, detail=project_name,
                key=profile_fingerprint(cfg),
                files=sum(len(s.files) for s in studies),
                studies=len(studies))
    streak = 0
    try:
        for i, st in enumerate(todo, 1):
            ctl.checkpoint()
            emit("study_start", {"index": i, "total": len(todo),
                                 "files": len(st.files), "n": st.n})
            try:
                info = _do_study(folder, st, run_id, proc, inst_rules,
                                 series_rules, qroot, backup, rlog, res, ctl,
                                 emit, checker)
                streak = 0
                res.studies_done += 1
                emit("study_done", {"index": i, "total": len(todo), **info})
            except _StudyFailed as exc:
                failures = exc.args[0]
                res.studies_held += 1
                streak += 1
                rlog.append("study_held", run_id=run_id, study=st.n,
                            key=st.key, files=len(st.files),
                            failed=len(failures),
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
        rlog.append("run_stopped", run_id=run_id, detail="stopped by user")
    else:
        rlog.append("run_finished", run_id=run_id,
                    detail=f"{res.studies_done} complete, "
                           f"{res.studies_held} held")
        # Every study complete: the index has done its job - delete it (PHI).
        if not res.studies_held and not res.studies_skipped_held:
            discard_index(run_id)
            res.index_deleted = True
    emit("finished", {"stopped": res.stopped})
    return res


def _write_review(path: Path, st: Study, failures: list) -> None:
    """Held-study details (relative paths + error) - LOCAL data folder only."""
    new = not path.exists()
    with open(path, "a", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        if new:
            w.writerow(["study", "study_key", "relative_path", "error"])
        for rel, err in failures:
            w.writerow([st.n, st.key, rel, err])


def _do_study(folder: Path, st: Study, run_id: str, proc: Processor,
              inst_rules, series_rules, qroot: Path, backup: Path | None,
              rlog: OnDiskLog, res: OnDiskResult, ctl: RunControl,
              emit: OnEvent, checker=None) -> dict:
    ops: list[dict] = []
    failures: list[tuple[str, str]] = []
    taken: set[str] = set()
    new_study_uid = ""
    xrow: dict = {}
    counts = {"cleaned": 0, "dropped": 0, "quarantined": 0, "renamed": 0}
    checks: list = []        # PHI check per file, recorded once committed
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
                original = (checker.capture(ds) if checker is not None
                            else None)
                proc.process(ds)
                final = _unique(_final_name(src, o["SOPInstanceUID"],
                                            _s(ds, "SOPInstanceUID")),
                                src, taken)
                taken.add(str(final))
                if final != src:
                    counts["renamed"] += 1
                tmp = src.with_name(src.name + TMP_SUFFIX)
                ds.save_as(str(tmp), enforce_file_format=True)
                if checker is not None:
                    checks.append(checker.evaluate(os.path.relpath(
                        final, folder).replace(os.sep, "/"), original, ds))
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
                log.warning("De-ID in Place: file failed (%s)", type(exc).__name__)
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

    log_row = {"run_id": run_id, "study": st.n, "study_uid": new_study_uid,
               "key": st.key, "files": len(st.files), "failed": 0, **counts}
    manifest = {"run_id": run_id, "ops": ops, "log": log_row}
    if xrow and res.crosswalk_path:
        _fsync_write(run_dir(run_id) / PENDING_XW,
                     json.dumps({"crosswalk_path": res.crosswalk_path,
                                 "row": xrow}))
    (folder / WORK_DIR).mkdir(exist_ok=True)
    _fsync_write(_manifest_path(folder), json.dumps(manifest))
    _finish_commit(folder, manifest, rlog)
    if checker is not None:
        checker.record(checks)    # a held study was never committed

    res.files_cleaned += counts["cleaned"]
    res.files_dropped += counts["dropped"]
    res.files_quarantined += counts["quarantined"]
    res.files_renamed += counts["renamed"]
    return {"files": len(st.files), **counts}
