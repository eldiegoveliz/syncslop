import hashlib
import json
import sqlite3
from pathlib import Path
import tempfile
import time
import unittest

from automation import Coordinator
from device_agent import Agent
from management import Management, ManagementError
from scheduler import Scheduler
from settings_changes import SettingsChanges
from tests.test_automation import MemoryNetwork, MemoryClient, PumpingTransport


class SettingsChangeTest(unittest.TestCase):
    def allow_test_transport_thread(self, agent):
        # The in-memory transport runs devices in the settings coordinator's
        # thread. Physical devices have separate processes and connections.
        agent.agent_db.close()
        agent.agent_db = sqlite3.connect(agent.work / 'agent.sqlite', check_same_thread=False)
        return agent

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary.name)
        self.network, self.agents = MemoryNetwork(), []
        self.configs = {}
        for device, peer in [('laptop', 'phone'), ('phone', 'laptop')]:
            root = self.base / device / 'documents'
            root.mkdir(parents=True)
            (root / 'keep.txt').write_text('keep original data')
            self.configs[device] = {'root': str(root), 'exclude': []}
            self.agents.append(self.allow_test_transport_thread(Agent(device, peer, 'documents', root,
                self.base / device / 'work', None, MemoryClient(self.network), allow_apply=True, mode='direct')))
        self.transport = PumpingTransport(self.network, self.agents)
        self.coordinator = Coordinator(self.transport, self.base / 'server', 'documents', timeout=3)
        self.coordinator.baseline()
        self.management = Management(self.base / 'controls')
        self.changes = SettingsChanges(self.management, self.base / 'server', self.base / 'no-queue', self.transport)
        for device in ('laptop', 'phone'):
            self.management.accept(device, self.status(device))

    def tearDown(self):
        if self.changes.thread:
            self.changes.thread.join(timeout=10)
            self.assertFalse(self.changes.thread.is_alive())
        for agent in self.agents:
            agent.close()
        self.temporary.cleanup()

    def status(self, device, receipt=None):
        config = self.configs[device]
        return {'version': 1, 'sampled_at': int(time.time()), 'available': True, 'running': True,
            'agent_version': 15, 'config_sha256': hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest(),
            'collections': {'documents': {**config, 'mode': 'direct', 'trash':
                {'root': str(Path(config['root']).parent / 'trash'), 'retention_days': 30, 'entries': 0, 'recovery': 'peer-relay'},
                'disk_free_bytes': 1000000000, 'disk_total_bytes': 2000000000}},
            'last_result': receipt, 'error': ''}

    def apply_pending(self, failing_device=None):
        deadline, completed = time.monotonic() + 8, set()
        while time.monotonic() < deadline:
            for command in list(self.management.commands):
                if command['status'] != 'pending' or command['id'] in completed:
                    continue
                completed.add(command['id'])
                device = command['device']
                receipt = {'id': command['id'], 'ok': device != failing_device, 'error': 'Device refused the folder' if device == failing_device else ''}
                if receipt['ok'] and command['action'] == 'settings':
                    self.assertEqual(command['args']['expected_config'], self.status(device)['config_sha256'])
                    # Pausing precedes any local config change, and the real engine
                    # is reopened with the requested roots/rules before its scans.
                    self.assertIn('documents', json.loads((self.management.root / 'paused-collections.json').read_bytes()))
                    self.configs[device] = command['args']['collections']['documents']
                    index = 0 if device == 'laptop' else 1
                    self.agents[index].close()
                    self.agents[index] = self.allow_test_transport_thread(Agent(device, 'phone' if device == 'laptop' else 'laptop', 'documents',
                        self.configs[device]['root'], self.base / device / 'work', None,
                        MemoryClient(self.network), allow_apply=True, mode='direct', excludes=self.configs[device]['exclude']))
                self.management.accept(device, self.status(device, receipt))
            if self.changes.operation['phase'] in ('completed', 'failed'):
                self.changes.thread.join(timeout=2)
                return
            time.sleep(.05)
        self.fail('Folder change did not finish')

    def request(self, root, exclude=None):
        return self.changes.request('laptop', {'expected_config': self.status('laptop')['config_sha256'],
            'collections': {'documents': {'root': str(root), 'exclude': exclude or []}}}, 'laptop')

    def test_new_empty_root_copies_from_peer_without_deleting_originals(self):
        original = self.agents[0].root
        new = self.base / 'laptop/new-documents'
        new.mkdir()
        self.request(new, ['ignored.txt'])
        self.apply_pending()
        self.assertEqual(self.changes.operation['phase'], 'completed', self.changes.operation['error'])
        self.assertEqual(json.loads((self.management.root / 'paused-collections.json').read_bytes()), [])
        self.assertEqual((original / 'keep.txt').read_text(), 'keep original data')
        self.assertEqual((self.agents[1].root / 'keep.txt').read_text(), 'keep original data')
        report = self.coordinator.cycle(execute=True, confirm='documents')
        self.assertEqual(report['summary']['delete'], 0)
        self.assertEqual((new / 'keep.txt').read_text(), 'keep original data')
        self.assertEqual(self.configs['phone']['exclude'], ['ignored.txt'])

    def test_failed_pair_change_stays_paused_and_restores_original_settings(self):
        old = dict(self.configs['laptop'])
        baseline = self.coordinator.baseline_path.read_bytes()
        new = self.base / 'laptop/new-documents'
        new.mkdir()
        self.request(new)
        self.apply_pending(failing_device='phone')
        self.assertEqual(self.changes.operation['phase'], 'failed')
        self.assertEqual(self.coordinator.baseline_path.read_bytes(), baseline)
        self.assertEqual(json.loads((self.management.root / 'paused-collections.json').read_bytes()), ['documents'])
        self.changes.cancel(self.changes.operation['id'])
        self.apply_pending()
        self.assertEqual(self.changes.operation['phase'], 'completed', self.changes.operation['error'])
        self.assertEqual(self.configs['laptop'], old)
        self.assertEqual(self.coordinator.baseline_path.read_bytes(), baseline)

    def test_noop_and_stale_settings_are_rejected_before_pausing(self):
        with self.assertRaisesRegex(ManagementError, 'no folder changes'):
            self.request(self.agents[0].root)
        with self.assertRaisesRegex(ManagementError, 'Settings changed'):
            self.changes.request('laptop', {'expected_config': 'f' * 64,
                'collections': {'documents': {'root': str(self.agents[0].root), 'exclude': ['new']}}}, 'laptop')
        self.assertFalse((self.management.root / 'paused-collections.json').exists())
        self.assertEqual(self.management.commands, [])


class SchedulerPauseTest(unittest.TestCase):
    def test_pauses_preserve_pending_paths_and_corrupt_marker_stops_cycles(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            controls = root / 'controls'
            controls.mkdir()
            scheduler = Scheduler(object(), root, ['documents', 'downloads'], controls=controls)
            try:
                scheduler.schedule_paths('documents', [{'path': 'old.txt', 'action': 'delete'}], 0)
                scheduler.schedule_paths('downloads', [{'path': 'new.txt', 'action': 'upsert'}], 0)
                marker = controls / 'paused-collections.json'
                marker.write_text('["documents"]')
                self.assertEqual(scheduler.ready(), ['downloads'])
                for _ in range(10):
                    self.assertEqual(scheduler.ready(), ['downloads'])
                marker.write_text('damaged')
                self.assertEqual(scheduler.ready(), [])
                marker.unlink()
                self.assertEqual(scheduler.ready(), ['documents', 'downloads'])
                self.assertEqual(scheduler.db.execute('SELECT count(*) FROM pending_paths').fetchone()[0], 2)
            finally:
                scheduler.close()


if __name__ == '__main__':
    unittest.main()
