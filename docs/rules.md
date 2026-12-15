# Profiles: rules, dates, object types and testing on a sample

A **profile** bundles tag rules, dates, object types, pixel / OCR settings,
pseudonym policy, source and destination.

Everything about profiles is on one **Profiles** screen. Pick a profile at the
top (it becomes the active profile; **New / Duplicate / Rename / Delete /
Import / Export** are next to it), then:

- edit its recipe on the **Rules** tab;
- check it on real files on the **Test on a sample** tab (see
  [below](#test-on-a-sample)).

Switching profiles with unsaved edits asks whether to save them. On the
De-ID a Copy screen, **Edit rules** jumps straight to the active profile's
Rules tab.

## Dates

Profiles → Rules → *Dates* chooses how dates are hidden:

- **Fixed date of birth for all patients** — 01/01/1900 by default,
  01/01/2000, or a custom date. Every other date moves with it, so age and
  intervals stay exact.
- **Day 0 = each patient's first study** — 01/01/2000 by default. Later
  studies keep their real gap, remembered per patient across runs when
  pseudonyms are on.
- **Random shift per patient** — ±30 / 90 / 365 days or custom, optionally in
  whole weeks to keep the weekday.
- **Reduce precision** — year or month.
- **Keep**.
- **Replace with a dummy date** — every date becomes `00010101` and every time
  00:00:00. Valid DICOM, but ages and intervals are lost.

Shifting covers **every** date and date-time element, including ones nested in
sequences. Independently:

- ages **over 89 are capped at 90** (HIPAA Safe Harbor; on by default);
- Patient Age is recalculated;
- times of day can be set to 00:00:00.

Existing profiles pick these up in Rules (they open with the defaults above).

## Object types

Keep, delete or quarantine whole objects by type:

1. dose reports
2. face sheets
3. scanned documents
4. **photos & video**
5. objects with **burned-in annotation flagged**
6. key objects (KO)
7. presentation states (PR)
8. structured reports (SR)
9. secondary captures (SC)

These routinely carry PHI that tag de-identification can't clean, so **every
type is deleted by default** and keeping one is a deliberate choice per
profile. The exception is burned-in annotation, which defaults to
**quarantine** (kept out of the output, originals set aside for review),
because nearly every ultrasound image is flagged.

Types are recognized by:

- SOP class (dose SR, encapsulated PDF / CDA, VL photographic and video, KO,
  PR, SR, SC);
- Modality (DOC, XC external-camera photos);
- the Burned In Annotation = YES flag;
- editable keyword lists matched against the series description of
  **secondary** objects only (screen saves, SC, documents). So a dose screen
  saved as an SC follows the dose setting, and an ordinary CT series named "low
  dose" is untouched.

Each object belongs to one type, checked in the order listed (e.g. a flagged SC
counts as burned-in, a flagged dose screen as a dose report). This applies to
every run path: De-ID a Copy, De-ID in Place, Q/R De-ID and Receive & De-ID.

## Custom object rules

For anything the types don't cover, **custom object rules** delete or
quarantine objects whose tag matches a condition:

- any tag; equals / contains / regex / in / exists;
- per object, or for the **whole series**;
- common rules ready to add: localizer / scout series, Modality OT, series
  description contains….

Custom rules are checked before the types.

## Test on a sample

The second tab of the Profiles screen (formerly Profile Builder): build or
check the selected profile's tag rules on a real data sample.

1. Drop an image, a series, a study or any folder onto the drop zone, or use
   **Folder…** / **Files…** (up to 500 files are sampled, spread across its
   series).
2. The real engine runs the selected profile on in-memory copies, and every
   tag shows:
   - its value **before and after**, side by side;
   - the action that applies;
   - **residual PHI**: ⛔ an identifier that survives, or free text carrying
     the patient's name / ID; ⚠ real dates, un-remapped UIDs, kept private
     tags or free text to review.
3. Select tags and set **Keep / Remove / Blank / Replace / Replace if
   present / Pseudonymize / Morph** (morph = look up values in a crosswalk
   CSV by the key tag's original value). The preview updates.
4. Your changes are **only a preview** until you save. The bar at the bottom
   counts them; **Review changes…** lists each one (what the profile does
   now, what it will do after saving). Then:
   - **Save updated profile** writes them into the selected profile (every
     future run using it changes, so it asks first);
   - **Save as new profile…** saves a copy with your changes under a new
     name and selects it; the original profile is unchanged;
   - **Discard** drops them.

   Switching to another profile with unsaved changes asks first.
5. **Clear sample** forgets the loaded files (they are only held in memory).
   Your unsaved changes are per tag, not per sample, so they stay; so does
   loading a different sample.

**Test on a sample ▸** on the Rules tab saves (or discards) unsaved rule edits
first.

### Tags that only some studies have

A rule is about a **tag**, not a sample: it applies wherever that tag
occurs, including inside sequences, in every file a run processes. So a rule
for, say, *Radiopharmaceutical* (inside the Radiopharmaceutical Information
Sequence) acts on PET studies that have it and does nothing to a CT that
doesn't:

- **Keep, Remove, Blank, Pseudonymize, Morph:** files without the tag are
  left as they are.
- **Replace:** sets the value in every file, so it **adds** the tag to files
  that didn't have it.
- **Replace if present:** sets the value only in files that already have the
  tag; it never adds it. Use it when the tag must not appear where it wasn't
  (for example a PET-only field in a mixed PET / CT run).

The **In files** column shows how many sample files have the tag before and
after (`1/2`, or `1→2/2` when Replace adds it), and the result shows each
outcome when files differ (*changed in 1, added in 1*). A rule (or an unsaved
change) on a tag the current sample doesn't contain stays listed, marked
*Not in sample*, because it is still part of the profile; the
**Explicit actions** filter shows all of the profile's rules this way.

Previews write nothing, use a throwaway pseudonym index (numbering is
preview-only) and log no values. Private tags can be kept individually, or
**Strip ALL private tags** overrides those Keeps.

## Structural sanitize

An optional pass per profile, for data from untrusted sources. It is separate
from PHI de-id and strips the non-clinical binary elements a DICOM object can
use to smuggle a payload into a downstream PACS / VNA / viewer:

- **Icon Image Sequence**;
- **overlay** and **curve** planes;
- **encapsulated document** streams (PDF / CDA / STL / …).

It also flags a non-zero 128-byte **preamble** (the PE/DICOM polyglot,
CVE-2019-11687); the preamble is zeroed on every written object regardless.

It does **not** sanitize primary pixel data: a crafted JPEG / JPEG 2000 / RLE
bitstream is only neutralized by transcoding, which this pass does not do. It
is a structural control, not a malware scanner: it removes identifiable
carriers, it does not certify an object safe.

## CTP anonymizer scripts

For RSNA / CTP interoperability, the **Per-tag rules** header on the Rules tab
has **Import CTP…** and **Export CTP…**, which read and write a CTP
anonymizer script. **Replace if present** is written as
`@if(this,exists){value}{@remove()}` and read back from that form (or with an
empty `{}` false clause).
