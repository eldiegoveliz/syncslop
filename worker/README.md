# Private-server sync worker

The worker that the phone (Termux) and laptop run against a private Syncslop
server. It is a separate line from the repository's root `device_agent.py`,
which serves the public desktop installer.

- `device_agent.py`, `bridge_client.py`, `cloud.py`, `reporter.py`: the
  production worker, without deployment defaults. Pass `--host` explicitly.
- `device_manager.py`, `local_trash.py`, `resource_report.py`: shared with the
  public tree.
- `release_key.json`: the public key that devices pin to verify worker bundles.

## Releases

`AGENT_VERSION` and `MANAGED_VERSION` always match and only increase; devices
skip a bundle that is not newer.

The bundle is reproducible:

    python3 tools/build_agent_release.py --source worker \
        --public-key worker/release_key.json --signing-key <private key> --created-at 0

The private key never leaves the machine that holds it. The signed
`release/syncslop-agent.zip` and `.json` are committed here and reused by every
APK build until the worker changes. The APK build rebuilds the bundle from this
folder and refuses a signed archive whose bytes differ.

The Android app installs the bundled worker through Termux after an app update,
without the server and without diagnostic sharing, through `install_local` in
`device_manager.py`. It keeps folders, config, pairing and the paused or running
choice, and restores the previous worker if the new one does not start.

Before it stops a running worker for an update or a folder change, the manager
records that the worker must come back. If the process dies before the restart,
the next install, management run or boot restarts it. A paused worker stays
paused. While the app manages the worker, the manager does not fetch worker
updates from the server.

## Recovery copies

In direct mode with local trash, every file an incoming sync deletes or
replaces is kept in trash for 30 days. The replaced copy is verified against the
planned version first; if the file changed, or there is not enough space for the
copy, the change is refused and the file is left as it is.
