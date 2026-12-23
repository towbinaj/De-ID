"""Post-run PHI check: did any of the ORIGINAL identity survive de-id?

Task-aware by design. Each de-identified object is compared with **its own
original** (captured in the same pass, just before the engine changes it), not
with a generic list of PHI-looking tags. So whatever the profile was asked to
do passes:

* morphed / pseudonymized / replaced values and naming-schema IDs differ from
  the original, so they pass, even when they happen to share a word with the
  patient's real data (a trial called ``SMITH`` with a patient named Smith):
  values the profile writes itself, and the profile's own literal text
  (Replace values, pseudonym prefix, naming-schema settings), are allowed;
* re-mapped UIDs are not the original UIDs, so they pass;
* dates kept on purpose (date mode *Keep*) and UIDs left alone on purpose
  (Basic Profile off) are not reported;
* tags the profile explicitly **Keeps** are listed separately as *kept by
  your rule* (expected, but worth a look), never as leaks.

What *is* reported:

* ``leak``: an identifier left unchanged where the profile should have
  changed it, or the original name / patient ID / accession / other ID found
  anywhere else (descriptions, free text, private tags, inside sequences);
* ``review``: an original UID or a real date that survived although UIDs are
  re-mapped / dates shifted, an unchanged private tag or free-text field.

Header only: text burned into the pixels is the Pixel PHI Scan's job. The
findings name original values, so they are PHI: they go to the screen and to
the local data folder (``phicheck/``), never to an output folder or the log.
"""

from __future__ import annotations

import csv
import re
import threading
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .. import paths
from . import phimatch, phitags
from .csvtext import excel_row
from .anon_profiles import AnonRule

LEAK, REVIEW, KEPT = "leak", "review", "kept"
LEVEL_LABELS = {LEAK: "Leak", REVIEW: "Review", KEPT: "Kept by your rule"}
_RANK = {LEAK: 3, REVIEW: 2, KEPT: 1}

_PIXEL = 0x7FE00010
_TEXT_VRS = {"PN", "LO", "SH", "LT", "ST", "UT", "UC", "CS", "AE"}
_FREETEXT_VRS = {"LT", "ST", "UT"}
_DATE_VRS = {"DA", "DT"}
_SPLIT = re.compile(r"[\s^\\/,;:_.()\-]+")
# Dates rendered in fewer digits ("1120" for 1 Jan 2020) are too ambiguous
# in header text; whole dates (6+ digits) are what we look for.
_MIN_DATE_TOKEN = 6
_MIN_NAME = 3

_CONTENT_REASONS = ("contains the patient's name", "contains an original ID")

# Keep at most this many finding rows per run in memory / in the report;
# the counts stay exact.
MAX_ROWS = 20000


def _alnum(s: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(s or "").upper())


def _tokens(value: str) -> list[str]:
    return [t for t in _SPLIT.split(str(value or "")) if t]


def _norm_hex(spec: str) -> str:
    s = re.sub(r"[^0-9A-Fa-f]", "", str(spec or ""))
    return s.upper() if len(s) == 8 else ""


def _strings(obj):
    """Every string inside a (nested) dict / list."""
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from _strings(v)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            yield from _strings(v)


# --------------------------------------------------------------------------
# What the profile was asked to do
# --------------------------------------------------------------------------
@dataclass
class Expectations:
    kept_tags: set = field(default_factory=set)       # element keys (int)
    rewritten_tags: set = field(default_factory=set)  # pseudonym/morph/replace
    allowed: set = field(default_factory=set)         # alnum tokens
    dates_kept: bool = False
    dates_rounded: bool = False      # a rounded date may equal the original
    uids_remapped: bool = True

    @classmethod
    def from_project(cls, project, *, naming_owned: bool = False
                     ) -> "Expectations":
        """``naming_owned``: Q/R De-ID stamps PatientID / PatientName /
        AccessionNumber from the naming schema."""
        exp = cls()
        for r in getattr(project, "rules", None) or []:
            rn = r.normalized() if isinstance(r, AnonRule) else AnonRule(
                **{k: r.get(k, "") for k in ("tag", "action", "value")}
            ).normalized()
            hx = _norm_hex(rn.tag)
            if not hx:
                continue
            if rn.action == "KEEP":
                exp.kept_tags.add(int(hx, 16))
            elif rn.action in ("REPLACE", "REPLACE_IF_PRESENT"):
                exp.rewritten_tags.add(int(hx, 16))
                exp._allow(rn.value)
        if getattr(project, "pseudonymize", False):
            for spec in project.pseudonym_tags or []:
                key = _tag_key(spec)
                if key is not None:
                    exp.rewritten_tags.add(key)
            exp._allow(getattr(project, "pseudonym_prefix", ""))
        if getattr(project, "morph_enabled", False):
            for spec in project.morph_target_tags or []:
                key = _tag_key(spec)
                if key is not None:
                    exp.rewritten_tags.add(key)
        if naming_owned:
            exp.rewritten_tags |= {0x00100020, 0x00100010, 0x00080050}
        for s in _strings(getattr(project, "naming", None) or {}):
            exp._allow(s)
        mode = project.effective_date_mode()
        exp.dates_kept = mode == "keep"
        exp.dates_rounded = mode == "round"
        exp.uids_remapped = bool(getattr(project, "basic_profile", True))
        return exp

    def _allow(self, text: str) -> None:
        for t in _tokens(text):
            a = _alnum(t)
            if a:
                self.allowed.add(a)


def _tag_key(spec) -> int | None:
    hx = _norm_hex(spec)
    if hx:
        return int(hx, 16)
    from pydicom.datadict import tag_for_keyword
    t = tag_for_keyword(str(spec or "").strip())
    return int(t) if t is not None else None


# --------------------------------------------------------------------------
# Snapshot of the original, comparison with the de-identified copy
# --------------------------------------------------------------------------
def _walk(ds, prefix: tuple = ()):
    for elem in ds:
        t = int(elem.tag)
        if (t & 0xFFFF) == 0 or t == _PIXEL or (t >> 16) == 0xFFFE:
            continue
        path = prefix + (t,)
        if elem.VR == "SQ":
            for i, item in enumerate(elem.value or []):
                yield from _walk(item, path + (i,))
            continue
        try:
            value = str(elem.value) if elem.value is not None else ""
        except Exception:  # noqa: BLE001
            continue
        yield path, elem.VR or "", elem.keyword or "", value


@dataclass
class Original:
    """What we need of an object before de-id. Holds PHI: in memory only."""
    values: dict          # path -> value
    phi: phimatch.PhiSet
    uids: set             # original instance-type UIDs (re-mapped by the profile)
    id_values: set        # alnum identifiers (for exact-equality checks)


def capture(ds) -> Original:
    values: dict = {}
    uids: set = set()
    for path, vr, kw, value in _walk(ds):
        values[path] = value
        t = path[-1]
        if vr == "UI" and value and phitags.classify(
                t >> 16, t & 0xFFFF, vr, kw)[0] == phitags.QUASI:
            uids.add(value.strip())
    phi = phimatch.build_phi(ds)
    ids = set(phi.ids)
    for kw in phimatch.PERSON_NAME_TAGS:
        a = _alnum(getattr(ds, kw, "") or "")
        if len(a) >= phimatch.MIN_ID_LEN:
            ids.add(a)
    phi.date_tokens = {d for d in phi.date_tokens if len(d) >= _MIN_DATE_TOKEN}
    # Two-letter name parts ("LI", "DE") match too many ordinary header
    # words; whole names are still caught through ``id_values``.
    phi.name_tokens = {n for n in phi.name_tokens if len(n) >= _MIN_NAME}
    return Original(values=values, phi=phi, uids=uids, id_values=ids)


@dataclass
class Finding:
    level: str
    tag: str            # "(0010,0010)"
    keyword: str
    where: str          # "" or "in a sequence"
    reason: str
    value: str          # the surviving value (PHI: screen / local report only)


def _real_date(a: str) -> bool:
    """False for placeholders such as 00010101 (the engine's dummy date)."""
    return len(a) >= 8 and a[:4].isdigit() and int(a[:4]) >= 1850


def _tag_str(t: int) -> str:
    return f"({t >> 16:04X},{t & 0xFFFF:04X})"


def check(original: Original, ds, exp: Expectations) -> list[Finding]:
    """Findings for one de-identified dataset ``ds`` against its original."""
    out: list[Finding] = []
    after = list(_walk(ds))
    # Values the profile wrote itself in this object are allowed elsewhere
    # too (a pseudonym copied into Other Patient IDs is not a leak).
    allowed = set(exp.allowed)
    for path, vr, kw, value in after:
        if path[-1] in exp.rewritten_tags and \
                value.strip() != original.values.get(path, "").strip():
            for t in _tokens(value):
                allowed.add(_alnum(t))

    for path, vr, kw, value in after:
        v = value.strip()
        if not v:
            continue
        t = path[-1]
        g, e = t >> 16, t & 0xFFFF
        before = original.values.get(path)
        unchanged = before is not None and before.strip() == v
        f = _judge(t, g, e, vr, kw, v, unchanged, original, exp, allowed)
        if f is None:
            continue
        level, reason = f
        if t in exp.kept_tags and unchanged:
            # Keeping the value was asked for; finding the patient's name or
            # an ID inside it is still a leak.
            if reason in _CONTENT_REASONS:
                reason += " (tag kept by your rule)"
            else:
                level, reason = KEPT, f"kept by your rule ({reason})"
        out.append(Finding(level, _tag_str(t), kw,
                           "in a sequence" if len(path) > 1 else "",
                           reason, v))
    return out


def _judge(t, g, e, vr, kw, v, unchanged, original, exp, allowed):
    if g & 1 and 0x10 <= e <= 0xFF:
        return None          # a private creator: a vendor label, not content
    cat = phitags.classify(g, e, vr, kw)[0]
    a = _alnum(v)

    if t in exp.rewritten_tags:
        # Morph / pseudonym / Replace / naming schema: the profile owns the
        # value. It only leaks if it is still (or became) an original ID.
        if unchanged or a in original.id_values:
            return LEAK, "identifier not changed"
        return None

    if vr == "UI":
        if v in original.uids and exp.uids_remapped:
            return REVIEW, "original UID kept"
        return None

    if vr in _DATE_VRS:
        if exp.dates_kept:
            return None
        if exp.dates_rounded or not _real_date(a):
            return None
        if (unchanged and cat == phitags.QUASI) \
                or a[:8] in original.phi.date_tokens:
            return REVIEW, "real date kept"
        return None

    if unchanged and cat == phitags.IDENTITY and a in original.id_values:
        return LEAK, "identifier kept unchanged"

    if vr in _TEXT_VRS or g & 1:
        dates = False
        for tok in _tokens(v):
            ta = _alnum(tok)
            if not ta or ta in allowed:
                continue
            hit = phimatch.match_token(tok, original.phi)
            if hit == "name":
                return LEAK, "contains the patient's name"
            if hit == "id":
                return LEAK, "contains an original ID"
            if hit == "date" and len(ta) >= _MIN_DATE_TOKEN:
                dates = True
        if dates and not exp.dates_kept:
            return REVIEW, "contains a real date"

    if unchanged and cat == phitags.IDENTITY and len(a) >= 2:
        if vr == "PN":
            return LEAK, "name kept unchanged"
        return REVIEW, "identifying attribute kept unchanged"
    if unchanged and g & 1:
        return REVIEW, "private tag kept (unknown content)"
    if unchanged and vr in _FREETEXT_VRS:
        return REVIEW, "free text kept"
    return None


# --------------------------------------------------------------------------
# A whole run
# --------------------------------------------------------------------------
@dataclass
class Row:
    file: str
    finding: Finding


class RunCheck:
    """Collects findings over a run (thread-safe: Q/R De-ID runs several
    workers). The counts are exact; stored rows are capped at
    :data:`MAX_ROWS`."""

    def __init__(self, project, *, naming_owned: bool = False):
        self.exp = Expectations.from_project(project, naming_owned=naming_owned)
        self._lock = threading.Lock()
        self.checked = 0
        self.files = Counter()          # level -> files with that worst level
        self.tags = Counter()           # (level, tag, keyword, reason) -> files
        self.rows: list[Row] = []
        self.truncated = False
        self.errors = 0

    def capture(self, ds) -> Original | None:
        try:
            return capture(ds)
        except Exception:  # noqa: BLE001 - never break a run over the check
            self.errors += 1
            return None

    def evaluate(self, label: str, original: Original | None, ds):
        """Check one object now, record it later (De-ID in Place records a
        study only once it is committed). ``None`` when it couldn't be
        checked."""
        if original is None:
            return None
        try:
            return label, check(original, ds, self.exp)
        except Exception:  # noqa: BLE001 - never break a run over the check
            self.errors += 1
            return None

    def record(self, entries) -> None:
        for entry in entries:
            if entry is not None:
                self._record(*entry)

    def pending(self) -> "PendingCheck":
        """A collector for objects that may still be thrown away (a Q/R study
        that fails before it is published): ``record(p.entries)`` keeps them."""
        return PendingCheck(self)

    def add(self, label: str, original: Original | None, ds) -> list[Finding]:
        """Check and record one object."""
        entry = self.evaluate(label, original, ds)
        if entry is None:
            return []
        self._record(*entry)
        return entry[1]

    def _record(self, label: str, found: list) -> None:
        with self._lock:
            self._record_locked(label, found)

    def _record_locked(self, label: str, found: list) -> None:
        self.checked += 1
        if found:
            worst = max(found, key=lambda f: _RANK[f.level]).level
            self.files[worst] += 1
            for key in {(f.level, f.tag, f.keyword, f.reason) for f in found}:
                self.tags[key] += 1
            for f in found:
                if len(self.rows) >= MAX_ROWS:
                    self.truncated = True
                    break
                self.rows.append(Row(label, f))

    # -- results ---------------------------------------------------------
    @property
    def leaks(self) -> int:
        return self.files[LEAK]

    @property
    def reviews(self) -> int:
        return self.files[REVIEW]

    @property
    def passed(self) -> bool:
        return not (self.files[LEAK] or self.files[REVIEW])

    def summary(self) -> str:
        """One line, counts only (safe for the log)."""
        if not self.checked:
            return "PHI check: nothing checked."
        if self.passed:
            text = f"PHI check passed: {self.checked:,} file(s), no original " \
                   "identifiers found in the headers."
        else:
            parts = []
            if self.files[LEAK]:
                parts.append(f"{self.files[LEAK]:,} with leaks")
            if self.files[REVIEW]:
                parts.append(f"{self.files[REVIEW]:,} to review")
            text = (f"PHI check: {', '.join(parts)} "
                    f"(of {self.checked:,} file(s) checked).")
        if self.files[KEPT]:
            text += f" {self.files[KEPT]:,} with tags kept by your rules."
        return text

    def tag_summary(self) -> list[dict]:
        """Per (level, tag, reason): how many files. Counts only."""
        out = []
        for (level, tag, kw, reason), n in sorted(
                self.tags.items(), key=lambda kv: (-_RANK[kv[0][0]], -kv[1])):
            out.append({"level": level, "tag": tag, "keyword": kw,
                        "reason": reason, "files": n})
        return out

    def write_report(self, run_label: str = "") -> Path | None:
        """CSV of every stored finding in the LOCAL ``phicheck/`` folder (PHI:
        names surviving values). None when there is nothing to report."""
        if not self.rows:
            return None
        d = phicheck_dir()
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        slug = re.sub(r"[^A-Za-z0-9]+", "-", run_label).strip("-")[:40]
        path = d / f"phicheck-{stamp}{'-' + slug if slug else ''}.csv"
        with open(path, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["level", "file", "tag", "keyword", "where", "reason",
                        "value"])
            for r in self.rows:
                f = r.finding
                w.writerow(excel_row([
                    LEVEL_LABELS[f.level], r.file, f.tag, f.keyword, f.where,
                    f.reason, f.value]))
        return path


class PendingCheck:
    """Same ``capture`` / ``add`` interface as :class:`RunCheck`, but holds the
    results until the owner calls ``RunCheck.record(pending.entries)``."""

    def __init__(self, parent: RunCheck):
        self.parent = parent
        self.entries: list = []

    def capture(self, ds):
        return self.parent.capture(ds)

    def add(self, label: str, original, ds) -> list:
        entry = self.parent.evaluate(label, original, ds)
        if entry is None:
            return []
        self.entries.append(entry)
        return entry[1]


def phicheck_dir() -> Path:
    d = paths.data_dir() / "phicheck"
    d.mkdir(parents=True, exist_ok=True)
    return d
