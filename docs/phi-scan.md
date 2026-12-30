# PHI Scan: headers

**PHI Scan → Headers** checks a folder of studies that have *already* been
de-identified, whether by De-ID or by another tool, for PHI left in the
DICOM headers. It never changes the files. (Burned-in text is on the
[**Burned-in text**](pixel-phi-scan.md) tab.)

Every De-ID run already checks its own output against the originals (the
[PHI check after every run](de-identify.md#phi-check-after-every-run)). This
scan is for when the originals aren't there: a folder from another tool, or
one de-identified some time ago.

## How it decides

Without the originals, the scan can't know what a value *should* have been.
It learns what the folder's de-identified values look like and reports what
doesn't fit:

- **Naming patterns.** For Patient ID, Patient Name, Accession and Study ID
  it finds the shape most studies share (`TR_###`, `SUBJ-####`,
  `ANON-<random 10>`, a fixed `ANONYMIZED`). This works for any tool's
  scheme. A study whose value breaks its field's pattern needs review.
  On the **Naming patterns** tab, mark a pattern **Expected** if your
  de-identification produces it, or **Not expected** if those are real
  identifiers. Values that could be real are never assumed correct: names
  that differ in every study, or IDs that are only digits, stay *Not
  expected* until you confirm them. So does one value in nearly every study
  (`SYNTH001`, `DOE^JOHN`): that is a fixed replacement or one patient's
  studies, and only you can tell which. A single word with no digits, such
  as `ANONYMIZED`, is taken as a replacement. A pattern needs at least 5
  studies, with 80% sharing one shape.
- **UIDs.** UIDs are always present, so the scan judges them by their
  **root** (the issuer's prefix):
  - UIDs De-ID generated on this machine pass.
  - The roots de-identification tools commonly use (`2.25`,
    `1.2.826.0.1.3680043.8.498`) pass only in files that say *Patient
    Identity Removed = YES*. Ordinary software also mints original UIDs
    under these roots, so in unmarked files they show up as a pattern for
    you to confirm.
  - If most UIDs share one other root, it shows up as a pattern for you to
    confirm (your tool's root) or reject (the scanner's or the site's root,
    meaning the UIDs were never re-mapped).
  - A stray root in one study needs review.

  Tick **Skip UIDs** to leave them out of the check.
- **What De-ID knows.** Any identifier or UID that De-ID replaced on this
  machine (from the local pseudonym index) is a **leak** wherever it turns
  up. That is the only definite verdict, and skipping its tag never hides
  it.
- **Content.** The scan also flags:
  - person names outside the identifier fields;
  - text that looks like a phone number, SSN, date or long number in
    descriptions and comments;
  - text in private tags;
  - a real-looking birth date;
  - IDs that differ between files of one study.

  A real-looking birth date is reported because a real one is PHI; a
  blank or dummy date (`19000101`, `00010101` and the like) passes. A
  shifted or morphed date looks just as real, and the scan has no originals
  to tell them apart, so when you know a folder's dates are fine tick
  **Skip dates**: no date tag is reported for that scan (dates written
  inside descriptions and other text are still checked). It isn't
  remembered, so the next scan checks dates again.
- **The de-identification marker.** The status line counts how many files
  say *Patient Identity Removed = YES*, and warns when fewer than half do:
  most tools set it, so its absence suggests files that were never
  de-identified.

## Results

- **Studies:** one row per study, worst first: **Leak**, **Needs review** or
  **Pass**, with its first reason. Select a study to see each finding with
  its value, tag and file; **Skip selected tags** under it works as on By
  tag.
- **Naming patterns:** what was learned per field, how many studies fit it,
  and your verdict.
- **By tag:** every finding across the folder, with how many studies have
  it and which (the study's Patient ID, or its UID if it has none; "+N more"
  when several). Select tags you know are fine and press **Skip selected
  tags**. The skip list is remembered and applies to every scan (a leak
  is never hidden); **Clear skipped tags** empties it. **Export CSV…** saves the rows shown
  (after the filter box) with one line per study: result, tag, keyword,
  reason, Patient ID, Study UID, the tag's **value** and the file. It holds
  PHI, so you're asked first; it suggests the local `headerscan/` folder.

Long text in any of these tables runs past the edge: scroll sideways with
the bar under the table to read it.

Confirming a pattern, skipping a tag or ticking Skip UIDs / Skip dates
re-judges at once, without reading the folder again.

## Big folders

- **Speed.** *Finding* lists the folder (Quick also opens three files per
  folder); *Reading* opens each file once, reads the header and stops before
  the pixels. Files of a series repeat most of their header, so only values
  not seen before are decoded. Longer scans use several worker processes:
  one fewer than the processor cores, up to 8, and fewer when the computer is
  short of free memory. On a long scan up to 16 are tried, and kept only if
  the measured speed goes up (the progress line says how many are at once); files that are slow to open (a
  network share) are opened several at a time.
- Pause and Stop work as in the other run screens; a stopped scan shows
  partial results.
- A tag whose value is damaged is listed for review, and the scan goes on.
- **Quick** reads the first, middle and last file of each folder. A folder
  is usually one series, whose headers barely differ. Finding the files is
  quick too: only those three per folder are opened (every file in a
  folder that also holds non-DICOM files).
- The tables keep the first findings when there are very many, but the
  counts stay exact.

## Reports

Two CSVs are written to the local data folder's `headerscan/` folder:
`phiscan-<time>-overview.csv` (one row per study) and `-findings.csv` (every
finding with its value). They hold PHI, so they never go next to the scanned
files or into the log. Every report CSV is written to open cleanly in Excel:
tags such as `(0008,0018)`, IDs with leading zeros and other cells Excel
would turn into numbers are written as `="…"` (shown as the exact text), and
a value that starts with `=`, `+`, `-` or `@` gets a leading `'` so it is
never run as a formula. The log gets counts only. Re-judging rewrites the same
pair. **Open reports** shows the folder.

## Limits

This is a screen to help you decide, not a certificate that a folder is
clean. A value that fits the pattern but is real (for example, a site MRN
format that happens to look like your scheme) isn't caught unless De-ID
replaced it on this machine.
