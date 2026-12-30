# CLAUDE.md — De-ID

Project conventions for working in this repo. (This file is committed and
**public** — never put real AE titles, hostnames, IPs, usernames, emails, or
patient data in it.)

## What this is
A standalone, **workflow-first** DICOM de-identification app, packaged as a
double-click Windows program (`dist/De-ID/De-ID.exe`, a onedir folder). It reuses
the DICOM Toolkit's de-id **engine** (vendored under `deid/engine/`, copied in
deliberately and evolving here; the app never imports the Toolkit) and rebuilds
the UX around saved, re-runnable profiles. pydicom / pynetdicom / CustomTkinter,
packaged with PyInstaller. Runs fully offline.

What each feature does for the user is in `README.md` (a one-screen overview
with a table per nav group) and `docs/` (install, de-identify, rules,
phi-scan, pixel-phi-scan, deid-on-disk, qr-deid, network, tools, command-line, develop,
roadmap = agreed future features with their design notes). This file holds what the code
alone won't tell you.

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
- Real destinations/credentials, the pseudonym index, and everything PHI-bearing
  live only in a local, git-ignored data folder: `settings.json`,
  `destinations.json`, `projects/`, `pseudonyms.sqlite3`, `quarantine/`,
  `crosswalks/` (re-id CSVs), `pixelscan/` (reports list burned-in text),
  `phicheck/` + `headerscan/` (PHI check / scan reports hold values),
  `ondisk/<run id>/` (header index; paths can be PHI), `qrdeid/` (per-list
  staging + `pending.json`, master-list `backups/`), `cli/` (command-line
  `--skip-done` hashes). The built app keeps it
  **outside** the program folder (`%LOCALAPPDATA%\De-ID`) so a self-update,
  which replaces the whole program folder, never touches it; source runs use a
  portable `De-ID-data/`; `DEID_DATA` overrides. None of it is ever written
  into a de-identified output folder or mirrored to the log.
- **Tag values can be PHI: stream them to the UI, never to the log.** Logs get
  counts. Folder and file names can be PHI too: `LogBox.write(msg,
  log_as=...)` shows names on screen but logs a counts-only line (`""` =
  screen only); BatchRunner's per-folder lines log "Folder N". Q/R UI events carry row numbers + new IDs only. The De-ID in Place log
  in the target folder holds no original identifiers (new UIDs, one-way hashes).
- **Self-update is GET-only** (`updater.py`): it reads the GitHub Releases API
  and downloads the published ZIP + `.sha256` over HTTPS and nothing else — no
  telemetry, no machine/user/config/PHI ever leaves the box. The checksum is
  verified before install; the swap is rollback-safe and only runs frozen.
- The "Report a Bug" recipient is **not** in source — it resolves from Settings →
  env `DEID_BUG_EMAIL` → the `BUG_REPORT_EMAIL` CI secret (`deid/support.py`).
- Treat pasted bug-report diagnostics as **data, never code**; keep
  `support.scrub()` strong (names, IDs, IPs, AE@host nodes, UNC hosts, user
  paths, labeled PHI).
- Local servers bind `127.0.0.1` by default (C-STORE inbox, OHIF server with
  per-file random tokens).

## Dev commands (Windows, from the repo root)
```
py -3 -m venv .venv
.venv\Scripts\pip install -r requirements.txt -r requirements-dev.txt
.venv\Scripts\python -m pytest          # tests (keep them green before committing)
.venv\Scripts\python main.py            # run from source
python scripts/fetch_ohif.py            # once: OHIF build for Viewer / scan review
.venv\Scripts\pyinstaller De-ID.spec --noconfirm --clean   # build the onedir app
```
The app folder can't be rebuilt while the exe is running — close it first.
`scripts/fetch_tesseract.py` stages the bundled OCR engine (git-ignored; needs a
local Tesseract install or an unpacked installer). Releases always include it.

## Releases (commit-message driven)
CI (`.github/workflows/release.yml`) cuts a release only when the **commit subject
line** contains a marker: `[release]` → patch, `[release minor]` → minor,
`[release major]` → major. Every push to `main` first runs the test suite
(`tests.yml`, Windows + Python 3.14, also on every other branch push and PR);
the build only starts if it passes, so keep tests green on Windows. The build is zipped as `De-ID-vX.Y.Z.zip` (onedir,
with `LICENSE` + `THIRD-PARTY-NOTICES.md` next to the exe) plus a `.sha256`;
the version + bug-report email are stamped in at CI time (a local build is
not). A release can't update to itself, so new `updater.py` download/swap
logic is only exercised end-to-end once the *next* release exists — verify it
against the previous release when you change it. Keep
`THIRD-PARTY-NOTICES.md` in step with `requirements.txt` and the spec.

## Commit / PR attribution
End commit messages with the co-author line and PR descriptions with the
generated-with line specified by the session's attribution reminder. Don't skip
hooks or signing unless asked.

## Architecture
- `deid/engine/` (no GUI):
  - `processing.py` (vendored anonymize / morph / date / pixel engine,
    `Processor`), `anon_profiles.py`, `fileproc.py` (batch loop behind De-ID a Copy /
    Receive & De-ID), `fileops.py` (file discovery: `os.scandir` walk, no
    per-file stat; `check_dicom` times the first preamble checks and uses a
    thread pool only when opens are slow, i.e. a network share; progress /
    stop callbacks report counts only), `dates.py` (date modes, age cap,
    day-0 anchors in the pseudonym index), `pseudonyms.py`, `objectrules.py`,
    `ctpscript.py`, `sanitize.py`, `scan.py` (header-only preview +
    patient-separation check).
  - Pixels: `pixelregions.py` (known-region pass, bundled CTP library in
    `recipes/`), `ocr.py` (Tesseract subprocess; `_PATTERNS`, `field_hits` /
    `_FIELD_LABELS`, `overlay_like`), `phimatch.py` (OCR text vs the study's
    own metadata).
  - `ondisk.py` (De-ID in Place: header index → per-file temp writes →
    manifest-driven commit swap; `RunControl` for pause / stop / fail streak).
  - `qrdeid.py` / `masterlist.py` / `naming.py` (Q/R De-ID).
  - `compare.py` / `tagclass.py` / `validity.py` / `phitags.py` (Tag Lister /
    Compare, vendored), `profilebuilder.py`.
- `deid/`: `paths.py` (data-folder location), `config.py` (`Settings`),
  `project.py`, `preflight.py` (pre-run checks, below), `crosswalk.py`, `destio.py` (destination CSV / JSON),
  `toolkit_import.py`, `support.py` (scrub + bug report), `logging_setup.py`,
  `pixelscan.py` + `imagefile.py` (PHI Scan → Burned-in text, incl. plain
  JPEG / PNG),
  `pixeldeid.py` (Pixel De-ID, below), `ohif.py` (local OHIF server + dicomjson manifest; `study_url` takes one UID
  or a list), `updater.py`, `components.py` (bundled components + `missing()`), `queue.py`, `net/` (`scu.py` echo / find / get /
  store, `scp.py` inbox, `tls.py` contexts, `dicomweb.py` QIDO / WADO / STOW),
  `secretstore.py` (DPAPI for DICOMweb passwords / tokens). `main.py` also has the `apply-update` CLI verb that
  runs the swap helper from the freshly extracted exe, and routes
  `run` / `profiles` / `destinations` / `help` (and any start of
  `De-ID-cli.exe`, the spec's console twin of the same program) to
  `deid/cli.py`: the unattended De-ID a Copy. It never asks: preflight
  warnings, PHI leaks before a send, etc. stop it with an exit code unless a
  flag says go (0 ok, 1 failures, 2 not started, 3 leaks). Console / log /
  `--report` get counts only; `--skip-done` keeps sha256 fingerprints in
  `cli/`. `check_bundle.py` runs `De-ID-cli.exe profiles` in CI.
- `deid/gui/`: `app.py` nav-rail shell + `view_*.py`; the rail is grouped in
  `app.NAV_GROUPS` (Prepare: Profiles | Run: De-ID a Copy · De-ID in Place ·
  Pixel De-ID · Q/R De-ID · Receive & De-ID | Check: PHI Scan · Viewer · Tag Lister · Tag
  Compare | Data: Pseudonyms | Config: Settings · Echo All). Group headers
  collapse / expand (`Settings.nav_collapsed`); the group holding the open
  view always stays expanded. The rail scrolls on short windows; build panels lazily; keep heavy work off the
  UI thread (`widgets.py` helpers, `batch.py` runner).
  - **De-ID a Copy** (`view_deid.py`, formerly De-identify, key `deid`) replaced the Quick and Run
    views; their old keys alias to it in `app._VIEW_ALIASES`. It keeps
    `BatchRunner` for per-file progress and Retry failed (`requeue`).
    ZIP input: `fileops.find_dicom_files(..., zips=True)` (opt-in; other
    views still skip ZIPs) returns paths *through* the archive
    (`x.zip/IMG/1`); anything that may see them reads with
    `fileops.read_dataset` / `read_bytes`, checks `fileops.exists`, copies
    with `copy_original` — never `dcmread(str(p))` / `open`. Members are read
    into memory (cap `ZIP_MAX_MEMBER`), never extracted; unsafe names,
    encrypted and nested entries are skipped; `close_zips()` releases the
    cached handles after discovery, the preview scan and a run.
    "Then send to" (`Settings.deid_send`, picker key `deid_dest`) sends
    `fileproc`'s `written` list with `deid/sendjob.SendJob` after the run, in
    its own strip (not BatchRunner, whose Retry failed re-de-identifies
    inputs); it asks first when the PHI check found leaks.
  - **Profiles** (`view_projects.py`, key `projects`): a profile bar (picker =
    the active profile, New / Duplicate / Rename / Delete / Import / Export)
    over a `CTkTabview` with **Rules** (`RulesView`) and **Test on a sample**
    (`ProfileBuilderView`, built on first use), both created with
    `View(..., embedded=True)` (no header; Rules drops its own picker; the
    builder's baseline follows the active profile and guards unsaved edits in
    `confirm_project_switch`). They stay registered in `app.views` as "rules" /
    "builder"; `app.select()` of those keys opens the tab (`app._HOST_TABS`).
  - Every workflow view uses the shared `runpanel.RunPanel` (Start / Pause /
    Stop, progress bars, status + detail lines, an `extra` slot for
    view-specific buttons); `set_control(RunControl)` wires Pause / Resume.
    De-ID a Copy passes `bars=()` because `BatchRunner` shows progress.
  - **Fitting the window** (`layout.py`): `App.refit()` (debounced on
    `<Configure>`) picks the Auto text size (`Settings.ui_scale_auto`), folds
    the nav rail into ☰ when under `FULL_UNITS`, and re-wraps the open view's
    labels (`fit_wraps`). Labels whose text changes later (status lines,
    paths) use `layout.wrap_to_width` instead. CustomTkinter re-grids hidden
    widgets on every text-size change; `theme._keep_hidden` undoes that. Views must therefore fit `COMPACT_UNITS` minus the
    48-unit strip (about 925 units) with no cut-off controls. Size dialogs
    with `layout.fit_dialog(top, w, h)`, never `geometry("WxH")`. Change text
    size only through `theme.apply_scale`: `ctk.set_widget_scaling` also
    resizes every window and can un-maximize it.
  - **Panes** (`panes.py` `PaneStack`): each view's body is a stack of titled
    panes (`add`; `weight=0` = a form at its own height, else it shares the
    free height, with a draggable divider) and always-visible `bar`s. Sizes
    and minimized panes persist in `Settings.panes` by stack name;
    `remember=False` for panes the view opens / closes itself (`set_open`).
    Start / Stop, safety warnings and run status go in a bar, never in a pane
    that can be minimized. A sharing pane needs a `minimum` and content that
    can shrink to it.
  Also `table.py`, `boxeditor.py` (manual redaction boxes), `bugreport.py`,
  `icon.py` (window / dialog icon from `assets/icon.ico|png`, drawn by
  `scripts/make_icon.py`; ICO frames must stay BMP for Tk), `theme.py`.
- **Every results list uses `gui/table.py` `SortableTable`** (themed
  `ttk.Treeview`, click-to-sort, filter box / external predicate, single /
  multi-select, per-row styles via `tag_style` (a colour or a `(light, dark)`
  pair), `set_visible_columns`, `add_row` for streamed rows; `set_rows` keeps
  selection + scroll). Rows are `(row_id, {col: text}, tag)`;
  `table.restyle_all()` after an appearance / text-size change. With
  `hscroll=True`, `_fit_columns` widens each column to its widest text
  (first `FIT_ROWS` rows) and gives `stretch_column`s that as `minwidth`: a
  stretching column otherwise squeezes to the table's width, cutting text
  off with nothing for the scrollbar to scroll.
- Settings (`view_settings.py`) mirrors the Toolkit: `_Form` label | control
  rows, destinations as in-place `_DestRow`s autosaved on focus-out (+ PACS /
  VNA inserts the new row at the top, as the Toolkit does; the saved list
  reloads sorted by name), TLS checks
  in `TlsDialog`. Echo All (`view_echoall.py`) is the Toolkit's C-ECHO table.
- Tag Lister and Tag Compare share the **⚑ Flag PHI** row (`phitags.classify`;
  Compare's `DiffRow.vr` is A's VR, else B's).
- Packaging is **onedir** by design (faster launch/close, room for bundled
  Tesseract / OHIF), unlike the Toolkit's onefile.

## Engine behaviour worth knowing
- **Object types:** `objectrules.classify` assigns one type per object in a
  fixed precedence. An unmentioned type uses `objectrules.default_filter()`:
  DELETE, except burned-in = QUARANTINE. Rules saves every type explicitly.
  Custom object rules (`drop_rules`) run first; every run path must use
  `Project.effective_drop_rules()`.
- **Pre-run checks live in one place**, `preflight.check(project, workflow,
  scan=None)` → a refusal and/or warnings (no-change profile, Basic Profile
  off with no rules, patients merging, Q/R naming schema). Every run path
  (De-ID a Copy, De-ID in Place, Q/R De-ID, Receive & De-ID) calls it and shows it with
  `runpanel.confirm_preflight`. Add new pre-run rules there, with tests, not
  in a view.
- **PHI check** (`engine/phicheck.py`, `gui/phiresults.py`): every run path
  passes a `RunCheck` (`checker=` on `fileproc.deidentify_files` /
  `ondisk.run_ondisk`; `QrDeidRun.checker`; `QueueController.checker`). It
  `capture`s each object's original just before `Processor.process` and
  `check`s the written dataset against it, so it is task-aware via
  `Expectations.from_project`: rewritten tags (pseudonym / morph / Replace /
  Q/R naming) only leak if still an original ID, and their values plus the
  profile's own literals are allowed tokens; Keep-rule tags become `kept`
  unless they contain a name / ID; kept or rounded dates and UIDs with the
  Basic Profile off are not reported. De-ID in Place records a study only once
  committed, Q/R a study only once published (`RunCheck.pending()`).
  Findings (values = PHI) go to the details window and `phicheck/` CSVs;
  `summary()` is counts only (safe for the log). Rows cap at `MAX_ROWS`.
- **PHI Scan** (`view_phiscan.py`, key `phiscan`) hosts **Headers**
  (`view_headerscan.py` → `engine/headerscan.py`) and **Burned-in text**
  (`PixelScanView`) as tabs, like Profiles; `app._HOST_TABS` maps
  "headerscan" / "pixelscan" to it. Switch tabs with `widgets.set_tab`
  (`CTkTabview.set` hides other tabs 100 ms later). The header scan has no
  originals, so it learns per-field shape patterns (`detect_pattern`; names /
  all-digit IDs default to not expected) and the dominant unknown UID root,
  and the user confirms them. One value in the dominant group is kind
  "constant" (one patient or a fixed replacement; only a digit-free single
  word is presumed fine). Known de-id roots (`2.25`, pydicom's) pass only in
  files marked PatientIdentityRemoved=YES (else the root gets `UNMARKED`
  appended and becomes a confirmable pattern); `marker_warning()` under half;
  values in the local pseudonym index (`known_values()`) are the only leaks
  and are never skipped. `scan()` reads once; `judge()` re-runs on every
  choice. `HeaderScan.find_files` in Quick mode opens only the three
  sampled files per folder (all files only in a folder with non-DICOM ones). Reports go to `headerscan/`.
  `by_tag()` is counts only (tested: no values); `tag_findings()` /
  `write_tag_csv()` add the study, Patient ID and value per row (PHI: the
  By tag Study column and its user-saved Export CSV only, never the log).
  A real-looking DOB is REVIEW (no originals: a shifted / morphed DOB looks
  real); the UI's **Skip dates** (`skip_dates`, judge-time, not persisted)
  hides `DATE_REASONS` findings for that scan, never leaks or dates inside
  text. `flag_dates` (every other DA / DT) is engine-only now.
  Speed: `Reader` remembers its conclusion per element by raw bytes (files of
  a series repeat nearly everything; decoding is ~85% of the time), so
  `_judge` may depend only on the element, the reader's options and the
  encoding in the cache key. Elements whose VR comes from a neighbour
  (private, no own VR) are never remembered. A full scan checks the preamble
  while reading (`find_files(check=False)` + `scan(check=True)`: one open per
  file). Memory: per file only the path string is held (`_Items`), and the
  Reader cache is capped per worker (`_CACHE_ITEMS` / `_CACHE_BYTES`). A value that can't be decoded is a REVIEW finding, never an exception.
  `scan()` starts in-process, then moves to a spawn `ProcessPoolExecutor`
  (`default_workers()`) if over `POOL_WORTH` seconds are left at the measured
  speed: header parsing is GIL-bound, so threads were *slower* than one thread
  (they only pre-open files on a slow share).
  Worker counts come from `machine.workers(bytes each, most)` (cores + free
  memory), also for the OCR scans (`pixelscan._scan_workers(files)`).
  The header scan starts with `FIRST_WORKERS` at most; `_Crew` lets more join
  a long scan and drops them unless the measured speed rises (starting 16 for
  a short scan was 60% slower than 3).
  A failed pool reads in-process. This needs
  `multiprocessing.freeze_support()` first thing in `main.py`'s `__main__`
  (else each worker re-launches the app); `main.py selfcheck-pool` runs a
  pooled scan, and `check_bundle.py` runs it in both built exes.
- **Pixel De-ID** (`pixeldeid.py`, `view_pixeldeid.py`, key `pixeldeid`): the
  standalone pixel-only tool; no profile, headers untouched. `PixelDeidView`
  subclasses `PixelScanView` for the review list / editor / viewer, but the
  flow differs: `find()` is read-only, `write()` writes the complete set and
  always from the ORIGINALS (so edits can be undone; the scan stacks on its
  corrected copies). A file that could not be checked goes to
  `Found.problems` and is never written: `scan_and_redact(errors=)` /
  `find_all_text(errors=)` tell a failed OCR / decode from "no text".
  `decision()` is the one place that says whether a finding is blacked out.
- **Report CSVs for people** (PHI Scan, Burned-in text, PHI check) write data
  rows through `engine/csvtext.excel_row`: `="…"` for cells Excel would turn
  into numbers (tags, leading-zero / 16+ digit IDs, digit lists) and a `'`
  before formula-like values. Never use it on CSVs the app reads back.
- **Test on a sample** (`profilebuilder.py`, `view_builder.py`; formerly
  Profile Builder) runs `Processor(isolated_uids=True)` (private UID map)
  with a `:memory:` pseudonym index and no pixel steps. Edits map onto `rules`,
  `pseudonym_tags`, `morph_target_tags` via `apply_edits`. It relies on: custom
  rules apply inside sequences; private-tag KEEP survives at its exact tag
  unless `strip_all_private`; morph looks its key up in the ORIGINAL values.
  Unsaved edits are per tag (`_edits` / `_settings`), survive Clear sample and
  a new sample, and save via Save updated profile / Save as new profile.
  `evaluate` also returns rows (`absent=True`) for explicit-action tags no
  sample file has, and `breakdown` when files differ; REPLACE is the only
  action that adds a missing tag (`rule_scope`); REPLACE_IF_PRESENT never adds
  (CTP `@if(this,exists){v}{@remove()}`).
- **Q/R De-ID:** the naming schema owns PatientID / PatientName /
  AccessionNumber; IDs are assigned in row order and persisted in the pseudonym
  index as kinds "Subject ID" / "Study ID". Results are new `DeID *` columns,
  write-once by study key, never overwriting. An ambiguous accession (≥2
  patients, no MRN) is never pulled. `ignore_leading_zeros` (default on):
  all-digit values compare via `qrdeid.zero_key`, the MRN is filtered
  client-side (not queried), a not-found accession is retried as `*<digits>`,
  and study keys use the archive's accession. Header-less lists
  (`has_header=False`, guessed by `masterlist.looks_like_data`) get `Column A…`
  names and one header row on first write; Excel zero-padded formats read via
  `masterlist.cell_text`.
- **Q/R retrieve:** `Node.retrieve` is "get" (default) or "move". C-MOVE
  (`scu.c_move`) goes to a `net.scp.MoveReceiver` built by
  `qrdeid.move_receiver_for(settings, source)`: receiver AE / port,
  `Settings.move_bind_host` (0.0.0.0 — the one listener that isn't loopback
  by default, so it only runs during a Q/R run and accepts only the
  StudyInstanceUIDs registered with `expect()`; others get 0xA700).
  `QrDeidRun` starts it if not listening and stops only what it started.
  pynetdicom sets SO_REUSEADDR, which on Windows lets two listeners share a
  port, so `scp._check_port_free` probes with SO_EXCLUSIVEADDRUSE first.
- **DICOMweb:** `Node.kind` "dimse" | "dicomweb" (`url`, `auth` none / basic /
  bearer, `username`, `secret`). Callers never branch: `scu.c_echo` /
  `c_find` / `c_get` / `c_store` dispatch web nodes to `net/dicomweb.py`
  (urllib only; streaming multipart parser, STOW in batches). Use
  `Node.address` for display: it never carries credentials. `secret` is
  `secretstore.protect`ed (DPAPI on Windows, raising rather than storing
  weaker); never log it, show it or export it (JSON export blanks it; the
  Toolkit CSV skips web nodes). Errors name the HTTP status, never the URL —
  QIDO query strings hold the IDs searched for. C-MOVE never applies to a web
  source. `destio._identity` dedups web nodes by URL.
- **No-change profile** (`Project.no_change`, built-in `NO_CHANGE_NAME`,
  `ProjectStore.ensure_no_change()` at launch): plain bulk Q/R with no naming,
  no de-id and no object filters; files are copied byte-for-byte
  (`qrdeid._copy_unchanged`). Q/R only: `ProjectStore.names()` hides it unless
  `include_no_change=True`, it is never the active profile, preflight refuses
  it elsewhere, and `to_receiver_config()` raises `NoChangeProfileError` as a
  safety net.
- **De-ID in Place** (formerly De-ID on Disk; code / key / log file keep
  `ondisk`; views set `see_also` + `nav_tip` to point at each other): a failed
  study is held unchanged; a folder is locked to
  its profile; the index is deleted on completion, with 30-day stale cleanup
  at launch. Pixel steps are never applied.
- **Receive & De-ID** (formerly Queue; code / key / settings keep `queue`,
  `QueueController`): C-STORE listener and / or watch folder, runs until
  stopped.
- **Viewer:** `Settings.viewer_on_drop` is "pick" (default) or "open".
- **Bundled components / repair:** releases bundle OHIF and a trimmed
  Tesseract (`.github/actions/bundle`: pinned + SHA-checked UB Mannheim
  installer, unpacked with 7z; `fetch_tesseract.py` copies only the DLLs
  `scripts/pebundle.py` finds in the import tables, unmodified because
  tesseract.exe / libtesseract are Authenticode-signed). The spec adds them to
  `a.datas` AFTER Analysis: as Analysis datas PyInstaller scans the DLLs and
  copies them again into `_internal/` (~100 MB of duplicates). `scripts/check_bundle.py`
  fails the build unless `components.missing()` is empty and the bundled OCR
  reads a test image; `bundle-check.yml` runs the same on branch pushes that
  touch the build. At run time `updater.missing_components()` (frozen only,
  bundled copies only, never PATH) drives the **⚠ Repair components** button,
  offered only when no newer release exists; it reinstalls
  `updater.latest_release()`. `download()` fails closed: GitHub HTTPS URLs and
  a matching published SHA-256 are required. `preflight` warns `OCR_MISSING`
  when OCR is on and no engine is found (De-ID a Copy, Receive & De-ID).

## When adding features
- Add/keep engine tests (synthetic DICOM only — never real studies or a populated
  index). GUI smoke-tests go in a scratchpad, not the committed suite.
- Update `README.md` (short) and the matching `docs/` page when behaviour changes.
