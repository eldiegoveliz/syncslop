# Test synchronization, trash, and vault history

The automated suite lives in `tests/`. Run it from the checkout root with
`python3 -m unittest discover -v`. The browser fixture lives in
`tests/browser/`. Android tests live in `android/uitest/` and run with
`tools/android_ui_tests.sh`; the update policy checks in `tests/android/` run
with `tools/check_android_policy.py`.

## Verify standalone peers

Run the real-network lifecycle checks from a source checkout:

```sh
python3 tools/verify_peer_lifecycle.py
python3 tools/verify_peer_vault.py
```

Both checks use disposable device state, generated pair keys, real directories,
and authenticated loopback HTTP. They never load an installed configuration or
scan your existing folders. Pass `--artifacts /absolute/path` to keep generated
fixtures for inspection. The resulting directory includes test credentials,
so use an isolated destination.

The peer lifecycle check exercises normal synchronization, first merge,
concurrent edits, deletion, trash recovery, crash recovery, and 30-day expiry.
The vault check captures two versions, deletes the source file, and keeps one
of two selected vaults offline. It restarts peers and runs cleanup beyond the
trash retention period before bringing the second vault online. It then
checks separate archive receipts, collects the source's old bytes, and restores
the preserved versions from both local and remote vault access. The check also
verifies that removing archive settings preserves history and that a confirmed
local purge removes only the selected copy.

Only cleanup receives an advanced test time. Neither check changes the system
clock or real file retention records. The independent vault tests also cover
authorization failures, corrupt source bytes, full storage, interrupted
transfers, a lost receipt followed by a purge, and transfer batches larger than
one protocol page:

```sh
python3 -m unittest -v tests.test_peer_vault_lifecycle
```

## Verify the earlier coordinator alpha

Run the automated lifecycle check from a source checkout:

```sh
python3 tools/verify_file_lifecycle.py
```

The check uses disposable directories for two device roles. It exercises the
actual sync and local trash code, checks file bytes, and reports each step as
JSON. Delivery uses an in-memory queue. A separate
`tools/verify_sftp_transfer.py` check exercises real SSH and SFTP transport.
Neither check uses a live device configuration or existing sync folders.

The lifecycle check covers nested folders, files created on either device,
manual deletion recovery, deletion on the receiving device, and copying a
retained file back into a synced folder. It checks that a retained file remains
before 30 days and expires at the retention boundary. Only the cleanup call
receives an advanced test time; the operating system clock stays unchanged.
Unrecognized files in the trash directory must survive cleanup.

GitHub's **Check alpha** workflow runs this check for each supported CI Python
version and includes its JSON report in the build artifacts.

## Check coordinator devices

For the earlier coordinator alpha, a real-device check also needs folder
permissions, connectivity, and background execution to work. Use a new folder
such as `Syncslop-test-<date>` inside one synced collection. Keep the test small
and use only generated files.

1. With both devices online, create a nested folder and a small text file on the
   phone. Wait for the matching file on the laptop and compare its contents.
2. Create a different small file on the laptop and check that the phone receives
   it. Wait for sync to settle before testing deletion.
3. Delete the first test file manually on the phone. Once deletion recovery and
   sync finish, check the local `trash` directory on each affected device. Both
   retained copies must contain the original bytes.
4. Copy a retained test file back into its original synced path. Check that it
   appears on the other device with matching contents. A restore button is not
   available in this alpha.
5. Delete only the remaining generated test files after the checks. Their trash
   records should show the normal 30-day retention period.

Manual deletion recovery needs a surviving peer copy. If the laptop is offline,
wait until it reconnects before claiming that recovery has been verified.
Do not change real trash timestamps or the system clock to accelerate expiry.
Use the isolated automated check to verify expiry behavior immediately.

## Check standalone vaults on real devices

For vaults, follow [keep file history on another device](vaults.md) with a
generated test file. Confirm a receipt from each selected vault, edit the file,
confirm the second version, and delete it. Browse the vault history and restore
each version to a new destination. Repeat with one vault temporarily offline,
then check that its pending receipts settle after reconnecting. Run the
automated vault check for accelerated expiry and purge replay behavior.
