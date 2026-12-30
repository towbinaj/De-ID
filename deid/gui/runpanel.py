"""The shared run panel: the Start / Pause / Stop row, progress bar(s) and
status lines every workflow view uses (De-ID a Copy, De-ID in Place, Q/R De-ID,
Receive & De-ID), plus :func:`confirm_preflight`, which shows a :mod:`deid.preflight`
result the same way everywhere.

The panel owns only presentation. The view keeps its own worker and calls
``set_running`` / ``set_progress`` / ``set_status``; with a pausable panel,
``set_control`` hands it the run's :class:`RunControl` so Pause / Resume
toggles it directly.
"""

from __future__ import annotations

from tkinter import messagebox
from typing import Callable

import customtkinter as ctk

from .layout import wrap_to_width
from .theme import MUTED
from .widgets import PAD

STOP_COLOR, STOP_HOVER = "#a33", "#c44"
IDLE_COLOR = ("gray65", "gray35")     # a disabled Stop must not look live
WARN = "#d9a441"
OK = ("#2e8b57", "#43c59e")


class RunPanel(ctk.CTkFrame):
    """Buttons + progress for one workflow.

    ``bars``: labels of the progress bars to show ("" = one unlabelled bar;
    an empty tuple = no bar, e.g. when a :class:`BatchRunner` shows progress).
    ``extra`` is a frame right of the buttons for view-specific controls.
    """

    def __init__(self, master, *, on_start: Callable[[], None],
                 on_stop: Callable[[], None] | None = None,
                 on_pause: Callable[[bool], None] | None = None,
                 start_text: str = "Start", stop_text: str = "Stop",
                 pausable: bool = False, bars=("",), status: bool = True,
                 big: bool = False, start_width: int = 110):
        super().__init__(master, fg_color="transparent")
        self.grid_columnconfigure(0, weight=1)
        self._on_pause = on_pause
        self._start_text = start_text
        self.control = None
        self.running = False

        row = ctk.CTkFrame(self, fg_color="transparent")
        row.grid(row=0, column=0, sticky="ew")
        kw = (dict(height=40, font=ctk.CTkFont(size=15, weight="bold"))
              if big else {})
        self.start_btn = ctk.CTkButton(row, text=start_text,
                                       width=start_width, command=on_start,
                                       **kw)
        self.start_btn.pack(side="left")
        self.pause_btn = None
        if pausable:
            self._pause_color = ctk.ThemeManager.theme["CTkButton"][
                "fg_color"]
            self.pause_btn = ctk.CTkButton(row, text="Pause", width=90,
                                           state="disabled",
                                           fg_color=IDLE_COLOR,
                                           command=self.toggle_pause)
            self.pause_btn.pack(side="left", padx=(PAD, 0))
        self.stop_btn = None
        if on_stop is not None:
            self.stop_btn = ctk.CTkButton(
                row, text=stop_text, width=80, state="disabled",
                fg_color=IDLE_COLOR, hover_color=STOP_HOVER, command=on_stop)
            self.stop_btn.pack(side="left", padx=(PAD, 0))
        # height=1: an empty CTkFrame would otherwise ask for 200 px.
        self.extra = ctk.CTkFrame(row, fg_color="transparent", height=1)
        self.extra.pack(side="left", fill="x", expand=True, padx=(PAD, 0))

        self.bars: list = []
        r = 1
        if bars:
            prog = ctk.CTkFrame(self, fg_color="transparent")
            prog.grid(row=r, column=0, sticky="ew", pady=(6, 0))
            prog.grid_columnconfigure(1, weight=1)
            for i, label in enumerate(bars):
                if label:
                    ctk.CTkLabel(prog, text=label, width=70, anchor="w").grid(
                        row=i, column=0, sticky="w", pady=(4 if i else 0, 0))
                bar = ctk.CTkProgressBar(prog)
                bar.set(0)
                bar.grid(row=i, column=1 if label else 0,
                         columnspan=1 if label else 2, sticky="ew",
                         pady=(4 if i else 0, 0))
                self.bars.append(bar)
            r += 1
        self.status_lbl = self.detail_lbl = None
        if status:
            self.status_lbl = ctk.CTkLabel(self, text="", anchor="w",
                                           justify="left")
            self.status_lbl.grid(row=r, column=0, sticky="ew", pady=(4, 0))
            self.detail_lbl = ctk.CTkLabel(self, text="", anchor="w",
                                           justify="left", text_color=MUTED)
            self.detail_lbl.grid(row=r + 1, column=0, sticky="ew")
            wrap_to_width(self, self.status_lbl, self.detail_lbl)
            # Empty lines take no room (the results below get it).
            self.status_lbl.grid_remove()
            self.detail_lbl.grid_remove()

    # -- state -----------------------------------------------------------------
    def set_running(self, on: bool, *, can_start: bool = True) -> None:
        self.running = on
        self.start_btn.configure(
            state="disabled" if on or not can_start else "normal")
        if self.pause_btn is not None:
            self.pause_btn.configure(
                state="normal" if on else "disabled", text="Pause",
                fg_color=self._pause_color if on else IDLE_COLOR)
        if self.stop_btn is not None:
            self.stop_btn.configure(state="normal" if on else "disabled",
                                    fg_color=STOP_COLOR if on else IDLE_COLOR)
        if not on:
            self.control = None

    def set_start_enabled(self, enabled: bool) -> None:
        if not self.running:
            self.start_btn.configure(state="normal" if enabled else "disabled")

    def set_start_text(self, text: str) -> None:
        self.start_btn.configure(text=text)

    def set_control(self, control) -> None:
        """The run's RunControl (pause / resume / stop)."""
        self.control = control
        self.sync_pause()

    def toggle_pause(self) -> None:
        c = self.control
        if c is None:
            return
        if c.paused:
            c.resume()
        else:
            c.pause()
        self.sync_pause()
        if self._on_pause is not None:
            self._on_pause(c.paused)

    def sync_pause(self) -> None:
        """Match the Pause / Resume label to the control (it can auto-pause)."""
        if self.pause_btn is not None and self.control is not None:
            self.pause_btn.configure(
                text="Resume" if self.control.paused else "Pause")

    # -- progress --------------------------------------------------------------
    def set_progress(self, frac: float, bar: int = 0) -> None:
        if bar < len(self.bars):
            self.bars[bar].set(max(0.0, min(1.0, frac)))

    def set_status(self, text: str, color=None) -> None:
        if self.status_lbl is not None:
            self.status_lbl.configure(
                text=text, text_color=color or ("gray10", "gray90"))
            if text:                    # stays until reset(): no jumping
                self.status_lbl.grid()

    def set_detail(self, text: str, color=None) -> None:
        if self.detail_lbl is not None:
            self.detail_lbl.configure(text=text, text_color=color or MUTED)
            if text:
                self.detail_lbl.grid()

    def reset(self) -> None:
        for b in self.bars:
            b.set(0)
        self.set_status("")
        self.set_detail("")
        for lbl in (self.status_lbl, self.detail_lbl):
            if lbl is not None:
                lbl.grid_remove()


def confirm_preflight(parent, pf, title: str = "") -> bool:
    """Show a :class:`deid.preflight.Preflight`: a refusal is explained and
    returns False; warnings are confirmed in one dialog. True = go ahead."""
    if pf.refusal is not None:
        messagebox.showinfo(title or pf.refusal.title, pf.refusal.message,
                            parent=parent)
        return False
    if not pf.warnings:
        return True
    if len(pf.warnings) == 1:
        w = pf.warnings[0]
        return messagebox.askyesno(w.title, w.message + "\n\nContinue anyway?",
                                   icon="warning", parent=parent)
    body = "\n\n".join(f"• {w.title}: {w.message}" for w in pf.warnings)
    return messagebox.askyesno(title or "Before you start",
                               body + "\n\nContinue anyway?", icon="warning",
                               parent=parent)
