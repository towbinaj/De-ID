# Security policy

De-ID handles protected health information (PHI), so security and privacy
problems are taken seriously.

## Reporting a vulnerability

Please report security problems **privately**, not in a public issue: on this
repository's **Security** tab choose **Report a vulnerability**. Include the
De-ID version (Settings → Version), what you did, and what happened.

Examples of what to report:

- PHI that survives de-identification, or reaches the log, a report or the
  de-identified output when it should not.
- The local servers (C-STORE inbox, the 127.0.0.1 viewer server) being reachable
  or usable in a way the documentation says they are not.
- Anything in the self-update path that could install an unverified build or
  send data off the machine.
- A crafted DICOM file that makes De-ID run code or write outside its folders.

## Never attach patient data

Do **not** attach real DICOM files, screenshots of real images, master lists,
crosswalk CSVs, pixel-scan reports or anything else containing PHI to a report
or issue. Describe the problem, or reproduce it with synthetic data
(made-up names and IDs). The in-app **Report a Bug** diagnostics are scrubbed
of identifiers, but still read them before sending.

## Supported versions

Only the latest release is supported. De-ID updates itself, so the fix for a
reported problem arrives as a new release.
