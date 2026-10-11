# Syncslop product direction

The standalone peer supports Linux, Windows, and Android through Termux. Each
device retains pending file changes in its own bridge directory and offers
local browser controls. The earlier coordinator/SFTP installation remains
separate for existing users.

## Implemented standalone features

- Dedicated `files`, `bridge`, and `trash` directories on each device.
- Durable receipts, repeated offline restarts, and resumable chunks within files.
- Pairing, folder selection, exclusions, pause, resume, and deletion approval.
- Independent version retention and conflict review during the first merge.
- Recovery of captured files after manual or synced deletion, with 30-day trash.
- Signed source updates, health checks, crash recovery, and rollback.
- Existing-network, automatic Headscale enrollment, manual setup, and optional
  Linux Headscale hosting choices, with explicit administrator consent.
- Linux launchers, native Windows installation, and a packaged Android helper
  that installs the signed peer without SSH or pasted shell commands.
- GitHub Actions builds and tests, including actual Windows hosts and Android
  compilation. Signing keys remain outside the source.

These features have automated proofs in disposable directories. Physical
Android storage, permission, reboot, and screen-off behavior still need checks
before a release can claim reliable unattended phone operation.

## Finish installation and device checks

Verify the complete phone installation on a separate empty destination while
preserving the existing worker. Test shared storage and SD-card access, a
screen-off transfer, Android reboot, and APK replacement consent.

Exercise Windows installation, signed updates, interrupted activation, and
rollback on native CI. Test VPN installation and its administrator prompt on a
clean Windows laptop. Add a phone sync engine independent of Termux only after
its background execution and update behavior have a proven replacement.

## Make first sync clear for large folders

The local page shows inventory, transfer progress, free space, and conflicts.
Large files retain verified chunks across disconnects. Add Android transfer
notifications and explicit Wi-Fi, charging, and metered-network preferences.
Check the flow with large existing folders on physical devices.

## Improve discovery and optional hosting

An offline device keeps its bytes until a reachable peer receives them. If two
devices never overlap online, an optional third peer can retain a real copy for
later delivery. A Headscale server or network relay does not store file content.

Improve local peer discovery and reconnect feedback. Explore optional Linux
hosting through WSL for Windows users who need remote enrollment without a VPS.
Keep one active Headscale owner; do not share its database between independent
phone and laptop servers. A phone is a sync peer, with Android's background
execution limits, rather than a promised permanent network server.

## Prepare a public release

Keep credentials and personal deployment data outside the source and artifacts.
Document initial release trust, support boundaries, repair, and recovery.
Complete the physical device checks before promoting the private candidate as
a release for general users.
