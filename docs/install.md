# Install and update

## Download

Get the latest `De-ID-vX.Y.Z.zip` from the
[Releases](https://github.com/towbinaj/De-ID/releases) page, unzip it and run
`De-ID.exe`. There is nothing to install. Each release also has a `.sha256`
file you can use to verify the zip.

## Automatic updates

At launch, De-ID checks the Releases page for a newer version. This is a
read-only HTTPS request to GitHub; nothing about your machine, settings or
data is sent. When a newer version exists, an **Update** button appears in
the status bar (or use Settings → *Check for updates*). De-ID then downloads
it, verifies its checksum, installs it and restarts. If you are offline or
behind a firewall, the check is skipped silently.

## Where your data lives

Settings, destinations, profiles, the pseudonym index, re-id crosswalks,
quarantined originals and reports are kept in a per-user folder,
`%LOCALAPPDATA%\De-ID`, outside the program folder, so updates never touch
them. When run from source, De-ID uses a portable `De-ID-data/` folder in the
project instead. The `DEID_DATA` environment variable overrides the location.

## Upgrading from v0.2.0 or earlier (one time)

Self-update arrived in **v0.3.0**, so older installs can't fetch it on their
own: download v0.3.0 from the Releases page once by hand. The first time
v0.3.0 runs, it copies an older `De-ID-data` folder sitting next to the exe
into `%LOCALAPPDATA%\De-ID`. If your old data was somewhere else, use
**Settings → Import file…** to bring your destinations back (CSV or JSON).
From then on, every version updates itself and keeps your data.
