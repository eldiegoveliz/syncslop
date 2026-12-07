import copy
import hashlib
import http.client
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from http.server import ThreadingHTTPServer

from device_manager import DeviceManager, verify_release
from device_reports import DeviceReports
from management import Management, ManagementError
from monitor import Monitor, handler_for
from web_sessions import SessionError, WebSessions
from automation import AutomationError, Coordinator
from device_agent import Agent, AGENT_VERSION
from tests.test_automation import MemoryNetwork, MemoryClient, PumpingTransport
from tests._test_releases import SignedReleaseFixture


def managed_status():
    return {'version': 1, 'sampled_at': int(time.time()), 'available': True,
            'running': True, 'agent_version': 15, 'config_sha256': 'a' * 64,
            'collections': {}, 'last_result': None, 'error': ''}


class SessionsTest(unittest.TestCase):
    def test_ticket_source_expiry_reuse_session_and_pairing_rotation(self):
        with tempfile.TemporaryDirectory() as temporary:
            devices = DeviceReports(temporary, {'laptop': '127.0.0.1', 'phone': '127.0.0.2'})
            token = devices.redeem(devices.issue('laptop')['code'], '127.0.0.1')['token']
            sessions = WebSessions(devices)
            ticket = sessions.ticket(token, '127.0.0.1')['ticket']
            with self.assertRaises(SessionError):
                sessions.redeem(ticket, '127.0.0.2')
            session, owner = sessions.redeem(ticket, '127.0.0.1')
            with self.assertRaises(SessionError):
                sessions.redeem(ticket, '127.0.0.1')
            cookie = 'syncslop_session=' + session
            self.assertEqual(sessions.require(cookie, '127.0.0.1', owner['csrf'], True)['device'], 'laptop')
            for address, csrf in [('127.0.0.2', owner['csrf']), ('127.0.0.1', 'wrong')]:
                with self.assertRaises(SessionError):
                    sessions.require(cookie, address, csrf, True)
            devices.redeem(devices.issue('laptop')['code'], '127.0.0.1')
            with self.assertRaises(SessionError):
                sessions.require(cookie, '127.0.0.1')


class ManagementHTTPTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.monitor = Monitor(self.root / 'no-queue', self.root / 'work')
        self.monitor.devices.addresses = {'laptop': '127.0.0.1', 'phone': '127.0.0.2'}
        self.token = self.monitor.devices.redeem(self.monitor.devices.issue('laptop')['code'], '127.0.0.1')['token']
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), handler_for(self.monitor, b'test', 'unused'))
        self.host = '127.0.0.1:' + str(self.server.server_port)
        self.server.RequestHandlerClass = handler_for(self.monitor, b'test', self.host)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.cookie = self.csrf = None

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.temporary.cleanup()

    def request(self, path, value=None, token=None, origin=True, cookie=True, csrf=True):
        connection = http.client.HTTPConnection(self.host, timeout=10, source_address=(getattr(self, 'client_ip', '127.0.0.1'), 0))
        headers = {'Content-Type': 'application/json'}
        if origin:
            headers['Origin'] = 'http://' + self.host if origin is True else origin
        if token:
            headers['Authorization'] = 'Bearer ' + token
        if cookie and self.cookie:
            headers['Cookie'] = self.cookie
        if csrf and self.csrf:
            headers['X-Syncslop-CSRF'] = self.csrf
        connection.request('GET' if value is None else 'POST', path, None if value is None else json.dumps(value), headers)
        response = connection.getresponse()
        result = json.loads(response.read())
        status, response_headers = response.status, dict(response.getheaders())
        connection.close()
        return status, result, response_headers

    def login(self):
        status, value, _ = self.request('/api/web-ticket', {}, self.token, origin=False)
        self.assertEqual(status, 200)
        status, owner, headers = self.request('/api/web-login', {'ticket': value['ticket']})
        self.assertEqual(status, 200)
        self.cookie = headers['Set-Cookie'].split(';')[0]
        self.csrf = owner['csrf']
        self.assertIn('HttpOnly', headers['Set-Cookie'])
        self.assertIn('SameSite=Strict', headers['Set-Cookie'])

    def test_http_owner_login_csrf_and_defined_commands(self):
        value = {'device': 'laptop', 'action': 'stop', 'args': {}}
        self.assertEqual(self.request('/api/manage', value)[0], 401)
        self.login()
        self.monitor.management.accept('laptop', managed_status())
        self.assertEqual(self.request('/api/manage', value, origin='https://unrelated.example')[0], 400)
        self.assertEqual(self.request('/api/manage', value, csrf=False)[0], 401)
        self.assertEqual(self.request('/api/manage', {**value, 'action': 'shell'})[0], 400)
        self.assertEqual(self.monitor.management.commands, [])
        status, command, _ = self.request('/api/manage', value)
        self.assertEqual(status, 200)
        status, delivered, _ = self.request('/api/management/report', managed_status(), self.token, origin=False)
        self.assertEqual(status, 200)
        self.assertEqual(delivered['command']['id'], command['id'])
        receipt = managed_status()
        receipt.update(running=False, last_result={'id': command['id'], 'ok': True, 'error': ''})
        self.assertEqual(self.request('/api/management/report', receipt, self.token, origin=False)[1]['command'], None)
        self.assertEqual(self.monitor.management.commands[0]['status'], 'completed')
        self.assertFalse((self.root / 'no-queue').exists())

    def test_exact_plan_approval_checks_login_trash_hash_and_confirmation(self):
        network, agents = MemoryNetwork(), []
        try:
            for device, peer in [('laptop', 'phone'), ('phone', 'laptop')]:
                folder = self.root / device / 'documents'
                folder.mkdir(parents=True)
                (folder / 'keep.txt').write_text('recover me')
                agents.append(Agent(device, peer, 'documents', folder, self.root / device / 'work', None,
                                    MemoryClient(network), allow_apply=True, mode='direct'))
            coordinator = Coordinator(PumpingTransport(network, agents), self.monitor.work, 'documents',
                                      timeout=3, max_delete_percent=1)
            coordinator.baseline()
            (agents[0].root / 'keep.txt').unlink()
            coordinator.cycle(execute=True, confirm='documents')
            plan = coordinator.load_pending_deletion()['context']
            request = {'collection': 'documents', 'plan_id': plan['plan_id'],
                       'plan_sha256': plan['plan_sha256'], 'confirm': plan['plan_id']}
            self.assertEqual(self.request('/api/approve', request)[0], 401)
            self.login()
            self.assertEqual(self.request('/api/approve', request, csrf=False)[0], 401)
            self.assertEqual(self.request('/api/approve', {**request, 'plan_sha256': 'f' * 64})[0], 409)
            self.assertEqual(self.request('/api/approve', {**request, 'confirm': 'wrong'})[0], 409)
            self.assertFalse(coordinator.approval_path.exists())
            status, result, _ = self.request('/api/approve', request)
            self.assertEqual(status, 200, result)
            self.client_ip = '127.0.0.2'
            self.token = self.monitor.devices.redeem(self.monitor.devices.issue('phone')['code'], self.client_ip)['token']
            self.login()
            self.assertEqual(self.request('/api/approve', request)[1]['expires_at'], result['expires_at'])
            self.assertTrue(json.loads(coordinator.approval_path.read_bytes())['require_local_trash'])
            self.assertEqual((agents[1].root / 'keep.txt').read_text(), 'recover me')
            original = coordinator.request_both
            def without_trash(action, args):
                if action == 'ping':
                    return {'laptop': {'mode': 'direct', 'trash_enabled': True}, 'phone': {}}
                return original(action, args)
            with patch.object(coordinator, 'request_both', side_effect=without_trash):
                with self.assertRaisesRegex(AutomationError, 'local trash'):
                    coordinator.cycle(execute=True, confirm='documents')
            self.assertTrue((agents[1].root / 'keep.txt').exists())
            coordinator.cycle(execute=True, confirm='documents')
            self.assertFalse((agents[1].root / 'keep.txt').exists())
        finally:
            for agent in agents:
                agent.close()


class SignedReleaseTest(unittest.TestCase):
    def test_actual_signed_release_and_tampered_metadata(self):
        fixture = SignedReleaseFixture()
        self.addCleanup(fixture.cleanup)
        path = fixture.root / 'syncslop-agent.json'
        value = json.loads(path.read_bytes())
        release = verify_release(value)
        body = path.with_suffix('.zip').read_bytes()
        self.assertEqual(hashlib.sha256(body).hexdigest(), release['sha256'])
        import io
        import zipfile
        with zipfile.ZipFile(io.BytesIO(body)) as bundle:
            for name in bundle.namelist():
                if name != '__main__.py':
                    expected = json.dumps(fixture.key).encode() if name == 'release_key.json' else (Path(__file__).resolve().parents[1] / name).read_bytes()
                    self.assertEqual(bundle.read(name), expected, name)
        for field, changed in [('agent_version', release['agent_version'] + 1), ('download_path', '/other.zip'), ('sha256', 'f' * 64)]:
            invalid = copy.deepcopy(value)
            invalid['release'][field] = changed
            with self.assertRaises(ValueError):
                verify_release(invalid)


class RealDeviceProcessTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.release_fixture = SignedReleaseFixture()

    @classmethod
    def tearDownClass(cls):
        cls.release_fixture.cleanup()

    def test_worker_upgrade_leaves_reporter_bundle_to_companion_updater(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            folder = home / 'documents'
            folder.mkdir()
            config = home / 'config.json'
            config.write_text(json.dumps({'version': 1, 'device': 'laptop', 'peer': 'phone',
                'collections': {'documents': {'root': str(folder), 'mode': 'direct', 'exclude': []}}}))
            old = home / 'old-agent'
            old.mkdir()
            (old / 'device_agent.py').write_text('AGENT_VERSION = 14\n')
            unit = home / '.config/systemd/user/bridge-agent.service'
            unit.parent.mkdir(parents=True)
            unit.write_text('[Service]\nExecStart=old worker\n')
            reporter = home / '.local/share/syncslop-reporter/reporter.pyz'
            reporter.parent.mkdir(parents=True)
            reporter.write_bytes(b'owned by the independent companion updater')
            monitor = Monitor(home / 'no-server-queue', home / 'server-work')
            server = ThreadingHTTPServer(('127.0.0.1', 0), handler_for(monitor, b'test', 'unused', self.release_fixture.root))
            server.RequestHandlerClass = handler_for(monitor, b'test', '127.0.0.1:' + str(server.server_port), self.release_fixture.root)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            manager = DeviceManager('laptop', 'http://127.0.0.1:' + str(server.server_port), home)
            manager.state.update(bundle=str(old), config=str(config),
                argv=[sys.executable, str(old / 'device_agent.py'), '--config', str(config), '--work', str(home / 'work')])
            manager.save()
            try:
                # Only systemd is disconnected. Fetch and verify the real signed
                # bundle, migrate its config and service, and construct trash.
                with patch.object(manager, 'laptop_unit', return_value='bridge-agent.service'), patch('device_manager.subprocess.run'):
                    manager.update()
                self.assertEqual(reporter.read_bytes(), b'owned by the independent companion updater')
                self.assertNotIn('restart_reporter', manager.state)
                self.assertFalse((manager.root / 'reporter-before-update.pyz').exists())
                self.assertFalse(reporter.with_suffix('.new').exists())
            finally:
                server.shutdown()
                server.server_close()
                thread.join()

    def test_signed_http_upgrade_restarts_real_worker_with_trash_and_preserves_data(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            folder = home / 'files/documents'
            folder.mkdir(parents=True)
            (folder / 'keep.txt').write_text('untouched during update')
            config = home / 'config.json'
            config.write_text(json.dumps({'version': 1, 'device': 'phone', 'peer': 'laptop',
                'collections': {'documents': {'root': str(folder), 'mode': 'direct', 'exclude': []}}}))
            key = home / 'test-only-key'
            key.write_text('Not a real SSH key')
            key.chmod(0o600)
            source = Path(__file__).resolve().parents[1]
            bundle = home / 'old-agent'
            bundle.mkdir()
            (bundle / 'device_agent.py').write_text('AGENT_VERSION = 14\nimport sys,runpy\n'
                + 'sys.path.insert(0,' + repr(str(source)) + ')\n'
                + 'runpy.run_path(' + repr(str(source / 'device_agent.py')) + ',run_name="__main__")\n')
            monitor = Monitor(home / 'no-server-queue', home / 'server-work')
            server = ThreadingHTTPServer(('127.0.0.1', 0), handler_for(monitor, b'test', 'unused', self.release_fixture.root))
            server.RequestHandlerClass = handler_for(monitor, b'test', '127.0.0.1:' + str(server.server_port), self.release_fixture.root)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            worker = subprocess.Popen([sys.executable, str(bundle / 'device_agent.py'), '--config', str(config),
                '--work', str(home / 'work'), '--host', '127.0.0.1', '--key', str(key), '--allow-apply', 'run'],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            manager = DeviceManager('phone', 'http://127.0.0.1:' + str(server.server_port), home)
            try:
                deadline = time.monotonic() + 10
                while not manager.probe()['running'] and time.monotonic() < deadline:
                    time.sleep(.1)
                self.assertEqual(manager.probe()['agent_version'], 14)
                manager.ensure_ready()
                report = manager.probe()
                self.assertEqual(report['agent_version'], AGENT_VERSION, report['error'])
                self.assertTrue(report['running'], report)
                self.assertEqual(report['collections']['documents']['trash']['retention_days'], 30)
                self.assertEqual((folder / 'keep.txt').read_text(), 'untouched during update')
                self.assertEqual(Path(manager.state['config']), home / '.config/syncslop-agent/config.json')
                original = Path(manager.state['config']).read_bytes()
                with self.assertRaisesRegex(ValueError, 'separate from Syncslop'):
                    manager.settings({'expected_config': report['config_sha256'],
                        'collections': {'documents': {'root': str(manager.root), 'exclude': []}}})
                self.assertEqual(Path(manager.state['config']).read_bytes(), original)
                self.assertTrue(manager.probe()['running'])
                self.assertFalse((home / 'no-server-queue').exists())
                # Run the installed boot entry itself, without rebooting the host.
                # A stopped worker must stay stopped; desired running must resume
                # from the installed release and its separate config.
                manager.stop()
                boot = home / '.termux/boot/20-syncslop-agent'
                subprocess.run([str(boot)], check=True, timeout=5)
                self.assertFalse(manager.probe()['running'])
                manager.state['desired'] = True
                manager.save()
                boot_process = subprocess.Popen([str(boot)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                try:
                    deadline = time.monotonic() + 10
                    while not manager.probe()['running'] and time.monotonic() < deadline:
                        time.sleep(.1)
                    self.assertTrue(manager.probe()['running'])
                    self.assertEqual(manager.probe()['agent_version'], AGENT_VERSION)
                    self.assertEqual((folder / 'keep.txt').read_text(), 'untouched during update')
                finally:
                    manager.stop()
                    boot_process.wait(timeout=10)
            finally:
                manager.stop()
                worker.wait(timeout=10)
                server.shutdown()
                server.server_close()
                thread.join()

    def test_phone_manager_restarts_worker_and_clears_stale_errors_only_when_healthy(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            folder = home / 'files/documents'
            folder.mkdir(parents=True)
            (folder / 'keep.txt').write_text('untouched')
            config = home / 'config.json'
            config.write_text(json.dumps({'version': 1, 'device': 'phone', 'peer': 'laptop',
                'collections': {'documents': {'root': str(folder), 'mode': 'direct', 'exclude': []}}}))
            key = home / 'test-only-key'
            key.write_text('Not a real SSH key')
            key.chmod(0o600)
            source = Path(__file__).resolve().parents[1]
            bundle = home / 'fixture-agent'
            bundle.mkdir()
            # Disconnect only the external SFTP boundary. Run the real agent,
            # directory checks, watchers, state, signals, and startup handshake.
            (bundle / 'device_agent.py').write_text('AGENT_VERSION = ' + str(AGENT_VERSION) + '\nimport sys,runpy\n'
                + 'sys.path.insert(0,' + repr(str(source)) + ')\n'
                + 'from bridge_client import Client,ClientError\n'
                + 'def disconnected(*args,**kwargs): raise ClientError("Test network is disconnected")\n'
                + 'Client.sftp=disconnected\n'
                + 'runpy.run_path(' + repr(str(source / 'device_agent.py')) + ',run_name="__main__")\n')
            worker = subprocess.Popen([sys.executable, str(bundle / 'device_agent.py'), '--config', str(config),
                '--work', str(home / 'work'), '--host', '127.0.0.1', '--key', str(key),
                '--allow-apply', 'run'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            manager = DeviceManager('phone', 'http://127.0.0.1:9', home)
            try:
                deadline = time.monotonic() + 10
                while not manager.probe()['running'] and time.monotonic() < deadline:
                    time.sleep(.1)
                self.assertTrue(manager.probe()['running'])
                manager.stop()
                worker.wait(timeout=10)
                self.assertFalse(manager.probe()['running'])
                manager.start()
                self.assertTrue(manager.probe()['running'])
                self.assertEqual((folder / 'keep.txt').read_text(), 'untouched')
                self.assertTrue(manager.probe()['collections']['documents']['trash'])
                manager.state.update(boot_ready=16, next_cleanup=time.time() + 3600,
                                     bootstrap_error='earlier migration failed')
                manager.save()
                health = home / 'work/worker-status.json'
                original_health = health.read_bytes()
                invalid_health = json.loads(original_health)
                invalid_health['pid'] += 1
                health.write_text(json.dumps(invalid_health))
                manager.ensure_ready()
                self.assertEqual(manager.state['bootstrap_error'], 'earlier migration failed')
                health.write_bytes(original_health)
                summary = folder.parent / 'trash/.syncslop/documents/status.json'
                original_summary = summary.read_bytes()
                summary.write_text('{}')
                manager.ensure_ready()
                self.assertEqual(manager.state['bootstrap_error'], 'earlier migration failed')
                summary.write_bytes(original_summary)
                manager.ensure_ready()
                self.assertNotIn('bootstrap_error', manager.state)
                self.assertEqual(manager.probe()['error'], '')
                # A new cleanup failure remains visible even with a healthy
                # worker and its previous valid trash summary.
                from local_trash import LocalTrash
                lock = LocalTrash(folder.parent / 'trash', 'documents', folder,
                                  lock_directory=manager.trash_locks('documents')).lock_path
                lock.unlink()
                lock.mkdir()
                manager.state.update(next_cleanup=0, bootstrap_error='earlier migration failed')
                manager.save()
                manager.ensure_ready()
                self.assertRegex(manager.state['bootstrap_error'], r'^Local trash cleanup failed \(IsADirectoryError errno 21 in local_trash.py:[0-9]+\)$')
                self.assertNotIn(str(home), manager.state['bootstrap_error'])
                self.assertEqual((folder / 'keep.txt').read_text(), 'untouched')
            finally:
                manager.stop()
                if worker.poll() is None:
                    worker.terminate()
                    worker.wait(timeout=10)


if __name__ == '__main__':
    unittest.main()
