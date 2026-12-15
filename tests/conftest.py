"""Shared pytest fixtures: synthetic DICOM builders.

Everything here is synthetic - no patient data, no network beyond localhost.
A throwaway Storage SCP helper is added in the receive/export phase.
"""

from __future__ import annotations

import contextlib

import pytest
from pydicom.dataset import Dataset, FileMetaDataset
from pydicom.uid import generate_uid, ExplicitVRLittleEndian, CTImageStorage


def _item(**kw) -> Dataset:
    d = Dataset()
    for k, v in kw.items():
        setattr(d, k, v)
    return d


def make_ct(sop_instance=None, **over) -> Dataset:
    """A minimal valid single-frame CT image dataset (uncompressed)."""
    ds = Dataset()
    ds.PatientName = over.get("PatientName", "DOE^JANE")
    ds.PatientID = over.get("PatientID", "MRN1")
    ds.PatientBirthDate = over.get("PatientBirthDate", "19800101")
    ds.PatientSex = over.get("PatientSex", "F")
    ds.StudyInstanceUID = over.get("StudyInstanceUID", generate_uid())
    ds.SeriesInstanceUID = over.get("SeriesInstanceUID", generate_uid())
    ds.StudyDate = over.get("StudyDate", "20200101")
    ds.AccessionNumber = over.get("AccessionNumber", "ACC1")
    ds.Modality = over.get("Modality", "CT")
    ds.SOPClassUID = over.get("SOPClassUID", CTImageStorage)
    ds.SOPInstanceUID = sop_instance or generate_uid()
    ds.Rows = 4
    ds.Columns = 4
    ds.BitsAllocated = 16
    ds.BitsStored = 16
    ds.HighBit = 15
    ds.PixelRepresentation = 0
    ds.SamplesPerPixel = 1
    ds.PhotometricInterpretation = "MONOCHROME2"
    ds.PixelData = bytes(4 * 4 * 2)
    for k, v in over.get("extra", {}).items():
        setattr(ds, k, v)
    fm = FileMetaDataset()
    fm.MediaStorageSOPClassUID = ds.SOPClassUID
    fm.MediaStorageSOPInstanceUID = ds.SOPInstanceUID
    fm.TransferSyntaxUID = ExplicitVRLittleEndian
    ds.file_meta = fm
    ds.is_little_endian = True
    ds.is_implicit_VR = False
    return ds


def save(ds: Dataset, path) -> str:
    ds.save_as(str(path), enforce_file_format=True)
    return str(path)


@pytest.fixture
def ct_factory():
    return make_ct


@contextlib.contextmanager
def storage_scp(received=None):
    """A throwaway local Storage SCP on an ephemeral port.

    Yields ``(node, received_list)`` - every object it receives is appended to
    ``received_list``. Everything is synthetic and localhost-only.
    """
    from pynetdicom import AE, evt
    from pynetdicom.presentation import AllStoragePresentationContexts
    from pynetdicom.sop_class import Verification
    from deid.model import Node

    store = received if received is not None else []

    def handle(event):
        ds = event.dataset
        ds.file_meta = event.file_meta
        store.append(ds)
        return 0x0000

    ae = AE(ae_title="TESTSCP")
    ae.add_supported_context(Verification)
    for cx in AllStoragePresentationContexts:
        ae.add_supported_context(cx.abstract_syntax)
    server = ae.start_server(
        ("127.0.0.1", 0), block=False,
        evt_handlers=[(evt.EVT_C_STORE, handle),
                      (evt.EVT_C_ECHO, lambda e: 0x0000)])
    try:
        port = server.server_address[1]
        yield Node(name="test", aetitle="TESTSCP", host="127.0.0.1",
                   port=port, timeout=20), store
    finally:
        server.shutdown()


@contextlib.contextmanager
def qr_scp(datasets, find_log=None, move_routes=None, move_extra=()):
    """A throwaway local Query/Retrieve SCP (C-FIND + C-GET + C-MOVE, both
    roots).

    C-MOVE sends the matching objects (plus ``move_extra``, to test that the
    receiver refuses what it didn't ask for) to the AE title's address in
    ``move_routes`` ({AE: (host, port)}, read at move time); an unknown AE
    gets "move destination unknown".

    ``datasets`` is the synthetic "archive" (a list, may be changed while the
    server runs). C-FIND matches exact values or wildcards on the
    identifier's non-empty keys (``*`` / ``?`` wildcards anywhere) at STUDY level and returns one response per
    study; C-GET sends every object of the matching studies. Each C-FIND
    identifier is appended to ``find_log`` when given.
    """
    from pynetdicom import AE, ALL_TRANSFER_SYNTAXES, evt
    from pynetdicom.presentation import StoragePresentationContexts
    from pynetdicom.sop_class import (
        PatientRootQueryRetrieveInformationModelFind,
        PatientRootQueryRetrieveInformationModelGet,
        PatientRootQueryRetrieveInformationModelMove,
        StudyRootQueryRetrieveInformationModelFind,
        StudyRootQueryRetrieveInformationModelGet,
        StudyRootQueryRetrieveInformationModelMove)
    from deid.model import Node

    def matches(ds, ident):
        for elem in ident:
            kw = elem.keyword
            if kw in ("QueryRetrieveLevel", "") or elem.value in ("", None):
                continue
            want, have = str(elem.value), str(getattr(ds, kw, ""))
            if "*" in want or "?" in want:         # DICOM wildcards
                import fnmatch
                if not fnmatch.fnmatchcase(have, want):
                    return False
            elif have != want:
                return False
        return True

    def studies(ident):
        seen = {}
        for ds in list(datasets):
            if matches(ds, ident):
                seen.setdefault(str(ds.StudyInstanceUID), []).append(ds)
        return seen

    def handle_find(event):
        ident = event.identifier
        if find_log is not None:
            find_log.append(ident)
        for _uid, objs in studies(ident).items():
            first = objs[0]
            rsp = Dataset()
            rsp.QueryRetrieveLevel = "STUDY"
            for elem in ident:
                if elem.keyword and elem.keyword != "QueryRetrieveLevel":
                    setattr(rsp, elem.keyword,
                            getattr(first, elem.keyword, ""))
            rsp.StudyInstanceUID = first.StudyInstanceUID
            rsp.NumberOfStudyRelatedInstances = len(objs)
            yield 0xFF00, rsp

    def handle_get(event):
        objs = [o for v in studies(event.identifier).values() for o in v]
        yield len(objs)
        for o in objs:
            if event.is_cancelled:
                yield 0xFE00, None
                return
            yield 0xFF00, o

    def handle_move(event):
        route = (move_routes or {}).get(str(event.move_destination).strip())
        if route is None:
            yield None, None
            return
        yield route[0], route[1]
        objs = [o for v in studies(event.identifier).values() for o in v]
        objs += list(move_extra)
        yield len(objs)
        for o in objs:
            if event.is_cancelled:
                yield 0xFE00, None
                return
            yield 0xFF00, o

    ae = AE(ae_title="TESTQR")
    for m in (PatientRootQueryRetrieveInformationModelFind,
              StudyRootQueryRetrieveInformationModelFind,
              PatientRootQueryRetrieveInformationModelGet,
              StudyRootQueryRetrieveInformationModelGet,
              PatientRootQueryRetrieveInformationModelMove,
              StudyRootQueryRetrieveInformationModelMove):
        ae.add_supported_context(m)
    for cx in StoragePresentationContexts[:115]:
        ae.add_supported_context(cx.abstract_syntax, ALL_TRANSFER_SYNTAXES,
                                 scu_role=True, scp_role=True)
    for cx in StoragePresentationContexts[:100]:      # C-MOVE sub-operations
        ae.add_requested_context(cx.abstract_syntax, ALL_TRANSFER_SYNTAXES)
    server = ae.start_server(
        ("127.0.0.1", 0), block=False,
        evt_handlers=[(evt.EVT_C_FIND, handle_find),
                      (evt.EVT_C_GET, handle_get),
                      (evt.EVT_C_MOVE, handle_move)])
    try:
        yield Node(name="testqr", aetitle="TESTQR", host="127.0.0.1",
                   port=server.server_address[1], timeout=20)
    finally:
        server.shutdown()


@contextlib.contextmanager
def dicomweb_server(datasets, *, token: str = "", stowed=None,
                    log=None, single_part: bool = False):
    """A throwaway local DICOMweb server (QIDO / WADO / STOW) on 127.0.0.1.

    ``datasets`` is the synthetic archive. QIDO matches exact values (``*``
    wildcards allowed) at study level; WADO returns a study as
    multipart/related (or ``single_part``: one application/dicom body, for
    one-object studies); STOW appends to ``stowed`` and refuses objects whose
    PatientID is "REJECT". With ``token``, requests need ``Bearer <token>``.
    Each request's (method, path) goes to ``log``.
    """
    import email.parser
    import email.policy
    import fnmatch
    import io as _io
    import json as _json
    import threading
    import uuid as _uuid
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from urllib.parse import parse_qsl, urlsplit
    from pydicom import dcmread as _read
    from pydicom.dataset import Dataset as _DS
    from deid.model import Node

    stow_store = stowed if stowed is not None else []

    def to_bytes(ds):
        buf = _io.BytesIO()
        ds.save_as(buf, enforce_file_format=True)
        return buf.getvalue()

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _auth_ok(self):
            if not token:
                return True
            if self.headers.get("Authorization") == f"Bearer {token}":
                return True
            self.send_response(401)
            self.end_headers()
            return False

        def do_GET(self):
            u = urlsplit(self.path)
            if log is not None:
                log.append(("GET", u.path))
            if not self._auth_ok():
                return
            parts = u.path.rstrip("/").split("/")
            if parts[-1] == "studies":
                q = [(k, v) for k, v in parse_qsl(u.query)
                     if k not in ("includefield", "limit")]
                studies = {}
                for ds in datasets:
                    if all(fnmatch.fnmatchcase(str(getattr(ds, k, "")), v)
                           for k, v in q):
                        studies.setdefault(str(ds.StudyInstanceUID),
                                           []).append(ds)
                out = []
                for uid, objs in studies.items():
                    d = _DS()
                    for kw in ("StudyInstanceUID", "PatientID",
                               "AccessionNumber", "StudyDate"):
                        setattr(d, kw, getattr(objs[0], kw, ""))
                    d.NumberOfStudyRelatedInstances = len(objs)
                    out.append(d.to_json_dict())
                if not out:
                    self.send_response(204)
                    self.end_headers()
                    return
                body = _json.dumps(out).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/dicom+json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if len(parts) >= 2 and parts[-2] == "studies":
                objs = [d for d in datasets
                        if str(d.StudyInstanceUID) == parts[-1]]
                if not objs:
                    self.send_response(404)
                    self.end_headers()
                    return
                if single_part:
                    body = to_bytes(objs[0])
                    self.send_response(200)
                    self.send_header("Content-Type", "application/dicom")
                else:
                    b = "b" + _uuid.uuid4().hex
                    body = b"".join(
                        f"--{b}\r\nContent-Type: application/dicom\r\n\r\n"
                        .encode() + to_bytes(d) + b"\r\n" for d in objs) \
                        + f"--{b}--\r\n".encode()
                    self.send_response(200)
                    self.send_header(
                        "Content-Type", 'multipart/related; type="application'
                        f'/dicom"; boundary={b}')
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self):
            u = urlsplit(self.path)
            if log is not None:
                log.append(("POST", u.path))
            if not self._auth_ok():
                return
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n)
            msg = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(
                b"Content-Type: " + self.headers["Content-Type"].encode()
                + b"\r\n\r\n" + raw)
            ok, failed = [], []
            for part in msg.iter_parts():
                ds = _read(_io.BytesIO(part.get_payload(decode=True)))
                if str(getattr(ds, "PatientID", "")) == "REJECT":
                    failed.append(ds)
                else:
                    stow_store.append(ds)
                    ok.append(ds)
            resp = _DS()
            for name, objs in (("ReferencedSOPSequence", ok),
                               ("FailedSOPSequence", failed)):
                items = []
                for ds in objs:
                    it = _DS()
                    it.ReferencedSOPInstanceUID = ds.SOPInstanceUID
                    if name == "FailedSOPSequence":
                        it.FailureReason = 0xC000
                    items.append(it)
                if items:
                    setattr(resp, name, items)
            body = _json.dumps(resp.to_json_dict()).encode()
            self.send_response(202 if failed else 200)
            self.send_header("Content-Type", "application/dicom+json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), H)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        yield Node(name="web", aetitle="", host="", port=0, kind="dicomweb",
                   url=f"http://127.0.0.1:{server.server_address[1]}"
                       "/dicom-web", timeout=20)
    finally:
        server.shutdown()
        server.server_close()
