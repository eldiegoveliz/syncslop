#!/usr/bin/env python3
"""Install/probe/uninstall an owned official MSI on a disposable Windows runner.

Requires an elevated GitHub Actions runner and explicit --allow-machine-install.
It never logs in, replaces an existing client, or claims an overlay connection.
Ordinary Windows users still approve their OS administrator consent screen.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import time


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--allow-machine-install", action="store_true")
    args = parser.parse_args()
    if os.name != "nt":
        parser.error("This proof requires actual native Windows")
    if not args.allow_machine_install or os.environ.get("GITHUB_ACTIONS") != "true":
        parser.error("Use only a disposable GitHub Actions runner with --allow-machine-install")
    sys.path.insert(0, str(args.source.resolve()))
    import network_setup as network
    from peer_platform import make_private_directory

    class RecordingRunner(network.CommandRunner):
        def __init__(self):
            self.commands = []

        def run(self, argv, **kwargs):
            self.commands.append([str(value) for value in argv])
            return super().run(argv, **kwargs)

    runner = RecordingRunner()
    if not runner.privileged():
        parser.error("Actual MSI proof needs an elevated disposable runner; UAC consent cannot be automated")
    with tempfile.TemporaryDirectory(prefix="syncslop-windows-network-proof-") as directory:
        root = make_private_directory(Path(directory) / "private-network")
        cfg = network._config(network.NetworkConfig(choice="existing", platform="windows",
                              state_dir=root, allow_install=True, allow_login=False))
        if network._client(cfg, runner):
            raise RuntimeError("Runner already has a client; refusing installation or removal")
        manifest = {"version": 1, "files": {}, "config": cfg}
        try:
            network._install_client(cfg, runner, manifest, root)
            assert manifest.get("client_installed_by_setup")
            assert any(Path(command[0]).name.lower() == "msiexec.exe" and "/i" in command for command in runner.commands)
            binary = Path(network._client(cfg, runner))
            assert binary.is_file()
            version = runner.run([binary, "version"], timeout=10)
            assert version["code"] == 0 and network.TAILSCALE_VERSION in version["stdout"]
            deadline = time.monotonic() + 30
            while True:
                status = network.network_status(cfg)
                if status["daemon_available"]:
                    break
                assert time.monotonic() < deadline, "Installed native daemon did not become discoverable"
                time.sleep(0.5)
            assert status["client_installed"] and not status["connected"]
            assert not status["device_addresses"] and not status["peers"]
            before = hashlib.sha256(binary.read_bytes()).hexdigest()
            guarded = RecordingRunner()
            previous = {}
            network._install_client(cfg, guarded, previous, root)
            assert not guarded.commands and not previous.get("client_installed_by_setup")
            assert hashlib.sha256(binary.read_bytes()).hexdigest() == before
            report = {"native_windows": True, "official_msi_installed": True,
                      "native_cli_version": network.TAILSCALE_VERSION,
                      "daemon_discovered": True, "existing_client_preserved": True,
                      "login_attempted": False, "overlay_connection_verified": False}
        finally:
            # The exact pinned MSI just installed identifies the owned product;
            # no pre-existing binary was accepted and no wildcard is used.
            if manifest.get("client_installed_by_setup"):
                msi = root / ("tailscale-setup-" + network.TAILSCALE_VERSION + "-" + network._arch() + ".msi")
                assert msi.is_file()
                assert hashlib.sha256(msi.read_bytes()).hexdigest() == network.WINDOWS_SHA256[network._arch()]
                result = runner.run(["msiexec.exe", "/x", msi, "/quiet", "/norestart"], timeout=180)
                assert result["code"] in (0, 3010), "Owned MSI cleanup failed"
                assert not network._client(cfg, runner), "Owned client remained after uninstall"
        print(json.dumps({**report, "owned_installation_removed": True}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
