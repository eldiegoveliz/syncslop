"""Archive-only originals traverse real HTTP without a sender payload copy."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

import peer_store
from peer_platform import SecureRoot, StaleFile
from peer_store import CHUNK_BYTES, PeerError, PeerSourceUnavailable, canonical
from peer_transport import PeerClient
from tools.verify_peer_vault import vault_laboratory


@contextmanager
def direct_laboratory(*, bridged=False, targets=('vault-one',)):
    with vault_laboratory() as lab:
        collection=lab.configs['source']['collections'][0]
        collection.update(mode='vault',sender_bridge=bridged,archive_targets=list(targets))
        lab.restart('source')
        yield lab


def journal(engine):
    return [json.loads(raw) for raw, in engine.store.db.execute('SELECT value FROM vault_outbox ORDER BY seq')]


class PeerDirectTransferTests(unittest.TestCase):
    def test_direct_archive_journals_without_heads_or_payload_copy(self):
        with direct_laboratory() as lab:
            payload=b'original photograph' * 4097
            lab.write('source','photos/image.jpg',payload)
            source=lab.engines['source']
            with patch.object(source.store,'capture',side_effect=AssertionError('Direct mode copied a payload')):
                lab.scan('source')
                source.prepare_vault_sources('vault-one')
            record,=journal(source)
            self.assertEqual(source.store.storage_usage(),0)
            self.assertEqual(source.store.db.execute('SELECT count(*) FROM versions').fetchone()[0],0)
            self.assertEqual(source.store.db.execute('SELECT count(*) FROM heads').fetchone()[0],0)
            self.assertFalse(list(source.store.objects.rglob(record['digest'])))
            self.assertTrue(source.archive_status()['records'][0]['source_available'])
            lab.start('vault-one'); lab.sync('source','vault-one')
            vault=lab.engines['vault-one']
            self.assertEqual(vault.store.object_path(record['digest']).read_bytes(),payload)
            self.assertEqual(vault.store.db.execute('SELECT count(*) FROM versions').fetchone()[0],0)
            self.assertFalse(lab.file('vault-one','photos/image.jpg').exists())
            self.assertEqual(source.archive_status()['records'][0]['targets']['vault-one']['state'],'archived')
            self.assertEqual(source.store.storage_usage(),0)

    def test_archive_only_mode_with_sender_bridge_still_creates_no_sync_heads(self):
        with direct_laboratory(bridged=True) as lab:
            lab.write('source','image',b'bridged original'); lab.scan('source')
            source=lab.engines['source']; record,=journal(source)
            self.assertEqual(source.store.db.execute('SELECT count(*) FROM versions').fetchone()[0],0)
            self.assertEqual(source.store.object_path(record['digest']).read_bytes(),b'bridged original')
            lab.file('source','image').unlink()
            lab.start('vault-one'); lab.sync('source','vault-one')
            self.assertEqual(source.archive_status()['records'][0]['targets']['vault-one']['state'],'archived')

    def test_direct_transfer_resumes_checkpoint_after_both_processes_restart(self):
        with direct_laboratory() as lab:
            payload=os.urandom(CHUNK_BYTES*2+31)
            lab.write('source','image',payload); lab.scan('source'); lab.start('vault-one')
            source=lab.engines['source']; source.prepare_vault_sources('vault-one'); record,=journal(source)
            def disconnect(boundary):
                if boundary=='transfer_chunk_sent':
                    raise OSError('generated disconnect after first durable chunk')
            source.store.fault_hook=disconnect
            source.sync_once('vault-one')
            checkpoint=lab.engines['vault-one'].store.staging/(record['digest']+'.part')
            self.assertEqual(checkpoint.stat().st_size,CHUNK_BYTES)
            lab.restart('source'); lab.restart('vault-one'); lab.start('vault-one')
            self.assertEqual(journal(lab.engines['source'])[0]['id'],record['id'])
            original=PeerClient.request; uploaded=[]
            def measured(client,method,path,body=b'',**kwargs):
                if method=='PUT':
                    uploaded.append(len(body))
                return original(client,method,path,body,**kwargs)
            with patch.object(PeerClient,'request',measured):
                lab.sync('source','vault-one')
            self.assertEqual(sum(uploaded),len(payload)-CHUNK_BYTES)
            self.assertEqual(lab.engines['vault-one'].store.object_path(record['digest']).read_bytes(),payload)
            self.assertEqual(lab.engines['source'].store.storage_usage(),0)
            self.assertFalse(checkpoint.exists())

    def test_changed_source_stops_before_mixed_bytes_and_independent_file_delivers(self):
        with direct_laboratory() as lab:
            payload=b'a'*(CHUNK_BYTES*2+1)
            path=lab.write('source','changing',payload); lab.scan('source')
            source=lab.engines['source']; source.prepare_vault_sources('vault-one'); old,=journal(source)
            original_stat=path.stat()
            changed=False
            def mutate(boundary):
                nonlocal changed
                if boundary=='transfer_chunk_sent' and not changed:
                    changed=True
                    path.write_bytes(b'b'*len(payload))
                    os.utime(path,ns=(original_stat.st_atime_ns,original_stat.st_mtime_ns))
            source.store.fault_hook=mutate
            lab.start('vault-one'); source.sync_once('vault-one')
            source.store.fault_hook=None
            vault=lab.engines['vault-one']
            self.assertEqual((vault.store.staging/(old['digest']+'.part')).stat().st_size,CHUNK_BYTES)
            self.assertFalse(vault.list_archives())
            state=source.archive_status()['records'][0]
            self.assertEqual(state['targets']['vault-one']['state'],'source_unavailable')
            self.assertFalse(state['source_available'])
            lab.write('source','independent',b'new small image'); lab.scan('source')
            source.sync_once('vault-one')
            records=vault.list_archives()
            self.assertEqual({record['path'] for record in records},{'changing','independent'})
            for record in records:
                expected=b'b'*len(payload) if record['path']=='changing' else b'new small image'
                self.assertEqual(vault.store.object_path(record['digest']).read_bytes(),expected)
            self.assertNotIn(old['id'],{record['id'] for record in records})
            self.assertEqual(source.archive_status()['records'][0]['targets']['vault-one']['state'],'source_unavailable')

    def test_lost_ack_reconciles_after_source_delete_and_receiving_disabled(self):
        with direct_laboratory() as lab:
            lab.write('source','image',b'remote custody survives lost response'); lab.scan('source')
            source=lab.engines['source']; source.prepare_vault_sources('vault-one'); record,=journal(source)
            def lost_receipt(boundary):
                if boundary=='archive_receipt_committed':
                    raise OSError('generated lost durable receipt response')
            lab.engines['vault-one'].store.fault_hook=lost_receipt
            lab.start('vault-one'); source.sync_once('vault-one')
            self.assertEqual(len(lab.engines['vault-one'].list_archives()),1)
            self.assertNotEqual(source.archive_status()['records'][0]['targets']['vault-one']['state'],'archived')
            lab.file('source','image').unlink()
            lab.configs['vault-one']['vault_sources']=[]
            lab.restart('source'); lab.restart('vault-one'); lab.start('vault-one')
            original=PeerClient.request; requests=[]
            def measured(client,method,path,body=b'',**kwargs):
                requests.append((method,path))
                return original(client,method,path,body,**kwargs)
            with patch.object(PeerClient,'request',measured):
                result=lab.engines['source'].sync_once('vault-one')
            self.assertEqual(result['archives']['archived'],1)
            self.assertTrue(any(path=='/v1/archive/receipts' for _,path in requests))
            self.assertFalse(any(method=='PUT' for method,_ in requests))
            state=lab.engines['source'].archive_status()['records'][0]
            self.assertEqual(state['id'],record['id'])
            self.assertEqual(state['targets']['vault-one']['state'],'archived')
            self.assertFalse(state['source_available'])

    def test_missing_original_is_retryable_after_verified_same_content_reappears(self):
        with direct_laboratory() as lab:
            payload=b'temporarily disconnected original'
            path=lab.write('source','image',payload); lab.scan('source')
            source=lab.engines['source']; source.prepare_vault_sources('vault-one'); record,=journal(source)
            path.unlink(); lab.start('vault-one'); source.sync_once('vault-one')
            self.assertEqual(source.archive_status()['records'][0]['targets']['vault-one']['state'],'source_unavailable')
            lab.write('source','image',payload); lab.scan('source')
            self.assertEqual([item['id'] for item in journal(source)],[record['id']])
            lab.sync('source','vault-one')
            self.assertEqual(source.archive_status()['records'][0]['targets']['vault-one']['state'],'archived')

    def test_receiver_checks_full_digest_before_acknowledging_direct_original(self):
        with direct_laboratory() as lab:
            lab.write('source','image',b'a'*(CHUNK_BYTES+7)); lab.scan('source')
            source=lab.engines['source']; source.prepare_vault_sources('vault-one'); record,=journal(source)
            actual=source.store.vault.source_chunk
            def corrupted(record,offset):
                chunk=actual(record,offset)
                return b'x'*len(chunk) if offset else chunk
            lab.start('vault-one')
            with patch.object(source.store.vault,'source_chunk',corrupted):
                source.sync_once('vault-one')
            vault=lab.engines['vault-one']
            self.assertFalse(vault.list_archives())
            self.assertFalse(vault.store.object_path(record['digest']).exists())
            self.assertFalse((vault.store.staging/(record['digest']+'.part')).exists())
            self.assertNotEqual(source.archive_status()['records'][0]['targets']['vault-one']['state'],'archived')

    def test_new_archive_receipt_rejects_corruption_despite_unchanged_cached_identity(self):
        with direct_laboratory() as lab:
            payload=b'complete archive image'
            lab.write('source','image',payload); lab.scan('source')
            source,vault=lab.engines['source'],lab.engines['vault-one']
            source.prepare_vault_sources('vault-one'); record,=journal(source)
            with vault.lock:
                vault.store.vault.offer('source',[record])
                vault.store.upload('source',record['digest'],record['size'],0,payload,archive=True)
                target=vault.store.object_path(record['digest']); before=peer_store.stat_path(target)
                self.assertTrue(vault.store._object_cache)
                target.write_bytes(b'x'*len(payload))
                os.utime(target,ns=(before.st_atime_ns,before.st_mtime_ns))
                original_stat=peer_store.stat_path
                with patch('peer_store.stat_path',side_effect=lambda path:before if Path(path)==target else original_stat(path)):
                    with self.assertRaises(PeerError): vault.store.vault.accept('source',[record['id']])
                self.assertFalse(vault.store.db.execute('SELECT 1 FROM vault_records').fetchone())
            self.assertNotEqual(source.archive_status()['records'][0]['targets']['vault-one']['state'],'archived')

    def test_direct_source_refuses_replaced_root_even_for_same_inode(self):
        if os.name=='nt':
            self.skipTest('Root rename and hardlink fixture uses POSIX semantics')
        with direct_laboratory() as lab:
            path=lab.write('source','image',b'original'); lab.scan('source')
            source=lab.engines['source']; source.prepare_vault_sources('vault-one'); record,=journal(source)
            root=path.parent; moved=root.with_name('original-files')
            root.rename(moved); root.mkdir()
            os.link(moved/'image',root/'image')
            with self.assertRaises(PeerSourceUnavailable):
                with source.lock:
                    source.store.vault.source_chunk(record,0)
            self.assertFalse(source.archive_status()['records'][0]['source_available'])

    def test_original_change_during_read_returns_no_chunk(self):
        with direct_laboratory() as lab:
            path=lab.write('source','image',b'original stable content'); lab.scan('source')
            source=lab.engines['source']; source.prepare_vault_sources('vault-one'); record,=journal(source)
            original_open=SecureRoot.open_read; before=path.stat()
            @contextmanager
            def mutating_open(root,relative):
                with original_open(root,relative) as stream:
                    class Reader:
                        def __getattr__(self,name):
                            return getattr(stream,name)
                        def read(self,count):
                            chunk=stream.read(count)
                            path.write_bytes(b'x'*len(chunk))
                            # Make this metadata-change check deterministic on
                            # filesystems that coalesce same-tick timestamps.
                            # Receiver digest tests cover unchanged stat keys.
                            os.utime(path,ns=(before.st_atime_ns,before.st_mtime_ns+1_000_000_000))
                            return chunk
                    yield Reader()
            with patch.object(SecureRoot,'open_read',mutating_open):
                with self.assertRaises(PeerSourceUnavailable),source.lock:
                    source.store.vault.source_chunk(record,0)

    def test_platform_stale_source_does_not_block_independent_archive(self):
        with direct_laboratory() as lab:
            lab.write('source','stale',b'stale file'); lab.write('source','good',b'good file')
            lab.scan('source'); lab.start('vault-one')
            lab.engines['source'].prepare_vault_sources('vault-one')
            original_open=SecureRoot.open_read
            @contextmanager
            def racing_open(root,relative):
                if relative=='stale':
                    raise StaleFile('generated file replacement during secure open')
                with original_open(root,relative) as stream:
                    yield stream
            with patch.object(SecureRoot,'open_read',racing_open):
                lab.engines['source'].sync_once('vault-one')
            records=lab.engines['vault-one'].list_archives()
            self.assertEqual([record['path'] for record in records],['good'])
            states={record['path']:record['targets']['vault-one']['state']
                for record in lab.engines['source'].archive_status()['records']}
            self.assertEqual(states,{'good':'archived','stale':'source_unavailable'})

    def test_sender_bridge_promotion_preserves_archive_identity_and_receipts(self):
        with direct_laboratory(targets=('vault-one','vault-two')) as lab:
            lab.write('source','image',b'original promoted to bridge'); lab.scan('source')
            source=lab.engines['source']; source.prepare_vault_sources('vault-one'); record,=journal(source)
            lab.start('vault-one'); lab.sync('source','vault-one')
            lab.configs['source']['collections'][0]['sender_bridge']=True
            source=lab.restart('source'); lab.scan('source')
            self.assertEqual([item['id'] for item in journal(source)],[record['id']])
            self.assertEqual(source.store.object_path(record['digest']).read_bytes(),b'original promoted to bridge')
            state=source.archive_status()['records'][0]
            self.assertTrue(state['sender_bridge'])
            self.assertEqual(state['targets']['vault-one']['state'],'archived')
            self.assertEqual(state['targets']['vault-two']['state'],'pending')
            lab.file('source','image').unlink()
            lab.start('vault-two'); lab.sync('source','vault-two')
            self.assertEqual(source.archive_status()['records'][0]['targets']['vault-two']['state'],'archived')

    def test_mode_switch_retains_old_heads_but_rejects_old_sync_download_and_commit(self):
        with vault_laboratory() as lab:
            lab.write('source','old',b'ordinary head remains journaled'); lab.scan('source')
            lab.write('mirror','incoming',b'offered before changing mode'); lab.scan('mirror')
            source=lab.engines['source']
            old=source.store.heads('shared','old')[0]
            incoming=lab.engines['mirror'].store.heads('shared','incoming')[0]
            source.offer('mirror',[incoming])
            source.store.upload('mirror',incoming['digest'],incoming['size'],0,b'offered before changing mode')
            lab.configs['source']['collections'][0].update(mode='vault',sender_bridge=False)
            source=lab.restart('source'); lab.start('source'); lab.start('mirror')
            client=PeerClient(lab.engines['mirror'],'source')
            endpoint='/v1/object/'+old['digest']+'?size='+str(old['size'])+'&offset=0'
            with self.assertRaises(PeerError):
                client.request('GET',endpoint,json_result=False)
            with self.assertRaises(PeerError):
                client.request('POST','/v1/commit',canonical({'ids':[incoming['id']],'source_applied':[]}))
            with self.assertRaises(PeerError):
                client.request('PUT','/v1/object/'+incoming['digest']+'?size='+str(incoming['size'])+'&offset=0',b'')
            self.assertEqual(client.request('GET','/v1/changes')['versions'],[])
            source.sync_once('mirror')
            self.assertFalse(lab.file('mirror','old').exists())
            self.assertFalse(lab.file('source','incoming').exists())
            self.assertEqual(source.store.heads('shared','old')[0]['id'],old['id'])
            self.assertFalse(source.store.heads('shared','incoming'))
            lab.start('vault-one'); lab.sync('source','vault-one')
            self.assertEqual(lab.engines['vault-one'].store.object_path(old['digest']).read_bytes(),b'ordinary head remains journaled')

    def test_original_path_cannot_follow_a_replaced_parent_symlink(self):
        if os.name=='nt':
            self.skipTest('Symlink fixture needs POSIX symlink privileges')
        with direct_laboratory() as lab:
            path=lab.write('source','photos/image',b'original'); lab.scan('source')
            source=lab.engines['source']; source.prepare_vault_sources('vault-one'); record,=journal(source)
            parent=path.parent; moved=parent.with_name('moved-photos')
            parent.rename(moved); parent.symlink_to(moved,target_is_directory=True)
            with self.assertRaises(PeerSourceUnavailable),source.lock:
                source.store.vault.source_chunk(record,0)
            self.assertFalse(source.archive_status()['records'][0]['source_available'])

    def test_new_archive_target_prepares_discovery_without_claiming_zero_target_receipt(self):
        with direct_laboratory(targets=()) as lab:
            lab.write('source','image',b'waiting for selected vault'); lab.scan('source')
            source=lab.engines['source']
            status=source.archive_status()
            self.assertEqual(status['archived_count'],0)
            self.assertEqual(status['captured_count'],0)
            self.assertEqual(status['discovery_pending_count'],1)
            self.assertEqual(journal(source),[])
            lab.configs['source']['collections'][0]['archive_targets']=['vault-one']
            source=lab.restart('source')
            self.assertEqual(source.archive_status()['discovery_pending_count'],1)
            self.assertEqual(journal(source),[])
            lab.start('vault-one'); lab.sync('source','vault-one')
            self.assertEqual(len(journal(source)),1)
            self.assertEqual(source.archive_status()['archived_count'],1)

    def test_shared_name_cannot_send_or_receive_ordinary_sync_in_vault_mode(self):
        with direct_laboratory() as lab:
            lab.write('source','private',b'original only'); lab.scan('source')
            lab.write('mirror','remote',b'ordinary mirror'); lab.scan('mirror')
            lab.start('source'); lab.start('mirror')
            lab.engines['source'].sync_once('mirror')
            lab.engines['mirror'].sync_once('source')
            self.assertFalse(lab.file('mirror','private').exists())
            self.assertFalse(lab.file('source','remote').exists())
            client=PeerClient(lab.engines['mirror'],'source')
            hello=client.request('GET','/v1/hello')
            self.assertNotIn('shared',hello['collections'])
            self.assertEqual(client.request('POST','/v1/changes',canonical({'collections':['shared']}))['versions'],[])
            version=lab.engines['mirror'].store.heads('shared','remote')[0]
            with self.assertRaises(PeerError):
                client.request('POST','/v1/offer',canonical({'versions':[version]}))
            self.assertEqual(lab.engines['source'].store.db.execute('SELECT count(*) FROM heads').fetchone()[0],0)


if __name__=='__main__':
    unittest.main()
