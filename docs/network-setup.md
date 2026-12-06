# Network setup integration

`network_setup.py` provides reusable setup functions for the local installer and
APK handoff. It has no dependency on the legacy installer and does not run SSH
commands. Its defaults inspect existing VPN or LAN connections.

Present three choices: **Connect automatically**, **I already have a working VPN
or LAN**, and **Host Headscale ourselves**. Map these to `connect`, `existing`,
and `host`. Keep `existing` selected until the user chooses automation. These
choices establish network reachability; Headscale coordinates device identities
and addresses and does not store sync files or offline queues.

## Installer calls

```python
from network_setup import NetworkConfig, plan_network, apply_network, network_status

config = NetworkConfig(
	choice="existing",
	state_dir=private_device_state / "network",
	endpoint_urls=(selected_peer_health_url,),
)
plan = plan_network(config)             # Read-only inspection, no file creation.
result = apply_network(plan)            # Reinspects prerequisites before changes.
status = network_status(config)         # Always reads the real client/endpoint.
```

Plans contain `config`, `discovery`, `steps`, `blockers`, and `actions`. All are
JSON-safe and contain credential paths rather than credential values. Save the
configuration in private device storage; do not ship runtime state in releases.
`apply_network` saves private `progress.json`, `manifest.json`, and per-action
files. It returns `phase`, `completed`, `actions`, `status`, and a safe `error`
when an operation fails. Phases are `ready`, `waiting_network`,
`waiting_local_action`, `blocked`, `failed`, and `staged`.

Permission options reflect the user's network choice. Once granted, preserve
them on resume instead of showing the same prompts again. Use
`repair_network(config)` to inspect and resume; it keeps `existing` inspect-only.
An inspect-only choice can become `connect` in the same state directory. A
managed host's address and installation paths are protected against accidental
retargeting; use a separate state directory for another installation.

`status` includes `device_addresses` (Tailscale IPv4/IPv6), `peers` with names and
addresses, `endpoint_health`, `connected`, `same_server`, and `control_reachable`.
Peer discovery is the local client's cached view and is not a sync coordinator
selection. A temporarily unavailable Headscale control server does not clear
cached addresses or restart an already running connection. The sync transport
must still verify actual endpoint health and peer identity.

## Connect automatically

Set `choice="connect"`, `server_url` to the supplied HTTPS base URL, and
`allow_login=True`. Set `allow_install=True` only when the user also authorizes
the missing official client installation. Login to another currently configured
control server is blocked until `replace_existing_login=True` is explicitly
selected; the module does not silently switch accounts.

On Linux, a missing client is installed from the official Tailscale signed apt
repository on Debian or Ubuntu. The repository key hash and client package
version are pinned. Other distributions return an actionable installation
requirement and can resume with their existing official client. The module does
not run downloaded shell installers. On native Windows, it downloads the
architecture-specific official MSI, verifies its pinned SHA-256 and trusted
Tailscale Authenticode signature, then invokes `msiexec.exe`. Existing clients
are discovered through PATH or the native Program Files installation. No WSL
installation is used. Administrator permission is needed for package installs;
existing client login can work under the account's normal client permission.
An explicitly elevated Linux invocation can resume its original `SUDO_UID`
user's private state without making the new credential files root-only.

Set `auth_key_file` to a user-owned private file, or supply a `secret_provider`
callback to `apply_network`. The callback reads a key from a local protected UI
or private stdin and returns it in memory. `store_secret(state_dir, "auth-key",
value)` provides private storage. On POSIX, files require mode 0600. On Windows,
generated state grants access to the current account, SYSTEM, and Administrators.
Supplied credential files reject other account or group access. Auth keys are passed to the
native client only as `--auth-key=file:<private path>`. Raw client output and
server error bodies are not copied into setup results or progress.

If no auth key is supplied, login returns a `complete_browser_login` action.
`read_action(state_dir, token)` retrieves its auth URL only inside the local UI.
Do not put that URL in telemetry, general application logs, or public output.
The same pending registration is reused on resume. For an expired browser
registration, wire a user-selected Retry button to `retry_browser_login`.

For administrator-backed enrollment, `HeadscaleAPI(server_url, api_key_file)`
calls the official REST API with the API key in an HTTP Authorization header.
`ensure_user(name)` selects an existing user; `create=True` explicitly permits
creation. `create_enrollment(user_id, output_file)` creates a nonreusable,
nonephemeral key with a 30-minute default expiry and writes it privately. The
return value contains only its ID, expiry, and file path. `expire_enrollment(id)`
revokes it. `pair_pending(user_id, auth_id_file)` approves a pending registration
through `/api/v1/auth/register`. Keys never enter process arguments. With
`api_key_file` in `NetworkConfig`, login can create and consume a short-lived
enrollment key for the selected existing `headscale_user` automatically.

## Android handoff

Android setup returns a stable `android_tailscale` action token. Its private
payload contains the official package ID, Play Store VIEW intent, package
launcher intent, server address, and local account setup instructions. Use
Android `PackageManager.getLaunchIntentForPackage("com.tailscale.ipn")` to open
an installed app; use the store intent when it is absent. Intent data contains
no auth key. If a preauth file exists, the APK may offer a deliberate local copy
action from that private file; it must never put a key in an intent URI.

The official app currently requires Settings → Accounts → Use an alternate
server. Preauth keys use the app's Accounts → Use an auth key action. The
module does not invent an unsupported Tailscale configuration deep link.
Android requires the person to approve the VPN permission on the device.

After that local flow, call `complete_android_handoff(config, token,
vpn_consent_confirmed=True, server_confirmed=True)`. Include a selected peer
health endpoint in `endpoint_urls`; the call verifies it before reporting
`ready`. The two confirmation values attest to actions observed or confirmed in
the APK; endpoint reachability by itself does not prove which VPN is active.

## Host Headscale ourselves

Run on the chosen reachable Linux systemd host with administrator permission,
`choice="host"`, and `allow_host=True`. A Windows or Android host choice returns
the Linux host requirement up front. There is no arbitrary remote shell flow:
for an existing server, provide the selected configuration and application
installer to the host's local setup. The user runs the same setup locally on
that host. Afterwards the other devices choose Connect automatically with its
HTTPS address and administrator-created one-use enrollment credentials.

Set a public domain in `server_url`, its assigned or NAT public IP in
`public_ip`, and any additional A/AAAA targets in `additional_public_ips`.
Every DNS address must be confirmed for the chosen reachable host. The module
checks DNS, architecture, administrator permission, systemd, target ownership,
and occupied listener ports before installing. DNS provisioning and firewall/NAT
access need the permissions of the domain and hosting provider; they cannot be
granted by local Python. The UI must show these concrete requirements and keep
the chosen setup when a requirement fails.

With `https_mode="caddy"`, confirm `public_ports_confirmed=True` after public
TCP ports 80 and 443 are allowed. An independent Caddy 2.11.7 component obtains
and renews HTTPS certificates. It has its own binary, config, service, and
certificate state; it never edits `/etc/caddy/Caddyfile` or an existing Caddy
service. Existing listeners on either port block this option.

With `https_mode="existing"`, first configure the existing trusted HTTPS proxy
for the server domain to `127.0.0.1:18080` (or `backend_port`). The proxy must
forward Tailscale's POST protocol upgrade. Set `proxy_confirmed=True` after that
configuration. The module checks the endpoint's trusted TLS before installation
and Headscale `/health` after startup. It also compares the public and local
Headscale Noise public keys to detect a proxy pointed at another server.
An existing reverse proxy remains under
its current owner's control.

Headscale 0.29.4 official amd64/arm64 binaries use pinned SHA-256 hashes. Caddy
official archives use pinned SHA-512 hashes. Generated config is checked with
the downloaded official `headscale configtest`; Caddy validates its config too.
The managed systemd units are `syncslop-headscale.service` and
`syncslop-network-https.service`. They use systemd dynamic users, private
persistent state directories, and restart after boot. The Headscale admin and
metrics listeners are not exposed publicly. Bootstrap generates the local API
key privately and creates the selected user through the loopback API. When
`allow_login=True`, that host can create its own one-use key and connect its
native Tailscale client. API keys have a 90-day expiry. The owned host's local
administrator setup renews a rejected or expired bootstrap key on resume and
keeps the previous bytes privately. Remote client setup reports expired admin
credentials to their owner and does not grant itself new administrator access.

File ownership is journaled before each replace. Unowned configs, units, and
binaries are refused. A new installation needs a new or empty dedicated
directory outside protected home directories. Prior managed bytes are kept in private backups. A
managed file edited outside setup is preserved and reported before applying or
rolling back. `rollback_network(state_dir)` stops only named owned services and
removes unchanged generated install files. It restores the original mode of
an existing empty installation directory and removes new directories only when empty.
It keeps Headscale databases,
certificate state, credentials, backups, and the existing Tailscale package and
login. It does not purge device identities or private user data.

For review, set `system_root` and `host_root` to temporary staging directories.
This renders and validates the actual pinned artifacts and returns `staged`
without calling systemd, installing packages, or creating a running host. A
staged result is never presented as a working server.

## Verification and official references

`python3 -m unittest -v tests.test_network_setup` exercises real temporary client
executables, secret-free argv, reruns, local HTTP endpoint health, persistence,
account-switch requirements, interrupted writes, Android consent, and rollback.
To verify the current server itself, supply an already downloaded, checksum
verified official binary:

```sh
HEADSCALE_TEST_BINARY=/private/tmp/headscale python3 -m unittest -v tests.test_network_setup
```

The test checks the binary hash, runs offline `configtest`, and starts a new
temporary loopback-only Headscale to exercise real API user creation, enrollment,
and revocation. `NETWORK_DOWNLOAD_TEST=1` also executes verified
Headscale/Caddy downloads, staged application, artifact validation, safe rerun,
and rollback. No verification uses an installed personal server or credentials.
Windows argument generation is covered at an executable boundary on Linux.
The test suite also checks private credential ACLs on native Windows. Native
MSI installation, UAC, and VPN networking require a Windows runner or device.
Android consent needs an actual Android device.

The implementation was checked against official sources on 10 October 2026:

- [Headscale stable releases](https://github.com/juanfont/headscale/releases/tag/v0.29.4), [installation](https://headscale.net/stable/setup/install/official/), and [versioned configuration](https://github.com/juanfont/headscale/blob/v0.29.4/config-example.yaml).
- [Headscale API](https://headscale.net/stable/ref/api/) and [0.29.4 generated REST schema](https://github.com/juanfont/headscale/blob/v0.29.4/gen/openapiv2/headscale/v1/headscale.swagger.json).
- [Windows client connection](https://headscale.net/stable/usage/connect/windows/) and [Android client connection](https://headscale.net/stable/usage/connect/android/).
- [Tailscale CLI](https://tailscale.com/docs/reference/tailscale-cli), [Linux installation](https://tailscale.com/docs/install/linux), [native Windows MSI](https://tailscale.com/docs/install/windows/msi), and [versioned private auth-key-file support](https://github.com/tailscale/tailscale/blob/v1.104.1/cmd/tailscale/cli/up.go).
- [Caddy service configuration](https://caddyserver.com/docs/running) and [Headscale reverse proxy requirements](https://headscale.net/stable/ref/integration/reverse-proxy/). Headscale labels its reverse proxy page community-maintained; the rendered Caddy config is also checked with the official Caddy binary.
