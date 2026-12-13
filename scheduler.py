#!/usr/bin/env python3
"""Run confirmed collection cycles when device agents report local changes."""

import argparse
import fcntl
import json
import os
import sqlite3
import time
from pathlib import Path, PurePosixPath

from automation import MAX_REVIEW_PATHS, AutomationError, Coordinator, LocalTransport
from cloud import CloudError, valid_name, valid_path
from queue_worker import Queue, QueueError


class SchedulerError(Exception):
    pass


def retry_delay(error):
    message = str(error)
    if (
        "case-insensitive path collision:" in message
        or "refusing to delete non-empty directory:" in message
    ):
        return 21600
    if "source changed while hashing:" in message:
        # File-manager notices can arrive before a copy finishes writing.
        return 5
    return 300


def report_delay(status):
    if status in ("partial", "approval-stale"):
        return 1
    if status in ("approval-required", "approval-expired"):
        return 30
    return None


def validate_event(value, manifest, collections, now=None):
    common = {"version", "id", "device", "collection", "created_at"}
    if not isinstance(value, dict) or set(value) not in (common, common | {"changes"}):
        raise SchedulerError("change event structure is invalid")
    if value["version"] not in (1, 2) or (
        value["version"] == 1 and "changes" in value
    ) or (
        value["version"] == 2 and "changes" not in value
    ):
        raise SchedulerError("change event identity is invalid")
    device = valid_name(value["device"], "device")
    collection = valid_name(value["collection"], "collection")
    if device not in ("laptop", "phone") or collection not in collections:
        raise SchedulerError("change event target is invalid")
    expected_path = f"events/{device}/{collection}/{value['id']}.json"
    if (
        manifest.get("source") != f"agent-{device}"
        or manifest.get("destination") != "coordinator"
        or manifest.get("path") != expected_path
    ):
        raise SchedulerError("change event route is invalid")
    created_at = value["created_at"]
    now = int(time.time()) if now is None else now
    if type(created_at) is not int or created_at < 0 or created_at > now + 60:
        raise SchedulerError("change event timestamp is invalid")
    if value["version"] == 1:
        return collection, []
    changes = value["changes"]
    if not isinstance(changes, list) or not changes or len(changes) > 100:
        raise SchedulerError("change event path list is invalid")
    validated = []
    seen = set()
    for item in changes:
        if not isinstance(item, dict) or set(item) != {"path", "action"}:
            raise SchedulerError("change event entry is invalid")
        path = valid_path(item["path"])
        if item["action"] not in ("upsert", "delete") or path in seen:
            raise SchedulerError("change event entry is invalid")
        seen.add(path)
        validated.append({"path": path, "action": item["action"]})
    return collection, validated


class Scheduler:
    def __init__(self, transport, work, collections, timeout=3600, controls=None):
        self.transport = transport
        self.work = Path(work)
        self.collections = tuple(dict.fromkeys(
            valid_name(name, "collection") for name in collections
        ))
        if not self.collections:
            raise SchedulerError("at least one collection is required")
        self.timeout = timeout
        self.controls = Path(controls) if controls is not None else self.work / 'monitor-state'
        self.pause_identity, self.paused = None, []
        self.events = self.work / "scheduler-events"
        self.events.mkdir(parents=True, exist_ok=True)
        os.chmod(self.events, 0o700)

        self.db = sqlite3.connect(self.work / "scheduler.sqlite")
        self.db.execute("PRAGMA synchronous=FULL")
        with self.db:
            self.db.executescript(
                """CREATE TABLE IF NOT EXISTS pending_paths (
                       collection TEXT NOT NULL,
                       path TEXT NOT NULL,
                       action TEXT NOT NULL DEFAULT 'upsert'
                           CHECK (action IN ('upsert','delete')),
                       ready_at REAL NOT NULL,
                       PRIMARY KEY (collection,path)
                   );
                   CREATE INDEX IF NOT EXISTS pending_paths_ready
                       ON pending_paths(ready_at,collection);
                   CREATE TABLE IF NOT EXISTS batch_state (
                       collection TEXT PRIMARY KEY,
                       step INTEGER NOT NULL DEFAULT 0
                   );
                   CREATE TABLE IF NOT EXISTS rejected_events (
                       id TEXT PRIMARY KEY,
                       reason TEXT NOT NULL,
                       rejected_at INTEGER NOT NULL
                   );"""
            )

    def close(self):
        self.db.close()

    def schedule_paths(self, collection, paths, ready_at):
        collection = valid_name(collection, "collection")
        if collection not in self.collections:
            raise SchedulerError("unknown collection")
        changes = {}
        for item in paths:
            if isinstance(item, str):
                path, action = valid_path(item), "upsert"
            elif isinstance(item, dict) and set(item) == {"path", "action"}:
                path, action = valid_path(item["path"]), item["action"]
                if action not in ("upsert", "delete"):
                    raise SchedulerError("pending path action is invalid")
            else:
                raise SchedulerError("pending path is invalid")
            changes[path] = action
        with self.db:
            self.db.executemany(
                """INSERT INTO pending_paths (collection,path,action,ready_at)
                   VALUES (?,?,?,?)
                   ON CONFLICT(collection,path) DO UPDATE SET
                     action=excluded.action,
                     ready_at=MIN(ready_at,excluded.ready_at)""",
                (
                    (collection, path, action, ready_at)
                    for path, action in sorted(changes.items())
                ),
            )

    def ready(self, now=None):
        now = time.time() if now is None else now
        rows = {
            row[0] for row in self.db.execute(
                """SELECT DISTINCT collection FROM pending_paths
                   INDEXED BY pending_paths_ready WHERE ready_at<=?""",
                (now,),
            )
        }
        pauses = self.controls / 'paused-collections.json'
        try:
            item = pauses.stat() if pauses.exists() else None
            identity = (item.st_ino, item.st_mtime_ns, item.st_size) if item else None
            if identity != self.pause_identity:
                self.pause_identity = identity
                self.paused = json.loads(pauses.read_bytes()) if item and item.st_size <= 8192 else ([] if not item else list(self.collections))
                if not isinstance(self.paused, list) or any(not isinstance(name, str) for name in self.paused):
                    self.paused = list(self.collections)
        except (OSError, ValueError):
            self.paused = list(self.collections)
        return [name for name in self.collections if name in rows and name not in self.paused]

    def pending(self):
        rows = {
            row[0] for row in self.db.execute(
                "SELECT DISTINCT collection FROM pending_paths"
            )
        }
        return [name for name in self.collections if name in rows]

    def next_paths(self, collection, now=None):
        now = time.time() if now is None else now
        # A held plan owns its original inspection batch until revalidation.
        # Queue priority and retry order may have changed since the review.
        if (self.work / 'collections' / collection / 'pending-delete').exists():
            coordinator = Coordinator(self.transport, self.work, collection, initialize=False)
            pending = coordinator.load_pending_deletion()
            if pending:
                scope = pending['context'].get('requested_paths')
                if 'requested_paths' not in pending['context']:
                    # Older holds did not record the scope. Recover a bounded
                    # candidate and still require both original snapshot hashes.
                    candidate = sorted({op['path'] for op in pending['plan']['operations']})
                    if 0 < len(candidate) <= 200:
                        scope = candidate
                if scope:
                    ready = dict(self.db.execute(
                        'SELECT path,ready_at FROM pending_paths WHERE collection=?', (collection,)))
                    if any(ready.get(path, 0) > now for path in scope):
                        return []
                    return scope
        row = self.db.execute(
            "SELECT step FROM batch_state WHERE collection=?", (collection,)
        ).fetchone()
        step = row[0] if row else 0
        limits = (10, 10, 50, 100)
        limit = limits[min(step, len(limits) - 1)]
        delete_count = self.db.execute(
            """SELECT count(*) FROM pending_paths
               WHERE collection=? AND action='delete' AND ready_at<=?""",
            (collection, now),
        ).fetchone()[0]
        # Collect a deletion burst before applying the guard so one approval
        # covers the ready set. Do not expand normal file transfer batches.
        if delete_count > limit:
            limit = min(delete_count, MAX_REVIEW_PATHS)
        return [
            row[0] for row in self.db.execute(
                """SELECT path FROM pending_paths
                   WHERE collection=? AND ready_at<=?
                   ORDER BY
                     CASE action WHEN 'delete' THEN 0 ELSE 1 END,
                     (length(path)-length(replace(path,'/',''))) DESC,
                     ready_at,path
                   LIMIT ?""",
                (collection, now, limit),
            )
        ]

    def complete_paths(self, collection, paths):
        with self.db:
            self.db.executemany(
                "DELETE FROM pending_paths WHERE collection=? AND path=?",
                ((collection, path) for path in paths),
            )
            remaining = self.db.execute(
                "SELECT count(*) FROM pending_paths WHERE collection=?",
                (collection,),
            ).fetchone()[0]
            if remaining:
                self.db.execute(
                    """INSERT INTO batch_state (collection,step) VALUES (?,1)
                       ON CONFLICT(collection) DO UPDATE SET step=MIN(step+1,3)""",
                    (collection,),
                )
            else:
                self.db.execute(
                    "DELETE FROM batch_state WHERE collection=?", (collection,)
                )

    def delay(self, collection, seconds):
        ready_at = time.time() + seconds
        with self.db:
            self.db.execute(
                "UPDATE pending_paths SET ready_at=? WHERE collection=?",
                (ready_at, collection),
            )

    def receive_events(self, debounce=0):
        changed = set()
        for manifest in self.transport.manifests("coordinator"):
            path = manifest.get("path", "")
            if not path.startswith("events/"):
                continue
            parts = PurePosixPath(path).parts
            if len(parts) != 4:
                raise SchedulerError("change event path is invalid")
            local = self.events / f"{manifest['id']}.json"
            self.transport.receive(manifest, local, acknowledge=False)
            try:
                if local.stat().st_size > 1024 * 1024:
                    raise SchedulerError("change event exceeds 1 MiB")
                value = json.loads(local.read_bytes())
                collection, changes = validate_event(value, manifest, self.collections)
                if changes:
                    self.schedule_paths(collection, changes, time.time() + debounce)
                    changed.add(collection)
                self.transport.acknowledge(manifest)
            except (SchedulerError, CloudError, ValueError, TypeError) as error:
                # Retain invalid input durably without blocking valid queued events.
                rejected = self.events / "rejected"
                rejected.mkdir(mode=0o700, exist_ok=True)
                os.replace(local, rejected / local.name)
                directory = os.open(rejected, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
                with self.db:
                    self.db.execute(
                        "INSERT OR IGNORE INTO rejected_events VALUES (?,?,?)",
                        (manifest["id"], str(error), int(time.time())),
                    )
                self.transport.acknowledge(manifest)
            finally:
                local.unlink(missing_ok=True)
        return changed

    def cycle(self, collection, paths=None):
        coordinator = Coordinator(
            self.transport, self.work, collection, self.timeout
        )
        return coordinator.cycle(
            execute=True, confirm=collection, paths=paths,
        )


def main():
    parser = argparse.ArgumentParser(
        description="automatically run sync cycles from device change notices"
    )
    parser.add_argument("--queue", type=Path, required=True)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument('--controls', type=Path)
    parser.add_argument("--collection", action="append", dest="collections")
    parser.add_argument("--timeout", type=int, default=3600)
    parser.add_argument("--interval", type=float, default=0.5)
    parser.add_argument("--debounce", type=float, default=0.5)
    parser.add_argument("command", choices=("once", "run"))
    args = parser.parse_args()
    if args.collections is None:
        args.collections = ["downloads", "pictures", "documents"]
    if args.timeout < 1 or args.timeout > 21600:
        parser.error("--timeout must be between 1 and 21600 seconds")
    if args.interval < 0.2 or args.interval > 60:
        parser.error("--interval must be between 0.2 and 60 seconds")
    if args.debounce < 0 or args.debounce > 60:
        parser.error("--debounce must be between 0 and 60 seconds")

    args.work.mkdir(parents=True, exist_ok=True)
    lock = open(args.work / "scheduler.lock", "a+")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as error:
        raise SystemExit("error: scheduler is already running") from error

    scheduler = None
    try:
        scheduler = Scheduler(
            LocalTransport(Queue(args.queue)), args.work,
            args.collections, args.timeout, args.controls,
        )
        while True:
            scheduler.receive_events(0 if args.command == "once" else args.debounce)
            ready = scheduler.ready()
            reports = []
            for collection in ready:
                try:
                    paths = scheduler.next_paths(collection)
                except (AutomationError, CloudError, OSError, sqlite3.Error) as error:
                    scheduler.delay(collection, 30)
                    print(json.dumps({"collection": collection, "status": "retrying",
                                      "error": str(error)}), flush=True)
                    continue
                if not paths:
                    continue
                try:
                    report = scheduler.cycle(collection, paths)
                    reports.append(report)
                    print(json.dumps({
                        "status": report["status"],
                        "collection": collection,
                        "plan_id": report.get("plan_id"),
                        "summary": report["summary"],
                        "deletion_guard": report.get("deletion_guard"),
                        "verified": report.get("verified"),
                    }, sort_keys=True), flush=True)
                    delay = report_delay(report["status"])
                    if report["status"] == "converged":
                        scheduler.complete_paths(collection, paths)
                    elif delay is None:
                        scheduler.delay(collection, 300)
                    else:
                        scheduler.delay(collection, delay)
                except (
                    AutomationError, CloudError, QueueError, OSError,
                    sqlite3.Error,
                ) as error:
                    scheduler.delay(collection, retry_delay(error))
                    print(json.dumps({
                        "status": "retrying",
                        "collection": collection,
                        "error": str(error),
                    }, sort_keys=True), flush=True)
            if args.command == "once":
                print(json.dumps({
                    "events": scheduler.pending(),
                    "reports": reports,
                }, indent=2, sort_keys=True))
                return
            time.sleep(args.interval)
    except KeyboardInterrupt:
        pass
    except (
        SchedulerError, AutomationError, CloudError, QueueError,
        OSError, json.JSONDecodeError, sqlite3.Error,
    ) as error:
        print(f"error: {error}", file=os.sys.stderr)
        raise SystemExit(1)
    finally:
        if scheduler is not None:
            scheduler.close()
        lock.close()


if __name__ == "__main__":
    main()
