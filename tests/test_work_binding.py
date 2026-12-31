"""A queue and its work directory may never be silently separated or shared."""
from contextlib import closing
import json
import multiprocessing
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from queue_worker import Queue
from scheduler import SchedulerError, WorkBinding
import os

ROOT = Path(__file__).resolve().parents[1]


def hold(queue, work, ready, done):
    binding = WorkBinding(queue, work)
    binding.lock()
    ready.set()
    done.wait(20)
    binding.close()


class WorkBindingTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.queue, self.work = self.base / 'queue', self.base / 'work'
        self.work.mkdir()
        Queue(self.queue, shared_gid=os.getgid()).init()

    def bind(self, queue=None, work=None, **options):
        binding = WorkBinding(queue or self.queue, work or self.work)
        binding.lock()
        try:
            return binding.bind(**options)
        finally:
            binding.close()

    def legacy(self, work=None, job='a' * 32):
        """State as an older server leaves it: no binding on either side."""
        folder = (work or self.work) / 'collections/documents'
        (folder / 'jobs').mkdir(parents=True)
        (folder / 'baseline.meta.json').write_text('{}')
        (folder / 'jobs' / (job + '.json')).write_text('{}')
        sqlite3.connect((work or self.work) / 'scheduler.sqlite').execute('CREATE TABLE x (y)').connection.close()

    def transfer(self, path):
        with closing(sqlite3.connect(self.queue / 'state/bridge.sqlite')) as db, db:
            db.execute('INSERT INTO transfers (id,source,destination,path,size,sha256,state) VALUES (?,?,?,?,1,?,?)',
                       (os.urandom(8).hex(), 'coordinator', 'agent-phone', path, 'x', 'acknowledged'))

    def refuses(self, text, **options):
        with self.assertRaisesRegex(SchedulerError, text):
            self.bind(**options)

    def test_fresh_pair_binds_and_reopens(self):
        self.assertTrue(self.bind())
        self.assertTrue(self.bind())

    def test_another_work_directory_is_refused(self):
        self.bind()
        (self.base / 'new').mkdir()
        self.refuses('another work directory', work=self.base / 'new')
        self.assertFalse((self.base / 'new/coordinator.json').exists())

    def test_used_queue_with_empty_work_is_refused(self):
        self.transfer('jobs/x.json')
        self.refuses('work directory is empty')
        self.refuses('work directory is empty', adopt=True)

    def test_replaced_or_missing_queue_is_refused(self):
        self.bind()
        shutil.rmtree(self.queue)
        self.queue.mkdir()
        with self.assertRaisesRegex(SchedulerError, 'not initialized'):
            self.bind()
        (self.queue / 'state').mkdir()
        self.refuses('queue database is missing')
        Queue(self.queue, shared_gid=os.getgid()).init()
        self.refuses('different installations')

    def test_lost_history_is_refused_even_with_the_matching_identity(self):
        self.legacy()
        self.transfer('jobs/' + 'a' * 32 + '.json')
        self.assertTrue(self.bind())
        baseline = self.work / 'collections/documents/baseline.meta.json'
        baseline.rename(baseline.with_suffix('.gone'))
        self.refuses('history is missing for: documents')
        baseline.with_suffix('.gone').rename(baseline)
        (self.work / 'scheduler.sqlite').unlink()
        self.refuses('scheduler database is missing')

    def test_baseline_created_while_running_is_remembered(self):
        binding = WorkBinding(self.queue, self.work)
        binding.lock()
        binding.bind()
        folder = self.work / 'collections/pictures'
        folder.mkdir(parents=True)
        (folder / 'baseline.meta.json').write_text('{}')
        binding.remember()
        binding.close()
        shutil.rmtree(folder)
        self.refuses('history is missing for: pictures')

    def test_legacy_pair_needs_evidence_or_an_explicit_statement(self):
        self.legacy()
        self.transfer('jobs/unrelated.json')
        self.assertFalse(self.bind())
        self.assertFalse((self.work / 'coordinator.json').exists())
        with closing(sqlite3.connect(self.queue / 'state/bridge.sqlite')) as db, db:
            self.assertEqual(0, db.execute('SELECT count(*) FROM coordinator').fetchone()[0])
        self.assertTrue(self.bind(adopt=True))

    def test_interrupted_binding_is_completed(self):
        with patch.object(WorkBinding, 'save', autospec=True, side_effect=self.crash_after_first_save):
            with self.assertRaises(KeyboardInterrupt):
                self.bind()
        self.assertEqual('binding', json.loads((self.work / 'coordinator.json').read_text())['state'])
        self.assertTrue(self.bind())

    @staticmethod
    def crash_after_first_save(binding, identity, state):
        binding.record.write_text(json.dumps({'id': identity, 'state': state, 'baselines': []}))
        raise KeyboardInterrupt

    def test_two_schedulers_cannot_share_a_queue_through_different_work(self):
        ready, done = multiprocessing.Event(), multiprocessing.Event()
        other = multiprocessing.Process(target=hold, args=(self.queue, self.base / 'other', ready, done))
        other.start()
        try:
            self.assertTrue(ready.wait(10))
            result = subprocess.run([sys.executable, '-B', str(ROOT / 'scheduler.py'), '--queue', str(self.queue),
                                     '--work', str(self.work), 'bind'], capture_output=True, text=True, timeout=20)
            self.assertEqual(1, result.returncode)
            self.assertIn('already running', result.stderr)
        finally:
            done.set()
            other.join(10)


if __name__ == '__main__':
    unittest.main()
