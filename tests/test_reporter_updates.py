"""Exercise signed Linux helper delivery and the real installed zipapp restart."""
import base64
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import zipfile

import reporter
from device_manager import FILES


# This entrypoint uses production reporter.run and DeviceManager. It bounds the
# loop for subprocess tests, records the real exec handoff, and can fail execv.
ENTRYPOINT = b'''import json, os, sys
from pathlib import Path
import reporter
home = Path.home()
with (home / 'executions.jsonl').open('a') as output:
    output.write(json.dumps({'pid': os.getpid(), 'version': reporter.MANAGED_VERSION,
                             'argv': sys.argv[1:]}) + '\\n')
turns = 0
def bounded_sleep(seconds):
    global turns
    turns += 1
    if turns >= int(os.environ.get('TEST_REPORTER_TURNS', '1')):
        raise SystemExit(0)
reporter.time.sleep = bounded_sleep
if os.environ.get('TEST_REPORTER_EXEC_FAILURE'):
    def failed_exec(*args):
        raise OSError('deliberate restart failure')
    reporter.os.execv = failed_exec
reporter.main()
'''


class UpdateServer(ThreadingHTTPServer):
    def __init__(self):
        super().__init__(('127.0.0.1', 0), UpdateHandler)
        self.metadata = b'{}'
        self.metadata_status = 200
        self.bundle = b''
        self.requests = []
        self.reports = []

    @property
    def address(self):
        return 'http://127.0.0.1:' + str(self.server_port)


class UpdateHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.requests.append(self.path)
        if self.path == '/api/agent-update':
            body = self.server.metadata
        elif self.path == '/download/agent.zip':
            body = self.server.bundle
        else:
            self.send_error(404)
            return
        self.send_response(self.server.metadata_status if self.path == '/api/agent-update' else 200)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        self.server.requests.append(self.path)
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        self.server.reports.append((self.path, self.headers.get('Authorization'), body))
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{"command":null}')

    def log_message(self, *args):
        pass


class CompanionUpdateTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.keys = tempfile.TemporaryDirectory(prefix='syncslop-reporter-keys-')
        cls.signer, cls.key = cls.create_key(Path(cls.keys.name) / 'trusted.pem')
        cls.other_signer, cls.other_key = cls.create_key(Path(cls.keys.name) / 'other.pem')
        cls.current = reporter.MANAGED_VERSION
        cls.source = Path(__file__).resolve().parents[1]

    @classmethod
    def tearDownClass(cls):
        cls.keys.cleanup()

    @staticmethod
    def create_key(path):
        subprocess.run(['openssl', 'genpkey', '-algorithm', 'RSA', '-pkeyopt',
                        'rsa_keygen_bits:2048', '-out', str(path)],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        modulus = subprocess.check_output(['openssl', 'rsa', '-in', str(path),
                                           '-noout', '-modulus'], text=True).strip().split('=', 1)[1]
        return path, {'algorithm': 'rsa-sha256', 'n': modulus.lower(), 'e': 65537}

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='syncslop-reporter-update-')
        self.home = Path(self.temporary.name)
        self.server = UpdateServer()
        self.thread = threading.Thread(target=lambda: self.server.serve_forever(poll_interval=.02), daemon=True)
        self.thread.start()
        self.installed = self.home / '.local/share/syncslop-reporter/reporter.pyz'
        self.installed.parent.mkdir(parents=True, mode=0o700)
        self.original = self.make_bundle(self.current)
        self.installed.write_bytes(self.original)
        self.installed.chmod(0o700)
        self.config = self.home / '.config/syncslop-reporter/config.json'
        self.config.parent.mkdir(parents=True, mode=0o700)
        self.credentials = json.dumps({'server': self.server.address, 'token': 'existing-pairing', 'diagnostic_server': self.server.address,
                                       'device': 'laptop', 'setup_hash': 'existing-setup'}).encode()
        self.config.write_bytes(self.credentials)
        self.worker = self.home / '.local/state/syncslop-manager/local.json'
        self.worker.parent.mkdir(parents=True, mode=0o700)
        # Actual DeviceManager construction fails. The reporter must repair
        # itself before reading this state, and must never rewrite it.
        self.worker_state = b'broken worker state\n'
        self.worker.write_bytes(self.worker_state)
        self.candidate = self.make_bundle(self.current + 1)
        self.publish(self.candidate)
        self.environment = mock.patch.dict(os.environ, {'HOME': str(self.home)})
        self.arguments = mock.patch.object(sys, 'argv', [str(self.installed)])
        self.trust = mock.patch.object(reporter, 'public_key', return_value=self.key)
        self.environment.start()
        self.arguments.start()
        self.trust.start()

    def tearDown(self):
        self.trust.stop()
        self.arguments.stop()
        self.environment.stop()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.temporary.cleanup()

    def make_bundle(self, version, overrides=None, member_changes=None):
        bodies = {name: (self.source / name).read_bytes() for name in FILES if name not in ('__main__.py', 'release_key.json')}
        bodies['__main__.py'] = ENTRYPOINT
        bodies['release_key.json'] = json.dumps(self.key).encode()
        for filename, symbol in [('device_agent.py', 'AGENT_VERSION'), ('device_manager.py', 'MANAGED_VERSION')]:
            bodies[filename] = re.sub(rb'(?m)^' + symbol.encode() + rb' = \d+$',
                                     symbol.encode() + b' = ' + str(version).encode(), bodies[filename])
        bodies.update(overrides or {})
        members = [(name, body, stat.S_IFREG | 0o600) for name, body in sorted(bodies.items())]
        if member_changes:
            members = member_changes(members)
        output = io.BytesIO()
        with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as bundle:
            for name, body, mode in members:
                member = zipfile.ZipInfo(name)
                member.external_attr = mode << 16
                bundle.writestr(member, body, compress_type=zipfile.ZIP_DEFLATED)
        return output.getvalue()

    def publish(self, body, version=None, signer=None, changes=None):
        release = {'version': 1, 'package': 'syncslop-agent',
                   'agent_version': self.current + 1 if version is None else version,
                   'download_path': '/download/agent.zip', 'bytes': len(body),
                   'sha256': hashlib.sha256(body).hexdigest(), 'created_at': int(time.time())}
        release.update(changes or {})
        signature = subprocess.check_output(['openssl', 'dgst', '-sha256', '-sign', str(signer or self.signer)],
                                            input=json.dumps(release, sort_keys=True, separators=(',', ':')).encode())
        self.server.metadata = json.dumps({'release': release, 'signature': base64.b64encode(signature).decode()}).encode()
        self.server.bundle = body

    def updater(self):
        return reporter.CompanionUpdater(self.server.address, self.config)

    def unchanged(self):
        self.assertEqual(self.installed.read_bytes(), self.original)
        self.assertEqual(self.config.read_bytes(), self.credentials)
        self.assertEqual(self.worker.read_bytes(), self.worker_state)
        self.assertFalse(list(self.installed.parent.glob('.reporter-update-*')))

    def assert_refused(self, pattern):
        with mock.patch.object(reporter.os, 'execv') as restart:
            with self.assertRaisesRegex(ValueError, pattern):
                self.updater().check()
            restart.assert_not_called()
        self.unchanged()

    def run_installed(self, **variables):
        environment = dict(os.environ, HOME=str(self.home), PYTHONDONTWRITEBYTECODE='1', **variables)
        return subprocess.run([sys.executable, str(self.installed), '--run', '--config', str(self.config)],
                              env=environment, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              check=True, timeout=20).stdout

    def test_upgrade_without_consent_checks_for_updates_without_sending_reports(self):
        settings = json.loads(self.config.read_bytes())
        settings.pop('diagnostic_server')
        self.config.write_text(json.dumps(settings))
        self.run_installed()
        self.assertIn('/api/agent-update', self.server.requests)
        self.assertEqual(self.server.reports, [])

    def test_real_http_update_executes_new_pyz_with_broken_worker(self):
        output = self.run_installed()
        executions = [json.loads(line) for line in (self.home / 'executions.jsonl').read_text().splitlines()]
        self.assertEqual([item['version'] for item in executions], [self.current, self.current + 1])
        self.assertEqual(executions[0]['pid'], executions[1]['pid'])
        self.assertEqual(executions[1]['argv'], ['--run', '--config', str(self.config)])
        self.assertEqual(self.installed.read_bytes(), self.candidate)
        self.assertEqual(self.installed.with_name('reporter-before-update.pyz').read_bytes(), self.original)
        self.assertEqual(self.config.read_bytes(), self.credentials)
        self.assertEqual(self.worker.read_bytes(), self.worker_state)
        state_path = self.home / '.local/state/syncslop-reporter/update.json'
        self.assertEqual(json.loads(state_path.read_bytes())['installed_version'], self.current + 1)
        self.assertEqual(stat.S_IMODE(state_path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.installed.stat().st_mode), 0o700)
        self.assertEqual(self.server.requests.count('/api/agent-update'), 1)
        self.assertEqual(self.server.requests.count('/download/agent.zip'), 1)
        reports = [item for item in self.server.reports if item[0] == '/api/report']
        self.assertEqual(len(reports), 2)
        self.assertTrue(all(item[1] == 'Bearer existing-pairing' and 'resources' in item[2] for item in reports))
        self.assertIn('Management connection deferred:', output)

    def test_exec_failure_rolls_back_and_old_loop_keeps_reporting(self):
        output = self.run_installed(TEST_REPORTER_EXEC_FAILURE='1', TEST_REPORTER_TURNS='2')
        self.unchanged()
        self.assertEqual(self.server.requests.count('/api/agent-update'), 1)
        self.assertEqual(self.server.requests.count('/api/report'), 2)
        self.assertIn('deliberate restart failure', output)
        self.assertEqual(output.count('Management connection deferred:'), 2)
        state = json.loads((self.home / '.local/state/syncslop-reporter/update.json').read_bytes())
        self.assertNotIn('installed_version', state)

    def test_real_update_preserves_stopped_worker_and_credentials(self):
        bundle = self.home / 'worker-bundle'
        bundle.mkdir()
        (bundle / 'device_agent.py').write_text('AGENT_VERSION = ' + str(self.current + 1) + '\n')
        worker_config = self.home / '.config/syncslop-agent/config.json'
        worker_config.parent.mkdir(parents=True)
        worker_config.write_text(json.dumps({'device': 'laptop', 'collections': {}}))
        self.worker_state = json.dumps({'config': str(worker_config), 'bundle': str(bundle),
                                       'desired': False, 'next_cleanup': int(time.time()) + 3600}).encode()
        self.worker.write_bytes(self.worker_state)
        self.assertIsNone(reporter.DeviceManager('laptop', self.server.address).running())
        self.run_installed()
        self.assertEqual(self.installed.read_bytes(), self.candidate)
        self.assertEqual(self.worker.read_bytes(), self.worker_state)
        self.assertEqual(self.config.read_bytes(), self.credentials)
        self.assertIsNone(reporter.DeviceManager('laptop', self.server.address).running())
        reports = [item[2] for item in self.server.reports if item[0] == '/api/management/report']
        self.assertEqual(len(reports), 1)
        self.assertTrue(reports[0]['available'])
        self.assertFalse(reports[0]['running'])

    def test_invalid_or_unavailable_metadata_keeps_old_reporter_running(self):
        for metadata, status in [(b'{}', 200), (b'unavailable', 503)]:
            with self.subTest(status=status):
                self.server.metadata, self.server.metadata_status = metadata, status
                self.server.requests.clear()
                output = self.run_installed(TEST_REPORTER_TURNS='2')
                self.unchanged()
                self.assertEqual(self.server.requests.count('/api/report'), 2)
                self.assertEqual(self.server.requests.count('/api/agent-update'), 1)
                self.assertNotIn('/download/agent.zip', self.server.requests)
                self.assertIn('Companion update deferred:', output)
                (self.home / '.local/state/syncslop-reporter/update.json').unlink()

    def test_tampered_metadata_and_wrong_signer_are_refused(self):
        value = json.loads(self.server.metadata)
        value['release']['sha256'] = 'f' * 64
        self.server.metadata = json.dumps(value).encode()
        self.assert_refused('signature differs')
        (self.home / '.local/state/syncslop-reporter/update.json').unlink()
        self.publish(self.candidate, signer=self.other_signer)
        self.assert_refused('signature differs')

    def test_body_tampering_and_oversized_http_reply_are_refused(self):
        self.server.bundle = self.candidate[:-1] + bytes([self.candidate[-1] ^ 1])
        self.assert_refused('hash differs')
        (self.home / '.local/state/syncslop-reporter/update.json').unlink()
        self.server.bundle = self.candidate + b'x'
        self.assert_refused('response too large')

    def test_malformed_metadata_types_and_paths_are_refused(self):
        cases = [{'agent_version': True}, {'bytes': -1}, {'download_path': '/other.zip'},
                 {'download_path': 'https://example.invalid/agent.zip'}, {'sha256': None}]
        for changes in cases:
            with self.subTest(changes=changes):
                self.publish(self.candidate, changes=changes)
                self.assert_refused('Invalid|Unexpected|too large')
                (self.home / '.local/state/syncslop-reporter/update.json').unlink()
        self.publish(self.candidate)
        value = json.loads(self.server.metadata)
        value['signature'] = None
        self.server.metadata = json.dumps(value).encode()
        self.assert_refused('Invalid signed companion release')

    def test_exact_members_and_regular_file_types_are_required(self):
        changes = [lambda members: [(('../' + name) if name == 'cloud.py' else name, body, mode)
                                     for name, body, mode in members],
                   lambda members: members + [('extra.py', b'', stat.S_IFREG | 0o600)],
                   lambda members: members[:-1],
                   lambda members: members + [members[0]],
                   lambda members: [(name, body, (stat.S_IFLNK | 0o700) if name == 'cloud.py' else mode)
                                     for name, body, mode in members],
                   lambda members: [(name, body, (stat.S_IFCHR | 0o600) if name == 'cloud.py' else mode)
                                     for name, body, mode in members],
                   lambda members: [(name + '/' if name == 'cloud.py' else name, body, mode)
                                     for name, body, mode in members]]
        for index, change in enumerate(changes):
            with self.subTest(index=index):
                self.publish(self.make_bundle(self.current + 1, member_changes=change))
                self.assert_refused('Unexpected')
                (self.home / '.local/state/syncslop-reporter/update.json').unlink()

    def test_expanded_size_and_bundled_identity_are_checked_without_execution(self):
        marker = self.home / 'downloaded-code-ran'
        cases = [{'cloud.py': b'#' + b'x' * (10 * 1024 * 1024)},
                 {'release_key.json': json.dumps(self.other_key).encode()},
                 {'device_agent.py': b'AGENT_VERSION = 1\n'},
                 {'device_manager.py': b'MANAGED_VERSION = 1\n'},
                 {'reporter.py': b'this is invalid python (\n'},
                 {'device_agent.py': ('AGENT_VERSION = __import__("pathlib").Path(' + repr(str(marker)) +
                                      ').write_text("executed")\n').encode()}]
        for index, overrides in enumerate(cases):
            with self.subTest(index=index):
                self.publish(self.make_bundle(self.current + 1, overrides=overrides))
                self.assert_refused('Unexpected|identity differs|Invalid|malformed')
                self.assertFalse(marker.exists())
                (self.home / '.local/state/syncslop-reporter/update.json').unlink()

    def test_signed_zip_with_invalid_compressed_payload_is_refused(self):
        body = bytearray(self.candidate)
        with zipfile.ZipFile(io.BytesIO(body)) as bundle:
            member = bundle.getinfo('cloud.py')
        offset = member.header_offset + 30 + len(member.filename.encode()) + len(member.extra)
        body[offset:offset + member.compress_size] = b'\xff' * member.compress_size
        self.publish(bytes(body))
        self.assert_refused('Invalid companion update bundle')

    def test_stale_release_never_downloads_or_restarts(self):
        for version in [self.current, self.current - 1]:
            with self.subTest(version=version):
                self.publish(self.make_bundle(version), version=version)
                with mock.patch.object(reporter.os, 'execv') as restart:
                    self.updater().check()
                    restart.assert_not_called()
                self.unchanged()
                self.assertNotIn('/download/agent.zip', self.server.requests)
                (self.home / '.local/state/syncslop-reporter/update.json').unlink()

    def test_failed_check_is_throttled_across_reporter_restarts(self):
        self.server.metadata = b'{}'
        with mock.patch.object(reporter.time, 'time', return_value=100000):
            self.assert_refused('Invalid signed release')
            self.updater().check()
        with mock.patch.object(reporter.time, 'time', return_value=103599):
            self.updater().check()
        self.assertEqual(self.server.requests, ['/api/agent-update'])
        with mock.patch.object(reporter.time, 'time', return_value=103600):
            self.assert_refused('Invalid signed release')
        self.assertEqual(self.server.requests, ['/api/agent-update', '/api/agent-update'])

    def test_clock_correction_defers_one_hour_instead_of_indefinitely(self):
        updater = self.updater()
        updater.save({'last_check': 1000000})
        with mock.patch.object(reporter.time, 'time', return_value=100000):
            updater.check()
        self.assertEqual(json.loads(updater.path.read_bytes())['last_check'], 100000)
        self.server.metadata = b'{}'
        with mock.patch.object(reporter.time, 'time', return_value=103600):
            self.assert_refused('Invalid signed release')
        self.assertEqual(self.server.requests, ['/api/agent-update'])

    def test_checkout_and_other_launch_paths_never_write_or_check_updates(self):
        for launch in [self.source / 'reporter.py', self.home / 'downloaded-reporter.pyz']:
            with self.subTest(launch=launch), mock.patch.object(sys, 'argv', [str(launch)]):
                if launch.parent == self.home:
                    launch.write_bytes(self.original)
                self.updater().check()
                self.unchanged()
                self.assertFalse((self.home / '.local/state/syncslop-reporter').exists())
        self.assertEqual(self.server.requests, [])

    def test_symlinked_installed_bundle_is_never_replaced(self):
        elsewhere = self.home / 'some-other-app.pyz'
        elsewhere.write_bytes(self.original)
        self.installed.unlink()
        self.installed.symlink_to(elsewhere)
        self.updater().check()
        self.assertTrue(self.installed.is_symlink())
        self.assertEqual(elsewhere.read_bytes(), self.original)
        self.assertEqual(self.server.requests, [])

    def test_symlinked_update_state_is_refused_without_external_writes(self):
        state_root = self.home / '.local/state/syncslop-reporter'
        elsewhere = self.home / 'external-state'
        elsewhere.mkdir()
        state_root.symlink_to(elsewhere, target_is_directory=True)
        self.assert_refused('state path')
        self.assertEqual(list(elsewhere.iterdir()), [])
        self.assertEqual(self.server.requests, [])


if __name__ == '__main__':
    unittest.main()
