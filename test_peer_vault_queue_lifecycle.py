"""Small real-HTTP proof; never creates or requests a bulk corpus."""
from pathlib import Path
import tempfile
import unittest

from tools.verify_peer_vault_queue import verify_queue_lifecycle


class PeerVaultQueueLifecycleTests(unittest.TestCase):
    def test_metadata_queue_and_receipts_survive_real_http_and_cold_restarts(self):
        with tempfile.TemporaryDirectory(prefix='syncslop-queue-test-') as root:
            report = verify_queue_lifecycle(Path(root))
        self.assertEqual(report['photos'], 3)
        self.assertEqual(report['final_archived_files'], 4)
        self.assertLess(report['generated_payload_bytes'], 2 * 1024 * 1024)
        for phase in ('offline_metadata_discovery', 'discovery_restart',
                      'cold_both_restarted_unchanged_reconnect',
                      'receipted_originals_deleted', 'missing_queued_original'):
            with self.subTest(phase=phase):
                self.assertEqual(report['phases'][phase]['payload_read_bytes'], 0)


if __name__ == '__main__':
    unittest.main()
