"""Pixel De-ID engine: find (read-only), decisions, and writing the full set."""

from __future__ import annotations

import csv

import numpy as np
import pytest
from pydicom import dcmread
from pydicom.dataset import Dataset

from deid import pixeldeid, pixelscan
from deid.engine import ocr
from conftest import make_ct, save


def _finding(category="id", text="MRN1", box=(0, 1, 0, 1)):
    return {"category": category, "text": text, "conf": 90.0, "box": box,
            "line": ()}


def _ct(path, value=1000, **over):
    ds = make_ct(**over)
    ds.PixelData = np.full((4, 4), value, dtype=np.uint16).tobytes()
    path.parent.mkdir(parents=True, exist_ok=True)
    save(ds, path)
    return path


@pytest.fixture
def fake_ocr(monkeypatch):
    """Findings per PatientID, no Tesseract needed."""
    hits: dict = {}
    monkeypatch.setattr(ocr, "available", lambda: True)
    monkeypatch.setattr(
        ocr, "scan_and_redact",
        lambda ds, phi=None, **kw: ([dict(f) for f in
                                     hits.get(ds.PatientID, [])], 0))
    return hits


def _files(tmp_path):
    src = tmp_path / "in"
    a = _ct(src / "s1" / "a.dcm", PatientID="A")
    b = _ct(src / "s2" / "b.dcm", PatientID="B")
    return src, a, b


def test_find_writes_nothing_then_write_makes_the_complete_set(
        tmp_path, fake_ocr):
    src, a, b = _files(tmp_path)
    fake_ocr["A"] = [_finding()]
    before = a.read_bytes(), b.read_bytes()
    found = pixeldeid.find([a, b])
    assert sorted(p.name for p in tmp_path.iterdir()) == ["in"]
    out = tmp_path / "out"
    res = pixeldeid.write(found.studies, out)
    assert (res["redacted"], res["copied"], res["failures"]) == (1, 1, [])
    px = dcmread(out / "s1" / "a.dcm").pixel_array
    assert (px[:2, :2] == 0).all() and (px[2:] == 1000).all()
    assert (out / "s2" / "b.dcm").read_bytes() == before[1]
    assert (a.read_bytes(), b.read_bytes()) == before     # originals untouched
    assert not list(out.rglob("*.part*"))


def test_copy_rest_off_writes_only_redacted(tmp_path, fake_ocr):
    _src, a, b = _files(tmp_path)
    fake_ocr["A"] = [_finding()]
    out = tmp_path / "out"
    res = pixeldeid.write(pixeldeid.find([a, b]).studies, out, copy_rest=False)
    assert res["unchanged"] == 1
    assert [p.name for p in out.rglob("*") if p.is_file()] == ["a.dcm"]


@pytest.mark.parametrize("decided,black", [("phi", True), ("ok", False),
                                           (None, False)])
def test_suspects_follow_the_decision(tmp_path, fake_ocr, decided, black):
    _src, a, _b = _files(tmp_path)
    fake_ocr["A"] = [_finding("suspect", "SMITH")]
    studies = pixeldeid.find([a]).studies
    st, se = studies[0], studies[0].series[0]
    adj = {}
    if decided:
        adj[pixelscan.adjudication_key(st.study_uid, se.series_uid, "suspect",
                                       "SMITH")] = decided
    pixeldeid.write(studies, tmp_path / "out", adj)
    px = dcmread(tmp_path / "out" / "a.dcm").pixel_array
    assert bool(px[0, 0] == 0) == black


def test_writing_again_starts_from_the_original(tmp_path, fake_ocr):
    _src, a, _b = _files(tmp_path)
    fake_ocr["A"] = [_finding()]
    studies = pixeldeid.find([a]).studies
    inst = studies[0].series[0].instances[0]
    out = tmp_path / "out"
    pixeldeid.write(studies, out, manual={str(a): {"boxes": [(3, 3, 3, 3)]}})
    px = dcmread(out / "a.dcm").pixel_array
    assert px[0, 0] == 0 and px[3, 3] == 0
    inst.findings[0]["ignored"] = True            # kept visible, box removed
    pixeldeid.write(studies, out)
    assert (dcmread(out / "a.dcm").pixel_array == 1000).all()
    # Excluding it now removes the copy written earlier.
    res = pixeldeid.write(studies, out, manual={str(a): {"drop": True}})
    assert res["excluded"] == 1 and not (out / "a.dcm").exists()
    assert a.exists()


def test_new_output_folder_leaves_the_earlier_one_alone(tmp_path, fake_ocr):
    _src, a, _b = _files(tmp_path)
    studies = pixeldeid.find([a]).studies
    pixeldeid.write(studies, tmp_path / "one")
    pixeldeid.write(studies, tmp_path / "two")
    assert (tmp_path / "one" / "a.dcm").exists()
    assert (tmp_path / "two" / "a.dcm").exists()


def test_unchecked_files_are_reported_not_passed_as_clean(
        tmp_path, monkeypatch):
    src = tmp_path / "in"
    bad = _ct(src / "bad.dcm")
    ds = dcmread(bad)
    ds.PixelData = b"\0\0"                          # too short to decode
    save(ds, bad)
    good = _ct(src / "good.dcm")
    pdf = make_ct()
    del pdf.PixelData
    pdf.EncapsulatedDocument = b"%PDF"
    save(pdf, src / "doc.dcm")
    (src / "broken.dcm").write_bytes(b"\0" * 128 + b"DICMjunk")
    junk = src / "junk.png"
    junk.write_text("not an image")

    monkeypatch.setattr(ocr, "available", lambda: True)

    def boom(*a, **k):
        raise RuntimeError("tesseract exited with code 1")
    monkeypatch.setattr(ocr, "_ocr_words", boom)
    found = pixeldeid.find([bad, good, src / "doc.dcm",
                            src / "broken.dcm", junk])
    assert not found.studies
    why = {p.rsplit("/")[-1].split("\\")[-1]: r for p, r in found.problems}
    assert "decoded" in why["bad.dcm"] and "OCR" in why["good.dcm"]
    assert "readable" in why["broken.dcm"]
    assert "document" in why["doc.dcm"] and "read" in why["junk.png"]


def test_needs_ocr_unless_manual(tmp_path, monkeypatch):
    _src, a, _b = _files(tmp_path)
    monkeypatch.setattr(ocr, "available", lambda: False)
    with pytest.raises(RuntimeError):
        pixeldeid.find([a])
    studies = pixeldeid.find([a], mode=pixeldeid.MODE_MANUAL).studies
    pixeldeid.write(studies, tmp_path / "out",
                    manual={str(a): {"boxes": [(0, 0, 0, 3)]}})
    px = dcmread(tmp_path / "out" / "a.dcm").pixel_array
    assert (px[0] == 0).all() and (px[1:] == 1000).all()


def test_known_regions_are_findings_the_user_can_keep(tmp_path):
    script = tmp_path / "p.script"
    script.write_text('{ Modality.equals("CT") }\n(0,0,2,2)\n')
    _src, a, _b = _files(tmp_path)
    found = pixeldeid.find([a], mode=pixeldeid.MODE_MANUAL, pixel_regions=True,
                           pixel_regions_script=str(script))
    f = found.studies[0].series[0].instances[0].findings[0]
    assert f["category"] == pixeldeid.CAT_REGION and f["box"] == (0, 1, 0, 1)
    pixeldeid.write(found.studies, tmp_path / "out")
    assert dcmread(tmp_path / "out" / "a.dcm").pixel_array[0, 0] == 0
    f["ignored"] = True
    assert pixeldeid.write(found.studies, tmp_path / "out")["copied"] == 1


def test_all_text_mode_takes_every_word(tmp_path, monkeypatch):
    _src, a, _b = _files(tmp_path)
    monkeypatch.setattr(ocr, "available", lambda: True)
    monkeypatch.setattr(ocr, "_ocr_words", lambda *x, **k: [
        {"text": "kVp", "conf": 80.0, "box": (0, 0, 0, 0), "line": ()}])
    found = pixeldeid.find([a], mode=pixeldeid.MODE_ALL)
    inst = found.studies[0].series[0].instances[0]
    assert [f["category"] for f in inst.findings] == [pixeldeid.CAT_TEXT]
    assert pixeldeid.write(found.studies, tmp_path / "out")["redacted"] == 1


def test_never_overwrites_originals_or_merges_names(tmp_path, monkeypatch):
    _src, a, b = _files(tmp_path)
    studies = pixeldeid.find([a], mode=pixeldeid.MODE_MANUAL).studies
    with pytest.raises(ValueError):
        pixeldeid.write(studies, a.parent)
    # No common folder (e.g. two drives): flat names must stay distinct.
    monkeypatch.setattr(pixelscan, "mirror_base", lambda paths: None)
    c = _ct(tmp_path / "other" / "a.dcm")
    plan = pixeldeid.plan_outputs([a, c], tmp_path / "out")
    assert [p.name for p in plan.values()] == ["a.dcm", "a_2.dcm"]


def test_failed_write_leaves_no_file(tmp_path, monkeypatch):
    _src, a, _b = _files(tmp_path)
    studies = pixeldeid.find([a], mode=pixeldeid.MODE_MANUAL).studies
    monkeypatch.setattr(ocr, "redact_boxes", lambda ds, boxes: 0)
    res = pixeldeid.write(studies, tmp_path / "out",
                          manual={str(a): {"boxes": [(0, 0, 0, 0)]}})
    assert len(res["failures"]) == 1
    assert not [p for p in (tmp_path / "out").rglob("*") if p.is_file()]


def test_thumbnail_goes_with_a_redacted_image(tmp_path):
    ds = make_ct()
    icon = Dataset()
    icon.Rows = icon.Columns = 1
    ds.IconImageSequence = [icon]
    a = tmp_path / "in" / "a.dcm"
    a.parent.mkdir()
    save(ds, a)
    studies = pixeldeid.find([a], mode=pixeldeid.MODE_MANUAL).studies
    pixeldeid.write(studies, tmp_path / "out",
                    manual={str(a): {"boxes": [(0, 0, 0, 0)]}})
    assert "IconImageSequence" not in dcmread(tmp_path / "out" / "a.dcm")


def test_plain_images_and_discovery(tmp_path):
    from PIL import Image
    src, a, b = _files(tmp_path)
    png = src / "shot.png"
    Image.new("RGB", (8, 8), "white").save(png)
    (src / "notes.txt").write_text("x")
    files, others = pixeldeid.discover([src])
    assert set(files) == {a, b, png} and others == 1
    studies = pixeldeid.find(files, mode=pixeldeid.MODE_MANUAL).studies
    pixeldeid.write(studies, tmp_path / "out",
                    manual={str(png): {"boxes": [(0, 3, 0, 3)]}})
    im = Image.open(tmp_path / "out" / "shot.png")
    assert im.getpixel((0, 0)) == (0, 0, 0)
    assert im.getpixel((7, 7)) == (255, 255, 255)


def test_stop_is_reported(tmp_path):
    _src, a, b = _files(tmp_path)
    found = pixeldeid.find([a, b], mode=pixeldeid.MODE_MANUAL,
                           should_cancel=lambda: True)
    assert found.not_reached == 2 and not found.studies
    studies = pixeldeid.find([a, b], mode=pixeldeid.MODE_MANUAL).studies
    res = pixeldeid.write(studies, tmp_path / "out",
                          should_cancel=lambda: True)
    assert res["not_reached"] == 2


def test_report_shows_what_was_blanked(tmp_path, fake_ocr):
    _src, a, _b = _files(tmp_path)
    fake_ocr["A"] = [_finding(text="KEEP"), _finding(text="GONE")]
    studies = pixeldeid.find([a]).studies
    studies[0].series[0].instances[0].findings[0]["ignored"] = True
    pixeldeid.write(studies, tmp_path / "out")
    pixelscan.write_findings_csv(studies, tmp_path / "f.csv")
    with open(tmp_path / "f.csv", newline="", encoding="utf-8") as fh:
        rows = {r["text"]: r["redacted"] for r in csv.DictReader(fh)}
    assert rows == {"KEEP": "", "GONE": "yes"}


def test_planar_colour_survives_redaction():
    """Colour-by-plane input is written colour-by-pixel: the header must
    follow, or every colour outside the box is scrambled."""
    a = np.arange(4 * 4 * 3, dtype=np.uint8).reshape(4, 4, 3)
    ds = make_ct()
    ds.BitsAllocated = ds.BitsStored = 8
    ds.HighBit, ds.SamplesPerPixel = 7, 3
    ds.PhotometricInterpretation, ds.PlanarConfiguration = "RGB", 1
    ds.PixelData = a.transpose(2, 0, 1).tobytes()
    assert ocr.redact_boxes(ds, [(0, 0, 0, 0)]) == 1
    want = a.copy()
    want[0, 0] = 0
    assert (ds.pixel_array == want).all()
