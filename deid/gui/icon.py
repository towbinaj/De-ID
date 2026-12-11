"""The De-ID window icon (``assets/icon.ico`` / ``assets/icon.png``).

Drawn by ``scripts/make_icon.py``. :func:`install` puts it on the main window
and makes it the default for every dialog. CustomTkinter on Windows would
otherwise stamp its own icon onto each ``CTkToplevel`` 200 ms after it opens,
so that hook is pointed at ours. Running from source on Windows also gets an
explicit taskbar identity (see ``main.py``) so the taskbar shows this icon
instead of Python's.
"""

from __future__ import annotations

import sys
import tkinter as tk

import customtkinter as ctk

from .. import paths

_photo: tk.PhotoImage | None = None    # keep a reference (Tk drops unowned images)


def _asset(name: str):
    p = paths.resource_dir() / "assets" / name
    return p if p.exists() else None


def apply(win) -> None:
    """Give one window the De-ID icon (never fatal)."""
    try:
        ico = _asset("icon.ico")
        if sys.platform == "win32" and ico:
            win.iconbitmap(str(ico))
        elif _photo is not None:
            win.iconphoto(False, _photo)
    except Exception:  # noqa: BLE001 - cosmetic only
        pass


def install(root) -> None:
    """Icon on ``root`` and, by default, on every window opened after it."""
    global _photo
    try:
        ico = _asset("icon.ico")
        png = _asset("icon.png")
        if sys.platform == "win32" and ico:
            root.iconbitmap(str(ico), default=str(ico))
        elif png:
            _photo = tk.PhotoImage(master=root, file=str(png))
            root.iconphoto(True, _photo)
    except Exception:  # noqa: BLE001 - cosmetic only
        return
    hook = getattr(ctk.CTkToplevel, "_windows_set_titlebar_icon", None)
    if hook is not None:
        ctk.CTkToplevel._windows_set_titlebar_icon = apply


def set_taskbar_identity() -> None:
    """Windows, running from source: group under De-ID, not python.exe.

    Without an explicit AppUserModelID the taskbar shows Python's icon for
    ``python main.py``. The built exe already carries the icon itself, and an
    explicit ID there would split it from pinned shortcuts, so it is skipped.
    """
    if sys.platform != "win32" or paths.is_frozen():
        return
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("De-ID")
    except Exception:  # noqa: BLE001 - cosmetic only
        pass
