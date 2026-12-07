"""Public portability contracts: explicit addresses and fail-closed release trust."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from device_manager import public_key
from device_reports import DeviceReports
import reporter
import monitor


class PublicConfigTest(unittest.TestCase):
    def test_agent_and_client_require_explicit_host(self):
        root = Path(__file__).resolve().parents[1]
        for program in ('device_agent.py', 'bridge_client.py'):
            completed = subprocess.run([sys.executable, str(root / program)], capture_output=True, text=True)
            self.assertNotEqual(completed.returncode, 0)
            self.assertIn('--host', completed.stderr)

    def test_source_has_no_builtin_device_or_release_authority(self):
        with tempfile.TemporaryDirectory() as temporary:
            self.assertEqual(DeviceReports(temporary).addresses, {})
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ValueError, 'external release public key'):
                public_key()

    def test_reporter_uses_explicit_phone_identity_and_android_scope(self):
        with tempfile.TemporaryDirectory() as temporary:
            config = Path(temporary) / 'reporter.json'
            config.write_text(json.dumps({'device': 'phone', 'server': 'http://127.0.0.1:9',
                                          'diagnostic_server': 'http://127.0.0.1:9', 'token': 'test-only'}))
            with patch.object(reporter, 'Collector') as collector, patch.object(reporter, 'CompanionUpdater'), \
                 patch.object(reporter, 'DeviceManager') as manager, patch.object(reporter, 'post', return_value={}), \
                 patch.object(reporter.time, 'sleep', side_effect=StopIteration):
                with self.assertRaises(StopIteration):
                    reporter.run(config)
            manager.assert_called_once_with('phone', 'http://127.0.0.1:9')
            self.assertEqual(collector.return_value.sample.call_args.kwargs['platform'], 'android')

    def test_dashboard_service_scope_matches_owned_units_and_optional_network(self):
        service = 'Id=syncslop-monitor.service\nActiveState=active\nMainPID=42\n'
        with patch.object(monitor.shutil, 'which', return_value='/usr/bin/systemctl'), \
             patch.object(monitor.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, service)) as run:
            self.assertEqual(monitor.service_status('user')[0]['state'], 'active')
            self.assertIn('--user', run.call_args.args[0])
            self.assertEqual(monitor.service_status('system')[0]['scope'], 'system')
            self.assertNotIn('--user', run.call_args.args[0])
        with patch.object(monitor.shutil, 'which', return_value=None), patch.object(monitor.subprocess, 'run') as run:
            self.assertEqual(monitor.peer_status(), [])
            self.assertEqual(monitor.service_status()[0]['state'], 'unavailable')
            run.assert_not_called()

    def test_phone_startup_preserves_unowned_boot_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            boot = home / '.termux/boot'
            boot.mkdir(parents=True)
            legacy = boot / '20-bridge-agent'
            legacy.write_text('unrelated existing private startup')
            manager = reporter.DeviceManager('phone', 'http://127.0.0.1:9', home)
            manager.install_startup()
            self.assertEqual(legacy.read_text(), 'unrelated existing private startup')
            current = boot / '20-syncslop-agent'
            current.write_text('unrelated file occupies requested startup path')
            with self.assertRaises(ValueError):
                manager.install_startup()
            self.assertEqual(current.read_text(), 'unrelated file occupies requested startup path')


if __name__ == '__main__':
    unittest.main()
