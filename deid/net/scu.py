"""DICOM SCU operations used by De-ID: C-ECHO, C-STORE (export), and
C-FIND / C-GET / C-MOVE (Q/R De-ID).

Lean subset of the DICOM Toolkit's SCU: enough to test a destination, to
C-STORE de-identified output to a research PACS/VNA, and to query and retrieve
studies from a source archive. Synchronous; run on a worker thread by the
caller.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

from pydicom import dcmread
from pydicom.dataset import Dataset
from pydicom.uid import generate_uid
from pynetdicom import ALL_TRANSFER_SYNTAXES, AE, build_role, evt
from pynetdicom.presentation import (StoragePresentationContexts,
                                     VerificationPresentationContexts,
                                     build_context)
from pynetdicom.sop_class import (
    PatientRootQueryRetrieveInformationModelFind,
    PatientRootQueryRetrieveInformationModelGet,
    PatientRootQueryRetrieveInformationModelMove,
    StudyRootQueryRetrieveInformationModelFind,
    StudyRootQueryRetrieveInformationModelGet,
    StudyRootQueryRetrieveInformationModelMove, register_uid)

from ..logging_setup import get_logger
from ..model import Node

log = get_logger("net.scu")

Progress = Callable[[str], None]
OnFile = Callable[[int, int, Path, bool, str], None]


def _web(node) -> bool:
    return bool(getattr(node, "is_web", False))


def _dw():
    from . import dicomweb
    return dicomweb


def _noop(_: str) -> None:
    pass


@dataclass
class EchoResult:
    success: bool
    message: str


@dataclass
class StoreResult:
    sent: int = 0
    failed: int = 0
    warnings: int = 0
    errors: list = field(default_factory=list)
    cancelled: bool = False         # stopped early; the rest weren't tried

    @property
    def total(self) -> int:
        return self.sent + self.failed


def c_echo(my_aetitle: str, node: Node, timeout: int = 30,
           progress: Progress = _noop, tls_args=None) -> EchoResult:
    if _web(node):
        return _dw().echo(node, timeout=timeout)
    ae = AE(ae_title=node.calling(my_aetitle))
    ae.requested_contexts = VerificationPresentationContexts
    ae.acse_timeout = ae.dimse_timeout = timeout
    assoc = ae.associate(node.host, node.port, ae_title=node.aetitle,
                         tls_args=tls_args)
    if not assoc.is_established:
        return EchoResult(False, "Association rejected / aborted / failed.")
    try:
        status = assoc.send_c_echo()
        if status and status.Status == 0x0000:
            return EchoResult(True, "Success - remote AE responded to C-ECHO.")
        code = f"0x{status.Status:04x}" if status else "no response"
        return EchoResult(False, f"C-ECHO returned status {code}.")
    finally:
        assoc.release()


_STD_STORAGE = {str(cx.abstract_syntax) for cx in StoragePresentationContexts}
_registered_private: set = set()


def _ensure_storage_registered(sop_uid: str) -> None:
    s = str(sop_uid)
    if s in _STD_STORAGE or s in _registered_private:
        return
    _registered_private.add(s)
    try:
        from pynetdicom.service_class import StorageServiceClass
        register_uid(s, f"PrivateStorage{len(_registered_private)}",
                     StorageServiceClass)
    except Exception:  # noqa: BLE001
        pass


def _contexts_for_files(files: list, progress: Progress = _noop) -> list:
    """Presentation contexts for the exact SOP classes + transfer syntaxes in
    the files, topped up with standard storage contexts (128-context cap)."""
    from pydicom.uid import ExplicitVRLittleEndian
    contexts: dict = {}
    for f in files:
        try:
            ds = dcmread(str(f), stop_before_pixels=True, force=True)
            fm = getattr(ds, "file_meta", None)
            sop = getattr(fm, "MediaStorageSOPClassUID", None) if fm else None
            ts = getattr(fm, "TransferSyntaxUID", None) if fm else None
            if not sop:
                sop = getattr(ds, "SOPClassUID", None)
            if not ts:
                ts = ExplicitVRLittleEndian
        except Exception:  # noqa: BLE001
            continue
        if not sop:
            continue
        key = (str(sop), str(ts))
        if key not in contexts and len(contexts) < 128:
            _ensure_storage_registered(sop)
            contexts[key] = build_context(sop, ts)
    ctxs = list(contexts.values())
    covered = {str(k[0]) for k in contexts}
    for cx in StoragePresentationContexts:
        if len(ctxs) >= 128:
            break
        if str(cx.abstract_syntax) not in covered:
            ctxs.append(cx)
            covered.add(str(cx.abstract_syntax))
    return ctxs


def c_store(my_aetitle: str, node: Node, files: Iterable[Path],
            progress: Progress = _noop, timeout: int = 30, tls_args=None,
            on_file: OnFile | None = None,
            should_cancel: Callable[[], bool] | None = None) -> StoreResult:
    """Send DICOM files via C-STORE over one association. ``should_cancel``
    is checked before each file; on cancel the rest are not tried. A
    DICOMweb node is sent to with STOW-RS instead."""
    if _web(node):
        return _dw().store(node, files, timeout=timeout, on_file=on_file,
                           should_cancel=should_cancel)
    files = [Path(f) for f in files]
    result = StoreResult()
    total = len(files)
    if not files:
        result.errors.append("No files selected.")
        return result

    contexts = _contexts_for_files(files, progress)
    if not contexts:
        result.errors.append("No readable DICOM presentation contexts.")
        result.failed = total
        return result

    ae = AE(ae_title=node.calling(my_aetitle))
    ae.requested_contexts = contexts
    ae.acse_timeout = ae.dimse_timeout = ae.network_timeout = timeout
    assoc = ae.associate(node.host, node.port, ae_title=node.aetitle,
                         tls_args=tls_args)
    if not assoc.is_established:
        progress("Association rejected by the peer.")
        for i, f in enumerate(files, 1):
            if on_file:
                on_file(i, total, f, False, "association rejected")
        result.failed = total
        result.errors.append("Association rejected.")
        return result
    try:
        for i, f in enumerate(files, 1):
            if should_cancel and should_cancel():
                result.cancelled = True
                break
            ok, code = False, "error"
            try:
                ds = dcmread(str(f), force=True)
                if "SOPClassUID" not in ds or "SOPInstanceUID" not in ds:
                    raise ValueError("not a DICOM object (missing SOP UID)")
                status = assoc.send_c_store(ds)
                if status and status.Status == 0x0000:
                    ok, code = True, "0x0000"
                elif status and status.Status in (0xB000, 0xB006, 0xB007):
                    ok, code = True, f"0x{status.Status:04x}"
                    result.warnings += 1
                else:
                    code = f"0x{status.Status:04x}" if status else "no-response"
            except Exception as exc:  # noqa: BLE001
                code = str(exc).strip().replace("\n", " ")[:200] or "error"
            if ok:
                result.sent += 1
            else:
                result.failed += 1
                if len(result.errors) < 5000:
                    result.errors.append(f"{f}: {code}")
            if on_file:
                on_file(i, total, f, ok, code)
    finally:
        assoc.release()
    progress(f"Done. Sent {result.sent:,}, failed {result.failed:,}.")
    return result


# ---------------------------------------------------------------------------
# C-FIND
# ---------------------------------------------------------------------------
_FIND_MODELS = {
    "PATIENT": PatientRootQueryRetrieveInformationModelFind,
    "STUDY": StudyRootQueryRetrieveInformationModelFind,
}
_GET_MODELS = {
    "PATIENT": PatientRootQueryRetrieveInformationModelGet,
    "STUDY": StudyRootQueryRetrieveInformationModelGet,
}
_MOVE_MODELS = {
    "PATIENT": PatientRootQueryRetrieveInformationModelMove,
    "STUDY": StudyRootQueryRetrieveInformationModelMove,
}


@dataclass
class FindResult:
    datasets: list = field(default_factory=list)
    message: str = ""
    ok: bool = False          # the query itself completed (even with 0 hits)


def build_query(level: str, **criteria: str) -> Dataset:
    """A C-FIND/C-GET identifier. ``level`` is PATIENT/STUDY/SERIES/IMAGE;
    ``criteria`` are keyword=value pairs ("" = return this attribute)."""
    ds = Dataset()
    ds.QueryRetrieveLevel = level
    for key, value in criteria.items():
        setattr(ds, key, value)
    return ds


def c_find(my_aetitle: str, node: Node, identifier: Dataset,
           model: str = "STUDY", timeout: int = 60,
           progress: Progress = _noop, tls_args=None) -> FindResult:
    if _web(node):                     # QIDO-RS (study level)
        return _dw().find(node, identifier, timeout=timeout)
    result = FindResult()
    find_model = _FIND_MODELS[model.upper()]
    ae = AE(ae_title=node.calling(my_aetitle))
    ae.add_requested_context(find_model)
    ae.acse_timeout = ae.dimse_timeout = ae.network_timeout = timeout
    assoc = ae.associate(node.host, node.port, ae_title=node.aetitle,
                         tls_args=tls_args)
    if not assoc.is_established:
        result.message = "Association rejected / aborted / failed."
        return result
    try:
        for status, ds in assoc.send_c_find(identifier, find_model):
            if not status:
                result.message = "No response (timeout or abort)."
                return result
            if status.Status in (0xFF00, 0xFF01):
                if ds is not None:
                    result.datasets.append(ds)
            elif status.Status == 0x0000:
                result.ok = True
            else:
                result.message = f"C-FIND status 0x{status.Status:04x}"
                return result
        result.message = f"{len(result.datasets)} match(es)."
    finally:
        if assoc.is_established:
            assoc.release()
    return result


# ---------------------------------------------------------------------------
# C-GET (retrieve over the same association)
# ---------------------------------------------------------------------------
@dataclass
class GetResult:
    completed: int = 0
    failed: int = 0
    warning: int = 0
    saved: int = 0
    message: str = ""
    saved_files: list = field(default_factory=list)
    ok: bool = False          # final status was success / warning
    cancelled: bool = False


def c_get(my_aetitle: str, node: Node, identifier: Dataset, out_dir: Path,
          model: str = "STUDY", timeout: int = 300,
          progress: Progress = _noop, tls_args=None, on_object=None,
          should_cancel: Callable[[], bool] | None = None) -> GetResult:
    """Retrieve objects with C-GET, saving them under ``out_dir`` as
    ``<SOPInstanceUID>.dcm`` (written to a temp name, then renamed, so a
    half-received object never looks complete).

    C-GET streams objects back on the same association, so the archive needs
    no route to this machine. Objects are accepted in any transfer syntax
    (compressed ones are kept as sent). ``on_object(saved, remaining)`` runs
    after each object; ``should_cancel()`` aborts the association. A
    DICOMweb node retrieves the study with WADO-RS instead.
    """
    if _web(node):
        uid = str(getattr(identifier, "StudyInstanceUID", "") or "")
        return _dw().retrieve_study(node, uid, out_dir, timeout=timeout,
                                    on_object=on_object,
                                    should_cancel=should_cancel)
    result = GetResult()
    get_model = _GET_MODELS[model.upper()]
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    state = {"remaining": 0}

    def handle_store(event):
        if should_cancel and should_cancel():
            return 0xA700                  # refuse: we're stopping
        try:
            ds = event.dataset
            ds.file_meta = event.file_meta
            uid = str(getattr(ds, "SOPInstanceUID", "") or generate_uid())
            dest = out_dir / f"{uid}.dcm"
            tmp = out_dir / f".{uid}.part"
            ds.save_as(str(tmp), enforce_file_format=True)
            tmp.replace(dest)
        except Exception:  # noqa: BLE001 - tell the archive it failed
            log.exception("C-GET: could not save a received object")
            return 0xA701
        result.saved += 1
        result.saved_files.append(str(dest))
        if on_object:
            on_object(result.saved, state["remaining"])
        return 0x0000

    ae = AE(ae_title=node.calling(my_aetitle))
    ae.add_requested_context(get_model)
    roles = []
    for cx in StoragePresentationContexts[:115]:   # 128-context cap
        ae.add_requested_context(cx.abstract_syntax, ALL_TRANSFER_SYNTAXES)
        roles.append(build_role(cx.abstract_syntax, scp_role=True))
    ae.acse_timeout = ae.dimse_timeout = ae.network_timeout = timeout
    assoc = ae.associate(node.host, node.port, ae_title=node.aetitle,
                         ext_neg=roles, tls_args=tls_args,
                         evt_handlers=[(evt.EVT_C_STORE, handle_store)])
    if not assoc.is_established:
        result.message = "Association rejected / aborted / failed."
        return result
    final = None
    try:
        for status, _ds in assoc.send_c_get(identifier, get_model):
            if should_cancel and should_cancel():
                result.cancelled = True
                assoc.abort()
                result.message = "Cancelled."
                return result
            if not status:
                result.message = "No response (timeout or abort)."
                break
            final = status.Status
            for attr, key in (("NumberOfCompletedSuboperations", "completed"),
                              ("NumberOfFailedSuboperations", "failed"),
                              ("NumberOfWarningSuboperations", "warning")):
                if attr in status:
                    setattr(result, key, int(getattr(status, attr) or 0))
            if "NumberOfRemainingSuboperations" in status:
                state["remaining"] = int(
                    status.NumberOfRemainingSuboperations or 0)
        result.ok = final in (0x0000, 0xB000) and not result.failed
        if not result.message:
            result.message = (f"Saved {result.saved} object(s) (completed "
                              f"{result.completed}, failed {result.failed}).")
    finally:
        if assoc.is_established:
            assoc.release()
    return result


def c_move(my_aetitle: str, node: Node, identifier: Dataset, out_dir: Path,
           receiver, model: str = "STUDY", timeout: int = 300,
           progress: Progress = _noop, tls_args=None, on_object=None,
           should_cancel: Callable[[], bool] | None = None) -> GetResult:
    """Retrieve one study with C-MOVE into ``out_dir``.

    The archive C-STOREs the study to ``receiver`` (a running
    :class:`net.scp.MoveReceiver`), addressed by its AE title, which the
    archive must have registered with this computer's address and port. The
    receiver only accepts the StudyInstanceUID in ``identifier``. Same result
    shape and callbacks as :func:`c_get`.
    """
    result = GetResult()
    move_model = _MOVE_MODELS[model.upper()]
    study = str(getattr(identifier, "StudyInstanceUID", "") or "")
    if not study:
        result.message = "C-MOVE needs a StudyInstanceUID."
        return result
    state = {"remaining": 0}

    def got(n):
        if on_object:
            on_object(n, state["remaining"])

    try:
        rec = receiver.expect(study, out_dir, got)
    except ValueError as exc:
        result.message = str(exc).capitalize() + "."
        return result
    try:
        ae = AE(ae_title=node.calling(my_aetitle))
        ae.add_requested_context(move_model)
        ae.acse_timeout = ae.dimse_timeout = ae.network_timeout = timeout
        assoc = ae.associate(node.host, node.port, ae_title=node.aetitle,
                             tls_args=tls_args)
        if not assoc.is_established:
            result.message = "Association rejected / aborted / failed."
            return result
        final = None
        try:
            for status, _ds in assoc.send_c_move(identifier, receiver.aetitle,
                                                 move_model):
                if should_cancel and should_cancel():
                    result.cancelled = True
                    assoc.abort()
                    result.message = "Cancelled."
                    return result
                if not status:
                    result.message = "No response (timeout or abort)."
                    break
                final = status.Status
                for attr, key in (
                        ("NumberOfCompletedSuboperations", "completed"),
                        ("NumberOfFailedSuboperations", "failed"),
                        ("NumberOfWarningSuboperations", "warning")):
                    if attr in status:
                        setattr(result, key, int(getattr(status, attr) or 0))
                if "NumberOfRemainingSuboperations" in status:
                    state["remaining"] = int(
                        status.NumberOfRemainingSuboperations or 0)
        finally:
            if assoc.is_established:
                assoc.release()
        result.saved = rec["saved"]
        result.saved_files = list(rec["files"])
        if final == 0xA801:
            result.message = (f"The archive does not know the AE title "
                              f"'{receiver.aetitle}' (move destination "
                              "unknown) - ask its administrator to register "
                              "it with this computer's address and port.")
        result.ok = final in (0x0000, 0xB000) and not result.failed
        if not result.message:
            result.message = (f"Saved {result.saved} object(s) (completed "
                              f"{result.completed}, failed {result.failed}).")
    finally:
        receiver.done(study)
    return result
