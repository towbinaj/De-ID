# Burned-in text: Pixel De-ID, OCR and PHI Scan → Burned-in text

Some PHI is not in the DICOM header at all but **burned into the pixels**:
scanner overlays, screen captures, scanned documents, electronic face sheets.
Tag de-identification cannot touch it. To clean the images and nothing else,
use [**Pixel De-ID**](#pixel-de-id). As part of a wider de-id, there are three
tools, used together:

1. a **known-region pass** that blanks fixed rectangles for known devices;
2. **OCR redaction** during a de-id run;
3. **PHI Scan → Burned-in text** (the Pixel PHI Scan), a QA view to check a
   folder and fix what is found. Its **Headers** tab checks the DICOM headers
   of a de-identified folder: see [PHI Scan: headers](phi-scan.md).

## Pixel De-ID

**Run → Pixel De-ID** is the standalone tool: images in, blacked-out copies
out. It uses no profile and **does not de-identify the DICOM headers**; run the
output through [De-ID a Copy](de-identify.md) for that.

1. **Choose** DICOM files, JPEG / PNG images, or a folder of them.
2. **Black out** one of:
   - **PHI found**: text that [counts as PHI](#what-counts-as-phi); other
     name-like text ([suspects](#suspects)) is listed for you to decide;
   - **All text**: everything OCR reads, scan settings included (on
     CT / MR it may also take image texture it misreads as text);
   - **Only boxes I draw**: no text search, no OCR engine needed.

   **+ known device regions** adds the [known-region pass](#known-region-pass)
   to any of them.
3. Press **Find text** (or **Load images**). Nothing is written yet. The list
   shows each study's findings; mark suspects **OK** (stays visible) or **PHI**
   (blacked out). [**Edit redactions…**](#edit-redactions) works on every
   series, also where no text was found: draw boxes, copy them to the rest of
   the series, keep a finding visible, or exclude an image.
4. Press **Write output**. If suspects are still undecided it asks what to do
   with them.

The output goes to `<input folder>_pixel-deid` unless you choose another
folder, with the same layout and file names. It is the complete set: images
with nothing to black out are copied unchanged (clear **Include unchanged
images** to leave them out). You can keep editing and write again: each write
starts from the originals, so a box you removed is really gone.

**Files it could not check are listed and never written**: damaged files,
pixels it can't decode, files on which OCR failed, and embedded documents
(PDF). DICOM objects without an image (e.g. structured reports) are copied
unchanged, and other files in the folder are left out.

Good to know:

- UIDs stay the same. The embedded thumbnail (Icon Image) of a blacked-out
  image is removed, because it would still show the text.
- On a multi-frame object OCR reads the first frame, and boxes apply to every
  frame.
- The findings report (PHI) is kept in the local data folder, as for the
  [scan](#reports).

## Known-region pass

An optional first pass in the style of CTP's `DicomPixelAnonymizer`. It blanks
fixed rectangles for known devices (CT dose reports, modality banners) using a
**bundled MIRC CTP library**, or your own CTP pixel script, deterministically
and without OCR. OCR then catches the rest. Results label what was **blanked by
rule** vs **by OCR**. Turn it on per profile (Profiles → Rules) for batch de-id, or in
the Pixel PHI Scan.

## OCR redaction

OCR uses the **Tesseract** engine, run as a subprocess. Official releases
bundle it ([where it looks](install.md#ocr-engine-tesseract)). If no engine
is found, a run whose profile has OCR on warns before it starts (burned-in
text would not be removed), and this scan offers only known-region blanking.
Two modes:

- **All text** — redact every piece of detected text.
- **PHI-only** — compare the OCR'd text to the study's **own metadata** (name,
  MRN, accession, dates) and redact only what matches, so legitimate scan
  parameters are kept.

## Pixel PHI Scan (PHI Scan → Burned-in text)

A read-only QA pass over a folder. It reports burned-in PHI per **study →
series → instance**, each with a status: **pass**, **corrected** or **needs
review**. It can redact the PHI it found into **corrected copies**; the
originals are never changed.

### What counts as PHI

- **Header matches** — text that matches the study's own name, MRN,
  accession or dates. Matching tolerates how overlays print values: unpadded
  dates, a one-letter OCR slip in a 5+ letter name, a faint read.
- **Labelled values** — text right after a PHI label (**MRN**, **DOB**,
  **Name**, **ID**, **Acc**…), even when the header no longer holds it.
- **PHI-shaped text** — full or partial dates (1/1/1900, 3/14, 03/1990,
  Mar 14), phone numbers, SSNs and numbers of 6 or more digits.
- **Face-sheet fields** — on electronic face sheets (patient / worklist
  screens), when a PHI field label is read ("Last / Family Name", "Patient
  ID", "Date of Birth", "Accession #", "Referring Physician", "Comments", …,
  also when OCR runs a label together, e.g. "FirstName"), the **input box
  beside it** (a solid block of a different shade) is blanked whole. A value
  too faint for OCR is still removed, and a split MM / DD / YYYY date counts as
  one field.

### Suspects

Name-like text that is **not** in the metadata is flagged as a **suspect** for a
person to decide on:

- a name-like suspect needs a confident read (≥ 60%), except on full-page
  documents;
- decimals ("1.2") and common on-screen labels ("Gain", "Healthcare") are not
  flagged;
- on **CT / MR / PET / NM**, a suspect must sit on overlay-bright pixels
  (scanner annotations are drawn at full brightness), so anatomy texture that
  OCR misreads as short words is not flagged, and the faint-text passes meant
  for face sheets are skipped.

### Reviewing and fixing

- **Redact PHI** blacks out, into corrected copies: matched PHI not yet
  redacted, suspects you marked PHI, and boxes you drew.
- **All OK** clears a series' suspects in one click.
- The results list is collapsible: studies that need review open
  automatically (the first few), the rest expand on click, so large reports
  stay responsive.
- Files are scanned in parallel: one fewer than the processor cores, up to
  12, and fewer when free memory is short or the images are very large.

### Edit redactions…

Each series has **Edit redactions…**, a manual fallback for burned-in PHI too
faint for OCR to read (e.g. gray-on-gray face sheets). In it you can **draw
redaction boxes**, blank a **whole image**, or **exclude an object**.

- The window can be resized; the image grows with it.
- Every image of the series is shown: ◀ / ▶ or the arrow keys (PgUp / PgDn
  jump 10), drag the slider, or type a number in **Go to image**. OCR finds
  are outlined.
- **Copy boxes to images** repeats one image's boxes on all same-size images
  or a list such as `1-20, 25` (**Clear image** undoes one). Click a box first
  to copy (or **Delete box**) just that one.
- Click a green / yellow OCR outline to select it: **Ignore finding** (or
  Delete) keeps that region from being redacted (a suspect is marked OK);
  clicking again restores it, and Copy puts its region on other images.
- Once an image has a corrected copy, the editor shows that copy, so
  redactions already applied appear black.
- A **Series** menu switches to the study's other series without closing;
  edits on every series are saved together.

### Reports

Overview and per-finding CSV reports
(`PixelPHIScan_<time>_overview.csv` / `_findings.csv`) are written to the
local data folder (`pixelscan/`), never next to the scanned images. They list
the burned-in text found, which is PHI.

## Limits

OCR is best-effort. Always check output before sharing; the Pixel PHI Scan is
there to help you check, not to certify a folder clean.
