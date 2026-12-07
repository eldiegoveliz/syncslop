"""Real vault scans and the Android snapshot retain actionable local failures."""
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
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

    def test_scan_resources_have_spanish_translations_and_legacy_message_mapping(self):
        root = Path(__file__).resolve().parents[1] / 'android/res'
        english = {s.attrib['name']: ''.join(s.itertext()) for s in ET.parse(root / 'values/strings.xml').findall('string')}
        spanish = {s.attrib['name']: ''.join(s.itertext()) for s in ET.parse(root / 'values-b+es+419/strings.xml').findall('string')}
        for key in english:
            if key.startswith('scan_'):
                self.assertIn(key, spanish)
                self.assertNotEqual(english[key], spanish[key])
        legacy = (root / 'values/legacy_statuses.xml').read_text()
        self.assertIn('@string/scan_retrying_folder', legacy)
        self.assertIn('@string/scan_open_error_details', legacy)

    @unittest.skipUnless(shutil.which('javac') and shutil.which('java'), 'JDK required for real AppText localization')
    def test_production_apptext_localizes_scan_states_and_advice_in_spanish(self):
        root = Path(__file__).resolve().parents[1]
        english = {s.attrib['name']: ''.join(s.itertext()) for s in ET.parse(root / 'android/res/values/strings.xml').findall('string')}
        spanish = {s.attrib['name']: ''.join(s.itertext()) for s in ET.parse(root / 'android/res/values-b+es+419/strings.xml').findall('string')}
        names = list(english)
        ids = {name: index + 1 for index, name in enumerate(names)}
        legacy = [ids[s.text.removeprefix('@string/')] for s in ET.parse(root / 'android/res/values/legacy_statuses.xml').findall('array/item')]
        package = 'dev.syncslop.reporter'
        files = {
            'android/content/res/Configuration.java': 'package android.content.res; public class Configuration { public java.util.Locale locale; public void setLocale(java.util.Locale value) {locale=value;} }',
            'android/content/res/TypedArray.java': 'package android.content.res; public class TypedArray { private final int[] ids; public TypedArray(int[] value){ids=value;} public int length(){return ids.length;} public int getResourceId(int index,int fallback){return ids[index];} public void recycle(){} }',
            'android/content/res/Resources.java': 'package android.content.res; public class Resources { public TypedArray obtainTypedArray(int id){return new TypedArray(dev.syncslop.reporter.Fixture.LEGACY);} }',
            'android/content/Context.java': '''package android.content; public class Context {
                public final java.util.Locale locale; public Context(java.util.Locale value){locale=value;}
                public String getString(int id,Object... args){String value=("es".equals(locale.getLanguage())?dev.syncslop.reporter.Fixture.ES:dev.syncslop.reporter.Fixture.EN)[id];return String.format(locale,value,args);}
                public Context createConfigurationContext(android.content.res.Configuration config){return new Context(config.locale);}
                public android.content.res.Resources getResources(){return new android.content.res.Resources();}}
            ''',
            'dev/syncslop/reporter/AppLanguage.java': 'package '+package+'; final class AppLanguage { static java.util.Locale locale(android.content.Context context){return context.locale;} }',
            'dev/syncslop/reporter/R.java': 'package '+package+'; final class R { static final class string { '+''.join('static final int '+name+'='+str(i)+';' for name,i in ids.items())+'} static final class array { static final int legacy_statuses=1; } }',
            'dev/syncslop/reporter/Fixture.java': 'package '+package+'; public final class Fixture { public static final String[] EN={"",'+','.join(json.dumps(english[name]) for name in names)+'}; public static final String[] ES={"",'+','.join(json.dumps(spanish.get(name, english[name])) for name in names)+'}; public static final int[] LEGACY={'+','.join(map(str,legacy))+'}; }',
            'dev/syncslop/reporter/VerifyScanText.java': '''package dev.syncslop.reporter;
                public final class VerifyScanText {
                  static void equal(String expected,String actual){if(!expected.equals(actual))throw new AssertionError(expected+" != "+actual);}
                  public static void main(String[] args){
                    android.content.Context es=new android.content.Context(new java.util.Locale("es"));
                    equal(es.getString(R.string.scan_retrying_folder),AppText.scanPhase(es,"retrying"));
                    equal(es.getString(R.string.scan_allow_access),AppText.scanHint(es,"[Errno 13] Permission denied"));
                    equal(es.getString(R.string.scan_rename_path),AppText.scanHint(es,"photos/bad:name.jpg: Path is not portable across paired devices"));
                    equal(es.getString(R.string.scan_rename_path),AppText.scanHint(es,"Case-colliding paths require explicit renaming"));
                    equal(es.getString(R.string.scan_wait_for_file),AppText.scanHint(es,"File changed before capture"));
                    equal(es.getString(R.string.scan_reconnect_path),AppText.scanHint(es,"Collection root identity changed"));
                    equal(es.getString(R.string.scan_free_space),AppText.scanHint(es,"Object exceeds configured size limit"));
                    equal(es.getString(R.string.scan_retrying_folder),AppText.status(es,"Retrying folder scan"));
                    equal(es.getString(R.string.scan_open_error_details),AppText.status(es,"Open a folder to see the error, affected path, and retry time."));
                    equal("exact local OS diagnostic",AppText.status(es,"exact local OS diagnostic"));
                  }
                }''',
        }
        with tempfile.TemporaryDirectory(prefix='syncslop-scan-text-') as temporary:
            work = Path(temporary)
            for name, text in files.items():
                path = work / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text)
            shutil.copy2(root / 'android/src/dev/syncslop/reporter/AppText.java', work / 'dev/syncslop/reporter/AppText.java')
            classes = work / 'classes'
            classes.mkdir()
            subprocess.run(['javac', '-encoding', 'UTF-8', '--release', '8', '-d', str(classes),
                            *map(str, work.rglob('*.java'))], capture_output=True, text=True, check=True, timeout=90)
            subprocess.run(['java', '-Xmx64m', '-cp', str(classes), package+'.VerifyScanText'],
                           capture_output=True, text=True, check=True, timeout=30)


if __name__ == '__main__':
    unittest.main()
