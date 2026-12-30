# De-ID a Copy, pseudonyms and the re-id crosswalk

## De-ID a Copy

Formerly *De-identify*. The front door for local files: it writes a
de-identified **copy** to an output folder and never changes your originals. Drop files or a folder (or choose them),
read the plain-English preview, and press one button. The run uses the
**active profile**; **Edit rules** jumps to its recipe. Progress, per-folder
failures and **Retry failed…** are on the same screen. The failures pane opens by
itself when a file fails; steps 1 and 2 minimize to make room (click a title to
bring it back).

**ZIP files** work too: drop or add a `.zip` (or a folder holding some) and
the DICOM inside is read straight from the archive. Nothing is unpacked to
disk, so no second copy of the originals is left behind. Encrypted entries,
nested ZIPs, entries over 2 GB and entries with unsafe names (such as
`../`) are skipped, and the log says how many. While a run reads a ZIP the
app holds it open; it is released when the run (or the preview) finishes.

Output is laid out as patient / study / series / one file per object, named
by its new SOP Instance UID. If two objects in a run share a SOP Instance UID
(a broken or merged source), both are kept: the second as `<uid>_2.dcm`, and
the run's summary says how many.

### Then send to a destination

Tick **Then send to** and pick a saved destination (Settings → Destinations)
to C-STORE (or, for a DICOMweb destination, STOW-RS) the run's de-identified files there once it finishes; the copy
stays in the output folder. Only this run's written files go: dropped and
quarantined objects never do. If the PHI check flagged possible leaks you're
asked first, so you can review before anything leaves the machine. A bar
shows the send; **Cancel** stops it after the current file, and **Send again**
retries whatever failed or wasn't sent. The tick and the destination are
remembered.

## Which one do I use?

Both use the same De-ID profile and rules; they differ in what happens to
your files.

| | **De-ID a Copy** | [**De-ID in Place**](deid-on-disk.md) |
|---|---|---|
| Your originals | Not changed; a de-identified copy goes to an output folder | **Overwritten** (optionally copied elsewhere first) |
| Folder layout | Rebuilt as patient / study / series, files named by new UID | Kept; only UID-named files are renamed |
| Built for | Everyday batches | Very large folders, one study at a time |
| Failures | Per file, with **Retry failed…** | A study is replaced only when every file succeeds, else held unchanged |
| Stop / crash | Run again | Pause, Stop, **Resume** where it left off |
| Pixel steps (blanking, OCR) | Applied if the profile has them | Never (tags only) |

Use **De-ID a Copy** to produce data to share while keeping the originals.
Use **De-ID in Place** when a folder is too big to copy, or should simply
become de-identified where it lives, and needs no burned-in text removed.

## Keeping patients separate

Before a run, a header-only scan counts how many **distinct patients** the
files hold. If a setting would merge a mixed folder into one blank identity,
the preview warns and offers a one-click fix. The default profile keeps
patients separate out of the box, using per-patient pseudonyms.

## Checks before every run

De-ID a Copy, De-ID in Place, Q/R De-ID and Receive & De-ID run the same pre-run
checks. They ask before going ahead when:

- a profile would not de-identify (Basic Profile off and no tag rules);
- several patients would be merged into one blank ID;
- the No change profile would copy original data (Q/R De-ID only).

A profile that can't be used is refused with the reason: the No change
profile anywhere but Q/R De-ID, or Q/R De-ID without a usable naming schema.

## PHI check after every run

De-ID a Copy, De-ID in Place, Q/R De-ID and Receive & De-ID check every file they
write against **its own original**, read in the same pass just before it
was changed. The result shows under the run: **✓ PHI check passed**, or how
many files have leaks or need review, with **PHI check details…**.

It knows what the profile was asked to do, so these are **not** reported:

- morphed, pseudonymized or replaced values, and naming-schema IDs, even
  when they share a word with the patient's real data (a trial named after
  the patient's surname);
- re-mapped UIDs, dates kept on purpose (date mode *Keep*) or rounded, and
  UIDs left alone when the Basic Profile is off.

It reports:

- **Leak**: an identifier left unchanged where the profile should have
  changed it, or the original name, patient ID, accession or other ID found
  anywhere else: descriptions, free text, private tags, inside sequences;
- **Review**: an original UID or a real date that survived, an unchanged
  private tag or free-text field;
- **Kept by your rule**: tags you set to *Keep*, listed so you can confirm
  them. A kept tag that contains the patient's name or an ID is still a
  leak.

The details window lists findings by tag and file by file, with the
surviving value. Those values are PHI: they stay on screen and in a CSV
report in the local data folder's `phicheck/` folder, never in the output
or the log (the log gets counts). De-ID in Place records a study only once it
is committed; a Q/R study only once it is published. The check covers the
headers; text burned into the pixels is the job of
[PHI Scan → Burned-in text](pixel-phi-scan.md). To check a folder without its
originals (another tool's output, say), use
[PHI Scan → Headers](phi-scan.md).

## Pseudonyms

With **Assign stable pseudonyms to identifier tags** on (Profiles → Rules),
the same original value always gets the same pseudonym, across runs and
days, from a persistent local index. Modes:

- **Sequential**, such as `ID-000001`;
- **Salted hash**;
- **Custom (trial) scheme**, such as `TRIAL_0001`, with a configurable number
  of leading zeros. Patients and accessions are numbered independently.

The **Pseudonyms** screen (Data group) lists the active profile's index:
search by original value or pseudonym, **Export crosswalk CSV…**, or
**Clear index**. The index holds original identifiers, so it is PHI: it is
shown on screen only, never written to the log, and leaves the machine only
in an export you choose.

## Re-identification crosswalk

After a run, a CSV maps each study back to its original patient and
accession, one row per study. It is written to the local `crosswalks/`
folder in the data folder ([where that is](install.md#where-your-data-lives)),
never into the de-identified output that gets shared.
