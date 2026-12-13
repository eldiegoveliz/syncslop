import json
from pathlib import Path
import tempfile
import time
import unittest

from sync_status import review_detail


class ReviewStatusTest(unittest.TestCase):
    def test_only_verified_different_batch_is_shown_as_completed(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            hold = {'plan_id': 'b'*32, 'guard': {'delete_entries': 200}}
            path = directory / 'runs/example/report.json'
            path.parent.mkdir(parents=True)
            run = {'approved_plan': {'plan_id': 'a'*32}, 'summary': {'delete': 200},
                   'verified': {'paths': 200}, 'status': 'partial', 'path': 'private.txt'}
            for state in ('partial', 'approval-stale', 'converged'):
                run['status'] = state
                path.write_text(json.dumps(run))
                text = review_detail(directory, hold, time.time()+1)
                self.assertIn('bbbbbbbb (200 items)', text)
                self.assertNotIn('private', text)
                self.assertEqual('aaaaaaaa completed' in text, state == 'converged')
            self.assertNotIn('completed', review_detail(directory, hold, time.time()+90000))
            hold['plan_id'] = 'a'*32
            self.assertNotIn('completed', review_detail(directory, hold, time.time()+1))
