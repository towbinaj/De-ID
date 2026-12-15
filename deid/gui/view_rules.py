"""Rules view: edit the active project's de-identification recipe.

Standards-based flags (PS3.15 Basic Profile, retain/shift dates, remove private),
coarse remove-groups/tags, pixel blanking, and a table of per-tag rules
(Remove / Blank / Replace / Keep). Object-drop rules, pseudonyms, and OCR get
their own sub-sections in later phases. Press Save to persist to the project.
"""

from __future__ import annotations

from tkinter import filedialog, messagebox

import customtkinter as ctk

from ..engine import anon_profiles as ap
from ..engine import objectrules as orl
from ..project import Project
from .base import View
from .theme import MUTED
from .widgets import PAD, section


def _fmt_tag(hex8: str) -> str:
    h = (hex8 or "").strip().replace(",", "")
    return f"{h[:4]},{h[4:8]}" if len(h) >= 8 else hex8


# OCR redaction-mode dropdown labels <-> stored values.
_OCR_MODE_LABELS = {
    "Redact all detected text": "all",
    "Redact only PHI (match metadata)": "phi",
}
_OCR_MODE_FOR = {v: k for k, v in _OCR_MODE_LABELS.items()}


class _RuleRow:
    def __init__(self, master, rule: ap.AnonRule, on_delete):
        self.frame = ctk.CTkFrame(master, fg_color="transparent")
        self.frame.grid_columnconfigure(1, weight=1)
        self.frame.grid_columnconfigure(3, weight=1)
        self.tag = ctk.CTkEntry(self.frame, width=90,
                                placeholder_text="gggg,eeee")
        self.tag.insert(0, _fmt_tag(rule.tag))
        self.tag.grid(row=0, column=0, padx=2, pady=2)
        self.kw = ctk.CTkLabel(self.frame, text="", width=170, anchor="w",
                               text_color=MUTED)
        self.kw.grid(row=0, column=1, padx=2, sticky="w")
        self.action = ctk.CTkOptionMenu(
            self.frame, values=[ap.ACTION_LABELS[a] for a in ap.ACTIONS],
            width=160, dynamic_resizing=False,
            command=lambda _v: self._sync())
        self.action.set(ap.ACTION_LABELS.get(rule.action, "Remove"))
        self.action.grid(row=0, column=2, padx=2)
        self.value = ctk.CTkEntry(self.frame,
                                  placeholder_text="replacement value")
        self.value.insert(0, rule.value)
        self.value.grid(row=0, column=3, padx=2, sticky="ew")
        ctk.CTkButton(self.frame, text="X", width=28, fg_color="#a33",
                      hover_color="#c44",
                      command=lambda: on_delete(self)).grid(row=0, column=4,
                                                            padx=2)
        self.tag.bind("<KeyRelease>", lambda _e: self._sync())
        self._sync()

    def _sync(self) -> None:
        self.kw.configure(text=ap.keyword_for(self.tag.get()) or "(unknown tag)")
        self.value.configure(state="normal" if self._action()
                             in ap.REPLACE_ACTIONS else "disabled")

    def _action(self) -> str:
        label = self.action.get()
        return next((a for a, t in ap.ACTION_LABELS.items() if t == label),
                    "REMOVE")

    def to_rule(self) -> ap.AnonRule | None:
        tag = self.tag.get().strip().replace(",", "").upper()
        if len(tag) != 8:
            return None
        return ap.AnonRule(tag=tag, action=self._action(),
                           value=self.value.get())

    def destroy(self) -> None:
        self.frame.destroy()


# Custom object rules: the "category" op is internal (object types).
_CUSTOM_OPS = [o for o in orl.OPS if o != "category"]
_RULE_ACTIONS = {"delete": "drop", "quarantine": "quarantine"}
_RULE_LABELS = {v: k for k, v in _RULE_ACTIONS.items()}


class _DropRuleRow:
    """One custom object rule: tag · op · value · action · scope."""

    def __init__(self, master, rule: orl.DropRule, on_delete):
        self.frame = ctk.CTkFrame(master, fg_color="transparent")
        self.frame.grid_columnconfigure(2, weight=1)
        self.tag = ctk.CTkEntry(self.frame, width=130,
                                placeholder_text="tag/keyword")
        self.tag.insert(0, rule.tag)
        self.tag.grid(row=0, column=0, padx=2, pady=2)
        self.op = ctk.CTkOptionMenu(self.frame, values=_CUSTOM_OPS, width=100)
        self.op.set(rule.op if rule.op in _CUSTOM_OPS else "equals")
        self.op.grid(row=0, column=1, padx=2)
        self.value = ctk.CTkEntry(self.frame, placeholder_text="value / regex")
        self.value.insert(0, rule.value)
        self.value.grid(row=0, column=2, padx=2, sticky="ew")
        self.action = ctk.CTkOptionMenu(self.frame, values=list(_RULE_ACTIONS),
                                        width=104)
        self.action.set(_RULE_LABELS.get(rule.action, "delete"))
        self.action.grid(row=0, column=3, padx=2)
        self.scope = ctk.CTkOptionMenu(self.frame, values=orl.SCOPES, width=92)
        self.scope.set(rule.scope if rule.scope in orl.SCOPES else "instance")
        self.scope.grid(row=0, column=4, padx=2)
        ctk.CTkButton(self.frame, text="X", width=28, fg_color="#a33",
                      hover_color="#c44",
                      command=lambda: on_delete(self)).grid(row=0, column=5,
                                                            padx=2)

    def to_rule(self) -> orl.DropRule | None:
        tag = self.tag.get().strip()
        if not tag:
            return None
        return orl.DropRule(tag=tag, op=self.op.get(),
                            value=self.value.get(),
                            action=_RULE_ACTIONS.get(self.action.get(), "drop"),
                            scope=self.scope.get())

    def destroy(self) -> None:
        self.frame.destroy()


# Date-mode dropdown labels -> engine mode.
_DATE_LABELS = {
    "Replace with dummy date (00010101)": "remove",
    "Keep real dates": "keep",
    "Fixed date of birth for all patients": "baseline",
    "Day 0 = each patient's first study": "first_study",
    "Random shift per patient (jitter)": "jitter",
    "Reduce precision (round)": "round",
}
_DATE_LABEL_FOR = {mode: label for label, mode in _DATE_LABELS.items()}

_CUSTOM = "Custom…"
_OBJ_ACTIONS = {"Keep": "keep", "Delete": "drop", "Quarantine": "quarantine"}
_OBJ_LABELS = {v: k for k, v in _OBJ_ACTIONS.items()}

_DOB_PRESETS = {"01/01/1900 (recommended)": "19000101",
                "01/01/2000": "20000101"}
_DAY0_PRESETS = {"01/01/2000": "20000101", "01/01/1900": "19000101"}
_JITTER_PRESETS = {"± 30 days": 30, "± 90 days": 90, "± 365 days": 365}

_DATE_HINTS = {
    "remove": ("Every date becomes the placeholder 00010101 (01/01/0001) and "
               "every time 00:00:00. Valid DICOM, but ages and intervals "
               "are lost."),
    "keep": "Real dates are kept (study / series / acquisition / content).",
    "baseline": "Every patient's date of birth becomes this date; all of their "
                "other dates move by the same amount, so age and the time "
                "between studies stay exact.",
    "first_study": "Each patient's first study lands on day 0; later studies "
                   "keep their real gap from it, and date of birth moves with "
                   "them (age stays exact).",
    "jitter": "Each patient's dates all move by the same random amount "
              "(stable across runs); age and intervals stay exact.",
    "round": "Dates are cut back to the first of the year or month.",
}


def _us(yyyymmdd: str) -> str:
    s = str(yyyymmdd or "")
    return f"{s[4:6]}/{s[6:8]}/{s[:4]}" if len(s) == 8 and s.isdigit() else s


def parse_user_date(text: str) -> str | None:
    """MM/DD/YYYY (or YYYYMMDD / YYYY-MM-DD) -> 'YYYYMMDD', or None."""
    from datetime import date
    t = (text or "").strip()
    try:
        if "/" in t:
            m, d, y = (int(x) for x in t.split("/"))
        elif "-" in t:
            y, m, d = (int(x) for x in t.split("-"))
        elif len(t) == 8 and t.isdigit():
            y, m, d = int(t[:4]), int(t[4:6]), int(t[6:8])
        else:
            return None
        return date(y, m, d).strftime("%Y%m%d")
    except ValueError:
        return None


def _preset_label(presets: dict, value) -> str:
    for label, v in presets.items():
        if v == value:
            return label
    return _CUSTOM


class RulesView(View):
    key = "rules"
    title = "Rules"
    description = ("Pick a profile, edit what it does to each object, then "
                   "press Save.")

    def build(self) -> None:
        self.body.grid_rowconfigure(1, weight=1)
        self.body.grid_columnconfigure(0, weight=1)

        # Inside the Profiles screen the host picks / manages the profile;
        # standalone (not used by the app today) the view has its own picker.
        self.proj_menu = None
        if not self.embedded:
            top = ctk.CTkFrame(self.body, fg_color="transparent")
            top.grid(row=0, column=0, sticky="ew", padx=PAD, pady=(PAD, 0))
            ctk.CTkLabel(top, text="Editing profile:",
                         font=ctk.CTkFont(size=14, weight="bold")).pack(
                side="left")
            self.proj_menu = ctk.CTkOptionMenu(
                top, values=self.app.projects.names()
                or [self.app.active_project.name],
                command=self._pick_project, width=210, dynamic_resizing=False)
            self.proj_menu.pack(side="left", padx=PAD)
            ctk.CTkButton(top, text="Test on a sample", width=150,
                          command=self._open_builder).pack(side="left")

        self.form = ctk.CTkScrollableFrame(self.body)
        self.form.grid(row=1, column=0, sticky="nsew", padx=PAD, pady=PAD)
        self.form.grid_columnconfigure(1, weight=1)

        bottom = ctk.CTkFrame(self.body, fg_color="transparent")
        bottom.grid(row=2, column=0, sticky="ew", padx=PAD, pady=(0, PAD))
        ctk.CTkButton(bottom, text="Save", width=120, command=self._save).pack(
            side="left")
        self.saved_lbl = ctk.CTkLabel(bottom, text="", text_color=MUTED)
        self.saved_lbl.pack(side="left", padx=PAD)
        ctk.CTkButton(bottom, text="Test on a sample ▸", width=160,
                      fg_color="gray40", hover_color="gray30",
                      command=self._open_builder).pack(side="right")

        self._rows: list[_RuleRow] = []
        self._baseline: dict | None = None
        self._build_form()
        self._load(self.app.active_project)

    # -- form scaffolding ------------------------------------------------
    def _build_form(self) -> None:
        f = self.form
        r = 0

        def place(widget, label="", span_full=False):
            nonlocal r
            if span_full:
                widget.grid(row=r, column=0, columnspan=2, sticky="ew",
                            padx=PAD, pady=3)
            else:
                ctk.CTkLabel(f, text=label, anchor="w", width=170).grid(
                    row=r, column=0, sticky="w", padx=PAD, pady=3)
                widget.grid(row=r, column=1, sticky="ew", padx=PAD, pady=3)
            r += 1
            return widget

        section(f, "Standard de-identification").grid(
            row=r, column=0, columnspan=2, sticky="w", padx=PAD, pady=(4, 2))
        r += 1

        basicbar = ctk.CTkFrame(f, fg_color="transparent")
        self.basic = ctk.CTkCheckBox(
            basicbar, text="DICOM PS3.15 Basic Confidentiality Profile "
            "(recommended)")
        self.basic.pack(side="left")
        ctk.CTkButton(basicbar, text="What's in Basic?", width=120,
                      command=self._explain_basic).pack(side="left", padx=PAD)
        place(basicbar, span_full=True)

        self.date_menu = ctk.CTkOptionMenu(
            f, width=280, values=list(_DATE_LABELS),
            command=lambda _v: self._date_params_refresh())
        place(self.date_menu, "Dates")
        # Per-mode parameter widgets share one grid row and are grid_remove()d
        # when inactive, so the row collapses (no dead space) for Dummy/Keep.
        self._date_param_row = r

        def preset_row(label, presets):
            wrap = ctk.CTkFrame(f, fg_color="transparent")
            ctk.CTkLabel(wrap, text=label).pack(side="left", padx=(0, 6))
            menu = ctk.CTkOptionMenu(wrap, width=210,
                                     values=list(presets) + [_CUSTOM],
                                     command=lambda _v: self._date_params_refresh())
            menu.pack(side="left")
            entry = ctk.CTkEntry(wrap, width=120)
            return wrap, menu, entry

        (self._date_baseline_wrap, self.dob_menu,
         self.dob_custom) = preset_row("Date of birth", _DOB_PRESETS)
        self.dob_custom.configure(placeholder_text="MM/DD/YYYY")
        (self._date_day0_wrap, self.day0_menu,
         self.day0_custom) = preset_row("Day 0 date", _DAY0_PRESETS)
        self.day0_custom.configure(placeholder_text="MM/DD/YYYY")
        (self._date_jitter_wrap, self.jitter_menu,
         self.jitter_custom) = preset_row("Shift within", _JITTER_PRESETS)
        self.jitter_custom.configure(placeholder_text="days")
        self.jitter_weeks = ctk.CTkCheckBox(
            self._date_jitter_wrap, text="Keep weekday",
            command=self._date_params_refresh)
        self.jitter_weeks.pack(side="left", padx=(PAD, 0))
        self._date_round_wrap = ctk.CTkFrame(f, fg_color="transparent")
        ctk.CTkLabel(self._date_round_wrap, text="Round to").pack(side="left",
                                                                 padx=(0, 6))
        self.date_round = ctk.CTkOptionMenu(self._date_round_wrap, width=100,
                                            values=["year", "month"])
        self.date_round.pack(side="left")
        for _w in (self._date_baseline_wrap, self._date_day0_wrap,
                   self._date_jitter_wrap, self._date_round_wrap):
            _w.grid(row=self._date_param_row, column=1, sticky="w", padx=PAD,
                    pady=3)
            _w.grid_remove()
        r += 1
        self.date_hint = ctk.CTkLabel(
            f, text="", anchor="w", justify="left", text_color=MUTED,
            wraplength=640, font=ctk.CTkFont(size=11))
        self.date_hint.grid(row=r, column=0, columnspan=2, sticky="w",
                            padx=PAD)
        r += 1
        self.date_warn = ctk.CTkLabel(
            f, text="", anchor="w", justify="left", text_color="#d9a441",
            wraplength=640, font=ctk.CTkFont(size=11))
        self.date_warn.grid(row=r, column=0, columnspan=2, sticky="w",
                            padx=PAD)
        r += 1
        datebar = ctk.CTkFrame(f, fg_color="transparent")
        self.age_cap = ctk.CTkCheckBox(
            datebar, text="Cap ages over 89 at 90 (HIPAA Safe Harbor)")
        self.age_cap.pack(side="left")
        self.zero_times = ctk.CTkCheckBox(
            datebar, text="Set times of day to 00:00:00")
        self.zero_times.pack(side="left", padx=PAD)
        place(datebar, span_full=True)

        privbar = ctk.CTkFrame(f, fg_color="transparent")
        self.rm_private = ctk.CTkCheckBox(privbar, text="Remove private tags")
        self.rm_private.pack(side="left")
        self.strip_private = ctk.CTkCheckBox(
            privbar, text="Strip ALL private tags (ignore private Keep rules)")
        self.strip_private.pack(side="left", padx=PAD)
        place(privbar, span_full=True)

        self.rm_groups = place(ctk.CTkEntry(f), "Remove Groups (gggg|..)")
        self.rm_tags = place(ctk.CTkEntry(f), "Remove Tags (ggggeeee|..)")

        section(f, "Pixel blanking (fixed rectangles)").grid(
            row=r, column=0, columnspan=2, sticky="w", padx=PAD, pady=(10, 2))
        r += 1
        self.img_top = place(ctk.CTkEntry(f, width=80), "Remove Image Top %")
        self.img_top_mod = place(ctk.CTkEntry(f), "  …top modalities")
        self.img_left = place(ctk.CTkEntry(f, width=80), "Remove Image Left %")
        self.img_left_mod = place(ctk.CTkEntry(f), "  …left modalities")
        section(f, "Burned-in text (OCR)").grid(
            row=r, column=0, columnspan=2, sticky="w", padx=PAD, pady=(10, 2))
        r += 1
        self.ocr_enable = ctk.CTkCheckBox(
            f, text="Redact burned-in pixel text with OCR")
        place(self.ocr_enable, span_full=True)
        self.ocr_mode = place(
            ctk.CTkOptionMenu(f, width=300, values=list(_OCR_MODE_LABELS)),
            "Redact mode")
        self.ocr_conf = place(ctk.CTkEntry(f, width=80),
                              "Min confidence (0-1)")
        self.ocr_mod = place(ctk.CTkEntry(f), "  …limit to modalities")
        from ..engine import ocr as _ocr
        _ok = _ocr.available()

        def _ocr_missing_text():
            from .. import paths as _paths
            fix = ("Use “⚠ Repair components” in the bottom bar to restore "
                   "the bundled engine." if _paths.is_frozen() else
                   "Install Tesseract, or run scripts/fetch_tesseract.py.")
            return ("OCR engine NOT found on this computer — with OCR on, "
                    "burned-in text is NOT removed (runs warn first). " + fix)
        ctk.CTkLabel(
            f, text=("OCR engine available. “PHI matches only” compares OCR'd "
                     "text to this study's own name / ID / accession / dates, so "
                     "scan parameters are kept." if _ok else
                     _ocr_missing_text()),
            anchor="w", justify="left", wraplength=560,
            text_color=(("#2e8b57", "#43c59e") if _ok else "#d9a441"),
            font=ctk.CTkFont(size=11)).grid(
            row=r, column=0, columnspan=2, sticky="w", padx=PAD)
        r += 1

        section(f, "Known burned-in regions (CTP pixel library)").grid(
            row=r, column=0, columnspan=2, sticky="w", padx=PAD, pady=(10, 2))
        r += 1
        self.regions_enable = ctk.CTkCheckBox(
            f, text="Blank known burned-in regions (fast first pass, before OCR)")
        place(self.regions_enable, span_full=True)
        rbar = ctk.CTkFrame(f, fg_color="transparent")
        ctk.CTkLabel(rbar, text="CTP script").pack(side="left")
        self.regions_script = ctk.CTkEntry(rbar, width=320,
                                           placeholder_text="(bundled MIRC CTP "
                                           "library)")
        self.regions_script.pack(side="left", padx=(6, 6))
        ctk.CTkButton(rbar, text="Load…", width=64,
                      command=self._pick_region_script).pack(side="left")
        ctk.CTkButton(rbar, text="Bundled", width=80, fg_color="gray40",
                      command=lambda: self.regions_script.delete(0, "end")).pack(
            side="left", padx=(6, 0))
        place(rbar, span_full=True)
        ctk.CTkLabel(
            f, text="Blanks fixed rectangles for known devices (CT dose reports, "
            "modality banners) using the bundled MIRC CTP library — or your own "
            "CTP pixel script. Deterministic and needs no OCR; runs before OCR. "
            "Empty = bundled library.",
            anchor="w", justify="left", text_color=MUTED, wraplength=560,
            font=ctk.CTkFont(size=11)).grid(
            row=r, column=0, columnspan=2, sticky="w", padx=PAD)
        r += 1

        section(f, "Structural sanitize (untrusted sources)").grid(
            row=r, column=0, columnspan=2, sticky="w", padx=PAD, pady=(10, 2))
        r += 1
        self.sanitize_enable = ctk.CTkCheckBox(
            f, text="Strip smuggled-payload carriers (icon images, overlays, "
            "curves, encapsulated files)")
        place(self.sanitize_enable, span_full=True)
        ctk.CTkLabel(
            f, text="A safety pass for externally-sourced objects: removes the "
            "non-clinical binary elements a DICOM file can smuggle a payload in — "
            "Icon Image Sequence, overlay/curve planes, and encapsulated document "
            "streams — and flags a non-zero preamble (PE/DICOM polyglot). Does NOT "
            "sanitize primary pixel data (crafted JPEG/JPEG2000) — that needs "
            "transcoding. Independent of PHI de-id.",
            anchor="w", justify="left", text_color=MUTED, wraplength=560,
            font=ctk.CTkFont(size=11)).grid(
            row=r, column=0, columnspan=2, sticky="w", padx=PAD)
        r += 1

        section(f, "Consistent pseudonyms (persistent crosswalk)").grid(
            row=r, column=0, columnspan=2, sticky="w", padx=PAD, pady=(10, 2))
        r += 1
        pbar = ctk.CTkFrame(f, fg_color="transparent")
        self.pseudo_enable = ctk.CTkCheckBox(
            pbar, text="Assign stable pseudonyms to identifier tags")
        self.pseudo_enable.pack(side="left")
        self.pseudo_enable.configure(command=self._date_params_refresh)
        ctk.CTkLabel(pbar, text="mode").pack(side="left", padx=(PAD, 4))
        self.pseudo_mode = ctk.CTkOptionMenu(
            pbar, width=120, values=["sequential", "hash", "custom"])
        self.pseudo_mode.set("sequential")
        self.pseudo_mode.pack(side="left")
        ctk.CTkLabel(pbar, text="trial").pack(side="left", padx=(PAD, 4))
        self.pseudo_prefix = ctk.CTkEntry(pbar, width=130,
                                          placeholder_text="e.g. ACRIN6698")
        self.pseudo_prefix.pack(side="left")
        ctk.CTkLabel(pbar, text="digits").pack(side="left", padx=(PAD, 4))
        self.pseudo_pad = ctk.CTkEntry(pbar, width=48)
        self.pseudo_pad.pack(side="left")
        place(pbar, span_full=True)
        tagbar = ctk.CTkFrame(f, fg_color="transparent")
        self.pseudo_tag_vars: dict = {}
        for kw, label in (("PatientID", "Patient ID"),
                          ("PatientName", "Patient Name"),
                          ("AccessionNumber", "Accession"),
                          ("StudyID", "Study ID")):
            cb = ctk.CTkCheckBox(tagbar, text=label)
            cb.pack(side="left", padx=(0, PAD))
            self.pseudo_tag_vars[kw] = cb
        place(tagbar, span_full=True)
        ctk.CTkLabel(
            f, text="The same original value always gets the same pseudonym, "
            "across runs and days. Re-identify from the Pseudonyms view "
            "(local only).", anchor="w", justify="left", text_color=MUTED,
            font=ctk.CTkFont(size=11)).grid(
            row=r, column=0, columnspan=2, sticky="w", padx=PAD)
        r += 1

        hdr = ctk.CTkFrame(f, fg_color="transparent")
        hdr.grid(row=r, column=0, columnspan=2, sticky="ew", padx=PAD,
                 pady=(12, 0))
        ctk.CTkLabel(hdr, text="Per-tag rules  (Keep = do NOT anonymize)",
                     font=ctk.CTkFont(size=15, weight="bold")).pack(side="left")
        ctk.CTkButton(hdr, text="Import CTP…", width=100, fg_color="gray40",
                      command=self._import_ctp).pack(side="left", padx=(PAD, 2))
        ctk.CTkButton(hdr, text="Export CTP…", width=100, fg_color="gray40",
                      command=self._export_ctp).pack(side="left")
        ctk.CTkButton(hdr, text="+ Add tag", width=90,
                      command=lambda: self._add_rule()).pack(side="right")
        self.common = ctk.CTkOptionMenu(
            hdr, width=210, dynamic_resizing=False,
            values=["Common tags ▾"] + [
                f"{kw} ({_fmt_tag(tag)})" for tag, kw in ap.COMMON_TAGS],
            command=self._add_common)
        self.common.set("Common tags ▾")
        self.common.pack(side="right", padx=6)
        r += 1
        ctk.CTkLabel(
            f, text="With Basic on, standard identifiers are removed "
            "automatically — add rules only for EXTRA tags, or Keep to exempt "
            "one. Unlisted tags not covered by Basic are left UNCHANGED.",
            anchor="w", justify="left", text_color=MUTED,
            font=ctk.CTkFont(size=11)).grid(
            row=r, column=0, columnspan=2, sticky="w", padx=PAD, pady=(2, 4))
        r += 1

        self.rows_frame = ctk.CTkFrame(f, fg_color="transparent", height=0)
        self.rows_frame.grid(row=r, column=0, columnspan=2, sticky="ew",
                             padx=PAD)
        self.rows_frame.grid_columnconfigure(0, weight=1)
        r += 1

        ctk.CTkLabel(f, text="Object types",
                     font=ctk.CTkFont(size=15, weight="bold")).grid(
            row=r, column=0, columnspan=2, sticky="w", padx=PAD, pady=(14, 0))
        r += 1
        ctk.CTkLabel(
            f, text="These objects often carry PHI that tag de-identification "
            "can't clean, so they are deleted unless you choose Keep (burned-in "
            "annotation: quarantined, since ultrasound is nearly always "
            "flagged). Keywords "
            "(separated by |) are matched against the series description of "
            "secondary objects only (SC, documents, SR, screen saves).",
            anchor="w", justify="left", text_color=MUTED, wraplength=640,
            font=ctk.CTkFont(size=11)).grid(
            row=r, column=0, columnspan=2, sticky="w", padx=PAD, pady=(2, 4))
        r += 1
        ofr = ctk.CTkFrame(f, fg_color="transparent")
        ofr.grid(row=r, column=0, columnspan=2, sticky="ew", padx=PAD)
        ofr.grid_columnconfigure(2, weight=1)
        self.obj_menus: dict = {}
        self.obj_kw: dict = {}
        for i, (key, label) in enumerate(orl.CATEGORIES):
            ctk.CTkLabel(ofr, text=label, anchor="w", width=190).grid(
                row=i, column=0, sticky="w", pady=2)
            m = ctk.CTkOptionMenu(ofr, width=120, dynamic_resizing=False,
                                  values=list(_OBJ_ACTIONS))
            m.grid(row=i, column=1, sticky="w", padx=(0, 8), pady=2)
            self.obj_menus[key] = m
            if key in orl.KEYWORD_CATEGORIES:
                e = ctk.CTkEntry(ofr, placeholder_text="keywords")
                e.grid(row=i, column=2, sticky="ew", pady=2)
                self.obj_kw[key] = e
        r += 1

        dhdr = ctk.CTkFrame(f, fg_color="transparent")
        dhdr.grid(row=r, column=0, columnspan=2, sticky="ew", padx=PAD,
                  pady=(10, 0))
        ctk.CTkLabel(dhdr, text="Custom object rules",
                     font=ctk.CTkFont(size=13, weight="bold")).pack(side="left")
        ctk.CTkButton(dhdr, text="+ Add custom rule", width=130,
                      command=lambda: self._add_drop_rule()).pack(side="right")
        self.presets = ctk.CTkOptionMenu(
            dhdr, width=230, dynamic_resizing=False,
            values=["Common rules ▾"] + [label for label, _ in orl.PRESETS],
            command=self._add_preset)
        self.presets.set("Common rules ▾")
        self.presets.pack(side="right", padx=6)
        r += 1
        ctk.CTkLabel(
            f, text="For anything the types above don't cover: delete or "
            "quarantine (set the original aside) objects whose tag matches a "
            "condition. Series scope removes the whole series if any object in "
            "it matches. Custom rules are checked before the types.",
            anchor="w", justify="left", text_color=MUTED, wraplength=640,
            font=ctk.CTkFont(size=11)).grid(
            row=r, column=0, columnspan=2, sticky="w", padx=PAD, pady=(2, 4))
        r += 1
        self.drop_rows_frame = ctk.CTkFrame(f, fg_color="transparent", height=0)
        self.drop_rows_frame.grid(row=r, column=0, columnspan=2, sticky="ew",
                                  padx=PAD)
        self.drop_rows_frame.grid_columnconfigure(0, weight=1)
        self._drop_rows: list[_DropRuleRow] = []

    # -- load / save -----------------------------------------------------
    @staticmethod
    def _set_check(cb, on):
        (cb.select if on else cb.deselect)()

    @staticmethod
    def _set_entry(entry, text):
        entry.delete(0, "end")
        if text:
            entry.insert(0, str(text))

    def _pick_region_script(self) -> None:
        p = filedialog.askopenfilename(
            title="CTP pixel anonymizer script",
            filetypes=[("CTP pixel script", "*.script"), ("All files", "*.*")])
        if p:
            self._set_entry(self.regions_script, p)

    def _load(self, p: Project) -> None:
        self._set_check(self.basic, p.basic_profile)
        self.date_menu.set(_DATE_LABEL_FOR.get(p.effective_date_mode(),
                                               _DATE_LABEL_FOR["remove"]))
        dob = p.date_baseline or "19000101"
        self.dob_menu.set(_preset_label(_DOB_PRESETS, dob))
        self._set_entry(self.dob_custom, _us(dob))
        day0 = p.date_first_study or "20000101"
        self.day0_menu.set(_preset_label(_DAY0_PRESETS, day0))
        self._set_entry(self.day0_custom, _us(day0))
        days = int(p.date_jitter_days or 30)
        self.jitter_menu.set(_preset_label(_JITTER_PRESETS, days))
        self._set_entry(self.jitter_custom, days)
        self._set_check(self.jitter_weeks, p.date_jitter_weeks)
        self.date_round.set(p.date_round or "year")
        self._set_check(self.age_cap, p.age_cap)
        self._set_check(self.zero_times, p.date_zero_times)
        self._date_params_refresh()
        self._set_check(self.rm_private, p.remove_private)
        self._set_check(self.strip_private, p.strip_all_private)
        self._set_entry(self.rm_groups, "|".join(p.remove_groups))
        self._set_entry(self.rm_tags, "|".join(p.remove_tags))
        self._set_entry(self.img_top, p.remove_image_top or "")
        self._set_entry(self.img_top_mod, ",".join(p.remove_image_top_modality))
        self._set_entry(self.img_left, p.remove_image_left or "")
        self._set_entry(self.img_left_mod,
                        ",".join(p.remove_image_left_modality))
        self._set_check(self.ocr_enable, p.ocr_enabled)
        self.ocr_mode.set(_OCR_MODE_FOR.get(p.ocr_mode or "all",
                                            _OCR_MODE_FOR["all"]))
        self._set_entry(self.ocr_conf, p.ocr_min_confidence)
        self._set_entry(self.ocr_mod, ",".join(p.ocr_modalities))
        self._set_check(self.regions_enable, p.pixel_regions_enabled)
        self._set_entry(self.regions_script, p.pixel_regions_script or "")
        self._set_check(self.sanitize_enable, p.sanitize_enabled)
        self._set_check(self.pseudo_enable, p.pseudonymize)
        self.pseudo_mode.set(p.pseudonym_mode or "sequential")
        self._set_entry(self.pseudo_prefix, p.pseudonym_prefix)
        self._set_entry(self.pseudo_pad, p.pseudonym_pad or 4)
        for kw, cb in self.pseudo_tag_vars.items():
            self._set_check(cb, kw in (p.pseudonym_tags or []))
        for row in self._rows:
            row.destroy()
        self._rows = []
        for rule in p.rules:
            self._add_rule(rule if isinstance(rule, ap.AnonRule)
                           else ap.AnonRule(**rule))
        for row in self._drop_rows:
            row.destroy()
        self._drop_rows = []
        for d in (p.drop_rules or []):
            self._add_drop_rule(d if isinstance(d, orl.DropRule)
                                else orl.DropRule.from_dict(d))
        filters = p.object_filters or {}
        for key, menu in self.obj_menus.items():
            menu.set(_OBJ_LABELS.get(filters.get(key, orl.default_filter(key)),
                                     "Delete"))
        for key, entry in self.obj_kw.items():
            self._set_entry(entry, (p.object_keywords or {}).get(
                key, orl.DEFAULT_KEYWORDS[key]))
        self.saved_lbl.configure(text="")
        self._date_params_refresh()   # warnings depend on the pseudonym box
        self._sync_proj_menu()
        # What the form says right after loading: "unsaved changes" means the
        # form differs from this (not from the file, whose formatting may
        # differ from what the form produces).
        self._baseline = self._snapshot()

    def _add_rule(self, rule: ap.AnonRule | None = None) -> None:
        row = _RuleRow(self.rows_frame, rule or ap.AnonRule("", "REMOVE"),
                       on_delete=self._del_rule)
        row.frame.grid(sticky="ew", pady=1)
        self._rows.append(row)

    def _del_rule(self, row: _RuleRow) -> None:
        row.destroy()
        self._rows.remove(row)

    def _add_drop_rule(self, rule: orl.DropRule | None = None) -> None:
        row = _DropRuleRow(self.drop_rows_frame, rule or orl.DropRule(),
                           on_delete=self._del_drop_rule)
        row.frame.grid(sticky="ew", pady=1)
        self._drop_rows.append(row)

    def _del_drop_rule(self, row: _DropRuleRow) -> None:
        row.destroy()
        self._drop_rows.remove(row)

    def _add_preset(self, choice: str) -> None:
        self.presets.set("Common rules ▾")
        for label, rule in orl.PRESETS:
            if label == choice:
                self._add_drop_rule(orl.DropRule.from_dict(rule.to_dict()))
                break

    def _add_common(self, choice: str) -> None:
        self.common.set("Common tags ▾")
        if "(" in choice and choice.endswith(")"):
            tag = choice[choice.rindex("(") + 1:-1].replace(",", "")
            self._add_rule(ap.AnonRule(tag, "REMOVE"))

    @staticmethod
    def _split(text, seps="|,"):
        import re
        return [t.strip() for t in re.split(f"[{seps}]", text or "")
                if t.strip()]

    @staticmethod
    def _int0(text) -> int:
        try:
            return max(0, int((text or "0").strip()))
        except ValueError:
            return 0

    def _date_params_refresh(self) -> None:
        mode = _DATE_LABELS.get(self.date_menu.get(), "remove")
        mapping = {"baseline": self._date_baseline_wrap,
                   "first_study": self._date_day0_wrap,
                   "jitter": self._date_jitter_wrap,
                   "round": self._date_round_wrap}
        for m, w in mapping.items():
            w.grid() if m == mode else w.grid_remove()
        for menu, entry in ((self.dob_menu, self.dob_custom),
                            (self.day0_menu, self.day0_custom),
                            (self.jitter_menu, self.jitter_custom)):
            if menu.get() == _CUSTOM:
                entry.pack(side="left", padx=(6, 0), after=menu)
                menu.configure(width=120)
            else:
                entry.pack_forget()
                menu.configure(width=210)
        self.date_hint.configure(text=_DATE_HINTS.get(mode, ""))
        warn = ""
        if mode == "baseline" and self._date_value(
                self.dob_menu, self.dob_custom, _DOB_PRESETS,
                "19000101")[:4] >= "1950":
            warn = ("⚠ With a recent date of birth, adults' study dates land "
                    "in the future (a 60-year-old's scan ≈ 60 years after "
                    "it). Some PACS and viewers reject or flag future dates.")
        elif mode == "first_study" and not self.pseudo_enable.get():
            warn = ("⚠ Turn on Pseudonyms (below) so day 0 is remembered per "
                    "patient across runs; without them it only holds within "
                    "one run.")
        self.date_warn.configure(text=warn)
        self.date_warn.grid() if warn else self.date_warn.grid_remove()

    @staticmethod
    def _date_value(menu, entry, presets: dict, default: str) -> str:
        if menu.get() != _CUSTOM:
            return presets.get(menu.get(), default)
        return parse_user_date(entry.get()) or default

    def _jitter_days(self) -> int:
        if self.jitter_menu.get() != _CUSTOM:
            return _JITTER_PRESETS.get(self.jitter_menu.get(), 30)
        try:
            return max(0, int(self.jitter_custom.get() or "30"))
        except ValueError:
            return 30

    def _validate_dates(self) -> str:
        """An error message for a bad custom date entry, else ''."""
        mode = _DATE_LABELS.get(self.date_menu.get(), "remove")
        checks = {"baseline": (self.dob_menu, self.dob_custom),
                  "first_study": (self.day0_menu, self.day0_custom)}
        if mode in checks:
            menu, entry = checks[mode]
            if menu.get() == _CUSTOM and not parse_user_date(entry.get()):
                return "Enter the custom date as MM/DD/YYYY."
        if mode == "jitter" and self.jitter_menu.get() == _CUSTOM:
            t = self.jitter_custom.get().strip()
            if not t.isdigit() or int(t) <= 0:
                return "Enter the custom shift as a whole number of days."
        return ""

    def _collect_into(self, p) -> None:
        """Write every widget value into a project (no persistence)."""
        p.basic_profile = bool(self.basic.get())
        mode = _DATE_LABELS.get(self.date_menu.get(), "remove")
        p.date_mode = mode
        p.date_baseline = self._date_value(self.dob_menu, self.dob_custom,
                                           _DOB_PRESETS, "19000101")
        p.date_first_study = self._date_value(self.day0_menu, self.day0_custom,
                                              _DAY0_PRESETS, "20000101")
        p.date_jitter_days = self._jitter_days()
        p.date_jitter_weeks = bool(self.jitter_weeks.get())
        p.date_round = self.date_round.get()
        p.age_cap = bool(self.age_cap.get())
        p.date_zero_times = bool(self.zero_times.get())
        # Keep the legacy flags consistent for older readers.
        p.retain_dates = (mode == "keep")
        p.calculated_dates = (mode == "baseline")
        p.remove_private = bool(self.rm_private.get())
        p.strip_all_private = bool(self.strip_private.get())
        p.remove_groups = self._split(self.rm_groups.get(), "|,")
        p.remove_tags = self._split(self.rm_tags.get(), "|,")
        p.remove_image_top = self._int0(self.img_top.get())
        p.remove_image_top_modality = self._split(self.img_top_mod.get(), ",")
        p.remove_image_left = self._int0(self.img_left.get())
        p.remove_image_left_modality = self._split(self.img_left_mod.get(), ",")
        rules = [r.to_rule() for r in self._rows]
        p.rules = [r for r in rules if r is not None]
        p.pixel_regions_enabled = bool(self.regions_enable.get())
        p.pixel_regions_script = self.regions_script.get().strip()
        p.sanitize_enabled = bool(self.sanitize_enable.get())
        p.ocr_enabled = bool(self.ocr_enable.get())
        p.ocr_mode = _OCR_MODE_LABELS.get(self.ocr_mode.get(), "all")
        try:
            p.ocr_min_confidence = max(0.0, min(1.0,
                                       float(self.ocr_conf.get() or "0.5")))
        except ValueError:
            p.ocr_min_confidence = 0.5
        p.ocr_modalities = self._split(self.ocr_mod.get(), ",")
        p.pseudonymize = bool(self.pseudo_enable.get())
        p.pseudonym_mode = self.pseudo_mode.get()
        p.pseudonym_prefix = self.pseudo_prefix.get().strip()
        p.pseudonym_pad = self._int0(self.pseudo_pad.get()) or 4
        # Keep tags set elsewhere (e.g. the Profile Builder) that have no
        # checkbox here; the checkboxes only govern their own four tags.
        extra = [t for t in (p.pseudonym_tags or [])
                 if t not in self.pseudo_tag_vars]
        p.pseudonym_tags = [kw for kw, cb in self.pseudo_tag_vars.items()
                            if cb.get()] + extra
        drops = [r.to_rule() for r in self._drop_rows]
        p.drop_rules = [d.to_dict() for d in drops if d is not None]
        # Every type stored explicitly, so a saved profile never changes
        # meaning if the default does.
        p.object_filters = {k: _OBJ_ACTIONS.get(m.get(), orl.default_filter(k))
                            for k, m in self.obj_menus.items()}
        # Only store keyword lists that differ from the defaults.
        p.object_keywords = {
            k: e.get().strip() for k, e in self.obj_kw.items()
            if e.get().strip() != orl.DEFAULT_KEYWORDS[k]}

    # -- project picker / unsaved-changes guard ---------------------------
    def _snapshot(self) -> dict | None:
        try:
            copy = Project.from_dict(self.app.active_project.to_dict())
            self._collect_into(copy)
            d = copy.to_dict()
        except Exception:  # noqa: BLE001 - a half-typed field: treat as dirty
            return None
        d.pop("name", None)
        d.pop("naming", None)        # edited in Q/R De-ID
        return d

    def is_dirty(self) -> bool:
        snap = self._snapshot()
        return snap is None or snap != self._baseline

    def _sync_proj_menu(self) -> None:
        if self.proj_menu is None:
            return
        names = self.app.projects.names() or [self.app.active_project.name]
        self.proj_menu.configure(values=names)
        self.proj_menu.set(self.app.active_project.name)

    def _pick_project(self, name: str) -> None:
        if not self.app.set_active_project(name):
            self._sync_proj_menu()

    def _open_builder(self) -> None:
        """Evaluate this project on a sample ("Test on a sample" tab). Unsaved
        edits are saved first (or discarded) so the builder sees them."""
        cur = self.app.active_project
        if cur.name in self.app.projects.names() and self.is_dirty():
            answer = messagebox.askyesnocancel(
                "Unsaved changes",
                f"Save your changes to “{cur.name}” before testing it on a "
                "sample?\n\nYes = save · No = use the saved version "
                "· Cancel = stay", parent=self)
            if answer is None:
                return
            if answer:
                self._save()
            else:
                self._load(self.app.projects.load(cur.name) or cur)
        self.app.select("builder")
        view = self.app.views.get("builder")
        if view is not None:
            view.set_baseline(cur.name)

    def confirm_project_switch(self, new_name: str) -> bool:
        """Called by the app before the active project changes."""
        cur = self.app.active_project
        if cur.name not in self.app.projects.names() or not self.is_dirty():
            return True          # nothing to lose (or the project was deleted)
        answer = messagebox.askyesnocancel(
            "Unsaved changes",
            f"Save your changes to “{cur.name}” before switching to "
            f"“{new_name}”?\n\nYes = save · No = discard · Cancel = stay",
            parent=self)
        if answer is None:
            return False
        if answer:
            self._collect_into(cur)
            self.app.projects.save(cur)
        return True

    def _save(self) -> None:
        err = self._validate_dates()
        if err:
            messagebox.showerror("Dates", err, parent=self)
            return
        self._collect_into(self.app.active_project)
        self.app.save_active_project()
        # Refresh other views (e.g. the De-ID a Copy view's profile summary). This also
        # reloads our own form, so set the confirmation label afterwards.
        self.app.notify_project_changed()
        self.saved_lbl.configure(text="Saved.")

    # -- CTP anonymizer-script interop ----------------------------------
    def _import_ctp(self) -> None:
        from tkinter import filedialog
        from ..engine import ctpscript
        path = filedialog.askopenfilename(
            title="Import CTP anonymizer script",
            filetypes=[("CTP script", "*.script *.xml"), ("All files", "*.*")])
        if not path:
            return
        try:
            with open(path, encoding="utf-8") as fh:
                parsed = ctpscript.parse_script(fh.read())
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("Import CTP", f"Could not parse: {exc}",
                                 parent=self)
            return
        # Replace the per-tag rules and set remove-private; leave other flags.
        for row in self._rows:
            row.destroy()
        self._rows = []
        for rule in parsed["rules"]:
            self._add_rule(rule)
        self._set_check(self.rm_private, parsed["remove_private"])
        msg = (f"Imported {len(parsed['rules'])} tag rule(s)"
               f"{'; remove-private ON' if parsed['remove_private'] else ''}."
               "\n\nReview, then press Save.")
        if parsed["unmapped"]:
            shown = "\n  - ".join(parsed["unmapped"][:20])
            extra = ("" if len(parsed["unmapped"]) <= 20
                     else f"\n  …and {len(parsed['unmapped']) - 20} more")
            msg += ("\n\nNOT imported (no direct equivalent — these are handled "
                    "by the Basic Profile / date policy, or aren't supported):"
                    f"\n  - {shown}{extra}")
        messagebox.showinfo("Import CTP", msg, parent=self)

    def _export_ctp(self) -> None:
        from tkinter import filedialog
        from ..engine import ctpscript
        from ..project import Project
        snap = Project(name=self.app.active_project.name)
        self._collect_into(snap)
        path = filedialog.asksaveasfilename(
            title="Export CTP anonymizer script", defaultextension=".script",
            filetypes=[("CTP script", "*.script"), ("XML", "*.xml")],
            initialfile=f"{snap.name}.script")
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(ctpscript.to_script(snap))
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("Export CTP", f"Could not write: {exc}",
                                 parent=self)
            return
        messagebox.showinfo(
            "Export CTP", f"Wrote {len(snap.rules)} tag rule(s) to:\n{path}\n\n"
            "Note: the Basic Profile, date shifting, drop rules, pseudonyms and "
            "OCR are listed as comments — configure those in CTP separately.",
            parent=self)

    def _explain_basic(self) -> None:
        messagebox.showinfo("PS3.15 Basic Confidentiality Profile",
                            ap.BASIC_PROFILE_EXPLANATION, parent=self)

    # -- lifecycle -------------------------------------------------------
    def on_project_changed(self) -> None:
        self._load(self.app.active_project)

    def on_show(self) -> None:
        self._sync_proj_menu()
