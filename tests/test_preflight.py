"""Pre-run checks shared by every workflow (deid/preflight.py)."""

from __future__ import annotations

import pytest

from deid import preflight as pf
from deid.engine import naming as nm
from deid.engine.scan import ScanResult
from deid.project import Project

ALL = pf.WORKFLOWS


def _schema():
    return nm.NamingSchema(mrn_template="{TRIAL_NAME}_{SUBJECT_ID}",
                           accession_template="{SUBJECT_ID}{STUDY_ID}",
                           trial_name="TR").to_dict()


def _good(**kw):
    return Project(name="Good", naming=_schema(), **kw)


def _scan(patients: int) -> ScanResult:
    return ScanResult(files=patients, patients={f"p{i}" for i in
                                                range(patients)})


@pytest.mark.parametrize("wf", ALL)
def test_basic_profile_runs_without_questions(wf):
    res = pf.check(_good(), wf)
    assert res.ok and res.issues() == []


@pytest.mark.parametrize("wf", [w for w in ALL if w != pf.QRDEID])
def test_no_change_refused_outside_qr(wf):
    res = pf.check(Project(name="NC", no_change=True), wf)
    assert res.refusal is not None and res.refusal.key == pf.NO_CHANGE
    assert not res.ok


def test_no_change_in_qr_is_a_phi_warning_not_a_naming_refusal():
    res = pf.check(Project(name="NC", no_change=True), pf.QRDEID)
    assert res.refusal is None
    assert [w.key for w in res.warnings] == [pf.NO_CHANGE]
    assert "PHI" in res.warnings[0].message


def test_qr_needs_a_usable_naming_schema():
    res = pf.check(Project(name="X"), pf.QRDEID)
    assert res.refusal.key == pf.NAMING and res.refusal.fix == pf.NAMING
    bad = nm.NamingSchema(mrn_template="", accession_template="{SUBJECT_ID}",
                          trial_name="TR").to_dict()
    res = pf.check(Project(name="X", naming=bad), pf.QRDEID)
    assert res.refusal.key == pf.NAMING and "Fix" in res.refusal.message
    # Other workflows don't care about the naming schema.
    assert pf.check(Project(name="X"), pf.DEID).ok


@pytest.mark.parametrize("wf", ALL)
def test_deid_off_is_warned_everywhere(wf):
    p = _good(basic_profile=False)
    res = pf.check(p, wf)
    assert res.refusal is None and res.has(pf.DEID_OFF)
    # A tag rule or a morph counts as de-identifying.
    p.morph_enabled = True
    assert not pf.check(p, wf).has(pf.DEID_OFF)


def test_deid_off_message_fits_the_workflow():
    p = _good(basic_profile=False)
    assert "in place" in pf.check(p, pf.ONDISK).warnings[0].message
    assert "naming schema" in pf.check(p, pf.QRDEID).warnings[0].message


def test_patients_merged_warning_needs_a_scan():
    p = Project(name="plain", basic_profile=True, pseudonymize=False)
    assert pf.check(p, pf.DEID).ok                    # no scan, no warning
    assert pf.check(p, pf.DEID, scan=_scan(1)).ok     # one patient: fine
    res = pf.check(p, pf.DEID, scan=_scan(3))
    (w,) = res.warnings
    assert w.key == pf.PATIENTS_MERGED and w.fix == "separate"
    assert "Keep patients separate" in w.message     # De-identify has the button
    assert "Rules" in pf.check(p, pf.QUEUE, scan=_scan(3)).warnings[0].message
    # Per-patient pseudonyms keep them apart.
    p.pseudonymize, p.pseudonym_tags = True, ["PatientID"]
    assert pf.check(p, pf.DEID, scan=_scan(3)).ok


def test_deid_off_does_not_also_warn_about_merging():
    p = Project(name="off", basic_profile=False)
    res = pf.check(p, pf.DEID, scan=_scan(3))
    assert res.has(pf.DEID_OFF)
    # Basic Profile off keeps original IDs: no merge warning on top.
    assert not res.has(pf.PATIENTS_MERGED)


def test_unknown_workflow():
    with pytest.raises(ValueError):
        pf.check(_good(), "nope")


# -- OCR on, no engine --------------------------------------------------------
@pytest.mark.parametrize("wf", [pf.DEID, pf.QUEUE])
def test_ocr_without_engine_is_warned_where_pixels_run(wf):
    p = _good(ocr_enabled=True)
    r = pf.check(p, wf, ocr_available=lambda: False)
    assert r.has(pf.OCR_MISSING) and r.refusal is None
    msg = next(i for i in r.warnings if i.key == pf.OCR_MISSING).message
    assert "NOT be removed" in msg
    assert not pf.check(p, wf, ocr_available=lambda: True).has(pf.OCR_MISSING)


@pytest.mark.parametrize("wf", [pf.ONDISK, pf.QRDEID])
def test_ocr_warning_skipped_for_tags_only_workflows(wf):
    p = _good(ocr_enabled=True)
    assert not pf.check(p, wf, ocr_available=lambda: False).has(pf.OCR_MISSING)


def test_ocr_off_never_warns():
    assert not pf.check(_good(), pf.DEID,
                        ocr_available=lambda: False).has(pf.OCR_MISSING)


def test_ocr_warning_mentions_known_regions_when_on():
    p = _good(ocr_enabled=True, pixel_regions_enabled=True)
    msg = pf.check(p, pf.DEID, ocr_available=lambda: False).warnings[0].message
    assert "Known-region blanking still runs" in msg
