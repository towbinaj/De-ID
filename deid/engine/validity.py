"""Per-tag validity status shared by the Tag Lister and Tag Compare views.

Vendored from the DICOM Toolkit (``tools/validity.py`` + the VR check from
``tools/dicomtags.py``). De-ID does not bundle the DICOM standard for IOD
conformance, so only the VR/value check runs here; the ``warn`` (not in IOD)
bucket is kept so an IOD code can still be passed in by a caller.

Buckets:
  valid - value conforms to its VR
  error - bad VR value (or an IOD error code, when one is supplied)
  warn  - present but not defined for the IOD (TagUnexpected)
  na    - not evaluated (sequences)
"""

from __future__ import annotations

from datetime import date

from pydicom import config as _pdconfig
from pydicom.valuerep import validate_value

# Buckets the views offer as filters (no IOD check -> no "warn" filter).
CATEGORIES = ["valid", "error", "na"]
LABELS = {"valid": "Valid", "error": "Error", "warn": "Not in IOD", "na": "N/A"}
ICONS = {"valid": "✓", "error": "✗", "warn": "⚠", "na": "·"}
# Row colours for the Tag Lister / Tag Compare tables (valid rows keep the
# default foreground, so "" = no override).
COLORS = {"valid": "", "error": "#d9695f", "warn": "#d9a441", "na": "#8a8a8a"}

_ERROR_CODES = {"TagEmpty", "TagNotAllowed", "EnumValueNotAllowed"}


def validate(vr: str, value: str) -> tuple[bool, str]:
    """Validate a string value against a DICOM VR. Empty is always allowed
    (Type 2). Returns ``(ok, message)``."""
    if value is None or value == "":
        return True, ""
    try:
        validate_value(vr, value, _pdconfig.RAISE)
    except Exception as exc:  # noqa: BLE001 - the message is the useful part
        return False, str(exc).split(" Please see")[0].strip()
    # pydicom checks DA/DT format but not calendar validity (e.g. Feb 30).
    if vr in ("DA", "DT") and len(value) >= 8 and value[:8].isdigit():
        try:
            date(int(value[:4]), int(value[4:6]), int(value[6:8]))
        except ValueError:
            return False, f"'{value[:8]}' is not a real calendar date"
    return True, ""


def status(vr: str, value: str, conf_code: str | None = None) -> str:
    """Validity bucket for one element. ``conf_code`` is an optional IOD
    conformance code for this tag, or None."""
    if conf_code == "TagUnexpected":
        return "warn"
    if conf_code in _ERROR_CODES:
        return "error"
    if (vr or "") == "SQ":
        return "na"
    ok, _ = validate(vr or "", value or "")
    return "valid" if ok else "error"


def worst(a: str, b: str) -> str:
    """The more-severe of two statuses (error > warn > valid > na)."""
    for s in ("error", "warn", "valid"):
        if a == s or b == s:
            return s
    return "na"
