"""Portable durable peer journal, immutable content, and recoverable trash.

The database and pairing keys are private. Payloads live under the user's
selected Syncslop/bridge and Syncslop/trash directories. No receipt is issued
until all immutable bytes and the incoming version are durably committed.
"""
from contextlib import contextmanager, nullcontext
import hashlib
import json
import os
from peer_platform import SecureRoot, StaleFile, stat_path, stat_read
from pathlib import Path, PurePosixPath
import re
import shutil
import sqlite3
import stat
import sys
import threading
import time
import uuid

CHUNK_BYTES = 1024 * 1024
RETENTION_SECONDS = 30 * 86400
MAX_VERSIONS = 128
MAX_METADATA_BYTES = 512 * 1024
NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}')
SHA = re.compile(r'[0-9a-f]{64}')
RETAINED_STORAGE = ('bridge', 'bridge/objects', 'bridge/staging', 'trash')


class PeerError(Exception):
    pass


class PeerRejectedError(PeerError):
    """An authenticated peer explicitly rejected a request."""


class PeerCapacityError(PeerError):
    """A file remains pending while other independent files can proceed."""


class CaseCollision(PeerError):
    """Two live names differ only by case; both are kept until one is renamed."""


class PeerSourceUnavailable(PeerError):
    """A direct archive's original bytes are no longer available to send."""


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


# The same test as is_git_path for a table with a path column. LIKE ignores ASCII case.
GIT_PATH_SQL = "('/'||path||'/') LIKE '%/.git/%'"


def is_git_path(path):
    """Whether any part is .git, including a worktree or submodule pointer file."""
    return any(part.casefold() == '.git' for part in path.split('/'))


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


def on_android():
    return hasattr(sys, 'getandroidapilevel') or sys.prefix.startswith(('/data/data/com.termux/', '/data/user/0/com.termux/'))


class PeerStore:
    def __init__(self, config, *, platform=None, fault_hook=None):
        self._closed=False
        try:
            self._initialize(config,platform=platform,fault_hook=fault_hook)
        except BaseException:
            self.close()
            raise

    def termux_mount_renumbered(self, path, previous, current):
        # Android can give the internal data mount a new device number on
        # restart. Trust inode continuity only inside Termux's private home,
        # where the journal and the bound folder share that mount.
        if previous[0] == current[0] or previous[1] != current[1] or current[1] <= 0:
            return False
        if not sys.prefix.startswith(('/data/data/com.termux/', '/data/user/0/com.termux/')):
            return False
        home = Path.home().resolve()
        if not path.is_relative_to(home) or not self.private.is_relative_to(home):
            return False
        return stat_path(home).st_dev == stat_path(self.private).st_dev == current[0]

    def _initialize(self, config, *, platform=None, fault_hook=None):
        self.config = dict(config)
        self.platform, self.fault_hook = platform, fault_hook
        self.mutex = threading.RLock()
        self._object_cache = {}
        self._object_readers = {}
        self._upload_hashes = {}
        self._usage_bytes = None
        self._reserved_bytes = 0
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
          CREATE INDEX IF NOT EXISTS version_collection_sequence ON versions(collection,seq);
          CREATE TABLE IF NOT EXISTS heads(collection TEXT,path TEXT,id TEXT REFERENCES versions(id),
            PRIMARY KEY(collection,path,id));
          CREATE TABLE IF NOT EXISTS installed(collection TEXT,path TEXT,value TEXT NOT NULL,
            PRIMARY KEY(collection,path));
          CREATE TABLE IF NOT EXISTS receipts(peer TEXT,id TEXT REFERENCES versions(id),applied INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(peer,id));
          CREATE TABLE IF NOT EXISTS incoming(peer TEXT,id TEXT,value TEXT NOT NULL,PRIMARY KEY(peer,id));
          CREATE TABLE IF NOT EXISTS incoming_content(peer TEXT,id TEXT,digest TEXT,size INTEGER,PRIMARY KEY(peer,id));
          CREATE INDEX IF NOT EXISTS incoming_content_object ON incoming_content(peer,digest,size);
          CREATE TABLE IF NOT EXISTS delivery_attempts(peer TEXT,id TEXT,attempts INTEGER NOT NULL,PRIMARY KEY(peer,id));
          CREATE TABLE IF NOT EXISTS delivery_refusals(peer TEXT,id TEXT,reason TEXT NOT NULL,
            attempts INTEGER NOT NULL,retry_at REAL NOT NULL,PRIMARY KEY(peer,id));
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
        # Rebuild after every open: an older executable may have added or
        # accepted offers while it did not know about this derived index.
        with self.db:
            self.db.execute('DELETE FROM incoming_content')
            for peer,identity,raw in self.db.execute('SELECT peer,id,value FROM incoming'):
                version=json.loads(raw)
                if version.get('kind')=='file':
                    self.db.execute('INSERT INTO incoming_content VALUES(?,?,?,?)',
                        (peer,identity,version['digest'],version['size']))
        row=self.db.execute("SELECT value FROM metadata WHERE key='storage_root'").fetchone()
        binding=json.loads(row[0]) if row else None
        if binding:
            if binding['path']!=str(self.root):
                raise PeerError('Syncslop storage location changed; migrate retained storage before selecting it')
            try:
                identity=stat_key(stat_path(self.root))[:2]
            except OSError as error:
                raise PeerError('Syncslop storage root is unavailable; reconnect the original disk') from error
            retained = binding.get('folders', {})
            renumbered = (
                self.termux_mount_renumbered(self.root, binding['identity'], identity)
                and set(retained) == set(RETAINED_STORAGE)
                and all(expected[0] == binding['identity'][0] and expected[1] > 0 for expected in retained.values())
            )
            if self.root.is_symlink() or (identity != binding['identity'] and not renumbered):
                raise PeerError('Syncslop storage root was replaced; reconnect the original disk')
            for relative,expected in retained.items():
                try:
                    folder=self.root/relative
                    if renumbered:
                        expected = [identity[0], expected[1]]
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
        self.storage_identities = {self.root / name: stat_key(stat_path(self.root / name))[:2]
                                   for name in RETAINED_STORAGE}
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO metadata VALUES('storage_root',?)",
                (canonical({'path':str(self.root),'identity':self.root_identity,
                    'folders':{folder.relative_to(self.root).as_posix():identity
                               for folder,identity in self.storage_identities.items()}}).decode(),))
        self.vault = VaultStore(self)
        # Interrupted remote restores have no published destination and no
        # custody receipt. Remove only our exact owned temporary namespace.
        for temporary in self.staging.iterdir():
            if re.fullmatch(r'(?:restore|local)-[0-9a-f]{32}',temporary.name):
                item=stat_path(temporary)
                if stat.S_ISREG(item.st_mode) and not stat.S_ISLNK(item.st_mode):
                    temporary.unlink()
                    self.fsync_directory(self.staging)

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

    @contextmanager
    def unlocked_io(self):
        """Let metadata requests proceed during I/O outside DB transactions.

        Filesystem callers serialize mutations separately. RLock's save/restore
        operations preserve recursion, as they do for threading.Condition.
        """
        state=None
        if self.mutex._is_owned() and not self.db.in_transaction:
            state=self.mutex._release_save()
        try:
            yield
        finally:
            if state is not None:
                self.mutex._acquire_restore(state)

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

    def object_valid(self, digest, size, *, verify=True, force=False, retain_lock=False):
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
        self._object_readers[digest]=self._object_readers.get(digest,0)+1
        try:
            # GC's forced verification is part of a single retention decision;
            # keep its lock until unlink so a new head/offer cannot appear in
            # the gap between proving collectability and removing bytes.
            with nullcontext() if retain_lock else self.unlocked_io():
                verified=digest_file(target,self.cancellation)==digest
            # The metadata lock is held again before trusting the filesystem
            # identity. GC keeps this digest pinned throughout the read.
            try:
                verified=verified and stat_key(stat_path(target))==identity
            except FileNotFoundError:
                verified=False
        finally:
            self._object_readers[digest]-=1
            if not self._object_readers[digest]:
                del self._object_readers[digest]
        if verified:
            self._object_cache[digest]=identity
        else:
            self._object_cache.pop(digest,None)
        return verified

    @contextmanager
    def pin_objects(self, digests):
        digests=set(digests)
        for digest in digests:
            self._object_readers[digest]=self._object_readers.get(digest,0)+1
        try:
            yield
        finally:
            for digest in digests:
                self._object_readers[digest]-=1
                if not self._object_readers[digest]:
                    del self._object_readers[digest]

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
        if self.storage_budget_bytes is not None and self.storage_usage() + self._reserved_bytes + size > self.storage_budget_bytes:
            raise PeerCapacityError('Syncslop storage budget is exhausted; change remains pending')
        if shutil.disk_usage(self.root).free < size + self._reserved_bytes + 1024 * 1024:
            raise PeerCapacityError('Insufficient disk space; change remains pending')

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
        # Account the in-flight allocation before releasing the metadata lock.
        self.storage_usage()
        self._reserved_bytes += before.st_size
        temporary = self.staging / ('local-' + uuid.uuid4().hex)
        digest = hashlib.sha256()
        try:
            flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
            reader = secure_root.open_read(relative) if secure_root else os.fdopen(os.open(source,flags),'rb')
            with self.unlocked_io():
                with reader as input_file, open(temporary, 'xb') as output:
                    if stat_key(stat_read(input_file)) != stat_key(before):
                        raise PeerError('File changed before capture')
                    copied=0
                    for chunk in iter(lambda: input_file.read(CHUNK_BYTES), b''):
                        if self.cancellation and self.cancellation.is_set():
                            raise PeerError('Operation cancelled; local change remains pending')
                        copied+=len(chunk)
                        if copied>before.st_size:
                            raise PeerError('File changed during capture')
                        output.write(chunk)
                        digest.update(chunk)
                    output.flush()
                    os.fsync(output.fileno())
                    temporary_identity=stat_key(stat_read(output))
                    if stat_key(stat_read(input_file)) != stat_key(before):
                        raise PeerError('File changed during capture')
            self.check_roots()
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
                self._object_cache[value]=temporary_identity
            self.register_object(value,before.st_size)
            self.fault('object_committed')
            return value, before.st_size, stat_key(before)
        finally:
            temporary.unlink(missing_ok=True)
            self._reserved_bytes -= before.st_size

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

    def local_version(self, collection, path, kind, digest=None, size=0, stat_identity=None, *, resolve=False, pending_entry=None, _commit=True):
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
        with self.db if _commit else nullcontext():
            count = int(self.db.execute("SELECT value FROM metadata WHERE key='counter'").fetchone()[0]) + 1
            clock[self.device_id] = max(count,clock.get(self.device_id,0)+1)
            self.db.execute("UPDATE metadata SET value=? WHERE key='counter'", (str(clock[self.device_id]),))
            version = {'collection':collection,'path':path,'kind':kind,'digest':digest,'size':size,
                       'clock':clock,'origin':self.device_id}
            version['id'] = hashlib.sha256(canonical(version)).hexdigest()
            self.validate_version(version)
            self._insert_version(version)
            self.vault.capture_version(version)
            if pending_entry is None:
                self.set_installed(collection,path,{'kind':kind,'digest':digest,'size':size,'stat':stat_identity,
                                                   'id':version['id'],'clock':clock})
                self.db.execute("UPDATE applications SET status='applied' WHERE id=?", (version['id'],))
            else:
                self.set_installed(collection,path,{**pending_entry,'id':version['id'],'clock':clock})
                self.db.execute('INSERT OR REPLACE INTO apply_intents VALUES(?,?,?,?)',
                    (version['id'],collection,path,canonical({'version':version,'clock':clock,'expected':pending_entry}).decode()))
            self.refresh_path(collection,path)
        if _commit:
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
                if version['kind']=='file':
                    self.db.execute('INSERT OR REPLACE INTO incoming_content VALUES(?,?,?,?)',
                        (peer,version['id'],version['digest'],version['size']))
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
            identity=stat_key(stat_path(target))
            with self.unlocked_io():
                verified=digest_file(target,self.cancellation)==digest
            if stat_key(stat_path(target))!=identity:
                raise PeerError('Upload checkpoint changed during verification')
            if not verified:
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
            self._object_cache[digest]=identity
        return current

    def upload(self, peer, digest, size, offset, chunk, *, archive=False):
        if not SHA.fullmatch(digest) or type(size) is not int or type(offset) is not int or len(chunk) > CHUNK_BYTES:
            raise PeerError('Invalid object chunk')
        if offset < 0 or size < 0 or offset + len(chunk) > size:
            raise PeerError('Invalid object range')
        authorized = self.vault.upload_authorized(peer,digest,size) if archive else self.db.execute(
            'SELECT 1 FROM incoming_content WHERE peer=? AND digest=? AND size=? LIMIT 1',
            (peer,digest,size)).fetchone() is not None
        if not authorized:
            raise PeerError('Object was not offered by this peer')
        current = self.upload_offset(digest,size)
        if current == size and self.object_valid(digest,size):
            return {'offset':size,'complete':True}
        if offset != current:
            return {'offset':current,'complete':False}
        # Do not strand the budget in a file that cannot finish. Existing
        # checkpoints remain intact until capacity becomes available again.
        self.require_space(size-current)
        staging = self.staging / (digest + '.part')
        identity=stat_key(stat_path(staging)) if staging.exists() else None
        cached=self._upload_hashes.get(digest)
        if cached and cached[0]==identity:
            digest_state=cached[1].copy()
        else:
            digest_state=hashlib.sha256()
            if current:
                with self.unlocked_io():
                    with open(staging,'rb') as source:
                        for prefix in iter(lambda:source.read(CHUNK_BYTES),b''):
                            if self.cancellation and self.cancellation.is_set():
                                raise PeerError('Operation cancelled; upload remains pending')
                            digest_state.update(prefix)
                if stat_key(stat_path(staging))!=identity:
                    raise PeerError('Upload checkpoint changed during verification')
                # A concurrent capture can reserve capacity while hashing a
                # restarted prefix. Recheck after regaining the metadata lock
                # before this upload allocates any more bytes.
                self.require_space(size-current)
        with open(staging, 'ab') as target:
            target.write(chunk)
            target.flush()
            os.fsync(target.fileno())
        self.fsync_directory(staging.parent)
        self.adjust_usage(len(chunk))
        digest_state.update(chunk)
        identity=stat_key(stat_path(staging))
        self._upload_hashes[digest]=(identity,digest_state)
        self.fault('chunk_committed')
        current += len(chunk)
        if current == size:
            self._upload_hashes.pop(digest,None)
            # Incoming-byte hashes cannot prove the staged bytes survived an
            # external write. Some filesystems also preserve the complete stat
            # key for rapid same-size writes, so verify the actual payload.
            with self.unlocked_io():
                verified=digest_file(staging,self.cancellation)==digest
            if stat_key(stat_path(staging))!=identity:
                raise PeerError('Upload checkpoint changed during verification')
            if digest_state.hexdigest() != digest or not verified:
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
            self._object_cache[digest]=identity
            self.fault('object_committed')
        return {'offset':current,'complete':current == size}

    def accept(self, peer, ids):
        if (not isinstance(ids,list) or len(ids) > MAX_VERSIONS
                or any(not isinstance(identity,str) or not SHA.fullmatch(identity) for identity in ids)):
            raise PeerError('Invalid receipt batch')
        slots=','.join('?' for identity in ids)
        digests=[row[0] for row in self.db.execute('''SELECT digest FROM incoming_content WHERE peer=? AND id IN ('''+slots+
            ') UNION SELECT digest FROM object_refs WHERE id IN ('+slots+')',(peer,*ids,*ids))]
        with self.pin_objects(digests):
            return self._accept(peer,ids)

    def _accept(self, peer, ids):
        if not isinstance(ids,list) or len(ids) > MAX_VERSIONS:
            raise PeerError('Invalid receipt batch')
        versions,verified = [],set()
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
            if version['kind'] == 'file':
                content=(version['digest'],version['size'])
                if content not in verified:
                    acknowledged=self.db.execute('SELECT 1 FROM receipts WHERE peer=? AND id=?',
                        (peer,identity)).fetchone() is not None
                    if not self.object_valid(*content,force=not acknowledged):
                        raise PeerError('Cannot acknowledge missing or corrupt immutable content')
                    if not acknowledged:
                        verified.add(content)
            versions.append(version)
        with self.db:
            for version in versions:
                self._insert_version(version)
                self.db.execute('INSERT OR IGNORE INTO receipts(peer,id,applied) VALUES(?,?,0)', (peer,version['id']))
                self.db.execute('DELETE FROM incoming WHERE peer=? AND id=?', (peer,version['id']))
                self.db.execute('DELETE FROM incoming_content WHERE peer=? AND id=?', (peer,version['id']))
        self.fault('receipt_committed')
        return [version['id'] for version in versions]

    # A version the peer declined is not lost work. Its head is offered again
    # after retry_at; a superseded one never needs delivery, because the head
    # that replaced it carries a dominating clock.
    _NOT_REFUSED=''' AND NOT EXISTS(SELECT 1 FROM delivery_refusals WHERE delivery_refusals.peer=?
        AND delivery_refusals.id=versions.id AND (delivery_refusals.retry_at>?
        OR NOT EXISTS(SELECT 1 FROM heads WHERE heads.id=versions.id)))'''

    def refuse(self, peer, refusals):
        """Remember declined versions so they cannot hold back unrelated files."""
        now=time.time()
        with self.db:
            for identity,reason in refusals:
                row=self.db.execute('SELECT attempts FROM delivery_refusals WHERE peer=? AND id=?',(peer,identity)).fetchone()
                attempts=1+(row[0] if row else 0)
                # An exclusion is a stable choice and a changed one is announced.
                # Any other rejection may be temporary, so ask again sooner.
                delay=3600 if reason=='excluded' else min(3600,60*2**min(attempts-1,6))
                self.db.execute('INSERT OR REPLACE INTO delivery_refusals VALUES(?,?,?,?,?)',
                    (peer,identity,reason,attempts,now+delay))

    def note_exclusions(self, peer, value):
        """Offer declined files again as soon as a peer changes its exclusions."""
        if not isinstance(value,str) or not SHA.fullmatch(value):
            return
        key='exclusions:'+peer
        row=self.db.execute('SELECT value FROM metadata WHERE key=?',(key,)).fetchone()
        if row and row[0]==value:
            return
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO metadata VALUES(?,?)',(key,value))
            self.db.execute('UPDATE delivery_refusals SET retry_at=0 WHERE peer=?',(peer,))

    def refused_count(self, peer, *, collections=None):
        if collections is not None and not collections:
            return 0
        query='''SELECT count(*) FROM delivery_refusals JOIN heads ON heads.id=delivery_refusals.id
            WHERE delivery_refusals.peer=? AND NOT EXISTS
            (SELECT 1 FROM receipts WHERE receipts.peer=delivery_refusals.peer AND receipts.id=delivery_refusals.id)
            AND NOT '''+GIT_PATH_SQL
        args=[peer]
        if collections is not None:
            query+=' AND heads.collection IN ('+','.join('?' for collection in collections)+')'
            args.extend(sorted(collections))
        return self.db.execute(query,args).fetchone()[0]

    def pending(self, peer, limit=MAX_VERSIONS, *, collections=None, advance=False):
        if collections is not None and not collections:
            return []
        query='''SELECT value FROM versions
          WHERE NOT EXISTS(SELECT 1 FROM receipts WHERE receipts.id=versions.id AND peer=?)
          AND (seq >= (SELECT joined_seq FROM peer_epochs WHERE peer=?) OR EXISTS(SELECT 1 FROM heads WHERE heads.id=versions.id))'''+self._NOT_REFUSED+' AND NOT '+GIT_PATH_SQL
        arguments=[peer,peer,peer,time.time()]
        if collections is not None:
            query+=' AND collection IN ('+','.join('?' for collection in collections)+')'
            arguments.extend(sorted(collections))
        query+=' ORDER BY coalesce((SELECT attempts FROM delivery_attempts WHERE peer=? AND id=versions.id),0),seq LIMIT ?'
        arguments.append(peer)
        arguments.append(min(limit,MAX_VERSIONS))
        candidates = [json.loads(row[0]) for row in self.db.execute(query,arguments)]
        batch = []
        for version in candidates:
            if len(canonical([*batch,version])) > MAX_METADATA_BYTES-1024:
                break
            batch.append(version)
        if advance:
            with self.db:
                for version in batch:
                    self.db.execute('''INSERT INTO delivery_attempts VALUES(?,?,1) ON CONFLICT(peer,id)
                        DO UPDATE SET attempts=attempts+1''',(peer,version['id']))
        return batch

    def pending_count(self, peer, *, collections=None):
        if collections is not None and not collections:
            return 0
        query='''SELECT count(*) FROM versions WHERE NOT EXISTS
            (SELECT 1 FROM receipts WHERE receipts.id=versions.id AND peer=?) AND
            (seq >= (SELECT joined_seq FROM peer_epochs WHERE peer=?) OR EXISTS(SELECT 1 FROM heads WHERE heads.id=versions.id))'''+self._NOT_REFUSED+' AND NOT '+GIT_PATH_SQL
        args=[peer,peer,peer,time.time()]
        if collections is not None:
            query+=' AND collection IN ('+','.join('?' for collection in collections)+')'
            args.extend(sorted(collections))
        return self.db.execute(query,args).fetchone()[0]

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
            if digest in self._object_readers or self.vault.pinned(digest) or digest in incoming or digest in trash or self.db.execute('''SELECT 1 FROM heads JOIN object_refs
                    ON heads.id=object_refs.id WHERE digest=? LIMIT 1''',(digest,)).fetchone():
                retained+=1; continue
            references=list(self.db.execute('''SELECT versions.seq,versions.value,applications.status FROM object_refs
                JOIN versions ON object_refs.id=versions.id JOIN applications ON applications.id=versions.id WHERE digest=?''',(digest,)))
            safe=True
            for sequence,raw,status in references:
                if status=='received':
                    safe=False; break
                version=json.loads(raw)
                if is_git_path(version['path']):
                    continue  # Never sent to a peer, so no receipt will come.
                for peer in self.peers:
                    capability=self.db.execute('SELECT value FROM metadata WHERE key=?',('capabilities:'+peer,)).fetchone()
                    if capability and version['collection'] not in json.loads(capability[0]).get('collections',[]):
                        continue
                    joined=self.db.execute('SELECT joined_seq FROM peer_epochs WHERE peer=?',(peer,)).fetchone()[0]
                    if sequence<joined:
                        continue
                    receipt=self.db.execute('SELECT applied FROM receipts WHERE peer=? AND id=?',(peer,version['id'])).fetchone()
                    if not receipt:
                        # Heads were kept above. A superseded version the peer
                        # declined is never offered again, so nobody needs it.
                        if self.db.execute('SELECT 1 FROM delivery_refusals WHERE peer=? AND id=?',(peer,version['id'])).fetchone():
                            continue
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
            if not safe or not self.object_valid(digest,size,force=True,retain_lock=True):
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
        if version['kind'] != 'file' or (reason == 'manual-deletion' and on_android()):
            return None
        if not self.object_valid(version['digest'],version['size']):
            raise PeerError('Cannot protect deleted content: latest immutable version is unavailable')
        now = int(time.time()) if now is None else int(now)
        identity = hashlib.sha256(canonical([version['id'],reason])).hexdigest()
        columns=('id','collection','path','digest','size','reason','deleted_at','expires_at','payload','state')
        previous = self.db.execute('SELECT * FROM trash WHERE id=?', (identity,)).fetchone()
        folder = self.trash / version['collection'] / identity
        metadata = folder / 'record.json'
        # Preserve existing records and interrupted writes in the old layout.
        # Keep all new payloads outside the metadata namespace.
        legacy = folder / version['path']
        if previous:
            target = self.trash / previous[columns.index('payload')]
        elif metadata.is_file() and not metadata.is_symlink() and stat_path(metadata).st_size <= 65536:
            saved = json.loads(metadata.read_bytes())
            target = legacy if saved.get('payload') == legacy.relative_to(self.trash).as_posix() else folder / 'payload' / version['path']
        elif legacy.is_file() and legacy != metadata:
            target = legacy
        else:
            target = folder / 'payload' / version['path']
        ensure_directory(target.parent)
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


class VaultStore:
    """Archive custody is separate from causal heads, sync receipts and trash.

    Immutable bytes share the quota-accounted object store. Dedicated archive
    tables supply permanent receiver pins and durable per-destination outbox
    pins. A receiver's explicit purge leaves a permanent refusal tombstone.
    """
    # This cannot be a configured device ID (identifier() forbids ':'). Legacy
    # runtimes already protect incoming digests during GC. A reserved custody
    # hold preserves archive bytes if an older executable opens this store,
    # without inventing a sync version, receipt, application or paired sender.
    CUSTODY_PEER = ':vault-custody:'
    def __init__(self, store):
        self.store, self.db = store, store.db
        self.sources = self._peers(store.config.get('vault_sources', []), 'vault source')
        self.targets = {}
        for collection in store.config.get('collections', []):
            self.targets[collection['id']] = self._peers(collection.get('archive_targets', []), 'archive target')
        self.db.executescript('''
            CREATE TABLE IF NOT EXISTS vault_outbox(seq INTEGER PRIMARY KEY AUTOINCREMENT,
                id TEXT UNIQUE NOT NULL,value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS vault_deliveries(id TEXT REFERENCES vault_outbox(id),
                target TEXT,state TEXT NOT NULL DEFAULT 'pending',received_at INTEGER,error TEXT,
                attempts INTEGER NOT NULL DEFAULT 0,PRIMARY KEY(id,target));
            CREATE INDEX IF NOT EXISTS vault_pending ON vault_deliveries(target,state,attempts);
            CREATE TABLE IF NOT EXISTS vault_records(id TEXT PRIMARY KEY,source TEXT NOT NULL,
                value TEXT NOT NULL,state TEXT NOT NULL,updated_at INTEGER NOT NULL);
            CREATE INDEX IF NOT EXISTS vault_sources ON vault_records(source,state,id);
            CREATE TABLE IF NOT EXISTS vault_incoming(peer TEXT,id TEXT,value TEXT NOT NULL,
                PRIMARY KEY(peer,id));
            CREATE TABLE IF NOT EXISTS vault_content(id TEXT PRIMARY KEY,digest TEXT NOT NULL,size INTEGER NOT NULL);
            CREATE INDEX IF NOT EXISTS vault_content_digest ON vault_content(digest);
            CREATE TABLE IF NOT EXISTS vault_restores(id TEXT PRIMARY KEY,collection TEXT,path TEXT,
                digest TEXT,size INTEGER,value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS vault_local_sources(collection TEXT,path TEXT,id TEXT,value TEXT NOT NULL,
                PRIMARY KEY(collection,path));
            CREATE TABLE IF NOT EXISTS vault_source_files(id TEXT PRIMARY KEY,value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS vault_integrity(id TEXT PRIMARY KEY,
                last_verified_at INTEGER,last_checked_at INTEGER,stat TEXT,integrity TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS vault_delivery_integrity(id TEXT,target TEXT,value TEXT NOT NULL,
                PRIMARY KEY(id,target));
        ''')
        # Old records acquire an unknown verification lazily on metadata
        # lookup. Opening a vault neither scans its history nor reads bytes.
        if not self.db.execute("SELECT 1 FROM metadata WHERE key='vault_compat_holds'").fetchone():
            with self.db:
                for digest, in self.db.execute('SELECT DISTINCT digest FROM vault_content'):
                    self.sync_hold(digest)
                self.db.execute("INSERT INTO metadata VALUES('vault_compat_holds','1')")

    def sync_hold(self, digest):
        if self.pinned(digest):
            self.db.execute('INSERT OR IGNORE INTO incoming VALUES(?,?,?)',
                (self.CUSTODY_PEER,digest,canonical({'digest':digest}).decode()))
        else:
            self.db.execute('DELETE FROM incoming WHERE peer=? AND id=?',(self.CUSTODY_PEER,digest))

    def invalidate_capability(self, target):
        with self.db:
            self.db.execute("UPDATE vault_deliveries SET state='unsupported',received_at=NULL,error=? WHERE target=? AND state='archived'",
                ('Peer no longer supports vault archives',target))
            self.db.execute('''INSERT OR IGNORE INTO incoming(peer,id,value)
                SELECT ?,vault_content.digest,'{"digest":"'||vault_content.digest||'"}'
                FROM vault_content JOIN vault_deliveries ON vault_content.id=vault_deliveries.id
                WHERE target=? AND state='unsupported' GROUP BY vault_content.digest''',(self.CUSTODY_PEER,target))

    def _peers(self, values, label):
        if not isinstance(values, list) or len(values) > 1024 or len(set(v for v in values if isinstance(v,str))) != len(values):
            raise PeerError('Invalid '+label+' list')
        for peer in values:
            identifier(peer, label)
            if peer not in self.store.peers:
                raise PeerError('Unknown paired '+label)
        return tuple(values)

    @staticmethod
    def identity(source, version_id):
        return hashlib.sha256(canonical(['vault-v1', source, version_id])).hexdigest()

    def validate(self, record, source=None):
        keys = {'id','source','collection','path','version_id','digest','size','captured_at','version'}
        if not isinstance(record,dict) or set(record) != keys:
            raise PeerError('Invalid archive metadata')
        version = self.store.validate_version(record['version'])
        if version['kind'] != 'file' or version['origin'] != record['source'] or source is not None and record['source'] != source:
            raise PeerError('Archive source does not own this file version')
        for key in ('collection','path','digest','size'):
            if record[key] != version[key]:
                raise PeerError('Archive metadata differs from original version')
        if (record['version_id'] != version['id'] or record['id'] != self.identity(record['source'],version['id'])
                or type(record['captured_at']) is not int or not 0 <= record['captured_at'] <= 2**63-1):
            raise PeerError('Invalid archive identity or capture time')
        return record

    @staticmethod
    def public(record):
        return {key:value for key,value in record.items() if key != 'version'}

    def capture_version(self, version):
        targets = self.targets.get(version['collection'], ())
        if not targets or version['kind'] != 'file' or version['origin'] != self.store.device_id:
            return
        # Backfill cannot invent bytes already collected before vault selection.
        if not self.store.object_valid(version['digest'],version['size']):
            return
        identity = self.identity(self.store.device_id,version['id'])
        record = {'id':identity,'source':self.store.device_id,'collection':version['collection'],
            'path':version['path'],'version_id':version['id'],'digest':version['digest'],
            'size':version['size'],'captured_at':int(time.time()),'version':version}
        self.db.execute('INSERT OR IGNORE INTO vault_outbox(id,value) VALUES(?,?)',
            (identity,canonical(record).decode()))
        self.db.execute('INSERT OR IGNORE INTO vault_content VALUES(?,?,?)',(identity,record['digest'],record['size']))
        for target in targets:
            self.db.execute('INSERT OR IGNORE INTO vault_deliveries(id,target,state) VALUES(?,?,?)',
                (identity,target,'pending'))
            sequence=self.db.execute('SELECT seq FROM versions WHERE id=?',(version['id'],)).fetchone()[0]
            self.db.execute('INSERT OR REPLACE INTO metadata VALUES(?,?)',
                ('vault_backfill:'+version['collection']+':'+target,str(sequence)))
        self.sync_hold(version['digest'])

    def local_source(self, collection, path):
        row=self.db.execute('SELECT value FROM vault_local_sources WHERE collection=? AND path=?',
            (collection,path)).fetchone()
        return json.loads(row[0]) if row else None

    def source_file(self, identity):
        row=self.db.execute('SELECT value FROM vault_source_files WHERE id=?',(identity,)).fetchone()
        return json.loads(row[0]) if row else None

    def capture_source(self, collection, path, digest, size, stat_identity, source_path, *, bridged=True,
                       root_path=None, root_identity=None, discovery_identity=None):
        """Journal an archive-only file without creating an ordinary sync head."""
        identifier(collection,'collection ID'); relative_path(path)
        source_path=Path(os.path.abspath(source_path))
        if root_path is None:
            binding=self.db.execute('SELECT value FROM metadata WHERE key=?',('collection_root:'+collection,)).fetchone()
            if not binding:
                raise PeerError('Archive source has no bound collection root')
            binding=json.loads(binding[0])
            root_path,root_identity=binding['path'],binding['identity']
        root_path=Path(os.path.abspath(root_path))
        root_identity=list(root_identity) if root_identity is not None else stat_key(stat_path(root_path))[:2]
        if source_path!=root_path/path or stat_key(stat_path(root_path))[:2]!=root_identity:
            raise PeerSourceUnavailable('Archive source no longer belongs to its original collection root')
        descriptor={'path':str(source_path),'stat':list(stat_identity),'bridged':bridged,
                    'root':str(root_path),'root_identity':root_identity,'relative':path}
        # Save only an identity that was still true after hashing/capture. An
        # unbridged record must never describe a newer file than its digest.
        if not bridged:
            self._source_path(descriptor)
        if bridged and not self.store.object_valid(digest,size):
            raise PeerError('Archive version lacks verified durable content')
        targets=self.targets.get(collection,())
        with self.db:
            count=int(self.db.execute("SELECT value FROM metadata WHERE key='counter'").fetchone()[0])+1
            version={'collection':collection,'path':path,'kind':'file','digest':digest,'size':size,
                'clock':{self.store.device_id:count},'origin':self.store.device_id}
            version['id']=hashlib.sha256(canonical(version)).hexdigest()
            self.store.validate_version(version)
            self.db.execute("UPDATE metadata SET value=? WHERE key='counter'",(str(count),))
            identity=self.identity(self.store.device_id,version['id'])
            record={'id':identity,'source':self.store.device_id,'collection':collection,'path':path,
                'version_id':version['id'],'digest':digest,'size':size,'captured_at':int(time.time()),'version':version}
            self.db.execute('INSERT INTO vault_outbox(id,value) VALUES(?,?)',(identity,canonical(record).decode()))
            self.db.execute('INSERT INTO vault_content VALUES(?,?,?)',(identity,digest,size))
            self.db.execute('INSERT INTO vault_source_files VALUES(?,?)',(identity,canonical(descriptor).decode()))
            local={'kind':'file','digest':digest,'size':size,'stat':stat_identity,'id':identity}
            self.db.execute('INSERT OR REPLACE INTO vault_local_sources VALUES(?,?,?,?)',
                (collection,path,identity,canonical(local).decode()))
            for target in targets:
                self.db.execute('INSERT INTO vault_deliveries(id,target,state) VALUES(?,?,?)',(identity,target,'pending'))
            if discovery_identity is not None:
                self.db.execute('DELETE FROM vault_discovery WHERE collection=? AND path=? AND value=?',
                    (collection,path,discovery_identity))
            self.sync_hold(digest)
        self.store.fault('archive_source_committed')
        return record

    def refresh_source(self, identity, stat_identity, *, bridged=None, discovery_identity=None):
        descriptor=self.source_file(identity)
        if not descriptor:
            return
        if bridged is True and not descriptor['bridged']:
            row=self.db.execute('SELECT value FROM vault_outbox WHERE id=?',(identity,)).fetchone()
            record=json.loads(row[0])
            if not self.store.object_valid(record['digest'],record['size']):
                raise PeerError('Archive source promotion lacks verified durable content')
            descriptor['bridged']=True
        elif bridged is False:
            descriptor['bridged']=False
        descriptor['stat']=list(stat_identity)
        if not descriptor['bridged']:
            self._source_path(descriptor)
        with self.db:
            self.db.execute('UPDATE vault_source_files SET value=? WHERE id=?',(canonical(descriptor).decode(),identity))
            row=self.db.execute('SELECT collection,path,value FROM vault_local_sources WHERE id=?',(identity,)).fetchone()
            if row:
                local=json.loads(row[2]); local['stat']=stat_identity
                self.db.execute('UPDATE vault_local_sources SET value=? WHERE collection=? AND path=?',
                    (canonical(local).decode(),row[0],row[1]))
                if discovery_identity is not None:
                    self.db.execute('DELETE FROM vault_discovery WHERE collection=? AND path=? AND value=?',
                        (row[0],row[1],discovery_identity))

    def _source_path(self, descriptor):
        """Validate the saved binding, never a newly configured folder."""
        root=Path(descriptor['root'])
        if stat_key(stat_path(root))[:2]!=descriptor['root_identity']:
            raise PeerSourceUnavailable('Original archive collection root was replaced')
        path=SecureRoot(root).path(descriptor['relative'])
        item=stat_path(path)
        if (str(path)!=descriptor['path'] or not stat.S_ISREG(item.st_mode)
                or stat_key(item)!=descriptor['stat']):
            raise PeerSourceUnavailable('Original archive source is missing or changed')
        return path

    def source_available(self, record):
        descriptor=self.source_file(record['id'])
        if not descriptor or descriptor['bridged']:
            return self.store.object_valid(record['digest'],record['size'],verify=False)
        try:
            self._source_path(descriptor)
            return True
        except (OSError,ValueError,KeyError,StaleFile,PeerError):
            return False

    def source_chunk(self, record, offset):
        """Read one bounded original-file range, checking both sides of I/O."""
        descriptor=self.source_file(record['id'])
        if not descriptor or descriptor['bridged']:
            raise PeerError('Archive does not use a direct source')
        if type(offset) is not int or not 0<=offset<=record['size']:
            raise PeerError('Invalid archive source range')
        try:
            self._source_path(descriptor)
            with self.store.unlocked_io():
                with SecureRoot(descriptor['root']).open_read(descriptor['relative']) as source:
                    if stat_key(stat_read(source))!=descriptor['stat']:
                        raise PeerSourceUnavailable('Original archive source changed before reading')
                    source.seek(offset)
                    chunk=source.read(min(CHUNK_BYTES,record['size']-offset))
                    if stat_key(stat_read(source))!=descriptor['stat']:
                        raise PeerSourceUnavailable('Original archive source changed while reading')
            self._source_path(descriptor)
            if len(chunk)!=min(CHUNK_BYTES,record['size']-offset):
                raise PeerSourceUnavailable('Original archive source ended before its recorded size')
            return chunk
        except (OSError,ValueError,KeyError,StaleFile) as error:
            raise PeerSourceUnavailable('Original archive source is missing or changed') from error

    def backfill(self):
        active={collection:targets for collection,targets in self.targets.items() if targets}
        if not active:
            return
        with self.db:
            # Archive-only journals have no ordinary version sequence to
            # backfill. Newly selected destinations still inherit their saved
            # identities; existing pending and received deliveries stay intact.
            for raw, in self.db.execute('''SELECT vault_outbox.value FROM vault_outbox
                    JOIN vault_source_files ON vault_source_files.id=vault_outbox.id''').fetchall():
                record=json.loads(raw)
                for target in active.get(record['collection'],()):
                    self.db.execute('INSERT OR IGNORE INTO vault_deliveries(id,target,state) VALUES(?,?,?)',
                        (record['id'],target,'pending'))
                self.sync_hold(record['digest'])
            for collection,targets in active.items():
                cursors=[]
                for target in targets:
                    row=self.db.execute('SELECT value FROM metadata WHERE key=?',('vault_backfill:'+collection+':'+target,)).fetchone()
                    cursors.append(int(row[0]) if row else 0)
                maximum=self.db.execute('SELECT coalesce(max(seq),0) FROM versions WHERE collection=?',(collection,)).fetchone()[0]
                for raw, in self.db.execute('SELECT value FROM versions WHERE collection=? AND seq>? AND seq<=? AND instr(value,?)>0 ORDER BY seq',
                        (collection,min(cursors),maximum,'"origin":"'+self.store.device_id+'"')):
                    self.capture_version(json.loads(raw))
                for target in targets:
                    self.db.execute('INSERT OR REPLACE INTO metadata VALUES(?,?)',
                        ('vault_backfill:'+collection+':'+target,str(maximum)))

    def pinned(self, digest):
        # Indexed record identities keep independent custody separate from
        # ordinary versions, including vaults that sync no collections.
        return self.db.execute('''SELECT 1 FROM vault_content WHERE digest=? AND
            (EXISTS(SELECT 1 FROM vault_records WHERE id=vault_content.id AND state='retained')
            OR EXISTS(SELECT 1 FROM vault_incoming WHERE id=vault_content.id)
            OR EXISTS(SELECT 1 FROM vault_deliveries WHERE id=vault_content.id AND state NOT IN ('archived','purged')))
            LIMIT 1''',(digest,)).fetchone() is not None or self.db.execute(
                'SELECT 1 FROM vault_restores WHERE digest=? LIMIT 1',(digest,)).fetchone() is not None

    def pending(self, target, paused=()):
        rows = list(self.db.execute('''SELECT vault_outbox.value FROM vault_outbox JOIN vault_deliveries
            ON vault_outbox.id=vault_deliveries.id WHERE target=? AND state NOT IN ('archived','purged')
            ORDER BY attempts,seq LIMIT ?''', (target,MAX_VERSIONS)))
        records=[]
        with self.db:
            for raw, in rows:
                record=json.loads(raw)
                # Paused entries also advance fairness so they cannot hide the
                # next unpaused collection behind one full metadata batch.
                self.db.execute('UPDATE vault_deliveries SET attempts=attempts+1 WHERE id=? AND target=?',
                    (record['id'],target))
                if record['collection'] in paused:
                    continue
                if len(canonical([*records,record])) > MAX_METADATA_BYTES-1024:
                    break
                records.append(record)
        return records

    def state(self, target, ids, state, error=None, *, integrity=None):
        if state not in ('pending','unsupported','error','source_unavailable','archived','purged'):
            raise PeerError('Invalid archive delivery state')
        with self.db:
            for identity in ids:
                result=self.db.execute('''UPDATE vault_deliveries SET state=?,error=?,
                    received_at=coalesce(received_at,?) WHERE id=? AND target=?''',
                    (state,error,int(time.time()) if state in ('archived','purged') else None,identity,target))
                if result.rowcount != 1:
                    raise PeerError('Unsolicited archive receipt')
                if integrity and identity in integrity:
                    detail=integrity[identity]
                    if (not isinstance(detail,dict) or detail.get('integrity') not in
                            ('verified','needs_check','corrupt','missing')
                            or type(detail.get('receipt_saved')) is not bool
                            or type(detail.get('needs_check')) is not bool
                            or any(detail.get(key) is not None and
                                (type(detail[key]) is not int or detail[key]<0)
                                for key in ('last_verified_at','last_checked_at','received_at'))):
                        raise PeerError('Invalid archive integrity metadata')
                    detail={key:detail.get(key) for key in ('receipt_saved','received_at',
                        'last_verified_at','last_checked_at','integrity','needs_check')}
                    self.db.execute('INSERT OR REPLACE INTO vault_delivery_integrity VALUES(?,?,?)',
                        (identity,target,canonical(detail).decode()))
                digest=self.db.execute('SELECT digest FROM vault_content WHERE id=?',(identity,)).fetchone()[0]
                self.sync_hold(digest)
        if state in ('archived','purged'):
            self.store.fault('archive_outbox_receipt_committed')

    def authorize(self, peer):
        if peer not in self.sources:
            raise PeerError('This paired source is not enabled for vault deposits')

    def receipt_batch(self, target):
        rows=list(self.db.execute('''SELECT vault_deliveries.id FROM vault_deliveries JOIN vault_outbox
            ON vault_deliveries.id=vault_outbox.id WHERE target=? AND state='archived'
            ORDER BY attempts,seq LIMIT ?''',(target,MAX_VERSIONS)))
        with self.db:
            for identity, in rows:
                self.db.execute('UPDATE vault_deliveries SET attempts=attempts+1 WHERE id=? AND target=?',(identity,target))
        return [row[0] for row in rows]

    def receipts(self, peer, ids):
        self.ids(ids)
        result={'archived':[],'purged':[],'missing':[],'corrupt':[],'integrity':{}}
        for identity in ids:
            row=self.db.execute('SELECT source,value,state FROM vault_records WHERE id=?',(identity,)).fetchone()
            if not row:
                result['missing'].append(identity); continue
            if row[0]!=peer:
                raise PeerError('Archive belongs to another source')
            if row[2]=='purged':
                result['purged'].append(identity); continue
            record=json.loads(row[1])
            detail=self.integrity(record)
            result['integrity'][identity]=detail
            # The four legacy groups stay intact. A changed object requests a
            # repair, while the separate detail makes clear that a metadata
            # change is not itself proof of corrupt bytes.
            state='archived' if detail['integrity'] in ('verified','needs_check') and not detail['metadata_changed'] else 'corrupt'
            result[state].append(identity)
        return result

    def integrity(self, record):
        """Read a saved verification and cheap stat; never read payload bytes."""
        row=self.db.execute('''SELECT last_verified_at,last_checked_at,stat,integrity
            FROM vault_integrity WHERE id=?''',(record['id'],)).fetchone()
        last_verified,last_checked,saved,current=row or (None,None,None,'needs_check')
        expected=json.loads(saved) if saved else None
        identity=None
        try:
            item=stat_path(self.store.object_path(record['digest']))
            if not stat.S_ISREG(item.st_mode) or item.st_size!=record['size']:
                current='corrupt'
            else:
                identity=stat_key(item)
                if expected is not None and identity!=expected and current!='corrupt':
                    current='needs_check'
        except FileNotFoundError:
            current='missing'
        except (OSError,PeerError):
            current='needs_check'
        changed=identity is None or expected is not None and identity!=expected
        # Establish a cheap baseline for old receipts, preserving their
        # unknown check time. Never replace a verified baseline on a change.
        baseline=saved or (canonical(identity).decode() if identity is not None else None)
        with self.db:
            self.db.execute('''INSERT OR REPLACE INTO vault_integrity VALUES(?,?,?,?,?)''',
                (record['id'],last_verified,last_checked,baseline,current))
        received=self.db.execute('SELECT updated_at FROM vault_records WHERE id=?',
            (record['id'],)).fetchone()
        return {'receipt_saved':received is not None,'received_at':received[0] if received else None,
            'last_verified_at':last_verified,'last_checked_at':last_checked,
            'integrity':current,'needs_check':current!='verified','metadata_changed':changed}

    def offer(self, peer, records):
        self.authorize(peer)
        if not isinstance(records,list) or len(records)>MAX_VERSIONS or len(canonical(records))>MAX_METADATA_BYTES:
            raise PeerError('Archive batch exceeds bounds')
        missing={}
        with self.db:
            for record in records:
                self.validate(record,peer)
                old=self.db.execute('SELECT value,state FROM vault_records WHERE id=?',(record['id'],)).fetchone()
                if old and old[1] == 'purged':
                    continue
                if old and json.loads(old[0]) != record:
                    raise PeerError('Archive identity was reused with different metadata')
                incoming=self.db.execute('SELECT value FROM vault_incoming WHERE peer=? AND id=?',(peer,record['id'])).fetchone()
                if incoming and json.loads(incoming[0]) != record:
                    raise PeerError('Archive offer changed while transfer was pending')
                self.db.execute('INSERT OR REPLACE INTO vault_incoming VALUES(?,?,?)',
                    (peer,record['id'],canonical(record).decode()))
                self.db.execute('INSERT OR IGNORE INTO vault_content VALUES(?,?,?)',
                    (record['id'],record['digest'],record['size']))
                self.sync_hold(record['digest'])
                if not self.store.object_valid(record['digest'],record['size']):
                    missing[record['digest']]=record['size']
        self.store.fault('archive_offer_committed')
        return [{'digest':digest,'size':size,'offset':self.store.upload_offset(digest,size)} for digest,size in missing.items()]

    def upload_authorized(self, peer, digest, size):
        self.authorize(peer)
        return self.db.execute('''SELECT 1 FROM vault_content JOIN vault_incoming
            ON vault_content.id=vault_incoming.id WHERE peer=? AND digest=? AND size=? LIMIT 1''',
            (peer,digest,size)).fetchone() is not None

    @staticmethod
    def ids(values):
        if (not isinstance(values,list) or len(values)>MAX_VERSIONS or len(set(v for v in values if isinstance(v,str)))!=len(values)
                or any(not isinstance(v,str) or not SHA.fullmatch(v) for v in values)):
            raise PeerError('Invalid archive ID batch')
        return values

    def accept(self, peer, ids):
        self.ids(ids)
        slots=','.join('?' for identity in ids)
        digests=[row[0] for row in self.db.execute('SELECT digest FROM vault_content WHERE id IN ('+slots+')',ids)]
        with self.store.pin_objects(digests):
            return self._accept(peer,ids)

    def _accept(self, peer, ids):
        self.authorize(peer)
        self.ids(ids)
        records, purged, verified, checks = [], [], set(), {}
        for identity in ids:
            old=self.db.execute('SELECT value,state,source FROM vault_records WHERE id=?',(identity,)).fetchone()
            if old and old[2] != peer:
                raise PeerError('Archive belongs to another source')
            if old and old[1] == 'purged':
                purged.append(identity); continue
            incoming=self.db.execute('SELECT value FROM vault_incoming WHERE peer=? AND id=?',(peer,identity)).fetchone()
            if not incoming and not old:
                raise PeerError('Archive was not offered')
            record=self.validate(json.loads(incoming[0] if incoming else old[0]),peer)
            content=(record['digest'],record['size'])
            # A repeated historical receipt is metadata-only. Every newly
            # offered receipt, including deduplication and repair of an older
            # record, must prove its SHA against actual bytes again.
            if incoming or not old:
                if content not in verified and not self.store.object_valid(*content,force=True):
                    self._save_check(record,False)
                    raise PeerError('Cannot acknowledge missing or corrupt archive content')
                verified.add(content)
                checks[identity]=self.store._object_cache[record['digest']]
            else:
                detail=self.integrity(record)
                if detail['integrity'] in ('missing','corrupt') or detail['metadata_changed']:
                    raise PeerError('Cannot acknowledge changed archive content without verification')
            records.append(record)
        with self.db:
            for record in records:
                self.db.execute('INSERT OR IGNORE INTO vault_records VALUES(?,?,?,?,?)',
                    (record['id'],peer,canonical(record).decode(),'retained',int(time.time())))
                if record['id'] in checks:
                    now=int(time.time())
                    self.db.execute('INSERT OR REPLACE INTO vault_integrity VALUES(?,?,?,?,?)',
                        (record['id'],now,now,canonical(checks[record['id']]).decode(),'verified'))
            for identity in ids:
                self.db.execute('DELETE FROM vault_incoming WHERE peer=? AND id=?',(peer,identity))
        self.store.fault('archive_receipt_committed')
        return {'archived':[r['id'] for r in records],'purged':purged,
            'integrity':{record['id']:self.integrity(record) for record in records}}

    def _save_check(self, record, valid):
        """Persist one explicitly completed digest check, including failures."""
        old=self.db.execute('SELECT last_verified_at,stat FROM vault_integrity WHERE id=?',
            (record['id'],)).fetchone()
        last_verified,saved=old or (None,None)
        now=int(time.time())
        identity=None
        try:
            item=stat_path(self.store.object_path(record['digest']))
            identity=stat_key(item)
            state='verified' if valid else 'corrupt'
            if valid and self.store._object_cache.get(record['digest'])!=identity:
                state='needs_check'
        except FileNotFoundError:
            state='missing'
        except (OSError,PeerError):
            state='needs_check'
        if state=='verified':
            last_verified=now
            saved=canonical(identity).decode()
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO vault_integrity VALUES(?,?,?,?,?)',
                (record['id'],last_verified,now,saved,state))
        return self.integrity(record)

    def verify(self, ids=None, *, limit=16, max_bytes=8*1024*1024, restart=False):
        """Explicit bounded full checks; an all-record scan resumes by rowid."""
        if (type(limit) is not int or not 1<=limit<=MAX_VERSIONS
                or type(max_bytes) is not int or not 0<=max_bytes<=self.store.max_object_bytes
                or type(restart) is not bool):
            raise PeerError('Invalid archive integrity check bounds')
        cursor_key='vault_integrity_cursor'
        if ids is not None:
            self.ids(ids)
            rows=[]
            for identity in ids:
                row=self.db.execute("SELECT rowid,value FROM vault_records WHERE id=? AND state='retained'",
                    (identity,)).fetchone()
                if not row:
                    raise PeerError('Unknown retained archive')
                rows.append(row)
            cursor=None
        else:
            row=self.db.execute('SELECT value FROM metadata WHERE key=?',(cursor_key,)).fetchone()
            cursor=0 if restart or not row else int(row[0])
            rows=list(self.db.execute("SELECT rowid,value FROM vault_records WHERE state='retained' AND rowid>? ORDER BY rowid LIMIT ?",
                (cursor,limit+1)))
        results,deferred,used=[],[],0
        for sequence,raw in rows[:limit]:
            record=json.loads(raw)
            if used+record['size']>max_bytes:
                deferred.append(record['id'])
                # The durable cursor must not skip work deferred by a budget.
                if ids is None:
                    break
                continue
            if self.store.cancellation and self.store.cancellation.is_set():
                raise PeerError('Operation cancelled; integrity check remains pending')
            try:
                valid=self.store.object_valid(record['digest'],record['size'],force=True)
            except (OSError,PeerError):
                if self.store.cancellation and self.store.cancellation.is_set():
                    raise
                valid=False
            detail=self._save_check(record,valid)
            used+=record['size']
            results.append({'id':record['id'],**detail})
            if ids is None:
                cursor=sequence
                with self.db:
                    self.db.execute('INSERT OR REPLACE INTO metadata VALUES(?,?)',(cursor_key,str(cursor)))
                self.store.fault('archive_integrity_checked')
        if ids is None:
            pending=self.db.execute("SELECT 1 FROM vault_records WHERE state='retained' AND rowid>? LIMIT 1",(cursor,)).fetchone() is not None
        else:
            pending=bool(deferred) or len(ids)>limit
        return {'records':results,'checked_count':len(results),'checked_bytes':used,
            'pending':pending,'cursor':cursor,'deferred_ids':deferred}

    def get(self, identity, source=None):
        if not isinstance(identity,str) or not SHA.fullmatch(identity):
            raise PeerError('Invalid archive ID')
        row=self.db.execute("SELECT value,source FROM vault_records WHERE id=? AND state='retained'",(identity,)).fetchone()
        if not row or source is not None and row[1] != source:
            raise PeerError('Unknown archive for this source')
        return json.loads(row[0])

    def list(self, limit, offset, source=None):
        clause="state='retained'" + (' AND source=?' if source is not None else '')
        args=() if source is None else (source,)
        records=[]
        for raw, in self.db.execute('SELECT value FROM vault_records WHERE '+clause+' ORDER BY id LIMIT ? OFFSET ?',(*args,limit,offset)):
            record=json.loads(raw)
            detail=self.integrity(record)
            records.append({**self.public(record),'state':'retained',
                'available':detail['integrity'] not in ('missing','corrupt'),**detail})
        total=self.db.execute('SELECT count(*) FROM vault_records WHERE '+clause,args).fetchone()[0]
        return {'records':records,'total':total,'limit':limit,'offset':offset}

    def status(self, limit, offset, paused, include_records=True):
        captured=self.db.execute('SELECT count(*) FROM vault_outbox').fetchone()[0]
        pending=self.db.execute("SELECT count(*) FROM vault_outbox WHERE EXISTS(SELECT 1 FROM vault_deliveries WHERE id=vault_outbox.id AND state NOT IN ('archived','purged'))").fetchone()[0]
        archived=self.db.execute("SELECT count(*) FROM vault_outbox WHERE EXISTS(SELECT 1 FROM vault_deliveries WHERE id=vault_outbox.id) AND NOT EXISTS(SELECT 1 FROM vault_deliveries WHERE id=vault_outbox.id AND state!='archived')").fetchone()[0]
        targets=dict(self.db.execute("SELECT target,count(*) FROM vault_deliveries WHERE state NOT IN ('archived','purged') GROUP BY target"))
        records=[]
        if include_records:
            for raw, in self.db.execute('SELECT value FROM vault_outbox ORDER BY seq LIMIT ? OFFSET ?',(limit,offset)):
                record=json.loads(raw)
                deliveries={target:{'state':'paused' if record['collection'] in paused and state not in ('archived','purged') else state,
                    'received_at':received,'error':error,'receipt_saved':received is not None,
                    **self._delivery_integrity(record['id'],target)} for target,state,received,error in self.db.execute(
                    'SELECT target,state,received_at,error FROM vault_deliveries WHERE id=? ORDER BY target',(record['id'],))}
                records.append({**self.public(record),'targets':deliveries,
                    'sender_bridge':(self.source_file(record['id']) or {}).get('bridged',True),
                    'source_available':self.source_available(record),
                    'complete':bool(deliveries) and all(d['state'] == 'archived' for d in deliveries.values())})
        return {'captured_count':captured,'pending_count':pending,'archived_count':archived,
            'targets_pending':targets,'records':records,'limit':limit,'offset':offset}

    def _delivery_integrity(self, identity, target):
        row=self.db.execute('SELECT value FROM vault_delivery_integrity WHERE id=? AND target=?',
            (identity,target)).fetchone()
        return json.loads(row[0]) if row else {'last_verified_at':None,'last_checked_at':None,
            'integrity':'needs_check','needs_check':True}

    def purge(self, ids):
        self.ids(ids)
        records=[]
        for identity in ids:
            row=self.db.execute('SELECT value FROM vault_records WHERE id=?',(identity,)).fetchone()
            if not row:
                raise PeerError('Unknown archive selected for purge')
            records.append(json.loads(row[0]))
        with self.db:
            for record in records:
                self.db.execute("UPDATE vault_records SET state='purged',updated_at=? WHERE id=?",(int(time.time()),record['id']))
                self.db.execute('DELETE FROM vault_incoming WHERE id=?',(record['id'],))
                self.db.execute('UPDATE object_catalog SET retired_at=coalesce(retired_at,?) WHERE digest=?',
                    (int(time.time())-RETENTION_SECONDS,record['digest']))
                self.db.execute('UPDATE object_catalog SET retired_at=min(retired_at,?) WHERE digest=?',
                    (int(time.time())-RETENTION_SECONDS,record['digest']))
                self.sync_hold(record['digest'])
        self.store.fault('archive_purge_committed')
        return {'purged':ids,'blocked':[],'garbage_collection':self.store.collect_garbage()}


class VaultEngineMixin:
    """Public archive APIs; restores always create an explicitly chosen file."""
    def verify_archives(self, record_ids=None, *, limit=16, max_bytes=8*1024*1024, restart=False):
        with self._filesystem_lock,self.lock:
            return self.store.vault.verify(record_ids,limit=limit,max_bytes=max_bytes,restart=restart)

    def list_archives(self, *, limit=100, offset=0):
        self._pagination(limit,offset)
        with self.lock:
            return self.store.vault.list(limit,offset)['records']

    def archive_status(self, *, limit=100, offset=0, include_records=True):
        self._pagination(limit,offset)
        with self.lock:
            return self.store.vault.status(limit,offset,{name for name,value in self.paused.items() if value},include_records)

    def purge_archives(self, record_ids, confirm=None):
        if confirm != 'PURGE':
            raise PeerError('Explicit archive purge requires PURGE confirmation')
        with self._filesystem_lock,self.lock:
            return self.store.vault.purge(record_ids)

    def _archive_target(self, target):
        if not isinstance(target,(str,Path)) or not Path(target).is_absolute():
            raise PeerError('Archive restore requires an explicit absolute target path')
        target=Path(os.path.abspath(target))
        for owned in (self.store.bridge,self.store.trash,self.store.private,self.store.secrets):
            if target == owned or owned in target.parents:
                raise PeerError('Archive restore target cannot be internal storage')
        ensure_directory(target.parent)
        if target.exists() or target.is_symlink():
            raise PeerError('Restore target already exists; choose a new path')
        collection_path=None
        for name,collection in self.collections.items():
            if collection['root'] and collection['root'] in target.parents:
                relative=target.relative_to(collection['root']).as_posix()
                self._path(name,relative)
                collection_path=(name,relative)
        return target,collection_path

    def _restore_archive_file(self, record, source, target, *, _intent_id=None):
        target,collection_path=self._archive_target(target)
        if not self.store.object_valid(record['digest'],record['size']) and source == self.store.object_path(record['digest']):
            raise PeerError('Archived bytes are missing or corrupt')
        if stat_path(source).st_size != record['size'] or digest_file(source,self._cancel) != record['digest']:
            raise PeerError('Archived bytes are missing or corrupt')
        if not collection_path:
            self._publish_archive_file(record,source,target)
            return {'restored':str(target),'archive_id':record['id'],'version':None}
        name,relative=collection_path
        if self.collections[name].get('mode','sync')=='vault':
            self._publish_archive_file(record,source,target)
            self._observe_vault(name,relative)
            return {'restored':str(target),'archive_id':record['id'],'version':None}
        self._register_path(name,relative)
        immutable=self.store.object_path(record['digest'])
        if not self.store.object_valid(record['digest'],record['size']):
            # The downloaded staging file is already quota-accounted. Promote
            # it instead of requiring another payload allocation for capture.
            if source.parent!=self.store.staging or not re.fullmatch(r'restore-[0-9a-f]{32}',source.name):
                raise PeerError('Restore source lacks a durable immutable object')
            ensure_directory(immutable.parent)
            replaced=stat_path(immutable).st_size if immutable.exists() else 0
            self.store.replace(source,immutable)
            self.store.adjust_usage(-replaced)
            self.store.register_object(record['digest'],record['size'])
        source=immutable
        intent_id=_intent_id or uuid.uuid4().hex
        with self.store.db:
            self.store.db.execute('INSERT OR IGNORE INTO vault_restores VALUES(?,?,?,?,?,?)',
                (intent_id,name,relative,record['digest'],record['size'],canonical({'record':record,'target':str(target)}).decode()))
            self.store.vault.sync_hold(record['digest'])
        self.store.fault('archive_restore_intent_committed')
        try:
            # A failed NOREPLACE publication rolls back the unobserved version,
            # its heads and outbox together. The separately committed restore
            # intent covers a process exit after publication before DB commit.
            with self.store.db:
                version=self.store.local_version(name,relative,'file',record['digest'],record['size'],resolve=True,
                    pending_entry={'kind':'deleted','digest':None,'size':0,'stat':None},_commit=False)
                self._publish_archive_file(record,source,target)
                self.store.fault('archive_restore_published')
                current=self._entry(name,relative,hash_content=True)
                if not self._same_value(current,version):
                    raise PeerError('Restore target changed; preserving the new file')
                self.store.db.execute('DELETE FROM vault_restores WHERE id=?',(intent_id,))
                self.store.vault.sync_hold(record['digest'])
                self._finish_apply(version,version['clock'],current)
        except BaseException:
            # Retain a recoverable intent only if our complete publication is
            # present. A competing target is preserved without a claimed edit.
            try:
                current=self._entry(name,relative,hash_content=True)
                ours=current['kind']=='file' and current['digest']==record['digest'] and current['size']==record['size']
            except (OSError,PeerError):
                ours=True
            if not ours:
                with self.store.db:
                    self.store.db.execute('DELETE FROM vault_restores WHERE id=?',(intent_id,))
                    self.store.vault.sync_hold(record['digest'])
            raise
        return {'restored':str(target),'archive_id':record['id'],'version':version['id']}

    def _publish_archive_file(self, record, source, target):
        # A conditional check followed by os.replace can clobber a file created
        # in the gap. Publish a complete flushed file with an atomic operation
        # that fails if the destination exists, holding parent directories.
        guard = self.platform._parent_guard(target) if self.platform else _fallback_parent(target)
        with guard as parent_fd:
            temporary=target.parent/('.syncslop-write-'+uuid.uuid4().hex)
            flags=os.O_WRONLY|os.O_CREAT|os.O_EXCL|getattr(os,'O_NOFOLLOW',0)
            descriptor=os.open(temporary if os.name=='nt' or parent_fd is None else temporary.name,
                flags,0o600,**({} if os.name=='nt' or parent_fd is None else {'dir_fd':parent_fd}))
            try:
                with open(source,'rb') as reader,os.fdopen(descriptor,'wb') as output:
                    self.store.copy_stream(reader,output)
                    output.flush(); os.fsync(output.fileno())
                if digest_file(temporary,self._cancel)!=record['digest']:
                    raise PeerError('Archive changed during restore')
                if os.name=='nt':
                    os.rename(temporary,target)  # Windows rename never replaces.
                elif parent_fd is not None:
                    _publish_no_replace(temporary.name,target.name,parent_fd)
                    os.fsync(parent_fd)
                else:
                    os.link(temporary,target,follow_symlinks=False)
                    self.store.fsync_directory(target.parent)
            finally:
                if os.name=='nt' or parent_fd is None:
                    temporary.unlink(missing_ok=True)
                else:
                    try:
                        os.unlink(temporary.name,dir_fd=parent_fd)
                        os.fsync(parent_fd)
                    except FileNotFoundError:
                        pass
    def _recover_vault_restores(self):
        with self._filesystem_lock,self.lock:
            for identity,name,relative,digest,size,raw in list(self.store.db.execute('SELECT * FROM vault_restores')):
                if (name not in self.collections or not self.collections[name]['root'] or self.paused[name]
                        or self.collections[name].get('mode','sync')=='vault'
                        or is_git_path(relative) and self._excluded(name,relative)):
                    continue
                intent=json.loads(raw)
                record,target=intent['record'],Path(intent['target'])
                try:
                    if self._path(name,relative)!=target:
                        raise PeerError('Restore collection location changed')
                    current=self._entry(name,relative,hash_content=True)
                    if current['kind']=='deleted':
                        self._restore_archive_file(record,self.store.object_path(digest),target,_intent_id=identity)
                        continue
                    with self.store.db:
                        if current['kind']=='file' and current['digest']==digest and current['size']==size:
                            self.store.local_version(name,relative,'file',digest,size,current['stat'],resolve=True,_commit=False)
                        # A different file belongs to its creator. No restore
                        # version is emitted for a publication that never won.
                        self.store.db.execute('DELETE FROM vault_restores WHERE id=?',(identity,))
                        self.store.vault.sync_hold(digest)
                except (OSError,PeerError,ValueError) as error:
                    self._errors['archive-restore']=type(error).__name__

    def restore_archive(self, record_id, target):
        with self._filesystem_lock,self.lock:
            record=self.store.vault.get(record_id)
            return self._restore_archive_file(record,self.store.object_path(record['digest']),target)

    def list_remote_archives(self, peer_id, *, limit=100, offset=0):
        self._pagination(limit,offset)
        from peer_transport import PeerClient
        return PeerClient(self,peer_id).archive_list(limit,offset)

    def restore_remote_archive(self, peer_id, record_id, target):
        from peer_transport import PeerClient
        with self._filesystem_lock:
            with self.lock:
                self._archive_target(target)
            return PeerClient(self,peer_id).archive_restore(record_id,target)


@contextmanager
def _fallback_parent(target):
    ensure_directory(target.parent)
    yield None


def _publish_no_replace(source, target, parent_fd):
    """Atomic create on Linux FAT/exFAT and native filesystems, without clobber."""
    import ctypes
    import errno
    import sys
    if sys.platform.startswith('linux'):
        libc=ctypes.CDLL(None,use_errno=True)
        rename=getattr(libc,'renameat2',None)
        if rename:
            rename.argtypes=[ctypes.c_int,ctypes.c_char_p,ctypes.c_int,ctypes.c_char_p,ctypes.c_uint]
            rename.restype=ctypes.c_int
            if rename(parent_fd,os.fsencode(source),parent_fd,os.fsencode(target),1)==0:
                return
            failure=ctypes.get_errno()
            if failure not in (errno.ENOSYS,errno.EINVAL,errno.ENOTSUP):
                raise OSError(failure,os.strerror(failure))
    if not hasattr(os,'link'):  # Termux builds Python without it.
        raise PeerError('This filesystem does not support atomic no-overwrite restore')
    try:
        os.link(source,target,src_dir_fd=parent_fd,dst_dir_fd=parent_fd,follow_symlinks=False)
    except OSError as error:
        if error.errno in (errno.EPERM,errno.ENOTSUP,errno.EOPNOTSUPP):
            raise PeerError('This filesystem does not support atomic no-overwrite restore') from error
        raise
