#!/usr/bin/env python3
"""Run confirmed collection cycles when device agents report local changes."""

import argparse
import fcntl
import json
import os
import sqlite3
import time
import uuid
from contextlib import closing
from pathlib import Path, PurePosixPath

from automation import MAX_REVIEW_PATHS, AutomationError, Coordinator, LocalTransport, MAX_BATCH_BYTES, PathsChanged, DirectoryRecovery
from cloud import GIT_PATH_SQL, CloudError, is_git_path, valid_name, valid_path
from queue_worker import Queue, QueueError
from sync_status import operation_context


class SchedulerError(Exception):
    pass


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
    def __init__(self, transport, work, collections, timeout=3600, controls=None, ignore_oversized=False, auto_approve_deletions=()):
        self.transport = transport
        self.work = Path(work)
        self.collections = tuple(dict.fromkeys(
            valid_name(name, "collection") for name in collections
        ))
        if not self.collections:
            raise SchedulerError("at least one collection is required")
        self.auto_approve_deletions = set(auto_approve_deletions)
        if not self.auto_approve_deletions.issubset(self.collections):
            raise SchedulerError('deletion policy names an unknown collection')
        self.ignore_oversized = ignore_oversized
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
                """CREATE TABLE IF NOT EXISTS ignored_large_files (
                       collection TEXT NOT NULL, path TEXT NOT NULL, ignored_at INTEGER NOT NULL,
                       PRIMARY KEY(collection,path)
                   );
                   CREATE TABLE IF NOT EXISTS pending_paths (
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
                   CREATE TABLE IF NOT EXISTS path_failures (
                       collection TEXT NOT NULL, path TEXT NOT NULL,
                       attempts INTEGER NOT NULL, kind TEXT NOT NULL,
                       updated_at REAL NOT NULL, PRIMARY KEY(collection,path)
                   );
                   CREATE TABLE IF NOT EXISTS sync_progress (
                       collection TEXT PRIMARY KEY, state TEXT NOT NULL,
                       updated_at REAL NOT NULL, last_success_at REAL,
                       last_error TEXT
                   );
                   CREATE TABLE IF NOT EXISTS sync_attempts (
                       collection TEXT NOT NULL, path TEXT NOT NULL,
                       context TEXT NOT NULL, updated_at REAL NOT NULL,
                       PRIMARY KEY(collection,path)
                   );
                   CREATE TABLE IF NOT EXISTS kept_directories (
                       collection TEXT NOT NULL, path TEXT NOT NULL,
                       PRIMARY KEY(collection,path)
                   );
                   CREATE TABLE IF NOT EXISTS rejected_events (
                       id TEXT PRIMARY KEY,
                       reason TEXT NOT NULL,
                       rejected_at INTEGER NOT NULL
                   );"""
            )
            # Older releases queued, retried and reported Git metadata.
            for table in ('pending_paths', 'path_failures', 'sync_attempts',
                          'ignored_large_files', 'kept_directories'):
                self.db.execute(f'DELETE FROM {table} WHERE {GIT_PATH_SQL}')
        for name in self.collections:
            try:
                Coordinator(self.transport, self.work, name, initialize=False).drop_git_review()
            except (AutomationError, CloudError, OSError, ValueError, KeyError, TypeError):
                pass  # The next cycle of this collection reports the damaged state.

    def progress(self, collection, state, error=None, success=False):
        now = time.time()
        with self.db:
            self.db.execute(
                """INSERT INTO sync_progress VALUES (?,?,?,?,?)
                   ON CONFLICT(collection) DO UPDATE SET state=excluded.state,
                   updated_at=excluded.updated_at,
                   last_success_at=COALESCE(excluded.last_success_at,last_success_at),
                   last_error=excluded.last_error""",
                (collection, state, now, now if success else None, error))

    def failed_paths(self, collection, paths, kind='retrying'):
        # A failed batch is retried one path at a time, so a bad file cannot
        # repeatedly hold otherwise healthy members of that batch hostage.
        now = time.time()
        with self.db:
            for path in paths:
                self.db.execute(
                    """INSERT INTO path_failures VALUES (?,?,1,?,?)
                       ON CONFLICT(collection,path) DO UPDATE SET
                       attempts=attempts+1,kind=excluded.kind,updated_at=excluded.updated_at""",
                    (collection, path, kind, now))
                attempts = self.db.execute(
                    'SELECT attempts FROM path_failures WHERE collection=? AND path=?',
                    (collection, path)).fetchone()[0]
                delay = min(900, 5 * 2 ** min(attempts - 1, 8))
                self.db.execute('UPDATE pending_paths SET ready_at=? WHERE collection=? AND path=?',
                                (now + delay, collection, path))
        self.progress(collection, 'retrying', kind)

    def defer_blocked(self, collection, paths, report):
        # Leave independent paths ready for a fresh plan on the next turn.
        # Never filter an already-approved deletion plan or split a subtree
        # across a conflicting parent/child boundary.
        conflicts = set(report.get("conflict_paths", ())) if report["status"] == "conflict" else set()
        if not conflicts:
            self.failed_paths(collection, paths, "blocked")
            return
        parents = {str(parent) for path in conflicts for parent in PurePosixPath(path).parents}
        held = [path for path in paths if path in conflicts or path in parents or
                any(str(parent) in conflicts for parent in PurePosixPath(path).parents)]
        self.failed_paths(collection, held or paths, "blocked")

    def failed_paths(self, collection, paths, kind='retrying'):
        # A failed batch is retried one path at a time, so a bad file cannot
        # repeatedly hold otherwise healthy members of that batch hostage.
        now = time.time()
        with self.db:
            for path in paths:
                self.db.execute(
                    """INSERT INTO path_failures VALUES (?,?,1,?,?)
                       ON CONFLICT(collection,path) DO UPDATE SET
                       attempts=attempts+1,kind=excluded.kind,updated_at=excluded.updated_at""",
                    (collection, path, kind, now))
                attempts = self.db.execute(
                    'SELECT attempts FROM path_failures WHERE collection=? AND path=?',
                    (collection, path)).fetchone()[0]
                delay = min(900, 5 * 2 ** min(attempts - 1, 8))
                self.db.execute('UPDATE pending_paths SET ready_at=? WHERE collection=? AND path=?',
                                (now + delay, collection, path))
        self.progress(collection, 'retrying', kind)

    def connection_recovered(self, collection):
        # Contact failure is not evidence of a damaged file. A verified batch
        # from both devices makes old connection-only isolation unnecessary.
        with self.db:
            self.db.execute("""UPDATE pending_paths SET ready_at=MIN(ready_at,?)
                WHERE collection=? AND path IN (SELECT path FROM path_failures
                WHERE collection=? AND kind='connection')""",(time.time(),collection,collection))
            self.db.execute("DELETE FROM path_failures WHERE collection=? AND kind='connection'",(collection,))

    def recover_failure(self, collection, paths, error):
        if isinstance(error, DirectoryRecovery):
            # Only the named parent failed. Other batch paths can be rechecked
            # normally, and newly discovered children get ordinary sync rules.
            coordinator = Coordinator(self.transport, self.work, collection, self.timeout)
            coordinator.clear_pending_deletion()
            # Workers omit children excluded from sync and cap the list at 200.
            # They do list Git metadata, which only the server ignores.
            children = {path for path in error.children if not is_git_path(path)} - self.ignored(collection) - self.kept(collection)
            if not children and len(error.children) < 200:
                # Only files that never sync remain, so retrying cannot help.
                # Keep the folder on this device and stop tracking it.
                coordinator.forget_directory(error.path)
                self.complete_paths(collection, [error.path])
                with self.db:
                    self.db.execute('INSERT OR IGNORE INTO kept_directories VALUES (?,?)',
                                    (collection, error.path))
                self.progress(collection, 'syncing')
                return
            self.failed_paths(collection, [error.path], 'directory')
            self.note_attempts(collection, [error.path], getattr(error, 'sync_plan', None), kind='directory')
            self.schedule_paths(collection, sorted(children), time.time())
        elif isinstance(error, PathsChanged):
            self.release_failed_plan(collection)
            self.failed_paths(collection, error.paths, 'changing')
            self.note_attempts(collection, error.paths, getattr(error, 'sync_plan', None), kind='changing')
        else:
            text = str(error).lower()
            kind = ('space' if 'no space left' in text else
                    'permission' if 'permission denied' in text else
                    'connection' if 'timed out' in text or 'connection' in text else 'retrying')
            if kind == 'connection':
                self.delay_paths(collection, paths, 30)
                reason = next((
                    f'connection-{device}' for device in ('laptop', 'phone')
                    if text.startswith((f'timed out waiting for {device} ', f'{device} '))
                ), 'connection')
                self.progress(collection, 'retrying', reason)
                return
            self.release_failed_plan(collection)
            # Legacy agents report these verified path failures as text. Match
            # only an exact requested path; never infer paths from arbitrary errors.
            markers=('destination changed since scan: ', 'destination changed during apply: ',
                     'source changed since scan: ', 'source changed while hashing: ')
            for marker in markers:
                if marker in str(error):
                    path=str(error).split(marker,1)[1]
                    if path in paths:
                        self.failed_paths(collection,[path],'changing')
                        self.note_attempts(collection, [path], getattr(error, 'sync_plan', None), kind='changing')
                        return
            self.failed_paths(collection, paths, kind)
            if len(paths) == 1:
                self.note_attempts(collection, paths, getattr(error, 'sync_plan', None), kind=kind)

    def release_failed_plan(self, collection):
        # A held plan retries its whole batch, so one bad file would block the
        # rest. Automatic collections can replan and isolate that file instead.
        if collection in self.auto_approve_deletions:
            Coordinator(self.transport, self.work, collection, self.timeout).clear_pending_deletion()

    def note_attempts(self, collection, paths, plan, **detail):
        operations = {row['path']: row for row in (plan or {}).get('operations', ())}
        now = time.time()
        with self.db:
            self.db.executemany("""INSERT INTO sync_attempts VALUES (?,?,?,?)
                ON CONFLICT(collection,path) DO UPDATE SET context=excluded.context, updated_at=excluded.updated_at""",
                ((collection, path, json.dumps({**operation_context(operations.get(path)), **detail}), now)
                 for path in paths))

    def close(self):
        self.db.close()

    def ignored(self, collection):
        return {row[0] for row in self.db.execute(
            'SELECT path FROM ignored_large_files WHERE collection=?', (collection,))}

    def kept(self, collection):
        return {row[0] for row in self.db.execute(
            'SELECT path FROM kept_directories WHERE collection=?', (collection,))}

    def has_staged(self, collection, path):
        queue = getattr(self.transport, 'queue', None)
        return queue is not None and queue.phone_relay.has_staged(collection, path)

    @staticmethod
    def excluded_by_large_file(path, action, ignored):
        return any(path == old or path.startswith(old + '/') or
                   (action == 'delete' and old.startswith(path + '/')) for old in ignored)

    def ignore_large_paths(self, collection, paths):
        paths = sorted({valid_path(path) for path in paths})
        with self.db:
            self.db.executemany('INSERT OR IGNORE INTO ignored_large_files VALUES (?,?,?)',
                               ((collection, path, int(time.time())) for path in paths))
            # Keep enclosing directories when they contain an ignored file.
            remove = [path for path, action in self.db.execute(
                'SELECT path,action FROM pending_paths WHERE collection=?', (collection,))
                if self.excluded_by_large_file(path, action, paths)]
            self.db.executemany('DELETE FROM pending_paths WHERE collection=? AND path=?',
                               ((collection, path) for path in remove))
        return {'status': 'partial', 'summary': {}, 'ignored_large_files': paths,
                'verified': {'paths': 0}, 'reason': 'excluded above 600 MB; local files preserved'}

    def schedule_paths(self, collection, paths, ready_at):
        collection = valid_name(collection, "collection")
        if collection not in self.collections:
            raise SchedulerError("unknown collection")
        changes = {}
        ignored = self.ignored(collection)
        for item in paths:
            if isinstance(item, str):
                path, action = valid_path(item), "upsert"
            elif isinstance(item, dict) and set(item) == {"path", "action"}:
                path, action = valid_path(item["path"]), item["action"]
                if action not in ("upsert", "delete"):
                    raise SchedulerError("pending path action is invalid")
            else:
                raise SchedulerError("pending path is invalid")
            if is_git_path(path):
                continue
            if (not self.excluded_by_large_file(path, action, ignored)
                    or (action == 'upsert' and path in ignored and self.has_staged(collection, path))):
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
        transfer_limit = limits[min(step, len(limits) - 1)]
        delete_count = self.db.execute(
            """SELECT count(*) FROM pending_paths
               WHERE collection=? AND action='delete' AND ready_at<=?""",
            (collection, now),
        ).fetchone()[0]
        # Collect a deletion burst before applying the guard so one approval
        # covers the ready set. Do not expand normal file transfer batches.
        limit = min(max(delete_count, transfer_limit), MAX_REVIEW_PATHS)
        # A parent inspection can produce a deletion regardless of its event
        # label. Finish every queued descendant first, including delayed ones.
        parents = set()
        for (path,) in self.db.execute(
            "SELECT path FROM pending_paths WHERE collection=?", (collection,)
        ):
            while '/' in path:
                path = path.rsplit('/', 1)[0]
                parents.add(path)
        failures = {r[0]:(r[1],r[2]) for r in self.db.execute(
            'SELECT path,attempts,kind FROM path_failures WHERE collection=?', (collection,))}
        selected, retries = [], []
        for path, action in self.db.execute(
            """SELECT path,action FROM pending_paths
               WHERE collection=? AND ready_at<=?
               ORDER BY
                 CASE action WHEN 'delete' THEN 0 ELSE 1 END,
                 (length(path)-length(replace(path,'/',''))) DESC,
                 ready_at,path""",
            (collection, now),
        ):
            if path not in parents:
                if path in failures:
                    retries.append(path)
                elif len(selected) < (limit if action == "delete" else transfer_limit):
                    selected.append(path)
        if retries and (not selected or step % 5 == 0):
            first=retries[0]
            if failures[first][0]==1 and failures[first][1] in ('retrying','connection'):
                # One failed batch does not implicate every member. Recheck it
                # together once; recurring unknown failures isolate individually.
                return [p for p in retries if failures[p]==failures[first]][:limit]
            return retries[:1]
        return selected

    def complete_paths(self, collection, paths):
        with self.db:
            self.db.executemany("""DELETE FROM sync_attempts WHERE collection=? AND path=?
                AND NOT EXISTS (SELECT 1 FROM ignored_large_files WHERE collection=? AND path=?)""",
                ((collection, path, collection, path) for path in paths))
            self.db.executemany('DELETE FROM path_failures WHERE collection=? AND path=?',
                                ((collection, path) for path in paths))
            self.db.executemany('DELETE FROM kept_directories WHERE collection=? AND path=?',
                                ((collection, path) for path in paths))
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
                       ON CONFLICT(collection) DO UPDATE SET step=step+1""",
                    (collection,),
                )
            else:
                self.db.execute(
                    "DELETE FROM batch_state WHERE collection=?", (collection,)
                )

    def delay_paths(self, collection, paths, seconds):
        with self.db:
            self.db.executemany('UPDATE pending_paths SET ready_at=? WHERE collection=? AND path=?',
                                ((time.time() + seconds, collection, path) for path in paths))

    def delay(self, collection, seconds):
        ready_at = time.time() + seconds
        with self.db:
            self.db.execute(
                "UPDATE pending_paths SET ready_at=? WHERE collection=?",
                (ready_at, collection),
            )

    def receive_events(self, debounce=0):
        changed = set()
        for manifest in self.transport.manifests("coordinator", prefix="events/"):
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
        report = self._cycle(collection, paths)
        if report['status'] == 'converged':
            self.connection_recovered(collection)
            self.progress(collection, 'syncing', success=True)
        else:
            state = 'attention' if report['status'] in ('blocked', 'approval-required', 'approval-expired') else 'syncing'
            self.progress(collection, state, report['status'] if state == 'attention' else None)
        return report

    def _cycle(self, collection, paths=None):
        coordinator = Coordinator(
            self.transport, self.work, collection, self.timeout
        )
        if self.ignore_oversized and paths:
            baseline_path = self.work / 'collections' / collection / 'baseline.snapshot.json'
            if baseline_path.exists():
                baseline = json.loads(baseline_path.read_bytes())
                large = [item['path'] for item in baseline['entries']
                         if item['kind'] == 'file' and item['size'] > MAX_BATCH_BYTES
                         and item['path'] in paths and not self.has_staged(collection, item['path'])]
                if large:
                    return self.ignore_large_paths(collection, large)
        def run_cycle():
            try:
                return coordinator.cycle(execute=True, confirm=collection, paths=paths)
            except (AutomationError, CloudError, QueueError, OSError, sqlite3.Error) as error:
                error.sync_plan = getattr(coordinator, 'diagnostic_plan', None)
                raise

        report = run_cycle()
        if (collection in self.auto_approve_deletions and
                report['status'] in ('approval-required', 'approval-expired')):
            coordinator.approve_deletions(report['plan_id'], report['plan_id'],
                                         expected_hash=report.get('plan_sha256'))
            # Revalidate the exact inspected batch before returning to queue
            # selection. Rescheduling could otherwise pick different paths and
            # invalidate an unchanged, already-authorized deletion forever.
            report = run_cycle()
            report = {**report, 'deletion_policy': 'user-authorized'}
        blocked = report.get('blocked', {})
        plan = getattr(coordinator, 'diagnostic_plan', None)
        if report['status'] == 'conflict':
            conflicts = [row['path'] for row in (plan or {}).get('operations', ())
                         if row['action'] == 'conflict']
            self.note_attempts(collection, conflicts, plan, kind='conflict')
        elif report['status'] in ('approval-required', 'approval-expired'):
            deletions = [row['path'] for row in (plan or {}).get('operations', ())
                         if row['action'] == 'quarantine']
            self.note_attempts(collection, deletions, plan, kind='approval')
        elif report['status'] == 'blocked' and blocked.get('reason') == 'file exceeds the safe VPS batch size':
            self.note_attempts(collection, blocked['paths'], plan, kind='oversized')
        if (self.ignore_oversized and report['status'] == 'blocked' and
                blocked.get('reason') == 'file exceeds the safe VPS batch size'):
            return self.ignore_large_paths(collection, blocked['paths'])
        return report


class WorkBinding:
    """Tie one queue to one work directory and hold both for one scheduler.

    Baselines in the work directory prove which deletions were already applied.
    Coordinating an old queue from an empty directory, or old baselines from an
    empty queue, would bring back deleted files or lose waiting ones. Each side
    names the other, so replacing either stops here instead of starting over.
    """

    def __init__(self, queue, work):
        self.queue, self.work = Path(queue), Path(work)
        self.database = self.queue / 'state/bridge.sqlite'
        self.record = self.work / 'coordinator.json'
        self.locks = []
        self.known = None

    def close(self):
        while self.locks:
            self.locks.pop().close()

    def lock(self):
        # The work lock also stops schedulers from before 0.4.6.20. The queue
        # lock stops a second one that was given another work directory.
        self.work.mkdir(parents=True, exist_ok=True)
        for path in (self.work / 'scheduler.lock', self.queue / 'state/coordinator.lock'):
            if not path.parent.is_dir():
                raise SchedulerError('the queue is not initialized')
            stream = open(path, 'a+')
            self.locks.append(stream)
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                self.close()
                raise SchedulerError('a scheduler is already running for this queue or work directory') from error

    def baselines(self):
        return sorted(path.parent.name for path in self.work.glob('collections/*/baseline.meta.json'))

    def connect(self):
        db = sqlite3.connect(self.database.absolute().as_uri() + '?mode=rw', uri=True, timeout=30)
        db.execute('CREATE TABLE IF NOT EXISTS coordinator (id TEXT NOT NULL)')
        return db

    def worked_together(self, db):
        """Whether a job this work directory issued went through this queue."""
        jobs = sorted(self.work.glob('collections/*/jobs/*.json'), key=lambda path: path.stat().st_mtime)[-200:]
        return any(db.execute('SELECT 1 FROM transfers WHERE path=? LIMIT 1', ('jobs/' + job.name,)).fetchone()
                   for job in jobs)

    def save(self, identity, state):
        value = {'version': 1, 'id': identity, 'state': state, 'baselines': self.baselines()}
        temporary = self.record.with_name(self.record.name + '.new')
        with open(temporary, 'w') as stream:
            os.fchmod(stream.fileno(), 0o600)
            json.dump(value, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, self.record)
        self.known = value['baselines']

    def remember(self):
        """Record baselines made since the start, so losing one is noticed."""
        if self.known is not None and self.known != self.baselines():
            self.save(json.loads(self.record.read_bytes())['id'], 'bound')

    def bind(self, *, adopt=False):
        """Return whether both sides are bound. adopt is a person's or the
        installer's explicit statement that these two belong together."""
        mine = json.loads(self.record.read_bytes()) if self.record.exists() else None
        history = bool((self.work / 'scheduler.sqlite').exists() or self.baselines())
        if not self.database.is_file():
            if mine or history:
                raise SchedulerError('the work directory has history but its queue database is missing. Restore or mount the original queue')
            raise SchedulerError('the queue is not initialized')
        with closing(self.connect()) as db:
            if self.baselines() and not (self.work / 'scheduler.sqlite').exists():
                raise SchedulerError('the scheduler database is missing. Restore it from a backup')
            row = db.execute('SELECT id FROM coordinator').fetchone()
            owner = row[0] if row else None
            if mine:
                if owner != mine['id'] and not (owner is None and mine['state'] == 'binding'):
                    raise SchedulerError('this queue and work directory belong to different installations. Restore the original pair')
                missing = sorted(set(mine['baselines']) - set(self.baselines()))
                if missing:
                    raise SchedulerError('the saved history is missing for: ' + ', '.join(missing) + '. Restore it from a backup')
                if mine['state'] == 'bound' and not (self.work / 'scheduler.sqlite').exists():
                    raise SchedulerError('the scheduler database is missing. Restore it from a backup')
            elif owner is not None:
                raise SchedulerError('this queue belongs to another work directory. Starting with a new one could bring back deleted files')
            else:
                used = db.execute('SELECT 1 FROM transfers LIMIT 1').fetchone() is not None
                if used and not history:
                    raise SchedulerError('this queue already has history but the work directory is empty. Use the original work directory')
                if history and not adopt and not self.worked_together(db):
                    return False
            identity = mine['id'] if mine else uuid.uuid4().hex
            if owner is None:
                self.save(identity, 'binding')
                with db:
                    db.execute('INSERT INTO coordinator VALUES (?)', (identity,))
            # Created here so its later absence always means loss.
            (self.work / 'scheduler.sqlite').touch(mode=0o600)
            self.save(identity, 'bound')
        return True


def main():
    parser = argparse.ArgumentParser(
        description="automatically run sync cycles from device change notices"
    )
    parser.add_argument("--queue", type=Path, required=True)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument('--controls', type=Path)
    parser.add_argument("--auto-approve-deletions", action="append", default=[], metavar="COLLECTION",
                        help="apply deletion batches for this collection without review; "
                             "deleted files stay in trash for 30 days")
    parser.add_argument('--ignore-oversized', action='store_true', help='Persistently exclude paths exceeding 600 MB; keep local copies')
    parser.add_argument("--collection", action="append", dest="collections")
    parser.add_argument("--timeout", type=int, default=3600)
    parser.add_argument("--interval", type=float, default=0.5)
    parser.add_argument("--debounce", type=float, default=0.5)
    parser.add_argument("--adopt", action="store_true",
                        help="with bind: state that this existing queue and work directory belong together")
    parser.add_argument("command", choices=("once", "run", "bind"),
                        help="bind only checks and records which work directory owns the queue")
    args = parser.parse_args()
    if args.collections is None:
        args.collections = ["downloads", "pictures", "documents"]
    if args.timeout < 1 or args.timeout > 21600:
        parser.error("--timeout must be between 1 and 21600 seconds")
    if args.interval < 0.2 or args.interval > 60:
        parser.error("--interval must be between 0.2 and 60 seconds")
    if args.debounce < 0 or args.debounce > 60:
        parser.error("--debounce must be between 0 and 60 seconds")

    binding = WorkBinding(args.queue, args.work)
    try:
        binding.lock()
        if not binding.bind(adopt=args.adopt):
            print(json.dumps({"status": "unconfirmed", "error": "This queue and work directory were used before, but "
                              "nothing proves they belong together. Run the installer's repair to confirm them."}), flush=True)
    except (SchedulerError, OSError, ValueError, KeyError, sqlite3.Error) as error:
        binding.close()
        raise SystemExit(f"error: {error}") from error
    if args.command == "bind":
        binding.close()
        return

    scheduler = None
    try:
        scheduler = Scheduler(
            LocalTransport(Queue(args.queue)), args.work,
            args.collections, args.timeout, args.controls, args.ignore_oversized, args.auto_approve_deletions,
        )
        next_laptop_probe = 0
        laptop_available_until = 0
        while True:
            scheduler.receive_events(0 if args.command == "once" else args.debounce)
            ready = scheduler.ready()
            relay = scheduler.transport.queue.phone_relay
            if (relay.root / 'status.json').exists():
                relay.set_paused(scheduler.paused)
            if ready and (relay.root / 'status.json').exists():
                try:
                    laptop = json.loads((scheduler.controls / 'management.json').read_bytes()).get('laptop')
                except (OSError, ValueError):
                    laptop = None
                now = time.time()
                reported = (laptop and laptop.get('received_at', 0) > now - 180
                            and laptop.get('report', {}).get('running'))
                if not reported and now >= laptop_available_until:
                    # Phone staging runs independently in the queue worker.
                    # Avoid issuing inspection jobs while a known laptop is away.
                    if now >= next_laptop_probe:
                        next_laptop_probe = now + 300
                        try:
                            Coordinator(scheduler.transport, scheduler.work, ready[0], args.timeout).request(
                                'laptop', 'ping', {}, timeout=25, lifetime=25)
                        except (AutomationError, CloudError, QueueError, OSError):
                            pass
                        else:
                            laptop_available_until = time.time() + 180
                    if now >= laptop_available_until:
                        ready = []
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
                        "ignored_large_files": report.get("ignored_large_files", []),
                    }, sort_keys=True), flush=True)
                    delay = report_delay(report["status"])
                    if report["status"] == "converged":
                        scheduler.complete_paths(collection, paths)
                    elif delay is None:
                        scheduler.defer_blocked(collection, paths, report)
                    else:
                        scheduler.delay_paths(collection, paths, delay)
                except (
                    AutomationError, CloudError, QueueError, OSError,
                    sqlite3.Error,
                ) as error:
                    scheduler.recover_failure(collection, paths, error)
                    print(json.dumps({
                        "status": "retrying", "collection": collection,
                        "error": str(error), "paths": len(paths),
                    }, sort_keys=True), flush=True)
            if reports:
                binding.remember()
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
        binding.close()


if __name__ == "__main__":
    main()
