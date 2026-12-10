"""Object-type keep/delete filters. Synthetic headers only."""

from __future__ import annotations

from pydicom.dataset import Dataset

from deid.engine import objectrules as orl
from deid.project import Project

S = "1.2.840.10008.5.1.4.1.1."


def _ds(sop, modality="CT", desc="", image_type=None, concept=None):
    ds = Dataset()
    ds.SOPClassUID = sop
    ds.Modality = modality
    ds.SeriesDescription = desc
    if image_type:
        ds.ImageType = image_type
    if concept:
        item = Dataset()
        item.CodeValue, item.CodeMeaning = concept
        ds.ConceptNameCodeSequence = [item]
    return ds


def test_classify_by_sop_class():
    assert orl.classify(_ds(S + "2")) is None                 # CT image
    assert orl.classify(_ds(S + "88.59", "KO")) == "ko"
    assert orl.classify(_ds(S + "11.1", "PR")) == "pr"
    assert orl.classify(_ds(S + "88.22", "SR")) == "sr"
    assert orl.classify(_ds(S + "7", "OT")) == "sc"
    assert orl.classify(_ds(S + "7.4", "OT")) == "sc"
    assert orl.classify(_ds(S + "88.67", "SR")) == "dose"
    assert orl.classify(_ds(S + "104.1", "DOC")) == "scanned_doc"


def test_dose_sr_by_concept_and_dose_screen_sc():
    assert orl.classify(_ds(S + "88.33", "SR",
                            concept=("113701", "X-Ray Radiation Dose Report"))
                        ) == "dose"
    assert orl.classify(_ds(S + "7", "CT", "Dose Report")) == "dose"
    assert orl.classify(_ds(S + "2", "CT", "PATIENT PROTOCOL",
                            ["DERIVED", "SECONDARY", "SCREEN SAVE"])) == "dose"


def test_keywords_only_hit_secondary_objects():
    # A primary CT series that happens to say "dose" is still an image.
    assert orl.classify(_ds(S + "2", "CT", "LOW DOSE CHEST",
                            ["ORIGINAL", "PRIMARY", "AXIAL"])) is None
    assert orl.classify(_ds(S + "7", "OT", "Face Sheet")) == "face_sheet"
    assert orl.classify(_ds(S + "7", "OT", "Scanned requisition")) \
        == "scanned_doc"
    assert orl.classify(_ds(S + "7", "OT", "Outside report"),
                        {"scanned_doc": "OUTSIDE"}) == "scanned_doc"


def test_category_rules_respect_precedence():
    rules = orl.category_rules({"sc": "drop", "dose": "keep"})
    dose_sc = _ds(S + "7", "CT", "Dose Report")
    plain_sc = _ds(S + "7", "OT", "Screenshot")
    assert orl.evaluate(dose_sc, rules) is None               # dose is kept
    assert orl.evaluate(plain_sc, rules).action == "drop"


def test_unmentioned_types_are_deleted_by_default():
    rules = orl.category_rules({})
    assert {r.value for r in rules} == {k for k, _ in orl.CATEGORIES}
    assert {r.value: r.action for r in rules}["burned_in"] == "quarantine"
    assert all(r.action == "drop" for r in rules if r.value != "burned_in")
    assert orl.evaluate(_ds(S + "88.59", "KO"), rules).action == "drop"
    assert orl.evaluate(_ds(S + "2"), rules) is None          # images stay
    keep_all = {k: "keep" for k, _ in orl.CATEGORIES}
    assert orl.category_rules(keep_all) == []


def test_project_effective_rules_round_trip():
    keep = {k: "keep" for k, _ in orl.CATEGORIES}
    p = Project(name="x", object_filters={**keep, "ko": "drop",
                                          "pr": "quarantine"},
                object_keywords={"face_sheet": "INTAKE"},
                drop_rules=[{"tag": "Modality", "op": "equals",
                             "value": "MR"}])
    q = Project.from_dict(p.to_dict())
    rules = q.effective_drop_rules()
    assert [r.op for r in rules] == ["equals", "category", "category"]
    assert rules[1].keywords["face_sheet"] == "INTAKE"
    assert orl.evaluate(_ds(S + "11.1", "PR"), rules).action == "quarantine"
    # Rules serialize (they're passed to worker code as dicts too).
    assert orl.parse_rules([r.to_dict() for r in rules])[2].value == "pr"


def _flagged(sop=S + "6.1", modality="US"):
    ds = _ds(sop, modality)
    ds.BurnedInAnnotation = "YES"
    return ds


def test_photos_and_video():
    assert orl.classify(_ds(S + "77.1.4", "XC")) == "photo_video"
    assert orl.classify(_ds(S + "77.1.4.1", "XC")) == "photo_video"
    assert orl.classify(_ds(S + "77.1.1.1", "ES")) == "photo_video"
    assert orl.classify(_ds(S + "7", "XC")) == "photo_video"   # XC as SC
    assert orl.classify(_ds(S + "77.1.1", "ES")) is None       # endo still


def test_burned_in_annotation():
    assert orl.classify(_flagged()) == "burned_in"
    no = _ds(S + "6.1", "US")
    no.BurnedInAnnotation = "NO"
    assert orl.classify(no) is None
    # A flagged SC is "burned-in" (checked before SC); a flagged dose screen
    # is still a dose report (dose / documents / photos come first).
    assert orl.classify(_flagged(S + "7", "OT")) == "burned_in"
    dose = _flagged(S + "7", "CT")
    dose.SeriesDescription = "Dose Report"
    assert orl.classify(dose) == "dose"


def test_burned_in_defaults_to_quarantine_and_can_be_kept():
    rules = orl.category_rules({})
    assert orl.evaluate(_flagged(), rules).action == "quarantine"
    assert orl.evaluate(_flagged(), orl.category_rules(
        {"burned_in": "keep"})) is None
    assert orl.default_filter("burned_in") == "quarantine"
    assert orl.default_filter("sc") == "drop"
