"""What a server loses if its queue or history is discarded.

These document why migration must keep server state: devices do not re-announce
changes they already reported, and a missing baseline cannot express a deletion.
"""
import json
import os
from pathlib import Path
import shutil
import tempfile
import time
import unittest

from automation import Coordinator, LocalTransport
from queue_worker import Queue
from scheduler import Scheduler
from tests.released_worker import bridge_client, device_agent
from tests.test_automation import MemoryClient, MemoryNetwork, PumpingTransport


class LostServerState(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.network, self.agents = MemoryNetwork(), []
        for device, peer in (('laptop', 'phone'), ('phone', 'laptop')):
            root = self.base / device / 'documents'
            root.mkdir(parents=True)
            (root / 'old.txt').write_text('same')
            (root / 'keep.txt').write_text('same')
            config = {'device': device, 'peer': peer, 'collections': {'documents': {
                'root': root, 'mode': 'direct', 'exclude': (), 'quarantine': None}}}
            agent = device_agent.MultiAgent(config, self.base / device / 'work',
                                            MemoryClient(self.network), allow_apply=True)
            self.addCleanup(agent.close)
            self.agents.append(agent)
        self.transport = PumpingTransport(self.network, self.agents)
        self.first = self.coordinator('server')
        self.first.bootstrap_union('documents')
        self.assertEqual(self.first.cycle(execute=True, confirm='documents')['status'], 'converged')
        self.roots = [self.base / device / 'documents' for device in ('laptop', 'phone')]

    def coordinator(self, name):
        return Coordinator(self.transport, self.base / name, 'documents', timeout=5, max_delete_percent=100)

    def scheduler(self, name):
        scheduler = Scheduler(self.transport, self.base / name, ['documents'])
        self.addCleanup(scheduler.close)
        return scheduler

    def settle(self, scheduler):
        for _ in range(6):
            for agent in self.agents:
                agent.recover_changes(500)
                agent.publish_changes()
            scheduler.receive_events()

    def test_reported_changes_are_not_announced_again(self):
        scheduler = self.scheduler('server')
        self.settle(scheduler)
        scheduler.complete_paths('documents', scheduler.next_paths('documents'))
        (self.roots[1] / 'edit.txt').write_text('from the phone')
        self.agents[1].record_path_changes([
            {'collection': 'documents', 'path': 'edit.txt', 'action': 'upsert'}])
        self.settle(scheduler)
        self.assertEqual(scheduler.next_paths('documents'), ['edit.txt'])
        # The same devices reconnect to a server whose pending work was lost.
        replacement = self.scheduler('replacement')
        self.settle(replacement)
        self.assertEqual(replacement.next_paths('documents'), [])

    def test_missing_baseline_brings_deleted_files_back(self):
        (self.roots[1] / 'old.txt').unlink()
        kept = self.base / 'kept'
        shutil.copytree(self.base / 'server', kept)
        report = self.coordinator('replacement')
        report.bootstrap_union('documents')
        self.assertEqual(report.cycle(execute=True, confirm='documents')['status'], 'converged')
        self.assertTrue((self.roots[1] / 'old.txt').exists())     # the deletion was undone
        (self.roots[1] / 'old.txt').unlink()
        preserved = self.coordinator('kept')
        self.assertEqual(preserved.cycle(execute=True, confirm='documents')['status'], 'converged')
        self.assertFalse((self.roots[0] / 'old.txt').exists())    # with history it is applied


if __name__ == '__main__':
    unittest.main()
