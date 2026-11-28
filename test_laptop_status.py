"""Laptop status and notification checks; never contact the desktop notifier."""
import contextlib
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import reporter
from device_manager import FILES


def sample(state='up_to_date', now=1000, **changes):
    value = {'version': 1, 'state': state, 'title': '/private/title', 'detail': '/private/detail',
             'sampled_at': now, 'last_success_at': now - 100,
             'pending_checks': 0, 'retrying_paths': 0,
             'collections': [{'name': '/private/collection', 'state': state,
                              'pending_checks': 0, 'retrying_paths': 0,
                              'last_success_at': now - 100, 'last_error': '/private/error'}],
             'devices': {'phone': {'online': True}, 'laptop': {'online': True}}}
    value.update(changes)
    return value


class StatusTest(unittest.TestCase):
    def client(self, exchange):
        return reporter.SyncStatusClient({}, exchange=exchange, wall_clock=lambda: 1000)

    def test_all_states_and_no_server_prose_in_display(self):
        for state in reporter.SYNC_STATES:
            with self.subTest(state=state):
                value = self.client(lambda request: sample(state)).tick()
                self.assertEqual(value['state'], state)
                self.assertNotIn('/private', ' '.join(reporter.sync_status_text(value)))

    def test_disconnect_and_bad_reply_immediately_drop_prior_success(self):
        for failure in (OSError('private failure'), http.client.IncompleteRead(b'partial'),
                        http.client.BadStatusLine('private reply'), ValueError('malformed JSON'),
                        None, [], {'version': 2}):
            with self.subTest(failure=failure):
                exchange = mock.Mock(side_effect=[sample(), failure])
                client = self.client(exchange)
                self.assertEqual(client.tick()['state'], 'up_to_date')
                self.assertEqual(client.tick(), reporter.unavailable_sync_status())
                self.assertEqual(exchange.call_args_list, [mock.call({}), mock.call({})])

    def test_stale_sample_future_clock_and_malformed_contract_are_unknown(self):
        invalid = [sample(now=909), sample(now=1031), sample(sampled_at=float('nan')),
                   sample(sampled_at=float('inf')), sample(sampled_at=True), sample(version=True),
                   sample(sampled_at=10 ** 400), sample(pending_checks=-1), sample(retrying_paths=True),
                   sample(last_success_at=float('nan')), sample(state='new-state'), sample(state=[]),
                   sample(devices={'phone': {'online': 'yes'}, 'laptop': {'online': True}}),
                   sample(collections=[None]), sample(collections=[{'state': 'up_to_date'}]),
                   sample(title=None)]
        for value in invalid:
            with self.subTest(value=repr(value)[:120]):
                self.assertEqual(self.client(lambda request: value).tick()['state'], 'unknown')
        self.assertEqual(self.client(lambda request: sample(now=910)).tick()['state'], 'up_to_date')

    def test_success_is_not_cached_when_timestamp_stops_advancing(self):
        clock = mock.Mock(return_value=1000)
        client = reporter.SyncStatusClient({}, exchange=lambda request: sample(), wall_clock=clock)
        self.assertEqual(client.tick()['state'], 'up_to_date')
        clock.return_value = 1091
        self.assertEqual(client.tick(), reporter.unavailable_sync_status())
        clock.return_value = 1000
        self.assertEqual(client.tick()['state'], 'up_to_date')

    def test_offline_device_and_inconsistent_completion_cannot_claim_success(self):
        for device in ('phone', 'laptop'):
            value = sample()
            value['devices'][device]['online'] = False
            self.assertEqual(self.client(lambda request: value).tick()['state'], 'waiting')
            self.assertEqual(value['state'], 'up_to_date')
        values = [sample(pending_checks=1), sample(retrying_paths=1), sample()]
        values[-1]['collections'][0]['state'] = 'attention'
        for value in values:
            self.assertEqual(self.client(lambda request: value).tick()['state'], 'unknown')

    def test_cli_is_live_readable_and_never_constructs_notifier(self):
        with tempfile.TemporaryDirectory() as temporary:
            config = Path(temporary) / 'config.json'
            config.write_text(json.dumps({'server': 'http://test', 'token': 'secret'}))
            with mock.patch.object(reporter, 'post', return_value=sample(now=int(time.time()))) as post, \
                    mock.patch.object(reporter, 'DesktopNotifier') as notifier, \
                    mock.patch.object(sys, 'argv', ['reporter.py', '--status', '--config', str(config)]), \
                    contextlib.redirect_stdout(io.StringIO()) as output:
                reporter.main()
                self.assertIn('Sync up to date', output.getvalue())
                self.assertIn('historical', output.getvalue())
                self.assertNotIn('/private', output.getvalue())
                post.assert_called_once_with('http://test', '/api/sync-status', {}, 'secret')
                notifier.assert_not_called()
            with mock.patch.object(reporter, 'post', side_effect=OSError('secret /private/path')), \
                    contextlib.redirect_stdout(io.StringIO()) as output:
                reporter.print_sync_status(config)
                self.assertIn('Sync status unavailable', output.getvalue())
                self.assertNotIn('up to date', output.getvalue())
                self.assertNotIn('secret', output.getvalue())
            for invalid in ('invalid json', '[]', '{"server":null}', '{}'):
                config.write_text(invalid)
                with contextlib.redirect_stdout(io.StringIO()) as output:
                    reporter.print_sync_status(config)
                    self.assertIn('Sync status unavailable', output.getvalue())


class NotificationTest(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.desktop = mock.Mock()
        self.desktop.send.return_value = True
        self.policy = reporter.SyncNotifications(self.desktop, clock=lambda: self.now)

    def tick(self, now, state, **changes):
        self.now = now
        self.policy.update(sample(state, **changes))

    def test_idle_startup_and_repeated_success_are_silent(self):
        for now in range(0, 600, 30):
            self.tick(now, 'up_to_date')
        self.desktop.send.assert_not_called()

    def test_progress_is_low_and_completion_once(self):
        for now in range(0, 180, 30):
            self.tick(now, 'syncing', pending_checks=10 - now // 30)
        self.assertEqual(self.desktop.send.call_count, 3)
        self.assertTrue(all(call.args[2] == 'low' for call in self.desktop.send.call_args_list))
        self.assertIn('Pending checks: 6', self.desktop.send.call_args.args[1])
        self.tick(180, 'up_to_date')
        self.assertEqual(self.desktop.send.call_args.args[::2], ('Sync complete', 'normal'))
        self.tick(210, 'up_to_date')
        self.tick(240, 'up_to_date')
        self.assertEqual(self.desktop.send.call_count, 4)

    def test_attention_recovery_and_completion_are_coalesced(self):
        self.tick(0, 'attention')
        self.tick(30, 'attention')
        self.tick(60, 'syncing')
        self.tick(90, 'up_to_date')
        self.tick(120, 'up_to_date')
        self.assertEqual([call.args[0] for call in self.desktop.send.call_args_list],
                         ['Sync needs attention', 'Sync in progress', 'Sync complete'])
        self.assertEqual([call.args[2] for call in self.desktop.send.call_args_list], ['normal', 'low', 'normal'])

    def test_disconnect_replaces_progress_and_recovers_without_claiming_completion(self):
        self.tick(0, 'syncing')
        self.tick(30, 'unknown')
        self.tick(60, 'unknown')
        self.assertEqual(self.desktop.send.call_args.args[0], 'Sync status unavailable')
        self.tick(120, 'syncing')
        self.assertEqual(self.desktop.send.call_args.args[0], 'Sync resumed')
        self.tick(180, 'up_to_date')
        self.tick(240, 'up_to_date')
        self.assertEqual(self.desktop.send.call_args.args[0], 'Sync complete')

    def test_flapping_counts_errors_and_failed_tools_cannot_flood(self):
        for available in (True, False):
            self.setUp()
            self.desktop.send.return_value = available
            for now in range(0, 600, 5):
                self.tick(now, ['attention', 'syncing', 'retrying', 'unknown', 'up_to_date'][now // 5 % 5])
            self.assertLessEqual(self.desktop.send.call_count, 10)
            self.assertLessEqual(sum(call.args[2] == 'normal' for call in self.desktop.send.call_args_list), 5)
            self.assertTrue(all('/private' not in ' '.join(call.args) for call in self.desktop.send.call_args_list))

    def test_native_arguments_replace_slot_preserve_environment_and_expire(self):
        env = {'DISPLAY': ':7', 'WAYLAND_DISPLAY': 'wayland-9',
               'DBUS_SESSION_BUS_ADDRESS': 'unix:path=/existing/bus'}
        with mock.patch.dict(os.environ, env), mock.patch.object(reporter.shutil, 'which', return_value='/usr/bin/notify-send'), \
                mock.patch.object(reporter.subprocess, 'run', return_value=mock.Mock(stdout='42\n')) as execute:
            notifier = reporter.DesktopNotifier()
            self.assertTrue(notifier.send('Sync in progress', 'Pending checks: 2', 'low', progress=True))
            self.assertTrue(notifier.send('Sync complete', 'Done', 'normal'))
            first, second = execute.call_args_list
            self.assertIn('--expire-time=65000', first.args[0])
            self.assertIn('--expire-time=10000', second.args[0])
            self.assertIn('--replace-id=42', second.args[0])
            self.assertEqual(second.args[0][-3:], ['--', 'Sync complete', 'Done'])
            self.assertNotIn('shell', second.kwargs)
            self.assertEqual(second.kwargs['timeout'], 3)
            for key, value in env.items():
                self.assertEqual(second.kwargs['env'][key], value)
            self.assertTrue(notifier.send('Sync up to date', 'Done', 'low'))
            self.assertIn('--expire-time=10000', execute.call_args.args[0])

    def test_unavailable_old_or_failing_notification_tools_are_optional(self):
        with mock.patch.object(reporter.shutil, 'which', return_value=None), \
                mock.patch.object(reporter.subprocess, 'run') as execute:
            self.assertFalse(reporter.DesktopNotifier().send('title', 'detail', 'low'))
            execute.assert_not_called()
        for failure in (OSError('missing bus'), subprocess.TimeoutExpired('notify-send', 3),
                        subprocess.CalledProcessError(1, 'notify-send')):
            with mock.patch.object(reporter.shutil, 'which', return_value='notify-send'), \
                    mock.patch.object(reporter.subprocess, 'run', side_effect=failure):
                self.assertFalse(reporter.DesktopNotifier().send('title', 'detail', 'low'))
        with mock.patch.object(reporter.shutil, 'which', return_value='notify-send'), \
                mock.patch.object(reporter.subprocess, 'run', return_value=mock.Mock(stdout='bad id')):
            self.assertFalse(reporter.DesktopNotifier().send('title', 'detail', 'low'))

    def test_user_service_discovers_session_bus_and_keeps_clipboard_behavior(self):
        with tempfile.TemporaryDirectory() as temporary, socket.socket(socket.AF_UNIX) as bus, \
                socket.socket(socket.AF_UNIX) as wayland:
            bus.bind(str(Path(temporary) / 'bus'))
            wayland.bind(str(Path(temporary) / 'wayland-0'))
            with mock.patch.dict(os.environ, {'XDG_RUNTIME_DIR': temporary}, clear=True), \
                    mock.patch.object(reporter.shutil, 'which', return_value='/fake/clipboard'):
                env = reporter.desktop_environment()
                self.assertEqual(env['DBUS_SESSION_BUS_ADDRESS'], 'unix:path=' + temporary + '/bus')
                self.assertEqual(env['WAYLAND_DISPLAY'], 'wayland-0')
                clipboard = reporter.DesktopClipboard()
                self.assertEqual(clipboard.read_command[0], 'wl-paste')
                self.assertEqual(clipboard.write_command[0], 'wl-copy')


class WorkerTest(unittest.TestCase):
    def test_worker_polls_every_30_seconds_including_failure_and_config_changes(self):
        with tempfile.TemporaryDirectory() as temporary:
            config = Path(temporary) / 'config.json'
            config.write_text(json.dumps({'server': 'http://test', 'token': 'one'}))
            now = [0]
            waits = []
            stop = mock.Mock()
            stop.is_set.side_effect = lambda: len(waits) >= 3

            def wait(seconds):
                waits.append(seconds)
                now[0] += seconds
                config.write_text(json.dumps({'server': 'http://test', 'token': 'two'}))

            def exchange(*args):
                now[0] += 5  # Network time is included in the polling interval.
                if len(waits) == 1:
                    raise OSError('disconnected')
                return sample(now=time.time())

            stop.wait.side_effect = wait
            with mock.patch.object(reporter.time, 'monotonic', side_effect=lambda: now[0]), \
                    mock.patch.object(reporter, 'post', side_effect=exchange) as post, \
                    mock.patch.object(reporter, 'DesktopNotifier') as desktop, \
                    contextlib.redirect_stdout(io.StringIO()) as output:
                reporter.sync_status_worker(config, stop)
            self.assertEqual(waits, [25, 25, 25])
            self.assertEqual([call.args[3] for call in post.call_args_list], ['one', 'two', 'two'])
            self.assertIn('Sync status unavailable', output.getvalue())
            self.assertEqual(post.call_count, 3)
            desktop.assert_called_once()

    def test_status_thread_starts_before_resource_or_manager_readiness(self):
        with tempfile.TemporaryDirectory() as temporary:
            config = Path(temporary) / 'config.json'
            config.write_text('{"device":"laptop"}')
            with mock.patch.object(reporter.threading, 'Thread') as thread, \
                    mock.patch.object(reporter, 'Collector', side_effect=RuntimeError('blocked worker')):
                with self.assertRaisesRegex(RuntimeError, 'blocked worker'):
                    reporter.run(config)
                self.assertEqual(thread.call_args_list[0],
                                 mock.call(target=reporter.sync_status_worker, args=(config,), daemon=True))
                self.assertEqual(thread.call_args_list[1],
                                 mock.call(target=reporter.clipboard_worker, args=(config,), daemon=True))
                self.assertEqual(thread.return_value.start.call_count, 2)

    def test_real_status_thread_continues_while_main_report_is_blocked(self):
        class Finished(BaseException):
            pass

        report_entered, status_received, stop = threading.Event(), threading.Event(), threading.Event()
        status_finished = threading.Event()
        original_worker = reporter.sync_status_worker

        def status_worker(config):
            try:
                if report_entered.wait(2):
                    original_worker(config, stop)
            finally:
                status_finished.set()

        def exchange(server, route, value, token):
            if route == '/api/report':
                report_entered.set()
                status_received.wait(2)
                raise Finished()
            self.assertEqual(route, '/api/sync-status')
            self.assertEqual(value, {})
            status_received.set()
            stop.set()
            return sample(now=time.time())

        def run(config):
            try:
                reporter.run(config)
            except Finished:
                pass

        with tempfile.TemporaryDirectory() as temporary:
            config = Path(temporary) / 'config.json'
            config.write_text('{"server":"http://test","token":"fixture"}')
            with mock.patch.object(reporter, 'post', side_effect=exchange), \
                    mock.patch.object(reporter, 'Collector'), \
                    mock.patch.object(reporter, 'clipboard_worker'), \
                    mock.patch.object(reporter, 'DesktopNotifier'), \
                    mock.patch.object(reporter, 'sync_status_worker', side_effect=status_worker), \
                    contextlib.redirect_stdout(io.StringIO()):
                thread = threading.Thread(target=run, args=(config,), daemon=True)
                thread.start()
                try:
                    self.assertTrue(status_received.wait(3), 'Status polling was blocked by resource reporting')
                finally:
                    stop.set()
                    report_entered.set()
                    thread.join(timeout=3)
                    self.assertTrue(status_finished.wait(3))
                self.assertFalse(thread.is_alive())

    def test_bundle_members_are_unchanged_and_no_new_runtime_import_is_required(self):
        self.assertEqual(len(FILES), 10)
        self.assertIn('reporter.py', FILES)
        self.assertNotIn('test_laptop_status.py', FILES)


class HttpStatusTest(unittest.TestCase):
    def test_real_authenticated_transport_and_status_cli_disconnect(self):
        received = []
        state = [sample(now=int(time.time()))]

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                received.append((self.path, self.headers.get('Authorization'),
                                 json.loads(self.rfile.read(int(self.headers['Content-Length'])))))
                self.send_response(503 if state[0] is None else 200)
                self.end_headers()
                self.wfile.write(json.dumps(state[0]).encode())

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=.01), daemon=True)
        thread.start()
        try:
            settings = {'server': 'http://127.0.0.1:' + str(server.server_port), 'token': 'fixture-secret'}
            client = reporter.SyncStatusClient(settings)
            self.assertEqual(client.tick()['state'], 'up_to_date')
            state[0] = None
            self.assertEqual(client.tick()['state'], 'unknown')
            with tempfile.TemporaryDirectory() as temporary:
                config = Path(temporary) / 'config.json'
                config.write_text(json.dumps(settings))
                output = subprocess.check_output([sys.executable, reporter.__file__, '--status', '--config', str(config)], text=True)
                self.assertIn('Sync status unavailable', output)
                self.assertNotIn('up to date', output)
            self.assertEqual(received, [('/api/sync-status', 'Bearer fixture-secret', {})] * 3)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


if __name__ == '__main__':
    unittest.main()
