# Syncslop product direction

Syncslop aims to give people one setup flow, folder selection, and a dashboard
for sync controls, deletion approval, recovery, and updates. The first public
candidate is a Linux and Termux alpha. Later stages below are planned work.

## Complete the guided alpha

- Verify installation, repair, upgrades, and rollback on clean Linux hosts.
- Keep existing Headscale configuration and personal folders intact.
- Pair the two devices and review their first merge in the dashboard.
- Copy missing files without initial deletions. Stop on conflicting contents.
- Verify local trash, restoration, and independent reporting on physical devices.
- Build the Android companion in GitHub Actions with signing keys outside source.

The alpha uses a reachable coordinator and an existing restricted SFTP account.
The Android companion uses Termux for synchronization. These requirements remain
visible during setup until later stages replace them.

## Support Windows and native Android

Provide a Windows installer and an Android app with its own sync engine.
Use the same pairing, folder review, and repair flow across platforms. Verify
filename and case collisions, background transfers, reboot recovery, and updates
on real devices. Android still requires its local permission and folder prompts.

## Sync when there is no VPS

Give each device its own identity and durable record of pending transfers.
Start with authenticated direct sync on the same local network. For remote sync,
support existing Headscale and optional setup-managed Headscale on reachable
Linux hosts. A laptop can host the services when its network and uptime permit.

An offline laptop cannot send files that exist only on that laptop. Offer an
optional always-on file queue for devices whose online periods do not overlap.
Headscale and network relays do not retain pending file contents.
Do not rely on a phone as a permanent server or share one Headscale database
between two active servers.

## Handle large existing folders

Show the inventory, transfer bytes, free space, and conflicts before the first
merge. Preserve both conflicting versions after that behavior is implemented.
Show verified progress in the dashboard and Android notifications. Add pause,
resume, Wi-Fi, charging, and metered-network preferences.

Resume completed files after a disconnect before adding resume within one large
file. Keep local trash outside synced folders and verify access to both the
selected folder and its recovery location.

## Make setup repairable

Keep one installer entry point, with saved progress and health checks for each
component. Ask for a network, installation, or permission action only when the
platform requires it. Test interrupted setup and upgrades before advertising
automatic Headscale deployment or coordinator failover.
