## 0.4.8

- Private server: choosing a version of a file that differs on the phone and the laptop works
  again when the phone keeps it on an SD card. It stopped with "source changed while hashing".
- If an earlier try already saved the copy that day, Syncslop uses it and does not add another.
- Private server: the status no longer says that the server sync service is not running while it is.
- These fixes are on the server. The phone and the laptop need no update for them.

## 0.4.7

Versions now have three numbers. 0.4.7 comes after 0.4.6.23 and installs over it.

- Android: sync starts again by itself after you restart the phone and unlock it. If it cannot
  start, Syncslop shows a notification, if you allow them.
- Android: first setup finishes when a Termux settings file was edited before, and keeps your
  version. It no longer waits forever, and a repeated tap does not start a second install.
- Android: after an interruption, **Resume sync with Termux** on Home brings sync back.
- Android: the setup button is near the top and stays in place when a message appears or goes.
- Pairing: if the other device is asleep or out of reach, Syncslop keeps trying until the
  invitation expires. You no longer need to enter the code again.
- Linux: installing without WebKitGTK no longer ends in an error. Sync runs, and the message
  names the packages that the window needs.

## 0.4.6.23

- Syncslop no longer syncs Git's own data: any `.git` folder, or the `.git` file of a
  worktree or submodule. There is nothing to configure. `.gitignore`, `.gitattributes`,
  `.gitmodules`, `.github` and bare repositories still sync.
- Nothing is deleted. The `.git` data on each device stays there, and old Git conflicts and
  retries disappear by themselves. Other conflicts stay open for you to choose.
- With a private server, only the server needs the update. Between devices, update each one.
- Vault backups still include `.git`.
- Use `git push` and `git pull` to share commits between devices.
  [What this means for existing folders](https://github.com/eldiegoveliz/syncslop/blob/main/docs/setup.md#git-repositories).

## 0.4.6.22

- When a file is different on the phone and the laptop, choose which **content** to use:
  **Use the phone version** or **Use the laptop version**. Each choice sits under that
  version's size and date. The chosen content replaces the file on both devices.
- The other version is never lost. It is saved first as a separate copy with its own name,
  and that copy also syncs to both devices.
- If either file changed since you compared them, nothing is changed and Syncslop asks you
  to compare again.
- In device-to-device sync, each version shows its device, size and date with its own
  **Use this version** button, in English and Latin American Spanish. The replaced file goes
  to that device's trash for 30 days.
- `syncslop status` shows the last contact with each device from its transfers, even when
  the phone does not share diagnostics.

## 0.4.6.21

- Android no longer stays on **Checking your sync…** when the private server cannot be
  reached. It says what it knows: no connection, no active VPN, a silent server, or a
  server that refused the phone.
- When the server uses a Tailscale-style address and no VPN is active, the app offers
  **Open Tailscale**. Other servers never ask for Tailscale.
- **Try again** checks at once. The app also checks by itself when the network or VPN
  changes and when you return to it. Pairing is kept.
- The laptop shows **Not confirmed** until the server answers, instead of looking offline.

## 0.4.6.20

- Linux servers can run as **Bridge**, **Vault**, or both, with `status`, `doctor`,
  `update`, and `rollback`. See `docs/server.md`.
- Older bridge servers can move to the signed release with their queue, waiting
  phone files, history, and pairing in place. A failed move returns to the older services.
- Pairing needs one code when both devices can reach each other. Syncslop says
  **Connected** only after a real connection, and offers a retry or the reply code.
- An expired, half-finished pairing can be repeated.
- An idle server no longer reads its whole transfer history twice a second.
- A server refuses to start with missing history, an unmounted queue, or a second
  scheduler for the same queue.

Syncslop device releases include a signed Android helper with a matching signed
Termux engine, a Windows x64 package with its runtime, separate Linux and Termux
packages, corresponding source, signed metadata, and checksums.

Android offers Manual, External / Obtainium, and Built-in dashboard update modes.
The Termux engine has its own explicit update choice. Installing an APK does not
silently replace the separately installed engine. Saved settings, pairing,
queued work, command journals, approvals, and partial transfers survive engine
activation and recovery.

Project source is GPL-3.0-only. Earlier MIT and third-party notices are retained.
See `docs/updates.md`, `docs/build.md`, and `docs/licensing.md` in the source
archive for installation, signing, update recovery, and license details.

Beta releases are prereleases. Native Windows checks run in CI. Physical Android
screen-off, permission, and reboot behavior remains unverified on hardware.
