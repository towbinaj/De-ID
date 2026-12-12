"""Q/R De-ID view: process a master list of accession numbers.

Pick the master CSV/XLSX and map its columns, pick the source archive, the
project (its tag profile, object-type filters and naming schema), an output
folder and, optionally, a destination to send to. Start runs
``engine/qrdeid.py`` on a worker thread; results are written back into new
columns of the master list. Pause / Resume / Stop; a later Start only takes
rows that aren't done yet (new rows, and failed ones with "Retry").

Row results (new identifiers + notes) are shown in the table only; the log
gets counts, never original identifiers.
"""

from __future__ import annotations

import queue
import threading
import time
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk

from ..engine import masterlist as ml
from ..engine import naming as nm
from ..engine import qrdeid
from ..engine.ondisk import RunControl
from .base import View
from .theme import MUTED
from .table import SortableTable
from .widgets import PAD, DestinationPicker, LogBox

_NONE = "(none)"
_COLUMNS = [("row", "Row", 60, "num", "e"),
            ("status", "Status", 110, "str", "w"),
            ("mrn", "New MRN", 150, "str", "w"),
            ("acc", "New accession", 150, "str", "w"),
            ("objects", "Objects", 70, "num", "e"),
            ("note", "Note", 360, "str", "w")]
# Row backgrounds (light, dark) by result status.
_STATUS_COLORS = {
    ml.DONE_REVIEW: ("#fbefc8", "#54471f"),
    ml.FAILED: ("#f8d0d0", "#5c2626"),
    ml.NOT_FOUND: ("#e6e6e6", "#3d3d3d"),
    ml.AMBIGUOUS: ("#fbefc8", "#54471f"),
}

_NAME_MODES = {"Same as the new MRN": nm.NAME_SAME_AS_MRN,
               "Its own template": nm.NAME_TEMPLATE}
_LINKAGE = {"Keep: one MRN per patient": nm.LINK_KEEP,
            "Break: a new MRN for every study": nm.LINK_BREAK}
_SUBJECT = {"Sequential (in row order)": nm.SRC_SEQUENTIAL,
            "From the Subject ID column": nm.SRC_COLUMN}
_STUDY = {"Sequential per subject": nm.STUDY_PER_SUBJECT,
          "Sequential across all studies": nm.STUDY_GLOBAL,
          "From the Study ID column": nm.SRC_COLUMN}


def _label_for(mapping: dict, value: str) -> str:
    for label, v in mapping.items():
        if v == value:
            return label
    return next(iter(mapping))


class NamingDialog(ctk.CTkToplevel):
    """Edit a project's naming schema with a live example."""

    def __init__(self, view, project):
        super().__init__(view)
        self.view, self.project = view, project
        self.title(f"Naming schema — {project.name}")
        self.geometry("640x600")
        self.transient(view.winfo_toplevel())
        s = nm.NamingSchema.from_dict(project.naming)
        f = ctk.CTkScrollableFrame(self)
        f.pack(fill="both", expand=True, padx=PAD, pady=PAD)
        f.grid_columnconfigure(1, weight=1)
        r = 0

        def label(text, row, hint=""):
            ctk.CTkLabel(f, text=text, anchor="w").grid(
                row=row, column=0, sticky="w", pady=3, padx=(0, PAD))
            if hint:
                ctk.CTkLabel(f, text=hint, anchor="w", text_color=MUTED,
                             font=ctk.CTkFont(size=11)).grid(
                    row=row + 1, column=1, sticky="w")

        def entry(row, value):
            e = ctk.CTkEntry(f)
            e.insert(0, value)
            e.grid(row=row, column=1, sticky="ew", pady=3)
            e.bind("<KeyRelease>", lambda _e: self._refresh())
            return e

        def menu(row, mapping, value):
            m = ctk.CTkOptionMenu(f, values=list(mapping), width=300,
                                  dynamic_resizing=False,
                                  command=lambda _v: self._refresh())
            m.set(_label_for(mapping, value))
            m.grid(row=row, column=1, sticky="w", pady=3)
            return m

        ctk.CTkLabel(f, text="Tokens: {TRIAL_NAME} {TRIAL_NUMBER} "
                     "{SUBJECT_ID} {STUDY_ID}  (accession / name may also use "
                     "{NEW_MRN})", text_color=MUTED, anchor="w",
                     wraplength=560, justify="left",
                     font=ctk.CTkFont(size=11)).grid(
            row=r, column=0, columnspan=2, sticky="w", pady=(0, 6))
        r += 1
        label("New MRN", r)
        self.mrn = entry(r, s.mrn_template)
        r += 1
        label("New accession", r)
        self.acc = entry(r, s.accession_template)
        r += 1
        label("Patient name", r)
        self.name_mode = menu(r, _NAME_MODES, s.name_mode)
        r += 1
        self.name_tpl = entry(r, s.name_template)
        r += 1
        label("Trial name", r)
        self.trial_name = entry(r, s.trial_name)
        r += 1
        label("Trial number", r)
        self.trial_number = entry(r, s.trial_number)
        r += 1
        label("Patient linkage", r)
        self.linkage = menu(r, _LINKAGE, s.linkage)
        r += 1
        label("Subject ID", r)
        self.subject = menu(r, _SUBJECT, s.subject_source)
        r += 1
        label("Study ID", r)
        self.study = menu(r, _STUDY, s.study_source)
        r += 1
        pads = ctk.CTkFrame(f, fg_color="transparent")
        pads.grid(row=r, column=1, sticky="w", pady=3)
        label("Digits", r)
        ctk.CTkLabel(pads, text="subject").pack(side="left")
        self.subject_pad = ctk.CTkEntry(pads, width=46)
        self.subject_pad.insert(0, str(s.subject_pad))
        self.subject_pad.pack(side="left", padx=(4, 14))
        ctk.CTkLabel(pads, text="study").pack(side="left")
        self.study_pad = ctk.CTkEntry(pads, width=46)
        self.study_pad.insert(0, str(s.study_pad))
        self.study_pad.pack(side="left", padx=4)
        for e in (self.subject_pad, self.study_pad):
            e.bind("<KeyRelease>", lambda _e: self._refresh())
        r += 1
        self.example = ctk.CTkLabel(f, text="", anchor="w", justify="left",
                                    font=ctk.CTkFont(size=13, weight="bold"))
        self.example.grid(row=r, column=0, columnspan=2, sticky="w",
                          pady=(10, 2))
        r += 1
        self.issues = ctk.CTkLabel(f, text="", anchor="w", justify="left",
                                   wraplength=560, text_color="#d9a441")
        self.issues.grid(row=r, column=0, columnspan=2, sticky="w")
        bar = ctk.CTkFrame(self, fg_color="transparent")
        bar.pack(fill="x", padx=PAD, pady=(0, PAD))
        ctk.CTkButton(bar, text="Save", width=110,
                      command=self._save).pack(side="right")
        ctk.CTkButton(bar, text="Cancel", width=90, fg_color="gray40",
                      hover_color="gray30",
                      command=self.destroy).pack(side="right", padx=6)
        self._refresh()
        self.after(50, self.grab_set)

    def schema(self) -> nm.NamingSchema:
        def num(e, default):
            try:
                return max(0, min(12, int(e.get().strip())))
            except ValueError:
                return default
        return nm.NamingSchema(
            mrn_template=self.mrn.get().strip(),
            accession_template=self.acc.get().strip(),
            name_mode=_NAME_MODES[self.name_mode.get()],
            name_template=self.name_tpl.get().strip(),
            trial_name=self.trial_name.get().strip(),
            trial_number=self.trial_number.get().strip(),
            linkage=_LINKAGE[self.linkage.get()],
            subject_source=_SUBJECT[self.subject.get()],
            study_source=_STUDY[self.study.get()],
            subject_pad=num(self.subject_pad, 3),
            study_pad=num(self.study_pad, 2))

    def _refresh(self) -> None:
        s = self.schema()
        templ = s.name_mode == nm.NAME_TEMPLATE
        self.name_tpl.configure(state="normal" if templ else "disabled")
        try:
            ex = s.example()
            self.example.configure(
                text=f"Example:  MRN {ex['PatientID']}   ·   accession "
                     f"{ex['AccessionNumber']}   ·   name {ex['PatientName']}")
        except nm.NamingError as exc:
            self.example.configure(text=f"Example: — ({exc})")
        msgs = s.problems() + s.warnings()
        self.issues.configure(text="\n".join(f"• {m}" for m in msgs))

    def _save(self) -> None:
        s = self.schema()
        problems = s.problems()
        if problems and not messagebox.askyesno(
                "Naming schema", "This schema can't be used yet:\n\n"
                + "\n".join(problems) + "\n\nSave it anyway?", parent=self):
            return
        self.project.naming = s.to_dict()
        self.view.app.projects.save(self.project)
        self.view.naming_saved(self.project)
        self.destroy()


class QrDeidView(View):
    key = "qrdeid"
    title = "Q/R De-ID"
    description = ("Work through a master list: query and retrieve each study, "
                   "de-identify it, optionally send it, and record the study "
                   "key in the list.")

    def build(self) -> None:
        self.mlist: ml.MasterList | None = None
        self.master_path: Path | None = None
        self.out_dir = ""
        self.control: RunControl | None = None
        self._thread: threading.Thread | None = None
        self._events: queue.Queue = queue.Queue()
        self._snap: dict = {}
        self._t0 = 0.0

        b = self.body
        b.grid_columnconfigure(0, weight=1)
        b.grid_rowconfigure(3, weight=1)

        form = ctk.CTkFrame(b, fg_color="transparent")
        form.grid(row=0, column=0, sticky="ew", padx=PAD, pady=(PAD, 0))
        form.grid_columnconfigure(1, weight=1)
        r = 0

        # master file + sheet
        ctk.CTkButton(form, text="Master list…", width=130,
                      command=self._pick_master).grid(row=r, column=0,
                                                      sticky="w", pady=2)
        mrow = ctk.CTkFrame(form, fg_color="transparent")
        mrow.grid(row=r, column=1, sticky="ew", padx=(PAD, 0))
        mrow.grid_columnconfigure(0, weight=1)
        self.master_lbl = ctk.CTkLabel(mrow, text="No file chosen",
                                       anchor="w", text_color=MUTED)
        self.master_lbl.grid(row=0, column=0, sticky="ew")
        self.sheet_menu = ctk.CTkOptionMenu(mrow, values=[""], width=150,
                                            dynamic_resizing=False,
                                            command=self._pick_sheet)
        self.header_var = ctk.BooleanVar(value=True)
        ctk.CTkCheckBox(mrow, text="First row is column headers",
                        variable=self.header_var,
                        command=self._toggle_header).grid(
            row=0, column=2, padx=(PAD, 0))
        r += 1

        # column mapping
        crow = ctk.CTkFrame(form, fg_color="transparent")
        crow.grid(row=r, column=0, columnspan=2, sticky="w", pady=2)
        self.col_menus: dict = {}
        for i, (key, text) in enumerate((("acc", "Accession*"),
                                         ("mrn", "MRN"),
                                         ("subject", "Subject"),
                                         ("study", "Study"))):
            ctk.CTkLabel(crow, text=text).grid(row=0, column=2 * i,
                                               padx=(0 if i == 0 else 10, 4))
            m = ctk.CTkOptionMenu(crow, values=[_NONE], width=104,
                                  dynamic_resizing=False,
                                  command=lambda _v: self._preview())
            m.grid(row=0, column=2 * i + 1)
            self.col_menus[key] = m
        self.header_note = ctk.CTkLabel(
            crow, text_color=MUTED, anchor="w",
            text="No header row: columns are named Column A, B, … De-ID "
                 "adds one header row to the file when it first writes "
                 "results.")
        self.header_note.grid(row=1, column=0, columnspan=8, sticky="w")
        self.header_note.grid_remove()
        r += 1

        # source archive
        self.source = DestinationPicker(form, self.app, label="",
                                        remember_key="qrdeid_source")
        ctk.CTkLabel(form, text="Source archive", anchor="w").grid(
            row=r, column=0, sticky="w", pady=2)
        self.source.grid(row=r, column=1, sticky="ew", padx=(PAD, 0), pady=2)
        r += 1

        # project + naming
        ctk.CTkLabel(form, text="Profile", anchor="w").grid(
            row=r, column=0, sticky="w", pady=2)
        prow = ctk.CTkFrame(form, fg_color="transparent")
        prow.grid(row=r, column=1, sticky="ew", padx=(PAD, 0))
        prow.grid_columnconfigure(2, weight=1)
        self.proj_var = ctk.StringVar(value=self.app.active_project.name)
        self.proj_menu = ctk.CTkOptionMenu(
            prow, variable=self.proj_var, width=210, dynamic_resizing=False,
            values=self._project_names(),
            command=lambda _v: self._refresh_project())
        self.proj_menu.grid(row=0, column=0, sticky="w")
        self.naming_btn = ctk.CTkButton(prow, text="Naming schema…", width=130,
                                        command=self._edit_naming)
        self.naming_btn.grid(row=0, column=1, padx=PAD)
        self.naming_lbl = ctk.CTkLabel(prow, text="", anchor="w",
                                       text_color=MUTED)
        self.naming_lbl.grid(row=0, column=2, sticky="ew")
        r += 1

        # output
        ctk.CTkButton(form, text="Output folder…", width=130,
                      command=self._pick_out).grid(row=r, column=0,
                                                   sticky="w", pady=2)
        self.out_lbl = ctk.CTkLabel(form, text="No folder chosen", anchor="w",
                                    text_color=MUTED)
        self.out_lbl.grid(row=r, column=1, sticky="ew", padx=(PAD, 0))
        r += 1

        # send
        self.send_var = ctk.BooleanVar(value=False)
        ctk.CTkCheckBox(form, text="Send to", variable=self.send_var,
                        command=self._toggle_send).grid(row=r, column=0,
                                                        sticky="w", pady=2)
        self.dest = DestinationPicker(form, self.app, label="",
                                      remember_key="qrdeid_dest")
        self.dest.grid(row=r, column=1, sticky="ew", padx=(PAD, 0), pady=2)
        r += 1

        # options
        opt = ctk.CTkFrame(form, fg_color="transparent")
        opt.grid(row=r, column=0, columnspan=2, sticky="w", pady=(4, 0))
        ctk.CTkLabel(opt, text="Parallel studies").pack(side="left")
        self.workers_var = ctk.StringVar(value="2")
        ctk.CTkEntry(opt, textvariable=self.workers_var,
                     width=44).pack(side="left", padx=(4, 16))
        self.retry_var = ctk.BooleanVar(value=False)
        ctk.CTkCheckBox(opt, text="Retry failed / not-found rows",
                        variable=self.retry_var,
                        command=self._preview).pack(side="left")
        ctk.CTkLabel(opt, text="Pause after").pack(side="left", padx=(16, 4))
        self.streak_var = ctk.StringVar(value="5")
        ctk.CTkEntry(opt, textvariable=self.streak_var,
                     width=44).pack(side="left")
        ctk.CTkLabel(opt, text="failures in a row").pack(side="left", padx=4)
        # Excel drops leading zeros (0012345 -> 12345): match MRNs and
        # accessions ignoring them (see QrDeidOptions.ignore_leading_zeros).
        self.zeros_var = ctk.BooleanVar(value=True)
        ctk.CTkCheckBox(opt, text="Ignore missing leading zeros",
                        variable=self.zeros_var).pack(side="left", padx=(16, 0))

        # -- controls + progress -------------------------------------------
        bar = ctk.CTkFrame(b, fg_color="transparent")
        bar.grid(row=1, column=0, sticky="ew", padx=PAD, pady=(PAD, 0))
        bar.grid_columnconfigure(3, weight=1)
        self.start_btn = ctk.CTkButton(bar, text="Start", width=100,
                                       command=self._start)
        self.start_btn.grid(row=0, column=0)
        self.pause_btn = ctk.CTkButton(bar, text="Pause", width=90,
                                       command=self._toggle_pause,
                                       state="disabled")
        self.pause_btn.grid(row=0, column=1, padx=PAD)
        self.stop_btn = ctk.CTkButton(bar, text="Stop", width=80,
                                      command=self._stop, state="disabled",
                                      fg_color="#a33", hover_color="#c44")
        self.stop_btn.grid(row=0, column=2)
        self.preview_lbl = ctk.CTkLabel(bar, text="", anchor="w",
                                        text_color=MUTED)
        self.preview_lbl.grid(row=0, column=3, sticky="ew", padx=PAD)
        prog = ctk.CTkFrame(b, fg_color="transparent")
        prog.grid(row=2, column=0, sticky="ew", padx=PAD, pady=(6, 0))
        prog.grid_columnconfigure(0, weight=1)
        self.bar = ctk.CTkProgressBar(prog)
        self.bar.set(0)
        self.bar.grid(row=0, column=0, sticky="ew")
        self.count_lbl = ctk.CTkLabel(prog, text="", anchor="w",
                                      justify="left")
        self.count_lbl.grid(row=1, column=0, sticky="ew")
        self.active_lbl = ctk.CTkLabel(prog, text="", anchor="w",
                                       justify="left", text_color=MUTED)
        self.active_lbl.grid(row=2, column=0, sticky="ew")

        # -- results table -----------------------------------------------------
        # The shared sortable table; new results stream in at the top.
        self.table = SortableTable(b, _COLUMNS, filter_box=False,
                                   selection_bar=False, selectmode="extended",
                                   height=6)
        self.table.grid(row=3, column=0, sticky="nsew", padx=PAD, pady=(6, 0))
        self.table.stretch_column("note")
        for status, bg in _STATUS_COLORS.items():
            self.table.tag_style(status, background=bg)
        self._row_seq = 0

        self.log = LogBox(b, logger_name="qrdeid", height=54)
        self.log.grid(row=4, column=0, sticky="ew", padx=PAD, pady=PAD)

        for picker in (self.source, self.dest):    # detail beside the menu
            picker.combo.configure(width=260)
            picker.detail.grid(row=0, column=2, sticky="w", padx=PAD,
                               pady=0)
        self._toggle_send()
        self._refresh_project()

    # -- state ---------------------------------------------------------------
    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def on_show(self) -> None:
        self.source.refresh()
        self.dest.refresh()
        if not self.running:
            self._refresh_projects()

    def on_project_changed(self) -> None:
        if not self.running:
            self._refresh_projects()

    def on_destinations_changed(self) -> None:
        self.source.refresh()
        self.dest.refresh()

    def _project_names(self) -> list:
        # Includes the no-change profile: plain Q/R without de-identification.
        return (self.app.projects.names(include_no_change=True)
                or [self.app.active_project.name])

    def _refresh_projects(self) -> None:
        names = self._project_names()
        self.proj_menu.configure(values=names)
        if self.proj_var.get() not in names:
            self.proj_var.set(self.app.active_project.name)
        self._refresh_project()

    def _project(self):
        return (self.app.projects.load(self.proj_var.get())
                or self.app.active_project)

    def _refresh_project(self) -> None:
        p = self._project()
        if p.no_change:
            self.naming_btn.configure(state="disabled")
            self.naming_lbl.configure(
                text="No change: studies are copied exactly as retrieved — "
                     "no de-identification, no naming schema.",
                text_color="#d9a441")
            return
        self.naming_btn.configure(state="normal")
        s = nm.NamingSchema.from_dict(p.naming)
        if not p.naming:
            self.naming_lbl.configure(text="No naming schema yet — set one up.",
                                      text_color="#d9a441")
            return
        try:
            ex = s.example()
            text = (f"e.g. MRN {ex['PatientID']} · acc "
                    f"{ex['AccessionNumber']}")
        except nm.NamingError:
            text = "invalid template"
        bad = s.problems()
        self.naming_lbl.configure(
            text=text + ("  — needs attention" if bad else ""),
            text_color="#d9a441" if bad else MUTED)

    def naming_saved(self, project) -> None:
        # Keep the in-memory active project in step, so a later save from
        # another view (e.g. Rules) doesn't write the old schema back.
        if self.app.active_project.name == project.name:
            self.app.active_project.naming = dict(project.naming)
        self._refresh_project()

    def _edit_naming(self) -> None:
        NamingDialog(self, self._project())

    def _toggle_send(self) -> None:
        state = "normal" if self.send_var.get() else "disabled"
        self.dest.combo.configure(state=state)

    # -- master file -----------------------------------------------------------
    def _pick_master(self) -> None:
        path = filedialog.askopenfilename(
            parent=self, title="Master list",
            filetypes=[("Spreadsheets", "*.csv *.xlsx *.xlsm *.txt"),
                       ("All files", "*.*")])
        if path:
            self._load_master(Path(path))

    def _load_master(self, path: Path, sheet: str = "",
                     has_header: bool | None = None) -> None:
        """(Re)read the master list. ``has_header`` None keeps the current
        choice for the same file; for a new one it is the saved choice, else
        a guess from the first row."""
        first = self.master_path != path
        saved = qrdeid.load_job_settings(path) if first else {}
        if has_header is None:
            if not first and self.mlist is not None:
                has_header = self.mlist.has_header
            else:
                has_header = saved.get("has_header")       # None: guess
        try:
            m = ml.load(path, sheet, has_header)
        except ml.MasterFileLocked:
            messagebox.showerror("Master list", "The file is locked by another "
                                 "program — close it and try again.",
                                 parent=self)
            return
        except Exception as exc:  # noqa: BLE001 - unreadable file
            messagebox.showerror("Master list",
                                 f"Could not read the file:\n{exc}",
                                 parent=self)
            return
        prev = {k: self._col(k) for k in self.col_menus} if not first else {}
        self.mlist, self.master_path = m, path
        self.header_var.set(m.has_header)
        if m.has_header:
            self.header_note.grid_remove()
        else:
            self.header_note.grid()
        self.master_lbl.configure(text=str(path))
        if m.sheets and len(m.sheets) > 1:
            self.sheet_menu.configure(values=m.sheets)
            self.sheet_menu.set(m.sheet)
            self.sheet_menu.grid(row=0, column=1, padx=(PAD, 0))
        else:
            self.sheet_menu.grid_remove()
        heads = [h for h in m.headers if h not in ml.RESULT_COLUMNS]
        values = [_NONE] + heads
        for menu in self.col_menus.values():
            menu.configure(values=values)
        guesses = {
            "acc": ml.guess_column(heads, "AccessionNumber", "Accession",
                                   "Acc"),
            "mrn": ml.guess_column(heads, "MRN", "PatientID", "Patient ID"),
            "subject": ml.guess_column(heads, "SubjectID", "Subject"),
            "study": ml.guess_column(heads, "StudyID", "Study ID"),
        }
        for key, menu in self.col_menus.items():
            # Keep what the user picked on a reload; else saved, else a guess.
            want = (prev.get(key) or saved.get("columns", {}).get(key)
                    or guesses.get(key) or "")
            menu.set(want if want in heads else _NONE)
        if saved:
            self._apply_saved(saved)
        self._preview()

    def _toggle_header(self) -> None:
        if self.master_path:
            self._load_master(self.master_path,
                              self.mlist.sheet if self.mlist else "",
                              bool(self.header_var.get()))

    def _pick_sheet(self, sheet: str) -> None:
        if self.master_path:
            self._load_master(self.master_path, sheet)

    def _apply_saved(self, s: dict) -> None:
        if s.get("project") in self._project_names():
            self.proj_var.set(s["project"])
            self._refresh_project()
        if s.get("out_dir"):
            self.out_dir = s["out_dir"]
            self.out_lbl.configure(text=self.out_dir)
        for picker, key in ((self.source, "source"), (self.dest, "dest")):
            name = s.get(key, "")
            if name and name in (picker.combo.cget("values") or []):
                picker.combo.set(name)
                picker._on_select(name)
        self.send_var.set(bool(s.get("send")))
        self._toggle_send()
        self.workers_var.set(str(s.get("workers", 2)))
        self.retry_var.set(bool(s.get("retry")))
        self.zeros_var.set(bool(s.get("zeros", True)))
        self.streak_var.set(str(s.get("streak", 5)))

    def _col(self, key: str) -> str:
        v = self.col_menus[key].get()
        return "" if v == _NONE else v

    def _run_options(self) -> qrdeid.QrDeidOptions:
        def num(var, default, lo, hi):
            try:
                return max(lo, min(hi, int(var.get().strip())))
            except ValueError:
                return default
        return qrdeid.QrDeidOptions(
            master_path=str(self.master_path or ""),
            sheet=self.mlist.sheet if self.mlist else "",
            has_header=self.mlist.has_header if self.mlist else True,
            accession_col=self._col("acc"), mrn_col=self._col("mrn"),
            subject_col=self._col("subject"), study_col=self._col("study"),
            out_dir=self.out_dir, workers=num(self.workers_var, 2, 1, 8),
            retry_failed=bool(self.retry_var.get()),
            ignore_leading_zeros=bool(self.zeros_var.get()),
            fail_streak_limit=num(self.streak_var, 5, 0, 1000))

    def _preview(self) -> None:
        if not self.mlist or not self._col("acc"):
            self.preview_lbl.configure(
                text="Choose the master list and its accession column."
                if self.mlist is None else "Pick the accession column.")
            return
        res = qrdeid.QrDeidResult()
        rows = qrdeid.select_rows(self.mlist, self._run_options(), res)
        parts = [f"{len(self.mlist.rows):,} rows", f"{len(rows):,} to process",
                 f"{res.skipped_done:,} done"]
        if res.skipped_failed:
            parts.append(f"{res.skipped_failed:,} failed earlier "
                         "(Retry includes them)")
        pend = qrdeid.pending_count(self.master_path)
        if pend:
            parts.append(f"{pend} result(s) waiting to be written")
        self.preview_lbl.configure(text=" · ".join(parts))

    def _pick_out(self) -> None:
        d = filedialog.askdirectory(parent=self, title="Output folder")
        if d:
            self.out_dir = d
            self.out_lbl.configure(text=d)

    # -- run -------------------------------------------------------------------
    def _validate(self):
        if self.mlist is None:
            return "Choose the master list."
        if not self._col("acc"):
            return "Pick the accession column."
        p = self._project()
        s = nm.NamingSchema.from_dict(p.naming)
        if p.no_change:
            pass                             # no naming schema to satisfy
        elif s.subject_source == nm.SRC_COLUMN and not self._col("subject"):
            return "The naming schema takes Subject IDs from a column: pick it."
        elif s.study_source == nm.SRC_COLUMN and not self._col("study"):
            return "The naming schema takes Study IDs from a column: pick it."
        if self.source.get_node() is None:
            return "Choose the source archive (add it in Settings)."
        if not self.out_dir:
            return "Choose the output folder."
        if self.send_var.get() and self.dest.get_node() is None:
            return "Choose where to send (or untick Send)."
        if self.send_var.get() and self.dest.get_node() == \
                self.source.get_node():
            return "The send destination is the source archive."
        return ""

    def _start(self) -> None:
        if self.running:
            return
        if self.master_path:                 # pick up edits made meanwhile
            self._load_master(self.master_path, self.mlist.sheet
                              if self.mlist else "")
        err = self._validate()
        if err:
            messagebox.showinfo(self.title, err, parent=self)
            return
        p = self._project()
        schema = nm.NamingSchema.from_dict(p.naming)
        if p.no_change:
            if not messagebox.askyesno(
                    "No change — original data",
                    f"“{p.name}” retrieves each study and copies it to the "
                    "output folder EXACTLY as the archive sends it: nothing "
                    "is de-identified, so the files keep every original "
                    "identifier (name, MRN, accession, dates, burned-in "
                    "text).\n\nTreat the output as PHI. Continue?",
                    icon="warning", parent=self):
                return
        elif not p.naming or schema.problems():
            msg = ("Set up the naming schema first." if not p.naming else
                   "Fix the naming schema first:\n\n"
                   + "\n".join(schema.problems()))
            messagebox.showinfo(self.title, msg, parent=self)
            self._edit_naming()
            return
        opts = self._run_options()
        src = self.source.get_node()
        dest = self.dest.get_node() if self.send_var.get() else None
        qrdeid.save_job_settings(self.master_path, {
            "columns": {k: self._col(k) for k in self.col_menus},
            "has_header": self.mlist.has_header,
            "project": p.name, "out_dir": self.out_dir, "source": src.name,
            "dest": dest.name if dest else self.dest.combo.get(),
            "send": bool(dest), "workers": opts.workers,
            "retry": opts.retry_failed, "zeros": opts.ignore_leading_zeros,
            "streak": opts.fail_streak_limit})
        self.control = RunControl()
        self.table.clear()
        self._snap = {}
        self._t0 = time.monotonic()
        self.bar.set(0)
        # Names only: no original identifiers go to the log.
        self.log.write(f"--- Q/R De-ID started [{p.name}] "
                       f"source {src.name}"
                       + (f", sending to {dest.name}" if dest else "") + " ---")
        run = qrdeid.QrDeidRun(
            opts, p, src, my_aetitle=self.app.settings.my_aetitle,
            index=self.app.pseudonyms, dest=dest, control=self.control,
            on_row=lambda e: self._events.put(("row", e)),
            on_status=lambda s: self._events.put(("status", s)),
            on_progress=lambda d: self._events.put(("progress", d)))

        def work():
            try:
                res = run.run()
            except Exception as exc:  # noqa: BLE001 - surface, don't crash
                res = qrdeid.QrDeidResult(message=f"Error: {type(exc).__name__}")
            self._events.put(("done", res))

        self._set_running(True)
        self._thread = threading.Thread(target=work, daemon=True,
                                        name="qrdeid-run")
        self._thread.start()
        self.after(200, self._poll)

    def _set_running(self, on: bool) -> None:
        self.start_btn.configure(state="disabled" if on else "normal")
        self.pause_btn.configure(state="normal" if on else "disabled",
                                 text="Pause")
        self.stop_btn.configure(state="normal" if on else "disabled")
        self.proj_menu.configure(state="disabled" if on else "normal")

    def _toggle_pause(self) -> None:
        if not self.control:
            return
        if self.control.paused:
            self.control.resume()
            self.log.write("Resumed.")
        else:
            self.control.pause()
            self.log.write("Pausing after the studies in progress…")
        self._sync_pause()

    def _sync_pause(self) -> None:
        if self.control:
            self.pause_btn.configure(
                text="Resume" if self.control.paused else "Pause")

    def _stop(self) -> None:
        if self.control:
            self.control.stop()
            self.log.write("Stopping — studies in progress are abandoned and "
                           "redone next time.")

    def _poll(self) -> None:
        done = None
        try:
            while True:
                kind, payload = self._events.get_nowait()
                if kind == "row":
                    self._add_row(payload)
                elif kind == "status":
                    self.log.write(payload)
                elif kind == "progress":
                    self._snap = payload
                elif kind == "done":
                    done = payload
        except queue.Empty:
            pass
        self._render()
        self._sync_pause()
        if done is not None:
            self._finish(done)
        elif self.running or not self._events.empty():
            self.after(200, self._poll)

    def _add_row(self, e: qrdeid.RowEvent) -> None:
        # Table only (never mirrored to the log).
        self._row_seq += 1
        self.table.add_row(self._row_seq, {
            "row": e.number, "status": e.status, "mrn": e.new_mrn,
            "acc": e.new_accession, "objects": e.objects, "note": e.note},
            e.status, top=True)

    def _render(self) -> None:
        s = self._snap
        if not s:
            return
        total = s.get("eligible", 0)
        finished = sum(s.get(k, 0) for k in ("done", "review", "failed",
                                             "not_found", "ambiguous"))
        self.bar.set(finished / total if total else 0)
        mins = (time.monotonic() - self._t0) / 60
        self.count_lbl.configure(text=(
            f"{finished:,} of {total:,} rows  ·  done {s.get('done', 0):,}  ·  "
            f"review {s.get('review', 0):,}  ·  failed {s.get('failed', 0):,}"
            f"  ·  not found {s.get('not_found', 0):,}  ·  ambiguous "
            f"{s.get('ambiguous', 0):,}  ·  {s.get('objects', 0):,} objects"
            f"  ·  {mins:.0f} min" + ("  ·  PAUSED" if s.get("paused") else "")))
        self.active_lbl.configure(text="\n".join(s.get("active", [])[:4]))

    def _finish(self, res: qrdeid.QrDeidResult) -> None:
        self._set_running(False)
        self.active_lbl.configure(text="")
        self.log.write(
            f"{res.message} Done {res.done:,}, review {res.review:,}, failed "
            f"{res.failed:,}, not found {res.not_found:,}, ambiguous "
            f"{res.ambiguous:,}; {res.objects:,} object(s).")
        if res.crosswalk_path:
            self.log.write("Re-ID crosswalk saved (PHI — keep local, do NOT "
                           "share with the output):")
            self.log.write(f"  {res.crosswalk_path}")
        if res.pending:
            messagebox.showwarning(
                self.title, f"{res.pending} result(s) could not be written to "
                "the master list (is it open in Excel?). They are kept and "
                "written at the next Start.", parent=self)
        pv = self.app.views.get("pseudonyms")
        if pv is not None:
            pv.on_project_changed()
        if self.master_path:
            self._load_master(self.master_path,
                              self.mlist.sheet if self.mlist else "")
