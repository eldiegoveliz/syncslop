"""Small CI versions of the rerunnable real-network bulk first-sync proof."""
import tempfile
import unittest
from unittest.mock import patch

from peer_transport import PeerClient
from tools.verify_peer_bulk_sync import run_scenario


class PeerBulkLifecycleTests(unittest.TestCase):
    def test_transient_timeout_retries_and_verifies_every_file(self):
        original = PeerClient.request
        timed_out = []

        def request(client, *args, **kwargs):
            if not timed_out:
                timed_out.append(True)
                raise TimeoutError('Generated transient network timeout')
            return original(client, *args, **kwargs)

        with tempfile.TemporaryDirectory(prefix='syncslop-test-retry-') as root:
            with patch.object(PeerClient, 'request', request):
                result = run_scenario(root, total_bytes=4 * 1024**2, files=3, faults=False, timeout=30)
        self.assertEqual(timed_out, [True])
        self.assertEqual(result['verified_files'], 3)

    def test_push_first_sync_survives_disconnect_both_restarts_and_quota_pressure(self):
        with tempfile.TemporaryDirectory(prefix='syncslop-test-bulk-push-') as root:
            result = run_scenario(root, total_bytes=8 * 1024**2, files=161)
        self.assertEqual(result['verified_files'], 161)
        self.assertIn('finite_storage_budget_preserved_pending_work', result['faults_verified'])
        self.assertGreater(result['http_and_hash_work']['nonzero_offset_upload_requests'], 0)

    def test_pull_drains_all_remote_pages_and_checks_every_image(self):
        with tempfile.TemporaryDirectory(prefix='syncslop-test-bulk-pull-') as root:
            result = run_scenario(root, total_bytes=8 * 1024**2, files=161, direction='pull')
        self.assertEqual(result['verified_files'], 161)
        self.assertGreaterEqual(result['http_and_hash_work']['max_batch_records'], 1)

    def test_archive_only_bulk_receiver_preserves_each_image_without_installing_it(self):
        with tempfile.TemporaryDirectory(prefix='syncslop-test-bulk-archive-') as root:
            result = run_scenario(root, total_bytes=8 * 1024**2, files=161, archive_only=True)
        self.assertEqual(result['verified_files'], 161)
        self.assertTrue(result['archive_only'])


if __name__ == '__main__':
    unittest.main()
