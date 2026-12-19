# Install and update device releases

Download Android and Windows builds from [Syncslop Releases](https://github.com/eldiegoveliz/syncslop/releases).

## Android 0.4.6.11

- [Download the signed APK](https://github.com/eldiegoveliz/syncslop/releases/latest/download/syncslop-android.apk).
- Add `https://github.com/eldiegoveliz/syncslop` as the GitHub source in Obtainium.
- The APK includes the matching Termux engine. Follow [Android setup](android-setup.md) to set it up.
- Choose **Settings → Language → Español (Latinoamérica)** to use the app in Latin American Spanish.

## Windows x64 0.4.6.11

1. [Download the Windows x64 ZIP](https://github.com/eldiegoveliz/syncslop/releases/latest/download/syncslop-windows.zip).
2. Extract the entire ZIP, open **Syncslop Desktop**, and double-click **Install Syncslop.cmd**.
3. Open the **Syncslop** desktop shortcut and follow the [desktop guide](desktop.md).

This unsigned desktop kit requires WebView2 and includes Python and TLS dependencies. It uses a separate installation from the older signed Windows bootstrap. Verify the downloads against the [release checksums](https://github.com/eldiegoveliz/syncslop/releases/latest/download/SHA256SUMS).
See [Build and verify the alpha](build.md) for other build targets.

## Arch Linux 0.4.6.11

Extract the [Arch desktop kit](https://github.com/eldiegoveliz/syncslop/releases/download/v0.4.6.11/syncslop-0.4.6.11-arch-linux.tar.gz) and run **Install Syncslop.sh**. For a new installation with hidden storage, see the [Linux desktop guide](desktop.md).

## Multi-platform build workflow

The signed GitHub Actions workflow can build all the packages below when
Actions and release signing are configured. It publishes on a matching
version tag after its checks pass. A manual workflow run builds artifacts
for review.

The multi-platform workflow builds these device packages:

| Device | File | Installation |
| --- | --- | --- |
| Android 8+ | `syncslop-android.apk` | Install the signed APK, then use **Allow and set up** with Termux 0.109+ |
| Windows x64 | `syncslop-windows.zip` | Extract, review the release, then run `Install-Syncslop.cmd` |
| Linux | `syncslop-linux.zip` | Extract and install the signed bundle with Python 3.11+ and OpenSSL |
| Termux | `syncslop-termux.zip` | Install through the APK, or extract and install the signed bundle with Termux Python and `openssl-tool` |

Linux and Termux packages share the portable engine. They have separate signed
metadata and download addresses. Windows includes its pinned Python runtime and
TLS wheels. `syncslop-source.tar.gz` contains the corresponding source and build
scripts for all devices. `syncslop-agent.zip`, `syncslop-web.zip`, and
`syncslop-install-laptop` support existing dashboard deployments.

The Windows ZIP bootstraps a new installation. To update an existing signed
Windows installation, open its local page, choose **Updates**, and upload
the portable engine metadata followed by its matching ZIP. For this release these are `syncslop-peer.json` and `syncslop-peer.zip`.
This portable engine update uses the existing Windows runtime and trust pin.
Rerunning the original bootstrap keeps the active signed release in place.

## Verify a multi-platform download

1. Obtain the release public key through a channel you trust independently.
2. Extract the corresponding source archive in a temporary directory.
3. Put all release assets in a separate directory.
4. Run the inventory verifier from that source checkout:

   ```sh
   python3 tools/package_release.py --directory /path/to/downloads \
     --tag v0.4.0-beta.2 --public-key /path/to/trusted-public.json
   ```

The signed `release-manifest.json` binds the version, source commit, asset names,
sizes, and checksums. `SHA256SUMS` lists hashes without local paths;
`SHA256SUMS.sig` authenticates that list with the release key. The public key
download alone does not establish who signed the files. Use Android's APK
signature check and the established certificate fingerprint for app upgrades.

For a manual Linux or Termux installation, keep the ZIP and its signed JSON
beside the extracted package. Run this from the extracted package, replacing
`linux` with `termux` on Termux:

```sh
python3 peer_installer.py install --bundle /path/to/syncslop-linux.zip \
  --metadata /path/to/syncslop-linux.json --public-key /path/to/trusted-public.json
```

The unsigned-source `install-peer.sh` route requires a reviewed checkout. The
signed bundle route records the release's actual monotone version. Later
updates use the same saved device identity, configuration, and trust pin.

## Choose the Android app updater

Open **Updates** in Syncslop and select one mode:

- **Manual** is the default. A dashboard check runs only when you tap
  **Check dashboard app update now**. You can also install a release APK yourself.
- **External / Obtainium** gives app updates to your external installer.
  Syncslop's dashboard updater stops checking and abandons its pending install.
- **Built-in dashboard updater** uses the configured private dashboard.
  Enable **Check dashboard app updates automatically** to opt into hourly checks.
  Android confirms installation. Turning this option off revokes a pending
  automatic check before installation.

Switching modes turns automatic dashboard checks off. Existing installations
without a selected mode default to Manual. No mode forces an upgrade or blocks
sync because an update is available.

### Add Syncslop to Obtainium

1. In Syncslop, select **External / Obtainium**.
2. In Obtainium, add `https://github.com/eldiegoveliz/syncslop` as a GitHub source.
3. Set the APK filename filter to `^syncslop-android\.apk$`.
4. Exclude prereleases for stable updates. To receive beta releases, include
   prereleases. Beta tags use a suffix such as `-beta.2`.
5. Let Obtainium check and install the APK when you choose.

[Obtainium's documentation](https://wiki.obtainium.imranr.dev/) describes its
GitHub filters and updater settings. Keep Android package `dev.syncslop.reporter`
and the original APK signing certificate for upgrades. A newly signed build
cannot replace an installation signed by a different key.

## Update the separate Termux engine

An APK upgrade changes the helper app. The engine runs separately inside
Termux, so the APK contains the matching signed engine ZIP and metadata.

1. Open Syncslop after upgrading the APK.
2. Tap **Check bundled engine version** to compare installed and bundled versions.
3. Tap **Install bundled engine / retry**, then confirm the update.
4. If Syncslop reports **waiting_stop**, use **Settings → Advanced device controls → Stop sync**, then
   tap **Install bundled engine / retry** again.

Current engines stop scheduling new work and finish the current outgoing batch.
The installer then stops the process gracefully; in-flight incoming requests
finish before the database closes. Older engines lack the idle control, so the
installer waits for an explicit stop. A 30-second drain lease expires if its
updater disappears, allowing sync to continue. A bounded worker returns after
one minute if the current batch is still busy; retry renews the request.

To consent to future matching engine updates, enable **Keep Termux engine
matched after app updates**. The next app open checks the bundled version and
can install it under this choice. This setting is independent of Obtainium,
which manages the APK only. Disable the setting to require confirmation for
future engine updates; an already accepted update retains its consent.

Return to Syncslop after a reboot or interrupted update to resume the saved
request. The app keeps the request ID before handing it to Termux. Retrying the
same request does not create another update. If activation already committed,
the updater recognizes the exact signed code and records completion. A failed
candidate restores the preceding source and configuration snapshot.

Engine activation replaces immutable source only. Device settings, pairing,
the command journal, held deletion approvals, outgoing data, and partial incoming
transfers remain in their saved directories. An older APK never downgrades a
newer engine automatically. **Restore previous release** is an explicit action.

Host proofs exercise signed activation, idle waits, old-engine stop, request
retry, retained state, and partial upload completion with tiny fixtures. Physical
Android permissions, background restrictions, screen-off, and reboot behavior
still require device testing.
