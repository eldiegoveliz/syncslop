# Install Syncslop on a device

Use the standalone peer to keep file changes on each device while its peers are
offline. Device setup and controls open in a local browser. A file server is not
required for this page.

## Install on Linux

1. Obtain the reviewed release or a bundle verified with its external release
   public key. Keep the verification key separate from the downloaded bundle.
2. Run `install-peer.sh` from the extracted release. If Python or OpenSSL is
   missing, run it with `--install-prerequisites` and approve the package manager.
3. Open **Syncslop** from your application menu.
4. Choose **Already have a working VPN or LAN**, **Connect automatically**, or
   **Host Headscale ourselves** in the local setup page.
5. Pair the other device from the same page.

The installer creates `~/Syncslop/files`, `~/Syncslop/bridge`, and
`~/Syncslop/trash`. Put user files in `files`. Bridge objects and trash are not
collections. Device identity, credentials, queue history, and approval records
remain in private storage under `~/.local/share/syncslop-peer`.

Linux starts the peer at user login through a user systemd unit. If a user
systemd session is unavailable, the installer creates a desktop autostart entry.
It also creates the application-menu launcher. It does not change the machine's
system services. Headscale hosting has its own explicit administrator consent.

To choose an empty destination during the first install, pass
`--data-root /absolute/path/Syncslop`. The selected destination must be writable.
Rerunning the installer retains the saved destination and identity.

## Install on Windows

1. Obtain the reviewed x64 Windows release kit and verify its signed metadata
   with the external release public key.
2. Extract the entire ZIP into a new folder.
3. Open `Install-Syncslop.cmd`. Keep its companion files in the extracted folder.
4. Choose how to use this laptop, then select a storage folder. For phone backups, choose **Receive and keep backups from my phone**. The laptop starts with an empty list of source folders.
5. Open the local setup page after installation, choose a network, and pair the other device.

The kit includes the pinned embedded Python runtime and its pinned TLS
dependencies. Installation creates a private per-user application, a desktop
shortcut, and a startup entry. Folder data, bridge objects, and trash use the
Syncslop directory. Installing a missing VPN client requires Windows'
administrator approval; ordinary peer installation uses your user account.

Windows can join an existing Headscale server or use a reachable local network.
Automatic Headscale hosting currently requires Linux. A Windows laptop and an
Android phone can sync directly when both are reachable without hosting a
Headscale server or using a VPS.

## Install on Android

The APK packages the complete signed peer bundle, its signed metadata, the
external public key, and the reviewed bootstrap.

1. Install Termux 0.109 or later from its official source.
2. Install the signed Syncslop APK and open it.
3. To use shared storage or an SD card, tap **Choose peer data folder** and select
   a new empty folder. The default is a separate `Syncslop-peer` folder in Termux.
4. Tap **Install standalone sync** and approve Android's Termux permission.
5. If Android opens the folder picker, select the Termux home folder. The helper
   backs up its properties file before enabling external app access.
6. Return to Syncslop after Termux opens. Setup installs Python and OpenSSL from
   Termux's repositories only when they are missing, then verifies the signed peer.
   The command-line OpenSSL prerequisite is Termux's `openssl-tool` package.
7. Tap **Open local page** if setup finished while Syncslop was in the background.
8. Choose a network and pair the other device on that page.

Open **More controls** for start, stop, status, signed updates, and rollback.
Existing dashboard reporting has its own collapsed controls. Standalone setup
preserves its settings, service, existing worker, and approval records.

If setup fails, the app shows the exception class and a source location when
available. With dashboard reporting enabled, it sends this status with the next
resource report. Exception messages, log text, credentials, and browser tickets
are excluded from these diagnostics. A reported installer error does not mean
that Termux access needs to be enabled again.

Rerunning setup after an app update can repair an interrupted first install
using the same signed release trust. It preserves the saved device identity and
data folder, and refuses repair while an unresolved runtime remains.

The helper sends fixed typed operations through Termux's documented `RUN_COMMAND`
intent. It passes the packaged code and bundle on IPC stdin. It does not fetch a
program from a supplied URL. Initial installation uses the APK's signed bundle,
so it does not require a VPS or an update channel.

Android folder selection does not grant Termux access to every SD-card path. The
installer checks the selected path using Termux's own write permission. If the
check fails, grant Termux the required storage permission or select a writable
folder exposed by Termux. Credentials and peer state stay in Termux's private
home even when files, bridge objects, and trash use SD storage.

For automatic startup, install Termux:Boot and open it once. The installer writes
an owned boot script. Android may still prevent startup or stop Termux while the
screen is off. Exempt Termux and the required VPN app from battery restrictions
where appropriate. Resume the peer from the helper if Android stops it.

Tailscale needs its own local Android VPN approval. Select the alternate
Headscale server inside Tailscale and finish enrollment. The helper cannot grant
that permission. Android also controls APK replacement consent; peer source
updates do not replace or bypass the APK installer.

## Update or restore a release

Open the local page and select **Check for updates**. Select a local signed bundle
and metadata, or configure an HTTPS signed update channel. The installation's
saved public key verifies metadata and every source file before the peer stops.
A key found inside a downloaded ZIP cannot establish initial trust.

Select **Install update** to activate the verified release. A stable updater
outside the running release records the request before restarting the peer. The
local controller releases that request after recording its accepted response.
If the new runtime fails its identity, engine readiness, health, or served-page check, the updater
restores the previous source and starts it again.

On Android, open **More controls** and select **Restore previous release**.
On a signed Windows install, run the following in PowerShell to restore the previous engine through the signed updater:

```powershell
$install = Join-Path $env:LOCALAPPDATA 'Syncslop'
$active = Get-Content (Join-Path $install 'activation.json') -Raw | ConvertFrom-Json
$updater = Join-Path $install 'peer_installer.py'
& $active.python $updater --state-dir $install rollback
```

Device configuration, TLS keys, queue data, trash, and held approval records stay
in place. Signed update versions increase. An explicit rollback does not lower
the highest accepted update version.

Windows uses its native installer's existing `activation.json` and private
embedded runtime. The updater adopts that layout, preserves its verified crypto
vendor files, and delegates activation to the native launcher. It does not
install Linux or WSL on Windows.

## Keep an existing worker separate

A new identity must not scan folders already owned by another worker. First use
an empty destination, such as a separate test folder. The installer refuses a
populated destination and leaves its files untouched.

Keep the existing worker configuration, private state, and any held deletion
plan until an explicit migration has been reviewed. This installer does not
convert or approve a legacy worker's plan. Do not add its personal folders to the
new peer while that worker still scans them. Source updates to an already
installed peer retain its existing identity and approval records.

## Wait for the device holding the bytes

If two devices are never online together, changes stay queued on the device that
holds their bytes. Delivery waits for an overlapping connection. A third
store-and-forward peer helps only when it has received a real durable copy.
Installing a control server does not create that copy.

Headscale coordinates enrollment and peer discovery. Enrolled peers can keep
using cached identities and reachable endpoints during a control-server outage.
New enrollment and discovery may wait until Headscale returns. Headscale does
not store your file content.

## Run the installation check

Run `python3 tools/verify_peer_installation.py` with the merged peer sources. Use
`--source`, `--core`, and `--platform-source` when modules still live in separate
worktrees. The check installs into a temporary home, starts the actual peer app,
waits for native watcher captures, restarts it, signs and installs a release,
injects a startup failure, and verifies restoration and explicit rollback.

The check retains an unapproved plan fixture and an approval record across
updates. The engine's lifecycle checks test the separate deletion-approval
protocol. Add `--android-sdk PATH` to build the helper against the
real Android SDK and inspect its packaged signed assets. Android permission,
SD-card behavior, boot, and screen-off behavior still require an Android device.
Native Windows activation requires its Windows verification job.

The Android handoff follows the official
[Termux RUN_COMMAND contract](https://github.com/termux/termux-app/wiki/RUN_COMMAND-Intent)
and [Termux:Boot setup](https://github.com/termux/termux-boot). Network provisioning
and its source references are documented in
[network setup](network-setup.md).
