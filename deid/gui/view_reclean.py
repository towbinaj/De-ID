"""De-ID on Disk view: de-identify an existing folder IN PLACE, study by study.

Pick a folder, pick the project whose tag profile to apply, press Start. The
engine (``engine/reclean.py``) indexes the folder from headers, then cleans one
study at a time - originals are only replaced once a whole study succeeds - and
logs each study to ``De-ID_reclean_log.csv`` in that folder, so an interrupted
run resumes where it left off. Pixel steps are never applied here.

Worker-thread events only update a plain state dict; a timer on the UI thread
renders it, so hundreds of thousands of per-file events never flood Tk.
"""

from __future__ import annotations

import queue
import threading
import time
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk

from ..engine import reclean
from .base import View
from .theme import MUTED
from .widgets import LogBox, PAD

_WARN = "#d9a441"
_OK = "#5cb85c"


class RecleanView(View):
    key = "reclean"
    title = "De-ID on Disk"
    description = ("De-identify the DICOM tags of an existing folder in place, "
                   "one study at a time — resumable from the log.")

    def build(self) -> None:
        self.folder: Path | None = None
        self.backup: Path | None = None
        self.control: reclean.RunControl | None = None
        self._thread: threading.Thread | None = None
        self._events: queue.Queue = queue.Queue()
        self._st: dict = {}
        self._t0 = 0.0
        self._last_state: reclean.LogState | None = None

        b = self.body
        b.grid_columnconfigure(0, weight=1)
        b.grid_rowconfigure(6, weight=1)

        # -- folder -------------------------------------------------------
        row = ctk.CTkFrame(b, fg_color="transparent")
        row.grid(row=0, column=0, sticky="ew", padx=PAD, pady=(PAD, 2))
        row.grid_columnconfigure(1, weight=1)
        self.folder_btn = ctk.CTkButton(row, text="Choose folder…", width=140,
                                        command=self._pick_folder)
        self.folder_btn.grid(row=0, column=0, sticky="w")
        self.folder_lbl = ctk.CTkLabel(row, text="No folder chosen",
                                       anchor="w", text_color=MUTED)
        self.folder_lbl.grid(row=0, column=1, sticky="ew", padx=PAD)
        self.state_lbl = ctk.CTkLabel(b, text="", anchor="w", justify="left",
                                      wraplength=640)
        self.state_lbl.grid(row=1, column=0, sticky="ew", padx=PAD)

        # -- project ------------------------------------------------------
        prow = ctk.CTkFrame(b, fg_color="transparent")
        prow.grid(row=2, column=0, sticky="ew", padx=PAD, pady=(PAD, 2))
        prow.grid_columnconfigure(2, weight=1)
        ctk.CTkLabel(prow, text="De-ID profile:").grid(row=0, column=0,
                                                         sticky="w")
        self.proj_var = ctk.StringVar(value=self.app.active_project.name)
        self.proj_menu = ctk.CTkOptionMenu(
            prow, variable=self.proj_var, values=self.app.projects.names()
            or [self.app.active_project.name], command=self._pick_project,
            width=220)
        self.proj_menu.grid(row=0, column=1, sticky="w", padx=PAD)
        self.summary_lbl = ctk.CTkLabel(prow, text="", anchor="w",
                                        justify="left", wraplength=640,
                                        text_color=MUTED)
        self.summary_lbl.grid(row=1, column=0, columnspan=3, sticky="ew",
                              pady=(2, 0))

        # -- options ------------------------------------------------------
        opt = ctk.CTkFrame(b, fg_color="transparent")
        opt.grid(row=3, column=0, sticky="ew", padx=PAD, pady=(PAD, 2))
        opt.grid_columnconfigure(2, weight=1)
        self.keep_var = ctk.BooleanVar(value=False)
        ctk.CTkCheckBox(opt, text="Keep a copy of the originals in:",
                        variable=self.keep_var,
                        command=self._toggle_keep).grid(row=0, column=0,
                                                        sticky="w")
        self.backup_btn = ctk.CTkButton(opt, text="Choose…", width=90,
                                        command=self._pick_backup,
                                        state="disabled")
        self.backup_btn.grid(row=0, column=1, sticky="w", padx=PAD)
        self.backup_lbl = ctk.CTkLabel(opt, text="", anchor="w",
                                       text_color=MUTED)
        self.backup_lbl.grid(row=0, column=2, sticky="ew")
        self.retry_var = ctk.BooleanVar(value=False)
        ctk.CTkCheckBox(opt, text="Retry studies held for review last time",
                        variable=self.retry_var).grid(row=1, column=0,
                                                      columnspan=3,
                                                      sticky="w", pady=(4, 0))
        srow = ctk.CTkFrame(opt, fg_color="transparent")
        srow.grid(row=2, column=0, columnspan=3, sticky="w", pady=(4, 0))
        ctk.CTkLabel(srow, text="Pause and ask after").pack(side="left")
        self.streak_var = ctk.StringVar(value="5")
        ctk.CTkEntry(srow, textvariable=self.streak_var,
                     width=50).pack(side="left", padx=6)
        ctk.CTkLabel(srow, text="studies in a row fail (0 = never)").pack(
            side="left")

        # -- buttons ------------------------------------------------------
        bar = ctk.CTkFrame(b, fg_color="transparent")
        bar.grid(row=4, column=0, sticky="w", padx=PAD, pady=(PAD, 2))
        self.start_btn = ctk.CTkButton(bar, text="Start", width=110,
                                       command=self._start)
        self.start_btn.pack(side="left")
        self.fresh_btn = ctk.CTkButton(bar, text="Start fresh…", width=110,
                                       command=self._start_fresh,
                                       fg_color="gray40", hover_color="gray30")
        self.pause_btn = ctk.CTkButton(bar, text="Pause", width=90,
                                       command=self._toggle_pause,
                                       state="disabled")
        self.pause_btn.pack(side="left", padx=(PAD, 0))
        self.stop_btn = ctk.CTkButton(bar, text="Stop", width=80,
                                      command=self._stop, state="disabled",
                                      fg_color="#a33", hover_color="#c44")
        self.stop_btn.pack(side="left", padx=PAD)
        self._bar = bar

        # -- progress -----------------------------------------------------
        prog = ctk.CTkFrame(b, fg_color="transparent")
        prog.grid(row=5, column=0, sticky="ew", padx=PAD, pady=(PAD, 2))
        prog.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(prog, text="Studies", width=70,
                     anchor="w").grid(row=0, column=0, sticky="w")
        self.study_bar = ctk.CTkProgressBar(prog)
        self.study_bar.grid(row=0, column=1, sticky="ew")
        self.study_bar.set(0)
        ctk.CTkLabel(prog, text="Files", width=70,
                     anchor="w").grid(row=1, column=0, sticky="w", pady=(4, 0))
        self.file_bar = ctk.CTkProgressBar(prog)
        self.file_bar.grid(row=1, column=1, sticky="ew", pady=(4, 0))
        self.file_bar.set(0)
        self.prog_lbl = ctk.CTkLabel(prog, text="", anchor="w",
                                     justify="left")
        self.prog_lbl.grid(row=2, column=0, columnspan=2, sticky="ew",
                           pady=(4, 0))

        # Messages here never contain tag values or file paths (no PHI).
        self.log = LogBox(b, logger_name="reclean", height=140)
        self.log.grid(row=6, column=0, sticky="nsew", padx=PAD, pady=(2, PAD))

        self._refresh_project()

    # -- project ----------------------------------------------------------
    def _pick_project(self, name: str) -> None:
        if self.running:
            self.proj_var.set(self.app.active_project.name)
            return
        self.app.set_active_project(name)   # may be cancelled (unsaved Rules)
        self._refresh_project()

    def _refresh_project(self) -> None:
        p = self.app.active_project
        self.proj_menu.configure(values=self.app.projects.names() or [p.name])
        self.proj_var.set(p.name)
        txt = f"{p.summary() or '(no actions)'}"
        pix = (p.ocr_enabled or p.pixel_regions_enabled
               or p.remove_image_top or p.remove_image_left)
        if pix:
            txt += ("\nPixel steps in this profile (OCR / region blanking) are "
                    "skipped in De-ID on Disk — tags only.")
        if not p.basic_profile and not p.rules and not p.morph_enabled:
            txt += ("\n⚠ Basic Profile is OFF and there are no tag rules — "
                    "nothing would be de-identified.")
        self.summary_lbl.configure(text=txt)

    def on_show(self) -> None:
        if not self.running:
            self._refresh_project()
            self._refresh_state()

    def on_project_changed(self) -> None:
        if not self.running:
            self._refresh_project()

    # -- folder / log state -------------------------------------------------
    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _pick_folder(self) -> None:
        folder = filedialog.askdirectory(title="Folder to de-identify in place (De-ID on Disk)")
        if folder:
            self.folder = Path(folder)
            self.folder_lbl.configure(text=str(self.folder),
                                      text_color=("gray10", "gray90"))
            self._refresh_state()

    def _refresh_state(self) -> None:
        self.fresh_btn.pack_forget()
        if self.folder is None:
            self.state_lbl.configure(text="")
            self.start_btn.configure(text="Start")
            return
        st = reclean.read_log(self.folder)
        self._last_state = st
        pending = (self.folder / reclean.WORK_DIR / reclean.MANIFEST).exists()
        if not st.exists:
            self.state_lbl.configure(
                text="No previous De-ID on Disk in this folder.", text_color=MUTED)
            self.start_btn.configure(text="Start")
            return
        held = (f", {len(st.held_keys):,} held for review"
                if st.held_keys else "")
        if st.finished:
            msg = (f"A previous De-ID on Disk finished here ({st.completed:,} "
                   f"studies complete{held}). Start again to clean anything "
                   f"new; completed studies are skipped.")
        else:
            msg = (f"An unfinished De-ID on Disk was found ({st.completed:,} "
                   f"studies complete{held}). Resume continues where it "
                   f"stopped; completed studies are skipped.")
        if st.run_id and reclean.load_index(st.run_id) is not None:
            msg += ("\nA saved index for this folder is on this computer — "
                    "resume will not need to re-read every file.")
        elif st.run_id and not st.finished:
            msg += ("\nNo saved index on this computer — resume will re-read "
                    "file headers first (slower, but safe).")
        if pending:
            msg += "\nAn interrupted study commit will be finished first."
        if st.project and st.project != self.app.active_project.name:
            msg += (f"\n⚠ This folder is locked to profile “{st.project}”. "
                    f"Select that profile to continue, or use Start fresh to "
                    f"de-identify it on disk with “{self.app.active_project.name}”.")
        self.state_lbl.configure(text=msg, text_color=_WARN
                                 if "⚠" in msg else ("gray10", "gray90"))
        self.start_btn.configure(text="Start" if st.finished else "Resume")
        self.fresh_btn.pack(side="left", padx=(PAD, 0), after=self.start_btn)

    # -- options ------------------------------------------------------------
    def _toggle_keep(self) -> None:
        on = self.keep_var.get()
        self.backup_btn.configure(state="normal" if on else "disabled")
        if on and self.backup is None:
            self._pick_backup()
        if not on:
            self.backup_lbl.configure(text="")
        elif self.backup is not None:
            self.backup_lbl.configure(text=str(self.backup))

    def _pick_backup(self) -> None:
        folder = filedialog.askdirectory(
            title="Where to keep the originals (outside the folder being de-identified)")
        if folder:
            self.backup = Path(folder)
            self.backup_lbl.configure(text=str(self.backup))
        elif self.backup is None:
            self.keep_var.set(False)
            self.backup_btn.configure(state="disabled")

    # -- run ----------------------------------------------------------------
    def _start_fresh(self) -> None:
        if self.folder is None or self.running:
            return
        if not messagebox.askyesno(
                "Start fresh",
                "Set the existing De-ID on Disk log aside (it is renamed, not "
                "deleted) and treat every study in the folder as not yet "
                "cleaned?\n\nOnly do this to re-apply a profile to studies "
                "that were already de-identified.", parent=self):
            return
        reclean.archive_log(self.folder)
        self.log.write("Previous De-ID on Disk log set aside.")
        self._refresh_state()
        self._start()

    def _start(self) -> None:
        if self.running:
            return
        if self.folder is None:
            self._pick_folder()
            if self.folder is None:
                return
        if not self.folder.is_dir():
            messagebox.showerror("De-ID on Disk", "That folder no longer exists.",
                                 parent=self)
            return
        p = self.app.active_project
        try:
            reclean.check_project(self.folder, p.name)
        except reclean.ProjectMismatch as exc:
            messagebox.showerror(
                "Different profile",
                f"{exc}\n\nProfiles must not be mixed within one folder. "
                f"Select “{exc.logged}” to continue this De-ID on Disk, or use "
                f"Start fresh to re-apply a different profile to every "
                f"study.", parent=self)
            return
        st = reclean.read_log(self.folder)
        if (st.resumable and st.profile
                and st.profile != reclean.profile_fingerprint(
                    p.to_receiver_config())):
            if not messagebox.askyesno(
                    "Profile rules changed",
                    f"The rules of “{p.name}” (for example its date "
                    f"settings) changed since this De-ID on Disk started.\n\n"
                    f"Studies already cleaned keep the OLD settings; the rest "
                    f"would get the NEW ones, so this folder would be mixed."
                    f"\n\nContinue with the new settings anyway? (Use Start "
                    f"fresh to re-apply the new settings to every study.)",
                    icon="warning", parent=self):
                return
        try:
            streak = max(0, int(self.streak_var.get() or 0))
        except ValueError:
            messagebox.showerror("De-ID on Disk", "The failure limit must be a "
                                 "whole number.", parent=self)
            return
        backup = self.backup if self.keep_var.get() else None
        if self.keep_var.get() and backup is None:
            messagebox.showerror("De-ID on Disk", "Choose where to keep the "
                                 "originals, or untick that option.",
                                 parent=self)
            return
        if backup is not None:
            b, f = backup.resolve(), self.folder.resolve()
            if b == f or f in b.parents:
                messagebox.showerror(
                    "De-ID on Disk", "The originals folder must be outside the "
                    "folder being de-identified.", parent=self)
                return
        nothing = not p.basic_profile and not p.rules and not p.morph_enabled
        warn = ("\n\n⚠ This profile has the DICOM Basic Profile OFF and it has no tag "
                "rules — files would be rewritten but NOT de-identified."
                if nothing else "")
        keep = (f"Originals will be copied to:\n{backup}" if backup else
                "Originals will NOT be kept — this cannot be undone.")
        if not messagebox.askyesno(
                "De-ID on Disk in place",
                f"De-identify the DICOM tags of every study in:\n{self.folder}"
                f"\n\nusing profile “{p.name}”. Files are overwritten in "
                f"place, one study at a time.\n\n{keep}{warn}\n\nContinue?",
                icon="warning", parent=self):
            return

        cfg = p.to_receiver_config()
        pseudonymizer = p.build_pseudonymizer(self.app.pseudonyms)
        opts = reclean.RecleanOptions(keep_originals=backup,
                                      retry_held=self.retry_var.get(),
                                      fail_streak_limit=streak)
        self.control = reclean.RunControl()
        self._st = {"phase": "Indexing folder (headers only)…", "indexed": 0,
                    "todo": 0, "study": 0, "file": 0, "files_in_study": 0,
                    "done": 0, "held": 0, "files_done": 0, "files_total": 0}
        self._t0 = time.monotonic()
        folder, project_name = self.folder, p.name
        drop_rules = p.effective_drop_rules()
        self.log.write(f"--- De-ID on Disk started [{p.name}] ---")
        self._set_running(True)

        def work():
            try:
                res = reclean.run_reclean(
                    folder, cfg, project_name=project_name,
                    pseudonymizer=pseudonymizer, drop_rules=drop_rules,
                    options=opts, control=self.control,
                    on_event=self._on_event)
                self._events.put(("result", res))
            except Exception as exc:  # noqa: BLE001
                self._events.put(("error", f"{type(exc).__name__}: {exc}"))

        self._thread = threading.Thread(target=work, daemon=True)
        self._thread.start()
        self.after(200, self._tick)

    def _set_running(self, on: bool) -> None:
        state = "disabled" if on else "normal"
        for w in (self.start_btn, self.fresh_btn, self.folder_btn,
                  self.proj_menu, self.backup_btn):
            w.configure(state=state)
        if not on and not self.keep_var.get():
            self.backup_btn.configure(state="disabled")
        self.pause_btn.configure(state="normal" if on else "disabled",
                                 text="Pause")
        self.stop_btn.configure(state="normal" if on else "disabled")

    def _toggle_pause(self) -> None:
        c = self.control
        if c is None:
            return
        if c.paused:
            c.resume()
            self.pause_btn.configure(text="Pause")
            self.log.write("Resumed.")
        else:
            c.pause()
            self.pause_btn.configure(text="Resume")
            self.log.write("Paused (after the current file). Originals of "
                           "the current study are untouched until it "
                           "commits.")

    def _stop(self) -> None:
        if self.control is None:
            return
        if messagebox.askyesno(
                "Stop De-ID on Disk",
                "Stop now? The study in progress is abandoned (its files are "
                "left exactly as they were) and will be redone on resume. "
                "Completed studies stay done.", parent=self):
            self.control.stop()
            self.log.write("Stopping…")

    # Worker thread -> plain dict / queue only (no Tk calls here).
    def _on_event(self, kind: str, info: dict) -> None:
        st = self._st
        if kind == "index":
            st["indexed"] = info["files"]
        elif kind == "plan":
            st.update(phase="Cleaning", todo=info["todo"],
                      files_total=info["files"])
            self._events.put(("plan", info))
        elif kind == "study_start":
            st.update(study=info["index"], file=0,
                      files_in_study=info["files"])
        elif kind == "file":
            st["file"] = info["index"]
        elif kind == "study_done":
            st["done"] += 1
            st["files_done"] += info["files"]
        elif kind == "study_held":
            st["held"] += 1
            st["files_done"] += st.get("files_in_study", 0)
            self._events.put(("held", info))
        elif kind == "streak":
            self._events.put(("streak", info))

    def _tick(self) -> None:
        while True:
            try:
                kind, info = self._events.get_nowait()
            except queue.Empty:
                break
            self._handle(kind, info)
        self._render()
        if self.running or not self._events.empty():
            self.after(250, self._tick)
        else:
            self._render()

    def _handle(self, kind: str, info) -> None:
        if kind == "plan":
            if info.get("used_index"):
                extra = (f", plus {info['new_files']:,} new file(s) indexed"
                         if info.get("new_files") else "")
                self.log.write(f"Resuming from the saved index{extra}.")
            elif info.get("note"):
                self.log.write(f"Re-read file headers: {info['note']}.")
            self.log.write(
                f"Found {info['studies']:,} studies. {info['todo']:,} to "
                f"clean ({info['files']:,} files); {info['skipped']:,} "
                f"already complete; {info['skipped_held']:,} held last time "
                f"and skipped.")
        elif kind == "held":
            self.log.write(f"Study {info['index']:,}: held for review "
                           f"({info['failed']} file(s) failed) — left "
                           f"unchanged.")
        elif kind == "streak":
            self.pause_btn.configure(text="Resume")
            keep = messagebox.askyesno(
                "Several studies failed",
                f"{info['count']} studies in a row failed and were held for "
                f"review (left unchanged). This can mean the profile doesn't "
                f"suit this data, the disk is full, or the folder became "
                f"unreachable.\n\nKeep going?", icon="warning", parent=self)
            if keep and self.control is not None:
                self.control.resume()
                self.pause_btn.configure(text="Pause")
                self.log.write("Continuing after a failure streak.")
            elif self.control is not None:
                self.control.stop()
                self.log.write("Stopping after a failure streak.")
        elif kind == "result":
            self._finish(info)
        elif kind == "error":
            self.log.write(f"De-ID on Disk failed: {info}")
            messagebox.showerror("De-ID on Disk", f"De-ID on Disk stopped with an "
                                 f"error:\n{info}\n\nIt is safe to resume.",
                                 parent=self)
            self._set_running(False)
            self._refresh_state()

    def _render(self) -> None:
        st = self._st
        if not st:
            return
        if st["phase"].startswith("Indexing"):
            self.prog_lbl.configure(
                text=f"{st['phase']}  {st['indexed']:,} files read")
            return
        todo = max(st["todo"], 1)
        self.study_bar.set(min(1.0, (st["done"] + st["held"]) / todo))
        fis = max(st["files_in_study"], 1)
        self.file_bar.set(min(1.0, st["file"] / fis))
        elapsed = time.monotonic() - self._t0
        eta = ""
        if st["files_done"] and st["files_total"]:
            rate = st["files_done"] / max(elapsed, 1e-6)
            left = (st["files_total"] - st["files_done"]) / max(rate, 1e-6)
            eta = f"   ·   ~{_fmt(left)} left ({rate:,.0f} files/s)"
        paused = ("   ·   PAUSED" if self.control is not None
                  and self.control.paused and self.running else "")
        self.prog_lbl.configure(
            text=f"Study {st['study']:,} of {st['todo']:,}   ·   file "
                 f"{st['file']:,} of {st['files_in_study']:,}   ·   "
                 f"{st['done']:,} complete, {st['held']:,} held{eta}{paused}")

    def _finish(self, res: reclean.RecleanResult) -> None:
        self._set_running(False)
        if res.recovered_commit:
            self.log.write("Finished an interrupted study commit from the "
                           "previous run.")
        if res.tmp_swept:
            self.log.write(f"Removed {res.tmp_swept:,} leftover temp file(s) "
                           f"from an interrupted study.")
        verb = "Stopped" if res.stopped else "Finished"
        self.log.write(
            f"{verb} — {res.studies_done:,} studies complete, "
            f"{res.studies_held:,} held for review; files cleaned "
            f"{res.files_cleaned:,}, renamed {res.files_renamed:,}, dropped "
            f"{res.files_dropped:,}, quarantined {res.files_quarantined:,}.")
        # Folder names can carry PHI: name the log file, not its full path.
        self.log.write(f"Per-study log: {reclean.LOG_NAME} in the de-identified "
                       f"folder.")
        if res.index_deleted:
            self.log.write("Every study is complete — the local resume index "
                           "was deleted.")
        elif not res.stopped and res.studies_held:
            self.log.write(f"The local resume index is kept while studies "
                           f"are held (removed after "
                           f"{reclean.STALE_DAYS} days unused).")
        if res.studies_held:
            self.log.write("Held-study details (PHI — local only):")
            self.log.write(f"  {res.review_path}")
        if res.crosswalk_path and Path(res.crosswalk_path).exists():
            self.log.write("Re-ID crosswalk saved — PHI, keep secure, do NOT "
                           "share with the data:")
            self.log.write(f"  {res.crosswalk_path}")
        self.study_bar.set(1.0 if not res.stopped else self.study_bar.get())
        self._refresh_state()
        pv = self.app.views.get("pseudonyms")
        if pv is not None:
            pv.on_project_changed()


def _fmt(secs: float) -> str:
    secs = int(secs)
    h, rem = divmod(secs, 3600)
    m, s = divmod(rem, 60)
    return f"{h}h {m:02d}m" if h else f"{m}m {s:02d}s"
