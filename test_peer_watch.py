import hashlib
import importlib.util
import os
import time
import unittest
from unittest.mock import patch

from peer_engine import PeerEngine
from peer_store import PeerError
from tools.verify_peer_lifecycle import laboratory


class PeerWatchTests(unittest.TestCase):
    def test_bounded_initial_scan_visits_multiple_collections_and_stops_when_idle(self):
        with laboratory() as lab:
            lab.engines['a'].close()
            second=lab.root/'a'/'second'; second.mkdir(); (second/'other').write_bytes(b'other')
            lab.configs['a']['collections'].append({'id':'second','root':str(second)})
            a=lab.engines['a']=PeerEngine(lab.configs['a'])
            for index in range(20): lab.write('a',f'first-{index}',str(index).encode())
            a.scan_once(max_entries=1); a.scan_once(max_entries=1)
            self.assertTrue(a.store.heads('second','other'))
            for _ in range(100):
                a.scan_once(max_entries=2)
                if all(p['phase']=='idle' for p in a.progress.values()): break
            with patch.object(a,'_walk',side_effect=AssertionError('idle rescan')):
                self.assertTrue(all(p['phase']=='idle' for p in a.scan_once().values()))

    def test_selected_files_subfolder_supported_and_owned_roots_rejected(self):
        with laboratory() as lab:
            lab.engines['a'].close()
            config=lab.configs['a']; config['collections']=[{'id':'files','root':config['syncslop_root']+'/files'}]
            engine=lab.engines['a']=PeerEngine(config)
            root=engine.collections['files']['root']; (root/'user').write_bytes(b'files')
            engine.scan_complete(); self.assertEqual(engine.store.heads('files','user')[0]['kind'],'file')
            engine.close()
            for folder in ('bridge','trash'):
                config['collections']=[{'id':'shared','root':config['syncslop_root']+'/'+folder}]
                with self.assertRaises(PeerError): PeerEngine(config)

    def test_paused_receive_is_durable_without_discovery_or_apply_then_resumes(self):
        with laboratory() as lab:
            lab.write('a','queued',b'received while paused'); lab.scan('a'); lab.start('b')
            b=lab.engines['b']; b.set_paused('shared',True)
            with patch.object(b,'_walk',side_effect=AssertionError('paused walk')):
                self.assertEqual(b.scan_once()['shared']['phase'],'paused')
                lab.sync('a','b')
            self.assertFalse(lab.file('b','queued').exists())
            self.assertEqual(b.status()['pending_apply'],1)
            b=lab.restart('b'); self.assertTrue(b.status()['paused']['shared'])
            b.set_paused('shared',False); b.apply_pending()
            self.assertEqual(lab.file('b','queued').read_bytes(),b'received while paused')

    def test_lightweight_status_does_not_materialize_history_or_trash_lists(self):
        with laboratory() as lab:
            lab.write('a','gone',b'old'); lab.scan('a'); lab.file('a','gone').unlink(); lab.scan('a')
            engine=lab.engines['a']
            with patch.object(engine.store,'heads',side_effect=AssertionError('history materialized')), \
                 patch.object(engine.store,'trash_records',side_effect=AssertionError('trash materialized')):
                status=engine.status(include_records=False)
            self.assertEqual(status['trash_count'],1)
            self.assertEqual(status['trash'],[])
            self.assertEqual(engine.list_trash(limit=1)[0]['path'],'gone')

    def test_cancellation_keeps_work_and_does_not_start_network_request(self):
        with laboratory() as lab:
            lab.write('a','queued',b'pending'); lab.scan('a'); lab.start('b')
            a=lab.engines['a']; a.cancel_transfers()
            self.assertTrue(a.stop_event.is_set())
            self.assertTrue(a.sync_once('b')['waiting'])
            self.assertFalse(lab.file('b','queued').exists())
            a.resume_transfers(); lab.sync('a','b')
            self.assertEqual(lab.file('b','queued').read_bytes(),b'pending')

    @unittest.skipUnless(importlib.util.find_spec('peer_platform'),'Native adapter is an independently owned module')
    def test_native_watcher_drives_nested_create_edit_and_manual_delete(self):
        with laboratory() as lab:
            a=lab.engines['a']; a.start_watching()
            deadline=time.monotonic()+5
            while time.monotonic()<deadline:
                a.process_events(timeout=.01,max_entries=2)
                if a._watcher.ready and not a._scans: break
            target=lab.write('a','nested/event.txt',b'first')
            for expected in (b'first',b'updated'):
                if expected==b'updated': target.write_bytes(expected)
                deadline=time.monotonic()+5
                while time.monotonic()<deadline:
                    a.process_events(timeout=.05,max_entries=2)
                    heads=a.store.heads('shared','nested/event.txt')
                    if heads and heads[0]['digest']==hashlib.sha256(expected).hexdigest(): break
                self.assertEqual(heads[0]['digest'],hashlib.sha256(expected).hexdigest())
            target.unlink(); deadline=time.monotonic()+5
            while time.monotonic()<deadline:
                a.process_events(timeout=.05,max_entries=2)
                heads=a.store.heads('shared','nested/event.txt')
                if heads and heads[0]['kind']=='deleted': break
            self.assertEqual(heads[0]['kind'],'deleted')
            self.assertEqual(a.status()['trash_count'],1)

    @unittest.skipUnless(importlib.util.find_spec('peer_platform'),'Native adapter is an independently owned module')
    def test_events_during_bounded_inventory_are_not_discarded_and_idle_does_no_scan(self):
        with laboratory() as lab:
            for index in range(25): lab.write('a',f'initial-{index}',str(index).encode())
            a=lab.engines['a']; a.start_watching(); a.scan_once(max_entries=1)
            lab.write('a','new-during-inventory',b'new event')
            # Durable inventory work has an entry budget, not the native
            # notification deadline: Windows can take over five seconds to
            # capture these files while the event remains safely queued.
            for _ in range(100):
                a.process_events(timeout=.01,max_entries=2)
                if not a._scans and not a.store.db.execute('SELECT 1 FROM dirty_paths').fetchone(): break
            else: self.fail('Bounded inventory did not finish: '+repr(a.progress))
            deadline=time.monotonic()+5
            while time.monotonic()<deadline:
                a.process_events(timeout=.01,max_entries=2)
                if a.store.heads('shared','new-during-inventory') and not a._scans and not a.store.db.execute('SELECT 1 FROM dirty_paths').fetchone(): break
            heads=a.store.heads('shared','new-during-inventory')
            self.assertTrue(heads,{'progress':a.progress,'dirty':list(a.store.db.execute('SELECT path FROM dirty_paths'))})
            self.assertEqual(heads[0]['kind'],'file')
            # Drain capture-generated events before checking the actual idle path.
            for _ in range(8): a.process_events(timeout=.01,max_entries=100)
            with patch.object(a,'_walk',side_effect=AssertionError('idle inventory')), \
                 patch.object(a.store,'capture',side_effect=AssertionError('idle hash')):
                for _ in range(5): self.assertEqual(a.process_events(timeout=.02),{})

    def test_event_during_path_inventory_replays_the_newer_dirty_generation(self):
        with laboratory() as lab:
            for name in ('first','second'): lab.write('a','nested/'+name,b'old')
            lab.scan('a')
            a=lab.engines['a']; watcher=a.start_watching()
            event=a.platform.WatchEvent(lab.root/'a'/'files','nested','change',True)
            with patch.object(watcher,'poll',return_value=[event]):
                a.process_events(max_entries=2)
                observed=next(path for path in a._scans['shared']['seen'] if path!='nested')
                generation=a.store.db.execute('SELECT epoch FROM dirty_paths WHERE path=?',('nested',)).fetchone()[0]
                lab.write('a',observed,b'updated')
                a.process_events(max_entries=2)
                self.assertNotEqual(generation,a.store.db.execute('SELECT epoch FROM dirty_paths WHERE path=?',('nested',)).fetchone()[0])
                self.assertEqual(a.store.heads('shared',observed)[0]['digest'],hashlib.sha256(b'old').hexdigest())
            with patch.object(watcher,'poll',return_value=[]):
                for _ in range(20):
                    a.process_events(max_entries=2)
                    if not a._scans and not a.store.db.execute('SELECT 1 FROM dirty_paths').fetchone(): break
                else: self.fail('Dirty inventory did not finish: '+repr(a.progress))
            self.assertEqual(a.store.heads('shared',observed)[0]['digest'],hashlib.sha256(b'updated').hexdigest())


if __name__=='__main__': unittest.main()
