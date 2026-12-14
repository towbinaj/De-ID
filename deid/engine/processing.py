"""De-identification / morphing / pixel-blanking for DICOM objects.

Vendored from the DICOM Toolkit (``store/processing.py``). Implements:

* RemovePrivateTags, RemoveGroups, RemoveTags
* AnonymizeTags via an anonymize file (REMOVE / BLANK / replacement value),
  with consistent Study/Series/SOP UID remapping
* CalculatedDates (baseline 19000101, age-preserving)
* RemoveImageTop / RemoveImageLeft pixel blanking, with modality filters
* MorphTags: look up a search-tag value in a morph file and replace tags

De-ID extends this engine in sibling modules (objectrules, pseudonyms, ocr).
"""

from __future__ import annotations

import hashlib
import threading
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

from pydicom.dataset import Dataset
from pydicom.tag import Tag
from pydicom.uid import generate_uid

from ..logging_setup import get_logger

log = get_logger("engine.processing")

# dicom-anonymizer keeps a process-global UID map; serialize access so the
# Basic Profile is safe under the parallel de-identify worker pool.
_ANON_LOCK = threading.Lock()

from . import dates as _dates
from .dates import DATE_MODES  # noqa: F401 - re-exported

BASELINE = date(1900, 1, 1)

# A clean DICOM preamble is 128 zero bytes. A non-zero preamble can smuggle a
# valid PE/MZ executable header (CVE-2019-11687, "PE/DICOM polyglot"): the file
# is at once a valid DICOM object and a runnable Windows executable, so a
# "sanitized" copy could still carry malware. De-identification exists to make
# objects safe to share, so every object we write gets a zeroed preamble.
_ZERO_PREAMBLE = b"\x00" * 128


def neutralize_preamble(ds: Dataset) -> bool:
    """Replace the 128-byte DICOM preamble with zeros (CVE-2019-11687 defense).

    Returns ``True`` when the preamble was present and non-zero (i.e. carried a
    payload we just removed), so callers can flag the input. Safe on any
    dataset: a missing or already-zero preamble is left as a clean zero block.
    """
    current = getattr(ds, "preamble", None)
    had_payload = bool(current) and any(current)
    ds.preamble = _ZERO_PREAMBLE
    return had_payload


@dataclass
class ReceiverConfig:
    # [DICOM]
    aetitle: str = "STORESCP"
    port: int = 104
    save_folder: str = ""
    folder_format: str = "PATIENT"
    # TLS (secure receiver)
    tls: bool = False
    tls_cert_file: str = ""
    tls_key_file: str = ""
    tls_ca_file: str = ""
    require_client_cert: bool = False
    # [ANONYMIZE]
    remove_private_tags: bool = False
    # Strip ALL private tags, ignoring any private-tag KEEP rule.
    strip_all_private: bool = False
    remove_groups: list[str] = field(default_factory=list)   # ["6000", ...]
    remove_tags: list[str] = field(default_factory=list)     # ["00081040", ...]
    anonymize_tags: bool = False
    anonymize_file: str = ""
    # Structured per-tag rules from an anonymization profile:
    # (tag_hex, action, value) where action is REMOVE|BLANK|REPLACE|
    # REPLACE_IF_PRESENT|KEEP.
    custom_rules: list = field(default_factory=list)
    # DICOM PS3.15 Basic Application Confidentiality Profile (standards-based).
    basic_profile: bool = False
    retain_dates: bool = False   # Retain Longitudinal Temporal Info (study dates)
    calculated_dates: bool = False
    # Date handling mode: remove | keep | baseline | jitter | round. When set it
    # supersedes retain_dates/calculated_dates (both kept for back-compat).
    date_mode: str = ""
    date_baseline: str = "19000101"   # baseline mode: DOB maps to this anchor
    date_jitter_days: int = 30        # jitter mode: per-patient shift, +/- days
    date_jitter_salt: str = ""        # keeps each patient's jitter offset stable
    date_round: str = "year"          # round mode: year | month
    date_first_study: str = "20000101"  # first_study mode: "day 0"
    date_jitter_weeks: bool = False   # jitter in whole weeks (keep weekday)
    date_zero_times: bool = False     # set times of day to 000000
    age_cap: bool = True              # ages > 89 -> 090Y (HIPAA Safe Harbor)
    remove_image_top: int = 0
    remove_image_top_modality: list[str] = field(default_factory=list)
    remove_image_left: int = 0
    remove_image_left_modality: list[str] = field(default_factory=list)
    # [MORPH] crosswalk: first format tag is the lookup key, the rest are
    # overwritten from the matching crosswalk row (CSV or pipe-delimited).
    morph_tags: bool = False
    morphing_file_format: str = ""   # "00080050|00100010|00100020"
    morphing_file: str = ""
    morph_has_header: bool = True    # skip the crosswalk's first (header) row
    # [PSEUDONYMS] consistent, persisted pseudonyms for identifier tags. The
    # actual crosswalk is supplied to the Processor as a ``pseudonymizer``.
    pseudonymize: bool = False
    pseudonym_tags: list = field(default_factory=list)   # keywords or 8-hex
    pseudonym_mode: str = "sequential"                   # sequential | hash
    # [OCR] burned-in pixel-text redaction (optional; needs a tesseract binary).
    ocr_enabled: bool = False
    ocr_min_confidence: float = 0.5
    ocr_modalities: list = field(default_factory=list)   # [] = all modalities
    # 'all' blanks every text region; 'phi' blanks only text that matches this
    # study's own metadata (keeps scan parameters). See engine/phimatch.py.
    ocr_mode: str = "all"
    # [PIXEL REGIONS] fast known-region (CTP DicomPixelAnonymizer-style) blanking,
    # run as a first pass before OCR. Empty script path = bundled starter library.
    # See engine/pixelregions.py.
    pixel_regions_enabled: bool = False
    pixel_regions_script: str = ""
    # [SANITIZE] structural pass: strip smuggled-payload carriers (icon images,
    # overlay/curve planes, encapsulated document streams) and flag a non-zero
    # preamble. Independent of PHI de-id; see engine/sanitize.py.
    sanitize_enabled: bool = False


def _parse_tag(s: str) -> Tag:
    s = s.strip().replace(",", "").replace("x", "")
    return Tag(int(s[:4], 16), int(s[4:8], 16))


def _vr_for(tag: Tag) -> str:
    """Dictionary VR for a tag, defaulting to LO for unknown/private tags."""
    from pydicom.datadict import dictionary_VR
    try:
        vr = dictionary_VR(tag)
        return "LO" if vr in ("UN", "OB", "OW", "SQ") else vr
    except KeyError:
        return "LO"


class Processor:
    """Stateful processor; keeps UID and morph tables across objects."""

    def __init__(self, cfg: ReceiverConfig, pseudonymizer=None, *,
                 isolated_uids: bool = False):
        self.cfg = cfg
        self._pseudonymizer = pseudonymizer
        # A private UID map for the Basic Profile library instead of its
        # process-global one (previews must not disturb a concurrent real run).
        self._anon_uids: dict | None = {} if isolated_uids else None
        self._uid_map: dict[str, str] = {}
        self._uid_lock = threading.Lock()
        self._anon_rules = self._load_anon_rules()
        self._keep_tags, self._custom_mods = self._load_custom_rules()
        self._morph_format = self._load_morph_format()
        self._morph_table = self._load_morph_table()
        self._pseudo_tags = self._resolve_pseudo_tags()
        self._anchors: dict = {}    # first_study anchors (no pseudonymizer)
        self._region_rules = None   # lazily parsed known-region library
        self._sanitize_cfg = None   # lazily built structural-sanitize config

    def _resolve_pseudo_tags(self) -> list:
        """Resolve pseudonym tag specs (keyword or 8-hex) to (kind, Tag)."""
        from pydicom.datadict import tag_for_keyword, keyword_for_tag
        out: list[tuple[str, Tag]] = []
        for spec in self.cfg.pseudonym_tags or []:
            spec = str(spec).strip()
            if not spec:
                continue
            s = spec.replace(",", "").replace("x", "")
            if len(s) == 8 and all(c in "0123456789abcdefABCDEF" for c in s):
                tag = _parse_tag(spec)
                out.append((keyword_for_tag(tag) or spec.upper(), tag))
            else:
                t = tag_for_keyword(spec)
                if t is not None:
                    out.append((spec, Tag(t)))
                else:
                    log.warning("Unknown pseudonym tag spec: %s", spec)
        return out

    def _load_custom_rules(self):
        """Split profile rules into KEEP tags (exempt from the Basic Profile)
        and modify rules (REMOVE/BLANK/REPLACE) applied after it."""
        keep: list[Tag] = []
        mods: list[tuple[Tag, str, str]] = []
        for item in self.cfg.custom_rules or []:
            try:
                tag_hex, action, value = (list(item) + ["", "", ""])[:3]
                tag = _parse_tag(tag_hex)
            except (ValueError, TypeError):
                log.warning("Bad custom anonymize rule: %r", item)
                continue
            action = (action or "").upper()
            if action == "KEEP":
                keep.append(tag)
            elif action in ("REMOVE", "BLANK", "REPLACE",
                            "REPLACE_IF_PRESENT"):
                mods.append((tag, action, value or ""))
        return keep, mods

    # -- loading ---------------------------------------------------------
    def _load_anon_rules(self) -> list[tuple[Tag, str]]:
        rules = []
        if self.cfg.anonymize_tags and self.cfg.anonymize_file:
            p = Path(self.cfg.anonymize_file)
            if p.exists():
                for line in p.read_text(encoding="utf-8").splitlines():
                    line = line.strip()
                    if not line or line.startswith("#"):
                        continue
                    parts = line.split("|")
                    if len(parts) >= 2:
                        try:
                            rules.append((_parse_tag(parts[0]), parts[1]))
                        except ValueError:
                            log.warning("Bad anonymize line: %s", line)
        return rules

    def _load_morph_format(self) -> list[Tag]:
        if not (self.cfg.morph_tags and self.cfg.morphing_file_format):
            return []
        tags = []
        for part in self.cfg.morphing_file_format.split("|"):
            try:
                tags.append(_parse_tag(part))
            except ValueError:
                log.error("Malformed MorphingFileFormat token: %s", part)
                return []
        return tags

    def _load_morph_table(self) -> dict[str, list[str]]:
        """Crosswalk: key value (col 0) -> row of values. Accepts a CSV or a
        pipe-delimited file; skips a header row when configured."""
        table: dict[str, list[str]] = {}
        if not (self.cfg.morph_tags and self.cfg.morphing_file):
            return table
        p = Path(self.cfg.morphing_file)
        if not p.exists():
            return table
        import csv as _csv
        import io
        text = p.read_text(encoding="utf-8")
        # Delimiter: comma for a .csv (or comma-only content), else pipe.
        delim = "," if (p.suffix.lower() == ".csv"
                        or ("," in text and "|" not in text)) else "|"
        rows = list(_csv.reader(io.StringIO(text), delimiter=delim))
        if self.cfg.morph_has_header and rows:
            rows = rows[1:]
        for vals in rows:
            if not vals or not vals[0].strip() or vals[0].lstrip().startswith("#"):
                continue
            key = vals[0].strip()
            if key not in table:
                table[key] = [v.strip() for v in vals]
        return table

    # -- per-object processing ------------------------------------------
    def process(self, ds: Dataset) -> Dataset:
        # Capture the date plan from the ORIGINAL dates up front - the Basic
        # Profile empties PatientBirthDate / StudyDate, so we must read them
        # before anything runs to preserve the patient's age.
        # Every date / date-time element (incl. nested ones) is snapshotted
        # here; the age cap and time zeroing are planned too.
        date_plan = _dates.compute_plan(
            ds, mode=self._date_mode(),
            baseline=self.cfg.date_baseline or _dates.DEFAULT_BASELINE,
            first_study=self.cfg.date_first_study or _dates.DEFAULT_FIRST_STUDY,
            round_how=(self.cfg.date_round or "year").lower(),
            zero_times=self.cfg.date_zero_times, age_cap=self.cfg.age_cap,
            jitter_offset=self._jitter_offset, anchor_for=self._date_anchor)
        # Capture the pseudonym plan from ORIGINAL values too - the Basic
        # Profile empties PatientID/AccessionNumber/PatientName, so we must read
        # them before anything runs, then stamp the pseudonyms back in at the end.
        pseudo_plan = (self._compute_pseudonym_plan(ds)
                       if (self.cfg.pseudonymize and self._pseudonymizer
                           and self._pseudo_tags) else None)
        # Capture burned-in PHI values from the ORIGINAL metadata, before the
        # Basic Profile blanks them, so PHI-mode OCR can match against them.
        ocr_phi = None
        if self.cfg.ocr_enabled and self.cfg.ocr_mode == "phi":
            from . import phimatch
            ocr_phi = phimatch.build_phi(ds)
        # Structural sanitize: strip smuggled-payload carriers (icon images,
        # overlay/curve planes, encapsulated streams) before the attribute
        # profile runs. Independent of PHI de-id.
        if self.cfg.sanitize_enabled:
            self._apply_sanitize(ds)
        # Private tags the profile KEEPs survive the private-tag removal at
        # their exact tag (with their creator), restored straight after it.
        private_keeps = self._snapshot_private_keeps(ds)
        # Look the morph key up in the ORIGINAL values too - the Basic Profile
        # empties typical keys (PatientID, AccessionNumber) before morph runs.
        morph_row = self._morph_lookup(ds) if self.cfg.morph_tags else None
        if self.cfg.basic_profile:
            self._apply_basic_profile(ds)
        if self.cfg.morph_tags:
            self._apply_morph(ds, morph_row)
        if self.cfg.remove_private_tags and not self.cfg.basic_profile:
            ds.remove_private_tags()   # the Basic Profile already removes these
        self._restore_private_keeps(ds, private_keeps)
        self._apply_remove_groups(ds)
        self._apply_remove_tags(ds)
        # Structured profile rules (REMOVE/BLANK/REPLACE) always apply when set;
        # KEEP rules were already honoured inside the Basic Profile above.
        self._apply_custom_mods(ds)
        if self.cfg.anonymize_tags:
            self._apply_anon_rules(ds)
            self._remap_uids(ds)
        _dates.apply_plan(ds, date_plan)
        if pseudo_plan:
            self._apply_pseudonym_plan(ds, pseudo_plan)
        self._apply_pixel_blanking(ds)
        # Known-region blanking is a fast, deterministic first pass; OCR then
        # catches burned-in text no device-specific rule knows about.
        if self.cfg.pixel_regions_enabled:
            self._apply_known_regions(ds)
        if self.cfg.ocr_enabled:
            self._apply_ocr(ds, ocr_phi)
        if neutralize_preamble(ds):
            log.warning("Zeroed a non-empty DICOM preamble on a de-identified "
                        "object (possible PE/DICOM polyglot, CVE-2019-11687).")
        return ds

    def _apply_sanitize(self, ds: Dataset) -> None:
        """Strip smuggled-payload carriers and log value-free findings.

        The 128-byte preamble is zeroed unconditionally at the end of
        ``process()``; here we only report a non-zero one. Everything else
        (icon images, overlay/curve planes, encapsulated document streams) is
        stripped in place.
        """
        from . import sanitize
        if self._sanitize_cfg is None:
            self._sanitize_cfg = sanitize.SanitizeConfig(enabled=True)
        try:
            report = sanitize.sanitize_dataset(ds, self._sanitize_cfg)
        except Exception as exc:  # noqa: BLE001
            log.warning("Sanitize pass skipped: %s", exc)
            return
        if report.any_found:
            log.warning("Sanitize stripped/flagged on %s: %s",
                        getattr(ds, "SOPInstanceUID", "?"),
                        "; ".join(report.findings()))

    def _apply_known_regions(self, ds: Dataset) -> None:
        """Fast first pass: blank known burned-in-PHI rectangles (no OCR).

        Parses the configured CTP-style pixel script once (or the bundled starter
        library) and reuses the rules across the batch.
        """
        from . import pixelregions
        if self._region_rules is None:
            path = self.cfg.pixel_regions_script
            try:
                self._region_rules = (pixelregions.load_region_script(path)
                                      if path else pixelregions.default_rules())
            except OSError as exc:
                log.warning("Pixel-region script %r unreadable (%s); using the "
                            "bundled starter library.", path, exc)
                self._region_rules = pixelregions.default_rules()
        try:
            pixelregions.redact_known_regions(ds, self._region_rules)
        except Exception as exc:  # noqa: BLE001
            log.warning("Known-region pass skipped: %s", exc)

    def _apply_ocr(self, ds: Dataset, phi=None) -> None:
        """Redact burned-in pixel text (optional; no-op if OCR unavailable)."""
        from . import ocr
        try:
            ocr.redact_burned_in_text(
                ds, min_confidence=self.cfg.ocr_min_confidence,
                modalities=self.cfg.ocr_modalities,
                mode=self.cfg.ocr_mode or "all", phi=phi)
        except Exception as exc:  # noqa: BLE001
            log.warning("OCR redaction skipped: %s", exc)

    def _compute_pseudonym_plan(self, ds: Dataset) -> dict:
        """Read the original identifier values and resolve each to its stable
        pseudonym (assigning + persisting on first sight via the crosswalk)."""
        plan: dict = {}
        for kind, tag in self._pseudo_tags:
            if tag in ds:
                original = str(ds[tag].value or "").strip()
                if original:
                    ps = self._pseudonymizer.pseudonym_for(kind, original)
                    if ps:
                        plan[tag] = ps
        return plan

    def _apply_pseudonym_plan(self, ds: Dataset, plan: dict) -> None:
        for tag, ps in plan.items():
            if tag in ds:
                ds[tag].value = ps
            else:
                try:
                    ds.add_new(tag, _vr_for(tag), ps)
                except Exception:  # noqa: BLE001
                    pass

    # Dates/times retained under the "Retain Longitudinal Temporal Information"
    # option (study context) - NOT PatientBirthDate, which stays removed.
    _RETAIN_DATE_TAGS = (0x00080020, 0x00080021, 0x00080022, 0x00080023,
                         0x0008002A, 0x00080030, 0x00080031, 0x00080032,
                         0x00080033)

    def _apply_basic_profile(self, ds: Dataset) -> None:
        """Apply the DICOM PS3.15 Basic Application Confidentiality Profile.

        Uses the dicom-anonymizer PS3.15 action tables; UIDs are replaced
        consistently across the batch (same source UID -> same new UID). A lock
        guards the library's process-global UID map for parallel safety.
        NOTE: this is an *attribute* profile - it does not remove burned-in
        pixel text; use the Remove-Image options / OCR redaction for that.
        """
        from dicomanonymizer import anonymize_dataset
        from dicomanonymizer.simpledicomanonymizer import (keep as _keep,
                                                           delete as _delete)

        extra: dict = {}
        # The bare Basic Profile leaves institution identity to an option; for
        # safe trial sharing, remove site identifiers by default.
        for t in (0x00080080, 0x00080081, 0x00080082, 0x00081010, 0x00081040):
            extra[(t >> 16, t & 0xFFFF)] = _delete
        if self._date_mode() == "keep":
            for t in self._RETAIN_DATE_TAGS:
                extra[(t >> 16, t & 0xFFFF)] = _keep
        # Profile KEEP rules: exempt these tags from the Basic Profile.
        # (Private KEEPs are restored by _restore_private_keeps at their exact
        # tag; the library would re-create them in a new private block.)
        for tag in self._keep_tags:
            if not tag.is_private:
                extra[(tag.group, tag.element)] = _keep
        with _ANON_LOCK:
            if self._anon_uids is None:
                anonymize_dataset(ds, extra_anonymization_rules=extra,
                                  delete_private_tags=True)
            else:
                from dicomanonymizer import simpledicomanonymizer as _sda
                shared = _sda.dictionary
                _sda.dictionary = self._anon_uids
                try:
                    anonymize_dataset(ds, extra_anonymization_rules=extra,
                                      delete_private_tags=True)
                finally:
                    _sda.dictionary = shared
        # PS3.15 de-identification markers.
        ds.PatientIdentityRemoved = "YES"
        ds.DeidentificationMethod = "PS3.15 Basic Conf. Profile (De-ID)"
        code = Dataset()
        code.CodeValue = "113100"
        code.CodingSchemeDesignator = "DCM"
        code.CodeMeaning = "Basic Application Confidentiality Profile"
        ds.DeidentificationMethodCodeSequence = [code]
        fm = getattr(ds, "file_meta", None)
        if fm is not None and "SOPInstanceUID" in ds:
            fm.MediaStorageSOPInstanceUID = ds.SOPInstanceUID

    def _apply_remove_groups(self, ds: Dataset) -> None:
        for grp in self.cfg.remove_groups:
            try:
                g = int(grp, 16)
            except ValueError:
                continue
            for elem in list(ds):
                if elem.tag.group == g:
                    del ds[elem.tag]

    def _apply_remove_tags(self, ds: Dataset) -> None:
        for t in self.cfg.remove_tags:
            try:
                tag = _parse_tag(t)
            except ValueError:
                continue
            if tag in ds:
                del ds[tag]

    def _snapshot_private_keeps(self, ds: Dataset) -> list:
        """Top-level private elements a KEEP rule names (plus their private
        creator element), copied before any removal step runs."""
        import copy
        keeps = [t for t in self._keep_tags if t.is_private]
        if not keeps or self.cfg.strip_all_private or not (
                self.cfg.basic_profile or self.cfg.remove_private_tags):
            return []
        snap = []
        for tag in keeps:
            if tag not in ds:
                continue
            creator = Tag(tag.group, tag.element >> 8)
            snap.append((copy.deepcopy(ds[creator]) if creator in ds else None,
                         copy.deepcopy(ds[tag])))
        return snap

    @staticmethod
    def _restore_private_keeps(ds: Dataset, snap: list) -> None:
        for creator, elem in snap:
            if creator is not None and creator.tag not in ds:
                ds[creator.tag] = creator
            if elem.tag not in ds:
                ds[elem.tag] = elem

    @staticmethod
    def _iter_datasets(ds: Dataset):
        """``ds`` and every dataset nested in its sequences."""
        yield ds
        for elem in ds:
            if elem.VR == "SQ":
                for item in elem.value or []:
                    yield from Processor._iter_datasets(item)

    def _apply_custom_mods(self, ds: Dataset) -> None:
        """Apply profile REMOVE/BLANK/REPLACE rules (KEEP handled earlier).

        A rule applies wherever its tag occurs - at the top level and inside
        sequences (e.g. a name repeated in Request Attributes). REPLACE also
        adds the tag at the top level when it is absent there;
        REPLACE_IF_PRESENT never adds it."""
        for tag, action, value in self._custom_mods:
            for sub in list(self._iter_datasets(ds)):
                if sub is ds or tag not in sub:
                    continue
                if action == "REMOVE":
                    del sub[tag]
                elif action == "BLANK":
                    sub[tag].value = ""
                elif action in ("REPLACE", "REPLACE_IF_PRESENT"):
                    sub[tag].value = value
            if action == "REMOVE":
                if tag in ds:
                    del ds[tag]
            elif action == "BLANK":
                if tag in ds:
                    ds[tag].value = ""
            elif action == "REPLACE_IF_PRESENT":
                if tag in ds:
                    ds[tag].value = value
            elif action == "REPLACE":
                if tag in ds:
                    ds[tag].value = value
                else:
                    try:
                        ds.add_new(tag, _vr_for(tag), value)
                    except Exception:  # noqa: BLE001 - unknown VR / bad value
                        pass

    def _apply_anon_rules(self, ds: Dataset) -> None:
        for tag, option in self._anon_rules:
            if tag not in ds:
                continue
            if option.upper() == "REMOVE":
                del ds[tag]
            elif option.upper() == "BLANK":
                ds[tag].value = ""
            else:
                ds[tag].value = option

    def _date_mode(self) -> str:
        """Effective date mode, honoring the legacy retain/calculated flags."""
        m = (self.cfg.date_mode or "").lower()
        if m in DATE_MODES:
            return m
        if self.cfg.calculated_dates:
            return "baseline"
        if self.cfg.retain_dates:
            return "keep"
        return "remove"

    def _jitter_offset(self, ds: Dataset) -> int:
        """A stable per-patient shift in [-N, +N] days (same across runs);
        in whole weeks when ``date_jitter_weeks`` (keeps the day of week)."""
        n = max(0, int(self.cfg.date_jitter_days or 0))
        pid = str(getattr(ds, "PatientID", "") or "")
        h = int(hashlib.sha256(
            f"{self.cfg.date_jitter_salt}|{pid}".encode()).hexdigest(), 16)
        if self.cfg.date_jitter_weeks:
            k = n // 7
            return 7 * ((h % (2 * k + 1)) - k) if k else 0
        if n == 0:
            return 0
        return (h % (2 * n + 1)) - n

    def _date_anchor(self, pid: str, candidate: date) -> date:
        """The patient's remembered first-study date ("day 0" anchor): the
        first one seen sticks, persisted in the pseudonym index when there is
        one so later runs line up."""
        fn = getattr(self._pseudonymizer, "date_anchor_for", None)
        if fn is not None:
            got = fn(pid, candidate)
            if got:
                return got
        with self._uid_lock:
            return self._anchors.setdefault(pid, candidate)

    def seed_date_anchors(self, earliest: dict) -> None:
        """Pre-seed day-0 anchors with each patient's EARLIEST study date in a
        batch (from a header pre-scan), so day 0 is the first study, not just
        the first one processed. Existing anchors are never moved."""
        for pid, d in (earliest or {}).items():
            if pid and d:
                self._date_anchor(pid, d)

    def _remap(self, uid: str) -> str:
        # With a pseudonymizer, persist UID mappings in the crosswalk so the
        # same source UID maps to the same new UID across runs, not just within
        # this batch. Otherwise keep the in-memory per-batch map.
        if self._pseudonymizer is not None:
            mapped = self._pseudonymizer.uid_for(uid)
            if mapped:
                return mapped
        # Locked: parallel de-identify workers share one Processor so that the
        # same source UID always maps to the same new UID within a study.
        with self._uid_lock:
            if uid not in self._uid_map:
                self._uid_map[uid] = generate_uid()
            return self._uid_map[uid]

    def _remap_uids(self, ds: Dataset) -> None:
        for attr in ("StudyInstanceUID", "SeriesInstanceUID", "SOPInstanceUID"):
            if getattr(ds, attr, None):
                setattr(ds, attr, self._remap(str(getattr(ds, attr))))
        if getattr(ds, "file_meta", None) is not None:
            if getattr(ds.file_meta, "MediaStorageSOPInstanceUID", None):
                ds.file_meta.MediaStorageSOPInstanceUID = ds.SOPInstanceUID

    def _morph_lookup(self, ds: Dataset):
        """The crosswalk row for ``ds``'s key value, or None."""
        if not self._morph_format or not self._morph_table:
            return None
        search_tag = self._morph_format[0]
        if search_tag not in ds:
            return None
        return self._morph_table.get(str(ds[search_tag].value).strip())

    def _apply_morph(self, ds: Dataset, row=None) -> None:
        if row is None:
            row = self._morph_lookup(ds)
        if not row:
            return
        # format[i] (i>=1) receives row[i]
        for i, tag in enumerate(self._morph_format):
            if i == 0:
                continue
            if i < len(row):
                if tag in ds:
                    ds[tag].value = row[i]
                else:
                    ds.add_new(tag, _vr_for(tag), row[i])

    def _apply_pixel_blanking(self, ds: Dataset) -> None:
        top = self.cfg.remove_image_top
        left = self.cfg.remove_image_left
        if top <= 0 and left <= 0:
            return
        modality = str(getattr(ds, "Modality", "")).upper()
        do_top = top > 0 and (not self.cfg.remove_image_top_modality
                              or modality in
                              [m.upper() for m in
                               self.cfg.remove_image_top_modality])
        do_left = left > 0 and (not self.cfg.remove_image_left_modality
                                or modality in
                                [m.upper() for m in
                                 self.cfg.remove_image_left_modality])
        if not (do_top or do_left):
            return
        try:
            ts = ds.file_meta.TransferSyntaxUID
            if ts.is_compressed:
                log.warning("Cannot blank pixels of compressed image %s",
                            getattr(ds, "SOPInstanceUID", "?"))
                return
            arr = ds.pixel_array
        except Exception as exc:  # noqa: BLE001
            log.warning("Pixel blanking skipped: %s", exc)
            return

        rows = arr.shape[-2] if arr.ndim >= 2 else 0
        cols = arr.shape[-1] if arr.ndim >= 2 else 0
        # handle multi-sample last axis
        if arr.ndim == 3 and arr.shape[-1] in (3, 4):
            rows, cols = arr.shape[0], arr.shape[1]

        if do_top and rows:
            n = max(1, int(rows * top / 100))
            arr[..., :n, :] = 0
        if do_left and cols:
            n = max(1, int(cols * left / 100))
            arr[..., :, :n] = 0
        ds.PixelData = arr.tobytes()
