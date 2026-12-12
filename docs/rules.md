# Profile rules: dates, object types and custom object rules

A **profile** bundles tag rules, dates, object types, pixel / OCR settings,
pseudonym policy, source and destination. Edit one with **Edit rules** (or
double-click it) in Profiles, or pick it from **Editing profile** at the top of
Rules. Switching profiles with unsaved edits asks whether to save them.

## Dates

Rules → *Dates* chooses how dates are hidden:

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
every run path: Quick, Run, De-ID on Disk, Queue and Q/R De-ID.

## Custom object rules

For anything the types don't cover, **custom object rules** delete or
quarantine objects whose tag matches a condition:

- any tag; equals / contains / regex / in / exists;
- per object, or for the **whole series**;
- common rules ready to add: localizer / scout series, Modality OT, series
  description contains….

Custom rules are checked before the types.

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
