"""Situations that used to leave sync waiting for a person."""
import datetime
from pathlib import Path
import shutil
import tempfile
import time
import unittest
import unittest.mock

from automation import AutomationError
from device_agent import policy
from local_trash import LocalTrash
from scheduler import Scheduler
from sync_status import sync_status
from tests import test_automation


class AutomaticSyncTest(unittest.TestCase):
    def setUp(self):
        test_automation.DirectCycleTest.setUp(self)
        self.addCleanup(test_automation.DirectCycleTest.tearDown, self)
        self.laptop, self.phone = self.agents

    def scheduler(self):
        scheduler = Scheduler(self.coordinator.transport, self.base / 'coordinator',
                              ['downloads'], auto_approve_deletions=['downloads'])
        self.addCleanup(scheduler.close)
        return scheduler

    def drain(self, scheduler, limit=20):
        """Run the service loop until nothing is pending, ignoring backoff."""
        failures = []
        for _ in range(limit):
            paths = scheduler.next_paths('downloads', now=time.time() + 10000)
            if not paths:
                return failures
            try:
                report = scheduler.cycle('downloads', paths)
            except AutomationError as error:
                failures.append(error)
                scheduler.recover_failure('downloads', paths, error)
                continue
            if report['status'] == 'converged':
                scheduler.complete_paths('downloads', paths)
        self.fail(f'still pending after {limit} cycles: {failures[-1:]}')

    def trashed(self, agent, name):
        return [path for path in (agent.root.parent / 'trash').rglob(name) if path.is_file()]

    def test_long_name_does_not_block_an_approved_batch(self):
        longest, too_long = 'a' * 217, 'é' * 127
        for agent in self.agents:
            for name in (longest, too_long, 'short'):
                (agent.root / name).write_text('keep in trash')
        self.coordinator.baseline()
        for name in (longest, too_long, 'short'):
            (self.phone.root / name).unlink()
        scheduler = self.scheduler()
        scheduler.schedule_paths('downloads', [longest, too_long, 'short'], 0)
        self.assertEqual(self.drain(scheduler), [])
        for name in (longest, too_long, 'short'):
            self.assertFalse((self.laptop.root / name).exists())
            self.assertEqual(self.trashed(self.laptop, name)[0].read_text(), 'keep in trash')
            self.assertEqual(self.trashed(self.phone, name)[0].read_text(), 'keep in trash')

    def test_older_worker_that_cannot_archive_a_long_name_does_not_block(self):
        too_long = 'a' * 230
        for agent in self.agents:
            for name in (too_long, 'short'):
                (agent.root / name).write_text('keep in trash')
            archive = agent.archive_plan

            def older(plan, paths, confirm, archive=archive):
                if any(len(Path(path).name) > 217 for path in paths):
                    raise OSError(36, 'File name too long')
                return archive(plan, paths, confirm)
            agent.archive_plan = older
        self.coordinator.baseline()
        for name in (too_long, 'short'):
            (self.phone.root / name).unlink()
        scheduler = self.scheduler()
        scheduler.schedule_paths('downloads', [too_long, 'short'], 0)
        self.assertEqual(self.drain(scheduler), [])
        self.assertFalse((self.laptop.root / too_long).exists())
        self.assertTrue(self.trashed(self.laptop, too_long))
        self.assertTrue(self.trashed(self.phone, 'short'))

    def test_folder_with_only_excluded_files_is_kept_and_still_usable(self):
        for agent in self.agents:
            agent.excludes = ('*|*',)
            agent.policy = policy('downloads', agent.excludes)
            (agent.root / 'work/jobs').mkdir(parents=True)
        private = self.laptop.root / 'work/jobs/role | team.txt'
        private.write_text('laptop only')
        self.coordinator.baseline()
        shutil.rmtree(self.phone.root / 'work')
        scheduler = self.scheduler()
        scheduler.schedule_paths('downloads', [
            {'path': path, 'action': 'delete'} for path in ('work', 'work/jobs')], 0)
        self.drain(scheduler)
        self.assertEqual(private.read_text(), 'laptop only')
        self.assertFalse((self.phone.root / 'work').exists())
        self.assertEqual(scheduler.kept('downloads'), {'work', 'work/jobs'})

        (self.laptop.root / 'work/jobs/new.txt').write_text('sync me')
        scheduler.schedule_paths('downloads', ['work/jobs/new.txt'], 0)
        self.assertEqual(self.drain(scheduler), [])
        self.assertEqual((self.phone.root / 'work/jobs/new.txt').read_text(), 'sync me')

    def test_failing_member_is_isolated_from_a_held_plan(self):
        for agent in self.agents:
            (agent.root / 'bad').write_text('keep in trash')
        self.coordinator.baseline()
        for name in ('bad', 'existing.txt'):
            (self.phone.root / name).unlink()
        (self.laptop.root / 'new').write_text('ordinary file')
        retain = LocalTrash.retain

        def failing(trash, source, plan, relative, *args, **kwargs):
            if relative == 'bad':
                raise OSError(5, 'broken')
            return retain(trash, source, plan, relative, *args, **kwargs)

        scheduler = self.scheduler()
        scheduler.schedule_paths('downloads', ['bad', 'existing.txt', 'new'], 0)
        with unittest.mock.patch.object(LocalTrash, 'retain', failing):
            for _ in range(8):
                paths = scheduler.next_paths('downloads', now=time.time() + 10000)
                try:
                    report = scheduler.cycle('downloads', paths)
                except AutomationError as error:
                    scheduler.recover_failure('downloads', paths, error)
                    continue
                if report['status'] == 'converged':
                    scheduler.complete_paths('downloads', paths)
        self.assertEqual([row[0] for row in scheduler.db.execute('SELECT path FROM pending_paths')], ['bad'])
        self.assertEqual((self.phone.root / 'new').read_text(), 'ordinary file')
        self.assertFalse((self.laptop.root / 'existing.txt').exists())
        self.assertTrue((self.laptop.root / 'bad').exists())


class CalmStatusTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.now = time.time()
        self.scheduler = Scheduler(None, self.root, ['documents'])
        self.addCleanup(self.scheduler.close)
        with unittest.mock.patch('scheduler.time.time', return_value=self.now - 7200):
            self.scheduler.progress('documents', 'syncing', success=True)

    def status(self, **changes):
        stamp = datetime.datetime.fromtimestamp(self.now, datetime.timezone.utc).isoformat()
        return sync_status(self.root, self.root, {
            'sampled_at': stamp, 'collections': [{'name': 'documents'}],
            'management': {'devices': {name: {'stale': False, 'report': {'running': True}}
                                       for name in ('phone', 'laptop')}},
            'services': [{'name': name, 'state': 'active'}
                         for name in ('syncslop-scheduler', 'syncslop-queue')], **changes}, now=self.now)

    def state(self):
        return self.status()['state']

    def test_idle_connected_devices_are_in_sync(self):
        for silence, expected in ((3600, ('up_to_date', 'Devices connected and in sync')),
                                  (86401, ('waiting', 'Devices connected'))):
            result = self.status(
                management={}, sync_status_clients={'phone': self.now, 'laptop': self.now},
                queue={'worker_activity': {'agent-phone': self.now - silence, 'agent-laptop': self.now}})
            self.assertEqual((result['state'], result['title']), expected)

    def test_only_a_stopped_server_service_is_reported_as_stopped(self):
        def services(prefix, queue):
            return [{'name': prefix + 'scheduler', 'state': 'active'}, {'name': prefix + 'queue', 'state': queue}]
        for prefix in ('syncslop-', 'bridge-'):
            self.assertEqual(self.status(services=services(prefix, 'active'))['state'], 'up_to_date')
            self.assertEqual(self.status(services=services(prefix, 'failed'))['detail'],
                             'The server sync service is not running')

    def test_new_file_in_a_quiet_folder_is_syncing_until_it_stalls(self):
        self.scheduler.schedule_paths('documents', ['new'], self.now)
        self.assertEqual(self.state(), 'syncing')
        self.now += 901
        self.assertEqual(self.state(), 'attention')

    def test_only_persistent_retries_ask_for_attention(self):
        self.scheduler.schedule_paths('documents', ['a', 'b'], self.now)
        for _ in range(7):
            self.scheduler.failed_paths('documents', ['a'])
        for _ in range(20):
            self.scheduler.failed_paths('documents', ['b'], 'changing')
        self.assertEqual(self.state(), 'retrying')
        self.scheduler.failed_paths('documents', ['a'])
        self.assertEqual(self.state(), 'attention')


if __name__ == '__main__':
    unittest.main()
