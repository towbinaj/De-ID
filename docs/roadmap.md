# Future features

Ideas that are agreed in principle but not scheduled. Each note records the
design thinking so far, so the work can start from it.

## Back up and share the pseudonym index

**Problem.** The pseudonym index (`pseudonyms.sqlite3` in the data folder)
and the re-id crosswalks are the re-identification key. If they are lost,
later runs give returning patients new IDs, UIDs and date shifts, and
longitudinal consistency breaks. Each computer also keeps its own index, so
two coordinators de-identifying the same patient on different machines get
different pseudonyms.

**Why not a spreadsheet (Excel Online / SharePoint).** Sequential IDs need an
atomic "take the next number" step, which co-edited workbooks don't provide;
the index also maps every study / series / instance UID (often over Excel's
~1 million rows); and it would mean signing in to Microsoft 365 and sending
PHI over the network on every run, where the app now runs offline.

**Proposed design.**

1. **Automatic backup.** After each run, write a consistent snapshot of the
   index to a folder the user chooses (one approved for PHI: an
   institution-synced OneDrive folder or a network share), keep the last N,
   and offer *Restore from backup* in Settings. No new network access.
2. **Shared profile key.** Derive pseudonyms, UIDs and date shifts from the
   original value with a keyed hash (HMAC) and a per-profile secret key, so
   every computer holding the key produces the same values with no shared
   database. The key also regenerates every mapping (re-id for any known
   MRN). It must be protected like PHI: with it, guessed MRNs can be tested.
   - A keyed hash can't make *sequential* IDs (`TRIAL_0001`); IDs would look
     like `TRIAL_7F3K9Q`. Sequential IDs across machines need one register;
     for Q/R De-ID the master list's write-once `DeID` columns can be it.
   - Turning it on for an existing profile keeps every ID already assigned
     and uses the key only for new patients.

**Open question.** Must subject IDs stay sequential when several computers
assign them, or are hash-style IDs acceptable?
