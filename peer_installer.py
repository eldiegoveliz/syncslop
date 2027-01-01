"""Private Linux/Termux peer installation and signed, transactional updates.

The stable copy in launcher/ runs outside immutable releases. No shell command,
remote source program, credential, or migration is accepted by the updater.
"""
from __future__ import annotations

import argparse
import base64
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.error
import urllib.request
import uuid
import zipfile

PACKAGE = 'syncslop-peer'
REQUIRED = frozenset(('peer_app.py', 'peer_setup.py', 'peer_tls.py', 'peer_engine.py',
    'peer_store.py', 'peer_transport.py', 'peer_platform.py', 'network_setup.py',
    'peer_network.py', 'peer_network_admin.py',
    'peer_installer.py', 'install-peer.sh', 'peer_dashboard.html', 'peer_dashboard.js',
    'peer_dashboard.css', 'peer_release_key.json', 'LICENSE'))
ALLOWED = REQUIRED | {'NOTICE'}
MAX_FILE, MAX_BUNDLE, MAX_METADATA = 4 * 1024**2, 32 * 1024**2, 64 * 1024
SIGN_PREFIX = bytes.fromhex('3031300d060960864801650304020105000420')


class InstallError(RuntimeError):
    """Safe diagnostics contain no command output or credentials."""


@dataclass
class InstallConfig:
    home: Path = Path.home()
    data_root: Path | None = None
    platform: str = 'auto'
    startup: bool = True
    open_browser: bool = True
    private_dir: Path | None = None
    hidden_data: bool = False
    # A server that only receives backups must not start with a synced folder.
    receive_only: bool = False
    device_name: str | None = None

    @property
    def state_dir(self):
        return Path(self.private_dir or Path(self.home) / '.local/share/syncslop-peer').absolute()

    @property
    def kind(self):
        if self.platform != 'auto':
            return self.platform
        return 'termux' if str(sys.prefix).startswith('/data/data/com.termux/') else ('windows' if os.name == 'nt' else 'linux')

    @property
    def data_dir(self):
        if self.hidden_data:
            if self.kind != 'linux':
                raise InstallError('--hidden-data is available only on Linux')
            if self.data_root is not None:
                raise InstallError('Choose either --hidden-data or --data-root')
            return Path(self.home) / '.Syncslop'
        return Path(self.data_root) if self.data_root is not None else Path(self.home) / 'Syncslop'


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode()


def _plain(path):
    path = Path(path).absolute()
    if any(ord(character) < 32 for character in str(path)):
        raise InstallError('Installation paths cannot contain control characters')
    for current in (path, *path.parents):
        if current.is_symlink():
            raise InstallError('Installation paths cannot contain symbolic links')
    return path


def _private(path):
    path = _plain(path)
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.name != 'nt':
        path.chmod(0o700)
    return path


def _write(path, content, *, mode=0o600):
    path = _plain(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix='.syncslop-', dir=path.parent)
    try:
        with os.fdopen(descriptor, 'wb') as output:
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
        if os.name != 'nt':
            os.chmod(temporary, mode)
        os.replace(temporary, path)
        if os.name != 'nt':
            descriptor = os.open(path.parent, os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0))
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _json(path, value):
    _write(path, encoded(value) + b'\n')


def _read(path, maximum=MAX_METADATA):
    path = _plain(path)
    if path.stat().st_size > maximum:
        raise InstallError('Installation input is too large')
    return json.loads(path.read_bytes())


@contextmanager
def _lock(state):
    _private(state)
    path = _plain(Path(state) / 'installation.lock')
    with path.open('a+b') as handle:
        if os.name == 'nt':
            import msvcrt
            handle.seek(0)
            if not path.stat().st_size:
                handle.write(b'\0'); handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                handle.seek(0); msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            path.chmod(0o600)
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)


def _key(value):
    value = _read(value) if isinstance(value, (str, Path)) else value
    if not isinstance(value, dict) or set(value) != {'n', 'e'} or value.get('e') != 65537:
        raise InstallError('Expected an external RSA public key with exponent 65537')
    if not isinstance(value.get('n'), str) or not re.fullmatch('[0-9a-fA-F]{512,2048}', value['n']):
        raise InstallError('Invalid release public key')
    modulus = int(value['n'], 16)
    if modulus.bit_length() < 2048 or modulus % 2 == 0:
        raise InstallError('Release key must be an odd RSA modulus of at least 2048 bits')
    return {'n': format(modulus, 'x'), 'e': 65537}


def _signature(release, signature, key):
    try:
        raw = base64.b64decode(signature, validate=True)
        modulus = int(key['n'], 16)
        size = (modulus.bit_length() + 7) // 8
        if len(raw) != size or int.from_bytes(raw, 'big') >= modulus:
            raise ValueError()
        digest = SIGN_PREFIX + hashlib.sha256(encoded(release)).digest()
        expected = b'\0\1' + b'\xff' * (size - len(digest) - 3) + b'\0' + digest
        actual = pow(int.from_bytes(raw, 'big'), key['e'], modulus).to_bytes(size, 'big')
        if not hmac.compare_digest(actual, expected):
            raise ValueError()
    except (TypeError, ValueError):
        raise InstallError('Release signature is invalid') from None


def _release(value):
    fields = {'format', 'package', 'version', 'bundle_name', 'bytes', 'sha256', 'files'}
    if not isinstance(value, dict) or not fields <= set(value) or set(value) - fields - {'bundle_url'}:
        raise InstallError('Unsupported release metadata fields')
    if value['format'] != 1 or value['package'] != PACKAGE or type(value['version']) is not int or value['version'] < 1:
        raise InstallError('Unsupported peer release')
    if not isinstance(value['bundle_name'], str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,100}\.zip', value['bundle_name']):
        raise InstallError('Invalid bundle name')
    if type(value['bytes']) is not int or not 1 <= value['bytes'] <= MAX_BUNDLE:
        raise InstallError('Invalid bundle size')
    files = value['files']
    if not isinstance(files, dict) or not REQUIRED <= set(files) or not set(files) <= ALLOWED:
        raise InstallError('Release files do not match the peer allowlist')
    if any(not isinstance(digest, str) or not re.fullmatch('[0-9a-f]{64}', digest) for digest in [value['sha256'], *files.values()]):
        raise InstallError('Invalid release digest')
    if 'bundle_url' in value:
        _url(value['bundle_url'])
    return value


def verify_metadata(metadata, trusted_public_key):
    value = _read(metadata) if isinstance(metadata, (str, Path)) else metadata
    if not isinstance(value, dict) or set(value) != {'release', 'signature'}:
        raise InstallError('Expected signed peer release metadata')
    release = _release(value['release'])
    _signature(release, value['signature'], _key(trusted_public_key))
    return release


def _bundle(bundle, release, key):
    bundle = _plain(bundle)
    if bundle.stat().st_size != release['bytes'] or hashlib.sha256(bundle.read_bytes()).hexdigest() != release['sha256']:
        raise InstallError('Bundle bytes do not match the signed release')
    data = {}
    try:
        with zipfile.ZipFile(bundle) as archive:
            names = archive.namelist()
            if len(names) != len(set(names)) or set(names) != set(release['files']):
                raise InstallError('Bundle entries do not match the signed allowlist')
            total = 0
            for entry in archive.infolist():
                mode = entry.external_attr >> 16
                if entry.is_dir() or (mode & 0o170000) not in (0, 0o100000) or entry.flag_bits & 1:
                    raise InstallError('Bundle contains a nonregular or encrypted entry')
                total += entry.file_size
                if entry.file_size > MAX_FILE or total > MAX_BUNDLE:
                    raise InstallError('Expanded bundle is too large')
                content = archive.read(entry)
                if hashlib.sha256(content).hexdigest() != release['files'][entry.filename]:
                    raise InstallError('A release file failed its digest check')
                data[entry.filename] = content
    except (zipfile.BadZipFile, RuntimeError, EOFError):
        raise InstallError('Invalid peer bundle archive') from None
    if _key(json.loads(data['peer_release_key.json'])) != _key(key):
        raise InstallError('Bundled release key does not match external trust')
    return data


def build_bundle(source_root, output, signing_key, public_key, version, *, bundle_url=None):
    """Release tooling only: signing credentials remain outside the source tree."""
    source, output, signing_key = _plain(source_root), _plain(output), _plain(signing_key)
    if signing_key.is_relative_to(source):
        raise InstallError('Keep the signing key outside published sources')
    key = _key(public_key)
    data = _source(source, key)
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for name, content in sorted(data.items()):
            info = zipfile.ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0))
            info.external_attr = (0o100700 if name == 'install-peer.sh' else 0o100600) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, content)
    release = {'format': 1, 'package': PACKAGE, 'version': version, 'bundle_name': output.name,
        'bytes': output.stat().st_size, 'sha256': hashlib.sha256(output.read_bytes()).hexdigest(),
        'files': {name: hashlib.sha256(content).hexdigest() for name, content in sorted(data.items())}}
    if bundle_url:
        release['bundle_url'] = _url(bundle_url)
    _release(release)
    signature = subprocess.run(['openssl', 'dgst', '-sha256', '-sign', str(signing_key)], input=encoded(release),
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True).stdout
    metadata = output.with_suffix('.json')
    _json(metadata, {'release': release, 'signature': base64.b64encode(signature).decode()})
    verify_metadata(metadata, key)
    return {'bundle_path': str(output), 'metadata_path': str(metadata), 'version': version}


def _source(source, key):
    data = {}
    for name in sorted(ALLOWED):
        path = _plain(source / name)
        if name == 'peer_release_key.json':
            data[name] = encoded(key) + b'\n'
        elif path.is_file():
            if path.stat().st_size > MAX_FILE:
                raise InstallError('Source file is too large')
            data[name] = path.read_bytes()
    if not REQUIRED <= set(data):
        raise InstallError('Source does not contain the complete portable peer application')
    return data


def _manifest(state):
    if (Path(state) / 'peer-updates.json').exists():
        return _windows_manifest(state)
    value = _read(Path(state) / 'installation.json')
    if value.get('format') != 1 or value.get('package') != PACKAGE:
        raise InstallError('Unsupported installation state')
    _key(value['trusted_key'])
    return value


def _path(state, release):
    if not isinstance(release, dict) or not re.fullmatch('[0-9]+-[0-9a-f]{16}', release.get('id', '')):
        raise InstallError('Invalid installed release identity')
    return _plain(Path(state) / 'releases' / release['id'])


def _verify_installed(state, release):
    path = _path(state, release)
    files = release['files']
    if not REQUIRED <= set(files) or not set(files) <= ALLOWED:
        raise InstallError('Installed release has invalid entries')
    if {p.name for p in path.iterdir()} != set(files):
        raise InstallError('Installed release has unexpected files')
    for name, digest in files.items():
        file = _plain(path / name)
        if not file.is_file() or file.stat().st_size > MAX_FILE or hashlib.sha256(file.read_bytes()).hexdigest() != digest:
            raise InstallError('Installed source has changed')
    return path


def _stage(state, data, version):
    if type(version) is not int or version < 1:
        raise InstallError('Release version must be a positive integer')
    files = {name: hashlib.sha256(content).hexdigest() for name, content in sorted(data.items())}
    release = {'id': str(version) + '-' + hashlib.sha256(encoded(files)).hexdigest()[:16], 'version': version, 'files': files}
    path = _path(state, release)
    if path.exists():
        _verify_installed(state, release)
        return release
    temporary = _private(Path(state) / 'releases' / ('staging-' + uuid.uuid4().hex))
    try:
        for name, content in data.items():
            _write(temporary / name, content)
        # Suppress bytecode creation: immutable releases retain their exact allowlist.
        command = [sys.executable, '-B', '-c',
            'import ast,sys;from pathlib import Path;[ast.parse(p.read_text(),filename=p.name) for p in Path(sys.argv[1]).glob("*.py")]', str(temporary)]
        result = subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if result.returncode:
            raise InstallError('Release contains invalid Python source')
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)
    return release


def _runtime_diagnostic(stderr):
    """Accept only the CLI's controlled exception and source-location record."""
    diagnostic = {}
    for row in stderr[-32768:].decode('utf-8', errors='replace').splitlines():
        match = re.fullmatch(r'Syncslop could not finish: '
            r'(SyntaxError|IndentationError|ImportError|ModuleNotFoundError|PermissionError|'
            r'FileNotFoundError|JSONDecodeError|ValueError|TypeError|KeyError|OSError|'
            r'TimeoutError|RuntimeError|AttributeError|NotImplementedError|UnsafePath|'
            r'StaleFile|LockBusy|PeerError|InstallError|Exception) at ([a-z_]+\.py):([0-9]{1,6})', row)
        if match and match[2] in REQUIRED and 0 < int(match[3]) <= 100000:
            diagnostic = {'peer_runtime_error': match[1], 'peer_runtime_file': match[2],
                'peer_runtime_line': int(match[3])}
    return diagnostic


def _app(state, manifest, action, *, timeout=40):
    source = _verify_installed(state, manifest['active'])
    result = subprocess.run([manifest['python'], '-B', str(source / 'peer_app.py'),
        '--config', manifest['config_file'], action], cwd=source,
        env={**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'}, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, timeout=timeout)
    if result.returncode:
        error = InstallError('Peer runtime could not ' + action + '; its private log is retained')
        error.diagnostic = _runtime_diagnostic(result.stderr)
        raise error
    try:
        return json.loads(result.stdout)
    except (ValueError, TypeError):
        raise InstallError('Peer runtime returned an invalid control response') from None


def _local(state, manifest, path, value=None):
    config = _read(manifest['config_file'])
    runtime = _read(Path(config['private_dir']) / 'runtime.json')
    address = runtime.get('dashboard_url', '')
    parsed = urllib.parse.urlsplit(address)
    if parsed.scheme != 'http' or parsed.hostname != '127.0.0.1' or not parsed.port or parsed.username or parsed.password:
        raise InstallError('Invalid local control address')
    secret = _plain(Path(config['secrets_dir']) / 'local-control.key').read_text('ascii')
    request = urllib.request.Request(address + path, data=encoded(value) if value is not None else None,
        headers={'Content-Type': 'application/json', 'X-Syncslop-Control': secret})
    with urllib.request.build_opener(_NoRedirect()).open(request, timeout=5) as response:
        return json.load(response)


def _probe(state, manifest, *, require_engine=True):
    status = _app(state, manifest, 'status')
    config = _read(manifest['config_file'])
    if not status.get('running') or status.get('device_id') != config['device_id']:
        raise InstallError('Installed peer did not pass its identity and health probe')
    if require_engine and status.get('engine_ready') is not True:
        raise InstallError('Installed peer page is running but its sync engine is not ready')
    # Check the served UI from the candidate, not merely its Python process.
    runtime = _read(Path(config['private_dir']) / 'runtime.json')
    request = urllib.request.Request(runtime['dashboard_url'] + '/')
    with urllib.request.build_opener(_NoRedirect()).open(request, timeout=5) as response:
        served = response.read(MAX_FILE + 1)
    expected = manifest['active']['files']['peer_dashboard.html']
    if hashlib.sha256(served).hexdigest() != expected:
        raise InstallError('Installed peer did not serve the expected local page')
    return status


def _recover(state):
    journal_path = Path(state) / 'activation.json'
    if not journal_path.exists():
        return
    journal = _read(journal_path, MAX_FILE)
    old = journal['previous']
    if old is None and not (Path(state) / 'installation.json').exists():
        # A first activation can stop before the candidate pointer is published.
        journal_path.unlink()
        return
    current = _manifest(state)
    # Always stop the active candidate before restoring its predecessor.
    # The known-good CLI can stop the shared local runtime even when the new
    # source cannot import. Calling the broken candidate would block recovery.
    if old:
        _app(state, old, 'stop')
    else:
        try:
            _app(state, current, 'stop')
        except InstallError:
            config = _read(current['config_file'])
            if (Path(config['private_dir']) / 'runtime.json').exists():
                raise InstallError('Failed first release still has runtime state; inspect before recovery')
    if old:
        _json(Path(state) / 'installation.json', old)
        if 'config_snapshot' in journal:
            _write(old['config_file'], base64.b64decode(journal['config_snapshot'], validate=True))
        if journal.get('was_running'):
            _app(state, old, 'start'); _probe(state, old)
    else:
        (Path(state) / 'installation.json').unlink(missing_ok=True)
    journal_path.unlink()


def _activate(state, candidate, previous):
    was_running = bool(previous and _app(state, previous, 'status').get('running'))
    journal = {'previous': previous, 'candidate': candidate['active']['id'], 'was_running': was_running}
    _json(Path(state) / 'activation.json', journal)
    try:
        if previous:
            _app(state, previous, 'stop')
        # No runtime can now change the config during the snapshot.
        journal['config_snapshot'] = base64.b64encode(Path(candidate['config_file']).read_bytes()).decode()
        _json(Path(state) / 'activation.json', journal)
        _json(Path(state) / 'installation.json', candidate)
        _app(state, candidate, 'start')
        status = _probe(state, candidate)
    except BaseException:
        # The active pointer may still reference the predecessor if stop failed.
        _recover(state)
        raise
    (Path(state) / 'activation.json').unlink()
    return status


def _first_config(config, state):
    if config.kind not in ('linux', 'termux'):
        raise InstallError('Use the native Windows installer on Windows')
    data = _plain(config.data_dir)
    if state.is_relative_to(data) or data.is_relative_to(state):
        raise InstallError('Peer state and shared storage must be separate')
    # Creating a new identity over existing files can overlap a legacy worker.
    # Folder migration is a separate explicit operation preserving its old plan.
    if data.exists() and any(data.iterdir()):
        raise InstallError('This data folder is already populated. Choose an empty Syncslop folder; automatic legacy migration is not supported')
    data.mkdir(parents=True, exist_ok=True)
    for name in ('files', 'bridge', 'trash'):
        _plain(data / name).mkdir(exist_ok=True)
    probe = data / ('.syncslop-write-' + uuid.uuid4().hex)
    try:
        _write(probe, b'writable'); probe.unlink()
    except OSError:
        raise InstallError('Selected storage is not writable by this device') from None
    private = _private(state / 'peer')
    secrets = _private(private / 'secrets')
    value = {'version': 1, 'device_id': uuid.uuid4().hex, 'mode': 'device',
        'private_dir': str(private), 'secrets_dir': str(secrets), 'syncslop_root': str(data),
        'collections': [{'id': 'files', 'root': str(data / 'files'), 'excludes': []}],
        'peers': [], 'peer_host': '127.0.0.1', 'peer_port': 0, 'dashboard_port': 0,
        'open_browser': False, 'network': {'choice': 'existing'}, 'installer_state_dir': str(state)}
    if config.receive_only:
        value['collections'] = []
        (data / 'files').rmdir()
    if config.device_name:
        value['device_name'] = config.device_name
    path = state / 'device.json'
    _json(path, value)
    return path


def _bootstrap(config, key, bootstrap_source):
    state = _plain(config.state_dir)
    marker = state / 'bootstrap.json'
    if state.exists() and any(state.iterdir()) and not marker.exists() and not (state / 'installation.json').exists():
        raise InstallError('Existing private storage is not owned by the peer installer')
    state = _private(state)
    if marker.exists():
        owned = _read(marker)
        if owned != {'format': 1, 'package': PACKAGE, 'trusted_key': key}:
            raise InstallError('Existing bootstrap trust cannot be replaced')
    else:
        _json(marker, {'format': 1, 'package': PACKAGE, 'trusted_key': key})
    launcher = _private(state / 'launcher') / 'peer_installer.py'
    if not launcher.exists():
        _write(launcher, bootstrap_source)
    return state


def _repair_bootstrap(state, key, bootstrap_source):
    """Repair only before activation, while holding the installation lock."""
    if _read(state / 'bootstrap.json') != {'format': 1, 'package': PACKAGE, 'trusted_key': key}:
        raise InstallError('Existing bootstrap trust cannot be replaced')
    launcher = _plain(state / 'launcher/peer_installer.py')
    if (state / 'installation.json').exists() or launcher.read_bytes() == bootstrap_source:
        return
    if (state / 'activation.json').exists():
        raise InstallError('An interrupted installation still needs activation recovery')
    if (state / 'device.json').exists():
        saved = _read(state / 'device.json')
        if saved.get('installer_state_dir') != str(state):
            raise InstallError('Existing device configuration belongs to another installer')
        if (_plain(saved['private_dir']) / 'runtime.json').exists():
            raise InstallError('An interrupted installation still has runtime state; inspect before recovery')
    _write(launcher, bootstrap_source)



def plan_install(config):
    """Read-only, deterministic inspection before creating device-owned paths."""
    state = _plain(config.state_dir)
    data = _plain(config.data_dir)
    blockers = []
    existing = (state / 'installation.json').exists()
    current_version = None
    if config.kind not in ('linux', 'termux'):
        blockers.append('Use the native Windows installer and adopt_windows on Windows')
    if sys.version_info < (3, 10):
        blockers.append('Python 3.10 or later is required')
    if existing:
        manifest = _manifest(state)
        saved = _read(manifest['config_file'])
        data = _plain(saved['syncslop_root'])
        current_version = manifest['active']['version']
    else:
        if state.exists() and any(state.iterdir()) and not (state / 'bootstrap.json').exists():
            blockers.append('Existing private storage is not owned by this installer')
        if data.exists() and any(data.iterdir()) and not (state / 'device.json').exists():
            blockers.append('A populated destination requires a separate reviewed migration')
    if state.is_relative_to(data) or data.is_relative_to(state):
        blockers.append('Private state and shared storage must be separate')
    parent = data if data.exists() else next((p for p in data.parents if p.exists()), data)
    if not os.access(parent, os.W_OK):
        blockers.append('Selected storage is not writable by this device')
    steps = ['verify_external_release_trust', 'stage_and_validate_sources',
        'reuse_saved_device_state' if existing else 'create_private_device_state',
        'stop_previous_peer' if existing else 'start_initial_peer', 'activate_and_probe_local_page']
    if config.startup:
        steps.append('enable_termux_boot' if config.kind == 'termux' else 'enable_user_startup')
    if config.open_browser:
        steps.append('open_private_local_page')
    return {'version': 1, 'platform': config.kind, 'state_dir': str(state), 'data_root': str(data),
        'existing_installation': existing, 'current_version': current_version, 'steps': steps, 'blockers': blockers}

def _install(config, data, key, version):
    inspection = plan_install(config)
    if inspection['blockers']:
        raise InstallError(inspection['blockers'][0])
    state = _bootstrap(config, key, data['peer_installer.py'])
    with _lock(state):
        _recover(state)
        _repair_bootstrap(state, key, data['peer_installer.py'])
        previous = _manifest(state) if (state / 'installation.json').exists() else None
        if previous:
            if previous['trusted_key'] != key:
                raise InstallError('The existing release trust pin cannot be replaced')
            # Rerun uses saved roots/identity, even if the caller has new defaults.
            config_file = Path(previous['config_file'])
        else:
            if (state / 'device.json').exists():
                config_file = state / 'device.json'
                saved = _read(config_file)
                if saved.get('installer_state_dir') != str(state):
                    raise InstallError('Existing device configuration belongs to another installer')
            else:
                config_file = _first_config(config, state)
        release = _stage(state, data, version)
        if previous and previous['active']['id'] == release['id']:
            _app(state, previous, 'start'); result = _probe(state, previous)
        else:
            if previous and version <= previous['highest_version']:
                raise InstallError('An update must have a higher signed release version')
            candidate = {**(previous or {}), 'format': 1, 'package': PACKAGE,
                'active': release, 'previous': previous['active'] if previous else None,
                'highest_version': max(version, previous['highest_version'] if previous else 0),
                'trusted_key': key, 'config_file': str(config_file), 'python': previous['python'] if previous else sys.executable,
                'home': previous['home'] if previous else str(Path(config.home).absolute()),
                'platform': previous['platform'] if previous else config.kind,
                'startup_enabled': config.startup if not previous else previous.get('startup_enabled', False)}
            result = _activate(state, candidate, previous)
        if config.startup:
            _startup(state, _manifest(state))
    if config.open_browser:
        try:
            control(state, 'open')
        except (OSError, ValueError, RuntimeError):
            # The window explains what it needs. Sync is installed and runs without it.
            print('Syncslop is installed and sync is running. Only its window could not open.', file=sys.stderr)
    return {'state_dir': str(state), 'version': _manifest(state)['active']['version'], 'running': result.get('running', False),
        'device_id': result.get('device_id'), 'data_root': _read(config_file)['syncslop_root']}


def install_source(config, source_root, version=1, *, reviewed_source=False, trusted_public_key=None):
    if not reviewed_source:
        raise InstallError('Initial source installation requires explicit reviewed_source consent')
    source = _plain(source_root)
    if config.state_dir.is_relative_to(source) or source.is_relative_to(config.state_dir):
        raise InstallError('Keep installed private state outside published sources')
    key = _key(trusted_public_key or source / 'peer_release_key.json')
    return _install(config, _source(source, key), key, version)


def install_bundle(config, bundle_path, metadata_path, trusted_public_key):
    key = _key(trusted_public_key)
    release = verify_metadata(metadata_path, key)
    return _install(config, _bundle(bundle_path, release, key), key, release['version'])


def _quoted(value):
    # systemd and desktop Exec parsing are not shell parsing.
    return '"' + str(value).replace('\\', '\\\\').replace('"', '\\"').replace('%', '%%').replace('\n', '') + '"'


def _owned_write(state, path, content, mode=0o600):
    manifest = _manifest(state)
    owned = manifest.get('startup_files', {})
    path = _plain(path)
    if path.exists() and hashlib.sha256(path.read_bytes()).hexdigest() != owned.get(str(path)):
        if path.read_bytes() != content:
            raise InstallError('An existing startup file is not owned by this installation')
    _write(path, content, mode=mode)
    owned[str(path)] = hashlib.sha256(content).hexdigest()
    manifest['startup_files'] = owned
    _json(Path(state) / 'installation.json', manifest)


def _startup(state, manifest, *, activate=True):
    home = _plain(manifest['home'])
    command = [_quoted(manifest['python']), '-B', _quoted(Path(state) / 'launcher/peer_installer.py'), '--state-dir', _quoted(state)]
    joined = ' '.join(command)
    identifier = hashlib.sha256(str(state).encode()).hexdigest()[:12]
    if manifest['platform'] == 'termux':
        import shlex
        shell = '#!/data/data/com.termux/files/usr/bin/sh\nexec ' + shlex.join([manifest['python'], '-B', str(Path(state) / 'launcher/peer_installer.py'), '--state-dir', str(state), 'start']) + '\n'
        _owned_write(state, home / '.termux/boot' / ('syncslop-peer-' + identifier + '.sh'), shell.encode(), 0o700)
        manifest = _manifest(state)
        manifest['startup'] = {'kind': 'termux-boot', 'action_required': 'Install and open Termux:Boot once; allow Android background startup'}
        _json(Path(state) / 'installation.json', manifest)
        return
    unit = 'syncslop-peer-' + identifier + '.service'
    body = '[Unit]\nDescription=Syncslop device peer\n\n[Service]\nType=oneshot\nRemainAfterExit=yes\nKillMode=none\nExecStart=' + joined + ' start\nExecStop=' + joined + ' stop\nTimeoutStartSec=45\nTimeoutStopSec=40\n\n[Install]\nWantedBy=default.target\n'
    _owned_write(state, home / '.config/systemd/user' / unit, body.encode())
    launcher = '[Desktop Entry]\nType=Application\nName=Syncslop\nComment=Open local Syncslop device controls\nExec=' + joined + ' open\nTerminal=false\nCategories=Utility;\n'
    _owned_write(state, home / '.local/share/applications' / ('syncslop-peer-' + identifier + '.desktop'), launcher.encode())
    enabled = False
    if activate and shutil.which('systemctl'):
        for args in (['systemctl', '--user', 'daemon-reload'], ['systemctl', '--user', 'enable', unit]):
            if subprocess.run(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15).returncode:
                break
        else:
            enabled = True
    if not enabled:
        autostart = launcher.replace(' open\n', ' start\n')
        _owned_write(state, home / '.config/autostart' / ('syncslop-peer-' + identifier + '.desktop'), autostart.encode())
    manifest = _manifest(state)
    manifest['startup'] = {'kind': 'systemd-user' if enabled else 'desktop-autostart', 'unit': unit}
    _json(Path(state) / 'installation.json', manifest)


def _open_window(state, manifest):
    source = Path(manifest['native']['app']) if 'native' in manifest else _verify_installed(state,manifest['active'])
    sys.path.insert(0,str(source))
    try:
        from peer_app import open_app_window
        return open_app_window(_local(state,manifest,'/api/ticket',{})['url'], state)
    finally:
        sys.path.pop(0)


def control(state_dir, action):
    state = _plain(state_dir)
    if (state / 'peer-updates.json').exists():
        return _windows_control(state, action)
    if action not in ('start', 'stop', 'status', 'open'):
        raise InstallError('Unknown local peer action')
    if action == 'status':
        manifest = _manifest(state)
        status = _app(state, manifest, 'status')
        return {**status, 'release_version': manifest['active']['version'], 'startup': manifest.get('startup', {})}
    with _lock(state):
        _recover(state)
        manifest = _manifest(state)
        if action == 'stop':
            return _app(state, manifest, 'stop')
        _app(state, manifest, 'start')
        result = _probe(state, manifest, require_engine=False)
        if action == 'open':
            _open_window(state, manifest)
        return {'running': result['running'], 'engine_ready': result.get('engine_ready', False),
            'release_version': manifest['active']['version']}


def rollback(state_dir):
    state = _plain(state_dir)
    if (state / 'peer-updates.json').exists():
        return _windows_rollback(state)
    with _lock(state):
        _recover(state)
        previous = _manifest(state)
        release = previous.get('previous')
        if not release:
            raise InstallError('There is no previous peer release to restore')
        _verify_installed(state, release)
        candidate = {**previous, 'active': release, 'previous': previous['active']}
        status = _activate(state, candidate, previous)
    return {'running': status['running'], 'release_version': release['version']}


def update_bundle(state_dir, bundle_path, metadata_path, trusted_public_key=None):
    state = _plain(state_dir)
    # A native pointer/sidecar mismatch may be the interrupted commit that this
    # adapter must recover. Do not require a coherent manifest before taking
    # its lease and restoring the known predecessor.
    if (state / 'peer-updates.json').exists():
        return _windows_update(state, bundle_path, metadata_path, trusted_public_key)
    previous = _manifest(state)
    if previous.get('platform') == 'windows':
        return _windows_update(state, bundle_path, metadata_path, trusted_public_key)
    key = previous['trusted_key']
    if trusted_public_key is not None and _key(trusted_public_key) != key:
        raise InstallError('Update trust does not match the installation pin')
    config = InstallConfig(home=Path(previous['home']), private_dir=state, platform=previous['platform'],
        startup=False, open_browser=False)
    return install_bundle(config, bundle_path, metadata_path, key)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class _HTTPSRedirect(urllib.request.HTTPRedirectHandler):
    # GitHub Release assets redirect to its HTTPS download CDN. Preserve TLS
    # and the same signed size/hash checks across at most five redirects.
    max_redirections = 5
    max_repeats = 2

    def redirect_request(self, request, fp, code, message, headers, new_url):
        return super().redirect_request(request, fp, code, message, headers, _url(new_url))


def _url(value):
    parsed = urllib.parse.urlsplit(value)
    if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password or parsed.fragment:
        raise InstallError('Signed update downloads require an HTTPS URL without credentials')
    return value


def _download(url, maximum):
    request = urllib.request.Request(_url(url), headers={'User-Agent': 'Syncslop-Peer/1'})
    with urllib.request.build_opener(_HTTPSRedirect()).open(request, timeout=30) as response:
        value = response.read(maximum + 1)
    if len(value) > maximum:
        raise InstallError('Update download is too large')
    return value


def _update_inputs(state, metadata_path=None, channel_url=None, bundle_path=None):
    manifest = _manifest(state)
    if metadata_path and channel_url:
        raise InstallError('Choose a local signed release or one update channel')
    if channel_url is None and metadata_path is None:
        config = _read(manifest['config_file'])
        channel_url = config.get('update_channel_url')
    if channel_url:
        metadata = json.loads(_download(channel_url, MAX_METADATA))
    elif metadata_path:
        metadata = _read(metadata_path)
    else:
        raise InstallError('No signed update channel or local metadata has been selected')
    release = verify_metadata(metadata, manifest['trusted_key'])
    return manifest, metadata, release


STABLE_CHANNEL = 'https://github.com/eldiegoveliz/syncslop/releases/latest/download/syncslop-peer.json'


def _release_identity(release):
    return {'version': release['version'], 'sha256': release['sha256']}


def failed_release(state):
    """The release whose last activation did not complete, or None."""
    try:
        value = _read(Path(state) / 'failed-update.json')
    except (FileNotFoundError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _failed_before(state, release):
    failed = failed_release(state) or {}
    return {key: failed.get(key) for key in ('version', 'sha256')} == _release_identity(release)


def desktop_update_once(state, stop):
    """Check one signed native install. Never block the sync event loop."""
    state = _plain(state)
    manifest = _windows_manifest(state)
    settings = _read(manifest['config_file'])
    if settings.get('update_channel_url') != STABLE_CHANNEL or settings.get('auto_updates') is False:
        return 'disabled'
    if stop.is_set():
        return 'stopped'
    found = check_update(state)
    if not found['update_available']:
        return 'current'
    if found['failed_before']:
        # The rollback restarted this app. Trying the same bytes again would
        # restart it forever; wait for another release or a manual install.
        return 'failed_before'
    if stop.is_set():
        return 'stopped'
    # The external worker fetches and verifies the complete bundle before
    # requesting the short drain lease. It owns stop/start and rollback.
    request = request_update(state, wait_for_idle=True)
    release_update_request(state, request['request_id'])
    return request['request_id']


def watch_desktop_releases(config, stop):
    state = config.get('installer_state_dir')
    if (not state or not (Path(state) / 'peer-updates.json').is_file()
            or config.get('update_channel_url') != STABLE_CHANNEL or config.get('auto_updates') is False):
        return
    import threading
    def check():
        delay = 90
        while not stop.wait(delay):
            try:
                result = desktop_update_once(state, stop)
                delay = 6 * 3600
            except Exception as error:
                result = type(error).__name__
                delay = 3600
            try:
                _json(Path(state) / 'automatic-update.json', {'time': int(time.time()), 'result': result})
            except OSError:
                pass
    threading.Thread(target=check, name='desktop-updates', daemon=True).start()


def check_update(state_dir, *, metadata_path=None, channel_url=None):
    state = _plain(state_dir)
    manifest, metadata, release = _update_inputs(state, metadata_path, channel_url)
    return {'current_version': manifest['active']['version'], 'available_version': release['version'],
        'update_available': release['version'] > manifest['highest_version'], 'signature_verified': True,
        'failed_before': _failed_before(state, release)}


def request_update(state_dir, *, bundle_path=None, metadata_path=None, channel_url=None, wait_for_idle=False, request_id=None):
    """Persist then launch an external worker. Caller must release AFTER its acknowledgment."""
    state = _plain(state_dir)
    manifest, metadata, release = _update_inputs(state, metadata_path, channel_url)
    if request_id is not None:
        directory = _request_dir(state, request_id)
        if (directory / 'request.json').exists():
            if _read(directory / 'metadata.json') != metadata:
                raise InstallError('An update request identity cannot select a different release')
            return {'accepted': True, 'request_id': request_id,
                    'phase': _read(directory / 'request.json')['phase']}
    if release['version'] <= manifest['highest_version']:
        raise InstallError('The signed release is not newer than the highest accepted version')
    if bundle_path:
        bundle_path = str(_plain(bundle_path))
        _bundle(bundle_path, release, manifest['trusted_key'])
    elif not release.get('bundle_url'):
        raise InstallError('The signed release has no bundle URL; choose a local bundle file')
    identifier = request_id or uuid.uuid4().hex
    directory = _private(state / 'update-requests' / identifier)
    _json(directory / 'metadata.json', metadata)
    if bundle_path:
        # A durable acceptance owns the verified local bytes, not a mutable
        # pathname supplied by the GUI. Removal of the original is harmless.
        with Path(bundle_path).open('rb') as input_file:
            content = input_file.read(MAX_BUNDLE + 1)
        if len(content) > MAX_BUNDLE:
            raise InstallError('Local update bundle is too large')
        owned_bundle = directory / release['bundle_name']
        _write(owned_bundle, content)
        _bundle(owned_bundle, release, manifest['trusted_key'])
        bundle_path = str(owned_bundle)
    request = {'id': identifier, 'phase': 'waiting_acknowledgment', 'bundle_path': bundle_path,
        'wait_for_idle': wait_for_idle,
        'version': release['version'], 'created_at': int(time.time())}
    _json(directory / 'request.json', request)
    _launch_worker(state, identifier)
    return {'accepted': True, 'request_id': identifier, 'phase': request['phase']}


def _request_dir(state, identifier):
    if not isinstance(identifier, str) or not re.fullmatch('[0-9a-f]{32}', identifier):
        raise InstallError('Invalid update request identity')
    return _plain(Path(state) / 'update-requests' / identifier)


def _launch_worker(state, identifier):
    directory = _request_dir(state, identifier)
    with (directory / 'worker.log').open('ab') as output:
        if os.name != 'nt':
            (directory / 'worker.log').chmod(0o600)
        process = subprocess.Popen([_manifest(state)['python'], '-B', str(_dispatcher(state)),
            '--state-dir', str(state), 'worker', '--request-id', identifier], cwd=state,
            stdout=output, stderr=output, start_new_session=True, close_fds=True,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0,
            env={**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'})
    # Reap the detached worker if this app remains alive (failed or deferred updates).
    import threading
    threading.Thread(target=process.wait, daemon=True).start()
    return process.pid


def release_update_request(state_dir, request_id):
    state = _plain(state_dir)
    directory = _request_dir(state, request_id)
    request = _read(directory / 'request.json')
    if request['phase'] not in ('complete', 'failed'):
        _write(directory / 'released', b'acknowledged\n')
        # Relaunch is safe: the request has a separate cross-process worker lock.
        _launch_worker(state, request_id)
    return {'request_id': request_id, 'released': True}


def update_request_status(state_dir, request_id):
    value = _read(_request_dir(_plain(state_dir), request_id) / 'request.json')
    return {key: value[key] for key in ('id', 'phase', 'version', 'created_at', 'result', 'error') if key in value}


def _worker(state, identifier):
    directory = _request_dir(state, identifier)
    with _lock(directory):
        request = _read(directory / 'request.json')
        if request['phase'] in ('complete', 'failed'):
            return
        # Waiting is bounded and consumes no runtime state. A later release can
        # relaunch after reboot; elapsed time is never treated as acknowledgment.
        deadline = time.monotonic() + 60
        while not (directory / 'released').exists():
            if time.monotonic() > deadline:
                return
            time.sleep(0.2)
        request['phase'] = 'preparing'
        _json(directory / 'request.json', request)
        try:
            if (state / 'peer-updates.json').exists():
                # Native activation and its version sidecar can disagree after
                # a crash. Preflight needs only the immutable external authority;
                # update_bundle recovers and validates the active version under
                # the installation lease before it can change any source.
                saved = _read(state / 'peer-updates.json', MAX_FILE)
                if saved.get('format') != 1 or saved.get('package') != PACKAGE:
                    raise InstallError('Unsupported native updater state')
                trusted_key = _key(saved['trusted_key'])
            else:
                trusted_key = _manifest(state)['trusted_key']
            metadata = _read(directory / 'metadata.json')
            release = verify_metadata(metadata, trusted_key)
            bundle = request.get('bundle_path')
            if not bundle:
                bundle = directory / release['bundle_name']
                _write(bundle, _download(release['bundle_url'], MAX_BUNDLE))
            _bundle(bundle, release, trusted_key)
            current = None
            if not (state / 'peer-updates.json').exists():
                with _lock(state):
                    _recover(state)
                current = _manifest(state)
            # A process can die after activation commits but before the request
            # records completion. Recognize the exact signed file inventory.
            if (current and current['active']['version'] == release['version'] and
                    current['active']['files'] == release['files']):
                request['result'] = {'release_version': release['version'], 'already_active': True}
                request['phase'] = 'complete'
                _json(directory / 'request.json', request)
                return
            if request.get('wait_for_idle'):
                request['phase'] = 'waiting_idle'
                _json(directory / 'request.json', request)
                # Drain new scheduling and finish the current outgoing batch.
                # Incoming bounded requests finish during the graceful stop.
                # Old engines without this endpoint must be stopped explicitly.
                deadline = time.monotonic() + 60
                native = current is None
                if native:
                    current = _windows_manifest(state)
                while True:
                    status = _windows_control(state, 'status') if native else _app(state, current, 'status')
                    if not status.get('running'):
                        if native:
                            raise InstallError('Desktop stopped before automatic activation')
                        break
                    try:
                        idle = _local(state, current, '/api/update-drain', {})['idle']
                    except urllib.error.HTTPError as error:
                        if error.code in (400, 404):
                            request['phase'] = 'waiting_stop'
                            _json(directory / 'request.json', request)
                            return
                        raise
                    if idle:
                        break
                    if time.monotonic() >= deadline:
                        return  # Later resume/retry renews the bounded lease.
                    time.sleep(0.2)
            request['phase'] = 'activating'
            _json(directory / 'request.json', request)
            request['result'] = update_bundle(state, bundle, directory / 'metadata.json')
            request['phase'] = 'complete'
        except Exception as error:
            request['phase'] = 'failed'
            request['error'] = type(error).__name__
        _json(directory / 'request.json', request)



def _dispatcher(state):
    if (Path(state) / 'peer-updates.json').exists():
        # Older stable dispatchers cannot drain a native desktop. Invoke the
        # installed peer's dispatcher when running inside that release.
        active = _windows_manifest(state)['native']
        installed = _plain(Path(active['app']) / 'peer_installer.py')
        if installed == Path(__file__).absolute() or not (Path(state) / 'peer_installer.py').exists():
            return installed
        return Path(state) / 'peer_installer.py'
    return Path(state) / 'launcher/peer_installer.py'


def _windows_launcher(state):
    import importlib.util
    sys.path.insert(0, str(state))
    spec = importlib.util.spec_from_file_location('syncslop_native_activation', _plain(Path(state) / 'peer_windows_launcher.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _inventory(root):
    root = _plain(root)
    if sys.platform.startswith('linux') and not root.exists():
        return {}  # Arch uses system OpenSSL and has no embedded Windows runtime.
    if not root.is_dir():
        raise InstallError('Windows crypto vendor directory is unavailable')
    result = {}
    total = 0
    for path in sorted(root.rglob('*')):
        path = _plain(path)
        if path.is_dir() or '__pycache__' in path.parts or path.suffix == '.pyc':
            continue
        if not path.is_file():
            raise InstallError('Windows vendor contains a nonregular entry')
        total += path.stat().st_size
        if len(result) >= 4096 or total > 512 * 1024**2:
            raise InstallError('Windows vendor inventory is too large')
        result[path.relative_to(root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def adopt_windows(state_dir, trusted_public_key, *, reviewed_source=False, bundle_path=None, metadata_path=None):
    """Adopt the native install's activation/runtime, with explicit initial trust."""
    if not reviewed_source:
        raise InstallError('Windows update adoption requires reviewed initial source consent')
    state = _plain(state_dir)
    native = _windows_launcher(state)
    active = native._read_manifest(state)
    key = _key(trusted_public_key)
    with _lock(state):
        sidecar = state / 'peer-updates.json'
        if sidecar.exists():
            saved = _read(sidecar, MAX_FILE)
            if saved['trusted_key'] != key:
                raise InstallError('Windows release trust cannot be replaced')
        else:
            saved = None
        # A verified bundle may also take over an activation made outside the
        # signed updater. The trust pin and version floor stay in force.
        repair = saved is not None and bool(bundle_path)
        if saved is None or repair:
            app = _plain(active['app'])
            version = 0
            if bool(bundle_path) != bool(metadata_path):
                raise InstallError('Initial signed Windows adoption requires both bundle and metadata')
            if bundle_path:
                release = verify_metadata(metadata_path, key)
                if repair and release['version'] < saved['highest_version']:
                    raise InstallError('Windows release cannot be downgraded')
                data = _bundle(bundle_path, release, key)
                for name, content in data.items():
                    if name in ('peer_release_key.json', 'install-peer.sh'):
                        continue  # Initial native staging copies executable app sources.
                    if _plain(app / name).read_bytes() != content:
                        raise InstallError('Initial Windows application differs from the signed engine')
                version = release['version']
            vendor = _inventory(app / 'vendor')
            bootstrap = _plain(app / 'peer_embedded_bootstrap.py').read_bytes()
            _json(sidecar, {'format': 1, 'package': PACKAGE, 'trusted_key': key,
                'highest_version': version, 'release_version': version,
                'vendor': vendor, 'bootstrap_sha256': hashlib.sha256(bootstrap).hexdigest(),
                'active_native_version': active['version'],
                'release_versions': {**(saved or {}).get('release_versions', {}), active['version']: version}})
        launcher = state / 'peer_installer.py'
        if not repair and launcher.exists() and launcher.read_bytes() != Path(__file__).read_bytes():
            raise InstallError('Windows already has another stable updater dispatcher')
        _write(launcher, Path(__file__).read_bytes())
        config = _read(active['config'])
        config['installer_state_dir'] = str(state)
        _json(active['config'], config)
    return {'adopted': True, 'state_dir': str(state), 'native_version': active['version']}


def _windows_manifest(state):
    value = _read(Path(state) / 'peer-updates.json', MAX_FILE)
    if value.get('format') != 1 or value.get('package') != PACKAGE:
        raise InstallError('Unsupported native updater state')
    native = _windows_launcher(state)._read_manifest(state)
    _key(value['trusted_key'])
    if value['active_native_version'] != native['version']:
        raise InstallError('Native activation changed outside the signed updater; review adoption again')
    return {**value, 'platform': 'windows', 'python': native['python'], 'config_file': native['config'],
        'active': {'version': value['release_version']}, 'native': native}




def _windows_recover(state):
    journal_path = Path(state) / 'peer-update-activation.json'
    if not journal_path.exists():
        return
    journal = _read(journal_path, MAX_FILE)
    native = _windows_launcher(state)
    from peer_platform import durable_write_json, exclusive_lock
    previous = journal['previous']
    if not re.fullmatch('[A-Za-z0-9_-]{1,100}', previous.get('version', '')):
        raise InstallError('Invalid native recovery release identity')
    # Native validation resolves the current app. Restore the known predecessor
    # pointer under the native lock; use its good CLI to stop a broken candidate.
    old_app = _plain(Path(state) / 'releases' / previous['version'] / 'app')
    old = {**previous, 'app': str(old_app)}
    with exclusive_lock(Path(state) / 'activation.lock'):
        if native._run(old, 'stop', capture=True).returncode:
            raise InstallError('Native interrupted update could not quiesce its runtime')
        durable_write_json(Path(state) / 'activation.json', previous)
        _write(previous['config'], base64.b64decode(journal['config_snapshot'], validate=True))
        _json(Path(state) / 'peer-updates.json', journal['saved'])
        if native._run(old, 'start', capture=True).returncode:
            raise InstallError('Native interrupted update could not restore the predecessor')
        native._health(old, require_engine=journal.get('previous_engine_ready', True))
    journal_path.unlink()


def recover_windows(state_dir):
    """Call at native startup after an interrupted update, before reading status."""
    state = _plain(state_dir)
    from peer_platform import exclusive_lock, LockBusy
    try:
        # LockFileEx and CRT _locking share the same native byte-range lock;
        # POSIX uses the same flock as _lock. A live updater is not a crash.
        with exclusive_lock(state / 'installation.lock'):
            existed = (state / 'peer-update-activation.json').exists()
            _windows_recover(state)
    except LockBusy:
        return {'recovered': False, 'busy': True}
    return {'recovered': existed, 'busy': False}

def _windows_control(state, action):
    if action not in ('start', 'stop', 'status', 'open'):
        raise InstallError('Unknown native peer action')
    if action in ('start', 'open') and (Path(state) / 'peer-update-activation.json').exists():
        recovery = recover_windows(state)
        if recovery.get('busy'):
            return {'update_in_progress': True}
    manifest = _windows_manifest(state)
    native = _windows_launcher(state)
    result = native._run(manifest['native'], 'start' if action == 'open' else action, capture=True)
    if result.returncode:
        raise InstallError('Native peer control failed')
    value = json.loads(result.stdout)
    if action == 'open':
        value = {'running': True, 'window': _open_window(state, manifest)}
    value['release_version'] = manifest['active']['version']
    return value


def _windows_rollback(state):
    native = _windows_launcher(state)
    with _lock(state):
        saved = _read(Path(state) / 'peer-updates.json', MAX_FILE)
        previous = native._read_manifest(state, 'previous.json')
        version = saved.get('release_versions', {}).get(previous['version'])
        if version is None:
            raise InstallError('Previous native version was not adopted by this updater')
        candidate = {k: v for k, v in previous.items() if k != 'app'}
        native.activate(Path(state), candidate)
        saved['release_version'] = version
        saved['active_native_version'] = previous['version']
        _json(Path(state) / 'peer-updates.json', saved)
    return {'running': True, 'release_version': version}

def _windows_update(state, bundle_path, metadata_path, trusted_public_key=None):
    native = _windows_launcher(state)
    with _lock(state):
        _windows_recover(state)
        saved = _read(Path(state) / 'peer-updates.json', MAX_FILE)
        manifest = _windows_manifest(state)
        key = saved['trusted_key']
        if trusted_public_key is not None and _key(trusted_public_key) != key:
            raise InstallError('Update trust does not match the Windows pin')
        release = verify_metadata(metadata_path, key)
        if release['version'] <= saved['highest_version']:
            raise InstallError('Windows update must be newer than the highest accepted release')
        data = _bundle(bundle_path, release, key)
        current = manifest['native']
        old_app = _plain(current['app'])
        if _inventory(old_app / 'vendor') != saved['vendor']:
            raise InstallError('Installed Windows crypto vendor bytes have changed')
        bootstrap = _plain(old_app / 'peer_embedded_bootstrap.py').read_bytes()
        if hashlib.sha256(bootstrap).hexdigest() != saved['bootstrap_sha256']:
            raise InstallError('Installed embedded bootstrap has changed')
        version = 'peer-' + str(release['version']) + '-' + release['sha256'][:16]
        directory = _plain(Path(state) / 'releases' / version)
        if directory.exists():
            app = _plain(directory / 'app')
            expected = set(data) | {'peer_embedded_bootstrap.py', 'vendor', '__pycache__'}
            if {p.name for p in app.iterdir()} - expected:
                raise InstallError('An interrupted native candidate has unexpected files')
            for name, content in data.items():
                if _plain(app / name).read_bytes() != content:
                    raise InstallError('An interrupted native candidate has changed')
            if (app / 'peer_embedded_bootstrap.py').read_bytes() != bootstrap or _inventory(app / 'vendor') != saved['vendor']:
                raise InstallError('An interrupted native candidate failed its runtime check')
            native._probe_staged(Path(state), app, Path(current['python']), tls=not sys.platform.startswith('linux'))
        else:
            staging = _private(Path(state) / 'releases' / ('update-staging-' + uuid.uuid4().hex))
            try:
                app = _private(staging / 'app')
                for name, content in data.items():
                    _write(app / name, content)
                _write(app / 'peer_embedded_bootstrap.py', bootstrap)
                if (old_app / 'vendor').is_dir():
                    shutil.copytree(old_app / 'vendor', app / 'vendor', ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
                if _inventory(app / 'vendor') != saved['vendor']:
                    raise InstallError('Copied Windows crypto vendor failed its byte check')
                native._probe_staged(Path(state), app, Path(current['python']), tls=not sys.platform.startswith('linux'))
                os.replace(staging, directory)
            finally:
                if staging.exists():
                    shutil.rmtree(staging)
        candidate = {k: v for k, v in current.items() if k != 'app'}
        candidate['version'] = version
        # Native activation owns its existing activation.lock, stop/start, and
        # real failed-start restoration. No separate active pointer is created.
        previous_engine_ready = native._health(current).get('engine_ready') is True
        # Record the attempt before interrupting the app, so a crash or power
        # loss during the switch counts as a failure too. Success removes it.
        failure = Path(state) / 'failed-update.json'
        _json(failure, {**_release_identity(release), 'time': int(time.time())})
        stopped = native._run(current, 'stop', capture=True)
        if stopped.returncode:
            raise InstallError('Native peer did not stop before update activation')
        journal = {'saved': saved, 'previous': {k: v for k, v in current.items() if k != 'app'},
            'config_snapshot': base64.b64encode(Path(current['config']).read_bytes()).decode(),
            'previous_engine_ready': previous_engine_ready}
        _json(Path(state) / 'peer-update-activation.json', journal)
        try:
            native.activate(Path(state), candidate)
            if native._health(native._read_manifest(Path(state))).get('engine_ready') is not True:
                raise InstallError('Native candidate page is running but its sync engine is not ready')
            saved.setdefault('release_versions', {})[version] = release['version']
            saved['highest_version'] = release['version']
            saved['release_version'] = release['version']
            saved['active_native_version'] = version
            _json(Path(state) / 'peer-updates.json', saved)
        except BaseException:
            _windows_recover(state)
            raise
        (Path(state) / 'peer-update-activation.json').unlink()
        failure.unlink(missing_ok=True)
        return {'running': True, 'version': release['version'], 'state_dir': str(state)}

def android_overview(value):
    """Project an existing snapshot to labels and counts for the Android launcher."""
    peers = value.get('peers', {})
    folders = value.get('collections', [])
    progress = value.get('progress', {})
    paused = value.get('paused', {})
    paused_ids = {name for name, enabled in paused.items() if enabled} if isinstance(paused, dict) else set(paused)
    scan_retries = value.get('archive_scan_retries', [])
    folder_rows, device_rows = [], []
    if value.get('running'):
        unavailable = value.get('engine_ready') is False
        for folder in folders[:64]:
            name = folder['id']
            phase = progress.get(name, {}).get('phase')
            retries = [item for item in scan_retries if item.get('collection') == name]
            retry_count = value.get('archive_scan_retry_counts', {}).get(name, len(retries))
            source_issues = value.get('archive_source_issues', {}).get(name, {})
            state = ('Waiting for storage' if unavailable else 'Paused' if name in paused_ids else 'Needs attention' if phase == 'blocked' or source_issues.get('count')
                     else 'Retrying folder scan' if retry_count or phase == 'retrying'
                     else 'Preparing' if phase in ('scanning', 'not-scanned')
                     else 'Choose a vault' if folder.get('mode') == 'vault' and not folder.get('archive_targets')
                     else '')
            reads = progress.get(name, {})
            tone = 'attention' if unavailable or phase == 'blocked' or retry_count or source_issues.get('count') else 'active' if phase == 'scanning' else ''
            row = {'name': name, 'state': state, 'tone': tone, 'mode': folder.get('mode', 'sync'),
                                'scanned': reads.get('scanned', 0),
                                'changed': reads.get('changed', 0), 'phase': phase or 'not-scanned',
                                'targets': len(folder.get('archive_targets', []))}
            if retry_count:
                row.update(retries=retry_count, scan_issues=[{key: item[key] for key in
                    ('path', 'error', 'attempts', 'ready_at', 'inventory') if key in item} for item in retries[:8]])
            if reads.get('error'):
                row.update(issue=reads['error'], issue_path=reads.get('blocked_path', ''), can_retry=True)
            if reads.get('last_path'):
                row['scan_path'] = reads['last_path']
            if retry_count:
                row['can_retry'] = True
            if source_issues.get('count'):
                row.update(source_issue_count=source_issues['count'], source_issues=source_issues.get('issues', []), can_retry=True)
            if folder.get('location'):
                row['location'] = folder['location']
            folder_rows.append(row)
        for peer_id, peer in list(peers.items())[:64]:
            name = ''.join(c for c in (peer.get('name') or '')[:80] if c.isprintable()).strip()
            pending = peer.get('waiting') or value.get('archive_targets_pending', {}).get(peer_id)
            # Older engines have transfer counters but no authenticated-contact flag.
            confirmed = peer.get('confirmed')
            saved = 'Paired' if confirmed or peer.get('applied') or peer.get('received') else 'Saved'
            state = ('Status unavailable' if unavailable else 'Waiting for first connection' if confirmed is False
                     else 'Needs attention' if peer.get('error') else 'Work pending' if pending else saved)
            device_rows.append({'id': peer_id, 'name': name or 'Device', 'state': state,
                                'applied': peer.get('applied', 0), 'pending': peer.get('pending', 0),
                                'tone': 'attention' if peer.get('error') else 'active' if pending and not unavailable else ''})

    def status(title, detail, tone='neutral'):
        result = {'title': title, 'detail': detail, 'tone': tone}
        if value.get('running'):
            result.update(folders=folder_rows, devices=device_rows, folder_count=len(folders), device_count=len(peers))
        if value.get('engine_ready') and isinstance(value.get('activity'), dict):
            result['activity'] = value['activity']
        if value.get('held_deletion_count') or value.get('conflict_count'):
            result['review_changes'] = True
        if value.get('runtime_error'):
            result['issue'] = value['runtime_error']
        other_errors = [error for key, error in value.get('local_errors', {}).items()
                        if not key.startswith(('scan:', 'archive-scan:'))]
        if other_errors:
            result['local_issues'] = other_errors[:8]
        if value.get('native_folder_add') is True:
            result['can_add_folder'] = True
        if type(value.get('release_version')) is int:
            result['engine_version'] = value['release_version']
        endpoint = urllib.parse.urlsplit(value.get('peer_url') or '')
        if endpoint.hostname in ('127.0.0.1', '::1', 'localhost'):
            result['needs_network'] = True
        return result

    if not value.get('running'):
        return {**status('Sync is stopped', 'Start sync to check your folders.', 'attention'), 'stopped': True}
    if value.get('engine_ready') is False:
        return {**status('Waiting for phone storage', 'Reconnect the saved folder, then retry.', 'attention'),
                'storage_blocked': True}
    if value.get('held_deletion_count') or value.get('conflict_count'):
        return status('Review changes', 'Sync has changes that need review.', 'attention')
    if (value.get('runtime_error') or value.get('local_errors') or value.get('archive_discovery_unavailable_count')
            or value.get('archive_scan_retry_count') or scan_retries
            or any(item.get('phase') == 'blocked' for item in progress.values())):
        return status('Some files need attention',
                      'Open a folder to see the error, affected path, and retry time.', 'attention')

    if not peers:
        return status('Connect another device', 'Pair with the device that will sync files or keep backups.')
    if any(folder.get('mode') == 'vault' and not folder.get('archive_targets') for folder in folders):
        return status('Choose a backup destination', 'Open Folders to choose the device that will keep copies.')
    if folders and all(folder.get('id') in paused_ids for folder in folders):
        return status('Sync is paused', 'Check your folders for paused sync.')
    if any(item.get('phase') in ('scanning', 'not-scanned') for item in progress.values()):
        return status('Preparing your folders', 'Syncslop is checking files before it can send them.')

    archive_wait = value.get('archive_pending_count', 0)
    sync_wait = value.get('pending_apply', 0) + sum(peer.get('pending', 0) for peer in peers.values())
    if any(peer.get('error') or peer.get('confirmed') is False for peer in peers.values()):
        return status('Waiting for a device',
                      'Check that the other device is awake, connected, and running Syncslop.', 'attention')
    if archive_wait or sync_wait:
        return status('Files still waiting',
                      f'{sync_wait} sync changes and {archive_wait} backups pending.')
    archived = value.get('archive_archived_count', 0)
    if archived and archived == value.get('archive_captured_count'):
        return status('Backups confirmed',
                      f'{archived} backed-up versions confirmed by every selected vault.',
                      'ready')
    if any(folder.get('mode') == 'vault' for folder in folders):
        return status('Ready to back up', 'Waiting for a confirmed copy.')
    if any(peer.get('unshared_collections') for peer in peers.values()):
        return status('Match your folders', 'Open Folders to see what needs to be added on the other device.')
    if not folders:
        return status('Saved devices', 'Choose the folders you want to share.')
    return status('No sync changes waiting', '', 'ready')


def _android_control(state, manifest, request):
    operations = {'retry': 'sync.retry', 'pause': 'sync.pause', 'resume': 'sync.resume',
                  'network': 'network.apply', 'invite': 'pairing.create', 'join': 'pairing.import',
                  'confirm': 'pairing.confirm', 'folder': 'folders.add'}
    operation = request.get('operation')
    identifier = request.get('request_id')
    if not isinstance(identifier, str) or not re.fullmatch(r'[a-f0-9]{32}', identifier):
        raise InstallError('Invalid local control request ID')
    if operation != 'poll':
        args = request.get('args', {})
        fields = {'retry': set(), 'pause': {'collection'}, 'resume': {'collection'},
                  'network': set(), 'invite': set(), 'join': {'code'}, 'confirm': {'code'},
                  'folder': {'id', 'root', 'mode', 'archive_targets'}}
        if operation not in operations or not isinstance(args, dict) or set(args) != fields[operation]:
            raise InstallError('Unsupported Android control')
        if operation in ('pause', 'resume') and (not isinstance(args['collection'], str)
                or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}', args['collection'])):
            raise InstallError('Choose a sync folder')
        if operation == 'retry' and not _app(state, manifest, 'status').get('running'):
            control(state, 'start')
        if operation == 'folder' and not _local(state, manifest, '/api/status').get('native_folder_add'):
            return {'state': 'failed', 'message': 'Update the sync engine to add folders here.'}
        if operation == 'network':
            args = {'choice': 'existing', 'local_network': True}
        if operation == 'invite':
            # The phone need not collect a second code when both can connect.
            args = {'direct': True}
        _local(state, manifest, '/api/actions', {'id': identifier, 'action': operations[operation], 'args': args})
    deadline = time.monotonic() + 4
    while True:
        job = _local(state, manifest, '/api/jobs/' + identifier)
        status = job['state']
        if status in ('done', 'failed'):
            result = job.get('result', {})
            if status == 'failed':
                # Do not forward exceptions, local paths or pairing material.
                return {'state': status, 'message': {
                    'network': 'Join Wi-Fi, then try again.',
                    'invite': 'Check your connection and try again.',
                    'join': 'Check the invitation code and try again.',
                    'confirm': 'Check the reply code and try again.',
                    'folder': 'Check that the folder is accessible and separate from your other sync folders.',
                }.get(operation, 'The operation couldn’t finish. Try again.')}
            return {'state': status, **{key: result[key] for key in ('code', 'reply', 'delivered', 'retrying', 'expires', 'engine_ready') if key in result}}
        if time.monotonic() >= deadline:
            return {'state': 'pending'}
        time.sleep(.15)


def android_action(request, *, trusted_public_key, home=None, bundle_path=None, metadata_path=None):
    """Typed APK/Termux boundary. The returned browser URL is transient local IPC."""
    if not isinstance(request, dict) or set(request) - {'action', 'bundle_url', 'metadata_url', 'data_root', 'startup', 'request_id', 'operation', 'args'}:
        raise InstallError('Unsupported Android peer request fields')
    action = request.get('action')
    if 'startup' in request and type(request['startup']) is not bool:
        raise InstallError('Android startup choice must be boolean')
    if action not in ('bootstrap', 'start', 'stop', 'status', 'open', 'check_update', 'update', 'rollback',
                      'bundle_status', 'bundle_update', 'resume_update', 'native'):
        raise InstallError('Unsupported Android peer action')
    home = _plain(home or Path.home())
    config = InstallConfig(home=home, platform='termux', startup=request.get('startup', True), open_browser=False)
    state = config.state_dir
    key = _key(trusted_public_key)
    # Access repair must not activate a bundled upgrade or undo a rollback.
    if action == 'bootstrap' and (state / 'installation.json').exists():
        with _lock(state):
            if _manifest(state)['trusted_key'] != key:
                raise InstallError('APK release trust does not match the installed peer')
            _recover(state)
            # Interrupted first activation may have removed the unproven candidate.
            if (state / 'installation.json').exists():
                installed = _manifest(state)
                if installed['trusted_key'] != key:
                    raise InstallError('APK release trust does not match the installed peer')
                action = 'start'
        if action == 'start':
            result = control(state, 'start')
            # Boot registration is optional. Never overwrite an unowned script.
            if config.startup and installed.get('startup_enabled') and 'startup' not in installed:
                try:
                    with _lock(state):
                        if _manifest(state) == installed:
                            _startup(state, installed)
                except (InstallError, OSError):
                    result['startup_pending'] = True
            return result
    if action == 'bootstrap':
        if request.get('data_root'):
            config.data_root = _plain(request['data_root'])
        if bool(bundle_path) != bool(metadata_path):
            raise InstallError('Packaged Android bootstrap needs both signed assets')
        if bundle_path:
            result = install_bundle(config, bundle_path, metadata_path, key)
        else:
            metadata = json.loads(_download(request['metadata_url'], MAX_METADATA))
            release = verify_metadata(metadata, key)
            url = request.get('bundle_url') or release.get('bundle_url')
            with tempfile.TemporaryDirectory(prefix='syncslop-peer-', dir=_private(home / '.cache')) as work:
                bundle, meta = Path(work) / release['bundle_name'], Path(work) / 'release.json'
                _write(bundle, _download(url, MAX_BUNDLE)); _json(meta, metadata)
                result = install_bundle(config, bundle, meta, key)
        if request.get('metadata_url'):
            saved = _read(state / 'device.json')
            saved['update_channel_url'] = _url(request['metadata_url'])
            _json(state / 'device.json', saved)
        return result
    manifest = _manifest(state)
    if manifest['trusted_key'] != key:
        raise InstallError('APK release trust does not match the installed peer')
    if action == 'native':
        return _android_control(state, manifest, request)
    if action == 'resume_update':
        identifier = request.get('request_id')
        if not (_request_dir(state, identifier) / 'request.json').exists():
            return {'phase': 'not_found', 'id': identifier}
        result = update_request_status(state, identifier)
        if result['phase'] not in ('complete', 'failed'):
            release_update_request(state, identifier)
        return result
    if action in ('bundle_status', 'bundle_update'):
        if not metadata_path:
            raise InstallError('This APK has no bundled signed engine')
        release = verify_metadata(metadata_path, key)
        result = {'current_version': manifest['active']['version'], 'bundled_version': release['version'],
                  'update_available': release['version'] > manifest['highest_version'],
                  'signature_verified': True, 'engine_matches_apk': manifest['active']['version'] == release['version']}
        if action == 'bundle_status' or not result['update_available']:
            return result
        if not bundle_path:
            raise InstallError('A bundled engine update requires the signed bundle')
        data = _bundle(bundle_path, release, key)
        # Refresh the stable dispatcher only from the verified, consented
        # release. Existing installed dispatchers may predate idle/retry support.
        with _lock(state):
            latest = _manifest(state)
            if release['version'] <= latest['highest_version']:
                return {**result, 'update_available': False}
            _write(_dispatcher(state), data['peer_installer.py'])
        value = request_update(state, bundle_path=bundle_path, metadata_path=metadata_path, wait_for_idle=True,
                               request_id=request.get('request_id'))
        release_update_request(state, value['request_id'])
        return value
    if action in ('start', 'stop', 'status'):
        result = control(state, action)
        if action == 'status' and result.get('collections'):
            # Only show user folders in Android storage or relative to the Termux picker.
            for folder in result['collections']:
                if not folder.get('root'):
                    continue
                root = Path(folder['root'])
                if root and root.is_relative_to(home):
                    folder['location'] = 'Termux / ' + str(root.relative_to(home))
                elif root and root.is_relative_to('/storage'):
                    folder['location'] = str(root)
        return result
    if action == 'open':
        control(state, 'start')
        return {'action': 'open_local_page', 'url': _local(state, _manifest(state), '/api/ticket', {})['url']}
    if action == 'rollback':
        return rollback(state)
    if action == 'check_update':
        return check_update(state, channel_url=request.get('metadata_url'))
    value = request_update(state, channel_url=request.get('metadata_url'))
    # APK IPC is not the peer server being stopped: durable acceptance is already
    # written before releasing. The APK displays the request status afterwards.
    release_update_request(state, value['request_id'])
    return value


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state-dir', type=Path)
    parser.add_argument('--home', type=Path, default=Path.home())
    storage = parser.add_mutually_exclusive_group()
    storage.add_argument('--data-root', type=Path, help='Empty data folder for a first install; saved paths are retained on rerun')
    storage.add_argument('--hidden-data', action='store_true',
                         help='Linux first install: use ~/.Syncslop instead of ~/Syncslop; existing data is never moved')
    parser.add_argument('--no-startup', action='store_true')
    parser.add_argument('--no-browser', action='store_true')
    parser.add_argument('--platform', choices=('auto', 'linux', 'termux'), default='auto')
    parser.add_argument('action', choices=('inspect', 'install', 'start', 'stop', 'status', 'open', 'check-update', 'update', 'rollback', 'worker'))
    parser.add_argument('--source', type=Path)
    parser.add_argument('--reviewed-source', action='store_true')
    parser.add_argument('--bundle', type=Path)
    parser.add_argument('--metadata', type=Path)
    parser.add_argument('--public-key', type=Path)
    parser.add_argument('--version', type=int, default=1)
    parser.add_argument('--channel-url')
    parser.add_argument('--request-id')
    args = parser.parse_args(argv)
    config = InstallConfig(home=args.home, data_root=args.data_root, platform=args.platform,
        startup=not args.no_startup, open_browser=not args.no_browser, private_dir=args.state_dir,
        hidden_data=args.hidden_data)
    state = config.state_dir
    if args.action == 'inspect':
        result = plan_install(config)
    elif args.action == 'install':
        if args.source:
            result = install_source(config, args.source, args.version, reviewed_source=args.reviewed_source, trusted_public_key=args.public_key)
        elif args.bundle and args.metadata and args.public_key:
            result = install_bundle(config, args.bundle, args.metadata, args.public_key)
        else:
            raise InstallError('Choose reviewed source or a signed bundle and an external public key')
    elif args.action in ('start', 'stop', 'status', 'open'):
        result = control(state, args.action)
    elif args.action == 'rollback':
        result = rollback(state)
    elif args.action == 'check-update':
        result = check_update(state, metadata_path=args.metadata, channel_url=args.channel_url)
    elif args.action == 'update':
        result = request_update(state, bundle_path=args.bundle, metadata_path=args.metadata, channel_url=args.channel_url)
        release_update_request(state, result['request_id'])
    else:
        _worker(state, args.request_id)
        return 0
    print(json.dumps(result))
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except Exception as error:
        print('Syncslop installer could not finish: ' + type(error).__name__ +
              (': ' + str(error) if isinstance(error, InstallError) else ''), file=sys.stderr)
        raise SystemExit(1)
