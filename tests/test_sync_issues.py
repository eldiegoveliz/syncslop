"""Exercise private file directions through real scheduler and HTTP entry points."""
import datetime
import http.client
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest

from automation import DirectoryRecovery
from monitor import Monitor, handler_for
from queue_worker import Queue
from scheduler import Scheduler
from sync_status import read_issues


class SyncIssuesTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.work = self.root / 'work'
        self.queue = Queue(self.root / 'queue', shared_gid=os.getgid())
        self.queue.init()
        self.scheduler = Scheduler(None, self.work, ['documents'])
        self.addCleanup(self.scheduler.close)

    def read(self):
        return read_issues(self.work, self.queue.phone_relay.root)

    def record_directory_failure(self):
        path, child = 'private folder', 'private folder/large file'
        self.scheduler.schedule_paths('documents', [path, child], 0)
        self.scheduler.ignore_large_paths('documents', [child])
        error = DirectoryRecovery(path, [child, path + '/new file'])
        error.sync_plan = {'operations': [{'path': path, 'action': 'quarantine',
                                          'source_device': 'laptop', 'destination_device': 'phone'}]}
        self.scheduler.recover_failure('documents', [path], error)
        return path, child

    def test_directory_keeps_confirmed_direction_while_children_reconcile(self):
        path, child = self.record_directory_failure()
        operation, exclusion = [item for item in self.read()['items'] if item['path'] != path + '/new file']
        self.assertEqual(operation['path'], path)
        self.assertEqual(operation['kind'], 'directory')
        self.assertEqual((operation['source'], operation['destination']), ('laptop', 'phone'))
        self.assertEqual(exclusion['path'], child)
        self.assertNotIn('source', exclusion)
        self.assertTrue(exclusion['policy_excluded'])
        self.scheduler.complete_paths('documents', [path, path + '/new file'])
        self.assertEqual([issue['path'] for issue in self.read()['items']], [child])

    def test_conflict_has_no_direction_while_relay_oversized_has_one(self):
        path = 'two edits'
        self.scheduler.schedule_paths('documents', [path], 0)
        self.scheduler.note_attempts('documents', [path], {'operations': [{'path': path, 'action': 'conflict',
            'source_device': 'laptop', 'destination_device': 'phone'}]}, kind='conflict')
        self.queue.atomic_json(self.queue.incoming / 'phone.relay-offer.json',
                              {'files': [], 'pending': 1, 'bytes': 2000000000, 'oversized': 1,
                               'oversized_files': [['documents', 'video', 2000000000]]})
        self.assertEqual(self.queue.process(), [])
        conflict, video = self.read()['items']
        self.assertEqual(conflict['kind'], 'conflict')
        self.assertNotIn('source', conflict)
        self.assertEqual((video['kind'], video['source'], video['destination']),
                         ('relay_oversized', 'phone', 'laptop'))

    def test_only_authenticated_phone_gets_private_file_operations(self):
        path, _ = self.record_directory_failure()
        monitor = Monitor(self.queue.root, self.work)
        monitor.snapshot = {
            'sampled_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
            'collections': [{'name': 'documents', 'hold': None}],
            'services': [{'name': name, 'state': 'active'} for name in ('syncslop-queue', 'syncslop-scheduler')],
        }
        tokens = {}
        for device in ('phone', 'laptop'):
            monitor.devices.addresses[device] = '127.0.0.1'
            code = monitor.devices.issue(device)['code']
            tokens[device] = monitor.devices.redeem(code, '127.0.0.1')['token']
        server = ThreadingHTTPServer(('127.0.0.1', 0), handler_for(monitor, b'page', 'monitor.test'))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)

        def request(method, route, token=None):
            connection = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=3)
            try:
                headers = {'Host': 'monitor.test', 'Content-Type': 'application/json'}
                if token:
                    headers['Authorization'] = 'Bearer ' + token
                connection.request(method, route, '{}' if method == 'POST' else None, headers=headers)
                response = connection.getresponse()
                return response.status, response.read().decode()
            finally:
                connection.close()

        code, body = request('POST', '/api/sync-status', tokens['phone'])
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body)['issues']['items'][0]['path'], path)
        for method, route, token in [('POST', '/api/sync-status', None),
                                      ('POST', '/api/sync-status', tokens['laptop']),
                                      ('GET', '/api/status', None)]:
            _, body = request(method, route, token)
            self.assertNotIn(path, body)
        monitor.devices.addresses['phone'] = '10.0.0.2'
        self.assertNotEqual(request('POST', '/api/sync-status', tokens['phone'])[0], 200)


if __name__ == '__main__':
    unittest.main()
