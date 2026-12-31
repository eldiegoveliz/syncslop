# Keep file history on another device

Select a paired device as a vault to keep every captured file version there
indefinitely. Deleting or editing the source file leaves the vault's older
versions available. Ordinary sync continues to mirror the current files and
deletions between devices that share a folder.

To keep the copies on a Linux server, follow the [server guide](server.md).

## Back up phone photos directly to a Windows laptop

1. On a new laptop installation, choose **Receive and keep backups from my phone**.
   Pick a folder on the drive that will hold the photos. On an existing installation,
   open the installed app and keep the current storage location.
2. Install the standalone peer on the phone. Connect and pair the phone and laptop
   using the [device setup instructions](device-peer-setup.md).
3. On the laptop, open **Archives**, allow the paired phone to deposit archives,
   and save receiving permissions.
4. On the phone, open **Folders → Add an existing folder**. Enter a name such as
   `camera` and the full path to the camera folder that Termux can read.
   A common path is `/storage/emulated/0/DCIM/Camera`. If the camera folder
   is already listed, edit that folder's settings instead.
5. Choose **Vault backup only**, leave **Keep a sender bridge copy** off,
   select the laptop as the destination, and save. The first scan records photo
   metadata. The phone sends the originals directly when the laptop is reachable.
6. Take a test photo. On the phone's **Archives** page, check that photo's
   receipt from the laptop. On the laptop, find it in **Archives**, restore a
   copy to a new filename, and open it. Keep originals on the phone until each
   has a confirmed laptop receipt.

This setup uses available disk space on the laptop. The laptop keeps the
captured versions if photos are later removed from the phone.

## Enable a vault

1. Install and pair the source and destination using
   [device setup](device-peer-setup.md). Keep both peers updated to a release
   that supports archives.
2. On the destination, open the local page and select **Archives**.
3. Under **Allow archives on this device**, select the permitted source devices.
4. Select **Save receiving permissions**.
5. On the source, open **Folders**.
6. Under **Archive every captured version to**, select the destination devices
   for each folder that needs history.
7. Select **Save folder settings**.

The destination does not need to sync the source folder. A device can receive
archives and sync other folders at the same time. Select more than one vault
to keep independent copies on several devices.

On Linux and Windows, open Syncslop from the installed launcher to reach the
local page. On Android, start the installed standalone peer through the
Syncslop helper, then tap **Open device controls**. The Android helper uses the
Termux peer and the same local controls. Android storage permissions, VPN
approval, battery restrictions, and background execution still apply.

## Check that a version reached every selected vault

1. Create a generated test file in the selected folder.
2. Open **Archives** on the source.
3. Under **Versions sent from this device**, select **Refresh receipts**.
4. Check the receipt for each selected vault.
5. Select **Browse this vault** to inspect a confirmed copy.

A received archive receipt means that the destination verified and durably
stored that version. An ordinary sync receipt does not confirm an archive.
Each selected vault must confirm its own copy. With the sender bridge enabled,
pending work survives peer restarts, source deletion, and the normal 30-day
trash expiry. Direct sending survives restarts but still needs the original
bytes until the vault confirms receipt.

An offline, full, unauthorized, or incompatible destination remains pending.
Paused source folders wait until you resume them. Interrupted transfers resume
using persisted checkpoints. Restore connectivity or free space on the vault,
then refresh receipts after the peers retry.

Syncslop can archive only versions it captures while their bytes are available.
A file created and removed between captures has no archive. Receiving a normal
synced version does not turn that version into a new archive from the receiving
device. Use the originating device's receipts to check its history.

Archives include Git's own `.git` data, although ordinary sync ignores it.
A synced folder with a vault destination sends its `.git` files to the vault
only. Restore them outside a synced folder that has no vault destination,
because Syncslop refuses to write `.git` paths there.

When you enable a vault later, Syncslop also queues locally originated history
whose bytes remain available. Versions already collected from local storage
cannot be recreated.

## Restore a preserved version

1. Open **Archives** on the device where you want the restored copy.
2. Under **Browse stored versions**, select a **Vault device**.
3. Select **Refresh versions**.
4. Use **Previous** and **Next** to find the required version.
5. Expand **Version details** to compare the source, version ID, and content
   digest when needed.
6. Select **Restore a copy** for the chosen version.
7. Enter a full destination path for a new file.
8. Select **Restore new copy** for a local archive, or **Recover from this vault**
   for a remote archive.

The destination must not already exist. Syncslop refuses its private state,
bridge, and trash directories as restore destinations. A restore outside a
synced folder creates an independent file. Restoring into a synced folder
creates a new local version and follows that folder's current sync and archive
rules. Restoring does not remove the preserved archive.

A source can browse and recover its own archives from a paired vault while
that vault is reachable. The local vault page can restore its retained
archives even if the original source is offline or has deleted its local bytes.
Remote recovery requires the original paired source identity and its pair key.

## Stop future archives without deleting stored history

On the source, clear a folder's selected archive targets and save its folder
settings to stop new captures for those targets. Existing pending deliveries
remain queued. Bridged deliveries keep their saved bytes until the vault
confirms receipt; direct deliveries still depend on the original files.
On a destination, clear the permitted source and save receiving permissions to
block further deposits from that device, including its pending deliveries.
Existing local archives remain available for local recovery and keep their
indefinite retention.

Changing these settings does not erase archives on another device. To remove
stored history, use the local purge action on the device holding that history.

## Permanently delete a local archive

1. Open **Archives** on the device holding the archive.
2. Select **This device** under **Vault device**.
3. Find the version and select **Permanently delete this archive**.
4. Review the selected version and type `PURGE`.
5. Select **Permanently delete archive**.

This action removes the selected local archive. Other versions and copies on
other vaults remain. A permanent purge marker prevents a delayed retry from
recreating that archive. The source cannot remotely purge a vault's history.

Keep enough storage for retained versions. Archives have no automatic expiry,
and removing receiving permission does not free their bytes. Files with the
same content can share one immutable object, so deleting one archive might not
free space while another retained record still needs those bytes.

For a disposable end-to-end check of deletion, two vaults, offline delivery,
30-day cleanup, recovery, and purge, see [testing](testing.md).

## A large first sync

With the sender bridge enabled, the first sync prepares a durable local copy
of each file. Both modes send bounded chunks and verify the received bytes
before acknowledging them. Interrupted
transfers resume from saved chunks. Files that cannot fit remain pending;
other files that fit can continue. Keep the original photos until their vault
receipts appear in Archives.

Allow for the copies on each device. For 10 GB of distinct photos:

- The sender needs about 10 GB of additional space for its local bridge, beyond
  the original photos.
- A normal receiving folder needs about 20 GB of free space: 10 GB in its bridge
  and 10 GB for the visible photos.
- A vault-only receiver needs about 10 GB for the archived bytes.

These estimates exclude existing data, retained older versions, recovery trash,
and temporary files. Leave additional free space. A configured bridge storage
budget must also accommodate the retained data. Space on the destination drive
matters even when the bridge is on another drive.

For a long transfer on Android, keep the peer running and its storage and
network available. Battery management or a disconnected drive can interrupt a
transfer; durable pending work allows it to continue when the peer returns.
A successful desktop stress test does not establish throughput or background
uptime on a particular phone.

A repeatable generated-image proof is available:

```sh
python3 tools/verify_peer_bulk_sync.py --total-bytes 2GiB --files 1024 --direction push
```

It uses disposable files and real HTTP transfers, checks file hashes, and
exercises interruptions and storage limits. Larger runs require space for all
fixture copies; a 10 GB normal-sync proof needs roughly 40 GB plus reserve.

### Choose whether the sender keeps a bridge copy

In **Folders**, choose **Vault backup only** and set **Keep a sender bridge
copy**:

- **On** (the default): prepare a durable sender copy. A captured version can
  still reach its selected vaults after the original is changed or deleted.
- **Off**: hash and send the original directly. This avoids the extra sender
  payload copy. Keep the original unchanged until every selected vault has
  confirmed receipt in **Archives**.

With direct sending, a missing or changed original cannot supply an unfinished
archive. The app reports that destination as **Original unavailable**; a receipt
from another vault does not protect the unfinished destination. Received vault
copies remain retained independently of the source. Interrupted transfers can
resume when the original is still available and unchanged.

Ordinary two-way synchronization requires the sender bridge. Vault-only folders
do not exchange ordinary file changes, even if a peer has a folder with the same
identity. Changing this option preserves earlier pending work and receipts; it
does not automatically remove existing bridge data.

The equivalent per-folder configuration is:

```json
{
  "mode": "vault",
  "sender_bridge": false
}
```

Omitted settings retain ordinary sync mode and an enabled sender bridge. Keep
`archive_targets` configured with the paired vault devices as described above.
Vault-only configurations use top-level `"version": 2`. The app upgrades this
field when vault-only mode is enabled so older runtimes refuse the configuration
instead of treating the folder as ordinary sync. Keep a compatible app version
installed, including when restoring an earlier installation.

## Reconnect without rereading the photo library

For vault-only folders with the sender bridge disabled, discovery saves file
paths, sizes, and filesystem metadata in a persistent queue. It does not open
new photos just because the laptop is offline. When an authenticated, permitted
vault becomes reachable, the sender prepares queued files and transfers their
verified content. Unchanged files already prepared for delivery are not hashed
again merely because either app restarted.

File notifications update this queue. Startup and recovery from missed
notifications can still list folders and compare metadata; that is different
from reading every photo's contents. A file deleted before preparation remains
visible as unavailable instead of being counted as backed up. Keep originals
until each selected vault confirms receipt.

The vault saves both its receipt and integrity-check information durably.
Refreshing receipts and browsing archives consult those records and filesystem
metadata without a full content scan. Missing files and changed metadata can
trigger attention or repair. A historical receipt is evidence of a successful
transfer, not proof that the disk has been freshly checked today.

To check a stored file's contents, open **Archives** on the vault and select
**Check file integrity** for that version. The check reads that file, verifies
its hash, and records the result and time. Checks do not run automatically on
startup or reconnection. Restoring a file still verifies its contents, and new
transfers still require content verification before a receipt is issued.

The sender bridge remains a separate choice: enabling it deliberately reads and
copies new files while offline so they can be sent even after original deletion.
Direct sending saves that space and postpones preparation until a vault is
reachable.

### Automatic capture recovery

In vault-only folders, a temporarily unreadable original, a sharing violation,
a full sender bridge, or a file changing during capture is queued for retry.
Other files continue through discovery and archiving. Retry records survive a
restart and use increasing delays, up to 15 minutes. A successful capture clears
its retry record; a failed capture never creates an archive receipt.

The status page keeps archive capture errors visible while other work runs.
If an original disappears before the engine captures its bytes, the retry remains
visible as unavailable. Keep originals until the selected vault confirms receipt.
An unsafe path or changed collection root still stops the scan for review.
