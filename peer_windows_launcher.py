"""Stable per-user Windows launcher and transactional version activation.

The shortcuts reference this file, not a release directory. Python's embedded
distribution is invoked with an absolute script path because its ._pth file
deliberately ignores the current directory and PYTHONPATH.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import uuid


def _read_manifest(root, name="activation.json"):
    sys.path.insert(0, str(root))
    from peer_platform import validate_root
    root = validate_root(root)
    value = json.loads((root / name).read_text(encoding="utf-8-sig"))
    version = value.get("version", "")
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", version):
        raise ValueError("Invalid installed release identity")
    app = root / "releases" / version / "app"
    if not app.is_dir() or app.is_symlink():
        raise ValueError("Installed release is unavailable")
    validate_root(app)
    value["app"] = str(app)
    return value


def _command(manifest, action):
    # The script form works with both standard Python and the isolated embedded
    # runtime; peer_app must add its own script directory before importing peers.
    entry = manifest.get("entry", "peer_embedded_bootstrap.py")
    if entry != "peer_embedded_bootstrap.py":
        raise ValueError("Invalid installed entry point")
    return [manifest["python"], str(Path(manifest["app"]) / entry),
            "--config", manifest["config"], action]


def _run(manifest, action, *, capture=False, timeout=40):
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    return subprocess.run(_command(manifest, action), cwd=manifest["app"],
                          capture_output=capture, text=True, timeout=timeout, creationflags=flags)


def _health(manifest, *, require_engine=False):
    # Validate real JSON from the installed application, not import/compile.
    result = _run(manifest, "status", capture=True)
    if result.returncode:
        raise RuntimeError("Installed worker status failed")
    value = json.loads(result.stdout)
    if not isinstance(value, dict):
        raise RuntimeError("Installed worker did not return status JSON")
    if value.get("running") is not True:
        raise RuntimeError("Installed worker is not running")
    if require_engine and value.get("engine_ready") is not True:
        raise RuntimeError("Installed synchronization engine is not ready")
    return value


def activate(root: Path, manifest: dict):
    """Activate an already staged release; roll back if the real start fails."""
    sys.path.insert(0, str(root))
    from peer_platform import durable_write_json, exclusive_lock, validate_root
    root = validate_root(root)
    with exclusive_lock(root / "activation.lock"):
        current = _read_manifest(root) if (root / "activation.json").exists() else None
        previous = {k: v for k, v in current.items() if k != "app"} if current else None
        previous_healthy = False
        if current:
            try:
                previous_healthy = _health(current).get('engine_ready') is True
            except RuntimeError:
                pass
            stopped = _run(current, "stop", capture=True)
            if stopped.returncode:
                raise RuntimeError("Previous worker could not be stopped; activation was not changed")
            durable_write_json(root / "previous.json", previous)
        durable_write_json(root / "activation.json", manifest)
        candidate = _read_manifest(root)
        try:
            result = _run(candidate, "start", capture=True)
            if result.returncode:
                raise RuntimeError("New worker failed to start")
            _health(candidate, require_engine=True)
        except BaseException:
            _run(candidate, "stop", capture=True)
            if previous:
                durable_write_json(root / "activation.json", previous)
                restarted = _run(_read_manifest(root), "start", capture=True)
                if restarted.returncode:
                    raise RuntimeError("Activation failed and previous worker could not restart")
                _health(_read_manifest(root), require_engine=previous_healthy)
            else:
                (root / "activation.json").unlink(missing_ok=True)
            raise
        return candidate


def install_source(root: Path, source: Path, python_exe: Path, config: Path):
    """Copy the public application into an immutable private release directory."""
    # Stable bootstrap imports use root/peer_platform.py, copied by PowerShell
    # before this step. Actual engine/application imports come from each app.
    sys.path.insert(0, str(root))
    from peer_platform import atomic_copy, exclusive_lock, make_private_directory, validate_root
    root, source = validate_root(root), validate_root(source)
    public = sorted(path for path in source.iterdir() if path.is_file() and not path.is_symlink() and
                    (path.suffix in (".py", ".html", ".js", ".css") or path.name in ("LICENSE", "NOTICE")) and
                    not path.name.startswith(("test_", "_test_")))
    required = {"peer_app.py", "peer_engine.py", "peer_platform.py"}
    if not required <= {path.name for path in public}:
        raise ValueError("Source bundle does not contain the portable peer application")
    entries = []
    if os.name == "nt":
        from peer_windows_vendor import bundle_entries
        runtime = json.loads(subprocess.check_output([str(python_exe), "-c",
            "import json,sys,platform; print(json.dumps({'version':list(sys.version_info[:2]),'arch':platform.machine()}))"],
            text=True, creationflags=subprocess.CREATE_NO_WINDOW))
        architecture = "arm64" if runtime["arch"].upper() in ("ARM64", "AARCH64") else "amd64"
        entries = bundle_entries(source / "vendor/windows", python_version=runtime["version"], architecture=architecture)
    digest = hashlib.sha256()
    for path in public:
        digest.update(path.name.encode())
        digest.update(b"\0")
        digest.update(path.read_bytes())
    for entry in entries:
        digest.update(entry["filename"].encode())
        digest.update(entry["sha256"].encode())
    version = "source-" + digest.hexdigest()[:24]
    app = root / "releases" / version / "app"
    # Embedded Python searches an explicit release bootstrap. This avoids
    # adding all installed versions to python313._pth on every update.
    bootstrap_bytes = b"import runpy,sys\nfrom pathlib import Path\napp=Path(__file__).resolve().parent\nsys.path[:0]=[str(app),str(app/'vendor')]\nrunpy.run_module('peer_app',run_name='__main__')\n"
    with exclusive_lock(root / "install.lock"):
        if app.exists():
            validate_root(app)
            if any((app / path.name).read_bytes() != path.read_bytes() for path in public):
                raise ValueError("An immutable installed release has changed")
            if (app / "peer_embedded_bootstrap.py").read_bytes() != bootstrap_bytes:
                raise ValueError("Installed bootstrap has changed")
        else:
            staging = root / "releases" / ("staging-" + uuid.uuid4().hex)
            staged_app = make_private_directory(staging / "app")
            try:
                for path in public:
                    atomic_copy(path, staged_app / path.name)
                if entries:
                    from peer_windows_vendor import extract_vendor
                    extract_vendor(entries, staged_app / "vendor")
                from peer_platform import SecureRoot, fsync_directory
                SecureRoot(staged_app).atomic_write("peer_embedded_bootstrap.py", bootstrap_bytes)
                os.replace(staging, app.parent)
                fsync_directory(app.parent.parent)
            except BaseException:
                import shutil
                shutil.rmtree(staging, ignore_errors=True)
                raise
    manifest = {"version": version, "python": str(python_exe.absolute()), "config": str(config.absolute())}
    # Use the bootstrap for ordinary Python too, proving the same entry path in
    # standard-runtime CI and embedded-runtime packaging checks.
    manifest["entry"] = "peer_embedded_bootstrap.py"
    _probe_staged(root, app, python_exe, tls=bool(entries))
    return manifest


def _probe_staged(root, app, python_exe, *, tls=False):
    """Exercise the staged portable engine without touching existing state."""
    sys.path.insert(0, str(root))
    from peer_platform import SecureRoot, make_private_directory
    cache = make_private_directory(root / "cache")
    relative = "install-probe-" + uuid.uuid4().hex + ".py"
    script = b"""import hashlib,json,sys,tempfile
from pathlib import Path
sys.path[:0]=[sys.argv[1],str(Path(sys.argv[1])/'vendor')]
import peer_app
from peer_engine import PeerEngine
with tempfile.TemporaryDirectory(prefix='syncslop-stage-probe-') as fixture:
    base=Path(fixture)
    files=base/'files'
    files.mkdir()
    (files/'probe.txt').write_bytes(b'installed runtime bytes')
    engine=PeerEngine({'version':1,'private_dir':str(base/'private'),'syncslop_root':str(base/'data'),
        'collections':[{'id':'probe','root':str(files),'excludes':[]}],'peers':[],'mode':'device'})
    try:
        for _ in range(10):
            engine.scan_once(max_entries=1)
            if engine.status()['progress']['probe']['phase']=='idle':
                break
        assert engine.status()['progress']['probe']['phase']=='idle'
        assert (files/'probe.txt').read_bytes()==b'installed runtime bytes'
        digest=hashlib.sha256(b'installed runtime bytes').hexdigest()
        assert engine.store.object_path(digest).read_bytes()==b'installed runtime bytes'
        assert engine.status()['device_id']
    finally:
        engine.close()
    if sys.argv[2]=='tls':
        import ssl,cryptography
        from peer_tls import ensure_tls
        assert cryptography.__version__=='50.0.2'
        first=ensure_tls(base/'private/secrets','stage-probe',['localhost','127.0.0.1'])
        second=ensure_tls(base/'private/secrets','stage-probe',['localhost','127.0.0.1'])
        assert first['tls_fingerprint']==second['tls_fingerprint']
        context=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(first['cert_file'],first['key_file'])
print(json.dumps({'staged_runtime':True}))
"""
    probe = SecureRoot(cache).atomic_write(relative, script)
    try:
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        result = subprocess.run([str(python_exe), str(probe), str(app), "tls" if tls else "vpn"],
            cwd=app, capture_output=True, text=True, timeout=40, creationflags=flags)
        if result.returncode or json.loads(result.stdout).get("staged_runtime") is not True:
            raise RuntimeError("Staged peer runtime failed its isolated byte/state probe")
    finally:
        probe.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install-dir", type=Path, default=Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Syncslop")
    parser.add_argument("action", choices=("start", "stop", "status", "rollback", "install"), default="start", nargs="?")
    parser.add_argument("--source", type=Path)
    parser.add_argument("--python", type=Path)
    parser.add_argument("--config", type=Path)
    args = parser.parse_args()
    root = args.install_dir.absolute()
    if args.action == "install":
        if not all((args.source, args.python, args.config)):
            parser.error("install requires --source, --python, --config")
        value = install_source(root, args.source, args.python, args.config)
        manifest = activate(root, value)
        print(json.dumps({"installed": True, "version": manifest["version"], "config": manifest["config"]}))
        return 0
    if args.action == "rollback":
        value = _read_manifest(root, "previous.json")
        value.pop("app", None)
        manifest = activate(root, value)
        print(json.dumps({"rolled_back": True, "version": manifest["version"]}))
        return 0
    if args.action == "start" and (root / "peer-update-activation.json").exists():
        sys.path.insert(0, str(root))
        from peer_platform import validate_root
        validate_root(root)
        from peer_installer import recover_windows
        recovered = recover_windows(root)
        if recovered.get("busy"):
            # A live updater owns this activation. It will start its selected
            # release; startup must not roll it back or race another process.
            print(json.dumps({"update_in_progress": True}))
            return 0
    manifest = _read_manifest(root)
    result = _run(manifest, args.action, capture=True)
    if result.stdout:
        print(result.stdout, end="")
    if result.stderr:
        print(result.stderr, end="", file=sys.stderr)
    if args.action == "start" and result.returncode == 0:
        _health(manifest)
    return result.returncode


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        # Only the exception class is written to avoid leaking configuration or
        # credentials from child errors into a public terminal/screenshot.
        print("Syncslop launcher failed: " + type(error).__name__, file=sys.stderr)
        raise SystemExit(1)
