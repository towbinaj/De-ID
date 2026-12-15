"""SCU: C-ECHO and C-STORE against a throwaway local SCP."""

from __future__ import annotations

import ssl
from pathlib import Path

import pytest

from deid.model import Node
from deid.net import scu
from deid.net.scp import InboxSCP
from deid.net.tls import client_context, client_tls_args
from conftest import make_ct, save, storage_scp


def test_c_echo_success(tmp_path):
    with storage_scp() as (node, _received):
        res = scu.c_echo("DEID", node, timeout=10)
    assert res.success


def test_c_store_sends_files(tmp_path):
    a = save(make_ct(), tmp_path / "a.dcm")
    b = save(make_ct(), tmp_path / "b.dcm")
    with storage_scp() as (node, received):
        res = scu.c_store("DEID", node, [a, b], timeout=10)
    assert res.sent == 2 and res.failed == 0
    assert len(received) == 2


def test_c_store_no_files():
    # No association needed; empty selection is reported, not crashed.
    res = scu.c_store("DEID", Node("x", "AE", "127.0.0.1", 11112), [])
    assert res.failed == 0 and res.sent == 0 and res.errors


# -- Receiver hardening: bind scope + calling-AE allowlist -----------------

def test_inbox_scp_defaults_to_loopback(tmp_path):
    scp = InboxSCP("DEID_SCP", 0, tmp_path / "inbox")
    assert scp.bind_host == "127.0.0.1"      # not reachable off-box by default
    assert scp.allowed_aets == []            # empty = any peer


def test_inbox_scp_allowlist_rejects_unlisted_calling_ae(tmp_path):
    scp = InboxSCP("DEID_SCP", 0, tmp_path / "inbox",
                   bind_host="127.0.0.1", allowed_aets=["GOOD_SCU"])
    scp.start()
    try:
        port = scp._server.server_address[1]
        node = Node("t", "DEID_SCP", "127.0.0.1", port, timeout=10)
        # A calling AE that is not on the allowlist must be refused...
        assert not scu.c_echo("BAD_SCU", node, timeout=10).success
        # ...while a listed one is accepted.
        assert scu.c_echo("GOOD_SCU", node, timeout=10).success
    finally:
        scp.stop()


def test_inbox_scp_no_allowlist_accepts_any(tmp_path):
    scp = InboxSCP("DEID_SCP", 0, tmp_path / "inbox", bind_host="127.0.0.1")
    scp.start()
    try:
        port = scp._server.server_address[1]
        node = Node("t", "DEID_SCP", "127.0.0.1", port, timeout=10)
        assert scu.c_echo("ANYONE", node, timeout=10).success
    finally:
        scp.stop()


# -- TLS peer authentication ------------------------------------------------

def test_client_context_verifies_peer_by_default():
    ctx = client_context()
    assert ctx.verify_mode == ssl.CERT_REQUIRED
    assert ctx.check_hostname is False        # off for IP-addressed PACS


def test_client_context_hostname_check_is_opt_in():
    ctx = client_context(check_hostname=True)
    assert ctx.verify_mode == ssl.CERT_REQUIRED
    assert ctx.check_hostname is True


def test_client_context_insecure_mode_is_explicit():
    ctx = client_context(verify=False)
    assert ctx.verify_mode == ssl.CERT_NONE
    assert ctx.check_hostname is False


def test_client_tls_args_none_when_not_tls():
    assert client_tls_args(Node("n", "AE", "192.0.2.9", 104, tls=False)) is None


def test_client_tls_args_honors_node_settings():
    node = Node("n", "AE", "192.0.2.9", 104, tls=True,
                tls_verify=True, tls_verify_hostname=True)
    ctx, host = client_tls_args(node)
    assert host == "192.0.2.9"
    assert ctx.verify_mode == ssl.CERT_REQUIRED
    assert ctx.check_hostname is True


def test_client_tls_args_insecure_node_disables_verify():
    node = Node("n", "AE", "192.0.2.9", 104, tls=True, tls_verify=False)
    ctx, _ = client_tls_args(node)
    assert ctx.verify_mode == ssl.CERT_NONE


def test_node_tls_fields_round_trip():
    node = Node("n", "AE", "192.0.2.9", 104, tls=True, tls_verify=False,
                tls_verify_hostname=True, tls_ca_file="C:/certs/pacs.pem")
    back = Node.from_dict(node.to_dict())
    assert back.tls_verify is False
    assert back.tls_verify_hostname is True
    assert back.tls_ca_file == "C:/certs/pacs.pem"


# -- C-FIND / C-GET (Query -> De-ID -> Send) --------------------------------

def _archive():
    from pydicom.uid import generate_uid
    s1, s2 = generate_uid(), generate_uid()
    return ([make_ct(PatientID="P1", AccessionNumber="A1", StudyInstanceUID=s1)
             for _ in range(3)]
            + [make_ct(PatientID="P2", AccessionNumber="A2",
                       StudyInstanceUID=s2)])


def test_c_find_by_accession():
    from conftest import qr_scp
    with qr_scp(_archive()) as node:
        res = scu.c_find("DEID", node, scu.build_query(
            "STUDY", AccessionNumber="A1", PatientID="", StudyInstanceUID=""),
            timeout=10)
        none = scu.c_find("DEID", node, scu.build_query(
            "STUDY", AccessionNumber="NOPE", StudyInstanceUID=""), timeout=10)
    assert res.ok and len(res.datasets) == 1
    assert res.datasets[0].PatientID == "P1"
    assert none.ok and none.datasets == []


def test_c_get_saves_study(tmp_path):
    from conftest import qr_scp
    arch = _archive()
    seen = []
    with qr_scp(arch) as node:
        res = scu.c_get("DEID", node, scu.build_query(
            "STUDY", StudyInstanceUID=str(arch[0].StudyInstanceUID)),
            tmp_path / "got", timeout=10, on_object=lambda n, r: seen.append(n))
    assert res.ok and res.saved == 3 and seen == [1, 2, 3]
    names = sorted(p.name for p in (tmp_path / "got").iterdir())
    assert len(names) == 3 and all(n.endswith(".dcm") for n in names)


def test_c_get_cancel(tmp_path):
    from conftest import qr_scp
    arch = _archive()
    with qr_scp(arch) as node:
        res = scu.c_get("DEID", node, scu.build_query(
            "STUDY", StudyInstanceUID=str(arch[0].StudyInstanceUID)),
            tmp_path / "got", timeout=10, should_cancel=lambda: True)
    assert not res.ok and res.saved == 0


def test_c_find_unreachable():
    node = Node("x", "NOBODY", "127.0.0.1", 1, timeout=2)
    res = scu.c_find("DEID", node, scu.build_query("STUDY",
                                                    AccessionNumber="A1"),
                     timeout=2)
    assert not res.ok and "rejected" in res.message.lower()


# -- C-MOVE ---------------------------------------------------------------
def _receiver(**kw):
    from deid.net.scp import MoveReceiver
    rcv = MoveReceiver("DEIDMOVE", 0, bind_host="127.0.0.1", **kw)
    rcv.start()
    return rcv


def test_c_move_saves_study_and_refuses_others(tmp_path):
    from conftest import qr_scp
    arch = _archive()
    stray = make_ct(PatientID="P3", StudyInstanceUID="1.2.3.999")
    routes = {}
    rcv = _receiver()
    try:
        routes["DEIDMOVE"] = ("127.0.0.1", rcv.bound_port)
        seen = []
        with qr_scp(arch, move_routes=routes, move_extra=[stray]) as node:
            res = scu.c_move("DEID", node, scu.build_query(
                "STUDY", StudyInstanceUID=str(arch[0].StudyInstanceUID)),
                tmp_path / "got", rcv, timeout=10,
                on_object=lambda n, r: seen.append(n))
    finally:
        rcv.stop()
    assert res.saved == 3 and seen == [1, 2, 3]
    assert res.failed == 1 and not res.ok          # the stray was refused
    assert rcv.refused == 1
    names = sorted(p.name for p in (tmp_path / "got").iterdir())
    assert len(names) == 3 and all(n.endswith(".dcm") for n in names)
    assert not rcv._expected                       # done() released it


def test_c_move_ok_without_strays(tmp_path):
    from conftest import qr_scp
    arch = _archive()
    rcv = _receiver()
    try:
        routes = {"DEIDMOVE": ("127.0.0.1", rcv.bound_port)}
        with qr_scp(arch, move_routes=routes) as node:
            res = scu.c_move("DEID", node, scu.build_query(
                "STUDY", StudyInstanceUID=str(arch[3].StudyInstanceUID)),
                tmp_path / "got", rcv, timeout=10)
    finally:
        rcv.stop()
    assert res.ok and res.saved == 1 and rcv.refused == 0


def test_c_move_unknown_destination(tmp_path):
    from conftest import qr_scp
    arch = _archive()
    rcv = _receiver()
    try:
        with qr_scp(arch, move_routes={}) as node:
            res = scu.c_move("DEID", node, scu.build_query(
                "STUDY", StudyInstanceUID=str(arch[0].StudyInstanceUID)),
                tmp_path / "got", rcv, timeout=10)
    finally:
        rcv.stop()
    assert not res.ok and res.saved == 0
    assert "DEIDMOVE" in res.message and "register" in res.message


def test_move_receiver_rejects_unknown_callers(tmp_path):
    from conftest import qr_scp
    arch = _archive()
    rcv = _receiver(allowed_aets=["SOMEONEELSE"])
    try:
        routes = {"DEIDMOVE": ("127.0.0.1", rcv.bound_port)}
        with qr_scp(arch, move_routes=routes) as node:
            res = scu.c_move("DEID", node, scu.build_query(
                "STUDY", StudyInstanceUID=str(arch[0].StudyInstanceUID)),
                tmp_path / "got", rcv, timeout=10)
    finally:
        rcv.stop()
    assert not res.ok and res.saved == 0


def test_move_receiver_one_retrieve_per_study(tmp_path):
    from deid.net.scp import MoveReceiver
    rcv = MoveReceiver("X", 0)
    rcv.expect("1.2.3", tmp_path / "a")
    with pytest.raises(ValueError):
        rcv.expect("1.2.3", tmp_path / "b")
    rcv.done("1.2.3")
    rcv.expect("1.2.3", tmp_path / "b")


def test_node_retrieve_round_trip():
    n = Node("x", "PACS", "192.0.2.1", 104, retrieve="move")
    assert Node.from_dict(n.to_dict()).retrieve == "move"
    assert Node.from_dict({"name": "x", "aetitle": "A", "host": "h",
                           "port": 1}).retrieve == "get"
    assert Node.from_dict({**n.to_dict(), "retrieve": "bogus"}).retrieve == "get"


def test_c_store_cancel_stops_before_the_rest(tmp_path):
    files = [save(make_ct(), tmp_path / f"{i}.dcm") for i in range(3)]
    calls = []
    with storage_scp() as (node, received):
        res = scu.c_store("DEID", node, files, timeout=10,
                          should_cancel=lambda: len(calls) >= 1,
                          on_file=lambda *a: calls.append(a))
    assert res.cancelled and res.sent == 1 and len(received) == 1


def test_send_job_progress_and_retry(tmp_path):
    from deid.sendjob import SendJob
    files = [save(make_ct(), tmp_path / f"{i}.dcm") for i in range(3)]
    bad = tmp_path / "bad.dcm"
    bad.write_bytes(b"not dicom")
    with storage_scp() as (node, received):
        job = SendJob("DEID", node, files + [bad])
        res = job.run()
        assert job.progress() == (4, 4, 1)
        assert res.sent == 3 and len(received) == 3
        assert job.to_retry() == [bad]
        stopped = SendJob("DEID", node, files)
        res = stopped.run(should_cancel=lambda: True)
    assert res.cancelled and res.sent == 0
    assert stopped.to_retry() == [Path(f) for f in files]   # never tried


def test_send_job_unreachable(tmp_path):
    from deid.sendjob import SendJob
    files = [save(make_ct(), tmp_path / "a.dcm")]
    job = SendJob("DEID", Node("x", "NOBODY", "127.0.0.1", 1, timeout=2), files)
    res = job.run()
    assert res.sent == 0 and job.to_retry() == [Path(files[0])]
