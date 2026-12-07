# Install Syncslop on Windows

1. Extract the entire reviewed `syncslop-windows.zip`. Keep its files together.
2. Double-click **Install-Syncslop.cmd** in the extracted folder.
3. Choose how to use this laptop:
   - **Keep backups from my phone on this laptop** receives phone backups. It does not share a laptop folder.
   - **Back up a folder from this laptop** sends the selected laptop folder to another device as a backup.
   - **Keep a folder the same on both devices** synchronizes changes and deletions in both directions.
4. Choose storage on a drive with enough space for your backups or files.
5. Review the selected role, folders, and login-startup setting. Choose **OK** to install, or **Cancel** to leave configuration unchanged.
6. Open **Syncslop** from its desktop shortcut. Choose a connection, then pair your other device.

Installation needs no administrator permission or separate Python installation.
The kit includes a private Python runtime and its TLS dependencies. Installing a
missing VPN client can ask for administrator permission later.

Keep backup storage on a drive available whenever Syncslop runs. Transfer data
and trash also use that storage. For laptop backups or two-way sync, an existing
source folder must be separate from Syncslop storage. Two-way sync can instead
use the `files` folder inside that storage.

The app and its private settings live in `%LOCALAPPDATA%\Syncslop`. The installer
creates a desktop shortcut and starts Syncslop at login. You can delete the
extracted kit after installation.

## Install without prompts

In PowerShell, open the extracted folder and run this command to receive phone
backups without sharing a laptop folder:

```powershell
.\Install-Syncslop.ps1 -SetupMode ReceiveVault -SyncslopRoot 'D:\Phone Backups' -NonInteractive
```

Replace the storage path with your own. Add `-NoStartup` to skip login startup,
or `-NoDesktopShortcut` to skip the desktop shortcut. `-InstallDir` selects the
private app location. `-ShortcutRoot` redirects shortcuts for an installation
test. `-CollectionRoot` selects the source folder for `SendDirect` or `Sync`.

## Install again or recover

Run **Install-Syncslop.cmd** again from a reviewed kit. If the app is already
configured, setup keeps your folders, pairing, and settings without asking you
to choose them again. A new storage argument does not move an existing install.
Use the same `-InstallDir` if you originally chose a custom app location.

Signed installations keep their active engine when setup runs again. Open
Syncslop and use **Check for updates** to install a signed engine update.

If setup stops, its message stays visible. Read the reason, check that the entire
ZIP was extracted, then run the installer again. Canceling setup does not remove
an existing installation. Native ARM64 and 32-bit Windows are not supported by
this x64 kit.
