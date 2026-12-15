"""Q/R De-ID engine, end to end against localhost SCPs.

Synthetic data only: fake patients, a throwaway Q/R SCP as the "archive"
and a throwaway Storage SCP as the destination.
"""

from __future__ import annotations

import csv
import threading
import time
from pathlib import Path

import pytest
from pydicom import dcmread
from pydicom.uid import generate_uid

from conftest import make_ct, qr_scp, storage_scp
from deid.engine import masterlist as ml
from deid.engine import naming as nm
from deid.engine import qrdeid
from deid.engine.pseudonyms import PseudonymIndex
from deid.engine.ondisk import RunControl
from deid.model import Node
from deid.project import Project


@pytest.fixture(autouse=True)
def _data(tmp_path, monkeypatch):
    monkeypatch.setenv("DEID_DATA", str(tmp_path / "data"))


@pytest.fixture
def index(tmp_path):
    idx = PseudonymIndex(tmp_path / "p.sqlite3")
    yield idx
    idx.close()


def _study(pid, acc, n=2, **kw):
    uid = generate_uid()
    return [make_ct(PatientID=pid, AccessionNumber=acc, StudyInstanceUID=uid,
                    PatientName=f"TEST^{pid}", **kw) for _ in range(n)]


def _master(path, rows, header=("Accession", "MRN", "Site")):
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        w.writerows(rows)
    return path


def _read(path):
    with open(path, newline="", encoding="utf-8-sig") as fh:
        rows = list(csv.reader(fh))
    head = rows[0]
    return [dict(zip(head, r + [""] * (len(head) - len(r)))) for r in rows[1:]]


def _project(**kw):
    schema = nm.NamingSchema(mrn_template="{TRIAL_NAME}_{SUBJECT_ID}",
                             accession_template="{SUBJECT_ID}{STUDY_ID}",
                             trial_name="TR")
    return Project(name="QR test", naming=schema.to_dict(), **kw)


def _opts(tmp_path, master, **kw):
    base = dict(master_path=str(master), accession_col="Accession",
                mrn_col="MRN", out_dir=str(tmp_path / "out"), workers=2,
                timeout=10, get_timeout=20, flush_seconds=0)
    base.update(kw)
    return qrdeid.QrDeidOptions(**base)


def _run(opts, project, source, index, **kw):
    events = []
    run = qrdeid.QrDeidRun(opts, project, source, my_aetitle="DEID", index=index,
                     on_row=events.append, **kw)
    return run.run(), events


def _out_ids(out: Path):
    got = set()
    for f in out.rglob("*.dcm"):
        ds = dcmread(str(f))
        got.add((str(ds.PatientID), str(ds.AccessionNumber),
                 str(ds.PatientName)))
    return got


def test_end_to_end(tmp_path, index):
    archive = (_study("P1", "A1") + _study("P1", "A2") + _study("P2", "A3"))
    master = _master(tmp_path / "m.csv", [["A1", "P1", "x"], ["A2", "", "y"],
                                          ["NOPE", "", "z"], ["A3", "P2", ""]])
    with qr_scp(archive) as src:
        res, events = _run(_opts(tmp_path, master), _project(), src, index)
    assert (res.done, res.not_found, res.failed) == (3, 1, 0)
    rows = _read(master)
    assert [r[ml.COL_STATUS] for r in rows] == [ml.DONE, ml.DONE,
                                                ml.NOT_FOUND, ml.DONE]
    assert rows[0]["Site"] == "x"                        # untouched
    # Linkage kept: P1's two studies share the subject / MRN.
    assert rows[0][ml.COL_MRN] == rows[1][ml.COL_MRN] == "TR_001"
    assert (rows[0][ml.COL_ACC], rows[1][ml.COL_ACC]) == ("00101", "00102")
    assert rows[3][ml.COL_MRN] == "TR_002" and rows[2][ml.COL_MRN] == ""
    assert _out_ids(tmp_path / "out") == {
        ("TR_001", "00101", "TR_001"), ("TR_001", "00102", "TR_001"),
        ("TR_002", "00201", "TR_002")}
    assert len(list((tmp_path / "out").rglob("*.dcm"))) == 6
    # Staged originals and partial folders are gone; a crosswalk was saved
    # in the local data folder, not in the output.
    assert not list((tmp_path / "data" / ml.DATA_SUBDIR).rglob("*.dcm"))
    assert not (tmp_path / "out" / ".deid-partial").exists()
    assert res.crosswalk_path and "out" not in Path(res.crosswalk_path).parts
    # Events carry new identifiers only.
    assert all("P1" not in (e.note + e.new_mrn) for e in events)


def test_rerun_processes_only_new_rows(tmp_path, index):
    archive = _study("P1", "A1") + _study("P2", "A2")
    master = _master(tmp_path / "m.csv", [["A1", "P1", ""]])
    with qr_scp(archive) as src:
        _run(_opts(tmp_path, master), _project(), src, index)
        with open(master, "a", newline="", encoding="utf-8") as fh:
            csv.writer(fh).writerow(["A2", "P2", ""])
        res, events = _run(_opts(tmp_path, master), _project(), src, index)
    assert res.skipped_done == 1 and res.done == 1
    assert [e.number for e in events] == [2]
    assert _read(master)[1][ml.COL_MRN] == "TR_002"


def test_ambiguous_accession_then_resolved_with_mrn(tmp_path, index):
    archive = _study("P1", "AX") + _study("P2", "AX")
    master = _master(tmp_path / "m.csv", [["AX", "", ""]])
    with qr_scp(archive) as src:
        res, _ = _run(_opts(tmp_path, master), _project(), src, index)
        assert res.ambiguous == 1
        assert not (tmp_path / "out").exists() or \
            not list((tmp_path / "out").rglob("*.dcm"))
        assert _read(master)[0][ml.COL_STATUS] == ml.AMBIGUOUS
        # The user adds the MRN: the row is picked up again, no retry needed.
        _master(tmp_path / "m.csv", [["AX", "P2", "", ml.AMBIGUOUS]],
                header=("Accession", "MRN", "Site", ml.COL_STATUS))
        res, _ = _run(_opts(tmp_path, master), _project(), src, index)
    assert res.done == 1
    assert len(list((tmp_path / "out").rglob("*.dcm"))) == 2


def test_several_studies_for_one_row_are_all_pulled_and_flagged(tmp_path,
                                                                index):
    archive = _study("P1", "A1", StudyDate="20200101") + \
        _study("P1", "A1", StudyDate="20210101")
    master = _master(tmp_path / "m.csv", [["A1", "P1", ""]])
    with qr_scp(archive) as src:
        res, _ = _run(_opts(tmp_path, master), _project(), src, index)
    row = _read(master)[0]
    assert res.review == 1 and row[ml.COL_STATUS] == ml.DONE_REVIEW
    assert row[ml.COL_ACC] == "00101; 00102"
    assert "2 studies matched" in row[ml.COL_NOTE]


def test_send_to_destination_keeps_output(tmp_path, index):
    archive = _study("P1", "A1", n=3)
    master = _master(tmp_path / "m.csv", [["A1", "P1", ""]])
    with qr_scp(archive) as src, storage_scp() as (dest, received):
        res, _ = _run(_opts(tmp_path, master), _project(), src, index,
                      dest=dest)
    assert res.done == 1 and len(received) == 3
    assert {str(d.PatientID) for d in received} == {"TR_001"}
    assert len(list((tmp_path / "out").rglob("*.dcm"))) == 3


def test_object_filters_apply(tmp_path, index):
    sc = "1.2.840.10008.5.1.4.1.1.7"
    archive = _study("P1", "A1", n=2)
    archive.append(make_ct(PatientID="P1", AccessionNumber="A1",
                           StudyInstanceUID=archive[0].StudyInstanceUID,
                           SOPClassUID=sc, Modality="OT"))
    master = _master(tmp_path / "m.csv", [["A1", "P1", ""]])
    with qr_scp(archive) as src:
        res, _ = _run(_opts(tmp_path, master),
                      _project(object_filters={"sc": "drop"}), src, index)
    row = _read(master)[0]
    assert res.objects == 2 and row[ml.COL_STATUS] == ml.DONE_REVIEW
    assert "removed by profile filters" in row[ml.COL_NOTE]


def test_retry_failed_is_opt_in(tmp_path, index):
    master = _master(tmp_path / "m.csv", [["A1", "P1", ""]])
    with qr_scp(_study("P9", "OTHER")) as src:
        _run(_opts(tmp_path, master), _project(), src, index)
    assert _read(master)[0][ml.COL_STATUS] == ml.NOT_FOUND
    with qr_scp(_study("P1", "A1")) as src:
        res, _ = _run(_opts(tmp_path, master), _project(), src, index)
        assert res.eligible == 0 and res.skipped_failed == 1
        res, _ = _run(_opts(tmp_path, master, retry_failed=True), _project(),
                      src, index)
    assert res.done == 1 and _read(master)[0][ml.COL_STATUS] == ml.DONE


def test_fail_streak_pauses(tmp_path, index):
    master = _master(tmp_path / "m.csv", [[f"A{i}", "", ""] for i in range(5)])
    dead = Node("dead", "NOBODY", "127.0.0.1", 1, timeout=2)
    ctl = RunControl()
    statuses = []

    def watch():
        while not ctl.paused:
            time.sleep(0.05)
        ctl.stop()
    t = threading.Thread(target=watch)
    t.start()
    res, _ = _run(_opts(tmp_path, master, fail_streak_limit=2, timeout=2),
                  _project(), dead, index, control=ctl,
                  on_status=statuses.append)
    t.join(5)
    assert res.stopped and res.failed == 2
    assert any("failed rows in a row" in s for s in statuses)
    rows = _read(master)
    assert [r[ml.COL_STATUS] for r in rows[:2]] == [ml.FAILED, ml.FAILED]
    assert rows[2][ml.COL_STATUS] == ""                  # never attempted


def test_locked_master_keeps_results_until_writable(tmp_path, index,
                                                    monkeypatch):
    master = _master(tmp_path / "m.csv", [["A1", "P1", ""]])
    real = ml.write_updates

    def locked(*a, **k):
        raise ml.MasterFileLocked("open in Excel")
    monkeypatch.setattr(ml, "write_updates", locked)
    ctl = RunControl()

    def stop_when_paused():
        while not ctl.paused:
            time.sleep(0.05)
        ctl.stop()
    t = threading.Thread(target=stop_when_paused)
    t.start()
    with qr_scp(_study("P1", "A1")) as src:
        res, _ = _run(_opts(tmp_path, master), _project(), src, index,
                      control=ctl)
    t.join(5)
    assert res.pending == 1 and qrdeid.pending_count(master) == 1
    assert _read(master)[0].get(ml.COL_STATUS, "") == ""
    # Next start: the file is writable again, the result lands first and the
    # row is not processed twice.
    monkeypatch.setattr(ml, "write_updates", real)
    with qr_scp(_study("P1", "A1")) as src:
        res, events = _run(_opts(tmp_path, master), _project(), src, index)
    assert qrdeid.pending_count(master) == 0 and events == []
    assert _read(master)[0][ml.COL_STATUS] == ml.DONE


def test_bad_schema_refuses_to_start(tmp_path, index):
    master = _master(tmp_path / "m.csv", [["A1", "P1", ""]])
    p = _project()
    p.naming["trial_name"] = ""
    res, events = _run(_opts(tmp_path, master), p, Node("x", "X", "127.0.0.1",
                                                         1), index)
    assert "trial name" in res.message and events == []


def test_workflow_project_strips_stamped_tags():
    p = Project(name="x", pseudonymize=True,
                pseudonym_tags=["PatientID", "StudyID"], morph_enabled=True,
                morph_target_tags=["00100010"], ocr_enabled=True)
    w = qrdeid.workflow_project(p)
    assert w.pseudonym_tags == ["StudyID"]
    assert not w.morph_enabled and not w.ocr_enabled
    assert p.pseudonym_tags == ["PatientID", "StudyID"]   # original intact


def test_zero_key():
    assert qrdeid.zero_key("0012345") == qrdeid.zero_key("12345") == "12345"
    assert qrdeid.zero_key("000") == "0"
    assert qrdeid.zero_key("ACC001") == "ACC001"        # not all digits


def test_leading_zeros_lost_by_excel_still_match(tmp_path, index):
    # Archive holds 8-digit, 6-digit and outside (10-digit) values with
    # leading zeros; the master list has some zeros stripped, some not.
    archive = (_study("00123456", "0000777") + _study("012345", "0888")
               + _study("0000099999", "55501") + _study("00123456", "9777"))
    master = _master(tmp_path / "m.csv", [
        ["777", "123456", ""],           # both stripped (8-digit MRN)
        ["0888", "12345", ""],           # accession intact, 6-digit MRN cut
        ["55501", "99999", ""],          # outside MRN cut
        ["777", "999", ""],              # MRN that doesn't match: not pulled
    ])
    find_log = []
    with qr_scp(archive, find_log=find_log) as src:
        res, events = _run(_opts(tmp_path, master), _project(), src, index)
    rows = _read(master)
    assert [r[ml.COL_STATUS] for r in rows] == [ml.DONE, ml.DONE, ml.DONE,
                                                ml.NOT_FOUND]
    assert "ignoring leading zeros" in rows[0][ml.COL_NOTE]
    assert "ignoring leading zeros" not in rows[1][ml.COL_NOTE]
    # 9777 ends in 777 but is never taken for 777.
    assert len(list((tmp_path / "out").rglob("*.dcm"))) == 6
    # The fallback is an "ends with" query on the accession only.
    assert any(str(getattr(i, "AccessionNumber", "")) == "*777"
               for i in find_log)
    assert all("123456" not in e.note for e in events)


def test_leading_zero_matching_can_be_turned_off(tmp_path, index):
    archive = _study("00123456", "0000777")
    master = _master(tmp_path / "m.csv", [["777", "123456", ""]])
    with qr_scp(archive) as src:
        res, _ = _run(_opts(tmp_path, master, ignore_leading_zeros=False),
                      _project(), src, index)
    assert res.not_found == 1


def test_fixing_the_zeros_later_keeps_the_same_ids(tmp_path, index):
    archive = _study("00123456", "0000777")
    master = _master(tmp_path / "m.csv", [["777", "123456", ""]])
    with qr_scp(archive) as src:
        _run(_opts(tmp_path, master), _project(), src, index)
        first = _read(master)[0]
        # The user corrects the cell; a fresh list re-runs that study.
        m2 = _master(tmp_path / "m2.csv", [["0000777", "00123456", ""]])
        _run(_opts(tmp_path, m2, out_dir=str(tmp_path / "out2")), _project(),
             src, index)
    second = _read(m2)[0]
    assert (second[ml.COL_MRN], second[ml.COL_ACC]) == \
        (first[ml.COL_MRN], first[ml.COL_ACC])


def test_no_change_profile_copies_studies_unchanged(tmp_path, index):
    """The no-change profile is a plain bulk Q/R: no naming schema, no tag
    changes, no object-type filters; the output is the archive's data."""
    sc = "1.2.840.10008.5.1.4.1.1.7"
    archive = _study("P1", "A1", n=2, extra={"InstitutionName": "TEST HOSP"})
    archive.append(make_ct(PatientID="P1", AccessionNumber="A1",
                           PatientName="TEST^P1",
                           StudyInstanceUID=archive[0].StudyInstanceUID,
                           SOPClassUID=sc, Modality="OT"))   # SC: kept
    master = _master(tmp_path / "m.csv", [["A1", "P1", "x"]])
    proj = Project(name="No change", no_change=True)        # no naming
    with qr_scp(archive) as src, storage_scp() as (dest, received):
        res, events = _run(_opts(tmp_path, master), proj, src, index,
                           dest=dest)
    assert (res.done, res.failed, res.objects) == (1, 0, 3)
    row = _read(master)[0]
    assert row[ml.COL_STATUS] == ml.DONE and row["Site"] == "x"
    assert row[ml.COL_MRN] == row[ml.COL_ACC] == ""          # nothing new
    assert events[0].new_mrn == ""
    want = {str(d.SOPInstanceUID): d for d in archive}
    out = list((tmp_path / "out").rglob("*.dcm"))
    assert len(out) == 3 and len(received) == 3
    for f in out:
        ds = dcmread(str(f))
        orig = want[str(ds.SOPInstanceUID)]
        for kw in ("PatientID", "PatientName", "PatientBirthDate",
                   "AccessionNumber", "StudyDate", "StudyInstanceUID",
                   "SeriesInstanceUID"):
            assert str(ds.get(kw)) == str(orig.get(kw)), kw
        assert ds.get("InstitutionName") == orig.get("InstitutionName")
    assert {str(d.PatientID) for d in received} == {"P1"}
    # No crosswalk, no naming IDs in the index, no staging left behind.
    assert not res.crosswalk_path
    assert not list((tmp_path / "data" / ml.DATA_SUBDIR).rglob("*.dcm"))


def test_copy_unchanged_keeps_duplicate_sop_uids(tmp_path):
    from conftest import save
    uid = generate_uid()
    files = []
    for i in (1, 2):
        ds = make_ct()
        ds.SOPInstanceUID = uid
        ds.file_meta.MediaStorageSOPInstanceUID = uid
        ds.StudyInstanceUID = ds.SeriesInstanceUID = generate_uid()
        files.append(save(ds, tmp_path / f"{i}.dcm"))
    # Same study / series for both, so the two land on one path.
    for f in files[1:]:
        d = dcmread(f)
        d0 = dcmread(files[0])
        d.StudyInstanceUID, d.SeriesInstanceUID = (d0.StudyInstanceUID,
                                                   d0.SeriesInstanceUID)
        d.save_as(f)
    written, failed = qrdeid._copy_unchanged(files, tmp_path / "partial")
    assert failed == 0 and len(set(written)) == 2
    assert len(list((tmp_path / "partial").rglob("*.dcm"))) == 2


def test_c_move_source(tmp_path, index):
    from deid.net.scp import MoveReceiver
    archive = _study("P1", "A1") + _study("P2", "A2")
    master = _master(tmp_path / "m.csv", [["A1", "P1", ""], ["A2", "P2", ""]])
    rcv = MoveReceiver("DEIDMOVE", 0, bind_host="127.0.0.1")
    rcv.start()                       # port 0: learn the port before the run
    routes = {"DEIDMOVE": ("127.0.0.1", rcv.bound_port)}
    try:
        with qr_scp(archive, move_routes=routes) as src:
            src.retrieve = "move"
            res, _ = _run(_opts(tmp_path, master), _project(), src, index,
                          move_receiver=rcv)
        assert rcv.listening          # started by the caller, so left running
    finally:
        rcv.stop()
    assert (res.done, res.failed) == (2, 0), res.message
    assert len(list((tmp_path / "out").rglob("*.dcm"))) == 4


def test_c_move_run_starts_and_stops_its_receiver(tmp_path, index):
    from deid.net.scp import MoveReceiver
    master = _master(tmp_path / "m.csv", [["A1", "P1", ""]])
    with qr_scp(_study("P1", "A1"), move_routes={}) as src:
        src.retrieve = "move"
        rcv = MoveReceiver("DEIDMOVE", 0, bind_host="127.0.0.1")
        res, _ = _run(_opts(tmp_path, master), _project(), src, index,
                      move_receiver=rcv)
        assert not rcv.listening
        res2, _ = _run(_opts(tmp_path, master, retry_failed=True), _project(),
                       src, index)
    assert res.failed == 1                    # archive doesn't know DEIDMOVE
    assert "C-MOVE" in res2.message and res2.done == 0


def test_c_move_port_in_use(tmp_path, index):
    from deid.net.scp import MoveReceiver
    master = _master(tmp_path / "m.csv", [["A1", "P1", ""]])
    busy = MoveReceiver("BUSY", 0, bind_host="127.0.0.1")
    busy.start()
    try:
        with qr_scp(_study("P1", "A1")) as src:
            src.retrieve = "move"
            rcv = MoveReceiver("DEIDMOVE", busy.bound_port,
                               bind_host="127.0.0.1")
            res, _ = _run(_opts(tmp_path, master), _project(), src, index,
                          move_receiver=rcv)
    finally:
        busy.stop()
    assert "port" in res.message and res.done == 0


def test_move_receiver_for_settings():
    from deid.config import Settings
    s = Settings(receiver_aetitle="DEIDMOVE", receiver_port=11113)
    get_src = Node("pacs", "TESTPACS", "192.0.2.10", 104)
    move_src = Node("pacs", "TESTPACS", "192.0.2.10", 104, retrieve="move")
    assert qrdeid.move_receiver_for(s, get_src) is None
    rcv = qrdeid.move_receiver_for(s, move_src)
    assert (rcv.aetitle, rcv.port, rcv.bind_host) == ("DEIDMOVE", 11113,
                                                      "0.0.0.0")
    assert rcv.allowed_aets == [] and not rcv.listening
    s.receiver_allowed_aets = ["OTHER"]
    assert qrdeid.move_receiver_for(s, move_src).allowed_aets == [
        "OTHER", "TESTPACS"]


def test_dicomweb_source_and_destination(tmp_path, index):
    from conftest import dicomweb_server
    archive = _study("P1", "A1") + _study("P2", "A2", n=3)
    master = _master(tmp_path / "m.csv", [["A1", "P1", ""], ["A2", "", ""],
                                          ["NOPE", "", ""]])
    stowed = []
    with dicomweb_server(archive) as src, \
            dicomweb_server([], stowed=stowed) as dest:
        src.retrieve = "move"          # ignored for DICOMweb (WADO)
        res, events = _run(_opts(tmp_path, master), _project(), src, index,
                           dest=dest)
    assert (res.done, res.not_found, res.failed) == (2, 1, 0), res.message
    assert len(list((tmp_path / "out").rglob("*.dcm"))) == 5
    assert len(stowed) == 5
    assert {str(d.PatientID) for d in stowed} == {"TR_001", "TR_002"}
