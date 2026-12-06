import hashlib
import errno
import fcntl
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from automation import AutomationError, Coordinator
from cloud import CloudError
from device_agent import Agent
from local_trash import LocalTrash, RETENTION_SECONDS
from tests.test_automation import MemoryClient, MemoryNetwork, PumpingTransport


class LocalTrashTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary.name)
        self.collection = self.base / 'documents'
        self.collection.mkdir()
        self.trash = LocalTrash(self.base / 'trash', 'documents', self.collection,
                                lock_directory=self.base / 'private-locks')
        self.file = self.collection / 'old.txt'
        self.file.write_bytes(b'keep me')
        self.sha = hashlib.sha256(b'keep me').hexdigest()

    def tearDown(self):
        self.temporary.cleanup()

    def test_expiry_uses_deletion_date_and_survives_restart(self):
        import os
        os.utime(self.file, (1, 1))
        record = self.trash.retain(self.file, '1' * 32, 'old.txt', self.sha,
                                   'sync-deletion', move=True, now=100)
        self.assertFalse(self.file.exists())
        retained = self.trash.root / record['payload']
        self.assertEqual(retained.read_bytes(), b'keep me')
        restarted = LocalTrash(self.trash.root, 'documents', self.collection,
                                lock_directory=self.base / 'private-locks')
        self.assertEqual(restarted.cleanup(now=100 + RETENTION_SECONDS - 1, force=True), 0)
        self.assertTrue(retained.exists())
        self.assertEqual(restarted.cleanup(now=100 + RETENTION_SECONDS, force=True), 1)
        self.assertFalse(retained.exists())

    def test_modified_or_symlinked_trash_cannot_remove_other_data(self):
        record = self.trash.retain(self.file, '1' * 32, 'old.txt', self.sha,
                                   'sync-deletion', move=True, now=100)
        target = self.trash.root / record['payload']
        outside = self.base / 'precious.txt'
        outside.write_bytes(b'keep me')
        target.unlink()
        target.symlink_to(outside)
        self.assertEqual(self.trash.cleanup(now=100 + RETENTION_SECONDS, force=True), 0)
        self.assertEqual(outside.read_bytes(), b'keep me')
        target.unlink()
        target.write_bytes(b'manually edited')
        self.assertEqual(self.trash.cleanup(now=100 + RETENTION_SECONDS, force=True), 0)
        self.assertEqual(target.read_bytes(), b'manually edited')

    def test_untracked_data_and_invalid_metadata_are_not_purged(self):
        extra = self.trash.root / 'my-file.txt'
        extra.write_text('keep')
        (self.trash.records / ('2' * 64 + '.json')).write_text(json.dumps({
            'plan_id': '1' * 32, 'path': '../my-file.txt', 'reason': 'sync-deletion',
            'complete': True, 'expires_at': 0}))
        self.assertEqual(self.trash.cleanup(now=RETENTION_SECONDS * 2, force=True), 0)
        self.assertEqual(extra.read_text(), 'keep')

    def test_retry_keeps_original_expiry_and_rejects_wrong_hash(self):
        record = self.trash.retain(self.file, '1' * 32, 'old.txt', self.sha,
                                   'manual-deletion', now=100)
        again = self.trash.retain(self.file, '1' * 32, 'old.txt', self.sha,
                                  'manual-deletion', now=200)
        self.assertEqual(record, again)
        with self.assertRaises(CloudError):
            self.trash.retain(self.file, '1' * 32, 'old.txt', 'f' * 64,
                              'manual-deletion', now=200)

    def test_unsupported_external_flock_keeps_recovery_and_expiry_working(self):
        actual = fcntl.flock
        locks = []
        def external_unsupported(descriptor, operation):
            path = Path('/proc/self/fd/' + str(descriptor)).resolve()
            if path.is_relative_to(self.trash.root):
                raise OSError(errno.ENOSYS, 'External filesystem cannot lock')
            locks.append(path)
            return actual(descriptor, operation)
        with patch('local_trash.fcntl.flock', external_unsupported):
            record = self.trash.retain(self.file, '1' * 32, 'old.txt', self.sha,
                                       'sync-deletion', move=True, now=100)
            target = self.trash.root / record['payload']
            self.assertEqual(target.read_bytes(), b'keep me')
            self.assertEqual(self.trash.cleanup(now=100 + RETENTION_SECONDS - 1, force=True), 0)
            self.assertTrue(target.exists())
            self.assertEqual(self.trash.cleanup(now=100 + RETENTION_SECONDS, force=True), 1)
        self.assertEqual(set(locks), {self.trash.lock_path})
        self.assertEqual(self.trash.lock_path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.trash.lock_root.stat().st_mode & 0o777, 0o700)

    def test_private_lock_errors_and_external_record_io_errors_propagate(self):
        with patch('local_trash.fcntl.flock', side_effect=OSError(errno.EACCES, 'Private detail')):
            with self.assertRaises(OSError) as raised:
                self.trash.cleanup(force=True)
            self.assertEqual(raised.exception.errno, errno.EACCES)
        actual = os.fsync
        def external_io_error(descriptor):
            path = Path('/proc/self/fd/' + str(descriptor)).resolve()
            if path.is_relative_to(self.trash.root):
                raise OSError(errno.EIO, 'Private filesystem detail')
            return actual(descriptor)
        with patch('local_trash.os.fsync', external_io_error):
            with self.assertRaises(OSError) as raised:
                self.trash.retain(self.file, '1' * 32, 'old.txt', self.sha,
                                   'sync-deletion', move=True, now=100)
            self.assertEqual(raised.exception.errno, errno.EIO)
        self.assertEqual(self.file.read_bytes(), b'keep me')

    def test_private_lock_symlinks_and_replaced_directory_are_rejected(self):
        from local_trash import TrashError
        outside = self.base / 'untouched'
        outside.write_text('keep')
        self.trash.lock_path.symlink_to(outside)
        with self.assertRaises(OSError):
            self.trash.cleanup(force=True)
        self.assertEqual(outside.read_text(), 'keep')
        self.trash.lock_path.unlink()
        self.trash.lock_root.rename(self.base / 'old-locks')
        self.trash.lock_root.mkdir()
        with self.assertRaises(TrashError):
            self.trash.cleanup(force=True)
        alias = self.base / 'lock-alias'
        alias.symlink_to(self.trash.lock_root, target_is_directory=True)
        with self.assertRaises(TrashError):
            LocalTrash(self.trash.root, 'documents', self.collection, lock_directory=alias)

    def test_worker_and_manager_exclude_each_other_across_home_contexts(self):
        from tools.verify_trash_locks import exercise
        result = exercise(self.base / 'two-actors')
        self.assertTrue(result['manager_waited_for_worker'])
        self.assertTrue(result['original_file_preserved'])


class RelayedTrashTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary.name)
        self.network = MemoryNetwork()
        self.agents = []
        for name, peer in [('laptop', 'phone'), ('phone', 'laptop')]:
            root = self.base / name / 'documents'
            root.mkdir(parents=True)
            (root / 'keep.txt').write_text('recover this')
            self.agents.append(Agent(name, peer, 'documents', root,
                self.base / name / 'work', None, MemoryClient(self.network),
                allow_apply=True, mode='direct'))
        self.coordinator = Coordinator(PumpingTransport(self.network, self.agents),
                                      self.base / 'server', 'documents',
                                      timeout=3, max_delete_percent=100)
        self.coordinator.baseline()

    def tearDown(self):
        for agent in self.agents:
            agent.close()
        self.temporary.cleanup()

    def test_manual_deletion_recovers_to_source_then_trashes_peer(self):
        (self.agents[0].root / 'keep.txt').unlink()
        report = self.coordinator.cycle(execute=True, confirm='documents')
        self.assertEqual(report['status'], 'converged')
        self.assertEqual(len(report['trash_recovery']['laptop']), 1)
        for agent in self.agents:
            self.assertFalse((agent.root / 'keep.txt').exists())
            recovered = list((agent.trash.root / 'documents').rglob('keep.txt'))
            self.assertEqual(len(recovered), 1)
            self.assertEqual(recovered[0].read_text(), 'recover this')

    def test_failed_local_archive_preserves_surviving_peer_and_baseline(self):
        old_baseline = self.coordinator.baseline_path.read_bytes()
        (self.agents[0].root / 'keep.txt').unlink()
        with patch.object(self.agents[0].trash, 'retain', side_effect=OSError('disk full')):
            with self.assertRaisesRegex(AutomationError, 'disk full'):
                self.coordinator.cycle(execute=True, confirm='documents')
        self.assertEqual((self.agents[1].root / 'keep.txt').read_text(), 'recover this')
        self.assertEqual(self.coordinator.baseline_path.read_bytes(), old_baseline)

    def test_manual_folder_deletion_recovers_nested_files_and_empty_directories(self):
        import shutil
        for agent in self.agents:
            (agent.root / 'folder/empty').mkdir(parents=True)
            (agent.root / 'folder/child.txt').write_text('nested recovery')
        self.coordinator.baseline()
        shutil.rmtree(self.agents[0].root / 'folder')
        report = self.coordinator.cycle(execute=True, confirm='documents')
        self.assertEqual(report['status'], 'converged')
        for agent in self.agents:
            self.assertFalse((agent.root / 'folder').exists())
            recovered = list((agent.trash.root / 'documents').rglob('child.txt'))
            self.assertEqual(recovered[0].read_text(), 'nested recovery')
            self.assertTrue(list((agent.trash.root / 'documents').rglob('empty')))


if __name__ == '__main__':
    unittest.main()
