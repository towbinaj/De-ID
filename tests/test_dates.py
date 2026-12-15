"""Date-handling modes: baseline (configurable), jitter, round."""

from __future__ import annotations

from datetime import date

from deid.engine.processing import ReceiverConfig, Processor
from deid.project import Project
from conftest import make_ct


def _d(s: str) -> date:
    s = str(s)
    return date(int(s[:4]), int(s[4:6]), int(s[6:8]))


def test_baseline_is_configurable():
    cfg = ReceiverConfig(basic_profile=True, date_mode="baseline",
                         date_baseline="20000101")
    out = Processor(cfg).process(
        make_ct(PatientBirthDate="19800101", StudyDate="20200101"))
    assert str(out.PatientBirthDate) == "20000101"      # DOB -> chosen anchor
    assert str(out.StudyDate).startswith("2040")        # anchor + ~40y age


def test_jitter_is_consistent_and_preserves_age():
    cfg = ReceiverConfig(basic_profile=True, date_mode="jitter",
                         date_jitter_days=10, date_jitter_salt="proj")
    kw = dict(PatientID="MRN1", PatientBirthDate="19800101",
              StudyDate="20200110")
    o1 = Processor(cfg).process(make_ct(**kw))
    o2 = Processor(cfg).process(make_ct(**kw))
    # Same patient -> same shift across runs/objects.
    assert str(o1.StudyDate) == str(o2.StudyDate)
    # Real date hidden but within the ±N window...
    assert abs((_d(o1.StudyDate) - _d("20200110")).days) <= 10
    # ...and age preserved exactly (DOB shifted by the same offset).
    before = (_d("20200110") - _d("19800101")).days
    after = (_d(o1.StudyDate) - _d(o1.PatientBirthDate)).days
    assert before == after


def test_jitter_zero_window_is_noop_shift():
    cfg = ReceiverConfig(basic_profile=True, date_mode="jitter",
                         date_jitter_days=0)
    out = Processor(cfg).process(make_ct(StudyDate="20200110"))
    assert str(out.StudyDate) == "20200110"


def test_round_to_year_and_month():
    cfg = ReceiverConfig(basic_profile=True, date_mode="round",
                         date_round="year")
    out = Processor(cfg).process(
        make_ct(StudyDate="20200715", PatientBirthDate="19800715"))
    assert str(out.StudyDate) == "20200101"
    assert str(out.PatientBirthDate) == "19800101"

    cfg2 = ReceiverConfig(basic_profile=True, date_mode="round",
                          date_round="month")
    out2 = Processor(cfg2).process(make_ct(StudyDate="20200715"))
    assert str(out2.StudyDate) == "20200701"


def test_project_maps_date_mode_and_legacy_flags():
    p = Project(name="Cohort", date_mode="jitter", date_jitter_days=5)
    cfg = p.to_receiver_config()
    assert cfg.date_mode == "jitter"
    assert cfg.date_jitter_days == 5
    assert cfg.date_jitter_salt == "Cohort"      # stable per-project
    # Legacy project (only the old flag set) still resolves to baseline.
    legacy = Project(name="Old", calculated_dates=True)
    assert legacy.effective_date_mode() == "baseline"
    assert legacy.to_receiver_config().date_mode == "baseline"


# --------------------------------------------------------------------------
# Presets, full coverage, day 0, weekday jitter, age cap, times
# --------------------------------------------------------------------------
import pytest
from pydicom import dcmread
from pydicom.dataset import Dataset
from pydicom.uid import generate_uid

from deid.engine import dates as dt
from deid.engine import fileproc
from deid.engine.pseudonyms import PseudonymIndex
from conftest import save


def _cfg(**kw):
    base = dict(basic_profile=False, remove_private_tags=False)
    base.update(kw)
    return ReceiverConfig(**base)


def _rich_ct(**kw):
    ds = make_ct(**kw)
    ds.InstanceCreationDate = "20200102"
    ds.AcquisitionDateTime = "20200103101530.25+0100"
    ds.StudyTime = "101530"
    item = Dataset()
    item.ScheduledProcedureStepStartDate = "20191231"
    ds.RequestAttributesSequence = [item]
    return ds


def test_fixed_dob_defaults_to_1900_and_shifts_every_date():
    p = Project(name="P", date_mode="baseline")
    assert p.to_receiver_config().date_baseline == "19000101"
    out = Processor(_cfg(date_mode="baseline")).process(
        _rich_ct(PatientBirthDate="19800101", StudyDate="20200101"))
    off = (_d("19000101") - _d("19800101")).days
    shift = lambda s: (_d(s) + __import__("datetime").timedelta(days=off)
                       ).strftime("%Y%m%d")
    assert str(out.PatientBirthDate) == "19000101"
    assert str(out.StudyDate) == shift("20200101")
    assert str(out.InstanceCreationDate) == shift("20200102")
    # Date-time: date part shifted, time + UTC offset kept.
    assert str(out.AcquisitionDateTime) == shift("20200103") + "101530.25+0100"
    # Nested in a sequence too.
    nested = out.RequestAttributesSequence[0].ScheduledProcedureStepStartDate
    assert str(nested) == shift("20191231")


def test_basic_profile_dates_come_back_shifted():
    cfg = ReceiverConfig(basic_profile=True, date_mode="baseline")
    out = Processor(cfg).process(
        make_ct(PatientBirthDate="19800101", StudyDate="20200101"))
    assert str(out.StudyDate).startswith("1940")      # 1900 + 40y of age


def test_partial_datetime_is_blanked_not_leaked():
    ds = make_ct(PatientBirthDate="19800101")
    ds.AcquisitionDateTime = "2020"
    out = Processor(_cfg(date_mode="jitter", date_jitter_days=10)).process(ds)
    assert str(out.AcquisitionDateTime) == ""


def test_first_study_is_day_zero_and_gaps_are_kept(tmp_path):
    later, first = tmp_path / "a_later", tmp_path / "b_first"
    save(make_ct(PatientID="P1", PatientBirthDate="19800101",
                 StudyDate="20200301"), later)
    save(make_ct(PatientID="P1", PatientBirthDate="19800101",
                 StudyDate="20200101"), first)
    cfg = _cfg(date_mode="first_study")
    res = fileproc.deidentify_files([later, first], tmp_path / "out", cfg,
                                    lambda *a: None)
    got = sorted(str(dcmread(p).StudyDate) for p in res["written"])
    # The EARLIEST study is day 0 even though it was processed second.
    assert got == ["20000101", "20000301"]
    o = dcmread(res["written"][0])
    assert (_d(o.StudyDate) - _d(o.PatientBirthDate)).days == (
        _d("20200301") - _d("19800101")).days


def test_first_study_anchor_persists_across_runs(tmp_path):
    proj = Project(name="Long", date_mode="first_study", pseudonymize=True,
                   pseudonym_tags=["PatientID"])
    idx = PseudonymIndex(tmp_path / "p.sqlite3")
    cfg = proj.to_receiver_config()
    Processor(cfg, proj.build_pseudonymizer(idx)).process(
        make_ct(PatientID="P1", StudyDate="20200101"))
    # A later run, another day: a newer study keeps its real gap from day 0.
    out = Processor(cfg, proj.build_pseudonymizer(idx)).process(
        make_ct(PatientID="P1", StudyDate="20200111"))
    assert str(out.StudyDate) == "20000111"
    # Anchors are internal: never listed / counted as pseudonyms.
    assert all(k != "__date_anchor__" for k, *_ in idx.entries("Long"))
    assert idx.count("Long") == 1          # just the PatientID pseudonym


def test_jitter_in_whole_weeks_keeps_weekday():
    cfg = _cfg(date_mode="jitter", date_jitter_days=90,
               date_jitter_weeks=True, date_jitter_salt="s")
    for pid in ("A", "B", "C", "D"):
        out = Processor(cfg).process(make_ct(PatientID=pid,
                                             StudyDate="20200110"))
        off = (_d(out.StudyDate) - _d("20200110")).days
        assert off % 7 == 0 and abs(off) <= 90
        assert _d(out.StudyDate).weekday() == _d("20200110").weekday()


@pytest.mark.parametrize("mode", ["keep", "baseline", "jitter", "first_study"])
def test_ages_over_89_are_capped_at_90(mode):
    ds = make_ct(PatientBirthDate="19200101", StudyDate="20200601")
    ds.PatientAge = "100Y"
    out = Processor(_cfg(date_mode=mode, date_jitter_days=10)).process(ds)
    assert str(out.PatientAge) == "090Y"
    assert dt.age_years(_d(out.PatientBirthDate), _d(out.StudyDate)) == 90


def test_age_cap_can_be_turned_off():
    ds = make_ct(PatientBirthDate="19200101", StudyDate="20200601")
    ds.PatientAge = "100Y"
    out = Processor(_cfg(date_mode="keep", age_cap=False)).process(ds)
    assert str(out.PatientAge) == "100Y"
    assert str(out.PatientBirthDate) == "19200101"


def test_patient_age_is_recalculated():
    ds = make_ct(PatientBirthDate="19800101", StudyDate="20200601")
    ds.PatientAge = "000Y"                      # wrong in the source
    out = Processor(_cfg(date_mode="baseline")).process(ds)
    assert str(out.PatientAge) == "040Y"


def test_times_can_be_zeroed():
    out = Processor(_cfg(date_mode="jitter", date_jitter_days=5,
                         date_zero_times=True)).process(
        _rich_ct(PatientBirthDate="19800101"))
    assert str(out.StudyTime) == "000000"
    assert str(out.AcquisitionDateTime).endswith("000000+0100")


def test_age_string_units():
    assert dt.age_string(_d("20200101"), _d("20200115")) == "014D"
    assert dt.age_string(_d("20200101"), _d("20200501")) == "004M"
    assert dt.age_string(_d("19800101"), _d("20200101")) == "040Y"


def test_summary_names_the_date_choice():
    assert "fixed DOB 01/01/1900" in Project(date_mode="baseline").summary()
    assert "day 0 = 01/01/2000" in Project(
        date_mode="first_study").summary()
    assert "whole weeks" in Project(date_mode="jitter",
                                    date_jitter_weeks=True).summary()
