"""Durable review state and isolation, using real plans and temporary devices."""
import unittest

import bridge_conflicts
from scheduler import Scheduler
from tests import test_bridge_conflicts as fixture

COLLECTION = fixture.COLLECTION


class ConflictLifecycle(unittest.TestCase):
    def setUp(self):
        self.case = fixture.BridgeConflictTest()
        self.case.scenario = {f'item-{i}': ('shared', 'left', 'right') for i in range(14)}
        self.case.setUp()
        self.addCleanup(self.case.tearDown)
        self.paths = list(self.case.scenario)

    def cycle(self, paths):
        return self.case.coordinator.cycle(execute=True, confirm=COLLECTION, paths=paths)

    def items(self):
        return bridge_conflicts.open_conflicts(self.case.work, COLLECTION)

    def test_retries_and_successful_batches_do_not_evict_reviews(self):
        ids = {i['id'] for i in self.items()}
        for path in self.paths:
            self.assertEqual(self.cycle([path])['status'], 'conflict')
        for i in range(11):
            self.case.write('laptop', 'other', str(i))
            self.assertEqual(self.cycle(['other'])['status'], 'converged')
        self.assertEqual({i['id'] for i in self.items()}, ids)
        self.assertEqual(len(ids), 14)

    def test_recurrence_needs_a_new_decision(self):
        path = self.paths[0]
        item = self.case.item(path)
        result = bridge_conflicts.keep_both(self.case.coordinator, self.case.work, COLLECTION,
                                            item['id'], 'laptop', self.case.expected(item))
        self.assertEqual(self.cycle([path, result['copy']['path']])['status'], 'converged')
        for device in ('laptop', 'phone'):
            self.case.write(device, path, f'shared {path}')
        self.assertEqual(self.cycle([path])['status'], 'converged')
        for device, text in [('laptop', 'left'), ('phone', 'right')]:
            self.case.write(device, path, f'{text} {path}')
        self.assertEqual(self.cycle([path])['status'], 'conflict')
        self.case.block([path])
        self.assertNotEqual(self.case.item(path)['id'], item['id'])
        with self.assertRaises(bridge_conflicts.ConflictError):
            bridge_conflicts.compare(self.case.coordinator, self.case.work, COLLECTION, item['id'])

    def test_previous_install_migrates_on_first_unrelated_success(self):
        index = self.case.coordinator.collection_work / 'open-conflicts.json'
        index.unlink()
        ids = {i['id'] for i in self.items()}
        for _ in range(11):
            self.cycle(['other'])
        self.assertEqual({i['id'] for i in self.items()}, ids)
        self.assertEqual(len(ids), 14)

    def test_healthy_paths_stay_ready_together(self):
        scheduler = Scheduler(self.case.coordinator.transport, self.case.work, [COLLECTION], timeout=5)
        self.addCleanup(scheduler.close)
        conflict = self.paths[0]
        healthy = [f'other-{i}' for i in range(4)]
        for path in healthy:
            self.case.write('laptop', path, 'new')
        paths = [conflict, *healthy]
        scheduler.schedule_paths(COLLECTION, paths, 0)
        report = scheduler.cycle(COLLECTION, paths)
        self.assertEqual(report['status'], 'conflict')
        scheduler.defer_blocked(COLLECTION, paths, report)
        ready = scheduler.next_paths(COLLECTION)
        self.assertCountEqual(ready, healthy)
        self.assertEqual(scheduler.cycle(COLLECTION, ready)['status'], 'converged')
        for path in healthy:
            self.assertEqual(self.case.read('phone', path), 'new')
        self.assertEqual(len(self.items()), 14)
