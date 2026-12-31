import http.client
import json
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer

from monitor import Monitor, collection_status, handler_for, pending_deletions, queue_status
from queue_worker import Queue
from scheduler import Scheduler


class MonitorTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.queue = Queue(self.root / 'queue', shared_gid=os.getgid())
        self.queue.init()
        self.work = self.root / 'work'
        self.work.mkdir()
        scheduler = Scheduler(object(), self.work, ['documents'])
        scheduler.schedule_paths('documents', [{'path': 'old.txt', 'action': 'delete'}], 1)
        scheduler.close()
        pending = self.work / 'collections/documents/pending-delete'
        pending.mkdir(parents=True)
        (pending / 'context.json').write_text(json.dumps({
            'plan_id': 'a' * 32, 'created_at': 100, 'guard': {'delete_entries': 1},
        }))
        (pending / 'plan.json').write_text(json.dumps({
            'id': 'a' * 32, 'operations': [{'path': 'old.txt', 'action': 'quarantine',
                                         'destination_device': 'phone', 'destination_kind': 'file'}],
        }))

    def tearDown(self):
        self.temporary.cleanup()

    def test_status_reads_leave_queue_indexes_and_pending_work_unchanged(self):
        indexes = list(self.queue.outgoing.glob('*/index.json'))
        before = [(path.read_bytes(), path.stat().st_ino, path.stat().st_mtime_ns) for path in indexes]
        for _ in range(10):
            self.assertEqual(queue_status(self.queue.root)['states'], {})
            status = collection_status(self.work)
            self.assertEqual(status[0]['pending'], {'delete': 1})
            self.assertFalse(status[0]['hold']['approval_present'])
        self.assertEqual(before, [(path.read_bytes(), path.stat().st_ino,
                                   path.stat().st_mtime_ns) for path in indexes])
        with closing(sqlite3.connect(self.work / 'scheduler.sqlite')) as db, db:
            self.assertEqual(db.execute('SELECT count(*) FROM pending_paths').fetchone()[0], 1)

    def test_deletion_review_does_not_approve_the_plan_or_allow_traversal(self):
        value = pending_deletions(self.work, 'documents')
        self.assertEqual(value['deletions'][0]['path'], 'old.txt')
        self.assertFalse((self.work / 'collections/documents/pending-delete/approval.json').exists())
        with self.assertRaises(ValueError):
            pending_deletions(self.work, '../../etc')

    def test_http_serves_cache_and_rejects_other_hosts_and_writes(self):
        monitor = Monitor(self.queue.root, self.work)
        monitor.snapshot = {'sampled_at': '2026-10-08T00:00:00+00:00', 'marker': 'cached'}
        server = ThreadingHTTPServer(('127.0.0.1', 0), handler_for(monitor, b'<html>test</html>', 'monitor.test'))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            for method, path, host, status in (
                ('GET', '/api/health', 'monitor.test', 200),
                ('GET', '/api/status', 'monitor.test', 401),
                ('GET', '/api/deletions?collection=documents', 'monitor.test', 401),
                ('GET', '/api/status', 'attacker.test', 421),
                ('GET', '/../../etc/passwd', 'monitor.test', 404),
                ('POST', '/api/status', 'monitor.test', 400),
            ):
                with self.subTest(method=method, path=path, host=host):
                    client = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=2)
                    client.request(method, path, headers={'Host': host})
                    response = client.getresponse()
                    body = response.read()
                    self.assertEqual(response.status, status)
                    if status == 200:
                        self.assertEqual(json.loads(body), {'ok': True})
                        self.assertEqual(response.getheader('Cache-Control'), 'no-store')
                        self.assertIsNone(response.getheader('Access-Control-Allow-Origin'))
                    client.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


if __name__ == '__main__':
    unittest.main()
