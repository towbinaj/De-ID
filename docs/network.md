# Settings, destinations and Receive & De-ID

## Settings

Laid out like the DICOM Toolkit's, and everything saves automatically:

- **My AE Title**: the calling AE for queries, retrieves, sends and echoes.
- Appearance, text size, bug-report email, version and updates.
- The **receiver** (DICOM listener): its AE title and port serve Receive &
  De-ID (below) and, while a run is going, Q/R De-ID from an archive set to
  C-MOVE. **C-MOVE listens on** is the address for the latter (all networks
  by default; see [qr-deid](qr-deid.md#c-get-or-c-move)).
- **Destinations**, edited in place. **C-GET / C-MOVE** is how Q/R De-ID
  retrieves from that archive. TLS certificate checks are under ⚙:
  outgoing TLS verifies the peer certificate by default, with optional
  hostname checking and certificate **pinning** per destination.

## Moving destinations between machines

**Export…** / **Import file…** in Settings write and read destinations as
CSV or JSON; the CSV matches the DICOM Toolkit's (JSON also keeps the TLS
and C-GET / C-MOVE settings). **Import from DICOM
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
