import copy
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import patch
import urllib.error
import urllib.request
import zipfile

from tests._test_releases import SignedReleaseFixture
from device_reports import DeviceReports, ReportError, validate_report
from monitor import Monitor, handler_for, laptop_package
from reporter import install, post
from resource_report import Collector


class ReportsTest(unittest.TestCase):
    def setUp(self):
        self.release_fixture = SignedReleaseFixture()
        self.addCleanup(self.release_fixture.cleanup)
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.devices = DeviceReports(self.root / 'state', {'laptop': '127.0.0.1', 'phone': '127.0.0.2'})
        self.report = Collector().sample(self.root)

    def tearDown(self):
        self.temp.cleanup()

    def test_enrollment_is_single_use_address_bound_and_credentials_survive_restart(self):
        setup = self.devices.issue('laptop')
        with self.assertRaises(ReportError):
            self.devices.redeem(setup['code'], '127.0.0.2')
        credential = self.devices.redeem(setup['code'], '127.0.0.1')
        with self.assertRaises(ReportError):
            self.devices.redeem(setup['code'], '127.0.0.1')
        saved = (self.root / 'state/credentials.json').read_text()
        self.assertNotIn(credential['token'], saved)
        self.assertEqual((self.root / 'state/credentials.json').stat().st_mode & 0o777, 0o600)
        restarted = DeviceReports(self.root / 'state', self.devices.addresses)
        restarted.accept(credential['token'], '127.0.0.1', self.report)
        self.assertFalse(restarted.read()['laptop']['stale'])
        with patch('device_reports.time.time', return_value=time.time() + 200):
            self.assertTrue(restarted.read()['laptop']['stale'])

    def test_expired_pairing_and_invalid_or_spoofed_reports_are_rejected(self):
        setup = self.devices.issue('laptop')
        self.devices.pending[setup['code']]['expires_at'] = 0
        with self.assertRaises(ReportError):
            self.devices.redeem(setup['code'], '127.0.0.1')
        token = self.devices.redeem(self.devices.issue('laptop')['code'], '127.0.0.1')['token']
        with self.assertRaises(ReportError):
            self.devices.accept(token, '127.0.0.2', self.report)
        for modify in (lambda v: v.update(platform='android'),
                       lambda v: v['resources'].update(cpu_percent=float('nan')),
                       lambda v: v.update(shell='rm -rf /'),
                       lambda v: v.update(processes=v['processes'] * 100)):
            bad = copy.deepcopy(self.report)
            modify(bad)
            with self.assertRaises(ReportError):
                self.devices.accept(token, '127.0.0.1', bad)
        self.devices.accept(token, '127.0.0.1', self.report)
        with self.assertRaises(ReportError):
            self.devices.accept(token, '127.0.0.1', self.report)

    def test_android_missing_system_metrics_does_not_hide_readable_processes(self):
        proc = self.root / 'proc'
        directory = proc / '123'
        directory.mkdir(parents=True)
        (directory / 'stat').write_text(Path('/proc/self/stat').read_text())
        (directory / 'cmdline').write_bytes(b'python\0-c\0script mentions device_agent.py\0')
        collector = Collector(proc)
        value = collector.sample(self.root, 'android')
        self.assertIsNone(value['resources']['cpu_percent'])
        self.assertIsNone(value['resources']['memory_used_bytes'])
        self.assertEqual(len(value['processes']), 1)
        self.assertEqual(value['processes'][0]['role'], 'process')
        (directory / 'cmdline').write_bytes(b'python\0/safe/device_agent.py\0')
        self.assertEqual(collector.sample(self.root, 'android')['processes'][0]['role'], 'sync-worker')
        validate_report(value, 'android')

    def test_app_diagnostics_are_optional_bounded_and_cannot_add_commands(self):
        report = copy.deepcopy(self.report)
        report['platform'] = 'android'
        validate_report(report, 'android')  # Existing 0.1.0 clients remain valid.
        report['client'] = {'app_version_code': 2, 'app_version_name': '0.1.1',
                            'termux_status': 'Termux connected', 'update_status': 'Up to date',
                            'auto_updates': True}
        validate_report(report, 'android')
        report['client']['peer_status'] = 'Sync setup needs attention (InstallError at peer_installer.py:343)'
        validate_report(report, 'android')
        for modify in (lambda c: c.update(shell='anything'),
                       lambda c: c.update(app_version_code=True),
                       lambda c: c.update(update_status='x' * 241),
                       lambda c: c.update(peer_status='x' * 241),
                       lambda c: c.update(peer_status={'shell': 'anything'}),
                       lambda c: c.update(auto_updates='yes')):
            bad = copy.deepcopy(report)
            modify(bad['client'])
            with self.assertRaises(ReportError):
                validate_report(bad, 'android')

    def test_fresh_installer_repairs_pairing_and_reopening_keeps_its_credential(self):
        bundle = self.root / 'reporter.pyz'
        bundle.write_bytes(b'test install bundle')
        home = self.root / 'home with spaces'

        def enroll(server, route, value):
            self.assertEqual(route, '/api/enroll')
            return self.devices.redeem(value['code'], '127.0.0.1')

        with patch('reporter.post', side_effect=enroll), patch('reporter.subprocess.run'):
            setup = {'server': 'http://127.0.0.1', **self.devices.issue('laptop')}
            first = install(bundle, setup, home)
            self.assertEqual(first['token'], install(bundle, setup, home)['token'])
            second = install(bundle, {'server': setup['server'], **self.devices.issue('laptop')}, home)
        self.assertNotEqual(first['token'], second['token'])
        with self.assertRaises(ReportError):
            self.devices.accept(first['token'], '127.0.0.1', self.report)
        self.devices.accept(second['token'], '127.0.0.1', self.report)
        self.assertEqual((home / '.config/syncslop-reporter/config.json').stat().st_mode & 0o777, 0o600)

    def test_packaged_worker_reports_through_real_http_without_sync_queue(self):
        work = self.root / 'work'
        work.mkdir()
        monitor = Monitor(self.root / 'nonexistent-queue', work)
        monitor.devices = self.devices
        server = ThreadingHTTPServer(('127.0.0.1', 0), handler_for(monitor, b'<html>test</html>', 'unused'))
        address = '127.0.0.1:' + str(server.server_port)
        server.RequestHandlerClass = handler_for(monitor, b'<html>test</html>', address)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = 'http://' + address
        worker = None
        try:
            request = urllib.request.Request(base + '/api/pairing', json.dumps({'device': 'laptop'}).encode(),
                                             {'Content-Type': 'application/json', 'Origin': base}, method='POST')
            with urllib.request.urlopen(request) as response:
                setup = json.load(response)
            with zipfile.ZipFile(io.BytesIO(laptop_package(base, setup))) as bundle:
                bundle.extractall(self.root / 'download')
            def progress(code, origin=base):
                request = urllib.request.Request(base + '/api/pairing-status', json.dumps({'code': code}).encode(),
                                                 {'Content-Type': 'application/json', 'Origin': origin}, method='POST')
                with urllib.request.urlopen(request) as response:
                    return json.load(response)
            self.assertEqual({'state': 'waiting', 'already_paired': False}, progress(setup['code']))
            self.assertEqual({'state': 'expired'}, progress('unknown'))
            with self.assertRaises(urllib.error.HTTPError):
                progress(setup['code'], 'https://attacker.test')
            credential = post(base, '/api/enroll', {'code': setup['code']})
            self.assertEqual({'state': 'paired'}, progress(setup['code']))
            config = self.root / 'config.json'
            config.write_text(json.dumps({'server': base, 'diagnostic_server': base, **credential}))
            worker = subprocess.Popen([sys.executable, self.root / 'download/Syncslop/syncslop-reporter.pyz',
                                       '--run', '--config', config], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            deadline = time.monotonic() + 5
            while not self.devices.read()['laptop']['report'] and time.monotonic() < deadline:
                time.sleep(.05)
            self.assertIsNotNone(self.devices.read()['laptop']['report'])
            self.assertEqual({'state': 'connected'}, progress(setup['code']))
            ticket = monitor.sessions.ticket(credential['token'], '127.0.0.1')
            session, _ = monitor.sessions.redeem(ticket['ticket'], '127.0.0.1')
            request = urllib.request.Request(base + '/api/status', headers={'Cookie': 'syncslop_session=' + session})
            with urllib.request.urlopen(request) as response:
                view = json.load(response)
            self.assertTrue(view['devices']['laptop']['report']['processes'])
            self.assertFalse((self.root / 'nonexistent-queue').exists())
            bad = urllib.request.Request(base + '/api/pairing', b'{"device":"phone"}',
                                         {'Content-Type': 'application/json', 'Origin': 'https://attacker.test'}, method='POST')
            with self.assertRaises(urllib.error.HTTPError):
                urllib.request.urlopen(bad)
        finally:
            if worker:
                worker.terminate()
                worker.communicate(timeout=5)
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


if __name__ == '__main__':
    unittest.main()
