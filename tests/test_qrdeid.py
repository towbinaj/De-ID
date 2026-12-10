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
