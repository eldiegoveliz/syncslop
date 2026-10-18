"""Independent vault integration checks over the authenticated peer transport."""
import hashlib
from pathlib import Path
import tempfile
import time
import unittest

from peer_store import CHUNK_BYTES, MAX_VERSIONS, PeerError, RETENTION_SECONDS
from tools.verify_peer_vault import archive_rows, source_rows, vault_laboratory, verify_vault_lifecycle


class PeerVaultLifecycleTests(unittest.TestCase):
    def test_two_vault_history_survives_source_deletion_expiry_restart_and_restore(self):
        with tempfile.TemporaryDirectory(prefix='syncslop-vault-lifecycle-') as root:
            report = verify_vault_lifecycle(Path(root))
            self.assertEqual(report['versions'], 2)
            self.assertEqual(report['vaults'], 2)
            self.assertEqual(report['source_history_collected'], 2)

    def test_paired_but_unauthorized_source_cannot_deposit_or_get_receipt(self):
        with vault_laboratory() as lab:
            lab.configs['vault-one']['vault_sources'] = ['mirror']
            vault = lab.restart('vault-one')
            lab.write('source', 'private.txt', b'not authorized for this vault')
            lab.scan('source')
            lab.start('vault-one')
            source = lab.engines['source']
            source.sync_once('vault-one')
            self.assertFalse(archive_rows(vault))
            row = source_rows(source)[0]
            self.assertNotEqual(row['targets']['vault-one']['state'], 'archived')
            self.assertEqual(source.archive_status()['pending_count'], 1)
            self.assertEqual(source.status()['peers']['vault-one']['received'], 0)

    def test_wrong_pair_key_keeps_pending_archive_and_source_bytes(self):
        with vault_laboratory() as lab:
            payload = b'authenticated vault fixture'
            lab.write('source', 'private.txt', payload)
            lab.scan('source')
            lab.start('vault-one')
            source = lab.engines['source']
            source.store.peers['vault-one']['key'] = b'wrong generated pair fixture key!'
            self.assertTrue(source.sync_once('vault-one')['waiting'])
            self.assertFalse(archive_rows(lab.engines['vault-one']))
            self.assertEqual(source.archive_status()['pending_count'], 1)
            digest = hashlib.sha256(payload).hexdigest()
            self.assertEqual(source.store.object_path(digest).read_bytes(), payload)
            self.assertNotEqual(source_rows(source)[0]['targets']['vault-one']['state'], 'archived')

    def test_full_vault_stays_pending_then_retries_after_restart(self):
        with vault_laboratory() as lab:
            payload = b'generated storage pressure bytes' * 1000
            lab.write('source', 'full.bin', payload)
            lab.scan('source')
            vault = lab.engines['vault-one']
            vault.store.storage_budget_bytes = vault.store.storage_usage()
            lab.start('vault-one')
            source = lab.engines['source']
            source.sync_once('vault-one')
            self.assertFalse(archive_rows(vault))
            self.assertNotEqual(source_rows(source)[0]['targets']['vault-one']['state'], 'archived')
            source = lab.restart('source')
            vault = lab.restart('vault-one')
            lab.start('vault-one')
            lab.sync('source', 'vault-one')
            self.assertEqual(archive_rows(vault)[0]['digest'], hashlib.sha256(payload).hexdigest())
            self.assertEqual(source_rows(source)[0]['targets']['vault-one']['state'], 'archived')
            self.assertEqual(source.status()['peers']['vault-one']['received'], 0)

    def test_corrupt_source_object_cannot_produce_durable_archive_receipt(self):
        with vault_laboratory() as lab:
            payload = b'generated immutable source bytes'
            lab.write('source', 'corrupt.bin', payload)
            lab.scan('source')
            source = lab.engines['source']
            digest = hashlib.sha256(payload).hexdigest()
            source.store.object_path(digest).write_bytes(b'x' * len(payload))
            lab.start('vault-one')
            source.sync_once('vault-one')
            self.assertFalse(archive_rows(lab.engines['vault-one']))
            self.assertNotEqual(source_rows(source)[0]['targets']['vault-one']['state'], 'archived')
            self.assertEqual(source.archive_status()['pending_count'], 1)

    def test_interrupted_archive_resumes_persisted_chunk_after_both_restarts(self):
        with vault_laboratory() as lab:
            payload = bytes(range(251)) * ((CHUNK_BYTES * 2) // 251 + 3)
            lab.write('source', 'interrupted.bin', payload)
            lab.scan('source')
            lab.start('vault-one')
            source = lab.engines['source']
            fired = []

            def interrupt(boundary):
                if boundary == 'transfer_chunk_sent' and not fired:
                    fired.append(boundary)
                    raise OSError('generated vault link interruption')

            source.store.fault_hook = interrupt
            source.sync_once('vault-one')
            self.assertEqual(fired, ['transfer_chunk_sent'])
            vault = lab.engines['vault-one']
            staged = list(vault.store.staging.glob('*.part'))
            self.assertEqual(len(staged), 1)
            self.assertEqual(staged[0].stat().st_size, CHUNK_BYTES)
            self.assertFalse(archive_rows(vault))
            self.assertNotEqual(source_rows(source)[0]['targets']['vault-one']['state'], 'archived')
            source = lab.restart('source')
            vault = lab.restart('vault-one')
            self.assertEqual(staged[0].stat().st_size, CHUNK_BYTES)
            lab.start('vault-one')
            lab.sync('source', 'vault-one')
            record = archive_rows(vault)[0]
            self.assertEqual(vault.store.object_path(record['digest']).read_bytes(), payload)
            self.assertEqual(source_rows(source)[0]['targets']['vault-one']['state'], 'archived')

    def test_local_purge_tombstone_blocks_retry_after_lost_archive_response(self):
        with vault_laboratory() as lab:
            payload = b'generated archive with lost receipt'
            lab.write('source', 'lost-receipt.txt', payload)
            lab.scan('source')
            lab.start('vault-one')
            source, vault = lab.engines['source'], lab.engines['vault-one']

            def lose_response(boundary):
                if boundary == 'archive_receipt_committed':
                    raise OSError('generated lost durable archive response')

            vault.store.fault_hook = lose_response
            source.sync_once('vault-one')
            record = archive_rows(vault)[0]
            self.assertNotEqual(source_rows(source)[0]['targets']['vault-one']['state'], 'archived')
            vault.store.fault_hook = None
            vault.purge_archives([record['id']], confirm='PURGE')
            self.assertFalse(archive_rows(vault))
            source = lab.restart('source')
            vault = lab.restart('vault-one')
            lab.start('vault-one')
            lab.sync('source', 'vault-one')
            self.assertFalse(archive_rows(vault))
            row = source_rows(source)[0]
            self.assertEqual(row['targets']['vault-one']['state'], 'purged')
            self.assertEqual(row['targets']['vault-two']['state'], 'pending')
            self.assertFalse(row['complete'])
            self.assertEqual(source.archive_status()['archived_count'], 0)
            lab.file('source', 'lost-receipt.txt').unlink()
            lab.scan('source')
            source.purge_trash(now=int(time.time()) + RETENTION_SECONDS * 2)
            self.assertEqual(source.store.object_path(record['digest']).read_bytes(), payload)

    def test_archive_pagination_and_transfer_cross_the_protocol_batch_boundary(self):
        with vault_laboratory() as lab:
            count = MAX_VERSIONS + 3
            for index in range(count):
                lab.write('source', 'versions.txt', ('generated version %04d' % index).encode())
                lab.scan('source')
            source = lab.engines['source']
            self.assertEqual(source.archive_status(limit=1)['captured_count'], count)
            self.assertEqual(len(source_rows(source, page=17)), count)
            lab.start('vault-one')
            lab.sync('source', 'vault-one')
            rows = archive_rows(lab.engines['vault-one'], page=17)
            self.assertEqual(len(rows), count)
            self.assertEqual(len({row['id'] for row in rows}), count)
            self.assertTrue(all(row['available'] for row in rows))
            self.assertTrue(all(row['targets']['vault-one']['state'] == 'archived'
                for row in source_rows(source, page=17)))

    def test_restore_refuses_existing_and_internal_destinations(self):
        with vault_laboratory() as lab:
            payload = b'generated restore boundary bytes'
            lab.write('source', 'restore.txt', payload)
            lab.scan('source')
            lab.start('vault-one')
            lab.sync('source', 'vault-one')
            vault = lab.engines['vault-one']
            record = archive_rows(vault)[0]
            existing = lab.root / 'already-exists.txt'
            existing.write_bytes(b'keep existing bytes')
            for target in (existing, vault.store.bridge / 'forbidden.txt',
                    vault.store.private / 'forbidden.txt', Path('relative.txt')):
                with self.subTest(target=str(target)), self.assertRaises((PeerError, OSError)):
                    vault.restore_archive(record['id'], str(target))
            self.assertEqual(existing.read_bytes(), b'keep existing bytes')
            self.assertFalse((vault.store.bridge / 'forbidden.txt').exists())

    def test_other_paired_device_cannot_list_or_recover_another_sources_archive(self):
        with vault_laboratory() as lab:
            lab.write('source', 'source-only.txt', b'generated source-specific archive')
            lab.scan('source')
            lab.start('vault-one')
            lab.sync('source', 'vault-one')
            record = archive_rows(lab.engines['vault-one'])[0]
            mirror = lab.engines['mirror']
            self.assertEqual(mirror.list_remote_archives('vault-one')['total'], 0)
            target = lab.root / 'not-authorized.txt'
            with self.assertRaises(PeerError):
                mirror.restore_remote_archive('vault-one', record['id'], str(target))
            self.assertFalse(target.exists())


if __name__ == '__main__':
    unittest.main()
