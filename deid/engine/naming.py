"""Naming schema for the Query → De-ID → Send workflow.

The new PatientID (MRN), AccessionNumber and PatientName are built from
templates such as ``{TRIAL_NAME}_{TRIAL_NUMBER}_{SUBJECT_ID}``. The IDs behind
the tokens are assigned once and remembered in the local pseudonym index (PHI:
original MRN / accession → subject / study ID), so a later run over new rows of
the same master list continues the numbering and a patient keeps their ID.

* **Subject ID**: sequential in row order, or taken from a master-list column.
  With patient *linkage kept* a subject is one original MRN, so all of a
  patient's studies share the new MRN; with linkage *broken* every study is a
  new subject.
* **Study ID**: sequential per subject (1, 2, … for each patient), sequential
  across all studies, or taken from a column.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass

TOKENS = ("TRIAL_NAME", "TRIAL_NUMBER", "SUBJECT_ID", "STUDY_ID", "NEW_MRN")
_TOKEN_RE = re.compile(r"\{([A-Z_]+)\}")

SUBJECT_KIND = "Subject ID"
STUDY_KIND = "Study ID"

LINK_KEEP, LINK_BREAK = "keep", "break"
SRC_SEQUENTIAL, SRC_COLUMN = "sequential", "column"
STUDY_PER_SUBJECT, STUDY_GLOBAL = "per_subject", "global"
NAME_SAME_AS_MRN, NAME_TEMPLATE = "mrn", "template"

# DICOM value limits (VR max lengths) for the stamped tags.
MAX_LEN = {"PatientID": 64, "AccessionNumber": 16, "PatientName": 64}


class NamingError(ValueError):
    """The schema can't produce an identifier (bad template, missing data)."""


@dataclass
class NamingSchema:
    mrn_template: str = "{TRIAL_NAME}_{SUBJECT_ID}"
    accession_template: str = "{TRIAL_NAME}_{SUBJECT_ID}_{STUDY_ID}"
    name_mode: str = NAME_SAME_AS_MRN
    name_template: str = "{TRIAL_NAME}^{SUBJECT_ID}"
    trial_name: str = ""
    trial_number: str = ""
    linkage: str = LINK_KEEP
    subject_source: str = SRC_SEQUENTIAL
    study_source: str = STUDY_PER_SUBJECT
    subject_pad: int = 3
    study_pad: int = 2

    # -- (de)serialization ----------------------------------------------
    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict | None) -> "NamingSchema":
        d = d or {}
        kw = {k: d[k] for k in cls.__dataclass_fields__ if k in d}
        return cls(**kw)

    # -- introspection ---------------------------------------------------
    def templates(self) -> dict:
        t = {"PatientID": self.mrn_template,
             "AccessionNumber": self.accession_template}
        if self.name_mode == NAME_TEMPLATE:
            t["PatientName"] = self.name_template
        return t

    def tokens_used(self) -> set:
        used = set()
        for tpl in self.templates().values():
            used.update(_TOKEN_RE.findall(tpl or ""))
        return used

    def needs_trial_name(self) -> bool:
        return "TRIAL_NAME" in self.tokens_used()

    def needs_trial_number(self) -> bool:
        return "TRIAL_NUMBER" in self.tokens_used()

    def problems(self) -> list[str]:
        """Blocking schema errors (empty list = usable)."""
        out = []
        for tag, tpl in self.templates().items():
            if not (tpl or "").strip():
                out.append(f"The {_LABEL[tag]} template is empty.")
                continue
            for tok in _TOKEN_RE.findall(tpl):
                if tok not in TOKENS:
                    out.append(f"Unknown token {{{tok}}} in the "
                               f"{_LABEL[tag]} template.")
            if "\\" in tpl:
                out.append(f"The {_LABEL[tag]} template contains '\\', "
                           "which DICOM does not allow.")
        if "{NEW_MRN}" in (self.mrn_template or ""):
            out.append("The MRN template can't use {NEW_MRN}.")
        if self.needs_trial_name() and not self.trial_name.strip():
            out.append("Enter the trial name.")
        if self.needs_trial_number() and not self.trial_number.strip():
            out.append("Enter the trial number.")
        acc = self.accession_template or ""
        if "{STUDY_ID}" not in acc:
            out.append("The accession template needs {STUDY_ID} so each "
                       "study gets its own accession.")
        elif (self.study_source == STUDY_PER_SUBJECT
              and "{SUBJECT_ID}" not in acc and "{NEW_MRN}" not in acc):
            out.append("Per-subject study numbers repeat across patients: "
                       "add {SUBJECT_ID} to the accession template.")
        return out

    def warnings(self) -> list[str]:
        """Non-blocking advice, e.g. values that may exceed DICOM limits."""
        out = []
        if self.linkage == LINK_KEEP and "{STUDY_ID}" in self.mrn_template:
            out.append("The MRN contains {STUDY_ID}, so each study gets its "
                       "own MRN even though patient linkage is kept.")
        sample = self.example()
        for tag, value in sample.items():
            if len(value) > MAX_LEN[tag]:
                out.append(f"Example {_LABEL[tag]} '{value}' is longer than "
                           f"DICOM allows ({MAX_LEN[tag]}).")
        return out

    # -- rendering -------------------------------------------------------
    def format_subject(self, n: int) -> str:
        return _pad(n, self.subject_pad)

    def format_study(self, n: int) -> str:
        return _pad(n, self.study_pad)

    def render(self, subject_id: str, study_id: str) -> dict:
        """``{"PatientID", "AccessionNumber", "PatientName"}`` for one study."""
        values = {"TRIAL_NAME": self.trial_name.strip(),
                  "TRIAL_NUMBER": self.trial_number.strip(),
                  "SUBJECT_ID": subject_id, "STUDY_ID": study_id}
        mrn = _fill(self.mrn_template, values)
        values["NEW_MRN"] = mrn
        acc = _fill(self.accession_template, values)
        name = (mrn if self.name_mode != NAME_TEMPLATE
                else _fill(self.name_template, values))
        return {"PatientID": mrn, "AccessionNumber": acc, "PatientName": name}

    def example(self) -> dict:
        return self.render(self.format_subject(1), self.format_study(1))


_LABEL = {"PatientID": "MRN", "AccessionNumber": "accession",
          "PatientName": "patient name"}


def _pad(n: int, width) -> str:
    width = int(width or 0)
    return f"{n:0{width}d}" if width > 0 else str(n)


def _fill(template: str, values: dict) -> str:
    def sub(m):
        if m.group(1) not in values:
            raise NamingError(f"Unknown token {{{m.group(1)}}}")
        return values[m.group(1)]
    return _TOKEN_RE.sub(sub, template or "").strip()


@dataclass
class Assignment:
    subject_id: str = ""
    study_id: str = ""
    patient_id: str = ""
    accession: str = ""
    patient_name: str = ""
    problem: str = ""          # non-empty: the row must not be processed
    warning: str = ""          # processed, but flagged for review

    @property
    def ok(self) -> bool:
        return not self.problem


class NamingAssigner:
    """Assigns and remembers subject / study IDs for one project."""

    def __init__(self, index, project: str, schema: NamingSchema):
        self.index = index
        self.project = project
        self.schema = schema

    def subject_key(self, mrn: str, study_key: str) -> str:
        if self.schema.linkage == LINK_BREAK:
            return f"study:{study_key}"
        return f"mrn:{mrn}" if mrn else f"study:{study_key}"

    def subject_id(self, mrn: str, study_key: str,
                   predefined: str = "") -> tuple[str, str]:
        if self.schema.subject_source != SRC_COLUMN:
            predefined = ""
        elif not (predefined or "").strip():
            existing = self.index.lookup(self.project, SUBJECT_KIND,
                                         self.subject_key(mrn, study_key))
            if existing:
                return existing, ""
            return "", "the Subject ID column is empty"
        return self.index.assign_id(
            self.project, SUBJECT_KIND, self.subject_key(mrn, study_key),
            predefined=predefined, fmt=self.schema.format_subject)

    def study_id(self, subject_id: str, study_key: str,
                 predefined: str = "") -> tuple[str, str]:
        src = self.schema.study_source
        scope = f"{subject_id}|"
        original = scope + study_key
        if src == STUDY_GLOBAL:
            return self.index.assign_id(
                self.project, STUDY_KIND, original,
                fmt=self.schema.format_study, counter=f"{STUDY_KIND}/*")
        if src == SRC_COLUMN:
            if not (predefined or "").strip():
                existing = self.index.lookup(self.project, STUDY_KIND,
                                             original)
                if existing:
                    return existing, ""
                return "", "the Study ID column is empty"
            return self.index.assign_id(self.project, STUDY_KIND, original,
                                        predefined=predefined, scope=scope)
        return self.index.assign_id(
            self.project, STUDY_KIND, original, fmt=self.schema.format_study,
            counter=f"{STUDY_KIND}/{subject_id}", scope=scope)

    def assign(self, mrn: str, study_key: str, *, subject: str = "",
               study: str = "") -> Assignment:
        """IDs + rendered values for one study. ``mrn`` is the original
        PatientID (from the file or the archive); ``study_key`` identifies
        the study (accession, plus the Study UID when one accession maps to
        several studies)."""
        out = Assignment()
        sid, prob = self.subject_id(mrn, study_key, subject)
        if not sid:
            out.problem = prob
            return out
        out.subject_id, out.warning = sid, prob
        stid, prob = self.study_id(sid, study_key, study)
        if not stid:
            out.problem = prob
            return out
        out.study_id = stid
        if prob:
            out.warning = "; ".join(p for p in (out.warning, prob) if p)
        try:
            vals = self.schema.render(sid, stid)
        except NamingError as exc:
            out.problem = str(exc)
            return out
        out.patient_id = vals["PatientID"]
        out.accession = vals["AccessionNumber"]
        out.patient_name = vals["PatientName"]
        long = [t for t, v in vals.items() if len(v) > MAX_LEN[t]]
        if long:
            out.problem = ("too long for DICOM: "
                           + ", ".join(_LABEL[t] for t in long))
        return out
