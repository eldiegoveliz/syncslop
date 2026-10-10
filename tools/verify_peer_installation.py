#!/usr/bin/env python3
"""Real installed Linux peer lifecycle and signed-update verification.

All sources, generated keys, devices, startup paths, and child processes use a
new temporary fixture. No system service, package, VPN, or personal file is used.
"""
from __future__ import annotations
import argparse
import base64
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import zipfile

HERE = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('installation_under_test', HERE / 'peer_installer.py')
installer = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = installer
spec.loader.exec_module(installer)


def eventually(check, seconds=20):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = check()
        if value:
            return value
        time.sleep(0.1)
    raise AssertionError('Real installed artifact did not reach the expected state')


def keypair(root):
    private, public = root / 'signing.pem', root / 'public.json'
    subprocess.run(['openssl', 'genpkey', '-algorithm', 'RSA', '-pkeyopt', 'rsa_keygen_bits:2048', '-out', str(private)],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    os.chmod(private, 0o600)
    pem = root / 'public.pem'
    subprocess.run(['openssl', 'pkey', '-in', str(private), '-pubout', '-out', str(pem)], check=True,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    text = subprocess.check_output(['openssl', 'pkey', '-pubin', '-in', str(pem), '-text', '-noout'], text=True)
    modulus = re.search(r'Modulus:\s*(.*?)Exponent:', text, re.S)[1]
    key = {'n': re.sub('[^0-9a-fA-F]', '', modulus).lstrip('0'), 'e': 65537}
    public.write_text(json.dumps(key))
    return private, public


def assemble(source, core, platform, target):
    target.mkdir()
    for name in installer.REQUIRED - {'peer_release_key.json'}:
        options = [HERE / name] if name in ('peer_installer.py', 'install-peer.sh') else [source / name, core / name, platform / name]
        path = next((p for p in options if p.is_file()), None)
        if not path:
            raise AssertionError('Missing actual runtime source: ' + name)
        shutil.copy2(path, target / name)


def capture(state, content, name):
    config = installer._read(state / 'device.json')
    files = Path(config['collections'][0]['root'])
    (files / name).write_bytes(content)
    digest = hashlib.sha256(content).hexdigest()
    payload = Path(config['syncslop_root']) / 'bridge/objects' / digest[:2] / digest
    eventually(lambda: payload.is_file() and payload.read_bytes() == content)
    database = Path(config['private_dir']) / 'peer.sqlite3'
    def version():
        with sqlite3.connect(database) as db:
            row = db.execute('SELECT value FROM versions WHERE path=? ORDER BY seq DESC LIMIT 1', (name,)).fetchone()
            return row and json.loads(row[0]).get('digest') == digest
    eventually(version)
    return payload


def retained_plan(state):
    """Seed a durable unapproved migration plan and approval record, not an API approval."""
    installer.control(state, 'stop')
    config = installer._read(state / 'device.json')
    database = Path(config['private_dir']) / 'peer.sqlite3'
    # The old installer must not recreate or clear these schema rows. This seed
    # does not claim to test the protocol's separate mass-deletion gate.
    value = json.dumps({'collection': 'files', 'deletions': [], 'total_entries': 1, 'created_at': 1})
    with sqlite3.connect(database) as db:
        db.execute('INSERT INTO held_deletions VALUES(?,?,?)', ('fixture-held', value, 'held'))
        db.execute('INSERT INTO deletion_approvals VALUES(?,?)', ('fixture-approved', '{"fixture":true}'))
    installer.control(state, 'start')
    return database


def assert_plan(database):
    with sqlite3.connect(database) as db:
        assert db.execute('SELECT status FROM held_deletions WHERE id=?', ('fixture-held',)).fetchone() == ('held',)
        assert db.execute('SELECT value FROM deletion_approvals WHERE id=?', ('fixture-approved',)).fetchone() == ('{"fixture":true}',)


def fail(action):
    try:
        action()
    except installer.InstallError:
        return
    raise AssertionError('Unsafe input was accepted')



def verify_android(root, args, bundle, metadata, public):
    """Build the real proposed APK and exercise its typed Python installer API."""
    apk_source = root / 'apk-source'
    apk_source.mkdir()
    shutil.copytree(args.source / 'android', apk_source / 'android')
    (apk_source / 'tools').mkdir()
    shutil.copy2(args.source / 'tools/build_reporter_apk.py', apk_source / 'tools/build_reporter_apk.py')
    patch = HERE / 'templates/peer-android-integration.patch'
    for action in ('--check', None):
        command = ['git', 'apply'] + ([action] if action else []) + [str(patch)]
        subprocess.run(command, cwd=apk_source, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    for name in ('resource_report.py', 'device_manager.py', 'LICENSE'):
        shutil.copy2(args.source / name, apk_source / name)
    shutil.copy2(HERE / 'peer_installer.py', apk_source / 'peer_installer.py')
    password = root / 'apk-password.txt'
    password.write_text('fixture-only-' + os.urandom(8).hex())
    password.chmod(0o600)
    keystore = root / 'fixture-apk.jks'
    subprocess.run(['keytool', '-genkeypair', '-keystore', str(keystore), '-storepass:file', str(password),
        '-keypass:file', str(password), '-alias', 'fixture', '-dname', 'CN=Syncslop fixture',
        '-keyalg', 'RSA', '-keysize', '2048', '-validity', '1'], check=True,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    apk = root / 'peer-helper.apk'
    command = [sys.executable, str(apk_source / 'tools/build_reporter_apk.py'), '--sdk', str(args.android_sdk),
        '--public-key', str(public), '--peer-public-key', str(public), '--peer-bundle', str(bundle),
        '--peer-metadata', str(metadata), '--keystore', str(keystore), '--password-file', str(password),
        '--alias', 'fixture', '--output', str(apk)]
    result = subprocess.run(command, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=90)
    actual = json.loads(result.stdout.decode().strip().splitlines()[-1])
    assert actual['signed'] is True and actual['bytes'] == apk.stat().st_size
    with zipfile.ZipFile(apk) as archive:
        assert archive.read('assets/peer_bundle.zip') == Path(bundle).read_bytes()
        assert archive.read('assets/peer_installer.py') == (HERE / 'peer_installer.py').read_bytes()
        assert installer.verify_metadata(json.loads(archive.read('assets/peer_bundle.json')), public)['version'] == 2
        assert installer._key(json.loads(archive.read('assets/peer_release_key.json'))) == installer._key(public)
    java = (apk_source / 'android/src/dev/syncslop/reporter/PeerTermuxAccess.java').read_text()
    program = json.loads(re.search(r'static final String PROGRAM = ("(?:[^"\\]|\\.)*");', java)[1])
    compile(program, 'apk-stdin-loader.py', 'exec')
    stdin = {'installer': base64.b64encode((HERE / 'peer_installer.py').read_bytes()).decode(),
        'public_key': installer._key(public), 'request': {'action': 'bootstrap'},
        'bundle': base64.b64encode(Path(bundle).read_bytes()).decode(), 'metadata': installer._read(metadata)}
    assert len(installer.encoded(stdin)) <= 700 * 1024
    assert 'com.termux.RUN_COMMAND_STDIN' in java
    phone = root / 'phone-home'; phone.mkdir()
    try:
        installed = installer.android_action({'action': 'bootstrap'}, trusted_public_key=public,
            home=phone, bundle_path=bundle, metadata_path=metadata)
        assert installed['running'] and installed['version'] == 2
        local = installer.android_action({'action': 'open'}, trusted_public_key=public, home=phone)
        assert re.fullmatch(r'http://127\.0\.0\.1:[0-9]+/#ticket=[a-f0-9]{64}', local['url'])
        capture(Path(installed['state_dir']), b'packaged typed phone API fixture', 'phone.txt')
        fail(lambda: installer.android_action({'action': 'shell', 'command': 'arbitrary'}, trusted_public_key=public, home=phone))
        installer.android_action({'action': 'stop'}, trusted_public_key=public, home=phone)
    finally:
        state = phone / '.local/share/syncslop-peer'
        if (state / 'installation.json').exists():
            installer.control(state, 'stop')
    return {'android_apk_signed_and_assets_verified': True, 'android_typed_python_api': True,
        'android_device_test': False}

def verify(root, args):
    source = root / 'source'
    assemble(args.source, args.core, args.platform_source, source)
    private, public = keypair(root)
    key = installer._key(public)
    (source / 'peer_release_key.json').write_bytes(installer.encoded(key))
    home = root / 'home'
    home.mkdir()
    config = installer.InstallConfig(home=home, startup=False, open_browser=False)
    state = config.state_dir
    fail(lambda: installer.install_source(config, source, trusted_public_key=public))
    assert installer.plan_install(config) == installer.plan_install(config)
    assert not installer.plan_install(config)['blockers'] and not state.exists()
    command = ['sh', str(source / 'install-peer.sh'), '--home', str(home), '--no-startup', '--no-browser', '--public-key', str(public)]
    install_result = subprocess.run(command, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=40)
    installed = json.loads(install_result.stdout)
    assert installed['running'] and installed['version'] == 1
    identity = installed['device_id']
    first = installer.control(state, 'status')
    first_pid = first['pid']
    eventually(lambda: installer.control(state, 'status').get('progress', {}).get('files', {}).get('phase') == 'idle')
    payload = capture(state, b'watcher preserved immutable bytes\n', 'watcher.txt')
    installer.control(state, 'stop')
    assert not installer.control(state, 'status')['running']
    installer.control(state, 'start')
    assert installer.control(state, 'status')['device_id'] == identity
    assert installer.control(state, 'status')['pid'] != first_pid
    assert payload.read_bytes() == b'watcher preserved immutable bytes\n'
    db = retained_plan(state)
    # A harmless rerun must reuse the identity, collection config, and old plan.
    repeat = installer.install_source(config, source, reviewed_source=True, trusted_public_key=public)
    assert repeat['device_id'] == identity
    assert_plan(db)
    second = root / 'second'
    shutil.copytree(source, second)
    (second / 'peer_dashboard.html').write_bytes((second / 'peer_dashboard.html').read_bytes() + b'\n<!-- signed release 2 -->\n')
    release2 = installer.build_bundle(second, root / 'peer-2.zip', private, public, 2)
    assert installer.check_update(state, metadata_path=release2['metadata_path'])['update_available']
    manifest_before = (state / 'installation.json').read_bytes()
    corrupt = root / 'corrupt.zip'
    corrupt.write_bytes(Path(release2['bundle_path']).read_bytes() + b'corruption')
    fail(lambda: installer.update_bundle(state, corrupt, release2['metadata_path']))
    assert (state / 'installation.json').read_bytes() == manifest_before
    # Test signed allowlist defense, not merely an unsigned metadata rejection.
    metadata = installer._read(release2['metadata_path'])
    metadata['release']['files']['../escape.py'] = '0' * 64
    fail(lambda: installer.verify_metadata(metadata, public))
    metadata = installer._read(release2['metadata_path'])
    metadata['signature'] = 'A' * len(metadata['signature'])
    fail(lambda: installer.verify_metadata(metadata, public))
    before_request_pid = installer.control(state, 'status')['pid']
    request = installer.request_update(state, bundle_path=release2['bundle_path'], metadata_path=release2['metadata_path'])
    assert request['accepted']
    # Acceptance persists its own copy. Moving the user-selected file cannot
    # break the external update after the GUI response has been acknowledged.
    original_bundle = Path(release2['bundle_path'])
    moved_bundle = original_bundle.with_suffix('.moved')
    original_bundle.rename(moved_bundle)
    time.sleep(0.5)
    assert installer.update_request_status(state, request['request_id'])['phase'] == 'waiting_acknowledgment'
    assert installer.control(state, 'status')['pid'] == before_request_pid
    assert installer._manifest(state)['active']['version'] == 1
    installer.release_update_request(state, request['request_id'])
    result = eventually(lambda: (v if (v := installer.update_request_status(state, request['request_id']))['phase'] in ('complete', 'failed') else None), 50)
    assert result['phase'] == 'complete', result
    moved_bundle.rename(original_bundle)
    assert installer.control(state, 'status')['release_version'] == 2
    assert installer.control(state, 'status')['device_id'] == identity
    assert_plan(db)
    capture(state, b'signed updated watcher bytes\n', 'after-update.txt')
    assert installer.update_bundle(state, release2['bundle_path'], release2['metadata_path'])['version'] == 2
    fail(lambda: installer.request_update(state, bundle_path=release2['bundle_path'], metadata_path=release2['metadata_path']))
    third = root / 'third'
    shutil.copytree(second, third)
    app = third / 'peer_app.py'
    app.write_bytes(b'raise RuntimeError("injected startup failure")\n' + app.read_bytes().replace(b'from __future__ import annotations\n', b''))
    release3 = installer.build_bundle(third, root / 'peer-3.zip', private, public, 3)
    request3 = installer.request_update(state, bundle_path=release3['bundle_path'], metadata_path=release3['metadata_path'])
    installer.release_update_request(state, request3['request_id'])
    failure = eventually(lambda: (v if (v := installer.update_request_status(state, request3['request_id']))['phase'] in ('complete', 'failed') else None), 55)
    assert failure['phase'] == 'failed', failure
    status = installer.control(state, 'status')
    assert status['running'] and status['release_version'] == 2 and status['device_id'] == identity
    assert_plan(db)
    assert payload.read_bytes() == b'watcher preserved immutable bytes\n'
    backend = root / 'backend-blocked'
    shutil.copytree(second, backend)
    engine = backend / 'peer_engine.py'
    text = engine.read_text()
    start = '    def __init__(self, config, *, platform=None, fault_hook=None):\n'
    assert start in text
    engine.write_text(text.replace(start, start + '        raise RuntimeError("injected backend failure")\n', 1))
    release4 = installer.build_bundle(backend, root / 'peer-4.zip', private, public, 4)
    request4 = installer.request_update(state, bundle_path=release4['bundle_path'], metadata_path=release4['metadata_path'])
    installer.release_update_request(state, request4['request_id'])
    backend_failure = eventually(lambda: (v if (v := installer.update_request_status(state, request4['request_id']))['phase'] in ('complete', 'failed') else None), 55)
    assert backend_failure['phase'] == 'failed', backend_failure
    assert installer.control(state, 'status')['engine_ready'] is True
    assert installer.control(state, 'status')['release_version'] == 2
    assert_plan(db)
    rolled = installer.rollback(state)
    assert rolled['release_version'] == 1 and installer.control(state, 'status')['device_id'] == identity
    assert_plan(db)
    # A populated folder needs an explicit migration workflow, even if empty of
    # private state. No automatic initial merge or deletion approval is implied.
    occupied = root / 'occupied'; occupied.mkdir(); (occupied / 'personal.txt').write_text('retained')
    blocked = installer.InstallConfig(home=root / 'other-home', data_root=occupied, startup=False, open_browser=False)
    fail(lambda: installer.install_source(blocked, source, reviewed_source=True, trusted_public_key=public))
    assert (occupied / 'personal.txt').read_text() == 'retained'
    # Render real per-user startup artifacts without accessing the real user bus.
    manifest = installer._manifest(state)
    installer._startup(state, manifest, activate=False)
    unit = next((home / '.config/systemd/user').glob('syncslop-peer-*.service'))
    assert 'After=default.target' not in unit.read_text()
    assert str(state / 'launcher/peer_installer.py') in unit.read_text()
    if shutil.which('systemd-analyze'):
        subprocess.run(['systemd-analyze', '--user', 'verify', str(unit)], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    termux = {**manifest, 'platform': 'termux'}
    installer._startup(state, termux)
    script = next((home / '.termux/boot').glob('syncslop-peer-*.sh'))
    assert str(state / 'launcher/peer_installer.py') in script.read_text()
    installer.control(state, 'stop')
    assert not installer.control(state, 'status')['running']
    android = verify_android(root, args, release2['bundle_path'], release2['metadata_path'], public) if args.android_sdk else {}
    return {**android, 'real_install': True, 'native_watcher_bytes': True, 'restart': True,
        'rsa_signed_update': True, 'acknowledgment_barrier': True, 'failed_start_restored': True, 'failed_backend_restored': True,
        'explicit_rollback': True, 'stable_device_identity': True, 'held_plan_preserved': True,
        'existing_folder_migration_blocked': True, 'termux_boot_rendered': True, 'linux_startup_verified': True, 'read_only_install_plan': True,
        'android_device_test': False, 'native_windows_test': False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=HERE)
    parser.add_argument('--core', type=Path, default=HERE)
    parser.add_argument('--platform-source', type=Path, default=HERE)
    parser.add_argument('--android-sdk', type=Path)
    parser.add_argument('--keep', type=Path)
    args = parser.parse_args()
    if args.keep:
        args.keep.mkdir(parents=True, exist_ok=False)
        root, temporary = args.keep, None
    else:
        temporary = tempfile.TemporaryDirectory(prefix='syncslop-install-proof-')
        root = Path(temporary.name)
    try:
        result = verify(root, args)
        print(json.dumps(result, sort_keys=True))
    finally:
        state = root / 'home/.local/share/syncslop-peer'
        if (state / 'installation.json').exists():
            try:
                installer.control(state, 'stop')
            except Exception:
                pass
        if temporary:
            temporary.cleanup()


if __name__ == '__main__':
    main()
