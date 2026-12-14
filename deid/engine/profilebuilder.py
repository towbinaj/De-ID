"""Profile Builder engine: build / evaluate a project's tag profile on a sample.

Load a sample of real headers, pick a baseline project, and see - per tag -
what that project would actually do (the real engine runs on in-memory copies),
which identity would survive it (residual PHI), and how that changes as you set
per-tag actions. The edits are then written into a project.

Nothing here writes files, touches the persistent pseudonym index, or logs tag
values: previews use a throwaway in-memory index and copies of the headers, and
the Basic Profile library runs on a private UID map (never the shared one).
Pixel steps (blanking / known regions / OCR) are never run - tags only.
"""

from __future__ import annotations

import copy
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from pydicom import dcmread
from pydicom.datadict import keyword_for_tag, tag_for_keyword

from ..logging_setup import get_logger
from . import compare, objectrules, phimatch, phitags, tagclass
from .anon_profiles import AnonRule
from .dates import parse_da
from .processing import Processor

log = get_logger("engine.profilebuilder")

SAMPLE_CAP = 500

# Per-tag actions a user can set. DEFAULT = no explicit rule: the project's
# standard behaviour (Basic Profile, private-tag removal, dates, UIDs) applies.
ACTIONS = ["DEFAULT", "KEEP", "REMOVE", "BLANK", "REPLACE",
           "REPLACE_IF_PRESENT", "PSEUDONYM", "MORPH"]
VALUE_ACTIONS = ("REPLACE", "REPLACE_IF_PRESENT")      # take a value
ACTION_LABELS = {"DEFAULT": "Profile default", "KEEP": "Keep",
                 "REMOVE": "Remove", "BLANK": "Blank", "REPLACE": "Replace",
                 "REPLACE_IF_PRESENT": "Replace if present",
                 "PSEUDONYM": "Pseudonymize", "MORPH": "Morph (CSV)"}

PHI, REVIEW = "phi", "review"          # residual levels (worst first)
_RES_RANK = {PHI: 2, REVIEW: 1, "": 0}

_PIXEL = 0x7FE00010
_TEXT_VRS = {"PN", "LO", "SH", "LT", "ST", "UT", "AE", "UC"}
_DATE_VRS = {"DA", "DT", "TM"}
_SPLIT = re.compile(r"[\s^\\/,;:_.()\-]+")


def tag_hex(group: int, element: int) -> str:
    return f"{group:04X}{element:04X}"


def _norm_hex(spec: str) -> str:
    """8-hex for a keyword or hex spec ('' if unknown)."""
    s = str(spec or "").strip()
    h = s.replace(",", "").replace("(", "").replace(")", "").replace(
        " ", "").upper()
    if len(h) == 8 and all(c in "0123456789ABCDEF" for c in h):
        return h
    t = tag_for_keyword(s)
    return f"{t:08X}" if t is not None else ""


# --------------------------------------------------------------------------
# Sampling
# --------------------------------------------------------------------------
def sample_files(paths, cap: int = SAMPLE_CAP) -> tuple[list[Path], int]:
    """DICOM files under ``paths`` -> ``(sample, total_found)``. Over ``cap``,
    files are taken round-robin across folders (folders usually hold a series
    each), so every series is represented before any gets a second file."""
    files = compare.expand_sources(paths)
    total = len(files)
    if total <= cap:
        return files, total
    by_dir: dict = defaultdict(list)
    for f in sorted(files, key=lambda p: str(p).lower()):
        by_dir[str(f.parent)].append(f)
    queues = list(by_dir.values())
    out: list[Path] = []
    i = 0
    while len(out) < cap:
        progressed = False
        for q in queues:
            if i < len(q):
                out.append(q[i])
                progressed = True
                if len(out) >= cap:
                    break
        if not progressed:
            break
        i += 1
    return out, total


def _walk(ds, prefix: tuple = ()):
    """``(path, element)`` for every element, recursing into sequences.
    ``path`` is ``(tag, item, tag, item, ..., tag)`` of ints. Group-length and
    Pixel Data elements are skipped; a sequence element itself is yielded too."""
    for elem in ds:
        t = int(elem.tag)
        if (t & 0xFFFF) == 0 or t == _PIXEL or (t >> 16) == 0xFFFE:
            continue
        path = prefix + (t,)
        yield path, elem
        if elem.VR == "SQ":
            for i, item in enumerate(elem.value or []):
                yield from _walk(item, path + (i,))


def _value(elem) -> str:
    if elem.VR == "SQ":
        try:
            return f"<sequence, {len(elem.value)} item(s)>"
        except Exception:  # noqa: BLE001
            return "<sequence>"
    try:
        return str(elem.value)
    except Exception:  # noqa: BLE001
        return "<unreadable>"


def _flatten(ds) -> dict:
    """``path -> (vr, keyword, value)`` for a dataset."""
    return {p: (e.VR or "", e.keyword or "", _value(e)) for p, e in _walk(ds)}


@dataclass
class Sample:
    label: str        # file name (shown on screen only)
    ds: object        # header-only pydicom Dataset (original, never modified)
    flat: dict        # path -> (vr, keyword, value)


def describe_sample(samples, total: int = 0) -> str:
    """'1 image', '1 series · 40 images', '2 studies · 5 series · 300 images'
    (counts only - no identifiers)."""
    def uids(kw):
        return {str(getattr(s.ds, kw, "") or "") for s in samples} - {""}
    n = len(samples)
    studies, series = len(uids("StudyInstanceUID")), len(uids("SeriesInstanceUID"))
    imgs = f"{n:,} image" + ("s" if n != 1 else "")
    if n == 1:
        text = imgs
    elif studies <= 1:
        text = (f"1 series · {imgs}" if series <= 1
                else f"1 study · {series} series · {imgs}")
    else:
        text = f"{studies} studies · {series} series · {imgs}"
    if total > n:
        text += f" (sampled from {total:,})"
    return text


def read_samples(files, on_progress=None, should_cancel=None) -> list[Sample]:
    out: list[Sample] = []
    n = len(files)
    for i, f in enumerate(files):
        if should_cancel and should_cancel():
            break
        try:
            ds = dcmread(str(f), force=True, stop_before_pixels=True)
            if "SOPClassUID" not in ds and "PatientID" not in ds \
                    and "StudyInstanceUID" not in ds:
                continue      # not a DICOM object (force=True reads anything)
        except Exception:  # noqa: BLE001 - unreadable file is just skipped
            continue
        out.append(Sample(Path(f).name, ds, _flatten(ds)))
        if on_progress and (i % 25 == 0 or i + 1 == n):
            on_progress(i + 1, n)
    return out


# --------------------------------------------------------------------------
# Project <-> per-tag actions
# --------------------------------------------------------------------------
def explicit_actions(project) -> dict:
    """``hex -> (action, value)`` for every tag the project names explicitly
    (profile rules, remove-tag list, pseudonym tags, morph targets)."""
    out: dict = {}
    for h in project.remove_tags or []:
        hx = _norm_hex(h)
        if hx:
            out[hx] = ("REMOVE", "")
    if project.morph_enabled:
        for h in project.morph_target_tags or []:
            hx = _norm_hex(h)
            if hx:
                out[hx] = ("MORPH", "")
    if project.pseudonymize:
        for spec in project.pseudonym_tags or []:
            hx = _norm_hex(spec)
            if hx:
                out[hx] = ("PSEUDONYM", "")
    for r in project.rules or []:
        rn = r.normalized() if isinstance(r, AnonRule) else AnonRule(
            **{k: r.get(k, "") for k in ("tag", "action", "value")}).normalized()
        hx = _norm_hex(rn.tag)
        if hx and rn.action in ("KEEP", "REMOVE", "BLANK") + VALUE_ACTIONS:
            out[hx] = (rn.action, rn.value)
    return out


def apply_edits(project, edits: dict, settings: dict | None = None):
    """A copy of ``project`` with per-tag ``edits`` (``hex -> (action,
    value)``) and project-field ``settings`` applied. Each edited tag is first
    cleared from every per-tag list, so exactly one action names it."""
    p = copy.deepcopy(project)
    for k, v in (settings or {}).items():
        if k in type(p).__dataclass_fields__:
            setattr(p, k, v)
    for hx, (action, value) in (edits or {}).items():
        hx = _norm_hex(hx)
        if not hx:
            continue
        kw = keyword_for_tag(int(hx, 16)) or ""
        p.rules = [r for r in p.rules
                   if _norm_hex(r.tag if isinstance(r, AnonRule)
                                else r.get("tag", "")) != hx]
        p.remove_tags = [t for t in p.remove_tags if _norm_hex(t) != hx]
        p.pseudonym_tags = [t for t in p.pseudonym_tags if _norm_hex(t) != hx]
        p.morph_target_tags = [t for t in p.morph_target_tags
                               if _norm_hex(t) != hx]
        action = (action or "DEFAULT").upper()
        if action in ("KEEP", "REMOVE", "BLANK") + VALUE_ACTIONS:
            p.rules.append(AnonRule(hx, action,
                                    value if action in VALUE_ACTIONS else ""))
        elif action == "PSEUDONYM":
            p.pseudonym_tags.append(kw or hx)
            p.pseudonymize = True
        elif action == "MORPH":
            p.morph_target_tags.append(hx)
            p.morph_enabled = True
    if p.pseudonymize and not p.pseudonym_tags:
        p.pseudonymize = False
    return p


def morph_ready(project) -> bool:
    return bool(project.morph_key_tag and project.morph_file
                and Path(project.morph_file).is_file())


# --------------------------------------------------------------------------
# Evaluation
# --------------------------------------------------------------------------
@dataclass
class TagResult:
    key: int                 # (group << 16) | element
    tag: str                 # "(gggg,eeee)"
    keyword: str
    vr: str
    cls: str
    phi: str                 # phitags category of the tag itself
    private: bool
    nested: bool             # occurs inside a sequence in the sample
    files_before: int = 0
    files_after: int = 0
    outcome: str = ""        # Kept | Removed | Blanked | Changed | Added
    mixed: bool = False      # files disagree on the outcome
    how: str = ""            # what changed it (UID remap, date shift, ...)
    action: str = "DEFAULT"  # explicit action naming this tag (or DEFAULT)
    value: str = ""          # REPLACE / REPLACE_IF_PRESENT value
    residual: str = ""       # "" | review | phi (worst over the sample)
    residual_reason: str = ""
    residual_files: int = 0
    breakdown: str = ""      # per-file outcomes when files differ
    absent: bool = False     # named by a rule, but in no sample file

    @property
    def hex(self) -> str:
        return f"{self.key:08X}"


@dataclass
class Evaluation:
    project: object                       # the evaluated (edited) project
    rows: list = field(default_factory=list)   # list[TagResult], by tag
    after: list = field(default_factory=list)  # per sample: flat map or None
    status: list = field(default_factory=list)  # per sample: ok|dropped|failed
    dropped: int = 0                      # sample files a drop rule removes
    failed: int = 0                       # sample files the engine rejected
    residual_phi: int = 0                 # tags with residual PHI
    residual_review: int = 0
    notes: list = field(default_factory=list)


def _anon_uid_dict():
    try:
        from dicomanonymizer import simpledicomanonymizer
        return simpledicomanonymizer.dictionary
    except Exception:  # noqa: BLE001
        return None


def _preview_config(project):
    cfg = project.to_receiver_config()
    # Tags only: never touch pixels in a preview.
    cfg.ocr_enabled = False
    cfg.pixel_regions_enabled = False
    cfg.remove_image_top = 0
    cfg.remove_image_left = 0
    return cfg


def _earliest(samples) -> dict:
    out: dict = {}
    for s in samples:
        pid = str(getattr(s.ds, "PatientID", "") or "").strip()
        d = parse_da(str(getattr(s.ds, "StudyDate", "") or ""))
        if pid and d and (pid not in out or d < out[pid]):
            out[pid] = d
    return out


def _residual(path, vr, kw, after_val, before, phi_set, kept_dates: bool):
    """(level, reason) for one surviving element of a de-identified copy."""
    v = (after_val or "").strip()
    if not v or vr == "SQ":
        return "", ""
    t = path[-1]
    g, e = t >> 16, t & 0xFFFF
    cat, _ = phitags.classify(g, e, vr, kw)
    unchanged = before is not None and before[2].strip() == v
    if unchanged and cat == phitags.IDENTITY:
        return PHI, "identifier kept unchanged"
    if vr in _TEXT_VRS:
        for tok in _SPLIT.split(v):
            hit = phimatch.match_token(tok, phi_set) if tok else None
            if hit in ("name", "id"):
                return PHI, f"contains the patient's {hit}"
            if hit == "date" and not kept_dates:
                return REVIEW, "contains a real date"
    if unchanged and cat == phitags.QUASI:
        if vr == "UI":
            return REVIEW, "UID not remapped"
        if vr in _DATE_VRS and not kept_dates:
            return REVIEW, "real date/time kept"
    if unchanged and (g & 1):
        return REVIEW, "private tag kept (unknown content)"
    if unchanged and cat == phitags.POSSIBLE and vr in ("LT", "ST", "UT"):
        return REVIEW, "free text kept"
    return "", ""


def evaluate(samples: list[Sample], project, edits: dict | None = None,
             settings: dict | None = None, should_cancel=None) -> Evaluation:
    """Run ``project`` (+ ``edits`` / ``settings``) over in-memory copies of
    ``samples`` and summarise, per tag, what happens and what identity remains.
    """
    proj = apply_edits(project, edits or {}, settings)
    ev = Evaluation(project=proj)
    if proj.morph_enabled and proj.morph_target_tags and not morph_ready(proj):
        ev.notes.append("Morph needs a key tag and a crosswalk CSV - morph "
                        "targets are left to the profile until then.")
    if proj.pseudonymize and proj.pseudonym_tags:
        ev.notes.append("Pseudonyms use preview numbering; a real run "
                        "continues from the profile's pseudonym index.")
    cfg = _preview_config(proj)
    index = None
    pseudo = None
    if proj.pseudonymize and proj.pseudonym_tags:
        from .pseudonyms import PseudonymIndex
        index = PseudonymIndex(":memory:")     # throwaway: never persisted
        pseudo = proj.build_pseudonymizer(index)
    drop_rules = proj.effective_drop_rules()
    kept_dates = proj.effective_date_mode() == "keep"
    try:
        # Private UID map: the shared one is never read or changed.
        proc = Processor(cfg, pseudonymizer=pseudo, isolated_uids=True)
        if proj.effective_date_mode() == "first_study":
            proc.seed_date_anchors(_earliest(samples))
        for s in samples:
            if should_cancel and should_cancel():
                break
            if drop_rules and objectrules.evaluate(s.ds, drop_rules):
                ev.after.append(None)
                ev.status.append("dropped")
                ev.dropped += 1
                continue
            try:
                out = proc.process(copy.deepcopy(s.ds))
            except Exception:  # noqa: BLE001 - shown as a count, never values
                ev.after.append(None)
                ev.status.append("failed")
                ev.failed += 1
                continue
            ev.after.append(_flatten(out))
            ev.status.append("ok")
    finally:
        if index is not None:
            index.close()
    ev.rows = _aggregate(samples, ev.after, proj, kept_dates)
    ev.residual_phi = sum(1 for r in ev.rows if r.residual == PHI)
    ev.residual_review = sum(1 for r in ev.rows if r.residual == REVIEW)
    return ev


def _how(key: int, vr: str, action: str) -> str:
    if action == "PSEUDONYM":
        return "pseudonym"
    if action == "MORPH":
        return "morph"
    if action in VALUE_ACTIONS:
        return "replaced"
    if vr == "UI":
        return "UID remapped"
    if vr in ("DA", "DT", "TM"):
        return "date/time shifted"
    if vr == "AS":
        return "age recalculated"
    return "replaced by profile"


def _path_status(before: str, after) -> str:
    if after is None:
        return "Removed"
    if not after[2].strip() and before.strip():
        return "Blanked"
    return "Kept" if after[2] == before else "Changed"


def _aggregate(samples, afters, proj, kept_dates) -> list[TagResult]:
    explicit = explicit_actions(proj)
    rows: dict = {}
    status_counts: dict = defaultdict(Counter)
    res_files: dict = defaultdict(set)
    mixed_keys: set = set()

    def row_for(key, vr, kw):
        r = rows.get(key)
        if r is None:
            g, e = key >> 16, key & 0xFFFF
            r = rows[key] = TagResult(
                key=key, tag=f"({g:04X},{e:04X})",
                keyword=kw or keyword_for_tag(key) or "", vr=vr,
                cls=tagclass.classify(g, e),
                phi=phitags.classify(g, e, vr, kw)[0], private=bool(g & 1),
                nested=False)
        return r

    for s, after in zip(samples, afters):
        by_key_b: dict = defaultdict(dict)
        for path, (vr, kw, val) in s.flat.items():
            by_key_b[path[-1]][path] = (vr, kw, val)
            r = row_for(path[-1], vr, kw)
            if len(path) > 1:
                r.nested = True
        for key in by_key_b:
            rows[key].files_before += 1
        if after is None:
            continue
        phi_set = phimatch.build_phi(s.ds)
        by_key_a: dict = defaultdict(dict)
        for path, (vr, kw, val) in after.items():
            by_key_a[path[-1]][path] = (vr, kw, val)
            r = row_for(path[-1], vr, kw)
            if len(path) > 1:
                r.nested = True
            lvl, why = _residual(path, vr, kw, val, s.flat.get(path), phi_set,
                                 kept_dates)
            if lvl:
                if _RES_RANK[lvl] > _RES_RANK[r.residual]:
                    r.residual, r.residual_reason = lvl, why
                res_files[path[-1]].add(id(s))
        for key in set(by_key_b) | set(by_key_a):
            b, a = by_key_b.get(key, {}), by_key_a.get(key, {})
            if a:
                rows[key].files_after += 1
            if not b:
                status_counts[key]["Added"] += 1
                continue
            # Judge each original occurrence; the file's status is that of
            # the top-level one (else the shallowest), and occurrences that
            # fared differently (e.g. a nested copy removed) mark it mixed.
            per = {p: _path_status(v[2], a.get(p)) for p, v in b.items()}
            lead = per[min(per, key=len)]
            status_counts[key][lead] += 1
            if len(set(per.values())) > 1:
                mixed_keys.add(key)

    out = []
    for key in sorted(rows):
        r = rows[key]
        c = status_counts.get(key)
        if c:
            r.outcome = c.most_common(1)[0][0]
            r.mixed = len(c) > 1 or key in mixed_keys
        else:
            r.outcome = "Removed" if r.files_before else ""
        r.action, r.value = explicit.get(f"{key:08X}", ("DEFAULT", ""))
        if r.outcome == "Changed":
            r.how = _how(key, r.vr, r.action)
        if c and len(c) > 1:
            r.breakdown = ", ".join(f"{k.lower()} in {n}"
                                    for k, n in c.most_common())
        r.residual_files = len(res_files.get(key, ()))
        out.append(r)
    # Tags a rule names that no sample file has: shown, so a rule (or an
    # unsaved edit) never silently drops out of sight with the sample.
    for hx, (action, value) in explicit.items():
        key = int(hx, 16)
        if key in rows:
            continue
        g, e = key >> 16, key & 0xFFFF
        try:
            from pydicom.datadict import dictionary_VR
            vr = dictionary_VR(key)
        except Exception:  # noqa: BLE001 - private / unknown
            vr = ""
        kw = keyword_for_tag(key) or ""
        out.append(TagResult(
            key=key, tag=f"({g:04X},{e:04X})", keyword=kw, vr=vr,
            cls=tagclass.classify(g, e), phi=phitags.classify(g, e, vr, kw)[0],
            private=bool(g & 1), nested=False, outcome="Not in sample",
            action=action, value=value, absent=True))
    out.sort(key=lambda r: r.key)
    return out


def rule_scope(action: str) -> str:
    """What a per-tag action does to files that lack the tag (plain words)."""
    if action == "REPLACE":
        return ("adds the tag with this value to files that don't have it")
    if action == "REPLACE_IF_PRESENT":
        return "only files that already have the tag are changed"
    if action in ("PSEUDONYM", "MORPH"):
        return "only files that have the tag are changed"
    if action == "DEFAULT":
        return "the profile's standard handling applies"
    return "files without the tag are left as they are"


def file_values(sample: Sample, after: dict | None, key: int,
                status: str = "ok") -> tuple[str, str]:
    """(before, after) display values of ``key`` in one sample file: the
    top-level occurrence when there is one, else the first nested one."""
    def pick(flat):
        if not flat:
            return None
        hits = sorted((p for p in flat if p[-1] == key), key=len)
        return flat[hits[0]][2] if hits else None
    b = pick(sample.flat)
    a = pick(after) if after is not None else None
    fmt = (lambda v: "—" if v is None else (v if v.strip() else "(empty)"))
    if after is None:
        return fmt(b), ("(file dropped by a drop rule)" if status == "dropped"
                        else "(engine error on this file)")
    return fmt(b), fmt(a)
