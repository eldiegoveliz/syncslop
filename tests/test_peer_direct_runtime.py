"""Real filesystem regressions for vault source discovery and mode changes."""
from contextlib import contextmanager
import hashlib
import json
import os
import threading
import time
import unittest
from unittest.mock import patch

from peer_app import load_config
from peer_engine import PeerEngine
from peer_store import CHUNK_BYTES, RETENTION_SECONDS, PeerError
from peer_transport import PeerClient
from tests.test_peer_bulk_runtime import gated_read
from tools.verify_peer_lifecycle import laboratory


def vault_source(lab, *, bridged=False):
    collection=lab.configs['a']['collections'][0]
    collection.update(mode='vault',sender_bridge=bridged,archive_targets=['b'])
    lab.configs['b']['vault_sources']=['a']
    lab.restart('a')
    lab.restart('b')
    return lab.engines['a']


def sources(engine):
    return [json.loads(row[0]) for row in engine.store.db.execute('SELECT value FROM vault_outbox ORDER BY seq')]


class DirectSourceRuntimeTests(unittest.TestCase):
    def test_config_version_two_runs_and_vault_mode_upgrades_persisted_version_one(self):
        with laboratory() as lab:
            config = json.loads(json.dumps(lab.configs['a']))
            config['collections'][0].update(mode='vault', sender_bridge=False)
            path = lab.root / 'a' / 'private' / 'app.json'
            path.write_text(json.dumps(config))
            loaded = load_config(path)
            self.assertEqual(loaded['version'], 2)
            self.assertEqual(json.loads(path.read_text()), loaded)
            lab.engines['a'].close()
            with PeerEngine(loaded) as engine:
                self.assertEqual(engine.sync_collections(), set())
                lab.write('a', 'photo.jpg', b'generated version two original')
                engine.scan_complete()
                self.assertEqual(len(sources(engine)), 0)
                self.assertEqual(engine.archive_status()['discovery_pending_count'], 1)
                self.assertFalse(engine.store.heads('shared', 'photo.jpg'))
            # Changing modes later must keep older runtimes excluded.
            loaded['collections'][0].update(mode='sync', sender_bridge=True)
            path.write_text(json.dumps(loaded))
            self.assertEqual(load_config(path)['version'], 2)

    def test_sync_config_read_preserves_original_version_one_bytes(self):
        with laboratory() as lab:
            path = lab.root / 'a' / 'private' / 'app.json'
            original = json.dumps(lab.configs['a'], indent=2).encode()
            path.write_bytes(original)
            self.assertEqual(load_config(path)['version'], 1)
            self.assertEqual(path.read_bytes(), original)

    def test_invalid_config_never_persists_the_vault_version_upgrade(self):
        with laboratory() as lab:
            path = lab.root / 'a' / 'private' / 'app.json'
            for invalid in ({'mode': 'unknown'}, {'mode': 'sync', 'sender_bridge': False},
                            {'mode': 'vault', 'sender_bridge': 0}):
                config = json.loads(json.dumps(lab.configs['a']))
                config['collections'][0].update(mode='vault', sender_bridge=False)
                config['collections'].append({'id': 'invalid', **invalid})
                original = json.dumps(config).encode()
                path.write_bytes(original)
                with self.assertRaises(ValueError):
                    load_config(path)
                self.assertEqual(path.read_bytes(), original)

    def test_failed_config_upgrade_prevents_loading_a_vault_source(self):
        with laboratory() as lab:
            config = json.loads(json.dumps(lab.configs['a']))
            config['collections'][0].update(mode='vault', sender_bridge=False)
            path = lab.root / 'a' / 'private' / 'app.json'
            original = json.dumps(config).encode()
            path.write_bytes(original)
            with patch('peer_platform.durable_write_json', side_effect=PermissionError('Generated write failure')):
                with self.assertRaises(PermissionError):
                    load_config(path)
            self.assertEqual(path.read_bytes(), original)

    def test_defaults_and_invalid_mode_settings(self):
        with laboratory() as lab:
            engine=lab.engines['a']
            self.assertEqual(engine.status()['collections'],[{'id':'shared','mode':'sync','sender_bridge':True}])
            self.assertEqual(engine.sync_collections(),{'shared'})
            engine.close()
            for invalid in ({'mode':'other'},{'sender_bridge':False},{'mode':'vault','sender_bridge':0}):
                config={**lab.configs['a'],'collections':[{**lab.configs['a']['collections'][0],**invalid}]}
                with self.assertRaises(PeerError):
                    PeerEngine(config)

    def test_direct_inventory_prepares_without_sender_payload_or_causal_heads(self):
        with laboratory() as lab:
            engine=vault_source(lab)
            engine.store.storage_budget_bytes=0
            payload=b'direct generated image'*(CHUNK_BYTES//10)
            path=lab.write('a','nested/photo.jpg',payload)
            with patch.object(engine.store,'capture',side_effect=AssertionError('Direct mode copied sender payload')):
                engine.scan_complete(max_entries=1)
                self.assertFalse(sources(engine))
                self.assertEqual(engine.archive_status()['discovery_pending_count'],1)
                engine.prepare_vault_sources('b')
            first=sources(engine)
            self.assertEqual(len(first),1)
            self.assertEqual((first[0]['digest'],first[0]['size']),(hashlib.sha256(payload).hexdigest(),len(payload)))
            self.assertEqual(engine.store.storage_usage(),0)
            self.assertFalse(list(engine.store.staging.iterdir()))
            self.assertFalse(any(p.is_file() for p in engine.store.objects.rglob('*')))
            for table in ('versions','heads','installed','receipts','applications'):
                self.assertEqual(engine.store.db.execute('SELECT count(*) FROM '+table).fetchone()[0],0,table)
            self.assertEqual(engine.sync_collections(),set())
            descriptor=engine.store.vault.source_file(first[0]['id'])
            self.assertFalse(descriptor['bridged'])
            self.assertEqual(descriptor['path'],str(path))
            engine.scan_complete()
            self.assertEqual(sources(engine),first)
            path.write_bytes(payload)
            engine.scan_complete()
            engine.prepare_vault_sources('b')
            self.assertEqual(sources(engine),first)
            self.assertTrue(engine.store.vault.source_available(first[0]))
            original=path.stat()
            path.write_bytes(b'x'*len(payload))
            os.utime(path,ns=(original.st_atime_ns,original.st_mtime_ns))
            engine.scan_complete()
            engine.prepare_vault_sources('b')
            records=sources(engine)
            self.assertEqual(len(records),2)
            self.assertNotEqual(records[0]['id'],records[1]['id'])
            self.assertFalse(engine.store.vault.source_available(records[0]))
            self.assertTrue(engine.store.vault.source_available(records[1]))
            path.unlink()
            engine.scan_complete()
            self.assertEqual(sources(engine),records)
            self.assertFalse(engine.store.vault.source_available(records[1]))

    def test_bridged_vault_inventory_uses_same_journal_without_sync_state(self):
        with laboratory() as lab:
            engine=vault_source(lab,bridged=True)
            payload=b'generated bridged archive source'
            lab.write('a','photo.jpg',payload)
            engine.scan_complete()
            record=sources(engine)[0]
            self.assertEqual(engine.store.object_path(record['digest']).read_bytes(),payload)
            self.assertTrue(engine.store.vault.source_file(record['id'])['bridged'])
            self.assertFalse(engine.store.heads('shared','photo.jpg'))
            self.assertIsNone(engine.store.installed('shared','photo.jpg'))
            lab.file('a','photo.jpg').unlink()
            engine.scan_complete()
            self.assertEqual(sources(engine),[record])
            self.assertTrue(engine.store.vault.source_available(record))

    def test_direct_sha_rejects_mutation_and_retries_the_exact_discovery_path(self):
        with laboratory() as lab:
            engine=vault_source(lab)
            path=lab.write('a','changing.jpg',b'a'*(CHUNK_BYTES+100))
            engine.scan_complete(max_entries=1)
            secure=engine.collections['shared']['secure']
            original=secure.open_read
            changed=[]

            class Reader:
                def __init__(self,stream):
                    self.stream=stream

                def fileno(self):
                    return self.stream.fileno()

                def read(self,size=-1):
                    data=self.stream.read(size)
                    if data and not changed:
                        changed.append(True)
                        before = path.stat()
                        path.write_bytes(b'b'*(CHUNK_BYTES+100))
                        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns+1_000_000_000))
                    return data

            @contextmanager
            def mutate(relative):
                with original(relative) as stream:
                    yield Reader(stream)

            with patch.object(secure,'open_read',side_effect=mutate):
                result=engine.prepare_vault_sources('b')
            self.assertEqual(result['unavailable'],1)
            self.assertFalse(sources(engine))
            discovery=engine.archive_status()['discovery_records'][0]
            self.assertEqual(discovery['state'],'source_unavailable')
            self.assertIn('changed',discovery['error'])
            engine.prepare_vault_sources('b')
            record=sources(engine)[0]
            self.assertEqual(record['digest'],hashlib.sha256(path.read_bytes()).hexdigest())
            self.assertEqual(engine.progress['shared']['scanned'],1)
            self.assertFalse(engine.status()['local_errors'])

    def test_direct_hash_keeps_status_and_pause_available_then_resumes(self):
        with laboratory() as lab:
            engine=vault_source(lab)
            lab.write('a','large.jpg',b'generated source'*(CHUNK_BYTES//5))
            engine.scan_complete(max_entries=1)
            errors=[]

            def scan():
                try:
                    engine.prepare_vault_sources('b',max_entries=1)
                except PeerError as error:
                    errors.append(error)

            with gated_read(engine,'large.jpg') as (entered,release):
                thread=threading.Thread(target=scan)
                thread.start()
                try:
                    self.assertTrue(entered.wait(3))
                    self.assertEqual(engine.status()['archive_discovery_pending_count'],1)
                    engine.set_paused('shared',True)
                finally:
                    release.set()
                    thread.join(5)
            self.assertFalse(thread.is_alive())
            self.assertFalse(errors)
            self.assertEqual(engine.progress['shared']['phase'],'paused')
            self.assertFalse(sources(engine))
            engine.set_paused('shared',False)
            engine.prepare_vault_sources('b')
            self.assertEqual(len(sources(engine)),1)
            self.assertFalse(engine.status()['local_errors'])

    def test_enabling_bridge_materializes_existing_record_without_replacing_receipt(self):
        with laboratory() as lab:
            engine=vault_source(lab)
            payload=b'generated original stays available'
            lab.write('a','photo.jpg',payload)
            engine.scan_complete()
            lab.start('b')
            self.assertFalse(lab.sync('a','b')['waiting'])
            record=sources(engine)[0]
            receipt=engine.store.db.execute('SELECT state,received_at FROM vault_deliveries WHERE id=?',
                (record['id'],)).fetchone()
            self.assertEqual(receipt[0],'archived')
            self.assertFalse(engine.store.object_path(record['digest']).exists())
            lab.configs['a']['collections'][0]['sender_bridge']=True
            engine=lab.restart('a')
            engine.scan_complete()
            self.assertEqual(sources(engine),[record])
            self.assertEqual(engine.store.object_path(record['digest']).read_bytes(),payload)
            self.assertTrue(engine.store.vault.source_file(record['id'])['bridged'])
            self.assertEqual(engine.store.db.execute('SELECT state,received_at FROM vault_deliveries WHERE id=?',
                (record['id'],)).fetchone(),receipt)

    def test_disabling_bridge_after_cache_expiry_verifies_original_and_keeps_receipt(self):
        with laboratory() as lab:
            engine=vault_source(lab,bridged=True)
            lab.write('a','photo.jpg',b'generated source survives cached payload')
            engine.scan_complete()
            record=sources(engine)[0]
            lab.start('b')
            lab.sync('a','b')
            receipt=engine.store.db.execute('SELECT state,received_at FROM vault_deliveries WHERE id=?',
                (record['id'],)).fetchone()
            self.assertEqual(receipt[0],'archived')
            engine.collect_garbage(now=int(time.time())+RETENTION_SECONDS+1)
            self.assertFalse(engine.store.object_path(record['digest']).exists())
            lab.configs['a']['collections'][0]['sender_bridge']=False
            engine=lab.restart('a')
            engine.scan_complete()
            self.assertEqual(sources(engine),[record])
            self.assertFalse(engine.store.vault.source_file(record['id'])['bridged'])
            self.assertTrue(engine.store.vault.source_available(record))
            self.assertFalse(engine.store.object_path(record['digest']).exists())
            self.assertEqual(engine.store.db.execute('SELECT state,received_at FROM vault_deliveries WHERE id=?',
                (record['id'],)).fetchone(),receipt)

    def test_explicit_collection_rebind_creates_new_source_without_rewriting_old_binding(self):
        with laboratory() as lab:
            engine=vault_source(lab)
            lab.write('a','photo.jpg',b'generated bound source')
            engine.scan_complete()
            engine.prepare_vault_sources('b')
            old=sources(engine)[0]
            descriptor=engine.store.vault.source_file(old['id'])
            binding=json.loads(engine.store.db.execute('SELECT value FROM metadata WHERE key=?',
                ('collection_root:shared',)).fetchone()[0])
            destination=lab.root/'a'/'moved-files'
            lab.file('a','').rename(destination)
            lab.configs['a']['collections'][0].update(root=str(destination),rebind_from=binding)
            engine=lab.restart('a')
            engine.scan_complete()
            engine.prepare_vault_sources('b')
            records=sources(engine)
            self.assertEqual(len(records),2)
            self.assertEqual(records[0],old)
            self.assertEqual(records[0]['digest'],records[1]['digest'])
            self.assertEqual(engine.store.vault.source_file(old['id']),descriptor)
            self.assertFalse(engine.store.vault.source_available(old))
            self.assertTrue(engine.store.vault.source_available(records[1]))

    def test_same_named_collection_never_sends_or_accepts_ordinary_sync(self):
        with laboratory() as lab:
            engine=vault_source(lab)
            lab.write('a','archive.jpg',b'archive original')
            lab.write('b','ordinary.jpg',b'normal peer content')
            lab.scan('a')
            lab.scan('b')
            normal=lab.engines['b'].store.heads('shared','ordinary.jpg')[0]
            with self.assertRaisesRegex(PeerError,'Unpaired'):
                engine.offer('b',[normal])
            lab.start('b')
            result=lab.sync('a','b')
            self.assertFalse(result.get('error'),result)
            self.assertFalse(lab.file('a','ordinary.jpg').exists())
            self.assertFalse(lab.file('b','archive.jpg').exists())
            self.assertFalse(engine.store.heads('shared','ordinary.jpg'))
            self.assertEqual(len(lab.engines['b'].list_archives()),1)
            lab.start('a')
            self.assertEqual(PeerClient(lab.engines['b'],'a').request('GET','/v1/hello')['collections'],[])
            result=lab.sync('b','a')
            self.assertFalse(result.get('error'),result)
            self.assertFalse(lab.file('a','ordinary.jpg').exists())

    def test_mode_changes_preserve_pending_versions_and_reject_stale_acceptance(self):
        with laboratory() as lab:
            lab.write('a','local.jpg',b'ordinary sender version')
            lab.scan('a')
            original=lab.engines['a'].store.heads('shared','local.jpg')[0]
            lab.write('b','remote-dir',b'pending remote file')
            lab.scan('b')
            remote=lab.engines['b'].store.heads('shared','remote-dir')[0]
            lab.engines['a'].offer('b',[remote])
            engine=vault_source(lab)
            with self.assertRaisesRegex(PeerError,'Unpaired'):
                engine.accept('b',[remote['id']])
            self.assertFalse(engine.store.heads('shared','remote-dir'))
            self.assertTrue(engine.store.db.execute('SELECT 1 FROM incoming WHERE id=?',(remote['id'],)).fetchone())
            lab.write('a','local.jpg',b'direct archive version')
            engine.scan_complete()
            engine.prepare_vault_sources('b')
            journal=sources(engine)[-1]
            self.assertEqual(engine.store.heads('shared','local.jpg'),[original])
            self.assertEqual(engine.status()['peers']['b']['pending'],0)
            self.assertEqual(engine.apply_pending()['applied'],0)
            lab.configs['a']['collections'][0].update(mode='sync',sender_bridge=True)
            engine=lab.restart('a')
            engine.scan_complete()
            self.assertIn(journal,sources(engine))
            self.assertNotEqual(engine.store.heads('shared','local.jpg')[0]['id'],original['id'])
            self.assertTrue(engine.store.pending_count('b'))

    def test_vault_mode_hides_suspended_sync_conflicts_without_removing_them(self):
        with laboratory() as lab:
            lab.write('a','photo.jpg',b'initial bytes')
            lab.scan('a')
            lab.start('b')
            lab.sync('a','b')
            lab.write('a','photo.jpg',b'independent local version')
            lab.write('b','photo.jpg',b'independent remote version')
            lab.scan('a')
            lab.scan('b')
            lab.sync('a','b')
            engine=lab.engines['a']
            self.assertEqual(engine.status()['conflict_count'],1)
            retained=engine.store.heads('shared','photo.jpg')
            engine=vault_source(lab)
            self.assertEqual(engine.status()['conflict_count'],0)
            self.assertEqual(engine.status()['pending_apply'],0)
            self.assertEqual(engine.list_conflicts(),[])
            self.assertEqual(engine.store.heads('shared','photo.jpg'),retained)
            with self.assertRaisesRegex(PeerError,'sync collection'):
                engine.resolve_conflict('shared','photo.jpg',retained[0]['id'])
            lab.configs['a']['collections'][0].update(mode='sync',sender_bridge=True)
            engine=lab.restart('a')
            self.assertEqual(engine.status()['conflict_count'],1)
            self.assertEqual(engine.store.heads('shared','photo.jpg'),retained)


if __name__=='__main__':
    unittest.main()
