"""DICOMweb (QIDO / WADO / STOW) against a local synthetic server."""
from __future__ import annotations

import io
import json
import sys

import pytest
from pydicom import dcmread
from pydicom.uid import generate_uid

from conftest import dicomweb_server, make_ct, save
from deid import secretstore
from deid.model import Node
from deid.net import dicomweb, scu


def _archive():
    s1, s2 = generate_uid(), generate_uid()
    return ([make_ct(PatientID="P1", AccessionNumber="A1",
                     StudyInstanceUID=s1) for _ in range(3)]
            + [make_ct(PatientID="P2", AccessionNumber="A2",
                       StudyInstanceUID=s2)])


def test_node_round_trip_and_defaults():
    n = Node("w", "", "", 0, kind="dicomweb", url="https://example.org/dw",
             auth="bearer", secret=secretstore.protect("tok"))
    back = Node.from_dict(json.loads(json.dumps(n.to_dict())))
    assert back.is_web and back.url == n.url and back.auth == "bearer"
    assert secretstore.reveal(back.secret) == "tok"
    old = Node.from_dict({"name": "x", "aetitle": "A", "host": "h",
                          "port": 1})
    assert not old.is_web and old.auth == "none"
    assert Node.from_dict({**n.to_dict(), "auth": "weird"}).auth == "none"


def test_secretstore():
    assert secretstore.protect("") == "" and secretstore.reveal("") == ""
    stored = secretstore.protect("s3cret")
    assert "s3cret" not in stored and secretstore.reveal(stored) == "s3cret"
    assert secretstore.reveal("garbage") == ""
    # Windows: really encrypted with DPAPI, not just encoded.
    assert secretstore.is_encrypted(stored) == (sys.platform == "win32")


def test_echo_find_get_through_scu(tmp_path):
    arch = _archive()
    with dicomweb_server(arch) as node:
        assert scu.c_echo("DEID", node).success
        res = scu.c_find("DEID", node, scu.build_query(
            "STUDY", AccessionNumber="A1", PatientID="", StudyInstanceUID=""))
        assert res.ok and len(res.datasets) == 1
        assert res.datasets[0].PatientID == "P1"
        assert res.datasets[0].NumberOfStudyRelatedInstances == 3
        none = scu.c_find("DEID", node, scu.build_query(
            "STUDY", AccessionNumber="NOPE"))
        assert none.ok and none.datasets == []
        wild = scu.c_find("DEID", node, scu.build_query(
            "STUDY", AccessionNumber="*2"))
        assert len(wild.datasets) == 1
        seen = []
        got = scu.c_get("DEID", node, scu.build_query(
            "STUDY", StudyInstanceUID=str(arch[0].StudyInstanceUID)),
            tmp_path / "got", on_object=lambda n, r: seen.append(n))
    assert got.ok and got.saved == 3 and seen == [1, 2, 3]
    names = sorted(p.name for p in (tmp_path / "got").iterdir())
    assert len(names) == 3 and all(n.endswith(".dcm") for n in names)
    assert {str(dcmread(str(p)).SOPInstanceUID) + ".dcm"
            for p in (tmp_path / "got").iterdir()} == set(names)


def test_single_part_answer(tmp_path):
    arch = _archive()
    with dicomweb_server(arch, single_part=True) as node:
        got = scu.c_get("DEID", node, scu.build_query(
            "STUDY", StudyInstanceUID=str(arch[3].StudyInstanceUID)),
            tmp_path / "got")
    assert got.ok and got.saved == 1


def test_bearer_token(tmp_path):
    arch = _archive()
    with dicomweb_server(arch, token="t0k") as node:
        assert not scu.c_echo("DEID", node).success
        msg = scu.c_echo("DEID", node).message
        assert "401" in msg and "127.0.0.1" not in msg   # no URL in errors
        node.auth, node.secret = "bearer", secretstore.protect("t0k")
        assert scu.c_echo("DEID", node).success


def test_unreachable_and_bad_url():
    node = Node("w", "", "", 0, kind="dicomweb", url="http://127.0.0.1:1/x",
                timeout=2)
    res = scu.c_find("DEID", node, scu.build_query("STUDY",
                                                    AccessionNumber="A1"))
    assert not res.ok and "connect" in res.message
    node.url = "ftp://example.org"
    assert "https://" in scu.c_echo("DEID", node).message


def test_stow_and_partial_failure(tmp_path):
    files = [save(make_ct(), tmp_path / f"{i}.dcm") for i in range(3)]
    files.append(save(make_ct(PatientID="REJECT"), tmp_path / "r.dcm"))
    stowed, calls = [], []
    with dicomweb_server([], stowed=stowed) as node:
        res = scu.c_store("DEID", node, files,
                          on_file=lambda *a: calls.append(a))
    assert res.sent == 3 and res.failed == 1 and len(stowed) == 3
    assert [c[3] for c in calls] == [True, True, True, False]


def test_stow_batches(tmp_path, monkeypatch):
    monkeypatch.setattr(dicomweb, "STOW_BATCH_FILES", 2)
    files = [save(make_ct(), tmp_path / f"{i}.dcm") for i in range(5)]
    log, stowed = [], []
    with dicomweb_server([], stowed=stowed, log=log) as node:
        res = scu.c_store("DEID", node, files)
    assert res.sent == 5 and len(stowed) == 5
    assert [m for m, _p in log].count("POST") == 3


def test_stow_cancel(tmp_path):
    files = [save(make_ct(), tmp_path / f"{i}.dcm") for i in range(2)]
    with dicomweb_server([]) as node:
        res = scu.c_store("DEID", node, files, should_cancel=lambda: True)
    assert res.cancelled and res.sent == 0


# -- the streaming multipart reader ----------------------------------------
def _ct_bytes():
    buf = io.BytesIO()
    make_ct().save_as(buf, enforce_file_format=True)
    return buf.getvalue()


class _Trickle(io.BytesIO):
    """Hands the body out a few bytes at a time (boundaries split)."""

    def read(self, n=-1):
        return super().read(7)


@pytest.mark.parametrize("stream_cls", [io.BytesIO, _Trickle])
def test_read_multipart(tmp_path, stream_cls):
    a, b = _ct_bytes(), _ct_bytes()
    body = (b"preamble\r\n--XyZ\r\nContent-Type: application/dicom\r\n\r\n"
            + a + b"\r\n--XyZ\r\nContent-Type: text/plain\r\n\r\nhello\r\n"
            b"--XyZ\r\nContent-Type: application/dicom\r\n\r\n" + b
            + b"\r\n--XyZ--\r\n")
    saved, bad, cancelled = dicomweb.read_multipart(
        stream_cls(body), b"XyZ", tmp_path)
    assert len(saved) == 2 and bad == 1 and not cancelled
    assert sorted(p.read_bytes() for p in saved) == sorted([a, b])
    assert not list(tmp_path.glob(".part-*"))


def test_read_multipart_truncated(tmp_path):
    body = b"--B\r\nContent-Type: application/dicom\r\n\r\n" + _ct_bytes()
    with pytest.raises(dicomweb.WebError):
        dicomweb.read_multipart(io.BytesIO(body), b"B", tmp_path)
    assert not list(tmp_path.iterdir())          # no half-written file


def test_qido_params():
    q = scu.build_query("STUDY", AccessionNumber="A1", PatientID="",
                        StudyInstanceUID="")
    assert dicomweb._qido_params(q) == [
        ("AccessionNumber", "A1"), ("includefield", "PatientID"),
        ("includefield", "StudyInstanceUID")]


def test_exports_leave_out_what_cannot_travel(tmp_path):
    from deid import destio
    web = Node("Web", "", "", 0, kind="dicomweb", url="https://example.org/dw",
               auth="bearer", secret=secretstore.protect("tok"))
    dimse = Node("PACS", "TESTPACS", "192.0.2.10", 104)
    assert destio.export_csv([dimse, web], tmp_path / "d.csv") == 1
    assert "example.org" not in (tmp_path / "d.csv").read_text()
    assert destio.export_json([dimse, web], tmp_path / "d.json") == 1
    text = (tmp_path / "d.json").read_text()
    assert web.secret not in text and "tok" not in text
    nodes = destio.import_any(tmp_path / "d.json").nodes
    assert any(n.is_web and n.url == web.url and n.secret == ""
               for n in nodes)


def test_validate_and_address():
    web = Node("Web", "", "", 0, kind="dicomweb",
               url="https://user@example.org:8443/dicom-web", auth="basic")
    assert any("password" in p for p in web.validate())
    assert web.address == "https://example.org:8443/dicom-web"   # no user
    web.url = "example.org"
    assert any("https://" in p for p in web.validate())
    assert Node("P", "TESTPACS", "192.0.2.1", 104).address == \
        "TESTPACS@192.0.2.1:104"


def test_import_keeps_separate_web_destinations(tmp_path, monkeypatch):
    from deid import config, destio
    monkeypatch.setenv("DEID_DATA", str(tmp_path / "data"))
    a = Node("A", "", "", 0, kind="dicomweb", url="https://a.example.org/dw")
    b = Node("B", "", "", 0, kind="dicomweb", url="https://b.example.org/dw")
    destio.export_json([a, b], tmp_path / "d.json")
    res = destio.import_any(tmp_path / "d.json")
    assert {n.name for n in res.nodes} == {"A", "B"}
    assert destio.merge_into_saved(res) == (2, 0)
    assert destio.merge_into_saved(destio.import_any(tmp_path / "d.json")) \
        == (0, 2)
    assert len(config.load_destinations()) == 2
