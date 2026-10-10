"""Portable durable peer journal, immutable content, and recoverable trash.

The database and pairing keys are private. Payloads live under the user's
selected Syncslop/bridge and Syncslop/trash directories. No receipt is issued
until all immutable bytes and the incoming version are durably committed.
"""
from contextlib import contextmanager
import hashlib
import json
import os
from peer_platform import stat_path, stat_read
from pathlib import Path, PurePosixPath
import re
import shutil
import sqlite3
import stat
import threading
import time
import uuid

CHUNK_BYTES = 1024 * 1024
RETENTION_SECONDS = 30 * 86400
MAX_VERSIONS = 128
MAX_METADATA_BYTES = 512 * 1024
NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}')
SHA = re.compile(r'[0-9a-f]{64}')


class PeerError(Exception):
    pass


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode()


def identifier(value, label='identifier'):
    if not isinstance(value, str) or not NAME.fullmatch(value):
        raise PeerError(f'Invalid {label}')
    return value


def relative_path(value):
    if not isinstance(value, str) or not value or len(value.encode('utf-8')) > 4096:
        raise PeerError('Invalid relative path')
    path = PurePosixPath(value)
    if path.is_absolute() or path.as_posix() != value or any(p in ('', '.', '..') for p in path.parts):
        raise PeerError('Invalid relative path')
    reserved = {'CON', 'PRN', 'AUX', 'NUL','CONIN$','CONOUT$', *(f'COM{i}' for i in range(1, 10)), *(f'LPT{i}' for i in range(1, 10)),
                *(prefix+i for prefix in ('COM','LPT') for i in '¹²³')}
    for part in path.parts:
        if (any(ord(c) < 32 or c in '\\:<>"|?*' or 0xD800<=ord(c)<=0xDFFF for c in part)
                or part.endswith(('.', ' ')) or part.split('.')[0].upper() in reserved
                or len(part.encode('utf-8'))>255 or len(part.encode('utf-16-le'))//2>255):
            raise PeerError('Path is not portable across paired devices')
    return value


def digest_file(path, cancellation=None):
    digest = hashlib.sha256()
    with open(path, 'rb') as source:
        for chunk in iter(lambda: source.read(CHUNK_BYTES), b''):
            if cancellation and cancellation.is_set():
                raise PeerError('Operation cancelled; durable work remains pending')
            digest.update(chunk)
    return digest.hexdigest()


def stat_key(item):
    return [item.st_dev, item.st_ino, item.st_size, item.st_mtime_ns, item.st_ctime_ns]


def dominates(left, right):
    return all(left.get(key, 0) >= value for key, value in right.items())


def durable_directory(path):
    # The platform adapter supplies Windows FlushFileBuffers semantics when
    # integrated. POSIX fsync is performed here without importing Linux APIs.
    if os.name == 'nt':
        return
    descriptor = os.open(path, os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def ensure_directory(path, private=False):
    path = Path(os.path.abspath(path))
    for part in [*reversed(path.parents), path]:
        if part.exists() or part.is_symlink():
            item = stat_path(part)
            if not stat.S_ISDIR(item.st_mode) or stat.S_ISLNK(item.st_mode) or getattr(item, 'st_file_attributes', 0) & 0x400:
                raise PeerError('Directory must not traverse symlinks or reparse points')
        else:
            part.mkdir(mode=0o700 if private else 0o755)
            durable_directory(part.parent)
    if private and os.name != 'nt':
        os.chmod(path, 0o700)
    return path


class _FallbackLease:
    """A held OS lock, never a PID-file approximation or stale lock timeout."""
    def __init__(self, path):
        self.file = open(path,'a+b')
        try:
            if os.name == 'nt':
                import msvcrt
                self.file.seek(0)
                if self.file.read(1) == b'':
                    self.file.write(b'0')
                    self.file.flush()
                self.file.seek(0)
                msvcrt.locking(self.file.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(self.file.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BaseException:
            self.file.close()
            raise

    def close(self):
        self.file.close()


class PeerStore:
    def __init__(self, config, *, platform=None, fault_hook=None):
        self._closed=False
        try:
            self._initialize(config,platform=platform,fault_hook=fault_hook)
        except BaseException:
            self.close()
            raise

    def _initialize(self, config, *, platform=None, fault_hook=None):
        self.config = dict(config)
        self.platform, self.fault_hook = platform, fault_hook
        self.mutex = threading.RLock()
        self._object_cache = {}
        self._usage_bytes = None
        self.cancellation=None
        self.private = ensure_directory(config['private_dir'], True)
        if platform and hasattr(platform,'make_private_directory'):
            platform.make_private_directory(self.private)
        self.secrets = ensure_directory(config.get('secrets_dir',self.private/'secrets'),True)
        if platform and hasattr(platform,'make_private_directory'):
            platform.make_private_directory(self.secrets)
        lock_path = self.private / 'engine.lock'
        if lock_path.is_symlink():
            raise PeerError('Instance lock cannot be a symlink')
        if platform:
            self.lease = platform.exclusive_lock(lock_path)
            self.lease.__enter__()
        else:
            try:
                self.lease = _FallbackLease(lock_path)
            except OSError as error:
                raise PeerError('Another process owns this device state') from error
        self.root = Path(os.path.abspath(config['syncslop_root']))
        if self.private == self.root or self.private in self.root.parents or self.root in self.private.parents:
            raise PeerError('Private state and selected Syncslop directory must be separate')
        if self.secrets == self.root or self.secrets in self.root.parents or self.root in self.secrets.parents:
            raise PeerError('Pairing secrets and selected Syncslop directory must be separate')
        self.max_object_bytes = config.get('max_object_bytes', 1024 ** 4)
        self.storage_budget_bytes = config.get('storage_budget_bytes')
        if type(self.max_object_bytes) is not int or self.max_object_bytes < 0:
            raise PeerError('Invalid object limit')
        if self.storage_budget_bytes is not None and (type(self.storage_budget_bytes) is not int or self.storage_budget_bytes < 0):
            raise PeerError('Invalid storage budget')
        database = self.private / 'peer.sqlite3'
        if database.is_symlink():
            raise PeerError('Database cannot be a symlink')
        self.db = sqlite3.connect(database, timeout=30, check_same_thread=False)
        if os.name != 'nt':
            os.chmod(database, 0o600)
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA synchronous=FULL')
        self.db.execute('PRAGMA foreign_keys=ON')
        self.db.executescript('''
          CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS versions(seq INTEGER PRIMARY KEY AUTOINCREMENT,id TEXT UNIQUE NOT NULL,
            collection TEXT NOT NULL,path TEXT NOT NULL,value TEXT NOT NULL);
          CREATE INDEX IF NOT EXISTS version_paths ON versions(collection,path);
          CREATE TABLE IF NOT EXISTS heads(collection TEXT,path TEXT,id TEXT REFERENCES versions(id),
            PRIMARY KEY(collection,path,id));
          CREATE TABLE IF NOT EXISTS installed(collection TEXT,path TEXT,value TEXT NOT NULL,
            PRIMARY KEY(collection,path));
          CREATE TABLE IF NOT EXISTS receipts(peer TEXT,id TEXT REFERENCES versions(id),applied INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(peer,id));
          CREATE TABLE IF NOT EXISTS incoming(peer TEXT,id TEXT,value TEXT NOT NULL,PRIMARY KEY(peer,id));
          CREATE TABLE IF NOT EXISTS applications(id TEXT PRIMARY KEY REFERENCES versions(id),status TEXT NOT NULL,
            updated INTEGER NOT NULL);
          CREATE TABLE IF NOT EXISTS path_status(collection TEXT,path TEXT,conflict INTEGER,pending INTEGER,
            PRIMARY KEY(collection,path));
          CREATE TABLE IF NOT EXISTS object_refs(id TEXT PRIMARY KEY REFERENCES versions(id),digest TEXT,size INTEGER);
          CREATE INDEX IF NOT EXISTS object_digest ON object_refs(digest);
          CREATE TABLE IF NOT EXISTS object_catalog(digest TEXT PRIMARY KEY,size INTEGER,created_at INTEGER,retired_at INTEGER);
          CREATE TABLE IF NOT EXISTS peer_epochs(peer TEXT PRIMARY KEY,joined_seq INTEGER);
          CREATE TABLE IF NOT EXISTS application_notices(peer TEXT,id TEXT,PRIMARY KEY(peer,id));
          CREATE TABLE IF NOT EXISTS trash(id TEXT PRIMARY KEY,collection TEXT,path TEXT,digest TEXT,size INTEGER,
            reason TEXT,deleted_at INTEGER,expires_at INTEGER,payload TEXT,state TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS nonces(peer TEXT,nonce TEXT,expires INTEGER,PRIMARY KEY(peer,nonce));
        ''')
        row=self.db.execute("SELECT value FROM metadata WHERE key='storage_root'").fetchone()
        binding=json.loads(row[0]) if row else None
        if binding:
            if binding['path']!=str(self.root):
                raise PeerError('Syncslop storage location changed; migrate retained storage before selecting it')
            try:
                identity=stat_key(stat_path(self.root))[:2]
            except OSError as error:
                raise PeerError('Syncslop storage root is unavailable; reconnect the original disk') from error
            if identity!=binding['identity'] or self.root.is_symlink():
                raise PeerError('Syncslop storage root was replaced; reconnect the original disk')
            for relative,expected in binding.get('folders',{}).items():
                try:
                    folder=self.root/relative
                    if stat_key(stat_path(folder))[:2]!=expected or folder.is_symlink():
                        raise PeerError('Retained Syncslop storage folder was replaced; reconnect the original disk')
                except OSError as error:
                    raise PeerError('Retained Syncslop storage is unavailable; reconnect the original disk') from error
        self.root=ensure_directory(self.root)
        self.bridge=ensure_directory(self.root/'bridge')
        self.objects=ensure_directory(self.bridge/'objects')
        self.staging=ensure_directory(self.bridge/'staging')
        self.trash=ensure_directory(self.root/'trash')
        with self.db:
            current = self.db.execute("SELECT value FROM metadata WHERE key='device_id'").fetchone()
            requested = config.get('device_id')
            if current:
                self.device_id = current[0]
                if requested and requested != self.device_id:
                    raise PeerError('Device identity differs from durable state')
            else:
                self.device_id = identifier(requested or uuid.uuid4().hex, 'device ID')
                self.db.execute("INSERT INTO metadata VALUES('device_id',?)", (self.device_id,))
                self.db.execute("INSERT INTO metadata VALUES('counter','0')")
        self.peers = {}
        for peer in config.get('peers', []):
            peer_id = identifier(peer['id'], 'peer ID')
            if peer_id == self.device_id or peer_id in self.peers:
                raise PeerError('Duplicate or self peer ID')
            key_file = Path(os.path.abspath(peer['key_file']))
            if not (self.private in key_file.parents or self.secrets in key_file.parents) or key_file.is_symlink():
                raise PeerError('Pairing key must be a regular file inside private state')
            for parent in key_file.parents:
                ancestor=stat_path(parent)
                if not stat.S_ISDIR(ancestor.st_mode) or stat.S_ISLNK(ancestor.st_mode) or getattr(ancestor,'st_file_attributes',0)&0x400:
                    raise PeerError('Pairing key cannot traverse symlinks or reparse points')
            item = stat_path(key_file)
            if not stat.S_ISREG(item.st_mode) or getattr(item, 'st_file_attributes', 0) & 0x400:
                raise PeerError('Pairing key must be a regular private file')
            if os.name != 'nt' and item.st_mode & 0o077:
                raise PeerError('Pairing key permissions must be private (0600)')
            if os.name!='nt' and item.st_uid!=os.getuid():
                raise PeerError('Pairing key must belong to the current user')
            key = key_file.read_bytes()
            if len(key) < 32 or len(key) > 4096:
                raise PeerError('Pairing key length must be 32..4096 bytes')
            self.peers[peer_id] = {**peer, 'key': key}
            with self.db:
                joined=self.db.execute('SELECT coalesce(max(seq),0)+1 FROM versions').fetchone()[0]
                self.db.execute('INSERT OR IGNORE INTO peer_epochs VALUES(?,?)',(peer_id,joined))
        self.root_identity = stat_key(stat_path(self.root))[:2]
        self.storage_identities = {folder:stat_key(stat_path(folder))[:2] for folder in
            (self.bridge,self.objects,self.staging,self.trash)}
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO metadata VALUES('storage_root',?)",
                (canonical({'path':str(self.root),'identity':self.root_identity,
                    'folders':{folder.relative_to(self.root).as_posix():identity
                               for folder,identity in self.storage_identities.items()}}).decode(),))

    def __del__(self):
        # Constructor rejection must release its held OS lease too. Normal
        # ownership uses close/contextmanager; this covers incomplete init.
        try:
            self.close()
        except (OSError,RuntimeError,sqlite3.Error):
            pass

    def close(self):
        if self._closed:
            return
        self._closed=True
        try:
            if getattr(self,'db',None):
                self.db.close()
        finally:
            if getattr(self,'lease',None):
                if self.platform:
                    self.lease.__exit__(None,None,None)
                else:
                    self.lease.close()

    def fault(self, boundary):
        if self.fault_hook:
            self.fault_hook(boundary)

    def fsync_directory(self, path):
        if self.platform:
            self.platform.fsync_directory(path)
        else:
            durable_directory(path)

    def replace(self, source, target):
        if self.platform:
            self.platform.atomic_replace(source, target)
        else:
            os.replace(source, target)
            self.fsync_directory(target.parent)

    def check_roots(self):
        if self.root.is_symlink() or stat_key(stat_path(self.root))[:2] != self.root_identity:
            raise PeerError('Selected Syncslop directory was replaced')
        for folder in (self.bridge, self.objects, self.staging, self.trash):
            ensure_directory(folder)
            if folder in self.storage_identities and stat_key(stat_path(folder))[:2] != self.storage_identities[folder]:
                raise PeerError('Bridge or trash storage was replaced')

    def object_path(self, digest):
        if not isinstance(digest, str) or not SHA.fullmatch(digest):
            raise PeerError('Invalid content digest')
        target = self.objects / digest[:2] / digest
        self.check_roots()
        if self.platform:
            target=self.platform.check_real_path(self.objects,digest[:2]+'/'+digest)
        if target.parent.is_symlink() or target.is_symlink() or target.parent.exists() and getattr(stat_path(target.parent),'st_file_attributes',0)&0x400:
            raise PeerError('Object must not be a symlink')
        return target

    def object_valid(self, digest, size, *, verify=True, force=False):
        target = self.object_path(digest)
        try:
            item = stat_path(target)
        except FileNotFoundError:
            return False
        if not stat.S_ISREG(item.st_mode) or item.st_size != size:
            return False
        if not verify:
            return True
        identity=stat_key(item)
        if not force and self._object_cache.get(digest)==identity:
            return True
        verified=digest_file(target,self.cancellation)==digest and stat_key(stat_path(target))==identity
        if verified:
            self._object_cache[digest]=identity
        else:
            self._object_cache.pop(digest,None)
        return verified

    def storage_usage(self):
        if self._usage_bytes is not None:
            return self._usage_bytes
        total = 0
        for root in (self.objects, self.staging, self.trash):
            for current, folders, files in os.walk(root, followlinks=False):
                folders[:] = [name for name in folders if not (Path(current) / name).is_symlink()]
                for name in files:
                    entry = stat_path(Path(current) / name)
                    if stat.S_ISREG(entry.st_mode):
                        total += entry.st_size
        self._usage_bytes=total
        return total

    def adjust_usage(self, change):
        if self._usage_bytes is not None:
            self._usage_bytes=max(0,self._usage_bytes+change)

    def register_object(self, digest, size):
        now=int(time.time())
        with self.db:
            self.db.execute('INSERT OR IGNORE INTO object_catalog VALUES(?,?,?,?)',(digest,size,now,now))

    def require_space(self, size):
        if size < 0 or size > self.max_object_bytes:
            raise PeerError('Object exceeds configured size limit')
        if self.storage_budget_bytes is not None and self.storage_usage() + size > self.storage_budget_bytes:
            raise PeerError('Syncslop storage budget is exhausted; change remains pending')
        if shutil.disk_usage(self.root).free < size + 1024 * 1024:
            raise PeerError('Insufficient disk space; change remains pending')

    def copy_stream(self, source, output):
        for chunk in iter(lambda:source.read(CHUNK_BYTES),b''):
            if self.cancellation and self.cancellation.is_set():
                raise PeerError('Operation cancelled; durable work remains pending')
            output.write(chunk)

    def capture(self, source, *, secure_root=None, relative=None):
        self.check_roots()
        before = stat_path(source)
        if not stat.S_ISREG(before.st_mode):
            raise PeerError('Only regular files become content objects')
        self.require_space(before.st_size)
        temporary = self.staging / ('local-' + uuid.uuid4().hex)
        digest = hashlib.sha256()
        try:
            flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
            reader = secure_root.open_read(relative) if secure_root else os.fdopen(os.open(source,flags),'rb')
            with reader as input_file, open(temporary, 'xb') as output:
                if stat_key(stat_read(input_file)) != stat_key(before):
                    raise PeerError('File changed before capture')
                for chunk in iter(lambda: input_file.read(CHUNK_BYTES), b''):
                    if self.cancellation and self.cancellation.is_set():
                        raise PeerError('Operation cancelled; local change remains pending')
                    output.write(chunk)
                    digest.update(chunk)
                output.flush()
                os.fsync(output.fileno())
                if stat_key(stat_read(input_file)) != stat_key(before):
                    raise PeerError('File changed during capture')
            if stat_key(stat_path(source)) != stat_key(before):
                raise PeerError('File changed during capture')
            value = digest.hexdigest()
            destination = self.object_path(value)
            ensure_directory(destination.parent)
            if self.object_valid(value, before.st_size):
                temporary.unlink()
            else:
                replaced=stat_path(destination).st_size if destination.exists() else 0
                self.replace(temporary, destination)
                self.adjust_usage(before.st_size-replaced)
            self.register_object(value,before.st_size)
            self.fault('object_committed')
            return value, before.st_size, stat_key(before)
        finally:
            temporary.unlink(missing_ok=True)

    def validate_version(self, version):
        if not isinstance(version, dict) or set(version) != {'id','collection','path','kind','digest','size','clock','origin'}:
            raise PeerError('Invalid version metadata')
        identifier(version['collection'], 'collection ID')
        relative_path(version['path'])
        identifier(version['origin'], 'origin device ID')
        if version['kind'] not in ('file', 'directory', 'deleted'):
            raise PeerError('Invalid version kind')
        if type(version['size']) is not int or not 0 <= version['size'] <= self.max_object_bytes:
            raise PeerError('Invalid version size')
        if version['kind'] == 'file':
            if not isinstance(version['digest'], str) or not SHA.fullmatch(version['digest']):
                raise PeerError('Invalid file digest')
        elif version['digest'] is not None or version['size'] != 0:
            raise PeerError('Invalid non-file version')
        clock = version['clock']
        if not isinstance(clock, dict) or not 1 <= len(clock) <= 128:
            raise PeerError('Invalid causal clock')
        for device, counter in clock.items():
            identifier(device, 'clock device')
            if type(counter) is not int or not 1 <= counter <= 2**63-1:
                raise PeerError('Invalid causal counter')
        if version['origin'] not in clock:
            raise PeerError('Clock must include origin')
        expected = hashlib.sha256(canonical({k:v for k,v in version.items() if k != 'id'})).hexdigest()
        if version['id'] != expected:
            raise PeerError('Version identity does not match metadata')
        return version

    def heads(self, collection, path):
        return [json.loads(row[0]) for row in self.db.execute('''SELECT value FROM versions JOIN heads
            ON versions.id=heads.id WHERE heads.collection=? AND heads.path=? ORDER BY versions.id''', (collection,path))]

    def installed(self, collection, path):
        row = self.db.execute('SELECT value FROM installed WHERE collection=? AND path=?', (collection,path)).fetchone()
        return json.loads(row[0]) if row else None

    def set_installed(self, collection, path, value):
        self.db.execute('INSERT OR REPLACE INTO installed VALUES(?,?,?)', (collection,path,canonical(value).decode()))

    def _insert_version(self, version):
        if self.db.execute('SELECT 1 FROM versions WHERE id=?', (version['id'],)).fetchone():
            return False
        self.db.execute('INSERT INTO versions(id,collection,path,value) VALUES(?,?,?,?)',
                        (version['id'],version['collection'],version['path'],canonical(version).decode()))
        if version['kind']=='file':
            self.db.execute('INSERT INTO object_refs VALUES(?,?,?)',(version['id'],version['digest'],version['size']))
        heads = self.heads(version['collection'],version['path'])
        if any(head['clock']==version['clock'] and head['id']!=version['id'] for head in heads):
            raise PeerError('Origin reused a causal clock for different data')
        superseded = any(dominates(head['clock'],version['clock']) for head in heads)
        for head in heads:
            if dominates(version['clock'],head['clock']):
                self.db.execute('DELETE FROM heads WHERE id=?', (head['id'],))
                self.db.execute("UPDATE applications SET status='superseded' WHERE id=? AND status='received'",(head['id'],))
        if not superseded:
            self.db.execute('INSERT INTO heads VALUES(?,?,?)', (version['collection'],version['path'],version['id']))
        self.db.execute('INSERT INTO applications VALUES(?,?,?)', (version['id'],'superseded' if superseded else 'received',int(time.time())))
        affected={v['digest'] for v in [version,*heads] if v['kind']=='file'}
        for digest in affected:
            active=self.db.execute('SELECT 1 FROM heads JOIN object_refs ON heads.id=object_refs.id WHERE digest=? LIMIT 1',(digest,)).fetchone()
            self.db.execute('UPDATE object_catalog SET retired_at=? WHERE digest=?',(None if active else int(time.time()),digest))
        self.refresh_path(version['collection'],version['path'])
        return True

    def refresh_path(self, collection, path):
        heads=self.heads(collection,path)
        conflicts=int(len({(v['kind'],v['digest'],v['size']) for v in heads})>1)
        pending=sum(self.db.execute('SELECT status FROM applications WHERE id=?',(v['id'],)).fetchone()[0]!='applied' for v in heads)
        self.db.execute('INSERT OR REPLACE INTO path_status VALUES(?,?,?,?)',(collection,path,conflicts,pending))

    def local_version(self, collection, path, kind, digest=None, size=0, stat_identity=None, *, resolve=False):
        if kind == 'file' and not self.object_valid(digest, size):
            raise PeerError('Local version lacks verified durable content')
        clock = {}
        baseline = self.installed(collection,path)
        observed = self.heads(collection,path) if resolve else []
        if not resolve and baseline:
            if 'clock' in baseline:
                observed = [{'clock':baseline['clock']}]
            else:
                row = self.db.execute('SELECT value FROM versions WHERE id=?', (baseline['id'],)).fetchone()
                observed = [json.loads(row[0])] if row else []
        for version in observed:
            for device, counter in version['clock'].items():
                clock[device] = max(clock.get(device,0),counter)
        with self.db:
            count = int(self.db.execute("SELECT value FROM metadata WHERE key='counter'").fetchone()[0]) + 1
            clock[self.device_id] = max(count,clock.get(self.device_id,0)+1)
            self.db.execute("UPDATE metadata SET value=? WHERE key='counter'", (str(clock[self.device_id]),))
            version = {'collection':collection,'path':path,'kind':kind,'digest':digest,'size':size,
                       'clock':clock,'origin':self.device_id}
            version['id'] = hashlib.sha256(canonical(version)).hexdigest()
            self.validate_version(version)
            self._insert_version(version)
            self.set_installed(collection,path,{'kind':kind,'digest':digest,'size':size,'stat':stat_identity,
                                               'id':version['id'],'clock':clock})
            self.db.execute("UPDATE applications SET status='applied' WHERE id=?", (version['id'],))
            self.refresh_path(collection,path)
        self.fault('version_committed')
        return version

    def offer(self, peer, versions, allowed_collections):
        if len(versions) > MAX_VERSIONS or len(canonical(versions)) > MAX_METADATA_BYTES:
            raise PeerError('Version batch exceeds bound')
        missing = {}
        with self.db:
            for version in versions:
                self.validate_version(version)
                if version['collection'] not in allowed_collections:
                    raise PeerError('Unpaired collection')
                self.db.execute('INSERT OR REPLACE INTO incoming VALUES(?,?,?)', (peer,version['id'],canonical(version).decode()))
                if version['kind'] == 'file' and not self.object_valid(version['digest'],version['size']):
                    missing[version['digest']] = version['size']
        self.fault('offer_committed')
        return [{'digest':digest,'size':size,'offset':self.upload_offset(digest,size)} for digest,size in missing.items()]

    def upload_offset(self, digest, size):
        target = self.staging / (digest + '.part')
        if target.is_symlink():
            raise PeerError('Upload staging path cannot be a symlink')
        if self.object_valid(digest,size):
            return size
        current = stat_path(target).st_size if target.exists() else 0
        if current > size:
            raise PeerError('Invalid upload checkpoint')
        if target.exists() and current == size:
            # A process can stop after fsync of the final chunk and before
            # object promotion. Recover that checkpoint before advertising a
            # complete offset; otherwise the sender would skip the last chunk
            # while the receiver still had no acknowledgeable object.
            if digest_file(target) != digest:
                target.unlink()
                self.adjust_usage(-current)
                self.fsync_directory(target.parent)
                return 0
            destination = self.object_path(digest)
            ensure_directory(destination.parent)
            replaced=stat_path(destination).st_size if destination.exists() else 0
            self.replace(target,destination)
            self.adjust_usage(-replaced)
            self.register_object(digest,size)
        return current

    def upload(self, peer, digest, size, offset, chunk):
        if not SHA.fullmatch(digest) or type(size) is not int or type(offset) is not int or len(chunk) > CHUNK_BYTES:
            raise PeerError('Invalid object chunk')
        if offset < 0 or size < 0 or offset + len(chunk) > size:
            raise PeerError('Invalid object range')
        authorized = any(v['digest'] == digest and v['size'] == size for (raw,) in self.db.execute(
            'SELECT value FROM incoming WHERE peer=?', (peer,)) for v in [json.loads(raw)])
        if not authorized:
            raise PeerError('Object was not offered by this peer')
        current = self.upload_offset(digest,size)
        if current == size and self.object_valid(digest,size):
            return {'offset':size,'complete':True}
        if offset != current:
            return {'offset':current,'complete':False}
        self.require_space(len(chunk))
        staging = self.staging / (digest + '.part')
        with open(staging, 'ab') as target:
            target.write(chunk)
            target.flush()
            os.fsync(target.fileno())
        self.fsync_directory(staging.parent)
        self.adjust_usage(len(chunk))
        self.fault('chunk_committed')
        current += len(chunk)
        if current == size:
            if digest_file(staging) != digest:
                staging.unlink()
                self.adjust_usage(-current)
                self.fsync_directory(staging.parent)
                raise PeerError('Uploaded object digest mismatch')
            destination = self.object_path(digest)
            ensure_directory(destination.parent)
            replaced=stat_path(destination).st_size if destination.exists() else 0
            self.replace(staging,destination)
            self.adjust_usage(-replaced)
            self.register_object(digest,size)
            self.fault('object_committed')
        return {'offset':current,'complete':current == size}

    def accept(self, peer, ids):
        if not isinstance(ids,list) or len(ids) > MAX_VERSIONS:
            raise PeerError('Invalid receipt batch')
        versions = []
        for identity in ids:
            if not isinstance(identity,str) or not SHA.fullmatch(identity):
                raise PeerError('Invalid version ID')
            row = self.db.execute('SELECT value FROM incoming WHERE peer=? AND id=?', (peer,identity)).fetchone()
            if not row:
                existing = self.db.execute('SELECT value FROM versions WHERE id=?', (identity,)).fetchone()
                if not existing:
                    raise PeerError('Version was not offered')
                row = existing
            version = json.loads(row[0])
            if version['kind'] == 'file' and not self.object_valid(version['digest'],version['size'],force=True):
                raise PeerError('Cannot acknowledge missing or corrupt immutable content')
            versions.append(version)
        with self.db:
            for version in versions:
                self._insert_version(version)
                self.db.execute('INSERT OR IGNORE INTO receipts(peer,id,applied) VALUES(?,?,0)', (peer,version['id']))
                self.db.execute('DELETE FROM incoming WHERE peer=? AND id=?', (peer,version['id']))
        self.fault('receipt_committed')
        return [version['id'] for version in versions]

    def pending(self, peer, limit=MAX_VERSIONS, *, collections=None):
        if collections is not None and not collections:
            return []
        query='''SELECT value FROM versions
          WHERE NOT EXISTS(SELECT 1 FROM receipts WHERE receipts.id=versions.id AND peer=?)
          AND (seq >= (SELECT joined_seq FROM peer_epochs WHERE peer=?) OR EXISTS(SELECT 1 FROM heads WHERE heads.id=versions.id))'''
        arguments=[peer,peer]
        if collections is not None:
            query+=' AND collection IN ('+','.join('?' for collection in collections)+')'
            arguments.extend(sorted(collections))
        query+=' ORDER BY seq LIMIT ?'
        arguments.append(min(limit,MAX_VERSIONS))
        candidates = [json.loads(row[0]) for row in self.db.execute(query,arguments)]
        batch = []
        for version in candidates:
            if len(canonical([*batch,version])) > MAX_METADATA_BYTES-1024:
                break
            batch.append(version)
        return batch

    def pending_count(self, peer):
        return self.db.execute('''SELECT count(*) FROM versions WHERE NOT EXISTS
            (SELECT 1 FROM receipts WHERE receipts.id=versions.id AND peer=?) AND
            (seq >= (SELECT joined_seq FROM peer_epochs WHERE peer=?) OR EXISTS(SELECT 1 FROM heads WHERE heads.id=versions.id))''',(peer,peer)).fetchone()[0]

    def source_applied(self, versions):
        return [v['id'] for v in versions if self.db.execute('SELECT status FROM applications WHERE id=?',(v['id'],)).fetchone()[0]=='applied']

    def collect_garbage(self, *, now=None):
        """Collect expired history bytes after durable causal delivery proofs.

        Version and tombstone metadata is permanent. Active heads, conflicts,
        trash, incomplete receipts, and versions still awaiting filesystem apply
        always keep their immutable payloads. An applied causal descendant can
        settle a received intermediate version without pretending those bytes
        themselves were ever installed.
        """
        now=int(time.time()) if now is None else int(now)
        candidates=list(self.db.execute('SELECT digest,size,retired_at FROM object_catalog WHERE retired_at IS NOT NULL AND retired_at<=?',(now-RETENTION_SECONDS,)))
        retained,collected,freed=0,[],0
        settled={}
        incoming={json.loads(row[0])['digest'] for row in self.db.execute('SELECT value FROM incoming')}
        trash={row[0] for row in self.db.execute("SELECT digest FROM trash WHERE state IN ('retained','purging')")}
        for digest,size,retired_at in candidates:
            if digest in incoming or digest in trash or self.db.execute('''SELECT 1 FROM heads JOIN object_refs
                    ON heads.id=object_refs.id WHERE digest=? LIMIT 1''',(digest,)).fetchone():
                retained+=1; continue
            references=list(self.db.execute('''SELECT versions.seq,versions.value,applications.status FROM object_refs
                JOIN versions ON object_refs.id=versions.id JOIN applications ON applications.id=versions.id WHERE digest=?''',(digest,)))
            safe=True
            for sequence,raw,status in references:
                if status=='received':
                    safe=False; break
                version=json.loads(raw)
                for peer in self.peers:
                    joined=self.db.execute('SELECT joined_seq FROM peer_epochs WHERE peer=?',(peer,)).fetchone()[0]
                    if sequence<joined:
                        continue
                    receipt=self.db.execute('SELECT applied FROM receipts WHERE peer=? AND id=?',(peer,version['id'])).fetchone()
                    if not receipt:
                        safe=False; break
                    if receipt[0]:
                        continue
                    key=(peer,version['collection'],version['path'])
                    if key not in settled:
                        settled[key]=[json.loads(row[0])['clock'] for row in self.db.execute('''SELECT versions.value
                            FROM versions JOIN receipts ON versions.id=receipts.id WHERE peer=? AND applied=1
                            AND collection=? AND path=?''',key)]
                    if not any(dominates(clock,version['clock']) for clock in settled[key]):
                        safe=False; break
                if not safe:
                    break
            target=self.object_path(digest)
            if safe and retired_at==-1 and not target.exists():
                with self.db:
                    self.db.execute('DELETE FROM object_catalog WHERE digest=?',(digest,))
                collected.append(digest); continue
            if not safe or not self.object_valid(digest,size,force=True):
                retained+=1; continue
            with self.db:
                # A durable collection intent tolerates a kill after unlink;
                # tombstones and metadata already remain independently intact.
                self.db.execute('UPDATE object_catalog SET retired_at=-1 WHERE digest=?',(digest,))
            self.fault('gc_intent_committed')
            target.unlink()
            self.fsync_directory(target.parent)
            self.adjust_usage(-size)
            self._object_cache.pop(digest,None)
            self.fault('gc_payload_removed')
            with self.db:
                self.db.execute('DELETE FROM object_catalog WHERE digest=?',(digest,))
            collected.append(digest); freed+=size
        return {'collected':collected,'freed_bytes':freed,'retained':retained}

    def mark_receipts(self, peer, ids, applied=False):
        if not isinstance(ids,list) or len(ids) > MAX_VERSIONS:
            raise PeerError('Invalid receipt batch')
        with self.db:
            for identity in ids:
                if not self.db.execute('SELECT 1 FROM versions WHERE id=?', (identity,)).fetchone():
                    raise PeerError('Unknown receipt version')
                self.db.execute('''INSERT INTO receipts VALUES(?,?,?) ON CONFLICT(peer,id)
                    DO UPDATE SET applied=max(applied,excluded.applied)''', (peer,identity,int(applied)))
        self.fault('outbox_receipt_committed')

    def applied_ids(self, peer, limit=MAX_VERSIONS):
        return [row[0] for row in self.db.execute('''SELECT applications.id FROM applications JOIN receipts
          ON applications.id=receipts.id WHERE peer=? AND applications.status='applied'
          AND NOT EXISTS(SELECT 1 FROM application_notices WHERE application_notices.peer=? AND application_notices.id=applications.id)
          LIMIT ?''', (peer,peer,limit))]

    def mark_notices(self, peer, ids):
        if not isinstance(ids,list) or len(ids)>MAX_VERSIONS:
            raise PeerError('Invalid application notice acknowledgment')
        with self.db:
            for identity in ids:
                row=self.db.execute('SELECT status FROM applications WHERE id=?',(identity,)).fetchone()
                if not row or row[0]!='applied':
                    raise PeerError('Cannot acknowledge a version that was not applied')
                self.db.execute('INSERT OR IGNORE INTO application_notices VALUES(?,?)',(peer,identity))

    def retain(self, version, reason, *, now=None):
        if version['kind'] != 'file':
            return None
        if not self.object_valid(version['digest'],version['size']):
            raise PeerError('Cannot protect deleted content: latest immutable version is unavailable')
        now = int(time.time()) if now is None else int(now)
        identity = hashlib.sha256(canonical([version['id'],reason])).hexdigest()
        columns=('id','collection','path','digest','size','reason','deleted_at','expires_at','payload','state')
        previous = self.db.execute('SELECT * FROM trash WHERE id=?', (identity,)).fetchone()
        target = self.trash / version['collection'] / identity / version['path']
        ensure_directory(target.parent)
        metadata = target.parents[len(PurePosixPath(version['path']).parts)-1] / 'record.json'
        record = {'id':identity,'collection':version['collection'],'path':version['path'],'digest':version['digest'],
                  'size':version['size'],'reason':reason,'deleted_at':now,'expires_at':now+RETENTION_SECONDS,
                  'payload':target.relative_to(self.trash).as_posix(),'state':'retained'}
        if metadata.exists() or metadata.is_symlink():
            if metadata.is_symlink() or stat_path(metadata).st_size>65536:
                raise PeerError('Trash metadata changed; preserving it for review')
            saved=json.loads(metadata.read_bytes())
            if any(saved.get(key)!=record[key] for key in ('id','collection','path','digest','size','reason','payload','state')):
                raise PeerError('Trash metadata changed; preserving it for review')
            if type(saved.get('deleted_at')) is not int or saved.get('expires_at')!=saved['deleted_at']+RETENTION_SECONDS:
                raise PeerError('Trash retention metadata changed')
            record=saved
        elif previous and previous[-1]=='retained':
            record={**dict(zip(columns,previous)),'state':'retained'}
        if target.exists() or target.is_symlink():
            if target.is_symlink() or not target.is_file() or stat_path(target).st_size!=version['size'] or digest_file(target)!=version['digest']:
                raise PeerError('Trash payload changed; preserving it for review')
            if previous and previous[-1]=='retained' and metadata.exists():
                return identity
        else:
            self.require_space(version['size'])
        temporary = target.parent / ('.retain-' + uuid.uuid4().hex)
        try:
            if not target.exists():
                with open(self.object_path(version['digest']),'rb') as source, open(temporary,'xb') as output:
                    self.copy_stream(source,output)
                    output.flush()
                    os.fsync(output.fileno())
                self.replace(temporary,target)
                self.adjust_usage(version['size'])
                self.fault('trash_payload_committed')
            temp_metadata = metadata.with_name('.record-' + uuid.uuid4().hex)
            with open(temp_metadata,'xb') as output:
                output.write(canonical(record))
                output.flush()
                os.fsync(output.fileno())
            replaced_metadata=stat_path(metadata).st_size if metadata.exists() else 0
            metadata_size=stat_path(temp_metadata).st_size
            self.replace(temp_metadata,metadata)
            self.adjust_usage(metadata_size-replaced_metadata)
            with self.db:
                self.db.execute('INSERT OR REPLACE INTO trash VALUES(?,?,?,?,?,?,?,?,?,?)', tuple(record[k] for k in
                    ('id','collection','path','digest','size','reason','deleted_at','expires_at','payload','state')))
            self.fault('trash_committed')
            return identity
        finally:
            temporary.unlink(missing_ok=True)

    def trash_records(self, *, limit=None, offset=0, include_purging=False):
        columns = ('id','collection','path','digest','size','reason','deleted_at','expires_at','payload','state')
        query="SELECT * FROM trash WHERE state IN ('retained','purging') ORDER BY deleted_at,id" if include_purging else "SELECT * FROM trash WHERE state='retained' ORDER BY deleted_at,id"
        values=()
        if limit is not None:
            query+=' LIMIT ? OFFSET ?'; values=(limit,offset)
        return [dict(zip(columns,row)) for row in self.db.execute(query,values)]

    def purge_trash(self, *, now=None, expired_only=True, record_ids=None):
        now = int(time.time()) if now is None else int(now)
        removed, blocked = [], []
        selected = set(record_ids) if record_ids is not None else None
        for record in self.trash_records(include_purging=True):
            if selected is not None and record['id'] not in selected:
                continue
            if expired_only and record['expires_at'] > now:
                continue
            target = self.trash / record['payload']
            folder = self.trash / record['collection'] / record['id']
            try:
                if not folder.exists() and record['state']=='purging':
                    with self.db:
                        self.db.execute("UPDATE trash SET state='purged' WHERE id=?",(record['id'],))
                    removed.append(record['id']); continue
                ensure_directory(folder)
                if (target.is_symlink() or target.exists() and (not target.is_file() or digest_file(target)!=record['digest'])
                        or not target.exists() and record['state']!='purging'):
                    blocked.append(record['id'])
                    continue
                metadata=folder/'record.json'
                if metadata.exists():
                    if metadata.is_symlink() or stat_path(metadata).st_size>65536 or json.loads(metadata.read_bytes())!={**record,'state':'retained'}:
                        blocked.append(record['id']); continue
                elif record['state']!='purging':
                    blocked.append(record['id']); continue
                allowed_files={target.relative_to(folder).as_posix(),'record.json'}
                allowed_dirs={parent.relative_to(folder).as_posix() for parent in target.parents if folder in parent.parents}
                actual_files,actual_dirs=set(),set()
                stack=[folder]
                while stack:
                    current=stack.pop()
                    with os.scandir(current) as entries:
                        for entry in entries:
                            path=Path(entry.path); item=stat_path(path); relative=path.relative_to(folder).as_posix()
                            if stat.S_ISLNK(item.st_mode) or getattr(item,'st_file_attributes',0)&0x400:
                                raise PeerError('Unknown linked trash entry')
                            if stat.S_ISDIR(item.st_mode):
                                actual_dirs.add(relative); stack.append(path)
                            else:
                                actual_files.add(relative)
                if not actual_files<=allowed_files or not actual_dirs<=allowed_dirs:
                    blocked.append(record['id'])
                    continue
                # Rename only this completely verified owned entry. Crash before
                # deletion leaves an explicit purging record, never loose data.
                with self.db:
                    self.db.execute("UPDATE trash SET state='purging' WHERE id=?", (record['id'],))
                self.fault('purge_intent_committed')
                if target.exists():
                    target.unlink(); self.adjust_usage(-record['size'])
                    self.fsync_directory(target.parent)
                self.fault('purge_payload_removed')
                if metadata.exists():
                    metadata_size=stat_path(metadata).st_size; metadata.unlink(); self.adjust_usage(-metadata_size)
                    self.fsync_directory(folder)
                self.fault('purge_metadata_removed')
                for directory in sorted((p for p in folder.rglob('*') if p.is_dir()), key=lambda p:len(p.parts),reverse=True):
                    directory.rmdir()
                folder.rmdir()
                self.fsync_directory(folder.parent)
                with self.db:
                    self.db.execute("UPDATE trash SET state='purged' WHERE id=?", (record['id'],))
                self.fault('purge_committed')
                removed.append(record['id'])
            except (OSError,PeerError,ValueError):
                blocked.append(record['id'])
        return {'purged':removed,'blocked':blocked}

    def nonce(self, peer, value, timestamp):
        now = int(time.time())
        if abs(now-timestamp) > 120 or not isinstance(value,str) or not re.fullmatch('[0-9a-f]{32}',value):
            raise PeerError('Expired or invalid authenticated request')
        with self.db:
            self.db.execute('DELETE FROM nonces WHERE expires<?', (now,))
            try:
                self.db.execute('INSERT INTO nonces VALUES(?,?,?)', (peer,value,now+240))
            except sqlite3.IntegrityError as error:
                raise PeerError('Authenticated request was replayed') from error
