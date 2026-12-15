"""Pre-run checks: one place that decides whether a profile may run, and what
the user should be warned about first.

Every workflow (De-ID a Copy, De-ID in Place, Q/R De-ID, Receive & De-ID) calls
:func:`check` before it starts, and the GUI shows the result the same way
(``gui/runpanel.confirm_preflight``). A *refusal* stops the run; *warnings*
need the user's go-ahead. No Tk here, so the rules are unit-tested.

Messages never contain tag values or paths (no PHI); counts only.
"""

from __future__ import annotations

from dataclasses import dataclass, field

DEID, ONDISK, QRDEID, QUEUE = "deid", "ondisk", "qrdeid", "queue"
WORKFLOWS = (DEID, ONDISK, QRDEID, QUEUE)

_LABEL = {DEID: "De-ID a Copy", ONDISK: "De-ID in Place", QRDEID: "Q/R De-ID",
          QUEUE: "Receive & De-ID"}

# Issue keys (stable: views and tests match on them).
NO_CHANGE = "no_change"            # refusal outside Q/R; warning inside
DEID_OFF = "deid_off"              # nothing would be de-identified
PATIENTS_MERGED = "patients_merged"
NAMING = "naming"                  # Q/R naming schema missing / invalid
OCR_MISSING = "ocr_missing"        # OCR redaction on, no OCR engine found

# Workflows that apply the profile's pixel steps (De-ID in Place and Q/R De-ID
# are tags-only by design).
PIXEL_WORKFLOWS = (DEID, QUEUE)


@dataclass
class Issue:
    key: str
    title: str
    message: str
    # Optional action the view can offer (e.g. "separate", "naming").
    fix: str = ""


@dataclass
class Preflight:
    refusal: Issue | None = None
    warnings: list = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """True when the run may start without asking anything."""
        return self.refusal is None and not self.warnings

    def has(self, key: str) -> bool:
        return any(i.key == key for i in self.issues())

    def issues(self) -> list:
        return ([self.refusal] if self.refusal else []) + list(self.warnings)


def deidentifies(project) -> bool:
    """False when the profile would change no identifying tag (Basic Profile
    off, no tag rules, no crosswalk morph) - or is the no-change profile."""
    if getattr(project, "no_change", False):
        return False
    return bool(project.basic_profile or project.rules
                or project.morph_enabled)


def _ocr_available() -> bool:
    from .engine import ocr
    return ocr.available()


def check(project, workflow: str, *, scan=None,
          ocr_available=None) -> Preflight:
    """What stands between ``project`` and a ``workflow`` run.

    ``scan`` is an optional :class:`engine.scan.ScanResult` header preview
    (De-ID a Copy) used for the patient-separation warning.
    ``ocr_available`` overrides the OCR-engine lookup (tests).
    """
    if workflow not in WORKFLOWS:
        raise ValueError(f"unknown workflow: {workflow}")
    pf = Preflight()

    # -- the no-change profile: Q/R only, and always a conscious choice ------
    if getattr(project, "no_change", False):
        if workflow != QRDEID:
            pf.refusal = Issue(
                NO_CHANGE, "No-change profile",
                f"“{project.name}” copies studies without de-identifying "
                f"them and can only be used in Q/R De-ID. Pick another "
                f"profile for {_LABEL[workflow]}.")
            return pf
        pf.warnings.append(Issue(
            NO_CHANGE, "No change — original data",
            f"“{project.name}” retrieves each study and copies it to the "
            "output folder EXACTLY as the archive sends it: nothing is "
            "de-identified, so the files keep every original identifier "
            "(name, MRN, accession, dates, burned-in text).\n\nTreat the "
            "output as PHI."))
        return pf                      # no naming / de-id checks apply

    # -- Q/R De-ID needs a usable naming schema ---------------------------------
    if workflow == QRDEID:
        from .engine import naming as nm
        schema = nm.NamingSchema.from_dict(project.naming)
        if not project.naming:
            pf.refusal = Issue(NAMING, "Naming schema",
                               "Set up the naming schema first.", fix=NAMING)
            return pf
        problems = schema.problems()
        if problems:
            pf.refusal = Issue(NAMING, "Naming schema",
                               "Fix the naming schema first:\n\n"
                               + "\n".join(problems), fix=NAMING)
            return pf

    # -- the profile would not de-identify -----------------------------------
    if not deidentifies(project):
        if workflow == ONDISK:
            what = ("Files would be rewritten in place but NOT "
                    "de-identified.")
        elif workflow == QRDEID:
            what = ("Only the naming schema's IDs (MRN, name, accession) "
                    "would change; every other identifier is kept.")
        else:
            what = "Files would be written through unchanged."
        pf.warnings.append(Issue(
            DEID_OFF, "De-identification is OFF",
            f"“{project.name}” has the DICOM Basic Profile OFF and no tag "
            f"rules. {what}"))

    # -- OCR redaction asked for, but no engine to run it ---------------------
    # Without this the OCR step finds no text and images go out unredacted.
    if (workflow in PIXEL_WORKFLOWS and getattr(project, "ocr_enabled", False)
            and not (ocr_available or _ocr_available)()):
        regions = getattr(project, "pixel_regions_enabled", False)
        still = ("Known-region blanking still runs, but text outside those "
                 "regions is NOT removed." if regions else
                 "Burned-in text will NOT be removed from the images.")
        pf.warnings.append(Issue(
            OCR_MISSING, "OCR engine not found",
            f"“{project.name}” has OCR redaction on, but no OCR engine "
            f"(Tesseract) was found on this computer. {still}\n\nContinue "
            "with tags only, or cancel and install / repair the OCR engine."))

    # -- several patients collapsing into one blank identity ------------------
    if scan is not None:
        from .engine import scan as scanmod
        level, msg = scanmod.patient_separation(project, scan)
        if level == "warn":
            hint = ("Use “Keep patients separate” to give each patient a "
                    "stable ID instead." if workflow == DEID else
                    "Turn on pseudonyms in Rules to give each patient a "
                    "stable ID instead.")
            pf.warnings.append(Issue(PATIENTS_MERGED,
                                     "Patients would be merged",
                                     f"{msg}\n\n{hint}", fix="separate"))
    return pf
