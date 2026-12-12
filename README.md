# De-ID

A standalone, **workflow-first** DICOM de-identification app for Windows — one
double-click program built for *frequent* de-id work.

It reuses the proven de-identification engine from the DICOM Toolkit (PS3.15 Basic
Confidentiality Profile, consistent UID remapping, age-preserving date shifting,
crosswalk morphing, pixel blanking) and wraps it in a workflow designed around
saved, re-runnable **Profiles** instead of one dense form.

## Download

Grab the latest `De-ID-vX.Y.Z.zip` from the
[**Releases**](https://github.com/towbinaj/De-ID/releases) page, unzip it, and run
`De-ID.exe` — no install. Each release also ships a `.sha256` to verify the zip.

**Automatic updates.** On launch, De-ID quietly checks the Releases page for a
newer version (a read-only HTTPS request to GitHub — nothing about your machine,
settings, or data is ever sent). If one is available, an **Update** button
appears; click it (or Settings → *Check for updates*) and De-ID downloads the new
version, verifies its checksum, installs it, and restarts. **Your settings and
pseudonym crosswalk are kept** — they live outside the program folder. If you are
offline or behind a firewall, the check is skipped silently.

**Upgrading from v0.2.0 or earlier (one time).** Self-update arrived in **v0.3.0**,
so older installs can't pull it automatically — download **v0.3.0** from the
Releases page once by hand. From v0.3.0 on, data lives in a per-user folder
(`%LOCALAPPDATA%\De-ID`) that updates never touch; the first time v0.3.0 runs it
copies an older `De-ID-data` folder sitting next to the exe over to that location.
If your old data was elsewhere, use **Settings → Import file…** to bring your
destinations back in (CSV or JSON). After this one manual step, every later
version updates itself and keeps your data.

## Why a separate app

The DICOM Toolkit's "De-identify Files" tab does the job but crams ~20 controls
into a single pane — fine occasionally, tiring when you de-identify every day.
De-ID keeps the same engine and rebuilds the experience around focused views.

## What it does

The left rail groups the screens by task: **Prepare** (Profiles), **Run**
(De-identify, De-ID on Disk, Q/R De-ID, Queue), **Check** (Pixel PHI Scan,
Viewer, Tag Lister, Tag Compare), **Data** (Pseudonyms) and **Config**
(Settings, Echo All). Click a group's header to collapse it; De-ID remembers
which groups you collapsed.

- **De-identify** — the front door for local files: drop files or a folder,
  read a plain-English preview, press one button, using the active profile
  (**Edit rules** jumps to its recipe). Progress, per-folder failures and
  **Retry failed…** are on the same screen. (This one view replaces the
  former *Quick de-identify* and *Run* views.)
- **Keeps patients separate** — before a run, a header-only scan reports how many
  **distinct patients** a folder holds and warns (with a one-click fix) when a
  setting would collapse a mixed folder into one blank identity. On by default via
  per-patient pseudonyms.
- **Profiles** — define a de-id recipe once (tag rules, dates, object types, pixel/OCR,
  pseudonym policy, source, destination) and re-run it on new files with one click.
  Everything about profiles is on one **Profiles** screen: pick a profile at
  the top (New / Duplicate / Rename / Delete / Import / Export), then edit its
  recipe on the **Rules** tab or check it on real files on the **Test on a
  sample** tab (below). Switching profiles with unsaved edits asks whether to
  save them. (Rules and Profile Builder used to be separate views.)
- **Date shifting** (Profiles → Rules → *Dates*) — choose how dates are hidden:
  **fixed date of birth for all patients** (01/01/1900 by default, 01/01/2000,
  or a custom date; every other date moves with it, so age and intervals stay
  exact), **day 0 = each patient's first study** (01/01/2000 by default; later
  studies keep their real gap, remembered per patient across runs when
  pseudonyms are on), a **random shift per patient** (±30 / 90 / 365 days or
  custom, optionally in whole weeks to keep the weekday), **reduce precision**
  (year / month), keep, or **replace with a dummy date** (every date becomes
  `00010101` and every time 00:00:00 — valid DICOM, but ages and intervals are
  lost). Shifting covers **every** date and
  date-time element, including ones nested in sequences. Independently, ages
  **over 89 are capped at 90** (HIPAA Safe Harbor; on by default), Patient Age
  is recalculated, and times of day can be set to 00:00:00. Existing profiles
  pick these up in Rules (they open with the defaults above). A De-ID on Disk run warns
  before resuming if its profile's rules changed since it started.
- **Consistent pseudonyms, your way** — a persistent local crosswalk so the same
  patient or accession always maps to the same anonymized ID across runs and days.
  Sequential (`ID-000001`), salted hash, or a **trial scheme** like `TRIAL_0001`
  with a configurable number of leading zeros (patients and accessions numbered
  independently). Re-identification is local-only.
- **Re-identification crosswalk** — after a run, a CSV maps each study back to the
  original patient/accession (one row per study), written to a local, secure
  folder — never into the de-identified output that gets shared.
- **Burned-in pixel text (OCR)** — detect and redact burned-in PHI beyond fixed
  rectangle blanking. Two modes: redact **all** detected text, or **PHI-only**,
  which compares OCR'd text to the study's **own metadata** (name / MRN /
  accession / dates) so legitimate scan parameters are kept. OCR uses the
  **Tesseract** engine, run as a subprocess; it's optional and skipped cleanly if
  no engine is found (the built app bundles a copy).
- **Pixel PHI Scan** — a read-only QA pass that reports burned-in PHI per **study →
  series → instance** with a status — **pass** / **corrected** / **needs review** —
  and can redact the metadata-matched PHI into corrected copies. Text right
  after a PHI label (**MRN**, **DOB**, **Name**, **ID**, **Acc**…) also counts as
  PHI, even when the header no longer holds it, as does PHI-shaped text: full
  or partial dates (1/1/1900, 3/14, 03/1990, Mar 14), phone numbers, SSNs and
  6+ digit numbers. Header matching tolerates how overlays print values
  (unpadded dates, a one-letter OCR slip in a 5+ letter name, a faint read).
  Name-like "suspects" (not in the metadata) are flagged for a human; a
  name-like suspect needs a confident read (≥ 60%) except on full-page
  documents, and decimals ("1.2") and common on-screen labels ("Gain",
  "Healthcare") are not flagged. **Redact PHI** blacks out matched PHI that is
  not yet redacted, suspects you marked PHI, and boxes you drew, into corrected
  copies; **All OK** clears a series' suspects in one click. On electronic
  **face sheets** (patient / worklist screens), when a PHI field label is read
  ("Last / Family Name", "Patient ID", "Date of Birth", "Accession #" — also when
  OCR runs a label together, e.g. "FirstName",
  "Referring Physician", "Comments", …) the **input box beside it** — a solid
  block of a different shade — is blanked whole, so a value too faint for OCR is
  still removed (a split MM / DD / YYYY date counts as one field). On **CT / MR / PET / NM** a suspect must sit on overlay-bright
  pixels (scanner annotations are drawn at full brightness), so anatomy texture
  that OCR misreads as short words is not flagged, and the faint-text passes
  (meant for face sheets) are skipped there. Files are scanned in parallel. In
  review, each series has **Edit redactions…** to **draw redaction boxes**, blank a **whole
  image**, or **exclude an object** — a manual fallback for burned-in PHI too
  faint for OCR to read (e.g. gray-on-gray electronic face sheets). The editor
  shows every image of the series — ◀ / ▶ or the arrow keys (PgUp / PgDn jump
  10), drag the slider, or type a number in **Go to image**; OCR finds are
  outlined. **Copy boxes to images** repeats one image's boxes on all same-size
  images or a list such as `1-20, 25` (Clear image undoes one); click a box first
  to copy (or **Delete box**) just that one. Click a green / yellow OCR outline
  to select it: **Ignore finding** (or Delete) keeps that region from being
  redacted (a suspect is marked OK), clicking again restores it, and Copy puts
  its region on other images. Once an image has a corrected copy the editor
  shows that copy, so redactions already applied appear black. A **Series** menu switches to the
  study's other series without closing; edits on every series are saved
  together. An optional
  **known-region pass** (CTP `DicomPixelAnonymizer` style) runs first: it blanks
  fixed rectangles for known devices (CT dose reports, modality banners) using a
  **bundled MIRC CTP library** — or your own CTP pixel script — deterministically
  and without OCR, then OCR catches the rest. Results label what was **blanked by
  rule** vs **by OCR**. The results list is collapsible: studies that need
  review open automatically (the first few), the rest expand on click, so large
  reports stay responsive. Overview + per-finding CSV reports
  (`PixelPHIScan_<time>_overview.csv` / `_findings.csv`) are written to a local,
  secure folder. The same known-region toggle
  is available on a **Profile** recipe (Profiles → Rules) so batch de-id uses it too.
- **De-ID on Disk (in place, resumable)** — de-identify the DICOM *tags* of an
  existing folder **in place**, built for folders of hundreds of thousands of
  images. Pick the folder and a De-ID profile; De-ID indexes the folder from
  headers only, then cleans **one study at a time**, holding one file in memory
  at a time. Originals are replaced only after **every** file in a study has
  succeeded, so a study is never left half-cleaned; if any file fails, the whole
  study is **held for review** (left unchanged) and the run moves on. Each
  study is logged to `De-ID_ondisk_log.csv` **in that folder**, and **Resume**
  picks up where a crash, stop or pause left off (an interrupted commit is
  finished first). The log holds no original identifiers: completed studies are
  listed by their new StudyInstanceUID, held studies by a one-way hash. Held
  study details and the re-id crosswalk stay in the local data folder.
  **Fast resume:** the header index is saved on this computer (never in the
  data folder, since folder and file names can carry PHI), linked to the
  folder by a random run ID in its log, so resuming only lists the folder and
  reads headers of new files. If the index is missing or no longer matches the
  folder, De-ID on Disk re-reads the headers instead — slower, never wrong. The
  index is **deleted automatically** when every study is complete; anything
  left (unfinished runs, held-study reports) is removed after **30 days**
  unused, or now via **Settings → De-ID on Disk local data → Clear…**. A folder is
  **locked to its profile**: continuing with another profile is refused
  (use *Start fresh* to re-apply a different one). Options:
  **keep a copy of the originals** in another folder, **pause** (immediate and
  safe) or **stop**, retry held studies, and auto-pause to ask after *N*
  studies fail in a row. Drop/quarantine rules follow the profile; files named
  after their SOPInstanceUID are renamed when the profile remaps UIDs. Pixel
  steps (blanking/OCR) are never applied in De-ID on Disk — they need human review.
- **Q/R De-ID** (master-list workflow) — point it at a CSV or Excel
  list of accession numbers (MRN, Subject ID and Study ID columns optional) and
  a source archive. Map its columns with the dropdowns (guessed from the
  header names). If the sheet has **no header row**, untick *First row is
  column headers* (it is unticked for you when row 1 looks like data): the
  columns are offered as *Column A, B, …*, every row is processed, and De-ID
  adds one header row at the top when it first writes results. **Leading
  zeros Excel dropped** (`0012345` → `12345`) are handled: with *Ignore
  missing leading zeros* (on by default) all-digit MRNs and accessions match
  whatever their width (6-digit, 8-digit or longer outside numbers), the MRN
  is checked on the archive's answers rather than sent in the query, and an
  accession that isn't found exactly is retried as "ends with these digits",
  keeping only a zero-for-zero match (never `9912345` for `12345`; such rows
  are noted). Excel cells formatted to show zeros (e.g. `00000000`) are read
  as displayed. For each row it **queries** the archive (C-FIND by
  accession, plus MRN when the row has one), **retrieves** the study (C-GET —
  the archive needs no route back to this machine), **de-identifies** it with
  the chosen profile (tags only, no pixel steps), writes it to the output
  folder and optionally **sends** it (C-STORE) to a research archive, keeping
  the output copy. The new name, MRN and accession — the study key — are
  written back into **new columns at the end of the row** (`DeID Status`,
  `DeID New Name`, `DeID New MRN`, `DeID New Accession`, `DeID Date`,
  `DeID Note`); existing data is never overwritten, the list is backed up
  first (to the local data folder), and Excel workbooks keep their other
  sheets. Rows are matched safely: an accession shared by **different
  patients** is flagged `ambiguous` and nothing is pulled (add the MRN and run
  again); several studies for one patient are all retrieved and flagged
  `done - review`; no match is `not found`. **Pause / Resume / Stop**, studies
  in parallel (2 by default — one downloads while another is de-identified),
  an auto-pause after *N* failures in a row, and *Retry failed / not-found
  rows*. A later run only takes rows that aren't done, so you can **add new
  subjects to the list** and run again. If the list is open in Excel when
  results are due, they are kept locally and written when you close it and
  Resume. Staged originals are deleted once a study is de-identified.
  **Plain bulk Q/R (no changes):** pick the built-in **No change (Q/R only)**
  profile to retrieve the listed studies **exactly as the archive sends
  them** — no de-identification, no naming schema, no object-type filters.
  Each object is copied byte-for-byte into the output folder (organized
  patient / study / series) and optionally sent on; the master list gets
  status, date and note only. The output keeps every original identifier,
  so treat it as PHI (De-ID asks you to confirm before it starts). The
  profile appears only in Q/R De-ID — it can't be made the active profile or
  used by De-identify, De-ID on Disk, the Queue or Test on a sample — and it is
  recreated at launch if deleted.
  **Naming schema** (per profile, *Naming schema…*): templates such as
  `{TRIAL_NAME}_{TRIAL_NUMBER}_{SUBJECT_ID}` for the MRN and
  `{TRIAL_NAME}_{SUBJECT_ID}_{STUDY_ID}` for the accession; the patient name is
  the new MRN or its own template. Subject IDs are sequential or taken from a
  list column; study IDs are sequential per subject, sequential across all
  studies, or from a column. **Patient linkage** can be kept (all of a
  patient's studies share one MRN) or broken (each study gets a new MRN). IDs
  are remembered in the local pseudonym index, so numbering continues across
  runs and a patient keeps one Subject ID (a conflicting value in the list is
  flagged, not applied). The schema warns when a value would exceed DICOM's
  limits (16 characters for an accession). In *Day 0* date mode, day 0 is each
  patient's first study processed.
- **Object types** (Profiles → Rules) — keep, delete or quarantine whole objects by type:
  dose reports, face sheets, scanned documents, **photos & video**, objects
  with **burned-in annotation flagged**, key objects (KO), presentation states
  (PR), structured reports (SR) and secondary captures (SC). These routinely
  carry PHI that tag de-identification can't clean, so **every type is deleted
  by default** and keeping one is a deliberate choice per profile — except
  burned-in annotation, which defaults to **quarantine** (kept out of the
  output, originals set aside for review), because nearly every ultrasound
  image is flagged. Types are recognized by SOP class (dose SR, encapsulated
  PDF/CDA, VL photographic and video, KO, PR, SR, SC), Modality (DOC, XC
  external-camera photos), the Burned In Annotation = YES flag, and editable
  keyword lists matched against the series description of **secondary**
  objects only (screen saves, SC, documents) — so a dose screen saved as an SC
  follows the dose setting, and an ordinary CT series named "low dose" is
  untouched. Each object belongs to one type, checked in the order listed
  (e.g. a flagged SC counts as burned-in, a flagged dose screen as a dose
  report). Applies to every run path (De-identify, De-ID on Disk, Queue,
  Q/R De-ID). For anything the types don't cover, **custom object rules**
  delete or quarantine objects whose tag matches a condition (any tag; equals /
  contains / regex / in / exists), per object or for the **whole series**, with
  common rules ready to add (localizer / scout series, Modality OT, series
  description contains…). Custom rules are checked before the types.
- **Viewer** (Check) — drop an image, a series, a study or any folder (or use
  Open folder… / Open files…) to view it in the bundled
  [OHIF](https://ohif.org/) viewer: window/level, measurements, MPR,
  multi-series layouts. A single study opens straight away. When a drop holds
  several, **When several studies are dropped** chooses: *Pick from list*
  (the default) lists them so you can select one or more (Ctrl/Shift-click)
  and click **Open selected**, or double-click one; *Open all studies* opens
  them together. The choice is remembered, and the list stays for re-opening
  all of them or a selection. OHIF runs in your browser but is served by the app from
  `127.0.0.1` only, with each file behind a random token. Nothing leaves the
  computer and no PACS is needed.
- **Tag Lister & Tag Compare** (Tools, ported from the DICOM Toolkit) — inspect
  one header (drop a file, or a folder and step through it with ◀ ▶), filter by
  text, tag class and VR validity, and **⚑ Flag PHI** to mark direct
  identifiers / dates & UIDs / review-worthy tags (PS3.15-based); export a
  header to CSV. Tag Compare diffs two images, series or studies — e.g. an
  original against its de-identified copy — and either side can be a saved Tag
  Lister CSV. Tag values stay on screen and in the CSVs you choose to save; they
  are never written to the log. (The Toolkit's IOD conformance check and
  DICOMDIR builder are not included.)
- **Sortable result tables.** Every results list uses one table, matching the
  DICOM Toolkit: the Tag Lister and Tag Compare listings, Test on a sample's
  tags, Q/R De-ID's row results, the Viewer's studies and the Pseudonyms
  crosswalk. Click a column header to sort (numbers numerically, the rest
  alphabetically; click again to reverse, a third time for the original
  order). Rows are colour-coded where it helps: VR status or PHI category
  (Tag Lister), diff status (Tag Compare), residual PHI / review (Profile
  Builder) and result status (Q/R De-ID). The tables follow Light / Dark
  appearance and the text size.
- **Test on a sample** (Profiles tab, formerly Profile Builder) — build or
  check the selected profile's tag rules on a real data sample. Drop an image, a series, a study or any folder onto the
  drop zone, or use Folder… / Files… — no need to say which it is (up to 500
  files are sampled, spread across its series): the real engine runs the
  selected profile on in-memory copies and
  every tag shows its value **before and after** side by side, the action that
  applies, and **residual PHI** (⛔ an identifier that survives or free text
  carrying the patient's name/ID; ⚠ real dates, un-remapped UIDs, kept private
  tags or free text to review). Select tags and set **Keep / Remove / Blank /
  Replace / Pseudonymize / Morph** (morph = look up values in a crosswalk CSV by
  the key tag's original value); the preview updates. Save as a **new profile**
  or back into the profile (with a warning); a new profile becomes the
  selected one. **Test on a sample ▸** on the Rules tab saves (or discards)
  unsaved rule edits first. Previews write nothing, use a
  throwaway pseudonym index (numbering is preview-only) and log no values.
  Per-tag rules apply wherever the tag occurs, including inside sequences;
  private tags can be kept individually, or **Strip ALL private tags** overrides
  those Keeps.
- **Receive → anonymize → export queue** — a C-STORE inbox / watch-folder that
  de-identifies incoming studies against the active profile and forwards them to a
  research PACS/VNA. The inbox listens on **loopback only** (`127.0.0.1`) by
  default so it isn't reachable from other machines; widen the bind address and
  set an **allowed calling-AE list** in Settings when you intend to receive from
  another host. Outgoing TLS **verifies the peer certificate** by default, with
  optional hostname checking and certificate **pinning** (point a destination at
  the peer's own certificate) per destination.
- **Settings** (Config) — laid out like the DICOM Toolkit's: **My AE Title**
  (the calling AE for queries, retrieves, sends and echoes, checked as you
  type), appearance, text size, bug-report email, version / updates; the
  C-STORE receiver; and the **destinations**, edited in place (name, AE title,
  host, port, timeout, optional calling AE, TLS; ⚙ sets a TLS destination's
  certificate checks). Everything saves automatically.
- **Echo All** (Config, from the DICOM Toolkit) — one click C-ECHOes every
  saved destination in parallel and lists each as OK / FAIL with its
  latency; filter to All / OK / Fail. Settings' *Test all in Echo All* jumps
  straight there.
- **Portable destinations** — export your export destinations to a CSV or JSON
  file and import them back (Settings → Export… / Import file…). The CSV matches
  the DICOM Toolkit's, so the two apps can share a destination list; handy for
  carrying settings to a new version or another machine.
- **CTP compatibility** — import/export RSNA/CTP anonymizer scripts.
- **Structural sanitize** (optional, for untrusted sources) — a safety pass,
  separate from PHI de-id, that strips the non-clinical binary elements a DICOM
  object can use to smuggle a payload into a downstream PACS / VNA / viewer:
  **Icon Image Sequence**, **overlay** and **curve** planes, and **encapsulated
  document** streams (PDF/CDA/STL/…). It also flags a non-zero 128-byte
  **preamble** (the PE/DICOM polyglot, CVE-2019-11687); the preamble is zeroed on
  every written object regardless. Enable it per **Profile** (Profiles → Rules) when
  de-identifying externally-sourced data. It does **not** sanitize primary pixel
  data — a crafted JPEG/JPEG2000/RLE bitstream is only neutralized by transcoding,
  which this pass does not do — and it is a structural control, not a malware
  scanner: it removes identifiable carriers, it does not certify an object safe.

## Privacy & security

**Checks before every run.** De-identify, De-ID on Disk, Q/R De-ID and the
Queue all run the same pre-run checks and ask before going ahead when a
profile would not de-identify (Basic Profile off and no tag rules), when
several patients would be merged into one blank ID, or when the no-change
profile would copy original data; a profile that can't be used there (the
no-change profile outside Q/R De-ID, or Q/R De-ID without a usable naming
schema) is refused with the reason.

Everything identifying stays **local**. The pseudonym crosswalk, re-id crosswalk
CSVs, pixel-scan reports, quarantined originals, Q/R De-ID staging,
pending results and master-list backups, destinations, and settings live in
a git-ignored data folder — in the installed app, a per-user folder
(`%LOCALAPPDATA%\De-ID`) kept outside the program folder so updates never touch
it; when run from source, a portable `De-ID-data/` in the project tree. The public
repository contains no real AE titles, hosts, IPs, credentials, or patient data.
Diagnostics in a bug report are PHI-scrubbed before they leave the machine.

**De-ID is a tool, not a guarantee.** The PS3.15 Basic Profile acts on standard
confidentiality attributes only; burned-in pixel text and unusual private
identifiers need the OCR / drop-rule / pixel-scan features, and even then OCR is
best-effort. Always verify output before sharing — the Pixel PHI Scan is there to
help you check.

## Develop / run from source (Windows)

```bash
py -3 -m venv .venv
.venv\Scripts\pip install -r requirements.txt -r requirements-dev.txt
.venv\Scripts\python -m pytest
.venv\Scripts\python main.py
```

Build the double-click app (a `dist/De-ID/` folder containing `De-ID.exe`):

```bash
.venv\Scripts\pyinstaller De-ID.spec --noconfirm --clean
```

To bundle the Tesseract OCR engine into the build, run
`python scripts/fetch_tesseract.py` first (needs a local Tesseract install, e.g.
`winget install UB-Mannheim.TesseractOCR`).

## License

Released under the [MIT License](LICENSE).

Note on redistribution: the packaged Windows build bundles third-party
components under their own licenses, including GPL/copyleft ones (the PyInstaller
bootloader, which carries a linking exception, and `pylibjpeg-libjpeg`). The MIT
license covers De-ID's own source; bundling and distributing the built app must
still honor those components' terms.

The known-region pixel library at `deid/engine/recipes/DicomPixelAnonymizer.script`
is the **MIRC CTP "Burned-in Annotation Library"** from RSNA
([mircwiki.rsna.org](http://mircwiki.rsna.org/index.php?title=The_CTP_DICOM_Pixel_Anonymizer));
it is third-party data redistributed with its original attribution header, not
covered by De-ID's MIT license.
