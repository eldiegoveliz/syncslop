"""Bounded CI versions of independent real-HTTP direct vault lifecycle proofs."""
import tempfile
import unittest

from tools.verify_peer_direct_vault import run_mutation_case, run_scenario


class PeerDirectLifecycleTests(unittest.TestCase):
    def test_direct_sender_restarts_and_only_receipted_vault_survives_original_deletion(self):
        with tempfile.TemporaryDirectory(prefix='syncslop-test-direct-lifecycle-') as root:
            result = run_scenario(root, total_bytes=8 * 1024**2, files=161)
        self.assertEqual(result['verified_files'], 161)
        self.assertEqual(result['verified_after_original_deletion'], 161)
        self.assertEqual(result['sender_object_bytes'], 0)
        self.assertEqual(result['sender_staging_bytes'], 0)
        self.assertGreater(result['http_and_hash_work']['nonzero_offset_upload_requests'], 0)
        self.assertIn('vault_only_excludes_both_directions_of_ordinary_exchange', result['faults_verified'])

    def test_same_length_same_mtime_source_mutation_cannot_receive_stale_receipt(self):
        with tempfile.TemporaryDirectory(prefix='syncslop-test-direct-mutation-') as root:
            result = run_mutation_case(root)
        self.assertFalse(result['stale_identity_received'])
        self.assertTrue(result['new_identity_verified'])
        self.assertEqual(result['sender_payload_bytes'], 0)


if __name__ == '__main__':
    unittest.main()
