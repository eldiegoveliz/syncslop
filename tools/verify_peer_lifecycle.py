#!/usr/bin/env python3
"""Rerunnable real-directory, real-network durable peer lifecycle verification."""
import argparse
from contextlib import closing, contextmanager
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from peer_engine import PeerEngine
from peer_store import CHUNK_BYTES, PeerError


class Lab:
    """Only generated, isolated fixtures; never inspects installed credentials."""
    def __init__(self, root, devices=('a','b'), *, relay=(), budget=None):
        self.root = Path(root)
        self.devices,self.engines,self.servers,self.configs = devices,{},{},{}
        self.key = hashlib.sha256(b'generated-lifecycle-fixture-key').digest()
        for device in devices:
            base = self.root/device
            private = base/'private'
            private.mkdir(parents=True)
            peers = []
            for other in devices:
                if other == device:
                    continue
                key_file = private/(other+'.key')
                key_file.write_bytes(self.key)
                key_file.chmod(0o600)
                # Exercise the runtime's normal request deadline. A one-second
                # fixture override can expire during durable Windows file I/O.
                peers.append({'id':other,'url':'http://127.0.0.1:1','key_file':str(key_file)})
            collection_root = base/'files'
            collection_root.mkdir()
            config = {'version':1,'device_id':device,'private_dir':str(private),'syncslop_root':str(base/'Syncslop'),
                'collections':[{'id':'shared','root':str(collection_root)}],
                'peers':peers,'mode':'relay' if device in relay else 'device',
                'deletion_guard':{'max_count':100,'max_fraction':1.0}}
            if device in relay:
                config['collections'] = [{'id':'shared'}]
            if budget is not None:
                config['storage_budget_bytes'] = budget
            self.configs[device] = config
            self.engines[device] = PeerEngine(config)

    def file(self, device, path):
        return self.root/device/'files'/path

    def write(self, device, path, content):
        target = self.file(device,path)
        target.parent.mkdir(parents=True,exist_ok=True)
        target.write_bytes(content)
        return target

    def start(self, device):
        if device in self.servers:
            self.servers[device].close()
        self.servers[device] = self.engines[device].serve()
        url = self.servers[device].url
        for other,engine in self.engines.items():
            if other != device:
                engine.store.peers[device]['url'] = url
                for peer in self.configs[other]['peers']:
                    if peer['id'] == device:
                        peer['url'] = url
        return self.servers[device]

    def stop(self, device):
        if device in self.servers:
            self.servers.pop(device).close()

    def restart(self, device, *, fault_hook=None):
        self.stop(device)
        self.engines[device].close()
        self.engines[device] = PeerEngine(self.configs[device],fault_hook=fault_hook)
        return self.engines[device]

    def scan(self, device):
        return self.engines[device].scan_complete(max_entries=4)

    def sync(self, source, target, rounds=8):
        result = None
        for _ in range(rounds):
            result = self.engines[source].sync_once(target)
            assert not result.get('error'),result
            if not result['waiting']:
                break
        return result

    def close(self):
        for server in self.servers.values():
            server.close()
        for engine in self.engines.values():
            engine.close()


@contextmanager
def laboratory(*args, **kwargs):
    with tempfile.TemporaryDirectory(prefix='syncslop-peer-fixture-') as root:
        lab = Lab(root,*args,**kwargs)
        try:
            yield lab
        finally:
            lab.close()


def verify_expiry_window(engine, record, historical_bytes, preserved_bytes):
    historical_digest = hashlib.sha256(historical_bytes).hexdigest()
    preserved_digest = hashlib.sha256(preserved_bytes).hexdigest()
    assert engine.store.object_valid(historical_digest,len(historical_bytes))
    before_expiry = engine.purge_trash(now=record['expires_at']-1)
    assert not before_expiry['purged']
    assert record['id'] in {r['id'] for r in engine.store.trash_records()}
    assert (engine.store.trash/record['payload']).read_bytes() == preserved_bytes
    assert engine.store.object_valid(preserved_digest,len(preserved_bytes))
    purge = engine.purge_trash(now=record['expires_at']+1)
    assert record['id'] in purge['purged']
    # Older history can expire during the first call, before this trash entry.
    collected = before_expiry['garbage_collection']['collected'] + purge['garbage_collection']['collected']
    assert historical_digest in collected
    assert not engine.store.object_path(historical_digest).exists()
    assert engine.store.object_valid(preserved_digest,len(preserved_bytes))
    return before_expiry,purge


def verify_separate_expiry_times(root):
    lab = Lab(root)
    historical_bytes,preserved_bytes = b'earlier retired history',b'later active head'
    try:
        lab.write('a','note',historical_bytes); lab.scan('a'); lab.start('b'); lab.sync('a','b')
        lab.write('a','note',preserved_bytes); lab.scan('a'); lab.sync('a','b')
        engine = lab.engines['a']
        historical_digest = hashlib.sha256(historical_bytes).hexdigest()
        retired_at = engine.store.db.execute('SELECT retired_at FROM object_catalog WHERE digest=?',
            (historical_digest,)).fetchone()[0]
        # The retention API gives this generated trash its own later timestamp;
        # filesystem I/O speed and the global clock cannot collapse the gap.
        record_id = engine.store.retain(engine.store.heads('shared','note')[0],
            'fixture-later-retention',now=retired_at+2)
        record = next(r for r in engine.store.trash_records() if r['id']==record_id)
        before_expiry,purge = verify_expiry_window(engine,record,historical_bytes,preserved_bytes)
        assert historical_digest in before_expiry['garbage_collection']['collected']
        assert historical_digest not in purge['garbage_collection']['collected']
        assert lab.file('a','note').read_bytes() == lab.file('b','note').read_bytes() == preserved_bytes
        return {'history_retired_at':retired_at,'trash_deleted_at':record['deleted_at'],
            'history_collected_before_trash_expiry':True,'active_head_preserved':True}
    finally:
        lab.close()


def lifecycle(root):
    lab = Lab(root)
    cases = []
    try:
        for action in ('edit','delete'):
            cold=Lab(Path(root)/('cold-start-'+action))
            try:
                cold.write('a','note',b'previous remote bytes'); cold.scan('a')
                if action=='edit': cold.write('a','note',b'incoming edit')
                else: cold.file('a','note').unlink()
                cold.scan('a'); cold.write('b','note',b'not yet inventoried local bytes')
                cold.write('b','other',b'bounded discovery'); cold.start('b')
                receiver=cold.engines['b']; receiver.scan_once(paths=['other'],max_entries=1)
                assert receiver.store.installed('shared','note') is None
                cold.sync('a','b')
                assert cold.file('b','note').read_bytes()==b'not yet inventoried local bytes'
                assert receiver.status()['conflict_count']==1
                cases.append('cold partial inventory preserves unknown local bytes against network '+action)
            finally:
                cold.close()
        disk=Lab(Path(root)/'storage-return')
        try:
            disk.write('a','known',b'known on original disk'); disk.scan('a'); disk.engines['a'].close()
            storage=disk.root/'a'/'Syncslop'; saved=storage.with_name('disconnected-storage'); storage.rename(saved)
            try:
                PeerEngine(disk.configs['a'])
            except PeerError as error:
                assert 'storage root is unavailable' in str(error)
            else:
                raise AssertionError('Missing retained storage must fail closed')
            assert not storage.exists()
            saved.rename(storage); disk.engines['a']=PeerEngine(disk.configs['a'])
            assert disk.engines['a'].store.heads('shared','known')
            cases.append('missing storage is never recreated and original disk returns without a leaked lease')
            if os.name == 'posix':
                engine = disk.engines['a']
                device_id = engine.device_id
                engine.close()
                database = Path(disk.configs['a']['private_dir']) / 'peer.sqlite3'
                with closing(sqlite3.connect(database)) as db, db:
                    read_bindings = "SELECT key,value FROM metadata WHERE key IN ('storage_root','collection_root:shared')"
                    bindings = dict(db.execute(read_bindings))
                    for key, raw in bindings.items():
                        old = json.loads(raw)
                        for identity in [old['identity'], *old.get('folders', {}).values()]:
                            identity[0] ^= 1
                        db.execute('UPDATE metadata SET value=? WHERE key=?', (json.dumps(old), key))
                try:
                    PeerEngine(disk.configs['a'])
                except PeerError as error:
                    assert 'storage root was replaced' in str(error)
                else:
                    raise AssertionError('Desktop mounts must keep their exact device number')
                with patch.object(sys, 'prefix', '/data/data/com.termux/files/usr'), patch.object(Path, 'home', return_value=storage.parent):
                    objects = storage / 'bridge/objects'
                    original = objects.with_name('retained-objects')
                    objects.rename(original)
                    objects.mkdir()
                    try:
                        PeerEngine(disk.configs['a'])
                    except PeerError as error:
                        assert 'storage folder was replaced' in str(error)
                    else:
                        raise AssertionError('Termux must reject a replaced retained folder after renumbering')
                    objects.rmdir()
                    original.rename(objects)
                    collection = disk.file('a', 'known').parent
                    original = collection.with_name('original-files')
                    collection.rename(original)
                    collection.mkdir()
                    try:
                        PeerEngine(disk.configs['a'])
                    except PeerError as error:
                        assert 'collection root was replaced' in str(error)
                    else:
                        raise AssertionError('Termux must reject a replaced collection after renumbering')
                    collection.rmdir()
                    original.rename(collection)
                    # The storage root was already accepted before the collection
                    # failed, just as after a partial v22 upgrade.
                    disk.engines['a'] = PeerEngine(disk.configs['a'])
                    assert disk.engines['a'].device_id == device_id
                    assert disk.engines['a'].store.heads('shared', 'known')
                    assert set(disk.engines['a'].store.peers) == {'b'}
                    assert disk.file('a', 'known').read_bytes() == b'known on original disk'
                with closing(sqlite3.connect(database)) as db:
                    assert dict(db.execute(read_bindings)) == bindings
                cases.append('Termux mount renumbering preserves journal and pairing and rejects replaced storage and collections')
        finally:
            disk.close()
        a,b = lab.engines['a'],lab.engines['b']
        lab.write('a','nested/original.txt',b'original')
        lab.write('b','first-merge.txt',b'preserve initial peer folder')
        lab.scan('a')
        lab.scan('b')
        lab.start('b')
        lab.sync('a','b')
        assert lab.file('a','first-merge.txt').read_bytes() == b'preserve initial peer folder'
        assert lab.file('b','nested/original.txt').read_bytes() == b'original'
        cases.append('first merge and nested bytes over loopback HTTP')
        lab.stop('b')
        for index in range(3):
            lab.write('a','offline.txt',f'offline revision {index}'.encode())
            lab.scan('a')
            assert a.sync_once('b')['waiting']
            a = lab.restart('a')
            b = lab.restart('b')
            assert a.status()['peers']['b']['pending'] > 0
            assert not lab.file('b','offline.txt').exists()
        lab.start('b')
        lab.sync('a','b')
        assert lab.file('b','offline.txt').read_bytes() == b'offline revision 2'
        cases.append('three alternating availability cycles retain pending across restarts')
        lab.write('a','nested/original.txt',b'left concurrent edit')
        lab.write('b','nested/original.txt',b'right concurrent edit')
        lab.scan('a')
        lab.scan('b')
        lab.sync('a','b')
        assert a.status()['conflicts'] and b.status()['conflicts']
        assert lab.file('a','nested/original.txt').read_bytes() == b'left concurrent edit'
        assert lab.file('b','nested/original.txt').read_bytes() == b'right concurrent edit'
        chosen = next(v for v in a.store.heads('shared','nested/original.txt') if v['digest']==hashlib.sha256(b'left concurrent edit').hexdigest())
        a.resolve_conflict('shared','nested/original.txt',chosen['id'])
        lab.sync('a','b')
        assert not a.status()['conflicts'] and not b.status()['conflicts']
        cases.append('concurrent edit preservation and explicit causal resolution')
        lab.file('a','nested/original.txt').unlink()
        lab.scan('a')
        lab.write('b','nested/original.txt',b'edit against deletion')
        lab.scan('b')
        lab.sync('a','b')
        assert a.status()['conflicts'] and b.status()['conflicts']
        a.resolve_conflict('shared','nested/original.txt',deleted=True)
        lab.sync('a','b')
        assert not lab.file('a','nested/original.txt').exists()
        assert not lab.file('b','nested/original.txt').exists()
        versions = [json.loads(row[0]) for row in a.store.db.execute("SELECT value FROM versions WHERE path='nested/original.txt'")]
        stale = next(v for v in versions if v['digest']==hashlib.sha256(b'original').hexdigest())
        a.offer('b',[stale])
        a.accept('b',[stale['id']])
        a.apply_pending()
        assert not lab.file('a','nested/original.txt').exists()
        cases.append('delete versus edit, explicit delete, duplicate stale delivery cannot resurrect')
        record = next(r for r in a.status()['trash'] if r['path']=='nested/original.txt')
        a.restore_trash(record['id'],target='restored/note.txt')
        assert lab.file('a','restored/note.txt').read_bytes() == b'left concurrent edit'
        lab.sync('a','b')
        assert lab.file('b','restored/note.txt').read_bytes() == b'left concurrent edit'
        verify_expiry_window(a,record,b'original',b'left concurrent edit')
        assert lab.file('a','restored/note.txt').read_bytes() == b'left concurrent edit'
        cases.append('visible trash, restore, 30-day expiry, and causal-safe immutable history GC')
        history_expiry = verify_separate_expiry_times(Path(root)/'separate-expiry-times')
        cases.append('earlier retired history is collected before later trash expires without collecting the active head')
        payload = os.urandom(CHUNK_BYTES*2+123)
        lab.write('a','wifi-interruption.bin',payload)
        lab.scan('a')
        fired = [False]
        def interrupted(boundary):
            if boundary=='transfer_chunk_sent' and not fired[0]:
                fired[0] = True
                raise OSError('generated link interruption')
        a.store.fault_hook = interrupted
        assert a.sync_once('b')['waiting']
        staged = list(b.store.staging.glob('*.part'))
        assert staged and staged[0].stat().st_size == CHUNK_BYTES
        a.store.fault_hook = None
        b = lab.restart('b')
        lab.start('b')
        lab.sync('a','b')
        assert lab.file('b','wifi-interruption.bin').read_bytes()==payload
        cases.append('interrupted streamed transfer resumes persisted checkpoint after peer restart')
        return {'passed':cases,'count':len(cases),'artifacts':str(root),'history_expiry':history_expiry}
    finally:
        lab.close()


CRASH_CHILD = '''
import json, os, sys, threading
from peer_engine import PeerEngine
config=json.loads(open(sys.argv[1]).read())
def crash(boundary):
    if boundary==sys.argv[2]:
        os._exit(79)
engine=PeerEngine(config,fault_hook=crash)
server=engine.serve()
print(server.url,flush=True)
threading.Event().wait()
'''


def verify_crash_boundary(root, boundary):
    lab = Lab(root)
    process = None
    try:
        payload = b'kill-safe content\x00' * 10000
        lab.write('a','nested/crash.bin',payload)
        lab.scan('a')
        lab.engines['b'].close()
        config_file = lab.root/'b'/'private'/'fixture-config.json'
        config_file.write_bytes(json.dumps(lab.configs['b']).encode())
        config_file.chmod(0o600)
        process = subprocess.Popen([sys.executable,'-u','-c',CRASH_CHILD,str(config_file),boundary],
            cwd=Path(__file__).resolve().parents[1],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        url = process.stdout.readline().strip()
        if not url:
            raise AssertionError(process.stderr.read())
        lab.engines['a'].store.peers['b']['url']=url
        result = lab.engines['a'].sync_once('b')
        assert result['waiting'],(boundary,result)
        assert process.wait(timeout=20)==79,(boundary,process.stderr.read())
        lab.engines['b'] = PeerEngine(lab.configs['b'])
        lab.start('b')
        lab.sync('a','b')
        assert lab.file('b','nested/crash.bin').read_bytes()==payload,boundary
        assert not lab.engines['a'].status()['peers']['b']['pending'],boundary
        assert not lab.engines['b'].status()['conflicts'],boundary
        return {'boundary':boundary,'exit_code':79,'recovered_bytes':len(payload)}
    finally:
        if process and process.poll() is None:
            process.kill()
            process.wait(timeout=20)
        if process:
            process.stdout.close()
            process.stderr.close()
        lab.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--artifacts',type=Path)
    parser.add_argument('--skip-crashes',action='store_true')
    args = parser.parse_args()
    if args.artifacts:
        args.artifacts.mkdir(parents=True,exist_ok=True)
        root = Path(tempfile.mkdtemp(prefix='run-',dir=args.artifacts))
        report=lifecycle(root/'lifecycle')
        if not args.skip_crashes:
            report['crashes']=[verify_crash_boundary(root/('crash-'+boundary),boundary) for boundary in
                ('offer_committed','chunk_committed','object_committed','receipt_committed',
                 'apply_intent_committed','apply_staged','after_replace','apply_committed')]
        print(json.dumps(report,indent=2))
    else:
        with tempfile.TemporaryDirectory(prefix='syncslop-peer-lifecycle-') as root:
            report=lifecycle(Path(root)/'lifecycle')
            if not args.skip_crashes:
                report['crashes']=[verify_crash_boundary(Path(root)/('crash-'+boundary),boundary) for boundary in
                    ('offer_committed','chunk_committed','object_committed','receipt_committed',
                     'apply_intent_committed','apply_staged','after_replace','apply_committed')]
            print(json.dumps(report,indent=2))


if __name__=='__main__':
    main()
