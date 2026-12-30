# De-ID

A standalone DICOM de-identification app for Windows, built for *frequent*
de-id work. It reuses the DICOM Toolkit's de-identification engine (PS3.15
Basic Confidentiality Profile, consistent UID remapping, age-preserving date
shifting, crosswalk morphing, pixel blanking) and organizes it around saved,
re-runnable **profiles** instead of one dense form. It runs fully offline.

## Download

Get the latest `De-ID-vX.Y.Z.zip` from
[**Releases**](https://github.com/towbinaj/De-ID/releases), unzip it and run
`De-ID.exe`; no install (the viewer and the OCR engine are included). It
updates itself, repairs missing components, and keeps your settings and
pseudonyms. Coming from v0.2.0 or earlier? Install v0.3.0 by hand once.
→ [docs/install.md](docs/install.md)

## What it does

The left rail groups the screens by task (click a header to collapse it):

| Group | Screen | What it's for | Guide |
|---|---|---|---|
| Prepare | **Profiles** | Define a recipe once: tag rules, dates, object types, pixel / OCR, pseudonyms, source, destination. Edit it on the **Rules** tab and check it on real files on **Test on a sample**. | [rules](docs/rules.md) |
| Run | **De-ID a Copy** | Drop files, a folder or ZIP files, read the preview, press one button. Writes a de-identified **copy**; your originals are not changed; optionally sends it to a destination. Warns before merging different patients into one ID. | [de-identify](docs/de-identify.md) |
| | **De-ID in Place** | **Overwrites** the files of a huge folder with de-identified versions, study by study, with crash-safe resume. Tags only. | [deid-on-disk](docs/deid-on-disk.md) |
| | **Pixel De-ID** | Black out text burned into the images, and nothing else: found by OCR, by known-device rules, or in boxes you draw. Review it, then write a complete set of **copies**. | [pixel-phi-scan](docs/pixel-phi-scan.md#pixel-de-id) |
| | **Q/R De-ID** | Work through a CSV / Excel master list: query, retrieve (C-GET or C-MOVE), de-identify, optionally send, and write the new IDs back. The **No change** profile does a plain bulk retrieve. | [qr-deid](docs/qr-deid.md) |
| | **Receive & De-ID** | A DICOM listener (C-STORE) and / or watch folder that runs continuously: everything sent to it is de-identified, saved, and optionally forwarded to a research PACS / VNA. | [network](docs/network.md#receive--de-id) |
| Check | **PHI Scan** | **Headers:** check a folder de-identified by any tool. It learns the folder's naming scheme and UID root, then flags studies that break them, plus names, dates and IDs left in text; see findings by study or by tag, and export them (with values) to CSV. **Burned-in text:** find PHI in the pixels and redact it into corrected copies. | [phi-scan](docs/phi-scan.md), [pixel-phi-scan](docs/pixel-phi-scan.md) |
| | **Viewer**, **Tag Lister**, **Tag Compare** | View studies in the bundled OHIF viewer; list or diff headers with PHI flags. | [tools](docs/tools.md) |
| Data | **Pseudonyms** | The local index that keeps each patient's pseudonym stable across runs; search and export it. | [de-identify](docs/de-identify.md#pseudonyms) |
| Config | **Settings**, **Echo All** | AE title, receiver, destinations (DICOM with TLS checks, or DICOMweb over HTTPS with sign-in), import from the DICOM Toolkit; test every destination. | [network](docs/network.md) |

The window fits itself to your screen: text size follows the window (Settings →
Text size → Auto, or pick a fixed size), and in a narrow window the rail folds
into a **☰** button. Click a pane's title to minimize it, or drag the divider
between two panes to resize them; the app remembers both.

Also: a **command line** (`De-ID-cli.exe run --profile … --input … --output …`)
for Task Scheduler and scripts ([command-line](docs/command-line.md)),
date shifting (fixed DOB, day 0, random shift, reduced precision,
dummy date),
object types and custom object rules, a re-identification crosswalk CSV per
run, CTP script import / export, and an optional structural sanitize for
untrusted sources.

## Privacy and security

- **Everything identifying stays local**, in a per-user data folder outside
  the program folder: the pseudonym index, re-id crosswalks, scan reports,
  quarantined originals, Q/R staging, destinations and settings. None of it
  goes into the de-identified output or the log.
- **Checks before every run** warn when a profile would not de-identify or
  would merge patients, and refuse one that can't be used there, before
  anything is written.
- **A PHI check after every run** compares each written file with its own
  original and flags any original identity left in the headers. Values the
  profile was asked to write (morph, pseudonyms, naming schema) don't
  count. → [docs/de-identify.md](docs/de-identify.md#phi-check-after-every-run)
- **Nothing else leaves the machine** apart from DICOM traffic to the
  destinations you set up, a read-only update check to GitHub, and a bug
  report you choose to send (PHI-scrubbed first).
- **De-ID is a tool, not a guarantee.** The Basic Profile covers standard
  attributes only; burned-in text and unusual private tags need the OCR,
  object-type and pixel-scan features, and OCR is best-effort. Always check
  output before sharing; the PHI Scan is there to help.

Found a security or privacy problem? See [SECURITY.md](SECURITY.md) and
report it privately; never attach patient data.

## Develop

Run from source, test and build: [docs/develop.md](docs/develop.md). Planned
features: [docs/roadmap.md](docs/roadmap.md).

## License

[MIT](LICENSE) for De-ID's own source. The packaged build also bundles
third-party components under their own licenses, including GPL ones; see
[THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md), which ships next to
`De-ID.exe` in every release.
