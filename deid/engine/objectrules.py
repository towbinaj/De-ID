"""Rule-based object / series dropping and quarantine.

Some whole objects shouldn't be shared at all - Secondary Capture images,
encapsulated PDFs/CDAs, and scanned documents routinely carry burned-in or
free-text PHI that attribute de-identification can't clean. A drop rule matches
such objects by a tag value and either:

* ``drop``       - discard the object entirely (never written to the output), or
* ``quarantine`` - set the ORIGINAL aside in the local quarantine folder for a
  human to review (also never written to the output).

Rules act at two scopes:

* ``instance`` - decided per object, on its own values.
* ``series``   - if ANY object in a series matches, the WHOLE series is removed
  (so a multi-object scanned-document series goes together). Series-scope rules
  need a pre-scan of the batch, done by ``fileproc``.

Nothing here deletes the user's source files; ``drop`` simply omits them from
the output, and ``quarantine`` copies the original aside.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, asdict, field

from pydicom.tag import Tag
from pydicom.datadict import tag_for_keyword

OPS = ["equals", "not_equals", "contains", "regex", "in", "exists", "absent",
       "category"]
ACTIONS = ["drop", "quarantine"]
SCOPES = ["instance", "series"]

# Common SOP Class UIDs worth dropping by default.
_SC_IMAGE = "1.2.840.10008.5.1.4.1.1.7"
_SC_MULTIFRAME = "|".join(f"{_SC_IMAGE}.{n}" for n in (1, 2, 3, 4))
_ENCAP_PDF = "1.2.840.10008.5.1.4.1.1.104.1"
_ENCAP_CDA = "1.2.840.10008.5.1.4.1.1.104.2"


def _resolve_tag(spec: str):
    spec = str(spec or "").strip()
    if not spec:
        return None
    s = spec.replace(",", "").replace("x", "")
    if len(s) == 8 and all(c in "0123456789abcdefABCDEF" for c in s):
        return Tag(int(s[:4], 16), int(s[4:8], 16))
    t = tag_for_keyword(spec)
    return Tag(t) if t is not None else None


@dataclass
class DropRule:
    tag: str = "Modality"        # keyword or 8-hex
    op: str = "equals"
    value: str = ""
    action: str = "drop"         # drop | quarantine
    scope: str = "instance"      # instance | series
    ignore_case: bool = True
    # op == "category": the keyword lists classify() uses (category -> text).
    keywords: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "DropRule":
        fields = cls.__dataclass_fields__
        return cls(**{k: d[k] for k in fields if k in d})


def parse_rules(items) -> list[DropRule]:
    out = []
    for it in items or []:
        try:
            out.append(it if isinstance(it, DropRule) else DropRule.from_dict(it))
        except (TypeError, ValueError):
            continue
    return out


def value_of(ds, tag_spec: str):
    """(present, str_value) for a tag on a dataset."""
    tag = _resolve_tag(tag_spec)
    if tag is None or tag not in ds:
        return False, ""
    return True, str(ds[tag].value)


def rule_matches(ds, rule: DropRule) -> bool:
    op = rule.op
    if op == "category":
        return classify(ds, rule.keywords) == (rule.value or "")
    present, val = value_of(ds, rule.tag)
    if op == "exists":
        return present
    if op == "absent":
        return not present
    if not present:
        return False
    target = rule.value or ""
    if op == "regex":
        flags = re.IGNORECASE if rule.ignore_case else 0
        try:
            return re.search(target, val, flags) is not None
        except re.error:
            return False
    v = val.lower() if rule.ignore_case else val
    t = target.lower() if rule.ignore_case else target
    if op == "equals":
        return v == t
    if op == "not_equals":
        return v != t
    if op == "contains":
        return t in v
    if op == "in":
        options = {s.strip() for s in re.split(r"[|,]", t) if s.strip()}
        return v in options
    return False


def evaluate(ds, rules: list[DropRule]) -> DropRule | None:
    """The first rule that matches ``ds``, or None."""
    for rule in rules:
        if rule_matches(ds, rule):
            return rule
    return None


def split_by_scope(rules: list[DropRule]):
    """(instance_rules, series_rules)."""
    inst = [r for r in rules if r.scope != "series"]
    series = [r for r in rules if r.scope == "series"]
    return inst, series


# -- object categories (keep / delete per project) -----------------------
_SOP = "1.2.840.10008.5.1.4.1.1."
_SC_SOPS = {_SC_IMAGE} | set(_SC_MULTIFRAME.split("|"))
_ENCAP_SOPS = {_ENCAP_PDF, _ENCAP_CDA}
_DOSE_SOPS = {_SOP + "88.67", _SOP + "88.68", _SOP + "88.73",
              _SOP + "88.76"}
_KO_SOP = _SOP + "88.59"
# Visible-light photographs and video (faces, tattoos, wristbands, rooms).
_PHOTO_VIDEO_SOPS = {_SOP + "77.1.4",       # VL Photographic Image
                     _SOP + "77.1.4.1",     # Video Photographic Image
                     _SOP + "77.1.1.1",     # Video Endoscopic Image
                     _SOP + "77.1.2.1"}     # Video Microscopic Image
_PHOTO_MODALITIES = {"XC"}                  # external-camera photography
_DOSE_CODES = {"113701", "73569-6"}    # X-Ray Radiation Dose Report, etc.

# (key, label) in classification precedence: an object belongs to the FIRST
# category it matches, so a dose screen saved as an SC counts as "dose".
CATEGORIES: list[tuple[str, str]] = [
    ("dose", "Dose reports"),
    ("face_sheet", "Face sheets"),
    ("scanned_doc", "Scanned documents"),
    ("photo_video", "Photos & video"),
    ("burned_in", "Burned-in annotation flagged"),
    ("ko", "Key objects (KO)"),
    ("pr", "Presentation states (PR)"),
    ("sr", "Structured reports (SR)"),
    ("sc", "Secondary captures (SC)"),
]
CATEGORY_LABELS = dict(CATEGORIES)
FILTER_ACTIONS = ["keep", "drop", "quarantine"]
# A category a profile doesn't mention is deleted: these objects routinely
# carry PHI that tag de-identification can't clean, so keeping one is opt-in.
DEFAULT_FILTER = "drop"
# Exceptions. Burned-in annotation is flagged on nearly every ultrasound
# image, so by default those objects are quarantined (kept out of the output,
# originals set aside for review) rather than deleted outright.
CATEGORY_DEFAULTS = {"burned_in": "quarantine"}


def default_filter(key: str) -> str:
    """The action for category ``key`` when a profile doesn't set one."""
    return CATEGORY_DEFAULTS.get(key, DEFAULT_FILTER)
KEYWORD_CATEGORIES = ("dose", "face_sheet", "scanned_doc")
# Matched (case-insensitive substrings, '|'-separated) against the series
# description / document title of NON-primary objects only (SC, documents,
# SR, screen saves), so an ordinary image series is never caught by a word.
DEFAULT_KEYWORDS = {
    "dose": "DOSE|PATIENT PROTOCOL|EXPOSURE REPORT|RADIATION",
    "face_sheet": "FACE SHEET|FACESHEET|FACE-SHEET|DEMOGRAPHIC",
    "scanned_doc": ("SCANNED|DOCUMENT|REQUISITION|CONSENT|PAPERWORK|"
                    "ORDER FORM"),
}


def _txt(ds, kw: str) -> str:
    v = getattr(ds, kw, "")
    if v is None:
        return ""
    if isinstance(v, (list, tuple)) or type(v).__name__ == "MultiValue":
        return "\\".join(str(x) for x in v)
    return str(v)


def _non_primary(ds, sop: str) -> bool:
    if sop in _SC_SOPS or sop in _ENCAP_SOPS or sop.startswith(_SOP + "88."):
        return True
    if _txt(ds, "Modality").upper() in {"SC", "OT", "DOC", "SR", "KO", "PR"}:
        return True
    it = _txt(ds, "ImageType").upper().split("\\")
    return (len(it) > 1 and it[1].strip() == "SECONDARY") or \
        any("SCREEN SAVE" in x for x in it)


def _keyword_hit(ds, words: str) -> bool:
    hay = " ".join(_txt(ds, k) for k in ("SeriesDescription", "DocumentTitle",
                                          "StudyDescription")).upper()
    hay = " ".join((hay, _concept(ds).upper()))
    return any(w.strip() and w.strip().upper() in hay
               for w in (words or "").split("|"))


def _concept(ds) -> str:
    seq = getattr(ds, "ConceptNameCodeSequence", None)
    try:
        item = seq[0]
    except (TypeError, IndexError):
        return ""
    return " ".join((_txt(item, "CodeValue"), _txt(item, "CodeMeaning")))


def classify(ds, keywords: dict | None = None) -> str | None:
    """The object's category key (see :data:`CATEGORIES`), or None."""
    kw = dict(DEFAULT_KEYWORDS)
    kw.update({k: v for k, v in (keywords or {}).items() if v is not None})
    sop = _txt(ds, "SOPClassUID").strip()
    non_primary = _non_primary(ds, sop)
    code = _concept(ds).split(" ", 1)[0]
    if sop in _DOSE_SOPS or (sop.startswith(_SOP + "88.")
                             and code in _DOSE_CODES):
        return "dose"
    if non_primary and _keyword_hit(ds, kw.get("dose", "")):
        return "dose"
    if non_primary and _keyword_hit(ds, kw.get("face_sheet", "")):
        return "face_sheet"
    if sop in _ENCAP_SOPS or _txt(ds, "Modality").upper() == "DOC":
        return "scanned_doc"
    if non_primary and _keyword_hit(ds, kw.get("scanned_doc", "")):
        return "scanned_doc"
    if sop in _PHOTO_VIDEO_SOPS or \
            _txt(ds, "Modality").upper() in _PHOTO_MODALITIES:
        return "photo_video"
    if _txt(ds, "BurnedInAnnotation").strip().upper() == "YES":
        return "burned_in"
    if sop == _KO_SOP:
        return "ko"
    if sop.startswith(_SOP + "11."):
        return "pr"
    if sop.startswith(_SOP + "88."):
        return "sr"
    if sop in _SC_SOPS:
        return "sc"
    return None


def category_rules(filters: dict | None,
                   keywords: dict | None = None) -> list[DropRule]:
    """Drop rules for the categories a profile deletes / quarantines
    (unmentioned categories: :func:`default_filter`)."""
    kw = {k: (keywords or {}).get(k, DEFAULT_KEYWORDS[k])
          for k in KEYWORD_CATEGORIES}
    out = []
    for key, _label in CATEGORIES:
        action = (filters or {}).get(key, default_filter(key))
        if action in ("drop", "quarantine"):
            out.append(DropRule("SOPClassUID", "category", key, action,
                                "instance", True, dict(kw)))
    return out


# Quick-add presets for custom rules: cases the built-in object types
# (CATEGORIES) don't cover. Each is a ready-to-edit DropRule.
PRESETS: list[tuple[str, DropRule]] = [
    ("Localizer / scout series",
     DropRule("ImageType", "contains", "LOCALIZER", "drop", "series")),
    ("Modality = OT (other)",
     DropRule("Modality", "equals", "OT", "drop", "instance")),
    ("Series description contains… (edit the text)",
     DropRule("SeriesDescription", "contains", "", "quarantine", "series")),
]
