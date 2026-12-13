"""Disposable HTTP and engine fixtures for paired-device deletion review."""
import copy
import http.client
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import tempfile
import threading
import unittest
from unittest.mock import patch

from automation import AutomationError, Coordinator, atomic_json, value_digest
from device_agent import Agent
from monitor import Monitor, handler_for
from tests.test_automation import MemoryClient, MemoryNetwork, PumpingTransport


class DeviceDeletionsTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='deletion-api-fixture-')
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.monitor = Monitor(self.root / 'no-queue', self.root / 'server')
        self.monitor.devices.addresses = {'laptop': '127.0.0.1', 'phone': '127.0.0.2'}
        self.tokens = {device: self.monitor.devices.redeem(
            self.monitor.devices.issue(device)['code'], address)['token']
            for device, address in self.monitor.devices.addresses.items()}
        self.network, self.agents = MemoryNetwork(), []
        for device, peer in (('laptop', 'phone'), ('phone', 'laptop')):
            folder = self.root / device / 'documents'
            folder.mkdir(parents=True)
            (folder / 'old ü.txt').write_text('recover this exact content')
            (folder / 'keep.txt').write_text('keep')
            agent = Agent(device, peer, 'documents', folder, self.root / device / 'work',
                          None, MemoryClient(self.network), allow_apply=True, mode='direct')
            self.agents.append(agent)
            self.addCleanup(agent.close)
        self.coordinator = Coordinator(PumpingTransport(self.network, self.agents),
            self.monitor.work, 'documents', timeout=3, max_delete_percent=1)
        self.coordinator.baseline()
        (self.agents[0].root / 'old ü.txt').unlink()
        held = self.coordinator.cycle(execute=True, confirm='documents')
        self.assertEqual(held['status'], 'approval-required')
        self.context = self.coordinator.load_pending_deletion()['context']
        self.approval = {'collection': 'documents', 'plan_id': self.context['plan_id'],
            'plan_sha256': self.context['plan_sha256'], 'confirm': self.context['plan_id']}
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), handler_for(self.monitor, b'', 'unused'))
        self.host = '127.0.0.1:' + str(self.server.server_port)
        self.server.RequestHandlerClass = handler_for(self.monitor, b'', self.host)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.close_server)

    def close_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)

    def request(self, action, value, device='laptop', token=True, address=None, **extra_headers):
        address = address or self.monitor.devices.addresses[device]
        client = http.client.HTTPConnection(self.host, timeout=3, source_address=(address, 0))
        headers = {'Content-Type': 'application/json'}
        if token:
            headers['Authorization'] = 'Bearer ' + (self.tokens[device] if token is True else token)
        headers.update(extra_headers)
        try:
            client.request('POST', '/api/device/deletions/' + action, json.dumps(value), headers)
            response = client.getresponse()
            body = response.read()
            try:
                result = json.loads(body)
            except ValueError:
                result = body.decode()
            self.assertEqual(response.getheader('Cache-Control'), 'no-store')
            return response.status, result
        finally:
            client.close()

    def test_list_and_paginated_review_are_read_only_and_bound_to_saved_hash(self):
        plan = copy.deepcopy(self.coordinator.load_pending_deletion()['plan'])
        operation = plan['operations'][0]
        plan['operations'] = [{**operation, 'ordinal': index, 'path': f'old/{index:04}.txt'}
                              for index in range(205)]
        plan['summary']['quarantine'] = 205
        context = {**self.context, 'plan_sha256': value_digest(plan)}
        atomic_json(self.coordinator.pending_plan_path, plan)
        atomic_json(self.coordinator.pending_context_path, context)
        (self.monitor.work / 'collections/empty').mkdir()
        (self.monitor.work / 'collections/linked').symlink_to(self.coordinator.collection_work)
        (self.monitor.work / 'collections/invalid.name').mkdir()
        self.assertEqual(self.request('list', {}), (200, {'collections': ['documents']}))
        before = {path.name: path.read_bytes() for path in self.coordinator.pending_delete.iterdir()}
        status, first = self.request('review', {'collection': 'documents', 'offset': 0})
        self.assertEqual(status, 200, first)
        self.assertEqual(set(first), {'collection', 'plan_id', 'plan_sha256', 'deletions',
                                     'total', 'next_offset', 'approved'})
        self.assertEqual(first['plan_sha256'], value_digest(plan))
        self.assertEqual(first['plan_id'], plan['id'])
        self.assertEqual(first['total'], 205)
        self.assertEqual(first['next_offset'], 200)
        self.assertFalse(first['approved'])
        self.assertEqual(len(first['deletions']), 200)
        self.assertEqual(first['deletions'][0], {'path': 'old/0000.txt', 'device': 'phone', 'kind': 'file'})
        status, last = self.request('review', {'collection': 'documents', 'offset': 200}, device='phone')
        self.assertEqual(status, 200, last)
        self.assertEqual(last['plan_sha256'], first['plan_sha256'])
        self.assertEqual(last['next_offset'], None)
        self.assertEqual(len(last['deletions']), 5)
        self.assertEqual(last['deletions'][-1]['path'], 'old/0204.txt')
        self.assertEqual(self.request('review', {'collection': 'documents', 'offset': 205})[1]['deletions'], [])
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.coordinator.pending_delete.iterdir()})
        self.assertFalse(self.coordinator.approval_path.exists())
        self.assertFalse((self.root / 'no-queue').exists())

    def test_each_endpoint_requires_a_current_device_token_at_its_paired_address(self):
        for action, value in (('list', {}), ('review', {'collection': 'documents', 'offset': 0}),
                              ('approve', self.approval)):
            for token, address in ((False, '127.0.0.1'), ('bad', '127.0.0.1'),
                                   (True, '127.0.0.2')):
                with self.subTest(action=action, token=bool(token), address=address):
                    self.assertEqual(self.request(action, value, token=token, address=address)[0], 401)
        old_token = self.tokens['laptop']
        self.monitor.devices.redeem(self.monitor.devices.issue('laptop')['code'], '127.0.0.1')
        self.assertEqual(self.request('list', {}, token=old_token)[0], 401)
        self.assertFalse(self.coordinator.approval_path.exists())

    def test_invalid_requests_and_collection_links_cannot_write_approval(self):
        linked = self.monitor.work / 'collections/linked'
        linked.symlink_to(self.coordinator.collection_work)
        for action, value in (
            ('list', {'extra': 1}),
            ('review', {'collection': 'documents', 'offset': -1}),
            ('review', {'collection': 'documents', 'offset': True}),
            ('review', {'collection': 'documents', 'offset': '0'}),
            ('review', {'collection': 'documents', 'offset': 0, 'extra': 1}),
            ('review', {'collection': '../../outside', 'offset': 0}),
            ('review', {'collection': 'linked', 'offset': 0}),
            ('review', {'collection': None, 'offset': 0}),
            ('approve', {**self.approval, 'collection': 'linked'}),
            ('approve', {**self.approval, 'collection': '../../outside'}),
            ('approve', {**self.approval, 'extra': 1}),
            ('approve', {**self.approval, 'plan_sha256': None}),
        ):
            with self.subTest(action=action, value=value):
                self.assertEqual(self.request(action, value)[0], 400)
        self.assertEqual(self.request('list', {}, Origin='https://unrelated.invalid')[0], 400)
        self.assertFalse(self.coordinator.approval_path.exists())

    def test_approval_requires_exact_id_hash_confirmation_and_is_idempotent_across_devices(self):
        for changes in ({'plan_sha256': 'f' * 64}, {'plan_id': 'a' * 32},
                        {'confirm': 'wrong'}, {'confirm': self.approval['confirm'] + ' '}):
            self.assertEqual(self.request('approve', {**self.approval, **changes})[0], 409)
        self.assertFalse(self.coordinator.approval_path.exists())
        status, result = self.request('approve', self.approval)
        self.assertEqual(status, 200, result)
        self.assertIs(result['approved'], True)
        saved = self.coordinator.approval_path.read_bytes()
        self.assertTrue(json.loads(saved)['require_local_trash'])
        self.assertEqual(self.request('approve', self.approval, device='phone'), (200, result))
        self.assertEqual(saved, self.coordinator.approval_path.read_bytes())
        self.assertTrue(self.request('review', {'collection': 'documents', 'offset': 0})[1]['approved'])
        self.assertTrue((self.agents[1].root / 'old ü.txt').exists())
        self.assertFalse(self.monitor.management.read()['devices'])

    def test_expired_approval_is_not_reported_as_approved_and_can_be_renewed(self):
        self.coordinator.approve_deletions(self.approval['plan_id'], self.approval['confirm'],
            now=1, expected_hash=self.approval['plan_sha256'])
        self.assertFalse(self.request('review', {'collection': 'documents', 'offset': 0})[1]['approved'])
        status, result = self.request('approve', self.approval)
        self.assertEqual(status, 200, result)
        self.assertGreater(result['approved_at'], 1)
        self.assertEqual(result['expires_at'] - result['approved_at'], 86400)

    def test_legacy_approval_is_upgraded_without_extending_its_lifetime(self):
        old = self.coordinator.approve_deletions(self.approval['plan_id'], self.approval['confirm'])
        self.assertNotIn('require_local_trash', json.loads(self.coordinator.approval_path.read_bytes()))
        status, result = self.request('approve', self.approval)
        self.assertEqual(status, 200, result)
        self.assertEqual(result['expires_at'], old['expires_at'])
        self.assertTrue(json.loads(self.coordinator.approval_path.read_bytes())['require_local_trash'])

    def test_folder_changes_and_busy_collections_return_errors_without_approval(self):
        self.monitor.settings.operation = {'phase': 'failed'}
        self.assertEqual(self.request('approve', self.approval)[0], 400)
        self.monitor.settings.operation = None
        with self.coordinator.guard():
            self.assertEqual(self.request('approve', self.approval)[0], 409)
            self.assertEqual(self.request('review', {'collection': 'documents', 'offset': 0})[0], 409)
        self.assertFalse(self.coordinator.approval_path.exists())

    def test_changed_plan_or_invalid_state_is_rejected_before_approval(self):
        plan = self.coordinator.load_pending_deletion()['plan']
        plan['operations'][0]['path'] = 'different.txt'
        atomic_json(self.coordinator.pending_plan_path, plan)
        self.assertEqual(self.request('review', {'collection': 'documents', 'offset': 0})[0], 409)
        self.assertEqual(self.request('approve', self.approval)[0], 409)
        atomic_json(self.coordinator.pending_context_path, {**self.context, 'plan_sha256': value_digest(plan)})
        self.assertEqual(self.request('approve', self.approval)[0], 409)
        self.assertFalse(self.coordinator.approval_path.exists())
        shutil.rmtree(self.coordinator.pending_delete)
        self.assertEqual(self.request('list', {}), (200, {'collections': []}))
        self.assertEqual(self.request('approve', self.approval)[0], 409)

    def test_execution_requires_both_live_trash_capabilities_and_archive_receipts(self):
        self.assertEqual(self.request('approve', self.approval)[0], 200)
        original = self.coordinator.request_both
        for capabilities in ({'laptop': {}, 'phone': {}},
                {'laptop': {'mode': 'direct', 'trash_enabled': True}, 'phone': {}},
                {'laptop': {'mode': 'direct', 'trash_enabled': True}}):
            def without_trash(action, args):
                return capabilities if action == 'ping' else original(action, args)
            with patch.object(self.coordinator, 'request_both', side_effect=without_trash):
                with self.assertRaisesRegex(AutomationError, 'local trash'):
                    self.coordinator.cycle(execute=True, confirm='documents')
            self.assertTrue((self.agents[1].root / 'old ü.txt').exists())
        def missing_receipts(action, args):
            if action == 'archive-plan':
                return {device: {'plan_id': args['plan']['id'], 'archives': []}
                        for device in ('laptop', 'phone')}
            return original(action, args)
        with patch.object(self.coordinator, 'request_both', side_effect=missing_receipts):
            with self.assertRaisesRegex(AutomationError, 'Trash placement was not confirmed'):
                self.coordinator.cycle(execute=True, confirm='documents')
        self.assertTrue((self.agents[1].root / 'old ü.txt').exists())
        result = self.coordinator.cycle(execute=True, confirm='documents')
        self.assertEqual(result['status'], 'converged')
        for agent in self.agents:
            self.assertFalse((agent.root / 'old ü.txt').exists())
            self.assertTrue(any(path.read_text() == 'recover this exact content'
                                for path in agent.trash.root.rglob('old ü.txt') if path.is_file()))
        self.assertEqual(self.request('list', {}), (200, {'collections': []}))

    def test_approved_batch_survives_queue_rotation_and_restart(self):
        from scheduler import Scheduler
        c = self.coordinator
        c.clear_pending_deletion()
        batch = ['keep.txt', 'old ü.txt']
        held = c.cycle(execute=True, confirm='documents', paths=batch)
        self.assertEqual(held['status'], 'approval-required')
        scheduler = Scheduler(c.transport, self.monitor.work, ['documents'])
        scheduler.schedule_paths('documents', batch, 0)
        scheduler.delay('documents', 30)
        scheduler.schedule_paths('documents', ['another.txt'], 0)
        scheduler.close()
        scheduler = Scheduler(c.transport, self.monitor.work, ['documents'])
        self.addCleanup(scheduler.close)
        self.assertEqual(scheduler.next_paths('documents', now=1), [])
        plan_id = held['plan_id']
        self.assertEqual(self.request('approve', dict(self.approval, plan_id=plan_id,
            confirm=plan_id, plan_sha256=held['plan_sha256']))[0], 200)
        paths = scheduler.next_paths('documents', now=10**10)
        self.assertEqual(paths, batch)
        self.assertEqual(c.cycle(execute=True, confirm='documents', paths=paths)['status'], 'converged')
        scheduler.complete_paths('documents', paths)
        self.assertEqual(scheduler.next_paths('documents', now=10**10), ['another.txt'])

    def test_legacy_review_rechecks_operation_paths_and_keeps_unrelated_work(self):
        from scheduler import Scheduler
        c = self.coordinator
        legacy = dict(self.context)
        del legacy['requested_paths']
        atomic_json(c.pending_context_path, legacy)
        scheduler = Scheduler(c.transport, self.monitor.work, ['documents'])
        self.addCleanup(scheduler.close)
        scheduler.schedule_paths('documents', ['another.txt', 'old ü.txt'], 0)
        self.assertEqual(self.request('approve', self.approval)[0], 200)
        paths = scheduler.next_paths('documents')
        self.assertEqual(paths, ['old ü.txt'])
        self.assertEqual(c.cycle(execute=True, confirm='documents', paths=paths)['status'], 'converged')
        scheduler.complete_paths('documents', paths)
        self.assertEqual(scheduler.next_paths('documents'), ['another.txt'])

    def test_snapshot_change_after_approval_requires_fresh_review(self):
        self.assertEqual(self.request('approve', self.approval)[0], 200)
        (self.agents[1].root / 'old ü.txt').write_text('new version must survive')
        self.assertEqual(self.coordinator.cycle(execute=True, confirm='documents')['status'], 'approval-stale')
        self.assertEqual((self.agents[1].root / 'old ü.txt').read_text(), 'new version must survive')


if __name__ == '__main__':
    unittest.main()
