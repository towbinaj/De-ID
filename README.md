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

Full guides are in [`docs/`](docs/); the short version:

The left rail groups the screens by task: **Prepare** (Profiles), **Run**
(De-identify, De-ID on Disk, Q/R De-ID, Queue), **Check** (Pixel PHI Scan,
Viewer, Tag Lister, Tag Compare), **Data** (Pseudonyms) and **Config**
(Settings, Echo All). Click a group's header to collapse it; De-ID remembers
which groups you collapsed.

- **De-identify** — the front door for local files: drop files or a folder,
  read a plain-English preview, press one button, using the active profile
  (**Edit rules** jumps to its recipe). Progress, per-folder failures and
  **Retry failed…** are on the same screen.
- **Keeps patients separate** — before a run, a header-only scan reports how many
  **distinct patients** a folder holds and warns (with a one-click fix) when a
  setting would collapse a mixed folder into one blank identity. On by default via
  per-patient pseudonyms.
- **Profiles** — define a de-id recipe once (tag rules, dates, object types,
  pixel / OCR, pseudonym policy, source, destination) and re-run it on new files
  with one click. One **Profiles** screen holds it all: pick a profile at the
  top, edit it on the **Rules** tab, and check it on real files on the **Test
  on a sample** tab (every tag before and after, plus any PHI that survives).
  → [docs/rules.md](docs/rules.md)
- **Date shifting** — a fixed date of birth for everyone, day 0 = each
  patient's first study, a random shift per patient, reduced precision, or a
  dummy date. Covers every date, including inside sequences; ages over 89 are
  capped at 90. → [docs/rules.md](docs/rules.md#dates)
- **Object types and custom object rules** — keep, delete or quarantine dose
  reports, face sheets, scanned documents, photos, burned-in-flagged images,
  KO / PR / SR / SC, or anything matching a tag condition. Every type is
  deleted by default. → [docs/rules.md](docs/rules.md#object-types)
- **Consistent pseudonyms, your way** — a persistent local crosswalk so the same
  patient or accession always maps to the same anonymized ID across runs and days.
  Sequential (`ID-000001`), salted hash, or a **trial scheme** like `TRIAL_0001`
  with a configurable number of leading zeros (patients and accessions numbered
  independently). Re-identification is local-only.
- **Re-identification crosswalk** — after a run, a CSV maps each study back to the
  original patient / accession (one row per study), written to a local, secure
  folder, never into the de-identified output that gets shared.
- **Burned-in pixel text** — a known-region pass (bundled CTP library) and
  Tesseract OCR redact text burned into images, either all text or only text
  that matches the study's own metadata. → [docs/pixel-phi-scan.md](docs/pixel-phi-scan.md)
- **Pixel PHI Scan** — a QA view that reports burned-in PHI per study → series
  → instance as pass / corrected / needs review, flags suspects for a person,
  and redacts into corrected copies, with a box editor for text too faint for
  OCR. → [docs/pixel-phi-scan.md](docs/pixel-phi-scan.md#pixel-phi-scan)
- **De-ID on Disk** — de-identify the tags of a huge folder **in place**, one
  study at a time, never leaving a study half-cleaned, with crash-safe resume.
  → [docs/deid-on-disk.md](docs/deid-on-disk.md)
- **Q/R De-ID** — work through a CSV / Excel master list: query, retrieve,
  de-identify and optionally send each study, with trial naming schemes, and
  write the new IDs back into the list. Handles lists without headers and
  leading zeros Excel dropped. The built-in **No change** profile does a plain
  bulk retrieve with nothing altered (the output is PHI).
  → [docs/qr-deid.md](docs/qr-deid.md)
- **Receive → anonymize → export queue** — a C-STORE inbox / watch-folder that
  de-identifies incoming studies against the active profile and forwards them to a
  research PACS / VNA. The inbox listens on **loopback only** (`127.0.0.1`) by
  default so it isn't reachable from other machines; widen the bind address and
  set an **allowed calling-AE list** in Settings when you intend to receive from
  another host. Outgoing TLS **verifies the peer certificate** by default, with
  optional hostname checking and certificate **pinning** per destination.
- **Check tools** — a **Viewer** (the bundled OHIF viewer, served from `127.0.0.1`
  only), and **Tag Lister** and **Tag Compare** (header inspection and diffs,
  with PHI flags). → [docs/tools.md](docs/tools.md)
- **Settings** (Config) — laid out like the DICOM Toolkit's: **My AE Title**
  (the calling AE for queries, retrieves, sends and echoes), appearance, text
  size, bug-report email, version / updates; the C-STORE receiver; and the
  **destinations**, edited in place (TLS certificate checks under ⚙).
  Everything saves automatically.
- **Echo All** (Config) — one click C-ECHOes every saved destination in
  parallel and lists each as OK / FAIL with its latency.
- **Portable destinations** — export destinations to CSV or JSON and import
  them back (Settings → Export… / Import file…); the CSV matches the DICOM
  Toolkit's. **Import from DICOM Toolkit…** brings in the Toolkit's
  destinations, settings and anonymization profiles in one step.
- **CTP compatibility** — import / export RSNA / CTP anonymizer scripts.
- **Structural sanitize** (optional, for untrusted sources) — strips icon,
  overlay, curve and encapsulated-document payloads and zeroes the preamble.
  → [docs/rules.md](docs/rules.md#structural-sanitize)

## Privacy & security

**Checks before every run.** De-identify, De-ID on Disk, Q/R De-ID and the
Queue all run the same pre-run checks and ask before going ahead when a
profile would not de-identify (Basic Profile off and no tag rules), when
several patients would be merged into one blank ID, or when the no-change
profile would copy original data. A profile that can't be used there (the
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
identifiers need the OCR / object-type / pixel-scan features, and even then OCR is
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

The Viewer (and the Pixel PHI Scan review window) needs the OHIF build: run
`python scripts/fetch_ohif.py` once (it downloads the pinned `@ohif/app`
package from npm and checks its SHA-512; no Node needed). CI does this for
releases.

To bundle the Tesseract OCR engine into the build, run
`python scripts/fetch_tesseract.py` first (needs a local Tesseract install, e.g.
`winget install UB-Mannheim.TesseractOCR`).

## License

Released under the [MIT License](LICENSE).

The MIT license covers De-ID's own source. The packaged Windows build also
bundles third-party components under their own licenses, including GPL ones
(the PyInstaller bootloader, which carries a linking exception, and
`pylibjpeg-libjpeg`), and the RSNA MIRC CTP pixel library. See
[THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md), which also ships next to
`De-ID.exe` in every release.

## Security

Found a security or privacy problem? See [SECURITY.md](SECURITY.md): report it
privately, and never attach patient data.
