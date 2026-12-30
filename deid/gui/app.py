"""Main window: a left nav-rail + swappable, project-centric views.

The app holds one *active Project*. The nav-rail has a project selector at the
top (so every view operates on the same project) and buttons that switch focused
views. Views are built lazily and switched with ``tkraise`` (no re-render).
"""

from __future__ import annotations

import threading

import customtkinter as ctk

try:
    from tkinterdnd2 import TkinterDnD, DND_FILES
    _HAS_DND = True
except Exception:  # noqa: BLE001 - drag-drop is optional
    TkinterDnD = None
    DND_FILES = None
    _HAS_DND = False

from .. import APP_NAME, __version__, config, paths
from ..logging_setup import setup as setup_logging
from ..project import ProjectStore
from ..engine.pseudonyms import PseudonymIndex
from . import icon as window_icon
from .layout import (SIDEBAR_UNITS, auto_scale, dpi_scale, fit_dialog,
                     fit_wraps, open_main, use_rail)
from .theme import MUTED, apply_scale, view_color
from .widgets import Tooltip
from .view_deid import DeidentifyView
from .view_projects import ProjectsView
from .view_ondisk import OnDiskView
from .view_pixeldeid import PixelDeidView
from .view_qrdeid import QrDeidView
from .view_phiscan import PhiScanView
from .view_pseudonyms import PseudonymsView
from .view_queue import QueueView
from .view_settings import SettingsView
from .view_echoall import EchoAllView
from .view_viewer import ViewerView
from .view_taglist import TagListView
from .view_compare import CompareView

# The nav-rail, in task-shaped groups: set a profile up, run it, check the
# results, look after the local data, configure the app. Each group can be
# collapsed from its header (remembered in ``Settings.nav_collapsed``).
NAV_GROUPS = [
    ("PREPARE", [ProjectsView]),
    ("RUN", [DeidentifyView, OnDiskView, PixelDeidView, QrDeidView,
             QueueView]),
    ("CHECK", [PhiScanView, ViewerView, TagListView, CompareView]),
    ("DATA", [PseudonymsView]),
    ("CONFIG", [SettingsView, EchoAllView]),
]
# Keys of views merged into others (a remembered last view still opens).
_VIEW_ALIASES = {"quick": "deid", "run": "deid"}
# Views that live as tabs of another screen -> that screen's key
# (view_projects.TABS, view_phiscan.TABS).
_HOST_TABS = {"rules": "projects", "builder": "projects",
              "headerscan": "phiscan", "pixelscan": "phiscan"}

_APP_BASES = (ctk.CTk, TkinterDnD.DnDWrapper) if _HAS_DND else (ctk.CTk,)


class App(*_APP_BASES):
    def __init__(self):
        super().__init__()
        self._dnd_ok = False
        if _HAS_DND:
            try:
                self.TkdndVersion = TkinterDnD._require(self)
                self._dnd_ok = True
            except Exception:  # noqa: BLE001
                self._dnd_ok = False
        setup_logging()
        self.settings = config.Settings.load()
        self.projects = ProjectStore()
        self.pseudonyms = PseudonymIndex()
        self.destinations = config.load_destinations()
        # The built-in pass-through profile for plain Q/R (Q/R De-ID only).
        try:
            self.projects.ensure_no_change()
        except OSError:
            pass

        # Resolve the active project (remembered, else first/default). The
        # no-change profile is never active: it cannot de-identify.
        remembered = self.projects.load(self.settings.active_project)
        self.active_project = (remembered if remembered is not None
                               and not remembered.no_change
                               else self.projects.ensure_default())

        ctk.set_appearance_mode(self.settings.appearance)
        ctk.set_default_color_theme("blue")
        self.title(f"{APP_NAME}  v{__version__}")
        open_main(self, self.settings.window_geometry)
        self._normal_geometry = self.geometry()   # size when not maximized
        if self.settings.window_maximized:
            # Once the main loop has shown the window (CTk hides it till then).
            self.after(50, self._maximize)
        self.update_idletasks()
        self._rail = False                   # nav rail folded into a button
        self._menu_open = False
        self._fit_job = None
        self._fitted: tuple | None = None    # (width, height, dpi) last fitted
        apply_scale(self._wanted_scale())
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        window_icon.install(self)

        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)

        self._build_sidebar()
        # Narrow window: this strip stands in for the sidebar, which then
        # opens over the content.
        self.rail = ctk.CTkFrame(self, width=48, corner_radius=0)
        ctk.CTkButton(self.rail, text="☰", width=36, height=36,
                      font=ctk.CTkFont(size=20), fg_color="transparent",
                      text_color=("gray10", "gray90"),
                      hover_color=("gray75", "gray25"),
                      command=self.toggle_menu).pack(padx=6, pady=(14, 0))

        # Content area ---------------------------------------------------
        self.content = ctk.CTkFrame(self, fg_color="transparent")
        self.content.grid(row=0, column=1, sticky="nsew")
        self.content.grid_rowconfigure(0, weight=1)
        self.content.grid_columnconfigure(0, weight=1)

        self.views: dict[str, ctk.CTkFrame] = {}
        self._view_classes: dict[str, type] = {}
        self._buttons: dict[str, ctk.CTkButton] = {}
        self._view_group: dict[str, str] = {}
        self._register_views()

        self._build_statusbar()

        self._current = ""
        last = _VIEW_ALIASES.get(self.settings.last_view,
                                 self.settings.last_view)
        last = _HOST_TABS.get(last, last)
        self.select(last if last in self._view_classes
                    else next(iter(self._view_classes)))
        self.refit()
        self.bind("<Configure>", self._on_configure, add="+")
        self.bind("<Escape>", lambda _e: self._close_menu(), add="+")

        # Delete local De-ID in Place indexes / held-study reports (PHI) that have
        # gone unused for 30 days. Off the UI thread; counts only in the log.
        threading.Thread(target=self._cleanup_ondisk, daemon=True).start()

        # Self-update: clean any leftover folders from a prior swap, then do a
        # quiet background check (built exe only; a no-op from source).
        self._update_info = None
        self._repair_info = None
        self._missing_components: list[str] = []
        from .. import updater
        if updater.can_self_update():
            try:
                updater.cleanup_leftovers()
            except Exception:  # noqa: BLE001
                pass
            self.after(2500, lambda: self.check_for_updates(manual=False))

    @staticmethod
    def _cleanup_ondisk() -> None:
        from ..engine import ondisk
        from ..logging_setup import get_logger
        try:
            removed, freed = ondisk.cleanup_stale()
        except Exception:  # noqa: BLE001
            return
        if removed:
            get_logger("ondisk").info(
                "Removed %d unused De-ID in Place run folder(s) older than %d days "
                "(%.1f MB).", removed, ondisk.STALE_DAYS, freed / 1e6)

    # -- self-update / repair ---------------------------------------------
    def check_for_updates(self, manual: bool = False) -> None:
        """Background check against GitHub Releases (GET-only, never blocks).

        With no newer release, a built app also checks that its bundled
        components are all present; if one is missing (e.g. quarantined by
        antivirus) it offers to reinstall the current official release.
        """
        from .. import updater

        def work():
            info = updater.check_latest()
            missing, repair = [], None
            if info is None and updater.can_self_update():
                missing = updater.missing_components()
                if missing:
                    repair = updater.latest_release()
            try:
                self.after(0, lambda: self._on_update_result(
                    info, manual, missing, repair))
            except RuntimeError:
                pass   # window closed before the check returned

        threading.Thread(target=work, daemon=True).start()

    def _on_update_result(self, info, manual: bool, missing=(),
                          repair=None) -> None:
        from tkinter import messagebox
        from .. import updater
        self._update_info = info
        self._missing_components = list(missing)
        self._repair_info = repair
        if info:
            self.repair_btn.pack_forget()
            self.update_btn.configure(text=f"⬆ Update to v{info.version}")
            self.update_btn.pack(side="right", padx=6)
            if manual and messagebox.askyesno(
                    "Update available",
                    f"Version {info.version} is available "
                    f"(you have {updater.current_version()}).\n\nInstall now? "
                    "The app will restart; your settings are kept."):
                self.start_update()
            return
        if missing and repair:
            # A normal update already restores every bundle, so repair is
            # only offered when there is no newer release.
            self.repair_btn.pack(side="right", padx=6)
            if manual:
                self.start_repair()
            return
        self.repair_btn.pack_forget()
        if manual and missing:
            messagebox.showwarning(
                "Components missing",
                "This installation is missing: " + ", ".join(missing) +
                ".\n\nThe official release could not be reached to repair it "
                "(offline?). Try again later, or download the latest release "
                "from the project's GitHub Releases page.")
        elif manual:
            messagebox.showinfo(
                "Up to date",
                f"You are on the latest version "
                f"({updater.current_version()}).")

    def start_update(self) -> None:
        from tkinter import messagebox
        from .. import updater
        info = self._update_info
        if not info:
            return
        if not updater.can_self_update():
            messagebox.showinfo(
                "Update", f"Version {info.version} is available. Download it "
                "from the Releases page, or rebuild from source (self-update "
                "needs the built app).")
            return
        if not messagebox.askyesno(
                "Install update",
                f"Download and install v{info.version}? The app will close and "
                "reopen on the new version. Your settings are preserved."):
            return
        self._run_download(info, f"Downloading v{info.version}…")

    def start_repair(self) -> None:
        """Reinstall the current official release to restore missing bundles."""
        from tkinter import messagebox
        from .. import updater
        info = getattr(self, "_repair_info", None)
        if not info or not updater.can_self_update():
            self.check_for_updates(manual=True)
            return
        names = ", ".join(self._missing_components) or "components"
        if not messagebox.askyesno(
                "Repair components",
                f"This installation is missing: {names}.\n\n"
                f"Reinstall the official release (v{info.version}), which "
                "includes it? This downloads the full app (checksum-verified, "
                "from GitHub); the app will close and reopen. Your settings, "
                "profiles and data are kept."):
            return
        self._run_download(info, f"Downloading v{info.version} (repair)…")

    def _run_download(self, info, label: str) -> None:
        from .. import updater
        top = ctk.CTkToplevel(self)
        top.title("Updating")
        fit_dialog(top, 360, 110)
        top.transient(self)
        ctk.CTkLabel(top, text=label).pack(pady=(18, 6))
        bar = ctk.CTkProgressBar(top, width=300)
        bar.set(0)
        bar.pack(pady=6)

        def prog(frac):
            self.after(0, lambda: bar.set(frac))

        def work():
            try:
                updater.apply_update(info, progress=prog)
                self.after(0, self._finish_update)
            except Exception as exc:  # noqa: BLE001
                self.after(0, lambda e=exc: self._update_failed(top, e))

        threading.Thread(target=work, daemon=True).start()

    def _finish_update(self) -> None:
        # The swap helper is waiting for this process to exit, then relaunches.
        self._on_close()

    def _update_failed(self, top, exc) -> None:
        from tkinter import messagebox
        try:
            top.destroy()
        except Exception:  # noqa: BLE001
            pass
        messagebox.showerror(
            "Update failed",
            f"The update could not be installed:\n{exc}\n\n"
            "Your current version is unchanged.")

    # -- sidebar ---------------------------------------------------------
    def _build_sidebar(self) -> None:
        self.sidebar = ctk.CTkFrame(self, width=SIDEBAR_UNITS, corner_radius=0)
        self.sidebar.grid(row=0, column=0, rowspan=2, sticky="nsew")
        ctk.CTkLabel(self.sidebar, text="De-ID",
                     font=ctk.CTkFont(size=26, weight="bold"),
                     justify="left").pack(anchor="w", padx=16, pady=(16, 2))
        ctk.CTkLabel(self.sidebar, text="de-identification",
                     text_color=MUTED, font=ctk.CTkFont(size=12)).pack(
            anchor="w", padx=16, pady=(0, 10))

        # Active-project selector: the one project every view operates on.
        ctk.CTkLabel(self.sidebar, text="ACTIVE PROFILE",
                     font=ctk.CTkFont(size=11, weight="bold"),
                     text_color=MUTED).pack(anchor="w", padx=16, pady=(6, 2))
        self.project_menu = ctk.CTkOptionMenu(
            self.sidebar, width=188, dynamic_resizing=False,
            command=self._on_project_selected)
        self.project_menu.pack(anchor="w", padx=16, pady=(0, 12))
        self.refresh_project_menu()

        # Scrollable so every view stays reachable on a short window.
        self._nav_host = ctk.CTkScrollableFrame(
            self.sidebar, fg_color="transparent", width=196,
            scrollbar_button_color=("gray78", "gray28"))
        self._nav_host.pack(fill="both", expand=True, padx=0, pady=0)

    def _build_statusbar(self) -> None:
        status = ctk.CTkFrame(self, height=24, corner_radius=0)
        status.grid(row=1, column=1, sticky="ew")
        ctk.CTkLabel(status, text=f"Data: {paths.data_dir()}",
                     text_color=MUTED,
                     font=ctk.CTkFont(size=11)).pack(side="left", padx=8)
        self.proj_status = ctk.CTkLabel(
            status, text="", text_color=MUTED, font=ctk.CTkFont(size=11))
        self.proj_status.pack(side="right", padx=8)
        ctk.CTkButton(status, text="Report a Bug", height=20, width=100,
                      fg_color="#b5651d", hover_color="#c8761f",
                      font=ctk.CTkFont(size=11, weight="bold"),
                      command=self._report_bug).pack(side="right", padx=6)
        # Shown only when a background check finds a newer release.
        self.update_btn = ctk.CTkButton(
            status, text="", height=20, width=150,
            fg_color="#2e8b57", hover_color="#3fa06a",
            font=ctk.CTkFont(size=11, weight="bold"),
            command=self.start_update)
        # Shown only when a bundled component is missing and no newer release
        # exists (a normal update restores it anyway).
        self.repair_btn = ctk.CTkButton(
            status, text="⚠ Repair components", height=20, width=160,
            fg_color="#b8860b", hover_color="#c9971c",
            font=ctk.CTkFont(size=11, weight="bold"),
            command=self.start_repair)
        self._update_proj_status()

    def _register_views(self) -> None:
        saved = self.settings.nav_collapsed
        collapsed = set(saved) if isinstance(saved, list) else set()
        self._nav_groups: dict[str, dict] = {}
        for label, classes in NAV_GROUPS:
            header = ctk.CTkButton(
                self._nav_host, text="", anchor="w", height=22,
                font=ctk.CTkFont(size=11, weight="bold"),
                fg_color="transparent", text_color=MUTED,
                hover_color=("gray80", "gray25"),
                command=lambda g=label: self.toggle_nav_group(g))
            header.pack(fill="x", padx=2, pady=(6, 0))
            items = ctk.CTkFrame(self._nav_host, fg_color="transparent")
            keys = []
            for cls in classes:
                key = cls.key
                keys.append(key)
                self._view_classes[key] = cls
                self._view_group[key] = label
                item = ctk.CTkFrame(items, fg_color="transparent")
                item.pack(fill="x", padx=0, pady=0)
                ctk.CTkFrame(item, width=5, height=24, corner_radius=3,
                             fg_color=view_color(key)).pack(side="left",
                                                            padx=(0, 6))
                btn = ctk.CTkButton(
                    item, text=getattr(cls, "nav_title", "") or cls.title,
                    anchor="w", height=28,
                    font=ctk.CTkFont(size=14), fg_color="transparent",
                    text_color=("gray10", "gray90"),
                    hover_color=("gray75", "gray25"),
                    command=lambda k=key: self.select(k))
                btn.pack(side="left", fill="x", expand=True)
                tip = (getattr(cls, "nav_tip", "")
                       or getattr(cls, "description", ""))
                if tip:
                    Tooltip(btn, tip)
                self._buttons[key] = btn
            self._nav_groups[label] = {"header": header, "items": items,
                                       "keys": keys, "open": True}
            self._set_group_open(label, label not in collapsed)

    def _set_group_open(self, label: str, is_open: bool) -> None:
        g = self._nav_groups[label]
        g["open"] = is_open
        g["header"].configure(text=("▾  " if is_open else "▸  ") + label)
        if is_open:
            g["items"].pack(fill="x", padx=0, pady=0, after=g["header"])
        else:
            g["items"].pack_forget()

    def toggle_nav_group(self, label: str) -> None:
        """Collapse / expand one nav group and remember it."""
        g = self._nav_groups.get(label)
        if g is None:
            return
        # The group holding the open view stays open: its highlight is
        # the only "you are here" marker in the rail.
        if g["open"] and getattr(self, "_current", None) in g["keys"]:
            return
        self._set_group_open(label, not g["open"])
        self._save_nav_groups()

    def _save_nav_groups(self) -> None:
        closed = [name for name, grp in self._nav_groups.items()
                  if not grp["open"]]
        if closed != self.settings.nav_collapsed:
            self.settings.nav_collapsed = closed
            self.settings.save()

    # -- fitting the window ----------------------------------------------
    def _logical_size(self) -> tuple[float, float]:
        d = dpi_scale(self)
        return self.winfo_width() / d, self.winfo_height() / d

    def _maximize(self) -> None:
        try:
            self.state("zoomed")
        except Exception:  # noqa: BLE001 - not supported on this system
            pass

    def _wanted_scale(self) -> float:
        if not self.settings.ui_scale_auto:
            return self.settings.ui_scale
        current = (ctk.ScalingTracker.widget_scaling if self._fitted else None)
        return auto_scale(*self._logical_size(), current)

    def _on_configure(self, event) -> None:
        """The window was resized, maximized or moved to another display."""
        if event.widget is not self:
            return
        if self.state() == "normal":
            self._normal_geometry = self.geometry()
        if (self.winfo_width(), self.winfo_height(),
                dpi_scale(self)) == self._fitted:
            return
        # Re-laying out is not cheap: wait until the drag rests.
        if self._fit_job is not None:
            self.after_cancel(self._fit_job)
        self._fit_job = self.after(200, self.refit)

    def refit(self) -> None:
        """Match text size, nav rail and wrapped text to the window."""
        self._fit_job = None
        scale = self._wanted_scale()
        self._fitted = (self.winfo_width(), self.winfo_height(),
                        dpi_scale(self))
        if abs(scale - ctk.ScalingTracker.widget_scaling) > 0.001:
            apply_scale(scale)
            from .table import restyle_all
            self.after(50, restyle_all)      # table rows / fonts rescale too
        self._set_rail(use_rail(self._logical_size()[0], scale))
        self.after(80, self._fit_view)

    def _fit_view(self) -> None:
        view = self.views.get(self._current)
        if view is not None and view.winfo_exists():
            fit_wraps(view)

    def _set_rail(self, on: bool) -> None:
        if on == self._rail:
            return
        self._rail = on
        self._close_menu()
        if on:
            self.sidebar.grid_remove()
            self.rail.grid(row=0, column=0, rowspan=2, sticky="nsew")
        else:
            self.rail.grid_remove()
            self.sidebar.grid()

    def toggle_menu(self) -> None:
        """Open / close the nav rail over the content (narrow windows)."""
        if self._menu_open:
            self._close_menu()
        elif self._rail:
            self._menu_open = True
            self.sidebar.place(x=48, y=0, relheight=1)
            self.sidebar.lift()

    def _close_menu(self) -> None:
        if self._menu_open:
            self._menu_open = False
            self.sidebar.place_forget()

    # -- view switching --------------------------------------------------
    def _ensure_view(self, key: str):
        view = self.views.get(key)
        if view is not None:
            return view
        cls = self._view_classes.get(key)
        if cls is None:
            return None
        view = cls(self.content, self)
        view.grid(row=0, column=0, sticky="nsew")
        view.lower()
        self.views[key] = view
        return view

    def select(self, key: str) -> None:
        key = _VIEW_ALIASES.get(key, key)
        if key in _HOST_TABS:
            self.select(_HOST_TABS[key])
            host = self.views.get(_HOST_TABS[key])
            if host is not None:
                host.show_tab(key)
            return
        self._current = key
        self._close_menu()
        view = self._ensure_view(key)
        if view is None:
            return
        group = self._view_group.get(key)
        if group and not self._nav_groups[group]["open"]:
            self._set_group_open(group, True)   # show where we are
            self._save_nav_groups()
        view.tkraise()
        if hasattr(view, "on_show"):
            view.on_show()
        self.after(80, self._fit_view)
        for k, btn in self._buttons.items():
            btn.configure(fg_color=("gray80", "gray28") if k == key
                          else "transparent")

    # -- active project --------------------------------------------------
    def refresh_project_menu(self) -> None:
        names = self.projects.names() or [self.active_project.name]
        self.project_menu.configure(values=names)
        if self.active_project.name in names:
            self.project_menu.set(self.active_project.name)
        elif names:
            self.project_menu.set(names[0])

    def _on_project_selected(self, name: str) -> None:
        self.set_active_project(name)

    def set_active_project(self, name: str) -> bool:
        """Switch the active project. Views can veto (e.g. the Rules view with
        unsaved edits, when the user cancels). Returns True if switched."""
        if name != self.active_project.name:
            for view in list(self.views.values()):
                confirm = getattr(view, "confirm_project_switch", None)
                if confirm is not None and not confirm(name):
                    self.refresh_project_menu()   # undo the menu's selection
                    return False
        proj = self.projects.load(name)
        if proj is None or proj.no_change:
            self.refresh_project_menu()
            return False
        self.active_project = proj
        self.settings.active_project = name
        self.settings.save()
        self.refresh_project_menu()
        self._update_proj_status()
        self.notify_project_changed()
        return True

    def notify_project_changed(self) -> None:
        """Tell every built view the active project changed/was edited."""
        for view in self.views.values():
            if hasattr(view, "on_project_changed"):
                view.on_project_changed()

    def save_active_project(self) -> None:
        """Persist the active project and refresh dependent UI."""
        self.projects.save(self.active_project)
        self.settings.active_project = self.active_project.name
        self.settings.save()
        self.refresh_project_menu()
        self._update_proj_status()

    def _update_proj_status(self) -> None:
        self.proj_status.configure(
            text=f"Profile: {self.active_project.name}")

    # -- destinations ----------------------------------------------------
    def remember_destination(self, key: str, name: str) -> None:
        if self.settings.last_destinations.get(key) != name:
            self.settings.last_destinations[key] = name
            self.settings.save()

    def broadcast_destinations_changed(self) -> None:
        for view in self.views.values():
            if hasattr(view, "on_destinations_changed"):
                view.on_destinations_changed()

    # -- helpers ---------------------------------------------------------
    def _report_bug(self) -> None:
        from .bugreport import BugReportDialog
        BugReportDialog(self)

    def _on_close(self) -> None:
        rv = self.views.get("ondisk")
        if rv is not None and getattr(rv, "running", False):
            from tkinter import messagebox
            if not messagebox.askyesno(
                    "De-ID in Place is running",
                    "A De-ID in Place is in progress. Close anyway?\n\nIt is safe: "
                    "the study in progress is left unchanged and redone when "
                    "you resume from the folder's log.", parent=self):
                return
        try:
            self.settings.window_geometry = self._normal_geometry
            self.settings.window_maximized = self.state() == "zoomed"
            self.settings.last_view = getattr(self, "_current", "")
            self.settings.save()
        except Exception:  # noqa: BLE001
            pass
        # Stop the receive/export queue if it's running, so the process exits.
        qv = self.views.get("queue")
        if qv is not None and getattr(qv, "controller", None) is not None:
            try:
                qv.controller.stop()
            except Exception:  # noqa: BLE001
                pass
        try:
            self.pseudonyms.close()
        except Exception:  # noqa: BLE001
            pass
        # Stop the OHIF viewer server if it was started.
        try:
            from .. import ohif
            ohif.shutdown()
        except Exception:  # noqa: BLE001
            pass
        self.destroy()

    def enable_drop(self, widget, on_paths, on_enter=None, on_leave=None) -> bool:
        """Register a widget as a file/folder drop target."""
        if not self._dnd_ok:
            return False
        try:
            widget.drop_target_register(DND_FILES)

            def _drop(e):
                if on_leave:
                    on_leave()
                on_paths(list(self.tk.splitlist(e.data)))

            widget.dnd_bind("<<Drop>>", _drop)
            if on_enter:
                widget.dnd_bind("<<DropEnter>>", lambda e: on_enter())
            if on_leave:
                widget.dnd_bind("<<DropLeave>>", lambda e: on_leave())
            return True
        except Exception:  # noqa: BLE001
            return False


def main() -> None:
    app = App()
    app.mainloop()


if __name__ == "__main__":
    main()
