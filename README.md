# <img src="desktop/syncslop.svg" width="40" height="40" alt=""> Syncslop

Syncslop syncs folders between your devices and keeps versioned backups on a
paired device. Changes wait locally until a peer is reachable. A VPS is optional.

[Download Syncslop for Android](https://github.com/eldiegoveliz/syncslop/releases/latest)

| Overview | Folders |
| :---: | :---: |
| <img src="docs/screenshots/android-overview.jpg" width="240" alt="Android overview with sync status and a connected laptop"> | <img src="docs/screenshots/android-folders.jpg" width="240" alt="Android Folders screen with the status of each shared folder"> |

## Get started

- **Android.** Install the signed APK and follow the [Android setup guide](docs/android-setup.md) to connect Termux and pair a device. Use [Obtainium](docs/updates.md#add-syncslop-to-obtainium) for updates.
- **Linux and Windows.** Follow the [device setup guide](docs/device-peer-setup.md) or [build the desktop app](docs/desktop.md).

## What it does

- **Two-way sync.** Keep shared folders in sync and resume interrupted transfers.
- **Vault backup.** Keep earlier file versions on another device. [Set up a vault](docs/vaults.md).
- **File recovery.** Restore captured files from 30-day trash. Review conflicts and large deletion batches before applying them.

## Development

Build a package or run the test suite from source. See the [build guide](docs/build.md), [test guide](docs/testing.md), and [roadmap](docs/roadmap.md).

For the earlier coordinator and SFTP release, see the [legacy setup guide](docs/setup.md).

## License

[GNU GPL v3 only](LICENSE). See [NOTICE](NOTICE) for attribution and third-party licenses.
