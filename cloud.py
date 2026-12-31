#!/usr/bin/env python3
"""Collection scanner, three-way planner, and guarded local plan applier."""

import argparse
import errno
import fnmatch
import hashlib
import json
import os
import re
import sqlite3
import stat
import uuid
from collections import Counter
from dataclasses import dataclass
from pathlib import Path, PurePosixPath


NAME_RE = re.compile(r"[a-z0-9][a-z0-9_.-]{0,63}")
SHA_RE = re.compile(r"[0-9a-f]{64}")
PLAN_ID_RE = re.compile(r"[0-9a-f]{32}")
SNAPSHOT_FILE_LIMIT = 128 * 1024 * 1024


class CloudError(Exception):
    pass


class DirectoryNotEmpty(CloudError):
    def __init__(self, path):
        self.path = valid_path(path)
        super().__init__("refusing to delete non-empty directory: " + self.path)


@dataclass(frozen=True)
class Entry:
    path: str
    kind: str
    size: int
    mtime_ns: int
    sha256: str | None


@dataclass(frozen=True)
class ScanResult:
    root: str
    entries: tuple[Entry, ...]
    files: int
    directories: int
    bytes: int
    ignored_symlinks: int
    ignored_specials: int
    ignored_mounts: int


def valid_name(value, label):
    if not NAME_RE.fullmatch(value):
        raise CloudError(f"{label} must match {NAME_RE.pattern}")
    return value


def valid_path(value):
    if not isinstance(value, str) or not value or "\x00" in value:
        raise CloudError("snapshot path is invalid")
    path = PurePosixPath(value)
    if path.is_absolute() or ".." in path.parts or path.as_posix() != value:
        raise CloudError(f"snapshot path is invalid: {value!r}")
    return value


# The same test as is_git_path for a table with a path column. LIKE ignores ASCII case.
GIT_PATH_SQL = "('/'||path||'/') LIKE '%/.git/%'"


def is_git_path(path):
    """True for any path with a .git part, including a worktree's .git pointer file.

    The bridge never syncs these. Only the server applies this rule: a worker
    that hid tracked paths by itself would look, to an older server, like a
    device that deleted them.
    """
    return any(part.casefold() == ".git" for part in PurePosixPath(path).parts)


def is_excluded_path(relative, excludes):
    for pattern in excludes:
        if "*" in pattern or "?" in pattern:
            if fnmatch.fnmatchcase(relative, pattern):
                return True
        elif relative == pattern or relative.startswith(pattern + "/"):
            return True
    return False


def file_digest(path, before):
    value = hashlib.sha256()
    try:
        with open(path, "rb") as file:
            for chunk in iter(lambda: file.read(1024 * 1024), b""):
                value.update(chunk)
        after = path.stat(follow_symlinks=False)
    except OSError as error:
        raise CloudError(f"cannot hash {path}: {error}") from error
    identity_before = (
        before.st_dev, before.st_ino, before.st_size,
        before.st_mtime_ns, before.st_ctime_ns,
    )
    identity_after = (
        after.st_dev, after.st_ino, after.st_size,
        after.st_mtime_ns, after.st_ctime_ns,
    )
    if identity_before != identity_after:
        raise CloudError(f"source changed while hashing: {path}")
    return value.hexdigest(), after


def scan_tree(root, excludes=(), hash_cache=None):
    try:
        root = Path(root).expanduser().resolve(strict=True)
        root_stat = root.stat()
    except OSError as error:
        raise CloudError(f"cannot open collection root: {error}") from error
    if not stat.S_ISDIR(root_stat.st_mode):
        raise CloudError(f"collection root is not a directory: {root}")
    excludes = tuple(sorted({valid_path(value) for value in excludes}))

    entries = []
    file_count = 0
    directory_count = 0
    total_bytes = 0
    ignored_symlinks = 0
    ignored_specials = 0
    ignored_mounts = 0

    def walk_error(error):
        raise CloudError(f"cannot scan collection: {error}")

    for current, directory_names, file_names in os.walk(
        root, followlinks=False, onerror=walk_error
    ):
        current_path = Path(current)
        kept_directories = []
        for name in sorted(directory_names):
            path = current_path / name
            relative = path.relative_to(root).as_posix()
            if is_excluded_path(relative, excludes):
                continue
            try:
                item = path.stat(follow_symlinks=False)
            except OSError as error:
                raise CloudError(f"cannot inspect {path}: {error}") from error
            if stat.S_ISLNK(item.st_mode):
                ignored_symlinks += 1
                continue
            if not stat.S_ISDIR(item.st_mode):
                ignored_specials += 1
                continue
            if item.st_dev != root_stat.st_dev:
                ignored_mounts += 1
                continue
            entries.append(Entry(relative, "directory", 0, item.st_mtime_ns, None))
            directory_count += 1
            kept_directories.append(name)
        directory_names[:] = kept_directories

        for name in sorted(file_names):
            path = current_path / name
            relative = path.relative_to(root).as_posix()
            if is_excluded_path(relative, excludes):
                continue
            try:
                before = path.stat(follow_symlinks=False)
            except OSError as error:
                raise CloudError(f"cannot inspect {path}: {error}") from error
            if stat.S_ISLNK(before.st_mode):
                ignored_symlinks += 1
                continue
            if not stat.S_ISREG(before.st_mode):
                ignored_specials += 1
                continue
            sha256 = hash_cache.lookup(relative, before) if hash_cache else None
            if sha256 is None:
                sha256, after = file_digest(path, before)
                if hash_cache:
                    hash_cache.remember(relative, after, sha256)
            else:
                after = before
            entries.append(Entry(relative, "file", after.st_size, after.st_mtime_ns, sha256))
            file_count += 1
            total_bytes += after.st_size

    entries.sort(key=lambda entry: (entry.path, entry.kind))
    folded = {}
    for entry in entries:
        key = entry.path.casefold()
        previous = folded.get(key)
        if previous is not None and previous != entry.path:
            raise CloudError(
                f"case-insensitive path collision: {previous!r} and {entry.path!r}"
            )
        folded[key] = entry.path
    if hash_cache:
        hash_cache.finish()
    return ScanResult(
        str(root), tuple(entries), file_count, directory_count, total_bytes,
        ignored_symlinks, ignored_specials, ignored_mounts,
    )


def same_entry(left, right):
    if left is None or right is None:
        return left is right
    if left.kind != right.kind:
        return False
    if left.kind == "directory":
        return True
    return left.size == right.size and left.sha256 == right.sha256


class State:
    def __init__(self, path):
        self.path = Path(path).expanduser()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        try:
            self.init_schema()
        except Exception:
            self.db.close()
            raise

    def close(self):
        self.db.close()

    def init_schema(self):
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, 1):
            raise CloudError(f"unsupported state schema version: {version}")
        with self.db:
            self.db.executescript(
                """
                CREATE TABLE IF NOT EXISTS snapshots (
                    id INTEGER PRIMARY KEY,
                    device TEXT NOT NULL,
                    collection TEXT NOT NULL,
                    root TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    files INTEGER NOT NULL,
                    directories INTEGER NOT NULL,
                    bytes INTEGER NOT NULL,
                    ignored_symlinks INTEGER NOT NULL,
                    ignored_specials INTEGER NOT NULL,
                    ignored_mounts INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS entries (
                    snapshot_id INTEGER NOT NULL REFERENCES snapshots(id) ON DELETE CASCADE,
                    path TEXT NOT NULL,
                    kind TEXT NOT NULL CHECK (kind IN ('file','directory')),
                    size INTEGER NOT NULL,
                    mtime_ns INTEGER NOT NULL,
                    sha256 TEXT,
                    PRIMARY KEY (snapshot_id, path)
                );
                CREATE TABLE IF NOT EXISTS plans (
                    id TEXT PRIMARY KEY,
                    collection TEXT NOT NULL,
                    baseline_snapshot INTEGER NOT NULL REFERENCES snapshots(id),
                    left_snapshot INTEGER NOT NULL REFERENCES snapshots(id),
                    right_snapshot INTEGER NOT NULL REFERENCES snapshots(id),
                    unchanged INTEGER NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS plan_operations (
                    plan_id TEXT NOT NULL REFERENCES plans(id) ON DELETE CASCADE,
                    ordinal INTEGER NOT NULL,
                    action TEXT NOT NULL CHECK (action IN ('put','mkdir','quarantine','conflict')),
                    path TEXT NOT NULL,
                    source_device TEXT,
                    destination_device TEXT,
                    source_kind TEXT,
                    destination_kind TEXT,
                    size INTEGER,
                    source_sha256 TEXT,
                    destination_sha256 TEXT,
                    baseline_sha256 TEXT,
                    reason TEXT NOT NULL,
                    PRIMARY KEY (plan_id, ordinal)
                );
                PRAGMA user_version=1;
                """
            )

    def save_snapshot(self, device, collection, result):
        valid_name(device, "device")
        valid_name(collection, "collection")
        with self.db:
            cursor = self.db.execute(
                """INSERT INTO snapshots
                   (device,collection,root,files,directories,bytes,
                    ignored_symlinks,ignored_specials,ignored_mounts)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (
                    device, collection, result.root, result.files, result.directories,
                    result.bytes, result.ignored_symlinks, result.ignored_specials,
                    result.ignored_mounts,
                ),
            )
            snapshot_id = cursor.lastrowid
            self.db.executemany(
                """INSERT INTO entries
                   (snapshot_id,path,kind,size,mtime_ns,sha256)
                   VALUES (?,?,?,?,?,?)""",
                [
                    (
                        snapshot_id, entry.path, entry.kind, entry.size,
                        entry.mtime_ns, entry.sha256,
                    )
                    for entry in result.entries
                ],
            )
        return snapshot_id

    def prune_snapshots(self, device, collection, keep=2):
        if keep < 1:
            raise CloudError("snapshot retention must be positive")
        rows = self.db.execute(
            """SELECT id FROM snapshots
               WHERE device=? AND collection=? ORDER BY id DESC""",
            (device, collection),
        ).fetchall()
        old = [row["id"] for row in rows[keep:]]
        if not old:
            return 0
        referenced = {
            row[0] for row in self.db.execute(
                """SELECT baseline_snapshot FROM plans
                   UNION SELECT left_snapshot FROM plans
                   UNION SELECT right_snapshot FROM plans"""
            )
        }
        removable = [(snapshot_id,) for snapshot_id in old if snapshot_id not in referenced]
        with self.db:
            self.db.executemany("DELETE FROM snapshots WHERE id=?", removable)
        return len(removable)

    def snapshot(self, snapshot_id):
        row = self.db.execute(
            "SELECT * FROM snapshots WHERE id=?", (snapshot_id,)
        ).fetchone()
        if not row:
            raise CloudError(f"unknown snapshot: {snapshot_id}")
        return dict(row)

    def entries(self, snapshot_id):
        self.snapshot(snapshot_id)
        rows = self.db.execute(
            """SELECT path,kind,size,mtime_ns,sha256 FROM entries
               WHERE snapshot_id=? ORDER BY path""",
            (snapshot_id,),
        )
        return {
            row["path"]: Entry(
                row["path"], row["kind"], row["size"], row["mtime_ns"], row["sha256"]
            )
            for row in rows
        }

    def snapshots(self, collection=None):
        if collection:
            valid_name(collection, "collection")
            rows = self.db.execute(
                "SELECT * FROM snapshots WHERE collection=? ORDER BY id", (collection,)
            )
        else:
            rows = self.db.execute("SELECT * FROM snapshots ORDER BY id")
        return [dict(row) for row in rows]

    def export_snapshot(self, snapshot_id):
        snapshot = self.snapshot(snapshot_id)
        entries = self.entries(snapshot_id)
        return {
            "version": 1,
            "device": snapshot["device"],
            "collection": snapshot["collection"],
            "root": snapshot["root"],
            "summary": {
                "files": snapshot["files"],
                "directories": snapshot["directories"],
                "bytes": snapshot["bytes"],
                "ignored_symlinks": snapshot["ignored_symlinks"],
                "ignored_specials": snapshot["ignored_specials"],
                "ignored_mounts": snapshot["ignored_mounts"],
            },
            "entries": [
                {
                    "path": entry.path,
                    "kind": entry.kind,
                    "size": entry.size,
                    "mtime_ns": entry.mtime_ns,
                    "sha256": entry.sha256,
                }
                for entry in entries.values()
            ],
        }

    def import_snapshot(self, value):
        result, device, collection = validate_snapshot(value)
        return self.save_snapshot(device, collection, result)

    def save_plan(self, collection, baseline_id, left_id, right_id, unchanged, operations):
        plan_id = uuid.uuid4().hex
        with self.db:
            self.db.execute(
                """INSERT INTO plans
                   (id,collection,baseline_snapshot,left_snapshot,right_snapshot,unchanged)
                   VALUES (?,?,?,?,?,?)""",
                (plan_id, collection, baseline_id, left_id, right_id, unchanged),
            )
            self.db.executemany(
                """INSERT INTO plan_operations
                   (plan_id,ordinal,action,path,source_device,destination_device,
                    source_kind,destination_kind,size,source_sha256,
                    destination_sha256,baseline_sha256,reason)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                [
                    (
                        plan_id, ordinal, operation["action"], operation["path"],
                        operation.get("source_device"), operation.get("destination_device"),
                        operation.get("source_kind"), operation.get("destination_kind"),
                        operation.get("size"), operation.get("source_sha256"),
                        operation.get("destination_sha256"),
                        operation.get("baseline_sha256"), operation["reason"],
                    )
                    for ordinal, operation in enumerate(operations)
                ],
            )
        return plan_id

    def plan(self, plan_id, limit=None):
        plan = self.db.execute("SELECT * FROM plans WHERE id=?", (plan_id,)).fetchone()
        if not plan:
            raise CloudError(f"unknown plan: {plan_id}")
        query = "SELECT * FROM plan_operations WHERE plan_id=? ORDER BY ordinal"
        parameters = [plan_id]
        if limit is not None:
            query += " LIMIT ?"
            parameters.append(limit)
        operations = [dict(row) for row in self.db.execute(query, parameters)]
        counts = Counter(
            row["action"] for row in self.db.execute(
                "SELECT action FROM plan_operations WHERE plan_id=?", (plan_id,)
            )
        )
        result = dict(plan)
        result["summary"] = {
            "put": counts["put"],
            "mkdir": counts["mkdir"],
            "quarantine": counts["quarantine"],
            "conflict": counts["conflict"],
            "unchanged": plan["unchanged"],
        }
        result["operation_count"] = sum(counts.values())
        result["operations"] = operations
        result["truncated"] = limit is not None and len(operations) < result["operation_count"]
        return result

    def export_plan(self, plan_id):
        plan = self.plan(plan_id)
        left = self.snapshot(plan["left_snapshot"])
        right = self.snapshot(plan["right_snapshot"])
        return {
            "version": 1,
            "id": plan["id"],
            "collection": plan["collection"],
            "created_at": plan["created_at"],
            "baseline_snapshot": plan["baseline_snapshot"],
            "devices": {
                left["device"]: {
                    "snapshot_id": left["id"],
                    "root": left["root"],
                },
                right["device"]: {
                    "snapshot_id": right["id"],
                    "root": right["root"],
                },
            },
            "summary": plan["summary"],
            "operations": plan["operations"],
        }


def hash_for(entry):
    return entry.sha256 if entry and entry.kind == "file" else None


def validate_snapshot(value):
    if not isinstance(value, dict) or value.get("version") != 1:
        raise CloudError("snapshot version is invalid")
    device = valid_name(value.get("device", ""), "device")
    collection = valid_name(value.get("collection", ""), "collection")
    root = value.get("root")
    summary = value.get("summary")
    values = value.get("entries")
    if not isinstance(root, str) or not root:
        raise CloudError("snapshot root is invalid")
    if not isinstance(summary, dict) or not isinstance(values, list):
        raise CloudError("snapshot structure is invalid")

    entries = []
    seen = set()
    for value_entry in values:
        if not isinstance(value_entry, dict):
            raise CloudError("snapshot entry is invalid")
        path = valid_path(value_entry.get("path"))
        if path in seen:
            raise CloudError(f"snapshot has a duplicate path: {path!r}")
        seen.add(path)
        kind = value_entry.get("kind")
        size = value_entry.get("size")
        mtime_ns = value_entry.get("mtime_ns")
        sha256 = value_entry.get("sha256")
        if kind not in ("file", "directory"):
            raise CloudError(f"snapshot entry kind is invalid: {path!r}")
        if type(size) is not int or size < 0:
            raise CloudError(f"snapshot entry size is invalid: {path!r}")
        if type(mtime_ns) is not int:
            raise CloudError(f"snapshot entry timestamp is invalid: {path!r}")
        if kind == "file" and not SHA_RE.fullmatch(str(sha256)):
            raise CloudError(f"snapshot entry hash is invalid: {path!r}")
        if kind == "directory" and (size != 0 or sha256 is not None):
            raise CloudError(f"snapshot directory metadata is invalid: {path!r}")
        entries.append(Entry(path, kind, size, mtime_ns, sha256))

    expected = {
        "files": sum(entry.kind == "file" for entry in entries),
        "directories": sum(entry.kind == "directory" for entry in entries),
        "bytes": sum(entry.size for entry in entries if entry.kind == "file"),
    }
    for field, count in expected.items():
        if summary.get(field) != count:
            raise CloudError(f"snapshot {field} summary does not match its entries")
    ignored = {}
    for field in ("ignored_symlinks", "ignored_specials", "ignored_mounts"):
        count = summary.get(field)
        if type(count) is not int or count < 0:
            raise CloudError(f"snapshot {field} summary is invalid")
        ignored[field] = count
    entries.sort(key=lambda entry: (entry.path, entry.kind))
    result = ScanResult(
        root, tuple(entries), expected["files"], expected["directories"],
        expected["bytes"], ignored["ignored_symlinks"],
        ignored["ignored_specials"], ignored["ignored_mounts"],
    )
    return result, device, collection


def write_snapshot_file(path, value):
    path = Path(path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = (
        json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n"
    ).encode()
    try:
        with open(path, "xb") as file:
            file.write(encoded)
            file.flush()
            os.fsync(file.fileno())
    except FileExistsError as error:
        raise CloudError(f"snapshot output already exists: {path}") from error
    return hashlib.sha256(encoded).hexdigest(), len(encoded)


def read_snapshot_file(path):
    path = Path(path).expanduser()
    try:
        if path.stat().st_size > SNAPSHOT_FILE_LIMIT:
            raise CloudError("snapshot file exceeds 128 MiB")
        encoded = path.read_bytes()
        value = json.loads(encoded)
    except CloudError:
        raise
    except (OSError, json.JSONDecodeError) as error:
        raise CloudError(f"cannot read snapshot file: {error}") from error
    validate_snapshot(value)
    return value, hashlib.sha256(encoded).hexdigest(), len(encoded)


def validate_plan(value):
    if not isinstance(value, dict) or value.get("version") != 1:
        raise CloudError("plan version is invalid")
    plan_id = value.get("id")
    if not PLAN_ID_RE.fullmatch(str(plan_id)):
        raise CloudError("plan id is invalid")
    valid_name(value.get("collection", ""), "collection")
    if not isinstance(value.get("created_at"), str) or not value["created_at"]:
        raise CloudError("plan creation time is invalid")
    if type(value.get("baseline_snapshot")) is not int or value["baseline_snapshot"] < 1:
        raise CloudError("plan baseline snapshot is invalid")

    devices = value.get("devices")
    if not isinstance(devices, dict) or len(devices) != 2:
        raise CloudError("plan must contain exactly two devices")
    for device, metadata in devices.items():
        valid_name(device, "device")
        if not isinstance(metadata, dict):
            raise CloudError(f"plan device metadata is invalid: {device}")
        root = metadata.get("root")
        snapshot_id = metadata.get("snapshot_id")
        if not isinstance(root, str) or not root or not PurePosixPath(root).is_absolute():
            raise CloudError(f"plan device root is invalid: {device}")
        if "\x00" in root:
            raise CloudError(f"plan device root is invalid: {device}")
        if type(snapshot_id) is not int or snapshot_id < 1:
            raise CloudError(f"plan device snapshot is invalid: {device}")

    values = value.get("operations")
    if not isinstance(values, list):
        raise CloudError("plan operations are invalid")
    seen = set()
    counts = Counter()
    for ordinal, item in enumerate(values):
        if not isinstance(item, dict) or item.get("ordinal") != ordinal:
            raise CloudError("plan operation order is invalid")
        if item.get("plan_id") != plan_id:
            raise CloudError("plan operation id is invalid")
        action = item.get("action")
        if action not in ("put", "mkdir", "quarantine", "conflict"):
            raise CloudError("plan operation action is invalid")
        path = valid_path(item.get("path"))
        if path in seen:
            raise CloudError(f"plan has a duplicate path: {path!r}")
        seen.add(path)
        source_device = item.get("source_device")
        destination_device = item.get("destination_device")
        if source_device not in devices or destination_device not in devices:
            raise CloudError(f"plan operation device is invalid: {path!r}")
        if source_device == destination_device:
            raise CloudError(f"plan operation devices must differ: {path!r}")
        source_kind = item.get("source_kind")
        destination_kind = item.get("destination_kind")
        if source_kind not in (None, "file", "directory"):
            raise CloudError(f"plan source kind is invalid: {path!r}")
        if destination_kind not in (None, "file", "directory"):
            raise CloudError(f"plan destination kind is invalid: {path!r}")
        size = item.get("size")
        if size is not None and (type(size) is not int or size < 0):
            raise CloudError(f"plan operation size is invalid: {path!r}")
        for field in ("source_sha256", "destination_sha256", "baseline_sha256"):
            sha256 = item.get(field)
            if sha256 is not None and not SHA_RE.fullmatch(str(sha256)):
                raise CloudError(f"plan operation hash is invalid: {path!r}")
        if not isinstance(item.get("reason"), str) or not item["reason"]:
            raise CloudError(f"plan operation reason is invalid: {path!r}")

        if action == "put":
            if source_kind != "file" or size is None or item.get("source_sha256") is None:
                raise CloudError(f"put metadata is invalid: {path!r}")
            if destination_kind not in (None, "file"):
                raise CloudError(f"put destination is invalid: {path!r}")
            if (destination_kind == "file") != (item.get("destination_sha256") is not None):
                raise CloudError(f"put destination hash is invalid: {path!r}")
        elif action == "mkdir":
            if source_kind != "directory" or destination_kind is not None:
                raise CloudError(f"mkdir metadata is invalid: {path!r}")
            if size is not None or item.get("source_sha256") is not None:
                raise CloudError(f"mkdir source metadata is invalid: {path!r}")
        elif action == "quarantine":
            if source_kind is not None or destination_kind not in ("file", "directory"):
                raise CloudError(f"quarantine metadata is invalid: {path!r}")
            if size is not None or item.get("source_sha256") is not None:
                raise CloudError(f"quarantine source metadata is invalid: {path!r}")
            if (destination_kind == "file") != (item.get("destination_sha256") is not None):
                raise CloudError(f"quarantine destination hash is invalid: {path!r}")
        counts[action] += 1

    summary = value.get("summary")
    if not isinstance(summary, dict):
        raise CloudError("plan summary is invalid")
    for action in ("put", "mkdir", "quarantine", "conflict"):
        if summary.get(action) != counts[action]:
            raise CloudError(f"plan {action} summary does not match its operations")
    unchanged = summary.get("unchanged")
    if type(unchanged) is not int or unchanged < 0:
        raise CloudError("plan unchanged summary is invalid")
    return value


def write_plan_file(path, value):
    validate_plan(value)
    path = Path(path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = (
        json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n"
    ).encode()
    try:
        with open(path, "xb") as file:
            file.write(encoded)
            file.flush()
            os.fsync(file.fileno())
    except FileExistsError as error:
        raise CloudError(f"plan output already exists: {path}") from error
    return hashlib.sha256(encoded).hexdigest(), len(encoded)


def read_plan_file(path):
    path = Path(path).expanduser()
    try:
        if path.stat().st_size > SNAPSHOT_FILE_LIMIT:
            raise CloudError("plan file exceeds 128 MiB")
        encoded = path.read_bytes()
        value = json.loads(encoded)
    except CloudError:
        raise
    except (OSError, json.JSONDecodeError) as error:
        raise CloudError(f"cannot read plan file: {error}") from error
    validate_plan(value)
    return value, hashlib.sha256(encoded).hexdigest(), len(encoded)


def path_is_within(path, parent):
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def open_directory(path, label):
    raw = Path(path).expanduser()
    try:
        if raw.is_symlink():
            raise CloudError(f"{label} cannot be a symlink: {raw}")
        resolved = raw.resolve(strict=True)
        item = resolved.stat()
    except CloudError:
        raise
    except OSError as error:
        raise CloudError(f"cannot open {label}: {error}") from error
    if not stat.S_ISDIR(item.st_mode):
        raise CloudError(f"{label} is not a directory: {resolved}")
    return resolved, item


def local_path(root, relative):
    return root.joinpath(*PurePosixPath(valid_path(relative)).parts)


def inspect_local_entry(root, relative):
    target = local_path(root, relative)
    current = root
    for part in PurePosixPath(relative).parts[:-1]:
        current /= part
        try:
            item = current.lstat()
        except FileNotFoundError:
            continue
        except OSError as error:
            raise CloudError(f"cannot inspect {current}: {error}") from error
        if stat.S_ISLNK(item.st_mode) or not stat.S_ISDIR(item.st_mode):
            raise CloudError(f"path parent is not a real directory: {current}")
    try:
        item = target.lstat()
    except FileNotFoundError:
        return None
    except OSError as error:
        raise CloudError(f"cannot inspect {target}: {error}") from error
    if stat.S_ISLNK(item.st_mode):
        raise CloudError(f"refusing symlink path: {target}")
    if stat.S_ISDIR(item.st_mode):
        return Entry(relative, "directory", 0, item.st_mtime_ns, None)
    if not stat.S_ISREG(item.st_mode):
        raise CloudError(f"refusing special path: {target}")
    sha256, after = file_digest(target, item)
    return Entry(relative, "file", after.st_size, after.st_mtime_ns, sha256)


def entry_matches(entry, kind, sha256, size=None):
    if kind is None:
        return entry is None
    if entry is None or entry.kind != kind:
        return False
    if kind == "directory":
        return True
    if size is not None and entry.size != size:
        return False
    return entry.sha256 == sha256


def safe_mkdir_parents(root, parent):
    relative = parent.relative_to(root)
    current = root
    for part in relative.parts:
        current /= part
        try:
            item = current.lstat()
        except FileNotFoundError:
            current.mkdir()
            continue
        if stat.S_ISLNK(item.st_mode) or not stat.S_ISDIR(item.st_mode):
            raise CloudError(f"path parent is not a real directory: {current}")


def fsync_directory(path):
    try:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    except OSError:
        pass


def preflight_apply(plan, device, root, staging, quarantine, delete_mode="quarantine"):
    validate_plan(plan)
    valid_name(device, "device")
    if delete_mode not in ("quarantine", "direct"):
        raise CloudError("delete mode is invalid")
    if device not in plan["devices"]:
        raise CloudError(f"device is not part of plan: {device}")
    root, root_stat = open_directory(root, "collection root")
    staging, _ = open_directory(staging, "staging root")
    if delete_mode == "direct":
        if quarantine is not None:
            raise CloudError("direct mode cannot use a quarantine root")
        quarantine = None
        quarantine_stat = None
    else:
        quarantine, quarantine_stat = open_directory(quarantine, "quarantine root")
    expected_root = plan["devices"][device]["root"]
    if str(root) != expected_root:
        raise CloudError(
            f"collection root does not match plan: expected {expected_root}, got {root}"
        )
    if path_is_within(staging, root):
        raise CloudError("staging root must be outside the collection")
    if quarantine is not None:
        if path_is_within(quarantine, root) or path_is_within(root, quarantine):
            raise CloudError("quarantine root must be separate from the collection")
        if root_stat.st_dev != quarantine_stat.st_dev:
            raise CloudError("quarantine root must use the collection filesystem")
    conflicts = plan["summary"]["conflict"]
    if conflicts:
        raise CloudError(f"plan contains {conflicts} conflict(s); resolve and replan")

    local_operations = [
        item for item in plan["operations"] if item["destination_device"] == device
    ]
    planned_directories = {
        item["path"] for item in local_operations if item["action"] == "mkdir"
    }
    for item in local_operations:
        parts = PurePosixPath(item["path"]).parts
        for length in range(1, len(parts)):
            parent = PurePosixPath(*parts[:length]).as_posix()
            parent_entry = inspect_local_entry(root, parent)
            if parent_entry is None:
                if parent not in planned_directories:
                    raise CloudError(f"destination changed since scan: {parent}")
            elif parent_entry.kind != "directory":
                raise CloudError(f"destination changed since scan: {parent}")

    tasks = []
    for item in local_operations:
        action = item["action"]
        path = item["path"]
        current = inspect_local_entry(root, path)
        task = {"operation": item, "status": "ready"}
        if action == "mkdir":
            if current is not None:
                if current.kind != "directory":
                    raise CloudError(f"destination changed since scan: {path}")
                task["status"] = "already"
        elif action == "put":
            if entry_matches(
                current, "file", item["source_sha256"], item["size"]
            ):
                task["status"] = "already"
            elif not entry_matches(
                current, item["destination_kind"], item["destination_sha256"]
            ):
                raise CloudError(f"destination changed since scan: {path}")
            else:
                staged = inspect_local_entry(staging, path)
                if not entry_matches(
                    staged, "file", item["source_sha256"], item["size"]
                ):
                    raise CloudError(f"staged file does not match plan: {path}")
                task["staged"] = local_path(staging, path)
                if current is not None and delete_mode == "quarantine":
                    backup_relative = f"{plan['id']}/replaced/{path}"
                    if inspect_local_entry(quarantine, backup_relative) is not None:
                        raise CloudError(f"replacement backup already exists: {path}")
                    task["backup_relative"] = backup_relative
        elif action == "quarantine":
            if item["destination_kind"] == "directory" and delete_mode != "direct":
                raise CloudError(
                    f"directory quarantine is not supported in phase 2: {path}"
                )
            if delete_mode == "direct":
                if current is None:
                    task["status"] = "already"
                elif not entry_matches(
                    current, item["destination_kind"], item["destination_sha256"]
                ):
                    raise CloudError(f"destination changed since scan: {path}")
            else:
                quarantine_relative = f"{plan['id']}/deleted/{path}"
                quarantined = inspect_local_entry(quarantine, quarantine_relative)
                if entry_matches(
                    current, item["destination_kind"], item["destination_sha256"]
                ):
                    if quarantined is not None:
                        raise CloudError(f"quarantine destination already exists: {path}")
                elif current is None and entry_matches(
                    quarantined, item["destination_kind"], item["destination_sha256"]
                ):
                    task["status"] = "already"
                else:
                    raise CloudError(f"destination changed since scan: {path}")
                task["quarantine_relative"] = quarantine_relative
        else:
            raise CloudError(f"unsupported local action: {action}")
        tasks.append(task)
    return root, staging, quarantine, tasks


def copy_staged_file(staged, temporary, expected_size, expected_sha256, mode):
    before = staged.lstat()
    digest = hashlib.sha256()
    size = 0
    try:
        with open(staged, "rb") as source, open(temporary, "xb") as destination:
            os.fchmod(destination.fileno(), mode)
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                destination.write(chunk)
                digest.update(chunk)
                size += len(chunk)
            destination.flush()
            os.fsync(destination.fileno())
        after = staged.lstat()
    except OSError as error:
        temporary.unlink(missing_ok=True)
        raise CloudError(f"cannot stage {staged}: {error}") from error
    identity_before = (
        before.st_dev, before.st_ino, before.st_size,
        before.st_mtime_ns, before.st_ctime_ns,
    )
    identity_after = (
        after.st_dev, after.st_ino, after.st_size,
        after.st_mtime_ns, after.st_ctime_ns,
    )
    if (
        identity_before != identity_after
        or size != expected_size
        or digest.hexdigest() != expected_sha256
    ):
        temporary.unlink(missing_ok=True)
        raise CloudError(f"staged file changed or failed verification: {staged}")


def execute_apply(plan, root, staging, quarantine, tasks, delete_mode="quarantine", trash=None):
    applied = Counter()
    already = sum(task["status"] == "already" for task in tasks)
    ready = [task for task in tasks if task["status"] == "ready"]
    priority = {"quarantine": 0, "mkdir": 1, "put": 2}
    def order(task):
        item = task["operation"]
        depth = len(PurePosixPath(item["path"]).parts)
        if (
            delete_mode == "direct"
            and item["action"] == "quarantine"
            and item["destination_kind"] == "directory"
        ):
            return priority[item["action"]], 1, -depth, item["path"]
        return priority[item["action"]], 0, depth, item["path"]

    ready.sort(key=order)

    for task in ready:
        item = task["operation"]
        action = item["action"]
        path = item["path"]
        target = local_path(root, path)
        if action == "quarantine":
            current = inspect_local_entry(root, path)
            if delete_mode == "direct":
                if current is None:
                    already += 1
                    continue
                if not entry_matches(
                    current, item["destination_kind"], item["destination_sha256"]
                ):
                    raise CloudError(f"destination changed during apply: {path}")
                if trash is not None:
                    try:
                        trash.retain(target, plan['id'], path, item['destination_sha256'],
                                     'sync-deletion', move=True, kind=current.kind)
                    except OSError as error:
                        if current.kind == 'directory' and error.errno in (errno.ENOTEMPTY, errno.EEXIST):
                            raise DirectoryNotEmpty(path) from error
                        raise
                elif current.kind == "directory":
                    try:
                        target.rmdir()
                    except OSError as error:
                        if error.errno in (errno.ENOTEMPTY, errno.EEXIST):
                            raise DirectoryNotEmpty(path) from error
                        raise
                else:
                    target.unlink()
                fsync_directory(target.parent)
                applied[action] += 1
                continue
            quarantine_relative = task["quarantine_relative"]
            quarantined = inspect_local_entry(quarantine, quarantine_relative)
            if current is None and entry_matches(
                quarantined, item["destination_kind"], item["destination_sha256"]
            ):
                already += 1
                continue
            if not entry_matches(
                current, item["destination_kind"], item["destination_sha256"]
            ) or quarantined is not None:
                raise CloudError(f"destination changed during apply: {path}")
            quarantine_target = local_path(quarantine, quarantine_relative)
            safe_mkdir_parents(quarantine, quarantine_target.parent)
            os.replace(target, quarantine_target)
            fsync_directory(target.parent)
            fsync_directory(quarantine_target.parent)
            applied[action] += 1
        elif action == "mkdir":
            current = inspect_local_entry(root, path)
            if current is not None:
                if current.kind != "directory":
                    raise CloudError(f"destination changed during apply: {path}")
                already += 1
                continue
            safe_mkdir_parents(root, target.parent)
            target.mkdir()
            fsync_directory(target.parent)
            applied[action] += 1
        else:
            current = inspect_local_entry(root, path)
            if entry_matches(current, "file", item["source_sha256"], item["size"]):
                already += 1
                continue
            if not entry_matches(
                current, item["destination_kind"], item["destination_sha256"]
            ):
                raise CloudError(f"destination changed during apply: {path}")
            staged = inspect_local_entry(staging, path)
            if not entry_matches(staged, "file", item["source_sha256"], item["size"]):
                raise CloudError(f"staged file changed during apply: {path}")
            safe_mkdir_parents(root, target.parent)
            temporary = target.parent / f".{plan['id']}-{uuid.uuid4().hex}.part"
            mode = stat.S_IMODE(target.lstat().st_mode) if current is not None else 0o600
            copy_staged_file(
                local_path(staging, path), temporary,
                item["size"], item["source_sha256"], mode,
            )
            current = inspect_local_entry(root, path)
            if not entry_matches(
                current, item["destination_kind"], item["destination_sha256"]
            ):
                temporary.unlink(missing_ok=True)
                raise CloudError(f"destination changed during apply: {path}")
            if current is not None and delete_mode == "direct" and trash is not None:
                # A replaced version stays recoverable, as a directly deleted one does.
                # The copy is verified against the planned hash, so a late edit
                # refuses the replacement and leaves the file in place.
                try:
                    if current.kind != "file":
                        raise CloudError(f"replacement target is not a file: {path}")
                    trash.retain(target, plan["id"], path, item["destination_sha256"],
                                 "sync-replacement")
                    current = inspect_local_entry(root, path)
                    if not entry_matches(
                        current, item["destination_kind"], item["destination_sha256"]
                    ):
                        raise CloudError(f"destination changed during apply: {path}")
                except BaseException:
                    temporary.unlink(missing_ok=True)
                    raise
            backup_target = None
            if current is not None and delete_mode == "quarantine":
                backup_target = local_path(quarantine, task["backup_relative"])
                if inspect_local_entry(quarantine, task["backup_relative"]) is not None:
                    temporary.unlink(missing_ok=True)
                    raise CloudError(f"replacement backup already exists: {path}")
                safe_mkdir_parents(quarantine, backup_target.parent)
                os.replace(target, backup_target)
            try:
                os.replace(temporary, target)
            except OSError:
                if backup_target is not None and not target.exists():
                    os.replace(backup_target, target)
                temporary.unlink(missing_ok=True)
                raise
            fsync_directory(target.parent)
            if backup_target is not None:
                fsync_directory(backup_target.parent)
            applied[action] += 1
    return applied, already


def apply_plan(
    plan, device, root, staging, quarantine, execute=False, confirm=None,
    delete_mode="quarantine", trash=None,
):
    root, staging, quarantine, tasks = preflight_apply(
        plan, device, root, staging, quarantine, delete_mode
    )
    ready = Counter(
        task["operation"]["action"]
        for task in tasks if task["status"] == "ready"
    )
    deletion_key = "delete" if delete_mode == "direct" else "quarantine"
    result = {
        "plan_id": plan["id"],
        "collection": plan["collection"],
        "device": device,
        "execute": execute,
        "delete_mode": delete_mode,
        "trash_enabled": trash is not None,
        "local_operations": len(tasks),
        "ready": {
            "put": ready["put"],
            "mkdir": ready["mkdir"],
            deletion_key: ready["quarantine"],
        },
        "already_applied": sum(task["status"] == "already" for task in tasks),
    }
    if not execute:
        return result
    if confirm != plan["id"]:
        raise CloudError("--confirm must exactly match the plan id")
    applied, already = execute_apply(
        plan, root, staging, quarantine, tasks, delete_mode, trash
    )
    result["applied"] = {
        "put": applied["put"],
        "mkdir": applied["mkdir"],
        deletion_key: applied["quarantine"],
    }
    result["already_applied"] = already
    return result


def operation(action, path, source_device, destination_device, source, destination, baseline, reason):
    return {
        "action": action,
        "path": path,
        "source_device": source_device,
        "destination_device": destination_device,
        "source_kind": source.kind if source else None,
        "destination_kind": destination.kind if destination else None,
        "size": source.size if source and source.kind == "file" else None,
        "source_sha256": hash_for(source),
        "destination_sha256": hash_for(destination),
        "baseline_sha256": hash_for(baseline),
        "reason": reason,
    }


def propagate(path, source_device, destination_device, source, destination, baseline):
    if source is None:
        return operation(
            "quarantine", path, source_device, destination_device,
            source, destination, baseline, "deleted on source; destination matches baseline",
        )
    if destination is not None and source.kind != destination.kind:
        return operation(
            "conflict", path, source_device, destination_device,
            source, destination, baseline, "file and directory types differ",
        )
    action = "mkdir" if source.kind == "directory" else "put"
    reason = "new path" if destination is None else "source changed; destination matches baseline"
    return operation(
        action, path, source_device, destination_device,
        source, destination, baseline, reason,
    )


def build_plan(state, collection, baseline_id, left_id, right_id):
    valid_name(collection, "collection")
    baseline_info = state.snapshot(baseline_id)
    left_info = state.snapshot(left_id)
    right_info = state.snapshot(right_id)
    for info in (baseline_info, left_info, right_info):
        if info["collection"] != collection:
            raise CloudError("all snapshots must belong to the requested collection")
    if left_info["device"] == right_info["device"]:
        raise CloudError("left and right snapshots must belong to different devices")

    baseline_entries = state.entries(baseline_id)
    left_entries = state.entries(left_id)
    right_entries = state.entries(right_id)
    paths = sorted(set(baseline_entries) | set(left_entries) | set(right_entries))
    operations = []
    unchanged = 0

    for path in paths:
        baseline = baseline_entries.get(path)
        left = left_entries.get(path)
        right = right_entries.get(path)
        if same_entry(left, right):
            unchanged += 1
            continue
        left_changed = not same_entry(left, baseline)
        right_changed = not same_entry(right, baseline)
        if left_changed and not right_changed:
            operations.append(propagate(
                path, left_info["device"], right_info["device"], left, right, baseline
            ))
        elif right_changed and not left_changed:
            operations.append(propagate(
                path, right_info["device"], left_info["device"], right, left, baseline
            ))
        else:
            operations.append(operation(
                "conflict", path, left_info["device"], right_info["device"],
                left, right, baseline, "both devices changed from the baseline",
            ))

    plan_id = state.save_plan(
        collection, baseline_id, left_id, right_id, unchanged, operations
    )
    return state.plan(plan_id, limit=0)


def snapshot_summary(snapshot_id, device, collection, result):
    return {
        "snapshot_id": snapshot_id,
        "device": device,
        "collection": collection,
        "root": result.root,
        "files": result.files,
        "directories": result.directories,
        "bytes": result.bytes,
        "ignored_symlinks": result.ignored_symlinks,
        "ignored_specials": result.ignored_specials,
        "ignored_mounts": result.ignored_mounts,
    }


def main():
    parser = argparse.ArgumentParser(
        description="scan collections, create plans, and apply verified local operations"
    )
    parser.add_argument("--state", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("init", help="create or verify the state database")

    scan = commands.add_parser("scan", help="hash a collection without changing it")
    scan.add_argument("device")
    scan.add_argument("collection")
    scan.add_argument("root", type=Path)

    snapshots = commands.add_parser("snapshots", help="list saved snapshots")
    snapshots.add_argument("--collection")

    export = commands.add_parser(
        "export-snapshot", help="write an immutable snapshot exchange file"
    )
    export.add_argument("snapshot", type=int)
    export.add_argument("output", type=Path)

    imported = commands.add_parser(
        "import-snapshot", help="validate and save a snapshot exchange file"
    )
    imported.add_argument("input", type=Path)

    plan = commands.add_parser("plan", help="save a three-way plan without applying it")
    plan.add_argument("collection")
    plan.add_argument("baseline", type=int)
    plan.add_argument("left", type=int)
    plan.add_argument("right", type=int)

    show = commands.add_parser("show-plan", help="show operations from a saved plan")
    show.add_argument("plan_id")
    show.add_argument("--limit", type=int, default=100)

    export_plan = commands.add_parser(
        "export-plan", help="write an immutable portable plan file"
    )
    export_plan.add_argument("plan_id")
    export_plan.add_argument("output", type=Path)

    apply = commands.add_parser(
        "apply-plan", help="verify or execute one device's local plan operations"
    )
    apply.add_argument("input", type=Path)
    apply.add_argument("device")
    apply.add_argument("root", type=Path)
    apply.add_argument("staging", type=Path)
    apply.add_argument("quarantine", type=Path)
    apply.add_argument("--execute", action="store_true")
    apply.add_argument("--confirm")

    args = parser.parse_args()
    state = None
    try:
        state = State(args.state)
        if args.command == "init":
            result = {"state": str(state.path), "schema_version": 1}
        elif args.command == "scan":
            valid_name(args.device, "device")
            valid_name(args.collection, "collection")
            scanned = scan_tree(args.root)
            snapshot_id = state.save_snapshot(args.device, args.collection, scanned)
            result = snapshot_summary(snapshot_id, args.device, args.collection, scanned)
        elif args.command == "snapshots":
            result = {"snapshots": state.snapshots(args.collection)}
        elif args.command == "export-snapshot":
            value = state.export_snapshot(args.snapshot)
            sha256, size = write_snapshot_file(args.output, value)
            result = {
                "snapshot_id": args.snapshot,
                "output": str(args.output.expanduser()),
                "size": size,
                "sha256": sha256,
            }
        elif args.command == "import-snapshot":
            value, sha256, size = read_snapshot_file(args.input)
            snapshot_id = state.import_snapshot(value)
            result = {
                "snapshot_id": snapshot_id,
                "device": value["device"],
                "collection": value["collection"],
                "size": size,
                "sha256": sha256,
            }
        elif args.command == "plan":
            result = build_plan(
                state, args.collection, args.baseline, args.left, args.right
            )
        elif args.command == "show-plan":
            if args.limit < 0:
                raise CloudError("limit cannot be negative")
            result = state.plan(args.plan_id, args.limit)
        elif args.command == "export-plan":
            value = state.export_plan(args.plan_id)
            sha256, size = write_plan_file(args.output, value)
            result = {
                "plan_id": args.plan_id,
                "output": str(args.output.expanduser()),
                "size": size,
                "sha256": sha256,
            }
        else:
            value, sha256, size = read_plan_file(args.input)
            result = apply_plan(
                value, args.device, args.root, args.staging, args.quarantine,
                execute=args.execute, confirm=args.confirm,
            )
            result["plan_file_sha256"] = sha256
            result["plan_file_size"] = size
        print(json.dumps(result, indent=2, sort_keys=True))
    except (CloudError, OSError, sqlite3.Error) as error:
        print(f"error: {error}", file=os.sys.stderr)
        raise SystemExit(1)
    finally:
        if state is not None:
            state.close()


if __name__ == "__main__":
    main()
