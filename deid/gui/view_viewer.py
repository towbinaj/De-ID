"""Viewer: drop an image, series, study or folder and open it in OHIF.

Unlike the DICOM Toolkit's Preview tab there is no thumbnail step: a drop (or
Folder… / Files…) reads the headers and lists the studies found. One study
opens in the bundled OHIF viewer straight away; with several, the "When
several studies are dropped" choice either opens them all or waits for the
user to pick one or more from the list (remembered in Settings as
``viewer_on_drop``).

The list shows patient/study details (possible PHI) on screen only; the log
gets counts.
"""

from __future__ import annotations

from tkinter import filedialog, messagebox

import customtkinter as ctk

from .. import ohif
from ..logging_setup import get_logger
from .base import View
from .panes import PaneStack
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
_ON_DROP = {"Open all studies": "open", "Pick from list": "pick"}


def _date(v) -> str:
    v = str(v or "")
    return f"{v[:4]}-{v[4:6]}-{v[6:8]}" if len(v) == 8 and v.isdigit() else v


class ViewerView(View):
    key = "viewer"
    title = "Viewer"
    description = ("Open DICOM in the built-in OHIF viewer (runs locally, "
                   "offline). Drop anything from one image to a folder of "
                   "studies; open them all or pick which to view.")

    def build(self) -> None:
        self._url = ""                # viewer URL of the last open
        self._busy = False
        b = self.body
        b.grid_rowconfigure(0, weight=1)
        stack = PaneStack(b, self.app, "viewer")
        stack.grid(row=0, column=0, sticky="nsew", pady=(4, 0))

        # -- drop zone ---------------------------------------------------
        self._border = ("gray60", "gray45")
        zone = ctk.CTkFrame(stack.add("open", "Open images"), border_width=2, corner_radius=10,
                            border_color=self._border)
        zone.grid(row=0, column=0, sticky="ew", pady=(0, 4))
        zone.grid_columnconfigure(0, weight=1)
        self.drop_lbl = ctk.CTkLabel(zone, text=_DROP_TEXT,
                                     font=ctk.CTkFont(size=16, weight="bold"))
        self.drop_lbl.grid(row=0, column=0, pady=(16, 6))
        btns = ctk.CTkFrame(zone, fg_color="transparent")
        btns.grid(row=1, column=0, pady=(0, 8))
        ctk.CTkButton(btns, text="Open folder…", width=120,
                      command=self._pick_folder).pack(side="left", padx=6)
        ctk.CTkButton(btns, text="Open files…", width=110,
                      command=self._pick_files).pack(side="left", padx=6)
        mode = ctk.CTkFrame(zone, fg_color="transparent")
        mode.grid(row=2, column=0, pady=(0, 12))
        ctk.CTkLabel(mode, text="When several studies are dropped:",
                     text_color=MUTED).pack(side="left", padx=(0, 8))
        cur = self.app.settings.viewer_on_drop
        self.mode_btn = ctk.CTkSegmentedButton(
            mode, values=list(_ON_DROP), command=self._set_mode)
        self.mode_btn.set(next((k for k, v in _ON_DROP.items() if v == cur),
                               "Pick from list"))
        self.mode_btn.pack(side="left")
        self._zone = zone
        ok = False
        for w in (zone, self.drop_lbl, btns):
            ok = self.app.enable_drop(w, self._open_paths, self._enter,
                                      self._leave) or ok
        if not ok:
            self.drop_lbl.configure(text="Open a folder or files to view")

        # -- status + actions --------------------------------------------
        bar = ctk.CTkFrame(stack.bar(), fg_color="transparent")
        bar.grid(row=0, column=0, sticky="ew")
        self.clear_btn = ctk.CTkButton(bar, text="Clear", width=70,
                                       fg_color="gray40", hover_color="gray30",
                                       command=self._clear, state="disabled")
        self.clear_btn.pack(side="right")
        self.study_btn = ctk.CTkButton(bar, text="Open selected",
                                       width=130, command=self._open_selected,
                                       state="disabled")
        self.study_btn.pack(side="right", padx=6)
        self.again_btn = ctk.CTkButton(bar, text="Open all", width=100,
                                       command=self._open_again,
                                       state="disabled")
        self.again_btn.pack(side="right")
        # Packed after the buttons so a long message never pushes them off.
        self.status = ctk.CTkLabel(bar, text="Nothing open.",
                                   text_color=MUTED, anchor="w",
                                   justify="left")
        self.status.pack(side="left", fill="x", expand=True)
        # Wrap the message to the room the buttons leave rather than clip it.
        self._bar = bar
        bar.bind("<Configure>", lambda _e: self._wrap_status())

        # -- studies -----------------------------------------------------
        # The shared sortable table (patient details stay on screen only).
        # Ctrl/Shift-click picks several studies to open together.
        res = stack.bar(weight=1, minimum=120)
        res.grid_rowconfigure(0, weight=1)
        self.table = SortableTable(res, _COLUMNS, filter_box=False,
                                   selection_bar=False, selectmode="extended",
                                   on_select=lambda _ids: self._sync_buttons())
        self.table.grid(row=0, column=0, sticky="nsew", pady=4)
        for col in ("patient", "desc"):
            self.table.stretch_column(col)
        self.tree = self.table.tree
        self.tree.bind("<Double-1>", self._open_clicked)
        self.tree.bind("<Return>", lambda _e: self._open_selected())
        self.app.enable_drop(self.tree, self._open_paths, self._enter,
                             self._leave)

    def _wrap_status(self) -> None:
        btns = sum(w.winfo_width() for w in
                   (self.clear_btn, self.study_btn, self.again_btn)) + 24
        room = self._bar.winfo_width() - btns
        scale = ctk.ScalingTracker.get_widget_scaling(self.status)
        self.status.configure(wraplength=max(150, int(room / scale)))

    def _set_mode(self, label: str) -> None:
        self.app.settings.viewer_on_drop = _ON_DROP.get(label, "pick")
        self.app.settings.save()

    def _pick_mode(self) -> bool:
        return self.app.settings.viewer_on_drop != "open"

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
            from .. import components, paths as _paths
            text = components.unavailable_text("OHIF viewer", "fetch_ohif.py")
            if _paths.is_frozen():
                if messagebox.askyesno("Viewer", text + "\n\nRepair now?",
                                       icon="warning", parent=self):
                    self.app.start_repair()
            else:
                messagebox.showerror("Viewer", text, parent=self)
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
            opened = len(m.studies) == 1 or not self._pick_mode()
            self._show(m, opened)
            if opened:
                ohif.open_window(self._url)
            log.info("Viewer: %s %d object(s) in %d study(ies)%s",
                     "opened" if opened else "listed",
                     m.instance_count, len(m.studies),
                     f", {m.skipped} skipped" if m.skipped else "")

        def err(exc, _tb):
            self._busy = False
            self.status.configure(text="Nothing opened.", text_color=MUTED)
            messagebox.showerror("Viewer", str(exc), parent=self)

        run_threaded(self, work, done, err)

    def _show(self, m, opened: bool = True) -> None:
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
        found = (f"{len(m.studies)} study(ies), {n_series} series, "
                 f"{m.instance_count:,} image object(s)")
        text = (f"Opened {found} in the viewer." if opened else
                f"Found {found}. Pick studies (Ctrl/Shift-click) → "
                "Open selected, or double-click one.")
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
        n = len(self.tree.selection())
        self.study_btn.configure(
            text=f"Open selected ({n})" if n > 1 else "Open selected",
            state="normal" if self._url and n else "disabled")

    def _open_again(self) -> None:
        if self._url:
            ohif.open_window(self._url)

    def _open_selected(self) -> None:
        sel = list(self.tree.selection())
        if self._url and sel:
            ohif.open_window(ohif.study_url(self._url, sel))

    def _open_clicked(self, event) -> str | None:
        # Double-click opens the study under the pointer on its own.
        row = self.tree.identify_row(event.y)
        if self._url and row:
            ohif.open_window(ohif.study_url(self._url, row))
            return "break"
        return None

    def _clear(self) -> None:
        self._url = ""
        self.table.clear()
        self.status.configure(text="Nothing open.", text_color=MUTED)
        self._sync_buttons()
