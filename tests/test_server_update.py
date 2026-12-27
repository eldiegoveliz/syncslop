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
