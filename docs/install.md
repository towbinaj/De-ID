# Install and update

## Download

Get the latest `De-ID-vX.Y.Z.zip` from the
[Releases](https://github.com/towbinaj/De-ID/releases) page, unzip it and run
`De-ID.exe`. There is nothing to install. (`De-ID-cli.exe` beside it is the
same program for scripts and Task Scheduler: see
[command-line](command-line.md).) Each release also has a `.sha256`
file you can use to verify the zip.

Everything ships in that folder, including the **OHIF viewer** and the
**Tesseract OCR engine** that reads burned-in text, so OCR works without
installing anything or needing admin rights.

## Automatic updates

At launch, De-ID checks the Releases page for a newer version. This is a
read-only HTTPS request to GitHub; nothing about your machine, settings or
data is sent. When a newer version exists, an **Update** button appears in
the status bar (or use Settings → *Check for updates*). De-ID then downloads
it, verifies its checksum, installs it and restarts. If you are offline or
behind a firewall, the check is skipped silently. An update is only installed
if it comes from this project's GitHub releases **and** its published
checksum matches.

## Repair components

The same check also confirms the program folder still holds its bundled
components (the OHIF viewer and the OCR engine). If one has gone missing
after install, for example quarantined by antivirus, a **⚠ Repair
components** button appears in the status bar. It reinstalls the current
official release the same verified way and keeps your data. It is only
offered when there is no newer version, since an update restores them too.

## OCR engine (Tesseract)

OCR redaction and **PHI Scan → Burned-in text** use the bundled Tesseract
(`_internal\assets\tesseract`). If that copy is missing, De-ID also accepts a
Tesseract installed on the computer (on `PATH` or in `C:\Program
Files\Tesseract-OCR`), or the full path to a `tesseract.exe` in the
`DEID_TESSERACT` environment variable. If none is found, any run whose profile
has OCR redaction on **warns before it starts**, because burned-in text would
not be removed. Tag de-identification and known-region blanking never need
OCR.

## Where your data lives

Settings, destinations, profiles, the pseudonym index, re-id crosswalks,
quarantined originals and reports are kept in a per-user folder,
`%LOCALAPPDATA%\De-ID`, outside the program folder, so updates never touch
them. When run from source, De-ID uses a portable `De-ID-data/` folder in the
project instead. The `DEID_DATA` environment variable overrides the location.

## Upgrading from v0.2.0 or earlier (one time)

Self-update arrived in **v0.3.0**, so older installs can't fetch it on their
own: download v0.3.0 from the Releases page once by hand. The first time
v0.3.0 runs, it copies an older `De-ID-data` folder sitting next to the exe
into `%LOCALAPPDATA%\De-ID`. If your old data was somewhere else, use
**Settings → Import file…** to bring your destinations back (CSV or JSON).
From then on, every version updates itself and keeps your data.
