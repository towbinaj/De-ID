"""Plain image files (JPEG / PNG / ...) in the Pixel PHI Scan.

Scanners sometimes export burned-in images as plain JPEG/PNG alongside DICOM.
These are not DICOM, so there is no header metadata to match against: every
detected name / date / long number is a review *suspect* the user adjudicates,
and cleaning writes a blacked-out copy in the same image format. (The scan's
metadata-matching auto-redaction applies to DICOM only.)
"""

from __future__ import annotations

from pathlib import Path

import numpy as np

from .engine.ocr import _blank_boxes

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff", ".gif"}


def is_image(path) -> bool:
    """True for a supported plain-image file (by extension)."""
    return Path(path).suffix.lower() in IMAGE_EXTS


def load_gray(path) -> np.ndarray:
    """Grayscale pixel array for OCR (same width/height as the original)."""
    from PIL import Image
    with Image.open(path) as im:
        return np.asarray(im.convert("L"))


def redact(src, boxes, dest) -> int:
    """Black out ``boxes`` in the image at ``src`` and save to ``dest``.

    Writes in the destination's format (kept from the original extension) and
    returns the number of boxes blanked, or 0 if nothing was written.
    """
    from PIL import Image
    boxes = list(boxes or [])
    if not boxes:
        return 0
    with Image.open(src) as im:
        # A palette image's array holds palette indices, not colours: work in
        # colour so the blanked box is black and the rest keeps its colours.
        if im.mode in ("P", "PA"):
            im = im.convert("RGBA" if _has_alpha(im) else "RGB")
        else:
            im.load()
        mode, bands = im.mode, im.getbands()
        arr = np.array(im)
    # A plain image is one picture: (h, w) or (h, w, channels) - including
    # 2-channel grey + alpha (LA), which must not be read as frames.
    _blank_boxes(arr, boxes, True)
    # Zero is black in every mode but two channels: alpha (keep the box
    # opaque) and CMYK's K (full ink, or the box would be white).
    top = (np.iinfo(arr.dtype).max if np.issubdtype(arr.dtype, np.integer)
           else 1.0)
    for ch in ("A", "K"):
        if ch in bands:
            c = bands.index(ch)
            for (y0, y1, x0, x1) in boxes:
                arr[y0:y1 + 1, x0:x1 + 1, c] = top
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    out = _to_image(arr, mode)
    # JPEG can't hold alpha; drop it. Keep PNG/others as-is.
    if dest.suffix.lower() in (".jpg", ".jpeg") and out.mode not in ("RGB", "L"):
        out = out.convert("RGB")
    out.save(dest)
    return len(boxes)


def _has_alpha(im) -> bool:
    return im.mode == "PA" or "transparency" in im.info


def _to_image(arr, mode):
    """``arr`` back to a PIL image in the original ``mode``.

    ``Image.fromarray`` infers the mode from the array (L, LA, RGB, RGBA,
    I;16, 1, ...). Modes that share a layout with another (CMYK reads as RGBA,
    YCbCr / LAB as RGB) are rebuilt from the same bytes in the original mode.
    (Pillow 13 removed ``fromarray(arr, mode)`` for changing data types.)
    """
    from PIL import Image
    out = Image.fromarray(arr)
    if out.mode != mode:
        try:
            if len(Image.new(mode, (1, 1)).getbands()) == len(out.getbands()):
                out = Image.frombytes(mode, out.size, arr.tobytes())
        except (ValueError, TypeError):
            pass                                 # keep the inferred mode
    return out
