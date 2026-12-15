# Command line and scheduled runs

`De-ID-cli.exe`, next to `De-ID.exe` in the program folder, runs a saved
profile without the window. It does what **De-ID a Copy** does, with the
same engine, pre-run checks, PHI check, pseudonym index, crosswalk,
quarantine and optional send. Use it from scripts or Windows **Task
Scheduler**. It is a console program, so its output shows and the caller
waits for it to finish.

```bat
De-ID-cli.exe run --profile "Trial A" --input D:\drop --output E:\deid
```

| Option | |
|---|---|
| `--profile NAME` | Saved profile (default: the active one). `De-ID-cli.exe profiles` lists them. |
| `--input PATH` | A file, folder or `.zip`; repeat for more. ZIPs are read in place. |
| `--output DIR` | Output folder (default: the profile's, else the data folder's `output`). |
| `--send DESTINATION` | Then C-STORE the output to a saved destination (`De-ID-cli.exe destinations`). |
| `--skip-done` | Skip input files this profile already processed (same path, size and time). Use it when the task re-runs on a drop folder; failed files are tried again. |
| `--report FILE` | Write a JSON summary: counts, exit code, output and crosswalk paths. |
| `--accept-warnings` | Run even when a pre-run check would ask (patients merging, OCR engine missing, de-identification off). Refusals still stop the run. |
| `--send-despite-leaks` | Send even if the PHI check flagged possible leaks. |

## It never asks

Anything the window would ask you about stops the command line instead, so
a scheduled run can't do something you didn't decide on:

| Exit code | Meaning |
|---|---|
| 0 | Done (or nothing new with `--skip-done`). |
| 1 | Finished, but some files failed to de-identify or send. |
| 2 | Not started: bad arguments, unknown profile / destination, no DICOM found, or a pre-run check that needs a decision. |
| 3 | The PHI check flagged possible leaks. The output is written, but it is **not sent** unless `--send-despite-leaks`. Review it in the data folder's `phicheck/` report. |

## Task Scheduler

Create a task. On **Actions**, use **Start a program** with:

- Program: `C:\...\De-ID\De-ID-cli.exe`
- Arguments: `run --profile "Trial A" --input D:\drop --output E:\deid --skip-done --report E:\deid\last-run.json`

Run it as the same Windows user who set De-ID up. The profiles, pseudonym
index and destinations live in that user's data folder
(`%LOCALAPPDATA%\De-ID`). The task's *Last Run Result* shows the exit code.

## What it writes

- **Console, the log and `--report`:** counts and the paths you chose only,
  never tag values or input file names.
- **Local data folder:** the crosswalk, PHI check report and quarantine,
  exactly as for a run from the window. The `--skip-done` list (`cli/`)
  holds one-way hashes, not paths.

Only De-ID a Copy runs this way for now. Q/R De-ID and De-ID in Place need
the window.
