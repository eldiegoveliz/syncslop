"""A change that lands between applying a plan and its final check must not become a conflict.

Before the fix the bridge raised before saving the baseline, so a file it had
just delivered looked changed on both devices on the next pass. Real edits on
both sides must still stop as conflicts.
"""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from automation import AutomationError, Coordinator
from device_agent import Agent
from tests.test_automation import MemoryClient, MemoryNetwork, PumpingTransport

COLLECTION = 'documents'


class PostApplyChangeTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary.name)
        self.network = MemoryNetwork()
        self.agents = []
        for device, peer in (('laptop', 'phone'), ('phone', 'laptop')):
            root = self.root(device)
            (root / 'project/.git/refs/heads').mkdir(parents=True)
            (root / 'report.ods').write_text('v0')
            (root / 'notes.txt').write_text('n0')
            (root / 'old.txt').write_text('o0')
            (root / 'project/.git/refs/heads/main').write_text('ref0')
            self.agents.append(Agent(device=device, peer=peer, collection=COLLECTION, root=root,
                                     work=self.base / device / 'agent', quarantine=None,
                                     client=MemoryClient(self.network), allow_apply=True, mode='direct'))
        self.coordinator = Coordinator(PumpingTransport(self.network, self.agents), self.base / 'coordinator',
                                       COLLECTION, timeout=5, max_delete_percent=100)
        self.coordinator.baseline()

    def tearDown(self):
        for agent in self.agents:
            agent.close()
        self.temporary.cleanup()

    def root(self, device):
        return self.base / device / COLLECTION

    def write(self, device, path, text):
        target = self.root(device) / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)

    def read(self, device, path):
        target = self.root(device) / path
        return target.read_text() if target.exists() else None

    def after_apply(self, device, change):
        """Run change once, right after device applies the plan and before the final check."""
        original, fired = Agent.apply, []

        def apply(agent, plan, execute, confirm):
            result = original(agent, plan, execute, confirm)
            if execute and agent.device == device and not fired:
                fired.append(True)
                change()
            return result
        return mock.patch.object(Agent, 'apply', apply)

    def cycle(self, paths=None):
        return self.coordinator.cycle(execute=True, confirm=COLLECTION, paths=paths)

    def check_settles(self, paths, expected):
        for _ in range(3):
            try:
                report = self.cycle(paths)
            except AutomationError:
                continue
            self.assertNotEqual(report['status'], 'conflict')
            if report['status'] == 'converged':
                break
        else:
            self.fail('did not converge')
        for path, text in expected.items():
            for device in ('laptop', 'phone'):
                self.assertEqual(self.read(device, path), text, (device, path))

    def test_source_edit_after_apply_syncs_one_way_full_scan(self):
        self.write('laptop', 'report.ods', 'v1')
        with self.after_apply('phone', lambda: self.write('laptop', 'report.ods', 'v2')):
            with self.assertRaisesRegex(AutomationError, 'post-apply'):
                self.cycle()
        self.assertEqual(self.read('phone', 'report.ods'), 'v1')
        self.check_settles(None, {'report.ods': 'v2'})

    def test_source_edit_after_apply_syncs_one_way_incremental(self):
        self.write('laptop', 'report.ods', 'v1')
        with self.after_apply('phone', lambda: self.write('laptop', 'report.ods', 'v2')):
            with self.assertRaises(AutomationError):
                self.cycle(['report.ods'])
        self.check_settles(['report.ods'], {'report.ods': 'v2'})

    def test_source_edit_after_apply_in_a_partial_batch(self):
        self.coordinator.max_batch_files = 1
        self.write('laptop', 'notes.txt', 'n1')
        self.write('laptop', 'report.ods', 'v1')
        with self.after_apply('phone', lambda: self.write('laptop', 'notes.txt', 'n2')):
            with self.assertRaisesRegex(AutomationError, 'did not converge'):
                self.cycle()
        self.check_settles(None, {'notes.txt': 'n2', 'report.ods': 'v1'})

    def test_deletion_then_recreation_on_the_source(self):
        (self.root('laptop') / 'old.txt').unlink()
        with self.after_apply('phone', lambda: self.write('laptop', 'old.txt', 'recreated')):
            with self.assertRaises(AutomationError):
                self.cycle()
        self.assertIsNone(self.read('phone', 'old.txt'))
        self.check_settles(None, {'old.txt': 'recreated'})

    def test_git_ref_packed_then_recreated(self):
        # Like git pack-refs followed by a new commit: the loose ref goes, then returns with new content.
        (self.root('laptop') / 'project/.git/refs/heads/main').unlink()
        self.write('laptop', 'project/.git/packed-refs', 'packed ref0')

        def recreate():
            self.write('laptop', 'project/.git/refs/heads/main', 'ref1')
        with self.after_apply('phone', recreate):
            with self.assertRaises(AutomationError):
                self.cycle()
        self.check_settles(None, {'project/.git/refs/heads/main': 'ref1', 'project/.git/packed-refs': 'packed ref0'})

    def test_destination_edit_after_delivery_stays_a_conflict(self):
        self.write('laptop', 'report.ods', 'v1')

        def both():
            self.write('phone', 'report.ods', 'phone edit')
            self.write('laptop', 'report.ods', 'laptop edit')
        with self.after_apply('phone', both):
            with self.assertRaises(AutomationError):
                self.cycle()
        self.assertEqual(self.cycle()['status'], 'conflict')
        self.assertEqual(self.read('phone', 'report.ods'), 'phone edit')
        self.assertEqual(self.read('laptop', 'report.ods'), 'laptop edit')

    def test_edits_on_both_devices_before_a_cycle_stay_a_conflict(self):
        self.write('laptop', 'report.ods', 'laptop edit')
        self.write('phone', 'report.ods', 'phone edit')
        self.assertEqual(self.cycle()['status'], 'conflict')

    def test_untouched_paths_keep_their_agreed_state(self):
        self.write('laptop', 'report.ods', 'v1')
        with self.after_apply('phone', lambda: self.write('phone', 'notes.txt', 'phone note')):
            with self.assertRaises(AutomationError):
                self.cycle()
        # notes.txt was agreed at n0 during the scan, so the phone's later edit syncs one way.
        self.check_settles(None, {'report.ods': 'v1', 'notes.txt': 'phone note'})


if __name__ == '__main__':
    unittest.main()
