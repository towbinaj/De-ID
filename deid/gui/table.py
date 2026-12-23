"""A reusable sortable / filterable results table (ttk.Treeview wrapper).

Ported from the DICOM Toolkit's ``gui/table.py`` so every results list in the
app looks and behaves the same: click a column header to sort (numeric /
alphabetic; click again to reverse), an optional substring filter box, an
optional external filter predicate, single- or multi-select, per-row colour /
background / font tags, and light/dark theming that follows the app.

Rows are supplied as ``(row_id, {col_id: text}, tag)`` where ``row_id`` is a
stable string the caller maps back to its own data and ``tag`` (a string, a
tuple of strings, or ``None``) selects styles configured via :meth:`tag_style`.

Extensions over the Toolkit widget (all optional): colours may be a
``(light, dark)`` pair and row *backgrounds* are supported; :meth:`set_rows`
keeps the selection and scroll position of rows that are still there;
:meth:`add_row` inserts one row cheaply (streamed results); a horizontal
scrollbar; per-column anchors (a fifth item in the column tuple).

Tag values can be PHI: they live only in this on-screen table - callers never
mirror them to the log.
"""

from __future__ import annotations

import re
import weakref
from tkinter import font as tkfont, ttk
from typing import Callable

import customtkinter as ctk

from .theme import MUTED, style_treeview
from .widgets import PAD

_NUM_RE = re.compile(r"-?\d+(?:\.\d+)?")

# (col_id, heading, width_px, sort_kind[, anchor]) - sort_kind "str" / "num".
Column = tuple

_TABLES: "weakref.WeakSet[SortableTable]" = weakref.WeakSet()

# With a horizontal scrollbar, columns are widened to fit their text. The
# widest of this many shown rows is measured (font.measure per cell), and a
# column never grows past FIT_MAX_PX.
FIT_ROWS = 2000
FIT_MAX_PX = 4000


def restyle_all() -> None:
    """Re-theme every table (after the appearance or text size changes)."""
    for t in list(_TABLES):
        try:
            t.restyle()
        except Exception:  # noqa: BLE001 - a destroyed widget
            pass


class SortableTable(ctk.CTkFrame):
    def __init__(self, master, columns: list, *, height: int = 12,
                 selectmode: str = "extended", on_select: Callable | None = None,
                 filter_box: bool = True, selection_bar: bool = True,
                 filter_label: str = "Filter", hscroll: bool = False,
                 sortable: bool = True, **kw):
        super().__init__(master, fg_color="transparent", **kw)
        self._columns = [tuple(c) for c in columns]
        self._kinds = {c[0]: c[3] for c in self._columns}
        self._rows: list[tuple] = []      # (row_id, {col: text}, tags)
        self._sort_col = ""
        self._sort_rev = False
        self._sortable = sortable
        self._on_select = on_select
        self._predicate: Callable | None = None
        self._tag_specs: dict[str, dict] = {}
        self._hscroll = hscroll
        self._stretch: set = set()

        self.grid_columnconfigure(0, weight=1)
        top_row = 0
        if filter_box or selection_bar:
            bar = ctk.CTkFrame(self, fg_color="transparent")
            bar.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 4))
            if filter_box:
                ctk.CTkLabel(bar, text=filter_label).pack(side="left",
                                                          padx=(0, 4))
                self.filter_entry = ctk.CTkEntry(
                    bar, width=240,
                    placeholder_text="substring match across all columns")
                self.filter_entry.pack(side="left")
                self.filter_entry.bind("<KeyRelease>",
                                       lambda _e: self._rebuild())
            else:
                self.filter_entry = None
            if selection_bar and selectmode == "extended":
                ctk.CTkButton(bar, text="Select all", width=90,
                              command=self.select_all).pack(side="left",
                                                            padx=(PAD, 2))
                ctk.CTkButton(bar, text="Clear", width=60, fg_color="gray40",
                              command=self.clear_selection).pack(side="left",
                                                                 padx=2)
            self.count_lbl = ctk.CTkLabel(bar, text="", text_color=MUTED)
            self.count_lbl.pack(side="left", padx=PAD)
            top_row = 1
        else:
            self.filter_entry = None
            self.count_lbl = None

        self.grid_rowconfigure(top_row, weight=1)
        style_treeview(self)
        self.tree = ttk.Treeview(self, show="headings", height=height,
                                 selectmode=selectmode,
                                 columns=[c[0] for c in self._columns])
        for c in self._columns:
            cid, head, width = c[0], c[1], c[2]
            anchor = c[4] if len(c) > 4 else "w"
            self.tree.heading(cid, text=head, anchor=anchor,
                              command=(lambda c_=cid: self._sort_by(c_))
                              if sortable else "")
            self.tree.column(cid, width=width, minwidth=28, anchor=anchor,
                             stretch=False)
        self.tree.grid(row=top_row, column=0, sticky="nsew")
        sb = ctk.CTkScrollbar(self, command=self.tree.yview)
        sb.grid(row=top_row, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=sb.set)
        if hscroll:
            xs = ctk.CTkScrollbar(self, orientation="horizontal",
                                  command=self.tree.xview)
            xs.grid(row=top_row + 1, column=0, sticky="ew")
            self.tree.configure(xscrollcommand=xs.set)
        self.tree.bind("<<TreeviewSelect>>", self._on_tree_select)
        _TABLES.add(self)

    # -- configuration ---------------------------------------------------
    def stretch_column(self, col_id: str, stretch: bool = True) -> None:
        """Let a column take up spare width. With a horizontal scrollbar it
        still never shrinks below its text (see :meth:`_fit_columns`), so
        long text overflows into the scrollbar instead of being cut off."""
        self.tree.column(col_id, stretch=stretch)
        (self._stretch.add if stretch else self._stretch.discard)(col_id)

    def _fit_columns(self, rows=None, *, grow_only: bool = False) -> None:
        """With a horizontal scrollbar: make each column at least as wide as
        its heading and widest text. A stretching column otherwise squeezes
        to the table's width and the scrollbar has nothing to scroll."""
        if not self._hscroll:
            return
        try:
            style = ttk.Style(self)
            body = tkfont.Font(font=style.lookup("Treeview", "font")
                               or "TkDefaultFont")
            head = tkfont.Font(font=style.lookup("Treeview.Heading", "font")
                               or "TkHeadingFont")
        except Exception:  # noqa: BLE001 - fonts not ready: keep widths
            return
        if rows is None:
            rows = [r[1] for r in self._rows[:FIT_ROWS]]
        for c in self._columns:
            cid, width = c[0], c[2]
            need = head.measure(c[1] + "  ▲") + 16
            for vals in rows:
                text = str(vals.get(cid, ""))
                if text:
                    need = max(need, body.measure(text) + 16)
            need = min(max(need, width), FIT_MAX_PX)
            if grow_only:                  # one streamed row: never narrower
                need = max(need, int(self.tree.column(cid, "minwidth")))
            if cid in self._stretch:
                # A stretching column may grow to fill, never shrink below.
                self.tree.column(cid, minwidth=need)
                if int(self.tree.column(cid, "width")) < need:
                    self.tree.column(cid, width=need)
            elif int(self.tree.column(cid, "width")) < need:
                self.tree.column(cid, width=need)

    def set_visible_columns(self, col_ids: list) -> None:
        """Show only these columns (in order); the rest stay defined but
        hidden. Pass the full list to show everything again."""
        self.tree.configure(displaycolumns=col_ids)

    def tag_style(self, tag: str, *, foreground=None, background=None,
                  font=None) -> None:
        """Configure a row tag's colour / background (each a colour or a
        ``(light, dark)`` pair) and optional font."""
        self._tag_specs[tag] = {"foreground": foreground,
                                "background": background, "font": font}
        self._apply_tag(tag)

    def _apply_tag(self, tag: str) -> None:
        dark = ctk.get_appearance_mode() == "Dark"
        opts = {}
        for key, val in self._tag_specs[tag].items():
            if isinstance(val, (tuple, list)) and key != "font":
                val = val[1] if dark else val[0]
            if val:
                opts[key] = val
        if opts:
            self.tree.tag_configure(tag, **opts)

    def set_filter_predicate(self, fn: Callable | None) -> None:
        """An extra per-row test: ``fn(row_id, values) -> bool``."""
        self._predicate = fn

    # -- data ------------------------------------------------------------
    @staticmethod
    def _tags(tag) -> tuple:
        if not tag:
            return ()
        if isinstance(tag, str):
            return (tag,)
        return tuple(t for t in tag if t)

    def set_rows(self, rows: list) -> None:
        """Replace all rows. Each row is ``(row_id, {col: text}, tag)``. The
        selection and scroll position survive for rows still present."""
        self._rows = [(str(rid), vals, self._tags(tag))
                      for rid, vals, tag in rows]
        self._rebuild(keep_view=True)

    def add_row(self, row_id, values: dict, tag=None, *,
                top: bool = False) -> None:
        """Add one row without rebuilding the table (streamed results)."""
        row = (str(row_id), values, self._tags(tag))
        if top:
            self._rows.insert(0, row)
        else:
            self._rows.append(row)
        if self._sort_col:                 # keep the chosen order
            self._rebuild(keep_view=True)
            return
        if self._passes(row[0], values):
            self.tree.insert("", 0 if top else "end", iid=row[0],
                             values=self._values(values), tags=row[2])
            if len(self._rows) <= FIT_ROWS:
                self._fit_columns([values], grow_only=True)
        self._update_count()

    def clear(self) -> None:
        self._rows = []
        self._rebuild()

    def refresh(self) -> None:
        """Re-apply the filter/predicate/sort (call after external filters
        change)."""
        self._rebuild(keep_view=True)

    def row_ids(self) -> list:
        """Ids of the rows shown, in display order."""
        return list(self.tree.get_children())

    # -- sorting / filtering ---------------------------------------------
    def _sort_by(self, col: str) -> None:
        if self._sort_col == col:
            if self._sort_rev:             # third click: back to source order
                self._sort_col, self._sort_rev = "", False
            else:
                self._sort_rev = True
        else:
            self._sort_col, self._sort_rev = col, False
        self._rebuild(keep_view=True)

    def _passes(self, rid: str, vals: dict) -> bool:
        if self._predicate and not self._predicate(rid, vals):
            return False
        if self.filter_entry is not None:
            text = self.filter_entry.get().strip().lower()
            if text and text not in " ".join(
                    str(v) for v in vals.values()).lower():
                return False
        return True

    def _values(self, vals: dict) -> list:
        return [vals.get(c[0], "") for c in self._columns]

    def _rebuild(self, keep_view: bool = False) -> None:
        sel, top = (), 0.0
        if keep_view:
            sel = self.tree.selection()
            if self.tree.get_children():
                top = self.tree.yview()[0]
        view = [r for r in self._rows if self._passes(r[0], r[1])]
        if self._sort_col:
            kind = self._kinds.get(self._sort_col, "str")

            def key(row):
                v = row[1].get(self._sort_col, "")
                if kind == "num":
                    # Parse a leading number, ignoring any unit suffix
                    # ("123 ms" -> 123); blanks / NA sort last.
                    m = _NUM_RE.search(str(v).replace(",", ""))
                    return (0, float(m.group())) if m else (1, 0.0)
                return (0, str(v).lower())

            view.sort(key=key, reverse=self._sort_rev)
        self.tree.delete(*self.tree.get_children())
        for c in self._columns:
            arrow = ("  ▼" if self._sort_rev else "  ▲") \
                if c[0] == self._sort_col else ""
            self.tree.heading(c[0], text=c[1] + arrow)
        for rid, vals, tags in view:
            self.tree.insert("", "end", iid=rid, values=self._values(vals),
                             tags=tags)
        if keep_view:
            keep = [i for i in sel if self.tree.exists(i)]
            if keep:
                self.tree.selection_set(keep)
            self.tree.yview_moveto(top)
        self._fit_columns([r[1] for r in view[:FIT_ROWS]])
        self._update_count()

    # -- selection -------------------------------------------------------
    def _on_tree_select(self, _event=None) -> None:
        self._update_count()
        if self._on_select:
            self._on_select(self.selected_ids())

    def selected_ids(self) -> list:
        return list(self.tree.selection())

    def select(self, row_ids) -> None:
        ids = [str(i) for i in row_ids if self.tree.exists(str(i))]
        self.tree.selection_set(ids)

    def select_all(self) -> None:
        self.tree.selection_set(self.tree.get_children())

    def clear_selection(self) -> None:
        self.tree.selection_remove(self.tree.selection())

    def shown_count(self) -> int:
        return len(self.tree.get_children())

    def total_count(self) -> int:
        return len(self._rows)

    def _update_count(self) -> None:
        if self.count_lbl is None:
            return
        total = len(self._rows)
        shown = len(self.tree.get_children())
        sel = len(self.tree.selection())
        if not total:
            self.count_lbl.configure(text="")
            return
        extra = f" ({shown} shown)" if shown != total else ""
        head = f"{sel} selected · " if sel else ""
        self.count_lbl.configure(text=f"{head}{total} result(s){extra}")

    def restyle(self) -> None:
        """Re-sync theming (e.g. after the appearance changes)."""
        style_treeview(self)
        for tag in self._tag_specs:
            self._apply_tag(tag)
        self._fit_columns()                # the text size may have changed
