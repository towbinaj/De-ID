"""Profile Builder view: build a project's tag profile from a data sample.

Load a sample of headers, pick a baseline project, and the real engine runs on
in-memory copies (``engine/profilebuilder.py``): every tag shows its original
value, its value after de-id, the action that applies, and any residual PHI.
Set actions on selected tags (Keep / Remove / Blank / Replace / Pseudonymize /
Morph) and the preview updates; then save the result as a new project or back
into the baseline.

Tag values may be PHI: they are shown on screen only and never logged; nothing
is written to disk except the project (tags and actions - never values) when
you save it.
"""

from __future__ import annotations

import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk

from ..engine import phitags
from ..engine import profilebuilder as pb
from ..logging_setup import get_logger
from .base import View
from .table import SortableTable
from .theme import MUTED
from .widgets import run_threaded, PAD

log = get_logger("builder")

_FILTERS = ["All tags", "Residual PHI / review", "PHI-flagged tags",
            "Changed by me", "Explicit actions", "Private tags",
            "In sequences"]
_RES_ICON = {pb.PHI: "⛔", pb.REVIEW: "⚠", "": ""}
_COLUMNS = [  # id, heading, width, sort kind, anchor
    ("res", "!", 28, "str", "center"),
    ("phi", "PHI", 40, "str", "center"),
    ("tag", "Tag", 106, "str", "w"),
    ("keyword", "Keyword", 150, "str", "w"),
    ("before", "Before (this file)", 160, "str", "w"),
    ("after", "After (this file)", 160, "str", "w"),
    ("action", "Action", 120, "str", "w"),
    ("outcome", "Result", 150, "str", "w"),
    ("files", "Files", 56, "num", "e"),
    ("vr", "VR", 34, "str", "center"),
    ("note", "Residual", 230, "str", "w"),
]
# Row backgrounds (light, dark): residual PHI red, to-review amber.
_RES_BG = {pb.PHI: ("#f8d0d0", "#5c2626"), pb.REVIEW: ("#fbefc8", "#54471f")}


class ProfileBuilderView(View):
    key = "builder"
    title = "Profile Builder"
    description = ("Test a profile on a data sample: see each tag before and "
                   "after, spot residual PHI, and set per-tag actions.")

    def build(self) -> None:
        self._samples: list = []
        self._total = 0
        self._baseline = None            # Project (as saved)
        self._edits: dict = {}           # hex -> (action, value)
        self._settings: dict = {}        # project-field overrides
        self._ev = None                  # last Evaluation
        self._file = 0                   # sample shown in before/after
        self._busy = False
        self._pending = False
        self._after_id = None
        self._loading = False

        b = self.body
        b.grid_rowconfigure(3, weight=1)
        b.grid_columnconfigure(0, weight=1)

        # -- sample + baseline -------------------------------------------
        top = ctk.CTkFrame(b, fg_color="transparent")
        top.grid(row=0, column=0, sticky="ew", padx=PAD, pady=(PAD, 2))
        top.grid_columnconfigure(0, weight=1)
        # Drop zone: one image, a series, a study or any folder - the files
        # are found and sampled whatever was dropped (no type to choose).
        self._zone_border = ("gray60", "gray45")
        zone = ctk.CTkFrame(top, border_width=2, corner_radius=8,
                            border_color=self._zone_border)
        zone.grid(row=0, column=0, sticky="ew")
        zone.grid_columnconfigure(1, weight=1)
        self.drop_lbl = ctk.CTkLabel(
            zone, text="↓  Drop an image, series, study or folder",
            font=ctk.CTkFont(size=14, weight="bold"))
        self.drop_lbl.grid(row=0, column=0, sticky="w", padx=(12, 8),
                           pady=(6, 0))
        btns = ctk.CTkFrame(zone, fg_color="transparent")
        btns.grid(row=0, column=2, rowspan=2, sticky="e", padx=8, pady=6)
        ctk.CTkButton(btns, text="Folder…", width=72,
                      command=self._pick_folder).pack(side="left")
        ctk.CTkButton(btns, text="Files…", width=62,
                      command=self._pick_files).pack(side="left", padx=(4, 0))
        self.sample_lbl = ctk.CTkLabel(zone, text="No sample loaded",
                                       text_color=MUTED, anchor="w")
        self.sample_lbl.grid(row=1, column=0, columnspan=2, sticky="w",
                             padx=12, pady=(0, 6))
        self._zone = zone
        # Baseline picker: standalone only. Inside the Profiles screen the
        # baseline is always the profile selected there (the active one).
        base = ctk.CTkFrame(top, fg_color="transparent")
        if not self.embedded:
            base.grid(row=0, column=1, sticky="e", padx=(PAD, 0))
        ctk.CTkLabel(base, text="Baseline profile").pack(anchor="w")
        self.base_menu = ctk.CTkOptionMenu(base, values=["(none)"], width=200,
                                           dynamic_resizing=False,
                                           command=self._pick_baseline)
        self.base_menu.pack()
        ok = False
        for w in (zone, self.drop_lbl, self.sample_lbl, btns):
            ok = self.app.enable_drop(w, self._on_drop,
                                      on_enter=self._zone_enter,
                                      on_leave=self._zone_leave) or ok
        if not ok:
            self.drop_lbl.configure(text="Add a folder or files")

        # -- actions for the selected tags -------------------------------
        act = ctk.CTkFrame(b, fg_color="transparent")
        act.grid(row=1, column=0, sticky="ew", padx=PAD, pady=2)
        ctk.CTkLabel(act, text="Set selected to:").pack(side="left",
                                                        padx=(0, 6))
        for a in pb.ACTIONS:
            label = "Default" if a == "DEFAULT" else pb.ACTION_LABELS[a]
            label = label.replace(" (CSV)", "")
            ctk.CTkButton(act, text=label + ("…" if a == "REPLACE" else ""),
                          width=10, height=26,
                          command=lambda x=a: self._set_action(x)).pack(
                side="left", padx=2)
        self.morph_btn = ctk.CTkButton(act, text="Morph setup…", width=110,
                                       height=26, fg_color="gray40",
                                       hover_color="gray30",
                                       command=self._morph_setup)
        self.morph_btn.pack(side="left", padx=(PAD, 2))

        # -- filters + file stepper --------------------------------------
        flt = ctk.CTkFrame(b, fg_color="transparent")
        flt.grid(row=2, column=0, sticky="ew", padx=PAD, pady=2)
        self.search = ctk.CTkEntry(flt, width=170,
                                   placeholder_text="search tag / keyword / value")
        self.search.pack(side="left")
        self.search.bind("<KeyRelease>", lambda _e: self._render())
        self.filter_menu = ctk.CTkOptionMenu(flt, values=_FILTERS, width=180,
                                             command=lambda _v: self._render())
        self.filter_menu.pack(side="left", padx=6)
        self.strip_chk = ctk.CTkCheckBox(
            flt, text="Strip all private", command=self._toggle_strip,
            checkbox_width=18, checkbox_height=18)
        self.strip_chk.pack(side="left", padx=6)
        self.next_btn = ctk.CTkButton(flt, text="▶", width=30,
                                      command=lambda: self._step(1))
        self.next_btn.pack(side="right")
        self.file_lbl = ctk.CTkLabel(flt, text="", text_color=MUTED)
        self.file_lbl.pack(side="right", padx=6)
        self.prev_btn = ctk.CTkButton(flt, text="◀", width=30,
                                      command=lambda: self._step(-1))
        self.prev_btn.pack(side="right")

        # -- table (the shared sortable table) ----------------------------
        self.table = SortableTable(b, _COLUMNS, filter_box=False,
                                   selection_bar=False, selectmode="extended",
                                   hscroll=True)
        self.table.grid(row=3, column=0, sticky="nsew", padx=PAD, pady=PAD)
        for col in ("before", "after"):
            self.table.stretch_column(col)
        for lvl, bg in _RES_BG.items():
            self.table.tag_style(lvl, background=bg)
        self.table.tag_style("edited", font=("Segoe UI", 10, "bold"))
        self.tree = self.table.tree
        self.app.enable_drop(self.tree, self._on_drop,
                             on_enter=self._zone_enter,
                             on_leave=self._zone_leave)
        self.tree.bind("<Button-3>", self._context_menu)
        self.tree.bind("<Double-1>", self._context_menu)

        # -- summary + save ----------------------------------------------
        self.summary = ctk.CTkLabel(b, text="", anchor="w", justify="left")
        self.summary.grid(row=4, column=0, sticky="ew", padx=PAD)
        bot = ctk.CTkFrame(b, fg_color="transparent")
        bot.grid(row=5, column=0, sticky="ew", padx=PAD, pady=(2, PAD))
        ctk.CTkButton(bot, text="Save as new profile…", width=170,
                      command=self._save_new).pack(side="right")
        self.save_base_btn = ctk.CTkButton(
            bot, text="Save to baseline…", width=150, fg_color="#b5651d",
            hover_color="#c8761f", command=self._save_baseline)
        self.save_base_btn.pack(side="right", padx=6)
        ctk.CTkButton(bot, text="Revert edits", width=110, fg_color="gray40",
                      hover_color="gray30",
                      command=self._revert).pack(side="right")

        self._refresh_projects(select=self.app.active_project.name)

    # -- projects --------------------------------------------------------
    def _refresh_projects(self, select: str | None = None) -> None:
        names = self.app.projects.names() or ["(none)"]
        self.base_menu.configure(values=names)
        want = select or (self._baseline.name if self._baseline else None)
        if want not in names:
            want = names[0]
        self.base_menu.set(want)
        if self._baseline is None or self._baseline.name != want or select:
            self._load_baseline(want)

    def _load_baseline(self, name: str) -> None:
        proj = self.app.projects.load(name)
        self._baseline = proj
        self._settings = {}
        if proj is not None:
            self.strip_chk.select() if proj.strip_all_private \
                else self.strip_chk.deselect()
        self._schedule()

    def set_baseline(self, name: str) -> None:
        """Called from the Rules view's "Open in Profile Builder"."""
        if self._edits and self._baseline and self._baseline.name != name:
            if not messagebox.askyesno(
                    "Profile Builder",
                    f"You have {len(self._edits)} unsaved tag edit(s) on "
                    f"“{self._baseline.name}”. Discard them and evaluate "
                    f"“{name}”?", parent=self):
                return
            self._edits = {}
        self._refresh_projects(select=name)

    def _pick_baseline(self, name: str) -> None:
        if self._baseline and name == self._baseline.name:
            return
        if self._edits:
            ans = messagebox.askyesnocancel(
                "Profile Builder",
                f"Keep your {len(self._edits)} tag edit(s) on top of "
                f"“{name}”?\n\nYes = keep them · No = discard · Cancel = stay "
                f"on “{self._baseline.name}”", parent=self)
            if ans is None:
                self.base_menu.set(self._baseline.name)
                return
            if not ans:
                self._edits = {}
        self._load_baseline(name)

    def on_show(self) -> None:
        if self.embedded:
            self._follow_active()
            return
        self._refresh_projects()

    def confirm_project_switch(self, new_name: str) -> bool:
        """Embedded: the baseline follows the active profile, so unsaved tag
        edits on the current one would be lost - ask first."""
        if not (self.embedded and (self._edits or self._settings)):
            return True
        if not messagebox.askyesno(
                "Test on a sample",
                f"You have {len(self._edits) + len(self._settings)} unsaved "
                f"tag edit(s) on “{self._baseline.name}” in Test on a sample. "
                f"Discard them and switch to “{new_name}”?", parent=self):
            return False
        self._edits, self._settings = {}, {}
        return True

    def _follow_active(self) -> None:
        """Embedded: evaluate the active profile (reloaded if it changed)."""
        name = self.app.active_project.name
        fresh = self.app.projects.load(name)
        if self._baseline is None or self._baseline.name != name:
            self._edits, self._settings = {}, {}
            self._refresh_projects(select=name)
        elif fresh is not None and fresh.to_dict() != self._baseline.to_dict():
            self._baseline = fresh
            self._schedule()

    def on_project_changed(self) -> None:
        if self.embedded:
            self._follow_active()
            return
        # A project may have been edited/renamed elsewhere: reload it.
        if self._baseline is not None:
            fresh = self.app.projects.load(self._baseline.name)
            if fresh is not None and fresh.to_dict() != self._baseline.to_dict():
                self._baseline = fresh
                self._schedule()
        self._refresh_projects()

    # -- sample ----------------------------------------------------------
    def _pick_folder(self) -> None:
        d = filedialog.askdirectory(title="Choose a sample folder")
        if d:
            self._load_sample([Path(d)])

    def _pick_files(self) -> None:
        fs = filedialog.askopenfilenames(
            title="Choose sample DICOM files",
            filetypes=[("DICOM", "*.dcm *.dic *.ima"), ("All files", "*.*")])
        if fs:
            self._load_sample([Path(f) for f in fs])

    def _zone_enter(self) -> None:
        self._zone.configure(border_color="#4f9dde")
        self.drop_lbl.configure(text="↓  Release to load the sample")

    def _zone_leave(self) -> None:
        self._zone.configure(border_color=self._zone_border)
        self.drop_lbl.configure(
            text="↓  Drop an image, series, study or folder")

    def _on_drop(self, paths) -> None:
        self._load_sample([Path(p) for p in paths])

    def _load_sample(self, paths: list) -> None:
        if self._loading:
            return
        self._loading = True
        self.sample_lbl.configure(text="Finding DICOM files…")

        def progress(done, total):
            self.after(0, lambda: self.sample_lbl.configure(
                text=f"Reading headers… {done:,} / {total:,}"))

        def work():
            files, total = pb.sample_files(paths)
            return pb.read_samples(files, on_progress=progress), total

        def done(result):
            self._loading = False
            samples, total = result
            if not samples:
                self.sample_lbl.configure(text="No DICOM files found")
                return
            self._samples, self._total, self._file = samples, total, 0
            self.sample_lbl.configure(text=pb.describe_sample(samples, total),
                                      text_color=("gray10", "gray90"))
            log.info("Profile Builder: sample of %d file(s)", len(samples))
            self._schedule(0)

        def err(exc, tb):
            self._loading = False
            self.sample_lbl.configure(text=f"Could not read sample: {exc}")

        run_threaded(self, work, done, err)

    # -- evaluation ------------------------------------------------------
    def _schedule(self, delay: int = 250) -> None:
        """Re-run the preview (debounced; one evaluation at a time)."""
        if self._after_id is not None:
            self.after_cancel(self._after_id)
        self._after_id = self.after(delay, self._evaluate)

    def _evaluate(self) -> None:
        self._after_id = None
        if not self._samples or self._baseline is None:
            self._render()
            return
        if self._busy:
            self._pending = True
            return
        self._busy = True
        self.summary.configure(text="Updating preview…")
        samples, base = self._samples, self._baseline
        edits, settings = dict(self._edits), dict(self._settings)

        def work():
            return pb.evaluate(samples, base, edits, settings)

        def done(ev):
            self._busy = False
            self._ev = ev
            self._render()
            if self._pending:
                self._pending = False
                self._schedule(0)

        def err(exc, tb):
            self._busy = False
            self.summary.configure(text=f"[ERROR] preview failed: {exc}")
            if self._pending:
                self._pending = False
                self._schedule(0)

        run_threaded(self, work, done, err)

    # -- rendering -------------------------------------------------------
    def _visible(self, r) -> bool:
        f = self.filter_menu.get()
        if f == "Residual PHI / review" and not r.residual:
            return False
        if f == "PHI-flagged tags" and r.phi == phitags.CLEAR:
            return False
        if f == "Changed by me" and r.hex not in self._edits:
            return False
        if f == "Explicit actions" and r.action == "DEFAULT":
            return False
        if f == "Private tags" and not r.private:
            return False
        if f == "In sequences" and not r.nested:
            return False
        return True

    def _render(self) -> None:
        ev = self._ev
        n = len(self._samples)
        if not ev or not self._samples:
            self.table.clear()
            self.file_lbl.configure(text="")
            self.summary.configure(
                text="Load a sample folder and pick a baseline profile."
                if not self._samples else "")
            return
        i = min(self._file, n - 1)
        s = self._samples[i]
        after = ev.after[i] if i < len(ev.after) else None
        status = ev.status[i] if i < len(ev.status) else "ok"
        name = s.label if len(s.label) <= 16 else s.label[:15] + "…"
        self.file_lbl.configure(text=f"{name} ({i + 1:,}/{n:,})")
        terms = [t for t in self.search.get().lower().split() if t]
        rows = []
        for r in ev.rows:
            if not self._visible(r):
                continue
            before_v, after_v = pb.file_values(s, after, r.key, status)
            if terms:
                hay = (f"{r.tag} {r.keyword} {r.vr} {before_v} {after_v} "
                       f"{r.outcome}").lower()
                if not all(t in hay for t in terms):
                    continue
            edited = r.hex in self._edits
            action = pb.ACTION_LABELS.get(r.action, r.action)
            if r.action == "REPLACE":
                action += f" = {r.value}"
            if edited:
                action = "✎ " + action
            outcome = r.outcome + (f" ({r.how})" if r.how else "") + \
                (" · mixed" if r.mixed else "")
            note = r.residual_reason + (
                f" ({r.residual_files} file(s))" if r.residual else "")
            tags = (r.residual, "edited" if edited else "")
            rows.append((r.hex, {
                "res": _RES_ICON[r.residual],
                "phi": phitags.ICONS.get(r.phi, ""), "tag": r.tag,
                "keyword": r.keyword or ("(private)" if r.private else ""),
                "before": before_v[:120], "after": after_v[:120],
                "action": action, "outcome": outcome,
                "files": f"{r.files_before}/{n}", "vr": r.vr, "note": note},
                tags))
        self.table.set_rows(rows)          # keeps selection + scroll position
        shown = len(rows)
        parts = [f"{shown} of {len(ev.rows)} tags",
                 f"⛔ {ev.residual_phi} residual PHI",
                 f"⚠ {ev.residual_review} to review",
                 f"✎ {len(self._edits)} edit(s)"]
        if ev.dropped:
            parts.append(f"{ev.dropped} file(s) dropped by drop rules")
        if ev.failed:
            parts.append(f"{ev.failed} file(s) failed")
        text = "   ·   ".join(parts)
        if ev.notes:
            text += "\n" + " ".join(ev.notes)
        self.summary.configure(
            text=text, text_color="#d9534f" if ev.residual_phi else
            ("gray10", "gray90"))

    def _step(self, delta: int) -> None:
        if self._samples:
            self._file = (self._file + delta) % len(self._samples)
            self._render()

    # -- editing ---------------------------------------------------------
    def _selected(self) -> list[str]:
        return list(self.tree.selection())

    def _set_action(self, action: str, hexes: list | None = None) -> None:
        hexes = hexes or self._selected()
        if not hexes:
            messagebox.showinfo("Profile Builder", "Select one or more tags "
                                "in the table first.", parent=self)
            return
        value = ""
        if action == "REPLACE":
            dlg = ctk.CTkInputDialog(
                title="Replace", text=f"Replacement value for "
                f"{len(hexes)} tag(s):")
            value = dlg.get_input()
            if value is None:
                return
        if action == "MORPH" and not self._morph_configured():
            if not self._morph_setup():
                return
        base = pb.explicit_actions(self._baseline) if self._baseline else {}
        for hx in hexes:
            want = (action, value)
            # An edit that just restates the baseline is no edit at all.
            if base.get(hx, ("DEFAULT", "")) == want:
                self._edits.pop(hx, None)
            else:
                self._edits[hx] = want
        self._schedule(0)

    def _context_menu(self, event) -> None:
        row = self.tree.identify_row(event.y)
        if not row:
            return
        if row not in self.tree.selection():
            self.tree.selection_set(row)
        menu = tk.Menu(self, tearoff=0)
        for a in pb.ACTIONS:
            menu.add_command(label=pb.ACTION_LABELS[a]
                             + ("…" if a == "REPLACE" else ""),
                             command=lambda x=a: self._set_action(x))
        if any(h in self._edits for h in self._selected()):
            menu.add_separator()
            menu.add_command(label="Undo my edit", command=self._undo_selected)
        menu.tk_popup(event.x_root, event.y_root)

    def _undo_selected(self) -> None:
        for hx in self._selected():
            self._edits.pop(hx, None)
        self._schedule(0)

    def _revert(self) -> None:
        if not self._edits and not self._settings:
            return
        if messagebox.askyesno("Profile Builder", "Discard all your edits?",
                               parent=self):
            self._edits, self._settings = {}, {}
            if self._baseline is not None:
                self._load_baseline(self._baseline.name)

    def _toggle_strip(self) -> None:
        self._settings["strip_all_private"] = bool(self.strip_chk.get())
        self._schedule(0)

    def _effective(self, field: str):
        if field in self._settings:
            return self._settings[field]
        return getattr(self._baseline, field, None) if self._baseline else None

    def _morph_configured(self) -> bool:
        f = self._effective("morph_file") or ""
        return bool(self._effective("morph_key_tag") and f
                    and Path(f).is_file())

    def _morph_setup(self) -> bool:
        """Ask for the morph key tag and crosswalk CSV. True if configured."""
        top = ctk.CTkToplevel(self)
        top.title("Morph setup")
        top.transient(self.winfo_toplevel())
        top.grab_set()
        result = {"ok": False}
        ctk.CTkLabel(top, justify="left", wraplength=420, text=(
            "Morph replaces tags with values looked up in a crosswalk CSV. "
            "The key tag's ORIGINAL value is matched against the CSV's first "
            "column; each Morph tag takes the value from its column (in the "
            "order the tags are listed in the profile).")).grid(
            row=0, column=0, columnspan=3, padx=PAD, pady=PAD, sticky="w")
        ctk.CTkLabel(top, text="Key tag").grid(row=1, column=0, padx=PAD,
                                               sticky="w")
        key = ctk.CTkEntry(top, width=200,
                           placeholder_text="PatientID or 00100020")
        key.grid(row=1, column=1, sticky="w")
        key.insert(0, self._effective("morph_key_tag") or "")
        ctk.CTkLabel(top, text="Crosswalk CSV").grid(row=2, column=0,
                                                     padx=PAD, sticky="w")
        file_var = tk.StringVar(value=self._effective("morph_file") or "")
        ctk.CTkEntry(top, textvariable=file_var, width=280).grid(
            row=2, column=1, sticky="w", pady=4)
        ctk.CTkButton(top, text="Browse…", width=80, command=lambda:
                      file_var.set(filedialog.askopenfilename(
                          parent=top, filetypes=[("CSV", "*.csv"),
                                                 ("All files", "*.*")])
                          or file_var.get())).grid(row=2, column=2, padx=PAD)
        hdr = ctk.CTkCheckBox(top, text="First row is a header")
        hdr.grid(row=3, column=1, sticky="w", pady=4)
        if self._effective("morph_has_header") is not False:
            hdr.select()
        msg = ctk.CTkLabel(top, text="", text_color="#d9534f")
        msg.grid(row=4, column=0, columnspan=3, padx=PAD, sticky="w")

        def ok():
            hx = pb._norm_hex(key.get())
            if not hx:
                msg.configure(text="Unknown key tag.")
                return
            if not Path(file_var.get()).is_file():
                msg.configure(text="Choose an existing CSV file.")
                return
            self._settings.update(morph_key_tag=hx,
                                  morph_file=file_var.get(),
                                  morph_has_header=bool(hdr.get()),
                                  morph_enabled=True)
            result["ok"] = True
            top.destroy()
            self._schedule(0)

        bar = ctk.CTkFrame(top, fg_color="transparent")
        bar.grid(row=5, column=0, columnspan=3, pady=PAD)
        ctk.CTkButton(bar, text="OK", width=90, command=ok).pack(side="left",
                                                                 padx=4)
        ctk.CTkButton(bar, text="Cancel", width=90, fg_color="gray40",
                      command=top.destroy).pack(side="left", padx=4)
        self.wait_window(top)
        return result["ok"]

    # -- saving ----------------------------------------------------------
    def _result_project(self, name: str):
        proj = pb.apply_edits(self._baseline, self._edits, self._settings)
        proj.name = name
        return proj

    def _residual_warning(self) -> str:
        ev = self._ev
        if ev and ev.residual_phi:
            return (f"\n\n⛔ The preview still shows residual PHI in "
                    f"{ev.residual_phi} tag(s) on this sample.")
        return ""

    def _save_baseline(self) -> None:
        if self._baseline is None:
            return
        if not self._edits and not self._settings:
            messagebox.showinfo("Profile Builder", "No edits to save.",
                                parent=self)
            return
        name = self._baseline.name
        if not messagebox.askyesno(
                "Overwrite profile?",
                f"This OVERWRITES the tag rules of “{name}” with your "
                f"{len(self._edits)} edit(s). Every future run, De-ID on Disk and "
                f"queue job using “{name}” will use them.{self._residual_warning()}"
                "\n\nSave to the baseline profile?", icon="warning",
                parent=self):
            return
        self._commit(self._result_project(name))

    def _save_new(self) -> None:
        if self._baseline is None:
            return
        dlg = ctk.CTkInputDialog(title="Save as new profile",
                                 text="Name for the new profile:")
        name = (dlg.get_input() or "").strip()
        if not name:
            return
        if name in self.app.projects.names(include_no_change=True):
            messagebox.showerror("Profile Builder", f"A profile named "
                                 f"“{name}” already exists.", parent=self)
            return
        warn = self._residual_warning()
        if warn and not messagebox.askyesno(
                "Residual PHI", warn.strip() + "\n\nSave anyway?",
                icon="warning", parent=self):
            return
        self._commit(self._result_project(name))

    def _commit(self, proj) -> None:
        self.app.projects.save(proj)
        log.info("Profile Builder: saved a profile with %d tag edit(s)",
                 len(self._edits))
        if self.app.active_project.name == proj.name:
            self.app.active_project = proj
        self._edits, self._settings = {}, {}
        self.app.refresh_project_menu()
        if self.embedded and self.app.active_project.name != proj.name:
            # A new profile: select it, so this tab keeps showing what was
            # just saved (the baseline follows the selected profile).
            self.app.set_active_project(proj.name)
        self.app.notify_project_changed()
        self._refresh_projects(select=proj.name)
        messagebox.showinfo("Profile Builder", f"Saved “{proj.name}”.",
                            parent=self)
