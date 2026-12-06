#!/usr/bin/env python3
"""Rerun installed launcher bytes, local dashboard, restart and failed activation.

Uses a temporary public source bundle and private configuration on Linux or
Windows. Native PowerShell installation, shortcuts and embedded packaging have
their separate stricter verifier: tools/verify_windows_peer.py.
"""
import json
from pathlib import Path
import shutil
import sys
import tempfile
import urllib.request

SOURCE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(SOURCE), str(SOURCE / "desktop")]
import peer_platform as platform
import peer_windows_launcher as launcher


def main():
    with tempfile.TemporaryDirectory(prefix="syncslop-installed-runtime-proof-") as fixture:
        base = Path(fixture)
        source = base / "source"
        source.mkdir()
        for path in SOURCE.iterdir():
            if path.is_file() and path.suffix in (".py", ".html", ".css", ".js") and not path.name.startswith(("test_", "_test_")):
                shutil.copyfile(path, source / path.name)
        for name in ("peer_desktop.py", "peer_windows_launcher.py", "peer_windows_vendor.py"):
            shutil.copyfile(SOURCE / "desktop" / name, source / name)
        if (SOURCE / "vendor/windows").is_dir():
            shutil.copytree(SOURCE / "vendor/windows", source / "vendor/windows")
        install = platform.make_private_directory(base / "private")
        paths = platform.PrivatePaths.for_user(install)
        for name in ("peer_platform.py", "peer_windows_launcher.py", "peer_windows_vendor.py"):
            shutil.copyfile(source / name, install / name)
        collection = base / "data/files"
        collection.mkdir(parents=True)
        original = b"actual installed launcher bytes"
        (collection / "initial.txt").write_bytes(original)
        config = paths.state / "config.json"
        platform.durable_write_json(config, {"version": 1, "private_dir": str(paths.state),
            "secrets_dir": str(paths.secrets), "syncslop_root": str(base / "data"),
            "collections": [{"id": "files", "root": str(collection), "excludes": []}],
            "peers": [], "open_browser": False})
        try:
            manifest = launcher.install_source(install, source, Path(sys.executable), config)
            candidate = launcher.activate(install, manifest)
            current = launcher._health(candidate)
            assert current["running"] and current["device_id"]
            with urllib.request.urlopen(current["dashboard_url"] + "/api/health", timeout=5) as response:
                health = json.load(response)
            assert health["running"] and platform.process_matches(platform.process_identity(health["pid"]))
            assert launcher._run(candidate, "stop", capture=True).returncode == 0
            assert launcher._run(candidate, "start", capture=True).returncode == 0
            assert launcher._health(candidate)["device_id"] == current["device_id"]
            damaged = base / "failed-source"
            shutil.copytree(source, damaged)
            application = damaged / "peer_app.py"
            original_app = application.read_text(encoding="utf-8")
            boundary = original_app.index("if __name__ ==")
            failure = "\nif __name__ == '__main__' and __import__('sys').argv[-1:] == ['start']:\n    raise SystemExit(73)\n"
            application.write_text(original_app[:boundary] + failure + original_app[boundary:], encoding="utf-8")
            failed = launcher.install_source(install, damaged, Path(sys.executable), config)
            try:
                launcher.activate(install, failed)
            except RuntimeError:
                pass
            else:
                raise AssertionError("Failed release unexpectedly started")
            restored = launcher._read_manifest(install)
            assert restored["version"] == manifest["version"]
            assert launcher._health(restored)["running"]
            assert launcher._health(restored)["device_id"] == current["device_id"]
            assert (collection / "initial.txt").read_bytes() == original
            print(json.dumps({"platform": sys.platform, "staged_durable_bytes": True,
                "installed_offline_dashboard": True, "restart": True, "failed_activation_rollback": True}))
        finally:
            if (install / "activation.json").exists():
                result = launcher._run(launcher._read_manifest(install), "stop", capture=True)
                if result.returncode:
                    raise RuntimeError("Fixture worker could not be stopped")


if __name__ == "__main__":
    main()
