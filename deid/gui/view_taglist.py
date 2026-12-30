"""Tag Lister view: inspect one DICOM header, filter it, flag PHI, export it.

Ported from the DICOM Toolkit's Tag Lister. Drop/open a file, or a folder
(subfolders are searched) and step through the DICOM files found. The listing is
filtered by search text, information-model class and VR validity, and can flag
which tags carry identity (PS3.15-grounded, ``engine/phitags.py``).

The listing is the shared sortable table (``gui/table.py``): click a column to
sort; rows are coloured by VR status, or by PHI category when flagging PHI.
Tag values may be PHI: they live only in that on-screen table (never mirrored
to the log file) and only element counts are logged.
"""

from __future__ import annotations

from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk

from ..engine import compare, phitags, tagclass, validity
from ..logging_setup import get_logger
from .base import View
from .layout import wrap_to_width
from .panes import PaneStack
from .theme import MUTED
from .table import SortableTable
from .widgets import run_threaded, toggle_row, PAD

# Shorter labels so the class filter row fits the window.
_SHORT = {tagclass.EQUIPMENT: "Equip.", tagclass.FRAME: "Frame"}

log = get_logger("taglist")

# Results table. "phi" is hidden unless Flag PHI is on.
_COLS = [
    ("status", "St", 38, "str", "center"),
    ("phi", "PHI", 46, "str", "center"),
    ("cls", "Class", 110, "str"),
    ("tag", "Tag", 150, "str"),
    ("vr", "VR", 46, "str"),
    ("keyword", "Keyword", 230, "str"),
    ("value", "Value", 360, "str"),
]


class TagListView(View):
    key = "taglist"
    title = "Tag Lister"
    description = ("Inspect a DICOM header. Drop a file, or a folder (subfolders "
                   "are searched) and step through the files found.")

    def build(self) -> None:
        self._rows: list = []        # parsed tag rows of the loaded file
        self._path: Path | None = None
        self._found: list[Path] = []  # files found in the opened folder
        self._idx = 0

        b = self.body
        b.grid_rowconfigure(0, weight=1)
        stack = PaneStack(b, self.app, "taglist")
        stack.grid(row=0, column=0, sticky="nsew")
        head = stack.bar()

        bar = ctk.CTkFrame(head, border_width=2,
                           border_color=("gray60", "gray45"), corner_radius=10)
        bar.grid(row=0, column=0, sticky="ew", pady=PAD)
        ctk.CTkButton(bar, text="Open file…", width=100,
                      command=self._open).pack(side="left", padx=6, pady=8)
        ctk.CTkButton(bar, text="Open folder…", width=110,
                      command=self._open_folder).pack(side="left", padx=2,
                                                      pady=8)
        self.prev_btn = ctk.CTkButton(bar, text="◀", width=32,
                                      command=lambda: self._step(-1))
        self.next_btn = ctk.CTkButton(bar, text="▶", width=32,
                                      command=lambda: self._step(1))
        self.path_lbl = ctk.CTkLabel(bar, text="…or drag a file or folder here",
                                     text_color=MUTED, anchor="w")
        self.path_lbl.pack(side="left", padx=PAD)
        ctk.CTkButton(bar, text="Clear", width=70,
                      command=self._clear).pack(side="right", padx=6, pady=8)
        # A formula-safe CSV snapshot that Tag Compare can load as one side.
        ctk.CTkButton(bar, text="Export tags…", width=120,
                      command=self._export).pack(side="right", padx=2, pady=8)

        def enter():
            bar.configure(border_color="#4f9dde")

        def leave():
            bar.configure(border_color=("gray60", "gray45"))

        if self.app.enable_drop(bar, self._on_drop, enter, leave):
            self.app.enable_drop(self.path_lbl, self._on_drop, enter, leave)
        else:
            self.path_lbl.configure(text="")

        # Search across any column (tag, VR, keyword, value, class).
        sb = ctk.CTkFrame(head, fg_color="transparent")
        sb.grid(row=1, column=0, sticky="ew")
        filters = stack.add("filters", "Filters")
        sb.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(sb, text="Search").grid(row=0, column=0, padx=(0, PAD))
        self.search = ctk.CTkEntry(
            sb, placeholder_text="filter tag / VR / keyword / value (e.g. 0010, "
            "PatientName, CT) - space-separated terms all match")
        self.search.grid(row=0, column=1, sticky="ew")
        self.search.bind("<KeyRelease>", lambda _e: self._render())
        self.match_lbl = ctk.CTkLabel(sb, text="", text_color=MUTED, width=140)
        self.match_lbl.grid(row=0, column=2, padx=PAD)

        cb_row, self.class_vars = toggle_row(
            filters, "Class:", [(c, _SHORT.get(c, c)) for c in tagclass.CLASSES],
            self._render,
            all_none=True)
        cb_row.grid(row=2, column=0, sticky="ew", pady=(2, 0))

        vb, self.status_vars = toggle_row(
            filters, "VR status:",
            [(k, f"{validity.ICONS[k]} {validity.LABELS[k]}")
             for k in validity.CATEGORIES], self._render)
        vb.grid(row=3, column=0, sticky="ew", pady=(2, 0))

        # PHI flagging: mark tags that carry identity, filtered to chosen types.
        pb = ctk.CTkFrame(filters, fg_color="transparent")
        pb.grid(row=4, column=0, sticky="ew", pady=(2, 0))
        self.phi_chk = ctk.CTkCheckBox(pb, text="⚑ Flag PHI",
                                       command=self._render)
        self.phi_chk.pack(side="left", padx=(0, PAD))
        ctk.CTkLabel(pb, text="type:").pack(side="left")
        self.phi_type_vars = {}
        for cat in (phitags.IDENTITY, phitags.QUASI, phitags.POSSIBLE):
            cb = ctk.CTkCheckBox(pb, width=20, command=self._render,
                                 text=f"{phitags.ICONS[cat]} "
                                      f"{phitags.LABELS[cat]}")
            cb.select()
            cb.pack(side="left", padx=4)
            self.phi_type_vars[cat] = cb

        # Summary strip (PHI legend / messages) above the shared table. Tag
        # values live only in the table - never mirrored to the log file.
        res = stack.bar(weight=1, minimum=120)
        res.grid_rowconfigure(1, weight=1)
        self.summary = ctk.CTkLabel(res, text="", text_color=MUTED, anchor="w",
                                    justify="left")
        self.summary.grid(row=0, column=0, sticky="ew")
        wrap_to_width(res, self.summary)
        self.table = SortableTable(res, _COLS, filter_box=False,
                                   selection_bar=False, selectmode="extended",
                                   height=16, hscroll=True)
        self.table.stretch_column("value")
        self.table.grid(row=1, column=0, sticky="nsew", pady=(2, 4))
        for key, col in validity.COLORS.items():
            if col:
                self.table.tag_style(f"st_{key}", foreground=col)
        for cat, col in phitags.COLORS.items():
            self.table.tag_style(f"phi_{cat}", foreground=col)
        self.table.set_visible_columns(
            [c[0] for c in _COLS if c[0] != "phi"])

    # -- loading ---------------------------------------------------------
    def _on_drop(self, dropped: list) -> None:
        self._ingest([Path(p) for p in dropped])

    def _open(self) -> None:
        p = filedialog.askopenfilename(
            title="Select a DICOM file",
            filetypes=[("DICOM", "*.dcm *.dic *.ima"), ("All files", "*.*")])
        if p:
            self._ingest([Path(p)])

    def _open_folder(self) -> None:
        d = filedialog.askdirectory(title="Select a folder of DICOM files")
        if d:
            self._ingest([Path(d)])

    def _ingest(self, paths: list) -> None:
        """A file loads directly; a folder is searched recursively and its
        first DICOM loaded (◀ ▶ step through the rest)."""
        files = [p for p in paths if p.is_file()]
        if files:
            self._set_found(files)
            return
        folders = [p for p in paths if p.is_dir()]
        if not folders:
            return
        self.path_lbl.configure(text="Scanning folder…")

        def work():
            found = compare.expand_sources(folders)
            # Prefer real instances over a DICOMDIR index.
            non_dir = [f for f in found if f.name.upper() != "DICOMDIR"]
            return sorted(non_dir or found, key=lambda f: str(f).lower())

        def done(found):
            if not found:
                self.path_lbl.configure(text="")
                self._message("No DICOM files found in the folder "
                              "(subfolders were searched too).")
                return
            self._set_found(found)

        def err(exc, tb):
            self.path_lbl.configure(text="")
            self._message(f"[ERROR] {exc}")

        run_threaded(self, work, done, err)

    def _set_found(self, files: list) -> None:
        self._found = list(files)
        self._idx = 0
        if len(self._found) > 1:
            self.prev_btn.pack(side="left", padx=(8, 2), pady=8,
                               after=self.path_lbl)
            self.next_btn.pack(side="left", padx=2, pady=8, after=self.prev_btn)
            # Keep the label after the arrows so they don't move as it changes.
            self.path_lbl.pack_forget()
            self.path_lbl.pack(side="left", padx=PAD, after=self.next_btn)
        else:
            self.prev_btn.pack_forget()
            self.next_btn.pack_forget()
        self._load(self._found[0])

    def _step(self, delta: int) -> None:
        if not self._found:
            return
        self._idx = (self._idx + delta) % len(self._found)
        self._load(self._found[self._idx])

    def _clear(self) -> None:
        self._rows, self._path, self._found, self._idx = [], None, [], 0
        self.prev_btn.pack_forget()
        self.next_btn.pack_forget()
        self.table.clear()
        self.summary.configure(text="")
        self.search.delete(0, "end")
        for v in (*self.class_vars.values(), *self.status_vars.values(),
                  *self.phi_type_vars.values()):
            v.select()
        self.phi_chk.deselect()
        self.match_lbl.configure(text="")
        self.path_lbl.configure(text="")

    def _load(self, path: Path) -> None:
        self._path = path
        note = (f"  ({self._idx + 1} of {len(self._found):,})"
                if len(self._found) > 1 else "")
        self.path_lbl.configure(text=f"{path.name}{note}",
                                text_color=("gray10", "gray90"))

        def work():
            return compare.list_tags(path)

        def done(rows):
            if path != self._path:      # a newer step superseded this read
                return
            self._rows = rows
            # Count only - never tag values or file names (may be PHI).
            log.info("Tag Lister: listed %d element(s)", len(rows))
            self._render()

        def err(exc, tb):
            if path != self._path:
                return
            self._rows = []
            self._message(f"[ERROR] Not readable as DICOM: {exc}")

        run_threaded(self, work, done, err)

    # -- export ----------------------------------------------------------
    def _export(self) -> None:
        """The whole header, untruncated (filters only affect the view), as a
        formula-safe CSV that Tag Compare can load as one side."""
        if not self._path or not self._rows:
            messagebox.showinfo("Tag Lister", "Load a DICOM file first.",
                                parent=self)
            return
        out = filedialog.asksaveasfilename(
            title="Export tag listing", defaultextension=".csv",
            filetypes=[("CSV", "*.csv")],
            initialfile=f"{self._path.stem}_tags.csv")
        if not out:
            return
        src = self._path

        def work():
            rows = compare.list_tags(src, max_value_len=None)
            compare.write_tags_csv(rows, out)
            return len(rows)

        def done(n):
            log.info("Tag Lister: exported %d element(s)", n)
            messagebox.showinfo(
                "Tag Lister",
                f"Exported {n} element(s) to:\n{out}\n\nThis file holds the "
                "header's tag values - treat it as PHI unless the source was "
                "already de-identified.", parent=self)

        def err(exc, tb):
            messagebox.showerror("Tag Lister", f"Export failed:\n{exc}",
                                 parent=self)

        run_threaded(self, work, done, err)

    # -- render ----------------------------------------------------------
    @staticmethod
    def _row_tag(row):
        m = tagclass._TAG_RE.search(row.tag or "")
        return (int(m.group(1), 16), int(m.group(2), 16)) if m else None

    def _message(self, text: str) -> None:
        self.table.clear()
        self.summary.configure(text=text)
        self.match_lbl.configure(text="")

    def _render(self) -> None:
        """Fill the table, filtered by the search terms (all must match
        somewhere in a row) AND the chosen classes / statuses / PHI types."""
        if not self._rows:
            return
        terms = [t for t in self.search.get().lower().split() if t]
        sel = {c for c, v in self.class_vars.items() if v.get()}
        sel_status = {k for k, v in self.status_vars.items() if v.get()}
        phi_on = bool(self.phi_chk.get())
        sel_phi = ({c for c, v in self.phi_type_vars.items() if v.get()}
                   if phi_on else set())
        self.table.set_visible_columns(
            [c[0] for c in _COLS if phi_on or c[0] != "phi"])
        counts = {phitags.IDENTITY: 0, phitags.QUASI: 0, phitags.POSSIBLE: 0}
        rows = []
        for idx, r in enumerate(self._rows):
            cls = tagclass.classify_tag_str(r.tag)
            if cls not in sel:
                continue
            st = validity.status(r.vr, r.value)
            if st not in sel_status:
                continue
            hay = f"{r.tag} {r.vr} {r.keyword} {r.value} {cls}".lower()
            if not all(t in hay for t in terms):
                continue
            cat = None
            if phi_on:
                ge = self._row_tag(r)
                cat = (phitags.classify(ge[0], ge[1], r.vr, r.keyword)[0]
                       if ge else phitags.CLEAR)
                if cat not in sel_phi:
                    continue
                counts[cat] += 1
            vals = {"status": validity.ICONS[st],
                    "phi": phitags.ICONS[cat] if phi_on else "",
                    "cls": cls, "tag": r.tag, "vr": r.vr,
                    "keyword": r.keyword, "value": r.value}
            rows.append((idx, vals, f"phi_{cat}" if phi_on else f"st_{st}"))
        self.table.set_rows(rows)
        shown = len(rows)
        if phi_on:
            legend = "   ".join(f"{phitags.ICONS[c]} {phitags.LABELS[c]}"
                                for c in (phitags.IDENTITY, phitags.QUASI,
                                          phitags.POSSIBLE))
            self.summary.configure(
                text=f"[PHI]  {legend}   —   {counts[phitags.IDENTITY]} "
                     f"direct, {counts[phitags.QUASI]} quasi, "
                     f"{counts[phitags.POSSIBLE]} review")
        else:
            self.summary.configure(text="")
        total = len(self._rows)
        filtered = (bool(terms) or len(sel) < len(self.class_vars)
                    or len(sel_status) < len(self.status_vars) or phi_on)
        self.match_lbl.configure(
            text=f"{shown} of {total}" if filtered else f"{total} element(s)")
