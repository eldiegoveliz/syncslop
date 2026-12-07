#!/usr/bin/env python3
"""Exercise native Windows primitives and an actually installed offline peer.

Run on a native Windows Python 3.11/3.13 runner after peer_app/peer_engine have
been merged. No real folders, live credentials or external peers are touched.
The standard-Python installation needs no network. To also prove the pinned
embedded-runtime package, supply its downloaded archive with --embedded-archive.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.parse
import urllib.request

SOURCE = Path(__file__).resolve().parents[1]


def invoke(command, *, timeout=60):
    result = subprocess.run(command, cwd=SOURCE, capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        # Fixture paths and public source names only. Do not dump environment or
        # credentials; application errors are retained in the private fixture.
        raise AssertionError("Command failed: " + str(command[0]) + "\n" + result.stdout[-3000:] + result.stderr[-3000:])
    return result.stdout


def launcher(install, action, python_exe):
    return invoke([str(python_exe), str(install / "peer_windows_launcher.py"),
                   "--install-dir", str(install), action])


def status(install, python_exe):
    value = json.loads(launcher(install, "status", python_exe))
    if not isinstance(value, dict):
        raise AssertionError("Installed application status is not an object")
    return value


def verify_installed_tls(install, activation, python_exe):
    import platform
    if platform.machine().upper() in ("ARM64", "AARCH64"):
        return {"available": False, "reason": "Pinned cryptography has no native Windows ARM64 wheel"}
    app = install / "releases" / activation["version"] / "app"
    assert (app / "vendor").is_dir(), "Windows x64 release lacks its offline pinned TLS wheels"
    probe = install / "cache/tls-native-probe.py"
    probe.write_text("""import json,socket,ssl,sys,threading
from pathlib import Path
app=Path(sys.argv[1])
sys.path[:0]=[str(app),str(app/'vendor')]
import cryptography,cffi,pycparser
from peer_tls import ensure_tls
assert cryptography.__version__=='50.0.2'
assert cffi.__version__=='2.0.0'
assert pycparser.__version__=='2.23'
tls=ensure_tls(Path(sys.argv[2]),'windows-verifier',['localhost','127.0.0.1'])
again=ensure_tls(Path(sys.argv[2]),'windows-verifier',['localhost','127.0.0.1'])
assert again['tls_fingerprint']==tls['tls_fingerprint']
server_context=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
server_context.load_cert_chain(tls['cert_file'],tls['key_file'])
listener=socket.socket()
listener.bind(('127.0.0.1',0))
listener.listen(1)
listener.settimeout(5)
errors=[]
def serve():
    try:
        connection,_=listener.accept()
        with server_context.wrap_socket(connection,server_side=True) as secure:
            assert secure.recv(100)==b'native Windows TLS bytes'
            secure.sendall(b'confirmed encrypted')
    except BaseException as error:
        errors.append(type(error).__name__)
    finally:
        listener.close()
thread=threading.Thread(target=serve,daemon=True)
thread.start()
context=ssl.create_default_context(cafile=tls['cert_file'])
with socket.create_connection(listener.getsockname(),timeout=5) as connection:
    with context.wrap_socket(connection,server_hostname='localhost') as secure:
        secure.sendall(b'native Windows TLS bytes')
        assert secure.recv(100)==b'confirmed encrypted'
thread.join(10)
assert not thread.is_alive() and not errors
print(json.dumps({'available':True,'native_handshake':True,'stable_certificate':True}))
""", encoding="utf-8")
    try:
        return json.loads(invoke([str(python_exe), str(probe), str(app), str(install / "secrets/verifier-tls")]))
    finally:
        probe.unlink(missing_ok=True)


def check_installed_peer(base, *, embedded_archive=None):
    from peer_platform import process_identity, process_matches
    install, data = base / "private", base / "Syncslop"
    collection = data / "files"
    collection.mkdir(parents=True)
    (collection / "initial.txt").write_bytes(b"initial native Windows file\n")
    command = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
               str(SOURCE / "install-windows.ps1"), "-SourceDir", str(SOURCE),
               "-InstallDir", str(install), "-SyncslopRoot", str(data),
               "-NonInteractive", "-ShortcutRoot", str(base / "shortcuts")]
    if embedded_archive:
        import platform
        architecture = "arm64" if platform.machine().upper() in ("ARM64", "AARCH64") else "amd64"
        expected = {"amd64": "97dae5274cc54867065e8d5a3226e48c35017ed332a0fdb0e27d5b5821961297",
                    "arm64": "790d097697a2020477549a6764d89d22194c88d6e42caebcb2db63791e004c94"}[architecture]
        if hashlib.sha256(embedded_archive.read_bytes()).hexdigest() != expected:
            raise AssertionError("Embedded archive does not match the official pinned runtime")
        cache = install / "cache"
        cache.mkdir(parents=True)
        shutil.copyfile(embedded_archive, cache / ("python-3.13.16-embed-" + architecture + ".zip"))
    else:
        command.extend(["-PythonExe", sys.executable])
    python_exe = Path(sys.executable)
    try:
        invoke(command, timeout=120)
        activation = json.loads((install / "activation.json").read_text())
        python_exe = Path(activation["python"])
        tls_evidence = verify_installed_tls(install, activation, python_exe)
        config = json.loads((install / "state/config.json").read_text())
        configured_collection = Path(config["collections"][0]["root"])
        configured_private = Path(config["private_dir"])
        # The runner's TEMP can contain a DOS short name that PowerShell
        # expands. Compare real directory identities, keeping the selected
        # folder invariant instead of requiring one spelling of its path.
        assert configured_collection.samefile(collection), (configured_collection, collection)
        assert configured_private.samefile(install / "state"), (configured_private, install / "state")
        private_path, data_path = configured_private.resolve(), data.resolve()
        assert private_path != data_path and private_path not in data_path.parents and data_path not in private_path.parents
        current = status(install, python_exe)
        assert current["running"] is True
        assert current.get("device_id"), "Stable peer identity was not persisted"
        first_identity = current["device_id"]
        dashboard = urllib.parse.urlparse(current["dashboard_url"])
        assert dashboard.scheme == "http" and dashboard.hostname in ("127.0.0.1", "localhost", "::1")
        health_url = urllib.parse.urlunparse(dashboard._replace(path="/api/health", query="", fragment=""))
        with urllib.request.urlopen(health_url, timeout=5) as response:
            health = json.load(response)
        assert health["running"] is True
        worker_identity = process_identity(health.get("pid", 0))
        assert worker_identity and process_matches(worker_identity), "Health is not backed by a live worker"
        # This bypasses the developer checkout: every command uses installed
        # bootstrap/runtime/source. First-use status and real HTTP both work.
        (collection / "nested").mkdir()
        (collection / "nested/later.txt").write_bytes(b"captured through native watcher\n")
        time.sleep(0.25)
        launcher(install, "stop", python_exe)
        assert status(install, python_exe)["running"] is False
        deadline = time.monotonic() + 5
        while process_matches(worker_identity) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not process_matches(worker_identity), "stop left the previous process running"
        # Local bytes survive a stopped peer and are discoverable after restart.
        assert (collection / "nested/later.txt").read_bytes() == b"captured through native watcher\n"
        # Execute the real .lnk through Windows ShellExecute. Its stable target
        # survives release activation, and fixture shortcuts never affect this
        # runner's real login or desktop directories.
        shortcut = base / "shortcuts/Startup/Syncslop.lnk"
        assert shortcut.is_file()
        assert (base / "shortcuts/Desktop/Syncslop.lnk").is_file()
        os.startfile(str(shortcut))
        deadline = time.monotonic() + 15
        while not status(install, python_exe).get("running") and time.monotonic() < deadline:
            time.sleep(0.2)
        current = status(install, python_exe)
        assert current["running"] is True and current["device_id"] == first_identity
        # An installer rerun uses existing pairing/config and no first-use roots.
        rerun = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                 str(SOURCE / "install-windows.ps1"), "-SourceDir", str(SOURCE),
                 "-InstallDir", str(install), "-PythonExe", str(python_exe),
                 "-NonInteractive", "-NoStartup", "-NoDesktopShortcut"]
        config_before = (install / "state/config.json").read_bytes()
        invoke(rerun, timeout=120)
        assert (install / "state/config.json").read_bytes() == config_before
        assert status(install, python_exe)["device_id"] == first_identity
        # A syntactically valid release whose start command fails must restart
        # the previous version without changing durable device identity/bytes.
        damaged = base / "failed-source"
        damaged.mkdir()
        for path in SOURCE.iterdir():
            if path.is_file() and path.suffix in (".py", ".html", ".js", ".css"):
                shutil.copyfile(path, damaged / path.name)
        application = damaged / "peer_app.py"
        # Keep future-import rules valid if peer_app uses them: place the failure
        # at its __main__ guard rather than before a future import.
        original = (SOURCE / "peer_app.py").read_text(encoding="utf-8")
        failure = "\nif __name__ == '__main__' and __import__('sys').argv[-1:] == ['start']:\n    raise SystemExit(73)\n"
        boundary = original.find("if __name__ ==")
        if boundary < 0:
            raise AssertionError("Portable peer application has no executable entry point")
        application.write_text(original[:boundary] + failure + original[boundary:], encoding="utf-8")
        before_activation = json.loads((install / "activation.json").read_text())
        failed = subprocess.run([str(python_exe), str(install / "peer_windows_launcher.py"),
            "--install-dir", str(install), "install", "--source", str(damaged),
            "--python", str(python_exe), "--config", str(install / "state/config.json")],
            capture_output=True, text=True, timeout=120)
        assert failed.returncode != 0
        assert json.loads((install / "activation.json").read_text()) == before_activation
        assert status(install, python_exe)["running"] is True
        assert status(install, python_exe)["device_id"] == first_identity
        # There is now an actual previous activation. Its restart is proven,
        # even though a no-change rerun uses the same immutable code digest.
        launcher(install, "rollback", python_exe)
        assert status(install, python_exe)["running"] is True
        assert (collection / "initial.txt").read_bytes() == b"initial native Windows file\n"
        return {"installed": True, "runtime": "embedded" if embedded_archive else "standard",
                "native_dashboard": True, "restart": True, "startup_shortcut": True,
                "rerun": True, "rollback": True, "failed_activation_rollback": True, "tls": tls_evidence}
    finally:
        if (install / "activation.json").exists():
            try:
                launcher(install, "stop", python_exe)
            except Exception:
                pass


def check_vault_setup(base, mode):
    install, storage = base / "private", base / "storage"
    command = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
               str(SOURCE / "install-windows.ps1"), "-InstallDir", str(install),
               "-SyncslopRoot", str(storage), "-PythonExe", sys.executable,
               "-SetupMode", mode, "-NonInteractive", "-NoStartup", "-NoDesktopShortcut"]
    if mode == "SendDirect":
        photos = base / "photos"
        photos.mkdir(parents=True)
        (photos / "camera.jpg").write_bytes(b"first install photo")
        command.extend(["-CollectionRoot", str(photos)])
    try:
        invoke(command, timeout=120)
        assert status(install, sys.executable)["running"]
        config = json.loads((install / "state/config.json").read_bytes())
        assert "storage_budget_bytes" not in config
        if mode == "ReceiveVault":
            assert config["collections"] == []
        else:
            folder, = config["collections"]
            assert config["version"] == 2 and folder["mode"] == "vault"
            assert folder["sender_bridge"] is False and Path(folder["root"]).samefile(photos)
            with sqlite3.connect(install / "state/peer.sqlite3") as db:
                deadline = time.monotonic() + 15
                while not db.execute("SELECT 1 FROM vault_discovery WHERE path='camera.jpg'").fetchone():
                    if time.monotonic() > deadline:
                        raise AssertionError("Direct setup failed to discover the existing photo")
                    time.sleep(0.1)
        assert not any(p.is_file() for p in (storage / "bridge/objects").rglob("*"))
        return True
    finally:
        if (install / "activation.json").exists():
            launcher(install, "stop", sys.executable)


def check_public_bootstrap(base, embedded_archive):
    """Run the exact signed kit's CMD entry, including options and errors."""
    import peer_installer
    from tools.verify_peer_installation import keypair
    from tools.verify_peer_release import build_kit, kit_contents, verify_kit
    private, public = keypair(base)
    built = peer_installer.build_bundle(SOURCE, base / 'engine.zip', private, public, 1)
    _, contents = kit_contents(peer_installer, SOURCE, Path(built['bundle_path']),
        Path(built['metadata_path']), public, embedded_archive)
    archive = base / 'public-windows.zip'
    build_kit(peer_installer, archive, contents, 1, private)
    verify_kit(peer_installer, archive, contents, public, 1)
    import zipfile
    kit = base / 'extracted public kit'
    with zipfile.ZipFile(archive) as package:
        package.extractall(kit)
    assert (kit / 'README-Windows.md').read_bytes() == (SOURCE / 'docs/windows-install.md').read_bytes()
    install, storage = base / 'private app', base / 'phone backups'
    # CALL avoids cmd.exe's special handling of a command beginning in quotes.
    command = ['cmd.exe', '/d', '/c', 'call', str(kit / 'Install-Syncslop.cmd'),
        '-InstallDir', str(install), '-SyncslopRoot', str(storage), '-SetupMode', 'ReceiveVault',
        '-NonInteractive', '-NoStartup', '-NoDesktopShortcut']
    python_exe = None
    try:
        invoke(command, timeout=180)
        activation = json.loads((install / 'activation.json').read_bytes())
        python_exe = Path(activation['python'])
        before = (install / 'state/config.json').read_bytes()
        config = json.loads(before)
        assert config['collections'] == [] and Path(config['syncslop_root']).samefile(storage)
        assert status(install, python_exe)['engine_ready']
        # The public wrapper must pass switches and custom paths through, and
        # a rerun must preserve saved roots even with a new storage argument.
        rerun = list(command)
        ignored = base / 'ignored new storage'
        rerun[rerun.index('-SyncslopRoot') + 1] = str(ignored)
        invoke(rerun, timeout=180)
        assert (install / 'state/config.json').read_bytes() == before
        assert not ignored.exists()
        # A double-click error is also visible to unattended callers, with a
        # nonzero CMD exit status. Reject bad runtime bytes before app changes.
        from tools.verify_peer_release import EMBEDDED_NAME
        (kit / 'runtime' / EMBEDDED_NAME).write_bytes(b'altered runtime fixture')
        failed = subprocess.run(command, cwd=SOURCE, capture_output=True, text=True, timeout=30)
        assert failed.returncode != 0 and 'digest mismatch' in failed.stdout
        assert (install / 'state/config.json').read_bytes() == before
        assert status(install, python_exe)['device_id'] == config['device_id']
        return {'cmd_entrypoint': True, 'signed_inventory': True, 'offline_runtime': True,
                'options_forwarded': True, 'saved_config_preserved': True, 'error_exit': True}
    finally:
        if python_exe is not None:
            launcher(install, 'stop', python_exe)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--embedded-archive", type=Path)
    parser.add_argument("--primitives-only", action="store_true", help="For platform development; does not prove installer")
    args = parser.parse_args()
    if sys.platform != "win32" or os.name != "nt":
        parser.exit(2, "Native Windows verification requires Windows; Linux/WSL is not native coverage.\n")
    sys.path.insert(0, str(SOURCE))
    from tests import test_peer_platform
    suite = unittest.defaultTestLoader.loadTestsFromModule(test_peer_platform)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if not result.wasSuccessful():
        return 1
    expected_posix_skips = {
        "test_startup_is_bounded_and_constructor_does_not_walk": "Linux incremental registration",
        "test_parent_guard_yields_directory_supporting_fsync_and_fchmod": "POSIX directory descriptors",
        "test_parent_guard_reopens_pinned_parent_after_name_swap": "POSIX pinned directory rename",
        "test_parent_guard_rejects_link_swapped_before_component_open": "POSIX NOFOLLOW openat race",
    }
    for case, reason in result.skipped:
        if expected_posix_skips.get(case.id().rsplit(".", 1)[-1]) != reason:
            raise AssertionError("A native Windows test was unexpectedly skipped: " + reason)
    evidence = {"platform": "native-windows", "tests": result.testsRun, "primitives": True}
    if not args.primitives_only:
        with tempfile.TemporaryDirectory(prefix="syncslop-installed-windows-") as directory:
            evidence["standard_installation"] = check_installed_peer(Path(directory))
        for mode in ("ReceiveVault", "SendDirect"):
            with tempfile.TemporaryDirectory(prefix="syncslop-vault-windows-") as directory:
                evidence[mode] = check_vault_setup(Path(directory), mode)
        if args.embedded_archive:
            with tempfile.TemporaryDirectory(prefix="syncslop-embedded-windows-") as directory:
                evidence["embedded_installation"] = check_installed_peer(Path(directory), embedded_archive=args.embedded_archive)
            with tempfile.TemporaryDirectory(prefix="syncslop-public-windows-") as directory:
                evidence["public_bootstrap"] = check_public_bootstrap(Path(directory), args.embedded_archive)
    print(json.dumps(evidence, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
