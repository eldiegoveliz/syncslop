"""Archive capture and inventory failures remain durable, isolated work."""
from contextlib import contextmanager
import errno
import os
from pathlib import Path
import unittest
from unittest.mock import patch
from types import SimpleNamespace
from tools.verify_peer_lifecycle import laboratory
from peer_store import PeerError
from tools.verify_peer_vault import archive_rows
from peer_platform import SecureRoot, UnsafePath


@contextmanager
def failed_directory(target, *, partial=False):
    """Fail real directory enumeration at open or after a real first entry."""
    scandir=os.scandir

    def entries(path):
        if Path(path)!=target:
            return scandir(path)
        if not partial:
            raise PermissionError(errno.EACCES,'Generated directory access failure',str(path))
        class InterruptedEntries:
            def __init__(self):
                self.stream=scandir(path)
                self.first=True
            def __enter__(self):
                return self
            def __exit__(self,*args):
                self.stream.close()
            def __iter__(self):
                return self
            def __next__(self):
                if self.first:
                    self.first=False
                    return next(self.stream)
                raise OSError(errno.EIO,'Generated interrupted enumeration',str(path))
        return InterruptedEntries()

    with patch('peer_engine.os.scandir',entries):
        yield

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


class VaultInventoryRecoveryTests(unittest.TestCase):
    def configure(self, lab, *, bridged=False):
        lab.configs['a']['collections'][0].update(mode='vault',sender_bridge=bridged,archive_targets=['b'])
        lab.configs['b']['vault_sources']=['a']
        lab.restart('b')
        source=lab.restart('a')
        source._watcher=SimpleNamespace(poll=lambda timeout:[],close=lambda:None)
        return source

    def drain(self, source):
        for _ in range(100):
            source.process_events(max_entries=1)
            if not source._scans:
                return
        self.fail('Inventory did not finish: '+repr(source.progress))

    def test_directory_open_failure_continues_siblings_and_retries_without_events_after_restart(self):
        for bridged in (False,True):
            with self.subTest(bridged=bridged),laboratory() as lab:
                source=self.configure(lab,bridged=bridged)
                lab.write('a','unreadable/photo.jpg',b'original under unreadable directory')
                lab.write('a','healthy/photo.jpg',b'healthy sibling original')
                with failed_directory(lab.file('a','unreadable')):
                    source.scan_complete(max_entries=1)
                status=source.archive_status()
                self.assertEqual(status['captured_count'] if bridged else status['discovery_pending_count'],1)
                self.assertEqual(status['scan_retry_count'],1)
                self.assertEqual(status['archived_count'],0)
                self.assertEqual((status['scan_retries'][0]['path'],status['scan_retries'][0]['inventory']),
                                 ('unreadable',1))
                self.assertEqual(source.progress['shared']['phase'],'retrying')
                self.assertTrue(source.progress['shared']['inventory_incomplete'])
                self.assertTrue(source.status()['local_errors'])
                source=lab.restart('a')
                source._watcher=SimpleNamespace(poll=lambda timeout:[],close=lambda:None)
                self.assertEqual(source.archive_status()['scan_retry_count'],1)
                # The durable backoff applies even without a watcher event.
                with patch.object(source,'_walk',side_effect=AssertionError('Retry ran before ready_at')):
                    self.assertEqual(source.process_events(),{})
                source.store.db.execute('UPDATE archive_scan_retries SET ready_at=0')
                source.store.db.commit()
                self.drain(source)
                status=source.archive_status()
                self.assertEqual(status['scan_retry_count'],0)
                self.assertEqual(status['captured_count'] if bridged else status['discovery_pending_count'],2)
                self.assertEqual(source.progress['shared']['phase'],'idle')
                self.assertFalse(source.status()['local_errors'])
                self.assertFalse(source.store.db.execute('SELECT 1 FROM dirty_paths').fetchone())
                if bridged:
                    lab.start('b');lab.sync('a','b')
                    self.assertEqual(len(archive_rows(lab.engines['b'])),2)
                    self.assertEqual(source.archive_status()['archived_count'],2)

    def test_metadata_inventory_survives_gap_and_directory_stat_without_sweeping_unseen_sources(self):
        with laboratory() as lab:
            source=self.configure(lab)
            hidden=lab.write('a','unreadable/old.jpg',b'previous discovery')
            lab.write('a','healthy/old.jpg',b'healthy previous discovery')
            with patch.object(SecureRoot,'open_read',side_effect=AssertionError('Discovery opened payload')):
                source.scan_complete(max_entries=1)
                hidden.unlink()
                lab.write('a','unreadable/new.jpg',b'not yet discovered')
                lab.write('a','healthy/new.jpg',b'new healthy discovery')
                gap=SimpleNamespace(root=lab.file('a',''),path='',kind='gap')
                source._watcher.poll=lambda timeout:[gap]
                with failed_directory(lab.file('a','unreadable')):
                    self.drain(source)
                rows={r['path']:r['state'] for r in source.archive_status()['discovery_records']}
                self.assertEqual(rows['unreadable/old.jpg'],'pending')
                self.assertNotIn('unreadable/new.jpg',rows)
                self.assertEqual(rows['healthy/new.jpg'],'pending')
                # Successfully observing the directory's stat must not clear
                # the enumeration retry, even if a restart follows immediately.
                source.scan_once('shared',paths=['unreadable'],max_entries=1)
                self.assertEqual(source.archive_status()['scan_retry_count'],1)
                source=lab.restart('a')
                self.assertTrue(source.status()['local_errors'])
                source._watcher=SimpleNamespace(poll=lambda timeout:[],close=lambda:None)
                source.store.db.execute('UPDATE archive_scan_retries SET ready_at=0')
                source.store.db.commit()
                self.drain(source)
            status=source.archive_status()
            self.assertEqual(status['scan_retry_count'],0)
            rows={r['path']:r['state'] for r in status['discovery_records']}
            self.assertEqual(rows['unreadable/old.jpg'],'source_unavailable')
            self.assertEqual(rows['unreadable/new.jpg'],'pending')
            self.assertEqual(status['captured_count'],0)
            self.assertEqual(source.store.storage_usage(),0)

    def test_mid_iteration_failure_keeps_unseen_metadata_and_visits_queued_siblings(self):
        with laboratory() as lab:
            source=self.configure(lab)
            for name in ('one.jpg','two.jpg','three.jpg'):
                lab.write('a','partial/'+name,name.encode())
            source.scan_complete()
            before={r['path']:r for r in source.archive_status()['discovery_records']}
            with os.scandir(lab.file('a','partial')) as entries:
                visible=next(entries).name
            for path in before:
                if Path(path).name!=visible:
                    lab.file('a',path).unlink()
            # All but the first real entry are unseen; treating them as missing
            # would falsely mark these queued originals unavailable.
            lab.write('a','healthy/new.jpg',b'healthy file')
            with failed_directory(lab.file('a','partial'),partial=True):
                source.scan_complete(max_entries=1)
            status=source.archive_status()
            self.assertEqual(status['scan_retry_count'],1)
            self.assertEqual(status['discovery_unavailable_count'],0)
            rows={r['path']:r for r in status['discovery_records']}
            self.assertTrue(set(before)<set(rows))
            self.assertIn('healthy/new.jpg',rows)
            self.assertIn('interrupted enumeration',status['scan_retries'][0]['error'])

    def test_root_enumeration_failure_is_durable_and_does_not_sweep(self):
        with laboratory() as lab:
            source=self.configure(lab)
            photo=lab.write('a','photo.jpg',b'previous discovery')
            source.scan_complete()
            photo.unlink()
            with failed_directory(lab.file('a','')):
                source.scan_complete(max_entries=1)
            status=source.archive_status()
            self.assertEqual(status['scan_retries'][0]['path'],'')
            self.assertEqual(status['discovery_unavailable_count'],0)
            source=lab.restart('a')
            source._watcher=SimpleNamespace(poll=lambda timeout:[],close=lambda:None)
            source.store.db.execute('UPDATE archive_scan_retries SET ready_at=0')
            source.store.db.commit()
            self.drain(source)
            self.assertEqual(source.archive_status()['scan_retry_count'],0)
            self.assertEqual(source.archive_status()['discovery_unavailable_count'],1)

    def test_child_path_io_failure_is_isolated_but_unsafe_path_still_raises(self):
        with laboratory() as lab:
            source=self.configure(lab)
            lab.write('a','bad/photo.jpg',b'bad directory child')
            lab.write('a','good/photo.jpg',b'healthy child')
            resolve=source._path
            def inaccessible(collection,path,**kwargs):
                if path=='bad':
                    raise PermissionError(errno.EACCES,'Generated inaccessible child')
                return resolve(collection,path,**kwargs)
            with patch.object(source,'_path',side_effect=inaccessible):
                source.scan_complete(max_entries=1)
            self.assertEqual(source.archive_status()['scan_retry_count'],1)
            self.assertEqual(source.archive_status()['discovery_pending_count'],1)
            with patch.object(source,'_path',side_effect=UnsafePath('Generated unsafe path')):
                with self.assertRaisesRegex(UnsafePath,'unsafe path'):
                    source.scan_complete(max_entries=1)
            self.assertNotIn('shared',source._scans)
            self.assertEqual(source.progress['shared']['phase'],'blocked')
            source.scan_once(max_entries=100)
            self.assertEqual(source.archive_status()['scan_retry_count'],0)
            self.assertEqual(source.archive_status()['discovery_pending_count'],2)

    def test_child_stat_io_failure_retries_discovery_without_reading_payloads(self):
        with laboratory() as lab:
            source=self.configure(lab)
            bad=lab.write('a','bad.jpg',b'original requiring metadata retry')
            lab.write('a','good.jpg',b'healthy sibling')
            from peer_engine import stat_path
            def inaccessible(path):
                if Path(path)==bad:
                    raise OSError(errno.EIO,'Generated stat failure')
                return stat_path(path)
            with patch.object(SecureRoot,'open_read',side_effect=AssertionError('Discovery opened payload')):
                with patch('peer_engine.stat_path',side_effect=inaccessible):
                    source.scan_complete(max_entries=1)
                self.assertEqual(source.archive_status()['scan_retry_count'],1)
                self.assertEqual(source.archive_status()['discovery_pending_count'],1)
                source.store.db.execute('UPDATE archive_scan_retries SET ready_at=0')
                source.store.db.commit()
                self.drain(source)
            self.assertEqual(source.archive_status()['scan_retry_count'],0)
            self.assertEqual(source.archive_status()['discovery_pending_count'],2)
            self.assertEqual(source.archive_status()['captured_count'],0)

    def test_existing_capture_retries_upgrade_without_losing_pending_work(self):
        with laboratory() as lab:
            source=self.configure(lab,bridged=True)
            lab.write('a','photo.jpg',b'pending original')
            with patch.object(source,'_observe',side_effect=PermissionError('Generated read failure')):
                source.scan_complete()
            # Reconstruct the deployed five-column schema and restart normally.
            with source.store.db:
                source.store.db.execute('ALTER TABLE archive_scan_retries RENAME TO extended_retries')
                source.store.db.execute('''CREATE TABLE archive_scan_retries(collection TEXT,path TEXT,error TEXT,
                    attempts INTEGER NOT NULL,ready_at REAL NOT NULL,PRIMARY KEY(collection,path))''')
                source.store.db.execute('''INSERT INTO archive_scan_retries
                    SELECT collection,path,error,attempts,ready_at FROM extended_retries''')
                source.store.db.execute('DROP TABLE extended_retries')
            source=lab.restart('a')
            status=source.archive_status()
            self.assertEqual(status['scan_retry_count'],1)
            self.assertEqual(status['scan_retries'][0]['inventory'],0)
            self.assertEqual(status['scan_retries'][0]['attempts'],1)
            self.assertEqual((status['captured_count'],status['archived_count']),(0,0))
            source._watcher=SimpleNamespace(poll=lambda timeout:[],close=lambda:None)
            source.store.db.execute('UPDATE archive_scan_retries SET ready_at=0')
            source.store.db.commit()
            self.drain(source)
            self.assertEqual(source.archive_status()['scan_retry_count'],0)
            self.assertEqual(source.archive_status()['captured_count'],1)

    def test_ordinary_sync_inventory_error_still_raises_and_cannot_become_false_completion(self):
        with laboratory() as lab:
            source=lab.engines['a']
            photo=lab.write('a','bad/photo.jpg',b'ordinary sync original')
            source.scan_complete()
            original=source.store.installed('shared','bad/photo.jpg')
            photo.unlink()
            with failed_directory(lab.file('a','bad')):
                for _ in range(2):
                    with self.assertRaises(PermissionError):
                        source.scan_once('shared',max_entries=100)
                    self.assertNotIn('shared',source._scans)
                    self.assertEqual(source.store.installed('shared','bad/photo.jpg'),original)
                    self.assertEqual(source.archive_status()['scan_retry_count'],0)
            source.scan_once(max_entries=100)
            self.assertEqual(source.store.installed('shared','bad/photo.jpg')['kind'],'deleted')

    def test_root_identity_failure_remains_fatal_and_normal_scheduler_resumes_after_restore(self):
        with laboratory() as lab:
            source=self.configure(lab)
            source.scan_complete()
            root=lab.file('a','')
            saved=root.with_name('original-root')
            root.rename(saved)
            root.mkdir()
            try:
                with self.assertRaisesRegex(PeerError,'root was replaced'):
                    source.scan_once('shared')
                self.assertEqual(source.progress['shared']['phase'],'blocked')
                self.assertEqual(source.archive_status()['scan_retry_count'],0)
            finally:
                root.rmdir()
                saved.rename(root)
            source.scan_once()
            self.assertEqual(source.progress['shared']['phase'],'idle')
            self.assertFalse(source.status()['local_errors'])
