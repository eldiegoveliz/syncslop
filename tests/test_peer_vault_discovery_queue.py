"""Small, real-file proofs for metadata discovery before direct vault capture."""
from contextlib import contextmanager
import hashlib
from pathlib import Path
import sqlite3
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from peer_platform import SecureRoot
from tools.verify_peer_lifecycle import laboratory


@contextmanager
def source_reads(root):
    """Count bytes actually read from originals, including across restarts."""
    original=SecureRoot.open_read
    measured={'bytes':0,'paths':[]}

    class Reader:
        def __init__(self,stream):
            self.stream=stream

        def __getattr__(self,name):
            return getattr(self.stream,name)

        def read(self,size=-1):
            chunk=self.stream.read(size)
            measured['bytes']+=len(chunk)
            return chunk

    @contextmanager
    def opened(secure,relative):
        with original(secure,relative) as stream:
            if Path(secure.root)==root:
                measured['paths'].append(relative)
                yield Reader(stream)
            else:
                yield stream

    with patch.object(SecureRoot,'open_read',opened):
        yield measured


def configure_direct(lab, targets=('b',)):
    lab.configs['a']['collections'][0].update(mode='vault',sender_bridge=False,archive_targets=list(targets))
    for target in targets:
        lab.configs[target]['vault_sources']=['a']
        lab.restart(target)
    return lab.restart('a')


class VaultDiscoveryQueueTests(unittest.TestCase):
    def test_targeted_deletion_sweep_stays_within_requested_prefix(self):
        with laboratory() as lab:
            source=configure_direct(lab)
            first=lab.write('a','album/photo.jpg',b'first')
            other=lab.write('a','album-other/photo.jpg',b'other')
            source.scan_complete()
            first.unlink()
            other.unlink()
            with source_reads(lab.file('a','')) as reads:
                source.scan_once('shared',paths=['album'],max_entries=100)
                while source.progress['shared']['phase']!='idle':
                    source.scan_once('shared',max_entries=100)
                rows={row['path']:row for row in source.archive_status()['discovery_records']}
                self.assertEqual(rows['album/photo.jpg']['state'],'source_unavailable')
                self.assertEqual(rows['album-other/photo.jpg']['state'],'pending')
                source.scan_once('shared',paths=['album-other/photo.jpg'],max_entries=100)
                while source.progress['shared']['phase']!='idle':
                    source.scan_once('shared',max_entries=100)
                self.assertEqual(source.archive_status()['discovery_unavailable_count'],2)
                self.assertEqual(reads['bytes'],0)

    def test_offline_discovery_and_restart_walk_never_open_original_payloads(self):
        with laboratory() as lab:
            source=configure_direct(lab)
            original=lab.write('a','album/photo.jpg',b'original photo'*257)
            with source_reads(lab.file('a','')) as reads,patch.object(
                    source.store,'capture',side_effect=AssertionError('Discovery copied payload')):
                source.scan_complete(max_entries=1)
                status=source.status()
                self.assertEqual(status['archive_discovery_pending_count'],1)
                self.assertEqual(status['archive_pending_count'],1)
                self.assertEqual(status['archive_captured_count'],0)
                row=status['archive_discovery'][0]
                self.assertEqual((row['path'],row['size'],row['state']),
                    ('album/photo.jpg',original.stat().st_size,'pending'))
                self.assertNotIn('digest',row)
                self.assertNotIn('id',row)
                self.assertTrue(source.sync_once('b')['waiting'])
                source=lab.restart('a')
                source.scan_complete(max_entries=1)
                self.assertEqual(source.archive_status()['discovery_pending_count'],1)
                self.assertEqual(reads,{'bytes':0,'paths':[]})
            self.assertEqual(source.store.storage_usage(),0)
            self.assertFalse(list(source.store.objects.rglob('*.blob')))
            self.assertFalse(list(source.store.staging.iterdir()))

    def test_bounded_preparation_hashes_each_new_path_once_for_all_targets(self):
        with laboratory(devices=('a','b','c')) as lab:
            source=configure_direct(lab,targets=('b','c'))
            payloads={name:(name.encode()*4096) for name in ('one.jpg','two.jpg','three.jpg')}
            for name,payload in payloads.items():
                lab.write('a',name,payload)
            source.scan_complete(max_entries=1)
            with source_reads(lab.file('a','')) as reads:
                first=source.prepare_vault_sources('b',max_entries=1)
                self.assertEqual((first['prepared'],first['pending']),(1,2))
                self.assertEqual(len(reads['paths']),1)
                second=source.prepare_vault_sources('c',max_entries=2)
                self.assertEqual((second['prepared'],second['pending']),(2,0))
                self.assertEqual(source.prepare_vault_sources('b')['prepared'],0)
                self.assertEqual(reads['bytes'],sum(map(len,payloads.values())))
                self.assertCountEqual(reads['paths'],payloads)
                source=lab.restart('a')
                source.scan_complete(max_entries=1)
                self.assertEqual(source.prepare_vault_sources('c')['prepared'],0)
                self.assertEqual(len(reads['paths']),3)
            status=source.archive_status()
            self.assertEqual(status['captured_count'],3)
            self.assertEqual(status['targets_pending'],{'b':3,'c':3})
            self.assertTrue(all(set(row['targets'])=={'b','c'} for row in status['records']))
            self.assertEqual(source.store.storage_usage(),0)

    def test_changed_pending_metadata_replaces_unhashed_observation(self):
        with laboratory() as lab:
            source=configure_direct(lab)
            path=lab.write('a','photo.jpg',b'first observation')
            source.scan_complete()
            path.write_bytes(b'newest bytes replace the unarchived observation')
            with source_reads(lab.file('a','')) as reads:
                source.scan_complete()
                status=source.archive_status()
                self.assertEqual((status['captured_count'],status['discovery_pending_count']),(0,1))
                self.assertEqual(status['discovery_records'][0]['size'],path.stat().st_size)
                self.assertEqual(reads['bytes'],0)
                source.prepare_vault_sources('b')
            self.assertEqual(reads['bytes'],path.stat().st_size)
            status=source.archive_status()
            self.assertEqual((status['captured_count'],status['discovery_pending_count']),(1,0))
            self.assertEqual(status['records'][0]['digest'],hashlib.sha256(path.read_bytes()).hexdigest())

    def test_missing_discovered_original_stays_visible_until_it_returns(self):
        with laboratory() as lab:
            source=configure_direct(lab)
            path=lab.write('a','photo.jpg',b'pending unique original')
            source.scan_complete()
            path.unlink()
            source=lab.restart('a')
            with source_reads(lab.file('a','')) as reads:
                source.scan_complete()
                status=source.archive_status()
                self.assertEqual((status['pending_count'],status['discovery_unavailable_count']),(1,1))
                self.assertEqual(status['targets_pending'],{'b':1})
                self.assertEqual(status['discovery_records'][0]['state'],'source_unavailable')
                self.assertEqual(source.prepare_vault_sources('b')['pending'],1)
                self.assertEqual(reads['bytes'],0)
            self.assertEqual(source.archive_status()['captured_count'],0)
            path.write_bytes(b'returned original')
            source.scan_complete()
            self.assertEqual(source.archive_status()['discovery_unavailable_count'],0)
            source.prepare_vault_sources('b')
            self.assertEqual(source.archive_status()['discovery_pending_count'],0)

    def test_watcher_gap_discovers_new_file_with_metadata_only(self):
        with laboratory() as lab:
            source=configure_direct(lab)
            source.scan_complete()
            lab.write('a','gap/photo.jpg',b'new file while watcher lost events')
            events=[SimpleNamespace(root=lab.file('a',''),path='',kind='gap')]
            source._watcher=SimpleNamespace(poll=lambda timeout:events,close=lambda:None)
            with source_reads(lab.file('a','')) as reads:
                source.process_events(max_entries=1)
                while source.progress['shared']['phase']!='idle':
                    source.scan_once(max_entries=1)
                self.assertEqual(source.archive_status()['discovery_pending_count'],1)
                self.assertEqual(reads['bytes'],0)

    def test_queue_removal_rolls_back_with_failed_journal_transition(self):
        with laboratory() as lab:
            source=configure_direct(lab)
            lab.write('a','photo.jpg',b'queue and journal share one commit')
            source.scan_complete()
            source.store.db.execute('''CREATE TEMP TRIGGER reject_discovery_delete
                BEFORE DELETE ON vault_discovery BEGIN SELECT RAISE(ABORT,'generated rollback'); END''')
            with self.assertRaisesRegex(sqlite3.IntegrityError,'generated rollback'):
                source.prepare_vault_sources('b')
            status=source.archive_status()
            self.assertEqual((status['captured_count'],status['discovery_pending_count']),(0,1))
            source=lab.restart('a')
            self.assertEqual(source.prepare_vault_sources('b')['prepared'],1)
            self.assertEqual(source.archive_status()['discovery_pending_count'],0)

    def test_unreadable_source_does_not_hide_the_next_bounded_queue_entry(self):
        with laboratory() as lab:
            source=configure_direct(lab)
            lab.write('a','a-unreadable.jpg',b'temporarily unreadable original')
            lab.write('a','b-readable.jpg',b'available original')
            source.scan_complete()
            secure=source.collections['shared']['secure']
            original=secure.open_read

            def opened(path):
                if path=='a-unreadable.jpg':
                    raise PermissionError('Generated unreadable original')
                return original(path)

            with patch.object(secure,'open_read',side_effect=opened):
                self.assertEqual(source.prepare_vault_sources('b',max_entries=1)['unavailable'],1)
                self.assertEqual(source.prepare_vault_sources('b',max_entries=1)['prepared'],1)
                self.assertEqual(source.prepare_vault_sources('b',max_entries=1)['unavailable'],1)
            self.assertEqual(source.archive_status()['discovery_pending_count'],1)
            self.assertEqual(source.prepare_vault_sources('b',max_entries=1)['prepared'],1)

    def test_cancelled_preparation_preserves_queue_until_explicit_resume(self):
        with laboratory() as lab:
            source=configure_direct(lab)
            lab.write('a','photo.jpg',b'pending through cancelled transfers')
            source.scan_complete()
            source.cancel_transfers()
            with source_reads(lab.file('a','')) as reads:
                result=source.prepare_vault_sources('b')
                self.assertEqual((result['prepared'],result['pending']),(0,1))
                self.assertEqual(reads['bytes'],0)
            source.resume_transfers()
            self.assertEqual(source.prepare_vault_sources('b')['prepared'],1)

    def test_authenticated_accepting_hello_is_required_before_any_payload_read(self):
        with laboratory() as lab:
            source=configure_direct(lab)
            lab.configs['b']['vault_sources']=[]
            lab.restart('b')
            lab.start('b')
            lab.write('a','photo.jpg',b'actual authenticated archive contents')
            source.scan_complete()
            with source_reads(lab.file('a','')) as reads:
                rejected=source.sync_once('b')
                self.assertTrue(rejected['archive_waiting'])
                self.assertEqual(reads['bytes'],0)
                self.assertEqual(source.archive_status()['captured_count'],0)
                lab.configs['b']['vault_sources']=['a']
                lab.restart('b')
                lab.start('b')
                result=source.sync_once('b')
                self.assertFalse(result.get('error'),result)
                self.assertFalse(result['archive_waiting'])
                self.assertEqual(source.archive_status()['archived_count'],1)
                self.assertGreater(reads['bytes'],0)
                before=reads['bytes']
                source=lab.restart('a')
                source.scan_complete()
                source.sync_once('b')
                self.assertEqual(reads['bytes'],before)


if __name__=='__main__':
    unittest.main()
