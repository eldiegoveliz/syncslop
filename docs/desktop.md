# Syncslop desktop preview

The Windows 10 x64 and Arch Linux kits run the actual standalone peer with the
shared Syncslop dashboard. Edge, Chrome, or Chromium opens it in a separate app
window. With other browsers, the dashboard opens in a normal browser window.
Closing the window keeps syncing; use **Stop Syncslop** to stop the peer.
No server deployment is needed.

These are unsigned, locally built preview kits. They establish no release update
trust. The `0.4.6.2` filename identifies this UI preview; the shared engine's
release identity comes from the integrated source, not this package label.

## Windows 10 x64

1. Extract the whole `syncslop-0.4.6.2-windows-x64.zip` archive.
2. Double-click **Install Syncslop.cmd**. No administrator access is needed.
3. Reopen **Syncslop** from the desktop or Start menu. Pair a device and choose
   folders in the dashboard.

The kit contains official CPython 3.13.16 embedded x64 and pinned TLS wheels;
installation works offline. It installs into `%LOCALAPPDATA%\SyncslopDesktop`.
Files use `%USERPROFILE%\Syncslop Desktop\files`. A separate private browser
profile keeps the app window independent of your ordinary browsing session.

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

Install dependencies with your normal package manager:

```sh
sudo pacman -S --needed python openssl chromium
```

Extract `syncslop-0.4.6.2-arch-linux.tar.gz`, open its **Syncslop Desktop**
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

OpenSSL provides local TLS identities. Chromium is optional when a default browser
is available. This is an architecture-independent Python source kit with a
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
