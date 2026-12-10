"""Study-level pixel-scan report: statuses, grouping, and CSV writers."""

from __future__ import annotations

import csv
from pathlib import Path

import numpy as np
import pytest
from pydicom import dcmread
from pydicom.dataset import Dataset, FileMetaDataset
from pydicom.uid import generate_uid, ExplicitVRLittleEndian, CTImageStorage

from deid import pixelscan
from deid.pixelscan import InstanceReport, instance_status, build_studies
from conftest import make_ct, save


def test_scan_applies_known_regions_with_provenance(tmp_path):
    """Known-region pass blanks a matched device's rectangle, writes a corrected
    copy without OCR, and reports the rule-blank count separately."""
    script = tmp_path / "pix.script"
    script.write_text('{ Modality.equals("CT") }\n(0,0,2,2)\n', encoding="utf-8")
    src = tmp_path / "in"
    src.mkdir()
    save(make_ct(), src / "a.dcm")
    out = tmp_path / "out"

    studies = pixelscan.scan_studies(
        [src / "a.dcm"], redact=False, out_dir=str(out),
        pixel_regions=True, pixel_regions_script=str(script))

    st = studies[0]
    assert st.n_region_redacted >= 1        # blanked by a known-region rule
    assert st.n_redacted == 0               # OCR redaction was off
    inst = st.series[0].instances[0]
    assert inst.out_path and Path(inst.out_path).exists()
    assert inst.status == pixelscan.STATUS_CORRECTED

    ov = tmp_path / "ov.csv"
    pixelscan.write_overview_csv(studies, ov)
    rows = list(csv.DictReader(open(ov, newline="", encoding="utf-8")))
    assert int(rows[0]["region_redacted"]) >= 1
    assert int(rows[0]["ocr_redacted"]) == 0


def test_scan_without_regions_leaves_region_count_zero(tmp_path):
    src = tmp_path / "in"
    src.mkdir()
    save(make_ct(), src / "a.dcm")
    out = tmp_path / "out"
    studies = pixelscan.scan_studies([src / "a.dcm"], redact=True,
                                     out_dir=str(out))
    assert studies[0].n_region_redacted == 0
from deid.engine import ocr
from conftest import make_ct, save


def _solid_ct(path, study, series, sop, value=1000, rows=16, cols=16):
    """A small CT whose pixels are all ``value`` (so a blanked box is visible)."""
    ds = Dataset()
    ds.PatientID = "P1"
    ds.StudyInstanceUID = study
    ds.SeriesInstanceUID = series
    ds.SOPInstanceUID = sop
    ds.SOPClassUID = CTImageStorage
    ds.Modality = "CT"
    ds.Rows, ds.Columns = rows, cols
    ds.BitsAllocated = ds.BitsStored = 16
    ds.HighBit = 15
    ds.PixelRepresentation = 0
    ds.SamplesPerPixel = 1
    ds.PhotometricInterpretation = "MONOCHROME2"
    ds.PixelData = np.full((rows, cols), value, dtype=np.uint16).tobytes()
    fm = FileMetaDataset()
    fm.MediaStorageSOPClassUID = ds.SOPClassUID
    fm.MediaStorageSOPInstanceUID = ds.SOPInstanceUID
    fm.TransferSyntaxUID = ExplicitVRLittleEndian
    ds.file_meta = fm
    ds.save_as(str(path), enforce_file_format=True)
    return str(path)


def _inst(study, series, cat_counts, redacted=0, **kw):
    findings = []
    for cat, n in cat_counts.items():
        findings += [{"category": cat, "text": f"{cat}{i}", "conf": 90,
                      "box": (0, 1, 0, 1)} for i in range(n)]
    return InstanceReport(
        path=kw.get("path", "f.dcm"), sop=kw.get("sop", "1"),
        study_uid=study, series_uid=series,
        series_number=kw.get("series_number", "1"), series_desc="", modality="US",
        accession=kw.get("accession", "ACC"), patient_id="MRN",
        findings=findings, redacted=redacted)


def test_instance_status_rules():
    assert instance_status(0, 0, 0) == pixelscan.STATUS_PASS
    assert instance_status(2, 0, 2) == pixelscan.STATUS_CORRECTED   # PHI fixed
    assert instance_status(2, 0, 0) == pixelscan.STATUS_REVIEW      # PHI unfixed
    assert instance_status(0, 1, 0) == pixelscan.STATUS_REVIEW      # suspect
    assert instance_status(3, 1, 3) == pixelscan.STATUS_REVIEW      # suspect wins


def test_build_studies_groups_and_rolls_up_status():
    insts = [
        _inst("S1", "A", {"name": 1}, redacted=1, accession="ACC1"),   # corrected
        _inst("S1", "B", {}, redacted=0),                              # pass
        _inst("S2", "C", {"suspect": 1}),                              # review
    ]
    studies = build_studies(insts)
    assert len(studies) == 2
    s1 = next(s for s in studies if s.study_uid == "S1")
    assert s1.n_series == 2 and s1.accession == "ACC1"
    assert s1.status == pixelscan.STATUS_CORRECTED       # worst of corrected/pass
    s2 = next(s for s in studies if s.study_uid == "S2")
    assert s2.status == pixelscan.STATUS_REVIEW


def test_build_studies_orders_images_by_instance_number():
    def inst(path, num):
        return InstanceReport(path=path, sop=path, study_uid="S1",
                              series_uid="A", series_number="1", series_desc="",
                              modality="MR", instance_number=num)
    studies = build_studies([inst("c", "10"), inst("a", "2"), inst("z", ""),
                             inst("b", "9")])
    assert [i.path for i in studies[0].series[0].instances] == ["a", "b", "c",
                                                                "z"]


def test_overview_csv(tmp_path):
    studies = build_studies([
        _inst("S1", "A", {"name": 2}, redacted=2, accession="ACC1")])
    path = tmp_path / "ov.csv"
    pixelscan.write_overview_csv(studies, path)
    with open(path, newline="", encoding="utf-8") as fh:
        rows = list(csv.reader(fh))
    assert rows[0] == pixelscan._OVERVIEW_COLS
    row = dict(zip(rows[0], rows[1]))
    assert row["accession"] == "ACC1" and row["phi_hits"] == "2"
    assert row["ocr_redacted"] == "2" and row["region_redacted"] == "0"
    assert row["status"] == pixelscan.STATUS_CORRECTED


def test_findings_csv_marks_redacted(tmp_path):
    studies = build_studies([
        _inst("S1", "A", {"name": 1}, redacted=1),
        _inst("S2", "C", {"suspect": 1}, redacted=0)])
    path = tmp_path / "fn.csv"
    n = pixelscan.write_findings_csv(studies, path)
    assert n == 2
    with open(path, newline="", encoding="utf-8") as fh:
        rows = list(csv.reader(fh))
    by_cat = {r[6]: r for r in rows[1:]}        # category column
    assert by_cat["name"][10] == "yes"          # redacted flag set for PHI
    assert by_cat["suspect"][10] == ""          # suspects never auto-redacted


def test_default_report_paths_are_local(tmp_path, monkeypatch):
    monkeypatch.setenv("DEID_DATA", str(tmp_path))
    ov, fn = pixelscan.default_report_paths()
    assert ov.parent.name == "pixelscan" and fn.parent.name == "pixelscan"
    assert ov.name.endswith("_overview.csv") and fn.name.endswith("_findings.csv")
    assert ov.name.startswith("PixelPHIScan_") and fn.name.startswith("PixelPHIScan_")


def test_findings_csv_records_adjudication(tmp_path):
    studies = build_studies([
        _inst("S1", "A", {"suspect": 2}, accession="ACC1")])
    adj = {
        pixelscan.adjudication_key("S1", "A", "suspect", "suspect0"): "phi",
        pixelscan.adjudication_key("S1", "A", "suspect", "suspect1"): "ok",
    }
    path = tmp_path / "fn.csv"
    pixelscan.write_findings_csv(studies, path, adj)
    with open(path, newline="", encoding="utf-8") as fh:
        rows = list(csv.reader(fh))
    assert rows[0] == pixelscan._DETAIL_COLS
    assert rows[0][-1] == "adjudicated"
    ti, ai = rows[0].index("text"), rows[0].index("adjudicated")
    by_text = {r[ti]: r[ai] for r in rows[1:]}
    assert by_text["suspect0"] == "phi"
    assert by_text["suspect1"] == "ok"


def test_findings_csv_adjudication_blank_by_default(tmp_path):
    studies = build_studies([_inst("S1", "A", {"suspect": 1})])
    path = tmp_path / "fn.csv"
    pixelscan.write_findings_csv(studies, path)
    with open(path, newline="", encoding="utf-8") as fh:
        rows = list(csv.reader(fh))
    assert rows[1][-1] == ""          # no decision -> empty adjudicated cell


def test_ocr_redact_boxes_blanks_region(tmp_path):
    src = _solid_ct(tmp_path / "r.dcm", "S", "E", "X", value=500)
    ds = dcmread(src)
    assert ocr.redact_boxes(ds, [(1, 3, 1, 3)]) == 1
    arr = ds.pixel_array
    assert (arr[1:4, 1:4] == 0).all()     # box (y0:y1+1, x0:x1+1) blanked
    assert arr[0, 0] == 500               # outside the box untouched
    assert ocr.redact_boxes(ds, []) == 0  # nothing to do


def test_redact_adjudicated_cleans_confirmed_phi(tmp_path):
    study, series, sop = "ST1", "SE1", "SOP1"
    src = _solid_ct(tmp_path / "in.dcm", study, series, sop, value=1000)
    inst = InstanceReport(
        path=src, sop=sop, study_uid=study, series_uid=series,
        series_number="1", series_desc="", modality="CT",
        findings=[{"category": "suspect", "text": "SUSPECT", "conf": 90,
                   "box": (2, 5, 3, 6)}], redacted=0)
    studies = build_studies([inst])
    adj = {pixelscan.adjudication_key(study, series, "suspect", "SUSPECT"): "phi"}
    out = tmp_path / "out"
    summary = pixelscan.redact_adjudicated(studies, adj, out, Path(src).parent)
    assert summary["instances"] == 1 and summary["boxes"] == 1
    assert inst.out_path and Path(inst.out_path).exists()
    assert inst.redacted == 1
    assert any(f.get("cleaned") for f in inst.findings)   # tagged handled
    arr = dcmread(inst.out_path).pixel_array
    assert (arr[2:6, 3:7] == 0).all()     # confirmed box blanked in the output
    assert arr[0, 0] == 1000              # rest of the image preserved


def test_redact_adjudicated_only_touches_phi(tmp_path):
    study, series, sop = "ST2", "SE2", "SOP2"
    src = _solid_ct(tmp_path / "in2.dcm", study, series, sop, value=800)
    inst = InstanceReport(
        path=src, sop=sop, study_uid=study, series_uid=series,
        series_number="1", series_desc="", modality="CT",
        findings=[{"category": "suspect", "text": "KEEP", "conf": 90,
                   "box": (2, 5, 3, 6)}], redacted=0)
    studies = build_studies([inst])
    # Marked OK, not PHI -> must not be cleaned.
    adj = {pixelscan.adjudication_key(study, series, "suspect", "KEEP"): "ok"}
    summary = pixelscan.redact_adjudicated(studies, adj, tmp_path / "out2",
                                           Path(src).parent)
    assert summary == {"instances": 0, "boxes": 0, "failed": 0, "failures": [],
                       "dropped": 0}
    assert not inst.out_path
    assert not any(f.get("cleaned") for f in inst.findings)


def test_redact_adjudicated_applies_manual_boxes(tmp_path):
    # A box the user DREW (no OCR finding) is blanked on Clean - the fallback for
    # PHI OCR can't read (e.g. faint face-sheet fields).
    study, series, sop = "STM", "SEM", "SOPM"
    src = _solid_ct(tmp_path / "m.dcm", study, series, sop, value=700)
    inst = InstanceReport(
        path=src, sop=sop, study_uid=study, series_uid=series,
        series_number="1", series_desc="", modality="US", findings=[], redacted=0)
    studies = build_studies([inst])
    out = tmp_path / "out"
    summary = pixelscan.redact_adjudicated(
        studies, {}, out, Path(src).parent, manual={src: [(2, 5, 3, 6)]})
    assert summary["instances"] == 1 and summary["boxes"] == 1
    assert inst.out_path and Path(inst.out_path).exists()
    arr = dcmread(inst.out_path).pixel_array
    assert (arr[2:6, 3:7] == 0).all()     # drawn box blanked
    assert arr[0, 0] == 700               # rest preserved


def test_redact_adjudicated_drops_object(tmp_path):
    # Excluding an object removes any corrected copy we wrote and marks it; the
    # source is never touched.
    study, series, sop = "STD", "SED", "SOPD"
    src = _solid_ct(tmp_path / "d.dcm", study, series, sop, value=900)
    inst = InstanceReport(
        path=src, sop=sop, study_uid=study, series_uid=series,
        series_number="1", series_desc="", modality="US", findings=[], redacted=0)
    studies = build_studies([inst])
    out = tmp_path / "out"
    base = Path(src).parent
    prior = pixelscan._corrected_dest(Path(src), out, base)   # a stale copy
    prior.parent.mkdir(parents=True, exist_ok=True)
    prior.write_bytes(b"stale")
    summary = pixelscan.redact_adjudicated(
        studies, {}, out, base, dropped={src})
    assert summary["dropped"] == 1 and summary["instances"] == 0
    assert inst.dropped and not inst.out_path
    assert not prior.exists()                        # corrected copy removed
    assert Path(src).exists()                        # source untouched


def test_scan_studies_redacts_strictly_per_instance(tmp_path, monkeypatch):
    # A matched box on one image must NOT be carried over to another instance of
    # the same series (a series can mix a form with still frames; propagating the
    # form's text positions onto the stills would black out anatomy).
    study, series = "STX", "SEX"
    f1 = _solid_ct(tmp_path / "a.dcm", study, series, "S1", value=1000)
    f2 = _solid_ct(tmp_path / "b.dcm", study, series, "S2", value=1000)
    box = (2, 5, 3, 6)

    def fake_scan_and_redact(ds, phi=None, *, redact=False, **kw):
        if str(getattr(ds, "SOPInstanceUID", "")) == "S1":
            hits = [{"category": "name", "text": "DOE", "conf": 90, "box": box}]
            n = ocr.redact_boxes(ds, [box]) if redact else 0
            return hits, n
        return [], 0
    monkeypatch.setattr(ocr, "scan_and_redact", fake_scan_and_redact)
    out = tmp_path / "out"
    studies = pixelscan.scan_studies([f1, f2], redact=True, out_dir=str(out))
    by_sop = {i.sop: i for st in studies for se in st.series
              for i in se.instances}
    assert by_sop["S1"].out_path                 # frame that matched -> corrected
    assert not by_sop["S2"].out_path             # frame with no match -> untouched
    arr1 = dcmread(by_sop["S1"].out_path).pixel_array
    assert (arr1[2:6, 3:7] == 0).all()           # S1's own box blanked
    assert dcmread(str(f2)).pixel_array.min() == 1000   # S2 anatomy preserved


@pytest.mark.skipif(not ocr.available(), reason="no tesseract engine")
def test_scan_studies_blank_image_is_pass(tmp_path):
    save(make_ct(PatientID="A", StudyInstanceUID="1.1"), tmp_path / "a.dcm")
    studies = pixelscan.scan_studies([tmp_path / "a.dcm"], min_confidence=0.5)
    # Every scanned study is reported (overview includes clean ones); a blank
    # synthetic image has no burned-in text, so it passes.
    assert len(studies) == 1
    assert studies[0].status == pixelscan.STATUS_PASS
    assert studies[0].n_phi == 0 and studies[0].n_suspects == 0


# -- corrected-copy output layout (preserve the input folder structure) ------
def test_mirror_base_none_when_empty():
    assert pixelscan.mirror_base([]) is None


def test_corrected_dest_preserves_structure_below_common_base(tmp_path):
    root = tmp_path / "drop"
    (root / "StudyA").mkdir(parents=True)
    (root / "StudyB" / "Ser2").mkdir(parents=True)
    fa = root / "StudyA" / "img001.dcm"
    fb = root / "StudyB" / "Ser2" / "img002.dcm"
    fa.write_bytes(b"x")
    fb.write_bytes(b"x")
    out = tmp_path / "out"

    base = pixelscan.mirror_base([fa, fb])
    assert base == root.resolve()
    # Original subfolders AND filenames are kept under the output folder.
    assert pixelscan._corrected_dest(fa, out, base) == out / "StudyA" / "img001.dcm"
    assert pixelscan._corrected_dest(fb, out, base) == \
        out / "StudyB" / "Ser2" / "img002.dcm"


def test_corrected_dest_single_file_is_flat(tmp_path):
    d = tmp_path / "in"
    d.mkdir()
    f = d / "only.dcm"
    f.write_bytes(b"x")
    out = tmp_path / "out"
    base = pixelscan.mirror_base([f])
    assert base == d.resolve()
    assert pixelscan._corrected_dest(f, out, base) == out / "only.dcm"


def test_corrected_dest_falls_back_to_name_when_not_under_base(tmp_path):
    (tmp_path / "other").mkdir()
    f = tmp_path / "other" / "x.dcm"
    f.write_bytes(b"x")
    out = tmp_path / "out"
    base = tmp_path / "somewhere" / "else"      # f is not under this base
    assert pixelscan._corrected_dest(f, out, base) == out / "x.dcm"


def test_redact_includes_matched_phi_not_yet_redacted(tmp_path):
    # Header-matched PHI found with "Redact matched PHI" off is still pending:
    # the Redact PHI step blanks it without any adjudication.
    study, series, sop = "ST9", "SE9", "SOP9"
    src = _solid_ct(tmp_path / "m.dcm", study, series, sop, value=700)
    inst = InstanceReport(
        path=src, sop=sop, study_uid=study, series_uid=series,
        series_number="1", series_desc="", modality="CT",
        findings=[{"category": "id", "text": "12345678", "conf": 95,
                   "box": (1, 3, 1, 3)},
                  {"category": "date", "text": "01/02/2020", "conf": 95,
                   "box": (5, 6, 5, 6), "cleaned": True}], redacted=0)
    studies = build_studies([inst])
    assert pixelscan.pending_matched(studies) == 1
    summary = pixelscan.redact_adjudicated(studies, {}, tmp_path / "o",
                                           Path(src).parent)
    assert summary["boxes"] == 1
    assert (dcmread(inst.out_path).pixel_array[1:4, 1:4] == 0).all()
    assert pixelscan.pending_matched(studies) == 0


def test_ignored_phi_finding_is_not_pending():
    inst = InstanceReport(path="a", sop="a", study_uid="S1", series_uid="A",
                          series_number="1", series_desc="", modality="US",
                          findings=[{"category": "name", "text": "[First Name field]",
                                     "box": (0, 1, 0, 1)},
                                    {"category": "id", "text": "[Patient ID field]",
                                     "box": (2, 3, 2, 3), "ignored": True}])
    assert pixelscan.pending_matched(build_studies([inst])) == 1
