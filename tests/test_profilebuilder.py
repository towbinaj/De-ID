"""Profile Builder engine + the engine fixes it relies on.

Synthetic DICOM only.
"""

from __future__ import annotations


import pytest
from pydicom.dataset import Dataset
from pydicom.sequence import Sequence

from deid.engine import profilebuilder as pb
from deid.engine.anon_profiles import AnonRule
from deid.engine.processing import Processor
from deid.project import Project
from conftest import make_ct, save


@pytest.fixture(autouse=True)
def _data(tmp_path, monkeypatch):
    monkeypatch.setenv("DEID_DATA", str(tmp_path / "data"))


def _samples(*datasets):
    return [pb.Sample(f"f{i}.dcm", ds, pb._flatten(ds))
            for i, ds in enumerate(datasets)]


def _row(ev, keyword):
    return next(r for r in ev.rows if r.keyword == keyword)


def _with_private(ds, value="SECRET NOTE"):
    block = ds.private_block(0x0019, "ACME 1.0", create=True)
    block.add_new(0x10, "LO", value)
    return ds


# -- sampling ----------------------------------------------------------------

def test_sample_files_round_robin_across_folders(tmp_path):
    for d in ("s1", "s2", "s3"):
        (tmp_path / d).mkdir()
        for i in range(5):
            save(make_ct(), tmp_path / d / f"{i}.dcm")
    files, total = pb.sample_files([tmp_path], cap=6)
    assert total == 15 and len(files) == 6
    per_dir = {}
    for f in files:
        per_dir[f.parent.name] = per_dir.get(f.parent.name, 0) + 1
    assert per_dir == {"s1": 2, "s2": 2, "s3": 2}


def test_read_samples_skips_non_dicom(tmp_path):
    save(make_ct(), tmp_path / "a.dcm")
    (tmp_path / "b.dcm").write_bytes(b"\0" * 128 + b"DICM" + b"junk")
    got = pb.read_samples([tmp_path / "a.dcm", tmp_path / "b.dcm"])
    assert [s.label for s in got] == ["a.dcm"]


# -- baseline evaluation -----------------------------------------------------

def test_baseline_profile_has_no_residual_identifiers():
    ev = pb.evaluate(_samples(make_ct(), make_ct()), Project(name="P"))
    name = _row(ev, "PatientName")
    assert name.outcome in ("Removed", "Blanked", "Changed")
    assert name.residual != pb.PHI
    assert _row(ev, "StudyInstanceUID").how == "UID remapped"
    assert ev.residual_phi == 0
    assert _row(ev, "PatientIdentityRemoved").outcome == "Added"


def test_keep_on_an_identifier_is_flagged_residual_phi():
    ev = pb.evaluate(_samples(make_ct()), Project(name="P"),
                     edits={"00100010": ("KEEP", "")})
    r = _row(ev, "PatientName")
    assert r.outcome == "Kept" and r.action == "KEEP"
    assert r.residual == pb.PHI and "unchanged" in r.residual_reason
    assert ev.residual_phi >= 1


def test_free_text_carrying_the_name_is_flagged():
    ds = make_ct(extra={"StudyDescription": "CT HEAD FOR DOE"})
    ev = pb.evaluate(_samples(ds), Project(name="P"),
                     edits={"00081030": ("KEEP", "")})
    r = _row(ev, "StudyDescription")
    assert r.residual == pb.PHI and "name" in r.residual_reason


def test_replace_blank_remove_edits():
    ds = make_ct(extra={"StudyDescription": "CT HEAD",
                        "InstitutionName": "SOMEWHERE"})
    ev = pb.evaluate(_samples(ds), Project(name="P", basic_profile=False),
                     edits={"00081030": ("REPLACE", "RESEARCH"),
                            "00080080": ("BLANK", ""),
                            "00100040": ("REMOVE", "")})
    assert _row(ev, "StudyDescription").outcome == "Changed"
    assert _row(ev, "StudyDescription").how == "replaced"
    assert _row(ev, "InstitutionName").outcome == "Blanked"
    assert _row(ev, "PatientSex").outcome == "Removed"
    s, = _samples(ds)
    assert pb.file_values(s, ev.after[0], 0x00081030) == ("CT HEAD",
                                                         "RESEARCH")


def test_pseudonym_preview_never_touches_the_real_index(tmp_path):
    proj = Project(name="Trial", pseudonym_mode="custom",
                   pseudonym_prefix="TRIAL", pseudonym_pad=4)
    ev = pb.evaluate(_samples(make_ct(PatientID="MRN1"),
                              make_ct(PatientID="MRN2")), proj,
                     edits={"00100020": ("PSEUDONYM", "")})
    vals = {a[(0x00100020,)][2] for a in ev.after}
    assert vals == {"TRIAL_0001", "TRIAL_0002"}
    assert _row(ev, "PatientID").how == "pseudonym"
    assert not (tmp_path / "data" / "pseudonyms.sqlite3").exists()


def test_preview_restores_the_global_uid_map():
    d = pb._anon_uid_dict()
    before = dict(d)
    pb.evaluate(_samples(make_ct(), make_ct()), Project(name="P"))
    assert dict(d) == before


def test_dropped_files_are_counted():
    ds_sc = make_ct(Modality="SC")
    proj = Project(name="P", drop_rules=[{"tag": "Modality", "op": "equals",
                                          "value": "SC"}])
    ev = pb.evaluate(_samples(make_ct(), ds_sc), proj)
    assert ev.dropped == 1 and ev.status == ["ok", "dropped"]


def test_edits_do_not_mutate_the_baseline():
    proj = Project(name="P", rules=[AnonRule("00100020", "KEEP")])
    pb.evaluate(_samples(make_ct()), proj,
                edits={"00100020": ("REMOVE", "")})
    assert [(r.tag, r.action) for r in proj.rules] == [("00100020", "KEEP")]


# -- project <-> actions -----------------------------------------------------

def test_apply_edits_leaves_one_action_per_tag():
    proj = Project(name="P", rules=[AnonRule("00100020", "KEEP")],
                   remove_tags=["00100020"], pseudonymize=True,
                   pseudonym_tags=["PatientID", "AccessionNumber"])
    out = pb.apply_edits(proj, {"00100020": ("BLANK", ""),
                                "00080050": ("DEFAULT", "")})
    assert [(r.tag, r.action) for r in out.rules] == [("00100020", "BLANK")]
    assert out.remove_tags == [] and out.pseudonym_tags == []
    assert out.pseudonymize is False
    acts = pb.explicit_actions(out)
    assert acts == {"00100020": ("BLANK", "")}


def test_explicit_actions_reads_every_list():
    proj = Project(name="P", rules=[AnonRule("00081030", "REPLACE", "X")],
                   remove_tags=["00081040"], pseudonymize=True,
                   pseudonym_tags=["PatientID"], morph_enabled=True,
                   morph_key_tag="00100020", morph_target_tags=["00100010"])
    assert pb.explicit_actions(proj) == {
        "00081030": ("REPLACE", "X"), "00081040": ("REMOVE", ""),
        "00100020": ("PSEUDONYM", ""), "00100010": ("MORPH", "")}


def test_settings_are_applied_to_the_copy():
    out = pb.apply_edits(Project(name="P"), {}, {"strip_all_private": True,
                                                 "bogus_field": 1})
    assert out.strip_all_private is True and not hasattr(out, "bogus_field")


# -- engine fixes ------------------------------------------------------------

def test_private_keep_survives_at_its_exact_tag():
    proj = Project(name="P", rules=[AnonRule("00191010", "KEEP")])
    out = Processor(proj.to_receiver_config()).process(_with_private(make_ct()))
    assert out[0x00191010].value == "SECRET NOTE"
    assert out[0x00190010].value == "ACME 1.0"


def test_private_keep_without_basic_profile():
    proj = Project(name="P", basic_profile=False, remove_private=True,
                   rules=[AnonRule("00191010", "KEEP")])
    out = Processor(proj.to_receiver_config()).process(_with_private(make_ct()))
    assert out[0x00191010].value == "SECRET NOTE"


def test_strip_all_private_overrides_private_keeps():
    proj = Project(name="P", strip_all_private=True,
                   rules=[AnonRule("00191010", "KEEP")])
    out = Processor(proj.to_receiver_config()).process(_with_private(make_ct()))
    assert 0x00191010 not in out and 0x00190010 not in out


def test_rules_apply_inside_sequences():
    ds = make_ct()
    item = Dataset()
    item.PatientName = "DOE^JANE"
    item.StudyDescription = "NESTED"
    ds.OtherPatientIDsSequence = Sequence([item])
    proj = Project(name="P", basic_profile=False, remove_private=False,
                   rules=[AnonRule("00100010", "REMOVE"),
                          AnonRule("00081030", "BLANK")])
    out = Processor(proj.to_receiver_config()).process(ds)
    assert "PatientName" not in out
    nested = out.OtherPatientIDsSequence[0]
    assert "PatientName" not in nested and nested.StudyDescription == ""


def test_morph_uses_the_original_key_under_the_basic_profile(tmp_path):
    csv = tmp_path / "xw.csv"
    csv.write_text("PatientID,PatientName\nMRN1,SUBJECT^ONE\n",
                   encoding="utf-8")
    proj = Project(name="P", morph_enabled=True, morph_key_tag="00100020",
                   morph_target_tags=["00100010"], morph_file=str(csv))
    out = Processor(proj.to_receiver_config()).process(make_ct(PatientID="MRN1"))
    assert str(out.PatientName) == "SUBJECT^ONE"


def test_morph_edit_in_builder(tmp_path):
    csv = tmp_path / "xw.csv"
    csv.write_text("PatientID,PatientName\nMRN1,SUBJECT^ONE\n",
                   encoding="utf-8")
    ev = pb.evaluate(_samples(make_ct(PatientID="MRN1")), Project(name="P"),
                     edits={"00100010": ("MORPH", "")},
                     settings={"morph_key_tag": "00100020",
                               "morph_file": str(csv)})
    r = _row(ev, "PatientName")
    assert r.how == "morph" and r.residual != pb.PHI
    assert ev.after[0][(0x00100010,)][2] == "SUBJECT^ONE"


def test_morph_without_a_crosswalk_is_noted():
    ev = pb.evaluate(_samples(make_ct()), Project(name="P"),
                     edits={"00100010": ("MORPH", "")})
    assert any("Morph" in n for n in ev.notes)


def test_preview_keeps_uids_consistent_within_the_sample():
    from pydicom.uid import generate_uid
    st = generate_uid()
    ev = pb.evaluate(_samples(make_ct(StudyInstanceUID=st),
                              make_ct(StudyInstanceUID=st)), Project(name="P"))
    new = {a[(0x0020000D,)][2] for a in ev.after}
    assert len(new) == 1 and st not in new


def test_outcome_follows_the_top_level_occurrence():
    ds = make_ct()
    item = Dataset()
    item.PatientName = "DOE^JANE"
    ds.OtherPatientIDsSequence = Sequence([item])   # the profile removes this
    ev = pb.evaluate(_samples(ds), Project(name="P"),
                     edits={"00100010": ("KEEP", "")})
    r = _row(ev, "PatientName")
    assert r.outcome == "Kept" and r.mixed and r.nested


def test_describe_sample_counts_levels():
    from pydicom.dataset import Dataset

    def s(st, se):
        ds = Dataset()
        ds.StudyInstanceUID, ds.SeriesInstanceUID = st, se
        return pb.Sample("x", ds, {})
    assert pb.describe_sample([s("1", "a")]) == "1 image"
    assert pb.describe_sample([s("1", "a")] * 3) == "1 series · 3 images"
    assert pb.describe_sample([s("1", "a"), s("1", "b")]) == \
        "1 study · 2 series · 2 images"
    assert pb.describe_sample([s("1", "a"), s("2", "b")], 900) == \
        "2 studies · 2 series · 2 images (sampled from 900)"


# -- tags present in some sample files, or none --------------------------------
def _pet(with_agent: bool):
    ds = make_ct(Modality="PT")
    if with_agent:
        item = Dataset()
        item.Radiopharmaceutical = "FLUDEOXYGLUCOSE"
        item.RadionuclideTotalDose = "370000000"
        ds.RadiopharmaceuticalInformationSequence = Sequence([item])
        ds.ProtocolName = "PET WB"
    return ds


def test_rule_leaves_files_without_the_tag_alone():
    """KEEP on a tag only one study has: that study keeps it, the other is
    not given one."""
    ev = pb.evaluate(_samples(_pet(True), _pet(False)), Project(name="P"),
                     {"00180031": ("KEEP", "")})
    r = _row(ev, "Radiopharmaceutical")
    assert (r.files_before, r.files_after, r.action) == (1, 1, "KEEP")
    assert r.nested and not r.absent
    assert ev.after[1] is not None and not any(
        p[-1] == 0x00180031 for p in ev.after[1])


def test_replace_adds_the_tag_to_files_without_it():
    ev = pb.evaluate(_samples(_pet(True), _pet(False)), Project(name="P"),
                     {"00181030": ("REPLACE", "PROTOCOL")})
    r = _row(ev, "ProtocolName")
    assert (r.files_before, r.files_after) == (1, 2)
    assert "added in 1" in r.breakdown and "changed in 1" in r.breakdown


def test_rule_for_a_tag_missing_from_the_sample_stays_visible():
    """An edit (or a profile rule) on a tag no sample file has is listed,
    not silently hidden - it is still saved and still applies elsewhere."""
    proj = Project(name="P", rules=[AnonRule("00180031", "KEEP")])
    ev = pb.evaluate(_samples(_pet(False)), proj,
                     {"00181030": ("BLANK", "")})
    rows = {r.keyword: r for r in ev.rows if r.absent}
    assert set(rows) == {"Radiopharmaceutical", "ProtocolName"}
    assert rows["ProtocolName"].action == "BLANK"
    assert rows["Radiopharmaceutical"].outcome == "Not in sample"
    assert rows["Radiopharmaceutical"].files_before == 0
    keys = [r.key for r in ev.rows]
    assert keys == sorted(keys)


@pytest.mark.parametrize("action,word", [
    ("REPLACE", "adds"), ("KEEP", "left as they are"),
    ("REMOVE", "left as they are"), ("PSEUDONYM", "only files that have"),
])
def test_rule_scope_wording(action, word):
    assert word in pb.rule_scope(action)


# -- Replace if present ------------------------------------------------------
def test_replace_if_present_never_adds_the_tag():
    for with_agent, expect in ((True, "PROTOCOL"), (False, None)):
        ds = _pet(with_agent)
        proj = Project(name="P", rules=[
            AnonRule("00181030", "REPLACE_IF_PRESENT", "PROTOCOL"),
            AnonRule("00180031", "REPLACE_IF_PRESENT", "AGENT")])
        out = Processor(proj.to_receiver_config(),
                        isolated_uids=True).process(ds)
        assert getattr(out, "ProtocolName", None) == expect
        seq = getattr(out, "RadiopharmaceuticalInformationSequence", None)
        if with_agent:                       # nested occurrence replaced too
            assert seq[0].Radiopharmaceutical == "AGENT"
        assert "Radiopharmaceutical" not in out      # never added on top


def test_replace_if_present_in_the_preview():
    ev = pb.evaluate(_samples(_pet(True), _pet(False)), Project(name="P"),
                     {"00181030": ("REPLACE_IF_PRESENT", "PROTOCOL")})
    r = _row(ev, "ProtocolName")
    assert (r.files_before, r.files_after) == (1, 1)
    assert r.action == "REPLACE_IF_PRESENT" and r.value == "PROTOCOL"
    assert r.outcome == "Changed" and not r.breakdown
    saved = pb.apply_edits(Project(name="P"),
                           {"00181030": ("REPLACE_IF_PRESENT", "PROTOCOL")})
    assert [(x.tag, x.action, x.value) for x in saved.rules] == [
        ("00181030", "REPLACE_IF_PRESENT", "PROTOCOL")]
    assert pb.explicit_actions(saved)["00181030"] == ("REPLACE_IF_PRESENT",
                                                      "PROTOCOL")


def test_replace_if_present_saves_and_loads():
    p = Project(name="P", rules=[AnonRule("00181030", "REPLACE_IF_PRESENT",
                                          "X")])
    back = Project.from_dict(p.to_dict())
    assert [(r.tag, r.action, r.value) for r in back.rules] == [
        ("00181030", "REPLACE_IF_PRESENT", "X")]
    assert ("00181030", "REPLACE_IF_PRESENT", "X") in \
        p.to_receiver_config().custom_rules
