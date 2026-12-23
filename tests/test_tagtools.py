"""Tag Lister / Tag Compare engine (vendored from the DICOM Toolkit).

Synthetic DICOM only.
"""

from __future__ import annotations

import csv

import pytest
from pydicom.dataset import Dataset
from pydicom.sequence import Sequence
from pydicom.uid import generate_uid

from deid.engine import compare, phitags, tagclass, validity
from conftest import make_ct, save


# -- compare -----------------------------------------------------------------

def test_diff_detects_same_different_and_only():
    a = make_ct(PatientName="DOE^JANE")
    b = make_ct(PatientName="DOE^JOHN")
    a.StudyDescription = "CT HEAD"
    b.StudyDescription = "CT HEAD"       # same in both
    b.BodyPartExamined = "HEAD"          # only in B
    rows = {r.keyword: r for r in compare.diff_datasets(a, b) if r.keyword}
    assert rows["PatientName"].status == "different"
    assert rows["StudyDescription"].status == "same"
    assert rows["BodyPartExamined"].status == "only_b"


def test_load_side_series_summary(tmp_path):
    series = generate_uid()
    study = generate_uid()
    for i in range(3):
        save(make_ct(StudyInstanceUID=study, SeriesInstanceUID=series,
                     InstanceNumber=i + 1), tmp_path / f"{i}.dcm")
    ds, summ = compare.load_side([tmp_path], mode="series", label="A")
    assert summ.instances == 3 and summ.series == 1 and summ.studies == 1
    assert ds is not None


def test_enumerate_groups_series_in_one_folder(tmp_path):
    # Two series mixed in ONE folder -> two selectable groups.
    study = generate_uid()
    s1, s2 = generate_uid(), generate_uid()

    def ct(series, num, name):
        ds = make_ct(StudyInstanceUID=study, SeriesInstanceUID=series)
        ds.SeriesNumber = num
        save(ds, tmp_path / name)

    ct(s1, 1, "s1_0.dcm")
    ct(s1, 1, "s1_1.dcm")
    ct(s2, 2, "s2_0.dcm")
    groups = compare.enumerate_groups([tmp_path], "series")
    assert len(groups) == 2
    keys = {g.key for g in groups}
    assert keys == {s1, s2}
    by_key = {g.key: g for g in groups}
    assert by_key[s1].instances == 2 and by_key[s2].instances == 1
    assert any("Series 1" in g.label for g in groups)


def test_enumerate_groups_studies(tmp_path):
    st1, st2 = generate_uid(), generate_uid()
    save(make_ct(StudyInstanceUID=st1, SeriesInstanceUID=generate_uid()),
         tmp_path / "a.dcm")
    save(make_ct(StudyInstanceUID=st2, SeriesInstanceUID=generate_uid()),
         tmp_path / "b.dcm")
    groups = compare.enumerate_groups([tmp_path], "studies")
    assert {g.key for g in groups} == {st1, st2}


def test_load_side_flags_multiple_series(tmp_path):
    study = generate_uid()
    save(make_ct(StudyInstanceUID=study, SeriesInstanceUID=generate_uid()),
         tmp_path / "a.dcm")
    save(make_ct(StudyInstanceUID=study, SeriesInstanceUID=generate_uid()),
         tmp_path / "b.dcm")
    _, summ = compare.load_side([tmp_path], mode="series", label="A")
    assert summ.series == 2 and "representative" in summ.note


def test_csv_safe_neutralises_formula_injection():
    # Assessment F13/T26: tag values written to CSV must not be evaluated as
    # spreadsheet formulas. Risky leading characters get an apostrophe prefix.
    for payload in ("=cmd|' /c calc'!A1", "+1+2", "-2+3", "@SUM(A1)",
                    "\ttabbed", "\rcarriage"):
        assert compare.csv_safe(payload) == "'" + payload
    # Ordinary values (and empties) are returned unchanged.
    assert compare.csv_safe("DOE^JANE") == "DOE^JANE"
    assert compare.csv_safe("20200101") == "20200101"
    assert compare.csv_safe("") == ""
    assert compare.csv_safe(None) == ""
    assert compare.csv_safe(42) == "42"


def test_write_csv_escapes_every_cell(tmp_path):
    # T26: the engine CSV writer is the single export path and must neutralise
    # formula injection in ANY column, including a crafted keyword, not just the
    # tag values a GUI caller happens to escape.
    rows = [
        compare.DiffRow(tag="(0010,0010)", keyword="=EVIL()", cls="phi",
                        a="=cmd|'/c calc'!A1", b="DOE^JANE", status="different"),
    ]
    out = tmp_path / "cmp.csv"
    compare.write_csv(rows, out)

    parsed = list(csv.reader(out.open(encoding="utf-8")))
    assert parsed[0] == ["status", "class", "tag", "keyword", "A", "B"]
    body = parsed[1]
    # the crafted keyword and the risky A value are both prefixed; B is untouched
    assert body[3] == "'=EVIL()"
    assert body[4] == "'=cmd|'/c calc'!A1"
    assert body[5] == "DOE^JANE"
    # no field in the file begins with a raw formula trigger
    for cell in body:
        assert not cell[:1] in ("=", "+", "-", "@")


# --- Tag Lister snapshot: export a header, load it back as a compare side -----

def test_tags_snapshot_roundtrips_into_compare(tmp_path):
    # A Tag Lister CSV export of a file, loaded back as a snapshot, must diff
    # identical against that same file (so "export then compare" is faithful).
    src = tmp_path / "a.dcm"
    save(make_ct(PatientName="DOE^JANE", StudyDescription="CT HEAD"), src)
    out = tmp_path / "a_tags.csv"
    compare.write_tags_csv(compare.list_tags(src, max_value_len=None), out)

    snap, summ = compare.read_tags_snapshot(out)
    assert summ.note == "Tag Lister snapshot" and summ.instances == 1
    assert snap[(0x0010, 0x0010)][0] == "PatientName"
    assert snap[(0x0010, 0x0010)][1] == "DOE^JANE"

    live = compare.dataset_tags(compare.read_one(src))
    rows = compare.diff_maps(snap, live)
    assert rows and all(r.status == "same" for r in rows)


def test_tags_snapshot_detects_a_changed_value(tmp_path):
    a = tmp_path / "a.dcm"
    save(make_ct(PatientName="DOE^JANE"), a)
    out = tmp_path / "a_tags.csv"
    compare.write_tags_csv(compare.list_tags(a, max_value_len=None), out)
    snap, _ = compare.read_tags_snapshot(out)

    other = compare.dataset_tags(make_ct(PatientName="DOE^JOHN"))
    rows = {r.keyword: r for r in compare.diff_maps(snap, other) if r.keyword}
    assert rows["PatientName"].status == "different"


def test_tags_snapshot_strips_formula_guard(tmp_path):
    # A value that begins with a formula trigger is guarded on write (apostrophe)
    # and must come back byte-for-byte on read, so it still compares equal.
    rows = [compare.TagRow(tag="(0008,103E)", keyword="SeriesDescription",
                           vr="LO", value="=SUM(A1)")]
    out = tmp_path / "s.csv"
    compare.write_tags_csv(rows, out)
    assert out.read_text(encoding="utf-8").splitlines()[1].count("'=SUM") == 1

    snap, _ = compare.read_tags_snapshot(out)
    assert snap[(0x0008, 0x103E)][1] == "=SUM(A1)"


def test_read_tags_snapshot_rejects_non_export(tmp_path):
    bad = tmp_path / "notes.csv"
    bad.write_text("foo,bar\n1,2\n", encoding="utf-8")
    with pytest.raises(ValueError):
        compare.read_tags_snapshot(bad)


def test_read_tags_snapshot_ignores_sequence_item_rows(tmp_path):
    # Only exact top-level (gggg,eeee) rows are kept; indented sequence-item
    # rows (as Tag Lister writes them) are skipped.
    rows = [
        compare.TagRow(tag="(0040,0275)", keyword="RequestAttributesSequence",
                       vr="SQ", value="<sequence, 1 item(s)>"),
        compare.TagRow(tag="  item0 (0040,0009)", keyword="ScheduledProcedureStepID",
                       vr="SH", value="STEP1"),
        compare.TagRow(tag="(0010,0020)", keyword="PatientID", vr="LO",
                       value="MRN1"),
    ]
    out = tmp_path / "s.csv"
    compare.write_tags_csv(rows, out)
    snap, _ = compare.read_tags_snapshot(out)
    assert set(snap) == {(0x0040, 0x0275), (0x0010, 0x0020)}


def test_list_tags_walks_sequences_and_clips(tmp_path):
    ds = make_ct()
    item = Dataset()
    item.PatientName = "NESTED^NAME"
    ds.OtherPatientIDsSequence = Sequence([item])
    ds.StudyDescription = "X" * 300
    p = tmp_path / "a.dcm"
    save(ds, p)
    rows = compare.list_tags(p)
    tags = [r.tag for r in rows]
    assert "(0010,1002)" in tags
    assert any(t.startswith("  item0 (0010,0010)") for t in tags)
    desc = next(r for r in rows if r.keyword == "StudyDescription")
    assert desc.value.endswith("...") and len(desc.value) == 123
    full = next(r for r in compare.list_tags(p, max_value_len=None)
                if r.keyword == "StudyDescription")
    assert full.value == "X" * 300
    # Pixel data is never read.
    assert "(7FE0,0010)" not in tags


def test_expand_sources_finds_dicom_and_skips_other_files(tmp_path):
    save(make_ct(), tmp_path / "a.dcm")
    (tmp_path / "sub").mkdir()
    save(make_ct(), tmp_path / "sub" / "b")
    (tmp_path / "notes.txt").write_text("hello")
    (tmp_path / "junk.bin").write_bytes(b"not dicom")
    found = compare.expand_sources([tmp_path, tmp_path / "a.dcm"])
    assert sorted(f.name for f in found) == ["a.dcm", "b"]


# -- validity ----------------------------------------------------------------

def test_status_buckets():
    assert validity.status("PN", "DOE^JANE") == "valid"
    assert validity.status("AS", "BADAGE") == "error"           # bad VR value
    assert validity.status("SQ", "<seq>") == "na"
    assert validity.status("PN", "X", "TagUnexpected") == "warn"
    assert validity.status("PN", "", "TagEmpty") == "error"


def test_worst():
    assert validity.worst("valid", "error") == "error"
    assert validity.worst("valid", "warn") == "warn"
    assert validity.worst("na", "valid") == "valid"
    assert validity.worst("na", "na") == "na"


def test_compare_rows_carry_validity():
    a = make_ct(); b = make_ct()
    b.PatientAge = "ALSOBAD"        # error on the B side
    rows = {r.keyword: r for r in compare.diff_datasets(a, b) if r.keyword}
    assert rows["PatientName"].validity == "valid"
    assert rows["PatientAge"].validity == "error"


def test_validate_catches_bad_value_for_vr():
    assert validity.validate("CS", "ISO_IR 100") == (True, "")
    ok, msg = validity.validate("DA", "20201301")  # month 13
    assert not ok and msg
    ok, msg = validity.validate("DA", "20210230")  # Feb 30
    assert not ok and "calendar" in msg
    assert validity.validate("CS", "") == (True, "")


# -- tagclass ----------------------------------------------------------------

def test_classify_known_tags():
    assert tagclass.classify(0x0010, 0x0010) == tagclass.PATIENT      # PatientName
    assert tagclass.classify(0x0020, 0x000D) == tagclass.STUDY        # StudyInstanceUID
    assert tagclass.classify(0x0008, 0x0050) == tagclass.STUDY        # AccessionNumber
    assert tagclass.classify(0x0020, 0x000E) == tagclass.SERIES       # SeriesInstanceUID
    assert tagclass.classify(0x0008, 0x0060) == tagclass.SERIES       # Modality
    assert tagclass.classify(0x0008, 0x0080) == tagclass.EQUIPMENT    # InstitutionName
    assert tagclass.classify(0x0020, 0x0052) == tagclass.FRAME        # FrameOfReferenceUID
    assert tagclass.classify(0x0008, 0x0018) == tagclass.IMAGE        # SOPInstanceUID
    assert tagclass.classify(0x0028, 0x0010) == tagclass.IMAGE        # Rows (group default)
    assert tagclass.classify(0x7FE0, 0x0010) == tagclass.IMAGE        # PixelData
    assert tagclass.classify(0x0002, 0x0010) == tagclass.OTHER        # TransferSyntax (meta)


def test_private_group_is_private():
    assert tagclass.classify(0x0009, 0x0010) == tagclass.PRIVATE
    assert tagclass.classify(0x0029, 0x1010) == tagclass.PRIVATE


def test_classify_from_string_ignores_item_prefix():
    assert tagclass.classify_tag_str("(0010,0010)") == tagclass.PATIENT
    assert tagclass.classify_tag_str("  item0 (0008,0060)") == tagclass.SERIES
    assert tagclass.classify_tag_str("garbage") == tagclass.OTHER


# -- PHI flagging ------------------------------------------------------------

def test_classify_person_name_is_identity():
    assert phitags.classify(0x0010, 0x0010, "PN", "PatientName")[0] == phitags.IDENTITY
    # A PN anywhere counts, even a physician name the profile only deletes.
    assert phitags.classify(0x0008, 0x0090, "PN",
                        "ReferringPhysicianName")[0] == phitags.IDENTITY


def test_classify_uses_ps315_basic_profile():
    assert phitags.classify(0x0010, 0x0020, "LO", "PatientID")[0] == phitags.IDENTITY
    assert phitags.classify(0x0008, 0x0050, "SH",
                        "AccessionNumber")[0] == phitags.IDENTITY
    # UID actions are linkage (quasi), not direct identity.
    assert phitags.classify(0x0020, 0x000D, "UI",
                        "StudyInstanceUID")[0] == phitags.QUASI


def test_classify_date_heuristic_is_quasi():
    # A date/time VR not otherwise in the identity set -> quasi-identifier.
    assert phitags.classify(0x0014, 0x0102, "DA",
                        "SecondaryReviewDate")[0] == phitags.QUASI


def test_classify_private_and_overlay_and_freetext_are_possible():
    assert phitags.classify(0x0009, 0x0010, "LO", "")[0] == phitags.POSSIBLE
    assert phitags.classify(0x6000, 0x3000, "OW",
                        "OverlayData")[0] == phitags.POSSIBLE
    assert phitags.classify(0x0020, 0x4000, "LT",
                        "ImageComments")[0] == phitags.POSSIBLE


def test_classify_technical_tag_is_clear():
    assert phitags.classify(0x0028, 0x0010, "US", "Rows")[0] == phitags.CLEAR


def test_diff_rows_carry_vr_for_phi_flagging():
    a = compare.dataset_tags(make_ct(PatientName="DOE^JANE"))
    b = compare.dataset_tags(make_ct(PatientName="DOE^JOHN"))
    rows = {r.keyword: r for r in compare.diff_maps(a, b) if r.keyword}
    name = rows["PatientName"]
    assert name.vr == "PN"
    assert phitags.classify(0x0010, 0x0010, name.vr, name.keyword)[0] == \
        phitags.IDENTITY
    assert rows["StudyDate"].vr == "DA"
