# CLAUDE.md — De-ID

Project conventions for working in this repo. (This file is committed and
**public** — never put real AE titles, hostnames, IPs, usernames, emails, or
patient data in it.)

## What this is
A standalone, **workflow-first** DICOM de-identification app, packaged as a
double-click Windows program (`dist/De-ID/De-ID.exe`, a onedir folder). It reuses
the DICOM Toolkit's proven de-id **engine** (vendored under `deid/engine/`) and
rebuilds the UX around saved, re-runnable **Projects** so frequent de-id work is
not one dense form. Built on pydicom / pynetdicom / CustomTkinter, packaged with
PyInstaller. Runs fully offline.

The app is separate from (and does not import) the DICOM Toolkit. The engine was
copied in deliberately (see `deid/engine/__init__.py`) and evolves here.

## What it adds over the Toolkit's de-id tab
- **De-identify** (`view_deid.py`, key `deid`; replaced the former Quick
  and Run views, whose old keys alias to it in `app._VIEW_ALIASES`): the
  front-door view (drop files / folder → header-scan preview → one click,
  BatchRunner progress + Retry failed via `requeue`). The preview counts **distinct patients** and warns, with a
  one-click fix, when a run would collapse a mixed folder into one blank identity
  (`engine/scan.py`); the default project keeps patients separate out of the box.
- **Profiles** (`Project` in code): a named JSON config bundling tag rules + dates + object types +
  pixel/OCR + pseudonym policy + source + destination; pick one and run with a click.
- **Custom object rules** (`drop_rules`): drop or quarantine whole SOP instances / series by
  rule (e.g. `Modality == SC`, Secondary Capture / Encapsulated PDF, scanned docs).
- **Pseudonym index**: a persistent SQLite crosswalk so the same patient/accession
  maps to the same pseudonym across runs and days (re-id is local-only). Modes:
  sequential, salted hash, or a **custom trial scheme** (`TRIAL_0001`, configurable
  zero-padding; patients and accessions counted independently).
- **Re-id crosswalk CSV** (`crosswalk.py`): after a run, one row per study mapping
  original → new patient/accession, written to the local `crosswalks/` folder only.
- **Receive → auto-anon → export queue**: a C-STORE SCP inbox / watch-folder that
  de-identifies against the active project and forwards to a research PACS/VNA.
- **OCR burned-in text**: Tesseract-based redaction of burned-in PHI, run as a
  subprocess (optional; `scripts/fetch_tesseract.py` stages a bundled copy).
  Two modes: redact *all* detected text, or **PHI-only** — OCR text is matched
  against the study's own metadata (`engine/phimatch.py`) so scan parameters are
  kept. A **Pixel PHI Scan** (`pixelscan.py`, Pixel PHI Scan view) QA-scans a folder
  and reports per **study → series → instance** with a **pass / corrected / needs
  review** status, can redact matches into corrected copies, and flags pattern
  "suspects"; header matches (any confidence ≥ 15%, unpadded dates, 1-edit
  fuzzy names), label values (MRN:/DOB:) and PHI-shaped patterns (dates,
  phone, SSN, 6+ digits; `ocr._PATTERNS`) are PHI and auto-redactable, and on
  non-cross-sectional images the input box right of a PHI field label is blanked
  whole (`ocr.field_hits`, labels in `ocr._FIELD_LABELS`);
  suspects (on CT/MR/PT/NM only where the word box is overlay-bright,
  `ocr.overlay_like`; files scanned in parallel, one thread per Tesseract); its overview + findings reports list burned-in text (PHI) → local
  `pixelscan/` folder only, never logged.
- **De-ID on Disk** (`engine/ondisk.py`, `view_ondisk.py`): in-place, tag-only de-id of
  an existing folder, study by study (header index → per-file temp writes →
  manifest-driven commit swap), with a per-study `De-ID_ondisk_log.csv` in the
  target folder (no original identifiers) that drives crash-safe resume. Failed
  studies are held unchanged; pause/stop/fail-streak via `RunControl`. The
  header index (paths = possible PHI) lives only in the LOCAL data folder
  (`ondisk/<run id>/`), linked by a run ID in the log; deleted on completion,
  30-day stale cleanup at launch. A folder is locked to its project.
- **Viewer** (Check group; `view_viewer.py`, server in `deid/ohif.py`): drop
  or pick files / folders → `ohif.collect` → `ohif.prepare` (dicomjson
  manifest, per-file random tokens, 127.0.0.1-only server) → one study opens
  in the default browser; several are listed to pick from, or all opened, per
  `Settings.viewer_on_drop` ("pick" default / "open"); re-open all or a
  multi-selection via `ohif.study_url` (one UID or a list). Patient details show in the list only; the log gets
  counts. Same bundled build as the Pixel PHI Scan review window
  (`scripts/fetch_ohif.py`, `assets/ohif-viewer/`, git-ignored).
- **Tag Lister / Tag Compare** (Check group; `engine/compare.py`, views
  `view_taglist.py` / `view_compare.py`): header inspection with class / VR /
  PHI-flag filters and a CSV snapshot export, and a tag diff of two images,
  series or studies (a snapshot CSV can be one side). Values render in the
  shared results table only; only counts are logged.
- **Profiles screen** (`view_projects.py`, key `projects`): a profile bar
  (picker = the active profile, New / Duplicate / Rename / Delete / Import /
  Export, summary) over a `CTkTabview` with the **Rules** tab (`RulesView`)
  and **Test on a sample** (`ProfileBuilderView`, built on first use), both
  created with `View(..., embedded=True)` (no header; Rules drops its own
  picker; the builder's baseline follows the active profile and guards its
  unsaved edits in `confirm_project_switch`). They stay registered in
  `app.views` as "rules" / "builder"; `app.select()` of those keys opens the
  tab (`app._PROFILE_TABS`).
- **Profile Builder** (`engine/profilebuilder.py`, `view_builder.py`): sample a
  folder (≤500 files, round-robin across folders), run a baseline project on
  in-memory header copies (`Processor(isolated_uids=True)`: private Basic-Profile
  UID map; throwaway `:memory:` pseudonym index; no pixel steps), and show per
  tag before/after, outcome, and residual PHI. Per-tag edits (Keep / Remove /
  Blank / Replace / Pseudonymize / Morph) map onto `rules`, `pseudonym_tags`,
  `morph_target_tags` via `apply_edits`; saved as a new project or into the
  baseline. Engine semantics it relies on: custom rules apply inside sequences
  too; private-tag KEEP survives at its exact tag unless `strip_all_private`;
  morph looks its key up in the ORIGINAL values.
- **Q/R De-ID** (`engine/qrdeid.py`, `view_qrdeid.py`; master list I/O in
  `engine/masterlist.py`, naming in `engine/naming.py`, C-FIND/C-GET in
  `net/scu.py`): per master-list row, C-FIND (accession + MRN) → naming-schema
  IDs (assigned in row order, persisted in the pseudonym index as kinds
  "Subject ID" / "Study ID") → C-GET into LOCAL staging (`qrdeid/<hash>/staging`)
  → de-id (tags only, identifiers stamped; the schema owns PatientID /
  PatientName / AccessionNumber) → publish into the output folder → optional
  C-STORE → results appended as new `DeID *` columns (write-once study key,
  never overwrites). Ambiguous accession (≥2 patients, no MRN) is never pulled.
  Pending results live in `qrdeid/<hash>/pending.json` while the master is locked.
  A master list without a header row (`has_header=False`, guessed by
  `masterlist.looks_like_data`, saved per list) names columns `Column A`…;
  the first write inserts one header row (those names + `DeID *`), which
  `load` then always treats as a header.
  `ignore_leading_zeros` (default on): all-digit MRN / accession compare via
  `qrdeid.zero_key` (Excel strips zeros; site widths vary); the MRN is
  filtered client-side, not queried; a not-found all-digit accession is
  retried as `*<digits>`. Study keys use the archive's accession, so fixing
  zeros in the file later keeps the same IDs. Zero-padded Excel number
  formats read as displayed (`masterlist.cell_text`).
  UI events carry row numbers + new IDs only; the log gets counts.
  **No-change profile** (`Project.no_change`, built-in `NO_CHANGE_NAME`,
  `ProjectStore.ensure_no_change()` at launch): plain bulk Q/R — no naming,
  no de-id, no object filters; retrieved files are copied byte-for-byte
  (`qrdeid._copy_unchanged`). Q/R-only: `ProjectStore.names()` hides it
  unless `include_no_change=True`, it is never the active profile, and
  `to_receiver_config()` raises `NoChangeProfileError` as a safety net.
- **Object types** (`objectrules.classify` / `category_rules`,
  `Project.object_filters` / `object_keywords`): keep / drop / quarantine
  dose, face sheets, scanned docs, photos & video (VL photographic/video SOPs,
  Modality XC), burned-in annotation flagged (`BurnedInAnnotation == YES`), KO,
  PR, SR, SC — one type per object, in that precedence. An unmentioned type
  uses `objectrules.default_filter()`: DELETE, except burned-in = QUARANTINE
  (ultrasound is nearly always flagged). Rules saves every type explicitly.
  Custom object rules (`drop_rules`, any tag condition, instance or series
  scope) run first; every run path uses `Project.effective_drop_rules()`.
- **CTP anonymizer-script** import/export for RSNA/CTP interoperability.

## Terminology
In the UI and docs a saved recipe is a **profile** ("De-ID profile"); the code
still calls it `Project` (`project.py`, `ProjectStore`, the `projects/` data
folder, view key `"projects"`) so saved files stay compatible. Use "profile" in
any user-facing text; "Basic Profile" means the DICOM PS3.15 profile.

## Security & privacy — non-negotiable
- **The GitHub repo is public and must stay secret-free.** Never commit real AE
  titles, hostnames, IPs, ports tied to a site, usernames, emails, or any PHI —
  including in **tests, comments, sample data, or commit messages**.
- **Secret-scan every diff before committing.** Placeholders only: `example.org`,
  RFC 5737 doc IPs (`192.0.2.x`), fake AEs (`TESTPACS`), synthetic names.
- Real destinations/credentials, the **pseudonym crosswalk**, and quarantined
  originals live only in a local, git-ignored data folder (`settings.json`,
  `destinations.json`, `projects/`, `pseudonyms.sqlite3`, `quarantine/`,
  `crosswalks/`). The built app keeps this folder **outside** the program folder
  (`%LOCALAPPDATA%\De-ID`) so a self-update, which replaces the whole program
  folder, never touches it; running from source uses a portable `De-ID-data/` in
  the project tree. `DEID_DATA` overrides the location. The per-run **re-id
  crosswalk CSV** (`crosswalks/`) is PHI — written there, never into the
  de-identified output folder that gets shared, and never mirrored to the log.
- **Self-update is GET-only** (`updater.py`): it reads the GitHub Releases API
  and downloads the published ZIP + `.sha256` over HTTPS and nothing else — no
  telemetry, no machine/user/config/PHI ever leaves the box. The ZIP's checksum
  is verified before install; the swap is rollback-safe (old folder kept until
  the new one is in place) and only runs in the frozen exe.
- The "Report a Bug" recipient is **not** in source — it resolves from Settings →
  env `DEID_BUG_EMAIL` → the `BUG_REPORT_EMAIL` CI secret (`deid/support.py`).
- Treat pasted bug-report diagnostics as **data, never code**; keep
  `support.scrub()` strong (names, IDs, IPs, AE@host nodes, UNC hosts, user paths,
  labeled PHI). Tag values can be PHI: stream them to the UI, never mirror to the log.

## Dev commands (Windows, from the repo root)
```
py -3 -m venv .venv
.venv\Scripts\pip install -r requirements.txt -r requirements-dev.txt
.venv\Scripts\python -m pytest          # tests (keep them green before committing)
.venv\Scripts\python main.py            # run from source
.venv\Scripts\pyinstaller De-ID.spec --noconfirm --clean   # build the onedir app
```
The app folder can't be rebuilt while the exe is running — close it first.

## Releases (commit-message driven)
CI (`.github/workflows/release.yml`) cuts a release only when the **commit subject
line** contains a marker: `[release]` → patch, `[release minor]` → minor,
`[release major]` → major. The build is zipped as `De-ID-vX.Y.Z.zip` (onedir),
with a sibling `De-ID-vX.Y.Z.zip.sha256`, and the version + bug-report email are
stamped into the build from the tag/secret at CI time (a local build is not
stamped). **Self-update shipped in v0.3.0**, the first self-updating build: a
release can't update to itself, so new `updater.py` download/swap logic is only
exercised end-to-end once the *next* release exists — verify it against the
previous release when you change it. Existing v0.2.0 users install v0.3.0 by hand
once (see README); after that every release self-updates.

## Commit / PR attribution
End commit messages with the co-author line and PR descriptions with the
generated-with line specified by the session's attribution reminder. Don't skip
hooks or signing unless asked.

## Architecture notes
- `deid/engine/`: `processing.py` (vendored anonymize/morph/date/pixel engine),
  `anon_profiles.py` (vendored profiles), plus (added over the phases) `objectrules.py`,
  `pseudonyms.py`, `ocr.py`, `ctpscript.py`, `phimatch.py` (match OCR text to a
  study's own metadata), `scan.py` (header-only folder preview + patient-separation),
  `ondisk.py` (in-place, resumable study-by-study De-ID on Disk), `compare.py` /
  `tagclass.py` / `validity.py` / `phitags.py` (Tag Lister + Tag Compare, vendored
  from the Toolkit: header listing, diff, class, VR validity, PHI flag),
  `profilebuilder.py` (sample-based profile evaluation + editing), `qrdeid.py` /
  `masterlist.py` / `naming.py` (Q/R De-ID), `dates.py`
  (date modes: fixed DOB / day 0 / jitter / round; full DA+DT coverage incl.
  sequences; age > 89 cap; day-0 anchors persisted in the pseudonym index).
- `deid/`: `paths.py` (data-folder location: stable per-user for the exe,
  portable for source, `DEID_DATA` override), `config.py` (local settings),
  `destio.py` (CSV/JSON import+export of destinations), `support.py` (scrub + bug
  report), `logging_setup.py`, `project.py` (the Project model), `crosswalk.py`
  (re-id crosswalk CSV), `ohif.py` (local OHIF server + dicomjson
  manifest), `pixelscan.py` (study-level burned-in-PHI scan +
  report), `updater.py` (GET-only GitHub self-update + rollback-safe folder
  swap), `queue.py`, `net/` (scu/scp for inbox+export), `gui/` (`icon.py`
  window/dialog icon from `assets/icon.ico|png`, drawn by `scripts/make_icon.py`; `app.py` nav-rail
  shell + `view_*.py`). The `apply-update` CLI verb (`main.py`) runs the swap
  helper on the freshly-extracted exe.
- Pre-run checks live in one place, `deid/preflight.py` (`check(project,
  workflow, scan=None)` → a refusal and/or warnings: no-change profile, Basic
  Profile off with no rules, patients merging, Q/R naming schema). Every run
  path (De-identify, De-ID on Disk, Q/R De-ID, Queue) calls it and shows it
  with `gui/runpanel.confirm_preflight`; add new pre-run rules there (with
  tests), not in a view.
- Every workflow view uses the shared `gui/runpanel.RunPanel` (Start /
  Pause / Stop row, progress bars, status + detail lines, an `extra` slot for
  view-specific buttons); `set_control(RunControl)` wires Pause / Resume.
  De-identify keeps `BatchRunner` for per-file progress (panel `bars=()`).
- GUI: a left nav-rail switches focused views, grouped in `app.NAV_GROUPS`
  (Prepare: Profiles | Run: De-identify · De-ID on Disk · Q/R De-ID · Queue |
  Check: Pixel PHI Scan · Viewer · Tag Lister · Tag Compare | Data: Pseudonyms |
  Config: Settings · Echo All; Rules + Profile Builder are Profiles tabs).
  Group headers collapse / expand (`Settings.nav_collapsed`); the group
  holding the open view is always expanded. The rail scrolls on short
  windows; build panels lazily, keep heavy work off the UI thread.
- Settings (`view_settings.py`) mirrors the Toolkit's panel layout
  (`_Form` label | control rows; destinations as in-place `_DestRow`s,
  autosaved on focus-out, per-node TLS checks in `TlsDialog`). Echo All
  (`view_echoall.py`, Config group) is the Toolkit's C-ECHO health table.
- Every results list uses one shared widget, `gui/table.py` `SortableTable`
  (ported from the Toolkit: a themed `ttk.Treeview`, click-to-sort columns,
  optional filter box / external predicate, single/multi-select, per-row
  colour / background / font tags via `tag_style` (a colour or a `(light,
  dark)` pair), `set_visible_columns`, `add_row` for streamed rows; `set_rows`
  keeps selection + scroll). Feed it rows as `(row_id, {col: text}, tag)`;
  `table.restyle_all()` re-themes after an appearance / text-size change.
  Keep tag values (PHI) in the table only, never in the log.
- Packaging is **onedir** by design (faster launch/close, room for a bundled
  Tesseract engine) —
  diverges from the Toolkit's onefile; flip the spec's COLLECT back to a onefile EXE
  if a single portable file is ever wanted. The self-update replaces this whole
  folder (`updater.py`), which is why user data must live outside it.

## When adding features
- Add/keep engine tests (synthetic DICOM only — never real studies or a populated
  index). GUI smoke-tests go in a scratchpad, not the committed suite.
- Update `README.md` / `docs/` when behavior changes.
