# Q/R De-ID (master-list workflow)

Point Q/R De-ID at a CSV or Excel **master list** of accession numbers (MRN,
Subject ID and Study ID columns optional) and a source archive. For each row it:

1. **queries** the archive (C-FIND by accession; the row's MRN, when it has one,
   is checked on the answers);
2. **retrieves** the study into local staging, with C-GET (the default: the
   archive needs no route back to this machine) or C-MOVE (below);
3. **de-identifies** it with the chosen profile (tags only, no pixel steps);
4. writes it to the output folder, and optionally **sends** it (C-STORE) to a
   research archive, keeping the output copy;
5. writes the results back into the list.

Staged originals are deleted once a study is de-identified.

## The master list

- **Columns** — map them with the dropdowns (guessed from the header names).
- **No header row** — untick *First row is column headers* (it is unticked
  for you when row 1 looks like data). The columns are offered as *Column A,
  B, …*, every row is processed, and De-ID adds one header row at the top when
  it first writes results.
- **Leading zeros Excel dropped** (`0012345` → `12345`) — with *Ignore missing
  leading zeros* (on by default):
  - all-digit MRNs and accessions match whatever their width (6-digit,
    8-digit, or longer outside numbers);
  - the MRN is checked on the archive's answers rather than sent in the query;
  - an accession that isn't found exactly is retried as "ends with these
    digits", keeping only a zero-for-zero match (never `9912345` for `12345`;
    such rows are noted).

  Excel cells formatted to show zeros (e.g. `00000000`) are read as displayed.
  Study keys use the archive's accession, so fixing the zeros in the file later
  keeps the same IDs.

## Results written back

The new name, MRN and accession (the study key) are written into **new columns
at the end of the row**: `DeID Status`, `DeID New Name`, `DeID New MRN`,
`DeID New Accession`, `DeID Date`, `DeID Note`.

- Existing data is never overwritten.
- The list is backed up first (to the local data folder).
- Excel workbooks keep their other sheets.
- If the list is open in Excel when results are due, they are kept locally and
  written when you close it and Resume.

## How rows are matched

- An accession shared by **different patients** is flagged `ambiguous` and
  nothing is pulled. Add the MRN and run again.
- Several studies for one patient are all retrieved and flagged
  `done - review`.
- No match is `not found`.

## Running

- **Pause / Resume / Stop**.
- Studies in parallel: 2 by default, so one downloads while another is
  de-identified.
- Auto-pause after *N* failures in a row (5 by default).
- *Retry failed / not-found rows*.
- A later run only takes rows that aren't done, so you can **add new subjects
  to the list** and run again.

## C-GET or C-MOVE

Each saved destination has a **C-GET / C-MOVE** choice in Settings, used when
it is the source here. C-GET brings the study back over the same connection
and needs nothing set up on the archive. Many PACS only support **C-MOVE**:
the archive opens its own connection back to this computer and sends the
study there. For that:

1. Ask the archive's administrator to register the **receiver AE title**
   (Settings → Receiver, `DEID_SCP` by default) with this computer's address
   and the receiver **port** (11112 by default).
2. Set the source to **C-MOVE** in Settings → Destinations.
3. Allow the port through the Windows firewall if it asks on the first run.

The listener runs only while a Q/R De-ID run is going, on the address in
**C-MOVE listens on** (all networks by default, since the archive is another
machine), and accepts **only the studies the run asked for**; anything else
is refused. With **Allowed callers** set, only those AE titles (plus the
source's own) may connect. It shares the port with Receive & De-ID's
listener, so stop that first (or give it another port). An archive that
answers "move destination unknown" hasn't registered the AE title yet.

A **DICOMweb** source ([network](network.md#dicomweb-destinations)) needs
none of this: the lookups are QIDO-RS searches and each study comes back
over WADO-RS on the same HTTPS connection, so the C-GET / C-MOVE choice is
ignored. Matching, naming and write-back work the same.

## Plain bulk Q/R: the No change profile

Pick the built-in **No change (Q/R only)** profile to retrieve the listed
studies **exactly as the archive sends them**: no de-identification, no naming
schema, no object-type filters.

- Each object is copied byte-for-byte into the output folder (organized
  patient / study / series) and optionally sent on.
- The master list gets status, date and note only.
- The output keeps every original identifier, so **treat it as PHI**. De-ID
  asks you to confirm before it starts.
- The profile appears only in Q/R De-ID. It can't be made the active profile
  or used by De-ID a Copy, De-ID in Place, Receive & De-ID or Test on a sample, and it
  is recreated at launch if deleted.

## Naming schema

Set per profile with *Naming schema…*.

- **Templates** such as `{TRIAL_NAME}_{TRIAL_NUMBER}_{SUBJECT_ID}` for the MRN
  and `{TRIAL_NAME}_{SUBJECT_ID}_{STUDY_ID}` for the accession. The patient
  name is the new MRN or its own template.
- **Subject IDs** are sequential or taken from a list column.
- **Study IDs** are sequential per subject, sequential across all studies, or
  from a column.
- **Digits** zero-pads `{SUBJECT_ID}` / `{STUDY_ID}` to a minimum width; a
  larger number simply grows.
- **Patient linkage** can be kept (all of a patient's studies share one MRN)
  or broken (each study gets a new MRN).
- IDs are remembered in the local pseudonym index, so numbering continues
  across runs and a patient keeps one Subject ID (a conflicting value in the
  list is flagged, not applied).
- The schema warns when a value would exceed DICOM's limits (16 characters for
  an accession).
- In *Day 0* date mode, day 0 is each patient's first study processed.
