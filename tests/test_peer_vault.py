"""Vault boundaries that complement the independent network lifecycle proof."""
import errno
import hashlib
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from peer_engine import PeerEngine
from peer_store import PeerError, PeerStore, canonical
import peer_store
from peer_transport import PeerClient, PeerServer
from tools.verify_peer_vault import archive_rows, source_rows, vault_laboratory


class PeerVaultBoundaryTests(unittest.TestCase):
    def test_remote_chunk_restore_and_idle_receipts_do_not_rehash_unchanged_payload_per_request(self):
        with vault_laboratory() as lab:
            payload=b'x'*(3*1024*1024+17)
            lab.write('source','large.bin',payload); lab.scan('source')
            lab.start('vault-one'); lab.sync('source','vault-one')
            source,vault=lab.engines['source'],lab.engines['vault-one']
            record=archive_rows(vault)[0]; immutable=vault.store.object_path(record['digest'])
            vault.store._object_cache.clear()
            original=peer_store.digest_file; hashed=[]
            def measured(path,*args,**kwargs):
                if Path(path)==immutable: hashed.append(path)
                return original(path,*args,**kwargs)
            with patch('peer_store.digest_file',measured):
                source.restore_remote_archive('vault-one',record['id'],str(lab.root/'restored-large.bin'))
                for _ in range(3): source.sync_once('vault-one')
            self.assertEqual(len(hashed),1)
            self.assertEqual((lab.root/'restored-large.bin').read_bytes(),payload)

    def test_remote_restore_to_synced_folder_fits_exactly_one_new_quota_object(self):
        with vault_laboratory() as lab:
            payload=b'one immutable allocation during remote restore'*100
            lab.write('source','original.txt',payload); lab.scan('source')
            lab.start('vault-one'); lab.sync('source','vault-one')
            source=lab.engines['source']; record=archive_rows(lab.engines['vault-one'])[0]
            source.store.object_path(record['digest']).unlink(); source.store.adjust_usage(-len(payload))
            before=source.store.storage_usage(); source.store.storage_budget_bytes=before+len(payload)
            target=lab.file('source','recovered.txt')
            result=source.restore_remote_archive('vault-one',record['id'],str(target))
            self.assertEqual(target.read_bytes(),payload)
            self.assertTrue(result['version'])
            self.assertEqual(source.store.installed('shared','recovered.txt')['id'],result['version'])
            self.assertEqual(source.store.storage_usage(),before+len(payload))

    def test_restore_quota_failure_publishes_no_file_or_new_version(self):
        with vault_laboratory() as lab:
            payload=b'insufficient budget must fail before publication'
            lab.write('source','original.txt',payload); lab.scan('source')
            lab.start('vault-one'); lab.sync('source','vault-one')
            source=lab.engines['source']; record=archive_rows(lab.engines['vault-one'])[0]
            source.store.storage_budget_bytes=source.store.storage_usage()+len(payload)-1
            target=lab.file('source','recovered.txt')
            count=source.archive_status()['captured_count']
            with self.assertRaises(PeerError): source.restore_remote_archive('vault-one',record['id'],str(target))
            self.assertFalse(target.exists())
            self.assertIsNone(source.store.installed('shared','recovered.txt'))
            self.assertEqual(source.archive_status()['captured_count'],count)

    def test_restore_restarts_recover_intent_before_and_after_publication(self):
        for boundary in ('archive_restore_intent_committed','archive_restore_published'):
            with self.subTest(boundary=boundary),vault_laboratory() as lab:
                payload=b'restore intent survives interrupted publication'
                lab.write('source','saved.txt',payload); lab.scan('source')
                lab.start('vault-one'); lab.sync('source','vault-one')
                vault=lab.engines['vault-one']; record=archive_rows(vault)[0]
                target=lab.file('vault-one','recovered.txt')
                def interrupt(actual):
                    if actual==boundary: raise OSError('generated crash boundary')
                vault.store.fault_hook=interrupt
                with self.assertRaises(OSError): vault.restore_archive(record['id'],str(target))
                self.assertEqual(vault.store.db.execute('SELECT count(*) FROM vault_restores').fetchone()[0],1)
                vault=lab.restart('vault-one')
                self.assertEqual(target.read_bytes(),payload)
                installed=vault.store.installed('unrelated','recovered.txt')
                self.assertTrue(installed['id'])
                version=json.loads(vault.store.db.execute('SELECT value FROM versions WHERE id=?',(installed['id'],)).fetchone()[0])
                self.assertEqual(version['origin'],'vault-one')
                self.assertNotEqual(version['id'],record['version_id'])
                self.assertEqual(vault.store.db.execute('SELECT count(*) FROM vault_restores').fetchone()[0],0)
                self.assertEqual(vault.status()['pending_apply'],0)

    def test_interrupted_restore_waits_for_paused_collection_then_recovers_on_resume(self):
        with vault_laboratory() as lab:
            payload=b'paused restore survives restart and resumes without another restart'
            lab.write('source','saved.txt',payload); lab.scan('source')
            lab.start('vault-one'); lab.sync('source','vault-one')
            vault=lab.engines['vault-one']; record=archive_rows(vault)[0]
            target=lab.file('vault-one','resume-restore.txt')
            def interrupt(boundary):
                if boundary=='archive_restore_intent_committed':
                    raise OSError('generated interruption before publication')
            vault.store.fault_hook=interrupt
            with self.assertRaises(OSError):
                vault.restore_archive(record['id'],str(target))
            vault.set_paused('unrelated',True)
            vault=lab.restart('vault-one')
            self.assertFalse(target.exists())
            vault.set_paused('unrelated',False)
            vault.apply_pending()
            self.assertEqual(target.read_bytes(),payload)
            self.assertEqual(vault.store.db.execute('SELECT count(*) FROM vault_restores').fetchone()[0],0)

    @unittest.skipIf(os.name=='nt','POSIX publication hook')
    def test_concurrent_restore_destination_creator_rolls_back_claimed_version_and_intent(self):
        with vault_laboratory() as lab:
            lab.write('source','saved.txt',b'requested archived contents'); lab.scan('source')
            lab.start('vault-one'); lab.sync('source','vault-one')
            vault=lab.engines['vault-one']; record=archive_rows(vault)[0]
            original=peer_store._publish_no_replace
            def competitor(source,target,parent_fd):
                descriptor=os.open(target,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600,dir_fd=parent_fd)
                with os.fdopen(descriptor,'wb') as stream: stream.write(b'concurrent creator contents')
                return original(source,target,parent_fd)
            target=lab.file('vault-one','raced.txt')
            count=vault.store.db.execute('SELECT count(*) FROM versions').fetchone()[0]
            with patch('peer_store._publish_no_replace',competitor),self.assertRaises(FileExistsError):
                vault.restore_archive(record['id'],str(target))
            self.assertEqual(target.read_bytes(),b'concurrent creator contents')
            self.assertEqual(vault.store.db.execute('SELECT count(*) FROM versions').fetchone()[0],count)
            self.assertEqual(vault.store.db.execute('SELECT count(*) FROM vault_restores').fetchone()[0],0)
            self.assertEqual(vault.store.db.execute('SELECT count(*) FROM apply_intents').fetchone()[0],0)

    def test_downgraded_vault_invalidates_archived_receipt_and_reinstates_custody_hold(self):
        original=PeerServer.dispatch
        def legacy(server,peer,method,endpoint,body):
            result,kind=original(server,peer,method,endpoint,body)
            if endpoint=='/v1/hello':
                value=json.loads(result); value.pop('vault_version'); value.pop('vault_accepting')
                result=canonical(value)
            return result,kind
        with vault_laboratory() as lab:
            lab.configs['source']['collections'][0]['archive_targets']=['vault-one']
            source=lab.restart('source')
            payload=b'surviving source bytes remain pinned after capability loss'
            lab.write('source','saved.txt',payload); lab.scan('source')
            lab.start('vault-one'); lab.sync('source','vault-one')
            self.assertEqual(source.archive_status()['archived_count'],1)
            self.assertEqual(source.status()['peers']['vault-one']['pending'],0)
            self.assertFalse(source.status()['peers']['vault-one']['waiting'])
            with patch.object(PeerServer,'dispatch',legacy): source.sync_once('vault-one')
            self.assertEqual(source_rows(source)[0]['targets']['vault-one']['state'],'unsupported')
            self.assertEqual(source.archive_status()['archived_count'],0)
            digest=hashlib.sha256(payload).hexdigest()
            self.assertIsNotNone(source.store.db.execute('SELECT 1 FROM incoming WHERE peer=? AND id=?',
                (source.store.vault.CUSTODY_PEER,digest)).fetchone())

    def test_legacy_gc_compatible_holds_are_digest_only_and_release_on_explicit_purge(self):
        with vault_laboratory() as lab:
            payload=b'legacy incoming collector sees only a reserved custody digest'
            lab.write('source','saved.txt',payload); lab.scan('source')
            lab.start('vault-two'); lab.sync('source','vault-two')
            vault=lab.engines['vault-two']; record=archive_rows(vault)[0]
            rows=list(vault.store.db.execute('SELECT peer,id,value FROM incoming'))
            self.assertEqual(rows,[(vault.store.vault.CUSTODY_PEER,record['digest'],canonical({'digest':record['digest']}).decode())])
            self.assertEqual(vault.store.db.execute('SELECT count(*) FROM versions').fetchone()[0],0)
            self.assertEqual(vault.store.db.execute('SELECT count(*) FROM receipts').fetchone()[0],0)
            vault.purge_archives([record['id']],confirm='PURGE')
            self.assertEqual(vault.store.db.execute('SELECT count(*) FROM incoming').fetchone()[0],0)
            self.assertFalse(vault.store.object_path(record['digest']).exists())

    def test_late_receiver_purge_reconciles_source_after_confirmed_receipt(self):
        with vault_laboratory() as lab:
            lab.write('source','saved.txt',b'durable custody then deliberate purge')
            lab.scan('source'); lab.start('vault-one'); lab.sync('source','vault-one')
            source,vault=lab.engines['source'],lab.engines['vault-one']
            record=archive_rows(vault)[0]
            self.assertEqual(source_rows(source)[0]['targets']['vault-one']['state'],'archived')
            vault.purge_archives([record['id']],confirm='PURGE')
            source=lab.restart('source')
            source.sync_once('vault-one')
            row=source_rows(source)[0]
            self.assertEqual(row['targets']['vault-one']['state'],'purged')
            self.assertFalse(row['complete'])
            self.assertEqual(source.archive_status()['archived_count'],0)
            self.assertFalse(archive_rows(vault))

    def test_receiver_corruption_reconciles_and_repairs_from_pending_source_pin(self):
        with vault_laboratory() as lab:
            payload=b'repair archive from original immutable content'
            lab.write('source','repair.txt',payload); lab.scan('source')
            lab.start('vault-one'); lab.sync('source','vault-one')
            source,vault=lab.engines['source'],lab.engines['vault-one']
            record=archive_rows(vault)[0]
            vault.store.object_path(record['digest']).write_bytes(b'x'*len(payload))
            source.sync_once('vault-one')
            self.assertEqual(vault.store.object_path(record['digest']).read_bytes(),payload)
            self.assertEqual(source_rows(source)[0]['targets']['vault-one']['state'],'archived')

    def test_legacy_hello_never_counts_as_archive_receipt(self):
        original=PeerServer.dispatch
        def legacy(server,peer,method,endpoint,body):
            result,kind=original(server,peer,method,endpoint,body)
            if endpoint=='/v1/hello':
                value=json.loads(result); value.pop('vault_version'); value.pop('vault_accepting')
                result=canonical(value)
            return result,kind
        with vault_laboratory() as lab,patch.object(PeerServer,'dispatch',legacy):
            lab.write('source','old-peer.txt',b'keep until a capable vault acknowledges')
            lab.scan('source'); lab.start('vault-one')
            source=lab.engines['source']; source.sync_once('vault-one')
            self.assertEqual(source_rows(source)[0]['targets']['vault-one']['state'],'unsupported')
            self.assertFalse(archive_rows(lab.engines['vault-one']))
            self.assertEqual(source.archive_status()['pending_count'],1)
            self.assertTrue(source.store.vault.pinned(hashlib.sha256(b'keep until a capable vault acknowledges').hexdigest()))

    def test_paused_first_protocol_batch_cannot_starve_other_collection(self):
        with vault_laboratory() as lab:
            source=lab.engines['source']
            for index in range(128):
                lab.write('source','paused.txt',str(index).encode()); lab.scan('source')
            additional=lab.root/'source'/'second-files'; additional.mkdir()
            lab.configs['source']['collections'].append({'id':'second','root':str(additional),'archive_targets':['vault-one']})
            source=lab.restart('source'); source.set_paused('shared',True)
            (additional/'active.txt').write_bytes(b'other collection must advance')
            lab.scan('source'); lab.start('vault-one')
            for _ in range(3): source.sync_once('vault-one')
            rows=archive_rows(lab.engines['vault-one'])
            self.assertEqual([(row['collection'],row['path']) for row in rows],[('second','active.txt')])
            status=source.archive_status(limit=1000)
            self.assertEqual(status['pending_count'],128)
            self.assertTrue(all(row['targets']['vault-one']['state']=='paused' for row in status['records'] if row['collection']=='shared'))

    def test_disable_last_source_on_dedicated_vault_preserves_recovery(self):
        with vault_laboratory() as lab:
            lab.write('source','saved.txt',b'history survives disabling new deposits')
            lab.scan('source'); lab.start('vault-two'); lab.sync('source','vault-two')
            record=archive_rows(lab.engines['vault-two'])[0]
            lab.configs['vault-two']['vault_sources']=[]
            vault=lab.restart('vault-two'); lab.start('vault-two')
            self.assertEqual(vault.scan_complete(),{})
            self.assertEqual(vault.status()['archive_count'],1)
            rows=lab.engines['source'].list_remote_archives('vault-two')
            self.assertEqual(rows['total'],1)
            target=lab.root/'recovered-after-optout.txt'
            lab.engines['source'].restore_remote_archive('vault-two',record['id'],str(target))
            self.assertEqual(target.read_bytes(),b'history survives disabling new deposits')

    def test_backfill_only_available_local_origins_and_unchanged_restart_skips_hashing(self):
        with vault_laboratory() as lab:
            lab.configs['source']['collections'][0]['archive_targets']=[]
            source=lab.restart('source')
            for payload in (b'before selecting a vault one',b'before selecting a vault two'):
                lab.write('source','versions.txt',payload); lab.scan('source')
            self.assertEqual(source.archive_status()['captured_count'],0)
            lab.configs['source']['collections'][0]['archive_targets']=['vault-one']
            source=lab.restart('source')
            self.assertEqual(source.archive_status()['captured_count'],2)
            with patch.object(PeerStore,'object_valid',side_effect=AssertionError('unchanged restart rehashed history')):
                lab.restart('source')

    def test_archive_purge_preserves_same_digest_used_by_normal_sync_head(self):
        with vault_laboratory() as lab:
            lab.configs['mirror']['vault_sources']=['source']
            lab.restart('mirror')
            lab.configs['source']['collections'][0]['archive_targets']=['mirror']
            source=lab.restart('source'); lab.start('mirror')
            payload=b'one quota-accounted object shared by sync and archive'
            lab.write('source','shared.txt',payload); lab.scan('source'); lab.sync('source','mirror')
            mirror=lab.engines['mirror']; record=archive_rows(mirror)[0]
            self.assertEqual(mirror.store.storage_usage(),len(payload))
            self.assertEqual(lab.file('mirror','shared.txt').read_bytes(),payload)
            mirror.purge_archives([record['id']],confirm='PURGE')
            self.assertEqual(mirror.store.object_path(record['digest']).read_bytes(),payload)
            self.assertEqual(lab.file('mirror','shared.txt').read_bytes(),payload)

    @unittest.skipUnless(sys.platform.startswith('linux'),'Linux renameat2 no-replace boundary')
    def test_restore_uses_no_replace_rename_when_filesystem_has_no_hardlinks(self):
        with vault_laboratory() as lab:
            payload=b'atomic restore on FAT-like filesystem'
            lab.write('source','saved.txt',payload); lab.scan('source')
            lab.start('vault-one'); lab.sync('source','vault-one')
            vault=lab.engines['vault-one']; record=archive_rows(vault)[0]
            target=lab.root/'restored.txt'
            with patch('peer_store.os.link',side_effect=OSError(errno.EPERM,'hardlinks unsupported')):
                vault.restore_archive(record['id'],str(target))
            self.assertEqual(target.read_bytes(),payload)
            with self.assertRaises(PeerError): vault.restore_archive(record['id'],str(target))
            self.assertEqual(target.read_bytes(),payload)

    def test_archive_authority_and_metadata_rejected_over_authenticated_network(self):
        with vault_laboratory() as lab:
            lab.write('source','saved.txt',b'authenticated source authority')
            lab.scan('source'); lab.start('vault-one')
            source=lab.engines['source']; record=json.loads(source.store.db.execute('SELECT value FROM vault_outbox').fetchone()[0])
            impostor=PeerClient(lab.engines['mirror'],'vault-one')
            with self.assertRaises(PeerError): impostor.request('POST','/v1/archive/offer',canonical({'records':[record]}))
            bad={**record,'path':'../escape'}
            with self.assertRaises(PeerError): PeerClient(source,'vault-one').request('POST','/v1/archive/offer',canonical({'records':[bad]}))
            self.assertFalse(archive_rows(lab.engines['vault-one']))

    def test_restore_temp_crash_cleanup_does_not_delete_other_user_staging_entries(self):
        with vault_laboratory() as lab:
            source=lab.engines['source']; staging=source.store.staging
            owned=staging/('restore-'+'a'*32); owned.write_bytes(b'partially downloaded owned bytes')
            user=staging/'restore-user-file'; user.write_bytes(b'unknown entry remains')
            source=lab.restart('source')
            self.assertFalse(owned.exists())
            self.assertEqual(user.read_bytes(),b'unknown entry remains')
            self.assertEqual(source.store.storage_usage(),len(b'unknown entry remains'))


if __name__=='__main__':
    unittest.main()
