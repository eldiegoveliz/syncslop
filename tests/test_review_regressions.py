"""Regression checks for packaged startup, deletion review and local recovery."""
from pathlib import Path
import json
import subprocess
import tempfile
import time
import sys
import unittest

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))
from tools.verify_peer_lifecycle import laboratory
from tools.build_desktop_release import base_entries
import peer_installer
from peer_store import PeerError


class ReviewChecks(unittest.TestCase):
    def check_startup(self, entries):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, data in entries.items():
                (root / name).write_bytes(data)
            (root / 'config.json').write_text(json.dumps({
                'private_dir': str(root / 'private'), 'syncslop_root': str(root / 'data')
            }))
            code = ("import sys; sys.path.insert(0, '.'); from peer_app import PeerApplication; "
                    "PeerApplication('config.json')")
            result = subprocess.run([sys.executable, '-I', '-c', code], cwd=root,
                                    capture_output=True, text=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_desktop_runtime(self):
        self.check_startup({Path(k).name: v for k, v in base_entries(SOURCE).items()
                            if k.startswith('app/')})

    def test_peer_bundle(self):
        self.check_startup(peer_installer._source(SOURCE, {}))

    def test_trash_round_trip(self):
        with laboratory() as lab:
            a = lab.engines['a']
            path = lab.write('a', 'record.json', b'original contents')
            lab.scan('a')
            path.unlink()
            lab.scan('a')
            record, = a.store.trash_records()
            a.restore_trash(record['id'])
            self.assertEqual(path.read_bytes(), b'original contents')

    def test_hold_survives_sibling_edit(self):
        with laboratory() as lab:
            for i in range(100):
                lab.write('a', f'f{i}', b'original')
            lab.scan('a')
            lab.start('b')
            lab.sync('a', 'b')
            b = lab.engines['b']
            b.config.pop('deletion_guard', None)  # Use the production defaults.
            for i in range(11):
                lab.file('a', f'f{i}').unlink()
            lab.scan('a')
            lab.sync('a', 'b')
            self.assertEqual(b.status()['held_deletion_count'], 1)
            b = lab.restart('b')
            lab.write('b', 'f0', b'changed')
            lab.scan('b')
            b.apply_pending()
            self.assertEqual(sum(lab.file('b', f'f{i}').exists() for i in range(100)), 100)
            batch, = b.status()['held_deletions']
            self.assertEqual(len(batch['deletions']),10)
            self.assertEqual(b.approve_deletions(batch['id'])['applied'],10)
            self.assertEqual(lab.file('b','f0').read_bytes(),b'changed')

    def test_local_worker_progress(self):
        with laboratory() as lab:
            for i in range(64):
                for device in 'ab':
                    lab.write(device, f'f{i:02}', device.encode())
            lab.write('a', 'z', b'new')
            for device in 'ab':
                lab.scan(device)
            b = lab.engines['b']
            b.set_paused('shared', True)
            lab.start('b')
            lab.sync('a', 'b')
            lab.stop('b')
            b.set_paused('shared', False)
            for _ in range(3):
                b.apply_pending(max_entries=64)
            self.assertTrue(lab.file('b', 'z').exists(), 'Independent file still pending')

    def test_unscanned_edit_requires_new_decision(self):
        with laboratory() as lab:
            for device in 'ab':
                lab.write(device, 'doc', device.encode())
                lab.scan(device)
            lab.start('b')
            lab.sync('a', 'b')
            lab.stop('b')
            b = lab.engines['b']
            heads = b.store.heads('shared', 'doc')
            selected = next(v['id'] for v in heads if v['origin'] == 'a')
            lab.write('b', 'doc', b'new local edit')
            try:
                b.resolve_conflict('shared', 'doc', selected, expected_versions=[v['id'] for v in heads])
            except PeerError:
                pass
            self.assertTrue(b.status()['conflict_count'], 'Conflict vanished before the new edit was reviewed')

    def choose_version(self, winner):
        """Same name, different bytes: b picks one version by its content, whichever is newer."""
        with laboratory() as lab:
            for device in 'ab':
                lab.write(device, 'doc', f'written on {device}'.encode())
                lab.scan(device)
            for device in 'ab':
                lab.start(device)
            lab.sync('a', 'b')
            lab.sync('b', 'a')
            b = lab.engines['b']
            conflict, = b.list_conflicts()
            versions = {v['origin']: v for v in conflict['versions']}
            self.assertEqual({k: v['here'] for k, v in versions.items()}, {'a': False, 'b': True})
            self.assertTrue(all(abs(v['saved_at'] - time.time()) < 600 for v in versions.values()))
            with self.assertRaisesRegex(PeerError, 'versions changed'):
                b.resolve_conflict('shared', 'doc', versions[winner]['id'], expected_versions=[versions['a']['id']])
            self.assertEqual(lab.file('b', 'doc').read_bytes(), b'written on b')

            b.resolve_conflict('shared', 'doc', versions[winner]['id'],
                               expected_versions=[v['id'] for v in conflict['versions']])
            lab.sync('b', 'a')
            lab.engines['a'].apply_pending()
            loser = 'a' if winner == 'b' else 'b'
            for device in 'ab':
                engine = lab.engines[device]
                self.assertEqual(lab.file(device, 'doc').read_bytes(), f'written on {winner}'.encode())
                self.assertEqual(engine.status()['conflict_count'], 0)
                self.assertEqual(len(engine.store.trash_records()), int(device == loser))
            record, = lab.engines[loser].store.trash_records()
            lab.engines[loser].restore_trash(record['id'], 'doc from trash')
            self.assertEqual(lab.file(loser, 'doc from trash').read_bytes(), f'written on {loser}'.encode())

    def test_choosing_the_other_devices_content(self):
        self.choose_version('a')

    def test_choosing_this_devices_content(self):
        self.choose_version('b')


if __name__ == '__main__':
    unittest.main(verbosity=2)
