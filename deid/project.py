"""The Project model - a named, saved, re-runnable de-identification recipe.

A Project bundles *everything* a de-id run needs so that frequent work is one
click: the anonymization profile (flags + per-tag rules), date policy, pixel /
OCR redaction, object/series drop rules, pseudonym policy, and the default
output / export target. Projects are stored as JSON, one file per project, in
the git-ignored ``De-ID-data/projects/`` folder.

This model is forward-looking: it carries fields for stages added in later
phases (object-drop rules, pseudonyms, OCR, export). ``to_receiver_config``
maps a Project onto the engine's :class:`ReceiverConfig`, wiring up whichever
stages the engine currently implements.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, asdict

from . import paths
from .engine.anon_profiles import AnonRule
from .engine.processing import ReceiverConfig

_SAFE = re.compile(r"[^A-Za-z0-9._ -]+")


def _slug(name: str) -> str:
    """Filesystem-safe stem for a project name (not shown to the user)."""
    s = _SAFE.sub("_", (name or "").strip()).strip(". ")
    return s or "project"


# The built-in pass-through profile: Q/R De-ID retrieves studies and copies
# them byte-for-byte (no tag, pixel, naming or object-type changes). Every
# other run path refuses it; it is hidden from their profile lists.
NO_CHANGE_NAME = "No change (Q/R only)"


class NoChangeProfileError(ValueError):
    """A de-identifying run path was handed the no-change profile."""


def _us_date(yyyymmdd: str) -> str:
    s = str(yyyymmdd or "")
    return f"{s[4:6]}/{s[6:8]}/{s[:4]}" if len(s) == 8 and s.isdigit() else s


def _split_csvish(text: str) -> list[str]:
    """Split a 'a|b, c' style field into a clean list of tokens."""
    return [t.strip() for t in re.split(r"[|,]", text or "") if t.strip()]


@dataclass
class Project:
    name: str = "New profile"
    # Pass-through: Q/R De-ID copies retrieved studies unchanged (see
    # NO_CHANGE_NAME). Never de-identifies; other workflows refuse it.
    no_change: bool = False

    # -- Anonymization (standards-based) --------------------------------
    basic_profile: bool = True
    remove_private: bool = True
    # When set, every private tag goes - private-tag KEEP rules are ignored.
    strip_all_private: bool = False
    # Date handling: remove | keep | baseline | jitter | round. The legacy
    # retain_dates / calculated_dates flags are still accepted (older projects)
    # and map to "keep" / "baseline" when date_mode is unset.
    date_mode: str = ""
    date_baseline: str = "19000101"   # baseline mode anchor (DOB maps here)
    date_jitter_days: int = 30        # jitter mode: per-patient +/- days
    date_round: str = "year"          # round mode: year | month
    date_first_study: str = "20000101"  # first_study mode: each patient's
                                        # first study lands on this "day 0"
    date_jitter_weeks: bool = False   # jitter in whole weeks (keep weekday)
    date_zero_times: bool = False     # set times of day to 00:00:00
    age_cap: bool = True              # ages > 89 shown as 90 (HIPAA)
    retain_dates: bool = False
    calculated_dates: bool = False
    # Per-tag rules: REMOVE / BLANK / REPLACE / REPLACE_IF_PRESENT / KEEP
    # (list[AnonRule]).
    rules: list = field(default_factory=list)
    remove_groups: list = field(default_factory=list)   # ["6000", ...]
    remove_tags: list = field(default_factory=list)      # ["00081040", ...]

    # -- Pixel redaction -------------------------------------------------
    remove_image_top: int = 0
    remove_image_top_modality: list = field(default_factory=list)
    remove_image_left: int = 0
    remove_image_left_modality: list = field(default_factory=list)
    ocr_enabled: bool = False
    ocr_min_confidence: float = 0.5
    ocr_modalities: list = field(default_factory=list)   # [] = all modalities
    ocr_mode: str = "all"                                # all | phi (match meta)
    # Known-region (CTP DicomPixelAnonymizer-style) blanking: a fast, deterministic
    # first pass before OCR. Off by default; empty script = bundled MIRC CTP library.
    pixel_regions_enabled: bool = False
    pixel_regions_script: str = ""

    # -- Structural sanitize --------------------------------------------
    # Strip smuggled-payload carriers (icon images, overlay/curve planes,
    # encapsulated document streams) and flag a non-zero preamble. Off by
    # default; a safety control for untrusted/externally-sourced objects,
    # independent of PHI de-id. See engine/sanitize.py.
    sanitize_enabled: bool = False

    # -- Object / series drop rules (wired up in the drop-rules phase) ---
    drop_rules: list = field(default_factory=list)       # list[dict]
    # Object types (engine/objectrules.CATEGORIES) -> keep | drop | quarantine;
    # missing = objectrules.default_filter() (drop; burned-in: quarantine). Keyword lists override
    # objectrules.DEFAULT_KEYWORDS.
    object_filters: dict = field(default_factory=dict)
    object_keywords: dict = field(default_factory=dict)

    # -- Pseudonym policy (wired up in the pseudonym phase) --------------
    pseudonymize: bool = False
    pseudonym_tags: list = field(default_factory=list)   # keyword list
    pseudonym_mode: str = "sequential"                   # sequential|hash|custom
    # Custom scheme (e.g. a trial): "<prefix><separator><zero-padded number>",
    # like TRIAL_0001. The counter runs per tag, so patients (PatientID) and
    # studies (AccessionNumber) number independently from 1.
    pseudonym_prefix: str = ""                           # e.g. the trial name
    pseudonym_separator: str = "_"
    pseudonym_pad: int = 4                               # leading-zero width

    # -- Crosswalk morphing (external CSV; engine already supports it) ---
    morph_enabled: bool = False
    morph_key_tag: str = ""                              # 8-hex
    morph_target_tags: list = field(default_factory=list)  # 8-hex list
    morph_file: str = ""
    morph_has_header: bool = True

    # -- Workflow defaults ----------------------------------------------
    output_dir: str = ""
    export_enabled: bool = False
    export_dest: str = ""              # destination name (resolved in Settings)

    # -- Q/R De-ID naming schema (engine/naming.py) ----------
    naming: dict = field(default_factory=dict)

    # -- (de)serialization ----------------------------------------------
    def to_dict(self) -> dict:
        d = asdict(self)
        d["rules"] = [asdict(r) if isinstance(r, AnonRule) else dict(r)
                      for r in self.rules]
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Project":
        fields = cls.__dataclass_fields__
        kw = {k: d[k] for k in fields if k in d}
        kw["rules"] = [AnonRule(**{k: r.get(k, "") for k in
                                   ("tag", "action", "value")})
                       for r in d.get("rules", [])]
        return cls(**kw)

    # -- engine mapping --------------------------------------------------
    def custom_rules(self) -> list:
        out = []
        for r in self.rules:
            rn = r.normalized() if isinstance(r, AnonRule) else AnonRule(
                **{k: r.get(k, "") for k in ("tag", "action", "value")}).normalized()
            if rn.tag:
                out.append((rn.tag, rn.action, rn.value))
        return out

    def effective_date_mode(self) -> str:
        """Resolve the date mode, honoring the legacy flags for old projects."""
        m = (self.date_mode or "").lower()
        if m in ("remove", "keep", "baseline", "first_study", "jitter",
                 "round"):
            return m
        if self.calculated_dates:
            return "baseline"
        if self.retain_dates:
            return "keep"
        return "remove"

    def to_receiver_config(self) -> ReceiverConfig:
        """Map this Project onto the engine config (stages it supports today)."""
        if self.no_change:
            raise NoChangeProfileError(
                f"“{self.name}” is a no-change profile: it only copies studies "
                "in Q/R De-ID and cannot be used to de-identify.")
        mode = self.effective_date_mode()
        cfg = ReceiverConfig(
            basic_profile=self.basic_profile,
            remove_private_tags=self.remove_private,
            strip_all_private=self.strip_all_private,
            date_mode=mode,
            date_baseline=self.date_baseline or "19000101",
            date_jitter_days=int(self.date_jitter_days or 0),
            date_jitter_salt=self.name,   # stable per-project per-patient offset
            date_round=self.date_round or "year",
            date_first_study=self.date_first_study or "20000101",
            date_jitter_weeks=self.date_jitter_weeks,
            date_zero_times=self.date_zero_times,
            age_cap=self.age_cap,
            retain_dates=(mode == "keep"),
            calculated_dates=(mode == "baseline"),
            custom_rules=self.custom_rules(),
            remove_groups=list(self.remove_groups),
            remove_tags=list(self.remove_tags),
            remove_image_top=int(self.remove_image_top or 0),
            remove_image_top_modality=list(self.remove_image_top_modality),
            remove_image_left=int(self.remove_image_left or 0),
            remove_image_left_modality=list(self.remove_image_left_modality),
            ocr_enabled=self.ocr_enabled,
            ocr_min_confidence=float(self.ocr_min_confidence or 0.5),
            ocr_modalities=list(self.ocr_modalities),
            ocr_mode=self.ocr_mode or "all",
            pixel_regions_enabled=self.pixel_regions_enabled,
            pixel_regions_script=self.pixel_regions_script or "",
            sanitize_enabled=self.sanitize_enabled,
        )
        if self.morph_enabled and self.morph_key_tag and self.morph_target_tags:
            fmt = "|".join([self.morph_key_tag] + list(self.morph_target_tags))
            cfg.morph_tags = True
            cfg.morphing_file_format = fmt
            cfg.morphing_file = self.morph_file
            cfg.morph_has_header = self.morph_has_header
        if self.pseudonymize and self.pseudonym_tags:
            cfg.pseudonymize = True
            cfg.pseudonym_tags = list(self.pseudonym_tags)
            cfg.pseudonym_mode = self.pseudonym_mode or "sequential"
        return cfg

    def build_pseudonymizer(self, index):
        """The crosswalk adapter for this project (or ``None`` when off).

        Central factory so the De-ID a Copy view and the receive queue all build
        pseudonyms identically from the project's policy.
        """
        if not (self.pseudonymize and self.pseudonym_tags):
            return None
        from .engine.pseudonyms import ProjectPseudonymizer
        return ProjectPseudonymizer(
            index, self.name, self.pseudonym_tags,
            mode=self.pseudonym_mode or "sequential",
            prefix=self.pseudonym_prefix,
            separator=self.pseudonym_separator or "_",
            pad=int(self.pseudonym_pad or 0))

    def effective_drop_rules(self) -> list:
        """The project's own drop rules, then its object-type filters."""
        from .engine import objectrules
        return (objectrules.parse_rules(self.drop_rules)
                + objectrules.category_rules(self.object_filters,
                                             self.object_keywords))

    def pseudonym_example(self, n: int = 1) -> str:
        """A sample pseudonym for the current scheme, e.g. ``TRIAL_0001``."""
        if (self.pseudonym_mode or "") == "custom":
            pad = int(self.pseudonym_pad or 0)
            num = f"{n:0{pad}d}" if pad > 0 else str(n)
            prefix = (self.pseudonym_prefix or "").strip() or "ID"
            return f"{prefix}{self.pseudonym_separator or '_'}{num}"
        if (self.pseudonym_mode or "") == "hash":
            return "ID-7F3A9C2B10"
        return f"ID-{n:06d}"

    def summary(self) -> str:
        """One-line plain-English description of what this project will do."""
        if self.no_change:
            return ("No change — Q/R De-ID copies studies exactly as "
                    "retrieved (original identifiers kept)")
        parts = []
        parts.append("PS3.15 Basic Profile" if self.basic_profile
                     else "NO Basic Profile")
        mode = self.effective_date_mode()
        if mode == "baseline":
            parts.append(f"fixed DOB {_us_date(self.date_baseline)}")
        elif mode == "first_study":
            parts.append(f"day 0 = {_us_date(self.date_first_study)}")
        elif mode == "jitter":
            unit = " (whole weeks)" if self.date_jitter_weeks else ""
            parts.append(f"jitter dates ±{self.date_jitter_days}d{unit}")
        elif mode == "round":
            parts.append(f"round dates ({self.date_round})")
        elif mode == "keep":
            parts.append("retain study dates")
        if self.rules:
            parts.append(f"{len(self.rules)} tag rule(s)")
        if self.drop_rules:
            parts.append(f"{len(self.drop_rules)} drop rule(s)")
        from .engine import objectrules
        removed = [k for k, _ in objectrules.CATEGORIES
                   if (self.object_filters or {}).get(
                       k, objectrules.default_filter(k))
                   in ("drop", "quarantine")]
        if removed:
            parts.append(f"{len(removed)} object type(s) removed")
        if self.remove_image_top or self.remove_image_left:
            parts.append("pixel blanking")
        if self.pixel_regions_enabled:
            parts.append("known-region blanking")
        if self.ocr_enabled:
            parts.append("OCR redaction")
        if self.sanitize_enabled:
            parts.append("structural sanitize")
        if self.pseudonymize:
            if (self.pseudonym_mode or "") == "custom":
                parts.append(f"pseudonyms ({self.pseudonym_example(1)}…)")
            else:
                parts.append(f"pseudonyms ({self.pseudonym_mode})")
        if self.morph_enabled:
            parts.append("crosswalk morph")
        if self.export_enabled and self.export_dest:
            parts.append(f"export → {self.export_dest}")
        return " · ".join(parts)


class ProjectStore:
    """Load/save/list Projects as individual JSON files in ``projects/``."""

    def path_for(self, name: str) -> "object":
        return paths.projects_dir() / f"{_slug(name)}.json"

    def list(self) -> list[Project]:
        out: list[Project] = []
        for p in sorted(paths.projects_dir().glob("*.json")):
            try:
                out.append(Project.from_dict(json.loads(
                    p.read_text(encoding="utf-8"))))
            except (json.JSONDecodeError, OSError, TypeError, ValueError):
                continue
        return out

    def names(self, include_no_change: bool = False) -> list[str]:
        """Profile names. The no-change profile is left out unless asked
        for: only Q/R De-ID can use it."""
        return [p.name for p in self.list()
                if include_no_change or not p.no_change]

    def load(self, name: str) -> Project | None:
        for p in self.list():
            if p.name == name:
                return p
        return None

    def save(self, project: Project) -> None:
        self.path_for(project.name).write_text(
            json.dumps(project.to_dict(), indent=2), encoding="utf-8")

    def delete(self, name: str) -> None:
        p = self.path_for(name)
        if p.exists():
            p.unlink()

    def ensure_default(self) -> Project:
        """Return the first project, creating a sensible default if none exist.

        The default keeps patients separate out of the box: per-patient
        pseudonyms on PatientID / AccessionNumber, so a folder of mixed patients
        never collapses into one blank identity.
        """
        existing = [p for p in self.list() if not p.no_change]
        if existing:
            return existing[0]
        proj = Project(name="Default (PS3.15 Basic)",
                       pseudonymize=True,
                       pseudonym_tags=["PatientID", "AccessionNumber"])
        self.save(proj)
        return proj

    def ensure_no_change(self) -> Project:
        """Return the no-change profile, creating it if there is none."""
        for p in self.list():
            if p.no_change:
                return p
        proj = Project(name=NO_CHANGE_NAME, no_change=True,
                       basic_profile=False, remove_private=False,
                       date_mode="keep", age_cap=False)
        if self.path_for(proj.name).exists():   # never clobber a user profile
            proj.name += " (built-in)"
        self.save(proj)
        return proj
