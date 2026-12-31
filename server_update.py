"""Stable updates for installer-owned, signed server installations only."""
import base64
from contextlib import ExitStack
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile

from installer import Installer, RUNTIME, UNITS, atomic, load, save_json, owned, unit_quote
from peer_installer import _download, _key, _signature, encoded

URL = 'https://github.com/eldiegoveliz/syncslop/releases/latest/download/syncslop-server.zip'
FILES = (*RUNTIME, 'installer.py', 'peer_installer.py', 'server_update.py', 'release.json')
STAMP = 'server-signature.json'
LIMIT = 8 * 1024 * 1024
TIMER = 'syncslop-update.timer'
FAILED = 'server-failed-update.json'


def names(stamp):
    """Every signed file. Later releases may add files; they list them here.

    Servers before 0.4.6.20 accept only FILES, so a release that adds files must
    wait until those servers no longer need a direct update.
    """
    added = stamp.get('added', [])
    if (not isinstance(added, list) or len(added) > 32 or len(set(added)) != len(added) or set(added) & {*FILES, STAMP, 'release_key.json', 'VERSION'}
            or any(not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,60}\.(py|js|css|html|json|txt)', name) for name in added)):
        raise ValueError('Unexpected server inventory')
    return (*FILES, *added)


def verify(files, key):
    if STAMP not in files or set(files) != {*names(json.loads(files[STAMP])), STAMP}:
        raise ValueError('Unexpected server inventory')
    version = json.loads(files['release.json'])['version_code']
    if type(version) is not int or version <= 0:
        raise ValueError('Invalid server release number')
    _signature(description(files), json.loads(files[STAMP])['signature'], _key(key))
    return version


def description(files):
    return {'package': 'syncslop-server-v1', 'files': {
        name: hashlib.sha256(files[name]).hexdigest() for name in sorted(files) if name != STAMP}}


def package(source, target, private, public):
    files = {name: (source / name).read_bytes() for name in FILES}
    signature = subprocess.run(['openssl', 'dgst', '-sha256', '-sign', private],
        input=encoded(description(files)), capture_output=True, check=True).stdout
    files[STAMP] = encoded({'signature': base64.b64encode(signature).decode()})
    with zipfile.ZipFile(target, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    unpack(target.read_bytes(), public)


def unpack(data, key):
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        entries = archive.infolist()
        if (not len(FILES) < len(entries) <= len(FILES) + 33 or len({e.filename for e in entries}) != len(entries) or sum(e.file_size for e in entries) > LIMIT
                or len(data) > LIMIT):
            raise ValueError('Unexpected server package size')
        files = {e.filename: archive.read(e) for e in entries}
    return verify(files, key), files


def installed(folder, key):
    stamp = (folder / STAMP).read_bytes()
    return verify({STAMP: stamp, **{name: (folder / name).read_bytes() for name in names(json.loads(stamp))}}, key)


def timer(setup):
    launcher = setup.app / 'current/server_update.py'
    setup.write_owned(setup.units / 'syncslop-update.service',
        '[Unit]\nDescription=Check for signed Syncslop server updates\nAfter=network-online.target\n'
        '[Service]\nType=oneshot\nUMask=0077\nPrivateTmp=true\nNoNewPrivileges=true\n'
        'ExecStart=' + unit_quote(sys.executable) + ' -B -E -s ' + unit_quote(launcher) + '\n')
    setup.write_owned(setup.units / TIMER,
        '[Unit]\nDescription=Scheduled Syncslop server updates\n[Timer]\nOnBootSec=10min\n'
        'OnUnitActiveSec=6h\nRandomizedDelaySec=5min\n[Install]\nWantedBy=timers.target\n')


def health(setup):
    if setup.state.get('role') != 'server':
        return  # A vault-only server has its own check.
    url = setup.state['server'] + '/api/health'
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for _ in range(15):
        try:
            with client.open(url, timeout=2) as response:
                if json.loads(response.read(100)) == {'ok': True}:
                    for unit in UNITS['server']:
                        setup.systemctl('is-active', unit)
                    return
        except (OSError, ValueError, subprocess.CalledProcessError):
            pass
        time.sleep(1)
    raise RuntimeError('Updated server did not become healthy')


def update(setup, *, retry=False):
    """Install the newest signed release, once unless a person asks to retry it."""
    state = setup.state
    bridge = state.get('role') == 'server'
    if not (bridge or state.get('vault_root')) or not state.get('server_signed') or not state.get('installed'):
        raise ValueError('Only signed, completed server installations can auto-update')
    key = Path(state['public_key'])
    if hashlib.sha256(key.read_bytes()).hexdigest() != state['public_key_sha256']:
        raise ValueError('Server trust pin changed')
    previous = Path(state['release'])
    current = setup.app / 'current'
    units = UNITS['server'] if bridge else ()
    old = installed(previous, key)
    for unit in units:
        path = setup.units / unit
        if not owned(path) or str(current) + '/' not in path.read_text():
            raise ValueError('Server service is not managed by the signed installer')
    journal = setup.state_root / 'server-switch.json'
    if journal.exists():
        # The setup record is the commit point, including after power loss.
        setup.pointer(previous)
        if units:
            setup.systemctl('restart', *units)
        health(setup)
        journal.unlink()
    if current.resolve() != previous:
        raise ValueError('Server activation differs from installation record')
    version, files = unpack(_download(URL, LIMIT), key)
    if version <= max(old, state.get('highest_server', 0)):
        return 'current'
    failure = setup.state_root / FAILED
    identity = {'version': version, 'signature_sha256': hashlib.sha256(files[STAMP]).hexdigest()}
    if not retry and load(failure, {}) == identity:
        # It already stopped this server and was rolled back. The timer would
        # repeat that forever; wait for another release or --retry.
        return 'failed_before'
    target = setup.app / 'releases' / ('server-' + str(version) + '-' + hashlib.sha256(files[STAMP]).hexdigest()[:16])
    if not target.exists():
        with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
            for name, data in files.items():
                atomic(Path(tmp) / name, data, 0o444)
            atomic(Path(tmp) / 'release_key.json', key.read_bytes(), 0o444)
            os.rename(tmp, target)
    if installed(target, key) != version or (target / STAMP).read_bytes() != files[STAMP]:
        raise ValueError('Staged server differs from verified release')
    health(setup)
    with ExitStack() as locks:
        for folder in sorted((Path(state['work']) / 'collections').glob('*')) if bridge else ():
            if folder.is_dir() and not folder.is_symlink():
                lock = locks.enter_context((folder / '.operation.lock').open('a+'))
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # Recorded before the services stop, so a crash or power loss during the
        # switch counts as a failure too. Success removes it.
        save_json(failure, identity)
        save_json(journal, {'version': version})
        try:
            if units:
                setup.systemctl('stop', *units)
            setup.pointer(target)
            if units:
                setup.systemctl('start', *units)
            health(setup)
            changed = dict(state, release=str(target), previous_release=str(previous), highest_server=version)
            save_json(setup.record, changed)
            setup.state = changed
        except Exception:
            setup.pointer(previous)
            if units:
                setup.systemctl('restart', *units)
            health(setup)
            journal.unlink()
            raise
        journal.unlink()
        failure.unlink()
    return 'updated'


if __name__ == '__main__':
    root = Path.home().resolve()
    with (root / '.local/state/syncslop-setup/setup.lock').open('a+') as guard:
        fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        setup = Installer(root)
        print(update(setup, retry=sys.argv[1:] == ['--retry']))
        if setup.state.get('vault_root'):
            from installer import vault_update
            print('vault: ' + vault_update(setup, retry=sys.argv[1:] == ['--retry']))
