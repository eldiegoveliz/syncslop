# Build and verify the alpha

Python 3.11 or newer runs the engine using the standard library. Linux and
Termux are the current targets; the Android app is a companion to Termux, not
a native synchronization engine. OpenSSH is required for actual SFTP transfers.

Run the portable checks from a source checkout:

```sh
python3 -m unittest discover -v
python3 tools/verify_file_lifecycle.py
python3 tools/benchmark_queue_idle.py
python3 tools/verify_startup_diagnostics.py
python3 tools/verify_watch_startup.py
python3 tools/verify_trash_locks.py
python3 tools/check_android_policy.py
```

The signature tests create disposable test keys in temporary directories. They
do not need a live service, personal configuration, or production artifacts.
The Java policy check requires a JDK. The optional desktop launcher check needs
PyGObject and `desktop-file-validate`.

The trash lock check runs two independent processes against disposable folders.
It injects unsupported locking on the external payload filesystem and verifies
that both writers share a private lock while preserving the original files.

The [file lifecycle check](testing.md) creates two temporary device roots and
exercises the actual agents, coordinator, and trash implementation. It checks
retained file contents and advances only the cleanup function's test clock.
It does not change device folders or the system clock.

GitHub Actions runs these checks and compiles the Android helper on GitHub's
hosted runners. Each successful **Check alpha** run uploads source, agent,
web, and Android build artifacts. The Android check artifact is unsigned and
uses disposable update trust; it is a compilation proof, not an update for an
existing installation.

**Publish signed device release** runs the full portable, Android, browser, and
native Windows checks before signing. A matching version tag publishes one GitHub
Release. A manual main-branch dispatch builds CI artifacts for review only.
`release.json` defines the display version and shared monotone engine/APK code.
Run `python3 tools/release_manifest.py` to check the Python metadata, manifest,
GPL text, and notices. Stable tags use `vX.Y.Z`; beta tags use `vX.Y.Z-beta.N`.
Configure the `release` environment with these secrets before running it:

- `SYNCSLOP_AGENT_PRIVATE_KEY_PEM`
- `SYNCSLOP_AGENT_PUBLIC_KEY_JSON`
- `SYNCSLOP_APK_KEYSTORE_BASE64`
- `SYNCSLOP_APK_KEYSTORE_PASSWORD`
- `SYNCSLOP_APK_KEY_ALIAS`
- `SYNCSLOP_APK_CERT_SHA256` (the established APK certificate fingerprint)

The workflow signs and verifies an exact asset inventory, then uploads all
assets to a draft GitHub Release before publishing it. Beta releases are
prereleases and never become Latest. It refuses to overwrite a published
release. Installing or serving the files is a separate step. Preserve the signing identities and check client
bundle compatibility before replacing a personal deployment. A source export
with its own update trust does not automatically become a compatible update
for an older installed app or agent.

For an Android-only release, build from the reviewed commit on `main` and use
the APK signing certificate from the latest stable Android release. Check the
package, version code, and signing certificate before uploading. Attach
`syncslop-android.apk`, the matching source archive, and `SHA256SUMS` to a
draft release targeting that commit. Verify the uploaded checksums, then
publish the release as **Latest**. Keep the APK filename fixed for Obtainium.

Create your own signing identity outside the checkout. Back up the private key;
installed clients must retain the public identity when accepting future updates.
The source includes no preselected update authority and never imports a private
deployment key. Use a separate key for any public release.

```sh
python3 tools/generate_release_key.py \
  --private-key "$HOME/.local/share/syncslop-signing/agent.pem" \
  --public-key "$HOME/.local/share/syncslop-signing/public.json"
python3 tools/build_agent_release.py \
  --signing-key "$HOME/.local/share/syncslop-signing/agent.pem" \
  --public-key "$HOME/.local/share/syncslop-signing/public.json"
python3 tools/build_web_release.py
python3 tools/build_laptop_launcher.py
```

Agent and web ZIPs use a fixed file order, timestamp, and permissions. Agent
metadata defaults to timestamp zero; use `SOURCE_DATE_EPOCH` or `--created-at`
when a dated release is required. Signing verifies the supplied key pair before
writing the bundle. No mutable state, device credentials, SSH key, or config is
included. For direct source use, set `SYNCSLOP_RELEASE_PUBLIC_KEY` to an external
public JSON key; a built agent has the selected public key embedded.

For Android, install Android SDK Platform 35 and Build Tools 35.0.0 using the SDK
manager and accept their licenses. A JDK with `javac` is required. Supply the SDK
directory and public agent key explicitly:

```sh
python3 tools/build_reporter_apk.py --sdk "$ANDROID_SDK_ROOT" \
  --public-key "$HOME/.local/share/syncslop-signing/public.json"
python3 tools/verify_termux_helper.py --sdk "$ANDROID_SDK_ROOT"
```

The default APK is unsigned and cannot be installed as a release. To build a
signed APK, provide an existing external `--keystore`, `--password-file`, and
`--alias`. Keep that identity stable for updates; a differently signed APK does
not replace an installed app. The Android builder never creates signing keys.
The helper supports Android 8 or newer (API 26) and targets API 35. Successful
host builds and handoff checks do not establish screen-off or reboot behavior
on a physical phone.

The Termux handoff check downloads an Android-compatible JSON test dependency
into the user's cache only when absent and verifies its pinned SHA-256 digest.
The Android SDK, JDK, JSON dependency, and OpenSSL are external build inputs and
are not vendored in the source archive. Their licenses remain their own.

Before distributing built files, check their actual contents against this
checkout. Install Gitleaks separately and pass its executable path if needed:

```sh
python3 tools/verify_release_artifacts.py \
  --agent dist/syncslop-agent.zip --metadata dist/syncslop-agent.json \
  --public-key "$HOME/.local/share/syncslop-signing/public.json" \
  --web dist/syncslop-web.zip --apk dist/syncslop-reporter.apk \
  --gitleaks gitleaks
```

This checks source bytes, selected trust, signatures, included licenses, and
publication patterns inside the artifacts. APK signature verification is also
performed by the signed Android build. Host checks do not prove installation or
background behavior on every supported device.

Device release asset names and installation instructions are in [updates.md](updates.md).
The release bundle check is rerunnable after building the files:

```sh
python3 tools/package_release.py --directory dist --tag v0.4.0-beta.2 \
  --public-key /path/to/independently-trusted-public.json
```

To prepare the signed inventory, add `--signing-key /external/path/agent.pem`.
The output directory must contain exactly the approved assets; an unsigned APK,
a missing source archive, or a mismatched bundled engine fails the check.
Use `apksigner verify --print-certs` to verify the APK itself and compare the
certificate with an independently recorded fingerprint. The public key beside
a download is informational until you establish trust independently.

The repository can remain private during review. Ordinary Obtainium access
requires public release pages and a published APK; changing visibility is a
separate maintainer decision. No production release is created by these docs.
