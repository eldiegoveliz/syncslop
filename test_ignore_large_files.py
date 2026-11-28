import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from scheduler import Scheduler


class IgnoreLargeFilesTest(unittest.TestCase):
    def test_blocked_large_file_is_durably_excluded_and_small_files_resume(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            scheduler=Scheduler(object(),root,['downloads'],ignore_oversized=True)
            scheduler.schedule_paths('downloads',[{'path':'videos/movie.mkv','action':'upsert'},
                {'path':'videos/note.txt','action':'upsert'},{'path':'videos','action':'delete'}],0)
            with patch('scheduler.Coordinator') as coordinator:
                coordinator.return_value.cycle.return_value={'status':'blocked','blocked':{
                    'reason':'file exceeds the safe VPS batch size','paths':['videos/movie.mkv']}}
                report=scheduler.cycle('downloads',scheduler.next_paths('downloads'))
                self.assertEqual(report['status'],'partial')
                self.assertEqual(report['verified']['paths'],0)
            scheduler.close()
            restarted=Scheduler(object(),root,['downloads'],ignore_oversized=True)
            self.addCleanup(restarted.close)
            self.assertEqual(restarted.next_paths('downloads'),['videos/note.txt'])
            restarted.schedule_paths('downloads',[{'path':'videos/movie.mkv','action':'delete'},
                {'path':'videos','action':'delete'},{'path':'videos/new.txt','action':'upsert'}],0)
            self.assertEqual(restarted.next_paths('downloads'),['videos/new.txt','videos/note.txt'])
            with patch('scheduler.Coordinator') as coordinator:
                coordinator.return_value.cycle.return_value={'status':'converged'}
                self.assertEqual(restarted.cycle('downloads',['videos/new.txt'])['status'],'converged')
                coordinator.return_value.cycle.assert_called_once_with(execute=True,confirm='downloads',paths=['videos/new.txt'])

    def test_opt_in_does_not_override_other_blocks(self):
        with tempfile.TemporaryDirectory() as directory:
            scheduler=Scheduler(object(),Path(directory),['downloads'],ignore_oversized=True)
            self.addCleanup(scheduler.close)
            report={'status':'blocked','blocked':{'reason':'different safety guard','paths':['anything']}}
            with patch('scheduler.Coordinator') as coordinator:
                coordinator.return_value.cycle.return_value=report
                self.assertEqual(scheduler.cycle('downloads',['anything']),report)
            self.assertEqual(scheduler.ignored('downloads'),set())

    def test_existing_large_baseline_is_not_deleted_or_transferred(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);folder=root/'collections/downloads';folder.mkdir(parents=True)
            (folder/'baseline.snapshot.json').write_text(json.dumps({'entries':[{'path':'large','kind':'file','size':600000001}]}))
            scheduler=Scheduler(object(),root,['downloads'],ignore_oversized=True)
            self.addCleanup(scheduler.close)
            scheduler.schedule_paths('downloads',[{'path':'large','action':'delete'}],0)
            with patch('scheduler.Coordinator') as coordinator:
                self.assertEqual(scheduler.cycle('downloads',['large'])['ignored_large_files'],['large'])
                coordinator.return_value.cycle.assert_not_called()
