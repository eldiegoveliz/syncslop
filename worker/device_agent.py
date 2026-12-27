#!/usr/bin/env python3
"""Small foreground worker for constrained synchronization jobs."""

import argparse
import ctypes
import errno
import fcntl
import hashlib
import json
import os
import select
import shutil
import sqlite3
import stat
import struct
import time
import uuid
from pathlib import Path, PurePosixPath

from bridge_client import Client, ClientError, PHONE_RELAY_CAPACITY, PHONE_RELAY_OFFER_LIMIT, PHONE_RELAY_PRIORITY, SHA_RE
from local_trash import LocalTrash
from cloud import (
    CloudError,
    DirectoryNotEmpty,
    Entry,
    State,
    apply_plan,
    entry_matches,
    file_digest,
    fsync_directory,
    inspect_local_entry,
    is_excluded_path,
    local_path,
    safe_mkdir_parents,
    scan_tree,
    snapshot_summary,
    validate_plan,
    valid_name,
    valid_path,
)


JOB_LIMIT = 128 * 1024 * 1024
RESULT_LIMIT = 128 * 1024 * 1024
ACTIONS = {
    "ping", "scan", "inspect-paths", "send-plan", "apply-plan", "mutate-test",
    "send-trash-plan", "archive-plan", "preserve-conflict-copy",
}
MODES = {"read-only", "read-write", "direct", "test"}
AGENT_VERSION = 34
COMPLETED_JOB_LIMIT = 1000
REJECTED_JOB_LIMIT = 100


class AgentError(Exception):
    pass


# Shared storage on Android (FUSE) and some network filesystems refuse hard links.
LINK_UNSUPPORTED = {errno.EPERM, errno.EACCES, errno.EOPNOTSUPP, errno.ENOTSUP, errno.EXDEV,
                    errno.EMLINK, errno.ENOSYS}
RENAME_NOREPLACE = 1


def _rename_no_replace(source, destination):
    """renameat2(RENAME_NOREPLACE). False when this system or filesystem lacks it."""
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        call = libc.renameat2
    except (OSError, AttributeError):
        return False
    call.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    call.restype = ctypes.c_int
    if call(-100, os.fsencode(source), -100, os.fsencode(destination), RENAME_NOREPLACE) == 0:
        return True
    code = ctypes.get_errno()
    if code == errno.EEXIST:
        raise FileExistsError(code, os.strerror(code), str(destination))
    if code in LINK_UNSUPPORTED | {errno.EINVAL}:
        return False
    raise OSError(code, os.strerror(code), str(destination))


def publish_no_replace(temporary, destination, sha256):
    """Give a verified temporary file its final name. Never replaces an existing file.

    Tries a hard link, then a no-replace rename, then an exclusive-create copy
    of the verified bytes. Returns the method used.
    """
    link = getattr(os, "link", None)  # Termux builds Python without it.
    if link is not None:
        try:
            link(temporary, destination)
            return "link"
        except FileExistsError:
            raise
        except OSError as error:
            if error.errno not in LINK_UNSUPPORTED:
                raise
    if _rename_no_replace(temporary, destination):
        return "rename"
    descriptor = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    created = os.fstat(descriptor)
    digest = hashlib.sha256()
    try:
        with os.fdopen(descriptor, "wb") as writer, open(temporary, "rb") as reader:
            for chunk in iter(lambda: reader.read(1024 * 1024), b""):
                digest.update(chunk)
                writer.write(chunk)
            writer.flush()
            os.fsync(writer.fileno())
        if digest.hexdigest() != sha256:
            raise AgentError("the copy could not be verified")
        shutil.copymode(temporary, destination)
    except BaseException:
        # Remove only the file this call created, never one that replaced it meanwhile.
        try:
            current = os.lstat(destination)
            if (current.st_dev, current.st_ino) == (created.st_dev, created.st_ino):
                os.unlink(destination)
        except OSError:
            pass
        raise
    return "copy"


def relay_fingerprint(collection, path, item):
    identity = FileHashCache.identity(item)
    return hashlib.sha256(json.dumps([collection, path, *identity]).encode()).hexdigest()[:32]


def startup_phase(work, config, phase):
    """Publish bounded initialization progress without claiming worker health."""
    if phase not in {'initializing', 'collections', 'watcher', 'index', 'initialized', 'ready'}:
        return
    try:
        directory = Agent._prepare_directory(work, 'work root')
        os.chmod(directory, 0o700)
        atomic_json(directory / 'worker-startup.json', {
            'pid': os.getpid(), 'agent_version': AGENT_VERSION,
            'start_ticks': int(Path('/proc/self/stat').read_text().rsplit(')', 1)[1].split()[19]),
            'config_sha256': hashlib.sha256(Path(config).read_bytes()).hexdigest() if config else None,
            'sampled_at': int(time.time()), 'phase': phase,
        })
    except (AgentError, OSError, ValueError):
        pass  # A progress record must not change whether initialization succeeds.


def failure_identity(error):
    """Return bounded error identity, never exception text or arguments."""
    kinds = {'AgentError', 'CloudError', 'TrashError', 'ClientError', 'PermissionError',
             'FileNotFoundError', 'FileExistsError', 'NotADirectoryError', 'IsADirectoryError', 'OSError', 'ValueError', 'TypeError', 'KeyError',
             'RuntimeError', 'ImportError', 'ModuleNotFoundError', 'OperationalError'}
    modules = {'device_agent.py', 'device_manager.py', 'cloud.py', 'local_trash.py', 'bridge_client.py'}
    cause = error
    for _ in range(4):
        nested = cause.__cause__
        if nested is None:
            break
        cause = nested
    kind = type(cause).__name__
    frame, module, line = error.__traceback__, '', 0
    while frame is not None:
        filename = Path(frame.tb_frame.f_code.co_filename).name
        if filename in modules:
            module, line = filename, frame.tb_lineno
        frame = frame.tb_next
    number = getattr(cause, 'errno', None)
    return {'error': kind if kind in kinds else 'Exception',
            'module': module, 'line': max(0, min(100000, line)),
            'errno': number if type(number) is int and 0 <= number <= 4096 else None}


def startup_failure(work, config, error):
    """Record only bounded error identity, never exception text or arguments."""
    try:
        atomic_json(Path(work) / 'worker-failure.json', {
            'agent_version': AGENT_VERSION, 'sampled_at': int(time.time()),
            'config_sha256': hashlib.sha256(Path(config).read_bytes()).hexdigest() if config else None,
            **failure_identity(error),
        })
    except (OSError, ValueError):
        pass  # Diagnostics must not replace the original startup failure.


class RootIdentityChanged(AgentError):
    """Stop the agent after rejecting a job aimed at a replaced root."""

    pass


def safe_lstat(root, relative):
    """lstat a confined path without traversing symlink parents."""
    target = local_path(root, relative)
    current = root
    for part in PurePosixPath(relative).parts[:-1]:
        current /= part
        try:
            item = current.lstat()
        except FileNotFoundError:
            return None
        except OSError as error:
            raise AgentError(f"cannot inspect {current}: {error}") from error
        if stat.S_ISLNK(item.st_mode) or not stat.S_ISDIR(item.st_mode):
            raise AgentError(f"path parent is not a real directory: {current}")
    try:
        return target.lstat()
    except FileNotFoundError:
        return None
    except OSError as error:
        raise AgentError(f"cannot inspect {target}: {error}") from error


def prune_completed_jobs(db, keep=COMPLETED_JOB_LIMIT):
    with db:
        db.execute(
            """DELETE FROM completed_jobs WHERE id IN (
                   SELECT id FROM completed_jobs
                   ORDER BY completed_at DESC,id DESC LIMIT -1 OFFSET ?
               )""",
            (keep,),
        )


def prune_files(directory, keep):
    files = sorted(
        (path for path in directory.iterdir() if path.is_file()),
        key=lambda path: (path.stat().st_mtime_ns, path.name),
        reverse=True,
    )
    for path in files[keep:]:
        path.unlink(missing_ok=True)


def prune_directories(directory, keep):
    if not directory.is_dir():
        return
    paths = sorted(
        (path for path in directory.iterdir() if path.is_dir() and not path.is_symlink()),
        key=lambda path: (path.stat().st_mtime_ns, path.name),
        reverse=True,
    )
    for path in paths[keep:]:
        shutil.rmtree(path)


class FileHashCache:
    def __init__(self, db, load_all=True):
        self.db = db
        self.load_all = load_all
        with self.db:
            self.db.execute(
                """CREATE TABLE IF NOT EXISTS hash_cache (
                       path TEXT PRIMARY KEY,
                       size INTEGER NOT NULL,
                       mtime_ns INTEGER NOT NULL,
                       ctime_ns INTEGER NOT NULL,
                       device INTEGER NOT NULL,
                       inode INTEGER NOT NULL,
                       sha256 TEXT NOT NULL
                   )"""
            )
        self.rows = {}
        if load_all:
            self.rows = {
                row[0]: tuple(row[1:])
                for row in self.db.execute(
                    "SELECT path,size,mtime_ns,ctime_ns,device,inode,sha256 FROM hash_cache"
                )
            }
        self.seen = set()
        self.updates = {}
        self.hashed_files = 0
        self.reused_hashes = 0

    @staticmethod
    def identity(item):
        return (
            item.st_size, item.st_mtime_ns, item.st_ctime_ns,
            item.st_dev, item.st_ino,
        )

    def lookup(self, relative, item):
        identity = self.identity(item)
        self.seen.add(relative)
        cached = self.rows.get(relative)
        if cached is None and not self.load_all:
            row = self.db.execute(
                """SELECT size,mtime_ns,ctime_ns,device,inode,sha256
                   FROM hash_cache WHERE path=?""",
                (relative,),
            ).fetchone()
            cached = tuple(row) if row is not None else None
            if cached is not None:
                self.rows[relative] = cached
        if cached and cached[:5] == identity:
            self.reused_hashes += 1
            return cached[5]
        self.hashed_files += 1
        return None

    def remember(self, relative, item, sha256):
        self.seen.add(relative)
        self.updates[relative] = self.identity(item) + (sha256,)

    def finish(self, prune=True):
        if prune and not self.load_all:
            raise AgentError("cannot prune a partially loaded hash cache")
        stale = set(self.rows) - self.seen if prune else set()
        with self.db:
            self.db.executemany(
                "DELETE FROM hash_cache WHERE path=?",
                [(path,) for path in stale],
            )
            self.db.executemany(
                """INSERT INTO hash_cache
                   (path,size,mtime_ns,ctime_ns,device,inode,sha256)
                   VALUES (?,?,?,?,?,?,?)
                   ON CONFLICT(path) DO UPDATE SET
                     size=excluded.size,
                     mtime_ns=excluded.mtime_ns,
                     ctime_ns=excluded.ctime_ns,
                     device=excluded.device,
                     inode=excluded.inode,
                     sha256=excluded.sha256""",
                [(path,) + value for path, value in self.updates.items()],
            )


class ChangeWatcher:
    EVENT = struct.Struct("iIII")
    MODIFY = 0x00000002
    ATTRIB = 0x00000004
    CLOSE_WRITE = 0x00000008
    MOVED_FROM = 0x00000040
    MOVED_TO = 0x00000080
    CREATE = 0x00000100
    DELETE = 0x00000200
    DELETE_SELF = 0x00000400
    MOVE_SELF = 0x00000800
    OVERFLOW = 0x00004000
    IGNORED = 0x00008000
    IS_DIRECTORY = 0x40000000
    ONLY_DIRECTORY = 0x01000000
    DONT_FOLLOW = 0x02000000
    MASK = (
        MODIFY | ATTRIB | CLOSE_WRITE | MOVED_FROM | MOVED_TO |
        CREATE | DELETE | DELETE_SELF | MOVE_SELF
    )

    def __init__(self, handlers):
        self.handlers = {
            name: handler for name, handler in handlers.items()
            if handler.mode == "direct"
        }
        self.libc = ctypes.CDLL(None, use_errno=True)
        self.libc.inotify_init1.argtypes = [ctypes.c_int]
        self.libc.inotify_init1.restype = ctypes.c_int
        self.libc.inotify_add_watch.argtypes = [
            ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32,
        ]
        self.libc.inotify_add_watch.restype = ctypes.c_int
        self.libc.inotify_rm_watch.argtypes = [ctypes.c_int, ctypes.c_int]
        self.libc.inotify_rm_watch.restype = ctypes.c_int
        self.fd = -1
        self.watches = {}
        self.paths = {}
        try:
            self.rebuild()
        except Exception:
            self.close()
            raise

    def close(self):
        if self.fd >= 0:
            os.close(self.fd)
            self.fd = -1

    def add_directory(self, collection, path, relative):
        if (collection, relative) in self.paths:
            return
        encoded = os.fsencode(path)
        watch = self.libc.inotify_add_watch(
            self.fd, encoded, self.MASK | self.ONLY_DIRECTORY | self.DONT_FOLLOW,
        )
        if watch < 0:
            error = ctypes.get_errno()
            raise AgentError(f"cannot watch {path}: {os.strerror(error)}")
        self.watches[watch] = (collection, relative)
        self.paths[(collection, relative)] = watch

    def remove_subtree(self, collection, relative):
        """Retire moved/deleted watches without disturbing other branches."""
        for key, watch in list(self.paths.items()):
            if key[0] != collection or not (
                key[1] == relative or key[1].startswith(relative + "/")
            ):
                continue
            self.paths.pop(key)
            self.watches.pop(watch, None)
            if self.libc.inotify_rm_watch(self.fd, watch) < 0:
                error = ctypes.get_errno()
                if error != errno.EINVAL:  # The kernel already removed a deleted directory.
                    raise AgentError(f"cannot retire filesystem watch: {os.strerror(error)}")

    def rebuild(self):
        """Watch roots now; durable bounded recovery registers descendants."""
        descriptor = self.libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
        if descriptor < 0:
            error = ctypes.get_errno()
            raise AgentError(f"cannot start filesystem watcher: {os.strerror(error)}")
        self.close()
        self.fd = descriptor
        self.watches.clear()
        self.paths.clear()
        for collection, handler in sorted(self.handlers.items()):
            self.add_directory(collection, handler.root, "")

    def poll(self):
        changes = {}
        gaps = set()
        rebuild = False
        while True:
            try:
                data = os.read(self.fd, 1024 * 1024)
            except BlockingIOError:
                break
            if not data:
                break
            offset = 0
            while offset + self.EVENT.size <= len(data):
                watch, mask, _, length = self.EVENT.unpack_from(data, offset)
                offset += self.EVENT.size
                raw_name = data[offset:offset + length]
                offset += length
                if mask & self.OVERFLOW:
                    gaps.update(self.handlers)
                    rebuild = True
                    continue
                watched = self.watches.get(watch)
                if watched is None:
                    continue
                collection, directory = watched
                name = os.fsdecode(raw_name.split(b"\0", 1)[0]) if length else ""
                relative = f"{directory}/{name}" if directory and name else directory or name
                handler = self.handlers[collection]
                managed = relative and not is_excluded_path(relative, handler.excludes)
                if managed and mask & (self.DELETE | self.MOVED_FROM | self.DELETE_SELF):
                    changes[(collection, relative)] = {
                        "collection": collection, "path": relative, "action": "delete",
                    }
                elif managed and (
                    mask & (self.CLOSE_WRITE | self.MOVED_TO)
                    or mask & self.IS_DIRECTORY and mask & self.CREATE
                ):
                    changes[(collection, relative)] = {
                        "collection": collection, "path": relative, "action": "upsert",
                    }
                if mask & (self.DELETE_SELF | self.MOVE_SELF | self.IGNORED):
                    if directory and mask & (self.DELETE_SELF | self.MOVE_SELF):
                        self.remove_subtree(collection, directory)
                    else:
                        gaps.add(collection)
                        rebuild = True
                if managed and mask & self.IS_DIRECTORY:
                    if mask & (self.DELETE | self.MOVED_FROM):
                        self.remove_subtree(collection, relative)
                    elif mask & (self.CREATE | self.MOVED_TO):
                        current = safe_lstat(handler.root, relative)
                        if current is not None and stat.S_ISDIR(current.st_mode):
                            self.add_directory(collection, local_path(handler.root, relative), relative)
        if rebuild:
            self.rebuild()
            gaps.update(self.handlers)
        return list(changes.values()), gaps

    def wait(self, timeout):
        """Wait for a local filesystem event without waking for idle polling."""
        readable, _, _ = select.select([self.fd], [], [], max(0, timeout))
        return bool(readable)


def transfer_activity(result):
    if result.get("processed"):
        return True
    received = result.get("received", {})
    return any(
        received.get(name, 0)
        for name in (
            "received_files", "already_present_files",
            "conflict_files", "acknowledged_files",
        )
    )


def atomic_json(path, value):
    encoded = (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode()
    if len(encoded) > RESULT_LIMIT:
        raise AgentError("result exceeds 128 MiB")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with open(temporary, "xb") as file:
        file.write(encoded)
        file.flush()
        os.fsync(file.fileno())
    os.chmod(temporary, 0o600)
    os.replace(temporary, path)


def event_summary(response):
    value = {
        "job_id": response.get("job_id"),
        "action": response.get("action"),
        "ok": response.get("ok", False),
    }
    if not value["ok"]:
        value["error"] = response.get("error", "unknown error")
        return value
    result = response.get("result", {})
    if response.get("action") == "scan":
        value["summary"] = result.get("summary")
    elif isinstance(result, dict):
        for key in ("plan_id", "sent_files", "local_operations", "changed"):
            if key in result:
                value[key] = result[key]
    return value


def policy(collection, excludes):
    value = {
        "version": 1,
        "collection": collection,
        "exclude": list(excludes),
    }
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    value["sha256"] = hashlib.sha256(encoded).hexdigest()
    return value


def load_config(path):
    try:
        if path.stat().st_size > 1024 * 1024:
            raise AgentError("configuration exceeds 1 MiB")
        value = json.loads(path.read_bytes())
    except AgentError:
        raise
    except (OSError, json.JSONDecodeError) as error:
        raise AgentError(f"cannot read configuration: {error}") from error
    if not isinstance(value, dict) or set(value) != {
        "version", "device", "peer", "collections"
    }:
        raise AgentError("configuration structure is invalid")
    if value["version"] != 1:
        raise AgentError("configuration version is invalid")
    device = valid_name(value["device"], "device")
    peer = valid_name(value["peer"], "peer")
    if device == peer:
        raise AgentError("device and peer must differ")
    collections = value["collections"]
    if not isinstance(collections, dict) or not collections:
        raise AgentError("configuration collections are invalid")
    parsed = {}
    for name, item in collections.items():
        valid_name(name, "collection")
        if not isinstance(item, dict):
            raise AgentError(f"collection configuration is invalid: {name}")
        mode = item.get("mode")
        expected = {"root", "mode", "exclude"}
        if mode in ("read-write", "test"):
            expected.add("quarantine")
        if set(item) != expected or mode not in MODES:
            raise AgentError(f"collection configuration fields are invalid: {name}")
        root = item["root"]
        excludes = item["exclude"]
        if not isinstance(root, str) or not Path(root).expanduser().is_absolute():
            raise AgentError(f"collection root is invalid: {name}")
        if not isinstance(excludes, list):
            raise AgentError(f"collection exclusions are invalid: {name}")
        excludes = tuple(sorted({valid_path(value) for value in excludes}))
        parsed[name] = {
            "root": root,
            "mode": mode,
            "exclude": excludes,
            "quarantine": item.get("quarantine"),
        }
        quarantine = parsed[name]["quarantine"]
        if quarantine is not None and (
            not isinstance(quarantine, str)
            or not Path(quarantine).expanduser().is_absolute()
        ):
            raise AgentError(f"collection quarantine is invalid: {name}")
    return {"device": device, "peer": peer, "collections": parsed}


def load_job(path, device, collections, now=None):
    try:
        if path.stat().st_size > JOB_LIMIT:
            raise AgentError("job exceeds 128 MiB")
        value = json.loads(path.read_bytes())
    except AgentError:
        raise
    except (OSError, json.JSONDecodeError) as error:
        raise AgentError(f"cannot read job: {error}") from error
    required = {
        "version", "id", "device", "collection", "action",
        "created_at", "expires_at", "payload",
    }
    if not isinstance(value, dict) or set(value) != required:
        raise AgentError("job structure is invalid")
    if value["version"] != 1:
        raise AgentError("job version is invalid")
    job_id = value["id"]
    if not isinstance(job_id, str) or len(job_id) != 32:
        raise AgentError("job id is invalid")
    try:
        int(job_id, 16)
    except ValueError as error:
        raise AgentError("job id is invalid") from error
    allowed = {collections} if isinstance(collections, str) else set(collections)
    if value["device"] != device or value["collection"] not in allowed:
        raise AgentError("job target does not match this agent")
    if value["action"] not in ACTIONS or not isinstance(value["payload"], dict):
        raise AgentError("job action or payload is invalid")
    if type(value["created_at"]) is not int or type(value["expires_at"]) is not int:
        raise AgentError("job timestamps are invalid")
    now = int(time.time()) if now is None else now
    if value["created_at"] > now + 60 or value["expires_at"] < now:
        raise AgentError("job is not currently valid")
    if value["expires_at"] - value["created_at"] > 21600:
        raise AgentError("job lifetime exceeds six hours")
    return value


class Agent:
    def __init__(
        self, device, peer, collection, root, work, quarantine, client,
        allow_apply=False, allow_test_mutations=False, mode="test", excludes=(),
    ):
        valid_name(device, "device")
        valid_name(peer, "peer")
        valid_name(collection, "collection")
        if device == peer:
            raise AgentError("device and peer must differ")
        if mode not in MODES:
            raise AgentError("collection mode is invalid")
        self.device = device
        self.peer = peer
        self.collection = collection
        self.mode = mode
        self.excludes = tuple(sorted({valid_path(value) for value in excludes}))
        self.policy = policy(collection, self.excludes)
        self.control_device = f"agent-{device}"
        self.peer_control_device = f"agent-{peer}"
        self.root = self._real_directory(root, "collection root")
        root_stat = self.root.stat()
        self.root_identity = (root_stat.st_dev, root_stat.st_ino)
        self.work = self._prepare_directory(work, "work root")
        if mode in ("read-only", "direct"):
            if quarantine is not None:
                raise AgentError(f"{mode} collections cannot configure quarantine")
            self.quarantine = None
        else:
            if quarantine is None:
                raise AgentError("writable collections require quarantine")
            self.quarantine = self._prepare_directory(quarantine, "quarantine root")
        try:
            self.root.relative_to(self.work)
        except ValueError:
            pass
        else:
            raise AgentError("work root cannot contain the collection root")
        try:
            self.work.relative_to(self.root)
        except ValueError:
            pass
        else:
            raise AgentError("work root must be outside the collection")
        if self.quarantine is not None:
            try:
                self.quarantine.relative_to(self.root)
            except ValueError:
                pass
            else:
                raise AgentError("quarantine root must be outside the collection")
            try:
                self.root.relative_to(self.quarantine)
            except ValueError:
                pass
            else:
                raise AgentError("quarantine root cannot contain the collection")
            if self.root.stat().st_dev != self.quarantine.stat().st_dev:
                raise AgentError("quarantine must use the collection filesystem")
        self.inbox = self.work / "inbox"
        self.results = self.work / "results"
        self.inbox.mkdir(exist_ok=True)
        self.results.mkdir(exist_ok=True)
        os.chmod(self.work, 0o700)
        os.chmod(self.inbox, 0o700)
        os.chmod(self.results, 0o700)
        self.client = client
        self.allow_apply = allow_apply
        self.allow_test_mutations = allow_test_mutations
        self.trash = LocalTrash(self.root.parent / 'trash', collection, self.root,
                                lock_directory=self.work / 'trash-locks') if mode == 'direct' else None
        self.state_path = self.work / "state.sqlite"
        self.agent_db = sqlite3.connect(self.work / "agent.sqlite")
        with self.agent_db:
            self.agent_db.execute(
                """CREATE TABLE IF NOT EXISTS completed_jobs (
                       id TEXT PRIMARY KEY,
                       action TEXT NOT NULL,
                       completed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                   )"""
            )

    @staticmethod
    def _real_directory(path, label):
        raw = Path(path).expanduser()
        if raw.is_symlink():
            raise AgentError(f"{label} cannot be a symlink")
        try:
            resolved = raw.resolve(strict=True)
            item = resolved.stat()
        except OSError as error:
            raise AgentError(f"cannot open {label}: {error}") from error
        if not stat.S_ISDIR(item.st_mode):
            raise AgentError(f"{label} is not a directory")
        return resolved

    @classmethod
    def _prepare_directory(cls, path, label):
        raw = Path(path).expanduser()
        if raw.is_symlink():
            raise AgentError(f"{label} cannot be a symlink")
        raw.mkdir(parents=True, exist_ok=True)
        return cls._real_directory(raw, label)

    def check_root_identity(self):
        try:
            resolved = self.root.resolve(strict=True)
            item = resolved.stat()
        except OSError as error:
            raise AgentError(f"collection root is unavailable: {error}") from error
        if (
            resolved != self.root
            or not stat.S_ISDIR(item.st_mode)
            or (item.st_dev, item.st_ino) != self.root_identity
        ):
            raise RootIdentityChanged("collection root identity changed")

    def close(self):
        self.agent_db.close()

    def completed(self, job_id):
        return self.agent_db.execute(
            "SELECT 1 FROM completed_jobs WHERE id=?", (job_id,)
        ).fetchone() is not None

    def mark_completed(self, job):
        with self.agent_db:
            self.agent_db.execute(
                "INSERT OR IGNORE INTO completed_jobs (id,action) VALUES (?,?)",
                (job["id"], job["action"]),
            )
        prune_completed_jobs(self.agent_db)

    def check_queue(self, manifests):
        for manifest in manifests:
            path = manifest.get("path", "")
            source = manifest.get("source")
            if path.startswith("jobs/") and source == "coordinator":
                continue
            if path.startswith(("staging/", "trash-staging/")) and source == self.peer_control_device:
                continue
            raise AgentError(f"unexpected control transfer: {source} -> {path}")

    def scan(self):
        self.check_root_identity()
        state = State(self.state_path)
        try:
            cache = FileHashCache(self.agent_db)
            scanned = scan_tree(self.root, self.excludes, cache)
            snapshot_id = state.save_snapshot(self.device, self.collection, scanned)
            snapshot = state.export_snapshot(snapshot_id)
            state.prune_snapshots(self.device, self.collection)
            return {
                "summary": snapshot_summary(
                    snapshot_id, self.device, self.collection, scanned
                ),
                "snapshot": snapshot,
                "policy": self.policy,
                "hashing": {
                    "hashed_files": cache.hashed_files,
                    "reused_hashes": cache.reused_hashes,
                },
            }
        finally:
            state.close()

    def inspect_paths(self, paths):
        """Inspect only named paths. Unchanged files reuse their cached hash."""
        self.check_root_identity()
        if not isinstance(paths, list) or not paths or len(paths) > 200:
            raise AgentError("inspect path list must contain 1 to 200 paths")
        paths = sorted({valid_path(value) for value in paths})
        if len(paths) > 200:
            raise AgentError("inspect path list exceeds 200 unique paths")
        for relative in paths:
            if is_excluded_path(relative, self.excludes):
                raise AgentError(f"inspect path is excluded: {relative}")

        cache = FileHashCache(self.agent_db, load_all=False)
        entries = []
        unstable = []
        for relative in paths:
            for attempt in range(3):
                self.check_root_identity()
                target = local_path(self.root, relative)
                before = safe_lstat(self.root, relative)
                if before is None:
                    break  # A confirmed absence is a deletion; a read error is not.
                if stat.S_ISLNK(before.st_mode) or not (
                    stat.S_ISREG(before.st_mode) or stat.S_ISDIR(before.st_mode)
                ):
                    raise AgentError(f"cannot sync non-regular path: {relative}")
                if stat.S_ISDIR(before.st_mode):
                    entries.append(Entry(relative, "directory", 0, before.st_mtime_ns, None))
                    break
                sha256 = cache.lookup(relative, before)
                after = before
                if sha256 is None:
                    try:
                        sha256, after = file_digest(target, before)
                    except CloudError as error:
                        if (not str(error).startswith('source changed while hashing:')
                                and not isinstance(error.__cause__, FileNotFoundError)):
                            raise
                        if attempt == 2:
                            unstable.append(relative)
                        else:
                            time.sleep(0.05 * (attempt + 1))
                        continue
                    cache.remember(relative, after, sha256)
                entries.append(Entry(relative, "file", after.st_size, after.st_mtime_ns, sha256))
                break
        cache.finish(prune=False)
        result = {
            "root": str(self.root),
            "paths": paths,
            "entries": [
                {
                    "path": item.path, "kind": item.kind, "size": item.size,
                    "mtime_ns": item.mtime_ns, "sha256": item.sha256,
                }
                for item in entries
            ],
            "policy": self.policy,
            "hashing": {
                "hashed_files": cache.hashed_files,
                "reused_hashes": cache.reused_hashes,
            },
        }
        if unstable:
            result['unstable_paths'] = unstable
        return result

    def send_plan(self, plan, relay_paths=()):
        if self.mode == "read-only":
            raise AgentError("collection is read-only")
        self.check_root_identity()
        validate_plan(plan)
        self._validate_plan_identity(plan)
        if plan["summary"]["conflict"]:
            raise AgentError("refusing to send files for a conflicted plan")
        if not set(relay_paths).issubset({
            item["path"] for item in plan["operations"]
            if item["action"] == "put" and item["source_device"] == self.device
        }):
            raise AgentError("relay paths are outside the send plan")
        pending = []
        for operation in plan["operations"]:
            if operation["action"] != "put" or operation["source_device"] != self.device:
                continue
            if operation["destination_device"] != self.peer:
                raise AgentError("plan contains an unexpected destination device")
            if operation["path"] in relay_paths:
                item = safe_lstat(self.root, operation["path"])
                cache = FileHashCache(self.agent_db, load_all=False)
                if (item is None or not stat.S_ISREG(item.st_mode)
                        or cache.lookup(operation["path"], item) != operation["source_sha256"]):
                    raise AgentError(f"source changed since scan: {operation['path']}")
                continue
            current = inspect_local_entry(self.root, operation["path"])
            if not entry_matches(
                current, "file", operation["source_sha256"], operation["size"]
            ):
                raise AgentError(f"source changed since scan: {operation['path']}")
            pending.append((
                local_path(self.root, operation["path"]),
                f"staging/{plan['id']}/{operation['path']}",
                operation["source_sha256"],
            ))
        manifests = self.client.send_many(
            self.control_device, self.peer_control_device, pending
        )
        sent = []
        for operation, manifest in zip(
            (
                item for item in plan["operations"]
                if item["action"] == "put" and item["source_device"] == self.device
                and item["path"] not in relay_paths
            ),
            manifests,
        ):
            sent.append({
                "path": operation["path"],
                "size": manifest["size"],
                "sha256": manifest["sha256"],
            })
        return {"plan_id": plan["id"], "sent_files": len(sent), "files": sent}

    def trash_operations(self, plan, paths):
        self.check_root_identity()
        validate_plan(plan)
        self._validate_plan_identity(plan)
        if self.trash is None:
            raise AgentError('Update this collection to support local trash')
        if not isinstance(paths, list) or not 1 <= len(paths) <= 200 or len(set(paths)) != len(paths):
            raise AgentError('Trash batch must contain 1 to 200 unique paths')
        wanted = {valid_path(path) for path in paths}
        operations = [item for item in plan['operations'] if item['action'] == 'quarantine' and item['path'] in wanted]
        if len(operations) != len(wanted) or plan['summary']['conflict']:
            raise AgentError('Trash paths must exactly match deletion operations')
        return operations

    def send_trash_plan(self, plan, paths):
        pending = []
        for item in self.trash_operations(plan, paths):
            if item['destination_device'] != self.device or item['destination_kind'] != 'file':
                continue
            current = inspect_local_entry(self.root, item['path'])
            if not entry_matches(current, 'file', item['destination_sha256']):
                raise AgentError('Recovery source changed since the deletion plan: ' + item['path'])
            pending.append((local_path(self.root, item['path']),
                            f"trash-staging/{plan['id']}/{item['path']}", item['destination_sha256']))
        if sum(path.stat().st_size for path, _, _ in pending) > 700_000_000:
            raise AgentError('Trash recovery batch exceeds safe VPS capacity')
        manifests = self.client.send_many(self.control_device, self.peer_control_device, pending)
        return {'plan_id': plan['id'], 'sent_files': len(manifests)}

    def archive_plan(self, plan, paths, confirm):
        operations = self.trash_operations(plan, paths)
        if not self.allow_apply or confirm != plan['id']:
            raise AgentError('Explicit matching plan confirmation is required for trash placement')
        records = []
        for item in operations:
            if item['source_device'] != self.device:
                continue
            if inspect_local_entry(self.root, item['path']) is not None:
                raise AgentError('Deleted path reappeared; replan before trash recovery: ' + item['path'])
            staged = self.inbox / 'trash-staging' / plan['id'] / item['path']
            record = self.trash.retain(staged, plan['id'], item['path'],
                                       item['destination_sha256'], 'manual-deletion',
                                       kind=item['destination_kind'])
            if staged.is_file():
                staged.unlink()
            records.append(record)
        staging = self.inbox / 'trash-staging' / plan['id']
        if staging.exists():
            # This batch has been durably archived; no collection files live here.
            shutil.rmtree(staging)
        return {'plan_id': plan['id'], 'archives': records}

    def apply(self, plan, execute, confirm, applied_changes=None):
        if self.mode == "read-only":
            raise AgentError("collection is read-only")
        self.check_root_identity()
        validate_plan(plan)
        self._validate_plan_identity(plan)
        if type(execute) is not bool:
            raise AgentError("execute must be a boolean")
        if execute and not self.allow_apply:
            raise AgentError("this agent was not started with --allow-apply")
        staging = self.inbox / "staging" / plan["id"]
        staging.mkdir(parents=True, exist_ok=True)
        result = apply_plan(
            plan, self.device, self.root, staging, self.quarantine,
            execute=execute, confirm=confirm,
            delete_mode="direct" if self.mode == "direct" else "quarantine",
            trash=self.trash, applied_changes=applied_changes if self.mode == "direct" else None,
        )
        if execute:
            shutil.rmtree(staging)
        return result

    def _validate_plan_identity(self, plan):
        if plan["collection"] != self.collection:
            raise AgentError("plan collection does not match this agent")
        if set(plan["devices"]) != {self.device, self.peer}:
            raise AgentError("plan devices do not match this agent")
        if any(is_excluded_path(item['path'], self.excludes) for item in plan['operations']):
            raise AgentError('Plan includes a path excluded by the current folder rules')
        if plan["devices"][self.device]["root"] != str(self.root):
            raise AgentError("plan root does not match this agent")

    def preserve_conflict_copy(self, path, sha256, size, target):
        """Copy one exact conflicted file to a new sibling name. Never replaces or deletes."""
        if self.mode == "read-only":
            raise AgentError("collection is read-only")
        if not self.allow_apply:
            raise AgentError("this agent was not started with --allow-apply")
        self.check_root_identity()
        path, target = valid_path(path), valid_path(target)
        if (not isinstance(sha256, str) or len(sha256) != 64
                or any(c not in "0123456789abcdef" for c in sha256)
                or type(size) is not int or size < 0):
            raise AgentError("conflict version is invalid")
        if path == target or PurePosixPath(path).parent != PurePosixPath(target).parent:
            raise AgentError("conflict copy must be a different name in the same folder")
        for value in (path, target):
            if any(part.casefold() == ".git" for part in PurePosixPath(value).parts):
                raise AgentError("refusing to copy Git repository data")
            if is_excluded_path(value, self.excludes):
                raise AgentError("conflict copy path is excluded by the folder rules")
        current = inspect_local_entry(self.root, path)
        if not entry_matches(current, "file", sha256, size):
            raise AgentError("the file changed since it was compared")
        if inspect_local_entry(self.root, target) is not None:
            raise AgentError("the copy name already exists")
        source, destination = local_path(self.root, path), local_path(self.root, target)
        temporary = destination.with_name(f".{destination.name}.{uuid.uuid4().hex}.syncslop-copy")
        digest = hashlib.sha256()
        try:
            with open(source, "rb") as reader, open(temporary, "xb") as writer:
                for chunk in iter(lambda: reader.read(1024 * 1024), b""):
                    digest.update(chunk)
                    writer.write(chunk)
                writer.flush()
                os.fsync(writer.fileno())
            if digest.hexdigest() != sha256 or temporary.stat().st_size != size:
                raise AgentError("the file changed while it was copied")
            shutil.copymode(source, temporary)
            # Every method refuses an existing name, so a file created meanwhile is never replaced.
            method = publish_no_replace(temporary, destination, sha256)
        except FileExistsError as error:
            raise AgentError("the copy name already exists") from error
        finally:
            temporary.unlink(missing_ok=True)
        fsync_directory(destination.parent)  # Shared storage may refuse this.
        if not entry_matches(inspect_local_entry(self.root, target), "file", sha256, size):
            raise AgentError("the copy could not be verified")
        if not entry_matches(inspect_local_entry(self.root, path), "file", sha256, size):
            raise AgentError("the file changed while it was copied; both names are kept")
        return {"path": path, "target": target, "sha256": sha256, "size": size, "method": method}

    def mutate_test(self, operations):
        self.check_root_identity()
        if self.mode not in ("test", "direct"):
            raise AgentError("test mutations require collection mode test or direct")
        if not self.allow_test_mutations:
            raise AgentError("this agent was not started with --allow-test-mutations")
        if not isinstance(operations, list) or len(operations) > 100:
            raise AgentError("test mutation list is invalid")
        changed = []
        for operation in operations:
            if not isinstance(operation, dict):
                raise AgentError("test mutation is invalid")
            action = operation.get("action")
            relative = valid_path(operation.get("path"))
            if self.mode == "direct" and not (
                relative == "_bridge_test" or relative.startswith("_bridge_test/")
            ):
                raise AgentError("direct test mutations must stay under _bridge_test")
            target = local_path(self.root, relative)
            current = inspect_local_entry(self.root, relative)
            if action == "mkdir" and set(operation) == {"action", "path"}:
                if current is not None and current.kind != "directory":
                    raise AgentError(f"test path is not a directory: {relative}")
                if current is None:
                    safe_mkdir_parents(self.root, target.parent)
                    target.mkdir()
            elif action == "remove" and set(operation) == {"action", "path"}:
                if current is not None and current.kind != "file":
                    raise AgentError(f"test removal is not a file: {relative}")
                if current is not None:
                    target.unlink()
            elif action == "write" and set(operation) == {"action", "path", "content"}:
                content = operation["content"]
                if not isinstance(content, str) or len(content.encode()) > 1024 * 1024:
                    raise AgentError("test content exceeds 1 MiB")
                if current is not None and current.kind != "file":
                    raise AgentError(f"test write is not a file: {relative}")
                safe_mkdir_parents(self.root, target.parent)
                temporary = target.with_name(f".{target.name}.{os.getpid()}.tmp")
                with open(temporary, "xb") as file:
                    file.write(content.encode())
                    file.flush()
                    os.fsync(file.fileno())
                os.chmod(temporary, 0o600)
                os.replace(temporary, target)
            else:
                raise AgentError("test mutation action or fields are invalid")
            changed.append({"action": action, "path": relative})
        return {"changed": changed}

    def run_job(self, job, applied_changes=None):
        action = job["action"]
        payload = job["payload"]
        if action == "ping":
            if payload:
                raise AgentError("ping payload must be empty")
            return {
                "root": str(self.root), "mode": self.mode,
                "policy": self.policy, "agent_version": AGENT_VERSION,
                "trash_enabled": self.trash is not None,
                "conflict_copy": True,
            }
        if action == "scan":
            if payload:
                raise AgentError("scan payload must be empty")
            return self.scan()
        if action == "inspect-paths":
            if set(payload) != {"paths"}:
                raise AgentError("inspect-paths payload is invalid")
            return self.inspect_paths(payload["paths"])
        if action == "send-plan":
            relay_paths = payload.get("relay_paths", [])
            if (set(payload) not in ({"plan"}, {"plan", "relay_paths"})
                    or not isinstance(relay_paths, list)
                    or any(not isinstance(path, str) for path in relay_paths)):
                raise AgentError("send-plan payload is invalid")
            return self.send_plan(payload["plan"], relay_paths) if relay_paths else self.send_plan(payload["plan"])
        if action == 'send-trash-plan':
            if set(payload) != {'plan', 'paths'}:
                raise AgentError('send-trash-plan payload is invalid')
            return self.send_trash_plan(payload['plan'], payload['paths'])
        if action == 'archive-plan':
            if set(payload) != {'plan', 'paths', 'confirm'}:
                raise AgentError('archive-plan payload is invalid')
            return self.archive_plan(payload['plan'], payload['paths'], payload['confirm'])
        if action == "preserve-conflict-copy":
            if set(payload) != {"path", "sha256", "size", "target"}:
                raise AgentError("preserve-conflict-copy payload is invalid")
            return self.preserve_conflict_copy(
                payload["path"], payload["sha256"], payload["size"], payload["target"])
        if action == "apply-plan":
            if set(payload) != {"plan", "execute", "confirm"}:
                raise AgentError("apply-plan payload is invalid")
            return self.apply(
                payload["plan"], payload["execute"], payload["confirm"], applied_changes
            )
        if set(payload) != {"operations"}:
            raise AgentError("mutate-test payload is invalid")
        return self.mutate_test(payload["operations"])

    def recovery_detail(self, error):
        if not isinstance(error, DirectoryNotEmpty):
            return None
        self.check_root_identity()
        path = valid_path(error.path)
        # Only list direct children of the failed, validated directory. Each
        # child will undergo ordinary two-device inspection before any change.
        target = local_path(self.root, path)
        item = safe_lstat(self.root, path)
        if item is None or not stat.S_ISDIR(item.st_mode):
            return {'kind': 'directory-not-empty', 'path': path, 'children': []}
        children = []
        with os.scandir(target) as entries:
            for entry in entries:
                child = valid_path(path + '/' + entry.name)
                if not is_excluded_path(child, self.excludes) and not entry.is_symlink():
                    children.append(child)
                    if len(children) == 200:
                        break
        return {'kind': 'directory-not-empty', 'path': path, 'children': sorted(children)}

    def process_once(self):
        if self.trash is not None:
            self.trash.cleanup()
        manifests = self.client.fetch_index(self.control_device)
        self.check_queue(manifests)
        received = self.client.receive(
            self.control_device, self.inbox, manifests=manifests
        )
        processed = []
        jobs = self.inbox / "jobs"
        for path in sorted(jobs.glob("*.json")) if jobs.is_dir() else ():
            restart_error = None
            try:
                job = load_job(path, self.device, self.collection)
                if self.completed(job["id"]):
                    path.unlink()
                    continue
                try:
                    result = self.run_job(job)
                    response = {
                        "version": 1, "job_id": job["id"], "device": self.device,
                        "action": job["action"], "ok": True, "result": result,
                    }
                except RootIdentityChanged as error:
                    restart_error = error
                    response = {
                        "version": 1, "job_id": job["id"], "device": self.device,
                        "action": job["action"], "ok": False, "error": str(error),
                    }
                except (CloudError, AgentError, ClientError, OSError, sqlite3.Error) as error:
                    response = {
                        "version": 1, "job_id": job["id"], "device": self.device,
                        "action": job["action"], "ok": False, "error": str(error),
                    }
                    try:
                        detail = self.recovery_detail(error)
                        if detail is not None:
                            response['recovery'] = detail
                    except (OSError, CloudError, AgentError):
                        pass  # Preserve the original failure if inspection also fails.
                except Exception as error:
                    # The job would otherwise end the worker again after every restart until it expires.
                    detail = failure_identity(error)
                    response = {
                        "version": 1, "job_id": job["id"], "device": self.device,
                        "action": job["action"], "ok": False,
                        "error": f"unexpected {detail['error']} at {detail['module']}:{detail['line']}",
                    }
                result_path = self.results / f"{job['id']}.json"
                atomic_json(result_path, response)
                self.client.send(
                    self.control_device, "coordinator", result_path,
                    f"results/{job['id']}.json",
                )
                result_path.unlink(missing_ok=True)
                self.mark_completed(job)
                path.unlink()
                processed.append(response)
            except (AgentError, OSError, json.JSONDecodeError) as error:
                rejected = self.work / "rejected"
                rejected.mkdir(exist_ok=True)
                os.replace(path, rejected / path.name)
                prune_files(rejected, REJECTED_JOB_LIMIT)
                processed.append({
                    "ok": False,
                    "error": str(error),
                    "file": path.name,
                    "job_id": path.stem,
                    "action": "reject-job",
                })
            if restart_error is not None:
                raise restart_error
        prune_directories(self.inbox / "staging", 10)
        return {"received": received, "processed": processed}


class MultiAgent:
    def __init__(
        self, configuration, work, client,
        allow_apply=False, allow_test_mutations=False, startup=None,
    ):
        self.device = configuration["device"]
        self.peer = configuration["peer"]
        self.control_device = f"agent-{self.device}"
        self.peer_control_device = f"agent-{self.peer}"
        self.client = client
        self.work = Agent._prepare_directory(work, "work root")
        self.inbox = self.work / "inbox"
        self.results = self.work / "results"
        self.inbox.mkdir(exist_ok=True)
        self.results.mkdir(exist_ok=True)
        os.chmod(self.work, 0o700)
        os.chmod(self.inbox, 0o700)
        os.chmod(self.results, 0o700)
        self.handlers = {}
        if startup:
            startup('collections')
        for name, item in configuration["collections"].items():
            handler = Agent(
                self.device, self.peer, name, item["root"],
                self.work / "collections" / name,
                item["quarantine"], client,
                allow_apply, allow_test_mutations,
                mode=item["mode"], excludes=item["exclude"],
            )
            handler.inbox = self.inbox
            self.handlers[name] = handler
        self.agent_db = sqlite3.connect(self.work / "agent.sqlite")
        with self.agent_db:
            self.agent_db.executescript(
                """CREATE TABLE IF NOT EXISTS completed_jobs (
                       id TEXT PRIMARY KEY,
                       action TEXT NOT NULL,
                       completed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                   );
                   CREATE TABLE IF NOT EXISTS pending_changes (
                       collection TEXT PRIMARY KEY,
                       changed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                   );
                   CREATE TABLE IF NOT EXISTS pending_path_changes (
                       collection TEXT NOT NULL,
                       path TEXT NOT NULL,
                       action TEXT NOT NULL CHECK (action IN ('upsert','delete')),
                       changed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                       PRIMARY KEY (collection,path)
                   );
                   CREATE TABLE IF NOT EXISTS phone_relay_pending (
                       collection TEXT NOT NULL, path TEXT NOT NULL,
                       token TEXT NOT NULL UNIQUE, size INTEGER NOT NULL,
                       changed_at REAL NOT NULL,
                       PRIMARY KEY (collection,path)
                   );
                   CREATE TABLE IF NOT EXISTS coverage_gaps (
                       collection TEXT PRIMARY KEY,
                       reason TEXT NOT NULL,
                       created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                   );
                   CREATE TABLE IF NOT EXISTS path_index (
                       collection TEXT NOT NULL,
                       path TEXT NOT NULL,
                       parent TEXT NOT NULL,
                       kind TEXT NOT NULL CHECK (kind IN ('file','directory')),
                       size INTEGER NOT NULL,
                       mtime_ns INTEGER NOT NULL,
                       ctime_ns INTEGER NOT NULL,
                       PRIMARY KEY (collection,path)
                   );
                   CREATE INDEX IF NOT EXISTS path_index_parent
                       ON path_index (collection,parent);
                   CREATE TABLE IF NOT EXISTS path_index_initialized (
                       collection TEXT PRIMARY KEY
                   );
                   INSERT OR IGNORE INTO path_index_initialized (collection)
                       SELECT DISTINCT collection FROM path_index;
                   CREATE TABLE IF NOT EXISTS recovery_directories (
                       collection TEXT NOT NULL,
                       path TEXT NOT NULL,
                       PRIMARY KEY (collection,path)
                   );"""
            )
        self.next_relay_offer = 0
        self.last_relay_offer = None
        self.relay_uploaded = {}
        self.relay_retry_at = {}
        if startup:
            startup('watcher')
        self.watcher = ChangeWatcher(self.handlers)
        self.direct_collections = tuple(
            name for name, handler in self.handlers.items()
            if handler.mode == "direct"
        )
        old_pending = {
            row[0] for row in self.agent_db.execute(
                "SELECT collection FROM pending_changes"
            )
        }
        with self.agent_db:
            self.agent_db.executemany(
                "INSERT OR IGNORE INTO coverage_gaps (collection,reason) VALUES (?,?)",
                (
                    (name, "agent restarted")
                    for name in self.direct_collections
                ),
            )
            self.agent_db.executemany(
                "INSERT OR IGNORE INTO coverage_gaps (collection,reason) VALUES (?,?)",
                (
                    (name, "v12 collection event requires recovery")
                    for name in old_pending if name in self.direct_collections
                ),
            )
            self.agent_db.execute("DELETE FROM pending_changes")
        self.recovery_iterators = {}
        self.recovery_after = ""
        self.unrecorded_changes = {}
        self.unrecorded_gaps = set()
        if startup:
            startup('index')
        for name in self.direct_collections:
            self.seed_path_index(name)
            with self.agent_db:
                self.agent_db.execute(
                    "DELETE FROM recovery_directories WHERE collection=?", (name,)
                )
                self.agent_db.execute(
                    "INSERT INTO recovery_directories (collection,path) VALUES (?,?)",
                    (name, ""),
                )

    def close(self):
        for iterator, _ in self.recovery_iterators.values():
            iterator.close()
        self.watcher.close()
        for handler in self.handlers.values():
            handler.close()
        self.agent_db.close()

    def describe(self):
        return {
            "status": "polling",
            "agent_version": AGENT_VERSION,
            "device": self.device,
            "watch_count": len(self.watcher.watches),
            "coverage_gaps": [
                row[0] for row in self.agent_db.execute(
                    "SELECT collection FROM coverage_gaps ORDER BY collection"
                )
            ],
            "collections": {
                name: {
                    "root": str(handler.root),
                    "mode": handler.mode,
                    "exclude": list(handler.excludes),
                }
                for name, handler in sorted(self.handlers.items())
            },
        }

    def wait_for_change(self, timeout):
        return self.watcher.wait(timeout)

    @staticmethod
    def path_parent(path):
        parent = PurePosixPath(path).parent.as_posix()
        return "" if parent == "." else parent

    def index_count(self, collection):
        return self.agent_db.execute(
            "SELECT count(*) FROM path_index WHERE collection=?", (collection,)
        ).fetchone()[0]

    def seed_path_index(self, collection):
        if self.index_count(collection):
            return
        handler = self.handlers[collection]
        state = State(handler.state_path)
        try:
            snapshots = [
                item for item in state.snapshots(collection)
                if item["device"] == self.device
            ]
            if not snapshots:
                return
            entries = state.entries(snapshots[-1]["id"]).values()
            with self.agent_db:
                self.agent_db.execute(
                    "INSERT OR IGNORE INTO path_index_initialized (collection) VALUES (?)",
                    (collection,),
                )
                self.agent_db.executemany(
                    """INSERT OR IGNORE INTO path_index
                       (collection,path,parent,kind,size,mtime_ns,ctime_ns)
                       VALUES (?,?,?,?,?,?,?)""",
                    (
                        (
                            collection, item.path, self.path_parent(item.path),
                            item.kind, item.size, item.mtime_ns, -1,
                        )
                        for item in entries
                    ),
                )
        finally:
            state.close()

    def refresh_path_index(self, collection, snapshot):
        indexed = {
            row[0]: row[1:]
            for row in self.agent_db.execute(
                """SELECT path,kind,size,mtime_ns,ctime_ns FROM path_index
                   WHERE collection=?""", (collection,),
            )
        }
        entries = {item["path"]: item for item in snapshot["entries"]}
        changes = []
        if indexed or self.agent_db.execute(
            "SELECT 1 FROM path_index_initialized WHERE collection=?", (collection,),
        ).fetchone():
            changes.extend(
                {"collection": collection, "path": path, "action": "delete"}
                for path in indexed if path not in entries
            )
            changes.extend(
                {"collection": collection, "path": path, "action": "upsert"}
                for path, item in entries.items()
                if indexed.get(path, ())[:1] != (item["kind"],)
                or (item["kind"] == "file" and indexed[path][1:3] != (
                    item["size"], item["mtime_ns"],
                ))
            )
        rows = [
            (
                collection, item["path"], self.path_parent(item["path"]),
                item["kind"], item["size"], item["mtime_ns"],
                indexed[item["path"]][3]
                if indexed.get(item["path"], ())[:3] == (
                    item["kind"], item["size"], item["mtime_ns"],
                ) else -1,
            )
            for item in snapshot["entries"]
        ]
        with self.agent_db:
            self.enqueue_path_changes(changes)
            self.agent_db.execute(
                "INSERT OR IGNORE INTO path_index_initialized (collection) VALUES (?)",
                (collection,),
            )
            self.agent_db.execute(
                "DELETE FROM path_index WHERE collection=?", (collection,)
            )
            self.agent_db.executemany(
                """INSERT INTO path_index
                   (collection,path,parent,kind,size,mtime_ns,ctime_ns)
                   VALUES (?,?,?,?,?,?,?)""",
                rows,
            )
            self.agent_db.execute(
                "DELETE FROM recovery_directories WHERE collection=?", (collection,)
            )
            if collection in self.direct_collections:
                self.agent_db.execute(
                    "INSERT OR IGNORE INTO coverage_gaps (collection,reason) VALUES (?,?)",
                    (collection, "snapshot requires watch registration"),
                )
                self.agent_db.execute(
                    "INSERT INTO recovery_directories (collection,path) VALUES (?,?)",
                    (collection, ""),
                )
        for key in [
            key for key in self.recovery_iterators if key[0] == collection
        ]:
            iterator, _ = self.recovery_iterators.pop(key)
            iterator.close()

    def indexed_subtree(self, collection, path):
        return [
            row[0] for row in self.agent_db.execute(
                """SELECT path FROM path_index
                   WHERE collection=? AND (path=? OR substr(path,1,length(?))=?)
                   ORDER BY length(path) DESC,path""",
                (collection, path, path + "/", path + "/"),
            )
        ]

    def index_path(self, collection, path, kind, size, item):
        self.agent_db.execute(
            """INSERT INTO path_index
               (collection,path,parent,kind,size,mtime_ns,ctime_ns)
               VALUES (?,?,?,?,?,?,?)
               ON CONFLICT(collection,path) DO UPDATE SET
                 parent=excluded.parent,kind=excluded.kind,size=excluded.size,
                 mtime_ns=excluded.mtime_ns,ctime_ns=excluded.ctime_ns""",
            (collection, path, self.path_parent(path), kind,
             size, item.st_mtime_ns, item.st_ctime_ns),
        )

        if kind == "directory":
            self.agent_db.execute(
                "INSERT OR IGNORE INTO recovery_directories (collection,path) VALUES (?,?)",
                (collection, path),
            )

    def record_applied_changes(self, collection, applied_changes):
        handler = self.handlers[collection]
        cache = FileHashCache(handler.agent_db, load_all=False)
        verified = set()
        missing = []
        with self.agent_db:
            for path, (kind, expected_hash) in applied_changes.items():
                try:
                    current = safe_lstat(handler.root, path)
                    if kind == "missing":
                        if current is not None:
                            continue
                        self.agent_db.execute(
                            "DELETE FROM path_index WHERE collection=? AND path=?",
                            (collection, path),
                        )
                        self.agent_db.execute(
                            "DELETE FROM recovery_directories WHERE collection=? AND path=?",
                            (collection, path),
                        )
                        missing.append(path)
                    elif kind == "directory":
                        if current is None or not stat.S_ISDIR(current.st_mode):
                            continue
                        self.index_path(collection, path, kind, 0, current)
                    else:
                        if current is None or not stat.S_ISREG(current.st_mode):
                            continue
                        actual, current = file_digest(local_path(handler.root, path), current)
                        if actual != expected_hash:
                            continue
                        self.index_path(collection, path, kind, current.st_size, current)
                        cache.remember(path, current, actual)
                except (AgentError, CloudError, OSError):
                    continue  # Leave uncertain observations for normal change detection.
                verified.add(path)

        for path in missing:
            scan = self.recovery_iterators.pop((collection, path), None)
            if scan is not None:
                scan[0].close()
            parent = self.recovery_iterators.get((collection, self.path_parent(path)))
            if parent is not None:
                parent[1].discard(path)
        cache.finish(prune=False)
        if missing:
            with handler.agent_db:
                handler.agent_db.executemany("DELETE FROM hash_cache WHERE path=?",
                                             ((path,) for path in missing))
        return verified

    def record_path_changes(self, changes):
        expanded = []
        # Recovery compares disk with this index. Move the index forward only
        # when the matching notice can be committed in the same transaction.
        with self.agent_db:
            for item in changes:
                collection = item["collection"]
                path = valid_path(item["path"])
                handler = self.handlers[collection]
                if is_excluded_path(path, handler.excludes):
                    continue
                if item["action"] == "delete":
                    if self.device == "phone":
                        self.agent_db.execute("""DELETE FROM phone_relay_pending
                            WHERE collection=? AND (path=? OR substr(path,1,length(?))=?)""",
                            (collection, path, path + "/", path + "/"))
                    subtree = self.indexed_subtree(collection, path)
                    expanded.extend(
                        {"collection": collection, "path": value, "action": "delete"}
                        for value in subtree or (path,)
                    )
                    self.agent_db.execute(
                        """DELETE FROM path_index
                           WHERE collection=?
                             AND (path=? OR substr(path,1,length(?))=?)""",
                        (collection, path, path + "/", path + "/"),
                    )
                    FileHashCache(handler.agent_db, load_all=False)
                    with handler.agent_db:
                        handler.agent_db.execute(
                            """DELETE FROM hash_cache
                               WHERE path=? OR substr(path,1,length(?))=?""",
                            (path, path + "/", path + "/"),
                        )
                    continue

                try:
                    current = safe_lstat(handler.root, path)
                except AgentError:
                    # Let reconciliation inspect an uncertain path without
                    # advancing the index or blocking unrelated watcher events.
                    expanded.append({"collection": collection, "path": path, "action": "upsert"})
                    continue
                if current is None:
                    if self.device == "phone":
                        self.agent_db.execute("DELETE FROM phone_relay_pending WHERE collection=? AND path=?",
                                              (collection, path))
                    expanded.append({"collection": collection, "path": path, "action": "delete"})
                    continue
                if not (stat.S_ISREG(current.st_mode) or stat.S_ISDIR(current.st_mode)):
                    continue
                kind = "directory" if stat.S_ISDIR(current.st_mode) else "file"
                size = 0 if kind == "directory" else current.st_size
                self.index_path(collection, path, kind, size, current)
                if self.device == "phone" and kind == "file" and handler.mode == "direct":
                    token = relay_fingerprint(collection, path, current)
                    self.agent_db.execute("""INSERT INTO phone_relay_pending VALUES (?,?,?,?,?)
                        ON CONFLICT(collection,path) DO UPDATE SET token=excluded.token,
                        size=excluded.size,changed_at=excluded.changed_at
                        WHERE token<>excluded.token""", (collection, path, token, size, time.time()))
                expanded.append({"collection": collection, "path": path, "action": "upsert"})
            self.enqueue_path_changes(expanded)

    def recover_changes(self, limit=500):
        """Compare at most limit path metadata records after a watcher gap."""
        if limit < 1:
            return 0
        checked = 0
        while checked < limit:
            row = self.agent_db.execute(
                """SELECT collection,path FROM recovery_directories
                   ORDER BY CASE WHEN collection>? THEN 0 ELSE 1 END,
                            collection,path
                   LIMIT 1""",
                (self.recovery_after,),
            ).fetchone()
            if row is None:
                break
            collection, relative = row
            self.recovery_after = collection
            key = (collection, relative)
            handler = self.handlers[collection]
            handler.check_root_identity()
            state = self.recovery_iterators.get(key)
            if state is None:
                directory = handler.root if not relative else local_path(handler.root, relative)
                if relative:
                    item = safe_lstat(handler.root, relative)
                    if item is None or stat.S_ISLNK(item.st_mode) or not stat.S_ISDIR(item.st_mode):
                        self.record_path_changes([{
                            "collection": collection, "path": relative,
                            "action": "delete",
                        }])
                        with self.agent_db:
                            self.agent_db.execute(
                                """DELETE FROM recovery_directories
                                   WHERE collection=? AND path=?""",
                                key,
                            )
                        continue
                self.watcher.add_directory(collection, directory, relative)
                try:
                    iterator = os.scandir(directory)
                except FileNotFoundError:
                    self.record_path_changes([{
                        "collection": collection, "path": relative,
                        "action": "delete",
                    }])
                    with self.agent_db:
                        self.agent_db.execute(
                            """DELETE FROM recovery_directories
                               WHERE collection=? AND path=?""",
                            key,
                        )
                    continue
                known = {
                    item[0] for item in self.agent_db.execute(
                        """SELECT path FROM path_index
                           WHERE collection=? AND parent=?""",
                        key,
                    )
                }
                state = (iterator, known)
                self.recovery_iterators[key] = state
            iterator, missing = state
            try:
                entry = next(iterator)
            except StopIteration:
                iterator.close()
                self.recovery_iterators.pop(key, None)
                if missing:
                    self.record_path_changes([
                        {"collection": collection, "path": path, "action": "delete"}
                        for path in sorted(missing)
                    ])
                with self.agent_db:
                    self.agent_db.execute(
                        """DELETE FROM recovery_directories
                           WHERE collection=? AND path=?""",
                        key,
                    )
                    left = self.agent_db.execute(
                        """SELECT 1 FROM recovery_directories
                           WHERE collection=? LIMIT 1""",
                        (collection,),
                    ).fetchone()
                    if left is None:
                        self.agent_db.execute(
                            "INSERT OR IGNORE INTO path_index_initialized (collection) VALUES (?)",
                            (collection,),
                        )
                        self.agent_db.execute(
                            "DELETE FROM coverage_gaps WHERE collection=?",
                            (collection,),
                        )
                continue

            path = f"{relative}/{entry.name}" if relative else entry.name
            checked += 1
            if is_excluded_path(path, handler.excludes):
                missing.discard(path)
                continue
            missing.discard(path)
            try:
                item = entry.stat(follow_symlinks=False)
            except FileNotFoundError:
                continue
            if stat.S_ISLNK(item.st_mode) or not (
                stat.S_ISREG(item.st_mode) or stat.S_ISDIR(item.st_mode)
            ):
                continue
            kind = "directory" if stat.S_ISDIR(item.st_mode) else "file"
            size = 0 if kind == "directory" else item.st_size
            indexed = self.agent_db.execute(
                """SELECT kind,size,mtime_ns,ctime_ns FROM path_index
                   WHERE collection=? AND path=?""",
                (collection, path),
            ).fetchone()
            identity = (kind, size, item.st_mtime_ns)
            if indexed is None or indexed[0] != kind or (
                kind == "file" and (indexed[:3] != identity or (
                    indexed[3] >= 0 and indexed[3] != item.st_ctime_ns
                ))
            ):
                self.record_path_changes([{
                    "collection": collection, "path": path, "action": "upsert",
                }])
            elif indexed[3] < 0:
                with self.agent_db:
                    self.agent_db.execute(
                        """UPDATE path_index SET ctime_ns=?
                           WHERE collection=? AND path=?""",
                        (item.st_ctime_ns, collection, path),
                    )
            if kind == "directory":
                with self.agent_db:
                    self.agent_db.execute(
                        """INSERT OR IGNORE INTO recovery_directories
                           (collection,path) VALUES (?,?)""",
                        (collection, path),
                    )
        return checked

    def add_pending_changes(self, changes):
        with self.agent_db:
            self.enqueue_path_changes(changes)

    def enqueue_path_changes(self, changes):
        changes = [
            item for item in changes
            if item.get("collection") in self.handlers
            and self.handlers[item["collection"]].mode == "direct"
            and item.get("action") in ("upsert", "delete")
            and isinstance(item.get("path"), str)
            and not is_excluded_path(
                item["path"], self.handlers[item["collection"]].excludes
            )
        ]
        if not changes:
            return
        self.agent_db.executemany(
            """INSERT INTO pending_path_changes (collection,path,action)
               VALUES (?,?,?)
               ON CONFLICT(collection,path) DO UPDATE SET
                 action=excluded.action,
                 changed_at=CURRENT_TIMESTAMP""",
            (
                (item["collection"], valid_path(item["path"]), item["action"])
                for item in changes
            ),
        )

    def add_coverage_gaps(self, collections, reason):
        collections = [
            name for name in collections if name in self.direct_collections
        ]
        with self.agent_db:
            self.agent_db.executemany(
                """INSERT INTO coverage_gaps (collection,reason) VALUES (?,?)
                   ON CONFLICT(collection) DO UPDATE SET
                     reason=excluded.reason,
                     created_at=CURRENT_TIMESTAMP""",
                ((name, reason) for name in collections),
            )
            for name in collections:
                for key in [
                    key for key in self.recovery_iterators if key[0] == name
                ]:
                    iterator, _ = self.recovery_iterators.pop(key)
                    iterator.close()
                self.agent_db.execute(
                    "DELETE FROM recovery_directories WHERE collection=?", (name,)
                )
                self.agent_db.execute(
                    "INSERT INTO recovery_directories (collection,path) VALUES (?,?)",
                    (name, ""),
                )

    def clear_pending_paths(self, collection, paths):
        with self.agent_db:
            self.agent_db.executemany(
                "DELETE FROM pending_path_changes WHERE collection=? AND path=?",
                ((collection, path) for path in paths),
            )

    def collect_changes(self, force=(), collection=None, applied_changes=None):
        changed, gaps = self.watcher.poll()
        if force is True:
            gaps.update(self.direct_collections)
        elif force:
            gaps.update(force)
        self.unrecorded_changes.update(
            ((item["collection"], item["path"]), item) for item in changed
        )
        self.unrecorded_gaps.update(gaps)
        if self.unrecorded_gaps:
            self.add_coverage_gaps(self.unrecorded_gaps, "filesystem watcher lost coverage")
            self.unrecorded_gaps.clear()
        if applied_changes:
            verified = self.record_applied_changes(collection, applied_changes)
            for path in verified:
                self.unrecorded_changes.pop((collection, path), None)
        self.record_path_changes(self.unrecorded_changes.values())
        self.unrecorded_changes.clear()

    def stage_phone_changes(self):
        status = getattr(self.client, "phone_relay", None)
        if self.device != "phone" or not isinstance(status, dict):
            return
        for token, sha in status.get("receipts", {}).items():
            if not isinstance(sha, str) or not SHA_RE.fullmatch(sha):
                continue
            row = self.agent_db.execute(
                "SELECT collection,path FROM phone_relay_pending WHERE token=?", (token,)
            ).fetchone()
            if row is None:
                continue
            collection, path = row
            handler = self.handlers[collection]
            handler.check_root_identity()
            item = safe_lstat(handler.root, path)
            if item is not None and relay_fingerprint(collection, path, item) == token:
                cache = FileHashCache(handler.agent_db, load_all=False)
                cache.remember(path, item, sha)
                cache.finish(prune=False)
            with self.agent_db:
                self.agent_db.execute("DELETE FROM phone_relay_pending WHERE token=?", (token,))
        grants = status.get("grants", {})
        self.relay_uploaded = {token: lease for token, lease in self.relay_uploaded.items()
                               if grants.get(token) == lease}
        self.relay_retry_at = {token: retry for token, retry in self.relay_retry_at.items() if token in grants}
        for token, lease in grants.items():
            now = time.time()
            if token in self.relay_uploaded or now < self.relay_retry_at.get(token, 0):
                continue
            row = self.agent_db.execute(
                "SELECT collection,path FROM phone_relay_pending WHERE token=?", (token,)
            ).fetchone()
            if row is None:
                continue
            collection, path = row
            handler = self.handlers[collection]
            handler.check_root_identity()
            item = safe_lstat(handler.root, path)
            if (item is None or not stat.S_ISREG(item.st_mode)
                    or relay_fingerprint(collection, path, item) != token):
                continue
            try:
                self.client.upload_phone_relay(token, local_path(handler.root, path),
                                               resume=token in status.get("partials", ()))
                after = safe_lstat(handler.root, path)
                if after is not None and FileHashCache.identity(item) == FileHashCache.identity(after):
                    self.client.commit_phone_relay(token)
                    self.relay_uploaded[token] = lease
                else:
                    self.client.cancel_phone_relay(token)
            except (OSError, ClientError) as error:
                self.relay_retry_at[token] = time.time() + 60
                print(json.dumps({"status": "relay-retrying", "error": str(error)}), flush=True)
        # Offer changes together. The VPS will reconsider the last offer whenever
        # it frees space, so a full relay does not trigger repeated submissions.
        now = time.time()
        rows = [list(row) for row in self.agent_db.execute("""
            SELECT token,collection,path,size FROM phone_relay_pending
            WHERE size<=?
            ORDER BY CASE WHEN collection IN (?,?) THEN 0 ELSE 1 END,
                     CASE WHEN changed_at<? THEN changed_at ELSE -changed_at END, path
            LIMIT ?""", (PHONE_RELAY_CAPACITY, *PHONE_RELAY_PRIORITY, now - 86400, PHONE_RELAY_OFFER_LIMIT - 8))]
        # Also offer smaller files that can use space left between larger uploads.
        offered = {row[0] for row in rows}
        for row in self.agent_db.execute("""SELECT token,collection,path,size FROM phone_relay_pending
                WHERE size<=? ORDER BY size,changed_at LIMIT ?""",
                (PHONE_RELAY_CAPACITY, PHONE_RELAY_OFFER_LIMIT)):
            if len(rows) == PHONE_RELAY_OFFER_LIMIT:
                break
            if row[0] not in offered:
                rows.append(list(row))
        count, size, oversized = self.agent_db.execute("""SELECT count(*),
            COALESCE(sum(size),0),COALESCE(sum(size>?),0) FROM phone_relay_pending""",
            (PHONE_RELAY_CAPACITY,)).fetchone()
        offer = {"files": rows, "pending": count, "bytes": size, "oversized": oversized}
        if status.get("issue_paths") and oversized:
            offer["oversized_files"] = [
                [collection, path, size] for collection, path, size in self.agent_db.execute("""
                    SELECT collection,path,size FROM phone_relay_pending WHERE size>?
                    ORDER BY changed_at DESC LIMIT 4""", (PHONE_RELAY_CAPACITY,))
                if len(path.encode('utf-8', 'surrogatepass')) <= 640
                and all(ord(char) >= 32 and not 127 <= ord(char) < 160
                        and not 0xD800 <= ord(char) <= 0xDFFF for char in path)]
        if offer != self.last_relay_offer and now >= self.next_relay_offer:
            self.client.offer_phone_relay(offer)
            self.last_relay_offer = offer
            self.next_relay_offer = now + 3

    def publish_changes(self, force=()):
        self.collect_changes(force)
        self.stage_phone_changes()
        published = []
        collections = [
            row[0] for row in self.agent_db.execute(
                "SELECT DISTINCT collection FROM pending_path_changes ORDER BY collection"
            )
        ]
        for collection in collections:
            rows = list(self.agent_db.execute(
                """SELECT p.path,p.action FROM pending_path_changes p
                   WHERE p.collection=? AND (NOT ? OR p.action='delete' OR NOT EXISTS (
                     SELECT 1 FROM phone_relay_pending r
                     WHERE r.collection=p.collection AND r.path=p.path))
                   ORDER BY p.changed_at,p.path LIMIT 100""",
                (collection, self.device == "phone" and getattr(self.client, "phone_relay", None) is not None),
            ))
            if not rows:
                continue
            event_id = uuid.uuid4().hex
            event = {
                "version": 2,
                "id": event_id,
                "device": self.device,
                "collection": collection,
                "created_at": int(time.time()),
                "changes": [
                    {"path": row[0], "action": row[1]} for row in rows
                ],
            }
            path = self.results / f"event-{event_id}.json"
            atomic_json(path, event)
            try:
                self.client.send(
                    self.control_device, "coordinator", path,
                    f"events/{self.device}/{collection}/{event_id}.json",
                )
            except Exception:
                path.unlink(missing_ok=True)
                raise
            path.unlink(missing_ok=True)
            self.clear_pending_paths(collection, [row[0] for row in rows])
            published.append(event)
        return published

    def completed(self, job_id):
        return self.agent_db.execute(
            "SELECT 1 FROM completed_jobs WHERE id=?", (job_id,)
        ).fetchone() is not None

    def mark_completed(self, job):
        with self.agent_db:
            self.agent_db.execute(
                "INSERT OR IGNORE INTO completed_jobs (id,action) VALUES (?,?)",
                (job["id"], job["action"]),
            )
        prune_completed_jobs(self.agent_db)

    def check_queue(self, manifests):
        for manifest in manifests:
            path = manifest.get("path", "")
            source = manifest.get("source")
            if path.startswith("jobs/") and source == "coordinator":
                continue
            if path.startswith(("staging/", "trash-staging/")) and source == self.peer_control_device:
                continue
            raise AgentError(f"unexpected control transfer: {source} -> {path}")

    def process_once(self):
        for handler in self.handlers.values():
            if handler.trash is not None:
                handler.trash.cleanup()
        manifests = self.client.fetch_index(self.control_device)
        self.check_queue(manifests)
        received = self.client.receive(
            self.control_device, self.inbox, manifests=manifests
        )
        processed = []
        jobs = self.inbox / "jobs"
        for path in sorted(jobs.glob("*.json")) if jobs.is_dir() else ():
            restart_error = None
            try:
                job = load_job(path, self.device, self.handlers)
                if self.completed(job["id"]):
                    path.unlink()
                    continue
                handler = self.handlers[job["collection"]]
                try:
                    applied_changes = {}
                    result = handler.run_job(job, applied_changes)
                    if job["action"] == "scan":
                        self.refresh_path_index(job["collection"], result["snapshot"])
                    if applied_changes:
                        self.collect_changes(collection=job["collection"], applied_changes=applied_changes)
                    response = {
                        "version": 1, "job_id": job["id"], "device": self.device,
                        "action": job["action"], "ok": True, "result": result,
                    }
                except RootIdentityChanged as error:
                    restart_error = error
                    response = {
                        "version": 1, "job_id": job["id"], "device": self.device,
                        "action": job["action"], "ok": False, "error": str(error),
                    }
                except (AgentError, CloudError, ClientError, OSError, sqlite3.Error) as error:
                    response = {
                        "version": 1, "job_id": job["id"], "device": self.device,
                        "action": job["action"], "ok": False, "error": str(error),
                    }
                    try:
                        detail = handler.recovery_detail(error)
                        if detail is not None:
                            response['recovery'] = detail
                    except (OSError, CloudError, AgentError):
                        pass  # Preserve the original failure if inspection also fails.
                except Exception as error:
                    # The job would otherwise end the worker again after every restart until it expires.
                    detail = failure_identity(error)
                    response = {
                        "version": 1, "job_id": job["id"], "device": self.device,
                        "action": job["action"], "ok": False,
                        "error": f"unexpected {detail['error']} at {detail['module']}:{detail['line']}",
                    }
                result_path = self.results / f"{job['id']}.json"
                atomic_json(result_path, response)
                self.client.send(
                    self.control_device, "coordinator", result_path,
                    f"results/{job['id']}.json",
                )
                result_path.unlink(missing_ok=True)
                self.mark_completed(job)
                path.unlink()
                processed.append(response)
            except (AgentError, OSError, json.JSONDecodeError) as error:
                rejected = self.work / "rejected"
                rejected.mkdir(exist_ok=True)
                os.replace(path, rejected / path.name)
                prune_files(rejected, REJECTED_JOB_LIMIT)
                processed.append({
                    "ok": False,
                    "error": str(error),
                    "file": path.name,
                    "job_id": path.stem,
                    "action": "reject-job",
                })
            if restart_error is not None:
                raise restart_error
        prune_directories(self.inbox / "staging", 10)
        return {"received": received, "processed": processed}


def main():
    parser = argparse.ArgumentParser(
        description="poll the bridge for root-confined synchronization jobs"
    )
    parser.add_argument("--config", type=Path)
    parser.add_argument("--device")
    parser.add_argument("--peer")
    parser.add_argument("--collection")
    parser.add_argument("--root", type=Path)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--quarantine", type=Path)
    parser.add_argument("--host", required=True)
    parser.add_argument("--user", default="bridge-sftp")
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--interval", type=float, default=2.0)
    parser.add_argument("--idle-interval", type=float, default=30.0)
    parser.add_argument("--active-seconds", type=float, default=120.0)
    parser.add_argument("--recovery-entries", type=int, default=500)
    parser.add_argument("--recovery-interval", type=float, default=60.0)
    parser.add_argument("--allow-apply", action="store_true")
    parser.add_argument("--allow-test-mutations", action="store_true")
    parser.add_argument("command", choices=("once", "run"))
    args = parser.parse_args()
    if args.interval < 0.5 or args.interval > 60:
        parser.error("--interval must be between 0.5 and 60 seconds")
    if args.idle_interval < args.interval or args.idle_interval > 300:
        parser.error("--idle-interval must be between --interval and 300 seconds")
    if args.active_seconds < 0 or args.active_seconds > 3600:
        parser.error("--active-seconds must be between 0 and 3600 seconds")
    if args.recovery_entries < 1 or args.recovery_entries > 5000:
        parser.error("--recovery-entries must be between 1 and 5000")
    if args.recovery_interval < 10 or args.recovery_interval > 3600:
        parser.error("--recovery-interval must be between 10 and 3600 seconds")

    agent = None
    lock = None
    ready = False
    record_startup = lambda phase: startup_phase(args.work, args.config, phase) if args.command == 'run' else None
    try:
        record_startup('initializing')
        client = Client(args.host, args.user, args.key)
        if args.config is not None:
            if any(value is not None for value in (
                args.device, args.peer, args.collection, args.root, args.quarantine,
            )):
                raise AgentError(
                    "--config cannot be combined with single-collection arguments"
                )
            agent = MultiAgent(
                load_config(args.config), args.work, client,
                args.allow_apply, args.allow_test_mutations, startup=record_startup,
            )
        else:
            if any(value is None for value in (
                args.device, args.peer, args.collection, args.root, args.quarantine,
            )):
                raise AgentError(
                    "single-collection mode requires --device, --peer, --collection, "
                    "--root, and --quarantine"
                )
            agent = Agent(
                args.device, args.peer, args.collection, args.root, args.work,
                args.quarantine, client, args.allow_apply, args.allow_test_mutations,
            )
        record_startup('initialized')
        lock = open(agent.work / "agent.lock", "a+")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise AgentError("agent is already running for this work directory") from error
        if args.command == "once":
            print(json.dumps(agent.process_once(), indent=2, sort_keys=True))
            return
        if isinstance(agent, MultiAgent):
            started = agent.describe()
        else:
            started = {
                "status": "polling", "agent_version": AGENT_VERSION,
                "device": agent.device,
                "collections": {
                    agent.collection: {
                        "root": str(agent.root), "mode": agent.mode,
                        "exclude": list(agent.excludes),
                    }
                },
            }
        started["polling_policy"] = {
            "active_interval_seconds": args.interval,
            "idle_interval_seconds": args.idle_interval,
            "active_window_seconds": args.active_seconds,
            "automatic_full_audits": False,
            "recovery_entries_per_iteration": args.recovery_entries,
            "recovery_interval_seconds": args.recovery_interval,
        }
        atomic_json(args.work / 'worker-status.json', {
            'pid': os.getpid(), 'agent_version': AGENT_VERSION,
            'start_ticks': int(Path('/proc/self/stat').read_text().rsplit(')', 1)[1].split()[19]),
            'config_sha256': hashlib.sha256(args.config.read_bytes()).hexdigest() if args.config else None,
        })
        ready = True
        record_startup('ready')
        print(json.dumps(started, sort_keys=True), flush=True)
        active_until = 0.0
        next_recovery = 0.0
        while True:
            active = False
            try:
                result = agent.process_once()
                active = transfer_activity(result)
                for response in result["processed"]:
                    print(json.dumps(event_summary(response), sort_keys=True), flush=True)
                if isinstance(agent, MultiAgent):
                    now = time.monotonic()
                    checked = 0
                    events = agent.publish_changes()
                    if not active and not events and now >= next_recovery:
                        checked = agent.recover_changes(args.recovery_entries)
                        next_recovery = now + args.recovery_interval
                        events = agent.publish_changes()
                    for event in events:
                        print(json.dumps({
                            "status": "change-notified",
                            "collection": event["collection"],
                            "paths": len(event["changes"]),
                        }, sort_keys=True), flush=True)
                    if events:
                        active = True
                    if checked:
                        print(json.dumps({
                            "status": "recovery-progress",
                            "checked_entries": checked,
                        }, sort_keys=True), flush=True)
            except RootIdentityChanged:
                raise
            except (AgentError, ClientError, OSError, sqlite3.Error) as error:
                print(json.dumps({"status": "retrying", "error": str(error)}), flush=True)
            now = time.monotonic()
            if active:
                active_until = now + (min(15, args.active_seconds) if getattr(agent.client, "phone_relay", None) is not None else args.active_seconds)
            relay = getattr(agent.client, "phone_relay", None)
            delay = args.interval if now < active_until else args.idle_interval
            if isinstance(relay, dict) and not active and now >= active_until:
                grants = relay.get("grants", {})
                backing_off = isinstance(agent, MultiAgent) and all(
                    agent.relay_retry_at.get(token, 0) > time.time() for token in grants)
                delay = min(delay, 3) if grants and not backing_off else max(delay, 30)
            if isinstance(agent, MultiAgent):
                agent.wait_for_change(delay)
            else:
                time.sleep(delay)
    except KeyboardInterrupt:
        pass
    except (AgentError, CloudError, ClientError, OSError, sqlite3.Error) as error:
        if not ready:
            startup_failure(args.work, args.config, error)
        print(f"error: {error}", file=os.sys.stderr)
        raise SystemExit(1)
    except Exception as error:
        if not ready:
            startup_failure(args.work, args.config, error)
        raise
    finally:
        if agent is not None:
            agent.close()
        if lock is not None:
            lock.close()


if __name__ == "__main__":
    main()
