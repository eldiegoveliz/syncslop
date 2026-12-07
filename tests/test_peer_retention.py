import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from peer_engine import PeerEngine
from peer_store import PeerError, RETENTION_SECONDS
from tools.verify_peer_lifecycle import laboratory


class PeerRetentionTests(unittest.TestCase):
    def test_phone_manual_deletion_skips_extra_copy_but_remote_delete_is_recoverable(self):
        with laboratory() as lab, patch('peer_store.on_android', return_value=True):
            lab.write('a', 'photo', b'photo bytes')
            lab.scan('a')
            lab.start('b')
            lab.sync('a', 'b')
            lab.file('a', 'photo').unlink()
            lab.scan('a')
            lab.sync('a', 'b')
            self.assertEqual(lab.engines['a'].status()['trash'], [])
            records = lab.engines['b'].status()['trash']
            self.assertEqual([r['reason'] for r in records], ['sync-deletion'])
            self.assertEqual((lab.engines['b'].store.trash / records[0]['payload']).read_bytes(), b'photo bytes')

    def test_expiry_releases_trash_and_superseded_object_but_preserves_tombstone(self):
        with laboratory() as lab:
            payload=b'expired recoverable bytes'*1000
            lab.write('a','expired',payload); lab.scan('a'); lab.start('b'); lab.sync('a','b')
            a=lab.engines['a']; original=a.store.heads('shared','expired')[0]
            self.assertEqual(a.status()['peers']['b']['applied'],1)
            lab.file('a','expired').unlink(); lab.scan('a'); lab.sync('a','b')
            record=a.status()['trash'][0]
            before=a.status()['bridge_bytes']
            self.assertNotIn(original['digest'],a.collect_garbage(now=record['expires_at']-1)['collected'])
            result=a.purge_trash(now=record['expires_at']+1)
            self.assertIn(original['digest'],result['garbage_collection']['collected'])
            self.assertGreaterEqual(before-a.status()['bridge_bytes'],len(payload)*2)
            self.assertFalse(a.store.object_path(original['digest']).exists())
            self.assertEqual(a.store.heads('shared','expired')[0]['kind'],'deleted')
            # Replay the original content after GC: bytes are received again,
            # but permanent causal tombstone metadata prevents resurrection.
            a.offer('b',[original]); a.store.upload('b',original['digest'],original['size'],0,payload)
            a.accept('b',[original['id']]); a.apply_pending()
            self.assertFalse(lab.file('a','expired').exists())

    def test_offline_unreceipted_peer_keeps_only_source_history_even_after_trash_expiry(self):
        with laboratory() as lab:
            lab.write('a','offline',b'only durable source'); lab.scan('a')
            a=lab.engines['a']; original=a.store.heads('shared','offline')[0]
            lab.file('a','offline').unlink(); lab.scan('a')
            record=a.status()['trash'][0]
            result=a.purge_trash(now=record['expires_at']+1)
            self.assertNotIn(original['digest'],result['garbage_collection']['collected'])
            self.assertTrue(a.store.object_path(original['digest']).exists())
            self.assertEqual(a.status()['peers']['b']['pending'],2)

    def test_remote_pending_apply_retains_object_until_causal_successor_applied(self):
        with laboratory() as lab:
            b=lab.engines['b']; b.set_paused('shared',True)
            lab.write('a','paused',b'pending object'); lab.scan('a'); lab.start('b'); lab.sync('a','b')
            a=lab.engines['a']; original=a.store.heads('shared','paused')[0]
            lab.file('a','paused').unlink(); lab.scan('a'); lab.sync('a','b')
            record=a.status()['trash'][0]
            a.purge_trash(now=record['expires_at']+1)
            self.assertTrue(a.store.object_path(original['digest']).exists())
            b.set_paused('shared',False); b.apply_pending(); lab.sync('a','b')
            result=a.collect_garbage(now=record['expires_at']+1)
            self.assertIn(original['digest'],result['collected'])

    def test_current_and_conflicting_head_objects_are_never_collected(self):
        with laboratory() as lab:
            lab.write('a','conflict',b'base'); lab.scan('a'); lab.start('b'); lab.sync('a','b')
            lab.write('a','conflict',b'left'); lab.write('b','conflict',b'right')
            lab.scan('a'); lab.scan('b'); lab.sync('a','b')
            a=lab.engines['a']; heads=a.store.heads('shared','conflict')
            a.collect_garbage(now=int(time.time())+RETENTION_SECONDS*10)
            self.assertEqual(len(heads),2)
            self.assertTrue(all(a.store.object_valid(v['digest'],v['size']) for v in heads))

    def test_new_peer_gets_heads_without_requesting_collected_historical_objects(self):
        with laboratory() as lab:
            lab.write('a','past',b'past bytes'); lab.scan('a'); lab.start('b'); lab.sync('a','b')
            a=lab.engines['a']; old=a.store.heads('shared','past')[0]
            lab.file('a','past').unlink(); lab.scan('a'); lab.sync('a','b')
            record=a.status()['trash'][0]; a.purge_trash(now=record['expires_at']+1)
            self.assertFalse(a.store.object_path(old['digest']).exists())
            lab.write('a','current',b'current bytes'); lab.scan('a')
            config=lab.configs['a']; key_path=Path(config['private_dir'])/'new-peer.key'; key_path.write_bytes(lab.key); key_path.chmod(0o600)
            config['peers'].append({'id':'new-peer','url':'http://127.0.0.1:1','key_file':str(key_path)})
            a=lab.restart('a')
            pending=a.store.pending('new-peer')
            self.assertNotIn(old['id'],{v['id'] for v in pending})
            self.assertEqual({v['path'] for v in pending},{'past','current'})
            self.assertTrue(all(v['kind']!='file' or a.store.object_valid(v['digest'],v['size']) for v in pending))

    def test_unknown_empty_trash_directory_and_changed_metadata_are_preserved(self):
        with laboratory() as lab:
            lab.write('a','old',b'data'); lab.scan('a'); lab.file('a','old').unlink(); lab.scan('a')
            a=lab.engines['a']; record=a.status()['trash'][0]; folder=a.store.trash/record['collection']/record['id']
            unknown=folder/'unknown-empty-directory'; unknown.mkdir()
            self.assertEqual(a.purge_trash(now=record['expires_at']+1)['blocked'],[record['id']])
            self.assertTrue(unknown.is_dir()); unknown.rmdir()
            metadata=folder/'record.json'; metadata.write_text('{"user":"edited metadata"}')
            self.assertEqual(a.purge_trash(now=record['expires_at']+1)['blocked'],[record['id']])
            self.assertEqual(metadata.read_text(),'{"user":"edited metadata"}')

    def test_same_bytes_changed_mtime_needs_no_extra_storage_budget(self):
        with laboratory() as lab:
            target=lab.write('a','unchanged',b'fixed bytes'); lab.scan('a'); a=lab.engines['a']
            a.store.storage_budget_bytes=a.store.storage_usage()
            os.utime(target,ns=(target.stat().st_atime_ns,target.stat().st_mtime_ns+100000))
            lab.scan('a')
            self.assertEqual(a.store.db.execute('SELECT count(*) FROM versions').fetchone()[0],1)

    def test_hard_crash_during_trash_retention_purge_and_gc_is_resumable(self):
        script='''
import json,os,sys
from peer_engine import PeerEngine
engine=PeerEngine(json.loads(open(sys.argv[1]).read()),fault_hook=lambda boundary:os._exit(79) if boundary==sys.argv[2] else None)
if sys.argv[3]=='retain':engine.scan_complete()
else:engine.purge_trash(now=int(sys.argv[4]))
'''
        boundaries=('trash_payload_committed','trash_committed','purge_intent_committed','purge_payload_removed',
                    'purge_metadata_removed','purge_committed','gc_intent_committed','gc_payload_removed')
        for boundary in boundaries:
            with self.subTest(boundary=boundary), laboratory() as lab:
                lab.write('a','old',b'kept bytes'); lab.scan('a'); lab.start('b'); lab.sync('a','b')
                lab.file('a','old').unlink()
                if not boundary.startswith('trash_'):
                    lab.scan('a'); lab.sync('a','b')
                    expiry=lab.engines['a'].status()['trash'][0]['expires_at']+1
                else: expiry=int(time.time())+RETENTION_SECONDS+1
                config_path=lab.root/'a'/'private'/'fixture-config.json'; config_path.write_text(json.dumps(lab.configs['a']))
                lab.engines['a'].close()
                process=subprocess.run([sys.executable,'-c',script,str(config_path),boundary,
                    'retain' if boundary.startswith('trash_') else 'purge',str(expiry)],cwd=Path(__file__).resolve().parents[1],
                    capture_output=True,text=True,timeout=20)
                self.assertEqual(process.returncode,79,process.stderr)
                a=lab.engines['a']=PeerEngine(lab.configs['a'])
                if boundary.startswith('trash_'):
                    lab.scan('a'); self.assertEqual(a.status()['trash_count'],1)
                    self.assertEqual(a.store.heads('shared','old')[0]['kind'],'deleted')
                else:
                    a.purge_trash(now=expiry)
                    self.assertEqual(a.status()['trash_count'],0)
                    self.assertFalse(a.store.object_path(hashlib.sha256(b'kept bytes').hexdigest()).exists())


if __name__=='__main__': unittest.main()
