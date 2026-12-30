"""De-ID a Copy (formerly De-identify): the one view for de-identifying local files and folders.

Most de-id work is "take this folder of studies, clean it, give me the output".
This view walks that path in three visible steps - drop a folder, read the
plain-English preview (including how many distinct patients it holds), press the
button - with the active profile. Its recipe is edited in Rules; progress,
per-folder failures and "Retry failed" come from the shared BatchRunner.
(It replaces the former separate Quick de-identify and Run views.)

The preview is the guardrail: it scans headers before anything is written and
states, in words, that each patient keeps a separate identity - or warns, with a
one-click fix, when the active project's settings would merge every patient into
one blank identifier.
"""

from __future__ import annotations

from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk

from .. import paths, preflight
from ..engine import fileops, fileproc, phicheck, scan
from ..project import _slug
from .base import View
from .batch import BatchRunner
from .panes import PaneStack
from .phiresults import PhiCheckBar, report_phi_check
from .runpanel import RunPanel, confirm_preflight
from .theme import MUTED
from .widgets import (DestinationPicker, LogBox, PAD, build_drop_zone,
                      run_threaded, section)

_OK = "#5cb85c"
_WARN = "#d9a441"


class DeidentifyView(View):
    key = "deid"
    title = "De-ID a Copy"
    description = ("Writes a de-identified copy to an output folder. Your "
                   "originals are not changed. Uses the active profile; each "
                   "patient keeps a separate identity.")
    see_also = ("Folder too big to copy, or should it be de-identified where "
                "it is? Use De-ID in Place →", "ondisk")
    nav_tip = ("Writes a de-identified copy to an output folder. Your "
               "originals are not changed.")

    def build(self) -> None:
        self.files: list[Path] = []
        self.out_dir: Path | None = None
        self._scan = None
        self._scanning = False

        self.body.grid_rowconfigure(0, weight=1)
        self.body.grid_columnconfigure(0, weight=1)

        # -- Step 1: pick files ---------------------------------------------
        self.stack = stack = PaneStack(self.body, self.app, "deid")
        stack.grid(row=0, column=0, sticky="nsew", pady=(4, 0))
        step1 = stack.add("files",
                          "1.  Choose files, a folder or ZIP files of DICOM")
        zone, self.count_lbl = build_drop_zone(
            self.app, step1, self._on_drop, "De-identify",
            [("Choose folder...", self._add_folder, 140),
             ("Add files...", self._add_files, 120),
             ("Clear", self._clear, 70)])
        zone.grid(row=0, column=0, sticky="ew", pady=(0, 2))

        # -- Step 2: preview ------------------------------------------------
        step2 = stack.add("preview", "2.  Preview — what's in it", weight=3,
                          minimum=110)
        step2.grid_rowconfigure(0, weight=1)
        card = ctk.CTkScrollableFrame(step2, height=60)
        card.grid(row=0, column=0, sticky="nsew")
        card.grid_columnconfigure(0, weight=1)
        self.overview_lbl = ctk.CTkLabel(
            card, text="Add a folder to see a preview.", anchor="w",
            justify="left", wraplength=760, text_color=MUTED)
        self.overview_lbl.grid(row=0, column=0, sticky="ew", padx=PAD,
                               pady=(PAD, 2))
        self.sep_lbl = ctk.CTkLabel(card, text="", anchor="w", justify="left",
                                    wraplength=760,
                                    font=ctk.CTkFont(size=13, weight="bold"))
        self.sep_lbl.grid(row=1, column=0, sticky="ew", padx=PAD, pady=(0, 2))
        self.drop_lbl = ctk.CTkLabel(card, text="", anchor="w", justify="left",
                                     wraplength=760, text_color=MUTED)
        self.drop_lbl.grid(row=2, column=0, sticky="ew", padx=PAD)
        self.fix_btn = ctk.CTkButton(
            card, text="Keep patients separate", width=200, fg_color=_WARN,
            hover_color="#c8922f", text_color="black",
            command=self._fix_separation)
        self.fix_btn.grid(row=3, column=0, sticky="w", padx=PAD, pady=(6, PAD))
        self.fix_btn.grid_remove()
        # Naming scheme: trial-style IDs like TRIAL_0001 (optional).
        name_fr = ctk.CTkFrame(card, fg_color="transparent")
        name_fr.grid(row=4, column=0, sticky="ew", padx=PAD, pady=(2, 2))
        ctk.CTkLabel(name_fr, text="Naming:").pack(side="left")
        self.trial_entry = ctk.CTkEntry(
            name_fr, width=170, placeholder_text="Trial name (e.g. ACRIN6698)")
        self.trial_entry.pack(side="left", padx=(6, 10))
        self.trial_entry.bind("<Return>", lambda _e: self._apply_naming())
        ctk.CTkLabel(name_fr, text="digits").pack(side="left")
        self.digits_menu = ctk.CTkOptionMenu(
            name_fr, width=70, values=["2", "3", "4", "5", "6"],
            command=lambda _v: self._apply_naming())
        self.digits_menu.set("4")
        self.digits_menu.pack(side="left", padx=(4, 10))
        ctk.CTkButton(name_fr, text="Apply", width=70,
                      command=self._apply_naming).pack(side="left")
        self.example_lbl = ctk.CTkLabel(card, text="", anchor="w",
                                        justify="left", wraplength=760,
                                        text_color=MUTED,
                                        font=ctk.CTkFont(size=11))
        self.example_lbl.grid(row=5, column=0, sticky="ew", padx=PAD)
        prow = ctk.CTkFrame(card, fg_color="transparent")
        prow.grid(row=6, column=0, sticky="ew", padx=PAD, pady=(4, PAD))
        prow.grid_columnconfigure(0, weight=1)
        self.proj_lbl = ctk.CTkLabel(
            prow, text="", anchor="w", justify="left", wraplength=640,
            text_color=MUTED, font=ctk.CTkFont(size=11))
        self.proj_lbl.grid(row=0, column=0, sticky="ew")
        ctk.CTkButton(prow, text="✎ Edit rules", width=110, height=24,
                      fg_color="gray40", hover_color="gray30",
                      command=lambda: self.app.select("rules")).grid(
            row=0, column=1, sticky="e", padx=(PAD, 0))

        # -- Step 3: output + run -------------------------------------------
        step3 = stack.add("output", "3.  Output folder")
        runbar = stack.bar()
        # Safety warning: this profile would not de-identify anything. Next
        # to the button, where no pane can hide it.
        self.warn_lbl = ctk.CTkLabel(runbar, text="", anchor="w",
                                     justify="left", wraplength=760,
                                     text_color=_WARN)
        self.warn_lbl.grid(row=0, column=0, sticky="ew")
        self.warn_lbl.grid_remove()

        outrow = ctk.CTkFrame(step3, fg_color="transparent")
        outrow.grid(row=0, column=0, sticky="ew")
        outrow.grid_columnconfigure(0, weight=1)
        self.out_lbl = ctk.CTkLabel(outrow, text="", anchor="w",
                                    text_color=MUTED, wraplength=640)
        self.out_lbl.grid(row=0, column=0, sticky="ew")
        ctk.CTkButton(outrow, text="Change output...", width=140,
                      fg_color="gray40", command=self._pick_out).grid(
            row=0, column=1, padx=(PAD, 0))
        # Optional: send the de-identified copy on (C-STORE) when done.
        sendrow = ctk.CTkFrame(step3, fg_color="transparent")
        sendrow.grid(row=1, column=0, sticky="ew", pady=(4, 0))
        self.send_var = ctk.BooleanVar(value=bool(self.app.settings.deid_send))
        ctk.CTkCheckBox(sendrow, text="Then send to", variable=self.send_var,
                        command=self._toggle_send).pack(side="left",
                                                        anchor="n")
        self.dest = DestinationPicker(sendrow, self.app, label="",
                                      remember_key="deid_dest")
        self.dest.pack(side="left", padx=(PAD, 0))
        self._toggle_send(save=False)

        # Progress lives in the BatchRunner below: buttons only here.
        self.panel = RunPanel(runbar, on_start=self._run, on_stop=self._cancel,
                              start_text="De-identify", stop_text="Cancel",
                              bars=(), status=False, big=True,
                              start_width=200)
        self.panel.grid(row=2, column=0, sticky="ew", pady=2)
        self.save_cw_btn = ctk.CTkButton(
            self.panel.extra, text="Save re-id key…", width=140,
            fg_color="gray40",
            command=self._save_crosswalk_copy)
        self.save_cw_btn.pack(side="left")
        self.save_cw_btn.pack_forget()

        self.phi_bar = PhiCheckBar(runbar)
        self.phi_bar.grid(row=3, column=0, sticky="ew")

        # Send progress (shown only while / after sending).
        self.send_fr = ctk.CTkFrame(runbar, fg_color="transparent")
        self.send_fr.grid(row=4, column=0, sticky="ew", pady=(2, 0))
        self.send_fr.grid_columnconfigure(1, weight=1)
        self.send_bar = ctk.CTkProgressBar(self.send_fr, width=220)
        self.send_bar.set(0)
        self.send_bar.grid(row=0, column=0, sticky="w")
        self.send_lbl = ctk.CTkLabel(self.send_fr, text="", anchor="w")
        self.send_lbl.grid(row=0, column=1, sticky="ew", padx=PAD)
        self.resend_btn = ctk.CTkButton(
            self.send_fr, text="Send again", width=110, fg_color="gray40",
            command=self._resend)
        self.resend_btn.grid(row=0, column=2, sticky="e")
        self.resend_btn.grid_remove()
        self.send_fr.grid_remove()
        self._send_job = None
        self._send_cancel = False

        logp = stack.add("log", "Log", weight=1, minimum=80)
        logp.grid_rowconfigure(0, weight=1)
        self.log = LogBox(logp, logger_name="deid", height=40)
        self.log.grid(row=0, column=0, sticky="nsew")

        # Opens by itself when something fails, in the room of
        # steps 1 and 2 (done by then).
        def attention():
            stack.set_open("failures", True)
            stack.set_open("files", False)
            stack.set_open("preview", False)

        fails = stack.add("failures", "Folders needing attention (failures)",
                          weight=2, opened=False, remember=False)
        self.runner = BatchRunner(self, verb="written")
        self.runner.build(runbar, self.panel.extra, fails, attention).grid(
            row=6, column=0, sticky="ew")

        self._refresh()

    # -- active-project / output defaults -------------------------------
    def _refresh(self) -> None:
        p = self.app.active_project
        self.proj_lbl.configure(
            text=f"Using profile “{p.name}” — {p.summary() or '(no actions)'}.")
        if preflight.check(p, preflight.DEID).has(preflight.DEID_OFF):
            self.warn_lbl.configure(
                text="⚠ This profile has the DICOM Basic Profile OFF and no "
                     "tag rules — output would NOT be de-identified. Edit it "
                     "in Rules.")
            self.warn_lbl.grid()
        else:
            self.warn_lbl.grid_remove()
        if not self.out_dir:
            self.out_dir = (Path(p.output_dir) if p.output_dir
                            else paths.data_dir() / "output")
        self.out_lbl.configure(text=f"Output folder: {self.out_dir}")
        self._sync_naming_widgets()
        self._update_example()
        self._update_button()

    def on_show(self) -> None:
        self._refresh()
        self._render_preview()

    def on_project_changed(self) -> None:
        self._refresh()
        self._rescan()

    # -- naming scheme ---------------------------------------------------
    def _sync_naming_widgets(self) -> None:
        """Reflect the active project's scheme into the trial / digits widgets."""
        p = self.app.active_project
        cur = self.trial_entry.get()
        want = p.pseudonym_prefix if (p.pseudonym_mode or "") == "custom" else ""
        if cur != want and self.focus_get() is not self.trial_entry:
            self.trial_entry.delete(0, "end")
            if want:
                self.trial_entry.insert(0, want)
        pad = str(int(p.pseudonym_pad or 4))
        if pad in ("2", "3", "4", "5", "6"):
            self.digits_menu.set(pad)

    def _apply_naming(self) -> None:
        """Turn the trial name + digits into the project's pseudonym scheme."""
        p = self.app.active_project
        trial = self.trial_entry.get().strip()
        try:
            pad = int(self.digits_menu.get())
        except ValueError:
            pad = 4
        p.pseudonymize = True
        tags = list(p.pseudonym_tags or [])
        for kw in ("PatientID", "AccessionNumber"):
            if kw not in tags:
                tags.append(kw)
        p.pseudonym_tags = tags
        p.pseudonym_pad = pad
        if trial:
            p.pseudonym_mode = "custom"
            p.pseudonym_prefix = trial
            self.log.write(f"Naming scheme: {p.pseudonym_example(1)}, "
                           f"{p.pseudonym_example(2)}, … (per patient & "
                           f"accession).")
        else:
            p.pseudonym_mode = "sequential"
            p.pseudonym_prefix = ""
        self.app.save_active_project()
        self.app.notify_project_changed()   # rescans + refreshes

    def _update_example(self) -> None:
        p = self.app.active_project
        ex = (f"Patients → {p.pseudonym_example(1)}, {p.pseudonym_example(2)}"
              f"   ·   Accessions → {p.pseudonym_example(1)}, "
              f"{p.pseudonym_example(2)}   (separate counters)")
        warn = False
        if self._scan is not None and self._scan.patient_count:
            n = self._scan.patient_count
            pad = int(p.pseudonym_pad or 0)
            cap = 10 ** pad - 1 if pad > 0 else None
            if cap is not None:
                ex += f"\n{n} patient(s) in this batch; {pad} digits → up to " \
                      f"{cap:,}."
                if n > cap:
                    ex += "  ⚠ add more digits."
                    warn = True
        self.example_lbl.configure(text=ex,
                                   text_color=(_WARN if warn else MUTED))

    # -- source management ----------------------------------------------
    def _add_files(self) -> None:
        chosen = filedialog.askopenfilenames(
            parent=self,
            filetypes=[("DICOM or ZIP", "*.dcm *.dic *.ima *.zip"),
                       ("All files", "*.*")])
        if chosen:
            self._add_paths([Path(p) for p in chosen])

    def _add_folder(self) -> None:
        folder = filedialog.askdirectory()
        if not folder:
            return
        self.count_lbl.configure(text="Scanning folder...")
        self._add_paths([Path(folder)])

    def _add_paths(self, chosen: list) -> None:
        """Add files, folders and ZIP files (read in place, not extracted)."""
        plain = [p for p in chosen if p.is_file()
                 and p.suffix.lower() != ".zip"]
        self.files.extend(plain)
        rest = [p for p in chosen if p not in plain]
        if not rest:
            self._after_change()
            return
        self.count_lbl.configure(text="Scanning...")

        def work():
            out, notes = [], []
            for d in rest:
                out.extend(fileops.find_dicom_files(d, zips=True,
                                                    notes=notes))
            return out, notes

        run_threaded(self, work, self._folder_done)

    def _folder_done(self, result) -> None:
        found, notes = result
        self.files.extend(found)
        zipped = sum(1 for f in found if fileops.zip_split(f) is not None)
        self.log.write(f"Added {len(found):,} file(s)" + (
            f", {zipped:,} of them inside ZIP files (read in place, not "
            "extracted)" if zipped else "") + ".")
        for note in notes:          # "<zip name>: ..." - the name stays on screen
            self.log.write(note, log_as="A ZIP file: " + note.partition(": ")[2])
        self._after_change()

    def _on_drop(self, dropped: list) -> None:
        self._add_paths([Path(p) for p in dropped])

    def _pick_out(self) -> None:
        folder = filedialog.askdirectory()
        if folder:
            self.out_dir = Path(folder)
            self.out_lbl.configure(text=f"Output folder: {self.out_dir}")

    def _clear(self) -> None:
        self.files = []
        self._scan = None
        self._after_change()

    def _after_change(self) -> None:
        self.files = list(dict.fromkeys(self.files))
        self.count_lbl.configure(text=f"{len(self.files):,} file(s).")
        self._rescan()
        self._update_button()

    def requeue(self, requeue_paths: list) -> None:
        """BatchRunner's "Retry failed…": replace the list with these files."""
        self.files = list(dict.fromkeys(Path(p) for p in requeue_paths))
        self._scan = None
        self._after_change()

    def _update_button(self) -> None:
        n = len(self.files)
        self.panel.set_start_text(f"De-identify {n:,} file(s)" if n
                                  else "De-identify")
        self.panel.set_start_enabled(bool(n))

    # -- preview ---------------------------------------------------------
    def _rescan(self) -> None:
        if self._scanning or not self.files:
            self._render_preview()
            return
        self._scanning = True
        self.overview_lbl.configure(text="Reading headers…")
        files = list(self.files)
        drop_rules = self.app.active_project.effective_drop_rules()

        def work():
            return scan.scan_files(files, drop_rules=drop_rules)

        run_threaded(self, work, self._scan_done)

    def _scan_done(self, result) -> None:
        self._scanning = False
        self._scan = result
        self._render_preview()
        self._update_example()

    def _render_preview(self) -> None:
        s = self._scan
        if not self.files:
            self.overview_lbl.configure(text="Add a folder to see a preview.",
                                        text_color=MUTED)
            self.sep_lbl.configure(text="")
            self.drop_lbl.configure(text="")
            self.fix_btn.grid_remove()
            return
        if s is None:
            self.overview_lbl.configure(text="Reading headers…",
                                        text_color=MUTED)
            return
        self.overview_lbl.configure(text=scan.overview(s), text_color=MUTED)
        level, msg = scan.patient_separation(self.app.active_project, s)
        color = {"ok": _OK, "warn": _WARN}.get(level, MUTED)
        self.sep_lbl.configure(text=msg, text_color=color)
        if level == "warn":
            self.fix_btn.grid()
        else:
            self.fix_btn.grid_remove()
        drops = []
        if s.would_drop:
            drops.append(f"{s.would_drop} object(s) would be dropped")
        if s.would_quarantine:
            drops.append(f"{s.would_quarantine} quarantined for review")
        if s.blank_id:
            drops.append(f"{s.blank_id} file(s) have no PatientID")
        self.drop_lbl.configure(text="  ·  ".join(drops))

    def _fix_separation(self) -> None:
        """One-click: turn on per-patient pseudonyms for the active project."""
        p = self.app.active_project
        p.pseudonymize = True
        tags = [str(t).replace(" ", "").lower() for t in (p.pseudonym_tags or [])]
        if "patientid" not in tags:
            p.pseudonym_tags = list(p.pseudonym_tags or []) + ["PatientID"]
        self.app.save_active_project()
        self.log.write("Turned on per-patient pseudonyms (PatientID) for "
                       f"“{p.name}”.")
        self.app.notify_project_changed()  # rescans + refreshes this view

    # -- run -------------------------------------------------------------
    def _cancel(self) -> None:
        if self._send_job is not None:
            self._send_cancel = True
            self.log.write("Stopping the send after the current file…")
            return
        self.runner.cancel()

    # -- send to a destination ------------------------------------------------
    def _toggle_send(self, save: bool = True) -> None:
        on = bool(self.send_var.get())
        self.dest.combo.configure(state="normal" if on else "disabled")
        if save and self.app.settings.deid_send != on:
            self.app.settings.deid_send = on
            self.app.settings.save()

    def on_destinations_changed(self) -> None:
        self.dest.refresh()

    def _send_node(self):
        return self.dest.get_node() if self.send_var.get() else None

    def _send_after_run(self, written: list) -> None:
        """End of a run: send this run's output if "Then send to" is on."""
        node = self._send_node()
        if node is None or not written:
            return
        ck = getattr(self, "_checker", None)
        if ck is not None and ck.leaks and not messagebox.askyesno(
                "Send anyway?",
                f"The PHI check flagged {ck.leaks:,} possible leak(s) in this "
                f"run's output. Review them (PHI check results) before "
                f"sending.\n\nSend {len(written):,} file(s) to {node.name} "
                f"anyway?", icon="warning", parent=self):
            self.log.write("Not sent: the PHI check flagged possible leaks. "
                           "Use Send again once reviewed.")
            self._last_unsent = list(written)
            self.send_fr.grid()
            self.send_lbl.configure(text=f"Not sent ({len(written):,} "
                                    "file(s) waiting).")
            self.resend_btn.grid()
            return
        self._start_send(node, written)

    def _start_send(self, node, files: list) -> None:
        from ..sendjob import SendJob
        job = SendJob(self.app.settings.my_aetitle, node, files)
        self._send_job = job
        self._send_cancel = False
        self._last_unsent = []
        self.send_fr.grid()
        self.resend_btn.grid_remove()
        self.send_bar.set(0)
        self.send_lbl.configure(text=f"Sending to {node.name}…")
        self.log.write(f"--- Sending {len(files):,} file(s) to {node.name} ---")
        self.panel.set_running(True)
        self.panel.set_start_enabled(False)

        def tick():
            if self._send_job is not job:
                return
            done, total, failed = job.progress()
            self.send_bar.set(done / total if total else 0)
            self.send_lbl.configure(
                text=f"Sending to {node.name}: {done:,} / {total:,}"
                + (f", {failed:,} failed" if failed else ""))
            self.after(300, tick)

        def finished(res):
            self._send_job = None
            self.panel.set_running(False)
            self._update_button()
            self._last_unsent = job.to_retry()
            self.send_bar.set(1 if not self._last_unsent else
                              res.sent / max(1, len(job.files)))
            if res.cancelled:
                text = (f"Send stopped: {res.sent:,} sent, "
                        f"{len(self._last_unsent):,} not sent.")
            elif self._last_unsent:
                text = (f"Sent {res.sent:,}, {len(self._last_unsent):,} "
                        f"failed.")
            else:
                text = f"Sent all {res.sent:,} file(s) to {node.name}."
            self.send_lbl.configure(text=text)
            self.log.write(text)
            if self._last_unsent:
                self.resend_btn.grid()

        def failed(exc, _tb):
            self._send_job = None
            self.panel.set_running(False)
            self._update_button()
            self._last_unsent = job.to_retry()
            self.send_lbl.configure(text=f"Send failed: {type(exc).__name__}")
            self.log.write(f"Send failed: {type(exc).__name__}")
            self.resend_btn.grid()

        run_threaded(self, lambda: job.run(lambda: self._send_cancel),
                     finished, failed)
        self.after(300, tick)

    def _resend(self) -> None:
        files = [f for f in getattr(self, "_last_unsent", []) if
                 Path(f).exists()]
        node = self._send_node()
        if node is None:
            messagebox.showinfo("Send again", "Tick “Then send to” and choose "
                                "a destination.", parent=self)
            return
        if not files:
            self.log.write("Nothing left to send.")
            self.resend_btn.grid_remove()
            return
        self._start_send(node, files)

    def _run(self) -> None:
        if not self.files:
            return
        p = self.app.active_project
        if not confirm_preflight(self, preflight.check(
                p, preflight.DEID, scan=self._scan)):
            return
        if self.send_var.get() and self.dest.get_node() is None:
            messagebox.showinfo(self.title, "Choose where to send (add "
                                "destinations in Settings), or untick "
                                "“Then send to”.", parent=self)
            return
        if not self.out_dir:
            self._pick_out()
            if not self.out_dir:
                return
        self.send_fr.grid_remove()

        cfg = p.to_receiver_config()
        pseudonymizer = p.build_pseudonymizer(self.app.pseudonyms)
        self._run_project = p
        files = list(self.files)
        out = str(self.out_dir)
        drop_rules = p.effective_drop_rules()
        self._qroot = paths.quarantine_dir() / _slug(p.name)
        self._last_result = None
        self._checker = phicheck.RunCheck(p)
        self.phi_bar.clear()
        checker = self._checker
        total = len(files)
        self.log.write(f"--- De-identifying {total:,} file(s) → {out} "
                       f"[{p.name}] ---")
        self.panel.set_running(True)

        def worker():
            res = fileproc.deidentify_files(
                files, out, cfg, self.runner.on_item,
                should_cancel=lambda: self.runner.cancelled,
                pseudonymizer=pseudonymizer, drop_rules=drop_rules,
                quarantine_root=self._qroot, checker=checker)
            self._last_result = res
            return res

        self.runner.run(total, "deid", worker, on_done=self._done)

    def _done(self) -> None:
        self.panel.set_running(False)
        self._update_button()
        res = getattr(self, "_last_result", None)
        if res:
            self.log.write(
                f"Done — de-identified {res['ok']:,}, dropped "
                f"{res['dropped']:,}, quarantined {res['quarantined']:,}, "
                f"failed {res['failed']:,}." + (
                    f" {res['duplicates']:,} shared a SOP Instance UID with "
                    "another file and were kept as separate files."
                    if res.get("duplicates") else ""))
            if res["quarantined"]:
                self.log.write(f"Quarantined originals set aside in "
                               f"{self._qroot}")
            self._write_crosswalk(res.get("crosswalk") or [])
            report_phi_check(self, getattr(self, "_checker", None),
                             getattr(self, "_run_project",
                                     self.app.active_project).name)
            if not self.runner.cancelled:
                self._send_after_run(res.get("written") or [])
        pv = self.app.views.get("pseudonyms")
        if pv is not None:
            pv.on_project_changed()

    def _write_crosswalk(self, rows: list) -> None:
        """Auto-save the re-id key to the local crosswalks folder (PHI)."""
        self._cw_rows = rows
        self.save_cw_btn.pack_forget()
        if not rows:
            self._cw_path = None
            return
        from .. import crosswalk
        p = getattr(self, "_run_project", self.app.active_project)
        path = crosswalk.default_path(p.name)
        try:
            crosswalk.write_crosswalk_csv(rows, path)
        except OSError as exc:
            self.log.write(f"Could not write crosswalk: {exc}")
            return
        self._cw_path = path
        # Never log PHI values — only the count and the path.
        self.log.write(f"Re-ID crosswalk ({len(rows)} study rows) saved — PHI, "
                       f"keep secure, do NOT share with the output:")
        self.log.write(f"  {path}")
        self.save_cw_btn.pack(side="left")

    def _save_crosswalk_copy(self) -> None:
        rows = getattr(self, "_cw_rows", None)
        if not rows:
            return
        if not messagebox.askyesno(
                "Save re-identification key",
                "This CSV maps pseudonyms back to real patients — it is PHI.\n\n"
                "Save it somewhere secure, separate from the de-identified "
                "output you share. Continue?", parent=self):
            return
        from .. import crosswalk
        p = getattr(self, "_run_project", self.app.active_project)
        dest = filedialog.asksaveasfilename(
            title="Save re-id crosswalk (PHI)", defaultextension=".csv",
            filetypes=[("CSV", "*.csv")],
            initialfile=crosswalk.default_path(p.name).name)
        if not dest:
            return
        try:
            crosswalk.write_crosswalk_csv(rows, dest)
        except OSError as exc:
            messagebox.showerror("Save crosswalk", f"Could not write: {exc}",
                                 parent=self)
            return
        self.log.write(f"Crosswalk copy saved to {dest}")
