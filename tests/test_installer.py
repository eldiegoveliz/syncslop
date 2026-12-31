"""Exercise real staged installs, HTTP enrollment, and installed-source file delivery."""
import contextlib
import hashlib
import grp
import http.client
import io
import json
import os
from pathlib import Path
import shutil
import shlex
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import installer

SOURCE = Path(__file__).resolve().parents[1]


def http_json(server, path, value=None, token=None, source='127.0.0.1', headers=None):
    from urllib.parse import urlsplit
    target = urlsplit(server)
    connection = http.client.HTTPConnection(target.hostname, target.port, timeout=10,
                                             source_address=(source, 0))
    body = None if value is None else json.dumps(value).encode()
    request_headers = {'Content-Type': 'application/json', **(headers or {})}
    if token:
        request_headers['Authorization'] = 'Bearer ' + token
    try:
        connection.request('GET' if value is None else 'POST', path, body, request_headers)
        response = connection.getresponse()
        content = response.read()
        if response.status >= 400:
            raise installer.SetupError('HTTP ' + str(response.status) + ': ' + content.decode())
        return json.loads(content), dict(response.getheaders())
    finally:
        connection.close()


def run_queue_merge(release, server_home, laptop_home, phone_home):
    """Run the installed engine over a real filesystem queue, without an SSH daemon."""
    from automation import Coordinator, LocalTransport
    from device_agent import MultiAgent, load_config
    from queue_worker import Queue
    import device_agent
    assert Path(device_agent.__file__).resolve().parent == Path(release).resolve()
    server_home, laptop_home, phone_home = map(Path, (server_home, laptop_home, phone_home))
    progress = installer.load(server_home / '.local/state/syncslop-setup/progress.json')
    transport = LocalTransport(Queue(Path(progress['queue']), shared_gid=os.getgid()))

    class QueueClient:
        def send(self, source, destination, file, relative_path=None):
            return transport.send(source, destination, file, relative_path)

        def send_many(self, source, destination, files):
            return [self.send(source, destination, file, relative) for file, relative, _ in files]

        def fetch_index(self, device):
            return transport.manifests(device)

        def receive(self, device, directory, manifests=None):
            manifests = transport.manifests(device) if manifests is None else manifests
            for manifest in manifests:
                transport.receive(manifest, Path(directory) / manifest['path'])
            return {'received_files': len(manifests), 'received_bytes': sum(item['size'] for item in manifests),
                    'already_present_files': 0, 'conflict_files': 0, 'acknowledged_files': len(manifests)}

    agents = [MultiAgent(load_config(home / '.config/syncslop/agent.json'),
                         home / '.local/state/syncslop-agent', QueueClient(), allow_apply=True)
              for home in (laptop_home, phone_home)]

    class PumpingQueue:
        send = transport.send
        receive = transport.receive

        def manifests(self, destination, **selection):
            for agent in agents:
                agent.process_once()
            return transport.manifests(destination, **selection)

    coordinator = Coordinator(PumpingQueue(), Path(progress['work']), 'documents', timeout=5)
    try:
        first = coordinator.audit()
        assert not first['equal']
        coordinator.bootstrap_union('documents')
        result = coordinator.cycle(execute=True, confirm='documents')
        assert result['status'] == 'converged', result
        assert result['summary']['put'] == 2, result
        assert result['summary']['delete'] == 0, result
        for home in (laptop_home, phone_home):
            root = home / 'Documents'
            assert (root / 'laptop-only.txt').read_bytes() == b'laptop data\n'
            assert (root / 'phone-only.txt').read_bytes() == b'phone data\n'
            assert (root / 'common.txt').read_bytes() == b'same data\n'
        # Restart the actual agent databases and prove the next cycle makes no copies.
        for agent in agents:
            agent.close()
        agents[:] = [MultiAgent(load_config(home / '.config/syncslop/agent.json'),
                                home / '.local/state/syncslop-agent', QueueClient(), allow_apply=True)
                     for home in (laptop_home, phone_home)]
        second = coordinator.cycle(execute=True, confirm='documents')
        assert second['summary']['put'] == 0
        assert second['summary']['delete'] == 0
        with contextlib.closing(sqlite3.connect(Path(progress['queue']) / 'state/bridge.sqlite')) as db, db:
            acknowledgements = db.execute("SELECT count(*) FROM transfers WHERE state='acknowledged'").fetchone()[0]
            assert acknowledgements > 0
        print(json.dumps({'verified': result['verified'], 'put': result['summary']['put'],
                          'initial_deletes': result['summary']['delete'], 'acknowledged_transfers': acknowledgements,
                          'restart_put': second['summary']['put']}))
    finally:
        for agent in agents:
            agent.close()


class InstallerTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='syncslop-install-test-')
        self.root = Path(self.temporary.name)
        self.server_home = self.root / 'server'
        self.laptop_home = self.root / 'laptop'
        self.phone_home = self.root / 'phone'
        self.server_process = None
        probe = socket.socket()
        probe.bind(('127.0.0.1', 0))
        self.port = probe.getsockname()[1]
        probe.close()
        self.server = 'http://127.0.0.1:' + str(self.port)

    def tearDown(self):
        if self.server_process:
            self.server_process.terminate()
            try:
                self.server_process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.server_process.kill()
                self.server_process.wait(timeout=5)
            self.server_process.stdout.close()
        self.temporary.cleanup()

    def setup_args(self):
        return ['setup', '--role', 'server', '--home', str(self.server_home), '--no-start',
                '--listen', '127.0.0.1', '--port', str(self.port), '--laptop-address', '127.0.0.1',
                '--phone-address', '127.0.0.2', '--sftp-user', 'syncslop-sftp', '--queue-group', grp.getgrgid(os.getgid()).gr_name,
                '--queue', str(self.root / 'chroot/queue')]

    def run_setup(self, args, expected=0):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            code = installer.main(args)
        self.assertEqual(code, expected, output.getvalue())
        return output.getvalue()

    def stage_server(self):
        self.run_setup(self.setup_args())
        return installer.Installer(self.server_home)

    def start_dashboard(self):
        staged = self.stage_server()
        unit = staged.units / 'syncslop-monitor.service'
        start = next(line.removeprefix('ExecStart=') for line in unit.read_text().splitlines() if line.startswith('ExecStart='))
        command = [value.replace('%%', '%').replace('$$', '$') for value in shlex.split(start)]
        self.server_process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                               env={**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'})
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if self.server_process.poll() is not None:
                self.fail(self.server_process.stdout.read())
            try:
                value, _ = http_json(self.server, '/api/health')
                self.assertEqual(value, {'ok': True})
                return staged
            except OSError:
                time.sleep(.05)
        self.fail('Installed dashboard did not become reachable.')

    def stage_laptop(self, extra=()):
        self.laptop_home.mkdir(parents=True, exist_ok=True)
        folder = self.laptop_home / 'Documents'
        folder.mkdir(exist_ok=True)
        self.run_setup(['--role', 'laptop', '--home', str(self.laptop_home), '--no-start',
                        '--connection', str(self.server_home / '.config/syncslop/laptop-connection.json'),
                        '--folder', 'documents=' + str(folder), *extra])
        return installer.Installer(self.laptop_home)

    def test_server_rerun_repairs_owned_unit_preserves_credentials_and_queue(self):
        staged = self.stage_server()
        credential = Path(staged.state['monitor_state']) / 'credentials.json'
        initial = credential.read_bytes()
        connection = staged.config / 'laptop-connection.json'
        initial_connection = connection.read_bytes()
        sentinel = Path(staged.state['queue']) / 'state/retained.txt'
        sentinel.write_text('queue state stays')
        (staged.units / 'syncslop-queue.service').unlink()
        self.run_setup(['repair', '--home', str(self.server_home), '--no-start'])
        self.assertEqual(credential.read_bytes(), initial)
        self.assertEqual(connection.read_bytes(), initial_connection)
        self.assertEqual(sentinel.read_text(), 'queue state stays')
        self.assertTrue(installer.owned(staged.units / 'syncslop-queue.service'))
        monitor_unit = (staged.units / 'syncslop-monitor.service').read_text()
        self.assertIn('--local-update-socket', monitor_unit)
        self.assertIn(str(Path(staged.state['monitor_state']) / 'update.sock'), monitor_unit)
        self.assertEqual(credential.stat().st_mode & 0o777, 0o600)
        self.assertEqual(staged.doctor(), [])

    def test_missing_queue_group_can_be_repaired_without_restarting_configuration(self):
        args = self.setup_args()
        args[args.index('--queue-group') + 1] = 'syncslop-missing-group-for-test'
        self.run_setup(args, expected=1)
        self.assertFalse((self.root / 'chroot/queue/state/bridge.sqlite').exists())
        self.run_setup(['repair', '--home', str(self.server_home), '--no-start',
                        '--queue-group', grp.getgrgid(os.getgid()).gr_name])
        self.assertEqual(installer.Installer(self.server_home).doctor(), [])

    def test_installed_dashboard_token_authentication_and_real_phone_enrollment(self):
        self.start_dashboard()
        self.stage_laptop()
        settings = installer.load(self.laptop_home / '.config/syncslop-reporter/config.json')
        ticket, _ = http_json(self.server, '/api/web-ticket', {}, settings['token'])
        owner, headers = http_json(self.server, '/api/web-login', {'ticket': ticket['ticket']},
                                  headers={'Origin': self.server})
        self.assertTrue(owner['authenticated'])
        self.assertIn('HttpOnly', headers['Set-Cookie'])
        # URL-safe random codes may start with a dash. Exercise that case
        # through real enrollment, binding the CLI value with --code=VALUE.
        with patch('device_reports.secrets.token_urlsafe', return_value='-' + 'a' * 31):
            pairing, _ = http_json(self.server, '/api/pairing', {'device': 'phone'},
                                  headers={'Origin': self.server, 'Cookie': headers['Set-Cookie'], 'X-Syncslop-CSRF': owner['csrf']})
        folder = self.phone_home / 'Documents'
        folder.mkdir(parents=True)
        # Bind the simulated phone to its own loopback IP; enrollment still uses real HTTP.
        real_post = lambda server, path, value, token=None: http_json(server, path, value, token, source='127.0.0.2')[0]
        with patch('installer.post', side_effect=real_post):
            self.run_setup(['--role', 'phone', '--home', str(self.phone_home), '--no-start', '--server', self.server,
                            '--sftp-host', '127.0.0.1', '--sftp-user', 'syncslop-sftp', '--code=' + pairing['code'],
                            '--folder', 'documents=' + str(folder)])
        phone_settings = installer.load(self.phone_home / '.config/syncslop-reporter/config.json')
        self.assertEqual(phone_settings['device'], 'phone')
        http_json(self.server, '/api/web-ticket', {}, phone_settings['token'], source='127.0.0.2')
        with self.assertRaises(installer.SetupError):
            http_json(self.server, '/api/web-ticket', {}, phone_settings['token'])
        with self.assertRaises(installer.SetupError):
            http_json(self.server, '/api/enroll', {'code': pairing['code']}, source='127.0.0.2')
        checkpoint = (self.phone_home / '.local/state/syncslop-setup/progress.json').read_text()
        self.assertNotIn(phone_settings['token'], checkpoint)
        self.assertNotIn(pairing['code'], checkpoint)
        boot = self.phone_home / '.termux/boot/30-syncslop-companion'
        self.assertTrue(boot.read_text().startswith('#!'))
        compile(boot.read_text(), str(boot), 'exec')
        compile((self.phone_home / '.local/share/syncslop/termux-companion.py').read_text(), 'companion', 'exec')
        self.assertEqual(boot.stat().st_mode & 0o777, 0o700)

    def test_installed_config_performs_real_merge_and_survives_restart(self):
        staged = self.stage_server()
        laptop = self.stage_laptop()
        folder = self.phone_home / 'Documents'
        folder.mkdir(parents=True)
        connection = self.root / 'phone-connection.json'
        value = installer.load(staged.config / 'laptop-connection.json')
        value['device'] = 'phone'
        value['token'] = 'synthetic-phone-token-with-no-server-trust'
        installer.save_json(connection, value)
        self.run_setup(['--role', 'phone', '--home', str(self.phone_home), '--no-start', '--connection', str(connection),
                        '--folder', 'documents=' + str(folder)])
        for home, own in ((self.laptop_home, 'laptop-only.txt'), (self.phone_home, 'phone-only.txt')):
            (home / 'Documents/common.txt').write_bytes(b'same data\n')
            (home / 'Documents' / own).write_bytes(b'laptop data\n' if own.startswith('laptop') else b'phone data\n')
        code = 'import sys; sys.path.insert(0,sys.argv[1]); from tests.test_installer import run_queue_merge; run_queue_merge(*sys.argv[1:])'
        result = subprocess.run([sys.executable, '-c', code, laptop.state['release'], str(self.server_home),
                                 str(self.laptop_home), str(self.phone_home)], cwd=SOURCE,
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        evidence = json.loads(result.stdout.splitlines()[-1])
        self.assertEqual(evidence['put'], 2)
        self.assertEqual(evidence['initial_deletes'], 0)
        self.assertEqual(evidence['restart_put'], 0)
        self.assertGreater(evidence['acknowledged_transfers'], 0)

    def test_standard_companion_is_updatable_and_runs_with_worker_stopped(self):
        from tests._test_releases import SignedReleaseFixture
        from device_manager import FILES
        import zipfile
        self.start_dashboard()
        with SignedReleaseFixture() as fixture:
            staged = self.stage_laptop(['--public-key', str(fixture.root / 'public.json')])
            installed = self.laptop_home / '.local/share/syncslop-reporter/reporter.pyz'
            with zipfile.ZipFile(installed) as archive:
                self.assertEqual(set(archive.namelist()), FILES | {"LICENSE", "NOTICE"})
                self.assertEqual(json.loads(archive.read('release_key.json')), fixture.key)
            verify = ('import sys;sys.path.insert(0,sys.argv[1]);import reporter;'
                      'sys.argv=[sys.argv[1]];'
                      'assert reporter.CompanionUpdater("http://127.0.0.1",sys.argv[0]).is_installed()')
            result = subprocess.run([sys.executable, '-c', verify, str(installed)],
                                    env={**os.environ, 'HOME': str(self.laptop_home)}, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            manager_path = self.laptop_home / '.local/state/syncslop-manager/local.json'
            manager = installer.load(manager_path)
            manager['desired'] = False  # The same durable state Stop sync writes.
            installer.save_json(manager_path, manager)
            settings = self.laptop_home / '.config/syncslop-reporter/config.json'
            self.assertNotIn('diagnostic_server', installer.load(settings))
            subprocess.run([sys.executable, str(installed), '--telemetry', 'on', '--config', str(settings)],
                           check=True, capture_output=True)
            process = subprocess.Popen([sys.executable, str(installed), '--run', '--config', str(settings)],
                                       env={**os.environ, 'HOME': str(self.laptop_home), 'PYTHONDONTWRITEBYTECODE': '1'},
                                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            try:
                ticket, _ = http_json(self.server, '/api/web-ticket', {}, installer.load(settings)['token'])
                _, headers = http_json(self.server, '/api/web-login', {'ticket': ticket['ticket']},
                                       headers={'Origin': self.server})
                deadline = time.monotonic() + 8
                while time.monotonic() < deadline:
                    value, _ = http_json(self.server, '/api/status', headers={'Cookie': headers['Set-Cookie']})
                    report = value.get('management', {}).get('devices', {}).get('laptop', {}).get('report', {})
                    if report.get('available'):
                        self.assertFalse(report['running'])
                        self.assertFalse(installer.load(manager_path)['desired'])
                        self.assertIsNone(process.poll())
                        break
                    if process.poll() is not None:
                        self.fail(process.stdout.read())
                    time.sleep(.05)
                else:
                    self.fail('Independent companion did not report while sync was stopped.')
                source_unit = (staged.units / 'syncslop-reporter.service').read_text()
                self.assertIn(str(installed), source_unit)
                self.assertNotIn('device_agent.py', source_unit)
                server_state = installer.Installer(self.server_home).state
                socket_path = Path(server_state['monitor_state']) / 'update.sock'
                self.assertEqual(socket_path.stat().st_mode & 0o777, 0o600)
                request = subprocess.run([sys.executable, str(SOURCE / 'tools/request_local_update.py'),
                                          '--socket', str(socket_path), 'laptop'],
                                         capture_output=True, text=True, timeout=5)
                self.assertEqual(request.returncode, 0, request.stderr)
                accepted = json.loads(request.stdout)
                self.assertTrue(accepted['accepted'])
                self.assertEqual(accepted['command']['action'], 'update')
                commands = installer.load(Path(server_state['monitor_state']) / 'commands.json')
                self.assertTrue(commands[-1]['actor'].startswith('local-admin:'))
            finally:
                process.terminate()
                process.wait(timeout=5)
                process.stdout.close()
            initial = installed.read_bytes()
            # An independently updated companion must survive setup repair.
            with zipfile.ZipFile(installed) as archive:
                contents = {name: archive.read(name) for name in archive.namelist()}
            contents['reporter.py'] += b'\n# Synthetic newer independent companion.\n'
            with zipfile.ZipFile(installed, 'w') as archive:
                for name, body in contents.items():
                    archive.writestr(name, body)
            updated = installed.read_bytes()
            self.assertNotEqual(updated, initial)
            self.run_setup(['repair', '--home', str(self.laptop_home), '--no-start'])
            self.assertEqual(installed.read_bytes(), updated)

    def test_termux_startup_program_is_single_instance_and_stops_only_owned_companion(self):
        staged_server = self.stage_server()
        folder = self.phone_home / 'Documents'
        folder.mkdir(parents=True)
        connection = self.root / 'phone-connection.json'
        value = installer.load(staged_server.config / 'laptop-connection.json')
        value['device'] = 'phone'
        installer.save_json(connection, value)
        self.run_setup(['--role', 'phone', '--home', str(self.phone_home), '--no-start', '--connection', str(connection),
                        '--folder', 'documents=' + str(folder)])
        staged = installer.Installer(self.phone_home)
        manager_path = self.phone_home / '.local/state/syncslop-manager/local.json'
        manager = installer.load(manager_path)
        manager['desired'] = False
        installer.save_json(manager_path, manager)
        boot = self.phone_home / '.termux/boot/30-syncslop-companion'
        environment = {**os.environ, 'HOME': str(self.phone_home), 'PYTHONDONTWRITEBYTECODE': '1'}
        try:
            subprocess.run([sys.executable, str(boot)], check=True, env=environment)
            deadline = time.monotonic() + 5
            while not staged.phone_companion_pid() and time.monotonic() < deadline:
                time.sleep(.02)
            pid = staged.phone_companion_pid()
            self.assertIsNotNone(pid)
            subprocess.run([sys.executable, str(boot)], check=True, env=environment)
            self.assertEqual(staged.phone_companion_pid(), pid)
            staged.stop_phone()
            self.assertIsNone(staged.phone_companion_pid())
            self.assertFalse(installer.load(manager_path)['desired'])
        finally:
            if staged.phone_companion_pid():
                staged.stop_phone()

    def test_adding_update_authority_activates_existing_companion_without_replacing_it(self):
        from tests._test_releases import SignedReleaseFixture
        self.stage_server()
        staged = self.stage_laptop()
        installed = self.laptop_home / '.local/share/syncslop-reporter/reporter.pyz'
        before = installed.read_bytes()
        with SignedReleaseFixture() as fixture:
            self.run_setup(['repair', '--home', str(self.laptop_home), '--no-start',
                            '--public-key', str(fixture.root / 'public.json')])
            self.assertEqual(installed.read_bytes(), before)
            unit = (staged.units / 'syncslop-reporter.service').read_text()
            key_environment = next(line.removeprefix('Environment=') for line in unit.splitlines()
                                   if line.startswith('Environment=') and 'SYNCSLOP_RELEASE_PUBLIC_KEY=' in line)
            variable, value = shlex.split(key_environment)[0].partition('=')[::2]
            verify = ('import json,sys;sys.path.insert(0,sys.argv[1]);from device_manager import public_key,verify_release;'
                      'assert public_key()==json.load(open(sys.argv[2]));verify_release(json.load(open(sys.argv[3])))')
            result = subprocess.run([sys.executable, '-c', verify, str(installed), str(fixture.root / 'public.json'),
                                     str(fixture.root / 'syncslop-agent.json')],
                                    env={**os.environ, variable: value}, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_folder_selection_blocks_home_source_credentials_and_state_before_inventory(self):
        staged = installer.Installer(self.laptop_home)
        paths = [self.laptop_home, self.laptop_home / '.ssh', staged.config,
                 staged.app, self.laptop_home / '.local/state/syncslop-server', SOURCE]
        for path in paths:
            path.mkdir(parents=True, exist_ok=True)
            with self.subTest(path=path):
                with self.assertRaisesRegex(installer.SetupError, 'separate'):
                    installer.folder_check(path, staged.protected_paths())
        safe = self.laptop_home / 'Documents'
        safe.mkdir()
        self.assertEqual(installer.folder_check(safe, staged.protected_paths()), safe)

    @unittest.skipUnless(Path('/dev/shm').is_dir(), 'Needs a second writable filesystem')
    def test_mount_root_cannot_put_trash_on_another_filesystem(self):
        if Path('/dev/shm').stat().st_dev == Path('/dev').stat().st_dev:
            self.skipTest('The test host has no distinct tmpfs.')
        with self.assertRaisesRegex(installer.SetupError, 'share.*filesystem'):
            installer.folder_check('/dev/shm')

    def test_upgrade_rollback_and_uninstall_preserve_folder_key_and_pairing(self):
        self.stage_server()
        staged = self.stage_laptop()
        initial_release = staged.state['release']
        config = staged.config / 'agent.json'
        pairing = self.laptop_home / '.config/syncslop-reporter/config.json'
        key = Path(staged.state['ssh_key'])
        folder = self.laptop_home / 'Documents/retained.txt'
        folder.write_text('keep me')
        before = [path.read_bytes() for path in (config, pairing, key, folder)]
        upgraded_source = self.root / 'upgrade-source'
        upgraded_source.mkdir()
        for name in installer.RUNTIME:
            shutil.copyfile(SOURCE / name, upgraded_source / name)
        with (upgraded_source / 'reporter.py').open('a') as output:
            output.write('\n# Synthetic newer source for rollback verification.\n')
        self.run_setup(['upgrade', '--home', str(self.laptop_home), '--source', str(upgraded_source), '--no-start'])
        upgraded = installer.Installer(self.laptop_home)
        self.assertNotEqual(upgraded.state['release'], initial_release)
        self.assertEqual(upgraded.state['previous_release'], initial_release)
        self.run_setup(['rollback', '--home', str(self.laptop_home), '--no-start'])
        rolled = installer.Installer(self.laptop_home)
        self.assertEqual(rolled.state['release'], initial_release)
        self.assertEqual((rolled.app / 'current').resolve(), Path(initial_release))
        self.assertEqual([path.read_bytes() for path in (config, pairing, key, folder)], before)
        self.run_setup(['uninstall', '--home', str(self.laptop_home), '--no-start'])
        self.assertFalse((rolled.units / 'syncslop-agent.service').exists())
        self.assertEqual([path.read_bytes() for path in (config, pairing, key, folder)], before)

    def test_existing_unowned_unit_is_not_overwritten(self):
        units = self.server_home / '.config/systemd/user'
        units.mkdir(parents=True)
        unit = units / 'syncslop-queue.service'
        unit.write_text('[Service]\nExecStart=/bin/true\n')
        self.run_setup(self.setup_args(), expected=1)
        self.assertEqual(unit.read_text(), '[Service]\nExecStart=/bin/true\n')

    def test_failed_configuration_can_be_reopened_without_saved_pairing_secret(self):
        args = self.setup_args()
        args[args.index('--phone-address') + 1] = '127.0.0.1'
        self.run_setup(args, expected=1)
        state = installer.load(self.server_home / '.local/state/syncslop-setup/progress.json')
        self.assertNotIn('role', state)
        self.assertEqual(state['steps']['configuration'], 'failed')
        self.run_setup(self.setup_args())
        self.assertEqual(installer.Installer(self.server_home).doctor(), [])

    def test_staged_home_never_starts_live_services_and_system_units_stage_locally(self):
        staged = self.stage_server()
        with patch('installer.subprocess.run') as command:
            with self.assertRaisesRegex(installer.SetupError, 'staged'):
                staged.start()
            command.assert_not_called()
        if os.geteuid() == 0:
            system_home = self.root / 'system-server'
            args = self.setup_args()
            args[args.index('--home') + 1] = str(system_home)
            # The first server owns that queue, so this one needs its own.
            args[args.index('--queue') + 1] = str(self.root / 'chroot/system-queue')
            self.run_setup(args + ['--system'])
            monitor_unit = system_home / '.local/share/syncslop/deploy/system/syncslop-monitor.service'
            self.assertTrue(monitor_unit.is_file())
            self.assertIn('RuntimeDirectory=syncslop-monitor\nRuntimeDirectoryMode=0700\n', monitor_unit.read_text())
            self.assertIn('/run/syncslop-monitor/update.sock', monitor_unit.read_text())

    def test_private_addresses_and_service_arguments_are_validated(self):
        for address in ('0.0.0.0', '8.8.8.8', '192.0.2.1', '::', 'localhost'):
            with self.subTest(address=address), self.assertRaises(installer.SetupError):
                installer.private_ipv4(address)
        self.assertEqual(installer.private_ipv4('10.0.0.10'), '10.0.0.10')
        self.assertEqual(installer.unit_quote('/home/user/a space%$'), '"/home/user/a space%%$$"')
        with self.assertRaises(installer.SetupError):
            installer.unit_quote('path\nExecStart=/bin/false')


if __name__ == '__main__':
    unittest.main()
