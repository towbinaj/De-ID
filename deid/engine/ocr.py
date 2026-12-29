"""Burned-in pixel-text detection + redaction via Tesseract (subprocess).

Attribute de-identification can't touch text burned into the pixels (ultrasound
annotations, screenshots, scanned forms). This finds text regions with the
Tesseract OCR engine and blacks them out.

Tesseract is run as a SEPARATE PROCESS (not an in-process native library), which
is deliberate: it can't crash the app, and it packages reliably into the exe
(unlike onnxruntime-based engines, whose native libraries segfault under
PyInstaller). It is OPTIONAL - if no ``tesseract`` executable is found,
``available()`` is False and redaction is skipped with a single log line.

The binary is resolved from, in order: ``DEID_TESSERACT`` env var, the bundled
copy under ``assets/tesseract/``, ``PATH``, then the usual Windows install dirs.
For multi-frame objects the overlay is almost always static, so text is detected
on the first frame and the same boxes are blanked on every frame.
"""

from __future__ import annotations

import csv
import io
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import numpy as np

from .. import paths
from ..logging_setup import get_logger

log = get_logger("engine.ocr")

_warned_missing = False
_EXE = "tesseract.exe" if os.name == "nt" else "tesseract"
# Don't flash a console window when calling tesseract on Windows.
_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def _candidate_paths():
    env = os.environ.get("DEID_TESSERACT")
    if env:
        yield env
    yield str(paths.resource_dir() / "assets" / "tesseract" / _EXE)
    yield str(paths.app_dir() / "assets" / "tesseract" / _EXE)
    found = shutil.which("tesseract")
    if found:
        yield found
    for p in (r"C:\Program Files\Tesseract-OCR\tesseract.exe",
              r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe"):
        yield p


def tesseract_path() -> str | None:
    """Resolve a usable tesseract executable, or None."""
    for c in _candidate_paths():
        try:
            if c and Path(c).is_file():
                return c
        except OSError:
            continue
    return None


def available() -> bool:
    """True if a tesseract executable is available (no heavy import)."""
    return tesseract_path() is not None


def _to_uint8(img: np.ndarray) -> np.ndarray:
    a = img.astype(np.float32)
    lo, hi = float(a.min()), float(a.max())
    a = (a - lo) / (hi - lo) * 255.0 if hi > lo else np.zeros_like(a)
    out = a.astype(np.uint8)
    if out.ndim == 3 and out.shape[2] == 4:      # drop alpha
        out = out[:, :, :3]
    return out


def _run_tsv(exe: str, png_path: str) -> str:
    env = dict(os.environ)
    # Tesseract 5.x wants TESSDATA_PREFIX pointed at the tessdata directory that
    # holds the .traineddata files (older versions used its parent).
    tessdata = Path(exe).parent / "tessdata"
    if tessdata.is_dir():
        env["TESSDATA_PREFIX"] = str(tessdata)
    # One thread per Tesseract process: frames are small, so OpenMP threading
    # costs more than it gains, and the Pixel PHI Scan runs several processes
    # in parallel already.
    env["OMP_THREAD_LIMIT"] = "1"
    # --psm 11 = sparse text: find as much text as possible, any orientation.
    # Capture bytes and decode as UTF-8 (what Tesseract emits); decoding as the
    # Windows locale (cp1252, the `text=True` default) crashed on any non-cp1252
    # byte - common on noisy images - which silently dropped ALL findings.
    proc = subprocess.run(
        [exe, png_path, "stdout", "--psm", "11", "tsv"],
        capture_output=True, env=env, timeout=120, creationflags=_NO_WINDOW)
    if proc.returncode:       # no output would otherwise read as "no text"
        raise RuntimeError(f"tesseract exited with code {proc.returncode}")
    return proc.stdout.decode("utf-8", "replace")


# Burned-in text (ultrasound annotations, face sheets, scanned forms) is often
# small relative to the image. Tesseract's recall drops sharply on small text, so
# small images are upscaled before OCR until the shorter side reaches this target
# (capped) - this is what lets it catch the patient name on a US face sheet and
# dense lines on a printed document that native resolution misses. Boxes are
# mapped back to the original pixel coordinates afterwards so redaction is exact.
_OCR_TARGET_MIN = 1600
_OCR_MAX_SCALE = 4.0
# Confidence floor for the low-contrast (high-pass) pass; faint face-sheet text
# scores low, so it is captured as a suspect rather than dropped.
_HIGHPASS_MIN_CONF = 0.25
# A full-page document (electronic face sheet, scanned form) is large, so the
# whole-frame upscale above tops out small (~1.5x) and the faint gray-on-gray
# input-FIELD values stay too small for Tesseract to read - only the (white)
# field LABELS come back. When the frame is this big we ALSO OCR it in
# overlapping tiles: each tile upscales ~4x and gets its own local-contrast
# stretch, which is exactly the condition a tight crop of the field reads under.
# This is a high-pass-only pass (the whole-frame plain pass already caught the
# normal-contrast text) and is gated on size so small ultrasound frames - which
# already upscale enough - skip the extra Tesseract calls.
_TILE_MIN_SIDE = 820      # tile only when the shorter side exceeds this
_TILE = 440               # tile edge length, original pixels
_TILE_OVERLAP = 90        # tile overlap so a word is not split across a seam
_TILE_MAX_SCALE = 6.0


def _ocr_scale(width: int, height: int) -> float:
    small = min(width, height)
    if small <= 0:
        return 1.0
    return max(1.0, min(_OCR_TARGET_MIN / small, _OCR_MAX_SCALE))


def _highpass(img):
    """Local-contrast image: subtract a large-radius blur (the local grey
    background) so low-contrast UI text on a panel stands out, then stretch.
    This is what lets OCR read gray-on-gray electronic face sheets."""
    from PIL import Image, ImageFilter, ImageOps
    r = max(6, round(min(img.size) / 14))
    blur = img.filter(ImageFilter.GaussianBlur(radius=r))
    hp = (np.asarray(img).astype(np.int16)
          - np.asarray(blur).astype(np.int16) + 128)
    hp = np.clip(hp, 0, 255).astype(np.uint8)
    return ImageOps.autocontrast(Image.fromarray(hp), cutoff=1)


def _tsv_words(exe, img, min_conf: float, scale: float,
               origin: tuple[int, int] = (0, 0), tag: str = "") -> list[dict]:
    """Run Tesseract on one prepared image and parse its TSV to word dicts,
    mapping boxes back to the original (pre-upscale) coordinates. ``origin``
    is the tile's (x, y) offset in the original frame, added after the
    scale-back so tiled detections land in frame coordinates. ``tag`` names the
    pass; with the origin it keeps one pass's line numbers from mixing with
    another's when their words are merged."""
    ox, oy = origin
    with tempfile.TemporaryDirectory() as td:
        png = os.path.join(td, "frame.png")
        img.save(png)
        tsv = _run_tsv(exe, png)
    out: list[dict] = []
    # QUOTE_NONE: a recognised word can be a lone '"', which the default
    # dialect read as an opening quote and swallowed the following rows into
    # one bogus multi-line "word".
    for row in csv.DictReader(io.StringIO(tsv), delimiter="\t",
                              quoting=csv.QUOTE_NONE):
        try:
            text = (row.get("text") or "").strip()
            conf = float(row.get("conf", "-1"))
            if not text or conf < min_conf * 100:
                continue
            left, top = int(row["left"]), int(row["top"])
            w, h = int(row["width"]), int(row["height"])
            if scale > 1.0:              # map back to original pixel coordinates
                x0, y0 = int(left / scale), int(top / scale)
                x1 = int(np.ceil((left + w) / scale))
                y1 = int(np.ceil((top + h) / scale))
            else:
                x0, y0, x1, y1 = left, top, left + w, top + h
            out.append({
                "text": text, "conf": conf,
                "box": (y0 + oy, y1 + oy, x0 + ox, x1 + ox),
                "line": (tag, ox, oy, row.get("block_num"),
                         row.get("par_num"), row.get("line_num"))})
        except (ValueError, KeyError, TypeError):
            continue
    return out


def _ocr_words(frame: np.ndarray, min_conf: float,
               faint: bool = True) -> list[dict]:
    """OCR one frame → word dicts: {text, conf, box:(y0,y1,x0,x1), line}.

    Runs two passes - the upscaled grayscale frame and a local-contrast
    (high-pass) version - and merges the words, so low-contrast text (gray
    electronic face sheets) is caught without losing the plain detections.
    Boxes are in the frame's own coordinates.
    """
    exe = tesseract_path()
    if not exe:
        return []
    from PIL import Image
    base = Image.fromarray(_to_uint8(frame))
    if base.mode != "L":                 # text detection is more robust in gray
        base = base.convert("L")
    scale = _ocr_scale(base.width, base.height)

    def prep(im):
        if scale > 1.0:
            im = im.resize((round(im.width * scale), round(im.height * scale)),
                           Image.LANCZOS)
        return im

    # The high-pass pass reads faint, low-contrast text (gray-on-gray input
    # fields on electronic face sheets) that comes back at lower confidence, so
    # it uses a lower floor - caught as review suspects for the user to confirm.
    hp_floor = min(min_conf, _HIGHPASS_MIN_CONF)
    words: list[dict] = []
    seen: set = set()

    def merge(found):
        for w in found:
            # dedupe the same word found in more than one pass/tile (coarse
            # position key in original-frame coordinates).
            key = (w["text"].upper(), w["box"][0] // 24, w["box"][2] // 24)
            if key in seen:
                continue
            seen.add(key)
            words.append(w)

    # Whole-frame passes: plain + local-contrast high-pass. ``faint=False``
    # (cross-sectional images, whose burned-in text is a crisp overlay) skips
    # the high-pass and tiled passes: they only add texture misread as words.
    merge(_tsv_words(exe, prep(base), min_conf, scale, tag="plain"))
    if not faint:
        return words
    merge(_tsv_words(exe, prep(_highpass(base)), hp_floor, scale, tag="hp"))

    # Large document pages (face sheets / scanned forms) upscale too little as a
    # whole frame for faint field text to read; an extra tiled high-pass pass
    # gives each region the ~4x upscale + local stretch a tight crop gets.
    if min(base.width, base.height) > _TILE_MIN_SIDE:
        merge(_tiled_highpass_words(exe, base, hp_floor))
    return words


def _tiled_highpass_words(exe, base, floor: float) -> list[dict]:
    """High-pass OCR over overlapping tiles of a large frame.

    Each tile is cropped, upscaled on its own (so small faint text reaches a
    readable size the whole-frame pass can't give it), high-passed for local
    contrast, and OCR'd; boxes come back in original-frame coordinates via the
    tile origin. Caller dedupes against the whole-frame passes.
    """
    from PIL import Image
    width, height = base.width, base.height
    step = _TILE - _TILE_OVERLAP
    out: list[dict] = []
    for ty in range(0, max(1, height - _TILE_OVERLAP), step):
        for tx in range(0, max(1, width - _TILE_OVERLAP), step):
            crop = base.crop((tx, ty, min(tx + _TILE, width),
                              min(ty + _TILE, height)))
            s = max(1.0, min(_OCR_TARGET_MIN / min(crop.width, crop.height),
                             _TILE_MAX_SCALE))
            hp = _highpass(crop)
            if s > 1.0:
                hp = hp.resize((round(hp.width * s), round(hp.height * s)),
                               Image.LANCZOS)
            out.extend(_tsv_words(exe, hp, floor, s, origin=(tx, ty),
                                  tag="tile"))
    return out


def _detect_boxes(frame: np.ndarray, min_conf: float) -> list:
    """Return [(y0, y1, x0, x1), ...] word boxes above the confidence floor."""
    return [w["box"] for w in _ocr_words(frame, min_conf)]


def classify_words(words: list[dict], phi, min_conf: float = 0.0) -> list[dict]:
    """Tag each OCR word against a :class:`phimatch.PhiSet`.

    Adds ``category`` to each word and returns only the categorised ones:

    * 'name' / 'id' / 'date' - PHI (auto-redacted): the word matches this
      study's metadata (any confidence: a header value is strong evidence; a
      faint read must be 3+ characters), follows a PHI label ("MRN:"), or is a
      PHI-shaped pattern (full / partial date, phone, SSN, 6+ digit number);
    * 'suspect' - a confident name-like word not in the metadata (review).

    ``min_conf`` (0-1) is the floor for everything except metadata matches.
    """
    from . import phimatch
    floor = min_conf * 100
    cats: dict[int, str] = {}
    # Per-word metadata matches.
    for i, w in enumerate(words):
        confident = w["conf"] >= floor
        if not confident and len(_ALPHANUM_RE.sub("", w["text"])) < 3:
            continue
        c = phimatch.match_token(w["text"], phi, fuzzy=confident)
        if c:
            cats[i] = c
    by_line: dict = {}
    for i, w in enumerate(words):
        by_line.setdefault(w["line"], []).append(i)
    for idxs in by_line.values():
        idxs.sort(key=lambda j: words[j]["box"][2])     # left-to-right
    # Multi-word spelled dates, matched per line then mapped back to word boxes.
    for idxs in by_line.values():
        toks = [words[j]["text"] for j in idxs]
        for (st, en) in phimatch.match_phrases(toks, phi):
            for j in idxs[st:en]:
                cats.setdefault(j, "date")
    # PHI-shaped patterns, matched over each line's text so a phone number
    # split into words ("(555)" "123-4567") is caught whole.
    for idxs in by_line.values():
        sure = [j for j in idxs if words[j]["conf"] >= floor]
        for j, cat in _pattern_phi([words[k]["text"] for k in sure], sure):
            cats.setdefault(j, cat)
    # Values printed right after a PHI label ("MRN: 1234567", "DOB 01/02/2020",
    # "Name: Doe") are PHI even when the header no longer holds them (e.g. an
    # already de-identified header): up to 3 following words on the line.
    # Only words that continue the label's run of text count: a gap wider than
    # ~3 character heights, or a low-confidence read, ends the value.
    for idxs in by_line.values():
        for k, j in enumerate(idxs):
            if _label_key(words[j]["text"]) not in _PHI_LABELS:
                continue
            prev = words[j]["box"]
            for m in idxs[k + 1:k + 4]:
                t, box = words[m]["text"], words[m]["box"]
                height = max(1, prev[1] - prev[0])
                key = _label_key(t)
                if (key in _PHI_LABELS or key in _FIELD_JOINED
                        or _ALPHA_RE.sub("", t).upper() in _COMMON_LABELS
                        or box[2] - prev[3] > 3 * height
                        or (words[m]["conf"] < _NAME_SUSPECT_MIN_CONF
                            and not _strong_pattern(t))):
                    break
                if cats.get(m, "suspect") == "suspect" and _ALNUM.search(t):
                    cats[m] = "date" if _DATE_RE.match(t.strip()) else "id"
                prev = box
    # Pattern-based suspects for anything still unmatched.
    for i, w in enumerate(words):
        if i not in cats and w["conf"] >= floor and _is_suspect(w["text"]):
            cats[i] = "suspect"
    out = []
    for i, c in cats.items():
        w = dict(words[i])
        w["category"] = c
        out.append(w)
    return out


_ALPHANUM_RE = re.compile(r"[^A-Za-z0-9]")
_MONTH_WORD = (r"(?:JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|SEPT|OCT|NOV|DEC)"
               r"[A-Z]*\.?")
# PHI-shaped text: auto-redacted like a metadata match.
_PATTERNS = [
    ("id", re.compile(r"(?<![\d.])\d{3}-\d{2}-\d{4}(?![\d.])")),          # SSN
    ("id", re.compile(r"(?<![\d.])(?:\(\d{3}\)\s?|\d{3}[\s.\-])?"
                      r"\d{3}[\s.\-]\d{4}(?![\d.])")),                    # phone
    ("date", re.compile(r"(?<![\d.])\d{1,4}([/.\-])\d{1,2}\1\d{2,4}(?![\d.])")),
    ("date", re.compile(r"(?<![\d./])(?:0?[1-9]|1[0-2])/(?:0?[1-9]|[12]\d|3[01])"
                        r"(?![\d/])")),                                    # m/d
    ("date", re.compile(r"(?<![\d./])(?:0?[1-9]|1[0-2])[/\-](?:19|20)\d{2}"
                        r"(?![\d])")),                                     # m/yyyy
    ("date", re.compile(_MONTH_WORD + r"\s+\d{1,2}(?:ST|ND|RD|TH)?\b"
                        r"|\b\d{1,2}\s+" + _MONTH_WORD + r"(?:\s+\d{2,4})?",
                        re.IGNORECASE)),                                    # Jan 1
    ("id", re.compile(r"(?<![\d.])\d{6,}(?![\d.])")),                       # long no.
]


def _pattern_phi(texts: list[str], idxs: list[int]) -> list[tuple[int, str]]:
    """(word index, category) for words covered by a PHI-shaped pattern in the
    line formed by ``texts`` (one space between words)."""
    line, spans, pos = [], [], 0
    for t in texts:
        spans.append((pos, pos + len(t)))
        line.append(t)
        pos += len(t) + 1
    text = " ".join(line)
    out: list[tuple[int, str]] = []
    for cat, rx in _PATTERNS:
        for m in rx.finditer(text):
            for (a, b), j in zip(spans, idxs):
                if a < m.end() and b > m.start():
                    out.append((j, cat))
    return out


# Common imaging / overlay terms that look alarming but are not PHI. Keeps the
# "suspect" pass from flagging legitimate acquisition text.
_SCAN_TERMS = {
    "KV", "KVP", "MA", "MAS", "MM", "CM", "SEC", "FPS", "HZ", "FOV", "WL", "WW",
    "TR", "TE", "TI", "ETL", "NEX", "SLICE", "THK", "GANTRY", "TILT", "ZOOM",
    "MAG", "AP", "PA", "LAT", "SUP", "INF", "ANT", "POST", "LEFT", "RIGHT",
    "SAG", "COR", "AX", "AXIAL", "PRONE", "SUPINE", "STD", "SOFT", "BONE",
    "HU", "BPM", "CINE", "DOSE", "CTDI", "DLP", "SE", "IM", "SL",
}

# Common ALL-CAPS labels on images (orientation, anatomy, exam/mode words) that
# are not PHI - excluded from the all-caps "name-like" suspect check so the
# review list is not flooded. The user can still flag anything we let through.
_COMMON_LABELS = {
    # orientation / view
    "CORONAL", "SAGITTAL", "AXIAL", "TRANS", "TRANSVERSE", "LONG",
    "LONGITUDINAL", "OBLIQUE", "DECUBITUS", "SUPINE", "PRONE", "ERECT",
    "LEFT", "RIGHT", "MIDLINE", "LATERAL", "MEDIAL", "ANTERIOR", "POSTERIOR",
    "SUPERIOR", "INFERIOR", "PROXIMAL", "DISTAL", "MID", "UPPER", "LOWER",
    # anatomy
    "HEAD", "NECK", "CHEST", "ABDOMEN", "PELVIS", "BRAIN", "SPINE", "KIDNEY",
    "LIVER", "SPLEEN", "BLADDER", "THYROID", "HEART", "AORTA", "CAROTID",
    "RENAL", "HEPATIC", "BREAST", "SCROTUM", "TESTIS", "OVARY", "UTERUS",
    "THORAX", "LUNG", "FEMUR", "HIP", "KNEE", "SHOULDER", "WRIST", "ANKLE",
    "FOOT", "HAND", "ELBOW", "THIGH", "CALF", "GALLBLADDER", "PANCREAS",
    # exam / mode / general
    "NEONATAL", "PEDIATRIC", "ROUTINE", "GENERAL", "STUDY", "EXAM", "VIEW",
    "IMAGE", "SERIES", "DOPPLER", "COLOR", "COLOUR", "POWER", "PULSE", "FLOW",
    "MODE", "FREEZE", "DUAL", "HARMONIC", "COMPOUND", "DEPTH", "FOCUS",
    "FRAME", "ZOOM", "MEASURE", "AREA", "GAIN", "GENERAL", "WITH", "WITHOUT",
    "ECHO", "SCAN", "COMPLETE", "LIMITED", "PORTABLE", "STAT",
    # common ultrasound on-screen control labels
    "GEN", "DYN", "OFF", "RES", "PEN", "MAP", "FRQ", "THI", "CRI", "SRI",
    "GAIN", "PRF", "WF", "SV", "CF", "PW", "CW", "PD", "MI", "TIS", "TIB",
    "TIC", "DR", "FR", "AO", "HD", "VEL", "PSV", "EDV", "RI", "PI", "HR",
    "DIST", "VOL", "LENGTH", "WIDTH", "HEIGHT", "TRV", "LT", "RT", "ABD",
    "OB", "GYN", "VASC", "CARD", "MSK", "SMALL", "PARTS", "LINEAR", "CURVED",
    "PHASED", "PROBE", "PRESET", "POLE", "LOBE", "CORTEX", "VEIN", "ARTERY",
    "VENOUS", "PORTAL", "BILIARY", "CBD", "IVC", "CCA", "ICA", "ECA", "SMA",
    "RUQ", "LUQ", "RLQ", "LLQ", "SPEED", "ANGLE", "SCALE", "BASELINE",
    "VELOCITY", "RATE", "TIME", "LEVEL", "WIDTH", "PERSIST", "FILTER",
    # patient / worklist screen (face sheet) labels and buttons
    "PATIENT", "INFORMATION", "INFO", "EXISTING", "LAST", "FIRST", "FAMILY",
    "MIDDLE", "DATE", "BIRTH", "AGE", "GENDER", "SEX", "ALTERNATE", "COMMENTS",
    "PROCEDURE", "DESCRIPTION", "REQUESTED", "SCHEDULED", "PROCEED",
    "PROTOCOL", "PERFORMED", "REFERRING", "PHYSICIAN", "RECORD", "PROVIDER",
    "CLINICAL", "CODE", "MEANING", "MODALITY", "ULTRASOUND", "WORKLIST",
    "PAUSED", "HISTORY", "ADDITIONAL", "CLEAR", "EDIT", "CANCEL", "CLOSE",
    "PAUSE", "NONE", "WEIGHT", "METRIC", "ENGLISH", "OTHER", "STEP",
    "ACCESSION", "NUMBER", "STATUS", "TYPE", "ORDER", "DEPARTMENT",
    "INSTITUTION", "OPERATOR", "SAVE", "SEARCH", "SELECT", "NEW", "END",
    # vendor / system names printed on screen
    "HEALTHCARE", "MEDICAL", "SYSTEMS", "SIEMENS", "PHILIPS", "TOSHIBA",
    "CANON", "SAMSUNG", "MINDRAY", "ESAOTE", "HITACHI", "ALOKA", "SONOSITE",
    "ACUSON", "LOGIQ", "VOLUSON", "VIVID", "EPIQ", "AFFINITI", "APLIO",
}

# Labels that introduce a PHI value on burned-in overlays / face sheets.
# (Not "MR" / "PT" / "PATIENT": modality text and "Patient Position" overlays.)
_PHI_LABELS = {"MRN", "DOB", "BIRTH", "BORN", "NAME", "PATID", "PATIENTID",
               "ID", "ACC", "ACCESSION", "SSN", "TEL", "PHONE", "MOBILE",
               "CELL", "FAX"}
_ALNUM = re.compile(r"[A-Za-z0-9]")


def _label_key(text: str) -> str:
    """'MRN:' / 'Acc#' / 'D.O.B.' -> 'MRN' / 'ACC' / 'DOB' for label lookup."""
    return re.sub(r"[^A-Z]", "", text.upper())


# Full dates (01/02/2020, 2020-01-02, 1.2.2020) or a slashed day/month (03/04);
# a bare decimal ("1.2", "0.45") is a measurement, not a date.
_DATE_RE = re.compile(r"^(\d{1,4}([/.\-])\d{1,2}\2\d{1,4}"
                      r"|(0?[1-9]|1[0-2])/(0?[1-9]|[12]\d|3[01]))$")
_NAME_RE = re.compile(r"^[A-Z][a-z]{2,}$")      # a single Capitalised word
_ALPHA_RE = re.compile(r"[^A-Za-z']")


def _is_suspect(text: str) -> bool:
    t = text.strip()
    up = re.sub(r"[^A-Z0-9]", "", t.upper())
    if not up or up in _SCAN_TERMS:
        return False
    if _DATE_RE.match(t):                       # date-like with separators
        return True
    if up.isdigit() and len(up) >= 6:           # long bare number (MRN/acc-like)
        return True
    # Name checks run on the alphabetic core so trailing punctuation does not
    # hide a name - e.g. "Doe," ("Lastname, Firstname") or "SMITH:".
    alpha = _ALPHA_RE.sub("", t)
    if alpha.upper() in _COMMON_LABELS or _label_key(t) in _PHI_LABELS:
        return False                            # "Gain", "Healthcare", "MRN:"
    if _NAME_RE.match(alpha):                   # Title-case word (e.g. "Smith")
        return True
    if (3 <= len(alpha) <= 20 and alpha.isupper()   # ALL-CAPS name ("O'BRIEN")
            and up not in _COMMON_LABELS):
        return True
    return False


def _modality_ok(ds, modalities) -> bool:
    if not modalities:
        return True
    mod = str(getattr(ds, "Modality", "")).upper()
    return mod in [m.upper() for m in modalities]


def _warn_unavailable() -> None:
    global _warned_missing
    if not _warned_missing:
        log.warning("OCR requested but no tesseract executable was found; "
                    "skipping burned-in text handling.")
        _warned_missing = True


# Cross-sectional modalities: burned-in text, when present, is a bright overlay
# (scanner annotations); the image itself is anatomy that OCR misreads as short
# "words". For these, pattern suspects must sit on overlay-bright pixels.
CROSS_SECTIONAL = {"CT", "MR", "PT", "NM"}
_OVERLAY_LEVEL = 0.9      # of the frame's range: overlay text is at/near max
_OVERLAY_FRACTION = 0.05  # share of the word box that must be that bright


_NAME_SUSPECT_MIN_CONF = 60
_MATCH_FLOOR = 0.15       # OCR floor for words compared with the header


def _strong_pattern(text: str) -> bool:
    """Date-like or a long bare number (MRN / accession-like)."""
    t = text.strip()
    digits = re.sub(r"[^0-9]", "", t)
    return bool(_DATE_RE.match(t)) or (digits == re.sub(r"[^A-Z0-9]", "",
                                       t.upper()) and len(digits) >= 6)


def overlay_like(frame, box) -> bool:
    """True when the word box holds overlay-bright pixels (rendered text),
    not mid-gray anatomy texture."""
    f = np.asarray(frame, dtype=np.float64)
    if f.ndim == 3:
        f = f.mean(axis=2)
    lo, hi = float(f.min()), float(f.max())
    y0, y1, x0, x1 = box
    crop = f[max(0, y0):y1 + 1, max(0, x0):x1 + 1]
    if hi <= lo or crop.size == 0:
        return False
    bright = (crop - lo) / (hi - lo) >= _OVERLAY_LEVEL
    return float(bright.mean()) >= _OVERLAY_FRACTION


def _representative_frame(arr):
    """(frame, is_single) — a 2D/RGB frame to OCR (first frame of a stack)."""
    single = arr.ndim == 2 or (arr.ndim == 3 and arr.shape[2] in (3, 4))
    return (arr if single else arr[0]), single


def _blank_boxes(arr, boxes, single) -> None:
    for (y0, y1, x0, x1) in boxes:
        if single:
            arr[y0:y1 + 1, x0:x1 + 1, ...] = 0
        else:
            arr[:, y0:y1 + 1, x0:x1 + 1, ...] = 0


def _write_back(ds, arr, ts) -> bool:
    try:
        ds.PixelData = arr.tobytes()
        if ts.is_compressed:
            from pydicom.uid import ExplicitVRLittleEndian
            ds.file_meta.TransferSyntaxUID = ExplicitVRLittleEndian
            ds["PixelData"].VR = "OW" if int(
                getattr(ds, "BitsAllocated", 16)) > 8 else "OB"
        # pydicom's pixel_array converts any YBR colour (compressed JPEG cines or
        # uncompressed YBR_FULL/422) to interleaved RGB, so the stored bytes are
        # now RGB. Relabel them, or a DICOM viewer renders the output green.
        pi = str(getattr(ds, "PhotometricInterpretation", "")).upper()
        if arr.ndim >= 3 and arr.shape[-1] == 3 and pi.startswith("YBR"):
            ds.PhotometricInterpretation = "RGB"
            ds.PlanarConfiguration = 0
            ds.SamplesPerPixel = 3
        elif arr.ndim >= 3 and int(getattr(ds, "PlanarConfiguration", 0) or 0):
            # pixel_array is always colour-by-pixel; left at 1 (colour-by-
            # plane) the header would scramble the image just written.
            ds.PlanarConfiguration = 0
        return True
    except Exception as exc:  # noqa: BLE001
        log.warning("OCR write-back failed: %s", exc)
        return False


def _ensure_transfer_syntax(ds) -> None:
    """Make ``ds`` decodable when it was read without file meta.

    Some exported DICOM have no part-10 file meta / TransferSyntaxUID, so
    ``pixel_array`` raises and the object silently escapes redaction. Default a
    missing transfer syntax to Implicit VR Little Endian (the DICOM default for
    a dataset with no file meta), which lets uncompressed pixels decode.
    """
    from pydicom.dataset import FileMetaDataset
    from pydicom.uid import ImplicitVRLittleEndian
    fm = getattr(ds, "file_meta", None)
    if fm is None:
        ds.file_meta = fm = FileMetaDataset()
    if "TransferSyntaxUID" not in fm:
        fm.TransferSyntaxUID = ImplicitVRLittleEndian


def redact_boxes(ds, boxes) -> int:
    """Black out the given ``(y0, y1, x0, x1)`` boxes in ``ds`` in place.

    No OCR - used to apply human-confirmed (adjudicated) regions, so it works
    even without a Tesseract engine. On a multi-frame object the boxes are
    blanked on every frame (burned-in overlays repeat). Returns the number of
    boxes written, or 0 if the pixels can't be read or written back.
    """
    boxes = list(boxes or [])
    if not boxes:
        return 0
    try:
        _ensure_transfer_syntax(ds)
        ts = ds.file_meta.TransferSyntaxUID
        arr = ds.pixel_array
    except Exception as exc:  # noqa: BLE001
        log.warning("Redact skipped (cannot read pixels): %s", exc)
        return 0
    _, single = _representative_frame(arr)
    _blank_boxes(arr, boxes, single)
    if _write_back(ds, arr, ts):
        return len(boxes)
    return 0


# --- Label-anchored field blanking ------------------------------------------
# Electronic face sheets (scanner worklist / patient screens captured as images)
# print field LABELS crisply but their VALUES sit in low-contrast input boxes OCR
# often cannot read. When a PHI label is read, the input box right of it - a
# solid block of a different shade - is blanked whole, whatever it holds.
# Phrases are matched on label keys (letters only, upper case), longest first;
# the anchor is the phrase's last word.
_FIELD_LABELS: dict[tuple, str] = {
    ("LAST", "FAMILY", "NAME"): "name", ("FAMILY", "NAME"): "name",
    ("LAST", "NAME"): "name", ("FIRST", "NAME"): "name",
    ("GIVEN", "NAME"): "name", ("MIDDLE", "NAME"): "name", ("MIDDLE",): "name",
    ("PATIENT", "NAME"): "name", ("NAME",): "name", ("SURNAME",): "name",
    ("EXAM", "PERFORMED", "BY"): "name", ("PERFORMED", "BY"): "name",
    ("PERFORMED",): "name", ("PERTORMED",): "name",       # a common misread
    ("REFERRING", "PHYSICIAN"): "name", ("PHYSICIAN", "OF", "RECORD"): "name",
    ("ATTENDING", "PHYSICIAN"): "name", ("REQUESTING", "PHYSICIAN"): "name",
    ("PHYSICIAN",): "name", ("OPERATOR",): "name", ("SONOGRAPHER",): "name",
    ("TECHNOLOGIST",): "name",
    ("PATIENT", "ID"): "id", ("ALTERNATE", "ID"): "id", ("OTHER", "PATIENT",
                                                         "IDS"): "id",
    ("REQUESTED", "PROCEDURE", "ID"): "id", ("MRN",): "id", ("ID",): "id",
    ("ACCESSION",): "id", ("ACCESSION", "NUMBER"): "id", ("ACC",): "id",
    ("ACCOUNT",): "id", ("SSN",): "id", ("PHONE",): "id", ("ADDRESS",): "id",
    ("COMMENTS",): "id", ("GENDER",): "id", ("SEX",): "id",
    ("DATE", "OF", "BIRTH"): "date", ("BIRTH", "DATE"): "date",
    ("DOB",): "date", ("BIRTHDATE",): "date",
}
# Matched with spaces ignored: OCR often runs a label together
# ("Last/FamilyName", "FirstName") or splits it.
_FIELD_JOINED = {"".join(k): c for k, c in _FIELD_LABELS.items()}
_FIELD_MAX_WORDS = 4
_FIELD_TOL = 10           # gray levels: "same shade" as the field / background


def _gray_f(frame) -> np.ndarray:
    g = _to_uint8(frame).astype(np.float32)
    return g.mean(axis=2) if g.ndim == 3 else g


def _field_labels(words: list[dict]) -> list[tuple[str, str, tuple]]:
    """``(label text, category, box)`` for each PHI field label read. The box
    spans the label's words left to right, with the height of its tightest
    word (a high-pass read can come back with a box several lines tall)."""
    by_line: dict = {}
    for w in words:
        by_line.setdefault(w["line"], []).append(w)
    out = []
    for ws in by_line.values():
        ws = sorted(ws, key=lambda w: w["box"][2])
        keyed = [(w, _label_key(w["text"])) for w in ws]
        keyed = [(w, k) for w, k in keyed if k]          # skip "/", ":", "#"
        i = 0
        while i < len(keyed):
            hit = None
            for n in range(min(_FIELD_MAX_WORDS, len(keyed) - i), 0, -1):
                part = [w for w, _k in keyed[i:i + n]]
                if not _one_run(part):
                    continue
                cat = _FIELD_JOINED.get("".join(k for _w, k in keyed[i:i + n]))
                if cat:
                    hit = (n, cat, part)
                    break
            if not hit:
                i += 1
                continue
            n, cat, part = hit
            # A trailing ":" / "#" right after the label belongs to it.
            last = part[-1]
            for w in ws:
                if (w["box"][2] >= last["box"][3] - 1 and not _label_key(w["text"])
                        and w["box"][2] - last["box"][3] <= 6):
                    part = part + [w]
                    last = w
            tight = min(part, key=lambda w: w["box"][1] - w["box"][0])
            box = (tight["box"][0], tight["box"][1],
                   min(w["box"][2] for w in part), max(w["box"][3] for w in part))
            out.append((" ".join(w["text"] for w in part), cat, box))
            i += n
    return out


def _one_run(part: list[dict]) -> bool:
    """Words that sit on one row, each close after the previous."""
    for a, b in zip(part, part[1:]):
        ha = a["box"][1] - a["box"][0] + 1
        hb = b["box"][1] - b["box"][0] + 1
        overlap = min(a["box"][1], b["box"][1]) - max(a["box"][0], b["box"][0])
        if overlap < 0.4 * min(ha, hb):
            return False
        if b["box"][2] - a["box"][3] > 2 * min(ha, hb):
            return False
    return True


def _runs_end(diff_ok: np.ndarray, start: int, max_bad: int) -> int:
    """Last index from ``start`` before a run of more than ``max_bad``
    consecutive False values (text strokes inside a field are short runs)."""
    last, bad = start, 0
    for x in range(start, len(diff_ok)):
        if diff_ok[x]:
            last, bad = x, 0
        else:
            bad += 1
            if bad > max_bad:
                break
    return last


def _dominant(values: np.ndarray):
    """The most common shade among ``values`` (8-level bins, then the median
    of the values near it), or None if there are none."""
    if values.size == 0:
        return None
    bins = np.round(values / 8).astype(int)
    mode = np.bincount(bins - bins.min()).argmax() + bins.min()
    near = values[np.abs(values - mode * 8) <= _FIELD_TOL]
    return float(np.median(near)) if near.size else float(mode * 8)


def _last_run_end(same: np.ndarray, start: int, end: int, k: int):
    """End of the last run of ``k``+ consecutive True values in
    ``same[start:end + 1]`` (antialiased text beside a field is never a run)."""
    last, run = None, 0
    for x in range(start, end + 1):
        run = run + 1 if same[x] else 0
        if run >= k:
            last = x
    return last


def _field_right_of(g: np.ndarray, box: tuple):
    """The input box right of a label at ``box`` → (y0, y1, x0, x1) or None.

    Reads a row profile through the label's middle (median over half the text
    height, so strokes of a value don't break it), skips the background gap,
    and takes the span up to where the background returns; the field shade is
    the span's dominant shade and the field ends at its last run of it (so
    text right after it, e.g. "Patient Age", is left alone). Rows count while
    30%+ of them are that shade. Same-shade boxes a short gap apart (a DOB
    split into "MM / DD / YYYY") are one field.
    """
    hgt, wid = g.shape
    y0, y1, _x0, x1 = box
    h = max(4, y1 - y0 + 1)
    yc = (y0 + y1) // 2
    band = g[max(0, yc - h // 4):min(hgt, yc + h // 4 + 1)]
    if band.size == 0 or x1 + 2 >= wid:
        return None
    prof = np.median(band, axis=0)
    k = max(3, h // 2)                       # a field is at least this wide
    gap = max(2, h // 3)
    bg = float(np.median(prof[x1 + 1:min(wid, x1 + 1 + gap)]))
    fx0 = None
    for x in range(x1 + 1, min(wid - k, x1 + 1 + 3 * h)):
        seg = prof[x:x + k]
        if np.all(np.abs(seg - bg) > _FIELD_TOL):
            fx0 = x
            break
    if fx0 is None:
        return None
    # The field ends where the panel background comes back for a stretch -
    # not where its own shade first changes, so a value's dense or dark
    # letters inside it never cut it short.
    not_bg = np.abs(prof - bg) > _FIELD_TOL
    end = min(_runs_end(not_bg, fx0, max(6, h // 2)), fx0 + int(0.7 * wid))
    fc = _dominant(prof[fx0:end + 1][not_bg[fx0:end + 1]])
    if fc is None or abs(fc - bg) <= _FIELD_TOL:
        return None
    same = np.abs(prof - fc) <= _FIELD_TOL
    fx1 = _last_run_end(same, fx0, end, k)
    if fx1 is None:
        return None
    # Chain same-shade boxes split by a wider separator ("  /  ").
    while True:
        nxt = next((x for x in range(fx1 + 1, min(wid - k, fx1 + 2 + int(1.5 * h)))
                    if np.all(same[x:x + k])), None)
        if nxt is None:
            break
        end = _runs_end(not_bg, nxt, max(6, h // 2))
        fx1 = _last_run_end(same, nxt, end, k) or fx1
        if fx1 < nxt:
            break
    if fx1 - fx0 + 1 < 2 * h or fx1 - fx0 + 1 > 0.7 * wid:
        return None
    # A row belongs to the field while a fair share of it is the field shade
    # (a value's letters cover the rest); the gap between stacked fields is
    # background all the way across.
    near = np.abs(g[:, fx0:fx1 + 1] - fc) <= _FIELD_TOL
    row_ok = near.mean(axis=1) >= 0.3
    if not row_ok[yc]:
        cand = [y for y in range(max(0, yc - h // 2), min(hgt, yc + h // 2 + 1))
                if row_ok[y]]
        if not cand:
            return None
        yc = min(cand, key=lambda y: abs(y - yc))
    fy0 = fy1 = yc
    while fy0 > 0 and row_ok[fy0 - 1] and yc - fy0 < 12 * h:
        fy0 -= 1
    while fy1 < hgt - 1 and row_ok[fy1 + 1] and fy1 - yc < 12 * h:
        fy1 += 1
    if fy1 - fy0 + 1 < 0.6 * h:
        return None
    p = 2                                    # cover the border / highlight
    return (max(0, fy0 - p), min(hgt - 1, fy1 + p), max(0, fx0 - p),
            min(wid - 1, fx1 + p))


def field_hits(frame, words: list[dict]) -> list[dict]:
    """PHI findings for the input boxes beside PHI labels (see above). The
    text is "[<label> field]" - the label, never the value. Each carries the
    label's own box as ``label_box``."""
    labels = _field_labels(words)
    if not labels:
        return []
    g = _gray_f(frame)
    out, seen = [], set()
    for text, cat, box in labels:
        fb = _field_right_of(g, box)
        if fb is None or fb in seen:
            continue
        seen.add(fb)
        out.append({"text": f"[{text} field]", "conf": 100.0, "box": fb,
                    "line": None, "category": cat, "field": True,
                    "label_box": box})
    return out


def _mostly_inside(inner: tuple, outer: tuple, share: float = 0.6) -> bool:
    """True when at least ``share`` of box ``inner`` lies within ``outer``."""
    h = min(inner[1], outer[1]) - max(inner[0], outer[0]) + 1
    w = min(inner[3], outer[3]) - max(inner[2], outer[2]) + 1
    area = (inner[1] - inner[0] + 1) * (inner[3] - inner[2] + 1)
    return h > 0 and w > 0 and area > 0 and h * w >= share * area


def scan_and_redact(ds, phi=None, *, min_confidence: float = 0.5,
                    modalities=None, redact: bool = False,
                    errors: list | None = None) -> tuple[list, int]:
    """Single OCR pass: classify burned-in text and, if ``redact``, blank PHI.

    Returns ``(findings, redacted)``. ``findings`` are classify_words dicts
    ('name'/'id'/'date' matched this study's metadata, or 'suspect' by pattern).
    When ``redact`` is set, the boxes matched to metadata (not suspects) are
    blacked out IN PLACE and ``redacted`` is the count; suspects are never
    auto-redacted (they need review). ``phi`` is built from ``ds`` if omitted.
    No-op when OCR is unavailable, the modality is filtered out, or pixels can't
    be read; ``errors`` (a list) then receives the exception for the last case
    and for a failed OCR, which otherwise look the same as "no text found".
    """
    if not _modality_ok(ds, modalities):
        return [], 0
    if not available():
        _warn_unavailable()
        return [], 0
    if phi is None:
        from . import phimatch
        phi = phimatch.build_phi(ds)
    try:
        _ensure_transfer_syntax(ds)
        ts = ds.file_meta.TransferSyntaxUID
        arr = ds.pixel_array
    except Exception as exc:  # noqa: BLE001
        log.warning("OCR skipped (cannot read pixels): %s", exc)
        if errors is not None:
            errors.append(exc)
        return [], 0
    rep, single = _representative_frame(arr)
    cross = str(getattr(ds, "Modality", "")).upper() in CROSS_SECTIONAL
    try:
        # Read down to a low floor so a faint name can still match the header;
        # classify_words applies min_confidence to everything else.
        words = _ocr_words(rep, min(min_confidence, _MATCH_FLOOR),
                           faint=not cross)
        hits = classify_words(words, phi, min_confidence)
        fields = [] if cross else field_hits(rep, words)
    except Exception as exc:  # noqa: BLE001
        log.warning("OCR scan failed: %s", exc)
        if errors is not None:
            errors.append(exc)
        return [], 0
    if fields:
        # A read inside a blanked field, or the field's own label words, need
        # no review of their own.
        zones = [f["box"] for f in fields] + [f["label_box"] for f in fields]
        hits = [h for h in hits if h["category"] != "suspect"
                or not any(_mostly_inside(h["box"], z) for z in zones)]
        hits += [{k: v for k, v in f.items() if k != "label_box"}
                 for f in fields]
    if cross:   # metadata matches always stay; texture "words" do not
        hits = [h for h in hits
                if h["category"] != "suspect" or overlay_like(rep, h["box"])]
    # Outside full-page documents (whose faint field text reads low), a
    # name-like suspect needs a confident read: speckle and texture misread
    # as short words score low. Date / long-number patterns always stay.
    if min(rep.shape[:2]) <= _TILE_MIN_SIDE:
        hits = [h for h in hits if h["category"] != "suspect"
                or h["conf"] >= _NAME_SUSPECT_MIN_CONF
                or _strong_pattern(h["text"])]
    redacted = 0
    if redact:
        boxes = [h["box"] for h in hits if h["category"] != "suspect"]
        if boxes:
            _blank_boxes(arr, boxes, single)
            if _write_back(ds, arr, ts):
                redacted = len(boxes)
                for h in hits:
                    if h["category"] != "suspect":
                        h["cleaned"] = True
                log.info("OCR redacted %d PHI region(s).", redacted)
    return hits, redacted


def scan_dataset(ds, phi=None, *, min_confidence: float = 0.5,
                 modalities=None) -> list[dict]:
    """Classify burned-in text WITHOUT modifying pixels (read-only wrapper)."""
    return scan_and_redact(ds, phi, min_confidence=min_confidence,
                           modalities=modalities, redact=False)[0]


def find_all_text(ds, *, min_confidence: float = 0.5,
                  errors: list | None = None) -> list[dict]:
    """Every text region ``redact_burned_in_text(mode="all")`` would blank, as
    findings of category "text". Read-only; ``errors`` as scan_and_redact."""
    try:
        _ensure_transfer_syntax(ds)
        rep, _single = _representative_frame(ds.pixel_array)
        words = _ocr_words(rep, min_confidence)
        cross = str(getattr(ds, "Modality", "")).upper() in CROSS_SECTIONAL
        fields = [] if cross else field_hits(rep, words)
    except Exception as exc:  # noqa: BLE001
        log.warning("OCR detection failed: %s", exc)
        if errors is not None:
            errors.append(exc)
        return []
    out = [dict(w, category="text") for w in words]
    return out + [dict({k: v for k, v in f.items() if k != "label_box"},
                       category="text") for f in fields]


def redact_burned_in_text(ds, *, min_confidence: float = 0.5, modalities=None,
                          mode: str = "all", phi=None) -> int:
    """Black out burned-in text in ``ds`` in place. Returns boxes redacted.

    ``mode`` = 'all' blanks every detected text region (highest recall);
    'phi' blanks only regions whose text matches this study's metadata PHI
    (precise — keeps scan parameters). No-op (returns 0) when OCR is unavailable,
    the modality is filtered out, or pixels can't be read/written.
    """
    if mode == "phi":
        return scan_and_redact(ds, phi, min_confidence=min_confidence,
                               modalities=modalities, redact=True)[1]
    # mode 'all': blank every detected region.
    if not _modality_ok(ds, modalities):
        return 0
    if not available():
        _warn_unavailable()
        return 0
    try:
        ts = ds.file_meta.TransferSyntaxUID
        arr = ds.pixel_array
    except Exception as exc:  # noqa: BLE001
        log.warning("OCR skipped (cannot read pixels): %s", exc)
        return 0
    rep, single = _representative_frame(arr)
    cross = str(getattr(ds, "Modality", "")).upper() in CROSS_SECTIONAL
    try:
        words = _ocr_words(rep, min_confidence)
        boxes = [w["box"] for w in words]
        if not cross:                    # unread values in face-sheet fields
            boxes += [f["box"] for f in field_hits(rep, words)]
    except Exception as exc:  # noqa: BLE001
        log.warning("OCR detection failed: %s", exc)
        return 0
    if not boxes or not _write_back_after_blank(ds, arr, boxes, single, ts):
        return 0
    log.info("OCR redacted %d burned-in text region(s) [mode=all].", len(boxes))
    return len(boxes)


def _write_back_after_blank(ds, arr, boxes, single, ts) -> bool:
    _blank_boxes(arr, boxes, single)
    return _write_back(ds, arr, ts)
