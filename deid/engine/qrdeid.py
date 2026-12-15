"""Q/R De-ID: work through a master list of accession numbers.

For each eligible row of a CSV/XLSX master list:

1. **Query** the source archive (C-FIND, study level) by accession, plus MRN
   when the row has one. No match → ``not found``. Accession only and the
   matches belong to more than one patient → ``ambiguous``, nothing is pulled
   (add the MRN to the row and run again). Several studies for one patient →
   all are retrieved and the row is flagged ``done - review``.
2. **Name** the study: subject / study IDs and the new MRN, accession and
   patient name come from the project's naming schema (``naming.py``),
   assigned in row order and remembered in the local pseudonym index.
3. **Retrieve** (C-GET) into a staging folder inside the LOCAL data folder.
4. **De-identify** with the project (tags only: no pixel / OCR steps), stamp
   the new identifiers, and move the study into the output folder in one go.
   The staged originals are then deleted.
5. Optionally **send** (C-STORE) the de-identified study to a destination;
   the output copy is kept either way.
6. **Write back** status + new name / MRN / accession into new columns of the
   master list row (existing data is never overwritten).

With the **no-change** profile (``Project.no_change``) steps 2 and 4 are
skipped: no naming schema, no de-identification and no object-type filters;
each retrieved object is copied byte-for-byte into the output folder (as
``<PatientID>/<StudyUID>/<SeriesUID>/<SOPUID>.dcm``) and optionally sent. The
write-back records status / date / note only. Such output holds the original
identifiers - it is a plain bulk retrieve, not a de-identified copy.

Rows already ``done`` are skipped, so a later run only processes new rows
(and, with *retry*, failed / not-found / ambiguous ones). Pause / resume /
stop and a fail-streak auto-pause work through :class:`RunControl`. If the
master file is open in Excel when results are due, they are kept in a local
``pending.json`` and the run pauses until the file can be written.

PHI: the staging folder, pending updates and the re-id crosswalk stay in the
local data folder. Events carry row numbers and NEW identifiers only, so the
UI can show them without mirroring original values to the log.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

from .. import paths
from ..logging_setup import get_logger
from . import masterlist as ml
from . import naming as nm
from .processing import Processor
from .ondisk import RunControl, Stopped

log = get_logger("engine.qrdeid")

# Tags the naming schema owns: taken out of the project's pseudonym / morph
# lists so the stamped values are the only ones written.
STAMPED = {"PatientID": "00100020", "PatientName": "00100010",
           "AccessionNumber": "00080050"}
_FIND_KEYS = ("PatientID", "StudyDate", "StudyInstanceUID",
              "NumberOfStudyRelatedInstances", "ModalitiesInStudy")


# --------------------------------------------------------------------------
# Options / events / result
# --------------------------------------------------------------------------
@dataclass
class QrDeidOptions:
    master_path: str = ""
    sheet: str = ""
    has_header: bool = True        # master list's first row is column names
    accession_col: str = ""
    mrn_col: str = ""
    subject_col: str = ""
    study_col: str = ""
    out_dir: str = ""
    workers: int = 2
    retry_failed: bool = False
    # Excel drops leading zeros (0012345 -> 12345): match all-digit MRNs and
    # accessions ignoring them, and retry a not-found accession as "ends
    # with" (filtered back to a zero-insensitive exact match).
    ignore_leading_zeros: bool = True
    fail_streak_limit: int = 5     # auto-pause after N failed rows in a row
    timeout: int = 60              # C-FIND / association timeout (s)
    get_timeout: int = 300         # C-GET DIMSE timeout (s)
    flush_seconds: float = 3.0     # min gap between master-file writes


@dataclass
class RowEvent:
    """One row finished (safe to show: no original identifiers)."""
    number: int
    status: str
    new_mrn: str = ""
    new_accession: str = ""
    note: str = ""
    objects: int = 0


@dataclass
class QrDeidResult:
    eligible: int = 0
    skipped_done: int = 0
    skipped_failed: int = 0        # failed earlier, not retried
    skipped_blank: int = 0         # no accession
    done: int = 0
    review: int = 0
    failed: int = 0
    not_found: int = 0
    ambiguous: int = 0
    objects: int = 0
    stopped: bool = False
    message: str = ""
    crosswalk_path: str = ""
    pending: int = 0               # results still waiting for the master file


def zero_key(value: str) -> str:
    """``value`` with leading zeros ignored when it is all digits
    (``0012345`` and ``12345`` compare equal); other values unchanged."""
    v = (value or "").strip()
    return (v.lstrip("0") or "0") if v.isdigit() else v


@dataclass
class _Study:
    uid: str
    patient_id: str
    accession: str = ""         # the archive's own accession
    date: str = ""
    expected: int = 0
    assignment: nm.Assignment | None = None


@dataclass
class _Plan:
    row: ml.Row
    accession: str
    mrn: str
    studies: list = field(default_factory=list)
    review: list = field(default_factory=list)     # notes that flag review
    notes: list = field(default_factory=list)      # informational notes
    token: str = ""


# --------------------------------------------------------------------------
# Per-master-file job folder (local data folder)
# --------------------------------------------------------------------------
def job_key(master_path) -> str:
    """Stable, non-identifying folder name for a master file."""
    p = str(Path(master_path).expanduser().resolve()).lower()
    return hashlib.sha1(p.encode("utf-8")).hexdigest()[:16]


def job_dir(master_path) -> Path:
    d = paths.data_dir() / ml.DATA_SUBDIR / job_key(master_path)
    d.mkdir(parents=True, exist_ok=True)
    return d


def save_job_settings(master_path, settings: dict) -> None:
    """Remember the intake form for this master file (local only)."""
    path = job_dir(master_path) / "job.json"
    path.write_text(json.dumps(settings, indent=2), encoding="utf-8")


def load_job_settings(master_path) -> dict:
    path = job_dir(master_path) / "job.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def pending_count(master_path) -> int:
    return len(_load_pending(master_path))


def _pending_path(master_path) -> Path:
    return job_dir(master_path) / "pending.json"


def _load_pending(master_path) -> list:
    try:
        raw = json.loads(_pending_path(master_path).read_text("utf-8"))
        return [ml.RowUpdate(**d) for d in raw]
    except (OSError, ValueError, TypeError):
        return []


def _save_pending(master_path, updates: list) -> None:
    path = _pending_path(master_path)
    if not updates:
        path.unlink(missing_ok=True)
        return
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps([asdict(u) for u in updates]), "utf-8")
    tmp.replace(path)


# --------------------------------------------------------------------------
# Row selection
# --------------------------------------------------------------------------
def select_rows(master: ml.MasterList, opts: QrDeidOptions,
                result: QrDeidResult | None = None) -> list:
    """Rows this run should process, in file order."""
    res = result or QrDeidResult()
    out = []
    for row in master.rows:
        acc = row.get(opts.accession_col).strip()
        status = row.get(ml.COL_STATUS).strip().lower()
        if not acc:
            res.skipped_blank += 1
            continue
        if status in ml.DONE_STATUSES:
            res.skipped_done += 1
            continue
        if status == ml.AMBIGUOUS and opts.mrn_col and \
                row.get(opts.mrn_col).strip():
            out.append(row)                # the MRN was added: try again
            continue
        if status and not opts.retry_failed:
            res.skipped_failed += 1
            continue
        out.append(row)
    res.eligible = len(out)
    return out


# --------------------------------------------------------------------------
# De-identification with the schema's identifiers stamped in
# --------------------------------------------------------------------------
class _StampingProcessor(Processor):
    """Runs the project, then writes the naming schema's identifiers."""

    stamp: dict = {}

    def process(self, ds):
        super().process(ds)
        for kw, value in (self.stamp or {}).items():
            setattr(ds, kw, value)                 # top level: always
            for item in self._iter_datasets(ds):
                if item is not ds and kw in item:
                    setattr(item, kw, value)
        return ds


def workflow_project(project):
    """A copy of ``project`` for this workflow: the naming schema owns the
    stamped tags, and no pixel steps run."""
    from ..project import Project
    p = Project.from_dict(project.to_dict())
    p.pseudonym_tags = [t for t in (p.pseudonym_tags or [])
                        if t not in STAMPED]
    hexes = set(STAMPED.values())
    p.morph_target_tags = [t for t in (p.morph_target_tags or [])
                           if str(t).upper().replace(",", "") not in hexes]
    if not p.morph_target_tags:
        p.morph_enabled = False
    p.ocr_enabled = False
    p.pixel_regions_enabled = False
    p.remove_image_top = p.remove_image_left = 0
    return p


# --------------------------------------------------------------------------
# The run
# --------------------------------------------------------------------------
def move_receiver_for(settings, source):
    """The C-MOVE listener for a Q/R run from ``source``, or None when it
    retrieves with C-GET. Same AE title / port as the inbox (Settings >
    Receiver); callers are limited to the allowlist (plus the archive's own
    AE title) when one is set."""
    if getattr(source, "retrieve", "get") != "move" or \
            getattr(source, "is_web", False):
        return None
    from ..net.scp import MoveReceiver
    allowed = list(settings.receiver_allowed_aets or [])
    if allowed and source.aetitle and source.aetitle not in allowed:
        allowed.append(source.aetitle)
    return MoveReceiver(settings.receiver_aetitle or "DEID_SCP",
                        settings.receiver_port,
                        bind_host=settings.move_bind_host or "0.0.0.0",
                        allowed_aets=allowed)


class QrDeidRun:
    """One pass over a master list. ``run()`` blocks; call it on a thread."""

    def __init__(self, opts: QrDeidOptions, project, source, *, my_aetitle: str,
                 index, dest=None, control: RunControl | None = None,
                 on_row: Callable[[RowEvent], None] | None = None,
                 on_status: Callable[[str], None] | None = None,
                 on_progress: Callable[[dict], None] | None = None,
                 scu_module=None, move_receiver=None):
        from ..net import scu as _scu
        self.opts = opts
        self.passthrough = bool(getattr(project, "no_change", False))
        self.project = workflow_project(project)
        self.schema = nm.NamingSchema.from_dict(project.naming)
        self.source, self.dest = source, dest
        self.my_ae = my_aetitle
        self.index = index
        self.ctl = control or RunControl()
        self.on_row = on_row or (lambda e: None)
        self.on_status = on_status or (lambda s: None)
        self.on_progress = on_progress or (lambda d: None)
        self.scu = scu_module or _scu
        # C-MOVE sources: the archive sends each study to this listener
        # (net.scp.MoveReceiver), started for the run if it isn't already.
        self.move_receiver = move_receiver
        self.result = QrDeidResult()
        self._lock = threading.Lock()          # result counters, crosswalk
        self._io_lock = threading.Lock()       # master file + pending.json
        self._pending: list = []
        self._last_flush = 0.0
        self._streak = 0
        self._crosswalk: list = []
        self._active: dict = {}                # token -> phase text
        self._local = threading.local()
        self._seq = 0
        self.assigner = nm.NamingAssigner(index, project.name, self.schema)
        self.pseudonymizer = (None if self.passthrough
                              else self._pseudonymizer())
        self.drop_rules = ([] if self.passthrough
                           else self.project.effective_drop_rules())
        # PHI check of every published object (the naming schema owns the
        # patient ID / name / accession). None for the no-change profile.
        from .phicheck import RunCheck
        self.checker = (None if self.passthrough
                        else RunCheck(self.project, naming_owned=True))
        self.qroot = paths.quarantine_dir() / _slug(project.name)
        self.staging = job_dir(opts.master_path) / "staging"
        self.partial = Path(opts.out_dir) / ".deid-partial"

    # -- setup -------------------------------------------------------------
    def _pseudonymizer(self):
        """Always present: it persists UID maps (a retried study keeps its
        UIDs, so it overwrites rather than duplicates) and day-0 anchors."""
        from .pseudonyms import ProjectPseudonymizer
        p = self.project
        return ProjectPseudonymizer(
            self.index, p.name, p.pseudonym_tags if p.pseudonymize else [],
            mode=p.pseudonym_mode or "sequential", prefix=p.pseudonym_prefix,
            separator=p.pseudonym_separator or "_",
            pad=int(p.pseudonym_pad or 0))

    def _processor(self) -> _StampingProcessor:
        proc = getattr(self._local, "proc", None)
        if proc is None:
            proc = _StampingProcessor(self.project.to_receiver_config(),
                                      pseudonymizer=self.pseudonymizer)
            self._local.proc = proc
        return proc

    def _tls(self, node):
        from ..net.tls import client_tls_args
        return client_tls_args(node)

    # -- progress ----------------------------------------------------------
    def _phase(self, token: str, text: str | None) -> None:
        with self._lock:
            if text is None:
                self._active.pop(token, None)
            else:
                self._active[token] = text
        self._progress()

    def _progress(self) -> None:
        with self._lock:
            snap = asdict(self.result)
            snap["active"] = list(self._active.values())
            snap["paused"] = self.ctl.paused
        self.on_progress(snap)

    # -- master file write-back ---------------------------------------------
    def _queue_update(self, upd: ml.RowUpdate) -> None:
        with self._io_lock:
            self._pending.append(upd)
            _save_pending(self.opts.master_path, self._pending)
        self._flush()

    def _flush(self, force: bool = False) -> bool:
        """Write pending results. False when the file is locked (the run is
        then paused and the results kept in pending.json)."""
        with self._io_lock:
            if not self._pending:
                return True
            if not force and \
                    time.monotonic() - self._last_flush < self.opts.flush_seconds:
                return True
            batch = list(self._pending)
            try:
                missing = ml.write_updates(
                    self.opts.master_path, batch,
                    accession_col=self.opts.accession_col,
                    mrn_col=self.opts.mrn_col, sheet=self.opts.sheet,
                    has_header=self.opts.has_header)
            except ml.MasterFileLocked:
                self.ctl.pause()
                self.on_status("The master file is open in another program. "
                               "Close it, then press Resume — results are "
                               "kept until then.")
                return False
            except Exception as exc:  # noqa: BLE001 - keep results, pause
                log.warning("Master list write failed: %s", type(exc).__name__)
                self.ctl.pause()
                self.on_status(f"Could not update the master file "
                               f"({type(exc).__name__}). Results are kept; "
                               f"fix the file and press Resume.")
                return False
            self._last_flush = time.monotonic()
            self._pending = self._pending[len(batch):]
            _save_pending(self.opts.master_path, self._pending)
            if missing:
                self.on_status(f"{len(missing)} result(s) could not be "
                               "matched to a row (was the row deleted?).")
            return True

    def _checkpoint(self) -> None:
        """Pause/stop point; retries a blocked master-file write on resume."""
        while True:
            self.ctl.checkpoint()
            if self._flush(force=True):
                return

    # -- recording ---------------------------------------------------------
    def _record(self, plan: _Plan, status: str, note: str = "",
                objects: int = 0) -> None:
        studies = [s for s in plan.studies if s.assignment]
        names = _uniq(s.assignment.patient_name for s in studies)
        mrns = _uniq(s.assignment.patient_id for s in studies)
        accs = _uniq(s.assignment.accession for s in studies)
        done = status in ml.DONE_STATUSES
        upd = ml.RowUpdate(
            number=plan.row.number, accession=plan.accession, mrn=plan.mrn,
            status=status,
            new_name="; ".join(names) if done else "",
            new_mrn="; ".join(mrns) if done else "",
            new_accession="; ".join(accs) if done else "",
            note=note, date=datetime.now().isoformat(timespec="seconds"))
        with self._lock:
            r = self.result
            if status == ml.DONE:
                r.done += 1
            elif status == ml.DONE_REVIEW:
                r.review += 1
            elif status == ml.NOT_FOUND:
                r.not_found += 1
            elif status == ml.AMBIGUOUS:
                r.ambiguous += 1
            else:
                r.failed += 1
            r.objects += objects
            if status == ml.FAILED:
                self._streak += 1
                tripped = (self.opts.fail_streak_limit > 0
                           and self._streak >= self.opts.fail_streak_limit)
                if tripped:
                    self._streak = 0
            else:
                tripped = False
                if done:
                    self._streak = 0
        self._queue_update(upd)
        self.on_row(RowEvent(plan.row.number, status, upd.new_mrn,
                             upd.new_accession, note, objects))
        if tripped:
            self.ctl.pause()
            self.on_status(f"Paused after {self.opts.fail_streak_limit} "
                           "failed rows in a row — check the archive "
                           "connection, then Resume.")
        self._progress()

    # -- step 1+2: query and name (dispatcher thread, row order) ------------
    def _plan(self, row: ml.Row) -> tuple[_Plan, str, str]:
        """``(plan, terminal_status, note)``; terminal_status "" = retrieve."""
        o = self.opts
        acc = row.get(o.accession_col).strip()
        mrn = row.get(o.mrn_col).strip() if o.mrn_col else ""
        plan = _Plan(row, acc, mrn)
        zeros = o.ignore_leading_zeros
        same = zero_key if zeros else (lambda v: (v or "").strip())

        def find(acc_query: str):
            # With zeros ignored the MRN is checked here, not in the query:
            # the archive may hold it with zeros the file lost (any width).
            ident = self.scu.build_query(
                "STUDY", AccessionNumber=acc_query,
                PatientID="" if zeros else mrn,
                **{k: "" for k in _FIND_KEYS if k != "PatientID"})
            res = self.scu.c_find(self.my_ae, self.source, ident,
                                  timeout=o.timeout,
                                  tls_args=self._tls(self.source))
            if not res.ok:
                return None, res.message
            found: dict = {}
            for ds in res.datasets:
                uid = str(getattr(ds, "StudyInstanceUID", "") or "").strip()
                pid = str(getattr(ds, "PatientID", "") or "").strip()
                got_acc = str(getattr(ds, "AccessionNumber", "") or "").strip()
                if not uid or (got_acc and same(got_acc) != same(acc)):
                    continue               # archive matched loosely: ignore
                if mrn and pid and same(pid) != same(mrn):
                    continue
                try:
                    n = int(getattr(ds, "NumberOfStudyRelatedInstances", 0)
                            or 0)
                except (TypeError, ValueError):
                    n = 0
                found.setdefault(uid, _Study(
                    uid, pid or mrn, got_acc or acc,
                    str(getattr(ds, "StudyDate", "") or ""), n))
            return found, ""

        studies, err = find(acc)
        if studies is None:
            return plan, ml.FAILED, f"query failed: {err}"
        if not studies and zeros and acc.isdigit():
            # Excel may have dropped the accession's leading zeros: ask for
            # accessions ending in these digits; find() keeps only those
            # equal once leading zeros are ignored (never 9912345 for 12345).
            studies, err = find("*" + zero_key(acc))
            if studies is None:
                return plan, ml.FAILED, f"query failed: {err}"
            if studies:
                plan.notes.append("accession matched ignoring leading zeros")
        if not studies:
            return plan, ml.NOT_FOUND, "no study with this accession" + (
                " and MRN" if mrn else "") + " on the archive"
        patients = {s.patient_id for s in studies.values()}
        if not mrn and len(patients) > 1:
            return plan, ml.AMBIGUOUS, (
                f"{len(patients)} different patients have this accession; "
                "add the MRN to the row and run again")
        plan.studies = sorted(studies.values(), key=lambda s: (s.date, s.uid))
        if len(plan.studies) > 1:
            plan.review.append(f"{len(plan.studies)} studies matched; "
                               "all retrieved")
        if self.passthrough:
            return plan, "", ""            # no naming: copied unchanged
        subj = row.get(o.subject_col).strip() if o.subject_col else ""
        stud = row.get(o.study_col).strip() if o.study_col else ""
        for i, st in enumerate(plan.studies):
            # Keyed on the archive's accession, so fixing the zeros in the
            # file later doesn't make this a new study.
            st_acc = st.accession or acc
            key = st_acc if len(plan.studies) == 1 else f"{st_acc}|{st.uid}"
            a = self.assigner.assign(st.patient_id, key, subject=subj,
                                     study=stud if i == 0 else "")
            if not a.ok:
                return plan, ml.FAILED, f"naming: {a.problem}"
            if a.warning:
                plan.review.append(a.warning)
            st.assignment = a
        return plan, "", ""

    # -- steps 3-5: retrieve, de-identify, send (worker threads) -------------
    def _work(self, plan: _Plan) -> None:
        token = plan.token
        objects, notes = 0, list(plan.review)
        try:
            for n, st in enumerate(plan.studies, 1):
                if self.ctl.stopped:
                    raise Stopped()
                got, note = self._one_study(plan, st, n)
                objects += got
                if note:
                    notes.append(note)
        except Stopped:
            self._phase(token, None)
            return                         # row left unmarked: redone later
        except _RowFailed as exc:
            self._phase(token, None)
            self._record(plan, ml.FAILED, str(exc), objects)
            return
        except Exception as exc:  # noqa: BLE001 - never kill the pool
            log.exception("Q/R De-ID row failed")
            self._phase(token, None)
            self._record(plan, ml.FAILED, f"error: {type(exc).__name__}",
                         objects)
            return
        self._phase(token, None)
        status = ml.DONE_REVIEW if notes else ml.DONE
        summary = f"{objects} object(s)"
        self._record(plan, status, "; ".join([summary] + plan.notes + notes),
                     objects)

    def _one_study(self, plan: _Plan, st: _Study, n: int) -> tuple[int, str]:
        from . import fileproc
        token = plan.token
        label = f"row {plan.row.number}"
        stage = self.staging / f"{token}-{n}"
        partial = self.partial / f"{token}-{n}"
        for d in (stage, partial):
            shutil.rmtree(d, ignore_errors=True)
        note = ""
        try:
            # 3. retrieve
            self._phase(token, f"{label}: retrieving")

            def on_obj(saved, remaining):
                self._phase(token, f"{label}: retrieving ({saved} received)")

            got = None
            for attempt in (1, 2):
                got = self._retrieve(st.uid, stage, on_obj)
                if got.cancelled or self.ctl.stopped:
                    raise Stopped()
                if got.ok and got.saved:
                    break
                shutil.rmtree(stage, ignore_errors=True)
            if not got.saved:
                raise _RowFailed(f"retrieve failed: {got.message}")
            if not got.ok:
                raise _RowFailed(f"retrieve incomplete ({got.saved} received,"
                                 f" {got.failed} failed)")
            if st.expected and got.saved < st.expected:
                note = (f"archive listed {st.expected} objects, "
                        f"{got.saved} received")

            if self.passthrough:
                # 4'. no-change profile: copy as retrieved, then publish
                self._phase(token, f"{label}: copying {got.saved} object(s)")
                copied, bad = _copy_unchanged(sorted(stage.glob("*.dcm")),
                                              partial)
                if self.ctl.stopped:
                    raise Stopped()
                if bad:
                    raise _RowFailed(f"{bad} object(s) could not be copied")
                written = _publish(partial, Path(self.opts.out_dir), copied)
                self._send(token, label, written)
                return len(written), note

            # 4. de-identify (tags only) into a partial folder, then publish
            self._phase(token, f"{label}: de-identifying {got.saved} object(s)")
            proc = self._processor()
            a = st.assignment
            proc.stamp = {"PatientID": a.patient_id,
                          "PatientName": a.patient_name,
                          "AccessionNumber": a.accession}
            files = sorted(stage.glob("*.dcm"))
            pending = self.checker.pending() if self.checker else None
            res = fileproc.deidentify_files(
                files, partial, proc.cfg, lambda *a: None,
                should_cancel=lambda: self.ctl.stopped, processor=proc,
                drop_rules=self.drop_rules, quarantine_root=self.qroot,
                checker=pending)
            if self.ctl.stopped:
                raise Stopped()
            if res["failed"]:
                raise _RowFailed(f"{res['failed']} object(s) failed "
                                 "de-identification")
            written = _publish(partial, Path(self.opts.out_dir),
                               res["written"])
            if pending is not None:
                self.checker.record(pending.entries)
            with self._lock:
                self._crosswalk.extend(res.get("crosswalk") or [])
            removed = res["dropped"] + res["quarantined"]
            if removed:
                note = "; ".join(x for x in (
                    note, f"{removed} object(s) removed by profile filters")
                    if x)
            if not written:
                note = "; ".join(x for x in (
                    note, "nothing left to write after filters") if x)

            # 5. send
            self._send(token, label, written)
            return len(written), note
        finally:
            shutil.rmtree(stage, ignore_errors=True)    # staged originals
            shutil.rmtree(partial, ignore_errors=True)

    def _send(self, token: str, label: str, written: list) -> None:
        if self.dest is None or not written:
            return
        self._phase(token, f"{label}: sending {len(written)} object(s)")
        sent = self.scu.c_store(self.my_ae, self.dest, written,
                                timeout=self.opts.timeout,
                                tls_args=self._tls(self.dest))
        if sent.failed:
            what = "copy" if self.passthrough else "de-identified copy"
            raise _RowFailed(f"send failed ({sent.failed} of {sent.total}); "
                             f"the {what} is in the output folder")

    @property
    def uses_move(self) -> bool:
        return (getattr(self.source, "retrieve", "get") == "move"
                and not getattr(self.source, "is_web", False))

    def _retrieve(self, uid: str, stage: Path, on_obj):
        """C-GET, or C-MOVE to :attr:`move_receiver`, one study into
        ``stage``."""
        query = self.scu.build_query("STUDY", StudyInstanceUID=uid)
        common = dict(timeout=self.opts.get_timeout,
                      tls_args=self._tls(self.source), on_object=on_obj,
                      should_cancel=lambda: self.ctl.stopped)
        if self.uses_move:
            return self.scu.c_move(self.my_ae, self.source, query, stage,
                                   self.move_receiver, **common)
        return self.scu.c_get(self.my_ae, self.source, query, stage, **common)

    def _start_receiver(self) -> tuple[bool, str]:
        """For a C-MOVE source, make sure the receiver is listening.
        Returns (started_here, error)."""
        if not self.uses_move:
            return False, ""
        rcv = self.move_receiver
        if rcv is None:
            return False, ("This archive retrieves with C-MOVE but no "
                           "receiver is set up.")
        if rcv.listening:
            return False, ""
        try:
            rcv.start()
        except OSError:
            return False, (f"Could not listen on port {rcv.port} for C-MOVE "
                           "- is Receive & De-ID (or another DICOM listener) "
                           "using it? Stop it or change the receiver port in "
                           "Settings.")
        return True, ""

    # -- main loop -----------------------------------------------------------
    def run(self) -> QrDeidResult:
        o, r = self.opts, self.result
        problems = [] if self.passthrough else self.schema.problems()
        if problems:
            r.message = "Naming schema: " + " ".join(problems)
            return r
        started, err = self._start_receiver()
        if err:
            r.message = err
            return r
        try:
            return self._run(o, r)
        finally:
            if started:
                self.move_receiver.stop()

    def _run(self, o, r) -> QrDeidResult:
        shutil.rmtree(self.staging, ignore_errors=True)   # crash leftovers
        shutil.rmtree(self.partial, ignore_errors=True)
        # Results left over from a run that couldn't write them.
        self._pending = _load_pending(o.master_path)
        if self._pending and not self._flush(force=True):
            self.ctl.resume()
            r.message = ("The master file is open in another program — close "
                         "it and start again.")
            r.pending = len(self._pending)
            return r
        try:
            ml.backup(o.master_path)
            master = ml.load(o.master_path, o.sheet, o.has_header)
        except ml.MasterFileLocked:
            r.message = "The master file is locked — close it and try again."
            return r
        rows = select_rows(master, o, r)
        self.on_status(f"{len(rows)} row(s) to process "
                       f"({r.skipped_done} already done).")
        self._progress()
        workers = max(1, int(o.workers or 1))
        slots = threading.BoundedSemaphore(workers)
        pool = ThreadPoolExecutor(max_workers=workers,
                                  thread_name_prefix="qrdeid")
        try:
            for row in rows:
                self._checkpoint()
                self._seq += 1
                plan, status, note = self._plan(row)
                plan.token = f"{self._seq:06d}"
                if status:
                    self._record(plan, status, note)
                    continue
                while not slots.acquire(timeout=0.2):
                    if self.ctl.stopped:
                        raise Stopped()
                self._phase(plan.token, f"row {row.number}: queued")

                def task(p=plan):
                    try:
                        self._work(p)
                    finally:
                        slots.release()
                pool.submit(task)
        except Stopped:
            r.stopped = True
        finally:
            pool.shutdown(wait=True)
            if self.ctl.stopped:
                r.stopped = True
            self.ctl.resume()
            self._flush(force=True)
            with self._io_lock:
                r.pending = len(self._pending)
            self._write_crosswalk()
            shutil.rmtree(self.partial, ignore_errors=True)
        r.message = ("Stopped." if r.stopped else "Finished.") + (
            f" {r.pending} result(s) still waiting for the master file."
            if r.pending else "")
        self._progress()
        return r

    def _write_crosswalk(self) -> None:
        if not self._crosswalk:
            return
        from .. import crosswalk
        path = crosswalk.default_path(self.project.name)
        try:
            crosswalk.write_crosswalk_csv(self._crosswalk, path)
            self.result.crosswalk_path = str(path)
        except OSError as exc:
            log.warning("Could not write the crosswalk: %s",
                        type(exc).__name__)


class _RowFailed(Exception):
    pass


def _copy_unchanged(files, partial: Path) -> tuple[list, int]:
    """Copy retrieved objects byte-for-byte into ``partial``, laid out like
    de-identified output (patient / study / series / SOP). ``(written, failed)``.
    """
    import pydicom
    from .fileproc import _out_relpath, unique_relpath
    written, failed = [], 0
    taken: set = set()
    for src in files:
        try:
            ds = pydicom.dcmread(str(src), stop_before_pixels=True,
                                 force=True)
            dest = partial / unique_relpath(_out_relpath(ds, Path(src)),
                                            taken)[0]
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dest)
            written.append(str(dest))
        except Exception:  # noqa: BLE001 - counted; no values logged
            failed += 1
    return written, failed


def _publish(partial: Path, out: Path, written: list) -> list:
    """Move a de-identified study from the partial folder into ``out``."""
    final = []
    for f in written:
        src = Path(f)
        rel = src.relative_to(partial)
        dest = out / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        src.replace(dest)
        final.append(str(dest))
    return final


def _uniq(values) -> list:
    out = []
    for v in values:
        if v and v not in out:
            out.append(v)
    return out


def _slug(name: str) -> str:
    import re
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name or "project").strip("_") \
        or "project"
