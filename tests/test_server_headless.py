"""Headless server: migration, both modes, updates and rollback with real processes.

systemd is replaced by a small stand-in that runs each unit's real ExecStart.
Every system location is redirected into a temporary folder.
"""
import calendar
import contextlib
import fcntl
import grp
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import patch
import urllib.request
import zipfile

import installer
from peer_installer import build_bundle
from queue_worker import Queue
import server_update as updates
from tests.test_installer import http_json
from tools.verify_peer_installation import keypair

ROOT = Path(__file__).resolve().parents[1]
TOKENS = {'laptop': 'laptop-test-token-' + 'l' * 20, 'phone': 'phone-test-token-' + 'p' * 20}


def free_port():
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        return probe.getsockname()[1]


class Services:
    """Just enough systemctl: real programs, enabled and active state."""
    def __init__(self, folder, log):
        self.folder, self.log = folder, log
        self.running, self.enabled, self.calls, self.refuse = {}, set(), [], set()

    def run(self, setup, *args, check=True):
        action, now = args[0], '--now' in args
        units = [item for item in args[1:] if not item.startswith('--')]
        self.calls.append((action, *units))
        code, output = 0, ''
        for unit in units:
            if action in ('is-active', 'is-enabled'):
                good = self.active(unit) if action == 'is-active' else unit in self.enabled
                output += ('active' if action == 'is-active' else 'enabled') if good else ('inactive' if action == 'is-active' else 'disabled')
                code = code or (0 if good else 3)
            if action in ('stop', 'restart') or action == 'disable' and now:
                self.stop(unit)
            if action in ('start', 'restart') or action == 'enable' and now:
                code = code or self.start(unit)
            if action == 'enable':
                self.enabled.add(unit)
            if action == 'disable':
                self.enabled.discard(unit)
        if check and code:
            raise subprocess.CalledProcessError(code, ['systemctl', *args], output, '')
        return subprocess.CompletedProcess(args, code, output, '')

    def active(self, unit):
        process = self.running.get(unit)
        return process is True or process is not None and process.poll() is None

    def start(self, unit):
        if self.active(unit):
            return 0
        if unit in self.refuse:
            return 1
        path = self.folder / unit
        if not path.is_file():
            return 5
        if not unit.endswith('.service'):
            self.running[unit] = True
            return 0
        text = path.read_text()
        if unit == 'syncslop-monitor.service':
            installer.SYSTEM['runtime'].mkdir(exist_ok=True, mode=0o700)
        environment = dict(os.environ, PYTHONDONTWRITEBYTECODE='1')
        for line in text.splitlines():
            if line.startswith('Environment='):
                name, _, value = line[12:].strip('"').partition('=')
                environment[name] = value
        with open(self.log, 'ab') as log:
            self.running[unit] = subprocess.Popen(installer.unit_command(path), env=environment, stdout=log, stderr=log,
                                                  start_new_session=True)
        return 0

    def stop(self, unit):
        process = self.running.pop(unit, None)
        if process and process is not True and process.poll() is None:
            process.send_signal(signal.SIGTERM)
            process.wait(40)

    def close(self):
        for unit in list(self.running):
            self.stop(unit)


@unittest.skipUnless(os.geteuid() == 0, 'System services are prepared as root')
class HeadlessFixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.shared = tempfile.TemporaryDirectory(prefix='syncslop-headless-kit-')
        base = Path(cls.shared.name)
        cls.private, cls.public = keypair(base)
        cls.versions = {}
        cls.version = json.loads((ROOT / 'release.json').read_bytes())['version_code']
        for version in (cls.version, cls.version + 1):
            source = base / ('source-' + str(version))
            shutil.copytree(ROOT, source, ignore=shutil.ignore_patterns('.git', 'android', 'tests', 'docs', 'dist', '__pycache__'))
            release = json.loads((source / 'release.json').read_bytes())
            (source / 'release.json').write_text(json.dumps({**release, 'version_code': version}))
            archive, kit = base / ('server-' + str(version) + '.zip'), base / ('kit-' + str(version))
            updates.package(source, archive, cls.private, cls.public)
            with zipfile.ZipFile(archive) as package:
                package.extractall(kit)
            bundle = base / ('peer-' + str(version) + '.zip')
            build_bundle(source, bundle, cls.private, cls.public, version)
            cls.versions[version] = {'archive': archive.read_bytes(), 'kit': kit, 'bundle': bundle, 'metadata': bundle.with_suffix('.json')}

    @classmethod
    def tearDownClass(cls):
        cls.shared.cleanup()

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='syncslop-headless-')
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.home = self.base / 'home'
        self.home.mkdir()
        self.units = self.base / 'units'
        self.units.mkdir()
        self.services = Services(self.units, self.base / 'services.log')
        self.addCleanup(self.services.close)
        locations = {'units': self.units, 'command': self.base / 'bin/syncslop', 'runtime': self.base / 'run',
                     'vault': self.base / 'vault', 'backups': self.base / 'backups'}
        services = self.services
        for change in (patch.dict(installer.SYSTEM, locations), patch.dict(os.environ, HOME=str(self.home)),
                       patch.object(installer.Installer, 'systemctl', lambda setup, *args, check=True: services.run(setup, *args, check=check)),
                       patch.object(installer, 'HEADLESS', False)):
            change.start()
            self.addCleanup(change.stop)
        self.group = grp.getgrgid(os.getgid()).gr_name
        self.port = free_port()

    def cli(self, *args, expect=0, version=None, source=None):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            code = installer.main([*map(str, args), '--home', str(self.home), '--source', str(source or self.versions[version or self.version]['kit'])])
        log = self.base / 'services.log'
        self.assertEqual(expect, code, output.getvalue() + '\n' + (log.read_text()[-3000:] if log.exists() else ''))
        return output.getvalue()

    def setup(self):
        return installer.Installer(self.home)

    def bridge_args(self):
        return ('--bridge', '--listen', '127.0.0.1', '--port', self.port, '--laptop-address', '127.0.0.2', '--phone-address', '127.0.0.3',
                '--queue', self.base / 'queue', '--sftp-user', 'syncslop-sftp', '--queue-group', self.group)

    def vault_args(self, version=None):
        files = self.versions[version or self.version]
        return ('--vault-bundle', files['bundle'], '--vault-metadata', files['metadata'])

    # An older server: its own folders, names and settings, and state that no
    # device can recreate.
    def legacy(self):
        self.queue, self.work, self.pairing, self.code = (self.base / name for name in ('sftp/queue', 'bridge-sync', 'pairing', 'legacy-code'))
        for folder in (self.work, self.pairing, self.code / 'downloads'):
            folder.mkdir(parents=True)
        Queue(self.queue, shared_gid=os.getgid()).init()
        for name in installer.RUNTIME:
            shutil.copyfile(ROOT / name, self.code / name)
        waiting = 'import fcntl,sys,time\nwork=sys.argv[sys.argv.index("--work")+1]\nlock=open(work+"/scheduler.lock","a+")\n' \
                  'fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)\ntime.sleep(600)\n'
        (self.code / 'scheduler.py').write_text(waiting)
        (self.code / 'monitor.py').write_text('import time\ntime.sleep(600)\n')
        self.agent_key = {'algorithm': 'rsa-sha256', 'n': 'ab' * 256, 'e': 65537}
        (self.code / 'release_key.json').write_text(json.dumps(self.agent_key))
        (self.code / 'downloads/syncslop-install-laptop').write_bytes(b'native launcher')
        blob = b'photo the laptop has never seen'
        self.token = 'c' * 32
        digest = hashlib.sha256(blob).hexdigest()
        relay = self.queue / 'state/phone-relay'
        (relay / (self.token + '.blob')).write_bytes(blob)
        with contextlib.closing(sqlite3.connect(self.queue / 'state/bridge.sqlite')) as db, db:
            db.execute('INSERT INTO phone_relay VALUES (?,?,?,?,?,?)', (self.token, 'pictures', 'trip/one.jpg', len(blob), 2**40, digest))
            db.execute('INSERT INTO transfers (id,source,destination,path,size,sha256,state) VALUES (?,?,?,?,1,?,?)',
                       ('d' * 32, 'coordinator', 'agent-laptop', 'jobs/' + 'a' * 32 + '.json', digest, 'acknowledged'))
        with contextlib.closing(sqlite3.connect(self.work / 'scheduler.sqlite')) as db, db:
            db.execute("CREATE TABLE pending_paths (collection TEXT NOT NULL, path TEXT NOT NULL, action TEXT NOT NULL DEFAULT 'upsert', ready_at REAL NOT NULL, PRIMARY KEY (collection,path))")
            db.executemany('INSERT INTO pending_paths VALUES (?,?,?,?)', [('pictures', 'trip/one.jpg', 'upsert', 2**40), ('documents', 'old.txt', 'delete', 2**40)])
        for name in ('documents', 'pictures'):
            folder = self.work / 'collections' / name
            (folder / 'jobs').mkdir(parents=True)
            (folder / 'baseline.meta.json').write_text('{"plan_id":"x"}')
            (folder / 'baseline.snapshot.json').write_text('{"entries":[]}')
            (folder / '.operation.lock').touch()
        (self.work / 'collections/documents/jobs' / ('a' * 32 + '.json')).write_text('{}')
        (self.pairing / 'credentials.json').write_text(json.dumps({name: hashlib.sha256(token.encode()).hexdigest() for name, token in TOKENS.items()}))
        python = sys.executable
        units = {
            'bridge-queue.service': f'[Service]\nExecStart={python} {self.code}/queue_worker.py watch {self.queue} --interval 0.25 --fallback 300 --debounce 0.1\n',
            'bridge-scheduler.service': f'[Service]\nExecStart={python} {self.code}/scheduler.py --queue {self.queue} --work {self.work} --controls {self.pairing} --timeout 14400 run\n',
            'bridge-monitor.service': f'[Service]\nExecStart={python} {self.code}/monitor.py --listen 127.0.0.1 --port {self.port} --interval 10 --local-update-socket /run/old/update.sock\n',
            'bridge-queue.timer': '[Timer]\nOnBootSec=5s\nUnit=bridge-queue.service\n'}
        for name, text in units.items():
            (self.units / name).write_text(text)
        drop = self.units / 'bridge-scheduler.service.d'
        drop.mkdir()
        (drop / 'ignore-large.conf').write_text(f'[Service]\nExecStart=\nExecStart={python} {self.code}/scheduler.py --queue {self.queue} --work {self.work} '
            f'--controls {self.pairing} --timeout 14400 --interval 0.5 \\\n  --ignore-oversized --auto-approve-deletions documents run\n')
        # A different program that only shares the name prefix.
        (self.units / 'bridge-camera.service').write_text(f'[Service]\nExecStart={python} -c "import time; time.sleep(600)"\n')
        self.services.run(None, 'enable', '--now', 'bridge-camera.service')
        self.legacy_units = ['bridge-queue.service', 'bridge-scheduler.service', 'bridge-monitor.service']
        self.services.run(None, 'enable', '--now', *self.legacy_units)
        time.sleep(.5)
        self.legacy_running()

    def legacy_running(self):
        for unit in self.legacy_units:
            self.assertTrue(self.services.active(unit), unit)
            self.assertIn(unit, self.services.enabled)
        for unit in installer.UNITS['server']:
            self.assertFalse(self.services.active(unit), unit)
            self.assertNotIn(unit, self.services.enabled)

    def saved(self):
        return {**installer.inspect_bridge(self.queue, self.work, self.pairing), 'transfers': None}

    def migrate(self, *extra, **options):
        return self.cli('migrate', '--system', '--public-key', self.public, '--laptop-address', '127.0.0.2', '--phone-address', '127.0.0.3',
                        '--no-timer', *extra, **options)

    def tree(self, *folders):
        return {str(path): (path.stat().st_mtime_ns, path.stat().st_size, path.stat().st_mode) for folder in folders
                for path in sorted(folder.rglob('*')) if path.is_file() and not path.name.endswith(('-shm', '-wal'))}


class MigrationTests(HeadlessFixture):
    def test_check_changes_nothing_and_reports_what_is_kept(self):
        self.legacy()
        before = self.tree(self.queue, self.work, self.pairing, self.units)
        output = self.migrate('--check')
        self.assertIn('phone files held for the laptop: 1', output)
        self.assertIn('documents, pictures', output)
        self.assertEqual(before, self.tree(self.queue, self.work, self.pairing, self.units))
        self.legacy_running()
        self.assertEqual([], list(self.home.iterdir()))

    def test_move_keeps_state_settings_and_pairing_and_can_return(self):
        self.legacy()
        saved, modes = self.saved(), (self.queue / 'incoming').stat()
        self.migrate()
        for unit in self.legacy_units:
            self.assertFalse(self.services.active(unit))
            self.assertNotIn(unit, self.services.enabled)
        self.assertTrue(self.services.active('bridge-camera.service'))
        self.assertIn('bridge-camera.service', self.services.enabled)
        self.assertIn('bridge-queue.timer', self.setup().state['legacy']['units'])
        self.assertEqual(saved, self.saved())
        self.assertEqual((modes.st_mode, modes.st_uid, modes.st_gid), tuple((self.queue / 'incoming').stat())[0:1] + (self.queue.joinpath('incoming').stat().st_uid, self.queue.joinpath('incoming').stat().st_gid))
        command = installer.unit_command(self.units / 'syncslop-scheduler.service')
        for item in ('--ignore-oversized', '--auto-approve-deletions', '14400', str(self.work), str(self.queue)):
            self.assertIn(item, command)
        # The device keeps using its existing pairing without any new code.
        server = 'http://127.0.0.1:' + str(self.port)
        http_json(server, '/api/sync-status', {}, TOKENS['laptop'], '127.0.0.2')
        # Laptop packages keep the worker key, not the key that signs this server.
        with urllib.request.urlopen(server + '/download/laptop-upgrade.zip', timeout=10) as response:
            package = zipfile.ZipFile(io.BytesIO(response.read()))
        program = zipfile.ZipFile(io.BytesIO(package.read('Syncslop/syncslop-reporter.pyz')))
        self.assertEqual(self.agent_key, json.loads(program.read('release_key.json')))
        self.assertEqual(b'native launcher', package.read('Syncslop/Install Syncslop'))
        # The new scheduler owns this queue; another work directory is refused.
        other = self.base / 'other-work'
        result = subprocess.run([sys.executable, '-B', str(ROOT / 'scheduler.py'), '--queue', str(self.queue), '--work', str(other), 'bind'],
                                capture_output=True, text=True)
        self.assertIn('already running', result.stderr)
        manifest = json.loads(next((self.base / 'backups').glob('*/manifest.json')).read_bytes())
        self.assertEqual(1, manifest['state']['staged_phone_files'])
        self.assertIn('Bridge: running', self.cli('status'))
        self.cli('doctor', '--live')
        self.assertIn('already has an installation', self.migrate(expect=1))
        self.cli('rollback', '--to-legacy')
        self.legacy_running()
        self.assertEqual(saved, self.saved())
        self.assertIn('older services', self.cli('repair', expect=1))
        self.migrate()
        self.assertEqual(saved, self.saved())

    def test_documented_server_key_is_accepted_and_is_not_the_worker_key(self):
        documented, worker = ROOT / 'docs/server-release-key.json', ROOT / 'worker/release_key.json'
        setup = self.setup()
        setup.trust(documented)
        self.assertNotEqual(json.loads(documented.read_bytes())['n'], json.loads(worker.read_bytes())['n'])
        with self.assertRaisesRegex(installer.SetupError, 'Invalid RSA'):
            self.setup().trust(worker)

    def test_failed_start_returns_to_the_running_legacy_server(self):
        self.legacy()
        saved = self.saved()
        with patch.object(updates, 'health', side_effect=RuntimeError('not healthy')):
            self.assertIn('Returning to the older services', self.migrate(expect=1))
        self.legacy_running()
        self.assertEqual(saved, self.saved())
        self.assertNotIn('legacy_switch', self.setup().state)
        self.migrate()

    def test_interrupted_move_is_undone_before_trying_again(self):
        self.legacy()
        class PowerLoss(BaseException):
            pass
        with patch.object(installer, 'backup_bridge', side_effect=PowerLoss), patch.object(installer, 'restore_legacy', side_effect=PowerLoss):
            with self.assertRaises(PowerLoss):
                self.migrate()
        self.assertEqual('started', self.setup().state['legacy_switch'])
        folders = (self.queue, self.work, self.pairing, self.units, self.home)
        before, calls = self.tree(*folders), len(self.services.calls)
        self.assertIn('Nothing was changed', self.migrate('--check', expect=1))
        self.assertEqual((before, calls), (self.tree(*folders), len(self.services.calls)))
        self.assertIn('Returning to the older services first', self.migrate())
        self.assertIn('Bridge: running', self.cli('status'))

    def test_running_sync_unknown_option_and_lost_state_stop_the_move(self):
        self.legacy()
        lock = (self.work / 'collections/documents/.operation.lock').open('r+')
        fcntl.flock(lock, fcntl.LOCK_EX)
        self.assertIn('A sync is running', self.migrate(expect=1))
        lock.close()
        self.legacy_running()
        unit = self.units / 'bridge-queue.service'
        original = unit.read_text()
        unit.write_text(original.replace('--debounce 0.1', '--debounce 0.1 --purge'))
        self.assertIn('unsupported option: --purge', self.migrate(expect=1))
        unit.write_text(original)
        blob = self.queue / 'state/phone-relay' / (self.token + '.blob')
        content = blob.read_bytes()
        blob.write_bytes(b'x' * len(content))
        self.assertIn('waiting for the laptop is missing or damaged', self.migrate(expect=1))
        blob.write_bytes(content)
        (self.pairing / 'credentials.json').rename(self.pairing / 'gone')
        self.assertIn('pair again', self.migrate(expect=1))
        self.legacy_running()

    def test_fresh_install_beside_an_older_server_is_refused(self):
        self.legacy()
        output = self.cli('install', '--headless', *self.bridge_args(), '--public-key', self.public, expect=1)
        self.assertIn('migrate --check', output)
        self.legacy_running()

    def test_lost_state_after_the_move_is_never_recreated(self):
        self.legacy()
        self.migrate()
        self.services.close()
        shutil.move(self.pairing / 'credentials.json', self.base / 'kept.json')
        self.assertIn('Saved server state is missing', self.cli('repair', expect=1))
        self.assertFalse((self.pairing / 'credentials.json').exists())
        shutil.move(self.base / 'kept.json', self.pairing / 'credentials.json')
        shutil.move(self.work, self.base / 'moved-work')
        self.assertIn('Saved server state is missing', self.cli('repair', expect=1))
        self.assertFalse(self.work.exists())


class LastContactTests(unittest.TestCase):
    def test_transfers_count_when_diagnostic_reports_are_off(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / 'state').mkdir()
            setup = types.SimpleNamespace(state={'queue': folder})
            with contextlib.closing(sqlite3.connect(Path(folder) / 'state/bridge.sqlite')) as db, db:
                db.execute('CREATE TABLE transfers(source TEXT,destination TEXT,created_at TEXT,acknowledged_at TEXT)')
                db.executemany('INSERT INTO transfers VALUES(?,?,?,?)', [
                    ('agent-phone', 'agent-laptop', '2026-12-30 10:00:00', None),
                    ('coordinator', 'agent-phone', '2026-12-31 09:00:00', '2026-12-31 10:00:00'),
                    ('coordinator', 'agent-laptop', '2026-12-31 11:00:00', None)])
            when = lambda text: calendar.timegm(time.strptime(text, '%Y-%m-%d %H:%M'))
            old = {'phone': {'received_at': when('2026-12-07 20:03')}}
            self.assertEqual(installer.last_contact(setup, 'phone', old), when('2026-12-31 10:00'))
            newer = {'phone': {'received_at': when('2026-12-31 12:00')}}
            self.assertEqual(installer.last_contact(setup, 'phone', newer), when('2026-12-31 12:00'))
            self.assertEqual(installer.last_contact(setup, 'laptop', {}), 0, 'a transfer still waiting is not contact')


class ModeTests(HeadlessFixture):
    def allow_loopback(self):
        path = self.base / 'vault/app/device.json'
        value = json.loads(path.read_bytes())
        path.write_text(json.dumps({**value, 'allow_loopback_pairing': True}))

    def test_bridge_install_connect_update_and_rollback(self):
        self.cli('install', '--headless', *self.bridge_args(), '--public-key', self.public, '--no-timer')
        self.assertIn('Bridge: running', self.cli('status'))
        self.cli('doctor', '--live')
        self.assertTrue(os.access(self.base / 'bin/syncslop', os.X_OK))
        self.assertIn('already paired', self.cli('connect', 'laptop', expect=1))
        self.assertIn('has not used the code yet', self.cli('connect', 'phone', '--wait', '1', expect=1))
        archive = self.versions[self.version + 1]['archive']
        with patch.object(updates, '_download', return_value=archive):
            self.assertIn('server: updated', self.cli('update'))
            state = self.setup().state
            self.assertEqual(self.version + 1, state['highest_server'])
            self.cli('rollback')
            self.assertEqual(self.version, json.loads((self.home / '.local/share/syncslop/current/release.json').read_bytes())['version_code'])
            self.assertIn('server: failed_before', self.cli('update'))
            self.assertIn('server: updated', self.cli('update', '--retry'))
        self.assertIn('Bridge: running', self.cli('status'))

    def test_second_server_on_the_same_queue_is_refused(self):
        self.cli('install', '--headless', *self.bridge_args(), '--public-key', self.public, '--no-timer')
        second = self.base / 'second'
        second.mkdir()
        self.services.run(None, 'stop', *installer.UNITS['server'])
        with patch.dict(os.environ, HOME=str(second)), patch.dict(installer.SYSTEM, units=self.base / 'units2'):
            output = io.StringIO()
            # Give the queue the history a real one has after its first event.
            with contextlib.closing(sqlite3.connect(self.base / 'queue/state/bridge.sqlite')) as db, db:
                db.execute("INSERT INTO transfers (id,source,destination,path,size,sha256,state) VALUES ('e','agent-phone','coordinator','events/x',1,'x','ready')")
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
                code = installer.main([*map(str, ('install', '--headless', *self.bridge_args(), '--public-key', self.public, '--no-timer',
                                                  '--home', second, '--source', self.versions[self.version]['kit']))])
        self.assertEqual(1, code)
        self.assertIn('belongs to another work directory', output.getvalue())

    def test_both_modes_vault_backup_restore_update_and_rollback(self):
        self.cli('install', '--headless', *self.bridge_args(), '--vault', *self.vault_args(), '--name', 'Home server',
                 '--public-key', self.public, '--no-timer', '--no-start')
        self.allow_loopback()
        self.cli('install', '--headless', '--bridge', '--vault', '--public-key', self.public, '--no-timer')
        output = self.cli('status')
        self.assertIn('Bridge: running', output)
        self.assertIn('Vault: running, 0 archived versions', output)
        # The vault starts without any synced folder of its own.
        config = json.loads((self.base / 'vault/app/device.json').read_bytes())
        self.assertEqual([], config['collections'])
        self.assertEqual('Home server', config['device_name'])
        self.assertFalse((self.base / 'vault/data/files').exists())

        from tests.test_peer_app import AppFixture, eventually
        fixture = AppFixture()
        fixture.setUp()
        self.addCleanup(fixture.tearDown)
        laptop = fixture.device('laptop')
        process = subprocess.Popen([sys.executable, '-c', 'import sys,os;from pathlib import Path;sys.path.insert(0,sys.argv[1]);import installer;'
                                    'setup=installer.Installer(sys.argv[2]);installer.connect(setup,installer.parser().parse_args(["connect","vault","--wait","60"]))',
                                    str(ROOT), str(self.home)], stdout=subprocess.PIPE, text=True)
        code = next(line.strip() for line in process.stdout if line.startswith('syncslop1:'))
        peer = laptop.action('pairing.import', {'code': code})['peer_id']
        self.assertIn('Connected to laptop', process.communicate(timeout=70)[0])
        rules = laptop.status()['collections']
        rules[0]['archive_targets'] = [peer]
        laptop.action('settings.save', {'collections': rules})
        content = b'kept by the server' * 9000
        (laptop.files / 'one.bin').write_bytes(content)
        eventually(lambda: laptop.status().get('archive_archived_count') == 1, description='server receipt')
        (laptop.files / 'one.bin').unlink()

        following = self.version + 1
        with patch.object(updates, '_download', return_value=self.versions[following]['archive']):
            self.assertIn('vault: updated', self.cli('update', *self.vault_args(following)))
        self.assertIn('Vault: running, 1 archived versions', self.cli('status'))
        self.cli('rollback', '--vault')
        self.assertIn('Vault: running, 1 archived versions', self.cli('status'))
        eventually(lambda: not laptop.status()['peers'][peer]['error'], timeout=60, description='vault reachable again')
        _, page, _ = laptop.request('GET', '/api/archives?peer=' + peer)
        target = laptop.base / 'restored.bin'
        laptop.action('archive.restore', {'id': page['records'][0]['id'], 'peer': peer, 'target': str(target)})
        self.assertEqual(content, target.read_bytes())
        self.cli('uninstall')
        self.assertTrue((self.base / 'vault/app/device.json').is_file())
        self.assertFalse(any(self.services.active(unit) for unit in self.services.running))

    def test_vault_only_needs_no_bridge(self):
        self.assertIn('private IPv4 address', self.cli('install', '--headless', '--vault', '--public-key', self.public, expect=1))
        self.cli('install', '--headless', '--vault', '--vault-address', '127.0.0.1', *self.vault_args(), '--public-key', self.public, '--no-timer')
        output = self.cli('status')
        self.assertIn('Vault: running', output)
        self.assertNotIn('Bridge', output)
        self.assertFalse((self.units / 'syncslop-scheduler.service').exists())
        self.cli('doctor', '--live')
        with patch.object(updates, '_download', return_value=self.versions[self.version + 1]['archive']):
            self.assertIn('server: updated', self.cli('update', *self.vault_args()))

    def test_missing_mode_or_address_is_refused(self):
        self.assertIn('Choose --bridge', self.cli('install', '--headless', expect=1))
        with patch.object(sys, 'stdin', io.StringIO()):
            self.assertIn('is required', self.cli('install', '--headless', '--bridge', '--public-key', self.public, expect=1))

    def test_unsigned_source_is_refused_before_anything_is_installed(self):
        unsigned = self.base / 'unsigned'
        shutil.copytree(self.versions[self.version]['kit'], unsigned)
        (unsigned / 'server-signature.json').unlink()
        output = self.cli('install', '--headless', *self.bridge_args(), '--public-key', self.public, '--no-timer',
                          expect=1, source=unsigned)
        self.assertIn('signed server release', output)
        self.assertEqual([], list(self.units.iterdir()))
        self.assertEqual({}, self.services.running)
        self.assertFalse(installer.SYSTEM['command'].exists())


if __name__ == '__main__':
    unittest.main()
