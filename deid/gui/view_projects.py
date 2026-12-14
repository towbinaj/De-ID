"""Profiles: the one screen for de-id recipes.

The top bar picks the profile (the app's active profile), shows what it does,
and creates / duplicates / renames / deletes / imports / exports profiles.
Below, two tabs work on the selected profile:

* **Rules** - the recipe editor (:class:`RulesView`, embedded);
* **Test on a sample** - before/after per tag on real files, with per-tag
  edits (:class:`ProfileBuilderView`, embedded; built on first use).

The embedded views stay registered in ``app.views`` under "rules" /
"builder", so project-change notifications and unsaved-edit guards reach
them, and ``app.select("rules" | "builder")`` opens the matching tab.
"""

from __future__ import annotations

import json
from tkinter import filedialog, messagebox, simpledialog

import customtkinter as ctk

from ..project import Project
from .base import View
from .theme import MUTED
from .widgets import PAD, set_tab

TAB_RULES = "Rules"
TAB_SAMPLE = "Test on a sample"
# app.select() keys of the embedded views -> their tab.
TABS = {"rules": TAB_RULES, "builder": TAB_SAMPLE}


class ProjectsView(View):
    key = "projects"
    title = "Profiles"
    description = ("A profile is a saved de-id recipe. Pick one, edit its "
                   "rules, and test it on a sample before you use it.")

    def build(self) -> None:
        self.body.grid_rowconfigure(1, weight=1)
        self.body.grid_columnconfigure(0, weight=1)

        # -- profile bar: picker, actions, what the profile does ---------------
        bar = ctk.CTkFrame(self.body, fg_color="transparent")
        bar.grid(row=0, column=0, sticky="ew", padx=PAD, pady=(PAD, 2))
        bar.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(bar, text="Profile",
                     font=ctk.CTkFont(size=14, weight="bold")).grid(
            row=0, column=0, sticky="w")
        self.menu = ctk.CTkOptionMenu(bar, width=260, dynamic_resizing=False,
                                      command=self._select)
        self.menu.grid(row=0, column=1, sticky="w", padx=PAD)
        ctk.CTkButton(bar, text="De-ID a Copy with it…", width=170,
                      fg_color="gray40", hover_color="gray30",
                      command=lambda: self.app.select("deid")).grid(
            row=0, column=2, sticky="e")
        acts = ctk.CTkFrame(bar, fg_color="transparent")
        acts.grid(row=1, column=0, columnspan=3, sticky="w", pady=(6, 0))
        small = dict(height=26)
        for text, cmd, w in (("New", self._new, 56),
                             ("Duplicate", self._duplicate, 80),
                             ("Rename", self._rename, 70)):
            ctk.CTkButton(acts, text=text, width=w, command=cmd,
                          **small).pack(side="left", padx=(0, 4))
        ctk.CTkButton(acts, text="Delete", width=62, fg_color="#a33",
                      hover_color="#c44", command=self._delete,
                      **small).pack(side="left", padx=(0, 12))
        for text, cmd in (("Export…", self._export),
                          ("Import…", self._import)):
            ctk.CTkButton(acts, text=text, width=70, fg_color="gray40",
                          hover_color="gray30", command=cmd,
                          **small).pack(side="left", padx=(0, 4))
        self.detail_summary = ctk.CTkLabel(bar, text="", anchor="w",
                                           justify="left", wraplength=600,
                                           text_color=MUTED)
        self.detail_summary.grid(row=2, column=0, columnspan=3, sticky="ew",
                                 pady=(4, 0))

        # -- tabs: the recipe editor and the sample test ---------------------
        self.tabs = ctk.CTkTabview(self.body, command=self._on_tab)
        self.tabs.grid(row=1, column=0, sticky="nsew", padx=4,
                       pady=(0, 4))
        self.tabs._segmented_button.configure(   # readable tab labels
            font=ctk.CTkFont(size=14, weight="bold"), height=32)
        self.sub: dict = {}
        for name in (TAB_RULES, TAB_SAMPLE):
            tab = self.tabs.add(name)
            tab.grid_rowconfigure(0, weight=1)
            tab.grid_columnconfigure(0, weight=1)
        self._embed("rules")              # the builder is built on first use
        self._render()

    # -- embedded views ------------------------------------------------------
    def _embed(self, key: str):
        view = self.sub.get(key)
        if view is not None:
            return view
        from .view_builder import ProfileBuilderView
        from .view_rules import RulesView
        cls = {"rules": RulesView, "builder": ProfileBuilderView}[key]
        view = cls(self.tabs.tab(TABS[key]), self.app, embedded=True)
        view.grid(row=0, column=0, sticky="nsew")
        self.sub[key] = view
        self.app.views[key] = view        # notifications + switch guards
        return view

    def show_tab(self, key: str):
        """Open the tab of an embedded view ("rules" / "builder")."""
        view = self._embed(key)
        set_tab(self.tabs, TABS[key])
        view.on_show()
        return view

    def _on_tab(self) -> None:
        key = next(k for k, t in TABS.items() if t == self.tabs.get())
        self._embed(key).on_show()

    # -- rendering -------------------------------------------------------
    def _render(self) -> None:
        p = self.app.active_project
        names = self.app.projects.names() or [p.name]
        self.menu.configure(values=names)
        self.menu.set(p.name)
        out = p.output_dir or "the local data folder's output folder"
        self.detail_summary.configure(
            text=f"{p.summary() or '(no actions)'}\nOutput: {out}")

    def on_project_changed(self) -> None:
        self._render()

    def on_show(self) -> None:
        self._render()
        key = next(k for k, t in TABS.items() if t == self.tabs.get())
        if key in self.sub:
            self.sub[key].on_show()

    # -- actions ---------------------------------------------------------
    def _select(self, name: str) -> None:
        if not self.app.set_active_project(name):
            self._render()                 # cancelled: undo the menu choice

    def _unique_name(self, base: str) -> str:
        names = set(self.app.projects.names(include_no_change=True))
        if base not in names:
            return base
        i = 2
        while f"{base} {i}" in names:
            i += 1
        return f"{base} {i}"

    def _new(self) -> None:
        proj = Project(name=self._unique_name("New profile"))
        self.app.projects.save(proj)
        self.app.set_active_project(proj.name)

    def _duplicate(self) -> None:
        cur = self.app.active_project
        copy = Project.from_dict(cur.to_dict())
        copy.name = self._unique_name(cur.name + " copy")
        self.app.projects.save(copy)
        self.app.set_active_project(copy.name)

    def _rename(self) -> None:
        cur = self.app.active_project
        new = simpledialog.askstring("Rename profile", "New name:",
                                     initialvalue=cur.name, parent=self)
        if not new or new.strip() == cur.name:
            return
        new = new.strip()
        if new in self.app.projects.names(include_no_change=True):
            messagebox.showerror("Rename", "A profile with that name exists.",
                                 parent=self)
            return
        old = cur.name
        cur.name = new
        self.app.projects.save(cur)
        self.app.projects.delete(old)
        self.app.set_active_project(new)

    def _export(self) -> None:
        cur = self.app.active_project
        path = filedialog.asksaveasfilename(
            title="Export profile", defaultextension=".json",
            filetypes=[("De-ID profile", "*.json")],
            initialfile=f"{cur.name}.json")
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(cur.to_dict(), fh, indent=2)
        except OSError as exc:
            messagebox.showerror("Export", f"Could not write: {exc}",
                                 parent=self)
            return
        messagebox.showinfo("Export", f"Exported '{cur.name}' to:\n{path}",
                            parent=self)

    def _import(self) -> None:
        path = filedialog.askopenfilename(
            title="Import profile",
            filetypes=[("De-ID profile", "*.json"), ("All files", "*.*")])
        if not path:
            return
        try:
            with open(path, encoding="utf-8") as fh:
                proj = Project.from_dict(json.load(fh))
        except (OSError, ValueError, TypeError) as exc:
            messagebox.showerror("Import", f"Not a valid profile file: {exc}",
                                 parent=self)
            return
        proj.name = self._unique_name(proj.name or "Imported profile")
        self.app.projects.save(proj)
        self.app.set_active_project(proj.name)
        messagebox.showinfo("Import", f"Imported as '{proj.name}'.",
                            parent=self)

    def _delete(self) -> None:
        cur = self.app.active_project
        if len(self.app.projects.names()) <= 1:
            messagebox.showinfo("Profiles", "Keep at least one profile.",
                                parent=self)
            return
        if not messagebox.askyesno("Delete profile",
                                   f"Delete '{cur.name}'?", parent=self):
            return
        self.app.projects.delete(cur.name)
        remaining = self.app.projects.names()
        self.app.set_active_project(remaining[0])
