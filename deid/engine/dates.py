"""Date handling for de-identification: shift / jitter / round every date.

Two phases, because the attribute profile (PS3.15 Basic) blanks most dates:

1. :func:`compute_plan` runs on the ORIGINAL object, before anything else. It
   snapshots every date (DA) and date-time (DT) element - including those
   nested inside sequences - and works out this object's shift.
2. :func:`apply_plan` runs after the profile. Every date element still present
   (blank or not) is rewritten from its *original* value, so the whole object
   is shifted consistently ("modified dates" rather than removed). The four
   main dates (Study / Series / Acquisition / Content) are re-added even if the
   profile removed them outright.

Modes:

* ``remove``      - leave it to the profile: every date becomes the
                    dummy 00010101 and every time 000000 (UI: "Replace
                    with dummy date").
* ``keep``        - real dates (the profile's retain list).
* ``baseline``    - fixed DOB for every patient (default 1900-01-01); all of a
                    patient's dates move by the same offset, so age and
                    intervals are exact.
* ``first_study`` - each patient's first study lands on a fixed "day 0"
                    (default 2000-01-01); later studies keep their real gap
                    from it, DOB moves with them (age exact). The anchor is
                    remembered per patient (pseudonym index when available).
* ``jitter``      - a stable per-patient random shift within +/-N days,
                    optionally in whole weeks (keeps the day of the week).
* ``round``       - coarsen to the year or year+month.

Independent of the mode: ages over 89 are capped at 90 (HIPAA Safe Harbor) -
``PatientAge`` becomes ``090Y`` and a kept DOB is moved so the patient is 90 at
the study - and times of day can be zeroed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Callable

from pydicom.dataset import Dataset
from pydicom.tag import Tag

DATE_MODES = ["remove", "keep", "baseline", "first_study", "jitter", "round"]
SHIFT_MODES = ("baseline", "first_study", "jitter")
MAIN_DATES = ["StudyDate", "SeriesDate", "AcquisitionDate", "ContentDate"]
DEFAULT_BASELINE = "19000101"
DEFAULT_FIRST_STUDY = "20000101"
AGE_CAP = 90

_DOB = Tag(0x0010, 0x0030)
_AGE = Tag(0x0010, 0x1010)


# --------------------------------------------------------------------------
# Small date helpers
# --------------------------------------------------------------------------
def parse_da(v) -> date | None:
    s = str(v or "").strip()
    if len(s) >= 8 and s[:8].isdigit():
        try:
            return date(int(s[:4]), int(s[4:6]), int(s[6:8]))
        except ValueError:
            return None
    return None


def fmt(d: date) -> str:
    return d.strftime("%Y%m%d")


def round_date(d: date, how: str) -> date:
    return date(d.year, 1, 1) if how == "year" else date(d.year, d.month, 1)


def minus_years(d: date, years: int) -> date:
    try:
        return d.replace(year=d.year - years)
    except ValueError:          # Feb 29 -> Feb 28
        return d.replace(year=d.year - years, day=28)


def age_years(birth: date, at: date) -> int:
    return at.year - birth.year - ((at.month, at.day) < (birth.month, birth.day))


def age_string(birth: date, at: date, cap: bool = True) -> str:
    """DICOM AS (``nnnY`` / ``nnnM`` / ``nnnD``) for the age at ``at``."""
    if at < birth:
        return ""
    years = age_years(birth, at)
    if cap and years >= AGE_CAP:
        return f"{AGE_CAP:03d}Y"
    if years >= 1:
        return f"{min(years, 999):03d}Y"
    months = (at.year - birth.year) * 12 + at.month - birth.month - (
        at.day < birth.day)
    if months >= 1:
        return f"{months:03d}M"
    return f"{(at - birth).days:03d}D"


def parse_age_years(v) -> int | None:
    s = str(v or "").strip().upper()
    if len(s) == 4 and s[:3].isdigit() and s[3] in "DWMY":
        n = int(s[:3])
        return {"Y": n, "M": n // 12, "W": n // 52, "D": n // 365}[s[3]]
    return None


# --------------------------------------------------------------------------
# Element walking (with paths, so values can be matched after the profile)
# --------------------------------------------------------------------------
def _walk(ds: Dataset, prefix: tuple = ()):
    for elem in ds:
        path = prefix + (int(elem.tag),)
        if elem.VR == "SQ":
            for i, item in enumerate(elem.value or []):
                yield from _walk(item, path + (i,))
        else:
            yield path, elem


def _split(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)) or type(value).__name__ == "MultiValue":
        return [str(v) for v in value]
    return str(value).split("\\") if "\\" in str(value) else [str(value)]


# --------------------------------------------------------------------------
# Plan
# --------------------------------------------------------------------------
@dataclass
class DatePlan:
    mode: str
    offset: int | None = None          # days added to every date (shift modes)
    round_how: str = "year"
    zero_times: bool = False
    snapshot: dict = field(default_factory=dict)   # path -> (VR, original str)
    dob: str | None = None             # new DOB (None = leave alone)
    age: str | None = None             # new PatientAge (None = leave alone)

    def transform(self, vr: str, original: str) -> str:
        """New value for one date / date-time element (multi-value aware)."""
        out = []
        for part in _split(original):
            part = part.strip()
            if not part:
                out.append("")
                continue
            d = parse_da(part)
            if d is None:
                # Partial / unparseable: can't shift it precisely - blank it
                # rather than leave a real (partial) date behind.
                out.append("" if self.mode in SHIFT_MODES + ("round",)
                           else part)
                continue
            if self.mode in SHIFT_MODES and self.offset is not None:
                d = d + timedelta(days=self.offset)
            elif self.mode == "round":
                d = round_date(d, self.round_how)
            rest = part[8:] if vr == "DT" else ""
            if rest and (self.zero_times or self.mode == "round"):
                rest = _zero_dt_time(rest)
            out.append(fmt(d) + rest)
        return "\\".join(out)


def _zero_dt_time(rest: str) -> str:
    """Zero the HHMMSS(.F) part of a DT tail, keeping any UTC offset."""
    tz = ""
    for sign in ("+", "-"):
        if sign in rest:
            i = rest.index(sign)
            rest, tz = rest[:i], rest[i:]
            break
    return ("000000" if rest else "") + tz


def compute_plan(ds: Dataset, *, mode: str, baseline: str = DEFAULT_BASELINE,
                 first_study: str = DEFAULT_FIRST_STUDY, round_how: str = "year",
                 zero_times: bool = False, age_cap: bool = True,
                 jitter_offset: Callable[[Dataset], int] | None = None,
                 anchor_for: Callable[[str, date], date] | None = None
                 ) -> DatePlan:
    """Work out this object's date changes from its ORIGINAL values."""
    mode = mode if mode in DATE_MODES else "remove"
    plan = DatePlan(mode=mode, round_how=round_how or "year",
                    zero_times=zero_times)
    if mode in SHIFT_MODES or mode == "round":
        for path, elem in _walk(ds):
            if elem.VR in ("DA", "DT") and path != (int(_DOB),):
                plan.snapshot[path] = (elem.VR, str(elem.value or ""))

    birth = parse_da(getattr(ds, "PatientBirthDate", ""))
    study = parse_da(getattr(ds, "StudyDate", ""))
    had_birth = bool(str(getattr(ds, "PatientBirthDate", "") or "").strip())
    # Fallback anchor when there is no StudyDate: the earliest date present.
    any_dates = [d for _vr, v in plan.snapshot.values()
                 for d in map(parse_da, _split(v)) if d]
    first_seen = study or (min(any_dates) if any_dates else None)

    if mode == "baseline":
        base = parse_da(baseline) or parse_da(DEFAULT_BASELINE)
        if birth:
            plan.offset = (base - birth).days
        elif first_seen:
            plan.offset = (base - first_seen).days
        if had_birth:
            plan.dob = fmt(base)
    elif mode == "first_study":
        target = parse_da(first_study) or parse_da(DEFAULT_FIRST_STUDY)
        pid = str(getattr(ds, "PatientID", "") or "").strip()
        anchor = first_seen
        if first_seen and pid and anchor_for is not None:
            anchor = anchor_for(pid, first_seen)
        if anchor:
            plan.offset = (target - anchor).days
    elif mode == "jitter":
        plan.offset = jitter_offset(ds) if jitter_offset else 0

    # New DOB for the modes that keep one.
    if mode in ("first_study", "jitter") and birth and plan.offset is not None:
        plan.dob = fmt(birth + timedelta(days=plan.offset))
    elif mode == "round" and birth:
        plan.dob = fmt(round_date(birth, plan.round_how))

    # Age (exact, from the original dates) + the over-89 cap.
    age_n = age_years(birth, study) if birth and study else parse_age_years(
        getattr(ds, "PatientAge", ""))
    if birth and study:
        plan.age = age_string(birth, study, cap=age_cap)
    elif age_cap and age_n is not None and age_n >= AGE_CAP:
        plan.age = f"{AGE_CAP:03d}Y"
    if age_cap and birth and study and age_n is not None and age_n >= AGE_CAP \
            and mode != "remove":
        new_study = study
        if mode in SHIFT_MODES and plan.offset is not None:
            new_study = study + timedelta(days=plan.offset)
        dob = minus_years(new_study, AGE_CAP)
        if mode == "round":
            dob = round_date(dob, plan.round_how)
        plan.dob = fmt(dob)
    return plan


def apply_plan(ds: Dataset, plan: DatePlan) -> None:
    """Rewrite the (profiled) object's dates from the plan."""
    if plan.snapshot:
        seen = set()
        for path, elem in list(_walk(ds)):
            if elem.VR not in ("DA", "DT") or path not in plan.snapshot:
                continue
            seen.add(path)
            vr, original = plan.snapshot[path]
            elem.value = plan.transform(vr, original)
        # The main dates come back even if the profile removed them outright.
        for kw in MAIN_DATES:
            path = (int(Tag(kw)),)
            if path in plan.snapshot and path not in seen:
                vr, original = plan.snapshot[path]
                new = plan.transform(vr, original)
                if new:
                    setattr(ds, kw, new)
    if plan.zero_times and plan.mode != "remove":
        for _path, elem in list(_walk(ds)):
            if elem.VR == "TM" and str(elem.value or "").strip():
                elem.value = "000000"
            elif elem.VR == "DT" and not plan.snapshot and str(
                    elem.value or "").strip()[8:]:
                v = str(elem.value)
                elem.value = v[:8] + _zero_dt_time(v[8:])
    if plan.dob is not None:
        ds.PatientBirthDate = plan.dob
    if plan.age is not None and _AGE in ds:
        ds.PatientAge = plan.age
