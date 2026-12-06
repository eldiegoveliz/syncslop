"""Bulk transfer checks use real authenticated HTTP and disposable files."""
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import threading
import unittest
from unittest.mock import patch

import peer_store
from peer_store import CHUNK_BYTES, MAX_VERSIONS, PeerError, PeerCapacityError, RETENTION_SECONDS, canonical
from peer_transport import PeerClient
from tools.verify_peer_lifecycle import laboratory
from tools.verify_peer_vault import vault_laboratory


class PeerBulkTransferTests(unittest.TestCase):
    def test_pull_reports_more_pages_until_every_file_is_received(self):
        with laboratory() as lab:
            for index in range(MAX_VERSIONS * 2 + 1):
                lab.write('a', f'image-{index}', str(index).encode())
            lab.scan('a'); lab.start('a')
            b = lab.engines['b']
            first = b.sync_once('a')
            self.assertEqual(first['received'], MAX_VERSIONS)
            self.assertTrue(first['waiting'])
            self.assertTrue(first['transfer_pending'])
            final = lab.sync('b', 'a')
            self.assertFalse(final['waiting'])
            self.assertEqual(lab.engines['a'].store.pending_count('b'), 0)
            for index in range(MAX_VERSIONS * 2 + 1):
                self.assertEqual(lab.file('b', f'image-{index}').read_bytes(), str(index).encode())

    def test_first_full_blocked_page_does_not_hide_next_small_file(self):
        for direction in ('push', 'pull'):
            with self.subTest(direction=direction), laboratory() as lab:
                for index in range(MAX_VERSIONS):
                    lab.write('a', f'large-{index}', b'oversized image')
                lab.scan('a'); lab.write('a', 'small', b'x'); lab.scan('a')
                lab.engines['b'].store.storage_budget_bytes = 1
                lab.start('b' if direction == 'push' else 'a')
                initiator, target = ('a', 'b') if direction == 'push' else ('b', 'a')
                first = lab.engines[initiator].sync_once(target)
                self.assertFalse(first['transfer_pending'])
                self.assertTrue(first['waiting'])
                second = lab.engines[initiator].sync_once(target)
                self.assertEqual(lab.file('b', 'small').read_bytes(), b'x')
                self.assertTrue(second['waiting'])

    def test_quota_blocked_file_does_not_starve_small_push_or_pull(self):
        for direction in ('push', 'pull'):
            with self.subTest(direction=direction), laboratory() as lab:
                lab.write('a', 'large', b'L' * (CHUNK_BYTES + 1))
                lab.scan('a')
                lab.write('a', 'small', b'small image')
                lab.scan('a')
                a, b = lab.engines['a'], lab.engines['b']
                b.store.storage_budget_bytes = CHUNK_BYTES
                lab.start('b' if direction == 'push' else 'a')
                result = a.sync_once('b') if direction == 'push' else b.sync_once('a')
                self.assertEqual(lab.file('b', 'small').read_bytes(), b'small image')
                self.assertFalse(lab.file('b', 'large').exists())
                large = a.store.heads('shared', 'large')[0]
                self.assertTrue(a.store.object_valid(large['digest'], large['size']))
                self.assertFalse(a.store.db.execute('SELECT 1 FROM receipts WHERE peer=? AND id=?',
                    ('b', large['id'])).fetchone())
                self.assertEqual(b.store.storage_usage(), len(b'small image'))
                self.assertFalse(list(b.store.staging.glob('*.part')))
                b.store.storage_budget_bytes = 2 * CHUNK_BYTES
                settled = lab.sync('a', 'b') if direction == 'push' else lab.sync('b', 'a')
                self.assertFalse(settled.get('error'))
                self.assertEqual(lab.file('b', 'large').read_bytes(), b'L' * (CHUNK_BYTES + 1))

    def test_quota_blocked_archive_does_not_starve_small_archive(self):
        with vault_laboratory() as lab:
            lab.write('source', 'large', b'L' * (CHUNK_BYTES + 1)); lab.scan('source')
            lab.write('source', 'small', b'small image'); lab.scan('source')
            source, vault = lab.engines['source'], lab.engines['vault-one']
            vault.store.storage_budget_bytes = CHUNK_BYTES
            lab.start('vault-one'); source.sync_once('vault-one')
            rows = vault.store.db.execute('SELECT value FROM vault_records').fetchall()
            self.assertEqual(len(rows), 1)
            import json
            record = json.loads(rows[0][0])
            self.assertEqual(record['path'], 'small')
            self.assertEqual(vault.store.object_path(record['digest']).read_bytes(), b'small image')
            self.assertFalse(list(vault.store.staging.glob('*.part')))
            vault.store.storage_budget_bytes = 2 * CHUNK_BYTES
            lab.sync('source', 'vault-one')
            self.assertEqual(vault.store.db.execute('SELECT count(*) FROM vault_records').fetchone()[0], 2)

    def test_capture_hash_is_reused_only_while_immutable_identity_matches(self):
        with laboratory() as lab:
            lab.write('a', 'image', b'image' * CHUNK_BYTES)
            store=lab.engines['a'].store
            original = peer_store.digest_file
            original_replace=store.replace
            hashed,promotions = [],[]
            def measured(path, *args, **kwargs):
                hashed.append(Path(path)); return original(path, *args, **kwargs)
            def promoted(source,target):
                before=peer_store.stat_key(peer_store.stat_path(source))
                original_replace(source,target)
                promotions.append((Path(target),before,peer_store.stat_key(peer_store.stat_path(target))))
            with patch('peer_store.digest_file', measured),patch.object(store,'replace',promoted):
                lab.scan('a')
                target,before,after=promotions[0]
                self.assertEqual(hashed,[] if before==after else [target])
                version=store.heads('shared','image')[0]
                self.assertTrue(store.object_valid(version['digest'],version['size']))
                self.assertEqual(hashed,[] if before==after else [target])

    def test_interrupted_upload_resumes_without_retransmitting_committed_chunk(self):
        for restart in ('a', 'b'):
            with self.subTest(restart=restart), laboratory() as lab:
                payload = os.urandom(CHUNK_BYTES * 2 + 17)
                lab.write('a', 'large', payload); lab.scan('a'); lab.start('b')
                a, b = lab.engines['a'], lab.engines['b']
                def disconnect(boundary):
                    if boundary == 'transfer_chunk_sent':
                        raise OSError('generated disconnect after one durable chunk')
                a.store.fault_hook = disconnect
                self.assertTrue(a.sync_once('b')['waiting'])
                digest = hashlib.sha256(payload).hexdigest()
                checkpoint = b.store.staging / (digest + '.part')
                self.assertEqual(checkpoint.stat().st_size, CHUNK_BYTES)
                a.store.fault_hook = None
                lab.restart(restart)
                if restart == 'b': lab.start('b')
                original = PeerClient.request
                uploaded = []
                def measured(client, method, path, body=b'', **kwargs):
                    if method == 'PUT': uploaded.append(len(body))
                    return original(client, method, path, body, **kwargs)
                with patch.object(PeerClient, 'request', measured): lab.sync('a', 'b')
                self.assertEqual(sum(uploaded), len(payload) - CHUNK_BYTES)
                self.assertEqual(lab.file('b', 'large').read_bytes(), payload)
                self.assertFalse(checkpoint.exists())

    def test_restart_removes_only_abandoned_local_capture_temporaries(self):
        with laboratory() as lab:
            store = lab.engines['a'].store
            abandoned = store.staging / ('local-' + '1' * 32)
            unknown = store.staging / 'local-user-file'
            checkpoint = store.staging / ('2' * 64 + '.part')
            for path in (abandoned, unknown, checkpoint): path.write_bytes(b'keep except capture')
            lab.restart('a')
            self.assertFalse(abandoned.exists())
            self.assertEqual(unknown.read_bytes(), b'keep except capture')
            self.assertEqual(checkpoint.read_bytes(), b'keep except capture')

    def test_reopen_rebuilds_authorization_index_after_older_runtime_offer(self):
        with laboratory() as lab:
            lab.write('a', 'image', b'rebuilt offer'); lab.scan('a')
            version=lab.engines['a'].store.heads('shared','image')[0]
            store=lab.engines['b'].store
            # Older executables write only the original incoming table.
            with store.db:
                store.db.execute('INSERT INTO incoming VALUES(?,?,?)',('a',version['id'],canonical(version).decode()))
            b=lab.restart('b')
            result=b.store.upload('a',version['digest'],version['size'],0,b'rebuilt offer')
            self.assertTrue(result['complete'])
            self.assertEqual(b.accept('a',[version['id']])['received'],[version['id']])

    def test_complete_upload_cache_rejects_later_same_size_corruption(self):
        with laboratory() as lab:
            lab.write('a','image',b'complete image'); lab.scan('a')
            a,b=lab.engines['a'],lab.engines['b']; version=a.store.heads('shared','image')[0]
            b.offer('a',[version])
            b.store.upload('a',version['digest'],version['size'],0,b'complete image')
            self.assertTrue(b.store._object_cache)
            target=b.store.object_path(version['digest']); before=peer_store.stat_path(target)
            target.write_bytes(b'x'*version['size'])
            os.utime(target,ns=(before.st_atime_ns,before.st_mtime_ns))
            original_stat=peer_store.stat_path
            # Coarse filesystem timestamps can leave the full cached stat key
            # unchanged after a rapid same-size overwrite.
            with patch('peer_store.stat_path',side_effect=lambda path:before if Path(path)==target else original_stat(path)):
                with self.assertRaises(PeerError): b.accept('a',[version['id']])
            self.assertFalse(b.store.db.execute('SELECT 1 FROM receipts').fetchone())

    def test_final_upload_rejects_external_staging_mutation_before_promotion(self):
        with laboratory() as lab:
            payload=b'complete image'
            lab.write('a','image',payload); lab.scan('a')
            a,b=lab.engines['a'],lab.engines['b']; version=a.store.heads('shared','image')[0]
            b.offer('a',[version])
            checkpoint=b.store.staging/(version['digest']+'.part')
            def corrupt(boundary):
                if boundary=='chunk_committed':
                    before=checkpoint.stat()
                    checkpoint.write_bytes(b'x'*len(payload))
                    os.utime(checkpoint,ns=(before.st_atime_ns,before.st_mtime_ns))
            b.store.fault_hook=corrupt
            with self.assertRaises(PeerError):
                b.store.upload('a',version['digest'],version['size'],0,payload)
            b.store.fault_hook=None
            self.assertFalse(b.store.object_path(version['digest']).exists())
            with self.assertRaises(PeerError): b.accept('a',[version['id']])
            self.assertFalse(b.store.db.execute('SELECT 1 FROM receipts').fetchone())
            b.store.upload('a',version['digest'],version['size'],0,payload)
            self.assertEqual(b.accept('a',[version['id']])['received'],[version['id']])
            self.assertEqual(b.store.object_path(version['digest']).read_bytes(),payload)

    def test_slow_fresh_acceptance_retries_durable_receipt_without_rehashing(self):
        with laboratory() as lab:
            payload=b'verify once before durable receipt'
            lab.write('a','image',payload); lab.scan('a')
            a,b=lab.engines['a'],lab.engines['b']; version=a.store.heads('shared','image')[0]
            b.offer('a',[version]); b.store.upload('a',version['digest'],version['size'],0,payload)
            self.assertTrue(b.store.object_valid(version['digest'],version['size']))
            lab.start('b'); a.store.peers['b']['timeout']=1
            target=b.store.object_path(version['digest'])
            entered,release,committed=threading.Event(),threading.Event(),threading.Event()
            original_hash=peer_store.digest_file; hashed=[]
            def slow_hash(path,*args,**kwargs):
                if Path(path)==target:
                    hashed.append(path); entered.set()
                    if not release.wait(5): raise RuntimeError('Slow verification fixture was not released')
                return original_hash(path,*args,**kwargs)
            b.store.fault_hook=lambda boundary:committed.set() if boundary=='receipt_committed' else None
            with patch('peer_store.digest_file',side_effect=slow_hash):
                try:
                    self.assertTrue(a.sync_once('b')['waiting'])
                    self.assertTrue(entered.is_set())
                    # Verification must leave the metadata lock available.
                    self.assertTrue(b.lock.acquire(timeout=1)); b.lock.release()
                finally:
                    release.set()
                self.assertTrue(committed.wait(3))
                lab.sync('a','b')
            b.store.fault_hook=None
            self.assertEqual(len(hashed),1)
            self.assertEqual(lab.file('b','image').read_bytes(),payload)
            self.assertTrue(a.store.db.execute('SELECT 1 FROM receipts WHERE peer=? AND id=?',('b',version['id'])).fetchone())

    def test_quota_pressure_does_not_collect_unacknowledged_retired_source_bytes(self):
        with laboratory() as lab:
            lab.write('a', 'image', b'old image'); lab.scan('a')
            a = lab.engines['a']; old = a.store.heads('shared', 'image')[0]
            lab.write('a', 'image', b'new image'); lab.scan('a')
            lab.engines['b'].store.storage_budget_bytes = 0; lab.start('b')
            a.sync_once('b')
            retired = a.store.db.execute('SELECT retired_at FROM object_catalog WHERE digest=?',
                (old['digest'],)).fetchone()[0]
            a.store.collect_garbage(now=retired + RETENTION_SECONDS + 1)
            self.assertEqual(a.store.object_path(old['digest']).read_bytes(), b'old image')
            self.assertFalse(a.store.db.execute('SELECT 1 FROM receipts WHERE peer=? AND id=?',
                ('b', old['id'])).fetchone())

    def test_restarted_upload_rechecks_capacity_after_concurrent_local_capture(self):
        with laboratory() as lab:
            payload=b'a'*(CHUNK_BYTES+1)
            lab.write('a','remote',payload); lab.scan('a')
            receiver=lab.engines['b']; store=receiver.store
            version=lab.engines['a'].store.heads('shared','remote')[0]
            receiver.offer('a',[version])
            with receiver.lock:
                store.upload('a',version['digest'],version['size'],0,payload[:CHUNK_BYTES])
                store._upload_hashes.clear()  # A restart rebuilds the prefix hash.
                store.storage_budget_bytes=len(payload)
            checkpoint=store.staging/(version['digest']+'.part')
            entered,release=threading.Event(),threading.Event()
            original_open=open; errors=[]
            class Reader:
                def read(self,count):
                    entered.set()
                    if not release.wait(5):
                        raise RuntimeError('Upload prefix fixture was not released')
                    return self.stream.read(count)
            @contextmanager
            def gated_open(path,*args,**kwargs):
                with original_open(path,*args,**kwargs) as stream:
                    if Path(path)==checkpoint and args and args[0]=='rb':
                        reader=Reader(); reader.stream=stream
                        yield reader
                    else:
                        yield stream
            def upload():
                try:
                    with receiver.lock:
                        store.upload('a',version['digest'],version['size'],CHUNK_BYTES,payload[CHUNK_BYTES:])
                except Exception as error:
                    errors.append(error)
            with patch('peer_store.open',gated_open,create=True):
                thread=threading.Thread(target=upload); thread.start()
                try:
                    self.assertTrue(entered.wait(3))
                    local=lab.write('b','local',b'z')
                    with receiver.lock:
                        store.capture(local)
                finally:
                    release.set(); thread.join(5)
            self.assertFalse(thread.is_alive())
            self.assertEqual(len(errors),1)
            self.assertIsInstance(errors[0],PeerCapacityError)
            self.assertEqual(checkpoint.stat().st_size,CHUNK_BYTES)
            self.assertEqual(store.storage_usage(),len(payload))
            self.assertFalse(store.object_path(version['digest']).exists())


if __name__ == '__main__':
    unittest.main()
