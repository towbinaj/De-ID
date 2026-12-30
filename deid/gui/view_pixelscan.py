"""Pixel PHI Scan view: study-level QA + correction for burned-in PHI.

Scans a folder, rolls findings up into a study → series → instance report with a
pass / corrected / needs-review status per level, and (optionally) redacts the
metadata-matched PHI into corrected copies. Nothing in the source folder is
changed. Findings are PHI: shown here, written to a local report, never logged.
"""

from __future__ import annotations

import time
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk

from .. import paths, pixelscan, imagefile
from ..engine import fileops, ocr
from .base import View
from .panes import PaneStack
from .theme import MUTED
from .widgets import PAD, build_drop_zone, run_threaded, section

_STATUS_COLOR = {
    pixelscan.STATUS_PASS: "#5cb85c",
    pixelscan.STATUS_CORRECTED: "#4f9dde",
    pixelscan.STATUS_REVIEW: "#e05a5a",
}
_CAT_LABEL = {"name": "NAME", "id": "ID", "date": "DATE", "suspect": "review",
              "region": "REGION", "text": "TEXT"}
# Adjudication row colors: undecided (amber), OK/not-PHI (green), confirmed PHI.
_ADJ_UNDECIDED = "#e0a05a"
_ADJ_OK = "#5cb85c"
_ADJ_PHI = "#e05a5a"
_FILTERS = {"All studies": None, "Needs review": pixelscan.STATUS_REVIEW,
            "Corrected": pixelscan.STATUS_CORRECTED, "Pass": pixelscan.STATUS_PASS}


class PixelScanView(View):
    key = "pixelscan"
    title = "Pixel PHI Scan"
    description = ("Check studies for burned-in PHI and optionally redact it. "
                   "Source files are never changed; corrected copies are "
                   "written separately.")
    # Group headings in an expanded study (Pixel De-ID words its own).
    REVIEW_NOTE = ("Needs review  —  click OK (not PHI) or PHI (confirmed) "
                   "on each item. Edit redactions… draws boxes, blanks the "
                   "image or excludes it")
    MATCHED_NOTE = ("Matched PHI (header or label)  —  Redact PHI blacks "
                    "out any not yet marked redacted")

    def build(self) -> None:
        self.files: list[Path] = []
        self.out_dir: Path | None = None
        self._studies: list = []
        self._adjudications: dict = {}   # adjudication_key -> "ok" | "phi"
        # instance_path -> {"boxes": [...], "redact_all": bool, "drop": bool}
        # from the manual box editor, for PHI OCR can't read (faint face sheets).
        self._manual: dict = {}
        # Study details render only when expanded, so a big report doesn't build
        # thousands of widgets at once (what made the UI paint/resize slowly).
        self._expanded: set = set()      # study_uids currently expanded
        self._show_all: set = set()      # (study, series, review) groups uncapped
        self._cancel = False
        self._scanning = False
        self._viewer_started = False     # the persistent OHIF window is open
        self._viewer_dirty = False       # output changed; rebuild the manifest
        self._viewer_opened_at = 0.0     # grace window while a viewer loads
        try:
            from .. import ohif
            self._ohif_ok = ohif.available()
        except Exception:  # noqa: BLE001
            self._ohif_ok = False

        self.body.grid_rowconfigure(0, weight=1)
        self.body.grid_columnconfigure(0, weight=1)

        stack = PaneStack(self.body, self.app, "pixelscan")
        stack.grid(row=0, column=0, sticky="nsew", pady=(4, 0))
        setup = stack.add("setup", "Files and options")
        zone, self.count_lbl = build_drop_zone(
            self.app, setup, self._on_drop, "Scan",
            [("Add files...", self._add_files, 120),
             ("Add folder...", self._add_folder, 120),
             ("Clear", self._clear, 70)])
        zone.grid(row=1, column=0, sticky="ew", pady=(0, 4))

        opt = ctk.CTkFrame(setup, fg_color="transparent")
        opt.grid(row=2, column=0, sticky="ew")
        self.redact_cb = ctk.CTkCheckBox(
            opt, text="Redact matched PHI → corrected copies",
            command=self._toggle_redact)
        self.redact_cb.pack(side="left")
        ctk.CTkLabel(opt, text="min conf").pack(side="left", padx=(PAD, 4))
        self.conf = ctk.CTkEntry(opt, width=52)
        self.conf.insert(0, "0.4")
        self.conf.pack(side="left")
        self.out_btn = ctk.CTkButton(opt, text="Output folder…", width=130,
                                     fg_color="gray40", command=self._pick_out)
        self.filter = ctk.CTkOptionMenu(opt, width=150, values=list(_FILTERS),
                                        command=lambda _v: self._render())
        self.filter.set("All studies")
        self.filter.pack(side="right")

        # Known-region (CTP DicomPixelAnonymizer) fast first pass.
        self._region_script = ""        # "" = bundled MIRC CTP library
        opt2 = ctk.CTkFrame(setup, fg_color="transparent")
        opt2.grid(row=3, column=0, sticky="ew", pady=(4, 0))
        self.regions_cb = ctk.CTkCheckBox(
            opt2, text="Blank known burned-in regions (CTP library, before OCR)",
            command=self._toggle_regions)
        self.regions_cb.pack(side="left")
        self.region_btn = ctk.CTkButton(opt2, text="CTP script…", width=110,
                                        fg_color="gray40",
                                        command=self._pick_region_script)
        self.region_lbl = ctk.CTkLabel(opt2, text="", anchor="w",
                                       text_color=MUTED,
                                       font=ctk.CTkFont(size=11))

        self.out_lbl = ctk.CTkLabel(setup, text="", anchor="w",
                                    text_color=MUTED, wraplength=820)
        self.out_lbl.grid(row=4, column=0, sticky="ew")

        run = stack.bar()
        barrow = ctk.CTkFrame(run, fg_color="transparent")
        barrow.grid(row=0, column=0, sticky="ew", pady=2)
        self.scan_btn = ctk.CTkButton(barrow, text="Scan for burned-in PHI",
                                      height=36, command=self._scan)
        self.scan_btn.pack(side="left")
        self.cancel_btn = ctk.CTkButton(
            barrow, text="Cancel", width=80, state="disabled", fg_color="#a33",
            hover_color="#c44", command=self._do_cancel)
        self.cancel_btn.pack(side="left", padx=PAD)
        self.summary = ctk.CTkLabel(barrow, text="", anchor="w", wraplength=420,
                                    justify="left")
        self.summary.pack(side="left", padx=PAD)

        # Review actions get their own row so the Clean / Save buttons and the
        # adjudication counter stay visible at normal window widths (packed into
        # the scan row they were pushed off-screen until the window was maximized).
        review_bar = ctk.CTkFrame(run, fg_color="transparent", height=1)
        review_bar.grid(row=1, column=0, sticky="ew")
        self.adj_lbl = ctk.CTkLabel(review_bar, text="", anchor="w",
                                    text_color=MUTED,
                                    font=ctk.CTkFont(size=12))
        self.adj_lbl.pack(side="left")
        self.save_btn = ctk.CTkButton(review_bar, text="Save report…", width=120,
                                      fg_color="gray40",
                                      command=self._save_report)
        self.save_btn.pack(side="right")
        self.save_btn.pack_forget()
        # Shown by _update_clean_btn once there are confirmed-PHI items.
        self.clean_btn = ctk.CTkButton(
            review_bar, text="Redact PHI", width=180,
            fg_color="#b5651d", hover_color="#c8761f",
            command=self._clean_confirmed)

        res = stack.bar(weight=1, minimum=120)
        res.grid_rowconfigure(0, weight=1)
        self.results = ctk.CTkScrollableFrame(res, label_text="Studies",
                                              height=60)
        self.results.grid(row=0, column=0, sticky="nsew", pady=(0, 4))
        self.results.grid_columnconfigure(0, weight=1)
        self._update_count()

    def on_show(self) -> None:
        if not ocr.available():
            self.summary.configure(
                text=("⚠ No OCR engine (Tesseract) found — OCR scanning is "
                      "unavailable; known-region blanking still works. "
                      + ("Use “⚠ Repair components” in the bottom bar."
                         if paths.is_frozen() else
                         "Developers: run python scripts/fetch_tesseract.py.")),
                text_color="#d9a441")

    def _needs_output(self) -> bool:
        return bool(self.redact_cb.get() or self.regions_cb.get())

    def _sync_output_controls(self) -> None:
        """Both 'redact' and 'known regions' write corrected copies, so either
        one needs an output folder — keep the picker + note visible for either."""
        if self._needs_output():
            if not self.out_dir:
                self.out_dir = paths.data_dir() / "pixel-corrected"
            self.out_btn.pack(side="left", padx=(PAD, 0))
            self._refresh_out()
        else:
            self.out_btn.pack_forget()
            self.out_lbl.configure(text="")

    def _toggle_redact(self) -> None:
        self._sync_output_controls()

    def _toggle_regions(self) -> None:
        if self.regions_cb.get():
            self.region_btn.pack(side="left", padx=(PAD, 0))
            self.region_lbl.pack(side="left", padx=(PAD, 0))
            self._refresh_region_lbl()
        else:
            self.region_btn.pack_forget()
            self.region_lbl.pack_forget()
        self._sync_output_controls()

    def _refresh_region_lbl(self) -> None:
        name = (Path(self._region_script).name if self._region_script
                else "bundled MIRC CTP library")
        self.region_lbl.configure(text=f"using: {name}")

    def _pick_region_script(self) -> None:
        p = filedialog.askopenfilename(
            title="CTP pixel anonymizer script",
            filetypes=[("CTP pixel script", "*.script"), ("All files", "*.*")])
        if p:
            self._region_script = p
            self._refresh_region_lbl()

    def _refresh_out(self) -> None:
        if self.redact_cb.get() or self.regions_cb.get():
            self.out_lbl.configure(
                text=f"Corrected copies → {self.out_dir}   (pixels only — run "
                "metadata de-id too; source files are left unchanged)")

    def _pick_out(self) -> None:
        folder = filedialog.askdirectory()
        if folder:
            self.out_dir = Path(folder)
            self._refresh_out()

    # -- sources ---------------------------------------------------------
    def _add_files(self) -> None:
        chosen = filedialog.askopenfilenames(
            filetypes=[("DICOM", "*.dcm *.dic *.ima"), ("All files", "*.*")])
        if chosen:
            self.files.extend(Path(p) for p in chosen)
            self._update_count()

    def _add_folder(self) -> None:
        folder = filedialog.askdirectory()
        if not folder:
            return
        self.count_lbl.configure(text="Scanning folder…")
        last = [0.0]

        def found(done, total):
            now = time.monotonic()
            if now - last[0] < 0.2:
                return
            last[0] = now
            text = (f"Scanning folder… {total:,} files listed" if done == 0
                    else f"Scanning folder… {done:,} / {total:,} checked")
            self.after(0, lambda: self.count_lbl.configure(text=text))
        run_threaded(self, lambda: fileops.find_dicom_files(
            Path(folder), on_progress=found), self._folder_done)

    def _folder_done(self, found) -> None:
        self.files.extend(found)
        self._update_count()

    def _on_drop(self, dropped: list) -> None:
        chosen = [Path(p) for p in dropped]
        self.files.extend(p for p in chosen if p.is_file())
        folders = [p for p in chosen if p.is_dir()]
        if folders:
            def work():
                out = []
                for d in folders:
                    out.extend(fileops.find_dicom_files(d))
                return out
            run_threaded(self, work, self._folder_done)
        else:
            self._update_count()

    def _clear(self) -> None:
        self.files = []
        self._studies = []
        self._adjudications = {}
        self._manual = {}
        self._expanded = set()
        self._show_all = set()
        self._viewer_started = False
        self._viewer_dirty = False
        for w in self.results.winfo_children():
            w.destroy()
        self.summary.configure(text="")
        self.adj_lbl.configure(text="")
        self.save_btn.pack_forget()
        self.clean_btn.pack_forget()
        self._update_count()

    def _update_count(self) -> None:
        self.files = list(dict.fromkeys(self.files))
        self.count_lbl.configure(text=f"{len(self.files):,} file(s).")

    # -- scan ------------------------------------------------------------
    def _do_cancel(self) -> None:
        self._cancel = True

    def _scan(self) -> None:
        if self._scanning:
            return
        if not self.files:
            messagebox.showinfo("Pixel scan", "Add files or a folder first.",
                                parent=self)
            return
        regions = bool(self.regions_cb.get())
        if not ocr.available() and not regions:
            messagebox.showwarning(
                "Pixel scan", "No OCR engine available. Enable “Blank known "
                "burned-in regions” to run the known-region pass without OCR.",
                parent=self)
            return
        redact = bool(self.redact_cb.get())
        need_out = redact or regions
        if need_out and not self.out_dir:
            self._pick_out()
            if not self.out_dir:
                return
        try:
            conf = max(0.0, min(1.0, float(self.conf.get() or "0.4")))
        except ValueError:
            conf = 0.4
        # Keep DICOM and plain image files (JPEG/PNG); skip anything else so an
        # unrelated file isn't mistaken for de-identified.
        files = [f for f in self.files
                 if fileops.looks_like_dicom(f) or imagefile.is_image(f)]
        skipped = len(self.files) - len(files)
        if skipped:
            messagebox.showwarning(
                "Unsupported files skipped",
                f"{skipped} selected file(s) are neither DICOM nor supported "
                "images and were skipped — they are NOT in the output. If they "
                "contain PHI, handle them separately.", parent=self)
        if not files:
            self._scanning = False
            self.scan_btn.configure(state="normal")
            return
        out_dir = str(self.out_dir) if need_out else None
        self._cancel = False
        self._scanning = True
        self.scan_btn.configure(state="disabled")
        self.cancel_btn.configure(state="normal")
        self.summary.configure(text=f"Scanning {len(files):,} file(s)…",
                               text_color=MUTED)

        def progress(i, total, path, n):
            self.after(0, lambda: self.summary.configure(
                text=f"Scanning {i:,}/{total:,}…", text_color=MUTED))

        def work():
            return pixelscan.scan_studies(
                files, redact=redact, out_dir=out_dir, min_confidence=conf,
                pixel_regions=regions, pixel_regions_script=self._region_script,
                should_cancel=lambda: self._cancel, on_item=progress)

        run_threaded(self, work, self._scan_done)

    def _scan_done(self, studies) -> None:
        self._scanning = False
        self._studies = studies or []
        self._adjudications = {}          # fresh results clear prior decisions
        self._manual = {}                 # and any manual redactions
        self._show_all = set()
        # Open the studies that need review (their series rows hold the View /
        # Edit redactions… buttons), up to a few so the view stays fast; with
        # only a couple of studies, open them all.
        review = [s.study_uid for s in self._studies
                  if s.status == pixelscan.STATUS_REVIEW]
        self._expanded = ({s.study_uid for s in self._studies}
                          if len(self._studies) <= 2 else set(review[:5]))
        self._viewer_started = False      # new results -> fresh viewer manifest
        self._viewer_dirty = False
        self.scan_btn.configure(state="normal")
        self.cancel_btn.configure(state="disabled")
        self._render()
        if self._studies:
            ov, fn = pixelscan.default_report_paths()
            try:
                pixelscan.write_overview_csv(self._studies, ov)
                pixelscan.write_findings_csv(self._studies, fn,
                                             self._adjudications)
                self._report_paths = (ov, fn)
                self.save_btn.pack(side="right")
            except OSError:
                self._report_paths = None

    # -- rendering -------------------------------------------------------
    # Studies render COLLAPSED: a study's series + findings are built only when
    # it is expanded, so a big report doesn't create thousands of CustomTkinter
    # widgets up front (which made painting and window-resizing crawl). Within an
    # expanded study each group is capped until "Show all" is clicked.
    _STUDY_CAP = 400          # study header rows are cheap
    _GROUP_CAP = 40           # findings shown per group before "Show all"

    def _render(self) -> None:
        for w in self.results.winfo_children():
            w.destroy()
        studies = self._studies
        if not studies:
            self.summary.configure(
                text=f"No burned-in text found in {len(self.files):,} file(s).",
                text_color="#5cb85c")
            self.adj_lbl.configure(text="")
            return
        n_rev = sum(1 for s in studies if s.status == pixelscan.STATUS_REVIEW)
        n_cor = sum(1 for s in studies if s.status == pixelscan.STATUS_CORRECTED)
        n_pass = sum(1 for s in studies if s.status == pixelscan.STATUS_PASS)
        self.summary.configure(
            text=f"{len(studies)} studies — {n_rev} need review · {n_cor} "
            f"corrected · {n_pass} pass.  Click a study to expand. "
            f"Report saved locally (PHI).",
            text_color=(_STATUS_COLOR[pixelscan.STATUS_REVIEW] if n_rev
                        else _STATUS_COLOR[pixelscan.STATUS_CORRECTED] if n_cor
                        else "#5cb85c"))
        want = _FILTERS.get(self.filter.get())
        shown = 0
        for st in studies:
            if want is not None and st.status != want:
                continue
            if shown >= self._STUDY_CAP:
                ctk.CTkLabel(self.results, text="… more in the saved report.",
                             text_color=MUTED, anchor="w").grid(sticky="ew")
                break
            self._render_study_header(st)
            shown += 1
        self._update_adj_counter()

    def _render_study_header(self, st) -> None:
        color = _STATUS_COLOR.get(st.status, MUTED)
        expanded = st.study_uid in self._expanded
        label = (f"{'▾' if expanded else '▸'}  [{st.status.upper()}]  "
                 f"Acc {st.accession or '—'}  ·  {st.modalities or '?'}  ·  "
                 f"{st.n_series} series, {st.n_instances} img  ·  {st.n_phi} PHI"
                 f" / {st.n_suspects} review"
                 + (f" · {st.n_redacted} OCR-redacted" if st.n_redacted else "")
                 + (f" · {st.n_region_redacted} rule-blanked"
                    if st.n_region_redacted else ""))
        ctk.CTkButton(
            self.results, text=label, anchor="w", height=30,
            fg_color=("gray85", "gray20"), hover_color=("gray78", "gray28"),
            text_color=color, font=ctk.CTkFont(size=13, weight="bold"),
            command=lambda s=st: self._toggle_study(s)).grid(
            sticky="ew", padx=4, pady=(10, 0))
        if expanded:
            detail = ctk.CTkFrame(self.results, fg_color="transparent")
            detail.grid(sticky="ew")
            detail.grid_columnconfigure(0, weight=1)
            self._build_study_detail(st, detail)

    def _toggle_study(self, st) -> None:
        self._expanded.symmetric_difference_update({st.study_uid})
        self._render()

    def _build_study_detail(self, st, parent) -> None:
        # Keep the actionable (suspect) findings visually apart from the ones
        # already matched/handled, so handled items don't read as "to review".
        review_series, handled_series = [], []
        for se in st.series:
            if not se.instances:
                continue
            suspects, matched = self._series_findings(se)
            if suspects:
                review_series.append((se, suspects))
            if matched:
                handled_series.append((se, matched))
        self._render_group(
            parent, st, self.REVIEW_NOTE, _STATUS_COLOR[pixelscan.STATUS_REVIEW],
            review_series, review=True)
        self._render_group(
            parent, st, self.MATCHED_NOTE,
            _STATUS_COLOR[pixelscan.STATUS_CORRECTED], handled_series,
            review=False)

    @staticmethod
    def _series_findings(se):
        """De-duplicated (per series) findings split into (suspects, matched),
        preserving first-seen order."""
        suspects, matched = [], []
        seen = set()
        for inst in se.instances:
            for f in inst.findings:
                key = (f["category"], f["text"])
                if key in seen:
                    continue
                seen.add(key)
                # A suspect the user cleaned (redacted) moves to the handled side.
                is_review = f["category"] == "suspect" and not f.get("cleaned")
                (suspects if is_review else matched).append(f)
        return suspects, matched

    def _viewer_files(self) -> list:
        """Files to show in the viewer: the corrected/output copy of each
        instance where one was written, else the original. This way review
        shows what the shared output looks like, not the input with PHI."""
        files = []
        for st in self._studies:
            for se in st.series:
                for inst in se.instances:
                    if imagefile.is_image(inst.path):
                        continue          # OHIF is DICOM-only
                    p = inst.out_path or inst.path
                    if p:
                        files.append(Path(p))
        return files

    def _view_in_ohif(self, study_uid, series_uid="") -> None:
        """Open (or re-point) the persistent OHIF window on this study/series.

        Rebuilds the manifest when the output changed (e.g. after Clean) so the
        existing window refreshes to the corrected images instead of showing a
        stale copy, and without opening a second window.
        """
        import time
        from .. import ohif
        try:
            # Treat a just-opened window as alive while it loads (avoids a second
            # window on a quick re-click); otherwise reopen if it was closed.
            grace = (time.time() - self._viewer_opened_at) < 6
            alive = ohif.viewer_alive() or grace
            if not alive or self._viewer_dirty:
                shell, _m = ohif.prepare_unified(self._viewer_files())
                if not alive:
                    ohif.open_window(shell)
                    self._viewer_opened_at = time.time()
                self._viewer_started = True
                self._viewer_dirty = False
            ohif.goto(study_uid, series_uid)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror(
                "Viewer", f"Could not open the image viewer:\n{exc}",
                parent=self)

    def _view_button(self, parent, st, se, **grid):
        # Image files open in the OS image viewer (OHIF is DICOM-only).
        if se.instances and imagefile.is_image(se.instances[0].path):
            inst = se.instances[0]
            ctk.CTkButton(
                parent, text="View", width=52, height=24, fg_color="gray40",
                command=lambda p=(inst.out_path or inst.path):
                self._open_image(p)).grid(**grid)
            return
        if not self._ohif_ok:
            return
        ctk.CTkButton(
            parent, text="View", width=52, height=24, fg_color="gray40",
            command=lambda s=st.study_uid, u=se.series_uid:
            self._view_in_ohif(s, u)).grid(**grid)

    def _open_image(self, path) -> None:
        import os
        try:
            os.startfile(path)        # default image viewer (shows the output)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("Viewer", f"Could not open the image:\n{exc}",
                                 parent=self)

    def _manual_note(self, se) -> str:
        """Short suffix on a series row summarising manual redactions set on
        its images (so the user sees them without reopening the editor)."""
        entries = [self._manual[i.path] for i in se.instances
                   if i.path in self._manual]
        if not entries:
            return ""
        dropped = sum(1 for e in entries if e.get("drop"))
        boxed = sum(1 for e in entries if e.get("boxes") and not e.get("drop"))
        parts = []
        if boxed:
            parts.append(f"{boxed} image(s) with boxes")
        if dropped:
            parts.append(f"{dropped} excluded")
        return "    ✎ " + ", ".join(parts)

    def _edit_button(self, parent, se, **grid) -> None:
        """Open the manual box editor on this series' representative instance -
        for PHI OCR can't read (e.g. faint face-sheet fields)."""
        if not se.instances:
            return
        ctk.CTkButton(
            parent, text="Edit redactions…", width=130, height=24,
            fg_color="gray35",
            command=lambda s=se: self._edit_redactions(s)).grid(**grid)

    def _edit_redactions(self, se) -> None:
        """Open the editor over every image of the series, starting at the
        first one with a finding; the study's other series are a pick away."""
        insts = [i for i in se.instances if not i.dropped]
        if not insts:
            return
        from .boxeditor import edit_redactions
        study = next((st for st in self._studies if se in st.series), None)
        series, every = [], list(insts)
        def by_number(x):
            try:
                return (0, float(x.series_number), "")
            except (TypeError, ValueError):
                return (1, 0.0, x.series_desc or "")
        ordered = sorted(study.series if study else [se], key=by_number)
        for k, other in enumerate(ordered):
            ins = [i for i in other.instances if not i.dropped]
            if not ins:
                continue
            if other is not se:
                every += ins
            n_find = sum(1 for i in ins if i.findings)
            label = (f"{k + 1}. Series {other.series_number or '?'} "
                     f"{other.modality} - {other.series_desc or ''}".rstrip(" -"))
            label = (label[:48] + "…" if len(label) > 49 else label)
            label += f"  ({len(ins)} img" + (f", {n_find} w/ finds)"
                                             if n_find else ")")
            series.append((label, [i.path for i in ins]))
        start = next((k for k, i in enumerate(insts) if i.findings), 0)
        result = edit_redactions(
            self, [i.path for i in insts],
            {i.path: self._manual[i.path] for i in every
             if i.path in self._manual},
            {i.path: i.findings for i in every}, start, series,
            self._editor_display(every))
        if result is None:                       # cancelled
            return
        owner = {}
        for other in (study.series if study else [se]):
            for i in other.instances:
                owner[i.path] = (other, i)
        for path, entry in result.items():
            self._apply_ignored(study, *owner[path],
                                set(entry.pop("ignored", ())))
            if entry.get("boxes") or entry.get("drop"):
                self._manual[path] = entry
            else:                                # everything cleared
                self._manual.pop(path, None)
        self._update_adj_counter()
        self._render()

    @staticmethod
    def _editor_display(insts) -> dict:
        """What the editor shows instead of the original: corrected copies."""
        return {i.path: i.out_path for i in insts if i.out_path}

    def _apply_ignored(self, st, se, inst, ignored: set) -> None:
        """Record which OCR findings the user chose not to redact in the
        editor: a PHI finding is skipped by Redact PHI; a suspect is marked OK
        (its review row covers every image of the series with that text)."""
        for k, f in enumerate(inst.findings):
            was, now = bool(f.get("ignored")), k in ignored
            if was == now:
                continue
            f["ignored"] = now
            if f["category"] == "suspect" and st is not None:
                key = pixelscan.adjudication_key(st.study_uid, se.series_uid,
                                                 "suspect", f["text"])
                if now:
                    self._adjudications[key] = "ok"
                elif self._adjudications.get(key) == "ok":
                    self._adjudications.pop(key, None)

    def _render_group(self, parent, st, title, color, series_items,
                      review) -> None:
        """Render one labeled group (needs-review or handled) into ``parent``."""
        if not series_items:
            return
        ctk.CTkLabel(parent, text=f"   {title}", anchor="w", text_color=color,
                     justify="left", wraplength=560,
                     font=ctk.CTkFont(size=12, weight="bold")).grid(
            sticky="ew", padx=4, pady=(4, 0))
        for se, findings in series_items:
            srow = ctk.CTkFrame(parent, fg_color="transparent")
            srow.grid(sticky="ew", padx=4)
            # Buttons first: a long series description must never push them
            # out of sight.
            self._edit_button(srow, se, row=0, column=0, sticky="w",
                              padx=(24, 0))
            self._view_button(srow, st, se, row=0, column=1, sticky="w",
                              padx=(6, 0))
            skey = (st.study_uid, se.series_uid, review)
            capped = (findings if skey in self._show_all
                      else findings[:self._GROUP_CAP])
            col = 2
            if review:
                # Clear a long list of misreads in one click; anything already
                # marked PHI stays PHI.
                ctk.CTkButton(
                    srow, text="All OK", width=70, height=24,
                    fg_color="gray35",
                    command=lambda s_=st, e_=se, f_=findings:
                        self._mark_series_ok(s_, e_, f_)).grid(
                    row=0, column=2, sticky="w", padx=(6, 0))
                col = 3
            shown = ("" if len(capped) == len(findings)
                     else f"  (showing {len(capped)} of {len(findings)})")
            srow.grid_columnconfigure(2, weight=0)
            srow.grid_columnconfigure(col, weight=1)
            ctk.CTkLabel(
                srow, anchor="w", justify="left", text_color=MUTED,
                text=f"  Series {se.series_number or '?'} "
                f"{se.series_desc or ''}{self._manual_note(se)}{shown}").grid(
                    row=0, column=col, sticky="ew")
            for f in capped:
                cat_label = ("redacted" if f.get("cleaned")
                             else _CAT_LABEL.get(f["category"]))
                text = (f"         [{cat_label}] "
                        f"“{f['text']}” ({f['conf']:.0f}%)")
                if review:
                    self._render_review_row(parent, st, se, f, text)
                else:
                    ctk.CTkLabel(
                        parent, anchor="w", justify="left", text=text,
                        text_color=_STATUS_COLOR[pixelscan.STATUS_CORRECTED]
                    ).grid(sticky="ew", padx=4)
            extra = len(findings) - len(capped)
            if extra > 0:
                ctk.CTkButton(
                    parent, height=28,
                    text=f"▾  Show {extra} more  (all {len(findings)} findings "
                         "in this series)",
                    command=lambda k=skey: self._show_all_group(k)).grid(
                    sticky="ew", padx=10, pady=(2, 6))

    def _mark_series_ok(self, st, se, findings) -> None:
        for f in findings:
            key = pixelscan.adjudication_key(st.study_uid, se.series_uid,
                                             "suspect", f["text"])
            if self._adjudications.get(key) != "phi":
                self._adjudications[key] = "ok"
        self._render()

    def _show_all_group(self, skey) -> None:
        self._show_all.add(skey)
        self._render()

    @staticmethod
    def _adj_color(decision):
        return {"ok": _ADJ_OK, "phi": _ADJ_PHI}.get(decision, _ADJ_UNDECIDED)

    def _render_review_row(self, parent, st, se, finding, text) -> None:
        akey = pixelscan.adjudication_key(
            st.study_uid, se.series_uid, "suspect", finding["text"])
        decision = self._adjudications.get(akey)
        # Each adjudicatable item is its own card, so it stands out from the
        # header/handled lines and is easy to find in a long list.
        row = ctk.CTkFrame(parent, fg_color=("gray92", "gray17"),
                           corner_radius=6)
        row.grid(sticky="ew", padx=10, pady=3)
        row.grid_columnconfigure(0, weight=1)
        lbl = ctk.CTkLabel(row, anchor="w", justify="left", text=text.strip(),
                           wraplength=480,
                           text_color=self._adj_color(decision))
        lbl.grid(row=0, column=0, sticky="ew", padx=(12, 4), pady=7)
        col = 1
        is_img = bool(se.instances) and imagefile.is_image(se.instances[0].path)
        if self._ohif_ok or is_img:
            self._view_button(row, st, se, row=0, column=col, sticky="e",
                              padx=4, pady=7)
            col += 1
        seg = ctk.CTkSegmentedButton(
            row, values=["—", "OK", "PHI"], width=140, height=28,
            font=ctk.CTkFont(size=11),
            command=lambda v, k=akey, w=lbl: self._set_adjudication(k, v, w))
        seg.set({"ok": "OK", "phi": "PHI"}.get(decision, "—"))
        seg.grid(row=0, column=col, sticky="e", padx=(4, 10), pady=7)

    def _set_adjudication(self, akey, ui_value, label) -> None:
        if ui_value == "OK":
            self._adjudications[akey] = "ok"
        elif ui_value == "PHI":
            self._adjudications[akey] = "phi"
        else:
            self._adjudications.pop(akey, None)
        label.configure(
            text_color=self._adj_color(self._adjudications.get(akey)))
        self._update_adj_counter()

    def _review_keys(self) -> set:
        """Every distinct suspect row the user can adjudicate (deduped per
        series, matching how the report renders them)."""
        keys = set()
        for st in self._studies:
            for se in st.series:
                seen = set()
                for inst in se.instances:
                    for f in inst.findings:
                        if f["category"] != "suspect" or f["text"] in seen:
                            continue
                        seen.add(f["text"])
                        if f.get("cleaned"):      # already redacted -> not pending
                            continue
                        keys.add(pixelscan.adjudication_key(
                            st.study_uid, se.series_uid, "suspect", f["text"]))
        return keys

    def _update_adj_counter(self) -> None:
        keys = self._review_keys()
        total = len(keys)
        ok = sum(1 for k in keys if self._adjudications.get(k) == "ok")
        phi = sum(1 for k in keys if self._adjudications.get(k) == "phi")
        self._update_clean_btn(phi)
        if not total:
            self.adj_lbl.configure(text="")
            return
        left = total - ok - phi
        self.adj_lbl.configure(
            text=f"Adjudicated {ok + phi}/{total}  ·  {ok} OK · {phi} PHI · "
                 f"{left} left",
            text_color=(_ADJ_OK if left == 0 else MUTED))

    def _manual_pending(self) -> int:
        """Instances with a manual redaction (drawn boxes or an exclude)."""
        return sum(1 for e in self._manual.values()
                   if e.get("boxes") or e.get("drop"))

    def _update_clean_btn(self, phi_count: int) -> None:
        pending = (phi_count + self._manual_pending()
                   + pixelscan.pending_matched(self._studies))
        if pending > 0:
            self.clean_btn.configure(text=f"Redact PHI ({pending})")
            if not self.clean_btn.winfo_ismapped():
                self.clean_btn.pack(side="right", padx=PAD)
        else:
            self.clean_btn.pack_forget()

    def _clean_confirmed(self) -> None:
        """Redact confirmed-PHI suspects AND any manual boxes / excluded objects
        into corrected output copies."""
        phi_keys = [k for k in self._review_keys()
                    if self._adjudications.get(k) == "phi"]
        manual = {p: e["boxes"] for p, e in self._manual.items()
                  if e.get("boxes") and not e.get("drop")}
        dropped = {p for p, e in self._manual.items() if e.get("drop")}
        matched = pixelscan.pending_matched(self._studies)
        if not phi_keys and not manual and not dropped and not matched:
            return
        if not self.out_dir:
            self._pick_out()
            if not self.out_dir:
                return
        parts = []
        if matched:
            parts.append(f"black out {matched} PHI finding(s) matched to the "
                         "header or a label")
        if phi_keys:
            parts.append(f"black out {len(phi_keys)} confirmed-PHI finding(s)")
        if manual:
            parts.append(f"apply manual boxes on {len(manual)} image(s)")
        if dropped:
            parts.append(f"exclude {len(dropped)} object(s)")
        if not messagebox.askyesno(
                "Redact PHI",
                "This will " + ", ".join(parts) + " and write corrected copies "
                f"to:\n{self.out_dir}\n\nContinue?", parent=self):
            return
        base = pixelscan.mirror_base(self.files)
        try:
            summary = pixelscan.redact_adjudicated(
                self._studies, self._adjudications, str(self.out_dir), base,
                manual=manual, dropped=dropped)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("Redact PHI",
                                 f"Could not clean: {exc}", parent=self)
            return
        # Drop any manual entries now applied (written or excluded) so they don't
        # linger as pending; a failed instance keeps its entry for a retry.
        for st in self._studies:
            for se in st.series:
                for inst in se.instances:
                    if inst.path in self._manual and (inst.out_path
                                                      or inst.dropped):
                        self._manual.pop(inst.path, None)
        self._viewer_dirty = True         # output changed -> refresh viewer
        self._render()
        msg = (f"Cleaned {summary['instances']} image(s), "
               f"{summary['boxes']} region(s).")
        if summary.get("dropped"):
            msg += f"\nExcluded {summary['dropped']} object(s) from the output."
        msg += f"\nCorrected copies in {self.out_dir}."
        if summary["failed"]:
            msg += f"\n\n{summary['failed']} could not be written:"
            for line in summary.get("failures", [])[:6]:
                msg += f"\n• {line}"
            extra = summary["failed"] - len(summary.get("failures", [])[:6])
            if extra > 0:
                msg += f"\n• …and {extra} more (see the log)."
        messagebox.showinfo("Redact PHI", msg, parent=self)

    def _save_report(self) -> None:
        if not self._studies:
            return
        if not messagebox.askyesno(
                "Save pixel-scan report",
                "This report lists burned-in text — it is PHI.\n\nSave it "
                "somewhere secure, separate from any data you share. Continue?",
                parent=self):
            return
        folder = filedialog.askdirectory(title="Save report (overview + "
                                         "findings) to folder")
        if not folder:
            return
        ov, fn = pixelscan.default_report_paths()
        try:
            pixelscan.write_overview_csv(self._studies, Path(folder) / ov.name)
            pixelscan.write_findings_csv(self._studies, Path(folder) / fn.name,
                                         self._adjudications)
        except OSError as exc:
            messagebox.showerror("Save report", f"Could not write: {exc}",
                                 parent=self)
            return
        messagebox.showinfo("Save report", f"Saved overview + findings to:\n"
                            f"{folder}", parent=self)
