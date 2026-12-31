"""Git's own files never sync, and starting to ignore them never deletes any.

The bridge half runs the released worker unchanged: it still reports every .git
path, so the server alone must keep them out of its queue, plans and conflicts.
"""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

from automation import AutomationError, Coordinator
import bridge_conflicts
from cloud import GIT_PATH_SQL, is_git_path
from peer_engine import PeerEngine
import peer_store
from scheduler import Scheduler, report_delay
import sync_status
from tests import test_phone_relay
from tests.released_worker import device_agent
from tests.test_automation import MemoryClient, MemoryNetwork, PumpingTransport
from tests.test_peer_reliability import installed, settle, tombstones
from tools.verify_peer_lifecycle import laboratory
from tools.verify_peer_vault import archive_rows, vault_laboratory

FOLDER = 'documents'
IGNORED = ('.git', '.git/config', 'a/.git', 'a/.git/refs/heads/main', 'a/.GIT/index', 'a/b/.git/modules/c/HEAD')
ORDINARY = ('.gitignore', 'a/.gitattributes', '.gitmodules', '.github/workflows/check.yml', 'a.git/HEAD',
            'a/git/b', 'a/.git.bak', 'x.git', 'a/%.git_/b')


@contextmanager
def older_release():
    """Run the server and the standalone engine as they were before Git was ignored."""
    never = lambda path: False
    with (patch('automation.is_git_path', never), patch('scheduler.is_git_path', never),
          patch('bridge_conflicts.is_git_path', never), patch('sync_status.is_git_path', never),
          patch('cloud.GIT_PATH_SQL', '0'), patch('scheduler.GIT_PATH_SQL', '0'),
          patch('peer_engine.is_git_path', never), patch('peer_store.is_git_path', never),
          patch('peer_engine.GIT_PATH_SQL', '0'), patch('peer_store.GIT_PATH_SQL', '0')):
        yield


class GitPathTests(unittest.TestCase):
    def test_only_git_components_match_in_python_and_sql(self):
        for function, sql in ((is_git_path, GIT_PATH_SQL), (peer_store.is_git_path, peer_store.GIT_PATH_SQL)):
            db = sqlite3.connect(':memory:')
            for paths, expected in ((IGNORED, True), (ORDINARY, False)):
                for path in paths:
                    self.assertIs(function(path), expected, path)
                    self.assertEqual(bool(db.execute(f'SELECT {sql} FROM (SELECT ? AS path)', (path,)).fetchone()[0]),
                                     expected, path)
            db.close()


class BridgeTests(unittest.TestCase):
    CONFLICTS = ('project/.git/refs/remotes/origin/main', 'project/.git/refs/heads/main',
                 'project/.git/logs/refs/heads/main', 'project/.git/index', 'worktree/.git')

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base, self.network, self.agents = Path(temporary.name), MemoryNetwork(), {}
        for device, peer in (('laptop', 'phone'), ('phone', 'laptop')):
            root = self.root(device)
            root.mkdir(parents=True)
            config = {'device': device, 'peer': peer, 'collections': {FOLDER: {
                'root': root, 'mode': 'direct', 'exclude': (), 'quarantine': None}}}
            agent = device_agent.MultiAgent(config, self.base / device / 'work',
                                            MemoryClient(self.network), allow_apply=True)
            self.addCleanup(agent.close)
            self.agents[device] = agent
        self.transport = PumpingTransport(self.network, list(self.agents.values()))
        self.work = self.base / 'server'

    def root(self, device):
        return self.base / device / FOLDER

    def write(self, device, path, text):
        target = self.root(device) / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)

    def both(self, path, text='agreed'):
        for device in self.agents:
            self.write(device, path, text)

    def files(self, git=None):
        return {(device, path.relative_to(self.root(device)).as_posix()): path.read_bytes()
                for device in self.agents for path in sorted(self.root(device).rglob('*')) if path.is_file()
                and (git is None or is_git_path(path.relative_to(self.root(device)).as_posix()) == git)}

    def coordinator(self, **options):
        return Coordinator(self.transport, self.work, FOLDER, timeout=5, **options)

    def scheduler(self, auto=True):
        scheduler = Scheduler(self.transport, self.work, [FOLDER], timeout=5,
                              auto_approve_deletions=[FOLDER] if auto else ())
        self.addCleanup(scheduler.close)
        return scheduler

    def rows(self, table):
        with sqlite3.connect(self.work / 'scheduler.sqlite') as db:
            rows = {row[0] for row in db.execute(f'SELECT path FROM {table}')}
        db.close()
        return rows

    def step(self, scheduler, now=None):
        """One turn of the scheduler's own loop."""
        paths = scheduler.next_paths(FOLDER, now)
        if not paths:
            return None
        try:
            report = scheduler.cycle(FOLDER, paths)
        except AutomationError as error:
            scheduler.recover_failure(FOLDER, paths, error)
            return 'error'
        delay = report_delay(report['status'])
        if report['status'] == 'converged':
            scheduler.complete_paths(FOLDER, paths)
        elif delay is None:
            scheduler.defer_blocked(FOLDER, paths, report)
        else:
            scheduler.delay_paths(FOLDER, paths, delay)
        return report['status']

    def drain(self, scheduler, turns=40):
        """Let the workers report changes and run until nothing is queued."""
        for _ in range(turns):
            for agent in self.agents.values():
                agent.recover_changes(500)
                agent.publish_changes()
            scheduler.receive_events()
            if self.step(scheduler, time.time() + 86400) is None and not self.rows('pending_paths'):
                return
        self.fail(f"still queued: {self.rows('pending_paths')}")

    def leave_older_history(self):
        """A baseline that tracks Git, five Git conflicts and one ordinary conflict."""
        for path in self.CONFLICTS + ('project/.git/HEAD', 'project/main.py', 'note.txt'):
            self.both(path)
        with older_release():
            self.coordinator().baseline()
            for path in self.CONFLICTS + ('note.txt',):
                self.write('laptop', path, 'laptop edit')
                self.write('phone', path, 'phone edit')
            scheduler = self.scheduler()
            scheduler.schedule_paths(FOLDER, self.CONFLICTS + ('note.txt',), 0)
            for _ in range(12):
                self.step(scheduler, time.time() + 86400)
            with scheduler.db:
                scheduler.db.execute("INSERT INTO ignored_large_files VALUES (?,'project/.git/objects/pack/p.pack',1)", (FOLDER,))
            self.assertEqual(bridge_conflicts.list_conflicts(self.work, FOLDER)['total'], 6)
            scheduler.close()

    def test_upgrade_stops_five_git_conflicts_and_keeps_the_ordinary_one(self):
        self.leave_older_history()
        # The web service may restart before the scheduler has migrated its queue.
        self.assertEqual([item['path'] for item in bridge_conflicts.list_conflicts(self.work, FOLDER)['items']], ['note.txt'])
        before = self.files()
        scheduler = self.scheduler()
        for table in ('pending_paths', 'path_failures', 'sync_attempts'):
            self.assertEqual(self.rows(table), {'note.txt'}, table)
        self.assertEqual(self.rows('ignored_large_files'), set())
        (self.base / 'offer.json').write_text(json.dumps({'oversized_files': [[FOLDER, 'project/.git/objects/pack/p.pack', 2_000_000_000]]}))
        self.assertNotIn('.git', json.dumps(sync_status.read_issues(self.work, self.base)))
        self.assertEqual(self.step(scheduler, time.time() + 86400), 'conflict')
        items = bridge_conflicts.list_conflicts(self.work, FOLDER)['items']
        self.assertEqual([(item['path'], item['reason'], item['action']) for item in items],
                         [('note.txt', 'both_changed', 'both')])
        self.assertEqual(self.files(), before)

    def test_old_baseline_never_becomes_a_deletion(self):
        self.leave_older_history()
        self.both('note.txt')
        # Tracked by the old baseline and now present on one device only.
        for path in ('project/.git/HEAD', 'worktree/.git'):
            (self.root('laptop') / path).unlink()
        kept = self.files(git=True)
        self.drain(self.scheduler())
        self.assertEqual(self.coordinator().cycle(execute=True, confirm=FOLDER)['status'], 'converged')
        self.assertEqual(self.files(git=True), kept)
        self.assertFalse([item for item in json.loads(self.coordinator().baseline_path.read_bytes())['entries']
                          if is_git_path(item['path'])])
        # Going back to the older server may report conflicts again, never deletions.
        with older_release():
            self.coordinator().cycle(execute=True, confirm=FOLDER)
            plan = max((self.work / 'collections' / FOLDER / 'runs').glob('*/plan.json'), key=lambda p: p.stat().st_mtime_ns)
            self.assertFalse([item for item in json.loads(plan.read_bytes())['operations'] if item['action'] == 'quarantine'])
        for name, content in kept.items():
            self.assertEqual(self.files(git=True)[name], content)

    def test_ordinary_files_and_git_named_settings_still_sync(self):
        self.coordinator().baseline()
        scheduler = self.scheduler()
        for path in ('new/.git/HEAD', 'new/sub/.git', 'new/.git/objects/aa/bb'):
            self.write('phone', path, 'metadata')
        ordinary = ('new/.gitignore', 'new/.gitmodules', 'new/.github/workflows/check.yml', 'new/sub/code.py', 'bare.git/HEAD')
        for path in ordinary:
            self.write('phone', path, path)
        self.drain(scheduler)
        for path in ordinary:
            self.assertEqual((self.root('laptop') / path).read_text(), path)
        self.assertFalse([name for name in self.files(git=True) if name[0] == 'laptop'])
        (self.root('phone') / 'new/.gitignore').unlink()
        self.drain(scheduler)
        self.assertFalse((self.root('laptop') / 'new/.gitignore').exists())
        # The path events alone never start a job.
        scheduler.schedule_paths(FOLDER, ['new/.git/HEAD', {'path': 'new/.git', 'action': 'delete'}], 0)
        self.assertEqual(self.rows('pending_paths'), set())

    def test_deleting_a_project_keeps_the_other_devices_history_and_finishes(self):
        for path in ('code/app/main.py', 'code/app/.git/HEAD', 'code/app/lib/util.py', 'code/app/lib/.git', 'code/other.txt'):
            self.both(path)
        for old_baseline in (True, False):
            with self.subTest(old_baseline=old_baseline):
                if old_baseline:
                    with older_release():
                        self.coordinator().baseline()
                    scheduler = self.scheduler()
                    self.drain(scheduler)
                else:
                    for path in ('code/app/main.py', 'code/app/lib/util.py'):
                        self.both(path)
                    self.drain(scheduler)
                shutil.rmtree(self.root('laptop') / 'code/app')
                self.drain(scheduler)
                phone = {path for device, path in self.files() if device == 'phone'}
                self.assertEqual(phone, {'code/app/.git/HEAD', 'code/app/lib/.git', 'code/other.txt'})
                self.assertEqual(self.rows('path_failures'), set())
                # The folder kept on the phone does not come back on the laptop.
                self.assertFalse((self.root('laptop') / 'code/app').exists())
                self.assertEqual(self.coordinator().load_pending_deletion(), None)

    def test_held_deletion_review_is_rebuilt_without_git(self):
        paths = [f'project/file{index}' for index in range(4)] + ['project/.git/HEAD', 'keep']
        for path in paths:
            self.both(path)
        with older_release():
            self.coordinator().baseline()
            scheduler = self.scheduler(auto=False)
            for path in paths[:-1]:
                (self.root('laptop') / path).unlink()
            scheduler.schedule_paths(FOLDER, [{'path': path, 'action': 'delete'} for path in paths[:-1]], 0)
            self.assertEqual(self.step(scheduler), 'approval-required')
            held = self.coordinator().pending_deletions()
            self.assertIn('project/.git/HEAD', [item['path'] for item in held['deletions']])
            self.coordinator().approve_deletions(held['plan_id'], held['plan_id'])
            scheduler.close()
        scheduler = self.scheduler(auto=False)
        # The old approval named Git data, so it does not carry over.
        self.assertEqual(self.step(scheduler, time.time() + 86400), 'approval-required')
        held = self.coordinator().pending_deletions()
        self.assertEqual([item['path'] for item in held['deletions']], paths[:4])
        self.coordinator().approve_deletions(held['plan_id'], held['plan_id'])
        self.assertEqual(self.step(scheduler, time.time() + 86400), 'converged')
        self.assertEqual({path for device, path in self.files() if device == 'phone'}, {'project/.git/HEAD', 'keep'})

    def test_command_line_cycle_also_discards_a_plan_that_names_git(self):
        self.both('.git/HEAD')
        self.both('keep')
        with older_release():
            self.coordinator().baseline()
            (self.root('laptop') / '.git/HEAD').unlink()
            report = self.coordinator().cycle(execute=True, confirm=FOLDER, paths=['.git/HEAD'])
            self.assertEqual(report['status'], 'approval-required')
            self.coordinator().approve_deletions(report['plan_id'], report['plan_id'])
        self.assertEqual(self.coordinator().cycle(execute=True, confirm=FOLDER)['status'], 'converged')
        self.assertTrue((self.root('phone') / '.git/HEAD').exists())

    def test_first_merge_and_audit_ignore_git(self):
        self.write('laptop', '.git/HEAD', 'one')
        self.write('phone', '.git/HEAD', 'two')
        self.write('phone', 'note', 'note')
        self.assertEqual(self.coordinator().audit()['comparison']['conflicting_paths'], 0)
        self.coordinator().bootstrap_union(FOLDER)
        self.assertEqual(self.coordinator().cycle(execute=True, confirm=FOLDER)['status'], 'converged')
        self.assertEqual((self.root('laptop') / 'note').read_text(), 'note')
        self.assertEqual((self.root('laptop') / '.git/HEAD').read_text(), 'one')


class PhoneRelayTests(unittest.TestCase):
    setUp = test_phone_relay.PhoneRelayTest.setUp
    poll_phone = test_phone_relay.PhoneRelayTest.poll_phone

    def test_offered_git_files_free_their_space_and_never_hold_back_other_files(self):
        phone, laptop = self.agents['phone'], self.agents['laptop']
        root = phone.handlers['documents'].root
        self.transport.agents = (phone,)
        (root / '.git').mkdir()
        # More files than one offer can name.
        for index in range(30):
            (root / '.git' / f'object{index:02}').write_bytes(b'git')
        (root / 'note.txt').write_bytes(b'note')
        for _ in range(12):
            phone.recover_changes(500)
            self.poll_phone()
        with sqlite3.connect(self.queue.db_path) as db:
            self.assertEqual(db.execute('SELECT path FROM phone_relay').fetchall(), [('note.txt',)])
        db.close()
        self.assertEqual(len(list(self.queue.phone_relay.root.glob('*.blob'))), 1)
        self.assertEqual(phone.agent_db.execute('SELECT count(*) FROM phone_relay_pending').fetchone()[0], 0)
        self.transport.agents = (phone, laptop)
        self.scheduler.receive_events()
        paths = self.scheduler.next_paths('documents')
        self.assertEqual(paths, ['note.txt'])
        self.assertEqual(self.scheduler.cycle('documents', paths)['status'], 'converged')
        self.assertEqual(sorted(os.listdir(laptop.handlers['documents'].root)), ['note.txt'])
        self.assertEqual(len(list((root / '.git').iterdir())), 30)


class StandaloneTests(unittest.TestCase):
    def test_upgrade_hides_git_conflicts_and_sends_no_tombstones(self):
        with laboratory() as lab:
            with older_release():
                lab.write('a', 'repo/.git/HEAD', b'agreed'); lab.write('a', 'repo/main.py', b'code')
                lab.scan('a'); lab.start('b'); settle(lab, ('a', 'b'))
                for device in ('a', 'b'):
                    lab.write(device, 'repo/.git/HEAD', device.encode() * 9)
                    lab.write(device, 'note', device.encode() * 9)
                    lab.scan(device)
                settle(lab, ('a', 'b'))
                self.assertEqual(lab.engines['b'].status()['conflict_count'], 2)
            lab.restart('a'); lab.restart('b'); lab.start('b')
            lab.file('a', 'repo/.git/HEAD').unlink()
            lab.scan('a'); lab.scan('b'); settle(lab, ('a', 'b'))
            for engine in lab.engines.values():
                status = engine.status()
                self.assertEqual(status['conflict_count'], 1)
                self.assertEqual([item['path'] for item in status['conflicts']], ['note'])
                self.assertFalse(status['local_errors'])
            self.assertEqual((tombstones(lab, 'a'), tombstones(lab, 'b')), (0, 0))
            self.assertEqual(lab.file('b', 'repo/.git/HEAD').read_bytes(), b'b' * 9)
            peer = lab.engines['a'].status()['peers']['b']
            self.assertEqual((peer['pending'], peer['refused']), (0, 0))

    def test_queued_and_unsent_git_changes_are_dropped_and_ordinary_files_sync(self):
        with laboratory() as lab:
            with older_release():
                lab.write('a', '.git/config', b'git'); lab.scan('a')
                self.assertGreater(lab.engines['a'].store.pending_count('b'), 0)
                db = lab.engines['a'].store.db
                with db:
                    db.execute("INSERT INTO dirty_paths VALUES('shared','.git/config',1)")
            lab.restart('a'); lab.start('b')
            for path in ('.gitignore', '.github/workflows/x.yml', 'bare.git/HEAD', 'sub/.git'):
                lab.write('a', path, b'x')
            lab.engines['a'].process_events(); lab.scan('a'); settle(lab, ('a', 'b'))
            self.assertEqual(lab.engines['a'].store.pending_count('b'), 0)
            names = {path.relative_to(lab.file('b', '')).as_posix() for path in lab.file('b', '').rglob('*') if path.is_file()}
            self.assertEqual(names, {'.gitignore', '.github/workflows/x.yml', 'bare.git/HEAD'})
            self.assertEqual(lab.engines['a'].store.db.execute(
                f'SELECT count(*) FROM dirty_paths WHERE {GIT_PATH_SQL}').fetchone()[0], 0)

    def test_unsent_git_history_expires_like_other_history(self):
        with laboratory() as lab:
            with older_release():
                for content in (b'first', b'second'):
                    lab.write('a', '.git/HEAD', content); lab.scan('a')
            engine = lab.restart('a')
            # No peer will ever confirm it. The current content is always kept.
            result = engine.collect_garbage(now=time.time() + 400 * 86400)
            self.assertEqual(len(result['collected']), 1)
            self.assertEqual(lab.file('a', '.git/HEAD').read_bytes(), b'second')

    def test_older_peer_cannot_write_or_delete_git_files_here(self):
        with laboratory() as lab:
            with older_release():
                lab.write('a', '.git/HEAD', b'agreed'); lab.scan('a'); lab.start('b'); settle(lab, ('a', 'b'))
            engine = lab.engines['b']
            newer = engine._excluded
            with older_release():
                engine._excluded = lambda name, path: is_git_path(path) or newer(name, path)
                lab.write('a', '.git/config', b'from a'); lab.file('a', '.git/HEAD').unlink()
                lab.write('a', 'note', b'note'); lab.scan('a')
                self.assertEqual(tombstones(lab, 'a'), 1)
                settle(lab, ('a', 'b'))
            self.assertEqual(lab.file('b', '.git/HEAD').read_bytes(), b'agreed')
            self.assertFalse(lab.file('b', '.git/config').exists())
            self.assertEqual(lab.file('b', 'note').read_bytes(), b'note')

    def test_deleted_project_leaves_git_and_never_retries_or_returns(self):
        with laboratory() as lab:
            for device in ('a', 'b'):
                lab.write(device, 'code/app/.git/HEAD', device.encode())
                lab.write(device, 'code/app/lib/.git', device.encode())
            lab.write('a', 'code/app/main.py', b'code'); lab.write('a', 'code/app/lib/x.py', b'x'); lab.write('a', 'z', b'z')
            lab.scan('a'); lab.start('b'); lab.scan('b'); settle(lab, ('a', 'b'))
            shutil.rmtree(lab.file('a', 'code/app')); lab.scan('a'); settle(lab, ('a', 'b'))
            engine = lab.engines['b']
            self.assertEqual(engine.apply_pending()['blocked'], 0)
            self.assertFalse(engine.status()['local_errors'])
            self.assertEqual(installed(lab, 'b', 'code/app'), 'deleted')
            self.assertEqual(sorted(p.name for p in lab.file('b', 'code/app').rglob('*') if p.is_file()), ['.git', 'HEAD'])
            lab.scan('b'); settle(lab, ('a', 'b'))
            self.assertFalse(lab.file('a', 'code/app').exists())
            # A new file makes it an ordinary folder again.
            lab.write('b', 'code/app/new.py', b'new'); lab.scan('b'); settle(lab, ('a', 'b'))
            self.assertEqual(lab.file('a', 'code/app/new.py').read_bytes(), b'new')

    def test_folder_with_other_local_files_is_still_reported_as_blocked(self):
        with laboratory() as lab:
            lab.write('a', 'app/main.py', b'code'); lab.scan('a'); lab.start('b'); settle(lab, ('a', 'b'))
            lab.write('b', 'app/.git/HEAD', b'git')
            os.symlink('/nowhere', lab.file('b', 'app/link'))
            lab.file('a', 'app/main.py').unlink(); lab.file('a', 'app').rmdir(); lab.scan('a'); settle(lab, ('a', 'b'))
            self.assertGreater(lab.engines['b'].apply_pending()['blocked'], 0)
            self.assertTrue(lab.file('b', 'app/link').is_symlink())

    def test_held_review_from_an_older_release_keeps_only_ordinary_deletions(self):
        with laboratory() as lab:
            for device in ('a', 'b'):
                lab.configs[device]['deletion_guard'] = {'max_count': 1, 'max_fraction': 1.0}
            with older_release():
                lab.restart('a'); lab.restart('b')
                for path in ('.git/HEAD', 'one', 'two'):
                    lab.write('a', path, path.encode())
                lab.scan('a'); lab.start('b'); settle(lab, ('a', 'b'))
                for path in ('.git/HEAD', 'one', 'two'):
                    lab.file('a', path).unlink()
                lab.scan('a'); settle(lab, ('a', 'b'))
                self.assertEqual(len(lab.engines['b'].held_page()[0]['deletions']), 3)
            engine = lab.restart('b')
            self.assertEqual(engine.held_page(), [])
            engine.apply_pending()
            held, = engine.held_page()
            self.assertEqual(sorted(item['path'] for item in held['deletions']), ['one', 'two'])
            engine.approve_deletions(held['id'])
            self.assertFalse(lab.file('b', 'one').exists())
            self.assertEqual(lab.file('b', '.git/HEAD').read_bytes(), b'.git/HEAD')

    def test_folder_with_a_vault_still_backs_up_git_without_syncing_it(self):
        with vault_laboratory() as lab:
            source, vault = lab.engines['source'], lab.engines['vault-one']
            self.assertEqual({value['mode'] for value in source.collections.values()}, {'sync'})
            lab.start('mirror'); lab.start('vault-one')
            for content in (b'first', b'second'):
                lab.write('source', 'repo/.git/HEAD', content); lab.write('source', 'repo/main.py', content)
                lab.scan('source'); lab.sync('source', 'mirror'); lab.sync('source', 'vault-one')
            lab.file('source', 'repo/.git/HEAD').unlink(); lab.scan('source'); lab.sync('source', 'mirror')
            lab.engines['mirror'].apply_pending()
            self.assertEqual(lab.file('mirror', 'repo/main.py').read_bytes(), b'second')
            self.assertFalse(lab.file('mirror', 'repo/.git').exists())
            self.assertEqual(source.store.pending_count('mirror'), 0)
            records = [row for row in archive_rows(vault) if row['path'] == 'repo/.git/HEAD']
            self.assertEqual(len(records), 2)
            restored = set()
            for number, record in enumerate(records):
                target = lab.root / 'restored' / str(number)
                vault.restore_archive(record['id'], str(target))
                restored.add(target.read_bytes())
            self.assertEqual(restored, {b'first', b'second'})

    def test_interrupted_git_restore_finishes_in_a_folder_with_a_vault(self):
        for boundary in ('archive_restore_intent_committed', 'archive_restore_published'):
            with self.subTest(boundary=boundary), vault_laboratory() as lab:
                lab.write('source', 'repo/.git/HEAD', b'history'); lab.scan('source')
                lab.start('vault-one'); lab.sync('source', 'vault-one')
                record, = archive_rows(lab.engines['vault-one'])
                source, target = lab.engines['source'], lab.file('source', 'restored/.git/HEAD')

                def interrupt(actual):
                    if actual == boundary:
                        raise OSError('generated crash')
                source.store.fault_hook = interrupt
                with self.assertRaises(Exception):
                    source.restore_remote_archive('vault-one', record['id'], str(target))
                source = lab.restart('source')
                self.assertEqual(target.read_bytes(), b'history')
                self.assertEqual(source.store.db.execute('SELECT count(*) FROM vault_restores').fetchone()[0], 0)
                self.assertEqual([item['path'] for item in source.store.pending('mirror')], ['repo'])

    def test_vault_folder_still_backs_up_git(self):
        with tempfile.TemporaryDirectory() as root:
            base = Path(root)
            (base / 'files/repo/.git').mkdir(parents=True); (base / 'files/repo/.git/HEAD').write_bytes(b'history')
            (base / 'private').mkdir(); key = base / 'private/v.key'; key.write_bytes(b'k' * 32); key.chmod(0o600)
            engine = PeerEngine({'version': 1, 'device_id': 'a', 'private_dir': str(base / 'private'),
                'syncslop_root': str(base / 'Syncslop'), 'mode': 'device',
                'peers': [{'id': 'v', 'url': 'http://127.0.0.1:1', 'key_file': str(key)}],
                'collections': [{'id': 'shared', 'root': str(base / 'files'), 'mode': 'vault', 'archive_targets': ['v']}]})
            try:
                engine.scan_complete()
                self.assertEqual([row['path'] for row in engine.archive_status()['records']], ['repo/.git/HEAD'])
            finally:
                engine.close()


if __name__ == '__main__':
    unittest.main()
