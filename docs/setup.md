# Set up the Syncslop alpha

This guide sets up a Linux coordinator, one Linux laptop, and one Termux phone.
For a server without a desktop, for backups, or to move an older server, use the
[server guide](server.md).

Keep the coordinator reachable while the devices sync. Use matching collection
names, such as `documents`, on both devices.

## Prepare the network and SFTP account

Connect all devices to your existing Headscale network or private LAN. Record
their private IPv4 addresses. Keep the existing Headscale server and clients.
The installer does not change their configuration or install Headscale.

Have your server administrator prepare a restricted OpenSSH SFTP account and
shared group. The account's chroot must expose the queue at `/queue`. For example,
the host directory `/srv/syncslop-sftp/queue` appears as `/queue` inside a chroot
at `/srv/syncslop-sftp`. The chroot root and its ancestors must satisfy OpenSSH's
root ownership and permission rules. See the
[SFTP configuration template](../deploy/sshd-syncslop.conf.example).

Give the shared account write access to `queue/incoming` and read access to
`queue/outgoing`. Keep `queue/state` and `queue/objects` private to the coordinator.
If the group name differs from the account, pass `--queue-group` with that
existing group when starting or repairing server setup.
The account needs each device's distinct SSH public key. Never share the private
device key or grant this account a general shell. The installer does not create
system accounts, change SSH configuration, or open firewall ports.

Get the server's SSH host fingerprint through a trusted channel. Verify that
fingerprint during your first OpenSSH connection on each device. Keep the
verified host in that user's `known_hosts`. Setup uses strict host verification
and fails until both host trust and device key authorization are ready.

Install Python 3.11 or newer and OpenSSH on Linux. Run desktop setup as the user
who owns the folders. The restricted SFTP account has a separate Unix identity,
so the coordinator needs root system services to adopt and protect incoming
payloads. Laptop user services require an active systemd user session; configure
lingering separately if they must continue after logout.

## Install the coordinator

Extract the source bundle on the server. Run the server entry as root:

```sh
./install.sh --role server --system
```

Enter the server address, both device addresses, the queue's host path, and the
existing SFTP account. Setup defaults the dashboard to loopback. Select the
explicit Headscale or LAN address when other devices must reach it. Keep the
dashboard port accessible only from that trusted network.

Setup creates queue state and three owned services for the queue, scheduler,
and dashboard. It prints the dashboard address and the private
`~/.config/syncslop/laptop-connection.json` file. Transfer that file securely to
the laptop. The file contains a laptop credential bound to the configured
laptop address. Keep the server's copy private for recovery.

Root server setup selects system services. To review files before enabling
services, add `--no-start`. For an isolated
staging home, add `--home /absolute/staging/home --no-start`; system units then
remain inside that home. A staged home cannot control live services.

## Install and pair the laptop

Extract the same source bundle on the laptop and run `./install.sh`. Choose
`laptop`, select pairing by file, and enter the securely transferred connection
file. Enter each collection as `name=/absolute/existing/folder`.

Setup inventories the selected folders and checks write access to the folder
and its local trash location. Trash sits in a sibling `trash` directory and must
use the same filesystem. Choose a folder inside a mounted volume rather than
the mount root. Setup rejects overlaps with source code, credentials, and state.

If you do not provide an existing device key, setup creates
`~/.ssh/syncslop_ed25519` and prints its `.pub` path. Ask the server administrator
to authorize that public key. Reopen the same setup after authorization or host
verification. Setup keeps the existing key, folders, and pairing.

Setup installs `syncslop-agent.service` and an independent
`syncslop-reporter.service` in the user's systemd directory. The Syncslop desktop
entry opens an authenticated dashboard link. **Stop sync** stops the worker
while the companion continues to report and receive **Start sync**.

## Install and pair the Termux phone

Install Termux and extract the source bundle into its private home directory.
Do not run the bundle from shared storage, where execution permissions differ.
Run `./install.sh` in Termux and choose `phone`. The entry installs Python and
OpenSSH through Termux's package manager when they are absent.

Open the dashboard from the paired laptop and request a phone setup code.
Enter the private dashboard address and that code in the phone's setup. Codes
expire after ten minutes and work only from the phone address configured on
the coordinator. Authorize the phone's distinct SSH public key on the server.

Grant Termux access to the actual folders you choose. If the Android version or
SD card permissions prevent access to a sibling trash folder, setup stops.
Choose a writable folder and trash location supported by this alpha's filesystem
model. A native Android folder picker is planned separately.

The Python companion runs independently of the managed sync worker. Its owned
startup entry is `~/.termux/boot/30-syncslop-companion`. Install and open Termux:Boot
if you want Android boot startup. Android battery policy and force-stop rules
still apply. Host-side tests do not establish reliable background execution.

The optional Android helper is an alternative companion. It needs Android's
Termux command permission and local installation approval. Use one companion
on the phone at a time; do not run the Python companion and Android helper
reporters together. Unsigned CI smoke APKs are build checks and cannot be
installed as release packages.

## Review the first merge

Open Syncslop from the laptop desktop entry. Wait for both updated workers to
report as running. Select **Set up first sync** for the collection, review both
folder paths, and confirm the collection.

The coordinator inventories both folders and starts a merge with no initial
deletions. Conflicting paths stop the merge and remain intact on both devices.
Resolve the conflict while both workers are available, then select **Retry
initial sync**. The operation checks the current configuration hashes and does
not reset an existing baseline or approve a held deletion plan.

After the initial merge, use the dashboard for worker controls and existing
folder edits. When the deletion guard holds a later batch, review its exact
paths and destinations before approval. An approval applies to that displayed
plan and content hash. Either signed-in device can record it even with diagnostic sharing off. At execution, both workers must confirm that local trash is available and the planned files still match.

## Git repositories

Syncslop ignores every path with a `.git` part, in a private server and in
device-to-device sync. There is nothing to configure. Files such as
`.gitignore`, `.gitattributes`, `.gitmodules` and `.github` sync as usual, and
so does a bare repository named `project.git`.

After the update:

- `.git` data already on a device stays there. Nothing is deleted, and a
  `.git` folder that only one device has is not treated as a deletion.
- Git conflicts, retries and queued changes from older releases disappear.
  Other conflicts stay open for review.
- If a waiting deletion review included Git data, or the folder's saved state
  still did, Syncslop asks you to review the remaining deletions again.
- When you delete a repository on one device, the other device removes the
  synced files and keeps the folder with its `.git`. Remove it by hand if you
  no longer need that history.
- On a private server only the server needs the update. Device workers keep
  reporting `.git` paths and the server discards them. A phone may still
  upload small Git files, which the server checks and then drops.
- For device-to-device sync, update every device. An updated device refuses Git
  changes from an older one, which may count them as declined files.

Copies of a repository on two devices no longer share commits through Syncslop.
Use a Git remote for that. A [vault](vaults.md) still backs up `.git`.

## Repair, update, and remove startup files

Use the same entry for maintenance:

```sh
./install.sh doctor --live
./install.sh repair
./install.sh upgrade --source /absolute/new-source-bundle
./install.sh rollback
./install.sh uninstall
```

`doctor --live` checks services, authenticated dashboard access, and the real
SFTP queue path. `repair` regenerates owned startup files and preserves folder
configuration, pairing, keys, queue state, and independently updated companions.
`upgrade` installs a new source release and retains the previous release.
`rollback` restores that previous installed source and companion while keeping
mutable configuration. `uninstall` removes owned startup files and retains code,
credentials, state, trash, and synchronized folders.

For staged installations, repeat the original `--home` and `--no-start` options.
The saved component progress is `~/.local/state/syncslop-setup/progress.json`.
An error leaves its failed step visible there. Reopening setup retries that step
without pairing the device again.

For automatic signed updates, supply the release's external verification key
with `--public-key /absolute/public.json`. Setup stores that trust key outside
mutable configuration and rejects replacement by a different identity. Without
a configured authority, automatic updates fail closed. Keep signing private
keys and Android keystores outside the source tree. See the
[build guide](build.md) for release signing.

The coordinator also accepts local update requests from its own Unix user or
root. For a root system deployment, run this command from the source bundle:

```sh
python3 tools/request_local_update.py --socket /run/syncslop-monitor/update.sock phone
```

The local socket stays private to the coordinator. This request enqueues the
same signed device update used by the dashboard; an active folder change or
first merge blocks it. It does not grant remote access or change release trust.

## Apply deletions without review

By default, the coordinator holds a batch that deletes more than 100 entries or
10% of a collection until you approve it. To apply these batches automatically,
add `--auto-approve-deletions COLLECTION` to the scheduler service command and
restart the service. Repeat the option for each collection.

Every batch is still checked against both devices before it is applied, and
deleted files stay in each device's trash for 30 days. An accidental bulk
deletion also propagates without a prompt, so restore it within that time.
