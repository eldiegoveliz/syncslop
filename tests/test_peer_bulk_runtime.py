"""Disposable real-filesystem and HTTP regressions for bulk first discovery."""
from contextlib import contextmanager
import json
import threading
import time
import unittest
from unittest.mock import patch
import urllib.request
import uuid

from peer_app import PeerApplication
from peer_engine import PeerEngine
from peer_store import PeerError
from peer_transport import PeerClient
from tools.verify_peer_lifecycle import laboratory


@contextmanager
def gated_read(engine, relative):
    """Delay a real source read while allowing other runtime work to run."""
    secure = engine.collections['shared']['secure']
    original = secure.open_read
    entered, release = threading.Event(), threading.Event()

    class Reader:
        def __init__(self, stream):
            self.stream = stream

        def fileno(self):
            return self.stream.fileno()

        def read(self, size=-1):
            entered.set()
            if not release.wait(10):
                raise RuntimeError('Fixture read was not released')
            return self.stream.read(size)

    @contextmanager
    def open_read(path):
        with original(path) as stream:
            yield Reader(stream) if path == relative else stream

    with patch.object(secure, 'open_read', side_effect=open_read):
        try:
            yield entered, release
        finally:
            release.set()


def eventually(predicate, timeout=3):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.02)
    raise AssertionError('Runtime did not make progress before its deadline')


class BulkRuntimeTests(unittest.TestCase):
    def test_capture_budget_failure_keeps_the_exact_discovery_entry_pending(self):
        with laboratory(budget=4) as lab:
            for index in range(3):
                lab.write('a', 'photo-%s.jpg' % index, bytes([index]) * 4)
            engine = lab.engines['a']
            with self.assertRaisesRegex(PeerError, 'budget'):
                engine.scan_once(max_entries=3)
            status = engine.status()
            self.assertEqual(status['progress']['shared']['phase'], 'blocked')
            self.assertEqual(status['progress']['shared']['blocked_count'], 1)
            self.assertIn('budget', status['local_errors']['scan:shared'])
            failed = set(lab.file('a', '').iterdir()) - {
                lab.file('a', row[0]) for row in engine.store.db.execute('SELECT path FROM installed')}
            self.assertEqual(len(failed), 2)
            engine.store.storage_budget_bytes = 12
            while engine.progress['shared']['phase'] != 'idle':
                engine.scan_once(max_entries=1)
            self.assertEqual(engine.store.db.execute('SELECT count(*) FROM installed').fetchone()[0], 3)
            self.assertEqual(engine.progress['shared']['scanned'], 3)
            for index in range(3):
                head = engine.store.heads('shared', 'photo-%s.jpg' % index)[0]
                self.assertEqual(engine.store.object_path(head['digest']).read_bytes(), bytes([index]) * 4)
            self.assertFalse(engine.status()['local_errors'])

    def test_resume_before_first_scan_still_discovers_existing_data(self):
        with laboratory() as lab:
            engine = lab.engines['a']
            lab.write('a', 'existing.jpg', b'initial unobserved image')
            engine.set_paused('shared', True)
            engine.set_paused('shared', False)
            engine.scan_once(max_entries=1)
            self.assertTrue(engine.store.heads('shared', 'existing.jpg'))

    def test_source_capture_allows_status_pause_and_authenticated_http(self):
        with laboratory() as lab:
            engine = lab.engines['a']
            payload = b'generated photo bytes' * 100000
            lab.write('a', 'large.jpg', payload)
            lab.start('a')
            lab.engines['b'].store.peers['a']['timeout'] = 1
            errors = []

            def scan():
                try:
                    engine.scan_once(max_entries=1)
                except Exception as error:
                    errors.append(error)

            with gated_read(engine, 'large.jpg') as (entered, release):
                thread = threading.Thread(target=scan)
                thread.start()
                try:
                    self.assertTrue(entered.wait(3))
                    before = time.monotonic()
                    hello = PeerClient(lab.engines['b'], 'a').request('GET', '/v1/hello')
                    self.assertEqual(hello['device_id'], 'a')
                    self.assertEqual(engine.status()['progress']['shared']['scanned'], 0)
                    engine.set_paused('shared', True)
                    self.assertLess(time.monotonic() - before, 1)
                finally:
                    release.set()
                    thread.join(5)
            self.assertFalse(thread.is_alive())
            self.assertFalse(errors)
            head = engine.store.heads('shared', 'large.jpg')[0]
            self.assertEqual(engine.store.object_path(head['digest']).read_bytes(), payload)
            self.assertEqual(engine.progress['shared']['phase'], 'paused')

    def test_incoming_version_during_first_capture_preserves_both_existing_images(self):
        with laboratory() as lab:
            local = b'preexisting receiver image' * 100000
            remote = b'independent sender image' * 100000
            lab.write('a', 'photo.jpg', remote)
            lab.scan('a')
            lab.write('b', 'photo.jpg', local)
            receiver = lab.engines['b']
            lab.start('b')
            lab.engines['a'].store.peers['b']['timeout'] = 1
            failures = []

            def scan():
                try:
                    receiver.scan_once(max_entries=1)
                except Exception as error:
                    failures.append(error)

            with gated_read(receiver, 'photo.jpg') as (entered, release):
                thread = threading.Thread(target=scan)
                thread.start()
                try:
                    self.assertTrue(entered.wait(3))
                    result = lab.engines['a'].sync_once('b')
                    self.assertFalse(result.get('error'), result)
                    self.assertEqual(lab.file('b', 'photo.jpg').read_bytes(), local)
                    self.assertIsNone(receiver.store.installed('shared', 'photo.jpg'))
                finally:
                    release.set()
                    thread.join(5)
            self.assertFalse(failures)
            receiver.apply_pending()
            heads = receiver.store.heads('shared', 'photo.jpg')
            self.assertEqual(len(heads), 2)
            self.assertEqual({receiver.store.object_path(head['digest']).read_bytes() for head in heads}, {local, remote})
            self.assertEqual(lab.file('b', 'photo.jpg').read_bytes(), local)
            self.assertEqual(receiver.status()['conflict_count'], 1)

    def test_blocked_collection_does_not_starve_other_collection_discovery(self):
        with laboratory() as lab:
            lab.engines['a'].close()
            other_root = lab.root / 'a' / 'notes'
            other_root.mkdir()
            config = {**lab.configs['a'], 'storage_budget_bytes': 4,
                'collections': lab.configs['a']['collections'] + [{'id': 'notes', 'root': str(other_root)}]}
            engine = lab.engines['a'] = PeerEngine(config)
            lab.write('a', 'too-large.jpg', b'12345')
            (other_root / 'note').write_bytes(b'1234')
            for _ in range(2):
                engine.process_events(scan=False)
                try:
                    engine.scan_once(max_entries=64)
                except PeerError:
                    pass
            self.assertTrue(engine.store.heads('notes', 'note'))
            self.assertEqual(engine.progress['shared']['phase'], 'blocked')
            self.assertEqual((other_root / 'note').read_bytes(), b'1234')

    def test_pause_after_receiver_staging_keeps_bytes_pending_until_resume(self):
        with laboratory() as lab:
            payload = b'durable staged image' * 100000
            lab.write('a', 'staged.jpg', payload)
            lab.scan('a')
            receiver = lab.engines['b']

            def pause(boundary):
                if boundary == 'apply_staged':
                    receiver.set_paused('shared', True)

            receiver.store.fault_hook = pause
            lab.start('b')
            result = lab.engines['a'].sync_once('b')
            self.assertFalse(result.get('error'), result)
            self.assertFalse(lab.file('b', 'staged.jpg').exists())
            self.assertEqual(receiver.status()['pending_apply'], 1)
            receiver.store.fault_hook = None
            receiver.set_paused('shared', False)
            receiver.apply_pending()
            self.assertEqual(lab.file('b', 'staged.jpg').read_bytes(), payload)

    def test_daemon_controls_finish_during_capture_and_resume_pending_bytes(self):
        with laboratory() as lab:
            lab.engines['a'].close()
            config = {**lab.configs['a'], 'peer_port': 0, 'dashboard_port': 0, 'sync_interval': 0.2}
            config_file = lab.root / 'a' / 'private' / 'app.json'
            config_file.write_text(json.dumps(config))
            app = PeerApplication(config_file)
            lab.engines['a'] = app.engine
            payload = b'unfinished capture must remain discoverable' * 100000
            lab.write('a', 'large.jpg', payload)
            failures = []
            published_pauses = []
            journal_call = app.journal.call

            def observe_completion(method, *args):
                if method == 'finish' and args[1] == 'done' and args[2].get('paused'):
                    published_pauses.append(app.status()['paused']['shared'])
                return journal_call(method, *args)

            app.journal.call = observe_completion

            def run():
                try:
                    app.run()
                except Exception as error:
                    failures.append(error)

            def request(path, value=None):
                data = json.dumps(value).encode() if value is not None else None
                request = urllib.request.Request(app.dashboard_url.rstrip('/') + path, data,
                    {'X-Syncslop-Control': app.control, 'Origin': app.dashboard_url.rstrip('/'),
                     'Content-Type': 'application/json'})
                with urllib.request.urlopen(request, timeout=1) as response:
                    return json.load(response)

            with gated_read(app.engine, 'large.jpg') as (entered, release):
                thread = threading.Thread(target=run)
                thread.start()
                try:
                    self.assertTrue(entered.wait(3))
                    self.assertTrue(request('/api/health')['engine_ready'])
                    identity = uuid.uuid4().hex
                    request('/api/actions', {'id': identity, 'action': 'sync.pause', 'args': {}})
                    job = eventually(lambda: (value if (value := request('/api/jobs/' + identity))['state'] == 'done' else None), timeout=1)
                    self.assertTrue(job['result']['paused'])
                    self.assertEqual(published_pauses, [True])
                    self.assertTrue(request('/api/status')['paused']['shared'])
                    release.set()
                    eventually(lambda: app.local_work is None or app.local_work.done())
                    app.execute('sync.resume', {})
                    eventually(lambda: bool(app.engine.store.heads('shared', 'large.jpg')))
                    head = app.engine.store.heads('shared', 'large.jpg')[0]
                    self.assertEqual(app.engine.store.object_path(head['digest']).read_bytes(), payload)
                finally:
                    release.set()
                    app.stop.set()
                    thread.join(8)
            self.assertFalse(thread.is_alive())
            self.assertFalse(failures)

    def test_discovery_quota_error_does_not_stop_daemon_outbound_transfer(self):
        with laboratory() as lab:
            lab.start('b')
            lab.engines['a'].close()
            config = {**lab.configs['a'], 'peer_port': 0, 'dashboard_port': 0,
                'sync_interval': 0.2, 'storage_budget_bytes': 4}
            config_file = lab.root / 'a' / 'private' / 'app.json'
            config_file.write_text(json.dumps(config))
            app = PeerApplication(config_file)
            lab.engines['a'] = app.engine
            for index in range(3):
                lab.write('a', 'photo-%s.jpg' % index, bytes([index]) * 4)
            failures = []

            def run():
                try:
                    app.run()
                except Exception as error:
                    failures.append(error)

            thread = threading.Thread(target=run)
            thread.start()
            try:
                # Directory enumeration order varies by filesystem. Any one
                # image fits the quota and must arrive while the rest wait.
                expected = {lab.file('b', f'photo-{i}.jpg'): bytes([i]) * 4 for i in range(3)}
                first = eventually(lambda: next((path for path in expected if path.exists()), None))
                self.assertEqual(first.read_bytes(), expected[first])
                status = eventually(lambda: (value if (value := app.status()).get('local_errors') else None))
                self.assertEqual(status['progress']['shared']['phase'], 'blocked')
                self.assertEqual(status['progress']['shared']['scanned'], 1)
                self.assertIn('budget', status['local_errors']['scan:shared'])
                app.engine.store.storage_budget_bytes = 12
                eventually(lambda: all(path.exists() for path in expected), timeout=5)
                for path, payload in expected.items():
                    self.assertEqual(path.read_bytes(), payload)
                eventually(lambda: app.engine.progress['shared']['phase'] == 'idle')
            finally:
                app.stop.set()
                thread.join(8)
            self.assertFalse(thread.is_alive())
            self.assertFalse(failures)


if __name__ == '__main__':
    unittest.main()
