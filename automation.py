#!/usr/bin/env python3
"""VPS coordinator for the constrained foreground device agents."""

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
import shutil
import sqlite3
import time
import uuid
from collections import Counter
from pathlib import Path

from cloud import (
    CloudError,
    State,
    build_plan,
    is_excluded_path,
    is_git_path,
    validate_plan,
    validate_snapshot,
    valid_name,
    valid_path,
)
from queue_worker import Queue, QueueError, digest, safe_path


class AutomationError(Exception):
    pass


class DirectoryRecovery(AutomationError):
    def __init__(self, path, children):
        self.path, self.children = path, children
        super().__init__('Directory contents changed; reconciling children first')


class PathsChanged(AutomationError):
    def __init__(self, paths):
        self.paths = sorted(set(paths))
        super().__init__('Files are still changing; retrying these paths')


def unstable_paths(result, requested):
    if not isinstance(result, dict):
        raise AutomationError('agent path inspection structure is invalid')
    paths = result.get('unstable_paths', [])
    if (not isinstance(paths, list) or any(not isinstance(path, str) for path in paths)
            or not set(paths).issubset(requested)):
        raise AutomationError('agent returned invalid changing paths')
    return paths


MAX_BATCH_BYTES = 600_000_000
MAX_BATCH_FILES = 200
# Approval covers a fixed snapshot. Device inspections and recovery transfers
# still run in small chunks, independently of the number of paths reviewed.
MAX_REVIEW_PATHS = 10_000
MAX_DELETE_ENTRIES = 100
MAX_DELETE_PERCENT = 10
DELETE_APPROVAL_TTL = 86400
# Workers before v33 build the peer recovery copy as '.<name>.<32 hex>.tmp'.
# Longer names exceed the 255-byte filesystem limit on those workers.
MAX_ARCHIVE_NAME_BYTES = 255 - 38
RUN_RETENTION = 10
AUDIT_RETENTION = 2


def prune_directories(directory, keep):
    paths = sorted(
        (path for path in directory.iterdir() if path.is_dir() and not path.is_symlink()),
        key=lambda path: (path.stat().st_mtime_ns, path.name),
        reverse=True,
    )
    for path in paths[keep:]:
        shutil.rmtree(path)


def prune_files(directory, keep):
    if not directory.is_dir():
        return
    paths = sorted(
        (path for path in directory.iterdir() if path.is_file() and not path.is_symlink()),
        key=lambda path: (path.stat().st_mtime_ns, path.name),
        reverse=True,
    )
    for path in paths[keep:]:
        path.unlink(missing_ok=True)


def bounded_plan(plan, max_bytes=MAX_BATCH_BYTES, max_files=MAX_BATCH_FILES, staged=()):
    oversized = [
        item for item in plan["operations"]
        if item["action"] == "put" and item["path"] not in staged and item["size"] > max_bytes
    ]
    if oversized:
        return None, {
            "reason": "file exceeds the safe VPS batch size",
            "paths": [item["path"] for item in oversized[:20]],
            "files": len(oversized),
            "bytes": sum(item["size"] for item in oversized),
        }

    selected = []
    selected_bytes = 0
    selected_files = 0
    for item in plan["operations"]:
        if item["action"] == "put":
            size = 0 if item["path"] in staged else item["size"]
            if selected_files >= max_files or selected_bytes + size > max_bytes:
                continue
            selected_files += 1
            selected_bytes += size
        selected.append(item)
    if len(selected) == len(plan["operations"]):
        return plan, None

    plan_id = uuid.uuid4().hex
    operations = []
    for ordinal, item in enumerate(selected):
        copied = dict(item)
        copied["plan_id"] = plan_id
        copied["ordinal"] = ordinal
        operations.append(copied)
    counts = Counter(item["action"] for item in operations)
    value = dict(plan)
    value["id"] = plan_id
    value["operations"] = operations
    value["summary"] = {
        "put": counts["put"],
        "mkdir": counts["mkdir"],
        "quarantine": counts["quarantine"],
        "conflict": counts["conflict"],
        "unchanged": plan["summary"]["unchanged"],
    }
    validate_plan(value)
    selected_paths = {item["path"] for item in selected}
    deferred = [
        item for item in plan["operations"] if item["path"] not in selected_paths
    ]
    return value, {
        "operations": len(deferred),
        "files": sum(item["action"] == "put" for item in deferred),
        "bytes": sum(
            item["size"] for item in deferred if item["action"] == "put"
        ),
    }


def plan_paths_equal(plan, snapshots):
    entries = {
        device: {item["path"]: item for item in snapshot["entries"]}
        for device, snapshot in snapshots.items()
    }
    for operation in plan["operations"]:
        path = operation["path"]
        left = entries["laptop"].get(path)
        right = entries["phone"].get(path)
        if left is None or right is None:
            if left is right:
                continue
            return False
        if (
            left["kind"], left["size"], left["sha256"]
        ) != (
            right["kind"], right["size"], right["sha256"]
        ):
            return False
    return True


def advance_baseline(baseline, snapshots, paths):
    validate_snapshot(baseline)
    current = {
        item["path"]: item for item in snapshots["laptop"]["entries"]
    }
    entries = {item["path"]: item for item in baseline["entries"]}
    for path in paths:
        if path in current:
            entries[path] = current[path]
        else:
            entries.pop(path, None)
    kept = [entries[path] for path in sorted(entries)]
    value = dict(baseline)
    value["entries"] = kept
    value["summary"] = dict(baseline["summary"])
    value["summary"].update({
        "files": sum(item["kind"] == "file" for item in kept),
        "directories": sum(item["kind"] == "directory" for item in kept),
        "bytes": sum(item["size"] for item in kept if item["kind"] == "file"),
    })
    validate_snapshot(value)
    return value


def _same_state(left, right):
    if left is None or right is None:
        return left is right
    if left["kind"] != right["kind"]:
        return False
    return left["kind"] == "directory" or (left["size"], left["sha256"]) == (right["size"], right["sha256"])


def _delivered(operation, entry):
    """True when entry is exactly the state this operation put on its destination."""
    if operation["action"] == "quarantine":
        return entry is None
    if entry is None or entry["kind"] != operation["source_kind"]:
        return False
    if entry["kind"] == "directory":
        return True
    return (entry["size"], entry["sha256"]) == (operation["size"], operation["source_sha256"])


def settle_baseline(baseline, plan, before, after, paths):
    """Agreed state per path after a verified apply whose final check still differs.

    Without this, a file delivered by the plan and then changed again on its
    source looked changed on both devices and became a false conflict.

    - Both devices hold the same state now: that state.
    - This plan delivered the path and the destination still holds exactly the
      delivered state: the delivered state. A later source change then syncs
      one way, as an ordinary update.
    - Both devices held the same state at the plan's scan: that state.
    - Otherwise the old baseline stays, so an edit on the destination after
      delivery is still protected as a conflict.
    """
    validate_snapshot(baseline)
    def table(snapshot):
        return {item["path"]: item for item in snapshot["entries"]}
    agreed = table(baseline)
    pre = {device: table(before[device]) for device in ("laptop", "phone")}
    post = {device: table(after[device]) for device in ("laptop", "phone")}
    operations = {item["path"]: item for item in plan["operations"]}
    for path in paths:
        laptop, phone = post["laptop"].get(path), post["phone"].get(path)
        operation = operations.get(path)
        if _same_state(laptop, phone):
            state, known = laptop, True
        elif operation is not None and operation["action"] in ("put", "mkdir", "quarantine"):
            destination = post[operation["destination_device"]].get(path)
            state, known = destination, _delivered(operation, destination)
        elif operation is None and _same_state(pre["laptop"].get(path), pre["phone"].get(path)):
            state, known = pre["laptop"].get(path), True
        else:
            known = False
        if not known:
            continue
        if state is None:
            agreed.pop(path, None)
        else:
            agreed[path] = state
    kept = [agreed[path] for path in sorted(agreed)]
    value = dict(baseline)
    value["entries"] = kept
    value["summary"] = dict(baseline["summary"])
    value["summary"].update({
        "files": sum(item["kind"] == "file" for item in kept),
        "directories": sum(item["kind"] == "directory" for item in kept),
        "bytes": sum(item["size"] for item in kept if item["kind"] == "file"),
    })
    validate_snapshot(value)
    return value


def atomic_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with open(temporary, "x", encoding="utf-8") as file:
        json.dump(value, file, sort_keys=True, separators=(",", ":"))
        file.write("\n")
        file.flush()
        os.fsync(file.fileno())
    os.chmod(temporary, 0o600)
    os.replace(temporary, path)


def value_digest(value):
    encoded = json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
    ).encode()
    return hashlib.sha256(encoded).hexdigest()


def snapshot_identity(snapshot):
    validate_snapshot(snapshot)
    return value_digest({
        "root": snapshot["root"],
        "entries": [
            {
                "path": item["path"],
                "kind": item["kind"],
                "size": item["size"],
                "sha256": item["sha256"],
            }
            for item in snapshot["entries"]
        ],
    })


def deletion_guard(plan, baseline, max_entries, max_percent):
    validate_plan(plan)
    validate_snapshot(baseline)
    deleted = [
        item for item in plan["operations"] if item["action"] == "quarantine"
    ]
    baseline_entries = len(baseline["entries"])
    over_count = len(deleted) > max_entries
    over_percent = bool(
        baseline_entries
        and len(deleted) * 100 > baseline_entries * max_percent
    )
    return {
        "delete_entries": len(deleted),
        "baseline_entries": baseline_entries,
        "percent": (
            round(len(deleted) * 100 / baseline_entries, 4)
            if baseline_entries else 0
        ),
        "max_entries": max_entries,
        "max_percent": max_percent,
        "blocked": over_count or over_percent,
    }


def snapshots_equal(left, right):
    validate_snapshot(left)
    validate_snapshot(right)

    def entries(value):
        return [
            (item["path"], item["kind"], item["size"], item["sha256"])
            for item in value["entries"]
        ]

    return left["collection"] == right["collection"] and entries(left) == entries(right)


def snapshot_from_inspection(baseline, device, result, requested):
    """Overlay exact inspected paths on a baseline without walking the collection."""
    validate_snapshot(baseline)
    changing = unstable_paths(result, requested)
    if changing:
        raise PathsChanged(changing)
    result = {key: value for key, value in result.items() if key != 'unstable_paths'}
    required = {"root", "paths", "entries", "policy", "hashing"}
    if not isinstance(result, dict) or set(result) != required:
        raise AutomationError("agent path inspection structure is invalid")
    if not isinstance(result["root"], str) or not result["root"]:
        raise AutomationError("agent path inspection root is invalid")
    returned = result["paths"]
    if not isinstance(returned, list) or returned != sorted(requested):
        raise AutomationError("agent inspected an unexpected path set")
    values = result["entries"]
    if not isinstance(values, list):
        raise AutomationError("agent path inspection entries are invalid")
    entries = {item["path"]: item for item in baseline["entries"]}
    for path in requested:
        entries.pop(path, None)
    seen = set()
    for item in values:
        if not isinstance(item, dict) or set(item) != {
            "path", "kind", "size", "mtime_ns", "sha256"
        }:
            raise AutomationError("agent path inspection entry is invalid")
        path = valid_path(item["path"])
        if path not in requested or path in seen:
            raise AutomationError("agent returned an unexpected inspected entry")
        seen.add(path)
        entries[path] = item
    kept = [entries[path] for path in sorted(entries)]
    value = dict(baseline)
    value.update({
        "device": device,
        "root": result["root"],
        "entries": kept,
        "summary": dict(baseline["summary"]),
    })
    value["summary"].update({
        "files": sum(item["kind"] == "file" for item in kept),
        "directories": sum(item["kind"] == "directory" for item in kept),
        "bytes": sum(item["size"] for item in kept if item["kind"] == "file"),
    })
    validate_snapshot(value)
    return value


def validate_policy(value, collection):
    if not isinstance(value, dict) or set(value) != {
        "version", "collection", "exclude", "sha256"
    }:
        raise AutomationError("scan policy structure is invalid")
    if value["version"] != 1 or value["collection"] != collection:
        raise AutomationError("scan policy identity is invalid")
    excludes = value["exclude"]
    if not isinstance(excludes, list) or not all(isinstance(item, str) for item in excludes):
        raise AutomationError("scan policy exclusions are invalid")
    unsigned = {
        "version": value["version"],
        "collection": value["collection"],
        "exclude": excludes,
    }
    encoded = json.dumps(unsigned, sort_keys=True, separators=(",", ":")).encode()
    if hashlib.sha256(encoded).hexdigest() != value["sha256"]:
        raise AutomationError("scan policy hash is invalid")
    return value


def migrate_baseline_policy(baseline, old_policy, new_policy):
    validate_snapshot(baseline)
    old_policy = validate_policy(old_policy, baseline["collection"])
    new_policy = validate_policy(new_policy, baseline["collection"])
    if not set(old_policy["exclude"]).issubset(new_policy["exclude"]):
        raise AutomationError("scan policy changed beyond adding exclusions")
    kept = [
        item for item in baseline["entries"]
        if not is_excluded_path(item["path"], new_policy["exclude"])
    ]
    migrated = dict(baseline)
    migrated["entries"] = kept
    migrated["summary"] = dict(baseline["summary"])
    migrated["summary"].update({
        "files": sum(item["kind"] == "file" for item in kept),
        "directories": sum(item["kind"] == "directory" for item in kept),
        "bytes": sum(
            item["size"] for item in kept if item["kind"] == "file"
        ),
    })
    validate_snapshot(migrated)
    return migrated, len(baseline["entries"]) - len(kept)


def without_git(snapshot):
    """The snapshot without Git metadata; the same object when it has none.

    Always applied to the baseline and to both devices alike, so an ignored
    path is unknown everywhere and can never look deleted on one side.
    """
    kept = [item for item in snapshot["entries"] if not is_git_path(item["path"])]
    if len(kept) == len(snapshot["entries"]):
        return snapshot
    value = {**snapshot, "entries": kept, "summary": {
        **snapshot["summary"],
        "files": sum(item["kind"] == "file" for item in kept),
        "directories": sum(item["kind"] == "directory" for item in kept),
        "bytes": sum(item["size"] for item in kept if item["kind"] == "file"),
    }}
    validate_snapshot(value)
    return value


class LocalTransport:
    """Use the existing queue directly from the VPS, without another SSH key."""

    def __init__(self, queue):
        self.queue = queue
        self.queue.init()

    def send(self, source, destination, file, relative):
        file = Path(file).resolve(strict=True)
        if not file.is_file() or file.is_symlink():
            raise AutomationError(f"source is not a regular file: {file}")
        transfer_id = uuid.uuid4().hex
        manifest = {
            "version": 1,
            "id": transfer_id,
            "source": source,
            "destination": destination,
            "path": safe_path(relative),
            "size": file.stat().st_size,
            "sha256": digest(file),
        }
        blob = self.queue.incoming / f"{transfer_id}.blob"
        temporary = blob.with_suffix(".blob.part")
        with open(file, "rb") as source_file, open(temporary, "xb") as destination_file:
            shutil.copyfileobj(source_file, destination_file, 1024 * 1024)
            destination_file.flush()
            os.fsync(destination_file.fileno())
        os.chmod(temporary, 0o640)
        os.replace(temporary, blob)
        self.queue.atomic_json(
            self.queue.incoming / f"{transfer_id}.manifest.json", manifest
        )
        errors = self.queue.process()
        if errors:
            raise AutomationError("queue rejected transfer: " + "; ".join(errors))
        return manifest

    def manifests(self, destination, *, path=None, prefix=None):
        """Ready transfers, oldest first, optionally for one path or path prefix.

        Late answers to timed-out jobs stay ready indefinitely, so pollers must
        name what they want instead of loading the whole backlog.
        """
        errors = self.queue.process_if_changed()
        if errors:
            raise AutomationError("queue processing failed: " + "; ".join(errors))
        db = self.queue.connect()
        # Without INDEXED BY, SQLite walks every ready row to avoid a tiny sort.
        source, condition, values = "transfers", "", (destination,)
        if path is not None:
            source += " INDEXED BY transfers_ready_by_path"
            condition, values = " AND path=?", (destination, path)
        elif prefix is not None:
            source += " INDEXED BY transfers_ready_by_path"
            condition = " AND path>=? AND path<?"
            values = (destination, prefix, prefix[:-1] + chr(ord(prefix[-1]) + 1))
        try:
            rows = db.execute(
                f"SELECT * FROM {source} WHERE state='ready' AND destination=?{condition}"
                " ORDER BY created_at,id",
                values,
            ).fetchall()
        finally:
            db.close()
        return [self.queue.manifest_from_row(row) for row in rows]

    def receive(self, manifest, destination, *, acknowledge=True):
        destination = Path(destination)
        source = self.queue.outgoing / manifest["destination"] / f"{manifest['id']}.blob"
        if not source.is_file() or source.is_symlink():
            raise AutomationError("queued result blob is missing")
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_name(f".{destination.name}.{manifest['id']}.part")
        with open(source, "rb") as source_file, open(temporary, "xb") as destination_file:
            shutil.copyfileobj(source_file, destination_file, 1024 * 1024)
            destination_file.flush()
            os.fsync(destination_file.fileno())
        if temporary.stat().st_size != manifest["size"] or digest(temporary) != manifest["sha256"]:
            temporary.unlink(missing_ok=True)
            raise AutomationError("queued result failed verification")
        os.replace(temporary, destination)
        if acknowledge:
            self.acknowledge(manifest)
        return destination

    def acknowledge(self, manifest):
        ack = {
            "version": 1,
            "id": manifest["id"],
            "destination": manifest["destination"],
            "sha256": manifest["sha256"],
        }
        self.queue.atomic_json(
            self.queue.incoming / f"{manifest['id']}.ack.json", ack
        )
        errors = self.queue.process()
        if errors:
            raise AutomationError("queue rejected acknowledgement: " + "; ".join(errors))


class Coordinator:
    def __init__(
        self, transport, work, collection, timeout=600,
        max_batch_bytes=MAX_BATCH_BYTES, max_batch_files=MAX_BATCH_FILES,
        max_delete_entries=MAX_DELETE_ENTRIES,
        max_delete_percent=MAX_DELETE_PERCENT,
        approval_ttl=DELETE_APPROVAL_TTL,
        initialize=True,
    ):
        self.transport = transport
        self.work = Path(work).resolve()
        if initialize:
            self.work.mkdir(parents=True, exist_ok=True)
            os.chmod(self.work, 0o700)
        self.collection = valid_name(collection, "collection")
        self.timeout = timeout
        if max_batch_bytes < 1 or max_batch_files < 1:
            raise AutomationError("batch limits must be positive")
        if max_delete_entries < 1 or not 1 <= max_delete_percent <= 100:
            raise AutomationError("deletion limits are invalid")
        if approval_ttl < 1:
            raise AutomationError("approval lifetime must be positive")
        self.max_batch_bytes = max_batch_bytes
        self.max_batch_files = max_batch_files
        self.max_delete_entries = max_delete_entries
        self.max_delete_percent = max_delete_percent
        self.approval_ttl = approval_ttl
        self.collection_work = self.work / "collections" / collection
        self.jobs = self.collection_work / "jobs"
        self.results = self.collection_work / "results"
        self.runs = self.collection_work / "runs"
        self.audits = self.collection_work / "audits"
        self.pending_delete = self.collection_work / "pending-delete"
        if initialize:
            for directory in (self.jobs, self.results, self.runs, self.audits):
                directory.mkdir(parents=True, exist_ok=True)
            self.prune_history()

    @contextmanager
    def guard(self, blocking=False):
        with open(self.collection_work / '.operation.lock', 'a+') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
            except BlockingIOError:
                raise AutomationError('This collection is finishing another operation. Try again shortly.')
            yield

    @property
    def pending_plan_path(self):
        return self.pending_delete / "plan.json"

    @property
    def pending_context_path(self):
        return self.pending_delete / "context.json"

    @property
    def approval_path(self):
        return self.pending_delete / "approval.json"

    def clear_pending_deletion(self):
        if self.pending_delete.is_dir() and not self.pending_delete.is_symlink():
            shutil.rmtree(self.pending_delete)

    def save_pending_deletion(
        self, plan, baseline, snapshots, policy_value, guard, run_id, deferred, requested_paths=None,
    ):
        self.clear_pending_deletion()
        self.pending_delete.mkdir(mode=0o700)
        atomic_json(self.pending_plan_path, plan)
        context = {
            "version": 1,
            "collection": self.collection,
            "plan_id": plan["id"],
            "plan_sha256": value_digest(plan),
            "baseline_sha256": snapshot_identity(baseline),
            "created_at": int(time.time()),
            "run_id": run_id,
            "guard": guard,
            "deferred": deferred,
            "requested_paths": requested_paths,
            "policy": policy_value,
            "snapshots": {
                device: snapshot_identity(snapshot)
                for device, snapshot in snapshots.items()
            },
        }
        atomic_json(self.pending_context_path, context)
        return context

    def load_pending_deletion(self):
        if not self.pending_delete.exists():
            return None
        if self.pending_delete.is_symlink() or not self.pending_delete.is_dir():
            raise AutomationError("pending deletion state is invalid")
        try:
            plan = json.loads(self.pending_plan_path.read_bytes())
            context = json.loads(self.pending_context_path.read_bytes())
        except (OSError, json.JSONDecodeError) as error:
            raise AutomationError(f"cannot read pending deletion: {error}") from error
        validate_plan(plan)
        required = {
            "version", "collection", "plan_id", "plan_sha256",
            "baseline_sha256", "created_at", "run_id", "guard", "deferred",
            "policy", "snapshots",
        }
        if (
            not isinstance(context, dict)
            or set(context) not in (required, required | {"requested_paths"})
            or (context.get("requested_paths") is not None and (
                not isinstance(context["requested_paths"], list)
                or not 1 <= len(context["requested_paths"]) <= MAX_REVIEW_PATHS
                or any(not isinstance(path, str) or valid_path(path) != path
                       for path in context["requested_paths"])
            ))
            or context["version"] != 1
            or context["collection"] != self.collection
            or context["plan_id"] != plan["id"]
            or context["plan_sha256"] != value_digest(plan)
            or set(context["snapshots"]) != {"laptop", "phone"}
        ):
            raise AutomationError("pending deletion state is invalid")
        return {"plan": plan, "context": context}

    @staticmethod
    def names_git(pending):
        """Whether a held plan from an older release covers Git metadata."""
        paths = [item["path"] for item in pending["plan"]["operations"]]
        return any(map(is_git_path, paths + (pending["context"].get("requested_paths") or [])))

    def drop_git_review(self):
        """Discard a held plan from a release that still tracked Git metadata.

        The plan is bound to a baseline that listed those paths. Its paths stay
        queued, so the remaining deletions come back as a fresh review.
        """
        if not self.pending_delete.exists():
            return
        with self.guard(blocking=True):
            pending = self.load_pending_deletion()
            baseline = json.loads(self.baseline_path.read_bytes())
            if pending is not None and (self.names_git(pending) or without_git(baseline) is not baseline):
                self.clear_pending_deletion()

    def approval_state(self, pending, now=None):
        now = int(time.time()) if now is None else now
        if not self.approval_path.exists():
            return "missing", None
        try:
            approval = json.loads(self.approval_path.read_bytes())
        except (OSError, json.JSONDecodeError) as error:
            raise AutomationError(f"cannot read deletion approval: {error}") from error
        required = {
            "version", "collection", "plan_id", "plan_sha256",
            "approved_at", "expires_at",
        }
        context = pending["context"]
        if (
            not isinstance(approval, dict)
            or set(approval) - {"require_local_trash"} != required
            or ("require_local_trash" in approval and approval["require_local_trash"] is not True)
            or approval["version"] != 1
            or approval["collection"] != self.collection
            or approval["plan_id"] != context["plan_id"]
            or approval["plan_sha256"] != context["plan_sha256"]
            or type(approval["approved_at"]) is not int
            or type(approval["expires_at"]) is not int
            or approval["expires_at"] - approval["approved_at"] != self.approval_ttl
        ):
            raise AutomationError("deletion approval is invalid")
        return ("expired" if now >= approval["expires_at"] else "valid"), approval

    def pending_deletions(self, now=None):
        pending = self.load_pending_deletion()
        if pending is None:
            return {"collection": self.collection, "status": "none"}
        state, approval = self.approval_state(pending, now)
        plan = pending["plan"]
        context = pending["context"]
        return {
            "collection": self.collection,
            "status": "approval-required" if state == "missing" else f"approval-{state}",
            "plan_id": plan["id"],
            "plan_sha256": context["plan_sha256"],
            "created_at": context["created_at"],
            "approval": approval,
            "guard": context["guard"],
            "deletions": [
                {
                    "path": item["path"],
                    "kind": item["destination_kind"],
                    "destination_device": item["destination_device"],
                    "sha256": item["destination_sha256"],
                }
                for item in plan["operations"]
                if item["action"] == "quarantine"
            ],
        }

    def approve_deletions(self, plan_id, confirm, now=None, expected_hash=None):
        with self.guard():
            return self._approve_deletions(plan_id, confirm, now, expected_hash)

    def _approve_deletions(self, plan_id, confirm, now=None, expected_hash=None):
        pending = self.load_pending_deletion()
        if pending is None:
            raise AutomationError("there is no pending deletion plan")
        context = pending["context"]
        if expected_hash is not None and expected_hash != context['plan_sha256']:
            raise AutomationError('Deletion plan changed. Review the current plan before approving it.')
        if plan_id != context["plan_id"] or confirm != plan_id:
            raise AutomationError("--confirm must exactly match the pending plan id")
        now = int(time.time()) if now is None else now
        existing_state, existing = self.approval_state(pending, now)
        if existing_state == 'valid':
            if expected_hash is not None and not existing.get('require_local_trash'):
                atomic_json(self.approval_path, {**existing, 'require_local_trash': True})
            return {'collection': self.collection, 'status': 'approved',
                    'plan_id': plan_id, 'plan_sha256': context['plan_sha256'],
                    'approved_at': existing['approved_at'], 'expires_at': existing['expires_at'],
                    'guard': context['guard']}
        approval = {
            "version": 1,
            "collection": self.collection,
            "plan_id": plan_id,
            "plan_sha256": context["plan_sha256"],
            "approved_at": now,
            "expires_at": now + self.approval_ttl,
        }
        if expected_hash is not None:
            approval["require_local_trash"] = True
        atomic_json(self.approval_path, approval)
        return {
            "collection": self.collection,
            "status": "approved",
            "plan_id": plan_id,
            "plan_sha256": context["plan_sha256"],
            "approved_at": approval["approved_at"],
            "expires_at": approval["expires_at"],
            "guard": context["guard"],
        }

    def prune_history(self):
        prune_files(self.jobs, 50)
        for directory in self.results.iterdir():
            if directory.is_dir() and not directory.is_symlink():
                prune_files(directory, 2)
        for run in self.runs.iterdir():
            if run.is_dir() and not run.is_symlink() and (run / "report.json").is_file():
                (run / "state.sqlite").unlink(missing_ok=True)
        prune_directories(self.runs, RUN_RETENTION)
        prune_directories(self.audits, AUDIT_RETENTION)

    def make_job(self, device, action, payload, lifetime=None):
        if device not in ("laptop", "phone"):
            raise AutomationError("device must be laptop or phone")
        stage_limit = 60 if action == 'ping' else 180 if action == 'inspect-paths' else 900
        lifetime = min(self.timeout, stage_limit) if lifetime is None else lifetime
        if lifetime < 1 or lifetime > 21600:
            raise AutomationError("job lifetime is invalid")
        now = int(time.time())
        return {
            "version": 1,
            "id": uuid.uuid4().hex,
            "device": device,
            "collection": self.collection,
            "action": action,
            "created_at": now,
            "expires_at": now + lifetime,
            "payload": payload,
        }

    def submit(self, device, action, payload, lifetime=None):
        job = self.make_job(device, action, payload, lifetime)
        path = self.jobs / f"{job['id']}.json"
        atomic_json(path, job)
        self.transport.send(
            "coordinator", f"agent-{device}", path, f"jobs/{job['id']}.json"
        )
        return job

    def wait(self, job, timeout=None):
        timeout = self.timeout if timeout is None else timeout
        timeout = min(timeout, max(0, job["expires_at"] - time.time() + 1))
        deadline = time.monotonic() + timeout
        expected = f"results/{job['id']}.json"
        while time.monotonic() < deadline:
            for manifest in self.transport.manifests("coordinator", path=expected):
                if manifest["path"] != expected:
                    continue
                path = self.results / job["device"] / f"{job['id']}.json"
                self.transport.receive(manifest, path)
                try:
                    value = json.loads(path.read_bytes())
                except (OSError, json.JSONDecodeError) as error:
                    raise AutomationError(f"invalid agent result: {error}") from error
                required = {"version", "job_id", "device", "action", "ok"}
                if not isinstance(value, dict) or not required.issubset(value):
                    raise AutomationError("agent result structure is invalid")
                if (
                    value["version"] != 1
                    or value["job_id"] != job["id"]
                    or value["device"] != job["device"]
                    or value["action"] != job["action"]
                    or type(value["ok"]) is not bool
                ):
                    raise AutomationError("agent result does not match its job")
                if set(value) != required | {"result"}:
                    if value["ok"]:
                        raise AutomationError("successful agent result structure is invalid")
                path.unlink(missing_ok=True)
                (self.jobs / f"{job['id']}.json").unlink(missing_ok=True)
                if not value["ok"]:
                    recovery = value.get('recovery')
                    if recovery is not None:
                        if (job['action'] != 'apply-plan' or not isinstance(recovery, dict)
                                or set(recovery) != {'kind', 'path', 'children'}
                                or recovery['kind'] != 'directory-not-empty'):
                            raise AutomationError('Invalid recovery detail')
                        parent = valid_path(recovery['path'])
                        planned = job['payload'].get('plan', {}).get('operations', [])
                        if not any(x['path'] == parent and x['action'] == 'quarantine'
                                   and x['destination_device'] == job['device']
                                   and x['destination_kind'] == 'directory' for x in planned):
                            raise AutomationError('Recovery path is outside the deletion plan')
                        children = recovery['children']
                        if (not isinstance(children, list) or len(children) > 200 or
                                any(not isinstance(x, str) or valid_path(x) != x or
                                    str(Path(x).parent) != parent for x in children)):
                            raise AutomationError('Invalid recovery children')
                        raise DirectoryRecovery(parent, sorted(set(children)))
                    raise AutomationError(
                        f"{job['device']} {job['action']} failed: {value.get('error', 'unknown error')}"
                    )
                return value["result"]
            time.sleep(0.5)
        raise AutomationError(f"timed out waiting for {job['device']} {job['action']}")

    def request(self, device, action, payload, timeout=None, lifetime=None):
        return self.wait(self.submit(device, action, payload, lifetime), timeout)

    def request_both(self, action, payload):
        jobs = {
            device: self.submit(device, action, payload)
            for device in ("laptop", "phone")
        }
        return {device: self.wait(job) for device, job in jobs.items()}

    def scan_both(self, paths=None, baseline=None):
        if paths is not None:
            if baseline is None:
                raise AutomationError("path inspection requires a baseline")
            requested = sorted({valid_path(path) for path in paths if not is_git_path(path)})
            if not requested or len(requested) > MAX_REVIEW_PATHS:
                raise AutomationError(f"incremental cycle requires 1 to {MAX_REVIEW_PATHS} paths")
            known = {item['path'] for item in baseline['entries']}
            inspect = set(requested)
            for path in requested:
                while '/' in path:
                    path = path.rsplit('/', 1)[0]
                    if path not in known:
                        inspect.add(path)
            # New files may arrive before their directory events. Inspect their
            # unknown ancestors too, so mkdir operations are explicitly planned
            # and revalidated instead of weakening the destination preconditions.
            snapshots = {device: baseline for device in ('laptop', 'phone')}
            policy = None
            inspect = sorted(inspect)
            for offset in range(0, len(inspect), 200):
                batch = inspect[offset:offset+200]
                results = self.request_both('inspect-paths', {'paths': batch})
                changing = {path for result in results.values()
                            for path in unstable_paths(result, batch)}
                if changing:
                    raise PathsChanged(changing)
                policies = {device: validate_policy(value.get('policy'), self.collection)
                            for device,value in results.items()}
                if (policies['laptop'] != policies['phone'] or
                        policy is not None and policies['laptop'] != policy):
                    raise AutomationError('device scan policies do not match')
                policy = policies['laptop']
                snapshots = {device: snapshot_from_inspection(snapshots[device], device, value, batch)
                             for device,value in results.items()}
            return snapshots, policy

        scan_timeout = min(self.timeout, 900)
        jobs = {
            device: self.submit(device, "scan", {}, lifetime=scan_timeout)
            for device in ("laptop", "phone")
        }
        results = {}
        for device, job in jobs.items():
            try:
                results[device] = self.wait(job, scan_timeout)
            except AutomationError as error:
                if "source changed while hashing:" not in str(error):
                    raise
                for attempt in range(2):
                    time.sleep(attempt + 1)
                    try:
                        results[device] = self.request(
                            device, "scan", {}, timeout=scan_timeout,
                            lifetime=scan_timeout,
                        )
                        break
                    except AutomationError as retry_error:
                        if "source changed while hashing:" not in str(retry_error):
                            raise
                else:
                    raise AutomationError(
                        f"{device} scan stayed unstable after three attempts"
                    ) from error
        policies = {
            device: validate_policy(value.get("policy"), self.collection)
            for device, value in results.items()
        }
        if policies["laptop"] != policies["phone"]:
            raise AutomationError("device scan policies do not match")
        snapshots = {device: value["snapshot"] for device, value in results.items()}
        for device, snapshot in snapshots.items():
            _, snapshot_device, collection = validate_snapshot(snapshot)
            if snapshot_device != device or collection != self.collection:
                raise AutomationError("agent snapshot identity is invalid")
        # Workers still report Git metadata; see is_git_path.
        snapshots = {device: without_git(snapshot) for device, snapshot in snapshots.items()}
        return snapshots, policies["laptop"]

    @property
    def baseline_path(self):
        return self.collection_work / "baseline.snapshot.json"

    @property
    def baseline_meta_path(self):
        return self.collection_work / "baseline.meta.json"

    def audit(self):
        snapshots, scan_policy = self.scan_both()
        left = {item["path"]: item for item in snapshots["laptop"]["entries"]}
        right = {item["path"]: item for item in snapshots["phone"]["entries"]}
        same = []
        conflicts = []
        laptop_only = []
        phone_only = []
        for path in sorted(set(left) | set(right)):
            left_item = left.get(path)
            right_item = right.get(path)
            if left_item is None:
                phone_only.append(path)
            elif right_item is None:
                laptop_only.append(path)
            elif (
                left_item["kind"], left_item["size"], left_item["sha256"]
            ) == (
                right_item["kind"], right_item["size"], right_item["sha256"]
            ):
                same.append(path)
            else:
                conflicts.append(path)

        left_hashes = {}
        right_hashes = {}
        for item in left.values():
            if item["kind"] == "file":
                left_hashes.setdefault(item["sha256"], []).append(item["path"])
        for item in right.values():
            if item["kind"] == "file":
                right_hashes.setdefault(item["sha256"], []).append(item["path"])
        moved_hashes = set()
        for sha256 in set(left_hashes) & set(right_hashes):
            if set(left_hashes[sha256]) != set(right_hashes[sha256]):
                moved_hashes.add(sha256)

        audit_id = uuid.uuid4().hex
        report = {
            "version": 1,
            "audit_id": audit_id,
            "collection": self.collection,
            "equal": not conflicts and not laptop_only and not phone_only,
            "policy": scan_policy,
            "laptop": snapshots["laptop"]["summary"],
            "phone": snapshots["phone"]["summary"],
            "comparison": {
                "same_paths": len(same),
                "conflicting_paths": len(conflicts),
                "laptop_only_paths": len(laptop_only),
                "phone_only_paths": len(phone_only),
                "different_path_shared_hashes": len(moved_hashes),
            },
            "samples": {
                "conflicting_paths": conflicts[:20],
                "laptop_only_paths": laptop_only[:20],
                "phone_only_paths": phone_only[:20],
            },
        }
        directory = self.audits / audit_id
        directory.mkdir()
        atomic_json(directory / "laptop.snapshot.json", snapshots["laptop"])
        atomic_json(directory / "phone.snapshot.json", snapshots["phone"])
        atomic_json(directory / "report.json", report)
        prune_directories(self.audits, AUDIT_RETENTION)
        report["report"] = str(directory / "report.json")
        return report

    def baseline(self):
        snapshots, scan_policy = self.scan_both()
        if not snapshots_equal(snapshots["laptop"], snapshots["phone"]):
            raise AutomationError("devices are not equal; refusing to create a baseline")
        atomic_json(self.baseline_path, snapshots["laptop"])
        atomic_json(self.baseline_meta_path, {"version": 1, "policy": scan_policy})
        return {
            "collection": self.collection,
            "baseline": str(self.baseline_path),
            "files": snapshots["laptop"]["summary"]["files"],
            "directories": snapshots["laptop"]["summary"]["directories"],
            "bytes": snapshots["laptop"]["summary"]["bytes"],
        }

    def bootstrap_union(self, confirm=None):
        with self.guard():
            return self._bootstrap_union(confirm)

    def _bootstrap_union(self, confirm=None):
        if confirm != self.collection:
            raise AutomationError("--confirm must exactly match the collection name")
        snapshots, scan_policy = self.scan_both()
        left = {item["path"]: item for item in snapshots["laptop"]["entries"]}
        right = {item["path"]: item for item in snapshots["phone"]["entries"]}
        common = []
        conflicts = []
        for path in sorted(set(left) & set(right)):
            left_item = left[path]
            right_item = right[path]
            if (
                left_item["kind"], left_item["size"], left_item["sha256"]
            ) != (
                right_item["kind"], right_item["size"], right_item["sha256"]
            ):
                conflicts.append(path)
            else:
                common.append(left_item)
        if conflicts:
            raise AutomationError(
                f"devices have {len(conflicts)} conflicting path(s); refusing bootstrap"
            )
        baseline = dict(snapshots["laptop"])
        baseline["entries"] = common
        baseline["summary"] = {
            "files": sum(item["kind"] == "file" for item in common),
            "directories": sum(item["kind"] == "directory" for item in common),
            "bytes": sum(item["size"] for item in common if item["kind"] == "file"),
            "ignored_symlinks": snapshots["laptop"]["summary"]["ignored_symlinks"],
            "ignored_specials": snapshots["laptop"]["summary"]["ignored_specials"],
            "ignored_mounts": snapshots["laptop"]["summary"]["ignored_mounts"],
        }
        validate_snapshot(baseline)
        atomic_json(self.baseline_path, baseline)
        atomic_json(self.baseline_meta_path, {"version": 1, "policy": scan_policy})
        return {
            "collection": self.collection,
            "baseline": str(self.baseline_path),
            "common_paths": len(common),
            "laptop_only_paths": len(set(left) - set(right)),
            "phone_only_paths": len(set(right) - set(left)),
        }

    def mutate(self, device, operations):
        return self.request(device, "mutate-test", {"operations": operations})

    def recover_deletions(self, plan, snapshots, *, require_local_trash=False):
        deletions = [item for item in plan['operations'] if item['action'] == 'quarantine']
        if not deletions:
            return {}
        capabilities = self.request_both('ping', {})
        if require_local_trash and (set(capabilities) != {'phone', 'laptop'} or
                any(agent.get('mode') != 'direct' or agent.get('trash_enabled') is not True for agent in capabilities.values())):
            raise AutomationError('Waiting for both devices to confirm local trash before applying approved deletions')
        if not any(value.get('mode') == 'direct' for value in capabilities.values()):
            return {}  # Preserve legacy quarantine collections.
        if not all(value.get('trash_enabled') is True for value in capabilities.values()):
            raise AutomationError('Update both sync agents before deleting: local trash is required')
        sizes = {(device, entry['path']): entry['size']
                 for device, snapshot in snapshots.items() for entry in snapshot['entries']}
        batches, batch, total = [], [], 0
        budget = min(self.max_batch_bytes, 700_000_000)
        def long_name(item):
            return len(item['path'].rsplit('/', 1)[-1].encode()) > MAX_ARCHIVE_NAME_BYTES
        # Long names travel apart, so an older worker cannot fail the others.
        for item in sorted(deletions, key=long_name):
            size = sizes.get((item['destination_device'], item['path']), 0)
            if size > budget:
                raise AutomationError('Recovery file exceeds safe VPS capacity; deletion remains pending: ' + item['path'])
            if batch and (len(batch) >= 200 or total + size > budget or long_name(item) != long_name(batch[-1])):
                batches.append(batch)
                batch, total = [], 0
            batch.append(item)
            total += size
        if batch:
            batches.append(batch)
        receipts = {'laptop': [], 'phone': []}
        for batch in batches:
            paths = [item['path'] for item in batch]
            try:
                self.request_both('send-trash-plan', {'plan': plan, 'paths': paths})
                archived = self.request_both('archive-plan', {'plan': plan, 'paths': paths, 'confirm': plan['id']})
            except AutomationError as error:
                if not (long_name(batch[0]) and 'File name too long' in str(error)):
                    raise
                # The device applying a deletion always moves its own file to
                # trash. For a name this worker cannot archive, that 30-day
                # copy is the recovery copy; waiting would block forever.
                continue
            for device, value in archived.items():
                records = value.get('archives', [])
                expected = {(item['path'], item['destination_sha256']) for item in batch
                            if item['source_device'] == device}
                received = {(item.get('path'), item.get('sha256')) for item in records
                            if item.get('complete') is True}
                if value.get('plan_id') != plan['id'] or received != expected:
                    raise AutomationError('Trash placement was not confirmed; sync deletion remains pending')
                receipts[device].extend(records)
        return receipts

    def forget_directory(self, path):
        """Stop tracking a directory that one device must keep locally."""
        with self.guard():
            baseline = json.loads(self.baseline_path.read_bytes())
            atomic_json(self.baseline_path,
                        advance_baseline(baseline, {'laptop': {'entries': []}}, [path]))

    def release_relay(self, snapshot, paths):
        queue = getattr(self.transport, 'queue', None)
        if queue is not None:
            selected = set(paths) if paths is not None else None
            entries = [item for item in snapshot['entries'] if selected is None or item['path'] in selected]
            queue.phone_relay.release_verified(self.collection, entries, digest)

    def cycle(self, execute=False, confirm=None, paths=None):
        self.diagnostic_plan = None
        with self.guard():
            return self._cycle(execute, confirm, paths)

    def _cycle(self, execute=False, confirm=None, paths=None, no_deletions=False):
        if execute and confirm != self.collection:
            raise AutomationError("--confirm must exactly match the collection name")
        pending = self.load_pending_deletion()
        if pending is not None and self.names_git(pending):
            self.clear_pending_deletion()
            pending = None
        if pending is not None:
            self.diagnostic_plan = pending['plan']
            approval_state, approval = self.approval_state(pending)
            if approval_state != "valid":
                context = pending["context"]
                return {
                    "version": 1,
                    "collection": self.collection,
                    "status": (
                        "approval-required"
                        if approval_state == "missing" else "approval-expired"
                    ),
                    "plan_id": context["plan_id"],
                    "plan_sha256": context["plan_sha256"],
                    "summary": pending["plan"]["summary"],
                    "deletion_guard": context["guard"],
                    "approval": approval,
                }

        # A blocked plan cannot do work. Read the full baseline only when the
        # cycle can proceed, including after a matching approval arrives.
        try:
            baseline = json.loads(self.baseline_path.read_bytes())
        except (OSError, json.JSONDecodeError) as error:
            raise AutomationError(f"cannot read baseline: {error}") from error
        validate_snapshot(baseline)
        baseline = without_git(baseline)
        try:
            baseline_meta = json.loads(self.baseline_meta_path.read_bytes())
        except (OSError, json.JSONDecodeError) as error:
            raise AutomationError(f"cannot read baseline metadata: {error}") from error

        requested_paths = None
        if paths is not None:
            requested_paths = sorted({valid_path(path) for path in paths if not is_git_path(path)})
        if pending and "requested_paths" in pending["context"]:
            reviewed = pending["context"]["requested_paths"]
            if reviewed is not None and requested_paths is not None and reviewed != requested_paths:
                raise AutomationError("pending review requires its original path batch")
            requested_paths = reviewed
        current, scan_policy = self.scan_both(requested_paths, baseline)
        migrated_paths = 0
        expected_meta = {"version": 1, "policy": scan_policy}

        approved = pending is not None
        deferred = None
        if approved:
            context = pending["context"]
            fresh = (
                baseline_meta == expected_meta
                and context["policy"] == scan_policy
                and context["baseline_sha256"] == snapshot_identity(baseline)
                and context["snapshots"] == {
                    device: snapshot_identity(snapshot)
                    for device, snapshot in current.items()
                }
            )
            if not fresh:
                plan_id = context["plan_id"]
                self.clear_pending_deletion()
                return {
                    "version": 1,
                    "collection": self.collection,
                    "status": "approval-stale",
                    "plan_id": plan_id,
                    "summary": pending["plan"]["summary"],
                    "reason": "baseline, policy, or device snapshot changed",
                }
            plan = pending["plan"]
            deferred = context["deferred"]

        if baseline_meta != expected_meta:
            if approved:
                raise AutomationError("approved deletion policy changed")
            if not isinstance(baseline_meta, dict) or set(baseline_meta) != {
                "version", "policy"
            } or baseline_meta["version"] != 1:
                raise AutomationError("baseline metadata is invalid")
            baseline, migrated_paths = migrate_baseline_policy(
                baseline, baseline_meta["policy"], scan_policy
            )
            atomic_json(self.baseline_path, baseline)
            atomic_json(self.baseline_meta_path, expected_meta)

        run_id = uuid.uuid4().hex
        run = self.runs / run_id
        run.mkdir()
        if not approved:
            state_path = run / "state.sqlite"
            state = State(state_path)
            try:
                baseline_id = state.import_snapshot(baseline)
                left_id = state.import_snapshot(current["laptop"])
                right_id = state.import_snapshot(current["phone"])
                plan_summary = build_plan(
                    state, self.collection, baseline_id, left_id, right_id
                )
                plan = state.export_plan(plan_summary["id"])
            finally:
                state.close()
            state_path.unlink(missing_ok=True)
        self.diagnostic_plan = plan

        report = {
            "version": 1,
            "run_id": run_id,
            "collection": self.collection,
            "execute": execute,
            "plan_id": plan["id"],
            "summary": plan["summary"],
        }
        if no_deletions and any(item['action'] == 'quarantine' for item in plan['operations']):
            raise AutomationError('Files changed during initial sync; deletions are disabled. Restore or review the changed files before retrying.')
        if approved:
            report["approved_plan"] = {
                "plan_id": pending["context"]["plan_id"],
                "plan_sha256": pending["context"]["plan_sha256"],
            }
        if migrated_paths:
            report["baseline_paths_excluded"] = migrated_paths
        if execute and not approved and not no_deletions:
            from bridge_conflicts import track_conflicts
            conflicts = track_conflicts(self, plan, requested_paths)
            if conflicts:
                report["conflict_paths"] = conflicts
        if not approved and plan["summary"]["conflict"]:
            report["status"] = "conflict"
            atomic_json(run / "plan.json", plan)
            atomic_json(run / "report.json", report)
            prune_directories(self.runs, RUN_RETENTION)
            return report

        if not approved:
            queue = getattr(self.transport, 'queue', None)
            staged = (queue.phone_relay.matching_paths(self.collection, plan['operations'])
                      if queue is not None else ())
            plan, deferred = bounded_plan(plan, self.max_batch_bytes, self.max_batch_files, staged)
            if plan is None:
                report["status"] = "blocked"
                report["blocked"] = deferred
                atomic_json(run / "report.json", report)
                prune_directories(self.runs, RUN_RETENTION)
                return report
            self.diagnostic_plan = plan
            guard = deletion_guard(
                plan, baseline, self.max_delete_entries,
                self.max_delete_percent,
            )
            if guard["blocked"]:
                context = self.save_pending_deletion(
                    plan, baseline, current, scan_policy, guard, run_id, deferred, requested_paths,
                )
                report["plan_id"] = plan["id"]
                report["summary"] = plan["summary"]
                report["status"] = "approval-required"
                report["plan_sha256"] = context["plan_sha256"]
                report["deletion_guard"] = guard
                if deferred is not None:
                    report["deferred"] = deferred
                atomic_json(run / "plan.json", plan)
                atomic_json(run / "report.json", report)
                prune_directories(self.runs, RUN_RETENTION)
                return report

        report["plan_id"] = plan["id"]
        report["summary"] = plan["summary"]
        if deferred is not None:
            report["deferred"] = deferred
        atomic_json(run / "plan.json", plan)

        if execute and not plan['operations']:
            if not snapshots_equal(current['laptop'], current['phone']):
                raise AutomationError('Empty plan has unequal device snapshots')
            # The initial inspection is the verification for a no-change batch.
            # No transfer, apply, or second scan is needed when nothing mutates.
            atomic_json(self.baseline_path, current['laptop'])
            self.release_relay(current['laptop'], requested_paths)
            report['summary'] = {**report['summary'], 'delete': 0}
            report.update(status='converged', incremental=requested_paths is not None,
                          verified={'paths': len(requested_paths) if requested_paths is not None else len(current['laptop']['entries']),
                                    'files': 0, 'bytes': 0})
            atomic_json(run / 'report.json', report)
            prune_directories(self.runs, RUN_RETENTION)
            if approved:
                self.clear_pending_deletion()
            return report

        if execute:
            report['trash_recovery'] = self.recover_deletions(
                plan, current, require_local_trash=bool(approved and approval.get('require_local_trash')))
        queue = getattr(self.transport, 'queue', None)
        staged = queue.phone_relay.forward(self.collection, plan) if queue is not None else []
        if staged:
            jobs = {
                "laptop": self.submit("laptop", "send-plan", {"plan": plan}),
                "phone": self.submit("phone", "send-plan", {"plan": plan, "relay_paths": staged}),
            }
            sent = {device: self.wait(job) for device, job in jobs.items()}
        else:
            sent = self.request_both("send-plan", {"plan": plan})
        dry_run = self.request_both(
            "apply-plan", {"plan": plan, "execute": False, "confirm": None}
        )
        report["sent"] = sent
        report["dry_run"] = dry_run
        if all(value.get("delete_mode") == "direct" for value in dry_run.values()):
            report["summary"] = dict(report["summary"])
            report["summary"]["delete"] = report["summary"].pop("quarantine")
        if not execute:
            report["status"] = "ready"
            atomic_json(run / "report.json", report)
            return report

        applied = self.request_both(
            "apply-plan", {"plan": plan, "execute": True, "confirm": plan["id"]}
        )
        converged, converged_policy = self.scan_both(requested_paths, baseline)
        if converged_policy != scan_policy:
            raise AutomationError("scan policy changed during the cycle")
        report["applied"] = applied
        if deferred is not None:
            if not plan_paths_equal(plan, converged):
                # Keep what this batch verifiably delivered before reporting the difference.
                atomic_json(self.baseline_path, settle_baseline(
                    baseline, plan, current, converged, [item["path"] for item in plan["operations"]]))
                raise AutomationError("applied batch did not converge")
            baseline = advance_baseline(
                baseline, converged,
                (item["path"] for item in plan["operations"]),
            )
            atomic_json(self.baseline_path, baseline)
            self.release_relay(converged['laptop'], (item['path'] for item in plan['operations']))
            report["status"] = "partial"
            report["verified"] = {
                "operations": len(plan["operations"]),
                "files": sum(
                    item["action"] == "put" for item in plan["operations"]
                ),
                "bytes": sum(
                    item["size"] for item in plan["operations"]
                    if item["action"] == "put"
                ),
            }
            atomic_json(run / "report.json", report)
            prune_directories(self.runs, RUN_RETENTION)
            if approved:
                self.clear_pending_deletion()
            return report
        if not snapshots_equal(converged["laptop"], converged["phone"]):
            scope = set()
            for snapshot in (baseline, current["laptop"], current["phone"], converged["laptop"], converged["phone"]):
                scope.update(item["path"] for item in snapshot["entries"])
            atomic_json(self.baseline_path, settle_baseline(baseline, plan, current, converged, sorted(scope)))
            raise AutomationError("post-apply device snapshots do not match")
        atomic_json(self.baseline_path, converged["laptop"])
        self.release_relay(converged["laptop"], requested_paths)
        report["status"] = "converged"
        if requested_paths is None:
            report["verified"] = {
                "files": converged["laptop"]["summary"]["files"],
                "directories": converged["laptop"]["summary"]["directories"],
                "bytes": converged["laptop"]["summary"]["bytes"],
            }
        else:
            report["incremental"] = True
            report["verified"] = {
                "paths": len(requested_paths),
                "files": sum(
                    item["action"] == "put" for item in plan["operations"]
                ),
                "bytes": sum(
                    item["size"] for item in plan["operations"]
                    if item["action"] == "put"
                ),
            }
        atomic_json(run / "report.json", report)
        prune_directories(self.runs, RUN_RETENTION)
        if approved:
            self.clear_pending_deletion()
        return report


def main():
    parser = argparse.ArgumentParser(
        description="submit constrained sync jobs to foreground device agents"
    )
    parser.add_argument("--queue", type=Path, required=True)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--collection", required=True)
    parser.add_argument("--timeout", type=int, default=600)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("ping")
    commands.add_parser("audit")
    commands.add_parser("baseline")
    bootstrap = commands.add_parser("bootstrap-union")
    bootstrap.add_argument("--confirm", required=True)
    mutate = commands.add_parser("mutate-test")
    mutate.add_argument("device", choices=("laptop", "phone"))
    mutate.add_argument("operations", type=Path)
    commands.add_parser("pending-deletions")
    approve = commands.add_parser("approve-deletions")
    approve.add_argument("plan_id")
    approve.add_argument("--confirm", required=True)
    cycle = commands.add_parser("cycle")
    cycle.add_argument("--execute", action="store_true")
    cycle.add_argument("--confirm")
    args = parser.parse_args()
    if args.timeout < 1 or args.timeout > 3600:
        parser.error("--timeout must be between 1 and 3600 seconds")

    try:
        queue = Queue(args.queue)
        coordinator = Coordinator(
            LocalTransport(queue), args.work, args.collection, args.timeout
        )
        if args.command == "ping":
            result = coordinator.request_both("ping", {})
        elif args.command == "audit":
            result = coordinator.audit()
        elif args.command == "baseline":
            result = coordinator.baseline()
        elif args.command == "bootstrap-union":
            result = coordinator.bootstrap_union(args.confirm)
        elif args.command == "mutate-test":
            if args.operations.stat().st_size > 1024 * 1024:
                raise AutomationError("mutation file exceeds 1 MiB")
            operations = json.loads(args.operations.read_bytes())
            result = coordinator.mutate(args.device, operations)
        elif args.command == "pending-deletions":
            result = coordinator.pending_deletions()
        elif args.command == "approve-deletions":
            result = coordinator.approve_deletions(args.plan_id, args.confirm)
        else:
            result = coordinator.cycle(args.execute, args.confirm)
        print(json.dumps(result, indent=2, sort_keys=True))
    except (
        AutomationError, CloudError, QueueError, OSError,
        json.JSONDecodeError, sqlite3.Error,
    ) as error:
        print(f"error: {error}", file=os.sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
