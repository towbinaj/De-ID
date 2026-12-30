"""Fit the app to the screen and window it is on.

Sizes here are *logical* pixels: physical pixels with the display's own scaling
(Windows "125%", "150%", ...) divided out, as CustomTkinter's ``geometry()``
takes them. A *unit* is a logical pixel with the text size divided out too:
what a widget's ``width=`` means. :func:`auto_scale` and :func:`use_rail` are
plain arithmetic (tested); the rest applies them.
"""

from __future__ import annotations

import re

import customtkinter as ctk

SIDEBAR_UNITS = 220          # the full nav rail
FULL_UNITS = 1150            # rail + content side by side, nothing cut off
COMPACT_UNITS = 975          # the same with the rail folded into a button
MIN_HEIGHT_UNITS = 600
AUTO_STEPS = (0.9, 1.0, 1.15)     # text sizes Auto picks from, and ...
LARGE_STEP, LARGE_UNITS = 1.3, (1700, 900)   # ... on a big, roomy window
DEFAULT_SIZE = (1360, 860)
MIN_SIZE = (880, 600)
_HYSTERESIS = 0.03           # going up a size needs this much spare room


def auto_scale(width: float, height: float, current: float | None = None
               ) -> float:
    """Text size for a window of this logical size: the largest that fits with
    the full nav rail, else the largest that fits with it folded. ``current``
    (the size in use) keeps a window resized around a limit from flickering."""
    def fits(s, need_w, need_h):
        spare = 1 + _HYSTERESIS if current is not None and s > current else 1
        return width >= need_w * s * spare and height >= need_h * s * spare
    if fits(LARGE_STEP, *LARGE_UNITS):
        return LARGE_STEP
    for need in (FULL_UNITS, COMPACT_UNITS):
        for s in reversed(AUTO_STEPS):
            # Folding the rail beats shrinking the text below 100%.
            if s < 1.0 and need == FULL_UNITS:
                continue
            if fits(s, need, MIN_HEIGHT_UNITS):
                return s
    return AUTO_STEPS[0]


def use_rail(width: float, scale: float) -> bool:
    """True when the window is too narrow for the full nav rail."""
    return width / scale < FULL_UNITS - 1


def clamp_size(want: tuple, screen: tuple) -> tuple[int, int]:
    """``want`` cut down to the screen, leaving room for the taskbar and
    title bar (all logical pixels)."""
    return (int(min(want[0], max(400, screen[0] - 20))),
            int(min(want[1], max(300, screen[1] - 90))))


def dpi_scale(window) -> float:
    """The display scaling of the monitor ``window`` is on (1.0 = 100%)."""
    try:
        return ctk.ScalingTracker.get_window_scaling(window) or 1.0
    except Exception:  # noqa: BLE001
        return 1.0


def screen_size(window) -> tuple[float, float]:
    d = dpi_scale(window)
    return window.winfo_screenwidth() / d, window.winfo_screenheight() / d


def open_main(window, saved: str = "") -> None:
    """Size and place the main window: where it was last time if that is still
    on a screen, else centred at the default size; never larger than fits."""
    d = dpi_scale(window)
    sw, sh = screen_size(window)
    min_w, min_h = clamp_size(MIN_SIZE, (sw, sh))
    window.minsize(min_w, min_h)
    m = re.match(r"(\d+)x(\d+)([+-]-?\d+)([+-]-?\d+)$", saved or "")
    if m:
        # Positions are physical and span every monitor (the virtual root).
        x, y = (int(v.replace("+-", "-")) for v in m.group(3, 4))
        vx, vy = window.winfo_vrootx(), window.winfo_vrooty()
        vw = max(window.winfo_vrootwidth(), window.winfo_screenwidth())
        vh = max(window.winfo_vrootheight(), window.winfo_screenheight())
        w, h = clamp_size((int(m[1]), int(m[2])), (vw / d, vh / d))
        w, h = max(w, min_w), max(h, min_h)
        if (vx - 50 <= x <= vx + vw - 100 and vy - 20 <= y <= vy + vh - 100
                and (vw > window.winfo_screenwidth()      # another monitor
                     or (x + w * d <= vw + 50 and y + h * d <= vh))):
            window.geometry(f"{w}x{h}{x:+d}{y:+d}")
            return
    else:
        w, h = clamp_size(DEFAULT_SIZE, (sw, sh))
    w, h = clamp_size((w, h), (sw, sh))
    x = max(0, int((sw - w) * d / 2))
    y = max(0, int((sh - h - 70) * d / 2))
    window.geometry(f"{w}x{h}{x:+d}{y:+d}")


def fit_dialog(top, width: int, height: int) -> None:
    """Size a dialog designed as ``width`` x ``height`` at the default text
    size: grown or shrunk with the text, no larger than the screen, centred
    over the app."""
    k = ctk.ScalingTracker.widget_scaling / 1.15
    d = dpi_scale(top)
    screen = screen_size(top)
    w, h = clamp_size((width * k, height * k), screen)
    x = y = 0
    try:
        root = top.master.winfo_toplevel()
        x = root.winfo_rootx() + (root.winfo_width() - w * d) / 2
        y = root.winfo_rooty() + (root.winfo_height() - h * d) / 3
        if root.winfo_vrootwidth() <= root.winfo_screenwidth():  # one monitor
            x = max(0, min(x, root.winfo_screenwidth() - w * d))
            y = max(0, min(y, root.winfo_screenheight() - h * d - 80))
    except Exception:  # noqa: BLE001 - no parent window to centre on
        pass
    top.geometry(f"{w}x{h}{int(x):+d}{int(y):+d}")


def wrap_to_width(box, *labels, beside=()) -> None:
    """Keep ``labels`` wrapped to the width of ``box`` (less the widgets
    ``beside`` them), whatever text they get and however the box is resized."""
    for lbl in labels:
        lbl._wraps_itself = True
        lbl.configure(justify="left")

    def wrap(_event=None):
        scale = ctk.ScalingTracker.get_widget_scaling(box)
        used = sum(w.winfo_reqwidth() for w in beside if w.winfo_manager())
        room = max(160, int((box.winfo_width() - used) / scale) - 16)
        for lbl in labels:
            if lbl.cget("wraplength") != room:
                lbl.configure(wraplength=room)
    box.bind("<Configure>", wrap, add="+")
    box._wrap_labels = wrap


def fit_wraps(view) -> None:
    """Shorten the wrap width of every label in ``view`` that would run past
    its right edge (and restore it when there is room again)."""
    right = view.winfo_rootx() + view.winfo_width()
    if view.winfo_width() < 50:
        return
    stack = [view]
    while stack:
        w = stack.pop()
        stack.extend(w.winfo_children())
        if (not isinstance(w, ctk.CTkLabel) or not w.winfo_ismapped()
                or getattr(w, "_wraps_itself", False)):
            continue
        now = w.cget("wraplength")
        if not now:
            continue
        if now != getattr(w, "_fitted_wrap", None):
            w._design_wrap = now             # set by the view, not by us
        scale = ctk.ScalingTracker.get_widget_scaling(w)
        room = int((right - w.winfo_rootx()) / scale) - 28
        fit = max(160, min(w._design_wrap, room))
        w._fitted_wrap = fit
        if fit != now:
            w.configure(wraplength=fit)
