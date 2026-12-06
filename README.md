# Syncslop

Syncslop keeps a copy of pending file changes on each device and transfers them
when another paired device is reachable. A VPS is optional. Local browser
controls handle pairing, folder rules, pause/resume, deletion approvals, trash,
and signed updates.

[Download Syncslop for Android](https://github.com/eldiegoveliz/syncslop/releases/latest)
· [Android setup](docs/android-setup.md) · [Get updates with Obtainium](docs/updates.md#add-syncslop-to-obtainium)

<img src="docs/screenshots/android-overview.jpg" width="240" alt="Syncslop Android overview showing sync status, folders, and a connected laptop">
<img src="docs/screenshots/android-folders.jpg" width="240" alt="Syncslop Android Folders screen showing the status of the Documents, Downloads, and Pictures folders">

The standalone peer has Linux, Termux, and Windows installers. See [device
setup](docs/device-peer-setup.md) for laptop or server setup and [desktop
builds](docs/desktop.md) for Windows and Arch Linux packaging.

The desktop app runs a standalone peer. Pair it with the phone's standalone sync
engine. Existing private-server reporting and shared clipboard remain available
in the Android app.

Each device has a dedicated `Syncslop/files`, `Syncslop/bridge`, and
`Syncslop/trash` directory. Private keys and state live separately. Existing
folders can be added through local controls. First setup preserves independent
versions; large transfers resume within files, and receipts acknowledge durable
local bytes. A receipt is separate from applying a change to a paused folder.

If two devices never overlap online and no third device has received their
bytes, delivery waits. A Headscale server provides networking and does not store
file content. Network setup offers an existing VPN or local network, joining
Headscale, hosting it on Linux, or manual setup.

Files deleted after they have been captured locally are recoverable in local
trash for 30 days. This includes manual deletions. Independent edits become
conflicts for review. Large deletion batches wait for approval.

For longer history, select paired devices as vaults for a folder. Each selected
vault keeps every captured version indefinitely, independently of ordinary
sync and source deletion. Pending archive copies stay queued through restarts
and trash expiry until the selected vaults receive them. A vault can retain
history without syncing that folder. Use the local **Archives** page to check
per-device receipts, restore a version, or explicitly purge local archives.
Read [keep file history on another device](docs/vaults.md) for setup and recovery.

The earlier coordinator/SFTP alpha remains available for existing installations.
Keep its folders and state separate while testing the standalone peer.

For the earlier coordinator alpha, extract a reviewed source bundle and run its
setup entry on each device:

```sh
./install.sh
```

Setup guides you through the server, laptop, or phone role. It saves progress,
installs separate worker and companion processes, checks folder access, and
keeps code, credentials, and sync state outside your selected folders.
Reopening setup keeps the existing pairing and resumes failed steps.

Read [Set up the alpha](docs/setup.md) before starting. This alpha requires
an existing private network and restricted SFTP account. It preserves existing
Headscale configuration. Account setup, SSH host verification, device key
authorization, and Android storage permissions still need local action.

The first merge copies missing files in both directions without initial
deletions. Conflicting contents block the merge and leave both files intact.
Transfers verify file contents and resume between files. The alpha does not
resume inside a large file. The two device roles and shared SFTP account assume
trusted personal devices. A compromised device with that account can spoof
coordinator jobs; separate control identities remain required for untrusted
multi-user deployments.

The initial Linux deployment target is Debian 12 or newer, or Ubuntu 24.04,
with Python 3.11 or newer, OpenSSH, and systemd. CI targets Ubuntu x86-64.
Termux remains experimental, and fresh-host installation, Android storage,
screen-off, and reboot behavior need physical validation. The
[roadmap](docs/roadmap.md) distinguishes implemented standalone features from
remaining device checks and planned improvements.

Run the portable tests from the source directory:

```sh
python3 -m unittest discover -v
```

The installer tests launch the installed dashboard, exercise real enrollment,
and merge synthetic files through a real filesystem queue. They keep every
configuration, key, and payload in disposable directories. See
[Build and verify the alpha](docs/build.md) for signed bundles and Android builds.
The [file lifecycle check](docs/testing.md) automatically exercises creation,
deletion, local trash recovery, and 30-day expiry using disposable test folders.
The peer vault check in that guide also verifies two real network destinations,
offline delivery, preserved versions, and recovery after the source's old bytes
have been collected.

The source is distributed under the [GNU GPL version 3 only](LICENSE). See [NOTICE](NOTICE)
for provenance and external build inputs. Syncslop is a separate project from
Syncthing.

Device releases and Android update choices: [install and update](docs/updates.md).
