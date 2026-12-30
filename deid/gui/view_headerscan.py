"""PHI Scan → Headers: check a folder of (already de-identified) studies for
PHI left in the DICOM headers.

Works on folders de-identified by any tool: the scan learns the folder's own
naming scheme per identifier field and the UID root, and the user confirms or
rejects what it found (see :mod:`deid.engine.headerscan`). Reading is done once
on a worker thread; every choice afterwards (a pattern confirmed, a tag
skipped, UIDs skipped) re-judges the collected data at once.

Values are PHI: they go to these tables and the local ``headerscan/`` reports,
never to the log (which gets :meth:`HeaderScan.summary`, counts only).
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk

from .. import paths
from ..engine import headerscan as hs
from ..engine.ondisk import RunControl
from ..logging_setup import get_logger
from .base import View
from .layout import wrap_to_width
from .panes import PaneStack
from .phiresults import LEAK_COLOR, PASS_COLOR, REVIEW_COLOR, open_folder
from .runpanel import RunPanel
from .table import SortableTable
from .theme import MUTED
from .widgets import PAD, Tooltip

log = get_logger("gui.headerscan")

_LEVEL_COLOR = {hs.LEAK: LEAK_COLOR, hs.REVIEW: REVIEW_COLOR,
                hs.PASS: PASS_COLOR}
_FILTERS = {"All studies": None, "Leaks": hs.LEAK,
            "Needs review": hs.REVIEW, "Pass": hs.PASS}
TAB_STUDIES, TAB_PATTERNS, TAB_TAGS = ("Studies", "Naming patterns",
                                       "By tag")


class HeaderScanView(View):
    key = "headerscan"
    title = "PHI Scan - Headers"
    description = ("Check a folder of de-identified studies for PHI left in "
                   "the DICOM headers.")

    def build(self) -> None:
        self.folder: Path | None = None
        self.scan: hs.HeaderScan | None = None
        self.control: RunControl | None = None
        self.reports: tuple | None = None
        s = self.app.settings

        b = self.body
        b.grid_columnconfigure(0, weight=1)
        b.grid_rowconfigure(0, weight=1)
        stack = PaneStack(b, self.app, "headerscan")
        stack.grid(row=0, column=0, sticky="nsew", pady=(4, 0))
        setup = stack.add("setup", "Folder and options")

        # -- folder ----------------------------------------------------------
        row = ctk.CTkFrame(setup, fg_color="transparent")
        row.grid(row=0, column=0, sticky="ew", pady=2)
        row.grid_columnconfigure(1, weight=1)
        ctk.CTkButton(row, text="Choose folder…", width=140,
                      command=self._pick_folder).grid(row=0, column=0)
        self.folder_lbl = ctk.CTkLabel(
            row, text="No folder chosen - or drop one here", anchor="w",
            text_color=MUTED)
        self.folder_lbl.grid(row=0, column=1, sticky="ew", padx=PAD)
        wrap_to_width(row, self.folder_lbl, beside=(row.winfo_children()[0],))
        for w in (row, self.folder_lbl):
            self.app.enable_drop(w, self._on_drop)

        # -- options -----------------------------------------------------------
        opt = ctk.CTkFrame(setup, fg_color="transparent")
        opt.grid(row=1, column=0, sticky="ew", pady=2)
        self.quick_cb = ctk.CTkCheckBox(
            opt, text="Quick (first, middle and last file of each folder)")
        self.quick_cb.pack(side="left")
        self.dates_cb = ctk.CTkCheckBox(opt, text="Skip dates",
                                        command=self._rejudge)
        self.dates_cb.pack(side="left", padx=(PAD * 2, 0))
        Tooltip(self.dates_cb, (
            "Birth dates and other date tags are checked because a real "
            "one is PHI - but a shifted or morphed date looks just as real. "
            "Tick this when you know this folder's dates are fine: no date "
            "tag is reported. Dates written inside descriptions and other "
            "text are still checked. Not remembered: each scan starts with "
            "dates checked."))
        self.uids_cb = ctk.CTkCheckBox(opt, text="Skip UIDs",
                                       command=self._toggle_uids)
        self.uids_cb.pack(side="left", padx=(PAD * 2, 0))
        if s.phiscan_skip_uids:
            self.uids_cb.select()

        # -- run ---------------------------------------------------------------
        self.panel = RunPanel(stack.bar(), on_start=self._start, on_stop=self._stop,
                              start_text="Scan", pausable=True,
                              start_width=120)
        self.panel.grid(row=0, column=0, sticky="ew", pady=(4, 0))
        self.panel.set_start_enabled(False)
        self.report_btn = ctk.CTkButton(self.panel.extra, text="Open reports",
                                        width=120, fg_color="gray40",
                                        hover_color="gray30",
                                        command=self._open_reports)

        # -- results -----------------------------------------------------------
        res = stack.bar(weight=1, minimum=250)
        res.grid_rowconfigure(0, weight=1)
        self.tabs = ctk.CTkTabview(res, height=250)
        self.tabs.grid(row=0, column=0, sticky="nsew", pady=(0, 2))
        for name in (TAB_STUDIES, TAB_PATTERNS, TAB_TAGS):
            t = self.tabs.add(name)
            t.grid_columnconfigure(0, weight=1)
        self._build_studies(self.tabs.tab(TAB_STUDIES))
        self._build_patterns(self.tabs.tab(TAB_PATTERNS))
        self._build_tags(self.tabs.tab(TAB_TAGS))
        self._show_skips()

    # -- tab contents ------------------------------------------------------
    def _build_studies(self, t) -> None:
        t.grid_rowconfigure(0, weight=1)
        stack = PaneStack(t, self.app, "headerscan.studies", padx=0)
        stack.grid(row=0, column=0, sticky="nsew")
        up = stack.add("studies", "Studies", weight=3, minimum=130)
        up.grid_rowconfigure(1, weight=1)
        down = stack.add("detail", "Findings in the selected study",
                         weight=2, minimum=120)
        down.grid_rowconfigure(0, weight=1)
        top = ctk.CTkFrame(up, fg_color="transparent")
        top.grid(row=0, column=0, sticky="ew")
        self.filter = ctk.CTkOptionMenu(top, values=list(_FILTERS), width=150,
                                        command=lambda _v: self._apply_filter())
        self.filter.set("All studies")
        self.filter.pack(side="left")
        ctk.CTkLabel(top, text="Select a study to see why.",
                     text_color=MUTED).pack(side="left", padx=PAD)
        self.studies = SortableTable(up, [
            ("status", "Result", 110, "str"),
            ("patient", "Patient ID (PHI?)", 170, "str"),
            ("files", "Files", 60, "num"), ("series", "Series", 60, "num"),
            ("leaks", "Leaks", 60, "num"), ("review", "To review", 80, "num"),
            ("why", "First reason", 330, "str"),
            ("uid", "Study UID", 260, "str")],
            height=10, selectmode="browse", on_select=self._on_study,
            selection_bar=False, hscroll=True)
        self.studies.grid(row=1, column=0, sticky="nsew")
        self.studies.stretch_column("why")
        self.studies.set_filter_predicate(self._passes_filter)
        self.detail = SortableTable(down, [
            ("level", "Result", 110, "str"), ("tag", "Tag", 110, "str"),
            ("keyword", "Keyword", 160, "str"),
            ("value", "Value (PHI)", 200, "str"),
            ("reason", "Why", 300, "str"), ("file", "File", 260, "str")],
            height=6, filter_box=False, selection_bar=False, hscroll=True)
        self.detail.grid(row=0, column=0, sticky="nsew")
        dbtn = ctk.CTkFrame(down, fg_color="transparent")
        dbtn.grid(row=1, column=0, sticky="w", pady=(6, 0))
        ctk.CTkButton(dbtn, text="Skip selected tags", width=150,
                      command=lambda: self._skip_tags(
                          {self.detail.tree.set(i, "tag")
                           for i in self.detail.selected_ids()})).pack(
            side="left")
        ctk.CTkLabel(dbtn, text="Hides these tags' findings in every scan "
                     "(not leaks). Clear them on By tag.",
                     text_color=MUTED).pack(side="left", padx=PAD)
        self.detail.stretch_column("reason")
        for tbl in (self.studies, self.detail):
            for lvl, color in _LEVEL_COLOR.items():
                tbl.tag_style(lvl, foreground=color)

    def _build_patterns(self, t) -> None:
        t.grid_rowconfigure(1, weight=1)
        ctk.CTkLabel(
            t, anchor="w", justify="left", wraplength=700, text_color=MUTED,
            text=("What the folder's identifiers look like, learned from the "
                  "studies themselves (any de-identification tool). A study "
                  "that breaks its field's pattern needs review. Mark a "
                  "pattern Expected if your de-identification produces it; "
                  "Not expected if these are real identifiers.")).grid(
            row=0, column=0, sticky="ew", pady=(0, 4))
        self.patterns = SortableTable(t, [
            ("field", "Field", 110, "str"), ("pattern", "Pattern", 330, "str"),
            ("fits", "Studies that fit", 140, "str"),
            ("verdict", "Verdict", 110, "str"), ("note", "Note", 400, "str")],
            height=6, selectmode="extended", filter_box=False,
            selection_bar=False, hscroll=True)
        self.patterns.grid(row=1, column=0, sticky="nsew")
        self.patterns.stretch_column("note")
        self.patterns.tag_style("expected", foreground=PASS_COLOR)
        self.patterns.tag_style("unexpected", foreground=REVIEW_COLOR)
        btns = ctk.CTkFrame(t, fg_color="transparent")
        btns.grid(row=2, column=0, sticky="w", pady=(6, 0))
        ctk.CTkButton(btns, text="Expected", width=110,
                      command=lambda: self._set_expected(True)).pack(
            side="left")
        ctk.CTkButton(btns, text="Not expected", width=110,
                      fg_color="gray40", hover_color="gray30",
                      command=lambda: self._set_expected(False)).pack(
            side="left", padx=(PAD, 0))
        self.pattern_lbl = ctk.CTkLabel(btns, text="", text_color=MUTED)
        self.pattern_lbl.pack(side="left", padx=PAD)

    def _build_tags(self, t) -> None:
        t.grid_rowconfigure(1, weight=1)
        ctk.CTkLabel(
            t, anchor="w", justify="left", wraplength=700, text_color=MUTED,
            text=("Every finding across the folder, by tag. Skip a tag you "
                  "know is fine (a leak of a value De-ID replaced on this "
                  "machine is never skipped).")).grid(
            row=0, column=0, sticky="ew", pady=(0, 4))
        self.tags = SortableTable(t, [
            ("level", "Result", 110, "str"), ("tag", "Tag", 110, "str"),
            ("keyword", "Keyword", 180, "str"),
            ("studies", "Studies", 70, "num"),
            ("study", "Study (Patient ID or UID)", 200, "str"),
            ("reason", "Why", 360, "str")],
            height=8, selectmode="extended", selection_bar=False,
            hscroll=True)
        self.tags.grid(row=1, column=0, sticky="nsew")
        self.tags.stretch_column("reason")
        for lvl, color in _LEVEL_COLOR.items():
            self.tags.tag_style(lvl, foreground=color)
        btns = ctk.CTkFrame(t, fg_color="transparent")
        btns.grid(row=2, column=0, sticky="w", pady=(6, 0))
        ctk.CTkButton(btns, text="Skip selected tags", width=150,
                      command=self._skip_selected).pack(side="left")
        ctk.CTkButton(btns, text="Clear skipped tags", width=150,
                      fg_color="gray40", hover_color="gray30",
                      command=self._clear_skips).pack(side="left",
                                                      padx=(PAD, 0))
        ctk.CTkButton(btns, text="Export CSV…", width=120,
                      command=self._export_tags).pack(side="left",
                                                      padx=(PAD, 0))
        self.skip_lbl = ctk.CTkLabel(btns, text="", anchor="w",
                                     text_color=MUTED)
        self.skip_lbl.pack(side="left", padx=PAD)

    # -- folder ------------------------------------------------------------
    def _pick_folder(self) -> None:
        d = filedialog.askdirectory(title="Folder to scan for PHI")
        if d:
            self._set_folder(Path(d))

    def _on_drop(self, paths: list) -> None:
        for p in map(Path, paths):
            if p.is_dir():
                self._set_folder(p)
                return

    def _set_folder(self, folder: Path) -> None:
        if self.panel.running:
            return
        self.folder = folder
        self.folder_lbl.configure(text=str(folder), text_color=("gray10",
                                                                "gray90"))
        self.panel.set_start_enabled(True)

    # -- run -----------------------------------------------------------------
    def _start(self) -> None:
        if self.folder is None or self.panel.running:
            return
        self.control = RunControl()
        sc = hs.HeaderScan(quick=bool(self.quick_cb.get()))
        self._apply_choices(sc)
        self.scan = sc
        self.reports = None
        self.report_btn.pack_forget()
        for tbl in (self.studies, self.detail, self.patterns, self.tags):
            tbl.clear()
        self.panel.reset()
        self.panel.set_running(True)
        self.panel.set_control(self.control)
        self.panel.set_status("Finding DICOM files…")
        folder, control = self.folder, self.control
        threading.Thread(target=self._work, args=(sc, folder, control),
                         daemon=True).start()

    def _work(self, sc: hs.HeaderScan, folder: Path,
              control: RunControl) -> None:
        try:
            sc.known = self.app.pseudonyms.known_values()
            unit = "folders sampled" if sc.quick else "files checked"

            last = [0.0]

            def found(done, total):
                now = time.monotonic()
                if now - last[0] < 0.2 and done != total:
                    return                       # don't flood the Tk queue
                last[0] = now
                text = (f"{total:,} files listed" if done == 0
                        else f"{done:,} / {total:,} {unit}")
                self.after(0, lambda: self.panel.set_detail(text))
            files = hs.HeaderScan.find_files(
                folder, sc.quick, on_progress=found,
                should_stop=lambda: control.stopped, check=False)
            n = len(hs.HeaderScan.select_files(files, sc.quick))
            self.after(0, lambda: self.panel.set_status(
                f"Reading {n:,} file(s)…"))

            def progress(done, total):
                self.after(0, lambda: (
                    self.panel.set_progress(done / max(1, total)),
                    self.panel.set_detail(
                        f"{done:,} / {total:,} files" + (
                            f"  ·  {sc.at_once} at once"
                            if sc.at_once > 1 else ""))))
            # A full scan checks for DICOM as it reads: one open per file.
            sc.scan(files, folder, control=control, on_progress=progress,
                    check=not sc.quick)
            sc.judge()
            reports = sc.write_reports()
        except Exception as exc:  # noqa: BLE001
            log.exception("PHI scan failed")
            msg = f"Scan failed: {type(exc).__name__}"
            self.after(0, lambda: self._finish(None, msg))
            return
        self.after(0, lambda: self._finish(reports, ""))

    def _stop(self) -> None:
        if self.control is not None:
            self.control.stop()
            self.panel.set_status("Stopping…")

    def _finish(self, reports, error: str) -> None:
        self.panel.set_running(False)
        sc = self.scan
        if error or sc is None:
            self.panel.set_status(error or "Scan failed.", LEAK_COLOR)
            return
        self.reports = reports
        self.panel.set_progress(1.0)
        log.info(sc.summary() + (" (stopped early)" if sc.stopped else ""))
        if reports:
            log.info("PHI scan reports written to the local data folder.")
            self.report_btn.pack(side="left")
        self._render()

    # -- choices -------------------------------------------------------------
    def _apply_choices(self, sc: hs.HeaderScan) -> None:
        sc.skip_tags = set(self.app.settings.phiscan_skip_tags)
        sc.skip_uids = bool(self.uids_cb.get())
        sc.skip_dates = bool(self.dates_cb.get())

    def _rejudge(self) -> None:
        sc = self.scan
        if sc is None or self.panel.running:
            return
        self._apply_choices(sc)
        sc.judge()
        self.reports = sc.write_reports()
        self._render()

    def _toggle_uids(self) -> None:
        self.app.settings.phiscan_skip_uids = bool(self.uids_cb.get())
        self.app.settings.save()
        self._rejudge()

    def _set_expected(self, ok: bool) -> None:
        sc = self.scan
        if sc is None:
            return
        for field in self.patterns.selected_ids():
            sc.choices[field] = ok
        self._rejudge()

    def _export_tags(self) -> None:
        """The By tag findings, one row per study with its tag value, to a
        CSV the user saves (the rows shown, after the filter box)."""
        sc = self.scan
        keys = {self._tag_keys[i] for i in self.tags.row_ids()
                if i in getattr(self, "_tag_keys", {})}
        if sc is None or not keys:
            messagebox.showinfo("Export CSV", "Nothing to export: run a "
                                "scan first.", parent=self)
            return
        if not messagebox.askyesno(
                "Export CSV", "The file will hold patient IDs, the tag "
                "values found and file paths, which can be PHI. Save it "
                "only to a secure location. Continue?", parent=self):
            return
        d = paths.data_dir() / "headerscan"
        d.mkdir(parents=True, exist_ok=True)
        path = filedialog.asksaveasfilename(
            parent=self, defaultextension=".csv",
            filetypes=[("CSV", "*.csv")], initialdir=str(d),
            initialfile=f"phiscan-{sc.started:%Y%m%d-%H%M%S}-by-tag.csv")
        if not path:
            return
        try:
            n = sc.write_tag_csv(path, keys)
        except OSError as exc:
            messagebox.showerror("Export CSV", f"Could not write the file "
                                 f"({type(exc).__name__}).", parent=self)
            return
        log.info("PHI scan: exported %d by-tag row(s) to a CSV.", n)
        messagebox.showinfo("Export CSV", f"Wrote {n:,} row(s).",
                            parent=self)

    def _skip_selected(self) -> None:
        self._skip_tags({rid.split("|", 2)[1]
                         for rid in self.tags.selected_ids()})

    def _skip_tags(self, sel: set) -> None:
        sel = {t for t in sel if t}       # field-level findings have no tag
        if not sel:
            return
        s = self.app.settings
        s.phiscan_skip_tags = sorted(set(s.phiscan_skip_tags) | sel)
        s.save()
        self._show_skips()
        self._rejudge()

    def _clear_skips(self) -> None:
        self.app.settings.phiscan_skip_tags = []
        self.app.settings.save()
        self._show_skips()
        self._rejudge()

    def _show_skips(self) -> None:
        tags = self.app.settings.phiscan_skip_tags
        self.skip_lbl.configure(
            text=("Skipping: " + ", ".join(tags)) if tags else "")

    # -- rendering -----------------------------------------------------------
    def _passes_filter(self, _rid, vals: dict) -> bool:
        want = _FILTERS.get(self.filter.get())
        return want is None or vals.get("status") == hs.LEVEL_LABELS[want]

    def _apply_filter(self) -> None:
        self.studies.refresh()

    def _render(self) -> None:
        sc = self.scan
        if sc is None:
            return
        c = sc.status_counts()
        color = (LEAK_COLOR if c[hs.LEAK] else REVIEW_COLOR if c[hs.REVIEW]
                 else PASS_COLOR)
        self.panel.set_status(sc.summary() + (" Stopped early - partial "
                                              "results." if sc.stopped else ""),
                              color)
        marked, read = sc.marked_share()
        warn = sc.marker_warning()
        detail = warn or (f"{marked:,} of {read:,} file(s) say Patient "
                          "Identity Removed = YES.")
        if sc.truncated:
            detail += " Very many findings: the tables show the first ones; " \
                      "counts are exact."
        if self.app.settings.phiscan_skip_tags or sc.skip_uids \
                or sc.skip_dates:
            n = len(self.app.settings.phiscan_skip_tags)
            detail += "  Skipping " + ", ".join(
                x for x in ((f"{n} tag(s)" if n else ""),
                            ("UIDs" if sc.skip_uids else ""),
                            ("dates" if sc.skip_dates else "")) if x) + "."
        if self.reports:
            detail += f"  Reports: {self.reports[0].name} (+ findings)"
        self.panel.set_detail(detail, REVIEW_COLOR if warn else None)

        self.studies.set_rows([
            (st.uid, {"status": hs.LEVEL_LABELS[st.status],
                      "patient": st.ids.get("PatientID", ""),
                      "files": st.files, "series": len(st.series),
                      "leaks": st.counts[hs.LEAK],
                      "review": st.counts[hs.REVIEW],
                      "why": next((f.reason for f in sorted(
                          st.findings, key=lambda f: f.level != hs.LEAK)),
                          ""),
                      "uid": st.uid}, st.status)
            for st in sorted(sc.studies.values(),       # worst first
                             key=lambda st: -hs._RANK[st.status])])
        self._on_study()

        rows = []
        for field, p in sc.patterns.items():
            ok = sc.choices.get(field, p.expected)
            rows.append((field, {
                "field": hs.FIELD_LABELS.get(field, field),
                "pattern": p.label, "fits": f"{p.covered:,} of {p.total:,}",
                "verdict": "Expected" if ok else "Not expected",
                "note": p.note}, "expected" if ok else "unexpected"))
        self.patterns.set_rows(rows)
        self.pattern_lbl.configure(
            text="" if rows else "No pattern found (needs 5+ studies whose "
                                 "values mostly share one shape).")

        studies: dict = {}                 # tag_key -> study labels (PHI)
        for r in sc.tag_findings():
            seen = studies.setdefault(r["key"], [])
            if r["study"] not in seen:
                seen.append(r["study"])
        self._tag_keys = {}
        rows = []
        for r in sc.by_tag():
            if not r["tag"]:
                continue
            key = (r["level"], r["tag"], r["reason"])
            rid = f"{r['level']}|{r['tag']}|{r['reason']}"
            self._tag_keys[rid] = key
            names = studies.get(key, [])
            study = (names[0] if len(names) == 1 else
                     f"{names[0]} +{len(names) - 1} more" if names else "")
            rows.append((rid, {
                "level": hs.LEVEL_LABELS[r["level"]], "tag": r["tag"],
                "keyword": r["keyword"], "reason": r["reason"],
                "studies": r["studies"], "study": study}, r["level"]))
        self.tags.set_rows(rows)

    def _on_study(self, *_a) -> None:
        sc = self.scan
        sel = self.studies.selected_ids()
        st = sc.studies.get(sel[0]) if sc is not None and sel else None
        if st is None:
            self.detail.clear()
            return
        self.detail.set_rows([
            (str(i), {"level": hs.LEVEL_LABELS[f.level], "tag": f.tag,
                      "keyword": f.keyword, "value": f.value,
                      "reason": f.reason, "file": f.file}, f.level)
            for i, f in enumerate(st.findings)])

    def _open_reports(self) -> None:
        if self.reports:
            open_folder(self.reports[0].parent)
