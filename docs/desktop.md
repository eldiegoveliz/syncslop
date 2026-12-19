# Syncslop desktop preview

The app opens its own window using WebView2 on Windows and WebKitGTK on Linux.
Closing the window keeps syncing. Use **Stop Syncslop** to stop the peer.

## Review deletions

Use **Recover** for deletions on this device. If you use the private server,
choose **Review server deletions** on Home. Existing Linux reporter pairing
is reused. To connect a different server, open **Devices → Private server**
and enter its address and a fresh laptop setup code.

Check the paths and destination devices on every page. Approve only if all
items should be removed. An approval applies to that exact plan. Sync checks
the files again and waits for both agents to confirm trash support. If the
plan changed or the connection dropped, refresh and check its current state.

These are unsigned, locally built preview kits. They establish no release update
trust. The `0.4.6.11` filename identifies this UI preview; the shared engine's
release identity comes from the integrated source, not this package label.

## Windows 10 x64

1. Extract the whole `syncslop-0.4.6.11-windows-x64.zip` archive.
2. Double-click **Install Syncslop.cmd**. No administrator access is needed.
3. Reopen **Syncslop** from the desktop or Start menu. Pair a device and choose
   folders in the dashboard.

The kit contains official CPython 3.13.16 embedded x64 and pinned TLS wheels;
installation works offline. It installs into `%LOCALAPPDATA%\SyncslopDesktop`.
Files use `%USERPROFILE%\Syncslop Desktop\files`. The desktop window needs the Microsoft Edge WebView2 Runtime. It uses a dedicated profile.

Optional login startup and alternate locations, from PowerShell in the extracted
**Syncslop Desktop** directory:

```powershell
.\desktop\install-windows-desktop.ps1 -Autostart
.\desktop\install-windows-desktop.ps1 -InstallDir 'D:\Apps\Syncslop' -DataDir 'D:\Syncslop Files'
```

`-PythonExe` accepts a compatible native x64 Python 3.11 or 3.13 instead of the
bundled runtime. `-NoWindow` installs without opening the UI. The runtime and TLS
archive hashes are checked before use. Windows may mark an unsigned download;
review the source and local checksum before running it. No Authenticode signing,
MSI, store registration, 32-bit, or ARM64 build is supplied.

## Arch Linux

### Enable updates on an existing 0.4.6.8 or 0.4.6.9 preview

Close the desktop window. Download [the one-time update helper](https://github.com/eldiegoveliz/syncslop/releases/download/v0.4.6.11/syncslop-update.pyz) and run `python3 -I ~/Downloads/syncslop-update.pyz` as the same user who installed Syncslop. The helper targets the default per-user installation. It installs the signed 0.4.6.11 engine, pins its release key and restarts the worker. Existing folders, login preferences and pairing stay in place.

Reopen Syncslop and use **Devices → App updates → Check for an update**. Choose **Install verified update** when a newer release is available. Reopen the app after the worker restarts. Updates require a click. Avoid rerunning the preview installer over an installation with signed updates enabled.

### New installation

Install dependencies with your normal package manager:

```sh
sudo pacman -S --needed python openssl python-gobject webkit2gtk-4.1
```

Extract `syncslop-0.4.6.11-arch-linux.tar.gz`, open its **Syncslop Desktop**
directory, then run:

```sh
./Install\ Syncslop.sh
```

Open **Syncslop** from your applications menu afterward. For login startup:

```sh
./Install\ Syncslop.sh --autostart
```

The installer uses the current user only, with no root privileges. App and private
state live in `$XDG_DATA_HOME/syncslop-desktop` (default
`~/.local/share/syncslop-desktop`); the menu entry follows `$XDG_DATA_HOME` and
login startup follows `$XDG_CONFIG_HOME`. Files default to `~/Syncslop Desktop/files`.
For a new installation with a hidden data folder, use:

```sh
./Install\ Syncslop.sh --hidden-data
```

This stores files, bridge objects, and trash under `~/.Syncslop`. Show hidden
files in your file manager to open it (usually **Ctrl+H**). The visible folder
remains the default. `--hidden-data` and `--data-dir` cannot be combined.
Rerunning setup retains the saved data location, even with `--hidden-data`.
It never renames or moves existing data, and a new installation refuses a
populated hidden folder.

OpenSSL provides local TLS identities. The app window needs WebKitGTK 4.1 and Python GObject. This is an architecture-independent Python source kit with a
per-user installer, not a pacman package or a bundled Linux interpreter.

For alternate locations or a headless installation:

```sh
./Install\ Syncslop.sh --install-dir "$HOME/.local/share/sync-test" \
  --data-dir "$HOME/Syncslop Test Files" --no-window
python3 "$HOME/.local/share/sync-test/peer_desktop.py" \
  --install-dir "$HOME/.local/share/sync-test" status
```

Reinstalling from a newer reviewed kit stages a content-addressed release,
checks its real engine against disposable files, and activates it transactionally.
Existing config, pairing, approval records, and file locations are retained.
Private state is separate from files and from any older Syncslop installation.
Do not select a folder already managed by another active installation.
The extracted kit can be removed after installation.

## Stop and remove

On Linux use the app-menu **Stop syncing** action, or:

```sh
python3 "$HOME/.local/share/syncslop-desktop/peer_desktop.py" stop
```

On Windows use **Stop Syncslop** in the Start menu. Remove the Syncslop shortcuts
and optional login entry to prevent another launch. After stopping, remove the
private installation directory only if you intend to discard its pairing keys,
trash, backup history, and pending data. The selected file folder is separate.
On Linux the menu entry is `applications/syncslop-desktop.desktop` in the XDG data
directory, and optional startup is `autostart/syncslop-desktop.desktop` in the XDG
config directory. On Windows the optional login entry is **Syncslop Desktop** in
the user's Startup folder.

## Rebuild and verify

From a reviewed source export with the final dashboard integrated:

```sh
python3 tools/build_desktop_release.py \
  --output dist/desktop \
  --dependency-cache "${XDG_CACHE_HOME:-$HOME/.cache}/syncslop-desktop-build" \
  --download-dependencies
python3 tools/verify_desktop_release.py \
  --directory dist/desktop
```

Only the first build needs dependency downloads. Omit `--download-dependencies`
to rebuild offline from the verified cache. Use `--platform arch-linux` to build
without Windows inputs. File order, archive times, permissions, and gzip headers
are fixed; the same public inputs produce the same artifact hashes. The builder
copies an explicit allowlist, never a source directory or installed state. It
includes source and licenses, with no personal config, update signing identity,
embedded account credentials, Android assets, or phone data.

The verifier checks archive inventories and source hashes, extracts the Linux
kit, runs its actual install entry in temporary XDG directories, authenticates a
one-use dashboard session, reads the packaged dashboard assets over HTTP, tests
file capture and restart, and stops its worker. It validates desktop entries
when `desktop-file-validate` is available. Native Windows runtime, PowerShell,
shortcuts, and window behavior require a Windows host; Linux execution cannot
prove those. Run `python tools/verify_windows_desktop.py --kit PATH_TO_ZIP` on
Windows for the native installation and shortcut checks.
