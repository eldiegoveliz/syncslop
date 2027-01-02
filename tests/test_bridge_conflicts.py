"""Bridge conflict listing, comparison and keep-both, against real agents in temporary folders.

The main fixture reproduces a reported case with neutral names: one folder blocked
on seven paths. One document edited on both devices, its editor lock file deleted
on one device and edited on the other, and five Git internals: one edited on one
device and deleted on the other, one created on both, three edited on both. The
bridge ignores Git's own files, so only the document and its lock are conflicts.
"""
import hashlib
import json
import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import bridge_conflicts
from automation import Coordinator
from bridge_conflicts import ConflictError, ConflictUnsupported, copy_name, is_git_path
from device_agent import Agent, AgentError
from scheduler import Scheduler
from tests.released_worker import device_agent as released
from tests.test_automation import MemoryClient, MemoryNetwork, PumpingTransport

COLLECTION = 'documents'
AGREED, ABSENT = 'agreed', None
# path: (baseline, laptop, phone); None means the path does not exist there.
REPORTED = {
    'reports/Example Co/model.ods': (AGREED, 'laptop edit', 'phone edit'),
    'reports/Example Co/.~lock.model.ods#': (AGREED, ABSENT, 'phone edit'),
    'project/.git/refs/remotes/origin/main': (AGREED, 'laptop edit', ABSENT),
    'project/.git/refs/heads/main': (ABSENT, 'laptop edit', 'phone edit'),
    'project/.git/logs/refs/heads/main': (AGREED, 'laptop edit', 'phone edit'),
    'project/.git/logs/refs/remotes/origin/main': (AGREED, 'laptop edit', 'phone edit'),
    'project/.git/checkpoints/0000aaaa-1111bbbb/meta.json': (AGREED, 'laptop edit', 'phone edit'),
}
ORDINARY = ['reports/Example Co/model.ods']
GIT = [path for path in REPORTED if is_git_path(path)]
PATHS = [path for path in REPORTED if path not in GIT]


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


class ConflictFixture(unittest.TestCase):
    """Two real agents and a coordinator left with every path of `scenario` in conflict."""
    scenario = REPORTED
    agent_class = Agent

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary.name)
        self.network = MemoryNetwork()
        self.agents = {}
        for device, peer in (('laptop', 'phone'), ('phone', 'laptop')):
            root = self.root(device)
            root.mkdir(parents=True)
            for path, (agreed, _, _) in self.scenario.items():
                (root / path).parent.mkdir(parents=True, exist_ok=True)
                if agreed is not None:
                    (root / path).write_text(f'{agreed} {path}', encoding='utf-8')
            self.agents[device] = self.agent_class(
                device=device, peer=peer, collection=COLLECTION, root=root,
                work=self.base / device / 'agent', quarantine=None,
                client=MemoryClient(self.network), allow_apply=True, mode='direct')
        self.work = self.base / 'coordinator'
        self.coordinator = Coordinator(PumpingTransport(self.network, list(self.agents.values())),
                                       self.work, COLLECTION, timeout=5, max_delete_percent=100)
        self.coordinator.baseline()
        for path, (_, laptop, phone) in self.scenario.items():
            for device, value in (('laptop', laptop), ('phone', phone)):
                if value is None:
                    (self.root(device) / path).unlink(missing_ok=True)
                else:
                    self.write(device, path, f'{value} {path}')
        report = self.coordinator.cycle(execute=True, confirm=COLLECTION, paths=list(self.scenario))
        self.assertEqual(report['status'], 'conflict')
        self.assertEqual(report['summary']['conflict'], sum(not is_git_path(path) for path in self.scenario))
        self.block(list(self.scenario))

    def tearDown(self):
        for agent in self.agents.values():
            agent.close()
        self.temporary.cleanup()

    def root(self, device):
        return self.base / device / COLLECTION

    def write(self, device, path, text):
        target = self.root(device) / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding='utf-8')

    def read(self, device, path):
        return (self.root(device) / path).read_text(encoding='utf-8')

    def block(self, paths):
        """Let the scheduler record paths it could not sync, after long retrying."""
        scheduler = Scheduler(None, self.work, [COLLECTION])
        try:
            scheduler.schedule_paths(COLLECTION, paths, 0)
            for _ in range(9):
                scheduler.defer_blocked(COLLECTION, paths, {'status': 'conflict', 'conflict_paths': paths})
        finally:
            scheduler.close()

    def item(self, path):
        return next(x for x in bridge_conflicts.list_conflicts(self.work, COLLECTION)['items'] if x['path'] == path)

    def expected(self, item):
        return {'laptop': item['laptop']['sha256'], 'phone': item['phone']['sha256']}

    def files(self):
        return {device: sorted(str(p.relative_to(self.root(device))) for p in self.root(device).rglob('*') if p.is_file())
                for device in ('laptop', 'phone')}


class BridgeConflictTest(ConflictFixture):
    def test_lists_conflicts_with_opaque_ids_and_never_git(self):
        listed = bridge_conflicts.list_conflicts(self.work, COLLECTION)
        self.assertEqual(listed['total'], 2)
        self.assertFalse(listed['more'])
        by_path = {item['path']: item for item in listed['items']}
        self.assertEqual(sorted(by_path), sorted(PATHS))
        for path in ORDINARY:
            self.assertTrue(by_path[path]['resolvable'])
            self.assertEqual(by_path[path]['reason'], 'both_changed')
            self.assertEqual(by_path[path]['laptop']['sha256'], sha(f'laptop edit {path}'))
            self.assertEqual(by_path[path]['phone']['sha256'], sha(f'phone edit {path}'))
        self.assertEqual(by_path[ORDINARY[0]]['action'], 'both')
        lock = by_path['reports/Example Co/.~lock.model.ods#']
        self.assertEqual((lock['reason'], lock['action'], lock['lock_for']), ('lock_file', 'remove_lock', 'model.ods'))
        self.assertIsNone(lock['laptop']['kind'])
        self.assertEqual(lock['phone']['kind'], 'file')
        ids = [item['id'] for item in listed['items']]
        self.assertEqual(len(set(ids)), 2)
        for item in listed['items']:
            self.assertRegex(item['id'], '^[0-9a-f]{32}$')
            self.assertNotIn(item['path'], item['id'])

    def test_compare_reads_both_live_versions_without_changing_anything(self):
        before = self.files()
        item = self.item(ORDINARY[0])
        result = bridge_conflicts.compare(self.coordinator, self.work, COLLECTION, item['id'])
        self.assertTrue(result['current'])
        self.assertTrue(result['resolvable'])
        self.assertEqual(result['laptop']['size'], len(f'laptop edit {ORDINARY[0]}'))
        self.assertEqual(result['phone']['sha256'], item['phone']['sha256'])
        self.assertIsInstance(result['phone']['modified_at'], int)
        self.assertTrue(result['copy_names']['laptop'].startswith('reports/Example Co/model (laptop copy '))
        self.assertTrue(result['copy_names']['laptop'].endswith(').ods'))
        self.assertEqual(self.files(), before)

    def test_keep_both_preserves_each_version_on_both_devices(self):
        path = ORDINARY[0]
        item = self.item(path)
        result = bridge_conflicts.keep_both(self.coordinator, self.work, COLLECTION, item['id'], 'phone',
                                            self.expected(item))
        target = result['copy']['path']
        self.assertEqual(result['copy']['device'], 'laptop')
        self.assertTrue(result['scheduled'])
        # The copy exists before any sync, and nothing else changed yet.
        self.assertEqual(self.read('laptop', target), f'laptop edit {path}')
        self.assertEqual(self.read('laptop', path), f'laptop edit {path}')
        self.assertEqual(self.read('phone', path), f'phone edit {path}')
        self.assertFalse((self.root('phone') / target).exists())
        db = sqlite3.connect(self.work / 'scheduler.sqlite')
        self.assertIsNone(db.execute('SELECT 1 FROM path_failures WHERE path=?', (path,)).fetchone())
        ready = dict(db.execute('SELECT path,ready_at FROM pending_paths WHERE path IN (?,?)', (path, target)))
        db.close()
        self.assertLessEqual(max(ready.values()), time.time())

        report = self.coordinator.cycle(execute=True, confirm=COLLECTION, paths=[path, target])
        self.assertEqual(report['status'], 'converged')
        for device in ('laptop', 'phone'):
            self.assertEqual(self.read(device, path), f'phone edit {path}')
            self.assertEqual(self.read(device, target), f'laptop edit {path}')
        records = list((self.work / 'collections' / COLLECTION / 'conflict-resolutions').glob('*.json'))
        self.assertEqual(len(records), 1)
        self.assertEqual(json.loads(records[0].read_bytes())['copy']['path'], target)

    def test_keep_both_with_laptop_original_copies_phone_version(self):
        path = ORDINARY[0]
        item = self.item(path)
        result = bridge_conflicts.keep_both(self.coordinator, self.work, COLLECTION, item['id'], 'laptop',
                                            self.expected(item))
        target = result['copy']['path']
        self.assertEqual(self.read('phone', target), f'phone edit {path}')
        self.assertEqual(self.coordinator.cycle(execute=True, confirm=COLLECTION, paths=[path, target])['status'],
                         'converged')
        for device in ('laptop', 'phone'):
            self.assertEqual(self.read(device, path), f'laptop edit {path}')
            self.assertEqual(self.read(device, target), f'phone edit {path}')

    def test_the_chosen_content_wins_even_when_the_other_file_is_newer(self):
        path = ORDINARY[0]
        for chosen, other in (('laptop', 'phone'), ('phone', 'laptop')):
            with self.subTest(chosen=chosen):
                if chosen == 'phone':
                    self.tearDown()
                    self.setUp()
                for device, age in ((chosen, 86400), (other, 0)):
                    os.utime(self.root(device) / path, (time.time() - age,) * 2)
                item = self.item(path)
                result = bridge_conflicts.keep_both(self.coordinator, self.work, COLLECTION, item['id'], chosen,
                                                    self.expected(item))
                target = result['copy']['path']
                self.assertEqual(self.coordinator.cycle(execute=True, confirm=COLLECTION, paths=[path, target])['status'],
                                 'converged')
                for device in ('laptop', 'phone'):
                    self.assertEqual(self.read(device, path), f'{chosen} edit {path}')
                    self.assertEqual(self.read(device, target), f'{other} edit {path}')

    def test_the_other_file_edited_after_the_choice_is_not_replaced(self):
        path = ORDINARY[0]
        item = self.item(path)
        target = bridge_conflicts.keep_both(self.coordinator, self.work, COLLECTION, item['id'], 'phone',
                                            self.expected(item))['copy']['path']
        self.write('laptop', path, 'written after the choice')
        report = self.coordinator.cycle(execute=True, confirm=COLLECTION, paths=[path, target])
        self.assertEqual(report['status'], 'conflict')
        self.assertEqual(self.read('laptop', path), 'written after the choice')
        self.assertEqual(self.read('phone', path), f'phone edit {path}')
        self.assertEqual(self.read('laptop', target), f'laptop edit {path}')
        self.block([path])
        self.assertNotEqual(self.item(path)['id'], item['id'], 'the new edit needs its own decision')

    def test_keep_both_on_a_phone_whose_python_has_no_hard_links(self):
        import device_agent
        link = device_agent.os.link
        del device_agent.os.link
        try:
            self.test_keep_both_with_laptop_original_copies_phone_version()
        finally:
            device_agent.os.link = link

    def test_unexpected_error_is_answered_instead_of_ending_the_worker(self):
        item, before = self.item(ORDINARY[0]), self.files()
        with mock.patch.object(Agent, 'preserve_conflict_copy', side_effect=AttributeError('private text')):
            with self.assertRaisesRegex(ConflictError, 'unexpected') as caught:
                bridge_conflicts.keep_both(self.coordinator, self.work, COLLECTION, item['id'], 'laptop',
                                           self.expected(item))
        self.assertNotIn('private text', str(caught.exception))
        self.assertEqual(self.files(), before)

    def test_version_changed_after_compare_changes_nothing(self):
        path = ORDINARY[0]
        item = self.item(path)
        self.write('phone', path, 'newer phone edit')
        before = self.files()
        with self.assertRaisesRegex(ConflictError, 'changed since you compared'):
            bridge_conflicts.keep_both(self.coordinator, self.work, COLLECTION, item['id'], 'phone',
                                       self.expected(item))
        self.assertEqual(self.files(), before)

    def test_stale_expected_versions_are_refused(self):
        item = self.item(ORDINARY[0])
        with self.assertRaisesRegex(ConflictError, 'Compare again'):
            bridge_conflicts.keep_both(self.coordinator, self.work, COLLECTION, item['id'], 'phone',
                                       {'laptop': sha('old'), 'phone': item['phone']['sha256']})

    def test_open_lock_file_is_never_restored_or_copied(self):
        before = self.files()
        lock = self.item('reports/Example Co/.~lock.model.ods#')
        with self.assertRaisesRegex(ConflictError, 'Only a file deleted'):
            bridge_conflicts.restore(self.coordinator, self.work, COLLECTION, lock['id'], self.expected(lock))
        with self.assertRaisesRegex(ConflictError, 'side by side'):
            bridge_conflicts.keep_both(self.coordinator, self.work, COLLECTION, lock['id'], 'phone',
                                       self.expected(lock))
        self.assertEqual(self.files(), before)

    def test_leftover_lock_follows_the_device_that_removed_it(self):
        lock = 'reports/Example Co/.~lock.model.ods#'
        item = self.item(lock)
        result = bridge_conflicts.remove_lock(self.coordinator, self.work, COLLECTION, item['id'], self.expected(item))
        self.assertEqual(result['from'], 'phone')
        self.assertTrue((self.root('phone') / lock).exists(), 'nothing is removed before the next sync')
        self.assertEqual(self.coordinator.cycle(execute=True, confirm=COLLECTION, paths=[lock])['status'], 'converged')
        for device in ('laptop', 'phone'):
            self.assertFalse((self.root(device) / lock).exists())
        self.assertEqual(self.read('phone', ORDINARY[0]), f'phone edit {ORDINARY[0]}', 'the document is untouched')

    def test_leftover_lock_recreated_meanwhile_is_not_removed(self):
        lock = 'reports/Example Co/.~lock.model.ods#'
        item = self.item(lock)
        self.write('phone', lock, 'reopened')
        with self.assertRaisesRegex(ConflictError, 'changed since you compared'):
            bridge_conflicts.remove_lock(self.coordinator, self.work, COLLECTION, item['id'], self.expected(item))
        self.assertEqual(self.read('phone', lock), 'reopened')

    def test_copy_name_created_mid_flight_moves_to_the_next_free_name(self):
        path = ORDINARY[0]
        item = self.item(path)
        now = time.time()
        first = copy_name(path, 'laptop', now)
        original = Agent.preserve_conflict_copy

        def race(agent, source, sha256, size, target):
            if target == first:
                (agent.root / first).write_text('created meanwhile')
            return original(agent, source, sha256, size, target)
        with mock.patch.object(Agent, 'preserve_conflict_copy', race):
            result = bridge_conflicts.keep_both(self.coordinator, self.work, COLLECTION, item['id'], 'phone',
                                                self.expected(item), now=now)
        self.assertEqual(result['copy']['path'], copy_name(path, 'laptop', now, 2))
        self.assertEqual(self.read('laptop', first), 'created meanwhile')
        self.assertEqual(self.read('laptop', result['copy']['path']), f'laptop edit {path}')

    def test_original_side_changed_during_the_copy_keeps_the_conflict_open(self):
        path = ORDINARY[0]
        item = self.item(path)
        baseline = self.coordinator.baseline_path.read_bytes()
        original = Agent.preserve_conflict_copy

        def change_other_side(agent, *args):
            result = original(agent, *args)
            self.write('phone', path, 'phone edited during copy')
            return result
        with mock.patch.object(Agent, 'preserve_conflict_copy', change_other_side):
            with self.assertRaisesRegex(ConflictError, 'changed while the copy was saved'):
                bridge_conflicts.keep_both(self.coordinator, self.work, COLLECTION, item['id'], 'phone',
                                           self.expected(item))
        self.assertEqual(self.coordinator.baseline_path.read_bytes(), baseline)
        self.assertEqual(self.read('phone', path), 'phone edited during copy')
        self.assertTrue(any('laptop copy' in p for p in self.files()['laptop']))

    def test_lock_file_clears_itself_once_the_document_is_closed(self):
        lock = 'reports/Example Co/.~lock.model.ods#'
        (self.root('phone') / lock).unlink()
        self.assertEqual(self.coordinator.cycle(execute=True, confirm=COLLECTION, paths=[lock])['status'],
                         'converged')

    def test_unknown_resolved_or_malformed_ids_are_refused(self):
        for value in ('0' * 32, 'not-an-id', ORDINARY[0], None):
            with self.assertRaises(ConflictError):
                bridge_conflicts.keep_both(self.coordinator, self.work, COLLECTION, value, 'phone',
                                           {'laptop': sha('a'), 'phone': sha('b')})
        item = self.item(ORDINARY[0])
        with self.assertRaisesRegex(ConflictError, 'which device'):
            bridge_conflicts.keep_both(self.coordinator, self.work, COLLECTION, item['id'], 'server',
                                       self.expected(item))

    def test_resolved_conflict_leaves_the_list(self):
        item = self.item(ORDINARY[0])
        bridge_conflicts.keep_both(self.coordinator, self.work, COLLECTION, item['id'], 'phone', self.expected(item))
        listed = bridge_conflicts.list_conflicts(self.work, COLLECTION)
        self.assertEqual(listed['total'], 1)
        with self.assertRaisesRegex(ConflictError, 'no longer open'):
            bridge_conflicts.keep_both(self.coordinator, self.work, COLLECTION, item['id'], 'phone',
                                       self.expected(item))

    def test_older_agent_is_reported_and_nothing_changes(self):
        item = self.item(ORDINARY[0])
        before = self.files()
        original = Agent.run_job

        def old_ping(agent, job):
            result = original(agent, job)
            if job['action'] == 'ping':
                result.pop('conflict_copy')
            return result
        with mock.patch.object(Agent, 'run_job', old_ping):
            with self.assertRaisesRegex(ConflictUnsupported, 'Update Syncslop on the laptop'):
                bridge_conflicts.keep_both(self.coordinator, self.work, COLLECTION, item['id'], 'phone',
                                           self.expected(item))
        self.assertEqual(self.files(), before)

    def test_existing_copy_name_is_never_replaced(self):
        path = ORDINARY[0]
        item = self.item(path)
        now = time.time()
        taken = copy_name(path, 'laptop', now)
        self.write('phone', taken, 'unrelated file')
        result = bridge_conflicts.keep_both(self.coordinator, self.work, COLLECTION, item['id'], 'phone',
                                            self.expected(item), now=now)
        self.assertEqual(result['copy']['path'], copy_name(path, 'laptop', now, 2))
        self.assertEqual(self.read('phone', taken), 'unrelated file')

    def unstable(self, name, times):
        """Storage that changes the times of `name` while it is read, the first `times` tries."""
        agent = self.agent_class.preserve_conflict_copy.__globals__
        modules = (agent, agent['inspect_local_entry'].__globals__)
        original, left = agent['file_digest'], [times]

        def digest(path, before):
            if Path(path).name == name and left[0]:
                left[0] -= 1
                moment = time.time() - 10 * (left[0] + 1)
                os.utime(path, (moment, moment))
            return original(path, before)
        for module in modules:
            patch = mock.patch.dict(module, file_digest=digest)
            patch.start()
            self.addCleanup(patch.stop)
        return left

    def test_copy_survives_storage_that_adjusts_file_times_after_saving(self):
        path, now = ORDINARY[0], time.time()
        item, name = self.item(path), copy_name(ORDINARY[0], 'phone', now)
        left = self.unstable(Path(name).name, 2)
        result = bridge_conflicts.keep_both(self.coordinator, self.work, COLLECTION, item['id'], 'laptop',
                                            self.expected(item), now=now)
        self.assertEqual((left[0], result['copy']['path']), (0, name))
        self.assertEqual(self.coordinator.cycle(execute=True, confirm=COLLECTION, paths=[path, name])['status'],
                         'converged')
        for device in ('laptop', 'phone'):
            self.assertEqual(self.read(device, path), f'laptop edit {path}')
            self.assertEqual(self.read(device, name), f'phone edit {path}')

    def test_a_copy_that_is_not_exact_is_refused_after_that_error(self):
        path, now = ORDINARY[0], time.time()
        item, name = self.item(path), copy_name(ORDINARY[0], 'phone', now)
        baseline = self.coordinator.baseline_path.read_bytes()

        def damaged(agent, source, sha256, size, target):
            (agent.root / target).write_text('half')
            raise AgentError(f'source changed while hashing: {target}')
        with mock.patch.object(Agent, 'preserve_conflict_copy', damaged):
            with self.assertRaisesRegex(ConflictError, 'Both versions are unchanged'):
                bridge_conflicts.keep_both(self.coordinator, self.work, COLLECTION, item['id'], 'laptop',
                                           self.expected(item), now=now)
        self.assertEqual(self.coordinator.baseline_path.read_bytes(), baseline)
        self.assertEqual(self.read('phone', path), f'phone edit {path}')

    def test_a_copy_that_never_settles_is_refused(self):
        path, now = ORDINARY[0], time.time()
        item, name = self.item(path), copy_name(ORDINARY[0], 'phone', now)
        baseline = self.coordinator.baseline_path.read_bytes()
        self.unstable(Path(name).name, 1000)
        with mock.patch('bridge_conflicts.time.sleep'), self.assertRaisesRegex(
                ConflictError, 'Both versions are unchanged'):
            bridge_conflicts.keep_both(self.coordinator, self.work, COLLECTION, item['id'], 'laptop',
                                       self.expected(item), now=now)
        self.assertEqual(self.coordinator.baseline_path.read_bytes(), baseline)
        self.assertEqual(self.read('phone', path), f'phone edit {path}')

    def test_copy_left_by_an_earlier_try_is_used_instead_of_another(self):
        path, now = ORDINARY[0], time.time()
        item = self.item(path)
        first, second = (copy_name(path, 'phone', now, number) for number in (1, 2))
        self.write('phone', first, 'something else')
        self.write('phone', second, f'phone edit {path}')
        result = bridge_conflicts.keep_both(self.coordinator, self.work, COLLECTION, item['id'], 'laptop',
                                            self.expected(item), now=now)
        self.assertEqual(result['copy']['path'], second)
        self.assertEqual(self.read('phone', first), 'something else')
        self.assertEqual(len([p for p in self.files()['phone'] if 'phone copy' in p]), 2)
        self.assertEqual(self.coordinator.cycle(execute=True, confirm=COLLECTION, paths=[path, second])['status'],
                         'converged')
        for device in ('laptop', 'phone'):
            self.assertEqual(self.read(device, path), f'laptop edit {path}')
            self.assertEqual(self.read(device, second), f'phone edit {path}')

    def test_failure_after_the_copy_keeps_the_copy_and_the_conflict(self):
        path = ORDINARY[0]
        item = self.item(path)
        baseline = self.coordinator.baseline_path.read_bytes()
        with mock.patch.object(bridge_conflicts, 'validate_snapshot', side_effect=ValueError('disk')):
            with self.assertRaisesRegex(ConflictError, 'saved as .*still open'):
                bridge_conflicts.keep_both(self.coordinator, self.work, COLLECTION, item['id'], 'phone',
                                           self.expected(item))
        self.assertEqual(self.coordinator.baseline_path.read_bytes(), baseline)
        self.assertEqual(self.read('laptop', path), f'laptop edit {path}')
        self.assertEqual(self.read('phone', path), f'phone edit {path}')
        copies = [p for p in self.files()['laptop'] if 'laptop copy' in p]
        self.assertEqual(len(copies), 1)
        self.assertEqual(self.read('laptop', copies[0]), f'laptop edit {path}')
        # Nothing was recorded, so the conflict stays open and can be retried.
        self.assertIn(item['id'], [i['id'] for i in bridge_conflicts.list_conflicts(self.work, COLLECTION)['items']])

    def test_resolution_waiting_for_the_scheduler_is_not_offered_again(self):
        path = ORDINARY[0]
        item = self.item(path)
        with mock.patch.object(bridge_conflicts, '_scheduler_wake', return_value=False):
            result = bridge_conflicts.keep_both(self.coordinator, self.work, COLLECTION, item['id'], 'phone',
                                                self.expected(item))
        self.assertFalse(result['scheduled'])
        # The scheduler still holds the path as blocked until its next retry.
        self.assertIn(path, bridge_conflicts._scheduler_blocked(self.work, COLLECTION))
        listed = bridge_conflicts.list_conflicts(self.work, COLLECTION)
        self.assertNotIn(path, [i['path'] for i in listed['items']])
        with self.assertRaisesRegex(ConflictError, 'no longer open'):
            bridge_conflicts.keep_both(self.coordinator, self.work, COLLECTION, item['id'], 'phone',
                                       self.expected(item))
        copies = [p for p in self.files()['laptop'] if 'laptop copy' in p]
        self.assertEqual(len(copies), 1)

    def test_pending_deletion_review_blocks_resolution(self):
        item = self.item(ORDINARY[0])
        with mock.patch.object(Coordinator, 'load_pending_deletion', return_value={'context': {}}):
            with self.assertRaisesRegex(ConflictError, 'deletion review'):
                bridge_conflicts.keep_both(self.coordinator, self.work, COLLECTION, item['id'], 'phone',
                                           self.expected(item))

    def test_busy_collection_is_refused(self):
        item = self.item(ORDINARY[0])
        with self.coordinator.guard():
            with self.assertRaisesRegex(Exception, 'finishing another operation'):
                bridge_conflicts.keep_both(Coordinator(self.coordinator.transport, self.work, COLLECTION, timeout=5),
                                           self.work, COLLECTION, item['id'], 'phone', self.expected(item))


class ReleasedWorkerConflictTest(ConflictFixture):
    """The same failure with the worker that phones run. Only the server needs the fix."""
    agent_class = released.Agent
    unstable = BridgeConflictTest.unstable
    expected = BridgeConflictTest.expected
    test_copy_survives = BridgeConflictTest.test_copy_survives_storage_that_adjusts_file_times_after_saving
    test_never_settles = BridgeConflictTest.test_a_copy_that_never_settles_is_refused


class OtherConflictTypesTest(ConflictFixture):
    """Cases outside the reported folder: restore after a one-sided delete, created on both, pointer files."""
    scenario = {
        'notes/plan.txt': (AGREED, ABSENT, 'phone edit'),
        'notes/draft.txt': (AGREED, 'laptop edit', ABSENT),
        'notes/new.txt': (ABSENT, 'laptop edit', 'phone edit'),
        'worktree/.git': (AGREED, 'laptop edit', 'phone edit'),
    }

    def test_each_kind_of_conflict_offers_its_own_action(self):
        items = {item['path']: item for item in bridge_conflicts.list_conflicts(self.work, COLLECTION)['items']}
        self.assertEqual({path: (item['reason'], item['action']) for path, item in items.items()}, {
            'notes/plan.txt': ('deleted_on_laptop', 'restore'),
            'notes/draft.txt': ('deleted_on_phone', 'restore'),
            'notes/new.txt': ('created_on_both', 'both'),
        })
        self.assertEqual(self.read('laptop', 'worktree/.git'), 'laptop edit worktree/.git')

    def test_restore_copies_the_edited_file_back_and_deletes_nothing(self):
        for path, holder in (('notes/plan.txt', 'phone'), ('notes/draft.txt', 'laptop')):
            item = self.item(path)
            result = bridge_conflicts.restore(self.coordinator, self.work, COLLECTION, item['id'], self.expected(item))
            self.assertEqual((result['from'], result['to']), (holder, 'laptop' if holder == 'phone' else 'phone'))
            self.assertEqual(self.coordinator.cycle(execute=True, confirm=COLLECTION, paths=[path])['status'],
                             'converged')
            for device in ('laptop', 'phone'):
                self.assertEqual(self.read(device, path), f'{holder} edit {path}')

    def test_restore_refuses_when_the_deleting_device_has_a_new_file(self):
        item = self.item('notes/plan.txt')
        self.write('laptop', 'notes/plan.txt', 'recreated on laptop')
        before = self.files()
        with self.assertRaisesRegex(ConflictError, 'changed since you compared'):
            bridge_conflicts.restore(self.coordinator, self.work, COLLECTION, item['id'], self.expected(item))
        self.assertEqual(self.files(), before)

    def test_created_on_both_keeps_both(self):
        path = 'notes/new.txt'
        item = self.item(path)
        target = bridge_conflicts.keep_both(self.coordinator, self.work, COLLECTION, item['id'], 'laptop',
                                            self.expected(item))['copy']['path']
        self.assertEqual(self.coordinator.cycle(execute=True, confirm=COLLECTION, paths=[path, target])['status'],
                         'converged')
        for device in ('laptop', 'phone'):
            self.assertEqual(self.read(device, path), f'laptop edit {path}')
            self.assertEqual(self.read(device, target), f'phone edit {path}')


class AgentCopyGuardTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        base = Path(self.temporary.name)
        self.root = base / 'root'
        (self.root / 'project/.git').mkdir(parents=True)
        (self.root / 'a.txt').write_text('a')
        (self.root / 'project/.git/HEAD').write_text('ref')
        (self.root / 'other').mkdir()
        self.agent = Agent(device='laptop', peer='phone', collection=COLLECTION, root=self.root,
                           work=base / 'agent', quarantine=None, client=MemoryClient(MemoryNetwork()),
                           allow_apply=True, mode='direct', excludes=('skip',))

    def tearDown(self):
        self.agent.close()
        self.temporary.cleanup()

    def test_guards(self):
        good = sha('a')
        cases = [
            (('a.txt', good, 1, 'other/a.txt'), 'same folder'),
            (('a.txt', good, 1, 'a.txt'), 'same folder'),
            (('project/.git/HEAD', sha('ref'), 3, 'project/.git/HEAD copy'), 'Git'),
            (('a.txt', good, 1, '.git'), 'Git'),
            (('a.txt', sha('b'), 1, 'a copy.txt'), 'changed'),
            (('a.txt', good, 2, 'a copy.txt'), 'changed'),
            (('a.txt', 'x' * 64, 1, 'a copy.txt'), 'invalid'),
            (('a.txt', good, 1, 'skip'), 'excluded'),
        ]
        for args, message in cases:
            with self.assertRaisesRegex(AgentError, message):
                self.agent.preserve_conflict_copy(*args)
        (self.root / 'a copy.txt').write_text('mine')
        with self.assertRaisesRegex(AgentError, 'already exists'):
            self.agent.preserve_conflict_copy('a.txt', good, 1, 'a copy.txt')
        self.assertEqual((self.root / 'a copy.txt').read_text(), 'mine')
        self.assertEqual(self.agent.preserve_conflict_copy('a.txt', good, 1, 'a (laptop copy).txt')['target'],
                         'a (laptop copy).txt')
        self.assertEqual((self.root / 'a (laptop copy).txt').read_text(), 'a')
        self.assertEqual(sorted(p.name for p in self.root.iterdir() if 'syncslop-copy' in p.name), [])

    def test_shared_storage_without_hard_links_still_never_replaces(self):
        import errno
        import device_agent
        refused = PermissionError(errno.EPERM, 'Operation not permitted')
        good = sha('a')
        with mock.patch.object(device_agent.os, 'link', side_effect=refused):
            self.assertIn(self.agent.preserve_conflict_copy('a.txt', good, 1, 'a rename.txt')['method'], ('rename', 'copy'))
            with mock.patch.object(device_agent, '_rename_no_replace', return_value=False):
                self.assertEqual(self.agent.preserve_conflict_copy('a.txt', good, 1, 'a copy2.txt')['method'], 'copy')
                original = device_agent.publish_no_replace

                def appear(temporary, destination, digest):
                    destination.write_text('theirs')
                    return original(temporary, destination, digest)
                with mock.patch.object(device_agent, 'publish_no_replace', appear):
                    with self.assertRaisesRegex(AgentError, 'already exists'):
                        self.agent.preserve_conflict_copy('a.txt', good, 1, 'a copy3.txt')
        self.assertEqual((self.root / 'a rename.txt').read_text(), 'a')
        self.assertEqual((self.root / 'a copy2.txt').read_text(), 'a')
        self.assertEqual((self.root / 'a copy3.txt').read_text(), 'theirs')
        self.assertEqual(sorted(p.name for p in self.root.iterdir() if 'syncslop-copy' in p.name), [])

    def test_read_only_and_unapproved_agents_refuse(self):
        self.agent.allow_apply = False
        with self.assertRaisesRegex(AgentError, 'allow-apply'):
            self.agent.preserve_conflict_copy('a.txt', sha('a'), 1, 'a2.txt')

    def test_ping_reports_capability(self):
        self.assertIs(self.agent.run_job({'action': 'ping', 'payload': {}})['conflict_copy'], True)


class PathRulesTest(unittest.TestCase):
    def test_git_detection_covers_pointer_files_and_case(self):
        for path in ('repo/.git', '.git', 'a/.GIT/config', 'x/.git/refs/heads/main'):
            self.assertTrue(is_git_path(path), path)
        for path in ('repo/.gitignore', 'notes.git', 'a/git/b'):
            self.assertFalse(is_git_path(path), path)

    def test_lock_files(self):
        from bridge_conflicts import lock_document
        self.assertEqual(lock_document('a/.~lock.model.ods#'), 'model.ods')
        self.assertEqual(lock_document('~$report.docx'), 'report.docx')
        self.assertEqual(lock_document('src/.#main.py'), 'main.py')
        self.assertEqual(lock_document('src/.main.py.swp'), 'main.py')
        for path in ('model.ods', 'notes#', '.lock', 'a/.~lock.#'):
            self.assertEqual(lock_document(path), '', path)

    def test_copy_names(self):
        now = time.mktime((2026, 12, 27, 12, 0, 0, 0, 0, -1))
        self.assertEqual(copy_name('a/b/model.ods', 'laptop', now), 'a/b/model (laptop copy 2026-12-27).ods')
        self.assertEqual(copy_name('.env', 'phone', now), '.env (phone copy 2026-12-27)')
        self.assertEqual(copy_name('x.tar.gz', 'phone', now, 3), 'x.tar (phone copy 2026-12-27 3).gz')
        self.assertLessEqual(len(copy_name('d/' + 'é' * 200 + '.txt', 'laptop', now).split('/')[-1].encode()), 255)


class MonitorRouteTest(unittest.TestCase):
    def test_field_validation_and_unknown_collections(self):
        import monitor
        with tempfile.TemporaryDirectory() as work:
            (Path(work) / 'collections' / COLLECTION).mkdir(parents=True)
            fake = SimpleNamespace(work=Path(work), queue=Path(work) / 'queue',
                                   settings=SimpleNamespace(active=lambda: False))
            self.assertEqual(monitor.device_conflicts(fake, 'list', {'collection': COLLECTION})['total'], 0)
            for action, value in (('list', {}), ('list', {'collection': COLLECTION, 'path': 'a'}),
                                  ('compare', {'collection': COLLECTION}),
                                  ('resolve', {'collection': COLLECTION, 'id': '0' * 32})):
                with self.assertRaises(monitor.ManagementError):
                    monitor.device_conflicts(fake, action, value)
            with self.assertRaises(monitor.ManagementError):
                monitor.device_conflicts(fake, 'list', {'collection': 'missing'})
            with self.assertRaises(monitor.ManagementError):
                monitor.device_conflicts(fake, 'resolve', {'collection': COLLECTION, 'id': '0' * 32,
                                                           'keep': 'laptop', 'original': 'laptop', 'expected': {}})


if __name__ == '__main__':
    unittest.main()
