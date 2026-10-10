#!/usr/bin/env python3
import argparse
import fcntl
import grp
import hashlib
import json
import os
import re
import sqlite3
import time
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
                PRAGMA user_version = 1;
                """)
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
