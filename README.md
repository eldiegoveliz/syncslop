<p align="center">
  <img src="desktop/syncslop.svg" width="96" height="96" alt="">
</p>

<h1 align="center">Syncslop</h1>

<p align="center"><strong>Sync folders between your devices and keep versioned backups.</strong></p>

<p align="center">
  <a href="https://github.com/eldiegoveliz/syncslop/releases/latest"><img src="https://img.shields.io/github/v/release/eldiegoveliz/syncslop?label=release&amp;style=flat-square&amp;color=2862B5" alt="Latest GitHub release"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-GPL--3.0--only-52606D?style=flat-square" alt="GNU GPL v3 only"></a>
</p>

<p align="center">
  <a href="https://github.com/eldiegoveliz/syncslop/releases/latest/download/syncslop-android.apk"><img src="https://img.shields.io/badge/Download_Android_APK-2862B5?style=for-the-badge" alt="Download Android APK"></a>
  <a href="https://github.com/eldiegoveliz/syncslop/releases/latest/download/syncslop-windows.zip"><img src="https://img.shields.io/badge/Download_Windows_x64-2862B5?style=for-the-badge" alt="Download the Windows x64 installer"></a>
  <a href="https://apps.obtainium.imranr.dev/redirect?r=obtainium://app/%7B%22id%22%3A%22dev.syncslop.reporter%22%2C%22url%22%3A%22https%3A%2F%2Fgithub.com%2Feldiegoveliz%2Fsyncslop%22%2C%22author%22%3A%22eldiegoveliz%22%2C%22name%22%3A%22Syncslop%22%7D"><img src="https://img.shields.io/badge/Add_to_Obtainium-24292F?style=for-the-badge" alt="Add Syncslop to Obtainium"></a>
</p>

<p align="center">
  <a href="#get-started">Get started</a> ·
  <a href="#features">Features</a> ·
  <a href="#screenshots">Screenshots</a> ·
  <a href="#development">Development</a>
</p>

## Get started

- **Android.** Install the signed APK and follow the [Android setup guide](docs/android-setup.md) to connect Termux and pair a device. Use [Obtainium](docs/updates.md#add-syncslop-to-obtainium) for updates.
- **Windows x64.** Extract the ZIP, open **Syncslop Desktop**, and run **Install Syncslop.cmd**. See the [desktop guide](docs/desktop.md).
- **Linux.** Follow the [device setup guide](docs/device-peer-setup.md#install-on-linux) or [build the desktop app](docs/desktop.md).

Pair directly on the same Wi-Fi or Ethernet network. Tailscale is optional. See [network setup](docs/network-setup.md) for connecting across networks.

## Features

- **Two-way sync.** Keep shared folders in sync and resume interrupted transfers.
- **Vault backup.** Keep earlier file versions on another device. [Set up a vault](docs/vaults.md).
- **Linux server.** Run a bridge, a backup vault, or both without a desktop. [Set up a server](docs/server.md).
- **File recovery.** Restore captured files from 30-day trash. Review conflicts and large deletion batches before applying them.

## Git repositories

Syncslop syncs the files in a repository but not Git's own data: any `.git` folder, or the `.git` file of a worktree or submodule, at any depth. Two devices changing those files at once can damage a repository, so use `git push` and `git pull` for history. `.gitignore`, `.gitattributes`, `.gitmodules`, `.github` and bare repositories such as `project.git` sync as usual. [What this means for existing folders](docs/setup.md#git-repositories).

## Privacy and diagnostics

Standalone sync shows scan progress and file problems locally. You can troubleshoot a vault with telemetry off. If you use the optional private dashboard, device reports are off by default, including after an upgrade. On Android, open **Settings → Connectivity → Private server** to opt in. Reports go to the dashboard you paired and can include resource usage, process names, folder paths, free space and sync status. Termux access lets the private dashboard report on and manage the existing worker.

For the legacy Linux companion, run `python3 ~/.local/share/syncslop-reporter/reporter.pyz --telemetry on` to opt in, or use `--telemetry off` to stop. Reporting also enables the companion’s private dashboard management channel.

When you delete a file on the phone, Syncslop skips its extra trash copy. Recovery then depends on the app you used to delete it. Syncslop still protects files that an incoming sync deletes or replaces: it keeps the previous version in the folder's local trash for 30 days, so files that change often use extra phone storage for that time. If there is not enough free space for that copy, the incoming change waits until space is freed. Previously captured trash and laptop vault versions remain available under their existing retention rules.

## Screenshots

| Overview | Folders |
| :---: | :---: |
| <img src="docs/screenshots/android-overview.jpg" width="240" alt="Android overview with sync status and a connected laptop"> | <img src="docs/screenshots/android-folders.jpg" width="240" alt="Android Folders screen with the status of each shared folder"> |

## Development

Build a package or run the test suite from source. See the [build guide](docs/build.md), [test guide](docs/testing.md), and [roadmap](docs/roadmap.md).

For the earlier coordinator and SFTP release, see the [legacy setup guide](docs/setup.md).

## License

[GNU GPL v3 only](LICENSE). See [NOTICE](NOTICE) for attribution and third-party licenses.
