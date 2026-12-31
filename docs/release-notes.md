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
