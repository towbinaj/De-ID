# Tools: Viewer, Tag Lister, Tag Compare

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
its de-identified copy. Either side can be a saved Tag Lister CSV. **⚑ Flag
PHI** works as in Tag Lister: it adds a PHI column, colours the rows by
category and shows only the types ticked, so with **Only differences** off
you can see which identifying tags came through unchanged.

Tag values stay on screen and in the CSVs you choose to save; they are never
written to the log. (The Toolkit's IOD conformance check and DICOMDIR builder
are not included.)

## Result tables

Every results list uses one sortable table, matching the DICOM Toolkit: Tag
Lister and Tag Compare, Test on a sample's tags, Q/R De-ID's row results, the
Viewer's studies, Echo All's destinations and the Pseudonyms crosswalk.

- Click a column header to sort (numbers numerically, the rest
  alphabetically); click again to reverse, a third time for the original
  order.
- Rows are colour-coded where it helps: VR status or PHI category (Tag
  Lister), diff status (Tag Compare), residual PHI / review (Test on a sample),
  result status (Q/R De-ID), OK / FAIL (Echo All).
- The tables follow Light / Dark appearance and the text size.
- Tables with a bar underneath (Tag Lister, Tag Compare, Test on a sample,
  PHI Scan, the PHI check details) widen each column to its longest text;
  scroll sideways to read text that runs past the edge.
