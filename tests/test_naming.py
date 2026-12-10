"""Naming schema + persistent subject/study IDs. Synthetic values only."""

from __future__ import annotations

import pytest

from deid.engine import naming as nm
from deid.engine.pseudonyms import PseudonymIndex
from deid.project import Project


@pytest.fixture
def index(tmp_path):
    idx = PseudonymIndex(tmp_path / "p.sqlite3")
    yield idx
    idx.close()


def _schema(**kw):
    base = dict(mrn_template="{TRIAL_NAME}_{TRIAL_NUMBER}_{SUBJECT_ID}",
                accession_template="{SUBJECT_ID}{STUDY_ID}",
                trial_name="TRIAL", trial_number="7")
    base.update(kw)
    return nm.NamingSchema(**base)


def test_render_and_example():
    s = _schema()
    assert s.render("001", "02") == {"PatientID": "TRIAL_7_001",
                                     "AccessionNumber": "00102",
                                     "PatientName": "TRIAL_7_001"}
    s.name_mode = nm.NAME_TEMPLATE
    s.name_template = "SUBJ^{SUBJECT_ID}"
    assert s.example()["PatientName"] == "SUBJ^001"


def test_problems_and_trial_questions():
    s = _schema(trial_name="")
    assert s.needs_trial_name() and s.needs_trial_number()
    assert any("trial name" in p for p in s.problems())
    assert _schema().problems() == []
    assert any("{BOGUS}" in p
               for p in _schema(mrn_template="{BOGUS}").problems())
    assert any("STUDY_ID" in p
               for p in _schema(accession_template="{SUBJECT_ID}").problems())
    # Per-subject numbering without the subject in the accession collides.
    assert _schema(accession_template="ACC{STUDY_ID}").problems()
    assert not _schema(accession_template="ACC{STUDY_ID}",
                       study_source=nm.STUDY_GLOBAL).problems()


def test_warnings_for_long_accession():
    s = _schema(accession_template="{TRIAL_NAME}_{TRIAL_NUMBER}_"
                "{SUBJECT_ID}_{STUDY_ID}", trial_name="AVERYLONGTRIAL")
    assert any("longer than DICOM" in w for w in s.warnings())
    a = nm.NamingAssigner(PseudonymIndex(":memory:"), "P", s).assign("M1",
                                                                     "A1")
    assert not a.ok and "accession" in a.problem


def test_linkage_kept_shares_subject_and_numbers_studies(index):
    a = nm.NamingAssigner(index, "P", _schema())
    s1 = a.assign("M1", "A1")
    s2 = a.assign("M1", "A2")
    s3 = a.assign("M2", "A3")
    assert (s1.subject_id, s1.study_id) == ("001", "01")
    assert (s2.subject_id, s2.study_id) == ("001", "02")
    assert (s3.subject_id, s3.study_id) == ("002", "01")
    assert s1.patient_id == s2.patient_id == "TRIAL_7_001"
    assert s2.accession == "00102"
    # Stable on re-run, and a later run continues the numbering.
    b = nm.NamingAssigner(index, "P", _schema())
    assert b.assign("M1", "A2").accession == "00102"
    assert b.assign("M3", "A4").subject_id == "003"


def test_linkage_broken_gives_each_study_a_subject(index):
    a = nm.NamingAssigner(index, "P", _schema(linkage=nm.LINK_BREAK))
    assert a.assign("M1", "A1").subject_id == "001"
    assert a.assign("M1", "A2").subject_id == "002"


def test_global_study_numbering(index):
    a = nm.NamingAssigner(index, "P", _schema(study_source=nm.STUDY_GLOBAL))
    ids = [a.assign(m, acc).study_id
           for m, acc in (("M1", "A1"), ("M2", "A2"), ("M1", "A3"))]
    assert ids == ["01", "02", "03"]


def test_predefined_subjects_win_and_sequence_skips_them(index):
    s = _schema(subject_source=nm.SRC_COLUMN)
    a = nm.NamingAssigner(index, "P", s)
    assert a.assign("M1", "A1", subject="002").subject_id == "002"
    # Empty column with column mode is a problem for a new patient...
    assert not a.assign("M9", "A9").ok
    # ...but an already-known patient keeps their ID.
    assert a.assign("M1", "A5").subject_id == "002"
    # A conflicting file value is flagged, the stored ID kept.
    r = a.assign("M1", "A6", subject="005")
    assert r.subject_id == "002" and "already 002" in r.warning
    # Another patient can't take the same predefined ID.
    assert not a.assign("M2", "A7", subject="002").ok
    # Sequential numbering skips IDs a file already used.
    seq = nm.NamingAssigner(index, "P", _schema())
    assert seq.assign("M3", "A8").subject_id == "001"
    assert seq.assign("M4", "A9").subject_id == "003"


def test_predefined_study_ids_unique_per_subject(index):
    a = nm.NamingAssigner(index, "P", _schema(study_source=nm.SRC_COLUMN))
    assert a.assign("M1", "A1", study="V1").study_id == "V1"
    assert not a.assign("M1", "A2", study="V1").ok
    assert a.assign("M2", "A3", study="V1").study_id == "V1"


def test_projects_are_independent(index):
    assert nm.NamingAssigner(index, "P1", _schema()).assign(
        "M1", "A1").subject_id == "001"
    assert nm.NamingAssigner(index, "P2", _schema()).assign(
        "M2", "A2").subject_id == "001"


def test_project_round_trips_schema():
    p = Project(name="x", naming=_schema().to_dict())
    q = Project.from_dict(p.to_dict())
    assert nm.NamingSchema.from_dict(q.naming) == _schema()
