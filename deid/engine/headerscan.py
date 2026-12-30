"""Folder PHI scan (headers): is a folder of supposedly de-identified studies
really clean, whichever tool de-identified it?

There is no original to compare with (unlike the post-run check in
:mod:`phicheck`), so the scan learns what the folder's de-identification looks
like and reports what doesn't fit:

* **Naming patterns.** Each identifier field (Patient ID, Patient Name,
  Accession, Study ID) is reduced to a *shape* per study - constant words stay
  literal, digit runs become ``#``, random-looking runs become ``<random n>``.
  When one shape covers nearly every study, that is the folder's scheme
  (``TR_###``, ``ACRIN6698-####``); values that don't fit are flagged. A
  shape whose words differ in every study (``<letters>^<letters>``) looks like
  real names. A consistent all-digit shape can't be told apart from real IDs,
  so it waits for the user to confirm it.
* **UID roots.** Every UID starts with the root of whoever made it. Known
  de-identification roots (``2.25``, pydicom's) and UIDs De-ID generated on
  this machine are expected; the folder's dominant other root is shown for
  the user to confirm (it may be another tool's root, or the site's original
  one); stray roots are flagged.
* **Values De-ID knows are original** (the local pseudonym index: identifiers
  and UIDs it replaced): finding one is a leak - the only definite verdict.
* **Content:** person names outside the identifier fields, PHI-shaped text
  (dates, phone, SSN, long numbers) in descriptions and free text, text in
  private tags, a real-looking birth date, and whether files carry the
  de-identification marker (Patient Identity Removed = YES).

The scan reads headers once (in parallel, pixels never read); judging the
collected data against the confirmed patterns and the skip list is cheap, so
the user can confirm a pattern or skip a tag and see the result at once.

Everything here holds PHI (values, paths): screen and LOCAL data folder only
(``headerscan/``), never the log - :meth:`HeaderScan.summary` is counts only.
"""

from __future__ import annotations

import csv
import multiprocessing
import re
import threading
import time
from collections import Counter, defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from pydicom import dcmread
from pydicom.datadict import keyword_for_tag

from .. import paths
from ..logging_setup import get_logger
from . import fileops, machine, phitags
from .csvtext import excel_row

log = get_logger("engine.headerscan")

LEAK, REVIEW = "leak", "review"
PASS = "pass"
LEVEL_LABELS = {LEAK: "Leak", REVIEW: "Needs review", PASS: "Pass"}
_RANK = {LEAK: 2, REVIEW: 1, PASS: 0}

IDENTIFIER_FIELDS = ("PatientID", "PatientName", "AccessionNumber", "StudyID")
FIELD_LABELS = {"PatientID": "Patient ID", "PatientName": "Patient Name",
                "AccessionNumber": "Accession", "StudyID": "Study ID",
                "UID": "UIDs"}
UID_FIELD = "UID"
_ID_TAGS = {0x00100020, 0x00100010, 0x00080050, 0x00200010}

# Roots used by de-identification tools (De-ID's own engine uses both).
KNOWN_DEID_ROOTS = ("2.25", "1.2.826.0.1.3680043.8.498")

_PIXEL = 0x7FE00010
_TEXT_VRS = {"LO", "SH", "LT", "ST", "UT", "UC"}
# PHI-shaped text (a subset of the OCR suspects: no bare "1/2" fractions).
_TEXT_PATTERNS = [
    ("an SSN", re.compile(r"(?<![\d.])\d{3}-\d{2}-\d{4}(?![\d.])")),
    ("a phone number", re.compile(
        r"(?<![\d.])(?:\(\d{3}\)\s?|\d{3}[\s.\-])\d{3}[\s.\-]\d{4}(?![\d.])")),
    ("a date", re.compile(
        r"(?<![\d.])\d{1,4}([/.\-])\d{1,2}\1\d{2,4}(?![\d.])")),
    ("a date", re.compile(
        r"\b(?:JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)[A-Z]*\.?\s+"
        r"\d{1,2}(?:ST|ND|RD|TH)?,?\s+(?:19|20)\d{2}\b", re.IGNORECASE)),
    ("a long number", re.compile(r"(?<![\d.])\d{7,}(?![\d.])")),
]
# Reasons given to date-typed (DA / DT) tags; Skip dates hides these.
DATE_REASONS = ("a birth date", "a real-looking date")
_DUMMY_DATES = {"", "00010101", "19000101", "18000101", "19010101"}

_MIN_KNOWN = 4              # shorter originals ("1") match by chance
MAX_ROWS = 50000             # stored finding rows (counts stay exact)
MAX_ROWS_PER_STUDY = 200
MIN_STUDIES = 5              # below this no pattern is inferred
DOMINANT = 0.8               # share of studies one shape must cover


# --------------------------------------------------------------------------
# Shapes and patterns
# --------------------------------------------------------------------------
_CHUNK = re.compile(r"[A-Za-z0-9]+|[^A-Za-z0-9]")
_RUNS = re.compile(r"[A-Za-z]+|[0-9]+")


def _tokens(value: str, coarse: bool = False) -> list[tuple[str, str]]:
    """``[(kind, text)]``: kind ``A`` letters, ``9`` digits, ``X`` a
    random-looking letter/digit mix, ``S`` a separator character.

    ``coarse``: any chunk of 8+ characters with a digit is ``X`` - for
    another tool's hashes, where by chance one is all digits or has few
    letter runs."""
    out: list[tuple[str, str]] = []
    for chunk in _CHUNK.findall(str(value or "").strip()):
        if not chunk[0].isalnum():
            out.append(("S", chunk))
            continue
        runs = _RUNS.findall(chunk)
        # TR001 is a prefix + number; a3f9b27c... is a hash.
        if len(chunk) >= 8 and (len(runs) >= 4 or coarse and any(
                c.isdigit() for c in chunk)):
            out.append(("X", chunk))
        else:
            for r in runs:
                out.append(("A" if r[0].isalpha() else "9", r))
    return out


def shape_key(value: str, coarse: bool = False) -> tuple:
    """Generalized shape: separators literal, runs by kind only."""
    return tuple(t if k == "S" else k for k, t in _tokens(value, coarse))


@dataclass
class Pattern:
    field: str
    key: tuple
    literals: dict          # token index -> constant text (letters)
    lengths: dict           # token index -> (min, max) for 9 / X runs
    covered: int            # studies whose value fits
    total: int              # studies with a value
    distinct: int
    kind: str               # scheme | names | ambiguous | uids
    label: str
    expected: bool          # default verdict (the user can flip it)
    note: str = ""
    coarse: bool = False

    def fits(self, value: str) -> bool:
        if self.kind == "uids":
            return uid_root(value) == self.key[0]
        if self.kind == "constant":
            return value.strip().upper() == self.label.upper()
        toks = _tokens(value, self.coarse)
        if tuple(t if k == "S" else k for k, t in toks) != self.key:
            return False
        for i, (k, t) in enumerate(toks):
            if i in self.literals and t.upper() != self.literals[i]:
                return False
            if i in self.lengths:
                lo, hi = self.lengths[i]
                if not lo <= len(t) <= hi:
                    return False
        return True


def _label(key, literals, lengths) -> str:
    out = []
    for i, k in enumerate(key):
        if k == "A":
            out.append(literals.get(i, "<letters>"))
        elif k == "9":
            lo, hi = lengths[i]
            out.append("#" * lo if lo == hi else f"#({lo}-{hi})")
        elif k == "X":
            lo, hi = lengths[i]
            out.append(f"<random {lo}>" if lo == hi else f"<random {lo}-{hi}>")
        else:
            out.append(k)
    return "".join(out)


def detect_pattern(field_name: str, values: list[str]) -> Pattern | None:
    """The folder's scheme for one field from one value per study, or None
    when there are too few studies or no shape dominates."""
    values = [v.strip() for v in values if v and v.strip()]
    total = len(values)
    if total < MIN_STUDIES:
        return None
    best = None                     # the finer shape wins a tie
    for coarse in (False, True):
        groups: dict = defaultdict(list)
        for v in values:
            groups[shape_key(v, coarse)].append(v)
        key, members = max(groups.items(), key=lambda kv: len(kv[1]))
        if best is None or len(members) > len(best[1]):
            best = (key, members, coarse)
    key, members, coarse = best
    if len(members) < DOMINANT * total:
        return None
    toks = [_tokens(v, coarse) for v in members]
    literals, lengths = {}, {}
    varying_letters = False
    for i, k in enumerate(key):
        if k == "A":
            words = {t[i][1].upper() for t in toks}
            if len(words) == 1:
                literals[i] = words.pop()
            else:
                varying_letters = True
        elif k in ("9", "X"):
            ls = [len(t[i][1]) for t in toks]
            lengths[i] = (min(ls), max(ls))
    distinct = len(set(members))
    if distinct == 1:                   # the dominant shape is one value
        pat = _constant(field_name, members[0], key, total)
        pat.covered = sum(1 for v in values if pat.fits(v))
        return pat
    has_literal = bool(literals) or any(k not in ("A", "9", "X") for k in key)
    if varying_letters and field_name == "PatientName":
        kind, expected = "names", False
        note = "the words differ in every study: these look like real names"
    elif varying_letters or (not has_literal and "X" not in key):
        kind, expected = "ambiguous", False
        note = ("consistent, but can't be told apart from real identifiers - "
                "confirm it if your de-identification produces these")
    else:
        kind, expected = "scheme", True
        note = "a consistent naming scheme"
    pat = Pattern(field_name, key, literals, lengths, 0, total, distinct, kind,
                  _label(key, literals, lengths), expected, note, coarse)
    pat.covered = sum(1 for v in values if pat.fits(v))
    return pat


def _constant(field_name: str, value: str, key, total: int) -> Pattern:
    """One value in (nearly) every study: a fixed replacement ("ANONYMIZED") or
    one patient's studies. Only a single word without digits is presumed a
    replacement; anything ID- or name-shaped needs the user to confirm it."""
    word = re.fullmatch(r"[A-Za-z]+", value) is not None
    note = ("one value in nearly every study: a fixed replacement, or one "
            "patient's studies" + ("" if word else " - confirm it if your "
                                   "de-identification writes it"))
    return Pattern(field_name, key, {}, {}, 0, total, 1, "constant",
                   value, word, note)


def uid_root(uid: str) -> str:
    """The issuer's root: arcs up to the first long (unique-looking) one."""
    arcs = str(uid or "").strip().split(".")
    root = []
    for a in arcs[:-1]:
        if len(a) >= 8 or len(root) >= 8:
            break
        root.append(a)
    return ".".join(root) or str(uid or "")


UNMARKED = " (no de-id marker)"
MARKER_WARN = 0.5            # warn when fewer files than this say YES


def known_deid_root(root: str) -> bool:
    return any(root == r or root.startswith(r + ".") for r in KNOWN_DEID_ROOTS)


# --------------------------------------------------------------------------
# Per-file reading
# --------------------------------------------------------------------------
@dataclass
class Finding:
    level: str
    tag: str             # "(0010,0010)" or "" for a field-level finding
    keyword: str
    reason: str
    value: str           # PHI: screen / local report only
    file: str = ""


@dataclass
class _FileInfo:
    rel: str
    study: str
    series: str
    ids: dict
    marked: bool
    roots: Counter
    uid_examples: dict           # root -> (tag, keyword, value)
    findings: list


def _tag_str(t: int) -> str:
    return f"({t >> 16:04X},{t & 0xFFFF:04X})"


def _text(elem) -> str:
    try:
        v = elem.value
    except Exception:  # noqa: BLE001
        return ""
    if v is None:
        return ""
    if isinstance(v, (bytes, bytearray)):
        return ""
    return str(v).strip()


_NOT_DICOM = object()        # Reader.read: no preamble (only with check)
# Never text: nothing below can report them, so they are not even decoded.
_BINARY_VRS = {"OB", "OW", "OF", "OD", "OL", "OV"}
_HEAD = 64 * 1024            # read-ahead: most headers arrive in one read
_CACHE_VALUE = 64 * 1024     # longer values are judged but not remembered
# Per worker process: about 25 MB at most. When full it starts over, which
# costs next to nothing (a new series repeats itself within a few files).
_CACHE_BYTES = 8 * 1024 * 1024
_CACHE_ITEMS = 20_000
_READABLE = re.compile(r"[^\x00-\x1f\x7f-\xa0]{3,}")
_GEN = "(generated by De-ID)"
_SLOW_READ = 0.002           # seconds per file above which threads pay
_READ_THREADS = 8


class Reader:
    """Reads headers and judges every element. The files of a series repeat
    nearly all their elements byte for byte, and decoding is what takes the
    time, so what was concluded about an element is remembered by its raw
    bytes: only values not seen before are decoded.

    A conclusion is a tuple of ``("find", level, tag, keyword, reason,
    value)``, ``("gen",)`` (a UID De-ID made) and ``("uid", root, known root?,
    example)``. It depends on nothing outside the element except this
    reader's options and the dataset's encoding, which are part of the key;
    elements whose VR depends on their neighbours are never remembered."""

    def __init__(self, known: dict | None = None, flag_dates: bool = False):
        known = known or {}
        self.originals = known.get("originals", ())
        self.orig_uids = known.get("original_uids", ())
        self.gen_uids = known.get("generated_uids", ())
        self.flag_dates = flag_dates
        self._cache: dict = {}               # context -> {element: result}
        self._items = self._bytes = 0

    # -- one element -------------------------------------------------------
    def _judge(self, elem) -> tuple:
        t = int(elem.tag)
        vr = elem.VR or ""
        if vr == "SQ":
            out: list = []
            for item in elem.value or []:
                out.extend(self._judge_all(item))
            return tuple(out)
        kw = elem.keyword or ""
        g, e = t >> 16, t & 0xFFFF
        v = _text(elem)
        if not v:
            return ()
        tag = _tag_str(t)
        if vr == "UI":
            if phitags.classify(g, e, vr, kw)[0] != phitags.QUASI and not g & 1:
                return ()                    # SOP Class, Transfer Syntax...
            if v in self.orig_uids:
                return (("find", LEAK, tag, kw, "an original UID De-ID "
                         "replaced on this machine", v),)
            if v in self.gen_uids:
                return (("gen",),)
            r = uid_root(v)
            return (("uid", r, known_deid_root(r), (tag, kw, v)),)
        if len(v) >= _MIN_KNOWN and v in self.originals:
            return (("find", LEAK, tag, kw, "an original identifier De-ID "
                     "replaced on this machine", v),)
        if t in _ID_TAGS:
            return ()                        # judged against the pattern
        if vr == "PN":
            return (("find", REVIEW, tag, kw, "a person name", v),)
        if vr in ("DA", "DT"):
            digits = re.sub(r"\D", "", v)[:8]
            if t == 0x00100030 and digits not in _DUMMY_DATES:
                return (("find", REVIEW, tag, kw, "a birth date", v),)
            if self.flag_dates and digits not in _DUMMY_DATES:
                return (("find", REVIEW, tag, kw, "a real-looking date", v),)
            return ()
        if g & 1 and vr in _TEXT_VRS | {"PN", "CS", "UN"}:
            return (("find", REVIEW, tag, kw or "private",
                     "text in a private tag", v[:200]),)
        if vr in _TEXT_VRS:
            for what, rx in _TEXT_PATTERNS:
                if rx.search(v):
                    return (("find", REVIEW, tag, kw, f"contains {what}",
                             v[:200]),)
        return ()

    def _judge_at(self, ds, tag) -> tuple:
        try:
            return self._judge(ds[tag])
        except Exception:  # noqa: BLE001 - a malformed value
            pass
        # It can't be decoded, so nothing vouches for it: a person looks at
        # whatever is readable in it. One bad tag must not end the scan.
        raw = getattr(ds.get_item(tag), "value", None)
        text = " ".join(_READABLE.findall(raw.decode("latin-1"))
                        if isinstance(raw, bytes) else ()).strip()
        if not text:
            return ()
        t = int(tag)
        return (("find", REVIEW, _tag_str(t), keyword_for_tag(t) or "private",
                 "a damaged value that can't be decoded", text[:200]),)

    def _judge_all(self, ds):
        """The conclusions for every element of ``ds``, in tag order."""
        ctx = None
        for tag, raw in sorted(ds.items(), key=_by_tag):
            t = int(tag)
            e = t & 0xFFFF
            if e == 0 or t == _PIXEL or (t >> 16) == 0xFFFE:
                continue
            private = (t >> 16) & 1
            if private and 0x10 <= e <= 0xFF:
                continue                     # private creator label
            vr = raw.VR
            if vr in _BINARY_VRS:
                continue
            # A private element without its own VR gets it from the private
            # creator next to it; an already decoded one has no raw bytes.
            if not getattr(raw, "is_raw", False) or (
                    private and vr in (None, "UN")):
                yield from self._judge_at(ds, tag)
                continue
            if ctx is None:
                ctx = self._cache.setdefault(
                    (raw.is_implicit_VR, raw.is_little_endian,
                     str(ds.original_character_set or ds._character_set)), {})
            value = raw.value
            key = (t, vr, value)
            got = ctx.get(key)
            if got is None:
                got = self._judge_at(ds, tag)
                size = len(value or b"")
                if size <= _CACHE_VALUE:
                    if (self._items >= _CACHE_ITEMS
                            or self._bytes >= _CACHE_BYTES):
                        for c in self._cache.values():
                            c.clear()
                        self._items = self._bytes = 0
                    ctx[key] = got
                    self._items += 1
                    self._bytes += size
            yield from got

    # -- files ---------------------------------------------------------------
    def read(self, path, rel: str, check: bool = False):
        """The file's :class:`_FileInfo`; None = unreadable or not an image
        header. With ``check``, a file without a DICOM preamble gives
        ``_NOT_DICOM`` instead (it was never a candidate)."""
        return self._parse(_open_head(path), rel, check)

    def _parse(self, fh, rel: str, check: bool):
        if fh is None:
            return None
        with fh:
            try:
                if check and fh.peek(132)[128:132] != b"DICM":
                    return _NOT_DICOM
                ds = dcmread(fh, stop_before_pixels=True, force=True)
            except Exception:  # noqa: BLE001 - not DICOM / unreadable: skipped
                return None
            if 0x00080016 not in ds and 0x0020000D not in ds:
                return None
            return self._info(ds, rel)

    def _info(self, ds, rel: str) -> _FileInfo:
        def get(keyword: str) -> str:
            try:
                return str(getattr(ds, keyword, "") or "")
            except Exception:  # noqa: BLE001 - malformed: see _judge_at
                return ""

        ids = {f: get(f).strip() for f in IDENTIFIER_FIELDS}
        marked = get("PatientIdentityRemoved").upper() == "YES"
        study, series = get("StudyInstanceUID"), get("SeriesInstanceUID")
        roots: Counter = Counter()
        examples: dict = {}
        found: list[Finding] = []
        for c in self._judge_all(ds):
            if c[0] == "find":
                found.append(Finding(*c[1:]))
            elif c[0] == "gen":
                roots[_GEN] += 1
            else:
                _kind, r, known_root, example = c
                if known_root and not marked:
                    # Generic roots (pydicom's, 2.25 UUIDs) also mint
                    # ORIGINAL UIDs; trust them only in de-identified files.
                    r += UNMARKED
                roots[r] += 1
                examples.setdefault(r, example)
        return _FileInfo(rel, study, series, ids, marked, roots, examples,
                         found)

    def read_items(self, items: list, check: bool = False) -> list:
        """:meth:`read` for each ``(path, rel)``. Files that are slow to open
        (a network share: waiting, not work) are opened several at a time."""
        out, wait, n = [], 0.0, 0
        for path, rel in items:
            if n == 4 and wait / n > _SLOW_READ and len(items) > n + 1:
                break
            t0 = time.perf_counter()
            fh = _open_head(path)
            wait += time.perf_counter() - t0
            n += 1
            out.append(self._parse(fh, rel, check))
        rest = items[n:]
        if rest:
            with ThreadPoolExecutor(_READ_THREADS) as ex:
                for fh, (_p, rel) in zip(
                        ex.map(_open_head, [p for p, _r in rest]), rest):
                    out.append(self._parse(fh, rel, check))
        return out


def _by_tag(item) -> int:
    return int(item[0])


def _open_head(path):
    """The file, opened with its first ``_HEAD`` bytes already read (the
    rest is read only if the header is longer); None if it can't be."""
    fh = None
    try:
        fh = open(path, "rb", buffering=_HEAD)
        fh.peek(1)
        return fh
    except OSError:
        if fh is not None:
            fh.close()
        return None


def read_file(path: Path, rel: str, known: dict | None,
              flag_dates: bool = False) -> _FileInfo | None:
    return Reader(known, flag_dates).read(path, rel)


# --------------------------------------------------------------------------
# A study, the whole scan
# --------------------------------------------------------------------------
@dataclass
class StudyResult:
    uid: str
    files: int = 0
    series: set = field(default_factory=set)
    ids: dict = field(default_factory=dict)       # first value per field
    conflicts: set = field(default_factory=set)   # fields that vary
    marked: int = 0
    roots: Counter = field(default_factory=Counter)
    uid_examples: dict = field(default_factory=dict)
    content: Counter = field(default_factory=Counter)  # (lvl,tag,kw,why)->files
    rows: list = field(default_factory=list)      # Finding (capped)
    # Filled by judge():
    status: str = PASS
    findings: list = field(default_factory=list)  # judged study-level rows
    counts: Counter = field(default_factory=Counter)

    @property
    def label(self) -> str:
        return self.ids.get("PatientID") or self.uid


_COUNT_SUFFIX = re.compile(r" \(\d+ (?:files|UIDs)\)$")


# Reading starts in this process. If more than POOL_WORTH seconds of work are
# left once the speed is known, worker processes are started and take over.
# A task is about TASK_SECONDS of work, at most CHUNK_FILES files: many small
# files, or a single large one.
POOL_WORTH = 1.5
PROBE_SECONDS = 0.25
TASK_SECONDS = 0.15
CHUNK_FILES = 64


# A worker is about 60-100 MB; more than 16 would wait on this process, which
# gathers their results.
WORKER_BYTES = 120 * machine.MB
MOST_WORKERS = 16
# Starting a worker costs time, and more of them only help while the disk and
# the cores keep up. So a scan starts with at most FIRST_WORKERS. If the rest
# would still take LONG_SCAN seconds, the others join; unless the measured
# speed (over MEASURE seconds each way) rises by GAIN, they are let go again.
FIRST_WORKERS = 8
LONG_SCAN = 20.0
MEASURE = 4.0
GAIN = 1.05


def default_workers() -> int:
    """One process per core but one, fewer if memory is short."""
    return machine.workers(WORKER_BYTES, MOST_WORKERS, FIRST_WORKERS)


_WORKER: dict = {}


def _init_worker(known: dict | None, flag_dates: bool, check: bool) -> None:
    """Runs once in each worker process: the known values arrive once."""
    _WORKER["reader"] = Reader(known, flag_dates)
    _WORKER["check"] = check


def _read_chunk(items: list) -> list:
    """The results of a task, None = skipped, False = not DICOM (an object()
    marker doesn't survive the trip between processes)."""
    return [False if r is _NOT_DICOM else r for r in
            _WORKER["reader"].read_items(items, _WORKER["check"])]


class _Crew:
    """Decides whether more workers join a scan, and whether they stay. Told
    of every finished task; answers "grow", "shrink" or None."""

    def __init__(self, first: int, extra: int):
        self.first, self.extra = first, extra
        self.before = 0.0                   # files per second, first crew
        self.stage = "first" if extra > 0 else "done"
        self.restart()

    def restart(self) -> None:
        """Measure this stage again from the next finished task."""
        self._t0, self._files = None, 0

    def done(self) -> None:
        self.stage = "done"

    def saw(self, files: int, left: int, from_extra: bool,
            now: float) -> str | None:
        if self.stage == "done":
            return None
        if self.stage == "joining":         # still starting up
            if from_extra:
                self.stage = "all"
                self.restart()
            return None
        if self._t0 is None:                # tasks finished before are not ours
            self._t0 = now
            return None
        self._files += files
        if now - self._t0 < MEASURE:
            return None
        speed = self._files / (now - self._t0)
        if self.stage == "first":
            self.before = speed
            self.restart()                  # keep the newest measurement
            if left < speed * LONG_SCAN:
                return None
            self.stage = "joining"
            return "grow"
        self.done()
        return "shrink" if speed < self.before * GAIN else None


class _Items:
    """The files to read; a slice gives ``[(path, path under base)]``. Made
    per task: both strings for every file of a huge folder add up."""

    def __init__(self, paths: list, base: Path | None):
        self.paths, self.base = paths, base

    def __len__(self) -> int:
        return len(self.paths)

    def __getitem__(self, part: slice) -> list:
        return [(str(p), self._rel(Path(p))) for p in self.paths[part]]

    def rest(self, start: int) -> "_Items":
        return _Items(self.paths[start:], self.base)

    def _rel(self, p: Path) -> str:
        if self.base is not None:
            try:
                return p.relative_to(self.base).as_posix()
            except ValueError:
                pass
        return p.name


class HeaderScan:
    """Read a folder once, then :meth:`judge` as often as the choices
    change."""

    def __init__(self, *, known: dict | None = None, quick: bool = False,
                 flag_dates: bool = False, workers: int | None = None):
        self.known = known or {}
        self.quick = quick
        self.flag_dates = flag_dates
        self.workers = max(1, workers if workers is not None
                           else default_workers())
        self.studies: dict[str, StudyResult] = {}
        self.files_read = 0
        self.files_skipped = 0
        self.files_total = 0
        self.rows_stored = 0
        self.truncated = False
        self.stopped = False
        self.parallel = False        # the last scan used worker processes
        self.at_once = 1             # files being read at once right now
        self._lock = threading.Lock()
        self.patterns: dict[str, Pattern] = {}
        self.choices: dict[str, bool] = {}     # field -> expected?
        self.skip_tags: set[str] = set()       # "(gggg,eeee)"
        self.skip_uids = False
        # Date-typed tags (a birth date, and others with flag_dates) are
        # judged fine for this scan: shifted / morphed dates look real.
        self.skip_dates = False
        self.started = datetime.now()          # names the report pair

    # -- reading ---------------------------------------------------------
    @staticmethod
    def select_files(files: list[Path], quick: bool) -> list[Path]:
        """Quick mode: the first, middle and last file of each folder (a
        folder is usually one series, whose headers barely differ)."""
        if not quick:
            return list(files)
        by_dir: dict = defaultdict(list)
        for f in files:
            by_dir[Path(f).parent].append(Path(f))
        out = []
        for d in sorted(by_dir):
            fs = sorted(by_dir[d])
            picks = {0, len(fs) // 2, len(fs) - 1}
            out.extend(fs[i] for i in sorted(picks))
        return out

    @classmethod
    def find_files(cls, folder: Path, quick: bool, *, should_stop=None,
                   on_progress=None, check: bool = True) -> list:
        """The files to scan under ``folder``. A full scan checks every
        file's DICOM preamble (``fileops.find_dicom_files``). Quick mode only
        needs three files per folder (first, middle, last), so it opens just
        those; in a folder holding only DICOM files they are exactly what
        ``select_files`` would pick. If any of them isn't DICOM, every file in
        that folder is checked and the three picked from the DICOM ones.
        ``check=False`` leaves a full scan's preamble check to
        ``scan(check=True)``, so each file is opened once, not twice (and
        returns the paths as strings).
        ``on_progress(done, total)``: files listed while listing (done 0),
        then folders sampled (quick) or files checked (full). Counts only."""
        folder = Path(folder)
        if not quick and not check and not folder.is_file():
            out = []
            for _d, files in fileops.iter_files(folder, should_stop):
                # Plain strings: a Path takes several times the memory, and
                # there can be half a million.
                out.extend(str(f) for f in files if fileops._candidate(f))
                if on_progress is not None:
                    on_progress(0, len(out))
            return out
        if not quick or folder.is_file():
            return fileops.find_dicom_files(folder, on_progress=on_progress,
                                            should_stop=should_stop)
        groups, listed = [], 0
        for _d, files in fileops.iter_files(folder, should_stop):
            files = sorted(f for f in files if fileops._candidate(f))
            listed += len(files)
            if files:
                groups.append(files)
            if on_progress is not None:
                on_progress(0, listed)
        groups.sort(key=lambda fs: fs[0].parent)

        def sample(fs: list[Path]) -> list[Path]:
            if should_stop is not None and should_stop():
                return []
            picks = cls.select_files(fs, True)
            if all(fileops.looks_like_dicom(f) for f in picks):
                return picks
            return cls.select_files(
                [f for f in fs if fileops.looks_like_dicom(f)], True)

        out: list[Path] = []
        with ThreadPoolExecutor(fileops.DISCOVERY_WORKERS) as ex:
            for i, picks in enumerate(ex.map(sample, groups), 1):
                out.extend(picks)
                if on_progress is not None and (i % 50 == 0
                                                or i == len(groups)):
                    on_progress(i, len(groups))
        return out

    def scan(self, files: list, base: Path | None = None, *,
             control=None, on_progress=None, check: bool = False) -> None:
        """Read the files' headers (see :meth:`select_files`). ``check``: the
        list was not checked for DICOM yet (``find_files(check=False)``);
        files without a preamble are left out of every count.

        Decoding a header is Python work, so threads only take turns on one
        core: a big job goes to worker *processes*. What is big depends on
        the files (24 enhanced multi-frame ones can outweigh 1,000 slices)
        and starting the workers takes a second or so, hence the short
        measured start in this process. If the pool fails, the rest is read
        here too."""
        items = _Items(self.select_files(files, self.quick), base)
        self.files_total = len(items)
        done = [0]

        def take(infos: list) -> None:
            for info in infos:
                done[0] += 1
                if info is None:
                    self.files_skipped += 1
                elif info is _NOT_DICOM or info is False:
                    self.files_total -= 1
                else:
                    self._add(info)
            if on_progress is not None:
                on_progress(done[0], len(items))

        from .ondisk import Stopped
        try:
            self._scan_items(items, control, take, check)
        except Stopped:
            self.stopped = True
        if control is not None and control.stopped:
            self.stopped = True
        self.detect()

    def _scan_items(self, items: _Items, control, take, check: bool) -> None:
        reader = Reader(self.known, self.flag_dates)
        pool_ok, i, size, spent = self.workers > 1, 0, 4, 0.0
        while i < len(items):
            if control is not None:
                control.checkpoint()            # pause / Stopped
            if pool_ok and (POOL_WORTH <= 0 or spent >= PROBE_SECONDS):
                per_file = spent / i if i else 0.0
                if per_file * (len(items) - i) >= POOL_WORTH:
                    n = max(1, min(CHUNK_FILES, int(TASK_SECONDS / per_file)
                                   if per_file else CHUNK_FILES))
                    reader = None               # frees what it remembered
                    items, i, spent = self._scan_pool(
                        items.rest(i), n, control, take, check), 0, 0.0
                    reader = Reader(self.known, self.flag_dates)
                    pool_ok = False
                    continue
            t0 = time.perf_counter()
            batch = items[i:i + size]
            take(reader.read_items(batch, check))
            took = time.perf_counter() - t0
            spent += took
            i += len(batch)
            size = max(1, min(CHUNK_FILES, int(
                size * TASK_SECONDS / max(took, 1e-6))))

    def _scan_pool(self, items: _Items, size: int, control, take,
                   check: bool) -> _Items:
        """Read ``items`` on worker processes, ``size`` per task, a few tasks
        in flight at a time (so Pause / Stop act within a task). Returns the
        items still to read if the pool could not run."""
        from concurrent.futures import (FIRST_COMPLETED, ProcessPoolExecutor,
                                        wait)
        from concurrent.futures.process import BrokenProcessPool
        chunks = range(0, len(items), size)         # where each task starts
        finished: set = set()
        first = min(self.workers, FIRST_WORKERS, len(chunks))
        crew = _Crew(first, self.workers - first)
        pools: list = []            # [executor, workers, taking tasks?]
        pending: dict = {}          # future -> (task, pool)
        ctx = multiprocessing.get_context("spawn")

        def start(n: int) -> None:
            pools.append([ProcessPoolExecutor(
                max_workers=n, mp_context=ctx, initializer=_init_worker,
                initargs=(self.known, self.flag_dates, check)), n, True])
            self.at_once = sum(w for _e, w, on in pools if on)
            log.info("PHI scan: %d worker processes.", self.at_once)

        def drop_extra() -> None:
            pools[1][2] = False
            pools[1][0].shutdown(wait=False)    # its tasks still finish
            self.at_once = first
            log.info("PHI scan: back to %d worker processes.", first)

        try:
            start(first)
            todo = deque(range(len(chunks)))
            while todo or pending:
                if control is not None:
                    t0 = time.perf_counter()
                    control.checkpoint()        # pause / Stopped
                    if time.perf_counter() - t0 > 0.1:
                        crew.restart()          # a pause is not slowness
                for k, (ex, n, on) in enumerate(pools):
                    room = 2 * n - sum(p == k for _t, p in pending.values())
                    while on and todo and room > 0:
                        room -= 1
                        t = todo.popleft()
                        pending[ex.submit(_read_chunk, items[
                            chunks[t]:chunks[t] + size])] = t, k
                ready, _ = wait(pending, return_when=FIRST_COMPLETED)
                for fut in ready:
                    t, k = pending.pop(fut)
                    try:
                        infos = fut.result()
                    except BrokenProcessPool:
                        if k == 0:
                            raise
                        todo.appendleft(t)      # the first pool reads it
                        if pools[1][2]:
                            drop_extra()
                            crew.done()
                        continue
                    take(infos)
                    finished.add(t)
                    todo_files = len(todo) * size
                    act = crew.saw(len(infos), todo_files, k == 1,
                                   time.perf_counter())
                    if act == "grow":
                        try:
                            start(crew.extra)
                        except OSError:
                            crew.done()
                    elif act == "shrink":
                        drop_extra()
        except (BrokenProcessPool, OSError, RuntimeError) as exc:
            log.warning("PHI scan: parallel reading unavailable (%s); "
                        "reading the rest in one process.",
                        type(exc).__name__)
            return _Items([p for i, at in enumerate(chunks)
                           if i not in finished
                           for p in items.paths[at:at + size]], items.base)
        finally:
            for ex, _n, _on in pools:
                ex.shutdown(wait=True, cancel_futures=True)
            self.at_once = 1
        self.parallel = True
        return _Items([], items.base)

    def _add(self, info: _FileInfo) -> None:
        self.files_read += 1
        st = self.studies.get(info.study)
        if st is None:
            st = self.studies[info.study] = StudyResult(info.study)
        st.files += 1
        st.series.add(info.series)
        for f, v in info.ids.items():
            if f not in st.ids:
                st.ids[f] = v
            elif st.ids[f] != v:
                st.conflicts.add(f)
        st.marked += info.marked
        st.roots.update(info.roots)
        for r, ex in info.uid_examples.items():
            st.uid_examples.setdefault(r, ex + (info.rel,))
        seen = set()
        for f in info.findings:
            k = (f.level, f.tag, f.keyword, f.reason)
            if k not in seen:
                seen.add(k)
                st.content[k] += 1
            if len(st.rows) < MAX_ROWS_PER_STUDY and self.rows_stored < MAX_ROWS:
                f.file = info.rel
                st.rows.append(f)
                self.rows_stored += 1
            else:
                self.truncated = True

    # -- patterns ----------------------------------------------------------
    def detect(self) -> None:
        self.patterns = {}
        for f in IDENTIFIER_FIELDS:
            vals = [s.ids.get(f, "") for s in self.studies.values()]
            p = detect_pattern(f, vals)
            if p is not None:
                self.patterns[f] = p
        # UIDs: the dominant root the scan doesn't already know.
        roots: Counter = Counter()
        for s in self.studies.values():
            roots.update(s.roots)
        unknown = Counter({r: n for r, n in roots.items()
                           if r != "(generated by De-ID)"
                           and not known_deid_root(r)})
        total = sum(roots.values())
        if unknown and total:
            r, n = unknown.most_common(1)[0]
            if n >= 0.5 * total:
                self.patterns[UID_FIELD] = Pattern(
                    UID_FIELD, (r,), {}, {}, n, total, len(unknown), "uids",
                    r, False,
                    "a de-identification root, but in files without the "
                    "de-identification marker: confirm it only if these "
                    "files were de-identified" if r.endswith(UNMARKED) else
                    "not a root De-ID recognises: confirm it if it is your "
                    "de-identification tool's; if it is the scanner's or "
                    "site's root, the UIDs were never re-mapped")
        for f, p in self.patterns.items():
            self.choices.setdefault(f, p.expected)

    def expected_roots(self) -> set:
        p = self.patterns.get(UID_FIELD)
        return {p.key[0]} if p is not None and self.choices.get(UID_FIELD) \
            else set()

    # -- judging -----------------------------------------------------------
    def judge(self) -> None:
        """(Re)compute every study's findings and status from the collected
        data, the confirmed patterns, the skip list and the UID choice."""
        ok_roots = self.expected_roots()
        for st in self.studies.values():
            out: list[Finding] = []
            for f in IDENTIFIER_FIELDS:
                v = st.ids.get(f, "")
                tag = _tag_str(_FIELD_TAG[f])
                if not v or tag in self.skip_tags:
                    continue
                if f in st.conflicts:
                    out.append(Finding(REVIEW, tag, f, "differs between files "
                                       "of this study", v))
                p = self.patterns.get(f)
                if p is None:
                    continue
                expected = self.choices.get(f, p.expected)
                if not p.fits(v):
                    out.append(Finding(REVIEW, tag, f, "doesn't follow this "
                                       f"folder's pattern {p.label}", v))
                elif not expected:
                    why = ("looks like a real name" if p.kind == "names"
                           else "the same value across the folder, not "
                           "confirmed" if p.kind == "constant"
                           else f"pattern {p.label} not confirmed")
                    out.append(Finding(REVIEW, tag, f, why, v))
            if not self.skip_uids:
                for r, n in st.roots.items():
                    if r == "(generated by De-ID)" or known_deid_root(r) \
                            or r in ok_roots:
                        continue
                    tag, kw, val, rel = st.uid_examples.get(
                        r, ("", "", r, ""))
                    if tag in self.skip_tags:
                        continue
                    p = self.patterns.get(UID_FIELD)
                    why = (f"UID root {r} not confirmed" if p is not None
                           and p.key[0] == r
                           else f"UID root {r} differs from the folder's")
                    out.append(Finding(REVIEW, tag, kw, why + (
                        f" ({n} UIDs)" if n > 1 else ""), val, rel))
            for (lvl, tag, kw, why), n in st.content.items():
                if tag in self.skip_tags and lvl != LEAK:
                    continue             # a definite leak is never hidden
                if self.skip_dates and why in DATE_REASONS and lvl != LEAK:
                    continue             # dates the user knows are fine
                ex = next((r for r in st.rows if r.tag == tag
                           and r.reason == why), None)
                out.append(Finding(lvl, tag, kw, why + (
                    f" ({n} files)" if n > 1 else ""),
                    ex.value if ex else "", ex.file if ex else ""))
            st.findings = out
            st.counts = Counter(f.level for f in out)
            st.status = max((f.level for f in out), key=_RANK.get,
                            default=PASS)

    # -- results -----------------------------------------------------------
    def status_counts(self) -> Counter:
        return Counter(s.status for s in self.studies.values())

    def summary(self) -> str:
        """Counts only (safe for the log)."""
        c = self.status_counts()
        n = len(self.studies)
        if not n:
            return "PHI scan: no DICOM studies found."
        sampled = (f" (quick: {self.files_read:,} sampled file(s))"
                   if self.quick else f" ({self.files_read:,} file(s))")
        if not c[LEAK] and not c[REVIEW]:
            return f"PHI scan passed: {n:,} studies{sampled}."
        parts = []
        if c[LEAK]:
            parts.append(f"{c[LEAK]:,} with leaks")
        if c[REVIEW]:
            parts.append(f"{c[REVIEW]:,} to review")
        return (f"PHI scan: {', '.join(parts)}, {c[PASS]:,} passed, of "
                f"{n:,} studies{sampled}.")

    def marked_share(self) -> tuple[int, int]:
        """(files carrying the de-identification marker, files read)."""
        return (sum(s.marked for s in self.studies.values()), self.files_read)

    def marker_warning(self) -> str:
        """A caution when few files say Patient Identity Removed = YES (counts
        only). Many tools set it; its absence suggests files that were never
        de-identified."""
        marked, read = self.marked_share()
        if not read or marked >= MARKER_WARN * read:
            return ""
        what = "None" if not marked else f"Only {marked:,} of {read:,}"
        return (f"{what} of the files say Patient Identity Removed = YES: "
                "were they de-identified?")

    def by_tag(self) -> list[dict]:
        """Roll-up across the folder: per (level, tag, reason), how many
        studies. Counts only."""
        agg: Counter = Counter()
        kws: dict = {}
        for st in self.studies.values():
            seen = set()
            for f in st.findings:
                k = self.tag_key(f.level, f.tag, f.reason)
                kws[k] = f.keyword
                if k not in seen:
                    seen.add(k)
                    agg[k] += 1
        return [{"level": lvl, "tag": tag, "keyword": kws[(lvl, tag, why)],
                 "reason": why, "studies": n}
                for (lvl, tag, why), n in sorted(
                    agg.items(), key=lambda kv: (-_RANK[kv[0][0]], -kv[1]))]

    @staticmethod
    def tag_key(level: str, tag: str, reason: str) -> tuple:
        """How :meth:`by_tag` groups a finding: its per-study count
        suffix ("(3 files)") dropped."""
        return level, tag, _COUNT_SUFFIX.sub("", reason)

    def tag_findings(self) -> list[dict]:
        """Every judged finding with its study, one row per (finding, study),
        in :meth:`by_tag` order. Holds PHI (patient IDs, values, file
        paths): the screen and a CSV the user saves only, never the log."""
        rank = {k: i for i, k in enumerate(
            (r["level"], r["tag"], r["reason"]) for r in self.by_tag())}
        out = []
        for st in self.studies.values():
            for f in st.findings:
                key = self.tag_key(f.level, f.tag, f.reason)
                out.append({"key": key, "level": f.level, "tag": f.tag,
                            "keyword": f.keyword, "reason": f.reason,
                            "study": st.label,
                            "patient_id": st.ids.get("PatientID", ""),
                            "study_uid": st.uid, "value": f.value,
                            "file": f.file})
        out.sort(key=lambda r: (rank.get(r["key"], len(rank)), r["study"]))
        return out

    def write_tag_csv(self, path, keys=None) -> int:
        """The By tag findings, one row per study, with the tag value, to
        ``path`` (a file the user chose). ``keys``: only these
        :meth:`tag_key` groups (e.g. the rows shown). Returns rows written."""
        n = 0
        with open(path, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["result", "tag", "keyword", "reason", "patient_id",
                        "study_uid", "value", "file"])
            for r in self.tag_findings():
                if keys is not None and r["key"] not in keys:
                    continue
                w.writerow(excel_row([
                    LEVEL_LABELS[r["level"]], r["tag"], r["keyword"],
                    r["reason"], r["patient_id"], r["study_uid"], r["value"],
                    r["file"]]))
                n += 1
        return n

    def write_reports(self, when: datetime | None = None) -> tuple[Path, Path]:
        """Overview (one row per study) and findings CSVs in the LOCAL
        ``headerscan/`` folder. Both are PHI (a leaked ID is a value).
        Re-judging rewrites the same pair."""
        d = paths.data_dir() / "headerscan"
        d.mkdir(parents=True, exist_ok=True)
        stamp = (when or self.started).strftime("%Y%m%d-%H%M%S")
        ov, fd = d / f"phiscan-{stamp}-overview.csv", \
            d / f"phiscan-{stamp}-findings.csv"
        with open(ov, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["status", "study_uid", "patient_id", "files",
                        "series", "leaks", "to_review", "marked_files"])
            for st in sorted(self.studies.values(),
                             key=lambda s: -_RANK[s.status]):
                w.writerow(excel_row([
                    LEVEL_LABELS[st.status], st.uid,
                    st.ids.get("PatientID", ""), st.files, len(st.series),
                    st.counts[LEAK], st.counts[REVIEW], st.marked]))
        with open(fd, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["level", "study_uid", "tag", "keyword", "reason",
                        "value", "file"])
            for st in self.studies.values():
                for f in st.findings:
                    w.writerow(excel_row([
                        LEVEL_LABELS[f.level], st.uid, f.tag, f.keyword,
                        f.reason, f.value, f.file]))
        return ov, fd


_FIELD_TAG = {"PatientID": 0x00100020, "PatientName": 0x00100010,
              "AccessionNumber": 0x00080050, "StudyID": 0x00200010}
