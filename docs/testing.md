# Test file synchronization and local trash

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

## Check real devices

An isolated check proves engine behavior. A real-device check also needs folder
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
