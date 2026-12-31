#!/usr/bin/env python3
"""Prove bounded phone watch startup and recovery with real inotify and workers."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))
import device_agent
import device_manager
from tests.test_automation import MemoryClient, MemoryNetwork
from tests._test_releases import SignedReleaseFixture


class WatchStartupProof(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='syncslop-watch-startup-')
        self.home = Path(self.temporary.name)
        self.root = self.home / 'files/documents'
        self.root.mkdir(parents=True)
        self.config = self.home / 'config.json'
        self.config.write_text(json.dumps({'version': 1, 'device': 'phone', 'peer': 'laptop',
            'collections': {'documents': {'root': str(self.root), 'mode': 'direct',
                                        'exclude': ['ignored', '*.backup']}}}))
        self.agents = []

    def tearDown(self):
        for agent in reversed(self.agents):
            agent.close()
        self.temporary.cleanup()

    def agent(self):
        agent = device_agent.MultiAgent(device_agent.load_config(self.config),
            self.home / 'work', MemoryClient(MemoryNetwork()), allow_apply=True)
        self.agents.append(agent)
        return agent

    def poll(self, agent):
        changes, gaps = agent.watcher.poll()
        agent.add_coverage_gaps(gaps, 'proof watcher gap')
        agent.record_path_changes(changes)
        return changes, gaps

    def finish(self, agent, limit=1):
        for _ in range(500):
            self.poll(agent)
            self.assertLessEqual(agent.recover_changes(limit), limit)
            self.poll(agent)
            if agent.agent_db.execute('SELECT count(*) FROM recovery_directories').fetchone()[0] == 0:
                self.assertEqual(agent.agent_db.execute('SELECT count(*) FROM coverage_gaps').fetchone()[0], 0)
                return
        self.fail('bounded registration/recovery did not finish')

    def pending(self, agent):
        return dict(agent.agent_db.execute('SELECT path,action FROM pending_path_changes'))

    def baseline(self, agent):
        agent.refresh_path_index('documents', agent.handlers['documents'].scan()['snapshot'])
        self.finish(agent)
        with agent.agent_db:
            agent.agent_db.execute('DELETE FROM pending_path_changes')

    def test_constructor_never_enumerates_tree(self):
        (self.root / 'existing/deep').mkdir(parents=True)
        with (patch.object(device_agent.os, 'walk', side_effect=AssertionError('unbounded os.walk')),
              patch.object(device_agent.os, 'scandir', side_effect=AssertionError('constructor enumerated tree'))):
            agent = self.agent()
        self.assertEqual(set(agent.watcher.paths), {('documents', '')})
        self.assertEqual(list(agent.agent_db.execute('SELECT collection,path FROM recovery_directories')),
                         [('documents', '')])
        self.assertEqual(list(agent.agent_db.execute('SELECT collection FROM coverage_gaps')),
                         [('documents',)])

    def test_new_tree_registration_and_exclusions(self):
        (self.root / 'existing/deep').mkdir(parents=True)
        (self.root / 'existing/deep/original.txt').write_text('original')
        (self.root / 'ignored/deep').mkdir(parents=True)
        (self.root / 'ignored/deep/private.txt').write_text('excluded')
        (self.root / 'hidden.backup').mkdir()
        (self.root / 'linked').symlink_to(self.home, target_is_directory=True)
        agent = self.agent()
        self.finish(agent)
        self.assertEqual(set(agent.watcher.paths), {
            ('documents', ''), ('documents', 'existing'), ('documents', 'existing/deep')})
        self.assertNotIn('ignored/deep/private.txt', self.pending(agent))
        self.assertNotIn('linked', self.pending(agent))
        (self.root / 'existing/deep/later.txt').write_text('later')
        self.assertIn('existing/deep/later.txt', {item['path'] for item in self.poll(agent)[0]})

    def test_changes_during_registration_preserve_pending_paths(self):
        (self.root / 'existing/deep').mkdir(parents=True)
        (self.root / 'existing/deep/changed.txt').write_text('old')
        (self.root / 'existing/deep/deleted.txt').write_text('delete')
        first = self.agent()
        self.baseline(first)
        first.close()
        self.agents.remove(first)
        agent = self.agent()
        agent.add_pending_changes([{'collection': 'documents', 'path': 'held-delete.txt', 'action': 'delete'},
                                  {'collection': 'documents', 'path': 'held-upsert.txt', 'action': 'upsert'}])
        self.assertEqual(agent.recover_changes(1), 1)
        self.assertNotIn(('documents', 'existing/deep'), agent.watcher.paths)
        (self.root / 'existing/deep/changed.txt').write_text('changed before registration')
        (self.root / 'existing/deep/deleted.txt').unlink()
        (self.root / 'existing/deep/new.txt').write_text('new before registration')
        self.finish(agent)
        pending = self.pending(agent)
        self.assertEqual(pending['existing/deep/changed.txt'], 'upsert')
        self.assertEqual(pending['existing/deep/deleted.txt'], 'delete')
        self.assertEqual(pending['existing/deep/new.txt'], 'upsert')
        self.assertEqual(pending['held-delete.txt'], 'delete')
        self.assertEqual(pending['held-upsert.txt'], 'upsert')

    def test_created_moved_deleted_directories(self):
        agent = self.agent()
        self.baseline(agent)
        (self.root / 'created/deep').mkdir(parents=True)
        (self.root / 'created/deep/keep.txt').write_text('created subtree')
        self.finish(agent)
        self.assertEqual(self.pending(agent)['created/deep/keep.txt'], 'upsert')
        (self.root / 'created').rename(self.root / 'moved')
        (self.root / 'moved/deep/keep.txt').write_text('changed during move')
        self.finish(agent)
        pending = self.pending(agent)
        self.assertEqual(pending['created/deep/keep.txt'], 'delete')
        self.assertEqual(pending['moved/deep/keep.txt'], 'upsert')
        self.assertIn(('documents', 'moved/deep'), agent.watcher.paths)
        self.assertNotIn(('documents', 'created/deep'), agent.watcher.paths)
        (self.root / 'moved/deep/keep.txt').unlink()
        (self.root / 'moved/deep').rmdir()
        (self.root / 'moved').rmdir()
        self.finish(agent)
        self.assertEqual(self.pending(agent)['moved/deep/keep.txt'], 'delete')
        self.assertEqual(set(agent.watcher.paths), {('documents', '')})

    def test_gap_restarts_an_in_progress_recovery(self):
        (self.root / 'existing/deep').mkdir(parents=True)
        for number in range(3):
            (self.root / f'existing/deep/file-{number}.txt').write_text('old')
        agent = self.agent()
        self.baseline(agent)
        agent.add_coverage_gaps(['documents'], 'first gap')
        agent.recover_changes(2)
        self.assertTrue(agent.recovery_iterators)
        agent.watcher.rebuild()
        agent.add_coverage_gaps(['documents'], 'second gap during registration')
        self.assertFalse(agent.recovery_iterators)
        self.assertEqual(list(agent.agent_db.execute('SELECT path FROM recovery_directories')), [('',)])
        (self.root / 'existing/deep/file-0.txt').write_text('changed while unwatched')
        self.finish(agent)
        self.assertEqual(self.pending(agent)['existing/deep/file-0.txt'], 'upsert')
        self.assertIn(('documents', 'existing/deep'), agent.watcher.paths)

    def test_snapshot_does_not_claim_unregistered_tree_coverage(self):
        (self.root / 'existing/deep').mkdir(parents=True)
        (self.root / 'existing/deep/keep.txt').write_text('unchanged')
        agent = self.agent()
        snapshot = agent.handlers['documents'].scan()['snapshot']
        agent.refresh_path_index('documents', snapshot)
        self.assertTrue(agent.agent_db.execute('SELECT 1 FROM coverage_gaps').fetchone())
        self.assertTrue(agent.agent_db.execute('SELECT 1 FROM recovery_directories').fetchone())
        self.finish(agent)
        self.assertIn(('documents', 'existing/deep'), agent.watcher.paths)
        self.assertEqual(self.pending(agent), {})

    def test_excluded_entries_also_consume_recovery_budget(self):
        for number in range(30):
            (self.root / f'file-{number}.backup').write_text('excluded')
        agent = self.agent()
        self.assertEqual(agent.recover_changes(1), 1)
        self.assertTrue(agent.recovery_iterators)
        self.assertTrue(agent.agent_db.execute('SELECT 1 FROM coverage_gaps').fetchone())
        self.finish(agent)
        self.assertEqual(self.pending(agent), {})

    def test_overflow_discards_old_watches_and_recovers(self):
        (self.root / 'existing/deep').mkdir(parents=True)
        (self.root / 'existing/deep/keep.txt').write_text('old')
        agent = self.agent()
        self.baseline(agent)
        overflow = agent.watcher.EVENT.pack(-1, agent.watcher.OVERFLOW, 0, 0)
        with patch.object(device_agent.os, 'read', side_effect=[overflow, BlockingIOError()]):
            changes, gaps = agent.watcher.poll()
        self.assertEqual(changes, [])
        self.assertEqual(gaps, {'documents'})
        self.assertEqual(set(agent.watcher.paths), {('documents', '')})
        agent.add_coverage_gaps(gaps, 'actual overflow event')
        (self.root / 'existing/deep/keep.txt').write_text('changed during overflow')
        self.finish(agent)
        self.assertEqual(self.pending(agent)['existing/deep/keep.txt'], 'upsert')
        self.assertIn(('documents', 'existing/deep'), agent.watcher.paths)

    def test_manager_keeps_newer_embedded_implementation(self):
        releases = self.home / '.local/share/syncslop/agent/releases'
        bundle = releases / 'fixture'
        bundle.mkdir(parents=True)
        source = bundle / 'device_manager.py'
        manager = device_manager.DeviceManager('phone', 'http://127.0.0.1:9', self.home)
        manager.state['bundle'] = str(bundle)
        manager.save()
        source.write_text('MANAGED_VERSION = ' + str(device_manager.MANAGED_VERSION - 1)
                          + '\nraise AssertionError("older manager executed")\n')
        selected = device_manager.manager_for('phone', manager.server, self.home)
        self.assertIs(type(selected), device_manager.DeviceManager)
        with patch.object(device_manager, 'public_key', return_value={'fixture': True}):
            runner = selected.runner()
        self.assertNotEqual(runner, source)
        self.assertIn('MANAGED_VERSION = ' + str(device_manager.MANAGED_VERSION), runner.read_text())
        for version in (device_manager.MANAGED_VERSION, device_manager.MANAGED_VERSION + 1):
            source.write_text('MANAGED_VERSION = ' + str(version) + '\nclass DeviceManager:\n'
                              ' def __init__(self,*args):self.selected_version=MANAGED_VERSION\n')
            with patch.object(device_manager, 'public_key', return_value={'fixture': True}):
                selected = device_manager.manager_for('phone', manager.server, self.home)
            self.assertEqual(selected.selected_version, version)

    def test_real_manager_health_precedes_slow_recovery(self):
        fixture = SignedReleaseFixture()
        self.addCleanup(fixture.cleanup)
        (self.root / 'existing/deep').mkdir(parents=True)
        (self.root / 'existing/deep/keep.txt').write_text('unchanged')
        bundle = self.home / 'fixture-agent'
        bundle.mkdir()
        gate, visited = self.home / 'continue-recovery', self.home / 'recovery-visited'
        delivered = self.home / 'delivered-event.json'
        wrapper = ('AGENT_VERSION = ' + str(device_agent.AGENT_VERSION) + '\nimport sys,time\nfrom pathlib import Path\n'
            + 'sys.path.insert(0,' + repr(str(SOURCE)) + ')\nimport device_agent\n'
            + 'from tests.test_automation import MemoryClient,MemoryNetwork\n'
            + 'device_agent.Client=lambda *args,**kwargs:MemoryClient(MemoryNetwork())\n'
            + '_send=MemoryClient.send\n'
            + 'def sent(self,source,destination,file,relative_path=None):\n'
            + ' result=_send(self,source,destination,file,relative_path)\n'
            + ' if relative_path.startswith("events/"):Path(' + repr(str(delivered)) + ').write_bytes(Path(file).read_bytes())\n'
            + ' return result\nMemoryClient.send=sent\n'
            + '_scandir=device_agent.os.scandir\n'
            + 'def delayed(path):\n'
            + ' if Path(path)==Path(' + repr(str(self.root)) + '):\n'
            + '  Path(' + repr(str(visited)) + ').touch()\n'
            + '  while not Path(' + repr(str(gate)) + ').exists():time.sleep(.05)\n'
            + ' return _scandir(path)\n'
            + 'device_agent.os.scandir=delayed\ndevice_agent.main()\n')
        (bundle / 'device_agent.py').write_text(wrapper)
        key = self.home / 'fixture-key'
        key.write_text('Not a real SSH key')
        key.chmod(0o600)
        work = self.home / 'real-work'
        argv = [sys.executable, str(bundle / 'device_agent.py'), '--config', str(self.config),
                '--work', str(work), '--host', '127.0.0.1', '--key', str(key),
                '--interval', '.5', '--idle-interval', '.5', 'run']
        manager = device_manager.DeviceManager('phone', 'http://127.0.0.1:9', self.home)
        manager.state.update(bundle=str(bundle), config=str(self.config), argv=argv, boot_ready=16)
        manager.save()
        started = time.monotonic()
        try:
            manager.start()
            elapsed = time.monotonic() - started
            self.assertLess(elapsed, 5)
            self.assertFalse(gate.exists())
            report = manager.probe()
            self.assertTrue(report['running'], report)
            self.assertEqual(report['agent_version'], device_agent.AGENT_VERSION)
            health = json.loads((work / 'worker-status.json').read_text())
            self.assertEqual(health['pid'], manager.running())
            self.assertEqual(json.loads((work / 'worker-startup.json').read_text())['phase'], 'ready')
            self.assertEqual((self.root / 'existing/deep/keep.txt').read_text(), 'unchanged')
            deadline = time.monotonic() + 5
            while not visited.exists() and time.monotonic() < deadline:
                time.sleep(.05)
            self.assertTrue(visited.exists(), 'real worker never reached its recovery queue')
            self.assertFalse(gate.exists())
            with closing(sqlite3.connect(work / 'agent.sqlite')) as database, database:
                self.assertTrue(database.execute('SELECT 1 FROM coverage_gaps').fetchone())
                self.assertTrue(database.execute('SELECT 1 FROM recovery_directories').fetchone())
                gate.touch()
                deadline = time.monotonic() + 5
                while database.execute('SELECT 1 FROM coverage_gaps').fetchone() and time.monotonic() < deadline:
                    time.sleep(.05)
                self.assertIsNone(database.execute('SELECT 1 FROM coverage_gaps').fetchone())
            (self.root / 'existing/deep/after-ready.txt').write_text('nested watch is active')
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if delivered.exists() and any(item['path'] == 'existing/deep/after-ready.txt'
                        for item in json.loads(delivered.read_text())['changes']):
                    break
                time.sleep(.05)
            else:
                self.fail('nested change did not pass through the real worker publisher')
            print(json.dumps({'real_health_gate_seconds': round(elapsed, 3),
                              'slow_tree_recovery_gate_closed_at_readiness': True,
                              'post_ready_recovery_and_nested_publication': 'passed'}), flush=True)
        finally:
            gate.touch()
            manager.stop()


def main():
    unittest.main(module=__name__, verbosity=2)


if __name__ == '__main__':
    main()
