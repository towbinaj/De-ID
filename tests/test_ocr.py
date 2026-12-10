"""Burned-in text OCR redaction (Tesseract subprocess): behavior + wiring."""

from __future__ import annotations

import numpy as np
import pytest

from deid.engine import ocr
from deid.engine.processing import Processor
from deid.project import Project
from conftest import make_ct

# A minimal Tesseract TSV: a header then a confident word and a low-conf word.
_TSV = (
    "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\t"
    "left\ttop\twidth\theight\tconf\ttext\n"
    "5\t1\t1\t1\t1\t1\t10\t20\t100\t30\t95.5\tSMITH\n"
    "5\t1\t1\t1\t1\t2\t5\t5\t40\t8\t9.0\tnoise\n"
)


def _gray8(size: int = 16, fill: int = 255):
    ds = make_ct()
    ds.Rows = ds.Columns = size
    ds.BitsAllocated = ds.BitsStored = 8
    ds.HighBit = 7
    ds.PixelData = bytes([fill]) * (size * size)
    return ds


def test_available_returns_bool():
    assert isinstance(ocr.available(), bool)


def test_tsv_parsing_filters_by_confidence(monkeypatch):
    import numpy as np
    monkeypatch.setattr(ocr, "tesseract_path", lambda: "tesseract")
    monkeypatch.setattr(ocr, "_run_tsv", lambda exe, png: _TSV)
    monkeypatch.setattr(ocr, "_ocr_scale", lambda w, h: 1.0)   # isolate parsing
    boxes = ocr._detect_boxes(np.zeros((64, 128), dtype="uint8"),
                              min_conf=0.5)
    # Only the 95.5-conf word survives; the 9.0 one is below 50%.
    assert boxes == [(20, 50, 10, 110)]


def test_box_mapping_scales_back_to_original(monkeypatch):
    import numpy as np
    monkeypatch.setattr(ocr, "tesseract_path", lambda: "tesseract")
    monkeypatch.setattr(ocr, "_run_tsv", lambda exe, png: _TSV)
    monkeypatch.setattr(ocr, "_ocr_scale", lambda w, h: 2.0)   # pretend 2x upscale
    boxes = ocr._detect_boxes(np.zeros((64, 128), dtype="uint8"), min_conf=0.5)
    # (left,top,w,h)=(10,20,100,30) at 2x -> x0=5,y0=10,x1=ceil(110/2)=55,y1=25.
    assert boxes == [(10, 25, 5, 55)]


def test_small_image_is_upscaled():
    assert ocr._ocr_scale(64, 64) == ocr._OCR_MAX_SCALE   # tiny -> capped scale
    assert ocr._ocr_scale(4000, 3000) == 1.0              # large -> no upscale
    assert ocr._ocr_scale(800, 600) > 1.0                 # modest US frame -> up


def test_large_page_adds_tiled_highpass_pass(monkeypatch):
    import numpy as np
    calls = {"n": 0}

    def fake_tsv(exe, png):
        calls["n"] += 1
        return _TSV
    monkeypatch.setattr(ocr, "tesseract_path", lambda: "tesseract")
    monkeypatch.setattr(ocr, "_run_tsv", fake_tsv)
    # Small frame (<= _TILE_MIN_SIDE): the two whole-frame passes only, no tiling.
    ocr._ocr_words(np.zeros((200, 200), dtype="uint8"), 0.5)
    assert calls["n"] == 2
    # A full-page document (shorter side over the gate) adds the tiled pass, so
    # faint field text gets the per-region upscale a whole-frame pass can't give.
    calls["n"] = 0
    big = ocr._ocr_words(np.zeros((900, 900), dtype="uint8"), 0.5)
    assert calls["n"] > 2                              # tiles added OCR calls
    # Tiled detections are mapped into frame coordinates via the tile origin, so
    # some land past the first tile (not all stacked at the top-left).
    step = ocr._TILE - ocr._TILE_OVERLAP
    assert any(w["box"][2] >= step or w["box"][0] >= step for w in big)


def test_modality_filter_skips():
    ds = _gray8()
    before = ds.PixelData
    assert ocr.redact_burned_in_text(ds, modalities=["US"]) == 0
    assert ds.PixelData == before


def test_unavailable_is_noop(monkeypatch):
    monkeypatch.setattr(ocr, "available", lambda: False)
    ds = _gray8()
    before = ds.PixelData
    assert ocr.redact_burned_in_text(ds) == 0
    assert ds.PixelData == before


def test_redacts_detected_region(monkeypatch):
    monkeypatch.setattr(ocr, "available", lambda: True)
    monkeypatch.setattr(ocr, "_ocr_words", lambda frame, conf: [
        {"text": "X", "conf": 99.0, "box": (0, 3, 0, 3), "line": ("1", "1", "1")}])
    ds = _gray8(16, fill=255)
    n = ocr.redact_burned_in_text(ds, min_confidence=0.1)
    assert n == 1
    out = ds.pixel_array
    assert out[0:4, 0:4].sum() == 0            # the box was blacked out
    assert out.sum() < 255 * 16 * 16           # but not the whole image


def test_is_suspect_catches_all_caps_names():
    s = ocr._is_suspect
    assert s("SMITH") and s("O'BRIEN") and s("DOE")    # ALL-CAPS names
    assert s("Smith") and s("Doe")                     # Title-case names
    assert s("Doe,") and s("SMITH:")                   # trailing punctuation
    assert s("1234567")                                # long number
    # not PHI: anatomy / view / scan-control labels and short codes
    for w in ("ABDOMEN", "CORONAL", "NEONATAL", "HEAD", "GEN", "DYN", "OFF",
              "RS", "AP", "2D"):
        assert not s(w), w


def test_processor_invokes_ocr_when_enabled(monkeypatch):
    calls = {"n": 0}
    monkeypatch.setattr(ocr, "redact_burned_in_text",
                        lambda ds, **kw: calls.__setitem__("n", calls["n"] + 1))
    cfg = Project(name="t", basic_profile=True, ocr_enabled=True,
                  ocr_min_confidence=0.4).to_receiver_config()
    Processor(cfg).process(make_ct())
    assert calls["n"] == 1


@pytest.mark.skipif(not ocr.available(), reason="no tesseract engine")
def test_upscaling_catches_small_text_and_boxes_are_exact():
    import numpy as np
    from PIL import Image, ImageDraw, ImageFont
    try:
        fnt = ImageFont.truetype("arial.ttf", 16)
    except Exception:  # noqa: BLE001
        fnt = ImageFont.load_default()
    img = Image.new("L", (640, 480), 0)
    ImageDraw.Draw(img).text((12, 12), "SMITH^JOHN MRN 1234567",
                             fill=255, font=fnt)
    arr = np.array(img)
    words = ocr._ocr_words(arr, 0.4)
    texts = " ".join(w["text"] for w in words).upper()
    assert "SMITH" in texts            # small name caught (missed at native res)
    for w in words:                    # every box stays within the ORIGINAL frame
        y0, y1, x0, x1 = w["box"]
        assert 0 <= y0 <= y1 <= 480 and 0 <= x0 <= x1 <= 640
    name = next(w for w in words if "SMITH" in w["text"].upper())
    out = arr.copy()
    ocr._blank_boxes(out, [name["box"]], True)
    y0, y1, x0, x1 = name["box"]
    assert out[y0:y1 + 1, x0:x1 + 1].max() == 0   # text region exactly blanked


def test_write_back_relabels_ybr_color_as_rgb():
    import numpy as np
    from pydicom.dataset import Dataset, FileMetaDataset
    from pydicom.uid import ExplicitVRLittleEndian
    ds = Dataset()
    ds.BitsAllocated = 8
    ds.SamplesPerPixel = 3
    ds.PhotometricInterpretation = "YBR_FULL_422"
    ds.PlanarConfiguration = 1
    fm = FileMetaDataset()
    fm.TransferSyntaxUID = ExplicitVRLittleEndian
    ds.file_meta = fm
    arr = np.zeros((4, 4, 3), dtype=np.uint8)
    # pixel_array gives RGB for YBR, so the write-back must relabel (prevents the
    # green output in a DICOM viewer) even though it was not compressed.
    assert ocr._write_back(ds, arr, ExplicitVRLittleEndian) is True
    assert ds.PhotometricInterpretation == "RGB"
    assert ds.PlanarConfiguration == 0 and ds.SamplesPerPixel == 3


def test_write_back_leaves_grayscale_photometric():
    import numpy as np
    from pydicom.dataset import Dataset, FileMetaDataset
    from pydicom.uid import ExplicitVRLittleEndian
    ds = Dataset()
    ds.BitsAllocated = 16
    ds.PhotometricInterpretation = "MONOCHROME2"
    fm = FileMetaDataset()
    fm.TransferSyntaxUID = ExplicitVRLittleEndian
    ds.file_meta = fm
    arr = np.zeros((4, 4), dtype=np.uint16)
    assert ocr._write_back(ds, arr, ExplicitVRLittleEndian) is True
    assert ds.PhotometricInterpretation == "MONOCHROME2"   # unchanged


def test_processor_skips_ocr_when_disabled(monkeypatch):
    calls = {"n": 0}
    monkeypatch.setattr(ocr, "redact_burned_in_text",
                        lambda ds, **kw: calls.__setitem__("n", calls["n"] + 1))
    cfg = Project(name="t", basic_profile=True, ocr_enabled=False)\
        .to_receiver_config()
    Processor(cfg).process(make_ct())
    assert calls["n"] == 0


def test_tsv_lone_quote_word_does_not_swallow_rows(monkeypatch):
    import numpy as np
    tsv = (_TSV.splitlines()[0] + "\n"
           "5\t1\t1\t1\t1\t1\t10\t20\t10\t10\t80.0\t\"\n"
           "5\t1\t1\t1\t1\t2\t30\t20\t40\t10\t90.0\tDOE\n"
           "5\t1\t1\t1\t1\t3\t80\t20\t40\t10\t91.0\tJANE\n")
    monkeypatch.setattr(ocr, "tesseract_path", lambda: "tesseract")
    monkeypatch.setattr(ocr, "_run_tsv", lambda exe, png: tsv)
    words = ocr._tsv_words("tesseract", _pil(np.zeros((64, 128), "uint8")),
                           0.5, 1.0)
    assert [w["text"] for w in words] == ['"', "DOE", "JANE"]


def _pil(arr):
    from PIL import Image
    return Image.fromarray(arr)


def test_cross_sectional_skips_faint_passes(monkeypatch):
    import numpy as np
    calls = {"n": 0}

    def fake_tsv(exe, png):
        calls["n"] += 1
        return _TSV
    monkeypatch.setattr(ocr, "tesseract_path", lambda: "tesseract")
    monkeypatch.setattr(ocr, "_run_tsv", fake_tsv)
    ocr._ocr_words(np.zeros((900, 900), dtype="uint8"), 0.5, faint=False)
    assert calls["n"] == 1          # plain pass only: no high-pass, no tiles


def test_overlay_like_separates_text_from_texture():
    import numpy as np
    frame = np.full((64, 64), 500, dtype=np.uint16)
    frame[10:14, 10:30] = 4095                       # bright rendered strokes
    frame[40:50, 40:60] = 700                        # mid-gray "anatomy"
    assert ocr.overlay_like(frame, (8, 16, 8, 32))
    assert not ocr.overlay_like(frame, (38, 52, 38, 62))
    assert not ocr.overlay_like(np.zeros((8, 8)), (0, 7, 0, 7))   # flat frame


def _mr_texture(seed: int):
    """Smooth MR-like noise inside an elliptical 'body' (no text)."""
    import numpy as np
    rng = np.random.default_rng(seed)
    a = rng.normal(0, 1, (256, 256))
    for _ in range(3):                                # cheap blur
        a = (a + np.roll(a, 1, 0) + np.roll(a, -1, 0)
             + np.roll(a, 1, 1) + np.roll(a, -1, 1)) / 5
    yy, xx = np.mgrid[:256, :256]
    body = ((yy - 128) / 100) ** 2 + ((xx - 128) / 80) ** 2 < 1
    return np.where(body, 600 + a * 400, 20).clip(0, 1400).astype(np.uint16)


def _mr_ds(arr):
    ds = make_ct(Modality="MR")
    ds.Rows, ds.Columns = arr.shape
    ds.BitsAllocated, ds.BitsStored, ds.HighBit = 16, 16, 15
    ds.PixelRepresentation = 0
    ds.PixelData = arr.tobytes()
    return ds


@pytest.mark.skipif(not ocr.available(), reason="no tesseract engine")
def test_mr_texture_is_not_flagged_but_overlay_text_is():
    import numpy as np
    from PIL import Image, ImageDraw
    for seed in range(4):
        hits, _ = ocr.scan_and_redact(_mr_ds(_mr_texture(seed)), min_confidence=0.4)
        assert [h for h in hits if h["category"] == "suspect"] == []
    im = Image.fromarray(_mr_texture(9).astype(np.int32))
    ImageDraw.Draw(im).text((8, 240), "01/02/2020", fill=4095)
    hits, _ = ocr.scan_and_redact(_mr_ds(np.array(im).astype(np.uint16)),
                                  min_confidence=0.4)
    assert any("01/02/2020" in h["text"] for h in hits)


def _w(text, x, conf=95.0, line=("1", "1", "1"), y=10):
    return {"text": text, "conf": conf, "box": (y, y + 10, x, x + 8 * len(text)),
            "line": line}


def test_label_values_count_as_phi_without_a_header_match():
    from deid.engine import phimatch
    phi = phimatch.build_phi(make_ct(PatientID="X1", PatientName="A^B"))
    words = [_w("MRN:", 0), _w("12345678", 40), _w("DOB", 200, line=("2",) * 3),
             _w("03/04/1990", 232, line=("2",) * 3),
             _w("Far", 600, line=("2",) * 3)]          # far away: not the value
    cats = {w["text"]: w["category"] for w in ocr.classify_words(words, phi)}
    assert cats["12345678"] == "id" and cats["03/04/1990"] == "date"
    assert "MRN:" not in cats and "DOB" not in cats    # labels are not PHI
    assert cats.get("Far") != "id"


def test_suspect_patterns_skip_decimals_and_known_labels():
    s = ocr._is_suspect
    assert not s("1.2") and not s("0.45")             # measurements
    assert s("01/02/2020") and s("2020-01-02") and s("03/04")
    for w in ("Gain", "Upper", "Healthcare", "Pole", "TIS", "ABD"):
        assert not s(w), w


def test_low_confidence_name_suspects_dropped_outside_documents(monkeypatch):
    import numpy as np
    monkeypatch.setattr(ocr, "available", lambda: True)
    monkeypatch.setattr(ocr, "_ocr_words", lambda frame, conf, faint=True: [
        _w("Sat", 0, conf=45), _w("SMITH", 60, conf=92),
        _w("01/02/2020", 120, conf=45)])
    ds = make_ct(Modality="US")
    ds.Rows = ds.Columns = 64
    ds.PixelData = np.zeros((64, 64), dtype=np.uint16).tobytes()
    hits, _ = ocr.scan_and_redact(ds, min_confidence=0.4)
    texts = {h["text"] for h in hits}
    assert "SMITH" in texts and "01/02/2020" in texts and "Sat" not in texts


# --- label-anchored field blanking (face sheets) -----------------------------
def _face_sheet(value_contrast=4):
    """Dark panel, light labels, gray input boxes holding barely-visible values."""
    from PIL import Image, ImageDraw, ImageFont
    try:
        fnt = ImageFont.truetype("DejaVuSans-Bold.ttf", 15)
    except OSError:
        try:
            fnt = ImageFont.truetype("arialbd.ttf", 15)
        except OSError:
            fnt = ImageFont.load_default(size=15)
    im = Image.new("RGB", (700, 260), (43, 43, 43))
    d = ImageDraw.Draw(im)
    fld = (140, 140, 140)
    val = tuple(c - value_contrast for c in fld)
    rows = [("Last / Family Name", 300, "DOE"), ("Patient ID", 160, "Z998877"),
            ("Date of Birth", None, None), ("Study Description", 200, "ECHO")]
    for k, (label, w, value) in enumerate(rows):
        y = 20 + 45 * k
        tw = d.textlength(label, font=fnt)
        d.text((190 - tw, y + 7), label, font=fnt, fill=(225, 225, 225))
        if w is None:                                   # MM / DD / YYYY
            for x in (200, 257, 314):
                d.rectangle([x, y, x + 45, y + 30], fill=fld)
                d.text((x + 5, y + 6), "07", font=fnt, fill=val)
            continue
        d.rectangle([200, y, 200 + w, y + 30], fill=fld)
        d.text((206, y + 6), value, font=fnt, fill=val)
    return np.array(im)


def _label_words(frame_words):
    return [{"text": t, "conf": 95.0, "box": box, "line": line}
            for t, box, line in frame_words]


def test_field_right_of_a_phi_label_is_found_whole():
    arr = _face_sheet()
    words = _label_words([
        ("Last", (27, 40, 60, 100), "a"), ("/", (27, 40, 104, 110), "a"),
        ("Family", (27, 40, 114, 160), "a"), ("Name", (27, 40, 165, 190), "a"),
        ("Date", (117, 130, 90, 125), "c"), ("of", (117, 130, 129, 142), "c"),
        ("Birth", (117, 130, 146, 190), "c"),
        ("Study", (162, 175, 60, 100), "d"),
        ("Description", (162, 175, 104, 190), "d")])
    hits = {h["text"]: h for h in ocr.field_hits(arr, words)}
    assert set(hits) == {"[Last Family Name field]", "[Date of Birth field]"}
    name = hits["[Last Family Name field]"]
    assert name["category"] == "name"
    y0, y1, x0, x1 = name["box"]
    assert 196 <= x0 <= 200 and 500 <= x1 <= 504 and y0 <= 20 and y1 >= 50
    dob = hits["[Date of Birth field]"]["box"]
    assert dob[2] <= 201 and dob[3] >= 358            # all three DOB boxes


def test_label_without_a_field_yields_nothing():
    arr = np.full((60, 400, 3), 43, np.uint8)         # value text, no box
    words = _label_words([("MRN:", (20, 33, 10, 50), "a")])
    assert ocr.field_hits(arr, words) == []


@pytest.mark.skipif(not ocr.available(), reason="no tesseract engine")
def test_face_sheet_fields_blanked_when_values_unreadable():
    from conftest import make_ct
    arr = _face_sheet(value_contrast=2)
    ds = make_ct(Modality="US", PatientName="ZEBULON^QUIXOTE", PatientID="X1")
    ds.Rows, ds.Columns = arr.shape[:2]
    ds.SamplesPerPixel, ds.PhotometricInterpretation = 3, "RGB"
    ds.BitsAllocated = ds.BitsStored = 8
    ds.HighBit, ds.PixelRepresentation, ds.PlanarConfiguration = 7, 0, 0
    ds.PixelData = arr.tobytes()
    hits, _n = ocr.scan_and_redact(ds, redact=True)
    fields = {h["text"] for h in hits if h.get("field")}
    assert "[Patient ID field]" in fields
    out = ds.pixel_array
    assert out[70:90, 210:350].max() == 0             # Patient ID box blanked
    assert out[155:175, 210:390].max() > 0            # Study Description kept


def test_field_labels_read_run_together_or_with_a_tall_box():
    words = _label_words([
        ("Last/FamilyName", (27, 40, 40, 190), ("p", 0, 0, "2", "1", "1")),
        ("FirstName", (72, 85, 100, 190), ("p", 0, 0, "6", "1", "1")),
        # a high-pass read of "Patient" boxed three lines tall
        ("Patient", (60, 140, 110, 160), ("h", 0, 0, "9", "1", "1")),
        ("ID", (110, 123, 166, 190), ("h", 0, 0, "9", "1", "1"))])
    labels = {t: (c, box) for t, c, box in ocr._field_labels(words)}
    assert labels["Last/FamilyName"][0] == "name"
    assert labels["FirstName"][0] == "name"
    cat, box = labels["Patient ID"]
    assert cat == "id" and box[:2] == (110, 123)       # the tight word's rows


def test_field_stops_before_text_that_follows_it():
    arr = _face_sheet()
    from PIL import Image, ImageDraw
    im = Image.fromarray(arr)
    ImageDraw.Draw(im).text((366, 117), "Patient Age: 0w4d", fill=(225, 225, 225))
    arr = np.array(im)
    words = _label_words([("Date", (117, 130, 90, 125), "c"),
                          ("of", (117, 130, 129, 142), "c"),
                          ("Birth", (117, 130, 146, 190), "c")])
    (hit,) = ocr.field_hits(arr, words)
    assert hit["box"][3] <= 362                        # ends at the last box
