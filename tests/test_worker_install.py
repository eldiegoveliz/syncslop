"""The private-server worker the app carries: bundle rules and offline local install.

Installs run real worker processes in temporary homes, signed with a throwaway key.
No server is reachable; the install must never fetch.
"""
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import zipfile

SOURCE = Path(__file__).resolve().parents[1]
WORKER = SOURCE / 'worker'
sys.path.insert(0, str(SOURCE))
from tools.build_agent_release import build, bundle_bytes  # noqa: E402
from tools.generate_release_key import public_json  # noqa: E402

OFFLINE = 'http://127.0.0.1:9'


def version_of(path, name):
    match = re.search(r'^' + name + r' = (\d+)$', Path(path).read_text(), re.M)
    return int(match[1])


class WorkerSourceTest(unittest.TestCase):
    def test_agent_and_manager_versions_move_together(self):
        agent = version_of(WORKER / 'device_agent.py', 'AGENT_VERSION')
        self.assertEqual(agent, version_of(WORKER / 'device_manager.py', 'MANAGED_VERSION'))
        # 33 runs on devices.
        self.assertGreaterEqual(agent, 34, 'devices skip equal versions')

    def test_bundle_is_reproducible_and_complete(self):
        key = WORKER / 'release_key.json'
        _, first = bundle_bytes(key, WORKER)
        _, second = bundle_bytes(key, WORKER)
        self.assertEqual(first, second)
        with zipfile.ZipFile(io.BytesIO(first)) as bundle:
            self.assertEqual(sorted(bundle.namelist()), sorted(
                ['__main__.py', 'bridge_client.py', 'cloud.py', 'device_agent.py', 'device_manager.py',
                 'local_trash.py', 'release_key.json', 'reporter.py', 'resource_report.py']))
            self.assertEqual(json.loads(bundle.read('release_key.json')), json.loads(key.read_bytes()))

    def test_conflict_copy_works_on_a_python_without_hard_links(self):
        """Termux's Python has no os.link; the worker used to end on every try."""
        program = """
import hashlib, os, sys, tempfile
from pathlib import Path
del os.link
import device_agent
folder = Path(tempfile.mkdtemp(dir=sys.argv[1]))
(folder / 'a.new').write_text('phone')
digest = hashlib.sha256(b'phone').hexdigest()
if sys.argv[2] == 'copy':
    device_agent._rename_no_replace = lambda *_: False
print(device_agent.publish_no_replace(folder / 'a.new', folder / 'a', digest), (folder / 'a').read_text())
(folder / 'a.new').write_text('phone')
try:
    device_agent.publish_no_replace(folder / 'a.new', folder / 'a', digest)
except FileExistsError:
    print('kept')
"""
        with tempfile.TemporaryDirectory() as folder:
            for method in ('rename', 'copy'):
                result = subprocess.run([sys.executable, '-B', '-c', program, folder, method], capture_output=True,
                                        text=True, timeout=60, env={**os.environ, 'PYTHONPATH': str(WORKER)})
                self.assertEqual((result.stdout, result.stderr), (f'{method} phone\nkept\n', ''))

    def test_public_key_only(self):
        key = json.loads((WORKER / 'release_key.json').read_bytes())
        self.assertEqual(set(key), {'algorithm', 'e', 'n'})
        self.assertEqual(int(key['n'], 16).bit_length(), 3072)

    def test_no_deployment_addresses_and_strict_host_keys(self):
        for path in WORKER.glob('*.py'):
            text = path.read_text()
            for address in re.findall(r'\b(?:\d{1,3}\.){3}\d{1,3}\b', text):
                self.assertIn(address, ('127.0.0.1', '0.0.0.0'), f'{path.name} names {address}')
            self.assertNotRegex(text, r'/home/|/root/|ed25519', path.name)
        # Neither program falls back to a server of its own.
        with tempfile.TemporaryDirectory() as folder:
            for name, *arguments in (('device_agent.py', '--work', 'x', '--key', 'x', 'once'),
                                     ('bridge_client.py', '--key', 'x', 'receive', 'phone', 'x')):
                result = subprocess.run([sys.executable, '-B', str(WORKER / name), *arguments], cwd=folder,
                                        env={**os.environ, 'HOME': folder}, capture_output=True, text=True, timeout=60)
                self.assertEqual(result.returncode, 2, name)
                self.assertIn('required: --host', result.stderr)

    def test_connection_refuses_an_unknown_server_key(self):
        """Read the options OpenSSH ends up with, however the worker spells them."""
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            (folder / 'key').write_text('Not a real SSH key')
            sftp = folder / 'sftp'
            sftp.write_text(f'#!{sys.executable}\nimport json,sys\n'
                            f'open({str(folder / "argv")!r}, "w").write(json.dumps(sys.argv[1:]))\n')
            sftp.chmod(0o700)
            subprocess.run([sys.executable, '-B', '-c', 'import sys; from bridge_client import Client; '
                            'Client("server.invalid", "bridge-sftp", sys.argv[1]).sftp(["pwd"])', str(folder / 'key')],
                           check=True, timeout=60, cwd=folder,
                           env={'HOME': str(folder), 'PATH': str(folder), 'PYTHONPATH': str(WORKER)})
            argv = json.loads((folder / 'argv').read_text())
        # OpenSSH keeps the first value it is given for an option.
        options = {}
        for flag, value in zip(argv, argv[1:]):
            if flag == '-o':
                name, _, setting = value.partition('=')
                options.setdefault(name.lower(), setting)
        self.assertEqual(options['stricthostkeychecking'], 'yes')
        self.assertEqual(options['batchmode'], 'yes', 'never stops to ask')
        self.assertEqual(options['identitiesonly'], 'yes')


class WorkerHome(unittest.TestCase):
    """A temporary home where real signed workers can be installed."""

    @classmethod
    def setUpClass(cls):
        cls.keys = tempfile.TemporaryDirectory(prefix='syncslop-worker-keys-')
        root = Path(cls.keys.name)
        cls.private = root / 'signing.pem'
        subprocess.run(['openssl', 'genpkey', '-algorithm', 'RSA', '-pkeyopt', 'rsa_keygen_bits:2048',
                        '-out', str(cls.private)], check=True, capture_output=True)
        cls.key = public_json(cls.private)
        cls.public = root / 'public.json'
        cls.public.write_text(json.dumps(cls.key))
        cls.releases = {}

    @classmethod
    def tearDownClass(cls):
        cls.keys.cleanup()

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='syncslop-worker-home-')
        self.home = Path(self.temporary.name)
        self.managers = []
        # Workers and their children resolve Path.home(); keep them out of the real home.
        environment = {name: value for name, value in os.environ.items() if not name.startswith('XDG_')}
        environment['HOME'] = str(self.home)
        patcher = mock.patch.dict(os.environ, environment, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        code = (WORKER / 'device_manager.py').read_text()
        self.module = {'__name__': 'syncslop_test_manager', 'SYNCSLOP_RELEASE_KEY': self.key,
                       'SYNCSLOP_MANAGER_SOURCE': code}
        exec(compile(code, 'device_manager.py', 'exec'), self.module)

    def tearDown(self):
        for manager in self.managers:
            try:
                manager.stop()
            except Exception:
                pass
        for manager in self.managers:
            child = getattr(manager, 'supervisor_process', None)
            if child is not None:
                child.wait(timeout=20)
        self.temporary.cleanup()

    @classmethod
    def release(cls, version, broken=False, private=None):
        """A signed bundle of worker/ at another version, as the app or server would carry it."""
        label = (version, broken, private)
        if label not in cls.releases:
            source = Path(tempfile.mkdtemp(prefix='syncslop-worker-src-', dir=cls.keys.name))
            for path in WORKER.iterdir():
                if path.is_file():
                    shutil.copy2(path, source / path.name)
            agent = (source / 'device_agent.py').read_text()
            agent = re.sub(r'^AGENT_VERSION = \d+$', f'AGENT_VERSION = {version}', agent, flags=re.M)
            if broken:
                agent = agent.replace(f'AGENT_VERSION = {version}\n',
                                      f'AGENT_VERSION = {version}\nraise SystemExit(3)\n', 1)
            (source / 'device_agent.py').write_text(agent)
            manager = (source / 'device_manager.py').read_text()
            (source / 'device_manager.py').write_text(
                re.sub(r'^MANAGED_VERSION = \d+$', f'MANAGED_VERSION = {version}', manager, flags=re.M))
            output = source / 'out' / 'syncslop-agent.zip'
            if private is None:
                build(output, cls.private, cls.public, 0, source)
            else:
                # Signed by someone else, but the bundle still names our key.
                _, data = bundle_bytes(cls.public, source)
                output.parent.mkdir(parents=True)
                output.write_bytes(data)
                metadata = json.loads(json.dumps(cls.signed_by(private, data, version)))
                output.with_suffix('.json').write_text(json.dumps(metadata))
            cls.releases[label] = (json.loads(output.with_suffix('.json').read_text()), output.read_bytes())
        metadata, data = cls.releases[label]
        return json.loads(json.dumps(metadata)), data

    @staticmethod
    def signed_by(private, data, version):
        import base64
        release = {'version': 1, 'package': 'syncslop-agent', 'agent_version': version,
                   'download_path': '/download/agent.zip', 'bytes': len(data),
                   'sha256': hashlib.sha256(data).hexdigest(), 'created_at': 0}
        message = json.dumps(release, sort_keys=True, separators=(',', ':')).encode()
        signature = subprocess.check_output(['openssl', 'dgst', '-sha256', '-sign', str(private)], input=message)
        return {'release': release, 'signature': base64.b64encode(signature).decode()}

    def manager(self):
        manager = self.module['DeviceManager']('phone', OFFLINE, self.home)
        self.managers.append(manager)
        return manager

    def installed(self, version=31, running=True, desired=None):
        """A phone with a managed worker at an older version, its folders, config and pairing key."""
        metadata, data = self.release(version)
        target = self.home / '.local/share/syncslop/agent/releases' / f"{version}-{metadata['release']['sha256'][:16]}"
        target.mkdir(parents=True)
        with zipfile.ZipFile(io.BytesIO(data)) as bundle:
            bundle.extractall(target)
        folder = self.home / 'storage/documents'
        folder.mkdir(parents=True)
        (folder / 'keep.txt').write_text('untouched during update')
        config = self.home / '.config/syncslop-agent/config.json'
        config.parent.mkdir(parents=True)
        config.write_text(json.dumps({'version': 1, 'device': 'phone', 'peer': 'laptop',
                                      'collections': {'documents': {'root': str(folder), 'mode': 'direct',
                                                                    'exclude': []}}}))
        pairing = self.home / '.ssh/test-pairing-key'
        pairing.parent.mkdir()
        pairing.write_text('Not a real SSH key')
        pairing.chmod(0o600)
        state = {'bundle': str(target), 'config': str(config), 'desired': False,
                 'argv': [sys.executable, str(target / 'device_agent.py'), '--config', str(config),
                          '--work', str(self.home / '.local/state/bridge-agent'), '--host', '127.0.0.1',
                          '--key', str(pairing), '--interval', '1', '--idle-interval', '5', '--allow-apply', 'run']}
        root = self.home / '.local/state/syncslop-manager'
        root.mkdir(parents=True, exist_ok=True)
        (root / 'local.json').write_text(json.dumps(state))
        manager = self.manager()
        if running:
            manager.start()
            self.assertTrue(manager.probe()['running'])
        if desired is not None:
            manager.state['desired'] = desired
            manager.save()
        return manager, config.read_bytes(), folder

    def install(self, metadata, data):
        with mock.patch.dict(self.module, {'fetch': mock.Mock(side_effect=AssertionError('fetched'))}):
            return self.module['install_local']('phone', OFFLINE, metadata, data, self.home)


class LocalInstallTest(WorkerHome):
    def test_running_worker_is_upgraded_offline_and_keeps_everything(self):
        manager, config, folder = self.installed(31)
        result = self.install(*self.release(32))
        self.assertEqual(result['result'], 'installed', result)
        self.assertEqual((result['previous_version'], result['agent_version']), (31, 32))
        self.assertTrue(result['running'])
        current = self.manager()
        self.assertEqual(current.probe()['agent_version'], 32)
        self.assertEqual(Path(current.state['config']).read_bytes(), config)
        self.assertEqual((folder / 'keep.txt').read_text(), 'untouched during update')
        self.assertIn('--key', current.state['argv'])
        self.assertEqual(current.state['argv'][current.state['argv'].index('--host') + 1], '127.0.0.1')
        self.assertTrue(current.state['desired'])
        self.assertTrue((self.home / '.local/state/syncslop-transfer').is_dir(), 'worker used the test home')

    def test_paused_worker_stays_paused(self):
        self.installed(31, running=False, desired=False)
        result = self.install(*self.release(32))
        self.assertEqual(result['result'], 'installed', result)
        self.assertFalse(result['running'])
        self.assertFalse(result['desired'])
        self.assertEqual(self.manager().probe()['agent_version'], 32)

    def test_worker_that_should_run_but_is_down_is_started(self):
        self.installed(31, running=False, desired=True)
        result = self.install(*self.release(32))
        self.assertEqual(result['result'], 'installed', result)
        self.assertTrue(result['running'])
        self.assertTrue(result['desired'])

    def test_equal_or_newer_worker_is_left_alone(self):
        manager, config, _ = self.installed(33)
        before = json.loads((self.home / '.local/state/syncslop-manager/local.json').read_bytes())
        for version in (32, 33):
            result = self.install(*self.release(version))
            self.assertEqual(result['result'], 'current', result)
            self.assertEqual(result['agent_version'], 33)
        self.assertEqual(json.loads((self.home / '.local/state/syncslop-manager/local.json').read_bytes()), before)
        self.assertTrue(self.manager().probe()['running'])

    def test_tampered_or_foreign_bundle_is_refused_before_anything_stops(self):
        manager, config, _ = self.installed(31)
        pid = manager.running()
        metadata, data = self.release(32)
        tampered = bytearray(data)
        tampered[len(tampered) // 2] ^= 1
        with self.assertRaisesRegex(ValueError, 'hash differs'):
            self.install(metadata, bytes(tampered))
        other = Path(self.keys.name) / 'other.pem'
        if not other.exists():
            subprocess.run(['openssl', 'genpkey', '-algorithm', 'RSA', '-pkeyopt', 'rsa_keygen_bits:2048',
                            '-out', str(other)], check=True, capture_output=True)
        with self.assertRaisesRegex(ValueError, 'signature differs'):
            self.install(*self.release(32, private=other))
        current = self.manager()
        self.assertEqual(current.running(), pid)
        self.assertEqual(current.probe()['agent_version'], 31)
        self.assertEqual(Path(current.state['config']).read_bytes(), config)

    def test_failed_start_restores_the_previous_worker(self):
        manager, config, folder = self.installed(31)
        with self.assertRaises(ValueError):
            self.install(*self.release(34, broken=True))
        current = self.manager()
        report = current.probe()
        self.assertEqual(report['agent_version'], 31)
        self.assertTrue(report['running'], report)
        self.assertTrue(current.state['desired'])
        self.assertEqual(Path(current.state['config']).read_bytes(), config)
        self.assertEqual((folder / 'keep.txt').read_text(), 'untouched during update')

    def test_phone_keeps_its_existing_boot_entry(self):
        manager, _, _ = self.installed(31)
        boot = self.home / '.termux/boot'
        boot.mkdir(parents=True, exist_ok=True)
        # The format earlier managers wrote, without the newer ownership marker.
        legacy = boot / '20-bridge-agent'
        legacy.write_text('#!' + sys.executable + '\nimport json,os,sys\nfrom pathlib import Path\n'
                          'path=Path(' + repr(str(manager.path)) + ')\n# --supervise\n')
        result = self.install(*self.release(32))
        self.assertEqual(result['result'], 'installed', result)
        self.assertEqual(sorted(path.name for path in boot.iterdir()), ['20-bridge-agent'])
        self.assertIn('--supervise', legacy.read_text())
        self.assertIn('# Managed by Syncslop', legacy.read_text())

    def test_no_managed_worker_means_nothing_is_installed(self):
        result = self.install(*self.release(32))
        self.assertEqual(result, {'result': 'absent'})
        self.assertFalse((self.home / '.local/share/syncslop/agent').exists())

    def test_another_operation_holding_the_lock_is_reported(self):
        self.installed(31, running=False)
        with open(self.home / '.local/state/syncslop-manager/manager.lock', 'a+') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertEqual(self.install(*self.release(32)), {'result': 'busy'})
        self.assertEqual(self.manager().probe()['agent_version'], 31)



class InterruptedInstallTest(WorkerHome):
    """SIGKILL the installer between stopping the worker and starting it again."""

    KILLER = """
import json, os, signal, sys
code = open(sys.argv[1]).read()
m = {'__name__': 'syncslop_killed_install', 'SYNCSLOP_RELEASE_KEY': json.loads(open(sys.argv[2]).read()),
     'SYNCSLOP_MANAGER_SOURCE': code}
exec(compile(code, 'device_manager.py', 'exec'), m)
point, calls = sys.argv[5], []
manager = m['DeviceManager']
if point == 'install_startup':
    manager.install_startup = lambda self: os.kill(os.getpid(), signal.SIGKILL)
else:
    real = manager.start
    def start(self):
        calls.append(1)
        if point == 'start' or len(calls) == 2:
            os.kill(os.getpid(), signal.SIGKILL)
        return real(self)
    manager.start = start
m['fetch'] = None
m['install_local']('phone', 'http://127.0.0.1:9', json.loads(open(sys.argv[3]).read()), open(sys.argv[4], 'rb').read())
"""

    def killed(self, metadata, data, point):
        work = Path(tempfile.mkdtemp(prefix='syncslop-killed-', dir=self.keys.name))
        (work / 'key.json').write_text(json.dumps(self.key))
        (work / 'metadata.json').write_text(json.dumps(metadata))
        (work / 'bundle.zip').write_bytes(data)
        result = subprocess.run([sys.executable, '-c', self.KILLER, str(WORKER / 'device_manager.py'),
                                 str(work / 'key.json'), str(work / 'metadata.json'), str(work / 'bundle.zip'), point],
                                capture_output=True, text=True, timeout=180)
        self.assertEqual(result.returncode, -9, result.stderr)
        return self.manager()

    def boot(self, manager):
        """Start what the phone runs at boot; tearDown stops its supervisor."""
        child = subprocess.Popen([sys.executable, str(manager.phone_startup_path())], stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        def reap():
            try:
                child.wait(timeout=20)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
        self.addCleanup(reap)

    def test_kill_before_restart_is_recovered_by_the_next_install(self):
        self.installed(31)
        manager = self.killed(*self.release(32), 'start')
        self.assertTrue(manager.state['resume'])
        self.assertFalse(manager.state['desired'])
        self.assertFalse(manager.probe()['running'])
        result = self.install(*self.release(32))
        self.assertEqual((result['result'], result['running'], result['desired']), ('current', True, True), result)
        self.assertNotIn('resume', self.manager().state)

    def test_kill_before_boot_entry_is_recovered_by_diagnostics(self):
        self.installed(31)
        manager = self.killed(*self.release(32), 'install_startup')
        self.assertTrue(manager.state['resume'])
        manager.ensure_ready()
        self.assertTrue(manager.probe()['running'])
        self.assertTrue(manager.state['desired'])
        self.assertNotIn('resume', manager.state)

    def test_kill_before_restart_is_recovered_at_boot(self):
        self.installed(31)
        manager = self.killed(*self.release(32), 'start')
        self.boot(manager)
        current = self.manager()
        deadline = time.monotonic() + 30
        while not current.probe()['running'] and time.monotonic() < deadline:
            time.sleep(.2)
        self.assertTrue(current.probe()['running'])
        self.assertEqual(current.probe()['agent_version'], 32)
        current.state = json.loads(current.path.read_bytes())
        self.assertTrue(current.state['desired'])
        self.assertNotIn('resume', current.state)

    def test_boot_supervisor_stands_back_during_a_live_install(self):
        self.installed(31)
        manager = self.killed(*self.release(32), 'start')
        with open(manager.root / 'manager.lock', 'a+') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            subprocess.run([sys.executable, str(manager.phone_startup_path())], timeout=30, check=False,
                           stdin=subprocess.DEVNULL, capture_output=True)
        current = self.manager()
        self.assertFalse(current.probe()['running'])
        self.assertTrue(current.state['resume'])

    def test_paused_worker_stays_paused_after_a_kill(self):
        self.installed(31, running=False, desired=False)
        manager = self.killed(*self.release(32), 'install_startup')
        self.assertNotIn('resume', manager.state)
        result = self.install(*self.release(32))
        self.assertEqual((result['result'], result['running'], result['desired']), ('current', False, False), result)

    def test_kill_during_rollback_restores_the_previous_worker(self):
        self.installed(31)
        manager = self.killed(*self.release(34, broken=True), 'rollback')
        self.assertEqual(manager.probe()['agent_version'], 31)
        self.assertTrue(manager.state['resume'])
        result = self.install(*self.release(31))
        self.assertEqual((result['result'], result['agent_version'], result['running']), ('current', 31, True), result)

    def test_interrupted_broken_candidate_falls_back_and_does_not_wedge_installs(self):
        self.installed(31)
        manager = self.killed(*self.release(34, broken=True), 'start')
        self.assertEqual(manager.probe()['agent_version'], 34)
        self.assertEqual(Path(manager.state['previous']['bundle']).name.split('-')[0], '31')
        # The same broken APK again: recovery returns to the last good worker, the retry rolls back.
        with self.assertRaises(ValueError):
            self.install(*self.release(34, broken=True))
        current = self.manager()
        self.assertEqual((current.probe()['agent_version'], current.probe()['running']), (31, True))
        self.assertNotIn('previous', current.state)
        # A newer good APK still upgrades.
        result = self.install(*self.release(35))
        self.assertEqual((result['result'], result['agent_version'], result['running']), ('installed', 35, True), result)

    def test_broken_candidate_started_at_boot_does_not_block_a_good_update(self):
        self.installed(31)
        manager = self.killed(*self.release(34, broken=True), 'start')
        self.boot(manager)
        time.sleep(2)
        result = self.install(*self.release(35))
        self.assertEqual((result['agent_version'], result['running'], result['desired']), (35, True, True), result)
        self.assertNotIn('previous', self.manager().state)

    def test_interrupted_good_candidate_is_kept(self):
        self.installed(31)
        self.killed(*self.release(32), 'start')
        result = self.install(*self.release(32))
        self.assertEqual((result['result'], result['agent_version'], result['running']), ('current', 32, True), result)
        self.assertNotIn('previous', self.manager().state)

    def test_deliberate_stop_clears_a_pending_restart(self):
        self.installed(31)
        manager = self.killed(*self.release(32), 'start')
        manager.execute({'id': '0' * 32, 'action': 'stop', 'args': {}, 'requested_at': int(time.time()),
                         'expires_at': int(time.time()) + 60})
        self.assertNotIn('resume', manager.state)
        result = self.install(*self.release(32))
        self.assertEqual((result['running'], result['desired']), (False, False), result)


class AppManagedUpdatesTest(WorkerHome):
    """With the app installing the worker, the manager never pulls one from the server."""

    def test_installed_manager_keeps_the_flag_and_refuses_server_updates(self):
        self.installed(32)
        fetch = mock.Mock(side_effect=AssertionError('fetched from the server'))
        code = (WORKER / 'device_manager.py').read_text()
        namespace = {'__name__': 'syncslop_app_manager', 'SYNCSLOP_RELEASE_KEY': self.key,
                     'SYNCSLOP_MANAGER_SOURCE': code, 'SYNCSLOP_LOCAL_UPDATES': True}
        exec(compile(code, 'device_manager.py', 'exec'), namespace)
        installed_code = (Path(self.manager().state['bundle']) / 'device_manager.py').read_text()
        self.assertIn('MANAGED_VERSION = 32', installed_code, 'equal-version installed manager')
        namespace['MANAGED_VERSION'] = 32
        original_exec = exec
        def guarded(code, scope, *rest):
            scope['fetch'] = fetch
            return original_exec(code, scope, *rest)
        with mock.patch('builtins.exec', guarded):
            manager = namespace['manager_for']('phone', OFFLINE, self.home)
        self.managers.append(manager)
        self.assertNotEqual(type(manager).__module__, 'syncslop_app_manager', 'loaded the installed manager')
        manager.state.pop('next_bootstrap', None)
        manager.ensure_ready()
        manager.execute({'id': '1' * 32, 'action': 'update', 'args': {}, 'requested_at': int(time.time()),
                         'expires_at': int(time.time()) + 60})
        self.assertFalse(manager.state['last_result']['ok'])
        self.assertIn('Syncslop app', manager.state['last_result']['error'])
        fetch.assert_not_called()

    def test_older_installed_worker_is_not_bootstrapped_from_the_server(self):
        self.installed(31)
        fetch = mock.Mock(side_effect=AssertionError('fetched from the server'))
        with mock.patch.dict(self.module, {'fetch': fetch, 'SYNCSLOP_LOCAL_UPDATES': True}):
            manager = self.module['manager_for']('phone', OFFLINE, self.home)
            self.managers.append(manager)
            manager.ensure_ready()
        fetch.assert_not_called()
        self.assertEqual(manager.probe()['agent_version'], 31)


def app_program(name='PROGRAM'):
    """The exact Python the app hands Termux, read from its Java source."""
    java = (SOURCE / 'android/src/dev/syncslop/reporter/WorkerTermuxInstall.java').read_text()
    body = java[java.index(f'static final String {name}='):]
    body = body[:body.index(';\n')]
    escapes = {'n': '\n', '"': '"', '\\': '\\', "'": "'"}
    return ''.join(re.sub(r'\\(.)', lambda m: escapes[m[1]], literal)
                   for literal in re.findall(r'"((?:[^"\\]|\\.)*)"', body))


class AppProgramTest(WorkerHome):
    """Runs the app's Termux program as Termux would: a fresh Python, the payload over loopback."""

    def run_app(self, metadata, data, key=None, start=False):
        import base64
        import socket
        payload = json.dumps({'manager': base64.b64encode((WORKER / 'device_manager.py').read_bytes()).decode(),
                              'public_key': key or self.key, 'metadata': metadata,
                              'bundle': base64.b64encode(data).decode(), 'server': OFFLINE,
                              'start': start}).encode()
        token = 'fixture-token'
        listener = socket.create_server(('127.0.0.1', 0))
        def serve():
            with listener:
                connection, _ = listener.accept()
                with connection:
                    if connection.recv(len(token)) == token.encode():
                        connection.sendall(payload)
        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        stdin = json.dumps({'transfer': {'port': listener.getsockname()[1], 'token': token, 'size': len(payload),
                                         'sha256': base64.b64encode(hashlib.sha256(payload).digest()).decode()}})
        env = {key: value for key, value in os.environ.items() if not key.startswith('SYNCSLOP')}
        env['HOME'] = str(self.home)
        result = subprocess.run([sys.executable, '-B', '-c', app_program()], input=stdin, env=env,
                                capture_output=True, text=True, timeout=180)
        thread.join(timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout.strip().splitlines()[-1])

    def test_app_program_upgrades_and_confirms_conflict_copies(self):
        manager, config, folder = self.installed(31)
        report = self.run_app(*self.release(32))
        self.assertEqual(report['worker_install']['result'], 'installed', report)
        self.assertEqual(report['worker_install']['agent_version'], 32)
        self.assertTrue(report['worker_install']['running'])
        self.assertTrue(report['worker_install']['conflict_copy'])
        current = self.manager()
        self.assertEqual(Path(current.state['config']).read_bytes(), config)
        self.assertEqual((folder / 'keep.txt').read_text(), 'untouched during update')

    def test_app_program_restarts_a_current_worker_that_should_run(self):
        self.installed(32, running=False, desired=True)
        report = self.run_app(*self.release(32))
        self.assertEqual(report['worker_install']['result'], 'current', report)
        self.assertTrue(report['worker_install']['running'])
        self.manager()

    def test_routine_check_keeps_a_pause_and_a_tap_ends_it(self):
        self.installed(32, running=False, desired=False)
        report = self.run_app(*self.release(32))['worker_install']
        self.assertEqual((report['running'], report['desired']), (False, False), report)
        report = self.run_app(*self.release(32), start=True)['worker_install']
        self.assertEqual((report['running'], report['desired']), (True, True), report)
        self.assertTrue(self.manager().probe()['running'])

    def test_tap_replaces_a_stuck_worker(self):
        manager, _, _ = self.installed(32)
        pid = manager.running()
        # Alive, but its status no longer describes it.
        os.kill(pid, signal.SIGSTOP)
        status = manager.worker_work() / 'worker-status.json'
        value = json.loads(status.read_text())
        value['start_ticks'] += 1
        status.write_text(json.dumps(value))
        self.assertFalse(manager.probe()['running'])
        threading.Timer(6, lambda: os.kill(pid, signal.SIGCONT)).start()
        report = self.run_app(*self.release(32), start=True)['worker_install']
        self.assertEqual((report['running'], report['desired']), (True, True), report)
        self.assertNotEqual(self.manager().running(), pid)

    def keeper(self):
        child = subprocess.Popen([sys.executable, '-B', '-c', app_program('KEEPER'), OFFLINE],
                                 env={**os.environ, 'HOME': str(self.home)}, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        def close():
            if child.poll() is None:
                child.kill()
            child.communicate()
        self.addCleanup(close)
        return child

    def until(self, check, seconds=30):
        deadline = time.monotonic() + seconds
        while not check() and time.monotonic() < deadline:
            time.sleep(.2)
        self.assertTrue(check())

    def test_keeper_starts_the_worker_restarts_it_and_leaves_when_paused(self):
        self.installed(32, running=False, desired=True)
        keeper, manager = self.keeper(), self.manager()
        self.until(lambda: manager.probe()['running'])
        second = self.keeper()
        self.assertEqual((second.communicate(timeout=20)[0], second.returncode), ('', 0), 'one keeper is enough')
        supervisor, worker = int((manager.root / 'supervisor.pid').read_text()), manager.running()
        os.kill(supervisor, signal.SIGKILL)
        os.kill(worker, signal.SIGKILL)
        self.until(lambda: manager.probe()['running'] and manager.running() != worker)
        self.assertIsNone(keeper.poll(), 'Termux still has a command running')
        self.manager().stop()
        self.assertEqual((keeper.communicate(timeout=30)[0], keeper.returncode), ('', 0))
        self.assertFalse(manager.probe()['running'])

    def test_keeper_stays_with_a_worker_another_supervisor_runs_and_through_updates(self):
        manager, _, _ = self.installed(31)
        keeper, worker = self.keeper(), manager.running()
        time.sleep(1)
        self.assertEqual(manager.running(), worker, 'the running worker was left alone')
        for version in (32, 35):
            report = self.run_app(*self.release(version))['worker_install']
            self.assertEqual((report['result'], report['agent_version'], report['running']),
                             ('installed', version, True), report)
        self.assertIsNone(keeper.poll())
        with self.assertRaises(ValueError):
            self.install(*self.release(36, broken=True))
        self.assertEqual((self.manager().probe()['agent_version'], self.manager().probe()['running']), (35, True))
        self.assertIsNone(keeper.poll())

    def test_keeper_without_a_worker_leaves_quietly(self):
        keeper = self.keeper()
        self.assertEqual((keeper.communicate(timeout=20)[0], keeper.returncode), ('', 0))

    def test_app_program_reports_categories_not_messages(self):
        manager, _, _ = self.installed(31)
        metadata, data = self.release(32)
        metadata['release']['created_at'] = 1
        report = self.run_app(metadata, data)
        self.assertEqual(report, {'worker_error': 'ValueError', 'worker_reason': 'signed_release',
                                  'worker_stage': 'install', 'worker_line': report['worker_line']})
        self.assertEqual(self.manager().probe()['agent_version'], 31)
        self.assertTrue(self.manager().probe()['running'])

    def test_app_program_with_no_managed_worker_installs_nothing(self):
        report = self.run_app(*self.release(32))
        self.assertEqual(report, {'worker_install': {'result': 'absent'}})
        self.assertFalse((self.home / '.local/share/syncslop/agent/releases').exists())


if __name__ == '__main__':
    unittest.main()
