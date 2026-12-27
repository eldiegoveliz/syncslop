"""Run signed server installation and switching against isolated service controls."""
import fcntl
import grp
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import installer
from peer_installer import InstallError
import server_update as updates
from tools.verify_peer_installation import keypair


class ServerUpdate(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.home = root / 'home'
        private, public = keypair(root)
        kit = root / 'kit'
        archive = root / 'server.zip'
        self.kit, self.archive, self.keys = kit, archive, (private, public)
        updates.package(Path(__file__).resolve().parents[1], archive, private, public)
        self.old = archive.read_bytes()
        with zipfile.ZipFile(archive) as package:
            package.extractall(kit)
        args = ['setup', '--home', str(self.home), '--source', str(kit), '--role', 'server',
                '--listen', '127.0.0.1', '--laptop-address', '127.0.0.1', '--phone-address', '127.0.0.2',
                '--sftp-user', 'syncslop-sftp', '--queue-group', grp.getgrgid(os.getgid()).gr_name, '--public-key', str(public),
                '--queue', str(root / 'queue'), '--no-start']
        self.assertEqual(installer.main(args), 0)
        self.setup = installer.Installer(self.home)
        self.assertTrue(installer.owned(self.setup.units / updates.TIMER))
        self.previous = Path(self.setup.state['release'])
        self.current = self.setup.app / 'current'
        release = kit / 'release.json'
        self.version = json.loads(release.read_bytes())['version_code'] + 1
        release.write_text(json.dumps({'version_code': self.version}))
        updates.package(kit, archive, private, public)
        self.new = archive.read_bytes()

    def test_success_and_no_downgrade(self):
        with patch.object(updates, '_download', side_effect=[self.new, self.old]), patch.object(
                updates, 'health'), patch.object(self.setup, 'systemctl') as services:
            self.assertEqual(updates.update(self.setup), 'updated')
            self.assertNotEqual(self.current.resolve(), self.previous)
            self.assertEqual(installer.load(self.setup.record)['highest_server'], self.version)
            self.assertEqual(updates.update(self.setup), 'current')
            self.assertEqual(services.call_count, 2)

    def test_failed_health_rolls_back(self):
        with patch.object(updates, '_download', return_value=self.new), patch.object(
                updates, 'health', side_effect=[None, RuntimeError('failed'), None]), patch.object(self.setup, 'systemctl'):
            with self.assertRaises(RuntimeError):
                updates.update(self.setup)
            self.assertEqual(self.current.resolve(), self.previous)
            self.assertEqual(installer.load(self.setup.record)['release'], str(self.previous))

    def test_failed_release_is_not_installed_again_automatically(self):
        def update(download, health=None, services=None, **options):
            # A new installer each time, as each timer run is a new process.
            setup = installer.Installer(self.home)
            with patch.object(updates, '_download', return_value=download), patch.object(
                    updates, 'health', side_effect=health), patch.object(
                    setup, 'systemctl', side_effect=services) as calls:
                try:
                    return updates.update(setup, **options), calls.call_count
                finally:
                    self.calls = calls.call_count

        unhealthy = [None, RuntimeError('failed'), None]
        with self.assertRaises(RuntimeError):
            update(self.new, unhealthy)
        self.assertGreater(self.calls, 0)
        self.assertEqual(update(self.new), ('failed_before', 0))
        self.assertEqual(self.current.resolve(), self.previous)

        # A person may still choose the same release.
        with self.assertRaises(RuntimeError):
            update(self.new, unhealthy, retry=True)
        self.assertGreater(self.calls, 0)
        self.assertEqual(update(self.new), ('failed_before', 0))

        # Losing power during the switch counts as a failure as well.
        (self.setup.state_root / updates.FAILED).unlink()

        def power_loss(action, *units):
            if action == 'start':
                raise KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            update(self.new, services=power_loss)
        self.assertNotEqual(self.current.resolve(), self.previous)
        self.assertEqual(update(self.new), ('failed_before', 1))  # Only the recovery restarts.
        self.assertEqual(self.current.resolve(), self.previous)
        self.assertEqual(update(self.new), ('failed_before', 0))

        release = self.kit / 'release.json'
        release.write_text(json.dumps({'version_code': self.version + 1}))
        updates.package(self.kit, self.archive, *self.keys)
        self.assertEqual(update(self.archive.read_bytes())[0], 'updated')
        self.assertFalse((self.setup.state_root / updates.FAILED).exists())
        self.assertEqual(installer.load(self.setup.record)['highest_server'], self.version + 1)

    def test_failure_before_the_switch_is_tried_again(self):
        with patch.object(updates, '_download', return_value=self.new), patch.object(
                self.setup, 'systemctl'), patch.object(updates, 'health', side_effect=RuntimeError('offline')):
            with self.assertRaises(RuntimeError):
                updates.update(self.setup)
        self.test_success_and_no_downgrade()

    def test_busy_collection_and_modified_source_do_not_restart(self):
        folder = Path(self.setup.state['work']) / 'collections/documents'
        folder.mkdir(parents=True)
        with patch.object(updates, '_download', return_value=self.new), patch.object(
                updates, 'health'), patch.object(self.setup, 'systemctl') as services:
            with (folder / '.operation.lock').open('a+') as guard:
                fcntl.flock(guard, fcntl.LOCK_EX)
                with self.assertRaises(BlockingIOError):
                    updates.update(self.setup)
            installer.atomic(self.previous / 'scheduler.py', 'different')
            with self.assertRaises(InstallError):
                updates.update(self.setup)
            services.assert_not_called()
