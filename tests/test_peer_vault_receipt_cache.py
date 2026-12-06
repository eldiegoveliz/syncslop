"""Small real-HTTP proofs for durable receipts and explicit integrity checks."""
import builtins
from contextlib import contextmanager
import copy
import hashlib
import io
from pathlib import Path
import unittest
from unittest.mock import patch

import peer_store
from peer_store import PeerError, canonical
from peer_transport import PeerClient
from tools.verify_peer_vault import vault_laboratory


@contextmanager
def forbid_payload_reads(lab):
    """Fail at the actual Python file-open boundary, including Path.open."""
    original_open,original_io_open=builtins.open,io.open
    payload_roots=[engine.store.objects for engine in lab.engines.values()]
    payload_roots += [engine.store.staging for engine in lab.engines.values()]
    photos=lab.file('source','photo.jpg')
    def checked(opener):
        def open_file(file,mode='r',*args,**kwargs):
            if isinstance(file,(str,bytes,Path)):
                path=Path(file)
                if 'r' in mode and (path==photos or any(root in path.parents for root in payload_roots)):
                    raise AssertionError('Unchanged payload was opened: '+str(path))
            return opener(file,mode,*args,**kwargs)
        return open_file
    with patch('builtins.open',checked(original_open)),patch('io.open',checked(original_io_open)):
        yield


class PeerVaultReceiptCacheTests(unittest.TestCase):
    def deposited(self, lab):
        lab.configs['source']['collections'][0].update(
            mode='vault',sender_bridge=False,archive_targets=['vault-one'])
        lab.restart('source')
        payload=b'generated small photograph\x00'*701
        lab.write('source','photo.jpg',payload)
        lab.scan('source'); lab.start('vault-one'); lab.sync('source','vault-one')
        source,vault=lab.engines['source'],lab.engines['vault-one']
        return source,vault,vault.list_archives()[0],payload

    def test_cold_restart_reconnect_and_listing_open_no_unchanged_payload(self):
        with vault_laboratory() as lab:
            source,vault,record,_=self.deposited(lab)
            received=record['received_at']; verified=record['last_verified_at']
            self.assertEqual(record['integrity'],'verified')
            self.assertIsInstance(verified,int)
            with forbid_payload_reads(lab):
                source=lab.restart('source'); vault=lab.restart('vault-one')
                lab.start('vault-one'); lab.scan('source')
                for _ in range(3):
                    self.assertFalse(source.sync_once('vault-one').get('error'))
                    rows=source.list_remote_archives('vault-one')['records']
                    self.assertEqual(rows[0]['last_verified_at'],verified)
                    self.assertEqual(vault.list_archives()[0]['received_at'],received)
                    receipt=source.archive_status()['records'][0]['targets']['vault-one']
                    self.assertEqual(receipt['received_at'],received)
                    self.assertEqual(receipt['last_verified_at'],verified)

    def test_legacy_receipt_migration_reads_only_metadata_and_keeps_unknown_check_time(self):
        with vault_laboratory() as lab:
            source,vault,record,_=self.deposited(lab)
            with vault.store.db:
                vault.store.db.execute('DROP TABLE vault_integrity')
            with forbid_payload_reads(lab):
                vault=lab.restart('vault-one'); lab.start('vault-one')
                row=vault.list_archives()[0]
                self.assertTrue(row['receipt_saved'])
                self.assertEqual(row['integrity'],'needs_check')
                self.assertIsNone(row['last_verified_at'])
                response=PeerClient(source,'vault-one').request('POST','/v1/archive/receipts',
                    canonical({'ids':[record['id']]}))
                self.assertEqual(response['archived'],[record['id']])
                self.assertIsNone(response['integrity'][record['id']]['last_verified_at'])

    def test_stat_change_requests_repair_without_reading_archive(self):
        with vault_laboratory() as lab:
            _,vault,record,payload=self.deposited(lab)
            vault.store.object_path(record['digest']).write_bytes(b'!'+payload[1:])
            with forbid_payload_reads(lab):
                detail=vault.list_archives()[0]
                self.assertEqual(detail['integrity'],'needs_check')
                self.assertTrue(detail['receipt_saved'])
                result=vault.store.vault.receipts('source',[record['id']])
                self.assertEqual(result['corrupt'],[record['id']])
                self.assertEqual(result['integrity'][record['id']]['integrity'],'needs_check')

    def test_explicit_check_detects_same_size_corruption_even_with_unchanged_stat(self):
        with vault_laboratory() as lab:
            _,vault,record,payload=self.deposited(lab)
            immutable=vault.store.object_path(record['digest'])
            original_stat=peer_store.stat_path(immutable)
            immutable.write_bytes(b'!'+payload[1:])
            original_stat_path=peer_store.stat_path
            def same_metadata(path):
                return original_stat if Path(path)==immutable else original_stat_path(path)
            with patch('peer_store.stat_path',same_metadata):
                # A cached receipt describes the historical check honestly;
                # only an explicit full check promises to detect hidden rot.
                self.assertEqual(vault.list_archives()[0]['integrity'],'verified')
                result=vault.verify_archives([record['id']])
            self.assertEqual(result['checked_count'],1)
            self.assertEqual(result['records'][0]['integrity'],'corrupt')
            self.assertEqual(result['records'][0]['last_verified_at'],record['last_verified_at'])
            self.assertTrue(result['records'][0]['receipt_saved'])
            with forbid_payload_reads(lab):
                vault=lab.restart('vault-one')
                self.assertEqual(vault.list_archives()[0]['integrity'],'corrupt')

    def test_new_deduplicated_receipt_forces_sha_even_when_cached_stat_matches(self):
        with vault_laboratory() as lab:
            source,vault,record,payload=self.deposited(lab)
            next_record=copy.deepcopy(vault.store.vault.get(record['id']))
            next_record['path']=next_record['version']['path']='second-photo.jpg'
            next_record['version']['clock']['source']+=1
            next_record['version'].pop('id')
            next_record['version']['id']=hashlib.sha256(canonical(next_record['version'])).hexdigest()
            next_record['version_id']=next_record['version']['id']
            next_record['id']=vault.store.vault.identity('source',next_record['version_id'])
            immutable=vault.store.object_path(record['digest'])
            original_stat=peer_store.stat_path(immutable)
            immutable.write_bytes(b'!'+payload[1:])
            original_stat_path=peer_store.stat_path
            def same_metadata(path):
                return original_stat if Path(path)==immutable else original_stat_path(path)
            client=PeerClient(source,'vault-one')
            with patch('peer_store.stat_path',same_metadata):
                offer=client.request('POST','/v1/archive/offer',canonical({'records':[next_record]}))
                self.assertEqual(offer['missing'],[])
                with self.assertRaises(PeerError):
                    client.request('POST','/v1/archive/commit',canonical({'ids':[next_record['id']]}))
            self.assertIsNone(vault.store.db.execute('SELECT 1 FROM vault_records WHERE id=?',
                (next_record['id'],)).fetchone())

    def test_explicit_bounded_scan_resumes_durable_cursor_after_restart(self):
        with vault_laboratory() as lab:
            _,vault,record,payload=self.deposited(lab)
            deferred=vault.verify_archives(max_bytes=len(payload)-1,restart=True)
            self.assertEqual(deferred['checked_count'],0)
            self.assertEqual(deferred['deferred_ids'],[record['id']])
            self.assertTrue(deferred['pending'])
            first=vault.verify_archives(limit=1,max_bytes=len(payload))
            self.assertEqual(first['checked_count'],1)
            self.assertFalse(first['pending'])
            with forbid_payload_reads(lab):
                vault=lab.restart('vault-one')
                next_batch=vault.verify_archives(limit=1,max_bytes=len(payload))
                self.assertEqual(next_batch['checked_count'],0)
                self.assertEqual(next_batch['cursor'],first['cursor'])


if __name__=='__main__':
    unittest.main()
