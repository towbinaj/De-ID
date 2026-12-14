"""PHI check: each de-identified object against its own original.

Synthetic DICOM only. The check is task-aware: what the profile was asked to
do (morph, pseudonyms, Replace, naming schema, Keep rules, kept dates) must
not be reported as a leak; original identity surviving anywhere must be.
"""

from __future__ import annotations

import csv
from pathlib import Path

import pytest
from pydicom.dataset import Dataset
from pydicom.uid import generate_uid

from conftest import make_ct, qr_scp, save
from deid.engine import fileproc, naming as nm, ondisk, phicheck, qrdeid
from deid.engine.anon_profiles import AnonRule
from deid.engine.processing import Processor
from deid.engine.pseudonyms import PseudonymIndex
from deid.project import Project


@pytest.fixture(autouse=True)
def _data(tmp_path, monkeypatch):
    monkeypatch.setenv("DEID_DATA", str(tmp_path / "data"))


def _check(proj, ds, **kw):
    """Run ``proj`` on ``ds`` (in memory) and return (RunCheck, findings)."""
    rc = phicheck.RunCheck(proj, **kw)
    idx = PseudonymIndex(":memory:")
    try:
        pseudo = proj.build_pseudonymizer(idx) if proj.pseudonymize else None
        proc = Processor(proj.to_receiver_config(), pseudonymizer=pseudo,
                         isolated_uids=True)
        original = rc.capture(ds)
        proc.process(ds)
        found = rc.add("f.dcm", original, ds)
    finally:
        idx.close()
    return rc, found


def _by_tag(found):
    return {f.keyword: f for f in found}


def _busy_ct():
    """A CT whose identity also hides in descriptions, sequences, comments."""
    ds = make_ct(extra={"StudyDescription": "CT HEAD DOE JANE",
                        "ImageComments": "pt DOE seen 01/01/2020"})
    item = Dataset()
    item.AccessionNumber = "ACC1"
    ds.RequestAttributesSequence = [item]
    return ds


def test_default_profile_passes():
    rc, found = _check(Project(name="Default"), _busy_ct())
    assert found == [] and rc.passed and rc.checked == 1


def test_identity_kept_on_purpose_is_listed_not_a_leak():
    proj = Project(name="Keep", rules=[AnonRule("00100020", "KEEP", "")])
    rc, found = _check(proj, make_ct())
    f = _by_tag(found)["PatientID"]
    assert f.level == phicheck.KEPT and rc.passed


def test_name_inside_a_kept_field_is_still_a_leak():
    proj = Project(name="Keep text", rules=[
        AnonRule("00081030", "KEEP", ""), AnonRule("00204000", "KEEP", "")])
    rc, found = _check(proj, _busy_ct())
    f = _by_tag(found)
    assert f["StudyDescription"].level == phicheck.LEAK
    assert "tag kept by your rule" in f["StudyDescription"].reason
    assert f["ImageComments"].level == phicheck.LEAK
    assert rc.leaks == 1 and not rc.passed


def test_pseudonyms_sharing_a_word_with_the_patient_pass():
    # A trial named after the patient's surname: the pseudonym "DOE_0001"
    # contains DOE, but the profile wrote it, so it is not a leak.
    proj = Project(name="Trial", pseudonymize=True, pseudonym_mode="custom",
                   pseudonym_prefix="DOE",
                   pseudonym_tags=["PatientID", "PatientName",
                                   "AccessionNumber"])
    rc, found = _check(proj, make_ct())
    assert [f for f in found if f.level != phicheck.KEPT] == []
    assert rc.passed


@pytest.mark.parametrize("action", ["REPLACE", "REPLACE_IF_PRESENT"])
def test_replace_value_is_expected(action):
    proj = Project(name="Replace", rules=[
        AnonRule("00100010", action, "JANE STUDY SUBJECT")])
    rc, found = _check(proj, make_ct())
    assert rc.passed, found


def test_profile_that_does_not_deidentify_is_caught():
    proj = Project(name="Off", basic_profile=False,
                   rules=[AnonRule("00100010", "REPLACE", "ANON")])
    rc, found = _check(proj, make_ct())
    f = _by_tag(found)
    assert f["PatientID"].level == phicheck.LEAK
    assert f["AccessionNumber"].level == phicheck.LEAK
    assert f["PatientBirthDate"].level == phicheck.REVIEW
    # UIDs are left alone on purpose when the Basic Profile is off.
    assert "StudyInstanceUID" not in f
    assert "PatientName" not in f          # replaced as asked
    assert rc.leaks == 1


def test_kept_private_tags_say_what_they_kept():
    # Private copies of the original Study UID and a note, kept on purpose.
    ds = make_ct()
    ds.add_new(0x00090010, "LO", "TESTCREATOR")
    ds.add_new(0x00091011, "UI", str(ds.StudyInstanceUID))
    ds.add_new(0x00091012, "LO", "DOE notes")
    proj = Project(name="Private", remove_private=False, rules=[
        AnonRule("00090010", "KEEP", ""), AnonRule("00091011", "KEEP", ""),
        AnonRule("00091012", "KEEP", "")])
    rc, found = _check(proj, ds)
    f = {x.tag: x for x in found}
    assert "(0009,0010)" not in f                  # creator label: not content
    assert f["(0009,1011)"].level == phicheck.KEPT
    assert "original UID" in f["(0009,1011)"].reason
    assert f["(0009,1012)"].level == phicheck.LEAK


@pytest.mark.parametrize("mode,reported", [
    ("keep", False), ("first_study", False), ("jitter", False),
    ("round", False), ("remove", False)])
def test_date_modes_are_respected(mode, reported):
    proj = Project(name="Dates", date_mode=mode)
    rc, found = _check(proj, make_ct(extra={"SeriesDate": "20200101"}))
    dates = [f for f in found if f.reason.startswith("real date")]
    assert bool(dates) is reported


def test_already_deidentified_input_passes():
    proj = Project(name="Default")
    ds = make_ct()
    Processor(proj.to_receiver_config(), isolated_uids=True).process(ds)
    rc, found = _check(proj, ds)
    assert rc.passed, found


def test_summary_and_tag_summary_hold_no_values():
    proj = Project(name="Off", basic_profile=False)
    rc, _ = _check(proj, make_ct(PatientID="MRN777", PatientName="ZED^QUX"))
    text = rc.summary() + repr(rc.tag_summary())
    for secret in ("MRN777", "ZED", "QUX"):
        assert secret not in text


def test_report_goes_to_the_local_data_folder(tmp_path):
    proj = Project(name="Off", basic_profile=False)
    rc, _ = _check(proj, make_ct())
    path = rc.write_report("Off")
    assert path is not None
    assert Path(path).parent == tmp_path / "data" / "phicheck"
    with open(path, newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert {"level", "file", "tag", "reason", "value"} <= set(rows[0])


def test_row_cap_keeps_counts_exact(monkeypatch):
    monkeypatch.setattr(phicheck, "MAX_ROWS", 3)
    proj = Project(name="Off", basic_profile=False)
    rc = phicheck.RunCheck(proj)
    for i in range(4):
        ds = make_ct(PatientID=f"MRN{i}00")
        o = rc.capture(ds)
        rc.add(f"{i}.dcm", o, ds)          # unchanged: every file leaks
    assert rc.leaks == 4 and len(rc.rows) == 3 and rc.truncated


def test_fileproc_checks_every_written_file(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    files = [save(make_ct(), src / f"{i}.dcm") for i in range(3)]
    proj = Project(name="Default")
    rc = phicheck.RunCheck(proj)
    res = fileproc.deidentify_files(
        [Path(f) for f in files], tmp_path / "out", proj.to_receiver_config(),
        lambda *a: None, checker=rc)
    assert res["ok"] == 3 and rc.checked == 3 and rc.passed
    # Labels are output-relative paths (de-identified IDs), not source names.
    assert not any("src" in r.file for r in rc.rows)


def test_ondisk_records_committed_studies(tmp_path):
    folder = tmp_path / "data_in"
    folder.mkdir()
    suid = generate_uid()
    for i in range(2):
        save(make_ct(StudyInstanceUID=suid), folder / f"IMG{i}")
    proj = Project(name="OnDisk")
    rc = phicheck.RunCheck(proj)
    res = ondisk.run_ondisk(folder, proj.to_receiver_config(),
                            project_name=proj.name, checker=rc)
    assert res.studies_done == 1 and rc.checked == 2 and rc.passed


def test_qr_deid_naming_schema_values_pass(tmp_path):
    schema = nm.NamingSchema(mrn_template="{TRIAL_NAME}_{SUBJECT_ID}",
                             accession_template="{SUBJECT_ID}{STUDY_ID}",
                             trial_name="TEST")     # shares the patient's word
    proj = Project(name="QR check", naming=schema.to_dict())
    uid = generate_uid()
    archive = [make_ct(PatientID="P1", AccessionNumber="A1",
                       StudyInstanceUID=uid, PatientName="TEST^PAT")
               for _ in range(2)]
    master = tmp_path / "m.csv"
    with open(master, "w", newline="", encoding="utf-8") as fh:
        csv.writer(fh).writerows([["Accession", "MRN"], ["A1", "P1"]])
    opts = qrdeid.QrDeidOptions(
        master_path=str(master), accession_col="Accession", mrn_col="MRN",
        out_dir=str(tmp_path / "out"), workers=1, timeout=10, get_timeout=20,
        flush_seconds=0)
    idx = PseudonymIndex(tmp_path / "p.sqlite3")
    try:
        with qr_scp(archive) as src:
            run = qrdeid.QrDeidRun(opts, proj, src, my_aetitle="DEID",
                                   index=idx)
            res = run.run()
    finally:
        idx.close()
    assert res.done == 1
    assert run.checker.checked == 2 and run.checker.passed, \
        [(r.finding.keyword, r.finding.reason) for r in run.checker.rows]
