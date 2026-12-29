"""Pixel De-ID view: black out burned-in text, on its own.

Pick images, find what to black out (or just draw boxes), review, write a
complete output set. The engine is :mod:`deid.pixeldeid`; the review list, the
box editor and the viewer are the Pixel PHI Scan's (this view subclasses
:class:`PixelScanView`). Unlike the scan, nothing is written until **Write
output**, every series is listed (so a miss can always be boxed by hand), and
images with nothing to black out are copied too.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk

from .. import imagefile, paths, pixeldeid, pixelscan
from ..engine import fileops, ocr
from .runpanel import OK, WARN, RunPanel
from .theme import MUTED
from .view_pixelscan import _STATUS_COLOR, PixelScanView
from .widgets import PAD, Tooltip, build_drop_zone, run_threaded, section

_MODES = {"PHI found": pixeldeid.MODE_PHI, "All text": pixeldeid.MODE_ALL,
          "Only boxes I draw": pixeldeid.MODE_MANUAL}
_MODE_NOTES = {
    pixeldeid.MODE_PHI: "Text matching the header, PHI labels, dates and IDs. "
                        "Other name-like text is listed for you to decide.",
    pixeldeid.MODE_ALL: "Every piece of text OCR reads, scan settings "
                        "included.",
    pixeldeid.MODE_MANUAL: "No text search: open a series and draw boxes. One "
                           "image's boxes can be copied to the whole series.",
}
_FILTER_LABELS = {"All studies": None,
                  "Needs review": pixelscan.STATUS_REVIEW,
                  "To black out": pixelscan.STATUS_CORRECTED,
                  "Nothing to do": pixelscan.STATUS_PASS}


class PixelDeidView(PixelScanView):
    key = "pixeldeid"
    title = "Pixel De-ID"
    description = ("Black out text burned into the images. Writes copies; "
                   "your originals are not changed.")
    see_also = ("The DICOM headers still identify the patient: run the "
                "output through De-ID a Copy too", "deid")
    nav_tip = ("Black out text burned into the images, automatically or with "
               "boxes you draw. Pixels only: headers are not de-identified.")
    REVIEW_NOTE = ("Your call  —  OK keeps the text visible, PHI blacks "
                   "it out")
    MATCHED_NOTE = ("Will be blacked out  —  Edit redactions… to keep one "
                    "visible or add boxes")

    def build(self) -> None:
        self.files: list[Path] = []
        self.out_dir: Path | None = None
        self._out_chosen = False         # picked by the user, not proposed
        self._others = 0                 # non-image files in added folders
        self._found = pixeldeid.Found()
        self._studies: list = []
        self._adjudications: dict = {}
        self._manual: dict = {}
        self._expanded: set = set()
        self._show_all: set = set()
        self._headers: list = []         # [(study, its header button)]
        self._written = None             # what the output on disk reflects
        self._written_dir: Path | None = None
        self._busy = False
        self._stop = threading.Event()
        self._mode = pixeldeid.MODE_PHI  # of the results shown
        self._viewer_started = self._viewer_dirty = False
        self._viewer_opened_at = 0.0
        self._report_paths = None
        try:
            from .. import ohif
            self._ohif_ok = ohif.available()
        except Exception:  # noqa: BLE001
            self._ohif_ok = False

        self.body.grid_columnconfigure(0, weight=1)
        self.body.grid_rowconfigure(6, weight=1)
        # Steps 1 and 2 fold into one line once there are results to review.
        self.setup = ctk.CTkFrame(self.body, fg_color="transparent")
        self.setup.grid(row=0, column=0, sticky="ew")
        self.setup.grid_columnconfigure(0, weight=1)
        self.folded = ctk.CTkFrame(self.body, fg_color="transparent")
        self.folded.grid(row=1, column=0, sticky="ew", padx=PAD, pady=(PAD, 0))
        ctk.CTkButton(self.folded, text="Change input...", width=130,
                      fg_color="gray40",
                      command=lambda: self._fold(False)).pack(side="left")
        self.folded_lbl = ctk.CTkLabel(self.folded, text="", anchor="w",
                                       text_color=MUTED)
        self.folded_lbl.pack(side="left", padx=PAD)
        self.folded.grid_remove()
        section(self.setup, "1.  Choose files or a folder").grid(
            row=0, column=0, sticky="w", padx=PAD, pady=(PAD, 2))
        zone, self.count_lbl = build_drop_zone(
            self.app, self.setup, self._on_drop, "Find text",
            [("Add files...", self._add_files, 120),
             ("Add folder...", self._add_folder, 120),
             ("Clear", self._clear, 70)])
        zone.grid(row=1, column=0, sticky="ew", padx=PAD, pady=(0, 4))

        opt = ctk.CTkFrame(self.setup, fg_color="transparent")
        opt.grid(row=2, column=0, sticky="ew", padx=PAD, pady=(4, 0))
        section(opt, "2.  Black out").pack(side="left", padx=(0, PAD))
        self.mode = ctk.CTkSegmentedButton(opt, values=list(_MODES),
                                           command=lambda _v: self._sync_mode())
        self.mode.set("PHI found" if ocr.available() else "Only boxes I draw")
        self.mode.pack(side="left")
        self._region_script = ""         # "" = bundled MIRC CTP library
        self.regions_cb = ctk.CTkCheckBox(
            opt, text="+ known device regions", command=self._toggle_regions)
        self.regions_cb.pack(side="left", padx=(PAD, 0))
        Tooltip(self.regions_cb, "Also blank the fixed areas where known "
                "devices print patient details (CTP library). Works without "
                "OCR.")
        self.region_btn = ctk.CTkButton(opt, text="CTP script…", width=100,
                                        fg_color="gray40",
                                        command=self._pick_region_script)
        self.region_lbl = ctk.CTkLabel(opt, text="", text_color=MUTED,
                                       font=ctk.CTkFont(size=11))
        self.mode_lbl = ctk.CTkLabel(self.setup, text="", anchor="w",
                                     justify="left", text_color=MUTED)
        self.mode_lbl.grid(row=3, column=0, sticky="ew", padx=PAD)

        outrow = ctk.CTkFrame(self.body, fg_color="transparent")
        outrow.grid(row=4, column=0, sticky="ew", padx=PAD, pady=(4, 0))
        section(outrow, "3.  Output").pack(side="left", padx=(0, PAD))
        ctk.CTkButton(outrow, text="Change output...", width=130,
                      fg_color="gray40", command=self._pick_out).pack(
            side="left")
        self.open_btn = ctk.CTkButton(outrow, text="Open folder", width=100,
                                      fg_color="gray40",
                                      command=self._open_output)
        self.copy_cb = ctk.CTkCheckBox(
            outrow, text="Include unchanged images", command=self._changed)
        self.copy_cb.select()
        self.copy_cb.pack(side="right")
        Tooltip(self.copy_cb, "On: the output folder is the complete set. "
                "Off: only images with something blacked out are written.")
        self.out_lbl = ctk.CTkLabel(outrow, text="", anchor="w",
                                    text_color=MUTED)
        self.out_lbl.pack(side="left", padx=PAD, fill="x", expand=True)
        self.out_tip = Tooltip(self.out_lbl, "")

        self.run = RunPanel(self.body, on_start=self._scan,
                            on_stop=self._stop.set, start_text="Find text",
                            start_width=130)
        self.run.grid(row=5, column=0, sticky="ew", padx=PAD, pady=(PAD, 2))
        self.run.status_lbl.configure(wraplength=760)
        self.run.detail_lbl.configure(wraplength=760)
        self.write_btn = ctk.CTkButton(
            self.run.extra, text="Write output", width=170, state="disabled",
            fg_color="#b5651d", hover_color="#c8761f", command=self._write)
        self.write_btn.pack(side="left")
        self.filter = ctk.CTkOptionMenu(self.run.extra, width=140,
                                        values=list(_FILTER_LABELS),
                                        command=lambda _v: self._render())
        self.filter.set("All studies")
        self.filter.pack(side="right")
        self.save_btn = ctk.CTkButton(self.run.extra, text="Save report…",
                                      width=110, fg_color="gray40",
                                      command=self._save_report)

        self.results = ctk.CTkScrollableFrame(self.body, label_text="Studies")
        self.results.grid(row=6, column=0, sticky="nsew", padx=PAD,
                          pady=(4, PAD))
        self.results.grid_columnconfigure(0, weight=1)
        self._sync_mode()
        self._update_count()

    def on_show(self) -> None:
        if not ocr.available() and not self._studies and not self._busy:
            self.run.set_status(
                "⚠ No OCR engine (Tesseract) found: text can't be searched "
                "for, but drawing boxes and known device regions work. "
                + ("Use “⚠ Repair components” in the bottom bar."
                   if paths.is_frozen() else
                   "Developers: run python scripts/fetch_tesseract.py."), WARN)

    # -- options -----------------------------------------------------------
    def _sync_mode(self) -> None:
        mode = _MODES[self.mode.get()]
        self.mode_lbl.configure(text=_MODE_NOTES[mode])
        self.run.set_start_text("Load images" if mode == pixeldeid.MODE_MANUAL
                                else "Find text")

    def _fold(self, folded: bool) -> None:
        if folded:
            self.folded_lbl.configure(
                text=f"{len(self.files):,} image file(s)  ·  "
                     f"{next(k for k, m in _MODES.items() if m == self._mode)}")
            self.setup.grid_remove()
            self.folded.grid()
        else:
            self.folded.grid_remove()
            self.setup.grid()

    def _sync_output_controls(self) -> None:
        """The scan's output row; this view's is always shown."""

    def _refresh_out(self) -> None:
        # The end of the path is the part that tells folders apart.
        d = self.out_dir
        self.out_lbl.configure(text="" if d is None else str(d)
                               if len(d.parts) < 3 else
                               str(Path("…", d.name)))
        self.out_tip.text = str(d or "No folder chosen yet.")

    def _pick_out(self) -> None:
        folder = filedialog.askdirectory(title="Output folder")
        if folder:
            self.out_dir, self._out_chosen = Path(folder), True
            self._refresh_out()
            self._changed()

    def _propose_out(self) -> None:
        """Until the user picks one: next to the input, "<name>_pixel-deid"."""
        if self._out_chosen:
            return
        base = pixelscan.mirror_base(self.files) if self.files else None
        self.out_dir = (None if base is None else
                        base.with_name(base.name + "_pixel-deid")
                        if base.name else base / "pixel-deid")
        self._refresh_out()

    # -- sources -----------------------------------------------------------
    def _add_folder(self) -> None:
        folder = filedialog.askdirectory()
        if folder:
            self._on_drop([folder])

    def _on_drop(self, dropped: list) -> None:
        if self._busy:
            return
        self.count_lbl.configure(text="Looking for images…")
        last = [0.0]

        def progress(done, total):
            now = time.monotonic()
            if now - last[0] >= 0.2:
                last[0] = now
                self.after(0, lambda: self.count_lbl.configure(
                    text=f"Looking for images… {max(done, total):,} files"))
        run_threaded(self, lambda: pixeldeid.discover(dropped, progress),
                     self._discovered, self._discover_failed)

    def _discovered(self, got) -> None:
        files, others = got
        self._others += others
        self.files.extend(files)
        self._update_count()

    def _discover_failed(self, exc, _tb) -> None:
        self._update_count()
        messagebox.showerror("Pixel De-ID", f"Could not read it:\n{exc}",
                             parent=self)

    def _update_count(self) -> None:
        self.files = list(dict.fromkeys(self.files))
        text = f"{len(self.files):,} image file(s)."
        if self._others:
            text += f"  {self._others:,} other file(s) will be left out."
        self.count_lbl.configure(text=text)
        self._propose_out()

    def _clear(self) -> None:
        if self._busy:
            return
        self.files, self._others, self._out_chosen = [], 0, False
        self._reset_results()
        self._clear_list()
        self.run.reset()
        self._update_count()
        self._changed()

    def _reset_results(self) -> None:
        self._found = pixeldeid.Found()
        self._studies = []
        self._adjudications, self._manual = {}, {}
        self._expanded, self._show_all = set(), set()
        self._written, self._written_dir = None, None
        self._viewer_started = self._viewer_dirty = False
        self._report_paths = None
        self.save_btn.pack_forget()
        self.open_btn.pack_forget()

    def _clear_list(self) -> None:
        self._headers = []
        for w in self.results.winfo_children():
            w.destroy()

    # -- find --------------------------------------------------------------
    def _begin(self) -> None:
        self._busy = True
        self._stop.clear()
        self.run.set_running(True)
        self.write_btn.configure(state="disabled")
        self.run.set_progress(0)
        self.run.set_detail("")

    def _progress(self, verb: str):
        last = [0.0]

        def cb(done, total):
            now = time.monotonic()
            if now - last[0] < 0.1 and done < total:
                return
            last[0] = now

            def show():
                if self._busy:
                    self.run.set_progress(done / max(1, total))
                    self.run.set_status(f"{verb} {done:,} of {total:,}…")
            self.after(0, show)
        return cb

    def _failed(self, exc, _tb) -> None:
        self._busy = False
        self.run.set_running(False)
        self.run.set_status("")
        self._changed()
        messagebox.showerror("Pixel De-ID", str(exc), parent=self)

    def _scan(self) -> None:
        if self._busy:
            return
        if not self.files:
            messagebox.showinfo("Pixel De-ID", "Add files or a folder first.",
                                parent=self)
            return
        mode = _MODES[self.mode.get()]
        if mode != pixeldeid.MODE_MANUAL and not ocr.available():
            messagebox.showwarning(
                "Pixel De-ID", "No OCR engine was found, so text can't be "
                "searched for. Choose “Only boxes I draw” instead (known "
                "device regions work there too).", parent=self)
            return
        if (self._adjudications or self._manual) and self._written != \
                self._decisions() and not messagebox.askyesno(
                "Pixel De-ID", "Starting again discards your boxes and "
                "decisions, which are not written yet. Continue?",
                parent=self):
            return
        files = [f for f in self.files
                 if fileops.looks_like_dicom(f) or imagefile.is_image(f)]
        skipped = len(self.files) - len(files)
        if skipped:
            messagebox.showwarning(
                "Unsupported files skipped",
                f"{skipped} file(s) are neither DICOM nor supported images. "
                "They will NOT be in the output.", parent=self)
        if not files:
            return
        regions, script = bool(self.regions_cb.get()), self._region_script
        self._reset_results()
        self._clear_list()
        self._mode = mode
        self._begin()
        run_threaded(self, lambda: pixeldeid.find(
            files, mode=mode, pixel_regions=regions,
            pixel_regions_script=script, should_cancel=self._stop.is_set,
            on_item=self._progress("Looking at")), self._scan_done,
            self._failed)

    def _scan_done(self, found) -> None:
        self._busy = False
        self.run.set_running(False)
        self._found, self._studies = found, found.studies
        review = [s.study_uid for s in self._studies
                  if self._study_status(s) == pixelscan.STATUS_REVIEW]
        self._expanded = ({s.study_uid for s in self._studies}
                          if len(self._studies) <= 2 else set(review[:5]))
        self._save_local_report()
        self._fold(bool(self._studies))
        self._render()

    def _save_local_report(self) -> None:
        """Findings (PHI) go to the local data folder, as for the scan."""
        if self._mode == pixeldeid.MODE_MANUAL:
            return
        if self._report_paths is None:
            self._report_paths = pixelscan.default_report_paths()
        ov, fn = self._report_paths
        try:
            pixelscan.write_overview_csv(self._studies, ov)
            pixelscan.write_findings_csv(self._studies, fn,
                                         self._adjudications)
        except OSError:
            return
        self.save_btn.pack(side="right", padx=(0, 6))

    # -- decisions ---------------------------------------------------------
    def _decisions(self) -> tuple:
        """Everything that decides the output, to tell if it is up to date."""
        return (dict(self._adjudications),
                {p: (tuple(e.get("boxes") or ()), bool(e.get("drop")))
                 for p, e in self._manual.items()},
                {(i.path, k) for st in self._studies for se in st.series
                 for i in se.instances for k, f in enumerate(i.findings)
                 if f.get("ignored")},
                bool(self.copy_cb.get()), str(self.out_dir))

    def _tally(self, st) -> tuple[int, int, int]:
        """(images to black out, images excluded, findings undecided)."""
        redact = excluded = 0
        undecided = set()
        for se in st.series:
            for i in se.instances:
                if (self._manual.get(i.path) or {}).get("drop"):
                    excluded += 1
                    continue
                if pixeldeid.boxes_for(st, se, i, self._adjudications,
                                       self._manual):
                    redact += 1
                undecided |= {(se.series_uid, f["text"]) for f in i.findings
                              if pixeldeid.decision(
                                  st, se, f, self._adjudications) is None}
        return redact, excluded, len(undecided)

    def _study_status(self, st, tally=None) -> str:
        redact, excluded, undecided = tally or self._tally(st)
        return (pixelscan.STATUS_REVIEW if undecided else
                pixelscan.STATUS_CORRECTED if redact or excluded else
                pixelscan.STATUS_PASS)

    @staticmethod
    def _editor_display(_insts) -> dict:
        """Always the original: each write starts from it, so a box taken away
        here really is gone from the next output."""
        return {}

    def _changed(self) -> None:
        """A decision, box or option changed: refresh the totals + button."""
        if self._busy:
            return
        ready = bool(self._studies)
        current = ready and self._written == self._decisions()
        self.write_btn.configure(
            state="normal" if ready else "disabled",
            text="Write again" if current else "Write output")
        if not ready:
            return
        by_study = {id(s): self._tally(s) for s in self._studies}
        for st, btn in self._headers:
            self._label_header(st, btn, by_study[id(st)])
        tallies = by_study.values()
        redact, excluded, undecided = (sum(c) for c in zip(*tallies))
        total = sum(s.n_instances for s in self._studies)
        parts = [f"{redact:,} of {total:,} image(s) to black out"]
        if excluded:
            parts.append(f"{excluded:,} excluded")
        if undecided:
            parts.append(f"{undecided:,} finding(s) need your decision")
        text = "  ·  ".join(parts) + "."
        if current:
            text = f"✓ Output is up to date.  {text}"
        elif self._written is not None:
            text = f"Changes not written yet.  {text}"
        self.run.set_status(text, OK if current else
                            WARN if undecided or self._written is not None
                            else None)

    def _update_adj_counter(self) -> None:   # the scan view's change hook
        self._changed()

    # -- results -----------------------------------------------------------
    def _render(self) -> None:
        self._clear_list()
        self._render_problems()
        want = _FILTER_LABELS.get(self.filter.get())
        shown = 0
        for st in self._studies:
            if want is not None and self._study_status(st) != want:
                continue
            if shown >= self._STUDY_CAP:
                ctk.CTkLabel(
                    self.results, anchor="w", text_color=MUTED,
                    text=f"Only the first {self._STUDY_CAP} studies are "
                         "listed. The rest are still written; use the filter "
                         "to reach them.").grid(sticky="ew", padx=8, pady=6)
                break
            self._render_study_header(st)
            shown += 1
        self._changed()

    def _render_problems(self) -> None:
        bad = self._found.problems
        lines = []
        if bad:
            lines.append(f"⚠ {len(bad):,} file(s) could not be checked and "
                         "will NOT be in the output:")
            lines += [f"     {Path(p).name}: {why}" for p, why in bad[:10]]
            if len(bad) > 10:
                lines.append(f"     … and {len(bad) - 10:,} more")
        if self._found.not_reached:
            lines.append(f"⚠ Stopped early: {self._found.not_reached:,} "
                         "file(s) were not looked at and will NOT be in the "
                         "output.")
        if lines:
            ctk.CTkLabel(self.results, text="\n".join(lines), anchor="w",
                         justify="left", text_color=WARN,
                         wraplength=720).grid(sticky="ew", padx=8, pady=6)

    def _render_study_header(self, st) -> None:
        btn = ctk.CTkButton(
            self.results, anchor="w", height=30,
            fg_color=("gray85", "gray20"), hover_color=("gray78", "gray28"),
            font=ctk.CTkFont(size=13, weight="bold"),
            command=lambda s=st: self._toggle_study(s))
        btn.grid(sticky="ew", padx=4, pady=(8, 0))
        self._headers.append((st, btn))      # _changed fills in the text
        if st.study_uid in self._expanded:
            detail = ctk.CTkFrame(self.results, fg_color="transparent")
            detail.grid(sticky="ew")
            detail.grid_columnconfigure(0, weight=1)
            self._build_study_detail(st, detail)

    def _label_header(self, st, btn, tally) -> None:
        redact, excluded, undecided = tally
        status = self._study_status(st, tally)
        expanded = st.study_uid in self._expanded
        bits = [f"Acc {st.accession}" if st.accession else
                Path(st.series[0].instances[0].path).parent.name,
                st.modalities or "?",
                f"{st.n_series} series, {st.n_instances} img",
                f"{redact} to black out" if redact else "nothing to black out"]
        if excluded:
            bits.append(f"{excluded} excluded")
        if undecided:
            bits.append(f"{undecided} to decide")
        text = f"{'▾' if expanded else '▸'}  " + "  ·  ".join(bits)
        if btn.cget("text") != text:
            btn.configure(text=text, text_color=(
                ("gray10", "gray90") if status == pixelscan.STATUS_PASS
                else _STATUS_COLOR[status]))

    def _build_study_detail(self, st, parent) -> None:
        super()._build_study_detail(st, parent)
        # The rest too: what OCR missed can still be boxed by hand.
        rest = [(se, []) for se in st.series
                if se.instances and not any(i.findings for i in se.instances)]
        self._render_group(
            parent, st, "Edit redactions… to draw boxes"
            if self._mode == pixeldeid.MODE_MANUAL else
            "No text found  —  worth a look: OCR can miss faint text",
            MUTED, rest, review=False)

    # -- write -------------------------------------------------------------
    def _write(self) -> None:
        if self._busy or not self._studies:
            return
        if not self.out_dir:
            self._pick_out()
            if not self.out_dir:
                return
        undecided = sum(self._tally(s)[2] for s in self._studies)
        if undecided:
            answer = messagebox.askyesnocancel(
                "Write output",
                f"{undecided:,} finding(s) still need your decision.\n\n"
                "Yes: black them all out\n"
                "No: leave them visible in the output\n"
                "Cancel: go back and decide", parent=self)
            if answer is None:
                return
        else:
            answer = None
        if self._written_dir != self.out_dir:
            try:
                in_use = any(self.out_dir.iterdir())
            except OSError:              # not there yet
                in_use = False
            if in_use and not messagebox.askyesno(
                    "Write output",
                    f"This folder already has files:\n{self.out_dir}\n\n"
                    "Files with the same name are replaced; the others stay "
                    "there, and this run has not checked them. Continue?",
                    parent=self):
                return
        if answer is not None:
            self._decide_rest("phi" if answer else "ok")
        out, copy_rest = self.out_dir, bool(self.copy_cb.get())
        state = self._decisions()
        adj, manual = dict(self._adjudications), dict(self._manual)
        self._begin()
        run_threaded(self, lambda: pixeldeid.write(
            self._studies, out, adj, manual, copy_rest=copy_rest,
            should_cancel=self._stop.is_set,
            on_item=self._progress("Writing")),
            lambda res: self._write_done(res, state, out), self._failed)

    def _decide_rest(self, value: str) -> None:
        """Record one answer for every finding still undecided."""
        for st in self._studies:
            for se in st.series:
                for i in se.instances:
                    for f in i.findings:
                        if pixeldeid.decision(st, se, f,
                                              self._adjudications) is None:
                            self._adjudications[pixelscan.adjudication_key(
                                st.study_uid, se.series_uid, "suspect",
                                f["text"])] = value

    def _write_done(self, res: dict, state: tuple, out: Path) -> None:
        self._busy = False
        self.run.set_running(False)
        complete = not res["failures"] and not res["not_reached"]
        # A partial write never counts as up to date.
        self._written = state if complete else ()
        self._written_dir = out
        self._viewer_dirty = True
        self._save_local_report()
        self._render()
        self.open_btn.pack(side="left", padx=(6, 0), before=self.out_lbl)
        parts = [f"{res['redacted']:,} blacked out",
                 f"{res['copied']:,} copied unchanged"]
        for key, label in (("unchanged", "unchanged and left out"),
                           ("excluded", "excluded")):
            if res[key]:
                parts.append(f"{res[key]:,} {label}")
        text = "Written: " + ", ".join(parts) + "."
        if res["not_reached"]:
            text += f"  Stopped: {res['not_reached']:,} not written."
        if res["failures"]:
            text += (f"\n⚠ {len(res['failures']):,} could not be written: "
                     + "; ".join(f"{Path(p).name} ({why})"
                                 for p, why in res["failures"][:5]))
        self.run.set_detail(text, None if complete else WARN)

    def _open_output(self) -> None:
        import os
        try:
            os.startfile(self._written_dir)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("Pixel De-ID",
                                 f"Could not open the folder:\n{exc}",
                                 parent=self)
