#!/usr/bin/env python3
import argparse
from contextlib import closing
import fcntl
import grp
import hashlib
import json
import os
import re
import shutil
import sqlite3
import time
import uuid
from pathlib import Path, PurePosixPath


ID_RE = re.compile(r"[0-9a-f]{32}")
DEVICE_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")
SHA_RE = re.compile(r"[0-9a-f]{64}")
DEFAULT_DEVICES = (
    "laptop", "phone",
    "agent-laptop", "agent-phone", "coordinator",
)


class QueueError(Exception):
    pass


def digest(path):
    value = hashlib.sha256()
    with open(path, "rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            value.update(chunk)
    return value.hexdigest()


def safe_path(value):
    path = PurePosixPath(value)
    if path.is_absolute() or not path.parts or ".." in path.parts:
        raise QueueError("path must be relative and cannot contain '..'")
    return path.as_posix()


def load_json(path):
    if path.stat().st_size > 65536:
        raise QueueError("metadata exceeds 64 KiB")
    with open(path, encoding="utf-8") as file:
        value = json.load(file)
    if not isinstance(value, dict):
        raise QueueError("metadata must be a JSON object")
    return value


# Phone staging: the phone may leave verified files here while the laptop is away.
# These limits are part of the protocol with worker/bridge_client.py.
# This lives in the queue module, not its own file, because servers released
# before 0.4.6.20 accept only the exact file inventory they already know.
CAPACITY = 1_000_000_000
OFFER_LIMIT = 24
PRIORITY = ("documents", "pictures")
HEADROOM = 128 * 1024 * 1024
LEASE_SECONDS = 20 * 60
PRIORITY_RESERVE = 100_000_000


class RelayStore:
    """All mutations run under the queue's existing worker lock."""

    def __init__(self, queue):
        self.queue = queue
        self.root = queue.state / 'phone-relay'

    def init(self, db):
        self.root.mkdir(exist_ok=True, mode=0o700)
        db.execute("""CREATE TABLE IF NOT EXISTS phone_relay (
            id TEXT PRIMARY KEY, collection TEXT NOT NULL, path TEXT NOT NULL,
            size INTEGER NOT NULL, expires INTEGER NOT NULL, sha256 TEXT
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS phone_relay_delivered (
            id TEXT PRIMARY KEY, sha256 TEXT NOT NULL, delivered INTEGER NOT NULL
        )""")
        db.execute('CREATE INDEX IF NOT EXISTS phone_relay_path ON phone_relay(collection,path,sha256)')

    def blob(self, token):
        return self.root / (token + '.blob')

    def sweep(self, db, now):
        # Phone workers still offer Git metadata, and hold back their other
        # changes while an offer waits. No plan will ever use these files, so
        # confirm the verified upload and drop this copy. The phone keeps its own.
        from cloud import GIT_PATH_SQL
        for row in db.execute('SELECT id,sha256 FROM phone_relay WHERE sha256 IS NOT NULL AND '
                              + GIT_PATH_SQL).fetchall():
            self.blob(row['id']).unlink(missing_ok=True)
            db.execute('INSERT OR REPLACE INTO phone_relay_delivered VALUES (?,?,?)',
                       (row['id'], row['sha256'], now))
            db.execute('DELETE FROM phone_relay WHERE id=?', (row['id'],))
        for row in db.execute('SELECT id FROM phone_relay WHERE sha256 IS NULL AND expires<=?', (now,)):
            token = row['id']
            for suffix in ('.relay.part', '.relay.blob'):
                (self.queue.incoming / (token + suffix)).unlink(missing_ok=True)
            self.blob(token).unlink(missing_ok=True)
        db.execute('DELETE FROM phone_relay WHERE sha256 IS NULL AND expires<=?', (now,))
        db.execute('DELETE FROM phone_relay_delivered WHERE delivered<?', (now - 14 * 86400,))

    def offer(self, db, value, now, paused):
        required = {'files', 'pending', 'bytes', 'oversized'}
        if (not isinstance(value, dict) or set(value) not in (required, required | {'oversized_files'})
                or not isinstance(value['files'], list) or len(value['files']) > OFFER_LIMIT
                or any(type(value[key]) is not int or value[key] < 0 for key in ('pending', 'bytes', 'oversized'))):
            raise ValueError('invalid phone relay offer')
        from cloud import CloudError, valid_name, valid_path
        from sync_status import safe_display_path
        files = []
        try:
            oversized = value.get('oversized_files', [])
            if not isinstance(oversized, list) or len(oversized) > min(4, value['oversized']):
                raise ValueError('invalid oversized relay list')
            for row in oversized:
                if (not isinstance(row, list) or len(row) != 3 or not isinstance(row[0], str)
                        or safe_display_path(row[1]) is None or type(row[2]) is not int or row[2] <= CAPACITY):
                    raise ValueError('invalid oversized relay file')
                valid_name(row[0], 'collection')
            for row in value['files']:
                if not isinstance(row, list) or len(row) != 4:
                    raise ValueError('invalid phone relay file')
                token, collection, path, size = row
                if (not isinstance(token, str) or not ID_RE.fullmatch(token)
                        or not isinstance(collection, str) or not isinstance(path, str)
                        or type(size) is not int or not 0 <= size <= CAPACITY):
                    raise ValueError('invalid phone relay file')
                files.append((token, valid_name(collection, 'collection'), valid_path(path), size))
        except CloudError as error:
            raise ValueError('invalid phone relay path') from error
        used, reserved = db.execute("""SELECT COALESCE(sum(size),0),
            COALESCE(sum(CASE WHEN sha256 IS NULL THEN size ELSE 0 END),0)
            FROM phone_relay""").fetchone()
        cap_available = CAPACITY - used
        available = min(cap_available, shutil.disk_usage(self.queue.root).free - HEADROOM - reserved)
        for token, collection, path, size in files:
            if collection in paused:
                continue
            if db.execute('SELECT 1 FROM phone_relay WHERE id=? UNION ALL SELECT 1 FROM phone_relay_delivered WHERE id=?',
                          (token, token)).fetchone():
                continue
            allowance = (available if collection in PRIORITY or size > CAPACITY - PRIORITY_RESERVE
                         else min(available, cap_available - PRIORITY_RESERVE))
            if size > max(0, allowance) or available < 0:
                continue
            if db.execute('SELECT count(*) FROM phone_relay').fetchone()[0] >= 4096:
                break
            db.execute('INSERT INTO phone_relay VALUES (?,?,?,?,?,NULL)',
                       (token, collection, path, size, now + LEASE_SECONDS))
            available -= size
            cap_available -= size
        return files

    def complete(self, db, claim, digest, paused):
        token = claim.name.removesuffix('.relay.ready')
        if not ID_RE.fullmatch(token):
            raise ValueError('invalid phone relay upload id')
        row = db.execute('SELECT * FROM phone_relay WHERE id=?', (token,)).fetchone()
        incoming = self.queue.incoming / (token + '.relay.blob')
        blob = self.blob(token)
        if row is None:
            incoming.unlink(missing_ok=True)
            return
        if row['sha256'] is not None:
            incoming.unlink(missing_ok=True)
            return
        if row['collection'] in paused:
            incoming.unlink(missing_ok=True)
            return
        # A file already moved before a crash can be committed on replay.
        source = blob if blob.exists() else incoming
        if not source.is_file() or source.is_symlink() or source.stat().st_size != row['size']:
            incoming.unlink(missing_ok=True)
            raise ValueError('phone relay upload does not match its reservation')
        if not blob.exists():
            os.replace(source, blob)
        self.queue._shared(blob, 0o640)
        with blob.open('rb') as content:
            os.fsync(content.fileno())
        sha = digest(blob)
        directory = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        db.execute('UPDATE phone_relay SET sha256=? WHERE id=?', (sha, token))

    def process(self, digest):
        offer = self.queue.incoming / 'phone.relay-offer.json'
        processing = self.root / 'incoming-offer.json'
        latest = self.root / 'offer.json'
        now = int(time.time())
        pause = self.root / 'paused.json'
        paused = set(json.loads(pause.read_bytes())) if pause.exists() else set()
        with closing(self.queue.connect()) as db:
            for claim in sorted(self.queue.incoming.glob('*.relay.ready')):
                try:
                    with db:
                        self.complete(db, claim, digest, paused)
                except ValueError:
                    pass
                claim.unlink(missing_ok=True)
            with db:
                self.sweep(db, now)
                if offer.exists():
                    os.replace(offer, processing)
                if processing.exists():
                    try:
                        if processing.is_symlink():
                            raise ValueError('invalid phone relay offer file')
                        with processing.open('rb') as source:
                            raw = source.read(65537)
                        if len(raw) > 65536:
                            raise ValueError('phone relay offer is too large')
                        value = json.loads(raw)
                        self.offer(db, value, now, paused)
                        self.queue.atomic_json(latest, value)
                    except (ValueError, UnicodeError):
                        pass
                    finally:
                        processing.unlink(missing_ok=True)
                if not latest.exists():
                    return
                value = json.loads(latest.read_bytes())
                files = self.offer(db, value, now, paused)
                status = {'capacity': CAPACITY, 'pending': value['pending'], 'bytes': value['bytes'],
                          'oversized': value['oversized'], 'saved': 0, 'saved_bytes': 0}
                status['saved'], status['saved_bytes'] = db.execute(
                    'SELECT count(*),COALESCE(sum(size),0) FROM phone_relay WHERE sha256 IS NOT NULL'
                ).fetchone()
                status['waiting'] = max(0, status['pending'])
                reply = {'grants': {}, 'receipts': {}}
                for token, collection, _, _ in files:
                    row = db.execute('SELECT expires,sha256 FROM phone_relay WHERE id=?', (token,)).fetchone()
                    if row is None:
                        delivered = db.execute('SELECT sha256 FROM phone_relay_delivered WHERE id=?', (token,)).fetchone()
                        if delivered:
                            reply['receipts'][token] = delivered['sha256']
                        continue
                    if row['sha256']:
                        reply['receipts'][token] = row['sha256']
                    elif collection not in paused:
                        reply['grants'][token] = row['expires']
                        partial = self.queue.incoming / (token + '.relay.part')
                        if partial.is_file() and not partial.is_symlink():
                            reply.setdefault('partials', []).append(token)
                status['waiting'] = max(0, status['pending'] - len(reply['receipts']))
                status['bytes'] = max(0, status['bytes'] - sum(
                    row[3] for row in files if row[0] in reply['receipts']))
                awaiting = [row for row in files if row[0] not in reply['receipts']]
                status['state'] = ('ready' if reply['grants'] else
                                   'paused' if awaiting and all(row[1] in paused for row in awaiting) else
                                   'waiting_space' if awaiting else
                                   'queued' if status['waiting'] > status['oversized'] else
                                   'oversized' if status['waiting'] else
                                   'saved' if status['saved'] else 'idle')
                self.write_changed(self.root / 'status.json', status)
                self.write_changed(self.queue.outgoing / 'agent-phone' / 'relay.json', reply)

    def write_changed(self, path, value):
        if not path.exists() or json.loads(path.read_bytes()) != value:
            self.queue.atomic_json(path, value)

    def match(self, db, collection, item):
        row = db.execute('SELECT id FROM phone_relay WHERE collection=? AND path=? AND size=? AND sha256=?',
                         (collection, item['path'], item['size'], item['source_sha256'])).fetchone()
        return row['id'] if row and self.blob(row['id']).is_file() else None

    def matching_paths(self, collection, operations):
        with closing(self.queue.connect()) as db:
            return {item['path'] for item in operations
                    if item['action'] == 'put' and item['source_device'] == 'phone'
                    and self.match(db, collection, item)}

    def has_staged(self, collection, path):
        with closing(self.queue.connect()) as db:
            return db.execute('SELECT 1 FROM phone_relay WHERE collection=? AND path=? AND sha256 IS NOT NULL',
                              (collection, path)).fetchone() is not None

    def set_paused(self, collections):
        path = self.root / 'paused.json'
        if path.exists() and json.loads(path.read_bytes()) == collections:
            return
        with open(self.queue.state / 'worker.lock', 'a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.write_changed(path, collections)

    def forward(self, collection, plan):
        staged = []
        with open(self.queue.state / 'worker.lock', 'a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with closing(self.queue.connect()) as db:
                for item in plan['operations']:
                    if item['action'] != 'put' or item['source_device'] != 'phone':
                        continue
                    token = self.match(db, collection, item)
                    if token is None:
                        continue
                    transfer = uuid.uuid4().hex
                    manifest = {'version': 1, 'id': transfer, 'source': 'agent-phone',
                                'destination': 'agent-laptop', 'size': item['size'],
                                'path': f"staging/{plan['id']}/{item['path']}",
                                'sha256': item['source_sha256']}
                    blob = self.queue.objects / (transfer + '.blob')
                    os.link(self.blob(token), blob)
                    try:
                        with db:
                            db.execute('INSERT INTO transfers (id,source,destination,path,size,sha256,state) VALUES (?,?,?,?,?,?,?)',
                                       (transfer, 'agent-phone', 'agent-laptop', manifest['path'],
                                        manifest['size'], manifest['sha256'], 'ready'))
                            self.queue.publish(manifest)
                    except BaseException:
                        self.queue.cleanup_transfer(transfer, 'agent-laptop')
                        raise
                    staged.append(item['path'])
            if staged:
                self.queue.rebuild_indexes()
        return staged

    def release_verified(self, collection, entries, digest):
        with open(self.queue.state / 'worker.lock', 'a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with closing(self.queue.connect()) as db, db:
                for item in entries:
                    if item['kind'] != 'file':
                        continue
                    rows = db.execute('SELECT id FROM phone_relay WHERE collection=? AND path=? AND size=? AND sha256=?',
                                      (collection, item['path'], item['size'], item['sha256'])).fetchall()
                    for row in rows:
                        self.blob(row['id']).unlink(missing_ok=True)
                        db.execute('INSERT OR REPLACE INTO phone_relay_delivered VALUES (?,?,?)',
                                   (row['id'], item['sha256'], int(time.time())))
                        db.execute('DELETE FROM phone_relay WHERE id=?', (row['id'],))
            self.process(digest)
            self.queue.rebuild_indexes()


class Queue:
    def __init__(self, root, shared_gid=None):
        self.root = Path(root)
        self.incoming = self.root / "incoming"
        self.objects = self.root / "objects"
        self.outgoing = self.root / "outgoing"
        self.state = self.root / "state"
        self.rejected = self.state / "rejected"
        self.db_path = self.state / "bridge.sqlite"
        self._initialized = False
        self._processed_marker = None
        self._processed_at = None
        self._housekeeping_at = None
        if shared_gid is None:
            try:
                shared_gid = grp.getgrnam(os.environ.get('SYNCSLOP_QUEUE_GROUP', 'syncslop-sftp')).gr_gid
            except KeyError:
                if os.environ.get('SYNCSLOP_QUEUE_GROUP'):
                    raise QueueError('Configured SFTP queue group does not exist')
                shared_gid = os.getgid()
        self.shared_gid = shared_gid
        self.phone_relay = RelayStore(self)

    def _shared(self, path, mode):
        os.chmod(path, mode)
        current = path.stat()
        root_owner = os.geteuid() == 0
        if current.st_gid != self.shared_gid or (root_owner and current.st_uid != 0):
            # Owners may assign a file to a group they belong to without root.
            # Preserve ownership and let permission errors stop publication.
            os.chown(path, 0 if root_owner else -1, self.shared_gid)

    def init(self):
        self.incoming.mkdir(parents=True, exist_ok=True)
        self.objects.mkdir(parents=True, exist_ok=True)
        self.outgoing.mkdir(parents=True, exist_ok=True)
        self.state.mkdir(parents=True, exist_ok=True)
        self.rejected.mkdir(exist_ok=True)
        os.chmod(self.objects, 0o700)
        os.chmod(self.state, 0o700)
        os.chmod(self.rejected, 0o700)
        self._shared(self.outgoing, 0o750)
        for device in DEFAULT_DEVICES:
            directory = self.outgoing / device
            directory.mkdir(exist_ok=True)
            self._shared(directory, 0o750)

        with open(self.state / "worker.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            db = sqlite3.connect(self.db_path)
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=FULL")
            with db:
                db.executescript("""
                CREATE TABLE IF NOT EXISTS transfers (
                    id TEXT PRIMARY KEY,
                    source TEXT NOT NULL,
                    destination TEXT NOT NULL,
                    path TEXT NOT NULL,
                    size INTEGER NOT NULL CHECK (size >= 0),
                    sha256 TEXT NOT NULL,
                    state TEXT NOT NULL CHECK (state IN ('ready','acknowledged')),
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    acknowledged_at TEXT
                );
                CREATE INDEX IF NOT EXISTS transfers_ready_by_destination
                    ON transfers(destination,created_at,id) WHERE state='ready';
                CREATE INDEX IF NOT EXISTS transfers_ready_by_path
                    ON transfers(destination,path) WHERE state='ready';
                PRAGMA user_version = 1;
                """)
                self.phone_relay.init(db)
            db.close()
            os.chmod(self.db_path, 0o600)
            self.rebuild_indexes()
        self._initialized = True

    def connect(self):
        db = sqlite3.connect(self.db_path)
        db.row_factory = sqlite3.Row
        return db

    def validate_manifest(self, value, expected_id):
        required = {"version", "id", "source", "destination", "path", "size", "sha256"}
        if not required.issubset(value):
            raise QueueError("manifest is missing required fields")
        if value["version"] != 1 or value["id"] != expected_id:
            raise QueueError("manifest version or id is invalid")
        if not ID_RE.fullmatch(value["id"]):
            raise QueueError("transfer id is invalid")
        if not DEVICE_RE.fullmatch(value["source"]) or not DEVICE_RE.fullmatch(value["destination"]):
            raise QueueError("device name is invalid")
        if value["source"] == value["destination"]:
            raise QueueError("source and destination must differ")
        value["path"] = safe_path(value["path"])
        if not isinstance(value["size"], int) or isinstance(value["size"], bool) or value["size"] < 0:
            raise QueueError("size is invalid")
        if not isinstance(value["sha256"], str) or not SHA_RE.fullmatch(value["sha256"]):
            raise QueueError("sha256 is invalid")
        return {key: value[key] for key in required}

    def manifest_from_row(self, row):
        return {
            "version": 1,
            "id": row["id"],
            "source": row["source"],
            "destination": row["destination"],
            "path": row["path"],
            "size": row["size"],
            "sha256": row["sha256"],
        }

    def atomic_json(self, path, value):
        temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        with open(temporary, "x", encoding="utf-8") as file:
            json.dump(value, file, sort_keys=True, separators=(",", ":"))
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        self._shared(temporary, 0o640)
        os.replace(temporary, path)

    def publish(self, manifest):
        directory = self.outgoing / manifest["destination"]
        directory.mkdir(exist_ok=True)
        self._shared(directory, 0o750)
        object_path = self.objects / f"{manifest['id']}.blob"
        outgoing_blob = directory / f"{manifest['id']}.blob"
        if outgoing_blob.exists():
            if digest(outgoing_blob) != manifest["sha256"]:
                raise QueueError("published object conflicts with the manifest")
        else:
            os.link(object_path, outgoing_blob)
        self.atomic_json(directory / f"{manifest['id']}.manifest.json", manifest)

    def ingest(self, manifest_path):
        transfer_id = manifest_path.name.removesuffix(".manifest.json")
        if not ID_RE.fullmatch(transfer_id):
            raise QueueError("manifest filename has an invalid transfer id")
        manifest = self.validate_manifest(load_json(manifest_path), transfer_id)
        incoming_blob = self.incoming / f"{transfer_id}.blob"
        object_path = self.objects / f"{transfer_id}.blob"

        if object_path.exists():
            candidate = object_path
        elif incoming_blob.exists() and incoming_blob.is_file() and not incoming_blob.is_symlink():
            candidate = incoming_blob
        else:
            raise QueueError("complete upload blob is missing")
        if candidate.stat().st_size != manifest["size"] or digest(candidate) != manifest["sha256"]:
            raise QueueError("uploaded blob does not match its manifest")

        db = self.connect()
        old = db.execute("SELECT * FROM transfers WHERE id=?", (transfer_id,)).fetchone()
        if old:
            old_manifest = self.manifest_from_row(old)
            if old_manifest != manifest:
                db.close()
                raise QueueError("transfer id already has different metadata")
            state = old["state"]
        else:
            state = "ready"
        db.close()

        if state == "acknowledged":
            self.cleanup_transfer(transfer_id, manifest["destination"])
            incoming_blob.unlink(missing_ok=True)
            manifest_path.unlink()
            return

        if not object_path.exists():
            os.replace(incoming_blob, object_path)
        self._shared(object_path, 0o640)

        if not old:
            db = self.connect()
            with db:
                db.execute(
                    """INSERT INTO transfers
                       (id,source,destination,path,size,sha256,state)
                       VALUES (?,?,?,?,?,?,'ready')""",
                    (
                        manifest["id"], manifest["source"], manifest["destination"],
                        manifest["path"], manifest["size"], manifest["sha256"],
                    ),
                )
            db.close()

        if state == "ready":
            self.publish(manifest)
        if incoming_blob.exists():
            incoming_blob.unlink()
        manifest_path.unlink()

    def acknowledge(self, ack_path):
        transfer_id = ack_path.name.removesuffix(".ack.json")
        if not ID_RE.fullmatch(transfer_id):
            raise QueueError("ack filename has an invalid transfer id")
        ack = load_json(ack_path)
        if ack.get("version") != 1 or ack.get("id") != transfer_id:
            raise QueueError("ack version or id is invalid")
        if not DEVICE_RE.fullmatch(str(ack.get("destination", ""))):
            raise QueueError("ack destination is invalid")
        if not SHA_RE.fullmatch(str(ack.get("sha256", ""))):
            raise QueueError("ack sha256 is invalid")

        db = self.connect()
        row = db.execute("SELECT * FROM transfers WHERE id=?", (transfer_id,)).fetchone()
        if not row:
            db.close()
            raise QueueError("ack references an unknown transfer")
        if ack["destination"] != row["destination"] or ack["sha256"] != row["sha256"]:
            db.close()
            raise QueueError("ack does not match the transfer")
        if row["state"] == "ready":
            with db:
                db.execute(
                    """UPDATE transfers SET state='acknowledged',
                       acknowledged_at=CURRENT_TIMESTAMP WHERE id=?""",
                    (transfer_id,),
                )
        db.close()
        ack_path.unlink()
        self.cleanup_transfer(transfer_id, row["destination"])

    def cleanup_transfer(self, transfer_id, destination):
        for path in (
            self.objects / f"{transfer_id}.blob",
            self.outgoing / destination / f"{transfer_id}.blob",
            self.outgoing / destination / f"{transfer_id}.manifest.json",
        ):
            path.unlink(missing_ok=True)

    def cleanup_acknowledged(self):
        db = self.connect()
        rows = db.execute(
            "SELECT id,destination FROM transfers WHERE state='acknowledged'"
        ).fetchall()
        db.close()
        for row in rows:
            self.cleanup_transfer(row["id"], row["destination"])
        db = self.connect()
        with db:
            db.execute(
                """DELETE FROM transfers
                   WHERE state='acknowledged'
                     AND acknowledged_at < datetime('now','-7 days')"""
            )
            db.execute(
                """DELETE FROM transfers WHERE id IN (
                       SELECT id FROM transfers WHERE state='acknowledged'
                       ORDER BY acknowledged_at DESC,id DESC LIMIT -1 OFFSET 10000
                   )"""
            )
        db.close()

    def reject_incoming(self, path):
        transfer_id = path.name.split(".", 1)[0]
        rejected = self.rejected / path.name
        os.replace(path, rejected)
        if ID_RE.fullmatch(transfer_id):
            (self.incoming / f"{transfer_id}.blob").unlink(missing_ok=True)
        files = sorted(
            self.rejected.iterdir(),
            key=lambda item: (item.stat().st_mtime_ns, item.name),
            reverse=True,
        )
        for old in files[100:]:
            if old.is_file() and not old.is_symlink():
                old.unlink(missing_ok=True)

    def cleanup_stale_uploads(self, max_age=86400):
        cutoff = time.time() - max_age
        for path in self.incoming.iterdir():
            if not path.is_file() or path.is_symlink() or path.stat().st_mtime >= cutoff:
                continue
            if path.name.endswith(".part"):
                path.unlink(missing_ok=True)
            elif path.name.endswith(".blob"):
                transfer_id = path.name.removesuffix(".blob")
                manifest = self.incoming / f"{transfer_id}.manifest.json"
                if not manifest.exists():
                    path.unlink(missing_ok=True)

    def rebuild_indexes(self):
        db = self.connect()
        rows = db.execute(
            "SELECT * FROM transfers WHERE state='ready' ORDER BY created_at,id"
        ).fetchall()
        destinations = set(DEFAULT_DEVICES)
        destinations.update(row["destination"] for row in rows)
        db.close()
        for destination in destinations:
            directory = self.outgoing / destination
            directory.mkdir(exist_ok=True)
            self._shared(directory, 0o750)
            transfers = [self.manifest_from_row(row) for row in rows if row["destination"] == destination]
            index = directory / "index.json"
            value = {"version": 1, "transfers": transfers}
            if destination == "agent-phone":
                relay = directory / "relay.json"
                value["phone_relay"] = {**(load_json(relay) if relay.exists() else {"grants": {}, "receipts": {}}),
                                        "issue_paths": True}
            encoded = (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode()
            try:
                if index.read_bytes() == encoded:
                    continue
            except FileNotFoundError:
                pass
            self.atomic_json(index, value)

    def process(self, initialize=True, housekeeping_interval=300):
        if initialize and not self._initialized:
            self.init()
        errors = []
        lock_path = self.state / "worker.lock"
        with open(lock_path, "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            marker = self.incoming_marker()
            now = time.monotonic()
            if self._housekeeping_at is None or now - self._housekeeping_at >= housekeeping_interval:
                self.cleanup_acknowledged()
                self.cleanup_stale_uploads()
                self._housekeeping_at = time.monotonic()
            for path in sorted(self.incoming.glob("*.manifest.json")):
                try:
                    self.ingest(path)
                except (QueueError, json.JSONDecodeError) as error:
                    errors.append(f"{path.name}: {error}")
                    self.reject_incoming(path)
                except OSError as error:
                    errors.append(f"{path.name}: {error}")
            for path in sorted(self.incoming.glob("*.ack.json")):
                try:
                    self.acknowledge(path)
                except (QueueError, json.JSONDecodeError) as error:
                    errors.append(f"{path.name}: {error}")
                    self.reject_incoming(path)
                except OSError as error:
                    errors.append(f"{path.name}: {error}")
            self.phone_relay.process(digest)
            self.rebuild_indexes()
            # Keep the marker from before the pass so arrivals during processing
            # get another pass, including files outside the glob snapshots.
            self._processed_marker = marker
            self._processed_at = time.monotonic()
        return errors

    def process_if_changed(self, fallback=300):
        """Skip queue processing while inputs are unchanged; retain recovery."""
        if not self._initialized:
            self.init()
        if (
            self._processed_marker == self.incoming_marker()
            and self._processed_at is not None
            and time.monotonic() - self._processed_at < fallback
        ):
            return []
        return self.process(housekeeping_interval=fallback)

    def incoming_marker(self):
        """Return one cheap value that changes when an upload is added."""
        item = self.incoming.stat()
        return item.st_mtime_ns, item.st_ctime_ns

    def wait_for_input(self, marker, timeout, interval=0.25):
        """Wait by stating only the queue directory, never collection trees."""
        deadline = time.monotonic() + timeout
        while True:
            current = self.incoming_marker()
            if current != marker:
                return current
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            time.sleep(min(interval, remaining))

    def watch(self, interval=0.25, fallback=300, debounce=0.1):
        """Process uploads promptly and run periodic housekeeping."""
        self.init()
        marker = self.incoming_marker()
        while True:
            for error in self.process(initialize=False, housekeeping_interval=fallback):
                print(f"rejected: {error}", file=os.sys.stderr, flush=True)

            current = self.incoming_marker()
            if current != marker:
                marker = current
                continue

            changed = self.wait_for_input(marker, fallback, interval)
            if changed is not None:
                marker = changed
                if debounce:
                    time.sleep(debounce)

    def status(self):
        db = self.connect()
        rows = db.execute(
            """SELECT id,source,destination,path,size,sha256,state,created_at,acknowledged_at
               FROM transfers ORDER BY created_at,id"""
        ).fetchall()
        db.close()
        return [dict(row) for row in rows]


def main():
    parser = argparse.ArgumentParser(description="process the bounded SFTP bridge queue")
    parser.add_argument("command", choices=("init", "process", "status", "watch"))
    parser.add_argument("queue", type=Path)
    parser.add_argument("--interval", type=float, default=0.25)
    parser.add_argument("--fallback", type=float, default=300)
    parser.add_argument("--debounce", type=float, default=0.1)
    args = parser.parse_args()
    if args.interval < 0.05 or args.interval > 10:
        parser.error("--interval must be between 0.05 and 10 seconds")
    if args.fallback < 10 or args.fallback > 3600:
        parser.error("--fallback must be between 10 and 3600 seconds")
    if args.debounce < 0 or args.debounce > 5:
        parser.error("--debounce must be between 0 and 5 seconds")
    queue = Queue(args.queue)
    try:
        if args.command == "init":
            queue.init()
        elif args.command == "process":
            for error in queue.process():
                print(f"rejected: {error}", file=os.sys.stderr)
        elif args.command == "watch":
            queue.watch(args.interval, args.fallback, args.debounce)
        else:
            if not queue.db_path.is_file():
                raise QueueError("queue is not initialized")
            print(json.dumps(queue.status(), indent=2))
    except KeyboardInterrupt:
        pass
    except (QueueError, OSError, sqlite3.Error) as error:
        print(f"error: {error}", file=os.sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
