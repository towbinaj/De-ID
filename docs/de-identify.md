# De-identify, pseudonyms and the re-id crosswalk

## De-identify

The front door for local files. Drop files or a folder (or choose them),
read the plain-English preview, and press one button. The run uses the
**active profile**; **Edit rules** jumps to its recipe. Progress, per-folder
failures and **Retry failed…** are on the same screen.

## Keeping patients separate

Before a run, a header-only scan counts how many **distinct patients** the
files hold. If a setting would merge a mixed folder into one blank identity,
the preview warns and offers a one-click fix. The default profile keeps
patients separate out of the box, using per-patient pseudonyms.

## Checks before every run

De-identify, De-ID on Disk, Q/R De-ID and the Queue run the same pre-run
checks. They ask before going ahead when:

- a profile would not de-identify (Basic Profile off and no tag rules);
- several patients would be merged into one blank ID;
- the No change profile would copy original data (Q/R De-ID only).

A profile that can't be used is refused with the reason: the No change
profile anywhere but Q/R De-ID, or Q/R De-ID without a usable naming schema.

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
