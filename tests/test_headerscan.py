"""Folder PHI scan (headers): naming-pattern detection, UID roots, known
originals, content checks, skip choices, quick sampling, reports.

Synthetic DICOM only.
"""

from __future__ import annotations

import csv

import pytest
from pydicom.uid import generate_uid

from conftest import make_ct, save
from deid.engine import headerscan as hs
from deid.engine.pseudonyms import PseudonymIndex

VENDOR = "1.2.840.99999.7.1"       # a made-up scanner root


@pytest.fixture(autouse=True)
def _data(tmp_path, monkeypatch):
    monkeypatch.setenv("DEID_DATA", str(tmp_path / "data"))


def _folder(tmp_path, n=10, *, pid=lambda i: f"TR_{i:03d}",
            name=lambda i: f"TRIAL^{i:03d}", acc=lambda i: f"A{i:05d}",
            study_uid=lambda i: generate_uid(), files=3, extra=None,
            marked=True):
    """``n`` studies, one series of ``files`` files each."""
    base = tmp_path / "in"
    for i in range(1, n + 1):
        st, se = study_uid(i), generate_uid()
        for k in range(files):
            ds = make_ct(PatientID=pid(i), PatientName=name(i),
                         AccessionNumber=acc(i), StudyInstanceUID=st,
                         SeriesInstanceUID=se, PatientBirthDate="")
            ds.SOPInstanceUID = generate_uid()
            ds.file_meta.MediaStorageSOPInstanceUID = ds.SOPInstanceUID
            if marked:
                ds.PatientIdentityRemoved = "YES"
            if extra:
                for kw, v in (extra(i, k) or {}).items():
                    setattr(ds, kw, v)
            d = base / f"study{i}"
            d.mkdir(parents=True, exist_ok=True)
            save(ds, d / f"{k}.dcm")
    return base


def _scan(base, **kw):
    sc = hs.HeaderScan(**kw)
    sc.scan(sorted(base.rglob("*.dcm")), base)
    sc.judge()
    return sc


def _by_pid(sc):
    return {s.ids["PatientID"]: s for s in sc.studies.values()}


def test_consistent_scheme_passes(tmp_path):
    sc = _scan(_folder(tmp_path))
    assert sc.patterns["PatientID"].label == "TR_###"
    assert sc.patterns["PatientID"].expected
    assert sc.patterns["AccessionNumber"].expected
    assert sc.status_counts()[hs.PASS] == 10
    assert sc.summary().startswith("PHI scan passed: 10 studies")
    assert sc.marked_share() == (30, 30)


def test_outlier_breaks_the_scheme(tmp_path):
    base = _folder(tmp_path, n=12,
                   pid=lambda i: "12345678" if i == 12 else f"TR_{i:03d}")
    st = _by_pid(_scan(base))["12345678"]
    assert st.status == hs.REVIEW
    assert any("doesn't follow" in f.reason and f.keyword == "PatientID"
               for f in st.findings)


def test_other_tools_scheme_recognised(tmp_path):
    """Another tool's consistent IDs (random-looking hex) still read as a
    scheme, and its 2.25 UIDs as de-identified."""
    import uuid
    ids = {i: f"ANON-{uuid.uuid4().hex[:10]}" for i in range(1, 11)}
    base = _folder(tmp_path, pid=ids.get,
                   name=lambda i: "ANONYMIZED", acc=lambda i: "",
                   study_uid=lambda i: f"2.25.{uuid.uuid4().int}")
    sc = _scan(base)
    assert sc.patterns["PatientID"].kind == "scheme"
    assert sc.status_counts()[hs.PASS] == 10


def test_real_names_are_not_a_scheme(tmp_path):
    names = ["SMITH^JOHN", "JONES^MARY", "BROWN^ALEX", "GREEN^SAM",
             "WHITE^KIM", "BLACK^LEE", "STONE^PAT", "WOODS^JO"]
    base = _folder(tmp_path, n=8, name=lambda i: names[i - 1])
    sc = _scan(base)
    p = sc.patterns["PatientName"]
    assert p.kind == "names" and not p.expected
    assert sc.status_counts()[hs.REVIEW] == 8
    sc.choices["PatientName"] = True          # the user says: fine
    sc.judge()
    assert sc.status_counts()[hs.PASS] == 8


def test_all_digit_ids_need_confirmation(tmp_path):
    base = _folder(tmp_path, pid=lambda i: f"{1000000 + i * 7919}")
    sc = _scan(base)
    p = sc.patterns["PatientID"]
    assert p.kind == "ambiguous" and not p.expected
    assert sc.status_counts()[hs.REVIEW] == 10
    sc.choices["PatientID"] = True
    sc.judge()
    assert sc.status_counts()[hs.PASS] == 10


def test_too_few_studies_infer_nothing(tmp_path):
    sc = _scan(_folder(tmp_path, n=3))
    assert "PatientID" not in sc.patterns
    assert sc.status_counts()[hs.PASS] == 3


def test_stray_uid_root_and_skip_uids(tmp_path):
    base = _folder(tmp_path, study_uid=lambda i: (
        f"{VENDOR}.{i}" if i == 4 else generate_uid()))
    sc = _scan(base)
    st = _by_pid(sc)["TR_004"]
    assert st.status == hs.REVIEW
    assert any("UID root" in f.reason for f in st.findings)
    sc.skip_uids = True
    sc.judge()
    assert sc.status_counts()[hs.PASS] == 10


def test_dominant_vendor_root_is_a_pattern_to_confirm(tmp_path):
    """Every UID under one unknown root: either the other tool's root (the
    user confirms) or the scanner's (never re-mapped)."""
    def uid(i):
        return f"{VENDOR}.{i}"
    base = _folder(tmp_path, study_uid=uid)
    for f in base.rglob("*.dcm"):           # series + instances too
        from pydicom import dcmread
        ds = dcmread(f)
        ds.SeriesInstanceUID = f"{VENDOR}.5{ds.StudyInstanceUID[-1]}"
        ds.SOPInstanceUID = f"{VENDOR}.9{f.parent.name[-1]}{f.stem}"
        ds.file_meta.MediaStorageSOPInstanceUID = ds.SOPInstanceUID
        ds.save_as(f)
    sc = _scan(base)
    p = sc.patterns[hs.UID_FIELD]
    assert p.kind == "uids" and not p.expected
    assert sc.status_counts()[hs.REVIEW] == 10
    sc.choices[hs.UID_FIELD] = True
    sc.judge()
    assert sc.status_counts()[hs.PASS] == 10


def test_known_original_is_a_leak_even_when_skipped(tmp_path):
    idx = PseudonymIndex(":memory:")
    try:
        idx.pseudonym("p", "PatientID", "MRN-778899", "TR_")
        idx.pseudonym("p", "StudyID", "1", "S")     # too short to match
        known = idx.known_values()
    finally:
        idx.close()
    base = _folder(tmp_path, extra=lambda i, k: (
        {"StudyDescription": "follow-up MRN-778899"} if i == 2 else
        {"OtherPatientIDs": "MRN-778899"} if i == 3 else {"StudyID": "1"}))
    sc = _scan(base, known=known)
    by = _by_pid(sc)
    assert by["TR_003"].status == hs.LEAK
    assert by["TR_002"].status != hs.LEAK          # substring: not exact
    assert sc.status_counts()[hs.LEAK] == 1
    sc.skip_tags = {"(0010,1000)"}
    sc.judge()
    assert _by_pid(sc)["TR_003"].status == hs.LEAK


def test_content_checks_and_skip_tags(tmp_path):
    base = _folder(tmp_path, extra=lambda i, k: {
        1: {"StudyDescription": "CT call 555-123-4567"},
        2: {"ReferringPhysicianName": "WHO^DOCTOR"},
        3: {"PatientBirthDate": "19750312"},
        4: {"ImageComments": "seen 03/12/2020"}}.get(i))
    sc = _scan(base)
    by = _by_pid(sc)
    reasons = {p: {f.reason.split(" (")[0] for f in by[p].findings}
               for p in ("TR_001", "TR_002", "TR_003", "TR_004")}
    assert reasons == {"TR_001": {"contains a phone number"},
                       "TR_002": {"a person name"},
                       "TR_003": {"a birth date"},
                       "TR_004": {"contains a date"}}
    assert sc.status_counts()[hs.PASS] == 6
    roll = {r["tag"]: r["studies"] for r in sc.by_tag()}
    assert roll["(0008,1030)"] == 1
    sc.skip_tags = {"(0008,1030)", "(0008,0090)"}
    sc.judge()
    assert sc.status_counts()[hs.PASS] == 8


def test_dates_only_when_asked(tmp_path):
    sc = _scan(_folder(tmp_path))
    assert sc.status_counts()[hs.PASS] == 10      # StudyDate present
    sc = _scan(_folder(tmp_path / "b"), flag_dates=True)
    assert sc.status_counts()[hs.REVIEW] == 10


def test_quick_samples_first_middle_last(tmp_path):
    base = _folder(tmp_path, n=5, files=7)
    sc = _scan(base, quick=True)
    assert sc.files_read == 15
    assert "quick" in sc.summary()


def test_conflicting_ids_within_a_study(tmp_path):
    base = _folder(tmp_path, extra=lambda i, k: (
        {"PatientID": "TR_999"} if i == 5 and k == 2 else None))
    st = [s for s in _scan(base).studies.values()
          if "PatientID" in s.conflicts]
    assert len(st) == 1 and st[0].status == hs.REVIEW


def test_non_dicom_skipped_and_stop(tmp_path):
    base = _folder(tmp_path, n=2)
    (base / "notes.txt").write_text("hello")
    sc = hs.HeaderScan()
    sc.scan(sorted(p for p in base.rglob("*") if p.is_file()), base)
    assert sc.files_skipped == 1 and sc.files_read == 6

    from deid.engine.ondisk import RunControl
    ctl = RunControl()
    ctl.stop()
    sc = hs.HeaderScan()
    sc.scan(sorted(base.rglob("*.dcm")), base, control=ctl)
    assert sc.stopped and sc.files_read == 0


def test_summary_and_rollup_hold_no_values(tmp_path):
    base = _folder(tmp_path, n=6, name=lambda i: (
        "ZEBRA^QUAGGA" if i == 6 else f"TRIAL^{i:03d}"),
        extra=lambda i, k: {"StudyDescription": "ZEBRA 555-123-4567"})
    sc = _scan(base)
    assert sc.status_counts()[hs.PASS] == 0
    text = sc.summary() + repr(sc.by_tag())
    assert "ZEBRA" not in text and "555" not in text


def test_reports_in_local_folder(tmp_path):
    base = _folder(tmp_path, n=6, pid=lambda i: (
        "12345678" if i == 6 else f"TR_{i:03d}"))
    sc = _scan(base)
    ov, fd = sc.write_reports()
    assert ov.parent == tmp_path / "data" / "headerscan"
    rows = list(csv.DictReader(open(ov, encoding="utf-8")))
    assert len(rows) == 6 and rows[0]["status"] == "Needs review"
    found = list(csv.DictReader(open(fd, encoding="utf-8")))
    assert any(r["value"] == "12345678" for r in found)


def test_row_cap_keeps_counts(tmp_path, monkeypatch):
    monkeypatch.setattr(hs, "MAX_ROWS_PER_STUDY", 2)
    base = _folder(tmp_path, n=2, files=5, extra=lambda i, k: {
        "StudyDescription": "call 555-123-4567"})
    sc = _scan(base)
    assert sc.truncated
    st = next(iter(sc.studies.values()))
    assert len(st.rows) == 2
    assert any("(5 files)" in f.reason for f in st.findings)


@pytest.mark.parametrize("uid,root,known", [
    ("2.25.123456789012345678901234567890", "2.25", True),
    ("1.2.826.0.1.3680043.8.498.12345678901234", "1.2.826.0.1.3680043.8.498",
     True),
    ("1.2.840.99999.7.1.20201231.5", "1.2.840.99999.7.1", False),
])
def test_uid_root(uid, root, known):
    assert hs.uid_root(uid) == root
    assert hs.known_deid_root(root) is known


@pytest.mark.parametrize("values,label,kind", [
    ([f"TR{i:08d}" for i in range(10)], "TR########", "scheme"),
    ([f"SUBJ-{i:03d}" for i in range(10)], "SUBJ-###", "scheme"),
    ([f"{i:08d}" for i in range(10)], "########", "ambiguous"),
    (["DOE^JANE", "ROE^RICH", "LEE^ANN", "KIM^JO", "POE^ED"],
     "<letters>^<letters>", "names"),
])
def test_detect_pattern(values, label, kind):
    p = hs.detect_pattern("PatientName", values)
    assert (p.label, p.kind, p.expected) == (label, kind, kind == "scheme")


# -- findings from running against a synthetic test corpus ------------------
def test_generic_root_needs_the_marker(tmp_path):
    """pydicom's root (and 2.25) also mint ORIGINAL UIDs: without the
    de-identification marker they are not taken as re-mapped."""
    sc = _scan(_folder(tmp_path, marked=False))
    p = sc.patterns[hs.UID_FIELD]
    assert p.key[0].endswith(hs.UNMARKED) and not p.expected
    assert sc.status_counts()[hs.REVIEW] == 10
    assert all(any("no de-id marker" in f.reason for f in s.findings)
               for s in sc.studies.values())
    sc.choices[hs.UID_FIELD] = True          # the user knows better
    sc.judge()
    assert sc.status_counts()[hs.PASS] == 10
    assert _scan(_folder(tmp_path / "m")).status_counts()[hs.PASS] == 10


def test_same_value_in_every_study_needs_confirmation(tmp_path):
    """One ID in every study is a fixed replacement OR one patient's
    studies: never presumed fine when it looks like an ID or a name."""
    sc = _scan(_folder(tmp_path, pid=lambda i: "SYNTH001",
                       name=lambda i: "DOE^SYNTH"))
    for f in ("PatientID", "PatientName"):
        p = sc.patterns[f]
        assert p.kind == "constant" and not p.expected
    assert sc.status_counts()[hs.REVIEW] == 10
    assert any("same value across the folder" in f.reason
               for f in next(iter(sc.studies.values())).findings)
    sc.choices.update(PatientID=True, PatientName=True)
    sc.judge()
    assert sc.status_counts()[hs.PASS] == 10


def test_constant_word_is_a_replacement(tmp_path):
    sc = _scan(_folder(tmp_path, pid=lambda i: "ANONYMOUS",
                       name=lambda i: "ANONYMIZED"))
    assert sc.patterns["PatientName"].kind == "constant"
    assert sc.patterns["PatientName"].expected
    assert sc.status_counts()[hs.PASS] == 10


def test_marker_warning(tmp_path):
    assert _scan(_folder(tmp_path)).marker_warning() == ""
    w = _scan(_folder(tmp_path / "u", marked=False)).marker_warning()
    assert w.startswith("None of the files")
    base = _folder(tmp_path / "p", n=4, marked=False)
    _folder(base / "x", n=1)                   # 3 of 15 files marked
    w = _scan(base).marker_warning()
    assert w.startswith("Only 3 of 15") and "DOE" not in w


def test_mostly_one_value_is_still_a_constant(tmp_path):
    """13 studies of SYNTH001 and one other: one patient, not a scheme."""
    sc = _scan(_folder(tmp_path, n=12, pid=lambda i: (
        "OTHER-PID" if i == 12 else "SYNTH001")))
    p = sc.patterns["PatientID"]
    assert (p.kind, p.covered, p.total, p.expected) == ("constant", 11, 12,
                                                        False)
    st = _by_pid(sc)["OTHER-PID"]
    assert any("doesn't follow" in f.reason for f in st.findings)


def test_by_tag_export_names_study_and_value(tmp_path):
    base = _folder(tmp_path, n=8, extra=lambda i, k: (
        {"StudyDescription": f"CALL 555-123-45{i:02d}"} if i in (2, 5) else {}))
    sc = _scan(base)
    rows = sc.tag_findings()
    keys = {r["key"] for r in rows}
    phone = [r for r in rows if "555-123-45" in r["value"]]
    assert {r["patient_id"] for r in phone} == {"TR_002", "TR_005"}
    # every by_tag group has its studies, and the counts agree
    for t in sc.by_tag():
        key = (t["level"], t["tag"], t["reason"])
        assert key in keys
        assert len({r["study_uid"] for r in rows if r["key"] == key}) == \
            t["studies"]
    out = tmp_path / "by-tag.csv"
    n = sc.write_tag_csv(out)
    got = list(csv.DictReader(open(out, encoding="utf-8")))
    assert n == len(got) == len(rows)
    assert {"patient_id", "study_uid", "value", "file"} <= set(got[0])
    assert any(r["value"].startswith("CALL 555-123-45") for r in got)
    one = next(iter(keys))
    assert sc.write_tag_csv(out, {one}) == sum(r["key"] == one for r in rows)
    # the counts-only roll-up still carries no values
    assert "555" not in repr(sc.by_tag())


def test_worker_processes_match_one_process(tmp_path, monkeypatch):
    base = _folder(tmp_path, n=6, files=4, pid=lambda i: (
        "12345678" if i == 3 else f"TR_{i:03d}"),
        extra=lambda i, k: ({"StudyDescription": "CALL 555-123-4567"}
                            if i == 5 else {}))
    serial = _scan(base, workers=1)
    monkeypatch.setattr(hs, "POOL_WORTH", 0)
    monkeypatch.setattr(hs, "CHUNK_FILES", 3)
    pooled = _scan(base, workers=2)
    assert pooled.files_read == serial.files_read == 24
    assert pooled.summary() == serial.summary()
    assert sorted(map(repr, pooled.by_tag())) == \
        sorted(map(repr, serial.by_tag()))


def test_pool_failure_falls_back(tmp_path, monkeypatch):
    base = _folder(tmp_path, n=5, files=2)
    monkeypatch.setattr(hs, "POOL_WORTH", 0)

    class Broken:
        def __init__(self, *a, **k):
            raise OSError("no processes here")
    import concurrent.futures as cf
    monkeypatch.setattr(cf, "ProcessPoolExecutor", Broken)
    sc = _scan(base, workers=2)
    assert sc.files_read == 10 and not sc.stopped


def test_excel_cells():
    from deid.engine.csvtext import excel_cell
    assert excel_cell("(0008,0018)") == '="(0008,0018)"'
    assert excel_cell("(0019,109E)") == '="(0019,109E)"'
    assert excel_cell("000123") == '="000123"'
    assert excel_cell("1234567890123456") == '="1234567890123456"'
    assert excel_cell("10,20,30,40") == '="10,20,30,40"'
    assert excel_cell("12345678") == "12345678"
    assert excel_cell("-12.5") == "-12.5"
    assert excel_cell("=HYPERLINK(1)") == "'=HYPERLINK(1)"
    assert excel_cell("@SUM(A1)") == "'@SUM(A1)"
    assert excel_cell("TR_001") == "TR_001" and excel_cell(None) == ""


def test_skip_dates_hides_date_tags_only(tmp_path):
    base = _folder(tmp_path, n=6, extra=lambda i, k: {
        "PatientBirthDate": f"19{50 + i}0612",
        **({"StudyDescription": "CALL 555-123-4567"} if i == 2 else {})})
    sc = _scan(base)
    reasons = {r["reason"] for r in sc.by_tag()}
    assert "a birth date" in reasons
    sc.skip_dates = True
    sc.judge()                               # no re-read needed
    reasons = {r["reason"] for r in sc.by_tag()}
    assert not reasons & set(hs.DATE_REASONS)
    assert "contains a phone number" in reasons   # text is still checked


# -- speed: the same answers from remembered elements -----------------------
def test_remembered_elements_give_the_same_findings(tmp_path):
    """A shared Reader (values already seen) must match a fresh one, also for
    the same bytes under another tag, marker or encoding."""
    def extra(i, k):
        return {"StudyDescription": "CALL 555-123-4567" if i % 2 else "OK",
                "SeriesDescription": "CALL 555-123-4567",
                "ReferringPhysicianName": "DOE^JOHN",
                "FrameOfReferenceUID": "2.25.99",
                "PatientIdentityRemoved": "YES" if k else "NO"}
    base = _folder(tmp_path, n=4, files=3, extra=extra)
    known = {"originals": {"TR_002"}, "original_uids": {"2.25.99"}}
    for kn in (None, known):
        shared = hs.Reader(kn)
        for p in sorted(base.rglob("*.dcm")):
            assert shared.read(p, "x") == hs.read_file(p, "x", kn)


def test_private_vr_comes_from_its_own_creator(tmp_path):
    """Implicit VR: the same private bytes are text or binary depending on
    the private creator next to them, so they are never remembered."""
    from pydicom.uid import ImplicitVRLittleEndian
    out = []
    shared = hs.Reader()
    for creator in ("NOBODY KNOWN", "SIEMENS MR HEADER"):
        ds = make_ct()
        ds.file_meta.TransferSyntaxUID = ImplicitVRLittleEndian
        ds.private_block(0x51, creator, create=True).add_new(
            0x0C, "LO", "FoV 100*200")
        p = tmp_path / f"{creator}.dcm"
        ds.save_as(p, implicit_vr=True, little_endian=True,
                   enforce_file_format=True)
        got = shared.read(p, "x")
        assert got == hs.read_file(p, "x", None)
        out.append(any(f.tag == "(0051,100C)" for f in got.findings))
    assert out == [False, True]


def test_one_damaged_tag_does_not_end_the_scan(tmp_path):
    base = _folder(tmp_path, n=6, files=1)
    ds = make_ct(PatientID="TR_009", PatientName="TRIAL^009",
                 StudyInstanceUID="2.25.9", PatientBirthDate="")
    ds.PatientIdentityRemoved = "YES"
    ds.private_block(0x19, "GEMS_ACQU_01", create=True).add_new(
        0x17, "UN", b"SMITH JOHN  ")
    p = base / "bad.dcm"
    save(ds, p)
    p.write_bytes(p.read_bytes().replace(
        b"UN\x00\x00\x0c\x00\x00\x00SMITH JOHN  ",
        b"UN\x00\x00\x0b\x00\x00\x00SMITH JOHN "))
    sc = _scan(base)
    assert sc.files_read == 7
    hit = [f for f in sc.studies["2.25.9"].rows if "damaged" in f.reason]
    assert [f.value for f in hit] == ["SMITH JOHN"]
    assert "SMITH" not in sc.summary()


def test_checking_while_reading_matches_checking_first(tmp_path):
    base = _folder(tmp_path, n=3)
    (base / "notes.md").write_text("hello " * 50)
    (base / "short").write_bytes(b"x")
    first = hs.HeaderScan()
    first.scan(hs.HeaderScan.find_files(base, False), base)
    once = hs.HeaderScan()
    once.scan(hs.HeaderScan.find_files(base, False, check=False), base,
              check=True)
    assert (once.files_total, once.files_read, once.files_skipped) == (
        first.files_total, first.files_read, first.files_skipped) == (9, 9, 0)


def test_pool_while_checking_leaves_out_other_files(tmp_path, monkeypatch):
    base = _folder(tmp_path, n=3)
    (base / "notes.md").write_text("hello " * 50)
    monkeypatch.setattr(hs, "POOL_WORTH", 0)
    sc = hs.HeaderScan(workers=2)
    sc.scan(hs.HeaderScan.find_files(base, False, check=False), base,
            check=True)
    assert sc.parallel and sc.files_total == sc.files_read == 9
    assert sc.files_skipped == 0


def test_slow_opens_keep_the_order(tmp_path, monkeypatch):
    base = _folder(tmp_path, n=6, files=2)
    items = [(str(p), p.name + str(i)) for i, p in
             enumerate(sorted(base.rglob("*.dcm")))]
    want = hs.Reader().read_items(items)
    monkeypatch.setattr(hs, "_SLOW_READ", -1)       # every share is slow
    assert hs.Reader().read_items(items) == want


def test_cache_is_bounded(tmp_path, monkeypatch):
    base = _folder(tmp_path, n=6)
    monkeypatch.setattr(hs, "_CACHE_ITEMS", 5)
    r = hs.Reader()
    for p in sorted(base.rglob("*.dcm")):
        assert r.read(p, "x") == hs.read_file(p, "x", None)
        assert sum(map(len, r._cache.values())) <= 5


def test_unchecked_listing_is_light_and_names_files_the_same(tmp_path):
    """Half a million paths are held during a scan: plain strings, and the
    file names in the findings don't change."""
    base = _folder(tmp_path, n=3, extra=lambda i, k: {
        "StudyDescription": "CALL 555-123-4567"})
    files = hs.HeaderScan.find_files(base, False, check=False)
    assert files and all(type(f) is str for f in files)
    a, b = hs.HeaderScan(), hs.HeaderScan()
    a.scan(files, base, check=True)
    b.scan([hs.Path(f) for f in files], base)
    names = [sorted(f.file for s in x.studies.values() for f in s.rows)
             for x in (a, b)]
    assert names[0] == names[1] and names[0][0] == "study1/0.dcm"


# -- more workers only when they pay ----------------------------------------
def _play(crew, speed, extra_speed, files, task=50, warm=2.0):
    """Finished tasks at a given speed; returns ``[(second, action)]``."""
    now, left, joined, out = 0.0, files, None, []
    while left > 0:
        if joined is not None and now < joined + warm:
            s, extra = speed, False
        else:
            s, extra = (extra_speed, True) if joined is not None else (
                speed, False)
        now += task / s
        left -= task
        act = crew.saw(task, left, extra, now)
        if act:
            out.append((round(now), act))
            joined = now if act == "grow" else None
    return out


def test_short_scan_never_adds_workers():
    assert _play(hs._Crew(8, 8), 1000, 2000, 15_000) == []


def test_long_scan_keeps_workers_that_help():
    assert [a for _t, a in _play(hs._Crew(8, 8), 1000, 1500, 200_000)] == [
        "grow"]


@pytest.mark.parametrize("with_extra", [1000, 700])
def test_workers_that_do_not_help_are_let_go(with_extra):
    acts = _play(hs._Crew(8, 8), 1000, with_extra, 200_000)
    assert [a for _t, a in acts] == ["grow", "shrink"]
    assert acts[1][0] - acts[0][0] < 10             # and soon


def test_no_spare_cores_no_change():
    assert _play(hs._Crew(3, 0), 1000, 2000, 500_000) == []


def test_extra_workers_join_and_leave_without_losing_files(
        tmp_path, monkeypatch):
    base = _folder(tmp_path, n=4, files=3)
    files = sorted(base.rglob("*.dcm")) * 40
    for k, v in dict(POOL_WORTH=0, CHUNK_FILES=2, FIRST_WORKERS=1,
                     LONG_SCAN=0, MEASURE=0.01).items():
        monkeypatch.setattr(hs, k, v)
    for gain in (0, 1e9):                            # always / never worth it
        monkeypatch.setattr(hs, "GAIN", gain)
        sc = hs.HeaderScan(workers=2)
        seen = []
        sc.scan(files, base,
                on_progress=lambda d, n: seen.append(sc.at_once))
        assert sc.files_read == len(files) and sc.parallel
        assert 2 in seen and sc.at_once == 1
        assert (seen[-1] == 1) == (gain > 1)
