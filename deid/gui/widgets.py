"""Reusable GUI widgets and threading helpers.

Tkinter is not thread-safe, so long-running DICOM operations run on a worker
thread and marshal their progress/results back to the UI thread via
``widget.after(0, ...)``.
"""

from __future__ import annotations

import threading
import traceback
from typing import Callable

import customtkinter as ctk

from ..logging_setup import get_logger
from .theme import MUTED, mono

PAD = 10


class LogBox(ctk.CTkTextbox):
    """A read-only, auto-scrolling text area for streaming progress.

    ``write()`` also mirrors to the central rotating log (tagged with the view
    name). ``set_text()`` does NOT mirror - use it for content that may contain
    tag values (PHI), which must never reach the persistent log file.
    """

    def __init__(self, master, logger_name: str = "", **kw):
        super().__init__(master, **kw)
        self.configure(state="disabled", wrap="word", font=mono(14))
        self._logger = get_logger(logger_name) if logger_name else None

    def write(self, message: str, *, log_as: str | None = None) -> None:
        """Show ``message``; mirror it to the log file, or ``log_as``
        instead when given (``""`` = screen only). Use ``log_as`` when the
        screen text names folders / files, which can be PHI."""
        self.configure(state="normal")
        self.insert("end", message + "\n")
        self.see("end")
        self.configure(state="disabled")
        logged = message if log_as is None else log_as
        if self._logger is not None and logged:
            for line in str(logged).splitlines() or [""]:
                if line.strip():
                    self._logger.info(line)

    def clear(self) -> None:
        self.configure(state="normal")
        self.delete("1.0", "end")
        self.configure(state="disabled")

    def set_text(self, text: str) -> None:
        """Replace all contents WITHOUT mirroring to the central log file."""
        self.configure(state="normal")
        self.delete("1.0", "end")
        self.insert("end", text)
        self.configure(state="disabled")


def run_threaded(widget, work: Callable[[], object],
                 on_done: Callable[[object], None] | None = None,
                 on_error: Callable[[Exception, str], None] | None = None) -> None:
    """Run ``work()`` on a thread; deliver result/exception on the UI thread."""

    def runner():
        try:
            result = work()
        except Exception as exc:  # noqa: BLE001
            tb = traceback.format_exc()
            widget.after(0, lambda e=exc, t=tb:
                         (on_error or _default_error)(e, t))
            return
        if on_done:
            widget.after(0, lambda: on_done(result))

    threading.Thread(target=runner, daemon=True).start()


def _default_error(exc: Exception, tb: str) -> None:
    print(tb)


def ui_progress(widget, logbox: LogBox) -> Callable[[str], None]:
    """Return a progress callback safe to call from a worker thread."""

    def cb(message: str) -> None:
        widget.after(0, lambda: logbox.write(message))

    return cb


def build_drop_zone(app, parent, on_paths, action_verb: str, button_specs):
    """A prominent drag-and-drop area with the view's Add buttons inside it.

    ``button_specs`` is a list of ``(text, command, width)``. Returns
    ``(zone_frame, count_label)`` - the caller updates ``count_label``.
    """
    default_border = ("gray60", "gray45")
    zone = ctk.CTkFrame(parent, border_width=2, border_color=default_border,
                        corner_radius=10)
    zone.grid_columnconfigure(0, weight=1)

    big = ctk.CTkLabel(zone, text="↓   Drag files or folders here",
                       font=ctk.CTkFont(size=16, weight="bold"))
    big.grid(row=0, column=0, pady=(12, 2))
    sub = ctk.CTkLabel(zone, text=f"then press {action_verb}"
                                  "  —  or use the buttons below",
                       text_color=MUTED)
    sub.grid(row=1, column=0, pady=(0, 8))

    btnrow = ctk.CTkFrame(zone, fg_color="transparent")
    btnrow.grid(row=2, column=0, pady=(0, 12))
    for text, cmd, width in button_specs:
        ctk.CTkButton(btnrow, text=text, command=cmd, width=width).pack(
            side="left", padx=6)
    count = ctk.CTkLabel(btnrow, text="No files.", text_color=MUTED)
    count.pack(side="left", padx=12)

    def enter():
        zone.configure(border_color="#4f9dde")
        big.configure(text="↓   Release to add files / folders")

    def leave():
        zone.configure(border_color=default_border)
        big.configure(text="↓   Drag files or folders here")

    ok = app.enable_drop(zone, on_paths, on_enter=enter, on_leave=leave)
    for w in (big, sub, btnrow):
        app.enable_drop(w, on_paths, on_enter=enter, on_leave=leave)
    if not ok:
        big.configure(text="Add files or a folder")
        sub.configure(text="(drag-and-drop unavailable on this system)")
    return zone, count


def set_tab(tabview, name: str) -> None:
    """``CTkTabview.set`` hides the other tabs 100 ms later, so two quick
    calls leave the newest tab hidden. Re-show whichever is current then."""
    tabview.set(name)

    def regrid():
        try:
            tabview._set_grid_current_tab()
        except Exception:  # noqa: BLE001 - destroyed
            pass
    tabview.after(150, regrid)


class Tooltip:
    """Hover text for a widget: shown after ``delay`` ms, hidden on leave or
    click. Plain Tk (a borderless Toplevel), so it works on any CTk widget."""

    def __init__(self, widget, text: str, delay: int = 600,
                 wraplength: int = 320):
        self.widget, self.text = widget, text
        self.delay, self.wraplength = delay, wraplength
        self._after = None
        self._tip = None
        for ev, fn in (("<Enter>", self._schedule), ("<Leave>", self.hide),
                       ("<ButtonPress>", self.hide)):
            widget.bind(ev, fn, add="+")

    def _schedule(self, _e=None) -> None:
        self._cancel()
        self._after = self.widget.after(self.delay, self.show)

    def _cancel(self) -> None:
        if self._after is not None:
            try:
                self.widget.after_cancel(self._after)
            except Exception:  # noqa: BLE001 - destroyed
                pass
            self._after = None

    def show(self) -> None:
        self._after = None
        if self._tip is not None or not self.text:
            return
        try:
            x = self.widget.winfo_rootx() + self.widget.winfo_width() + 8
            y = self.widget.winfo_rooty()
        except Exception:  # noqa: BLE001 - destroyed
            return
        import tkinter as tk
        dark = ctk.get_appearance_mode() == "Dark"
        tip = tk.Toplevel(self.widget)
        tip.wm_overrideredirect(True)
        tip.wm_geometry(f"+{x}+{y}")
        tk.Label(tip, text=self.text, justify="left",
                 wraplength=self.wraplength, padx=8, pady=5,
                 bg="#333333" if dark else "#ffffe8",
                 fg="#eeeeee" if dark else "#222222",
                 relief="solid", borderwidth=1).pack()
        self._tip = tip

    def hide(self, _e=None) -> None:
        self._cancel()
        if self._tip is not None:
            try:
                self._tip.destroy()
            except Exception:  # noqa: BLE001
                pass
            self._tip = None


def section(master, text: str) -> ctk.CTkLabel:
    return ctk.CTkLabel(master, text=text,
                        font=ctk.CTkFont(size=15, weight="bold"), anchor="w")


class DestinationPicker(ctk.CTkFrame):
    """Dropdown of saved export destinations, resolving to a :class:`Node`."""

    def __init__(self, master, app, label: str = "Destination",
                 remember_key: str = "", **kw):
        super().__init__(master, fg_color="transparent", **kw)
        self.app = app
        self.remember_key = remember_key
        self._nodes = []
        if label:
            ctk.CTkLabel(self, text=label, width=90, anchor="w").grid(
                row=0, column=0, padx=(0, PAD), sticky="w")
        self.combo = ctk.CTkComboBox(self, values=[], width=300,
                                     command=self._on_select)
        self.combo.grid(row=0, column=1, sticky="ew")
        self.detail = ctk.CTkLabel(self, text="", text_color=MUTED, anchor="w")
        self.detail.grid(row=1, column=1, sticky="w", pady=(2, 0))
        self.grid_columnconfigure(1, weight=1)
        self.refresh()

    def _remembered(self) -> str:
        if self.remember_key:
            return self.app.settings.last_destinations.get(self.remember_key, "")
        return ""

    def refresh(self) -> None:
        self._nodes = sorted(self.app.destinations, key=lambda n: n.name.lower())
        labels = [n.name for n in self._nodes]
        self.combo.configure(values=labels)
        if labels:
            current = self.combo.get()
            if current not in labels:
                remembered = self._remembered()
                self.combo.set(remembered if remembered in labels else labels[0])
            self._on_select(self.combo.get())
        else:
            self.combo.set("")
            self.detail.configure(text="No destinations - add some in Settings.")

    def _on_select(self, choice: str) -> None:
        node = self.get_node()
        if node:
            self.detail.configure(text=("DICOMweb · " + node.address)
                                  if node.is_web else
                                  f"{node.aetitle} @ {node.host}:{node.port}")
            if self.remember_key:
                self.app.remember_destination(self.remember_key, node.name)

    def get_node(self):
        name = self.combo.get()
        for n in self._nodes:
            if n.name == name:
                return n
        return None


def toggle_row(master, label: str, options, command, *, all_none: bool = False):
    """A compact row of pre-checked checkboxes (one per ``(key, text)`` in
    ``options``) with an optional All/None pair. Returns ``(frame, vars)`` where
    ``vars`` maps key -> checkbox. Used by the Tag Lister / Tag Compare filters,
    whose class rows are too wide for the window at full-size checkboxes."""
    row = ctk.CTkFrame(master, fg_color="transparent")
    ctk.CTkLabel(row, text=label).pack(side="left", padx=(0, 6))
    boxes = {}
    for key, text in options:
        cb = ctk.CTkCheckBox(row, text=text, width=20, command=command,
                             checkbox_width=18, checkbox_height=18,
                             border_width=2)
        cb.select()
        cb.pack(side="left", padx=(0, 5))
        boxes[key] = cb
    if all_none:
        def set_all(on: bool) -> None:
            for b in boxes.values():
                b.select() if on else b.deselect()
            command()
        ctk.CTkButton(row, text="All", width=38, height=24,
                      command=lambda: set_all(True)).pack(side="left",
                                                          padx=(4, 2))
        ctk.CTkButton(row, text="None", width=44, height=24,
                      command=lambda: set_all(False)).pack(side="left", padx=2)
    return row, boxes
