#!/usr/bin/env python3
"""Prove real peer startup under a root-owned, execute-only Linux ancestor.

Run as root; the peer and permission probes run as UID/GID 65534 with no extra
groups. All files and processes belong to a fresh /tmp fixture. An optional
--baseline-platform FILE repeats the real CLI against the pre-fix module.
This models Android directory permissions; it is not a physical-device proof.
"""
from __future__ import annotations

import argparse
import errno
import json
import os
from pathlib import Path
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import urllib.request

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))
from peer_platform import process_matches

UID = GID = 65534

SECURITY_PROBE = """import json,os,sys
from pathlib import Path
import peer_platform as p
home=Path(sys.argv[1])
outside=home/'outside'; outside.mkdir()
protected=outside/'keep.txt'; protected.write_bytes(b'untouched')
guard=home/'guard'; guard.mkdir()
linked=guard/'linked'; linked.symlink_to(outside,target_is_directory=True)
regular=guard/'regular'; regular.write_bytes(b'not a directory')
for parent in (linked,regular):
    try:
        with p._parent_guard(parent/'keep.txt',create_parents=True):
            raise AssertionError('Unsafe ancestor was accepted')
    except (p.UnsafePath,OSError):
        pass
with p._parent_guard(home/'state'/'descriptor-probe') as fd:
    expected=(home/'state').stat(); actual=os.fstat(fd)
    assert (actual.st_dev,actual.st_ino)==(expected.st_dev,expected.st_ino)
    os.fsync(fd); os.fchmod(fd,0o700)
pinned=home/'pinned'; pinned.mkdir()
original=home/'pinned-original'
with p._parent_guard(pinned/'created.txt') as parent_fd:
    pinned.rename(original); pinned.symlink_to(outside,target_is_directory=True)
    fd=os.open('created.txt',os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600,dir_fd=parent_fd)
    with os.fdopen(fd,'wb') as stream: stream.write(b'pinned parent')
    os.fsync(parent_fd)
assert (original/'created.txt').read_bytes()==b'pinned parent'
assert not (outside/'created.txt').exists()
assert protected.read_bytes()==b'untouched'
assert regular.read_bytes()==b'not a directory'
print(json.dumps({'ancestor_symlink_rejected':True,'ancestor_file_rejected':True,
    'parent_swap_confined':True,'final_fd_fsync':True,'final_fd_fchmod':True}))
"""


def fixture(base, baseline=None):
    base.mkdir(mode=0o755)
    base.chmod(0o755)
    bundle = base / "bundle"
    bundle.mkdir()
    bundle.chmod(0o755)
    for path in SOURCE.iterdir():
        if path.is_file() and (path.suffix == ".py" and not path.name.startswith(("test_", "_test_"))
                               or path.name.startswith("peer_dashboard.")):
            target = bundle / path.name
            shutil.copyfile(path, target)
            target.chmod(0o644)
    if baseline:
        shutil.copyfile(baseline, bundle / "peer_platform.py")
    ancestor = base / "platform-parent"
    ancestor.mkdir(mode=0o711)
    ancestor.chmod(0o711)
    home = ancestor / "app-home"
    home.mkdir(mode=0o700)
    files = home / "storage" / "files"
    files.mkdir(parents=True)
    for path in (home, files.parent, files):
        os.chown(path, UID, GID)
    config = home / "config.json"
    config.write_text(json.dumps({"version": 1, "private_dir": str(home / "state"),
        "secrets_dir": str(home / "secrets"), "syncslop_root": str(files.parent),
        "collections": [{"id": "files", "root": str(files), "excludes": []}],
        "peers": [], "device_name": "ancestor-permission-fixture", "open_browser": False,
        "peer_port": 0, "dashboard_port": 0}), encoding="utf-8")
    config.chmod(0o600)
    os.chown(config, UID, GID)
    return bundle, ancestor, home, config


def run_peer(bundle, home, *args):
    return subprocess.run([sys.executable, *map(str, args)], cwd=bundle,
        env={**os.environ, "HOME": str(home), "PYTHONPATH": str(bundle), "PYTHONNOUSERSITE": "1"},
        user=UID, group=GID, extra_groups=[], capture_output=True, text=True, timeout=40)


def cli(bundle, home, config, action):
    return run_peer(bundle, home, bundle / "peer_app.py", "--config", config, action)


def cleanup_peer(bundle, home, config):
    try:
        stopped = cli(bundle, home, config, "stop")
        assert stopped.returncode == 0, stopped.stderr
    finally:
        runtime = home / "state" / "runtime.json"
        if runtime.exists():
            identity = json.loads(runtime.read_text())["identity"]
            if process_matches(identity):
                os.kill(identity["pid"], signal.SIGTERM)
                deadline = time.monotonic() + 10
                while process_matches(identity) and time.monotonic() < deadline:
                    time.sleep(0.05)
                assert not process_matches(identity), "Fixture worker did not stop"
    return True


def verify(base, baseline=None):
    bundle, ancestor, home, config = fixture(base, baseline)
    before = ancestor.stat()
    probe = """import errno,json,os,sys
ancestor=sys.argv[1]
assert os.getuid()==65534 and os.getgroups()==[]
try:
    fd=os.open(ancestor,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
except OSError as error:
    assert error.errno==errno.EACCES
else:
    os.close(fd)
    raise AssertionError('Ancestor incorrectly readable')
fd=os.open(ancestor,os.O_PATH|os.O_DIRECTORY|os.O_NOFOLLOW)
os.close(fd)
print(json.dumps({'readonly_errno':errno.EACCES,'path_open':True}))
"""
    result = run_peer(bundle, home, "-c", probe, ancestor)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"readonly_errno": errno.EACCES, "path_open": True}
    try:
        result = cli(bundle, home, config, "start")
        if baseline:
            assert result.returncode == 1, result.stderr
            assert "PermissionError at peer_platform.py:" in result.stderr, result.stderr
            assert not (home / "state" / "runtime.log").exists()
            return {"baseline_cli_failed_before_daemon": True, "readonly_errno": errno.EACCES}
        assert result.returncode == 0, result.stderr
        runtime = json.loads((home / "state" / "runtime.json").read_text())
        deadline = time.monotonic() + 15
        while True:
            with urllib.request.urlopen(runtime["dashboard_url"] + "api/health", timeout=5) as response:
                health = json.load(response)
            assert health["running"] and process_matches(runtime["identity"]), health
            if health["engine_ready"]:
                break
            assert time.monotonic() < deadline, "Engine did not become ready"
            time.sleep(0.1)
        for path in (home / "state", home / "secrets"):
            info = path.stat()
            assert info.st_uid == UID and stat.S_IMODE(info.st_mode) == 0o700
        after = ancestor.stat()
        assert (after.st_uid, after.st_gid, stat.S_IMODE(after.st_mode), after.st_ino) == (
            before.st_uid, before.st_gid, stat.S_IMODE(before.st_mode), before.st_ino)
        assert after.st_uid == 0 and stat.S_IMODE(after.st_mode) == 0o711
        negative = run_peer(bundle, home, "-c", SECURITY_PROBE, home)
        assert negative.returncode == 0, negative.stderr
        checks = json.loads(negative.stdout)
        stopped = cleanup_peer(bundle, home, config)
        return {"real_cli_start": True, "real_cli_stop": stopped,
                "real_http_health": True, "engine_ready": True, "security_checks": checks,
                "unprivileged_uid": UID, "ancestor_owner": after.st_uid,
                "ancestor_mode_unchanged": "0711", "private_mode": "0700"}
    finally:
        if (home / "state" / "runtime.json").exists():
            identity = json.loads((home / "state" / "runtime.json").read_text())["identity"]
            if process_matches(identity):
                cleanup_peer(bundle, home, config)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-platform", type=Path)
    args = parser.parse_args()
    if not sys.platform.startswith("linux") or not hasattr(os, "O_PATH") or os.geteuid() != 0:
        parser.error("Run on Linux as root to create the root-owned 0711 fixture and drop privileges")
    with tempfile.TemporaryDirectory(prefix="syncslop-parent-permissions-", dir="/tmp") as name:
        base = Path(name)
        base.chmod(0o755)
        proof = {}
        if args.baseline_platform:
            proof["baseline"] = verify(base / "baseline", args.baseline_platform.resolve())
        proof["current"] = verify(base / "current")
        proof["fixture_workers_stopped"] = True
        print(json.dumps(proof, sort_keys=True))


if __name__ == "__main__":
    main()
