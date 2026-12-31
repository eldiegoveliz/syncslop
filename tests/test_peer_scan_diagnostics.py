"""Real vault scans and the Android snapshot retain actionable local failures."""
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from peer_installer import android_overview
from peer_platform import StaleFile
from peer_store import PeerError
from tools.verify_peer_lifecycle import laboratory


def source_in(lab, *, bridged=False):
    lab.configs['a']['collections'][0].update(mode='vault', sender_bridge=bridged, archive_targets=['b'])
    source = lab.restart('a')
    source._watcher = SimpleNamespace(poll=lambda timeout: [], close=lambda: None)
    return source


def overview(source):
    return android_overview({**source.status(), 'running': True, 'engine_ready': True})


class VaultScanDiagnosticTests(unittest.TestCase):
    def drain(self, source):
        for _ in range(100):
            source.process_events(max_entries=1)
            if not source._scans:
                return
        self.fail('Scan failed to finish within its bounded batches')

    def test_nonportable_name_retries_parent_and_discovers_siblings_then_recovers_after_rename(self):
        for bridged in (False, True):
            with self.subTest(bridged=bridged), laboratory() as lab:
                source = source_in(lab, bridged=bridged)
                bad = lab.write('a', 'photos/bad:name.jpg', b'uncaptured original')
                lab.write('a', 'photos/healthy.jpg', b'healthy sibling')
                source.scan_complete(max_entries=1)
                status = source.archive_status()
                self.assertEqual(status['scan_retry_count'], 1)
                self.assertEqual(status['captured_count'] if bridged else status['discovery_pending_count'], 1)
                self.assertEqual(status['scan_retries'][0]['path'], 'photos')
                self.assertIn('bad:name.jpg', status['scan_retries'][0]['error'])
                self.assertEqual(source.progress['shared']['phase'], 'retrying')
                row = overview(source)['folders'][0]
                self.assertEqual(row['state'], 'Retrying folder scan')
                self.assertEqual(row['scan_issues'][0]['path'], 'photos')
                self.assertGreater(row['scan_issues'][0]['ready_at'], 0)
                self.assertTrue(row['can_retry'])
                source = lab.restart('a')
                source._watcher = SimpleNamespace(poll=lambda timeout: [], close=lambda: None)
                bad.rename(bad.with_name('renamed.jpg'))
                source.retry_scans()
                self.drain(source)
                status = source.archive_status()
                self.assertEqual(status['scan_retry_count'], 0)
                self.assertEqual(status['captured_count'] if bridged else status['discovery_pending_count'], 2)
                self.assertEqual(status['archived_count'], 0)
                self.assertFalse(source.status()['local_errors'])

    def test_case_collision_is_durable_path_work_and_rename_unblocks_without_restart(self):
        with laboratory() as lab:
            source = source_in(lab)
            lab.write('a', 'photo.jpg', b'first spelling')
            lab.write('a', 'PHOTO.jpg', b'second spelling')
            lab.write('a', 'healthy.jpg', b'independent original')
            source.scan_complete(max_entries=1)
            status = source.archive_status()
            self.assertEqual(status['discovery_pending_count'], 2)
            self.assertEqual(status['scan_retry_count'], 1)
            issue = status['scan_retries'][0]
            self.assertIn(issue['path'], ('photo.jpg', 'PHOTO.jpg'))
            self.assertIn('Case-colliding', issue['error'])
            lab.file('a', issue['path']).rename(lab.file('a', 'unique.jpg'))
            source.retry_scans()
            source.scan_complete(max_entries=1)
            self.assertEqual(source.archive_status()['scan_retry_count'], 0)
            self.assertFalse(source._scans)
            self.assertEqual(source.progress['shared']['phase'], 'idle')

    def test_ordinary_sync_collision_reports_path_and_discards_stale_pending_entry(self):
        with laboratory() as lab:
            source = lab.engines['a']
            lab.write('a', 'photo.jpg', b'first')
            lab.write('a', 'PHOTO.jpg', b'second')
            with self.assertRaisesRegex(PeerError, 'Case-colliding'):
                source.scan_complete(max_entries=1)
            state = source.progress['shared']
            self.assertEqual(state['phase'], 'blocked')
            self.assertIn(state['blocked_path'], ('photo.jpg', 'PHOTO.jpg'))
            self.assertFalse(source._scans)
            self.assertTrue(source.status()['local_errors'])

    def test_changed_file_and_storage_capacity_do_not_block_healthy_vault_originals(self):
        for failure in (StaleFile('Source changed during copying'), PeerError('File changed while checking precondition')):
            with self.subTest(failure=type(failure).__name__), laboratory() as lab:
                source = source_in(lab, bridged=True)
                lab.write('a', 'moving.jpg', b'moving original')
                lab.write('a', 'healthy.jpg', b'healthy original')
                observe = source._observe
                def flaky(collection, path, item=None):
                    if path == 'moving.jpg':
                        raise failure
                    return observe(collection, path, item)
                with patch.object(source, '_observe', side_effect=flaky):
                    source.scan_complete(max_entries=1)
                self.assertEqual(source.archive_status()['captured_count'], 1)
                self.assertEqual(source.archive_status()['scan_retry_count'], 1)
                source.retry_scans()
                self.drain(source)
                self.assertEqual(source.archive_status()['captured_count'], 2)
                self.assertEqual(source.archive_status()['scan_retry_count'], 0)
        with laboratory() as lab:
            source = source_in(lab, bridged=True)
            source.store.max_object_bytes = 32
            lab.write('a', 'large.bin', b'x' * 64)
            lab.write('a', 'healthy.jpg', b'healthy')
            source.scan_complete(max_entries=1)
            self.assertEqual(source.archive_status()['captured_count'], 1)
            self.assertIn('size limit', overview(source)['folders'][0]['scan_issues'][0]['error'])
            source.store.max_object_bytes = 128
            source.retry_scans()
            self.drain(source)
            self.assertEqual(source.archive_status()['captured_count'], 2)

    def test_source_unavailable_has_actual_path_and_retry_rechecks_restored_original(self):
        with laboratory() as lab:
            source = source_in(lab)
            path = lab.write('a', 'missing.jpg', b'original before disappearance')
            source.scan_complete()
            path.unlink()
            source.scan_complete()
            row = overview(source)['folders'][0]
            self.assertEqual(row['state'], 'Needs attention')
            self.assertEqual(row['source_issues'][0]['path'], 'missing.jpg')
            self.assertIn('missing', row['source_issues'][0]['error'])
            path.write_bytes(b'restored original')
            source.retry_scans()
            self.drain(source)
            self.assertNotIn('source_issues', overview(source)['folders'][0])

    def test_projection_keeps_failure_details_counts_pause_and_local_progress(self):
        value = {'running': True, 'engine_ready': True,
                 'collections': [{'id': 'photos', 'mode': 'vault', 'root': '/private/root', 'archive_targets': ['vault']}],
                 'progress': {'photos': {'phase': 'blocked', 'scanned': 321, 'changed': 6,
                     'error': 'Collection root was replaced', 'blocked_path': '', 'last_path': 'photos/last.jpg'}},
                 'archive_scan_retry_counts': {'photos': 103},
                 'archive_scan_retries': [{'collection': 'photos', 'path': 'photos/bad.jpg', 'error': 'Permission denied',
                                         'attempts': 3, 'ready_at': 2000000000, 'inventory': 0}],
                 'runtime_error': 'Actual local failure', 'local_errors': {'apply': 'Actual apply failure'}}
        projected = android_overview(value)
        self.assertEqual(projected['issue'], 'Actual local failure')
        self.assertEqual(projected['local_issues'], ['Actual apply failure'])
        row = projected['folders'][0]
        self.assertEqual((row['scanned'], row['changed'], row['retries']), (321, 6, 103))
        self.assertEqual((row['issue'], row['issue_path']), ('Collection root was replaced', ''))
        self.assertEqual(row['scan_path'], 'photos/last.jpg')
        self.assertEqual(row['scan_issues'][0]['attempts'], 3)
        self.assertNotIn('/private/root', json.dumps(projected))
        value['paused'] = {'photos': True}
        self.assertEqual(android_overview(value)['folders'][0]['state'], 'Paused')
        value['engine_ready'] = False
        self.assertTrue(android_overview(value)['storage_blocked'])

    def test_scan_resources_have_spanish_translations(self):
        root = Path(__file__).resolve().parents[1] / 'android/res'
        english = {s.attrib['name']: ''.join(s.itertext()) for s in ET.parse(root / 'values/strings.xml').findall('string')}
        spanish = {s.attrib['name']: ''.join(s.itertext()) for s in ET.parse(root / 'values-b+es+419/strings.xml').findall('string')}
        for key in english:
            if key.startswith('scan_'):
                self.assertIn(key, spanish)
                self.assertNotEqual(english[key], spanish[key])


if __name__ == '__main__':
    unittest.main()
