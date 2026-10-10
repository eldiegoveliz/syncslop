import hashlib
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from peer_engine import PeerEngine
from peer_store import PeerError, RETENTION_SECONDS
from tools.verify_peer_lifecycle import Lab, laboratory, verify_crash_boundary


class PeerLifecycleTests(unittest.TestCase):
    def test_cold_partial_inventory_preserves_existing_bytes_against_network_edit_and_delete(self):
        for action in ('edit','delete'):
            with self.subTest(action=action),laboratory() as lab:
                lab.write('a','unscanned/note',b'old remote bytes'); lab.scan('a')
                if action=='edit':
                    lab.write('a','unscanned/note',b'incoming edit')
                else:
                    lab.file('a','unscanned/note').unlink()
                lab.scan('a')
                # Start B's listener with only an unrelated discovery slice.
                # Its preexisting note has never become a local baseline.
                lab.write('b','first-discovery',b'first')
                lab.write('b','unscanned/note',b'local bytes before first scan')
                b=lab.engines['b']; lab.start('b')
                b.scan_once(paths=['first-discovery'],max_entries=1)
                self.assertIsNone(b.store.installed('shared','unscanned/note'))
                result=lab.sync('a','b')
                self.assertFalse(result.get('error'))
                self.assertEqual(lab.file('b','unscanned/note').read_bytes(),b'local bytes before first scan')
                heads=b.store.heads('shared','unscanned/note')
                self.assertGreaterEqual(len(heads),2)
                self.assertTrue(any(v['kind']==('file' if action=='edit' else 'deleted') and v['origin']=='a' for v in heads))
                self.assertTrue(b.status()['conflict_count'])
                local=next(v for v in heads if v['origin']=='b')
                self.assertEqual(b.store.object_path(local['digest']).read_bytes(),b'local bytes before first scan')
                lab.scan('b')
                self.assertEqual(lab.file('b','unscanned/note').read_bytes(),b'local bytes before first scan')

    def test_cold_network_directory_delete_preserves_uninventoried_child(self):
        with laboratory() as lab:
            lab.file('a','folder').mkdir(); lab.scan('a')
            lab.file('a','folder').rmdir(); lab.scan('a')
            lab.write('b','folder/never-inventoried',b'keep child'); lab.start('b')
            lab.sync('a','b')
            self.assertEqual(lab.file('b','folder/never-inventoried').read_bytes(),b'keep child')
            self.assertTrue(lab.engines['b'].status()['conflict_count'])

    def test_collection_root_missing_or_replaced_across_restart_fails_without_tombstones(self):
        for replacement in (False,True):
            with self.subTest(replacement=replacement),laboratory() as lab:
                lab.write('a','valuable',b'original disk'); lab.scan('a')
                engine=lab.engines['a']; version_count=engine.store.db.execute('SELECT count(*) FROM versions').fetchone()[0]
                engine.close(); root=lab.root/'a'/'files'; saved=root.with_name('disconnected-files'); root.rename(saved)
                if replacement: root.mkdir()
                with self.assertRaisesRegex(PeerError,'collection root'):
                    PeerEngine(lab.configs['a'])
                self.assertEqual(root.exists(),replacement)
                with closing(sqlite3.connect(lab.root/'a'/'private'/'peer.sqlite3')) as db:
                    self.assertEqual(db.execute('SELECT count(*) FROM versions').fetchone()[0],version_count)
                if replacement: root.rmdir()
                saved.rename(root)
                lab.engines['a']=PeerEngine(lab.configs['a'])
                lab.scan('a')
                self.assertEqual(lab.file('a','valuable').read_bytes(),b'original disk')

    def test_storage_root_and_bridge_unavailable_or_replaced_fail_and_release_instance_lock(self):
        for relative,replacement in (('',False),('',True),('bridge',False),('bridge',True)):
            with self.subTest(relative=relative,replacement=replacement),laboratory() as lab:
                lab.write('a','valuable',b'original'); lab.scan('a'); lab.engines['a'].close()
                root=lab.root/'a'/'Syncslop'; target=root/relative if relative else root
                saved=target.with_name(target.name+'-disconnected'); target.rename(saved)
                if replacement: target.mkdir()
                with self.assertRaisesRegex(PeerError,'storage'):
                    PeerEngine(lab.configs['a'])
                self.assertEqual(target.exists(),replacement)
                if replacement: target.rmdir()
                saved.rename(target)
                lab.engines['a']=PeerEngine(lab.configs['a'])
                self.assertEqual(lab.engines['a'].store.heads('shared','valuable')[0]['kind'],'file')

    def test_rejected_collection_overlap_and_store_limit_release_resources_for_immediate_retry(self):
        with laboratory() as lab:
            lab.engines['a'].close()
            config=dict(lab.configs['a']); config['collections']=[{'id':'shared','root':config['syncslop_root']}]
            with self.assertRaises(PeerError): PeerEngine(config)
            config=dict(lab.configs['a']); config['storage_budget_bytes']=-1
            with self.assertRaises(PeerError): PeerEngine(config)
            escaped=lab.root/'a'/'escaped.key'; escaped.write_bytes(lab.key); escaped.chmod(0o600)
            config=dict(lab.configs['a']); config['peers']=[dict(config['peers'][0])]
            config['peers'][0]['key_file']=str(lab.root/'a'/'private'/'..'/'escaped.key')
            with self.assertRaisesRegex(PeerError,'inside private'): PeerEngine(config)
            lab.engines['a']=PeerEngine(lab.configs['a'])
            lab.write('a','retry',b'working'); lab.scan('a')
            self.assertEqual(lab.engines['a'].store.heads('shared','retry')[0]['kind'],'file')

    def test_multiple_collection_ids_cannot_share_overlapping_physical_roots(self):
        for relative in ('','nested','../files/nested'):
            with self.subTest(relative=relative),laboratory() as lab:
                lab.engines['a'].close()
                config=dict(lab.configs['a']); original=Path(config['collections'][0]['root'])
                config['collections']=[{'id':'shared','root':str(original)},
                    {'id':'duplicate','root':str(original/relative)}]
                with self.assertRaisesRegex(PeerError,'overlap'): PeerEngine(config)
                # Rejected configuration cannot retain its OS lock or poison
                # the original root binding used by the healthy configuration.
                lab.engines['a']=PeerEngine(lab.configs['a'])

    def test_collection_rebind_requires_explicit_previous_identity_and_merges_without_initial_deletions(self):
        with laboratory() as lab:
            lab.write('a','old',b'retained old head'); lab.scan('a')
            a=lab.engines['a']; binding=json.loads(a.store.db.execute("SELECT value FROM metadata WHERE key='collection_root:shared'").fetchone()[0]); a.close()
            new=lab.root/'a'/'new-files'; new.mkdir(); (new/'existing').write_bytes(b'new root bytes')
            config=dict(lab.configs['a']); config['collections']=[{'id':'shared','root':str(new)}]
            with self.assertRaisesRegex(PeerError,'location changed'): PeerEngine(config)
            config['collections'][0]['rebind_from']=binding
            a=lab.engines['a']=PeerEngine(config)
            a.scan_complete(); a.apply_pending()
            self.assertEqual((new/'existing').read_bytes(),b'new root bytes')
            self.assertEqual((new/'old').read_bytes(),b'retained old head')
            self.assertFalse(any(json.loads(row[0])['kind']=='deleted' for row in a.store.db.execute('SELECT value FROM versions')))

    def test_paused_network_receiver_retains_receipt_and_applies_after_restart_resume(self):
        with laboratory() as lab:
            b=lab.engines['b']; b.set_paused('shared',True); lab.start('b')
            lab.write('a','paused',b'durable paused bytes'); lab.scan('a')
            result=lab.sync('a','b')
            self.assertFalse(result.get('error'))
            self.assertFalse(lab.file('b','paused').exists())
            self.assertEqual(b.status()['pending_apply'],1)
            self.assertEqual(lab.engines['a'].status()['peers']['b']['received'],1)
            self.assertEqual(lab.engines['a'].status()['peers']['b']['applied'],0)
            b=lab.restart('b'); self.assertTrue(b.paused['shared'])
            b.set_paused('shared',False); b.apply_pending(); lab.start('b'); lab.sync('a','b')
            self.assertEqual(lab.file('b','paused').read_bytes(),b'durable paused bytes')
            self.assertEqual(lab.engines['a'].status()['peers']['b']['applied'],1)

    def test_unshared_new_folder_does_not_block_files_and_shares_when_other_device_adds_id(self):
        with laboratory() as lab:
            lab.engines['a'].close()
            photos=lab.root/'a'/'photos'; photos.mkdir(); (photos/'a-photo').write_bytes(b'left photo')
            lab.configs['a']['collections'].append({'id':'photos','root':str(photos)})
            a=lab.engines['a']=PeerEngine(lab.configs['a'])
            lab.write('a','shared-note',b'shared'); lab.scan('a'); lab.start('b')
            result=a.sync_once('b')
            self.assertFalse(result.get('error'))
            self.assertEqual(lab.file('b','shared-note').read_bytes(),b'shared')
            self.assertEqual(a.status()['peers']['b']['unshared_collections'],['photos'])
            self.assertTrue(a.store.pending('b',collections={'photos'}))
            lab.engines['b'].close()
            other=lab.root/'b'/'photos'; other.mkdir(); (other/'b-existing-photo').write_bytes(b'right initial photo')
            lab.configs['b']['collections'].append({'id':'photos','root':str(other)})
            lab.engines['b']=PeerEngine(lab.configs['b']); lab.scan('b'); lab.start('b'); lab.sync('a','b')
            self.assertEqual((other/'a-photo').read_bytes(),b'left photo')
            self.assertEqual((photos/'b-existing-photo').read_bytes(),b'right initial photo')
            self.assertFalse(a.status()['conflicts'])

    def test_first_merge_preserves_independent_existing_files(self):
        with laboratory() as lab:
            lab.write('a','nested/a.txt',b'left')
            lab.write('b','nested/b.txt',b'right')
            lab.scan('a'); lab.scan('b'); lab.start('b'); lab.sync('a','b')
            for device in ('a','b'):
                self.assertEqual(lab.file(device,'nested/a.txt').read_bytes(),b'left')
                self.assertEqual(lab.file(device,'nested/b.txt').read_bytes(),b'right')

    def test_unobserved_incoming_edit_does_not_become_local_causal_parent(self):
        with laboratory() as lab:
            lab.write('a','note',b'base'); lab.scan('a'); lab.start('b'); lab.sync('a','b')
            a,b=lab.engines['a'],lab.engines['b']
            lab.write('a','note',b'remote'); lab.scan('a')
            remote=a.store.heads('shared','note')[0]
            missing=b.offer('a',[remote])
            payload=a.store.object_path(remote['digest']).read_bytes()
            b.store.upload('a',remote['digest'],remote['size'],0,payload)
            b.accept('a',[remote['id']])
            lab.write('b','note',b'local edit before apply')
            b.apply_pending()
            self.assertEqual(lab.file('b','note').read_bytes(),b'local edit before apply')
            self.assertEqual(len(b.status()['conflicts']),1)

    def test_same_bytes_from_independent_first_scans_merge_without_conflict(self):
        with laboratory() as lab:
            lab.write('a','same',b'same'); lab.write('b','same',b'same')
            lab.scan('a'); lab.scan('b'); lab.start('b'); lab.sync('a','b')
            self.assertFalse(lab.engines['a'].status()['conflicts'])
            self.assertFalse(lab.engines['b'].status()['conflicts'])
            lab.write('a','same',b'causal edit'); lab.scan('a'); lab.sync('a','b')
            self.assertEqual(lab.file('b','same').read_bytes(),b'causal edit')
            self.assertFalse(lab.engines['b'].status()['conflicts'])

    def test_relay_transfers_actual_bytes_after_sole_source_goes_offline(self):
        with laboratory(devices=('a','relay','b'),relay=('relay',)) as lab:
            payload=os.urandom(1024*1024+35)
            lab.write('a','pending.bin',payload); lab.scan('a')
            lab.start('relay'); lab.sync('a','relay')
            self.assertFalse(lab.file('relay','pending.bin').exists())
            relay=lab.restart('relay')
            lab.engines['a'].close()
            lab.start('b'); lab.sync('relay','b')
            self.assertEqual(lab.file('b','pending.bin').read_bytes(),payload)
            self.assertEqual(relay.status()['peers']['b']['pending'],0)

    def test_empty_file_and_empty_directory_are_real_versions(self):
        with laboratory() as lab:
            lab.write('a','empty-file',b'')
            lab.file('a','empty-directory').mkdir()
            lab.scan('a'); lab.start('b'); lab.sync('a','b')
            self.assertEqual(lab.file('b','empty-file').read_bytes(),b'')
            self.assertTrue(lab.file('b','empty-directory').is_dir())

    def test_manual_deletion_requires_previous_object_before_tombstone(self):
        with laboratory() as lab:
            lab.write('a','precious',b'recoverable'); lab.scan('a')
            engine=lab.engines['a']; version=engine.store.heads('shared','precious')[0]
            engine.store.object_path(version['digest']).unlink()
            lab.file('a','precious').unlink()
            with self.assertRaises(PeerError):
                lab.scan('a')
            self.assertEqual(engine.store.heads('shared','precious')[0]['kind'],'file')

    def test_bounded_discovery_does_not_infer_initial_deletions(self):
        with laboratory() as lab:
            for i in range(9): lab.write('a',f'file-{i}',str(i).encode())
            engine=lab.engines['a']
            first=engine.scan_once(max_entries=2)
            self.assertEqual(first['shared']['scanned'],2)
            self.assertEqual(first['shared']['phase'],'scanning')
            engine=lab.restart('a'); lab.scan('a')
            self.assertEqual(engine.store.db.execute('SELECT count(*) FROM versions').fetchone()[0],9)

    def test_incremental_path_scan_does_not_hash_unrelated_files(self):
        with laboratory() as lab:
            for i in range(100): lab.write('a',f'file-{i}',str(i).encode())
            lab.scan('a'); engine=lab.engines['a']
            lab.write('a','file-71',b'updated')
            original=engine.store.capture
            with patch.object(engine.store,'capture',wraps=original) as capture:
                engine.scan_once(paths=['file-71'])
                self.assertEqual(capture.call_count,1)
            self.assertEqual(engine.store.db.execute('SELECT count(*) FROM versions').fetchone()[0],101)

    def test_selected_bridge_nested_inside_collection_is_excluded(self):
        with laboratory() as lab:
            lab.engines['a'].close()
            config=lab.configs['a']; config['secrets_dir']=config['private_dir']
            config['private_dir']=str(lab.root/'a'/'new-private'); config['syncslop_root']=str(lab.file('a','Syncslop'))
            engine=lab.engines['a']=PeerEngine(config)
            lab.write('a','user.txt',b'user'); lab.scan('a')
            paths=[row[0] for row in engine.store.db.execute('SELECT path FROM versions')]
            self.assertEqual(paths,['user.txt'])

    def test_case_collisions_stop_without_deleting_either_file(self):
        if os.name=='nt': self.skipTest('Case collision is rejected on source case-sensitive filesystems')
        with laboratory() as lab:
            lab.write('a','Case',b'one'); lab.write('a','case',b'two')
            with self.assertRaises(PeerError): lab.scan('a')
            self.assertEqual(lab.file('a','Case').read_bytes(),b'one')
            self.assertEqual(lab.file('a','case').read_bytes(),b'two')

    def test_storage_budget_blocks_capture_without_releasing_work(self):
        with laboratory(budget=1) as lab:
            lab.write('a','large',b'large')
            with self.assertRaises(PeerError): lab.scan('a')
            self.assertEqual(lab.engines['a'].store.db.execute('SELECT count(*) FROM versions').fetchone()[0],0)
            self.assertEqual(lab.file('a','large').read_bytes(),b'large')

    def test_large_remote_delete_batch_is_held_and_approval_rechecks_targets(self):
        with laboratory() as lab:
            for i in range(10): lab.write('a',f'item-{i}',b'original')
            lab.scan('a'); lab.start('b'); lab.sync('a','b')
            b=lab.engines['b']; b.config['deletion_guard']={'max_count':100,'max_fraction':0.1}
            for i in range(3): lab.file('a',f'item-{i}').unlink()
            lab.scan('a'); lab.sync('a','b')
            held=b.status()['held_deletions']
            self.assertEqual(len(held),1)
            self.assertTrue(all(lab.file('b',f'item-{i}').exists() for i in range(3)))
            lab.write('b','item-0',b'new user edit')
            with self.assertRaises(PeerError): b.approve_deletions(held[0]['id'])
            self.assertEqual(lab.file('b','item-0').read_bytes(),b'new user edit')

    def test_approved_exact_delete_batch_applies_with_visible_trash(self):
        with laboratory() as lab:
            for i in range(10): lab.write('a',f'item-{i}',b'original')
            lab.scan('a'); lab.start('b'); lab.sync('a','b')
            b=lab.engines['b']; b.config['deletion_guard']={'max_count':100,'max_fraction':0.1}
            for i in range(2): lab.file('a',f'item-{i}').unlink()
            lab.scan('a'); lab.sync('a','b')
            batch=b.status()['held_deletions'][0]
            result=b.approve_deletions(batch['id'])
            self.assertEqual(result['applied'],2)
            self.assertFalse(lab.file('b','item-0').exists())
            self.assertEqual(len(b.status()['trash']),2)

    def test_held_deletion_waits_without_reading_targets_and_observed_edit_invalidates_batch(self):
        with laboratory() as lab:
            for i in range(10): lab.write('a',f'item-{i}',b'original')
            lab.scan('a'); lab.start('b'); lab.sync('a','b')
            b=lab.engines['b']; b.config['deletion_guard']={'max_count':1,'max_fraction':1.0}
            for i in range(2): lab.file('a',f'item-{i}').unlink()
            lab.scan('a'); lab.sync('a','b')
            old_batch=b.status()['held_deletions'][0]['id']
            with patch.object(b,'_entry',side_effect=AssertionError('Waiting for approval must not read any targets')):
                for _ in range(3): b.apply_pending()
            b=lab.restart('b')
            with patch.object(b,'_entry',side_effect=AssertionError('A restarted hold must still avoid target reads')):
                b.apply_pending()
            lab.write('b','item-0',b'observed new edit'); b.scan_once(paths=['item-0'])
            self.assertFalse(any(batch['id']==old_batch for batch in b.status()['held_deletions']))
            with self.assertRaises(PeerError): b.approve_deletions(old_batch)
            self.assertEqual(lab.file('b','item-0').read_bytes(),b'observed new edit')

    def test_held_deletion_changed_stat_with_same_bytes_can_be_reviewed_again(self):
        with laboratory() as lab:
            lab.write('a','item',b'original'); lab.scan('a'); lab.start('b'); lab.sync('a','b')
            b=lab.engines['b']; b.config['deletion_guard']={'max_count':0,'max_fraction':1.0}
            lab.file('a','item').unlink(); lab.scan('a'); lab.sync('a','b')
            batch=b.status()['held_deletions'][0]['id']; target=lab.file('b','item'); before=target.stat()
            os.utime(target,ns=(before.st_atime_ns,before.st_mtime_ns+1_000_000_000))
            with self.assertRaises(PeerError): b.approve_deletions(batch)
            self.assertTrue(target.exists())
            b.apply_pending()
            refreshed=b.status()['held_deletions'][0]
            self.assertEqual(b.approve_deletions(refreshed['id'])['applied'],1)
            self.assertFalse(target.exists())

    def test_sync_delete_directory_never_removes_unknown_user_children(self):
        with laboratory() as lab:
            lab.file('a','folder').mkdir(); lab.scan('a'); lab.start('b'); lab.sync('a','b')
            lab.file('a','folder').rmdir(); lab.scan('a')
            lab.write('b','folder/new-unscanned-file',b'keep me')
            lab.sync('a','b')
            self.assertEqual(lab.file('b','folder/new-unscanned-file').read_bytes(),b'keep me')
            self.assertTrue(lab.engines['b'].status()['pending_apply'])

    def test_restore_refuses_existing_file_and_purge_preserves_changed_trash(self):
        with laboratory() as lab:
            lab.write('a','old',b'original'); lab.scan('a')
            lab.file('a','old').unlink(); lab.scan('a'); engine=lab.engines['a']
            record=engine.status()['trash'][0]
            lab.write('a','old',b'new user file')
            with self.assertRaises(PeerError): engine.restore_trash(record['id'])
            target=engine.store.trash/record['payload']; target.write_bytes(b'changed retained payload')
            result=engine.purge_trash(now=record['expires_at']+1)
            self.assertEqual(result['blocked'],[record['id']])
            self.assertEqual(target.read_bytes(),b'changed retained payload')

    def test_purge_preserves_unknown_files_in_owned_trash_folder(self):
        with laboratory() as lab:
            lab.write('a','old',b'original'); lab.scan('a'); lab.file('a','old').unlink(); lab.scan('a')
            engine=lab.engines['a']; record=engine.status()['trash'][0]
            folder=engine.store.trash/record['collection']/record['id']
            unknown=folder/'user-added'; unknown.write_bytes(b'unknown')
            self.assertEqual(engine.purge_trash(now=record['expires_at']+1)['blocked'],[record['id']])
            self.assertEqual(unknown.read_bytes(),b'unknown')

    def test_edit_during_staged_apply_is_preserved_as_conflict(self):
        with laboratory() as lab:
            lab.write('a','note',b'base'); lab.scan('a'); lab.start('b'); lab.sync('a','b')
            lab.write('a','note',b'remote edit'); lab.scan('a')
            b=lab.engines['b']
            def edit(boundary):
                if boundary=='apply_staged': lab.write('b','note',b'user changed while applying')
            b.store.fault_hook=edit; lab.sync('a','b')
            self.assertEqual(lab.file('b','note').read_bytes(),b'user changed while applying')
            self.assertEqual(len(b.status()['conflicts']),1)

    def test_pending_work_after_first_2000_paths_is_not_starved(self):
        with laboratory() as lab:
            engine=lab.engines['a']
            for i in range(2001): lab.file('a',f'dir-{i:04}').mkdir()
            lab.scan('a')
            # Existing applied paths must not consume the pending apply budget.
            b=lab.engines['b']
            lab.write('b','zz-new',b'new'); lab.scan('b')
            version=b.store.heads('shared','zz-new')[0]
            engine.offer('b',[version]); engine.store.upload('b',version['digest'],version['size'],0,b'new')
            engine.accept('b',[version['id']])
            self.assertEqual(engine.apply_pending()['applied'],1)
            self.assertEqual(lab.file('a','zz-new').read_bytes(),b'new')

    def test_hard_crash_at_eight_durable_boundaries_recovers_network_bytes(self):
        with tempfile.TemporaryDirectory(prefix='syncslop-peer-crashes-') as root:
            for boundary in ('offer_committed','chunk_committed','object_committed','receipt_committed',
                             'apply_intent_committed','apply_staged','after_replace','apply_committed'):
                with self.subTest(boundary=boundary):
                    result=verify_crash_boundary(Path(root)/boundary,boundary)
                    self.assertEqual(result['exit_code'],79)


if __name__=='__main__': unittest.main()
