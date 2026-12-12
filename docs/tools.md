# Tools: Viewer, Tag Lister, Tag Compare, Profile Builder

## Viewer

Drop an image, a series, a study or any folder (or use **Open folder…** /
**Open files…**) to view it in the bundled [OHIF](https://ohif.org/) viewer:
window / level, measurements, MPR, multi-series layouts.

- A single study opens straight away.
- When a drop holds several, **When several studies are dropped** chooses:
  - *Pick from list* (the default) lists them so you can select one or more
    (Ctrl / Shift-click) and click **Open selected**, or double-click one;
  - *Open all studies* opens them together.

  The choice is remembered, and the list stays for re-opening all of them or a
  selection.
- OHIF runs in your browser but is served by the app from `127.0.0.1` only,
  with each file behind a random token. Nothing leaves the computer and no PACS
  is needed.

## Tag Lister and Tag Compare

Ported from the DICOM Toolkit.

**Tag Lister** inspects one header: drop a file, or a folder and step through
it with ◀ ▶. Filter by text, tag class and VR validity. **⚑ Flag PHI** marks
direct identifiers, dates and UIDs, and review-worthy tags (PS3.15-based).
Export a header to CSV.

**Tag Compare** diffs two images, series or studies, e.g. an original against
its de-identified copy. Either side can be a saved Tag Lister CSV.

Tag values stay on screen and in the CSVs you choose to save; they are never
written to the log. (The Toolkit's IOD conformance check and DICOMDIR builder
are not included.)

## Profile Builder

Build or check a De-ID profile's tag rules on a real data sample.

1. Drop an image, a series, a study or any folder onto the drop zone, or use
   **Folder…** / **Files…** (up to 500 files are sampled, spread across its
   series).
2. Pick a baseline profile. The real engine runs on in-memory copies, and every
   tag shows:
   - its value **before and after**, side by side;
   - the action that applies;
   - **residual PHI**: ⛔ an identifier that survives, or free text carrying
     the patient's name / ID; ⚠ real dates, un-remapped UIDs, kept private
     tags or free text to review.
3. Select tags and set **Keep / Remove / Blank / Replace / Pseudonymize /
   Morph** (morph = look up values in a crosswalk CSV by the key tag's original
   value). The preview updates.
4. Save as a **new profile**, or back into the baseline (with a warning).

Rules → **Open in Profile Builder** evaluates the profile you are editing.

Previews write nothing, use a throwaway pseudonym index (numbering is
preview-only) and log no values. Per-tag rules apply wherever the tag occurs,
including inside sequences. Private tags can be kept individually, or **Strip
ALL private tags** overrides those Keeps.

## Result tables

Every results list uses one sortable table, matching the DICOM Toolkit: Tag
Lister and Tag Compare, Profile Builder's tags, Q/R De-ID's row results, the
Viewer's studies, Echo All's destinations and the Pseudonyms crosswalk.

- Click a column header to sort (numbers numerically, the rest
  alphabetically); click again to reverse, a third time for the original
  order.
- Rows are colour-coded where it helps: VR status or PHI category (Tag
  Lister), diff status (Tag Compare), residual PHI / review (Profile Builder),
  result status (Q/R De-ID), OK / FAIL (Echo All).
- The tables follow Light / Dark appearance and the text size.
