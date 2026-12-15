# Settings, destinations and Receive & De-ID

## Settings

Laid out like the DICOM Toolkit's, and everything saves automatically:

- **My AE Title**: the calling AE for queries, retrieves, sends and echoes.
- Appearance, text size, bug-report email, version and updates.
- The **C-STORE receiver** (DICOM listener) used by Receive & De-ID (below).
- **Destinations**, edited in place. TLS certificate checks are under ⚙:
  outgoing TLS verifies the peer certificate by default, with optional
  hostname checking and certificate **pinning** per destination.

## Moving destinations between machines

**Export…** / **Import file…** in Settings write and read destinations as
CSV or JSON; the CSV matches the DICOM Toolkit's. **Import from DICOM
Toolkit…** brings in the Toolkit's destinations, settings and anonymization
profiles in one step.

## Echo All

One click C-ECHOes every saved destination in parallel and lists each as
OK / FAIL with its latency.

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
