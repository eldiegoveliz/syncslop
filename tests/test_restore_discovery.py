"""Exercise legacy worker restore discovery with real inotify and local files."""
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

import device_agent
from device_agent import MultiAgent, load_config
from tests.test_automation import MemoryClient, MemoryNetwork


class RestoreDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='syncslop-restore-discovery-')
        self.addCleanup(self.temporary.cleanup)
        self.home = Path(self.temporary.name)
        self.roots = {}
        for collection in ('downloads', 'documents'):
            root = self.home / 'files' / collection
            (root / 'stable/deep').mkdir(parents=True)
            (root / 'stable/deep/keep.txt').write_text('unchanged')
            self.roots[collection] = root
        root = self.roots['downloads']
        (root / 'Syncslop-test/Another_test').mkdir(parents=True)
        (root / 'Syncslop-test/Another_test/original.jpg').write_bytes(b'original')
        self.config = self.home / 'config.json'
        self.config.write_text(json.dumps({'version': 1, 'device': 'phone', 'peer': 'laptop',
            'collections': {name: {'root': str(root), 'mode': 'direct', 'exclude': []}
                            for name, root in self.roots.items()}}))
        self.network = MemoryNetwork()
        self.agents = []
        self.addCleanup(self.close_agents)
        self.agent = self.new_agent()
        self.finish()
        self.network.queues.clear()

    def new_agent(self):
        agent = MultiAgent(load_config(self.config), self.home / 'work', MemoryClient(self.network))
        self.agents.append(agent)
        return agent

    def close_agents(self):
        for agent in self.agents:
            agent.close()

    def finish(self, limit=1):
        for _ in range(100):
            self.agent.publish_changes()
            self.assertLessEqual(self.agent.recover_changes(limit), limit)
            self.agent.publish_changes()
            if not self.agent.agent_db.execute('SELECT 1 FROM recovery_directories LIMIT 1').fetchone():
                return
        self.fail('bounded fixture recovery did not finish')

    def changes(self):
        return {(event['collection'], item['path'], item['action'])
            for _, data in self.network.queues.get('coordinator', [])
            for event in [json.loads(data)] for item in event['changes']}

    def pending(self):
        return set(self.agent.agent_db.execute('SELECT collection,path,action FROM pending_path_changes'))

    def test_delete_keeps_parent_other_branches_and_other_collection_watches(self):
        watches = dict(self.agent.watcher.paths)
        shutil.rmtree(self.roots['downloads'] / 'Syncslop-test/Another_test')
        with patch.object(device_agent.os, 'scandir', side_effect=AssertionError('delete enumerated tree')):
            events = self.agent.publish_changes()
        expected = {key: value for key, value in watches.items()
                    if not (key[0] == 'downloads' and key[1].startswith('Syncslop-test/Another_test'))}
        self.assertEqual(self.agent.watcher.paths, expected)
        self.assertFalse(self.agent.agent_db.execute('SELECT 1 FROM coverage_gaps').fetchone())
        self.assertFalse(self.agent.agent_db.execute('SELECT 1 FROM recovery_directories').fetchone())
        self.assertIn(('downloads', 'Syncslop-test/Another_test/original.jpg', 'delete'), self.changes())
        self.assertTrue(events)

    def test_move_populated_tree_recovers_only_moved_branch(self):
        stable = {key: value for key, value in self.agent.watcher.paths.items()
                  if key[0] == 'documents' or key[1].startswith('stable')}
        root = self.roots['downloads']
        (root / 'Syncslop-test/Another_test').rename(root / 'Syncslop-test/moved')
        (root / 'Syncslop-test/moved/deep').mkdir()
        (root / 'Syncslop-test/moved/deep/copied.jpg').write_bytes(b'populated before poll')
        self.agent.publish_changes()
        self.assertEqual({key: self.agent.watcher.paths[key] for key in stable}, stable)
        self.assertFalse(self.agent.agent_db.execute('SELECT 1 FROM coverage_gaps').fetchone())
        self.finish()
        self.assertIn(('downloads', 'Syncslop-test/moved/deep/copied.jpg', 'upsert'), self.changes())
        self.assertIn(('downloads', 'Syncslop-test/Another_test/original.jpg', 'delete'), self.changes())
        self.assertIn(('downloads', 'Syncslop-test/moved/deep'), self.agent.watcher.paths)

    def test_populated_copy_before_poll_discovers_every_nested_file(self):
        source = self.home / 'restore/Another_test/deep'
        source.mkdir(parents=True)
        (source / 'image.jpg').write_bytes(b'copied before first poll')
        shutil.copytree(source.parent, self.roots['downloads'] / 'Syncslop-test/copied')
        self.agent.publish_changes()
        self.finish()
        self.assertIn(('downloads', 'Syncslop-test/copied/deep/image.jpg', 'upsert'), self.changes())

    def test_scan_preserves_unpublished_creation_deletion_and_pending_restart(self):
        root = self.roots['downloads']
        # An actual lost-coverage state permits changes before watch registration.
        self.agent.watcher.rebuild()
        self.agent.add_coverage_gaps(self.agent.direct_collections, 'fixture lost coverage')
        shutil.rmtree(root / 'Syncslop-test/Another_test')
        (root / 'Syncslop-test/restored/deep').mkdir(parents=True)
        (root / 'Syncslop-test/restored/deep/image.jpg').write_bytes(b'restored')
        snapshot = self.agent.handlers['downloads'].scan()['snapshot']
        self.agent.refresh_path_index('downloads', snapshot)
        created = ('downloads', 'Syncslop-test/restored/deep/image.jpg', 'upsert')
        deleted = ('downloads', 'Syncslop-test/Another_test/original.jpg', 'delete')
        self.assertIn(created, self.pending())
        self.assertIn(deleted, self.pending())
        first = self.agent
        first.close()
        self.agents.remove(first)
        self.agent = self.new_agent()
        self.assertIn(created, self.pending())
        self.assertIn(deleted, self.pending())
        self.finish()
        self.assertIn(created, self.changes())
        self.assertIn(deleted, self.changes())
        self.network.queues.clear()
        for _ in range(2):
            snapshot = self.agent.handlers['downloads'].scan()['snapshot']
            self.agent.refresh_path_index('downloads', snapshot)
            self.finish()
            self.assertEqual(self.changes(), set())

    def test_scan_preserves_ctime_check_for_same_size_and_mtime_change(self):
        path = self.roots['downloads'] / 'stable/deep/keep.txt'
        before = path.stat()
        self.agent.watcher.rebuild()
        self.agent.add_coverage_gaps(self.agent.direct_collections, 'fixture lost coverage')
        path.write_text('different')
        self.assertEqual(path.stat().st_size, before.st_size)
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.assertNotEqual(path.stat().st_ctime_ns, before.st_ctime_ns)
        snapshot = self.agent.handlers['downloads'].scan()['snapshot']
        self.agent.refresh_path_index('downloads', snapshot)
        self.finish()
        self.assertIn(('downloads', 'stable/deep/keep.txt', 'upsert'), self.changes())

    def test_scan_preserves_creation_after_empty_baseline_and_restart(self):
        root = self.roots['downloads']
        for path in root.iterdir():
            shutil.rmtree(path)
        self.finish()
        self.assertEqual(self.agent.index_count('downloads'), 0)
        first = self.agent
        first.close()
        self.agents.remove(first)
        self.agent = self.new_agent()
        self.finish()
        (root / 'restored/deep').mkdir(parents=True)
        (root / 'restored/deep/image.jpg').write_bytes(b'new in previously empty collection')
        snapshot = self.agent.handlers['downloads'].scan()['snapshot']
        self.agent.refresh_path_index('downloads', snapshot)
        self.assertIn(('downloads', 'restored/deep/image.jpg', 'upsert'), self.pending())


if __name__ == '__main__':
    unittest.main(verbosity=2)
