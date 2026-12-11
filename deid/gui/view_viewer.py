"""Viewer: drop an image, series, study or folder and open it in OHIF.

Unlike the DICOM Toolkit's Preview tab there is no thumbnail step: a drop (or
Folder… / Files…) reads the headers and opens the bundled OHIF viewer straight
away. The studies found are listed so one can be re-opened on its own.

The list shows patient/study details (possible PHI) on screen only; the log
gets counts.
"""

from __future__ import annotations

from tkinter import filedialog, messagebox

import customtkinter as ctk

from .. import ohif
from ..logging_setup import get_logger
from .base import View
from .theme import MUTED
from .table import SortableTable
from .widgets import PAD, run_threaded

log = get_logger("viewer")

_COLUMNS = [  # id, heading, width, sort kind, anchor
    ("patient", "Patient", 170, "str", "w"),
    ("pid", "Patient ID", 110, "str", "w"),
    ("date", "Study date", 90, "str", "w"),
    ("desc", "Study description", 220, "str", "w"),
    ("mod", "Modality", 80, "str", "w"),
    ("series", "Series", 60, "num", "e"),
    ("images", "Images", 70, "num", "e"),
]
_DROP_TEXT = "↓   Drop an image, series, study or folder to view it"


def _date(v) -> str:
    v = str(v or "")
    return f"{v[:4]}-{v[4:6]}-{v[6:8]}" if len(v) == 8 and v.isdigit() else v


class ViewerView(View):
    key = "viewer"
    title = "Viewer"
    description = ("Open DICOM in the built-in OHIF viewer (runs locally, "
                   "offline). Drop anything from one image to a folder of "
                   "studies; it opens straight away.")

    def build(self) -> None:
        self._url = ""                # viewer URL of the last open
        self._busy = False
        b = self.body
        b.grid_rowconfigure(2, weight=1)

        # -- drop zone ---------------------------------------------------
        self._border = ("gray60", "gray45")
        zone = ctk.CTkFrame(b, border_width=2, corner_radius=10,
                            border_color=self._border)
        zone.grid(row=0, column=0, sticky="ew", padx=PAD, pady=PAD)
        zone.grid_columnconfigure(0, weight=1)
        self.drop_lbl = ctk.CTkLabel(zone, text=_DROP_TEXT,
                                     font=ctk.CTkFont(size=16, weight="bold"))
        self.drop_lbl.grid(row=0, column=0, pady=(16, 6))
        btns = ctk.CTkFrame(zone, fg_color="transparent")
        btns.grid(row=1, column=0, pady=(0, 16))
        ctk.CTkButton(btns, text="Open folder…", width=120,
                      command=self._pick_folder).pack(side="left", padx=6)
        ctk.CTkButton(btns, text="Open files…", width=110,
                      command=self._pick_files).pack(side="left", padx=6)
        self._zone = zone
        ok = False
        for w in (zone, self.drop_lbl, btns):
            ok = self.app.enable_drop(w, self._open_paths, self._enter,
                                      self._leave) or ok
        if not ok:
            self.drop_lbl.configure(text="Open a folder or files to view")

        # -- status + actions --------------------------------------------
        bar = ctk.CTkFrame(b, fg_color="transparent")
        bar.grid(row=1, column=0, sticky="ew", padx=PAD)
        self.status = ctk.CTkLabel(bar, text="Nothing open.",
                                   text_color=MUTED, anchor="w")
        self.status.pack(side="left")
        self.clear_btn = ctk.CTkButton(bar, text="Clear", width=70,
                                       fg_color="gray40", hover_color="gray30",
                                       command=self._clear, state="disabled")
        self.clear_btn.pack(side="right")
        self.study_btn = ctk.CTkButton(bar, text="Open selected study",
                                       width=160, command=self._open_selected,
                                       state="disabled")
        self.study_btn.pack(side="right", padx=6)
        self.again_btn = ctk.CTkButton(bar, text="Open all again", width=130,
                                       command=self._open_again,
                                       state="disabled")
        self.again_btn.pack(side="right")

        # -- studies -----------------------------------------------------
        # The shared sortable table (patient details stay on screen only).
        self.table = SortableTable(b, _COLUMNS, filter_box=False,
                                   selection_bar=False, selectmode="browse",
                                   on_select=lambda _ids: self._sync_buttons())
        self.table.grid(row=2, column=0, sticky="nsew", padx=PAD, pady=PAD)
        for col in ("patient", "desc"):
            self.table.stretch_column(col)
        self.tree = self.table.tree
        self.tree.bind("<Double-1>", lambda _e: self._open_selected())
        self.app.enable_drop(self.tree, self._open_paths, self._enter,
                             self._leave)

    # -- input -----------------------------------------------------------
    def _enter(self) -> None:
        self._zone.configure(border_color="#4f9dde")
        self.drop_lbl.configure(text="↓   Release to open in the viewer")

    def _leave(self) -> None:
        self._zone.configure(border_color=self._border)
        self.drop_lbl.configure(text=_DROP_TEXT)

    def _pick_folder(self) -> None:
        d = filedialog.askdirectory(title="Folder to view")
        if d:
            self._open_paths([d])

    def _pick_files(self) -> None:
        fs = filedialog.askopenfilenames(
            title="DICOM files to view",
            filetypes=[("DICOM", "*.dcm *.dic *.ima"), ("All files", "*.*")])
        if fs:
            self._open_paths(list(fs))

    # -- open ------------------------------------------------------------
    def _open_paths(self, paths) -> None:
        if self._busy:
            return
        if not ohif.available():
            messagebox.showerror(
                "Viewer", "The OHIF viewer is not bundled with this build.\n\n"
                "Developers: run  python scripts/fetch_ohif.py", parent=self)
            return
        self._busy = True
        self.status.configure(text="Reading headers…", text_color=MUTED)

        def work():
            files = ohif.collect(paths)
            if not files:
                raise ValueError("No DICOM files found there.")
            return ohif.prepare(files)

        def done(result):
            self._busy = False
            self._url, m = result
            self._show(m)
            ohif.open_window(self._url)
            log.info("Viewer: opened %d object(s) in %d study(ies)%s",
                     m.instance_count, len(m.studies),
                     f", {m.skipped} skipped" if m.skipped else "")

        def err(exc, _tb):
            self._busy = False
            self.status.configure(text="Nothing opened.", text_color=MUTED)
            messagebox.showerror("Viewer", str(exc), parent=self)

        run_threaded(self, work, done, err)

    def _show(self, m) -> None:
        n_series = 0
        rows = []
        for st in m.studies:
            n_series += len(st["series"])
            rows.append((st["StudyInstanceUID"], {
                "patient": st.get("PatientName", ""),
                "pid": st.get("PatientID", ""),
                "date": _date(st.get("StudyDate")),
                "desc": st.get("StudyDescription", ""),
                "mod": st.get("Modalities", ""),
                "series": len(st["series"]),
                "images": st.get("NumInstances", 0)}, None))
        self.table.set_rows(rows)
        text = (f"Opened {len(m.studies)} study(ies), {n_series} series, "
                f"{m.instance_count:,} image object(s) in the viewer.")
        if m.skipped:
            text += f"  {m.skipped:,} file(s) skipped (no displayable image)."
        self.status.configure(text=text, text_color=("gray10", "gray90"))
        if len(m.studies) == 1:
            self.table.select([m.studies[0]["StudyInstanceUID"]])
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        have = "normal" if self._url else "disabled"
        self.again_btn.configure(state=have)
        self.clear_btn.configure(state=have)
        self.study_btn.configure(
            state="normal" if self._url and self.tree.selection()
            else "disabled")

    def _open_again(self) -> None:
        if self._url:
            ohif.open_window(self._url)

    def _open_selected(self) -> None:
        sel = self.tree.selection()
        if self._url and sel:
            ohif.open_window(ohif.study_url(self._url, sel[0]))

    def _clear(self) -> None:
        self._url = ""
        self.table.clear()
        self.status.configure(text="Nothing open.", text_color=MUTED)
        self._sync_buttons()
