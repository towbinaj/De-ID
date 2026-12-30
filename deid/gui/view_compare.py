"""Tag Compare view: diff the DICOM tags of two images, series or studies.

Ported from the DICOM Toolkit's Tag Compare. Handy for checking a de-id result:
put an original on side A and its de-identified copy on side B and see exactly
which tags changed, were removed or were added.

For series/study modes each side loads a folder (the same folder or different
ones) and a per-side dropdown picks the series/study, so mixed exports can be
compared group by group. In Images mode either side may be a Tag Lister CSV
export (a saved header). Results are the shared sortable table (click a column
to sort; rows coloured by diff status). Tag values may be PHI: the diff is shown
on screen and written only to a CSV the user chooses - never to the log.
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
from .table import SortableTable
from .theme import MUTED
from .widgets import run_threaded, toggle_row, PAD

# Shorter labels so the class filter row fits the window.
_SHORT = {tagclass.EQUIPMENT: "Equip.", tagclass.FRAME: "Frame"}

log = get_logger("compare")

_MODES = {"Images (2 files)": "images", "Series": "series", "Studies": "studies"}
_STATUS = {"different": "DIFF", "only_a": "A only", "only_b": "B only",
           "same": "same"}
# Row colour by diff status (amber = changed, blues = present on one side).
_DIFF_COLOR = {"different": "#d9a441", "only_a": "#7b8ce0",
               "only_b": "#b483d9", "same": ""}
# "phi" is hidden unless Flag PHI is on (as in Tag Lister).
_COLS = [
    ("v", "V", 34, "str", "center"),
    ("phi", "PHI", 46, "str", "center"),
    ("status", "Status", 80, "str"),
    ("cls", "Class", 110, "str"),
    ("tag", "Tag", 110, "str"),
    ("keyword", "Keyword", 220, "str"),
    ("a", "A", 240, "str"),
    ("b", "B", 240, "str"),
]


def _tag_of(tag: str):
    """``(group, element)`` from "(gggg,eeee)", else None."""
    m = tagclass._TAG_RE.search(tag or "")
    return (int(m.group(1), 16), int(m.group(2), 16)) if m else None


class CompareView(View):
    key = "compare"
    title = "Tag Compare"
    description = ("Diff the tags of two images, series or studies - e.g. an "
                   "original vs. its de-identified copy.")

    def build(self) -> None:
        self._paths = {"a": [], "b": []}
        self._groups = {"a": [], "b": []}
        self._diff: list = []
        self._summ = {"a": None, "b": None}
        b = self.body
        b.grid_rowconfigure(0, weight=1)
        stack = PaneStack(b, self.app, "compare")
        stack.grid(row=0, column=0, sticky="nsew", pady=(4, 0))

        top = ctk.CTkFrame(stack.add("files", "What to compare"))
        top.grid(row=0, column=0, sticky="ew", pady=(0, 4))
        top.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(top, text="Compare").grid(row=0, column=0, padx=PAD,
                                               pady=PAD, sticky="w")
        self.mode = ctk.CTkOptionMenu(top, values=list(_MODES),
                                      command=lambda _v: self._mode_changed())
        self.mode.grid(row=0, column=1, sticky="w", pady=PAD)

        self.sel, self.lbl = {}, {}
        r = 1
        for side in ("a", "b"):
            ctk.CTkButton(top, text=f"Choose {side.upper()}…", width=110,
                          command=lambda s=side: self._choose(s)).grid(
                row=r, column=0, padx=PAD, pady=(0, 2))
            self.lbl[side] = ctk.CTkLabel(
                top, text=f"({side.upper()} not set - choose or drop here)",
                text_color=MUTED, anchor="w")
            self.lbl[side].grid(row=r, column=1, sticky="ew", padx=PAD,
                                pady=(0, 2))
            self.sel[side] = ctk.CTkOptionMenu(top, values=["(load a folder)"],
                                               dynamic_resizing=False, width=460)
            self.sel[side].grid(row=r + 1, column=1, sticky="w", padx=PAD,
                                pady=(0, PAD))
            self.app.enable_drop(self.lbl[side],
                                 lambda p, s=side: self._set(s, p))
            r += 2

        bar = ctk.CTkFrame(stack.bar(), fg_color="transparent")
        bar.grid(row=0, column=0, sticky="ew")
        filters = stack.add("filters", "Filters")
        self.cmp_btn = ctk.CTkButton(bar, text="Compare", command=self._run)
        self.cmp_btn.pack(side="left")
        self.only_diff = ctk.CTkCheckBox(bar, text="Only differences",
                                         command=self._render)
        self.only_diff.select()
        self.only_diff.pack(side="left", padx=PAD)
        ctk.CTkButton(bar, text="Export CSV…", width=120,
                      command=self._export).pack(side="right")
        self.search = ctk.CTkEntry(bar, placeholder_text="filter text…",
                                   width=220)
        self.search.pack(side="right", padx=PAD)
        self.search.bind("<KeyRelease>", lambda _e: self._render())

        cb_row, self.class_vars = toggle_row(
            filters, "Class:", [(c, _SHORT.get(c, c)) for c in tagclass.CLASSES],
            self._render,
            all_none=True)
        cb_row.grid(row=2, column=0, sticky="ew", pady=(2, 0))

        sb, self.status_vars = toggle_row(
            filters, "VR status:",
            [(k, f"{validity.ICONS[k]} {validity.LABELS[k]}")
             for k in validity.CATEGORIES], self._render)
        sb.grid(row=3, column=0, sticky="ew", pady=(2, 0))

        # PHI flagging, as in Tag Lister: mark the tags that carry identity
        # and show only the chosen types.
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

        res = stack.bar(weight=1, minimum=120)
        res.grid_rowconfigure(0, weight=1)
        self.table = SortableTable(res, _COLS, filter_box=False,
                                   selection_bar=False, selectmode="extended",
                                   height=16, hscroll=True)
        for col in ("keyword", "a", "b"):
            self.table.stretch_column(col)
        self.table.grid(row=0, column=0, sticky="nsew", pady=(4, 2))
        for key, col in _DIFF_COLOR.items():
            if col:
                self.table.tag_style(f"d_{key}", foreground=col)
        for cat, col in phitags.COLORS.items():
            self.table.tag_style(f"phi_{cat}", foreground=col)
        self.table.set_visible_columns(
            [c[0] for c in _COLS if c[0] != "phi"])
        self.summary = ctk.CTkLabel(res, text="", anchor="w", text_color=MUTED)
        self.summary.grid(row=1, column=0, sticky="w", pady=(0, 4))
        wrap_to_width(res, self.summary)

        self._mode_changed()

    # -- mode / loading --------------------------------------------------
    def _mode(self) -> str:
        return _MODES[self.mode.get()]

    def _mode_changed(self) -> None:
        self._paths = {"a": [], "b": []}
        self._groups = {"a": [], "b": []}
        picks = self._mode() != "images"
        for side in ("a", "b"):
            self.lbl[side].configure(
                text=f"({side.upper()} not set - choose or drop here)",
                text_color=MUTED)
            if picks:
                self.sel[side].grid()
                self.sel[side].configure(values=["(load a folder)"])
                self.sel[side].set("(load a folder)")
            else:
                self.sel[side].grid_remove()

    def _choose(self, side: str) -> None:
        if self._mode() == "images":
            p = filedialog.askopenfilename(
                filetypes=[("DICOM or Tag Lister CSV", "*.dcm *.dic *.ima *.csv"),
                           ("All files", "*.*")])
            paths = [p] if p else []
        else:
            what = "series" if self._mode() == "series" else "study"
            d = filedialog.askdirectory(title=f"Folder for {side.upper()} "
                                              f"({what})")
            paths = [d] if d else []
        if paths:
            self._set(side, paths)

    def _set(self, side: str, paths) -> None:
        paths = [str(p) for p in paths]
        if not paths:
            return
        self._paths[side] = paths
        self.lbl[side].configure(text=f"{side.upper()}: {Path(paths[0]).name}",
                                 text_color=("gray10", "gray90"))
        if self._mode() != "images":
            self._enumerate(side, paths)

    def _enumerate(self, side: str, paths) -> None:
        level = self._mode()
        self.sel[side].configure(values=["scanning…"])
        self.sel[side].set("scanning…")

        def work():
            return compare.enumerate_groups(paths, level)

        def done(groups):
            if self._mode() != level:     # mode changed while scanning
                return
            self._groups[side] = groups
            labels = [g.label for g in groups] or ["(no DICOM found)"]
            self.sel[side].configure(values=labels)
            self.sel[side].set(labels[0])

        def err(exc, tb):
            self.sel[side].configure(values=[f"error: {exc}"])
            self.sel[side].set(f"error: {exc}")

        run_threaded(self, work, done, err)

    # -- compare ---------------------------------------------------------
    def _resolve(self, side: str):
        """``(payload, SideSummary)`` for a side, read on the UI thread.
        ``payload`` is a pydicom Dataset, or a ``{(g,e): (keyword, value, vr)}``
        tag map when the side is a Tag Lister CSV export (Images mode)."""
        mode = self._mode()
        paths = self._paths[side]
        if not paths:
            raise ValueError(f"Choose {side.upper()} first.")
        if mode == "images":
            if str(paths[0]).lower().endswith(".csv"):
                return compare.read_tags_snapshot(paths[0])
            ds = compare.read_one(paths[0])
            return ds, compare.SideSummary(label=side.upper(), instances=1,
                                           series=1, studies=1)
        sel = self.sel[side].get()
        g = next((x for x in self._groups[side] if x.label == sel), None)
        if g is None:
            raise ValueError(f"Pick a {mode[:-1]} for {side.upper()}.")
        return g.representative, compare.SideSummary(
            label=side.upper(), instances=g.instances,
            series=(1 if mode == "series" else g.series), studies=1)

    def _run(self) -> None:
        try:
            pa, sa = self._resolve("a")
            pb, sb = self._resolve("b")
        except Exception as exc:  # noqa: BLE001 - unreadable file / bad CSV
            self._message(str(exc))
            return
        self.cmp_btn.configure(state="disabled")
        self._message("Comparing…")

        def tags(payload):
            return payload if isinstance(payload, dict) else \
                compare.dataset_tags(payload)

        def work():
            return compare.diff_maps(tags(pa), tags(pb)), sa, sb

        def done(result):
            self._diff, self._summ["a"], self._summ["b"] = result
            counts = self._counts()
            # Counts only - never tag values (may be PHI).
            log.info("Tag Compare: %d different, %d A-only, %d B-only, %d same",
                     counts["different"], counts["only_a"], counts["only_b"],
                     counts["same"])
            self._render()
            self.cmp_btn.configure(state="normal")

        def err(exc, tb):
            self._message(f"[ERROR] {exc}")
            self.cmp_btn.configure(state="normal")

        run_threaded(self, work, done, err)

    def _counts(self) -> dict:
        counts = {"different": 0, "only_a": 0, "only_b": 0, "same": 0}
        for r in self._diff:
            counts[r.status] += 1
        return counts

    def _render(self) -> None:
        if not self._diff:
            self.table.clear()
            return
        only_diff = bool(self.only_diff.get())
        sel = {c for c, v in self.class_vars.items() if v.get()}
        sel_status = {k for k, v in self.status_vars.items() if v.get()}
        terms = [t for t in self.search.get().lower().split() if t]
        phi_on = bool(self.phi_chk.get())
        sel_phi = ({c for c, v in self.phi_type_vars.items() if v.get()}
                   if phi_on else set())
        self.table.set_visible_columns(
            [c[0] for c in _COLS if phi_on or c[0] != "phi"])
        phi_counts = {phitags.IDENTITY: 0, phitags.QUASI: 0,
                      phitags.POSSIBLE: 0}
        rows = []
        for idx, r in enumerate(self._diff):
            if only_diff and r.status == "same":
                continue
            if r.cls not in sel or r.validity not in sel_status:
                continue
            hay = f"{r.tag} {r.keyword} {r.a} {r.b} {r.cls}".lower()
            if not all(t in hay for t in terms):
                continue
            cat = None
            if phi_on:
                ge = _tag_of(r.tag)
                cat = (phitags.classify(ge[0], ge[1], r.vr, r.keyword)[0]
                       if ge else phitags.CLEAR)
                if cat not in sel_phi:
                    continue
                phi_counts[cat] += 1
            vals = {"v": validity.ICONS[r.validity],
                    "phi": phitags.ICONS[cat] if phi_on else "",
                    "status": _STATUS[r.status], "cls": r.cls, "tag": r.tag,
                    "keyword": r.keyword, "a": r.a, "b": r.b}
            rows.append((idx, vals, f"phi_{cat}" if phi_on
                         else f"d_{r.status}"))
        self.table.set_rows(rows)
        c = self._counts()
        sa, sb = self._summ["a"], self._summ["b"]
        text = (f"A: {sa.instances} img   |   B: {sb.instances} img   |   "
                f"{c['different']} different, {c['only_a']} A-only, "
                f"{c['only_b']} B-only, {c['same']} same")
        if phi_on:
            text += (f"   |   PHI: {phi_counts[phitags.IDENTITY]} direct, "
                     f"{phi_counts[phitags.QUASI]} quasi, "
                     f"{phi_counts[phitags.POSSIBLE]} review (shown)")
        self.summary.configure(text=text)

    def _message(self, text: str) -> None:
        self.table.clear()
        self.summary.configure(text=text)

    def _export(self) -> None:
        if not self._diff:
            messagebox.showinfo("Tag Compare", "Nothing to export - run a "
                                "compare first.", parent=self)
            return
        path = filedialog.asksaveasfilename(
            title="Export comparison", defaultextension=".csv",
            filetypes=[("CSV", "*.csv")], initialfile="comparison.csv")
        if not path:
            return
        try:
            # The single formula-injection-safe export path (engine-owned).
            compare.write_csv(self._diff, path)
        except OSError as exc:
            messagebox.showerror("Tag Compare", f"Export failed:\n{exc}",
                                 parent=self)
            return
        log.info("Tag Compare: exported %d row(s)", len(self._diff))
        messagebox.showinfo(
            "Tag Compare", f"Exported {len(self._diff)} row(s) to:\n{path}\n\n"
            "This file holds tag values - treat it as PHI unless both sides "
            "were already de-identified.", parent=self)
