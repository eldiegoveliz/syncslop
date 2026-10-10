# Syncslop

Syncslop is an alpha for syncing folders between one Linux laptop and one
Android device running Termux, through a reachable Linux coordinator and SFTP
queue. The private dashboard pairs devices, starts the first merge, controls
workers, edits existing folders, and reviews held deletion batches.

Extract a reviewed source bundle and run one setup entry on each device:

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
screen-off, and reboot behavior need physical validation. Native Windows,
native Android sync, direct peer sync, and managed Headscale are described in
the [roadmap](docs/roadmap.md).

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

The source is distributed under the [MIT license](LICENSE). See [NOTICE](NOTICE)
for provenance and external build inputs. Syncslop is a separate project from
Syncthing.
