# De-ID in Place (overwrites, resumable)

Formerly *De-ID on Disk*. De-identify the DICOM **tags** of an existing folder
**in place**: its files are **overwritten** with de-identified versions. Built
for folders of hundreds of thousands of images. Pick the folder and a De-ID
profile. To keep the originals unchanged, use
[De-ID a Copy](de-identify.md#de-id-a-copy) instead
([which one?](de-identify.md#which-one-do-i-use)), or tick **Keep a copy of
the originals**.

## How it works

1. De-ID indexes the folder from headers only.
2. It cleans **one study at a time**, holding one file in memory at a time.
3. Originals are replaced only after **every** file in a study has succeeded,
   so a study is never left half-cleaned. If any file fails, the whole study is
   **held for review** (left unchanged) and the run moves on.

Pixel steps (blanking / OCR) are never applied here; they need human review.
Drop / quarantine rules follow the profile. Files named after their
SOPInstanceUID are renamed when the profile remaps UIDs.

## The log and resuming

Each study is logged to `De-ID_ondisk_log.csv` **in that folder**, and
**Resume** picks up where a crash, stop or pause left off (an interrupted
commit is finished first). The log holds no original identifiers: completed
studies are listed by their new StudyInstanceUID, held studies by a one-way
hash. Held-study details and the re-id crosswalk stay in the local data folder.

**Fast resume:** the header index is saved on this computer (never in the data
folder, since folder and file names can carry PHI), linked to the folder by a
random run ID in its log, so resuming only lists the folder and reads headers
of new files. If the index is missing or no longer matches the folder, De-ID on
Disk re-reads the headers instead: slower, never wrong.

The index is **deleted automatically** when every study is complete. Anything
left (unfinished runs, held-study reports) is removed after **30 days** unused,
or now via **Settings → De-ID in Place local data → Clear…**.

## Profile lock

A folder is **locked to its profile**: continuing with another profile is
refused (use *Start fresh* to re-apply a different one). A run also warns
before resuming if its profile's rules changed since it started.

## Options

- **Keep a copy of the originals** in another folder.
- **Pause** (immediate and safe) or **Stop**.
- Retry held studies.
- Auto-pause to ask after *N* studies fail in a row.
