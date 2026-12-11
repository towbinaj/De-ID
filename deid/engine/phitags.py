"""Flag which DICOM header tags can carry identity (PHI), per tag.

Vendored from the DICOM Toolkit (``tools/phi.py``, the per-tag ``classify``
rules) for the Tag Lister's "Flag PHI" overlay. Grounded in the DICOM PS3.15
Basic Application Confidentiality Profile action tables - the same library the
de-id engine uses - refined with VR, private-tag and repeating-group heuristics:

* ``identity``  - a direct identifier (a Person Name, or an attribute the
  profile keeps a dummy value for: IDs, accession, birth date, ...).
* ``quasi``     - linkage: an instance UID the profile re-maps, or any date /
  time.
* ``possible``  - review: removed as a precaution, private (unknown content),
  an overlay/curve plane, or free text.
* ``clear``     - no identity expected.

A detector to guide review, not a guarantee.
"""

from __future__ import annotations

from functools import lru_cache

IDENTITY = "identity"
QUASI = "quasi"
POSSIBLE = "possible"
CLEAR = "clear"

CATEGORIES = [IDENTITY, QUASI, POSSIBLE, CLEAR]
LABELS = {IDENTITY: "Direct identifier", QUASI: "Quasi / linkage",
          POSSIBLE: "Possible - review", CLEAR: "No identity expected"}
# One-cell monospace glyphs so every icon is the same width (U+25C6 ◆ is a
# non-Consolas fallback 1.5 cells wide - it looked oversized and misaligned the
# table; U+2666 ♦ is a real Consolas glyph, same width as ● / ? / ·).
ICONS = {IDENTITY: "●", QUASI: "♦", POSSIBLE: "?", CLEAR: "·"}
# Row colours (red / amber / blue / grey) shared by the Tag Lister and Profile
# Builder tables so the categories read the same everywhere.
COLORS = {IDENTITY: "#d9695f", QUASI: "#d9a441", POSSIBLE: "#7b8ce0",
          CLEAR: "#8a8a8a"}
_RANK = {IDENTITY: 3, QUASI: 2, POSSIBLE: 1, CLEAR: 0}

_DATE_VRS = {"DA", "DT", "TM"}
_FREETEXT_VRS = {"LT", "ST", "UT"}


def worst(a: str, b: str) -> str:
    """The more-severe of two categories."""
    return a if _RANK[a] >= _RANK[b] else b


@lru_cache(maxsize=1)
def _ps315_actions() -> dict:
    """``(group, element) -> category`` from the PS3.15 Basic Profile action
    tables (the same library the De-identify engine uses), so the checker's
    verdict tracks what de-identification would actually do. Maps the populated-
    identity actions (replace / empty) to ``identity``, the UID actions to
    ``quasi`` (linkage), and the removed-as-precaution actions to ``possible``.
    Repeating-group range rules (overlays / curves) are skipped here and covered
    by a heuristic in :func:`classify`. Returns ``{}`` if the library is absent.
    """
    try:
        from dicomanonymizer.simpledicomanonymizer import (
            initialize_actions, replace, empty, empty_or_replace,
            replace_UID, delete_or_empty_or_replace_UID)
    except Exception:  # noqa: BLE001 - detection degrades to heuristics only
        return {}
    identity_fns = {replace, empty, empty_or_replace}
    uid_fns = {replace_UID, delete_or_empty_or_replace_UID}
    out: dict = {}
    try:
        actions = initialize_actions()
    except Exception:  # noqa: BLE001
        return {}
    for tag, fn in actions.items():
        if not (isinstance(tag, tuple) and len(tag) == 2
                and all(isinstance(x, int) for x in tag)):
            continue   # range / wildcard rule -> handled heuristically
        if fn in identity_fns:
            out[tag] = IDENTITY
        elif fn in uid_fns:
            out[tag] = QUASI
        else:
            out[tag] = POSSIBLE
    return out


def classify(group: int, element: int, vr: str, keyword: str) -> tuple[str, str]:
    """Return ``(category, reason)`` for one attribute. Highest-severity rule
    wins. ``reason`` is a short, tag-agnostic explanation for the UI."""
    vr = (vr or "").upper()
    base = _ps315_actions().get((group, element))

    # A Person Name is a direct identifier wherever it appears, even if the
    # profile only deletes it (so it would not otherwise land in `identity`).
    if vr == "PN":
        return IDENTITY, "Person name (PN)"
    if base == IDENTITY:
        return IDENTITY, "PS3.15 Basic Profile: direct identifier"
    if base == QUASI:
        return QUASI, "PS3.15 Basic Profile: UID (linkage)"
    if vr in _DATE_VRS:
        return QUASI, "Date / time (quasi-identifier)"
    if base == POSSIBLE:
        return POSSIBLE, "PS3.15 Basic Profile: removed as a precaution"
    if group & 1:
        return POSSIBLE, "Private tag - unknown content"
    if 0x5000 <= group <= 0x50FF or 0x6000 <= group <= 0x60FF:
        return POSSIBLE, "Overlay / curve plane - may carry burned-in text"
    if vr in _FREETEXT_VRS:
        return POSSIBLE, "Free text - may contain incidental identity"
    return CLEAR, ""
