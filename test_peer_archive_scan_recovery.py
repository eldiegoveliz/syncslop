"""Archive capture failures are durable work, not a collection-wide scan stop."""
import unittest
from unittest.mock import patch
from types import SimpleNamespace
from tools.verify_peer_lifecycle import laboratory
from peer_store import PeerError
from tools.verify_peer_vault import archive_rows

class ArchiveScanRecoveryTests(unittest.TestCase):
 def test_unreadable_capture_does_not_block_other_files_and_retries_after_restart(self):
  with laboratory() as lab:
   lab.configs['a']['collections'][0].update(mode='vault',sender_bridge=True,archive_targets=['b'])
   lab.configs['b']['vault_sources']=['a'];lab.restart('b');source=lab.restart('a')
   lab.write('a','a-busy.jpg',b'pending original');lab.write('a','b-ready.jpg',b'healthy original')
   observe=source._observe
   def flaky(collection,path,item=None):
    if path=='a-busy.jpg':raise PermissionError('Generated temporary read failure')
    return observe(collection,path,item)
   with patch.object(source,'_observe',side_effect=flaky):source.scan_complete(max_entries=1)
   status=source.archive_status();self.assertEqual(status['captured_count'],1)
   self.assertEqual(status['scan_retry_count'],1)
   self.assertTrue(source.status()['local_errors'])
   source=lab.restart('a')
   self.assertEqual(source.archive_status()['scan_retry_count'],1)
   source.store.db.execute('UPDATE archive_scan_retries SET ready_at=0');source.store.db.commit()
   source._watcher=SimpleNamespace(poll=lambda timeout:[],close=lambda:None)
   source.process_events(max_entries=100)
   status=source.archive_status();self.assertEqual(status['scan_retry_count'],0)
   self.assertEqual(status['captured_count'],2)
   self.assertFalse(source.status()['local_errors'])
   lab.start('b');lab.sync('a','b')
   rows=archive_rows(lab.engines['b']);self.assertEqual(len(rows),2)
   self.assertEqual(source.archive_status()['archived_count'],2)
   self.assertEqual({lab.engines['b'].store.object_path(r['digest']).read_bytes() for r in rows},
                    {b'pending original',b'healthy original'})
 def test_root_identity_failure_still_stops_scan(self):
  with laboratory() as lab:
   lab.configs['a']['collections'][0].update(mode='vault',archive_targets=['b'])
   source=lab.restart('a');lab.write('a','photo.jpg',b'data')
   with patch.object(source,'_observe',side_effect=PeerError('Collection root identity changed')):
    with self.assertRaisesRegex(PeerError,'identity changed'):source.scan_complete()
 def test_disappearing_uncaptured_original_stays_visible_without_false_receipt(self):
  with laboratory() as lab:
   lab.configs['a']['collections'][0].update(mode='vault',sender_bridge=True,archive_targets=['b'])
   source=lab.restart('a');path=lab.write('a','photo.jpg',b'not captured yet')
   with patch.object(source,'_observe',side_effect=PermissionError('Temporarily unreadable')):source.scan_complete()
   path.unlink();source=lab.restart('a');source.scan_complete()
   status=source.archive_status()
   self.assertEqual(status['scan_retry_count'],1)
   self.assertEqual(status['captured_count'],0)
   self.assertEqual(status['archived_count'],0)
   self.assertIn('unavailable',status['scan_retries'][0]['error'])
