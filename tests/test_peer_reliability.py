"""Regression proofs: one bad file, name, client or folder never stops the rest."""
import hashlib
import os
from pathlib import Path
import socket
import ssl
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import patch

from peer_engine import PeerEngine
from peer_store import PeerError
from peer_transport import PeerClient, _HTTPServer
from tools.verify_peer_lifecycle import laboratory


def exclude(lab, device, *patterns):
    lab.engines[device].collections['shared']['excludes']=list(patterns)


def settle(lab, *pairs, rounds=6):
    for _ in range(rounds):
        for source,target in pairs:
            lab.engines[source].sync_once(target)
        for engine in lab.engines.values():
            engine.apply_pending(max_entries=2000)


def installed(lab, device, path):
    value=lab.engines[device].store.installed('shared',path)
    return value and value['kind']


def tombstones(lab, device):
    return lab.engines[device].store.db.execute(
        '''SELECT count(*) FROM versions WHERE instr(value,'"kind":"deleted"')>0''').fetchone()[0]


def legacy_receiver(engine):
    """Answer offers as released versions do: reject the batch or keep it all."""
    engine.offer_partial=lambda peer,versions:(engine.offer(peer,versions),[])


class ExclusionIsolationTests(unittest.TestCase):
    def fill(self, lab, excluded, healthy):
        for index in range(excluded):
            lab.write('a',f'cache/x{index:04}',b'excluded')
        for index in range(healthy):
            lab.write('a',f'keep/h{index:04}',str(index).encode())
        lab.engines['a'].scan_complete('shared')

    def check_isolation(self, legacy):
        # 140 files span more than one offer.
        for excluded,healthy in ((1,20),(1,140),(140,1),(140,140)):
            with self.subTest(excluded=excluded,healthy=healthy),laboratory() as lab:
                exclude(lab,'b','cache'); lab.start('b')
                if legacy:
                    legacy_receiver(lab.engines['b'])
                self.fill(lab,excluded,healthy)
                settle(lab,('a','b'),rounds=5)
                self.assertEqual(len(list(lab.file('b','keep').iterdir())),healthy)
                self.assertFalse(lab.file('b','cache').exists())
                lab.write('a','keep/later',b'later'); lab.engines['a'].scan_complete('shared')
                settle(lab,('a','b'),rounds=2)
                self.assertEqual(lab.file('b','keep/later').read_bytes(),b'later')
                a=lab.engines['a']; peer=a.status()['peers']['b']
                self.assertEqual(peer['refused'],excluded+1)  # The folder entry too.
                self.assertEqual(peer['pending'],0)
                # Declined is never reported as received.
                self.assertEqual(a.store.db.execute('''SELECT count(*) FROM receipts JOIN versions USING(id)
                    WHERE instr(value,'"path":"cache')>0''').fetchone()[0],0)

    def test_excluded_files_never_hold_back_healthy_files(self):
        self.check_isolation(legacy=False)

    def test_released_receiver_that_rejects_whole_offers_still_gets_healthy_files(self):
        self.check_isolation(legacy=True)

    def test_pulling_device_declines_only_its_excluded_files(self):
        for old_sender in (False,True):
            with self.subTest(old_sender=old_sender),laboratory() as lab:
                exclude(lab,'b','cache'); lab.start('a'); self.fill(lab,40,150)
                original=PeerClient.request
                def request(client,method,path,body=b'',**options):
                    result=original(client,method,path,body,**options)
                    if old_sender and path=='/v1/hello':
                        result.pop('partial_offers'); result.pop('exclusions')
                    if old_sender:
                        self.assertNotEqual(path,'/v1/refusals')
                    return result
                with patch.object(PeerClient,'request',request):
                    settle(lab,('b','a'),rounds=8)
                self.assertEqual(len(list(lab.file('b','keep').iterdir())),150)
                self.assertFalse(lab.file('b','cache').exists())
                peer=lab.engines['a'].status()['peers']['b']
                self.assertEqual((peer['pending'],peer['refused']),(41,0) if old_sender else (0,41))

    def test_removed_exclusion_delivers_declined_files_without_a_new_edit(self):
        for direction in (('a','b'),('b','a')):
            with self.subTest(direction=direction),laboratory() as lab:
                exclude(lab,'b','cache'); lab.start(direction[1]); self.fill(lab,3,3)
                settle(lab,direction)
                self.assertFalse(lab.file('b','cache').exists())
                exclude(lab,'b')
                settle(lab,direction)
                self.assertEqual(len(list(lab.file('b','cache').iterdir())),3)
                self.assertEqual(lab.engines['a'].status()['peers']['b']['refused'],0)

    def test_refusal_survives_restart_and_a_newer_edit_is_the_one_delivered(self):
        with laboratory() as lab:
            exclude(lab,'b','cache'); lab.start('b')
            lab.write('a','cache/x',b'first'); lab.scan('a'); settle(lab,('a','b'),rounds=2)
            lab.write('a','cache/x',b'second edit'); lab.scan('a')
            lab.restart('a'); lab.start('b')
            settle(lab,('a','b'),rounds=2)
            self.assertEqual(lab.engines['a'].store.pending_count('b'),0)
            exclude(lab,'b'); settle(lab,('a','b'))
            self.assertEqual(lab.file('b','cache/x').read_bytes(),b'second edit')

    def test_declined_current_content_is_never_garbage_collected(self):
        with laboratory() as lab:
            exclude(lab,'b','cache'); lab.start('b')
            lab.write('a','cache/x',b'only copy'); lab.scan('a'); settle(lab,('a','b'),rounds=2)
            digest=hashlib.sha256(b'only copy').hexdigest(); a=lab.engines['a']
            with patch('time.time',return_value=time.time()+400*86400):
                a.store.collect_garbage()
            self.assertEqual(a.store.object_path(digest).read_bytes(),b'only copy')

    def test_malformed_version_still_rejects_the_whole_offer(self):
        with laboratory() as lab:
            lab.write('a','x',b'x'); lab.scan('a')
            version=dict(lab.engines['a'].store.pending('b')[0])
            with self.assertRaises((PeerError,ValueError)):
                lab.engines['b'].offer_partial('a',[{**version,'size':version['size']+1}])
            self.assertFalse(lab.engines['b'].store.heads('shared','x'))

    def test_network_failure_is_not_recorded_as_a_refusal(self):
        with laboratory() as lab:
            lab.write('a','x',b'x'); lab.scan('a')
            self.assertTrue(lab.engines['a'].sync_once('b')['waiting'])
            self.assertEqual(lab.engines['a'].store.pending_count('b'),1)
            self.assertEqual(lab.engines['a'].store.refused_count('b'),0)


class ListenerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import tempfile
        cls.folder=tempfile.TemporaryDirectory(prefix='syncslop-tls-fixture-')
        cls.addClassCleanup(cls.folder.cleanup)
        cls.cert,cls.key=Path(cls.folder.name)/'cert.pem',Path(cls.folder.name)/'key.pem'
        subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','1','-subj','/CN=localhost',
            '-keyout',str(cls.key),'-out',str(cls.cert)],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        cls.pin=hashlib.sha256(ssl.PEM_cert_to_DER_cert(cls.cert.read_text())).hexdigest()

    def serve(self, lab, tls=True):
        if tls:
            lab.engines['b'].config['server_tls']={'cert_file':str(self.cert),'key_file':str(self.key)}
            lab.engines['a'].store.peers['b']['tls_fingerprint']=self.pin
        return lab.start('b')

    def connect(self, server):
        client=socket.create_connection(server.http.server_address,timeout=5)
        self.addCleanup(client.close)
        return client

    def close_within(self, lab, seconds):
        thread=threading.Thread(target=lab.stop,args=('b',),daemon=True); started=time.monotonic()
        thread.start(); thread.join(seconds)
        self.assertFalse(thread.is_alive(),'Listener did not close')
        return time.monotonic()-started

    def test_silent_clients_never_delay_a_real_peer_or_shutdown(self):
        context=ssl.create_default_context(); context.check_hostname=False; context.verify_mode=ssl.CERT_NONE
        for tls in (True,False):
            with self.subTest(tls=tls),laboratory() as lab:
                server=self.serve(lab,tls)
                self.connect(server)  # Never sends a byte.
                partial=self.connect(server); partial.sendall(b'\x16\x03\x01' if tls else b'POST /v1/offer HTTP/1.1\r\n')
                body=self.connect(server)
                if tls:
                    body=context.wrap_socket(body); self.addCleanup(body.close)
                body.sendall(b'POST /v1/offer HTTP/1.1\r\nHost: x\r\nContent-Length: 1000\r\n\r\nhalf')
                time.sleep(.2)
                lab.write('a','x',b'arrives'); lab.scan('a'); started=time.monotonic(); lab.sync('a','b')
                self.assertEqual(lab.file('b','x').read_bytes(),b'arrives')
                self.assertLess(time.monotonic()-started,5)
                self.close_within(lab,5)

    def test_unfinished_connection_is_dropped_at_its_total_deadline(self):
        with laboratory() as lab,patch.object(_HTTPServer,'opening_deadline',1):
            server=self.serve(lab); client=self.connect(server); started=time.monotonic()
            try:
                while time.monotonic()-started<5:
                    client.sendall(b'\x16'); time.sleep(.1)  # Trickling resets no deadline.
            except OSError:
                pass
            self.assertLess(time.monotonic()-started,4)

    def test_connection_limit_releases_its_slots(self):
        with laboratory() as lab,patch.object(_HTTPServer,'max_connections',4),patch.object(_HTTPServer,'opening_deadline',2):
            server=self.serve(lab)
            clients=[self.connect(server) for _ in range(4)]; time.sleep(.3)
            extra=self.connect(server)
            try:
                self.assertEqual(extra.recv(1),b'')
            except ConnectionError:
                pass
            for client in clients:
                client.close()
            time.sleep(.5)
            lab.write('a','x',b'arrives'); lab.scan('a'); lab.sync('a','b')
            self.assertEqual(lab.file('b','x').read_bytes(),b'arrives')

    def test_close_waits_for_a_complete_request(self):
        with laboratory() as lab:
            self.serve(lab); b=lab.engines['b']; entered,saved=threading.Event(),threading.Event(); original=b.offer_partial
            def slow(*args):
                entered.set(); time.sleep(1)
                result=original(*args); saved.set()
                return result
            b.offer_partial=slow
            lab.write('a','x',b'x'); lab.scan('a')
            worker=threading.Thread(target=lab.engines['a'].sync_once,args=('b',)); worker.start()
            self.assertTrue(entered.wait(5))
            self.assertGreater(self.close_within(lab,10),.5)
            self.assertTrue(saved.is_set())
            worker.join(20)

    def test_bad_certificate_does_not_leak_the_port(self):
        with laboratory() as lab:
            with socket.socket() as probe:
                probe.bind(('127.0.0.1',0)); port=probe.getsockname()[1]
            b=lab.engines['b']; b.config['server_tls']={'cert_file':str(self.key),'key_file':str(self.key)}
            with self.assertRaises((OSError,PeerError)):
                b.serve(port=port)
            with socket.socket() as probe:
                probe.bind(('127.0.0.1',port))


class RenameTests(unittest.TestCase):
    def test_case_only_file_and_folder_renames_reach_the_other_device(self):
        with laboratory() as lab:
            lab.write('a','readme.md',b'file'); lab.write('a','photos/one.jpg',b'image')
            lab.scan('a'); lab.start('b'); settle(lab,('a','b'),rounds=2)
            lab.file('a','readme.md').rename(lab.file('a','README.md'))
            lab.file('a','photos').rename(lab.file('a','Photos'))
            lab.scan('a')
            self.assertEqual(lab.engines['a'].progress['shared']['phase'],'idle')
            settle(lab,('a','b'))
            self.assertEqual(sorted(str(p.relative_to(lab.root/'b'/'files')) for p in (lab.root/'b'/'files').rglob('*')),
                ['Photos','Photos/one.jpg','README.md'])
            self.assertEqual(lab.file('b','Photos/one.jpg').read_bytes(),b'image')
            lab.file('b','README.md').rename(lab.file('b','ReadMe.md')); lab.scan('b')
            settle(lab,('a','b'))
            self.assertTrue(lab.file('a','ReadMe.md').exists())
            self.assertFalse(lab.file('a','README.md').exists())
            self.assertFalse(lab.engines['a'].status()['conflict_count'])

    def test_real_collision_keeps_both_files_and_the_rest_of_the_folder_syncs(self):
        with laboratory() as lab:
            lab.write('a','Note',b'one'); lab.write('a','note',b'two'); lab.write('a','other/fine',b'fine')
            with self.assertRaisesRegex(PeerError,'Case-colliding'):
                lab.scan('a')
            lab.start('b'); settle(lab,('a','b'),rounds=2)
            self.assertEqual(lab.file('b','other/fine').read_bytes(),b'fine')
            self.assertEqual((lab.file('a','Note').read_bytes(),lab.file('a','note').read_bytes()),(b'one',b'two'))
            self.assertEqual(tombstones(lab,'a'),0)
            lab.file('a','note').rename(lab.file('a','second')); lab.scan('a')
            self.assertEqual(lab.engines['a'].progress['shared']['phase'],'idle')
            self.assertNotIn('scan:shared',lab.engines['a'].status()['local_errors'])
            settle(lab,('a','b'),rounds=3)
            self.assertEqual(lab.file('b','second').read_bytes(),b'two')

    def test_devices_that_create_both_spellings_keep_both(self):
        with laboratory() as lab:
            lab.write('a','Plan',b'from a'); lab.write('b','plan',b'from b'); lab.write('a','fine',b'fine')
            lab.scan('a'); lab.scan('b'); lab.start('b'); settle(lab,('a','b'),rounds=3)
            self.assertEqual(lab.file('a','Plan').read_bytes(),b'from a')
            self.assertEqual(lab.file('b','plan').read_bytes(),b'from b')
            self.assertEqual(lab.file('b','fine').read_bytes(),b'fine')
            b=lab.engines['b']
            self.assertIn('Plan',b.status()['local_errors']['apply'])
            self.assertEqual(b.store.object_path(hashlib.sha256(b'from a').hexdigest()).read_bytes(),b'from a')

    def test_folder_rename_stays_under_the_deletion_guard(self):
        with laboratory() as lab:
            for index in range(20):
                lab.write('a',f'work/{index}',str(index).encode())
            lab.scan('a'); lab.start('b'); settle(lab,('a','b'),rounds=2)
            b=lab.engines['b']; b.config['deletion_guard']={'max_count':5,'max_fraction':.1}
            lab.file('a','work').rename(lab.file('a','Work')); lab.scan('a'); settle(lab,('a','b'),rounds=3)
            self.assertEqual(len(list(lab.file('b','work').iterdir())),20)
            held=b.status()['held_deletions']
            self.assertEqual(len(held),1)
            b.approve_deletions(held[0]['id']); settle(lab,('a','b'),rounds=3)
            self.assertEqual(len(list(lab.file('b','Work').iterdir())),20)
            self.assertFalse(lab.file('b','work').exists())

    @unittest.skipUnless(sys.platform=='linux','Uses a private Linux mount')
    def test_renames_on_storage_that_ignores_case(self):
        with laboratory() as lab:
            mount=lab.root/'mount'; mount.mkdir()
            script=(f'mount -t tmpfs -o casefold,size=64m tmpfs "{mount}" && mkdir "{mount}/d" && chattr +F "{mount}/d" '
                f'|| exit 77; exec "{sys.executable}" -m tests.test_peer_reliability casefold "{mount}/d"')
            result=subprocess.run(['unshare','-Urm','sh','-c',script],capture_output=True,text=True,timeout=90,
                cwd=Path(__file__).resolve().parents[1])
        if result.returncode==77 or 'unshare' in result.stderr and 'Traceback' not in result.stderr:
            self.skipTest('This system cannot create case-insensitive test storage')
        self.assertEqual(result.returncode,0,result.stderr[-3000:])


class ScanIsolationTests(unittest.TestCase):
    NAMES=('Meeting 12:30.txt','trailing.','bad\udcff.txt')

    def test_links_and_nonportable_names_do_not_stop_a_folder(self):
        with laboratory() as lab:
            lab.write('a','gone',b'gone'); lab.write('a','sub/keep',b'keep')
            lab.scan('a'); lab.start('b'); settle(lab,('a','b'),rounds=2)
            lab.file('a','gone').unlink()
            lab.file('a','link').symlink_to('/nonexistent'); lab.file('a','sub/folder-link').symlink_to(lab.root)
            for name in self.NAMES:
                lab.write('a',name,b'local only'); lab.write('a','sub/'+name,b'local only')
            lab.file('a','dir:name').mkdir(); lab.write('a','dir:name/child',b'local only')
            lab.write('a','new',b'new')
            lab.scan('a'); settle(lab,('a','b'),rounds=2)
            self.assertFalse(lab.file('b','gone').exists())  # An offline deletion still arrives.
            self.assertEqual(lab.file('b','new').read_bytes(),b'new')
            self.assertEqual(sorted(p.name for p in (lab.root/'b'/'files').rglob('*')),['keep','new','sub'])
            status=lab.engines['a'].status(); progress=status['progress']['shared']
            self.assertEqual(progress['phase'],'idle')
            self.assertEqual(progress['skipped_links']['count'],2)
            self.assertEqual(progress['blocked_count'],7)
            self.assertIn('scan:shared',status['local_errors'])
            import json
            json.dumps(status,ensure_ascii=False).encode()  # Every shown name is printable.
            for name in self.NAMES:
                self.assertEqual(lab.file('a',name).read_bytes(),b'local only')
                lab.file('a',name).unlink(); lab.file('a','sub/'+name).unlink()
            lab.file('a','dir:name').rename(lab.file('a','dir name')); lab.scan('a')
            self.assertNotIn('scan:shared',lab.engines['a'].status()['local_errors'])
            settle(lab,('a','b'),rounds=2)
            self.assertEqual(lab.file('b','dir name/child').read_bytes(),b'local only')

    def test_synced_paths_replaced_by_links_are_never_reported_deleted(self):
        with laboratory() as lab:
            lab.write('a','file',b'file'); lab.write('a','folder/child',b'child')
            lab.scan('a'); lab.start('b'); settle(lab,('a','b'),rounds=2)
            lab.file('a','file').unlink(); lab.file('a','file').symlink_to('/nonexistent')
            lab.file('a','folder').rename(lab.root/'moved'); lab.file('a','folder').symlink_to(lab.root/'moved')
            for scan in (lambda:lab.scan('a'),lambda:lab.engines['a'].scan_once('shared',['folder/child','file'])):
                scan(); settle(lab,('a','b'),rounds=2)
                self.assertEqual(tombstones(lab,'a'),0)
                self.assertEqual(lab.file('b','file').read_bytes(),b'file')
                self.assertEqual(lab.file('b','folder/child').read_bytes(),b'child')
                self.assertIn('scan:shared',lab.engines['a'].status()['local_errors'])

    @unittest.skipIf(os.name=='nt' or not hasattr(os,'geteuid') or os.geteuid()==0,'Requires POSIX permissions')
    def test_unreadable_folder_never_becomes_deletions_and_recovers(self):
        with laboratory() as lab:
            lab.write('a','locked/child',b'child'); lab.write('a','gone',b'gone')
            lab.scan('a'); lab.start('b'); settle(lab,('a','b'),rounds=2)
            locked=lab.file('a','locked'); locked.chmod(0)
            try:
                lab.file('a','gone').unlink(); lab.write('a','new',b'new')
                with self.assertRaises(PermissionError):
                    lab.scan('a')
                settle(lab,('a','b'),rounds=2)
                self.assertEqual(lab.file('b','locked/child').read_bytes(),b'child')
                self.assertFalse(lab.file('b','gone').exists())
                self.assertEqual(lab.file('b','new').read_bytes(),b'new')
                a=lab.engines['a']
                self.assertEqual(a.progress['shared']['phase'],'blocked')
                self.assertFalse(a.scan_needed())  # The app waits instead of spinning.
                with patch('time.time',return_value=time.time()+1000):
                    self.assertTrue(a.scan_needed())
                a.retry_scans(); self.assertTrue(a.scan_needed())
            finally:
                locked.chmod(0o700)
            a.scan_once(due_only=True)
            self.assertEqual(a.progress['shared']['phase'],'idle')
            self.assertEqual(installed(lab,'a','locked/child'),'file')

    def test_file_changing_during_capture_is_retried_while_others_continue(self):
        with laboratory() as lab:
            lab.write('a','busy',b'busy'); lab.write('a','fine',b'fine')
            a=lab.engines['a']; original=a._observe
            def observe(collection,relative,item=None):
                if relative=='busy':
                    raise PeerError('File changed during capture')
                return original(collection,relative,item)
            with patch.object(a,'_observe',observe):
                lab.scan('a')
            self.assertIsNone(installed(lab,'a','busy'))
            self.assertEqual(installed(lab,'a','fine'),'file')
            with patch('time.time',return_value=time.time()+100):
                a.process_events()
            self.assertEqual(installed(lab,'a','busy'),'file')

    def test_watched_changes_with_unusual_names_do_not_lose_the_event_batch(self):
        with laboratory() as lab:
            lab.write('a','sub/first',b'first'); lab.scan('a'); a=lab.engines['a']
            if a.start_watching() is None:
                self.skipTest('No native watcher')
            for name in self.NAMES:
                lab.write('a','sub/'+name,b'local only')
            lab.file('a','sub/link').symlink_to('/nonexistent'); lab.write('a','sub/good',b'good')
            deadline=time.monotonic()+15
            while installed(lab,'a','sub/good')!='file' and time.monotonic()<deadline:
                a.process_events(timeout=.1)
            self.assertEqual(installed(lab,'a','sub/good'),'file')
            self.assertEqual(tombstones(lab,'a'),0)

    def test_one_unusable_target_does_not_stop_other_incoming_changes(self):
        with laboratory() as lab:
            lab.write('a','target',b'one'); lab.write('a','other',b'one')
            lab.scan('a'); lab.start('b'); settle(lab,('a','b'),rounds=2)
            lab.file('b','target').unlink(); lab.file('b','target').symlink_to('/nonexistent')
            lab.file('a','target').unlink(); lab.write('a','other',b'changed'); lab.scan('a')
            settle(lab,('a','b'),rounds=2)
            self.assertEqual(lab.file('b','other').read_bytes(),b'changed')
            self.assertTrue(lab.file('b','target').is_symlink())
            self.assertTrue(lab.engines['b'].status()['pending_apply'])


def casefold_proof(storage):
    """Runs inside a private mount where Foo and foo are the same entry."""
    storage=Path(storage)
    with laboratory() as lab:
        root=storage/'files'; root.mkdir()
        (root/'Probe').touch(); assert (root/'pROBE').exists(); (root/'Probe').unlink()
        lab.engines['b'].close()
        private=lab.root/'b-private'; private.mkdir(); key=private/'a.key'; key.write_bytes(lab.key); key.chmod(0o600)
        lab.configs['b']={**lab.configs['b'],'private_dir':str(private),'collections':[{'id':'shared','root':str(root)}],
            'peers':[{**lab.configs['b']['peers'][0],'key_file':str(key)}]}
        lab.engines['b']=PeerEngine(lab.configs['b'])
        def names():
            return sorted(str(path.relative_to(root)) for path in root.rglob('*'))
        lab.write('a','readme.md',b'file'); lab.write('a','photos/one.jpg',b'image')
        lab.scan('a'); lab.start('b'); settle(lab,('a','b'),rounds=2)
        assert names()==['photos','photos/one.jpg','readme.md'],names()
        # A rename made elsewhere must not let the old name's deletion remove it.
        lab.file('a','readme.md').rename(lab.file('a','README.md'))
        lab.file('a','photos').rename(lab.file('a','Photos')); lab.scan('a'); settle(lab,('a','b'))
        assert names()==['Photos','Photos/one.jpg','README.md'],names()
        assert (root/'Photos/one.jpg').read_bytes()==b'image' and (root/'README.md').read_bytes()==b'file'
        # A rename made here must reach the other device.
        # Linux ignores a direct case-only rename here, so go through another name.
        for before,after in (('README.md','ReadMe.md'),('Photos','photoS')):
            os.rename(root/before,root/'step'); os.rename(root/'step',root/after)
        lab.engines['b'].scan_complete('shared'); settle(lab,('a','b'))
        other=lab.root/'a'/'files'
        found=sorted(str(path.relative_to(other)) for path in other.rglob('*'))
        assert found==['ReadMe.md','photoS','photoS/one.jpg'],found
        assert names()==found,names()
        assert (other/'photoS/one.jpg').read_bytes()==b'image' and (root/'ReadMe.md').read_bytes()==b'file'
        # Two real files elsewhere: this device keeps the one it can hold.
        lab.write('a','readme.md',b'second')
        try:
            lab.scan('a')
        except PeerError:
            pass
        settle(lab,('a','b'),rounds=2)
        assert (root/'ReadMe.md').read_bytes()==b'file' and names()==found,names()
        for engine in lab.engines.values():
            engine.scan_needed()


if __name__=='__main__':
    if sys.argv[1:2]==['casefold']:
        casefold_proof(sys.argv[2])
    else:
        unittest.main()
