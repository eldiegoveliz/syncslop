"""Exercise authenticated first sync with real disposable engine roots and files."""
import hashlib
import datetime
import http.client
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from automation import Coordinator
from device_agent import Agent, AGENT_VERSION
from management import ManagementError
from monitor import Monitor, handler_for
from settings_changes import SettingsChanges
from tests.test_automation import MemoryNetwork, MemoryClient, PumpingTransport


class FirstSyncFixture:
    """Browser checks may reuse this fixture; all state and payloads are temporary."""
    def __init__(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='syncslop-first-sync-')
        self.root = Path(self.temporary.name)
        self.network = MemoryNetwork()
        self.agents = []
        for device, peer in (('laptop', 'phone'), ('phone', 'laptop')):
            folder = self.root / device / 'files'
            folder.mkdir(parents=True)
            (folder / (device + '-only.txt')).write_text('synthetic ' + device + ' content')
            (folder / 'shared.txt').write_text('same on both devices')
            agent = Agent(device, peer, 'documents', folder, self.root / device / 'work',
                          None, MemoryClient(self.network), allow_apply=True, mode='direct')
            agent.agent_db.close()
            agent.agent_db = sqlite3.connect(agent.work / 'agent.sqlite', check_same_thread=False)
            self.agents.append(agent)
        self.monitor = Monitor(self.root / 'no-live-queue', self.root / 'server', report_root=self.root / 'controls',
                               addresses={'laptop': '127.0.0.1', 'phone': '127.0.0.2'})
        self.changes = self.monitor.settings
        self.changes.transport = PumpingTransport(self.network, self.agents)
        for device in ('laptop', 'phone'):
            self.monitor.management.accept(device, self.status(device))
        self.monitor.snapshot = {'sampled_at': datetime.datetime.now(datetime.timezone.utc).isoformat(), 'problems': [],
                                 'queue': {'states': {}, 'ready': []}, 'collections': [], 'services': [],
                                 'resources': None, 'processes': [], 'peers': []}
        self.server = self.server_thread = None

    def status(self, device):
        agent = next(agent for agent in self.agents if agent.device == device)
        config = {'root': str(agent.root), 'exclude': list(agent.excludes)}
        return {'version': 1, 'sampled_at': int(time.time()), 'available': True, 'running': True,
                'agent_version': AGENT_VERSION, 'config_sha256': hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest(),
                'collections': {'documents': {**config, 'mode': 'direct', 'trash':
                    {'root': str(agent.trash.root), 'retention_days': 30, 'entries': 0, 'recovery': 'peer-relay'},
                    'disk_free_bytes': 10**9, 'disk_total_bytes': 2 * 10**9}}, 'last_result': None, 'error': ''}

    def request(self):
        return {'collection': 'documents', 'confirm': 'documents',
                'expected_configs': {device: self.status(device)['config_sha256'] for device in ('laptop', 'phone')}}

    def wait(self):
        if self.changes.thread:
            self.changes.thread.join(timeout=15)
            if self.changes.thread.is_alive():
                raise AssertionError('Disposable first sync did not finish')
        return self.changes.operation

    def serve(self):
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), handler_for(self.monitor, b'', 'unused'))
        self.host = '127.0.0.1:' + str(self.server.server_port)
        self.server.RequestHandlerClass = handler_for(self.monitor, (Path(__file__).resolve().parents[1] / 'monitor.html').read_bytes(), self.host)
        self.server_thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.server_thread.start()
        credential = self.monitor.devices.redeem(self.monitor.devices.issue('laptop')['code'], '127.0.0.1')
        self.ticket = self.monitor.sessions.ticket(credential['token'], '127.0.0.1')['ticket']
        self.cookie, self.owner = self.monitor.sessions.redeem(self.ticket, '127.0.0.1')
        self.ticket = self.monitor.sessions.ticket(credential['token'], '127.0.0.1')['ticket']
        return 'http://' + self.host

    def http(self, value, authenticated=True, **headers):
        client = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=5)
        sent = {'Content-Type': 'application/json', 'Origin': 'http://' + self.host}
        if authenticated:
            sent.update(Cookie='syncslop_session=' + self.cookie, **{'X-Syncslop-CSRF': self.owner['csrf']})
        sent.update(headers)
        try:
            client.request('POST', '/api/initial-sync', json.dumps(value), sent)
            response = client.getresponse()
            return response.status, json.loads(response.read())
        finally:
            client.close()

    def close(self):
        self.wait()
        if self.server:
            self.server.shutdown()
            self.server.server_close()
            self.server_thread.join()
        for agent in self.agents:
            agent.close()
        self.temporary.cleanup()


class InitialSyncTest(unittest.TestCase):
    def setUp(self):
        self.fixture = FirstSyncFixture()
        self.addCleanup(self.fixture.close)

    def test_authenticated_unequal_roots_converge_with_no_initial_deletions(self):
        f = self.fixture
        f.serve()
        status, value = f.http(f.request())
        self.assertEqual(status, 200, value)
        self.assertTrue(value['first_sync'])
        operation = f.wait()
        self.assertEqual(operation['phase'], 'completed', operation['error'])
        for agent in f.agents:
            self.assertEqual((agent.root / 'laptop-only.txt').read_text(), 'synthetic laptop content')
            self.assertEqual((agent.root / 'phone-only.txt').read_text(), 'synthetic phone content')
            self.assertEqual((agent.root / 'shared.txt').read_text(), 'same on both devices')
            self.assertEqual(agent.trash.status()['entries'], 0)
        self.assertEqual(json.loads((f.monitor.management.root / 'paused-collections.json').read_bytes()), [])
        plans = list((f.monitor.work / 'collections/documents/runs').glob('*/plan.json'))
        self.assertTrue(plans)
        self.assertTrue(all(item['action'] != 'quarantine' for path in plans for item in json.loads(path.read_bytes())['operations']))

    def test_existing_baseline_or_held_plan_is_never_reset(self):
        f = self.fixture
        folder = f.monitor.work / 'collections/documents'
        folder.mkdir(parents=True)
        for name in ('baseline.snapshot.json', 'pending-delete'):
            path = folder / name
            path.write_text('preexisting protected state')
            with self.assertRaises(ManagementError):
                f.changes.first_sync(f.request(), 'laptop')
            self.assertEqual(path.read_text(), 'preexisting protected state')
            path.unlink()
        self.assertIsNone(f.changes.operation)

    def test_conflicts_preserve_both_versions_and_retry_after_manual_review(self):
        f = self.fixture
        for agent in f.agents:
            (agent.root / 'conflict.txt').write_text(agent.device + ' original version')
        f.changes.first_sync(f.request(), 'laptop')
        operation = f.wait()
        self.assertEqual(operation['phase'], 'failed')
        self.assertIn('conflicting', operation['error'].lower())
        for agent in f.agents:
            self.assertEqual((agent.root / 'conflict.txt').read_text(), agent.device + ' original version')
        phone = f.agents[1].root
        (phone / 'conflict.txt').rename(phone / 'phone-conflict-preserved.txt')
        f.changes.retry(operation['id'])
        self.assertEqual(f.wait()['phase'], 'completed', f.changes.operation['error'])
        for agent in f.agents:
            self.assertEqual((agent.root / 'conflict.txt').read_text(), 'laptop original version')
            self.assertEqual((agent.root / 'phone-conflict-preserved.txt').read_text(), 'phone original version')

    def test_changes_between_bootstrap_and_transfer_cannot_delete_initial_files(self):
        f = self.fixture
        original = Coordinator._bootstrap_union
        def concurrent_delete(coordinator, confirm=None):
            result = original(coordinator, confirm)
            (f.agents[1].root / 'shared.txt').unlink()
            return result
        with patch.object(Coordinator, '_bootstrap_union', concurrent_delete):
            f.changes.first_sync(f.request(), 'laptop')
            operation = f.wait()
        self.assertEqual(operation['phase'], 'failed')
        self.assertIn('deletions are disabled', operation['error'])
        self.assertEqual((f.agents[0].root / 'shared.txt').read_text(), 'same on both devices')
        self.assertEqual(json.loads((f.monitor.management.root / 'paused-collections.json').read_bytes()), ['documents'])

    def test_session_origin_csrf_confirmation_hashes_freshness_and_pending_commands(self):
        f = self.fixture
        f.serve()
        self.assertEqual(f.http(f.request(), authenticated=False)[0], 401)
        self.assertEqual(f.http(f.request(), Origin='https://other.example')[0], 400)
        self.assertEqual(f.http(f.request(), **{'X-Syncslop-CSRF': 'wrong'})[0], 401)
        self.assertEqual(f.http({**f.request(), 'confirm': 'wrong'})[0], 400)
        self.assertEqual(f.http({**f.request(), 'expected_configs': {'laptop': '0' * 64, 'phone': '0' * 64}})[0], 400)
        f.monitor.management.devices['phone']['received_at'] -= 181
        self.assertEqual(f.http(f.request())[0], 400)
        f.monitor.management.accept('phone', f.status('phone'))
        f.monitor.management.enqueue('phone', 'restart', {}, 'laptop')
        self.assertEqual(f.http(f.request())[0], 400)
        self.assertIsNone(f.changes.operation)

    def test_guard_rechecks_baseline_after_request_before_async_work(self):
        f = self.fixture
        with patch.object(f.changes, 'start'):
            f.changes.first_sync(f.request(), 'laptop')
        path = f.monitor.work / 'collections/documents/baseline.snapshot.json'
        path.write_text('created by a separate operator before async work')
        f.changes.run()
        self.assertEqual(f.changes.operation['phase'], 'failed')
        self.assertEqual(path.read_text(), 'created by a separate operator before async work')


if __name__ == '__main__':
    unittest.main()
