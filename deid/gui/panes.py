"""Stacked panes the user can resize and minimize.

A :class:`PaneStack` fills a view's body top to bottom with:

* **panes** (``add``): a title that minimizes / restores the pane on a click,
  over a body frame the view fills. ``weight=0`` keeps the content's own
  height (a form); a weight makes the pane share the free height.
* **bars** (``bar``): always-visible rows without a title (Start / Stop...).

A divider sits between panes that share height: drag it to resize them,
double-click it to go back to the default sizes. Both are remembered per
stack in ``Settings.panes``. The arithmetic is in plain functions so it can
be tested without a display.
"""
from __future__ import annotations

import customtkinter as ctk

from .widgets import PAD, Tooltip

HEADER = 26             # title height, unscaled units
SASH = 8                # divider height, unscaled units
_FILLER = 99            # an empty row under every pane
_SCALE = 1000           # grid weights are whole numbers


def split_drag(above: float, below: float, delta: float, min_above: float,
               min_below: float) -> tuple[float, float]:
    """New heights of two neighbours after the divider moved ``delta`` down.
    Neither goes under its minimum; their sum never changes."""
    total = above + below
    if total <= min_above + min_below:
        return above, below
    a = max(min_above, min(above + delta, total - min_below))
    return a, total - a


def to_weights(heights: dict, mins: dict) -> dict:
    """Grid weights that reproduce ``heights``: Tk gives every row its
    minimum and shares out the rest by weight."""
    extra = {k: max(0.0, h - mins[k]) for k, h in heights.items()}
    total = sum(extra.values())
    if total <= 0:
        return {k: 1 for k in heights}
    return {k: max(1, round(v / total * _SCALE)) for k, v in extra.items()}


def clean_saved(saved) -> tuple[dict, dict]:
    """``(sizes, open)`` from a settings entry, dropping anything malformed
    (the file is hand-editable)."""
    saved = saved if isinstance(saved, dict) else {}
    sizes, opened = saved.get("sizes"), saved.get("open")
    sizes = {str(k): v for k, v in sizes.items()
             if type(v) in (int, float) and 0 < v < 1e6} if isinstance(
        sizes, dict) else {}
    opened = {str(k): v for k, v in opened.items()
              if isinstance(v, bool)} if isinstance(opened, dict) else {}
    return sizes, opened


class _Pane:
    def __init__(self, key, frame, body, header, title, weight, minimum,
                 opened, remember):
        self.key, self.frame, self.body = key, frame, body
        self.header, self.title = header, title
        self.default = self.weight = weight
        self.minimum, self.open, self.remember = minimum, opened, remember
        self.sash = None

    @property
    def shares(self) -> bool:
        return self.open and self.default > 0


class PaneStack(ctk.CTkFrame):
    def __init__(self, master, app, name: str, padx: int = PAD):
        super().__init__(master, fg_color="transparent", height=1)
        self.app, self.name, self._padx = app, name, padx
        self._panes: list[_Pane] = []
        self._sizes, self._opened = clean_saved(
            app.settings.panes.get(name)
            if isinstance(app.settings.panes, dict) else None)
        self.grid_columnconfigure(0, weight=1)
        self._drag = None

    # -- building ----------------------------------------------------------
    def add(self, key: str, title: str, *, weight: int = 0,
            minimum: int = 100, opened: bool = True,
            remember: bool = True) -> ctk.CTkFrame:
        """A titled pane; returns the frame to build its content in.
        ``remember=False``: the view opens / closes it itself."""
        if remember:
            opened = self._opened.get(key, opened)
        frame = ctk.CTkFrame(self, fg_color="transparent", height=minimum)
        frame.grid_columnconfigure(0, weight=1)
        frame.grid_rowconfigure(1, weight=1)
        header = ctk.CTkButton(
            frame, text="", anchor="w", height=HEADER, corner_radius=4,
            fg_color="transparent", hover_color=("gray75", "gray30"),
            text_color=("gray10", "gray90"),
            font=ctk.CTkFont(size=13, weight="bold"),
            command=lambda: self.toggle(key))
        header.grid(row=0, column=0, sticky="ew")
        Tooltip(header, "Click to minimize or restore")
        body = ctk.CTkFrame(frame, fg_color="transparent", height=1)
        body.grid(row=1, column=0, sticky="nsew")
        return self._append(_Pane(key, frame, body, header, title, weight,
                                  minimum, opened, remember))

    def bar(self, *, weight: int = 0, minimum: int = 100) -> ctk.CTkFrame:
        """An untitled row that can't be minimized."""
        frame = ctk.CTkFrame(self, fg_color="transparent",
                             height=minimum if weight else 1)
        return self._append(_Pane(f"bar{len(self._panes)}", frame, frame,
                                  None, "", weight, minimum, True, False))

    def _append(self, p: _Pane) -> ctk.CTkFrame:
        p.body.grid_columnconfigure(0, weight=1)
        i = len(self._panes)
        if p.default:
            p.weight = self._sizes.get(p.key, p.default * _SCALE)
            p.sash = self._make_sash(p)
            p.sash.grid(row=2 * i, column=0, sticky="ew", padx=self._padx)
        p.frame.grid(row=2 * i + 1, column=0, sticky="nsew", padx=self._padx,
                     pady=(2, 2))
        self._panes.append(p)
        self._layout()
        return p.body

    def _make_sash(self, p: _Pane) -> ctk.CTkFrame:
        sash = ctk.CTkFrame(self, height=SASH, fg_color="transparent",
                            cursor="sb_v_double_arrow")
        grip = ctk.CTkFrame(sash, height=3, width=60, corner_radius=2,
                            fg_color=("gray60", "gray45"),
                            cursor="sb_v_double_arrow")
        grip.place(relx=0.5, rely=0.5, anchor="center")
        for w in (sash, grip):
            w.bind("<Button-1>", lambda e: self._grab(p, e.y_root))
            w.bind("<B1-Motion>", lambda e: self._move(e.y_root))
            w.bind("<ButtonRelease-1>", lambda _e: self._drop())
            w.bind("<Double-Button-1>", lambda _e: self.reset())
        Tooltip(sash, "Drag to resize, double-click to reset")
        return sash

    # -- opening / minimizing ------------------------------------------------
    def _pane(self, key: str) -> _Pane:
        return next(p for p in self._panes if p.key == key)

    def is_open(self, key: str) -> bool:
        return self._pane(key).open

    def toggle(self, key: str) -> None:
        p = self._pane(key)
        self.set_open(key, not p.open)
        if p.remember:
            self._opened[key] = p.open
            self._save()

    def set_open(self, key: str, opened: bool) -> None:
        """Minimize or restore a pane without remembering it as a choice."""
        p = self._pane(key)
        if p.open != opened:
            p.open = opened
            self._layout()
            self.app.after_idle(self.app.refit)     # wraps of what appeared

    def set_title(self, key: str, title: str) -> None:
        p = self._pane(key)
        p.title = title
        self._show_title(p)

    def _show_title(self, p: _Pane) -> None:
        if p.header is not None:
            p.header.configure(text=("▾  " if p.open else "▸  ") + p.title)

    # -- layout --------------------------------------------------------------
    def _layout(self) -> None:
        above = False                   # an open sharing pane further up?
        for i, p in enumerate(self._panes):
            self._show_title(p)
            if p.header is not None:
                if p.open:
                    p.body.grid()
                else:
                    p.body.grid_remove()
            # A sharing pane asks for its minimum only, whatever is in it.
            p.frame.grid_propagate(not p.shares)
            if p.shares:
                p.frame.configure(height=p.minimum)
            if p.sash is not None:
                if p.shares and above:
                    p.sash.grid()
                else:
                    p.sash.grid_remove()
            above = above or p.shares
            # In a window too short for every minimum, titles stay visible.
            self.grid_rowconfigure(
                2 * i + 1, minsize=self._apply_widget_scaling(HEADER + 4)
                if p.shares and p.header is not None else 0,
                weight=max(1, round(p.weight)) if p.shares else 0)
        # With nothing left to stretch, the titles stay together at the top.
        self.grid_rowconfigure(_FILLER, weight=0 if above else 1)

    # -- dragging --------------------------------------------------------------
    def _grab(self, below: _Pane, y: int) -> None:
        i = self._panes.index(below)
        above = next((p for p in reversed(self._panes[:i]) if p.shares), None)
        if above is None or not below.shares:
            self._drag = None
            return
        k = ctk.ScalingTracker.get_widget_scaling(self)
        sharing = [p for p in self._panes if p.shares]
        self._drag = (above, below, y,
                      {p.key: p.frame.winfo_height() for p in sharing},
                      {p.key: p.minimum * k for p in sharing})

    def _move(self, y: int) -> None:
        if self._drag is None:
            return
        above, below, y0, start, mins = self._drag
        heights = dict(start)
        heights[above.key], heights[below.key] = split_drag(
            start[above.key], start[below.key], y - y0, mins[above.key],
            mins[below.key])
        for key, w in to_weights(heights, mins).items():
            p = self._pane(key)
            p.weight = w
            self.grid_rowconfigure(2 * self._panes.index(p) + 1, weight=w)

    def _drop(self) -> None:
        if self._drag is None:
            return
        moved = {k: self._pane(k).weight for k in self._drag[3]}
        self._drag = None
        if any(self._sizes.get(k, self._pane(k).default * _SCALE) != w
               for k, w in moved.items()):
            self._sizes.update(moved)
            self._save()

    def reset(self) -> None:
        """Default sizes again (minimized panes stay minimized)."""
        self._drag = None
        self._sizes = {}
        for p in self._panes:
            p.weight = p.default * _SCALE
        self._layout()
        self._save()

    def _save(self) -> None:
        s = self.app.settings
        if not isinstance(s.panes, dict):
            s.panes = {}
        s.panes[self.name] = {"sizes": dict(self._sizes),
                              "open": dict(self._opened)}
        s.save()
