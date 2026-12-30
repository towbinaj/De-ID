# Settings, destinations and Receive & De-ID

## Settings

Laid out like the DICOM Toolkit's, and everything saves automatically:

- **My AE Title**: the calling AE for queries, retrieves, sends and echoes.
- Text size: **Auto** follows the window; a fixed size stays put.
- Panes on every screen: click a title to minimize or restore, drag a divider
  to resize, double-click it for the default sizes. Remembered per screen.
- Appearance, bug-report email, version and updates.
- The **receiver** (DICOM listener): its AE title and port serve Receive &
  De-ID (below) and, while a run is going, Q/R De-ID from an archive set to
  C-MOVE. **C-MOVE listens on** is the address for the latter (all networks
  by default; see [qr-deid](qr-deid.md#c-get-or-c-move)).
- **Destinations**, edited in place (**+ PACS / VNA** adds a row at the
  top, as in the DICOM Toolkit). **C-GET / C-MOVE** is how Q/R De-ID
  retrieves from that archive. TLS certificate checks are under ⚙:
  outgoing TLS verifies the peer certificate by default, with optional
  hostname checking and certificate **pinning** per destination.

### DICOMweb destinations

Set a destination's first menu to **DICOMweb** for an archive, VNA or cloud
store reached over HTTPS instead of DIMSE. It takes the **service root URL**
(e.g. `https://pacs.example.org/dicom-web`) in place of AE title, host and
port, and works everywhere a DICOM destination does:

| Used as | DIMSE | DICOMweb |
|---|---|---|
| Echo All | C-ECHO | a one-result QIDO search |
| Q/R De-ID source | C-FIND, then C-GET / C-MOVE | QIDO-RS, then WADO-RS |
| Send (De-ID a Copy, Q/R De-ID, Receive & De-ID) | C-STORE | STOW-RS, in batches |

Under ⚙ choose the sign-in (**none**, **user name + password**, or a
**Bearer token**) and the HTTPS certificate checks (verify, match the server
name, optional CA / pinned certificate file). The password or token is
saved **encrypted for your Windows account** on this computer (DPAPI), is
never shown again (leave the box blank to keep it), never written to the log
and never exported. Errors name the HTTP status only, never the URL, since
search URLs carry the IDs being searched for. C-MOVE does not apply: WADO-RS
always returns the study on the same connection. A plain `http://` URL works
(e.g. a local test server) but sends everything, sign-in included,
unencrypted.

## Moving destinations between machines

**Export…** / **Import file…** in Settings write and read destinations as
CSV or JSON; the CSV matches the DICOM Toolkit's (JSON also keeps the TLS
and C-GET / C-MOVE settings, and DICOMweb destinations). The Toolkit's CSV
has no place for a DICOMweb destination, so CSV export leaves those out and
says how many. Passwords and tokens are never exported: re-enter them under
⚙ after importing.

**To move destinations into the DICOM Toolkit, export CSV, not JSON.** JSON
is De-ID's own full format: the Toolkit doesn't know DICOMweb destinations
and would read each one as a DICOM destination with a blank AE title and
host. The Toolkit has no C-GET / C-MOVE setting per destination either (it
picks by screen), so that choice stays in De-ID.

**Import from DICOM
Toolkit…** brings in the Toolkit's destinations, settings and anonymization
profiles in one step.

## Echo All

One click C-ECHOes every saved destination in parallel (a DICOMweb one gets
a one-result search) and lists each as OK / FAIL with its latency.

## Receive & De-ID

Formerly *Queue*. Runs continuously until you stop it. Start the DICOM
listener (a C-STORE inbox other systems send to) and/or watch a folder. Each arriving object is
de-identified with the **active profile**, written to the output folder and,
optionally, sent on to a destination such as a research PACS / VNA. Raw
incoming objects stay in the local inbox; the live feed shows modalities and
counts, never patient identifiers.

The inbox listens on **loopback only** (`127.0.0.1`) by default, so other
machines can't reach it. To receive from another host, widen the bind
address in Settings and set an **allowed calling-AE list**.
