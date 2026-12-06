import json
import os
from pathlib import Path
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from monitor import LocalUpdates, Monitor, request_local_update, update_peer


def status(result=None):
    return {'version': 1, 'sampled_at': int(time.time()), 'available': True,
            'running': True, 'agent_version': 17, 'config_sha256': 'a' * 64,
            'collections': {}, 'last_result': result, 'error': ''}


class LocalUpdatesTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='syncslop-local-control-')
        self.root = Path(self.temporary.name)
        self.runtime = self.root / 'runtime'
        self.runtime.mkdir(mode=0o700)
        self.path = self.runtime / 'update.sock'
        self.monitor = Monitor(self.root / 'no-queue', self.root / 'work', report_root=self.root / 'state')
        for name in ('laptop', 'phone'):
            self.monitor.management.accept(name, status())
        self.server = LocalUpdates(self.monitor, self.path)

    def tearDown(self):
        self.server.close()
        self.temporary.cleanup()

    def raw(self, body):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(3)
            connection.connect(str(self.path))
            connection.sendall(body)
            connection.shutdown(socket.SHUT_WR)
            return json.loads(connection.makefile('rb').read(2049))

    def test_local_update_uses_existing_writer_and_durable_receipt(self):
        result = request_local_update(self.path, 'laptop')
        command = result['command']
        self.assertEqual(command['device'], 'laptop')
        self.assertEqual(command['action'], 'update')
        self.assertRegex(command['id'], '[0-9a-f]{32}')
        live = self.monitor.management.commands
        stored = json.loads((self.monitor.management.root / 'commands.json').read_bytes())
        self.assertEqual(live, stored)
        self.assertEqual(live[0]['actor'], 'local-admin:' + str(os.geteuid()))
        self.monitor.management.accept('laptop', status({'id': command['id'], 'ok': True, 'error': ''}))
        self.assertEqual(self.monitor.management.commands[0]['status'], 'completed')
        self.assertEqual(json.loads((self.monitor.management.root / 'commands.json').read_bytes())[0]['status'], 'completed')
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.runtime.stat().st_mode), 0o700)
        self.assertFalse((self.root / 'no-queue').exists())

    def test_strict_schema_and_bounded_documents_never_enqueue_other_actions(self):
        valid = {'device': 'laptop', 'action': 'update', 'args': {}}
        cases = [b'[]', b'{', b'\xff', b' ' * 1025,
                 b'{"device":"phone","device":"laptop","action":"update","args":{}}',
                 json.dumps(valid).encode() + b'{}']
        for change in ({'action': 'stop'}, {'action': 'approve'}, {'device': 'server'},
                       {'args': {'shell': 'never execute'}}, {'args': []}, {'extra': 'rejected'}):
            value = {**valid, **change}
            cases.append(json.dumps(value).encode())
        for body in cases:
            with self.subTest(body=body[:60]):
                self.assertFalse(self.raw(body)['accepted'])
                self.assertEqual(self.monitor.management.commands, [])

    def test_pending_or_stale_device_and_active_settings_reject_update(self):
        self.monitor.management.devices['laptop']['received_at'] = time.time() - 200
        with self.assertRaises(ValueError):
            request_local_update(self.path, 'laptop')
        self.monitor.management.devices['laptop']['received_at'] = time.time()
        self.monitor.settings.operation = {'phase': 'queued'}
        with self.assertRaises(ValueError):
            request_local_update(self.path, 'laptop')
        self.monitor.settings.operation = None
        request_local_update(self.path, 'laptop')
        with self.assertRaises(ValueError):
            request_local_update(self.path, 'laptop')
        self.assertEqual(len(self.monitor.management.commands), 1)

    def test_rpc_and_http_style_enqueue_share_one_lock_and_keep_both_commands(self):
        answers, errors = [], []
        def run(call):
            try:
                answers.append(call())
            except Exception as error:
                errors.append(error)
        with self.monitor.management.lock:
            one = threading.Thread(target=run, args=(lambda: request_local_update(self.path, 'laptop'),))
            two = threading.Thread(target=run, args=(lambda: self.monitor.management.enqueue('phone', 'update', {}, 'fixture-web-owner'),))
            one.start(); two.start()
            time.sleep(.05)
            self.assertEqual(self.monitor.management.commands, [])
        one.join(timeout=5); two.join(timeout=5)
        self.assertEqual(errors, [])
        self.assertEqual(len(answers), 2)
        self.assertEqual({value['device'] for value in self.monitor.management.commands}, {'laptop', 'phone'})
        self.assertEqual(json.loads((self.monitor.management.root / 'commands.json').read_bytes()), self.monitor.management.commands)

    def test_kernel_peer_credentials_and_untrusted_uid_rejection(self):
        connection, other = socket.socketpair()
        try:
            self.assertEqual(update_peer(connection), os.geteuid())
        finally:
            connection.close(); other.close()
        class Untrusted:
            def getsockopt(self, level, option, size):
                self.call = level, option, size
                return struct.pack('3i', 1, os.geteuid() + 100000, 1)
        connection = Untrusted()
        with self.assertRaises(PermissionError):
            update_peer(connection)
        self.assertEqual(connection.call[:2], (socket.SOL_SOCKET, socket.SO_PEERCRED))

    @unittest.skipUnless(os.geteuid() == 0, 'Requires root to exercise another kernel UID')
    def test_real_unprivileged_peer_rejected_even_if_socket_permissions_weaken(self):
        # Deliberately weaken fixture paths to reach the independent SO_PEERCRED
        # gate; deployed paths stay0700/0600 and never make this change.
        self.root.chmod(0o711); self.runtime.chmod(0o711); self.path.chmod(0o666)
        program = 'import socket,json,sys\ns=socket.socket(socket.AF_UNIX);s.connect(sys.argv[1]);print(s.recv(2048).decode())'
        try:
            result = subprocess.run([sys.executable, '-c', program, str(self.path)],
                                    capture_output=True, text=True, timeout=5, user=65534, group=65534)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(json.loads(result.stdout)['accepted'])
            self.assertEqual(self.monitor.management.commands, [])
        finally:
            self.root.chmod(0o700); self.runtime.chmod(0o700); self.path.chmod(0o600)

    def test_single_listener_and_stale_owned_socket_recovery(self):
        with self.assertRaises(BlockingIOError):
            LocalUpdates(self.monitor, self.path)
        self.assertTrue(request_local_update(self.path, 'laptop')['accepted'])
        separate = self.root / 'stale'
        separate.mkdir(mode=0o700)
        path = separate / 'update.sock'
        with socket.socket(socket.AF_UNIX) as old:
            old.bind(str(path))
        replacement = LocalUpdates(self.monitor, path)
        try:
            self.assertTrue(request_local_update(path, 'phone')['accepted'])
        finally:
            replacement.close()

    def test_incomplete_request_has_bounded_time_and_cannot_enqueue(self):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(4)
            connection.connect(str(self.path))
            connection.sendall(b'{')
            started = time.monotonic()
            self.assertFalse(json.loads(connection.recv(2048))['accepted'])
            self.assertLess(time.monotonic() - started, 3.5)
            self.assertEqual(self.monitor.management.commands, [])

    def test_symlink_unsafe_directory_and_occupied_paths_preserved(self):
        separate = self.root / 'bad'
        separate.mkdir(mode=0o755)
        path = separate / 'update.sock'
        with self.assertRaises(ValueError):
            LocalUpdates(self.monitor, path)
        separate.chmod(0o700)
        path.write_text('untouched')
        with self.assertRaises(ValueError):
            LocalUpdates(self.monitor, path)
        self.assertEqual(path.read_text(), 'untouched')
        path.unlink()
        outside = self.root / 'outside'
        outside.write_text('keep')
        path.symlink_to(outside)
        with self.assertRaises(ValueError):
            LocalUpdates(self.monitor, path)
        self.assertEqual(outside.read_text(), 'keep')
        alias = self.root / 'alias'
        alias.symlink_to(separate, target_is_directory=True)
        with self.assertRaises(ValueError):
            LocalUpdates(self.monitor, alias / 'other.sock')
        path.unlink()
        (separate / 'update.lock').unlink()
        (separate / 'update.lock').symlink_to(outside)
        with self.assertRaises(OSError):
            LocalUpdates(self.monitor, path)
        self.assertEqual(outside.read_text(), 'keep')

    @unittest.skipUnless(os.geteuid() == 0, 'Requires root to exercise filesystem ownership')
    def test_foreign_directory_or_socket_owner_rejected(self):
        separate = self.root / 'foreign'
        separate.mkdir(mode=0o700)
        path = separate / 'update.sock'
        os.chown(separate, 65534, 65534)
        try:
            with self.assertRaises(ValueError):
                LocalUpdates(self.monitor, path)
        finally:
            os.chown(separate, 0, 0)
        with socket.socket(socket.AF_UNIX) as old:
            old.bind(str(path))
        os.chown(path, 65534, 65534)
        with self.assertRaises(ValueError):
            LocalUpdates(self.monitor, path)
        self.assertTrue(path.exists())


if __name__ == '__main__':
    unittest.main()
