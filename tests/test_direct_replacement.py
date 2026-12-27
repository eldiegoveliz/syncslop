"""Direct-mode sync keeps a recoverable copy of every file it replaces, not only those it deletes.

Runs against both engines that apply plans: the root engine and the private-server worker.
Temporary folders only; no live data.
"""
import hashlib
import importlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

SOURCE = Path(__file__).resolve().parents[1]


def engine(directory):
    """Import cloud and local_trash from one source tree without disturbing the others."""
    saved = {name: sys.modules.pop(name) for name in ('cloud', 'local_trash') if name in sys.modules}
    sys.path.insert(0, str(directory))
    try:
        cloud = importlib.import_module('cloud')
        trash = importlib.import_module('local_trash')
        return cloud, trash
    finally:
        sys.path.remove(str(directory))
        for name in ('cloud', 'local_trash'):
            sys.modules.pop(name, None)
        sys.modules.update(saved)


def entry(cloud, path, content):
    return cloud.Entry(path=path, kind='file', size=len(content), mtime_ns=1,
                       sha256=hashlib.sha256(content).hexdigest())


class DirectReplacementTest(unittest.TestCase):
    source = SOURCE

    def setUp(self):
        self.cloud, self.trash_module = engine(self.source)
        self.temporary = tempfile.TemporaryDirectory(prefix='syncslop-replacement-')
        self.root = Path(self.temporary.name)
        self.state = self.cloud.State(self.root / 'state.sqlite')
        self.phone, self.laptop, self.staging = (self.root / name for name in ('phone', 'laptop', 'staging'))
        for directory in (self.phone, self.laptop, self.staging):
            directory.mkdir()
        self.trash = self.trash_module.LocalTrash(self.root / 'trash', 'documents', self.phone,
                                                  lock_directory=self.root / 'locks')
        self.plan = self.replace_and_delete()

    def tearDown(self):
        self.state.close()
        self.temporary.cleanup()

    def save(self, device, entries, root):
        entries = tuple(sorted(entries, key=lambda item: item.path))
        result = self.cloud.ScanResult(root=str(root), entries=entries, files=len(entries), directories=0,
                                       bytes=sum(item.size for item in entries), ignored_symlinks=0,
                                       ignored_specials=0, ignored_mounts=0)
        return self.state.save_snapshot(device, 'documents', result)

    def replace_and_delete(self):
        old, deleted = entry(self.cloud, 'replace.txt', b'old'), entry(self.cloud, 'deleted.txt', b'delete me')
        baseline = self.save('baseline', [old, deleted], self.root / 'baseline')
        left = self.save('laptop', [entry(self.cloud, 'replace.txt', b'new')], self.laptop)
        right = self.save('phone', [old, deleted], self.phone)
        plan = self.state.export_plan(self.cloud.build_plan(self.state, 'documents', baseline, left, right)['id'])
        (self.phone / 'replace.txt').write_bytes(b'old')
        (self.phone / 'deleted.txt').write_bytes(b'delete me')
        (self.staging / 'replace.txt').write_bytes(b'new')
        return plan

    def apply(self, trash=True):
        return self.cloud.apply_plan(self.plan, 'phone', self.phone, self.staging, None, execute=True,
                                     confirm=self.plan['id'], delete_mode='direct',
                                     trash=self.trash if trash else None)

    def records(self):
        folder = self.root / 'trash/.syncslop/documents'
        values = [json.loads(path.read_bytes()) for path in folder.glob('*.json') if path.name != 'status.json']
        return {value['reason']: value for value in values}

    def leftovers(self):
        return sorted(path.name for path in self.phone.iterdir() if path.name.endswith('.part'))

    def test_replaced_and_deleted_files_are_both_recoverable(self):
        result = self.apply()
        self.assertEqual(result['applied'], {'put': 1, 'mkdir': 0, 'delete': 1})
        self.assertEqual((self.phone / 'replace.txt').read_bytes(), b'new')
        self.assertFalse((self.phone / 'deleted.txt').exists())
        records = self.records()
        self.assertEqual(set(records), {'sync-deletion', 'sync-replacement'})
        replaced = records['sync-replacement']
        self.assertEqual((replaced['path'], replaced['sha256'], replaced['complete']),
                         ('replace.txt', hashlib.sha256(b'old').hexdigest(), True))
        self.assertEqual((self.root / 'trash' / replaced['payload']).read_bytes(), b'old')
        self.assertEqual((self.root / 'trash' / records['sync-deletion']['payload']).read_bytes(), b'delete me')
        status = json.loads((self.root / 'trash/.syncslop/documents/status.json').read_bytes())
        self.assertEqual(status['entries'], 2)

    def test_replay_after_completion_adds_nothing(self):
        self.apply()
        again = self.apply()
        self.assertEqual(again['applied'], {'put': 0, 'mkdir': 0, 'delete': 0})
        self.assertEqual(len(self.records()), 2)

    def test_replay_after_a_crash_between_copy_and_replace(self):
        original = self.trash.retain
        def crash(*args, **kwargs):
            original(*args, **kwargs)
            raise KeyboardInterrupt('power lost')
        with mock.patch.object(self.trash, 'retain', side_effect=crash):
            with self.assertRaises(KeyboardInterrupt):
                self.apply()
        self.assertEqual((self.phone / 'replace.txt').read_bytes(), b'old')
        self.assertEqual(self.leftovers(), [])
        self.apply()
        self.assertEqual((self.phone / 'replace.txt').read_bytes(), b'new')
        replaced = self.records()['sync-replacement']
        self.assertEqual((self.root / 'trash' / replaced['payload']).read_bytes(), b'old')

    def test_edit_during_the_recovery_copy_refuses_the_replacement(self):
        original = self.trash.retain
        def edited(*args, **kwargs):
            (self.phone / 'replace.txt').write_bytes(b'edited on the phone')
            return original(*args, **kwargs)
        with mock.patch.object(self.trash, 'retain', side_effect=edited):
            with self.assertRaises(self.cloud.CloudError):
                self.apply()
        self.assertEqual((self.phone / 'replace.txt').read_bytes(), b'edited on the phone')
        self.assertEqual(self.leftovers(), [])
        self.assertNotIn('sync-replacement', self.records(), 'no orphaned record for a refused copy')

    def test_edit_after_the_recovery_copy_refuses_the_replacement(self):
        original = self.trash.retain
        def edited(*args, **kwargs):
            value = original(*args, **kwargs)
            (self.phone / 'replace.txt').write_bytes(b'edited just after')
            return value
        with mock.patch.object(self.trash, 'retain', side_effect=edited):
            with self.assertRaises(self.cloud.CloudError):
                self.apply()
        self.assertEqual((self.phone / 'replace.txt').read_bytes(), b'edited just after')
        self.assertEqual(self.leftovers(), [])

    def test_trash_failure_refuses_the_replacement(self):
        failure = self.trash_module.TrashError('Not enough local space for the recovery copy')
        with mock.patch.object(self.trash, 'retain', side_effect=failure):
            with self.assertRaises(self.trash_module.TrashError):
                self.apply()
        self.assertEqual((self.phone / 'replace.txt').read_bytes(), b'old')
        self.assertEqual(self.leftovers(), [])

    def test_low_space_refuses_with_an_accurate_message_and_no_orphan(self):
        usage = self.trash_module.shutil.disk_usage(self.root)
        tight = type(usage)(usage.total, usage.total - 10, 10)
        with mock.patch.object(self.trash_module.shutil, 'disk_usage', return_value=tight):
            with self.assertRaises(self.trash_module.TrashError) as raised:
                self.cloud.apply_plan(self.plan, 'phone', self.phone, self.staging, None, execute=True,
                                      confirm=self.plan['id'], delete_mode='direct', trash=self.trash)
        self.assertIn('the sync change remains pending', str(raised.exception))
        self.assertNotIn('deletion', str(raised.exception))
        self.assertEqual((self.phone / 'replace.txt').read_bytes(), b'old')
        self.assertNotIn('sync-replacement', self.records())
        self.assertEqual(self.leftovers(), [])

    def test_replacement_records_expire_like_deletions(self):
        self.apply()
        replaced = self.records()['sync-replacement']
        self.assertEqual(self.trash.cleanup(now=replaced['expires_at'] - 1, force=True), 0)
        self.assertEqual(self.trash.cleanup(now=replaced['expires_at'], force=True), 2)
        self.assertEqual(self.records(), {})

    def test_without_trash_direct_mode_is_unchanged(self):
        self.apply(trash=False)
        self.assertEqual((self.phone / 'replace.txt').read_bytes(), b'new')
        self.assertEqual(self.records(), {})


class WorkerDirectReplacementTest(DirectReplacementTest):
    source = SOURCE / 'worker'

