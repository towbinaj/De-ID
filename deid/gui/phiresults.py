"""PHI check results on screen: a one-line summary under a run, and a details
window (by tag, and every finding).

The finding values are PHI (they are what survived de-identification): they
show in the details window and the local report only, never in the log.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import customtkinter as ctk

from ..engine import phicheck
from . import icon as window_icon
from .table import SortableTable
from .layout import fit_dialog, wrap_to_width
from .theme import MUTED
from .widgets import PAD

PASS_COLOR = ("#1f7a3a", "#5cc27a")
LEAK_COLOR = ("#b3261e", "#f2867c")
REVIEW_COLOR = ("#9a6a00", "#e0b040")

_LEVEL_STYLE = {phicheck.LEAK: LEAK_COLOR, phicheck.REVIEW: REVIEW_COLOR,
                phicheck.KEPT: MUTED}


def open_folder(path) -> None:
    """Show ``path`` (a folder) in the system file manager."""
    p = str(path)
    try:
        if sys.platform == "win32":
            os.startfile(p)          # noqa: S606 - a local folder we own
        elif sys.platform == "darwin":
            subprocess.Popen(["open", p])
        else:
            subprocess.Popen(["xdg-open", p])
    except Exception:  # noqa: BLE001 - nothing useful to add
        pass


class PhiCheckBar(ctk.CTkFrame):
    """Hidden until a run reports: '✓ PHI check passed …' or '⚠ PHI check:
    N with leaks …' plus Details… (and the report location)."""

    def __init__(self, master, **kw):
        super().__init__(master, fg_color="transparent", height=1, **kw)
        self.grid_columnconfigure(0, weight=1)
        self.lbl = ctk.CTkLabel(self, text="", anchor="w", justify="left",
                                wraplength=620,
                                font=ctk.CTkFont(size=13, weight="bold"))
        self.details_btn = ctk.CTkButton(self, text="PHI check details…",
                                         width=150, command=self._details)
        wrap_to_width(self, self.lbl, beside=(self.details_btn,))
        self.check: phicheck.RunCheck | None = None
        self.report: Path | None = None

    def show(self, check: phicheck.RunCheck | None,
             report: Path | None = None) -> None:
        self.check, self.report = check, report
        if check is None or not check.checked:
            self.lbl.grid_remove()
            self.details_btn.grid_remove()
            return
        if check.passed:
            mark, color = "✓", PASS_COLOR
        elif check.leaks:
            mark, color = "⚠", LEAK_COLOR
        else:
            mark, color = "⚠", REVIEW_COLOR
        self.lbl.configure(text=f"{mark} {check.summary()}", text_color=color)
        self.lbl.grid(row=0, column=0, sticky="w")
        if check.rows:
            self.details_btn.grid(row=0, column=1, padx=(PAD, 0))
            self._wrap_labels()
        else:
            self.details_btn.grid_remove()

    def clear(self) -> None:
        self.show(None)

    def _details(self) -> None:
        if self.check is not None:
            PhiCheckDialog(self.winfo_toplevel(), self.check, self.report)


def report_phi_check(view, check: phicheck.RunCheck | None,
                     run_label: str = "") -> None:
    """End of a run: save the local report, log the summary (counts only)
    and show it on ``view.phi_bar``."""
    if check is None:
        return
    report = None
    try:
        report = check.write_report(run_label)
    except OSError as exc:
        view.log.write(f"Could not save the PHI check report: {exc}")
    if check.checked:
        view.log.write(check.summary())
        if report is not None:
            view.log.write("PHI check report (PHI, local only) saved in the "
                           "data folder's phicheck/ folder.")
    view.phi_bar.show(check, report)


class PhiCheckDialog(ctk.CTkToplevel):
    def __init__(self, parent, check: phicheck.RunCheck,
                 report: Path | None = None):
        super().__init__(parent)
        self.title("PHI check")
        fit_dialog(self, 980, 600)
        self.transient(parent)
        window_icon.apply(self)
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)

        ctk.CTkLabel(self, text=check.summary(), anchor="w", justify="left",
                     wraplength=780,
                     font=ctk.CTkFont(size=15, weight="bold")).grid(
            row=0, column=0, sticky="ew", padx=PAD, pady=(PAD, 2))
        note = ("Each written file was compared with its own original. "
                "Values the profile wrote (morph, pseudonyms, Replace, naming "
                "schema) are expected and not reported. Values shown here are "
                "PHI: they stay on this screen and in the local report.")
        if check.truncated:
            note += (f" Only the first {phicheck.MAX_ROWS:,} findings are "
                     "listed; the counts cover every file.")
        ctk.CTkLabel(self, text=note, anchor="w", justify="left",
                     wraplength=780, text_color=MUTED).grid(
            row=1, column=0, sticky="ew", padx=PAD)

        tabs = ctk.CTkTabview(self)
        tabs.grid(row=2, column=0, sticky="nsew", padx=PAD, pady=(4, 0))
        t1 = tabs.add("By tag")
        t2 = tabs.add("Every finding")
        for t in (t1, t2):
            t.grid_columnconfigure(0, weight=1)
            t.grid_rowconfigure(0, weight=1)

        by_tag = SortableTable(t1, [
            ("level", "Result", 140, "str"), ("tag", "Tag", 110, "str"),
            ("keyword", "Keyword", 200, "str"),
            ("reason", "Why", 330, "str"), ("files", "Files", 70, "num")],
            height=14, selection_bar=False)
        by_tag.grid(row=0, column=0, sticky="nsew")
        by_tag.stretch_column("reason")
        rows = []
        for i, r in enumerate(check.tag_summary()):
            rows.append((str(i), {
                "level": phicheck.LEVEL_LABELS[r["level"]], "tag": r["tag"],
                "keyword": r["keyword"], "reason": r["reason"],
                "files": f"{r['files']:,}"}, r["level"]))
        for lvl, color in _LEVEL_STYLE.items():
            by_tag.tag_style(lvl, foreground=color)
        by_tag.set_rows(rows)

        every = SortableTable(t2, [
            ("level", "Result", 90, "str"), ("tag", "Tag", 110, "str"),
            ("keyword", "Keyword", 150, "str"),
            ("value", "Value (PHI)", 200, "str"),
            ("reason", "Why", 250, "str"), ("file", "File", 320, "str")],
            height=14, selection_bar=False, hscroll=True)
        every.grid(row=0, column=0, sticky="nsew")
        every.stretch_column("file")
        for lvl, color in _LEVEL_STYLE.items():
            every.tag_style(lvl, foreground=color)
        every.set_rows([
            (str(i), {"level": phicheck.LEVEL_LABELS[r.finding.level],
                      "file": r.file, "tag": r.finding.tag,
                      "keyword": r.finding.keyword
                      + (f" ({r.finding.where})" if r.finding.where else ""),
                      "reason": r.finding.reason, "value": r.finding.value},
             r.finding.level)
            for i, r in enumerate(check.rows)])

        bar = ctk.CTkFrame(self, fg_color="transparent")
        bar.grid(row=3, column=0, sticky="ew", padx=PAD, pady=PAD)
        bar.grid_columnconfigure(0, weight=1)
        if report is not None:
            ctk.CTkLabel(bar, text=f"Report (PHI, local only): "
                         f"{Path(report).name}", text_color=MUTED,
                         anchor="w").grid(row=0, column=0, sticky="w")
            ctk.CTkButton(bar, text="Open folder", width=110,
                          fg_color="gray40",
                          command=lambda: open_folder(Path(report).parent)
                          ).grid(row=0, column=1, padx=PAD)
        ctk.CTkButton(bar, text="Close", width=90,
                      command=self.destroy).grid(row=0, column=2)
