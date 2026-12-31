"""Device-owned causal folder synchronization, independent of a central server.

Public integration API: PeerEngine(config), scan_once, sync_once,
apply_pending, status, serve, restore_trash, purge_trash, resolve_conflict.
No worker claims synchronization while its sole source or peer is unavailable.
"""
import fnmatch
import hashlib
import json
import os
from peer_platform import StaleFile, stat_path, stat_read
from pathlib import Path
import re
import shutil
import stat
import threading
import time
import uuid
from collections import deque

from peer_store import (CHUNK_BYTES, GIT_PATH_SQL, CaseCollision, MAX_VERSIONS, PeerCapacityError, PeerError, PeerStore, VaultEngineMixin, canonical,
                        digest_file, ensure_directory, identifier,
                        is_git_path, relative_path, stat_key)


def _platform_default():
    try:
        import peer_platform
        return peer_platform
    except ModuleNotFoundError as error:
        if error.name != 'peer_platform':
            raise
        return None


class _ScanIssue:
    """One item a scan must leave alone, with the reason to show for it."""
    def __init__(self, kind, error):
        self.kind,self.error=kind,error


def _linked(item):
    return stat.S_ISLNK(item.st_mode) or bool(getattr(item,'st_file_attributes',0)&0x400)


def _entry_linked(entry):
    # Directory listings already carry this; avoid another lookup per file.
    return entry.is_symlink() or os.name=='nt' and _linked(entry.stat(follow_symlinks=False))


def _printable(path):
    return path.encode('utf-8','backslashreplace').decode()


def _name_error(error):
    return str(error) if isinstance(error,PeerError) else 'File name is not valid Unicode text'


def _within(path, prefixes):
    """Whether path or one of its parents, up to the root '', is in prefixes."""
    while path:
        if path in prefixes:
            return True
        path=path.rpartition('/')[0]
    return '' in prefixes


class _CollectionCancellation:
    def __init__(self, engine, collection):
        self.engine,self.collection=engine,collection

    def is_set(self):
        return self.engine._cancel.is_set() or self.engine.paused[self.collection]


class PeerEngine(VaultEngineMixin):
    def __init__(self, config, *, platform=None, fault_hook=None):
        self.store=None
        try:
            self._initialize(config,platform=platform,fault_hook=fault_hook)
        except BaseException:
            if self.store:
                self.store.close()
            raise

    def _initialize(self, config, *, platform=None, fault_hook=None):
        if config.get('version',1) not in (1,2) or config.get('mode','device') not in ('device','relay'):
            raise PeerError('Unsupported peer configuration')
        self.config = dict(config)
        self.mode = config.get('mode','device')
        self.platform = platform if platform is not None else _platform_default()
        self.store = PeerStore(config,platform=self.platform,fault_hook=fault_hook)
        self.device_id = self.store.device_id
        self.payload_stats = {direction: {'bytes': 0, 'seconds': 0.0, 'last': 0}
                              for direction in ('sent', 'received')}
        self.lock = self.store.mutex
        # Local observations and filesystem publication must stay ordered even
        # when slow I/O releases the metadata mutex for HTTP and controls.
        self._filesystem_lock = threading.RLock()
        self.collections = {}
        self.progress = {}
        self._scans = {}
        self._scan_cursor=0
        self._issues = {}
        self._issue_scans = {}
        self._deferred = {}
        self._watcher = None
        self._errors = {}
        self._local_errors = {}
        self._retry = {}
        self._capabilities={}
        self._contacts=set()
        self._servers = []
        self._closed = False
        self.paused = {}
        self._cancel=threading.Event()
        self.stop_event=self._cancel
        self.store.cancellation=self._cancel
        self.store.db.execute('''CREATE TABLE IF NOT EXISTS apply_intents(id TEXT PRIMARY KEY,
            collection TEXT NOT NULL,path TEXT NOT NULL,value TEXT NOT NULL)''')
        self.store.db.executescript('''CREATE TABLE IF NOT EXISTS held_deletions(id TEXT PRIMARY KEY,
            value TEXT NOT NULL,status TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS deletion_approvals(id TEXT PRIMARY KEY,value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS dirty_paths(collection TEXT,path TEXT,epoch INTEGER,
                PRIMARY KEY(collection,path));
            CREATE TABLE IF NOT EXISTS archive_scan_retries(collection TEXT,path TEXT,error TEXT,
                attempts INTEGER NOT NULL,ready_at REAL NOT NULL,inventory INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(collection,path));
            CREATE TABLE IF NOT EXISTS path_names(collection TEXT,folded TEXT,path TEXT,
                PRIMARY KEY(collection,folded));
            CREATE TABLE IF NOT EXISTS vault_discovery(collection TEXT,path TEXT,value TEXT NOT NULL,
                state TEXT NOT NULL DEFAULT 'pending',error TEXT,attempts INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(collection,path));
            CREATE TABLE IF NOT EXISTS held_versions(id TEXT PRIMARY KEY,batch TEXT,collection TEXT,path TEXT);
            -- Keep the review requirement even when one sibling invalidates a batch.
            CREATE TABLE IF NOT EXISTS review_required(id TEXT PRIMARY KEY);
            CREATE TRIGGER IF NOT EXISTS remember_review AFTER INSERT ON held_versions BEGIN
                INSERT OR IGNORE INTO review_required VALUES(NEW.id);
            END;
            CREATE TRIGGER IF NOT EXISTS retire_review AFTER DELETE ON heads BEGIN
                DELETE FROM review_required WHERE id=OLD.id;
            END;
            INSERT OR IGNORE INTO review_required SELECT id FROM held_versions;
            CREATE INDEX IF NOT EXISTS held_deletion_status ON held_deletions(status);
            CREATE INDEX IF NOT EXISTS held_version_paths ON held_versions(collection,path);
            CREATE INDEX IF NOT EXISTS held_version_batches ON held_versions(batch);
            CREATE TRIGGER IF NOT EXISTS obsolete_held_removed AFTER DELETE ON heads BEGIN
                UPDATE held_deletions SET status='obsolete' WHERE id IN
                    (SELECT batch FROM held_versions WHERE id=OLD.id);
                DELETE FROM held_versions WHERE batch IN
                    (SELECT id FROM held_deletions WHERE status='obsolete');
            END;
            CREATE TRIGGER IF NOT EXISTS obsolete_held_added AFTER INSERT ON heads BEGIN
                UPDATE held_deletions SET status='obsolete' WHERE id IN
                    (SELECT batch FROM held_versions WHERE collection=NEW.collection
                     AND path=NEW.path AND id!=NEW.id);
                DELETE FROM held_versions WHERE batch IN
                    (SELECT id FROM held_deletions WHERE status='obsolete');
            END;''')
        if 'inventory' not in {row[1] for row in self.store.db.execute('PRAGMA table_info(archive_scan_retries)')}:
            self.store.db.execute('ALTER TABLE archive_scan_retries ADD COLUMN inventory INTEGER NOT NULL DEFAULT 0')
        # Upgrade existing held batches once; idle apply loops use the index and
        # never revisit payloads merely because approval has not arrived.
        with self.store.db:
            for batch,raw in self.store.db.execute('''SELECT id,value FROM held_deletions
                    WHERE status='held' AND NOT EXISTS
                    (SELECT 1 FROM held_versions WHERE batch=held_deletions.id)''').fetchall():
                for deletion in json.loads(raw)['deletions']:
                    for identity in deletion['ids']:
                        self.store.db.execute('INSERT OR IGNORE INTO held_versions VALUES(?,?,?,?)',
                            (identity,batch,deletion['collection'],deletion['path']))
            # A review from an older release may include Git metadata, which can
            # no longer be checked or deleted. The other deletions keep their
            # review requirement and form a new batch.
            for batch, in self.store.db.execute("SELECT DISTINCT batch FROM held_versions WHERE "+GIT_PATH_SQL).fetchall():
                self.store.db.execute("UPDATE held_deletions SET status='obsolete' WHERE id=?",(batch,))
                self.store.db.execute('DELETE FROM held_versions WHERE batch=?',(batch,))
        bindings,rebinds=[],[]
        if len(config.get('collections',[]))>64:
            raise PeerError('A device supports at most 64 collections')
        for value in config.get('collections',[]):
            collection = identifier(value['id'],'collection ID')
            if collection in self.collections:
                raise PeerError('Duplicate collection ID')
            collection_mode=value.get('mode','sync')
            sender_bridge=value.get('sender_bridge',True)
            if collection_mode not in ('sync','vault'):
                raise PeerError('Collection mode must be sync or vault')
            if type(sender_bridge) is not bool or collection_mode=='sync' and not sender_bridge:
                raise PeerError('Only vault collections may disable the sender bridge')
            root = None if self.mode == 'relay' and not value.get('root') else Path(os.path.abspath(value['root']))
            binding_key='collection_root:'+collection
            row=self.store.db.execute('SELECT value FROM metadata WHERE key=?',(binding_key,)).fetchone()
            binding=json.loads(row[0]) if row else None
            moved=bool(binding and root and binding['path']!=str(root))
            if moved and value.get('rebind_from')!=binding:
                raise PeerError('Collection location changed; use a new collection ID or explicitly rebind the original folder')
            if root and binding and not moved:
                try:
                    identity=stat_key(stat_path(root))[:2]
                except OSError as error:
                    raise PeerError('Previously bound collection root is unavailable; reconnect the original folder') from error
                if root.is_symlink() or (identity != binding['identity']
                        and not self.store.termux_mount_renumbered(root, binding['identity'], identity)):
                    raise PeerError('Previously bound collection root was replaced; reconnect the original folder')
            if root:
                root=ensure_directory(root)
                for existing in self.collections.values():
                    previous=existing['root']
                    if previous and (root==previous or root in previous.parents or previous in root.parents
                            or stat_key(stat_path(root))[:2]==existing['identity']):
                        raise PeerError('Collection roots overlap; select separate folders')
            if root and root == self.store.root:
                raise PeerError('Select a user files subfolder rather than the entire Syncslop directory')
            for owned in (self.store.bridge,self.store.trash):
                if root and (root==owned or owned in root.parents):
                    raise PeerError('Collection must not be inside bridge or trash storage')
            if root and (root == self.store.private or self.store.private in root.parents or root in self.store.private.parents):
                raise PeerError('Collection and private state must be separate')
            if root and (root == self.store.secrets or self.store.secrets in root.parents or root in self.store.secrets.parents):
                raise PeerError('Collection and secrets must be separate')
            excludes = value.get('excludes',[])
            if not isinstance(excludes,list) or any(not isinstance(p,str) or p.startswith('/') or '..' in p.split('/') for p in excludes):
                raise PeerError('Invalid collection excludes')
            internal = self.store.root.relative_to(root).as_posix() if root and root in self.store.root.parents else None
            self.collections[collection] = {'id':collection,'root':root,'excludes':tuple(excludes),
                'mode':collection_mode,'sender_bridge':sender_bridge,
                'internal':internal,'identity':stat_key(stat_path(root))[:2] if root else None,
                'secure':self.platform.SecureRoot(root) if root and self.platform and hasattr(self.platform,'SecureRoot') else None}
            if moved:
                rebinds.append(collection)
            if root:
                bindings.append((binding_key,canonical({'path':str(root),
                    'identity':self.collections[collection]['identity']}).decode()))
            self.progress[collection] = {'phase':'not-scanned','scanned':0,'changed':0}
            row=self.store.db.execute('SELECT value FROM metadata WHERE key=?',('paused:'+collection,)).fetchone()
            self.paused[collection]=json.loads(row[0]) if row else bool(value.get('paused',False))
        for peer in self.store.peers:
            row=self.store.db.execute('SELECT value FROM metadata WHERE key=?',('capabilities:'+peer,)).fetchone()
            if row:
                self._capabilities[peer]=json.loads(row[0])
            if self.store.db.execute('SELECT 1 FROM metadata WHERE key=?',('contact:'+peer,)).fetchone():
                self._contacts.add(peer)
        with self.store.db:
            for collection in rebinds:
                # A deliberately configured new location is an initial merge.
                # Old local observations cannot infer deletions there.
                self.store.db.execute('DELETE FROM installed WHERE collection=?',(collection,))
                self.store.db.execute('''UPDATE applications SET status='received' WHERE id IN
                    (SELECT id FROM heads WHERE collection=?)''',(collection,))
                for path, in self.store.db.execute('SELECT DISTINCT path FROM heads WHERE collection=?',(collection,)).fetchall():
                    self.store.refresh_path(collection,path)
            self.store.db.executemany('INSERT OR REPLACE INTO metadata VALUES(?,?)',bindings)
        self._recover_intents()
        self._recover_vault_restores()
        self.store.vault.backfill()

    def __enter__(self):
        return self

    def __exit__(self,*args):
        self.close()

    def _close_scan(self, name):
        scan = self._scans.pop(name, None)
        if scan:
            for kind in ('iterator', 'sweep'):
                closer = getattr(scan.get(kind), 'close', None)
                if closer:
                    closer()

    def close(self):
        if self._closed:
            return
        self._cancel.set()
        for server in self._servers:
            server.close()
        if self._watcher:
            self._watcher.close()
        with self._filesystem_lock,self.lock:
            for name in list(self._scans):
                self._close_scan(name)
            self.store.close()
            self._closed = True

    def _collection(self, collection):
        if collection not in self.collections:
            raise PeerError('Unknown collection')
        result = self.collections[collection]
        root = result['root']
        if root and (root.is_symlink() or stat_key(stat_path(root))[:2] != result['identity']):
            raise PeerError('Collection root was replaced')
        return result

    def sync_collections(self):
        return {name for name,value in self.collections.items() if value['mode']=='sync'}

    def exclusions(self):
        """Identify the current exclusions, so peers can retry declined files."""
        return hashlib.sha256(canonical({name:sorted(value['excludes']) for name,value in self.collections.items()
            if value['mode']=='sync'})).hexdigest()

    def _excluded(self, collection, relative):
        value = self._collection(collection)
        # A folder with an archive destination still captures Git's own files
        # for that backup. _unshared keeps them away from every other device.
        if is_git_path(relative) and value['mode']=='sync' and not self.store.vault.targets.get(collection):
            return True
        internal = value['internal']
        if internal and (relative == internal or relative.startswith(internal+'/')):
            return True
        # Only engine-owned atomic apply artifacts are excluded, never generic
        # hidden files or folders with ordinary user names.
        if re.fullmatch(r'\.syncslop-(?:apply-[0-9a-f]{64}-|write-)[0-9a-f]{32}',Path(relative).name):
            return True
        return any(fnmatch.fnmatchcase(relative,pattern) if '*' in pattern or '?' in pattern
                   else relative == pattern or relative.startswith(pattern+'/') for pattern in value['excludes'])

    def _unshared(self, collection, relative):
        """Whether sync peers may neither send nor change this path."""
        return is_git_path(relative) or self._excluded(collection,relative)

    def _only_git_left(self, collection, relative):
        """Whether a folder holds nothing but ignored Git metadata, at any depth."""
        found=False
        try:
            with os.scandir(self._path(collection,relative)) as entries:
                for entry in entries:
                    child=relative+'/'+entry.name
                    if not is_git_path(child) and (_entry_linked(entry)
                            or not entry.is_dir(follow_symlinks=False)
                            or not self._only_git_left(collection,child)):
                        return False
                    found=True
        except (OSError,PeerError,ValueError):
            return False
        return found

    def _path(self, collection, relative, *, create_parents=False):
        relative_path(relative)
        value = self._collection(collection)
        root = value['root']
        if root is None:
            raise PeerError('Relay collections do not have local filesystem roots')
        if self._excluded(collection,relative):
            raise PeerError('Internal or excluded path cannot be synchronized')
        if self.platform:
            return self.platform.check_real_path(root,relative,create_parents=create_parents)
        current = root
        parts = relative.split('/')
        for part in parts[:-1]:
            current /= part
            try:
                item = stat_path(current)
            except FileNotFoundError:
                if create_parents:
                    current.mkdir()
                    self.store.fsync_directory(current.parent)
                    continue
                return root / relative
            if not stat.S_ISDIR(item.st_mode) or stat.S_ISLNK(item.st_mode) or getattr(item,'st_file_attributes',0) & 0x400:
                raise PeerError('Path traverses symlink or reparse point')
        result = root / relative
        if result.is_symlink():
            raise PeerError('Target is a symlink')
        return result

    def _entry(self, collection, relative, *, hash_content=False, cancellation=None):
        if self._aliased(collection,relative):
            return {'kind':'deleted','digest':None,'size':0,'stat':None}
        target = self._path(collection,relative)
        try:
            item = stat_path(target)
        except FileNotFoundError:
            return {'kind':'deleted','digest':None,'size':0,'stat':None}
        if getattr(item,'st_file_attributes',0) & 0x400 or stat.S_ISLNK(item.st_mode):
            raise PeerError('Symlink or reparse target is unsupported')
        if stat.S_ISDIR(item.st_mode):
            return {'kind':'directory','digest':None,'size':0,'stat':stat_key(item)}
        if not stat.S_ISREG(item.st_mode):
            raise PeerError('Special files are unsupported')
        digest = None
        if hash_content:
            cancellation=cancellation or self._cancel
            with self.store.unlocked_io():
                secure = self._collection(collection)['secure']
                if secure:
                    value = hashlib.sha256()
                    with secure.open_read(relative) as stream:
                        if stat_key(stat_read(stream)) != stat_key(item):
                            raise PeerError('File changed before checking precondition')
                        for chunk in iter(lambda:stream.read(CHUNK_BYTES),b''):
                            if cancellation.is_set():
                                raise PeerError('Operation cancelled; saved work remains pending')
                            value.update(chunk)
                        if stat_key(stat_read(stream)) != stat_key(item):
                            raise PeerError('File changed while checking precondition')
                    digest = value.hexdigest()
                else:
                    digest = digest_file(target,cancellation)
        if hash_content and stat_key(stat_path(target)) != stat_key(item):
            raise PeerError('File changed while checking precondition')
        return {'kind':'file','digest':digest,'size':item.st_size,'stat':stat_key(item)}

    def _obstacle(self, collection, relative):
        """Find the first part of an existing path that cannot be synchronized.

        Returns (path, kind, error), or None when ordinary checks should decide.
        """
        current,prefix=self.collections[collection]['root'],''
        for part in relative.split('/'):
            current,prefix=current/part,prefix+'/'+part if prefix else part
            try:
                item=stat_path(current)
            except (FileNotFoundError,NotADirectoryError):
                return prefix,'missing',None
            except OSError:
                return None  # The caller's own access reports this error.
            if _linked(item):
                return prefix,'link','Symlinks and reparse points are excluded'
            try:
                relative_path(prefix)
            except (PeerError,ValueError) as error:
                return prefix,'name',_name_error(error)
        return None

    def _walk(self, collection, paths=None):
        """Yield (path, stat). Items that cannot sync yield an issue instead.

        One such item never hides its siblings. An issue also protects every
        saved path at or below it: what cannot be read is not a deletion.
        """
        value = self._collection(collection)
        if not value['root']:
            return
        vault=value['mode']=='vault'
        starts = sorted(set(paths or ['']))
        starts = [p for p in starts if not any(p != q and p.startswith(q+'/') for q in starts)]
        queue=deque((p,True) for p in starts)
        root_device=stat_path(value['root']).st_dev
        inventory_retries={row[0] for row in self.store.db.execute(
            'SELECT path FROM archive_scan_retries WHERE collection=? AND inventory=1',(collection,))}
        def inventoried(relative):
            if relative in inventory_retries:
                self._clear_inventory_retry(collection,relative)
                inventory_retries.discard(relative)
        while queue:
            relative,emit=queue.popleft()
            if relative and self._excluded(collection,relative):
                continue
            obstacle=self._obstacle(collection,relative) if relative else None
            if obstacle:
                found,kind,message=obstacle
                if kind=='missing':
                    inventoried(relative)
                elif kind=='name' and vault:
                    # Retrying the portable parent lets a rename repair it.
                    yield found.rpartition('/')[0],OSError(f'{_printable(found)}: {message}')
                else:
                    yield found,_ScanIssue(kind,PeerError(message))
                continue
            try:
                target = value['root'] if not relative else self._path(collection,relative)
                item = stat_path(target)
            except FileNotFoundError:
                if not relative:
                    raise
                inventoried(relative)
                continue
            except OSError as error:
                if not relative and not vault:
                    self.progress[collection]['blocked_path']=relative
                    raise
                yield relative,error if vault else _ScanIssue('unreadable',error)
                continue
            except (PeerError,ValueError,RuntimeError):
                self.progress[collection]['blocked_path']=relative
                raise
            if _linked(item):
                if not relative:
                    raise PeerError('Collection root was replaced')
                yield relative,_ScanIssue('link',PeerError('Symlinks and reparse points are excluded'))
                continue
            if item.st_dev!=root_device:
                continue
            if relative and emit:
                yield relative,item
            if stat.S_ISDIR(item.st_mode):
                # Stream directory entries without sorting/loading a huge folder
                # before returning the first bounded progress batch.
                complete=True
                try:
                    with os.scandir(target) as entries:
                        for entry in entries:
                            child=relative+'/'+entry.name if relative else entry.name
                            if self._excluded(collection,child):
                                continue
                            if _entry_linked(entry):
                                yield child,_ScanIssue('link',PeerError('Symlinks and reparse points are excluded'))
                                continue
                            try:
                                relative_path(child)
                            except (PeerError,ValueError) as error:
                                if not vault:
                                    yield child,_ScanIssue('name',PeerError(_name_error(error)))
                                    continue
                                # Retrying the portable parent lets a rename
                                # repair this entry without opening an unsafe
                                # path or preventing discovery of its siblings.
                                complete=False
                                yield relative,OSError(f'{_printable(child)}: {_name_error(error)}')
                                continue
                            try:
                                child_target=self._path(collection,child)
                                child_item=stat_path(child_target)
                            except FileNotFoundError:
                                inventoried(child)
                                continue
                            except OSError as error:
                                yield child,error if vault else _ScanIssue('unreadable',error)
                                continue
                            except (PeerError,ValueError,RuntimeError):
                                self.progress[collection]['blocked_path']=child
                                raise
                            if _linked(child_item):
                                yield child,_ScanIssue('link',PeerError('Symlinks and reparse points are excluded'))
                                continue
                            if child_item.st_dev!=root_device:
                                continue
                            yield child,child_item
                            if stat.S_ISDIR(child_item.st_mode):
                                queue.append((child,False))
                except OSError as error:
                    if vault:
                        yield relative,error
                    elif not relative:
                        self.progress[collection]['blocked_path']=relative
                        raise
                    else:
                        yield relative,_ScanIssue('changed' if isinstance(error,FileNotFoundError) else 'unreadable',error)
                else:
                    # Observing a directory's stat is not an inventory. Clear
                    # its durable retry only after scandir reaches its end.
                    if complete:
                        inventoried(relative)

    def _clear_inventory_retry(self, collection, relative):
        if self.collections[collection]['mode']=='vault':
            with self.store.db:
                self.store.db.execute('DELETE FROM archive_scan_retries WHERE collection=? AND path=? AND inventory=1',
                                      (collection,relative))

    def _record_scan_retry(self, collection, relative, error, *, inventory=False):
        with self.store.db:
            previous=self.store.db.execute('SELECT attempts FROM archive_scan_retries WHERE collection=? AND path=?',
                                           (collection,relative)).fetchone()
            attempts=1+(previous[0] if previous else 0)
            ready=time.time()+min(900,5*2**min(attempts-1,8))
            self.store.db.execute('''INSERT OR REPLACE INTO archive_scan_retries
                (collection,path,error,attempts,ready_at,inventory) VALUES(?,?,?,?,?,?)''',
                (collection,relative,str(error)[:400],attempts,ready,int(inventory)))
            self.store.db.execute('INSERT OR REPLACE INTO dirty_paths VALUES(?,?,?)',
                                  (collection,relative,time.time_ns()))

    def _observe(self, collection, relative, item=None):
        if self._collection(collection)['mode']=='vault':
            return self._observe_vault(collection,relative)
        baseline = self.store.installed(collection,relative)
        current = self._entry(collection,relative)
        if current['kind'] == 'deleted':
            if baseline and baseline['kind'] != 'deleted':
                if baseline['kind'] == 'file':
                    self.store.retain({**baseline,'collection':collection,'path':relative},'manual-deletion')
                self.store.local_version(collection,relative,'deleted')
                return True
            return False
        if (baseline and baseline['kind']=='deleted' and current['kind']=='directory'
                and self._only_git_left(collection,relative)):
            return False  # Kept for its Git metadata; do not bring it back elsewhere.
        self._register_path(collection,relative)
        if baseline and baseline['kind'] == current['kind'] and baseline.get('stat') == current['stat']:
            return False
        if current['kind'] == 'file':
            if baseline and baseline['kind']=='file':
                inspected=self._entry(collection,relative,hash_content=True)
                if inspected['digest']==baseline['digest'] and self.store.object_valid(baseline['digest'],baseline['size'],verify=False):
                    with self.store.db:
                        self.store.set_installed(collection,relative,{**baseline,'stat':inspected['stat']})
                    return False
            digest,size,identity = self.store.capture(self._path(collection,relative),
                secure_root=self._collection(collection)['secure'],relative=relative)
            if baseline and baseline['kind'] == 'file' and baseline['digest'] == digest:
                with self.store.db:
                    self.store.set_installed(collection,relative,{**baseline,'stat':identity})
                return False
            self.store.local_version(collection,relative,'file',digest,size,identity)
        elif current['kind'] == 'directory':
            if baseline and baseline['kind'] == 'directory':
                with self.store.db:
                    self.store.set_installed(collection,relative,{**baseline,'stat':current['stat']})
                return False
            self.store.local_version(collection,relative,'directory',stat_identity=current['stat'])
        return True

    def _observe_vault(self, collection, relative):
        value=self._collection(collection)
        if not value['sender_bridge']:
            return self._discover_vault_source(collection,relative)
        current=self._entry(collection,relative)
        discovery=self.store.db.execute('SELECT value FROM vault_discovery WHERE collection=? AND path=?',
            (collection,relative)).fetchone()
        discovery_identity=discovery[0] if discovery else None
        # Archives retain file versions independently of live folder entries.
        # A removed file or directory never creates a sync tombstone or head.
        if current['kind']!='file':
            if self.store.db.execute('SELECT 1 FROM archive_scan_retries WHERE collection=? AND path=? AND inventory=0',
                                     (collection,relative)).fetchone():
                raise FileNotFoundError('Archive original is unavailable before capture; no receipt exists')
            if discovery_identity:
                self._unavailable_discovery(collection,relative,discovery_identity,
                    'Discovered archive source is missing or is no longer a regular file')
            return False
        self._register_path(collection,relative)
        baseline=self.store.vault.local_source(collection,relative)
        descriptor=self.store.vault.source_file(baseline['id']) if baseline else None
        same_binding=bool(descriptor and descriptor['root']==str(value['root'])
            and descriptor['root_identity']==value['identity'])
        bridged=value['sender_bridge']
        materialized=bool(baseline and self.store.object_valid(baseline['digest'],baseline['size'],verify=False))
        if baseline and same_binding and baseline['stat']==current['stat']:
            if (not bridged and (not descriptor['bridged'] or materialized)
                    or bridged and descriptor['bridged'] and materialized):
                if discovery_identity:
                    self.store.vault.refresh_source(baseline['id'],current['stat'],
                        discovery_identity=discovery_identity)
                return False
        if bridged and (not baseline or not materialized):
            digest,size,identity=self.store.capture(self._path(collection,relative),
                secure_root=value['secure'],relative=relative)
        else:
            inspected=self._entry(collection,relative,hash_content=True,
                cancellation=_CollectionCancellation(self,collection))
            digest,size,identity=inspected['digest'],inspected['size'],inspected['stat']
            if bridged and (not baseline or digest!=baseline['digest'] or size!=baseline['size']):
                digest,size,identity=self.store.capture(self._path(collection,relative),
                    secure_root=value['secure'],relative=relative)
        if self.paused[collection] or self._cancel.is_set():
            raise PeerError('Operation cancelled; local change remains pending')
        if baseline and same_binding and (baseline['digest'],baseline['size'])==(digest,size):
            source_bridge=True if bridged else False if descriptor['bridged'] and not materialized else None
            self.store.vault.refresh_source(baseline['id'],identity,bridged=source_bridge,
                discovery_identity=discovery_identity)
            return False
        self.store.vault.capture_source(collection,relative,digest,size,identity,self._path(collection,relative),
            bridged=bridged,root_path=str(value['root']),root_identity=value['identity'],
            discovery_identity=discovery_identity)
        return True

    def _discover_vault_source(self, collection, relative):
        """Remember an original's metadata without opening its payload."""
        value=self._collection(collection)
        current=self._entry(collection,relative)
        row=self.store.db.execute('SELECT value,state FROM vault_discovery WHERE collection=? AND path=?',
            (collection,relative)).fetchone()
        if current['kind']!='file':
            if row:
                self._unavailable_discovery(collection,relative,row[0],
                    'Discovered archive source is missing or is no longer a regular file')
            return False
        self._register_path(collection,relative)
        baseline=self.store.vault.local_source(collection,relative)
        descriptor=self.store.vault.source_file(baseline['id']) if baseline else None
        same_binding=bool(descriptor and descriptor['root']==str(value['root'])
            and descriptor['root_identity']==value['identity'])
        if baseline and same_binding and baseline['stat']==current['stat']:
            materialized=self.store.object_valid(baseline['digest'],baseline['size'],verify=False)
            if row or descriptor['bridged'] and not materialized:
                # Restoring an already captured identity needs no payload read.
                # Clear an obsolete discovery in the same durable transition.
                self.store.vault.refresh_source(baseline['id'],current['stat'],
                    bridged=False if descriptor['bridged'] and not materialized else None,
                    discovery_identity=row[0] if row else None)
            return False
        metadata=canonical({'root':str(value['root']),'root_identity':value['identity'],
            'stat':current['stat'],'size':current['size']}).decode()
        if row and row[0]==metadata and row[1]=='pending':
            return False
        with self.store.db:
            self.store.db.execute('''INSERT INTO vault_discovery(collection,path,value,state,error,attempts)
                VALUES(?,?,?,'pending',NULL,0) ON CONFLICT(collection,path) DO UPDATE SET
                value=excluded.value,state='pending',error=NULL,
                attempts=CASE WHEN vault_discovery.value=excluded.value THEN vault_discovery.attempts ELSE 0 END''',
                (collection,relative,metadata))
        return True

    def _unavailable_discovery(self, collection, path, identity, message):
        with self.store.db:
            self.store.db.execute('''UPDATE vault_discovery SET state='source_unavailable',error=?
                WHERE collection=? AND path=? AND value=?''',(message[:400],collection,path,identity))

    def _vault_discovery_status(self, *, limit=100, offset=0, include_records=True, peer=None):
        eligible=[name for name,value in self.collections.items() if value['mode']=='vault'
            and (peer is None or peer in self.store.vault.targets.get(name,()))]
        clause='collection IN ('+(','.join('?' for _ in eligible) or 'NULL')+')'
        total,unavailable=self.store.db.execute('''SELECT count(*),coalesce(sum(state='source_unavailable'),0)
            FROM vault_discovery WHERE '''+clause,eligible).fetchone()
        targets={}
        for collection,count in self.store.db.execute(
                'SELECT collection,count(*) FROM vault_discovery WHERE '+clause+' GROUP BY collection',eligible):
            for target in self.store.vault.targets.get(collection,()):
                targets[target]=targets.get(target,0)+count
        records=[]
        if include_records:
            for collection,path,raw,state,error in self.store.db.execute(
                    'SELECT collection,path,value,state,error FROM vault_discovery WHERE '+clause+
                    ' ORDER BY collection,path LIMIT ? OFFSET ?',(*eligible,limit,offset)):
                metadata=json.loads(raw)
                records.append({'collection':collection,'path':path,'size':metadata['size'],
                    'stat':metadata['stat'],'state':'paused' if self.paused[collection] else state,
                    'source_available':state!='source_unavailable','error':error})
        return {'discovery_pending_count':total,'discovery_unavailable_count':unavailable,
            'discovery_records':records,'discovery_total':total,'targets_pending':targets}

    def archive_status(self, *, limit=100, offset=0, include_records=True):
        self._pagination(limit,offset)
        with self.lock:
            result=super().archive_status(limit=limit,offset=offset,include_records=include_records)
            discovery=self._vault_discovery_status(limit=limit,offset=offset,include_records=include_records)
            for target,count in discovery.pop('targets_pending').items():
                result['targets_pending'][target]=result['targets_pending'].get(target,0)+count
            result['pending_count']+=discovery['discovery_pending_count']
            result.update(discovery)
            result['scan_retry_count']=self.store.db.execute('SELECT count(*) FROM archive_scan_retries').fetchone()[0]
            fields=('collection','path','error','attempts','ready_at','inventory')
            result['scan_retries']=[dict(zip(fields,row)) for row in self.store.db.execute(
                'SELECT collection,path,error,attempts,ready_at,inventory FROM archive_scan_retries '
                'ORDER BY collection,path LIMIT ? OFFSET ?',(limit,offset))] if include_records else []
            # A discovery already counts toward the pending total and its targets.
            for collection,count in self.store.db.execute(
                    'SELECT r.collection,count(*) FROM archive_scan_retries r '
                    'LEFT JOIN vault_discovery d USING(collection,path) '
                    'WHERE d.path IS NULL GROUP BY r.collection'):
                result['pending_count']+=count
                for target in self.store.vault.targets.get(collection,()):
                    result['targets_pending'][target]=result['targets_pending'].get(target,0)+count
            return result

    def prepare_vault_sources(self, peer, *, max_entries=64):
        """Hash a bounded queue batch after an authenticated vault accepts it.

        Discovery and watcher recovery use metadata only. This is the sole
        direct-source hashing phase; its journal serves every selected vault.
        """
        if type(max_entries) is not int or not 1<=max_entries<=1000:
            raise PeerError('Invalid archive preparation budget')
        if peer not in self.store.peers:
            raise PeerError('Unknown paired peer')
        prepared,refreshed,unavailable,checked_bytes=0,0,0,0
        with self._filesystem_lock,self.lock:
            eligible=[name for name,value in self.collections.items() if value['mode']=='vault'
                and not value['sender_bridge'] and not self.paused[name]
                and peer in self.store.vault.targets.get(name,())]
            query='''SELECT collection,path,value FROM vault_discovery WHERE collection IN ('''+(
                ','.join('?' for _ in eligible) or 'NULL')+') ORDER BY attempts,collection,path LIMIT ?'
            rows=list(self.store.db.execute(query,(*eligible,max_entries)))
            for collection,path,identity in rows:
                if self._cancel.is_set():
                    break
                if self.paused[collection]:
                    continue
                with self.store.db:
                    self.store.db.execute('''UPDATE vault_discovery SET attempts=attempts+1
                        WHERE collection=? AND path=? AND value=?''',(collection,path,identity))
                try:
                    self._discover_vault_source(collection,path)
                    row=self.store.db.execute('SELECT value,state FROM vault_discovery WHERE collection=? AND path=?',
                        (collection,path)).fetchone()
                    if not row:
                        refreshed+=1
                        continue
                    identity=row[0]
                    if row[1]=='source_unavailable':
                        unavailable+=1
                        continue
                    value=self._collection(collection)
                    inspected=self._entry(collection,path,hash_content=True,
                        cancellation=_CollectionCancellation(self,collection))
                    if inspected['kind']!='file':
                        raise PeerError('Discovered archive source is missing or is no longer a regular file')
                    checked_bytes+=inspected['size']
                    if self.paused[collection] or self._cancel.is_set():
                        break
                    baseline=self.store.vault.local_source(collection,path)
                    descriptor=self.store.vault.source_file(baseline['id']) if baseline else None
                    same_binding=bool(descriptor and descriptor['root']==str(value['root'])
                        and descriptor['root_identity']==value['identity'])
                    if baseline and same_binding and (baseline['digest'],baseline['size'])==(
                            inspected['digest'],inspected['size']):
                        self.store.vault.refresh_source(baseline['id'],inspected['stat'],
                            bridged=False,discovery_identity=identity)
                        refreshed+=1
                    else:
                        self.store.vault.capture_source(collection,path,inspected['digest'],inspected['size'],
                            inspected['stat'],self._path(collection,path),bridged=False,
                            root_path=str(value['root']),root_identity=value['identity'],discovery_identity=identity)
                        prepared+=1
                except (OSError,PeerError,ValueError,RuntimeError) as error:
                    if self.paused[collection] or self._cancel.is_set():
                        break
                    self._unavailable_discovery(collection,path,identity,str(error))
                    unavailable+=1
            pending=self._vault_discovery_status(include_records=False,peer=peer)['discovery_pending_count']
        return {'prepared':prepared,'refreshed':refreshed,'unavailable':unavailable,
            'checked_bytes':checked_bytes,'pending':pending}

    def _name_owners(self, collection, path):
        """Yield each leading path with the spelling that holds its name."""
        prefixes=[]
        for part in path.split('/'):
            prefixes.append(prefixes[-1]+'/'+part if prefixes else part)
        owners=dict(self.store.db.execute('SELECT folded,path FROM path_names WHERE collection=? AND folded IN ('+
            ','.join('?' for _ in prefixes)+')',(collection,*(prefix.casefold() for prefix in prefixes))))
        return [(prefix,owners.get(prefix.casefold())) for prefix in prefixes]

    def _spelled(self, collection, name, other):
        """Whether an entry spelled exactly like name exists.

        A lookup alone cannot tell on Windows or Android shared storage, where
        both spellings of one file succeed. Unknown errors propagate, so a doubt
        never counts as an absent file.
        """
        current=twin=self.collections[collection]['root']
        for part,alternative in zip(name.split('/'),other.split('/')):
            parent,current,twin=current,current/part,twin/alternative
            try:
                item=stat_path(current)
            except (FileNotFoundError,NotADirectoryError):
                return False
            if _linked(item):
                return True
            if part==alternative:
                continue
            try:
                shared=stat_key(stat_path(twin))[:2]==stat_key(item)[:2]
            except (FileNotFoundError,NotADirectoryError):
                shared=False
            if shared:
                # One entry answers to both spellings. Only its listing tells
                # which it has; every differing folder above counts as well.
                with os.scandir(parent) as entries:
                    if not any(entry.name==part for entry in entries):
                        return False
        return True

    def _aliased(self, collection, path):
        """Whether this spelling now only leads to a differently cased entry."""
        if self.collections[collection]['root'] is None:
            return False
        return any(owner is not None and owner!=prefix and not self._spelled(collection,prefix,owner)
            for prefix,owner in self._name_owners(collection,path))

    def _register_path(self, collection, path):
        """Reserve each name portably; a finished rename releases the old case."""
        for prefix,owner in self._name_owners(collection,path):
            if owner==prefix:
                continue
            if owner is not None and (self.collections[collection]['root'] is None
                    or self._spelled(collection,owner,prefix)):
                raise CaseCollision('Case-colliding paths require explicit renaming')
            with self.store.db:
                self.store.db.execute('INSERT OR REPLACE INTO path_names VALUES(?,?,?)',(collection,prefix.casefold(),prefix))

    def scan_needed(self):
        """Whether an inventory is unfinished or a blocked one is due again."""
        return any(self._scan_due(name) for name in self.collections)

    def _scan_due(self, name):
        return (name in self._scans or self.progress[name]['phase']=='not-scanned' or
            self.progress[name]['phase']=='blocked' and self._issue_scans.get(name,(0,0))[1]<=time.time())

    def scan_once(self, collection=None, paths=None, max_entries=2000, *, due_only=False):
        if type(max_entries) is not int or not 1 <= max_entries <= 100000:
            raise PeerError('Invalid scan budget')
        with self._filesystem_lock,self.lock:
            selected = [collection] if collection else list(self.collections)
            if collection is None and paths is None:
                working=[name for name in selected if (self._scan_due(name) if due_only else
                    name in self._scans or self.progress[name]['phase'] in ('not-scanned','blocked'))]
                if not working:
                    return {name:dict(self.progress[name]) for name in selected}
                pivot=self._scan_cursor%len(working)
                selected=working[pivot:]+working[:pivot]
                self._scan_cursor+=1
            remaining = max_entries
            for name in selected:
                try:
                    value = self._collection(name)
                except (OSError,PeerError,ValueError,RuntimeError) as error:
                    if name in self.progress:
                        self._close_scan(name)
                        self.progress[name].update(phase='blocked',blocked_path='',error=str(error)[:400])
                        self._local_errors['scan:'+name]=str(error)[:400]
                    raise
                if self.paused[name]:
                    self.progress[name]['phase']='paused'
                    continue
                if self.mode == 'relay' or value['root'] is None:
                    self.progress[name] = {'phase':'relay','scanned':0,'changed':0}
                    continue
                if name not in self._scans:
                    prefixes = tuple(relative_path(p) for p in paths) if paths else None
                    self._scans[name] = {'iterator':iter(self._walk(name,prefixes)),'seen':set(),'issues':{},'prefixes':prefixes}
                    self.progress[name] = {'phase':'scanning','scanned':0,'changed':0}
                scan = self._scans[name]
                while remaining:
                    if self.paused[name]:
                        self.progress[name]['phase']='paused'
                        break
                    if 'sweep' in scan:
                        try:
                            if 'pending' not in scan:
                                scan['pending']=(next(scan['sweep'])[0],None)
                            relative=scan['pending'][0]
                        except StopIteration:
                            retries,incomplete=self.store.db.execute('''SELECT count(*),coalesce(sum(inventory),0)
                                FROM archive_scan_retries WHERE collection=?''',(name,)).fetchone()
                            self.progress[name].update(phase='retrying' if retries else 'idle',
                                retry_count=retries,inventory_incomplete=bool(incomplete))
                            with self.store.db:
                                for path,epoch in scan.get('dirty_snapshot',[]):
                                    self.store.db.execute('DELETE FROM dirty_paths WHERE collection=? AND path=? AND epoch=?',(name,path,epoch))
                            self._close_scan(name)
                            self._report_issues(name,scan)
                            break
                        remaining-=1
                        self.progress[name]['last_path']=relative
                        if relative in scan['seen'] or self._excluded(name,relative):
                            scan.pop('pending')
                            continue
                        if _within(relative,scan.get('incomplete',())):
                            # Absence under a failed enumeration proves nothing.
                            scan.pop('pending')
                            continue
                        prefixes=scan['prefixes']
                        if prefixes and not any(relative==prefix or relative.startswith(prefix+'/') for prefix in prefixes):
                            scan.pop('pending')
                            continue
                        if self._scan_observe(name,relative):
                            self.progress[name]['changed']+=1
                        scan.pop('pending')
                        continue
                    try:
                        if 'pending' not in scan:
                            scan['pending']=next(scan['iterator'])
                        relative,item = scan['pending']
                    except StopIteration:
                        # Deletions are considered only after a complete inventory.
                        # Interrupted first discovery therefore cannot delete data.
                        query=('SELECT path FROM (SELECT path FROM installed WHERE collection=? '
                            'UNION SELECT path FROM vault_discovery WHERE collection=? '
                            'UNION SELECT path FROM archive_scan_retries WHERE collection=?) WHERE 1=1'
                            if value['mode']=='vault' else 'SELECT path FROM installed WHERE collection=?')
                        arguments=[name,name,name] if value['mode']=='vault' else [name]
                        if scan['prefixes']:
                            query+=' AND ('+' OR '.join('(path=? OR (path>=? AND path<?))' for p in scan['prefixes'])+')'
                            for prefix in scan['prefixes']:
                                arguments.extend((prefix,prefix+'/',prefix+'0'))
                        query+=' ORDER BY length(path) DESC,path'
                        scan['sweep']=iter(self.store.db.execute(query,arguments))
                        continue
                    except (OSError,PeerError,ValueError,RuntimeError) as error:
                        # A failed generator is exhausted. Never reuse it as
                        # evidence that inventory completed on the next batch.
                        self._close_scan(name)
                        self.progress[name].update(phase='blocked',error=str(error)[:400])
                        self._local_errors['scan:'+name]=str(error)[:400]
                        raise
                    if _within(relative,scan['issues']):
                        remaining-=1
                        scan.pop('pending')
                        continue
                    if isinstance(item,_ScanIssue):
                        self._note_issue(name,scan,relative,item)
                        remaining-=1
                        scan.pop('pending')
                        continue
                    if isinstance(item,OSError):
                        self._record_scan_retry(name,relative,item,inventory=True)
                        scan.setdefault('incomplete',set()).add(relative)
                        remaining-=1
                        scan.pop('pending')
                        continue
                    self.progress[name]['last_path']=relative
                    if stat.S_ISREG(item.st_mode) or stat.S_ISDIR(item.st_mode):
                        if self._scan_observe(name,relative,item):
                            self.progress[name]['changed'] += 1
                    scan['seen'].add(relative)
                    self.progress[name]['scanned'] += 1
                    scan.pop('pending')
                    remaining -= 1
                if not remaining:
                    break
            return {name:dict(self.progress[name]) for name in selected}

    def _note_issue(self, collection, scan, relative, issue):
        # Absence at or below an item that cannot be read proves nothing.
        scan.setdefault('incomplete',set()).add(relative)
        if issue.kind!='changed':
            scan['issues'][relative]=issue
            return
        # Someone is still writing it. Keep the work and let the rest finish.
        key=(collection,relative)
        failures=self._deferred.get(key,(0,0))[0]+1
        self._deferred[key]=(failures,time.time()+min(60,2**min(failures,6)))
        with self.store.db:
            self.store.db.execute('INSERT OR REPLACE INTO dirty_paths VALUES(?,?,?)',(*key,time.time_ns()))

    def _known(self, collection, relative):
        """Whether anything at or below this path was saved before."""
        if _printable(relative)!=relative:
            return False  # Such a name cannot have been stored.
        return any(self.store.db.execute('SELECT 1 FROM '+table+' WHERE collection=? AND '
            '(path=? OR (path>=? AND path<?))'+condition+' LIMIT 1',(collection,relative,relative+'/',relative+'0')).fetchone()
            for table,condition in (('installed',''' AND instr(value,'"kind":"deleted"')=0'''),('vault_discovery','')))

    def _report_issues(self, collection, scan):
        """Publish what a finished scan had to leave alone."""
        saved=self._issues.setdefault(collection,{})
        for path in list(saved):
            if not scan['prefixes'] or any(path==prefix or path.startswith(prefix+'/') or prefix.startswith(path+'/')
                    for prefix in scan['prefixes']):
                del saved[path]
        for path,issue in scan['issues'].items():
            saved[path]=(issue,issue.kind!='link' or self._known(collection,path))
        links=sorted(path for path,(issue,attention) in saved.items() if not attention)
        if links:
            self.progress[collection]['skipped_links']={'count':len(links),'paths':[_printable(path) for path in links[:8]]}
        attention=sorted((path,issue) for path,(issue,shown) in saved.items() if shown)
        blocking=[(path,issue) for path,issue in attention if issue.kind in ('case','unreadable')]
        if not blocking:
            self._issue_scans.pop(collection,None)
        if not attention:
            self._local_errors.pop('scan:'+collection,None)
            return
        path,issue=(blocking or attention)[0]
        message=str(issue.error)[:300]
        self.progress[collection].update(blocked_path=_printable(path),blocked_count=len(attention),error=message)
        self._local_errors['scan:'+collection]=(_printable(path)+': '+message+
            (' (and '+str(len(attention)-1)+' more)' if len(attention)>1 else ''))[:400]
        if blocking:
            # Everything else is already saved. Look again later, or as soon as
            # the watcher reports a change, without rescanning in a tight loop.
            # Only full inventories lengthen the wait, not unrelated edits.
            if not scan['prefixes'] or collection not in self._issue_scans:
                failures=self._issue_scans.get(collection,(0,0))[0]+1
                self._issue_scans[collection]=(failures,time.time()+min(900,15*2**min(failures,6)))
            self.progress[collection]['phase']='blocked'
            raise issue.error

    def _scan_observe(self, collection, relative, item=None):
        try:
            changed=self._observe(collection,relative,item)
        except (OSError,PeerError,ValueError,RuntimeError) as error:
            if self.paused[collection]:
                self.progress[collection]['phase']='paused'
                raise
            message=str(error)[:400]
            changed=isinstance(error,StaleFile) or message in (
                'File changed before capture','File changed during capture',
                'File changed before checking precondition','File changed while checking precondition')
            recoverable=(changed or isinstance(error,(OSError,PeerCapacityError,CaseCollision))
                or message=='Object exceeds configured size limit')
            obstacle=self._obstacle(collection,relative) if isinstance(error,ValueError) else None
            sync=self.collections[collection]['mode']!='vault'
            kind=('link' if obstacle and obstacle[1]=='link' else None if not sync else
                'case' if isinstance(error,CaseCollision) else 'unreadable' if isinstance(error,PermissionError) else
                'changed' if changed else None)
            if kind and collection in self._scans:
                self._note_issue(collection,self._scans[collection],obstacle[0] if kind=='link' else relative,
                    _ScanIssue(kind,error))
                return False
            if self.collections[collection]['mode']=='vault' and recoverable:
                # Capture failure is durable path work. Never let one unreadable
                # original prevent other originals from reaching the archive.
                self._record_scan_retry(collection,relative,error,
                    inventory=bool(item and stat.S_ISDIR(item.st_mode)))
                return False
            self.progress[collection].update(phase='blocked',blocked_path=relative,
                blocked_count=1,error=message)
            self._local_errors['scan:'+collection]=message
            self._close_scan(collection)
            raise
        with self.store.db:
            self.store.db.execute('''DELETE FROM archive_scan_retries WHERE collection=? AND path=?
                AND (inventory=0 OR ?)''',(collection,relative,bool(item and not stat.S_ISDIR(item.st_mode))))
        self._deferred.pop((collection,relative),None)
        self.progress[collection]['phase']='paused' if self.paused[collection] else 'scanning'
        for key in ('blocked_path','blocked_count','error'):
            self.progress[collection].pop(key,None)
        if not self._issues.get(collection):
            self._local_errors.pop('scan:'+collection,None)
        return changed

    def scan_complete(self, collection=None, *, max_entries=2000):
        """Explicit full inventory convenience; the daemon uses bounded batches."""
        with self._filesystem_lock,self.lock:
            for name in ([collection] if collection else self.collections):
                self._collection(name)
                if self.mode=='relay' or self.paused[name]:
                    continue
                self._close_scan(name)
                self._scans[name]={'iterator':iter(self._walk(name)),'seen':set(),'issues':{},'prefixes':None}
                self.progress[name]={'phase':'scanning','scanned':0,'changed':0}
        while True:
            progress = self.scan_once(collection,max_entries=max_entries)
            if all(value['phase'] in ('idle','relay','paused','retrying') for value in progress.values()):
                return progress

    def retry_scans(self):
        """Make durable scan failures eligible for the next bounded batch."""
        with self._filesystem_lock,self.lock,self.store.db:
            self._issue_scans.clear()
            self._deferred.clear()
            for name,issues in self._issues.items():
                if issues and name not in self._scans and self.progress[name]['phase']=='idle':
                    self.progress[name]['phase']='not-scanned'
            self.store.db.execute('UPDATE archive_scan_retries SET ready_at=0')
            # Keep queue generations distinct from an in-flight scan snapshot.
            self.store.db.execute('UPDATE dirty_paths SET epoch=? WHERE EXISTS '
                '(SELECT 1 FROM archive_scan_retries r WHERE r.collection=dirty_paths.collection '
                'AND r.path=dirty_paths.path)',(time.time_ns(),))
            self.store.db.execute('INSERT OR REPLACE INTO dirty_paths '
                'SELECT collection,path,? FROM vault_discovery WHERE state=\'source_unavailable\'',(time.time_ns(),))

    def start_watching(self):
        if self.mode == 'relay':
            return None
        if not self.platform:
            raise PeerError('Native platform watcher is required for the daemon')
        if self._watcher is None:
            roots = [v['root'] for v in self.collections.values() if v['root']]
            self._watcher = self.platform.watch(roots)
        return self._watcher

    def process_events(self, timeout=0, max_entries=2000, *, scan=True):
        watcher = self.start_watching()
        if watcher is None:
            return {}
        events = watcher.poll(timeout)
        grouped, gaps = {}, set()
        for event in events:
            root = Path(event.root)
            name = next((k for k,v in self.collections.items() if v['root'] == root),None)
            if not name:
                continue
            if event.kind in ('gap','overflow') or not event.path:
                gaps.add(name)
            elif not self._excluded(name,event.path):
                path=event.path
                while path and _printable(path)!=path:
                    path=path.rpartition('/')[0]  # Undecodable names cannot be stored.
                if not path:
                    gaps.add(name)
                    continue
                grouped.setdefault(name,set()).add(path)
                # Renaming either half of a collision settles the other one.
                grouped[name].update(other for other,(issue,_) in self._issues.get(name,{}).items()
                    if issue.kind=='case' and other.casefold()==path.casefold())
        with self._filesystem_lock,self.lock,self.store.db:
            for name in gaps:
                self.store.db.execute('INSERT OR REPLACE INTO dirty_paths VALUES(?,?,?)',(name,'',time.time_ns()))
            for name,paths in grouped.items():
                for path in paths:
                    self.store.db.execute('INSERT OR REPLACE INTO dirty_paths VALUES(?,?,?)',(name,path,time.time_ns()))
        output = {}
        for name in self.collections:
            if name in self._scans:
                output[name]=(self.scan_once(name,max_entries=max_entries)[name] if scan
                    else dict(self.progress[name]))
                continue
            with self._filesystem_lock,self.lock:
                dirty=list(self.store.db.execute('''SELECT d.path,d.epoch FROM dirty_paths d
                    LEFT JOIN archive_scan_retries r ON r.collection=d.collection AND r.path=d.path
                    WHERE d.collection=? AND (r.ready_at IS NULL OR r.ready_at<=?)
                    ORDER BY d.epoch,d.path LIMIT ?''',(name,time.time(),128+len(self._deferred))))
                dirty=[row for row in dirty if self._deferred.get((name,row[0]),(0,0))[1]<=time.time()][:128]
                if not dirty:
                    continue
                paths=None if any(path=='' for path,epoch in dirty) else [path for path,epoch in dirty]
                # Snapshot queue generations before starting. An event received
                # during this scan remains durable for a subsequent scan.
                self._scans[name]={'iterator':iter(self._walk(name,paths)),'seen':set(),'issues':{},
                                  'prefixes':tuple(paths) if paths else None,'dirty_snapshot':dirty}
                self.progress[name]={'phase':'scanning','scanned':0,'changed':0}
            output[name]=(self.scan_once(name,max_entries=max_entries)[name] if scan
                else dict(self.progress[name]))
        return output

    def _same_value(self, left, right):
        return (left['kind'],left.get('digest'),left.get('size',0)) == (right['kind'],right.get('digest'),right.get('size',0))

    def _finish_apply(self, version, observed_clock, current):
        with self.store.db:
            self.store.set_installed(version['collection'],version['path'],
                {'kind':version['kind'],'digest':version['digest'],'size':version['size'],
                 'stat':current.get('stat'),'id':version['id'],'clock':observed_clock})
            for head in self.store.heads(version['collection'],version['path']):
                if self._same_value(head,version):
                    self.store.db.execute("UPDATE applications SET status='applied',updated=? WHERE id=?",(int(time.time()),head['id']))
            self.store.db.execute('DELETE FROM apply_intents WHERE id=?',(version['id'],))
            self.store.refresh_path(version['collection'],version['path'])
        self.store.fault('apply_committed')

    def _recover_intents(self):
        with self._filesystem_lock,self.lock:
            for identity,collection,path,raw in list(self.store.db.execute('SELECT * FROM apply_intents')):
                if collection not in self.sync_collections() or not self.collections[collection]['root'] or self.paused[collection]:
                    continue
                intent = json.loads(raw)
                version = intent['version']
                try:
                    current = self._entry(collection,path,hash_content=True)
                except (OSError,PeerError):
                    continue
                if self._same_value(current,version):
                    self._finish_apply(version,intent['clock'],current)
                # A changed target is observed as a new local causal version by
                # the next inventory; never overwrite it during recovery.

    def _apply(self, version, clock):
        collection,path = version['collection'],version['path']
        self.store.fault('before_apply')
        self._observe(collection,path)
        heads = self.store.heads(collection,path)
        if not heads or any(not self._same_value(head,version) for head in heads):
            return False
        if version['kind'] == 'file' and not self.store.object_valid(version['digest'],version['size']):
            raise PeerError('Pending version has missing or corrupt content')
        baseline = self.store.installed(collection,path)
        current = self._entry(collection,path,hash_content=True)
        if self.paused[collection]:
            return False
        if self._same_value(current,version):
            self._finish_apply(version,clock,current)
            return True
        if baseline and not self._same_value(current,baseline):
            return False
        if version['kind']=='deleted' and current['kind']=='directory' and self._only_git_left(collection,path):
            # The folder stays for metadata that never syncs, so retrying its
            # removal cannot help. Every synced file in it is already gone.
            self._finish_apply(version,clock,{'stat':None})
            return True
        if version['kind']!='deleted':
            # Wait for the old spelling to go first, or a filesystem that ignores
            # case would lose the new file to the old one's deletion.
            self._register_path(collection,path)
        if baseline and baseline['kind'] == 'file':
            self.store.retain({**baseline,'collection':collection,'path':path},'sync-deletion' if version['kind']=='deleted' else 'sync-replacement')
        target = self._path(collection,path,create_parents=version['kind'] != 'deleted')
        with self.store.db:
            self.store.db.execute('INSERT OR REPLACE INTO apply_intents VALUES(?,?,?,?)',
                (version['id'],collection,path,canonical({'version':version,'clock':clock,'expected':current}).decode()))
        self.store.fault('apply_intent_committed')
        temporary = None
        secure = self._collection(collection)['secure']
        try:
            if version['kind'] == 'file':
                temporary = target.parent / ('.syncslop-apply-'+version['id']+'-'+uuid.uuid4().hex)
                source_path=self.store.object_path(version['digest'])
                with self.store.unlocked_io():
                    with open(source_path,'rb') as source,open(temporary,'xb') as output:
                        self.store.copy_stream(source,output)
                        output.flush()
                        os.fsync(output.fileno())
                self.store.fault('apply_staged')
                if self.paused[collection]:
                    return False
                after = self._entry(collection,path,hash_content=True)
                if after != current:
                    self._observe(collection,path)
                    return False
                if current['kind'] == 'directory':
                    if secure:
                        secure.remove(path,expected_stat=tuple(current['stat']),directory=True)
                    else:
                        target.rmdir()  # Unknown children keep the folder intact.
                    current={**current,'stat':None}
                if secure:
                    with self.store.unlocked_io():
                        secure.atomic_copy(path,temporary,expected_stat=tuple(current['stat']) if current['stat'] is not None else False,
                            cancellation=_CollectionCancellation(self,collection))
                else:
                    self.store.replace(temporary,target)
            elif version['kind'] == 'directory':
                if self._entry(collection,path,hash_content=True) != current:
                    self._observe(collection,path)
                    return False
                if current['kind'] == 'file':
                    if secure:
                        secure.remove(path,expected_stat=tuple(current['stat']))
                    else:
                        target.unlink()
                if secure:
                    secure.mkdir(path)
                else:
                    target.mkdir(exist_ok=True)
                self.store.fsync_directory(target.parent)
            else:
                if self._entry(collection,path,hash_content=True) != current:
                    self._observe(collection,path)
                    return False
                if current['kind'] == 'directory':
                    if secure:
                        secure.remove(path,expected_stat=tuple(current['stat']),directory=True)
                    else:
                        target.rmdir()  # Never recursively remove unknown children.
                elif current['kind'] == 'file':
                    if secure:
                        secure.remove(path,expected_stat=tuple(current['stat']))
                    else:
                        target.unlink()
                self.store.fsync_directory(target.parent)
            self.store.fault('after_replace')
            installed = self._entry(collection,path,hash_content=True)
            if not self._same_value(installed,version):
                self._observe(collection,path)
                return False
            self._finish_apply(version,clock,installed)
            return True
        finally:
            if temporary:
                temporary.unlink(missing_ok=True)

    def apply_pending(self, *, max_entries=2000):
        with self._filesystem_lock,self.lock:
            if (not self._cancel.is_set() and self.store.db.execute(
                    'SELECT 1 FROM vault_restores LIMIT 1').fetchone()):
                self._recover_vault_restores()
            if self.mode == 'relay':
                return {'applied':0,'conflicts':0,'blocked':0,'relay':True}
            active=self.sync_collections()
            paths = list(self.store.db.execute('''SELECT DISTINCT heads.collection,heads.path FROM heads
                JOIN applications ON heads.id=applications.id WHERE applications.status!='applied'
                AND NOT EXISTS (SELECT 1 FROM held_versions WHERE held_versions.id=heads.id)
                AND heads.collection IN ('''+(','.join('?' for _ in active) or 'NULL')+')',tuple(active)))
            # A missing or replaced folder stops itself, never the other folders.
            unavailable=set()
            for name in active:
                try:
                    self._collection(name)
                except (OSError,PeerError,ValueError,RuntimeError) as error:
                    unavailable.add(name)
                    self._errors['apply'],self._local_errors['apply']=type(error).__name__,str(error)[:400]
            waiting=len(paths)
            paths=[item for item in paths if item[0] not in unavailable]
            waiting-=len(paths)
            paths=[item for item in paths if not self._unshared(*item)]
            held = self._guard_deletions(paths)
            # Blocked paths must not consume every pass of the local worker.
            # Keep parent/child ordering within each pass and rotate the start.
            paths.sort(key=lambda item:(self.store.heads(*item)[0]['kind']=='deleted',
                -len(item[1].split('/')) if self.store.heads(*item)[0]['kind']=='deleted' else len(item[1].split('/')),item))
            applied,conflicts,blocked = 0,0,waiting
            if len(paths) > max_entries:
                start = getattr(self, '_apply_cursor', 0) % len(paths)
                self._apply_cursor = (start + max_entries) % len(paths)
                paths = paths[start:] + paths[:start]
            else:
                self._apply_cursor = 0
            for collection,path in paths[:max_entries]:
                if collection not in self.sync_collections() or not self.collections[collection]['root'] or self._excluded(collection,path):
                    continue
                if self.paused[collection]:
                    blocked += 1
                    continue
                heads = self.store.heads(collection,path)
                if any(head['id'] in held for head in heads):
                    blocked += 1
                    continue
                if len({(v['kind'],v['digest'],v['size']) for v in heads}) != 1:
                    conflicts += 1
                    continue
                if all(self.store.db.execute('SELECT status FROM applications WHERE id=?',(v['id'],)).fetchone()[0]=='applied' for v in heads):
                    continue
                clock = {}
                for head in heads:
                    for device,counter in head['clock'].items():
                        clock[device] = max(clock.get(device,0),counter)
                try:
                    if self._apply(heads[0],clock):
                        applied += 1
                    else:
                        blocked += 1
                except (OSError,PeerError,ValueError,RuntimeError) as error:
                    blocked += 1
                    if not self.paused[collection]:
                        self._errors['apply'] = type(error).__name__
                        self._local_errors['apply']=(str(error)+(': '+path if isinstance(error,CaseCollision) else ''))[:400]
                    if self.platform and isinstance(error,getattr(self.platform,'StaleFile',())):
                        self._observe(collection,path)
            if not blocked:
                self._errors.pop('apply',None)
                self._local_errors.pop('apply',None)
            return {'applied':applied,'conflicts':conflicts,'blocked':blocked,'relay':False}

    def set_paused(self, collection, paused):
        with self.lock:
            self._collection(collection)
            if type(paused) is not bool:
                raise PeerError('Pause state must be boolean')
            with self.store.db:
                self.store.db.execute('INSERT OR REPLACE INTO metadata VALUES(?,?)',('paused:'+collection,json.dumps(paused)))
            self.paused[collection]=paused
            self.progress[collection]['phase']='paused' if paused else ('scanning' if collection in self._scans else 'not-scanned')
            return {'collection':collection,'paused':paused}

    def _guard_deletions(self, paths):
        policy = self.config.get('deletion_guard',{})
        maximum,fraction = policy.get('max_count',100),policy.get('max_fraction',0.1)
        if type(maximum) is not int or maximum < 0 or not isinstance(fraction,(int,float)) or not 0 <= fraction <= 1:
            raise PeerError('Invalid deletion guard thresholds')
        held = set()
        for collection in self.collections:
            if self.paused[collection] or collection not in self.sync_collections():
                continue
            candidates = []
            for name,path in paths:
                if name != collection:
                    continue
                heads = self.store.heads(name,path)
                baseline = self.store.installed(name,path)
                if not baseline or baseline['kind']=='deleted' or any(v['kind']!='deleted' for v in heads):
                    continue
                unapproved = [v for v in heads if not self.store.db.execute('SELECT 1 FROM deletion_approvals WHERE id=?',(v['id'],)).fetchone()]
                if unapproved:
                    try:
                        current=self._entry(collection,path)
                        if current['kind']!=baseline['kind'] or current['stat']!=baseline.get('stat'):
                            self._observe(collection,path)
                            continue
                    except (OSError,PeerError,ValueError,RuntimeError) as error:
                        # A target that cannot be checked cannot be counted by
                        # this guard, so its deletion waits for a later pass.
                        self._errors['apply'],self._local_errors['apply']=type(error).__name__,str(error)[:400]
                        held.update(v['id'] for v in heads)
                        continue
                    current['digest']=baseline.get('digest')
                    candidates.append({'collection':collection,'path':path,'ids':sorted(v['id'] for v in heads),
                        'expected':current})
            if not candidates:
                continue
            total=self.store.db.execute('''SELECT count(*) FROM installed WHERE collection=?
                AND instr(value,'"kind":"deleted"')=0 AND NOT '''+GIT_PATH_SQL,(collection,)).fetchone()[0]
            requires_review = any(self.store.db.execute(
                'SELECT 1 FROM review_required WHERE id=?',(identity,)).fetchone()
                for item in candidates for identity in item['ids'])
            if requires_review or len(candidates)>maximum or len(candidates)>total*fraction:
                value = {'collection':collection,'deletions':candidates,'total_entries':total,'created_at':int(time.time())}
                identity = hashlib.sha256(canonical([collection,candidates])).hexdigest()
                with self.store.db:
                    self.store.db.execute('INSERT OR REPLACE INTO held_deletions VALUES(?,?,?)',(identity,canonical(value).decode(),'held'))
                    for deletion in candidates:
                        for version_id in deletion['ids']:
                            self.store.db.execute('INSERT OR REPLACE INTO held_versions VALUES(?,?,?,?)',
                                (version_id,identity,collection,deletion['path']))
                held.update(identity for item in candidates for identity in item['ids'])
        return held

    def approve_deletions(self, batch_id):
        with self._filesystem_lock,self.lock:
            row = self.store.db.execute("SELECT value FROM held_deletions WHERE id=? AND status='held'",(batch_id,)).fetchone()
            if not row:
                raise PeerError('Unknown held deletion batch')
            value = json.loads(row[0])
            if value['collection'] not in self.sync_collections():
                raise PeerError('Deletion approval requires a sync collection')
            for deletion in value['deletions']:
                if sorted(v['id'] for v in self.store.heads(deletion['collection'],deletion['path'])) != deletion['ids']:
                    raise PeerError('Deletion versions changed; review a new batch')
                if self._entry(deletion['collection'],deletion['path'],hash_content=True) != deletion['expected']:
                    self._observe(deletion['collection'],deletion['path'])
                    with self.store.db:
                        self.store.db.execute("UPDATE held_deletions SET status='obsolete' WHERE id=?",(batch_id,))
                        self.store.db.execute('DELETE FROM held_versions WHERE batch=?',(batch_id,))
                    raise PeerError('Deletion target changed; preserving the new local edit')
            with self.store.db:
                for deletion in value['deletions']:
                    for identity in deletion['ids']:
                        self.store.db.execute('DELETE FROM review_required WHERE id=?',(identity,))
                        self.store.db.execute('INSERT OR REPLACE INTO deletion_approvals VALUES(?,?)',(identity,canonical(deletion).decode()))
                self.store.db.execute("UPDATE held_deletions SET status='approved' WHERE id=?",(batch_id,))
                self.store.db.execute('DELETE FROM held_versions WHERE batch=?',(batch_id,))
            return self.apply_pending()

    def offer(self, peer, versions):
        """Accept every version, or raise when one cannot be kept here."""
        with self.lock:
            for version in versions:
                self.store.validate_version(version)
                if version['collection'] not in self.sync_collections() or self._unshared(version['collection'],version['path']):
                    raise PeerError('Unpaired or excluded collection path')
            return self.store.offer(peer,versions,self.sync_collections())

    def offer_partial(self, peer, versions):
        """Accept what this device keeps and name each version it declines.

        A malformed version still rejects the whole offer. Case collisions are
        accepted: their content is saved here and waits for a rename.
        """
        if not isinstance(versions,list) or len(versions)>MAX_VERSIONS:
            raise PeerError('Version batch exceeds bound')
        with self.lock:
            accepted,refused=[],[]
            for version in versions:
                self.store.validate_version(version)
                reason=None
                try:
                    if version['collection'] not in self.sync_collections():
                        reason='unavailable'
                    elif self._unshared(version['collection'],version['path']):
                        reason='excluded'
                except (OSError,PeerError):
                    reason='unavailable'
                if reason:
                    refused.append({'id':version['id'],'reason':reason})
                else:
                    accepted.append(version)
            return (self.store.offer(peer,accepted,self.sync_collections()) if accepted else []),refused

    def accept(self, peer, ids):
        with self.lock:
            if not isinstance(ids,list) or len(ids)>MAX_VERSIONS:
                raise PeerError('Invalid receipt batch')
            active=self.sync_collections()
            for identity in ids:
                if not isinstance(identity,str) or not re.fullmatch('[0-9a-f]{64}',identity):
                    raise PeerError('Invalid version ID')
                row=self.store.db.execute('SELECT value FROM incoming WHERE peer=? AND id=?',
                    (peer,identity)).fetchone() or self.store.db.execute('SELECT value FROM versions WHERE id=?',
                    (identity,)).fetchone()
                if row and json.loads(row[0])['collection'] not in active:
                    raise PeerError('Unpaired collection cannot accept sync versions')
            receipts = self.store.accept(peer,ids)
            return {'received':receipts,'applied':self.store.applied_ids(peer)}

    def confirmed(self, peer):
        """Whether both sides ever proved they hold the same pairing key."""
        return peer in self._capabilities or peer in self._contacts

    def note_contact(self, peer):
        """Remember an authenticated request, for devices only they can reach."""
        if peer in self._contacts:
            return
        with self.lock, self.store.db:
            self.store.db.execute('INSERT OR REPLACE INTO metadata VALUES(?,?)',('contact:'+peer,str(int(time.time()))))
            self._contacts.add(peer)

    def sync_once(self, peer_id):
        from peer_transport import PeerClient
        if peer_id not in self.store.peers:
            raise PeerError('Unknown paired peer')
        client = PeerClient(self,peer_id)
        try:
            result = client.exchange()
            self._errors.pop(peer_id,None)
            self._retry[peer_id] = {'failures':0,'retry_at':0}
        except (OSError,PeerError,ValueError) as error:
            previous = self._retry.get(peer_id,{'failures':0})['failures']+1
            retry_at = time.time()+min(300,2**min(previous,8))
            self._retry[peer_id] = {'failures':previous,'retry_at':retry_at}
            self._errors[peer_id] = type(error).__name__
            result = {'received':0,'receipts':0,'applied':0,'waiting':True,'error':type(error).__name__,'retry_at':retry_at}
        return result

    def cancel_transfers(self):
        """Stop between bounded HTTP requests/chunks; current request <= timeout."""
        self._cancel.set()

    def resume_transfers(self):
        if self._closed:
            raise PeerError('Engine is closed')
        self._cancel.clear()

    pull_push = sync_once

    def serve(self, host='127.0.0.1', port=0):
        from peer_transport import PeerServer
        server = PeerServer(self,host,port)
        self._servers.append(server)
        server.start()
        return server

    def resolve_conflict(self, collection, path, version_id=None, *, deleted=False, expected_versions=None):
        with self._filesystem_lock,self.lock:
            if collection not in self.sync_collections():
                raise PeerError('Conflict resolution requires a sync collection')
            relative_path(path)
            before = self.store.heads(collection,path)
            if self._observe(collection,path) or self.store.heads(collection,path) != before:
                raise PeerError('A local file changed. Review the current versions before choosing.')
            heads = before
            if expected_versions is not None and (not isinstance(expected_versions, list)
                    or not all(isinstance(value, str) for value in expected_versions)
                    or sorted(expected_versions) != sorted(head['id'] for head in heads)):
                raise PeerError('The file versions changed. Review the current versions before choosing.')
            if not heads:
                raise PeerError('No versions exist for this path')
            chosen = next((v for v in heads if v['id'] == version_id),None)
            if not deleted and chosen is None:
                raise PeerError('Choose one of the current preserved conflict versions')
            previous = self._entry(collection,path,hash_content=True)
            installed = self.store.installed(collection,path)
            if (installed and not self._same_value(previous,installed)) or (not installed and previous['kind']!='deleted'):
                raise PeerError('A local file changed. Review the current versions before choosing.')
            version = self.store.local_version(collection,path,'deleted' if deleted else chosen['kind'],
                None if deleted else chosen['digest'],0 if deleted else chosen['size'],resolve=True)
            # A resolution is a pending filesystem mutation, not an installed
            # edit. Restore the old baseline for stale-target protection.
            with self.store.db:
                baseline = {'kind':previous['kind'],'digest':previous['digest'],'size':previous['size'],'stat':previous['stat'],
                            'id':version['id'],'clock':version['clock']}
                self.store.set_installed(collection,path,baseline)
                self.store.db.execute("UPDATE applications SET status='received' WHERE id=?",(version['id'],))
                self.store.refresh_path(collection,path)
            result = self.apply_pending()
            return {'version':version['id'],**result}

    def restore_trash(self, record_id, target=None):
        with self._filesystem_lock,self.lock:
            record = next((r for r in self.store.trash_records() if r['id']==record_id),None)
            if not record:
                raise PeerError('Unknown retained trash record')
            collection = record['collection']
            if collection not in self.sync_collections():
                raise PeerError('Trash restore requires a sync collection')
            path = relative_path(target or record['path'])
            current = self._entry(collection,path,hash_content=True)
            if current['kind'] != 'deleted':
                raise PeerError('Restore target already exists; choose a new path')
            source = self.store.trash / record['payload']
            # Legacy root record.json payloads collided with their metadata.
            if (record['path'].casefold() == 'record.json' and
                    source.parent == self.store.trash / collection / record_id and
                    self.store.object_valid(record['digest'],record['size'])):
                source = self.store.object_path(record['digest'])
            if source.is_symlink() or digest_file(source) != record['digest']:
                raise PeerError('Trash content changed; preserving it for review')
            digest,size,identity = self.store.capture(source)
            version = self.store.local_version(collection,path,'file',digest,size,resolve=True)
            with self.store.db:
                self.store.set_installed(collection,path,{'kind':'deleted','digest':None,'size':0,'stat':None,
                    'id':version['id'],'clock':version['clock']})
                self.store.db.execute("UPDATE applications SET status='received' WHERE id=?",(version['id'],))
                self.store.refresh_path(collection,path)
            result = self.apply_pending()
            if self._entry(collection,path,hash_content=True)['digest'] != digest:
                raise PeerError('Restore remains pending; target changed')
            return {'restored':path,'version':version['id'],**result}

    def purge_trash(self, now=None, expired_only=True, record_ids=None):
        with self._filesystem_lock,self.lock:
            result=self.store.purge_trash(now=now,expired_only=expired_only,record_ids=record_ids)
            result['garbage_collection']=self.store.collect_garbage(now=now)
            return result

    def collect_garbage(self, now=None):
        with self._filesystem_lock,self.lock:
            return self.store.collect_garbage(now=now)

    def held_page(self, *, limit=100, offset=0):
        self._pagination(limit, offset)
        with self.lock:
            ordinary = self.sync_collections()
            selected = ','.join('?' for _ in ordinary) or 'NULL'
            return [{'id':row[0], **json.loads(row[1])} for row in self.store.db.execute(
                "SELECT id,value FROM held_deletions WHERE status='held' AND EXISTS "
                "(SELECT 1 FROM held_versions WHERE batch=held_deletions.id AND collection IN ("
                + selected + ")) ORDER BY id LIMIT ? OFFSET ?", (*ordinary,limit,offset))]

    def list_conflicts(self, *, limit=100, offset=0):
        self._pagination(limit,offset)
        with self.lock:
            active=self.sync_collections()
            return [{'collection':collection,'path':path,'versions':self._conflict_versions(collection,path)}
                    for collection,path in self.store.db.execute('''SELECT collection,path FROM path_status
                    WHERE conflict=1 AND NOT '''+GIT_PATH_SQL+''' AND collection IN ('''+(','.join('?' for _ in active) or 'NULL')+
                    ') ORDER BY collection,path LIMIT ? OFFSET ?',(*active,limit,offset))]

    def _conflict_versions(self, collection, path):
        """Heads plus what this device knows about each: is it the file here, and when it arrived."""
        installed=(self.store.installed(collection,path) or {}).get('id')
        saved=lambda digest: self.store.db.execute(
            'SELECT created_at FROM object_catalog WHERE digest=?',(digest,)).fetchone() if digest else None
        return [{**head,'here':head['id']==installed,'saved_at':(saved(head['digest']) or (None,))[0]}
                for head in self.store.heads(collection,path)]

    def list_trash(self, *, limit=100, offset=0):
        self._pagination(limit,offset)
        with self.lock:
            return self.store.trash_records(limit=limit,offset=offset)

    @staticmethod
    def _pagination(limit, offset):
        if type(limit) is not int or not 1<=limit<=1000 or type(offset) is not int or offset<0:
            raise PeerError('Invalid pagination')

    def record_payload(self, direction, size, started):
        elapsed = time.monotonic() - started
        with self.lock:
            totals = self.payload_stats[direction]
            totals['bytes'] += size
            totals['seconds'] += elapsed
            totals['last'] = int(time.time())

    def _activity(self):
        files = []
        for raw, in self.store.db.execute('SELECT value FROM versions ORDER BY seq DESC LIMIT 12'):
            version = json.loads(raw)
            files.append({key: version[key] for key in ('collection', 'path', 'kind', 'size')})
        return {**{name: dict(values) for name, values in self.payload_stats.items()}, 'files': files}

    def status(self, include_records=True, *, limit=100, offset=0):
        self._pagination(limit,offset)
        with self.lock:
            ordinary=self.sync_collections()
            selected=','.join('?' for _ in ordinary) or 'NULL'
            conflict_count,pending_apply=self.store.db.execute('''SELECT coalesce(sum(conflict),0),coalesce(sum(pending),0)
                FROM path_status WHERE NOT '''+GIT_PATH_SQL+' AND collection IN ('+selected+')',tuple(ordinary)).fetchone()
            trash_count=self.store.db.execute("SELECT count(*) FROM trash WHERE state='retained'").fetchone()[0]
            held_filter="status='held' AND EXISTS (SELECT 1 FROM held_versions WHERE batch=held_deletions.id AND collection IN ("+selected+'))'
            held_count=self.store.db.execute('SELECT count(*) FROM held_deletions WHERE '+held_filter,tuple(ordinary)).fetchone()[0]
            conflicts=self.list_conflicts(limit=limit,offset=offset) if include_records else []
            peers = {}
            for peer in self.store.peers:
                shared=ordinary&set(self._capabilities.get(peer,{}).get('collections',ordinary))
                waiting = self.store.pending_count(peer,collections=shared)
                received = self.store.db.execute('SELECT count(*) FROM receipts WHERE peer=?',(peer,)).fetchone()[0]
                applied = self.store.db.execute('SELECT count(*) FROM receipts WHERE peer=? AND applied=1',(peer,)).fetchone()[0]
                peers[peer] = {'pending':waiting,'received':received,'applied':applied,
                    'waiting':waiting > 0,'confirmed':self.confirmed(peer),'error':self._errors.get(peer),
                    'refused':self.store.refused_count(peer,collections=shared),
                    'unshared_collections':sorted(ordinary-set(self._capabilities.get(peer,{}).get('collections',ordinary))),
                    **self._retry.get(peer,{})}
            usage = self.store.storage_usage()
            vault_status=self.archive_status(limit=limit,offset=offset,include_records=include_records)
            archive_count=self.store.vault.list(1,0)['total']
            return {'device_id':self.device_id,'mode':self.mode,'peers':peers,'activity':self._activity(),'pending_apply':pending_apply,
                'collections':[{'id':name,'mode':value['mode'],'sender_bridge':value['sender_bridge']}
                    for name,value in self.collections.items()],
                'archives':self.list_archives(limit=limit,offset=offset) if include_records else [],
                'archive_count':archive_count,'archive_pending_count':vault_status['pending_count'],
                'archive_captured_count':vault_status['captured_count'],'archive_archived_count':vault_status['archived_count'],
                'archive_targets_pending':vault_status['targets_pending'],
                'archive_discovery_pending_count':vault_status['discovery_pending_count'],
                'archive_discovery_unavailable_count':vault_status['discovery_unavailable_count'],
                'archive_discovery':vault_status['discovery_records'],
                'archive_scan_retries':vault_status['scan_retries'],
                'archive_scan_retry_count':vault_status['scan_retry_count'],
                'archive_scan_retry_counts':{name:count for name,count in self.store.db.execute(
                    'SELECT collection,count(*) FROM archive_scan_retries GROUP BY collection')},
                'archive_source_issues':{name:{'count':count,'issues':[
                    {'path':path,'error':error} for path,error in self.store.db.execute(
                        "SELECT path,error FROM vault_discovery WHERE collection=? AND state='source_unavailable' ORDER BY path LIMIT 8",(name,))]}
                    for name,count in self.store.db.execute(
                        "SELECT collection,count(*) FROM vault_discovery WHERE state='source_unavailable' GROUP BY collection")},
                'paused':dict(self.paused),
                'conflicts':conflicts,'conflict_count':conflict_count,
                'trash':self.list_trash(limit=limit,offset=offset) if include_records else [],'trash_count':trash_count,'bridge_bytes':usage,
                'held_deletions':self.held_page(limit=limit,offset=offset) if include_records else [],
                'held_deletion_count':held_count,'records_limit':limit,'records_offset':offset,
                'storage_available':shutil.disk_usage(self.store.root).free,'storage_budget_bytes':self.store.storage_budget_bytes,
                'progress':{k:dict(v) for k,v in self.progress.items()},'errors':dict(self._errors),
                'local_errors':{**self._local_errors,**{
                    'archive-scan:'+name:str(count)+' archive scan(s) awaiting automatic retry'
                    for name,count in self.store.db.execute('SELECT collection,count(*) FROM archive_scan_retries GROUP BY collection')}}}
