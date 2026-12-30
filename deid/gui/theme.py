"""Shared visual theme: readable colors, fonts, and UI scaling."""

from __future__ import annotations

import customtkinter as ctk
from customtkinter.windows.widgets.core_widget_classes import CTkBaseClass

# Secondary/hint text. Tuple = (light-mode, dark-mode).
MUTED = ("gray30", "gray74")

DEFAULT_SCALE = 1.15
AUTO_SCALE = "Auto"       # text size follows the window (layout.auto_scale)

SCALE_OPTIONS: dict[str, float] = {
    "90%": 0.9,
    "100%": 1.0,
    "115%": 1.15,
    "130%": 1.3,
    "150%": 1.5,
    "175%": 1.75,
}


def scale_name(value: float) -> str:
    for name, v in SCALE_OPTIONS.items():
        if abs(v - value) < 0.001:
            return name
    return "115%"


def apply_scale(value: float) -> None:
    """Scale every widget + font uniformly.

    ``ctk.set_widget_scaling`` also re-applies every window's size, which pins
    it for a second and can un-maximize it. Only widgets change size here, so
    the windows (CTk / CTkToplevel) are left out.
    """
    tracker = ctk.ScalingTracker
    tracker.widget_scaling = max(value, 0.4)
    for window, callbacks in list(tracker.window_widgets_dict.items()):
        dpi = tracker.window_dpi_scaling_dict[window]
        for cb in list(callbacks):
            if not isinstance(getattr(cb, "__self__", None),
                              (ctk.CTk, ctk.CTkToplevel)):
                cb(dpi * tracker.widget_scaling, dpi * tracker.window_scaling)


def _keep_hidden(cls) -> None:
    """CustomTkinter lays every widget out again when the text size or the
    display's scaling changes - also one hidden with ``grid_remove``, which
    puts it back on screen. Hide those again."""
    laid_out = cls._set_scaling

    def _set_scaling(self, *scalings):
        hidden = not self.winfo_manager()
        laid_out(self, *scalings)
        if hidden and self.winfo_manager() == "grid":
            self.grid_remove()
    cls._set_scaling = _set_scaling


_keep_hidden(CTkBaseClass)


def mono(size: int = 13) -> ctk.CTkFont:
    return ctk.CTkFont(family="Consolas", size=size)


def style_treeview(widget=None, row_height: int = 24) -> None:
    """Theme ttk.Treeview (every results table) to match the current
    CustomTkinter appearance and text size.

    ttk ignores background colours under the native Windows theme, so switch
    to 'clam' first. Safe to call repeatedly; ttk styles are app-global.
    """
    from tkinter import ttk

    scale = 1.0
    if widget is not None:
        try:
            scale = ctk.ScalingTracker.get_widget_scaling(widget)
        except Exception:  # noqa: BLE001
            scale = 1.0
    dark = ctk.get_appearance_mode() == "Dark"
    bg = "#2b2b2b" if dark else "#fbfbfb"
    fg = "#dce4ee" if dark else "#1a1a1a"
    head_bg = "#3a3a3a" if dark else "#e8e8e8"
    sel = "#1f6aa5"
    size = max(9, int(10 * scale))
    style = ttk.Style()
    try:
        style.theme_use("clam")
    except Exception:  # noqa: BLE001
        pass
    style.configure("Treeview", background=bg, fieldbackground=bg,
                    foreground=fg, rowheight=int(row_height * scale),
                    font=("Segoe UI", size), borderwidth=0)
    style.map("Treeview", background=[("selected", sel)],
              foreground=[("selected", "#ffffff")])
    style.configure("Treeview.Heading", background=head_bg, foreground=fg,
                    relief="flat", font=("Segoe UI", size, "bold"))
    style.map("Treeview.Heading",
              background=[("active", sel), ("pressed", sel)],
              foreground=[("active", "#ffffff"), ("pressed", "#ffffff")])


# Per-view accent colors (nav-rail accent bar + view title). Keyed by view key.
VIEW_COLORS: dict[str, str] = {
    "deid": "#4f9dde",          # blue (the front door: De-ID a Copy)
    "projects": "#cf6f9b",      # pink (the de-id identity color)
    "rules": "#d4a017",         # gold
    "pseudonyms": "#5aa9c9",    # cyan
    "ondisk": "#3fae9a",        # teal (De-ID in Place)
    "pixeldeid": "#b06fc4",     # violet (Pixel De-ID)
    "qrdeid": "#d08b3e",        # amber (Q/R De-ID)
    "phiscan": "#c96f5a",       # terracotta (PHI inspection)
    "pixelscan": "#c96f5a",
    "queue": "#7fa650",         # olive
    "viewer": "#4fb3bf",        # aqua (image viewer)
    "taglist": "#8e7cc3",       # lavender (header inspection)
    "compare": "#6c8ebf",       # slate blue (header diff)
    "builder": "#c27ba0",       # mauve (profile building)
    "settings": "#8a8f94",      # gray
    "echoall": "#3fb0a3",       # teal (destination health, as in the Toolkit)
}

DEFAULT_ACCENT = "#cf6f9b"


def view_color(key: str) -> str:
    return VIEW_COLORS.get(key, DEFAULT_ACCENT)
