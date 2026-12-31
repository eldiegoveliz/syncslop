"""Real HTTP regressions for independent vault records in a rejected offer."""
import json
import unittest
from unittest.mock import patch

from peer_store import MAX_VERSIONS, PeerCapacityError
from peer_transport import PeerServer
from tests.test_peer_direct_transfer import direct_laboratory, journal


class VaultOfferIsolationTests(unittest.TestCase):
    def test_receiver_object_limit_isolates_record_and_other_vault_receipts(self):
        with direct_laboratory(targets=('vault-one', 'vault-two')) as lab:
            payloads = {'a-small': b'first healthy image', 'b-small': b'second healthy image',
                        'c-large': b'large image' * 16, 'd-small': b'last healthy image'}
            for path, payload in payloads.items():
                lab.write('source', path, payload)
            lab.scan('source')
            source = lab.engines['source']
            lab.configs['vault-one']['max_object_bytes'] = 64
            vault = lab.restart('vault-one')
            lab.start('vault-one')
            original = PeerServer.dispatch
            offers = []

            def observe(server, peer, method, path, body):
                if path == '/v1/archive/offer':
                    offers.append(json.loads(body)['records'])
                return original(server, peer, method, path, body)

            with patch.object(PeerServer, 'dispatch', observe):
                result = source.sync_once('vault-one')
            self.assertEqual(result['archives']['archived'], 3, result)
            self.assertTrue(result['archive_waiting'])
            self.assertEqual(len(offers[0]), 4)
            self.assertLessEqual(len(offers), 2 * len(payloads) - 1)
            self.assertEqual({r['path'] for r in vault.list_archives()}, set(payloads) - {'c-large'})
            for record in vault.list_archives():
                self.assertEqual(vault.store.object_path(record['digest']).read_bytes(), payloads[record['path']])
                self.assertFalse(lab.file('vault-one', record['path']).exists())
            states = {r['path']: r for r in source.archive_status()['records']}
            for path, row in states.items():
                self.assertEqual(row['targets']['vault-one']['state'], 'error' if path == 'c-large' else 'archived')
                self.assertEqual(row['targets']['vault-two']['state'], 'pending')
                self.assertFalse(row['complete'])
            rejected = next(r for r in journal(source) if r['path'] == 'c-large')
            self.assertFalse(vault.store.object_path(rejected['digest']).exists())
            self.assertIsNone(vault.store.db.execute('SELECT 1 FROM vault_incoming WHERE id=?', (rejected['id'],)).fetchone())
            self.assertEqual(source.store.storage_usage(), 0)
            self.assertIsNone(source.store.storage_budget_bytes)
            self.assertIsNone(vault.store.storage_budget_bytes)

            # A policy change and process restarts must make the same pending
            # record retryable, without sharing receipts with another vault.
            lab.configs['vault-one']['max_object_bytes'] = 1024
            vault = lab.restart('vault-one')
            source = lab.restart('source')
            lab.start('vault-one')
            lab.sync('source', 'vault-one')
            self.assertEqual(vault.store.object_path(rejected['digest']).read_bytes(), payloads['c-large'])
            self.assertEqual(source.archive_status()['targets_pending'], {'vault-two': 4})
            lab.start('vault-two')
            lab.sync('source', 'vault-two')
            self.assertEqual(source.archive_status()['archived_count'], 4)
            self.assertEqual({r['path'] for r in lab.engines['vault-two'].list_archives()}, set(payloads))

    def test_rejection_of_entire_protocol_batch_has_bounded_attempts(self):
        with direct_laboratory() as lab:
            for index in range(MAX_VERSIONS):
                lab.write('source', f'image-{index:03}', str(index).encode())
            lab.scan('source')
            source = lab.engines['source']
            source.prepare_vault_sources('vault-one', max_entries=MAX_VERSIONS)
            lab.configs['vault-one']['max_object_bytes'] = 0
            vault = lab.restart('vault-one')
            lab.start('vault-one')
            original = PeerServer.dispatch
            offers = []

            def observe(server, peer, method, path, body):
                if path == '/v1/archive/offer':
                    offers.append(len(json.loads(body)['records']))
                return original(server, peer, method, path, body)

            with patch.object(PeerServer, 'dispatch', observe):
                result = source.sync_once('vault-one')
            self.assertEqual(offers[0], MAX_VERSIONS)
            # Halving the batch reaches every record alone within this many offers.
            self.assertLessEqual(len(offers), 2 * MAX_VERSIONS - 1)
            self.assertTrue(result['archive_waiting'])
            self.assertFalse(result['transfer_pending'])
            self.assertEqual(result['archives']['archived'], 0)
            self.assertFalse(vault.list_archives())
            self.assertEqual(vault.store.db.execute('SELECT count(*) FROM vault_incoming').fetchone()[0], 0)
            self.assertTrue(all(row['targets']['vault-one']['state'] == 'error'
                                for row in source.archive_status(limit=MAX_VERSIONS)['records']))

    def test_operational_offer_errors_never_split_batch(self):
        with direct_laboratory() as lab:
            for index in range(4):
                lab.write('source', str(index), b'healthy image' + bytes([index]))
            lab.scan('source')
            source = lab.engines['source']
            lab.start('vault-one')
            original = PeerServer.dispatch
            for error_type in (OSError, ValueError, PeerCapacityError):
                with self.subTest(error=error_type.__name__):
                    offers = []

                    def fail(server, peer, method, path, body):
                        if path == '/v1/archive/offer':
                            offers.append(json.loads(body)['records'])
                            raise error_type('generated receiver failure')
                        return original(server, peer, method, path, body)

                    with patch.object(PeerServer, 'dispatch', fail):
                        result = source.sync_once('vault-one')
                    self.assertEqual(len(offers), 1)
                    self.assertEqual(len(offers[0]), 4)
                    self.assertEqual(result['archives']['archived'], 0)
                    self.assertFalse(result['transfer_pending'])
                    self.assertTrue(result['archive_waiting'])

    def test_untrusted_or_malformed_rejection_never_splits_batch(self):
        with direct_laboratory() as lab:
            for index in range(4):
                lab.write('source', str(index), b'rejected image' + bytes([index]))
            lab.scan('source')
            source = lab.engines['source']
            lab.configs['vault-one']['max_object_bytes'] = 0
            vault = lab.restart('vault-one')
            server = lab.start('vault-one')
            handler = server.http.RequestHandlerClass
            original_reply, original_dispatch = handler._reply, PeerServer.dispatch
            for failure in ('signature', 'json', 'status', 'unknown-error'):
                with self.subTest(failure=failure):
                    offers = []

                    def rewrite_reply(request, status, payload, content_type, key, nonce):
                        if request.path == '/v1/archive/offer':
                            if failure == 'signature':
                                key = b'generated incorrect signing key!'
                            elif failure == 'json':
                                payload = b'['
                            elif failure == 'status':
                                status = 503
                            else:
                                payload = b'{"error":"UnknownError"}'
                        return original_reply(request, status, payload, content_type, key, nonce)

                    def observe(server, peer, method, path, body):
                        if path == '/v1/archive/offer':
                            offers.append(json.loads(body)['records'])
                        return original_dispatch(server, peer, method, path, body)

                    with patch.object(handler, '_reply', rewrite_reply), patch.object(PeerServer, 'dispatch', observe):
                        result = source.sync_once('vault-one')
                    self.assertEqual(len(offers), 1)
                    self.assertEqual(result['archives']['archived'], 0)
                    self.assertTrue(result['archive_waiting'])
                    self.assertFalse(vault.list_archives())

    def test_later_subgroup_failure_preserves_earlier_durable_receipts(self):
        with direct_laboratory() as lab:
            for path in ('a-small', 'b-small', 'c-large', 'd-small'):
                lab.write('source', path, b'x' * 65 if path == 'c-large' else path.encode())
            lab.scan('source')
            source = lab.engines['source']
            lab.configs['vault-one']['max_object_bytes'] = 64
            vault = lab.restart('vault-one')
            lab.start('vault-one')
            original = PeerServer.dispatch
            offers = []

            def fail_later_group(server, peer, method, path, body):
                if path == '/v1/archive/offer':
                    records = json.loads(body)['records']
                    offers.append(records)
                    if len(records) == 2 and any(r['path'] == 'c-large' for r in records):
                        raise OSError('generated subgroup connection failure')
                return original(server, peer, method, path, body)

            with patch.object(PeerServer, 'dispatch', fail_later_group):
                result = source.sync_once('vault-one')
            self.assertEqual(len(offers), 3)
            self.assertEqual(result['archives']['archived'], 2)
            self.assertEqual({r['path'] for r in vault.list_archives()}, {'a-small', 'b-small'})
            states = {r['path']: r['targets']['vault-one']['state'] for r in source.archive_status()['records']}
            self.assertEqual(states, {'a-small': 'archived', 'b-small': 'archived', 'c-large': 'error', 'd-small': 'error'})


if __name__ == '__main__':
    unittest.main()
