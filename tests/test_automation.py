import hashlib
import json
import os
import sqlite3
import tempfile
import time
import unittest
import uuid
from contextlib import closing, contextmanager
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from unittest.mock import patch

from automation import (
    AutomationError, Coordinator, LocalTransport, migrate_baseline_policy,
)
from bridge_client import digest
from device_agent import (
    Agent, AgentError, ChangeWatcher, MultiAgent,
    RootIdentityChanged,
    event_summary, load_config, load_job, policy, transfer_activity,
)
from queue_worker import DEFAULT_DEVICES, Queue


class MemoryNetwork:
    def __init__(self):
        self.queues = {}

    def send(self, source, destination, file, relative):
        content = Path(file).read_bytes()
        manifest = {
            "version": 1,
            "id": uuid.uuid4().hex,
            "source": source,
            "destination": destination,
            "path": relative,
            "size": len(content),
            "sha256": hashlib.sha256(content).hexdigest(),
        }
        self.queues.setdefault(destination, []).append((manifest, content))
        return manifest


class MemoryClient:
    def __init__(self, network):
        self.network = network

    def send(self, source, destination, file, relative_path=None):
        return self.network.send(source, destination, file, relative_path)

    def send_many(self, source, destination, files):
        return [
            self.network.send(source, destination, file, relative_path)
            for file, relative_path, _ in files
        ]

    def fetch_index(self, device):
        return [manifest for manifest, _ in self.network.queues.get(device, [])]

    def receive(self, device, directory, manifests=None):
        transfers = self.network.queues.pop(device, [])
        received = 0
        total = 0
        directory = Path(directory)
        for manifest, content in transfers:
            target = directory.joinpath(*PurePosixPath(manifest["path"]).parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists() and target.read_bytes() == content:
                continue
            target.write_bytes(content)
            received += 1
            total += len(content)
        return {
            "received_files": received,
            "received_bytes": total,
            "already_present_files": len(transfers) - received,
            "conflict_files": 0,
            "acknowledged_files": len(transfers),
        }


class FailingClient(MemoryClient):
    def send(self, source, destination, file, relative_path=None):
        raise OSError("offline")

    def send_many(self, source, destination, files):
        raise OSError("offline")


class PumpingTransport:
    def __init__(self, network, agents):
        self.network = network
        self.agents = agents

    def send(self, source, destination, file, relative):
        return self.network.send(source, destination, file, relative)

    def manifests(self, destination, **_):
        for agent in self.agents:
            agent.process_once()
        return [manifest for manifest, _ in self.network.queues.get(destination, [])]

    def receive(self, manifest, destination, *, acknowledge=True):
        transfers = self.network.queues.get(manifest["destination"], [])
        for index, (candidate, content) in enumerate(transfers):
            if candidate["id"] == manifest["id"]:
                destination = Path(destination)
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(content)
                if acknowledge:
                    del transfers[index]
                return destination
        raise AssertionError("result transfer missing")

    def acknowledge(self, manifest):
        transfers = self.network.queues.get(manifest["destination"], [])
        for index, (candidate, _) in enumerate(transfers):
            if candidate["id"] == manifest["id"]:
                del transfers[index]
                return
        raise AssertionError("result transfer missing")


class JobValidationTest(unittest.TestCase):
    def test_policy_migration_only_adds_exclusions(self):
        snapshot = {
            "version": 1,
            "device": "laptop",
            "collection": "pictures",
            "root": "/pictures",
            "summary": {
                "files": 2, "directories": 0, "bytes": 5,
                "ignored_symlinks": 0, "ignored_specials": 0,
                "ignored_mounts": 0,
            },
            "entries": [
                {
                    "path": "bad:name", "kind": "file", "size": 3,
                    "mtime_ns": 1, "sha256": hashlib.sha256(b"bad").hexdigest(),
                },
                {
                    "path": "keep", "kind": "file", "size": 2,
                    "mtime_ns": 1, "sha256": hashlib.sha256(b"ok").hexdigest(),
                },
            ],
        }

        migrated, removed = migrate_baseline_policy(
            snapshot, policy("pictures", ()), policy("pictures", ("*:*",))
        )

        self.assertEqual(removed, 1)
        self.assertEqual([item["path"] for item in migrated["entries"]], ["keep"])
        with self.assertRaisesRegex(AutomationError, "beyond adding exclusions"):
            migrate_baseline_policy(
                migrated, policy("pictures", ("*:*",)),
                policy("pictures", ()),
            )

    def test_job_is_targeted_and_expires(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "job.json"
            value = {
                "version": 1,
                "id": "1" * 32,
                "device": "laptop",
                "collection": "edge-test",
                "action": "ping",
                "created_at": 100,
                "expires_at": 200,
                "payload": {},
            }
            path.write_text(json.dumps(value), encoding="utf-8")
            self.assertEqual(load_job(path, "laptop", "edge-test", now=150), value)
            with self.assertRaisesRegex(AgentError, "not currently valid"):
                load_job(path, "laptop", "edge-test", now=201)
            with self.assertRaisesRegex(AgentError, "target"):
                load_job(path, "phone", "edge-test", now=150)

    def test_watcher_reports_managed_change_and_ignores_excluded_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            handler = SimpleNamespace(
                mode="direct", root=root, excludes=("signal-*.backup",)
            )
            watcher = ChangeWatcher({"documents": handler})
            try:
                (root / "signal-new.backup").write_text("ignored", encoding="utf-8")
                self.assertEqual(watcher.poll(), ([], set()))
                (root / "note.txt").write_text("managed", encoding="utf-8")
                changes, gaps = watcher.poll()
                self.assertEqual(gaps, set())
                self.assertEqual(changes, [{
                    "collection": "documents",
                    "path": "note.txt",
                    "action": "upsert",
                }])
            finally:
                watcher.close()

    def test_watcher_waits_for_local_change_without_polling(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            handler = SimpleNamespace(mode="direct", root=root, excludes=())
            watcher = ChangeWatcher({"downloads": handler})
            try:
                self.assertFalse(watcher.wait(0))
                (root / "new.txt").write_text("new", encoding="utf-8")
                self.assertTrue(watcher.wait(1))
                changes, gaps = watcher.poll()
                self.assertEqual(gaps, set())
                self.assertEqual(changes[-1]["path"], "new.txt")
            finally:
                watcher.close()

    def test_transfer_activity_distinguishes_idle_and_received_work(self):
        idle = {
            "processed": [],
            "received": {
                "received_files": 0,
                "already_present_files": 0,
                "conflict_files": 0,
                "acknowledged_files": 0,
            },
        }
        self.assertFalse(transfer_activity(idle))
        active = dict(idle)
        active["received"] = dict(idle["received"], received_files=1)
        self.assertTrue(transfer_activity(active))

    def test_restart_recovery_is_bounded_and_queues_only_changed_paths(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            root = base / "downloads"
            root.mkdir()
            (root / "same.txt").write_text("same", encoding="utf-8")
            (root / "changed.txt").write_text("old", encoding="utf-8")
            (root / "deleted.txt").write_text("delete", encoding="utf-8")
            config = base / "config.json"
            config.write_text(json.dumps({
                "version": 1,
                "device": "phone",
                "peer": "laptop",
                "collections": {
                    "downloads": {
                        "root": str(root), "mode": "direct", "exclude": [],
                    }
                },
            }), encoding="utf-8")
            work = base / "work"
            first = MultiAgent(
                load_config(config), work, MemoryClient(MemoryNetwork()),
                allow_apply=True,
            )
            try:
                snapshot = first.handlers["downloads"].scan()["snapshot"]
                first.refresh_path_index("downloads", snapshot)
            finally:
                first.close()

            (root / "changed.txt").write_text("new value", encoding="utf-8")
            (root / "deleted.txt").unlink()
            (root / "new.txt").write_text("new", encoding="utf-8")

            restarted = MultiAgent(
                load_config(config), work, MemoryClient(MemoryNetwork()),
                allow_apply=True,
            )
            try:
                for _ in range(20):
                    checked = restarted.recover_changes(limit=1)
                    self.assertLessEqual(checked, 1)
                    if restarted.agent_db.execute(
                        "SELECT count(*) FROM coverage_gaps"
                    ).fetchone()[0] == 0:
                        break
                else:
                    self.fail("bounded recovery did not finish")
                paths = {
                    row[0] for row in restarted.agent_db.execute(
                        "SELECT path FROM pending_path_changes"
                    )
                }
                self.assertEqual(paths, {"changed.txt", "deleted.txt", "new.txt"})
            finally:
                restarted.close()

    def test_restart_recovery_rotates_across_collections(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            collections = {}
            for name in ("documents", "downloads", "pictures"):
                root = base / name
                root.mkdir()
                (root / "changed.txt").write_text("old", encoding="utf-8")
                for number in range(5):
                    (root / f"same-{number}.txt").write_text(
                        "same", encoding="utf-8"
                    )
                collections[name] = {
                    "root": str(root), "mode": "direct", "exclude": [],
                }
            config = base / "config.json"
            config.write_text(json.dumps({
                "version": 1,
                "device": "laptop",
                "peer": "phone",
                "collections": collections,
            }), encoding="utf-8")
            work = base / "work"
            first = MultiAgent(
                load_config(config), work, MemoryClient(MemoryNetwork()),
                allow_apply=True,
            )
            try:
                for name in collections:
                    snapshot = first.handlers[name].scan()["snapshot"]
                    first.refresh_path_index(name, snapshot)
            finally:
                first.close()

            for name in collections:
                for path in (base / name).iterdir():
                    path.write_text(f"changed {name} {path.name}", encoding="utf-8")

            restarted = MultiAgent(
                load_config(config), work, MemoryClient(MemoryNetwork()),
                allow_apply=True,
            )
            try:
                self.assertEqual(restarted.recover_changes(limit=3), 3)
                rows = list(restarted.agent_db.execute(
                    "SELECT collection,path FROM pending_path_changes"
                ))
                self.assertEqual(
                    {collection for collection, _ in rows},
                    {"documents", "downloads", "pictures"},
                )
                self.assertEqual(len(rows), 3)
            finally:
                restarted.close()

    def test_terminal_scan_event_omits_snapshot_entries(self):
        response = {
            "job_id": "1" * 32,
            "action": "scan",
            "ok": True,
            "result": {
                "summary": {"files": 1},
                "snapshot": {"entries": [{"path": "large"}]},
            },
        }
        self.assertEqual(event_summary(response)["summary"], {"files": 1})
        self.assertNotIn("snapshot", event_summary(response))

    def test_agent_refuses_replaced_collection_root(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            root = base / "collection"
            root.mkdir()
            agent = Agent(
                device="laptop", peer="phone", collection="downloads",
                root=root, work=base / "work", quarantine=None,
                client=MemoryClient(MemoryNetwork()), mode="direct",
            )
            try:
                root.rename(base / "old-collection")
                root.mkdir()
                with self.assertRaisesRegex(AgentError, "identity changed"):
                    agent.scan()
            finally:
                agent.close()

    def test_multi_agent_rejects_stale_job_before_root_restart(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            root = base / "collection"
            root.mkdir()
            network = MemoryNetwork()
            config = base / "config.json"
            config.write_text(json.dumps({
                "version": 1,
                "device": "laptop",
                "peer": "phone",
                "collections": {
                    "downloads": {
                        "root": str(root),
                        "mode": "direct",
                        "exclude": [],
                    }
                },
            }), encoding="utf-8")
            agent = MultiAgent(
                load_config(config), base / "work", MemoryClient(network)
            )
            try:
                job_id = "1" * 32
                jobs = agent.inbox / "jobs"
                jobs.mkdir()
                (jobs / f"{job_id}.json").write_text(json.dumps({
                    "version": 1,
                    "id": job_id,
                    "device": "laptop",
                    "collection": "downloads",
                    "action": "scan",
                    "created_at": int(time.time()),
                    "expires_at": int(time.time()) + 60,
                    "payload": {},
                }), encoding="utf-8")
                root.rename(base / "old-collection")
                root.mkdir()

                with self.assertRaises(RootIdentityChanged):
                    agent.process_once()

                self.assertFalse((jobs / f"{job_id}.json").exists())
                self.assertTrue(agent.completed(job_id))
                transfers = network.queues["coordinator"]
                self.assertEqual(len(transfers), 1)
                response = json.loads(transfers[0][1])
                self.assertFalse(response["ok"])
                self.assertEqual(response["error"], "collection root identity changed")
            finally:
                agent.close()

    def test_pending_change_survives_agent_restart(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            root = base / "downloads"
            root.mkdir()
            config = base / "config.json"
            config.write_text(json.dumps({
                "version": 1,
                "device": "phone",
                "peer": "laptop",
                "collections": {
                    "downloads": {
                        "root": str(root),
                        "mode": "direct",
                        "exclude": [],
                    }
                },
            }), encoding="utf-8")
            network = MemoryNetwork()
            work = base / "work"
            agent = MultiAgent(
                load_config(config), work, FailingClient(network), allow_apply=True
            )
            try:
                agent.add_pending_changes([{
                    "collection": "downloads",
                    "path": "pending.txt",
                    "action": "upsert",
                }])
                with self.assertRaisesRegex(OSError, "offline"):
                    agent.publish_changes()
                self.assertEqual(
                    agent.agent_db.execute(
                        "SELECT path FROM pending_path_changes"
                    ).fetchone()[0],
                    "pending.txt",
                )
            finally:
                agent.close()

            restarted = MultiAgent(
                load_config(config), work, MemoryClient(network), allow_apply=True
            )
            try:
                events = restarted.publish_changes()
                self.assertEqual(
                    [event["collection"] for event in events], ["downloads"]
                )
                self.assertIsNone(restarted.agent_db.execute(
                    "SELECT path FROM pending_path_changes"
                ).fetchone())
            finally:
                restarted.close()


class LocalTransportTest(unittest.TestCase):
    def test_idle_manifest_reads_do_not_rewrite_indexes(self):
        with tempfile.TemporaryDirectory() as temporary:
            queue = Queue(Path(temporary) / "queue", shared_gid=os.getgid())
            transport = LocalTransport(queue)
            self.assertEqual(transport.manifests("coordinator"), [])
            indexes = list(queue.outgoing.glob("*/index.json"))
            before = {path: (path.stat().st_ino, path.stat().st_mtime_ns) for path in indexes}
            for _ in range(20):
                self.assertEqual(transport.manifests("coordinator"), [])
            self.assertEqual(
                {path: (path.stat().st_ino, path.stat().st_mtime_ns) for path in indexes},
                before,
            )

    def backlog(self, queue, count=3000):
        """Late answers to timed-out jobs, which nothing collects."""
        db = queue.connect()
        with db:
            db.executemany(
                """INSERT INTO transfers (id,source,destination,path,size,sha256,state)
                   VALUES (?,'agent-phone','coordinator',?,2,?,'ready')""",
                ((f"{n:032x}", f"results/{n:032x}.json", "0" * 64) for n in range(count)),
            )
        db.close()

    @contextmanager
    def database_work(self, queue):
        """Count SQLite's own steps, so any query plan that stays cheap passes."""
        connect, work = queue.connect, []

        def connection():
            db = connect()
            db.set_progress_handler(lambda: work.append(1), 10)
            return db

        with patch.object(queue, "connect", connection):
            yield work

    def assert_filtered_polls_stay_cheap(self, queue, transport, wanted):
        """A device polls every few seconds; a backlog must not make that slower."""
        with self.database_work(queue) as whole:
            backlog = len(transport.manifests("coordinator"))
        with self.database_work(queue) as filtered:
            self.assertEqual(transport.manifests("coordinator", prefix="events/"), [])
            self.assertEqual(transport.manifests("coordinator", path="results/none.json"), [])
            self.assertEqual(
                [item["path"] for item in transport.manifests("coordinator", path=wanted)], [wanted])
        self.assertGreater(len(whole), backlog // 10)
        self.assertLess(len(filtered), len(whole) // 20)
        return backlog

    def test_filtered_polls_do_not_walk_the_backlog(self):
        with tempfile.TemporaryDirectory() as temporary:
            queue = Queue(Path(temporary) / "queue", shared_gid=os.getgid())
            transport = LocalTransport(queue)
            self.backlog(queue)
            self.assertEqual(self.assert_filtered_polls_stay_cheap(
                queue, transport, f"results/{7:032x}.json"), 3000)

    def test_event_filter_matches_only_the_prefix_in_arrival_order(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            queue = Queue(root / "queue", shared_gid=os.getgid())
            transport = LocalTransport(queue)
            source = root / "value.json"
            source.write_text("{}")
            sent = {name: transport.send("agent-phone", "coordinator", source, name)
                    for name in ("events/z", "events", "events0", "events/a", "results/x", "events-old/a")}
            transport.send("coordinator", "agent-phone", source, "events/other")
            db = queue.connect()
            with db:
                db.execute("UPDATE transfers SET created_at='2020-01-01 00:00:00' WHERE path='events/z'")
            db.close()
            self.assertEqual(transport.manifests("coordinator", prefix="events/"),
                             [sent["events/z"], sent["events/a"]])
            transport.acknowledge(sent["events/z"])
            self.assertEqual(transport.manifests("coordinator", prefix="events/"), [sent["events/a"]])

    def test_queue_from_an_older_version_polls_cheaply_without_changing_rows(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            old = Queue(root / "queue", shared_gid=os.getgid())
            old.init()
            self.backlog(old)
            with closing(old.connect()) as db:
                # Older versions had none of the extra indexes.
                for (name,) in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='index' AND sql IS NOT NULL"
                ).fetchall():
                    db.execute(f'DROP INDEX "{name}"')
                before = [tuple(row) for row in db.execute("SELECT * FROM transfers ORDER BY id")]
            queue = Queue(root / "queue", shared_gid=os.getgid())
            self.assert_filtered_polls_stay_cheap(
                queue, LocalTransport(queue), f"results/{7:032x}.json")
            with closing(old.connect()) as db:
                self.assertEqual(
                    [tuple(row) for row in db.execute("SELECT * FROM transfers ORDER BY id")], before)

    def test_wait_collects_a_result_that_arrives_late_among_a_backlog(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            transport = LocalTransport(Queue(root / "queue", shared_gid=os.getgid()))
            self.backlog(transport.queue)
            coordinator = Coordinator(transport, root / "work", "downloads", timeout=30)
            job = coordinator.submit("phone", "ping", {})
            answer = root / "answer.json"
            answer.write_text(json.dumps({"version": 1, "job_id": job["id"], "device": "phone",
                                          "action": "ping", "ok": True, "result": {"pong": 1}}))
            polls = []

            def reconnect(_):
                polls.append(1)
                if len(polls) == 2:
                    # A device answers through a different process, like SFTP does.
                    LocalTransport(Queue(root / "queue", shared_gid=os.getgid())).send(
                        "agent-phone", "coordinator", answer, f"results/{job['id']}.json")

            with patch("automation.time.sleep", reconnect):
                self.assertEqual(coordinator.wait(job), {"pong": 1})
            self.assertEqual(len(polls), 2)
            self.assertEqual(transport.manifests("coordinator", path=f"results/{job['id']}.json"), [])
            self.assertEqual(len(transport.manifests("coordinator")), 3000)

    def test_control_endpoints_remain_indexed_after_ack(self):
        self.assertIn("agent-laptop", DEFAULT_DEVICES)
        self.assertIn("agent-phone", DEFAULT_DEVICES)
        self.assertIn("coordinator", DEFAULT_DEVICES)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            queue = Queue(root / "queue", shared_gid=os.getgid())
            transport = LocalTransport(queue)
            source = root / "result.json"
            source.write_text("{}\n", encoding="utf-8")
            manifest = transport.send(
                "agent-laptop", "coordinator", source, "results/test.json"
            )
            self.assertEqual(transport.manifests("coordinator"), [manifest])
            received = root / "received.json"
            transport.receive(manifest, received)
            self.assertEqual(received.read_bytes(), source.read_bytes())
            self.assertEqual(transport.manifests("coordinator"), [])
            index = json.loads(
                (queue.outgoing / "coordinator" / "index.json").read_text()
            )
            self.assertEqual(index, {"version": 1, "transfers": []})


class AutomatedCycleTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary.name)
        self.network = MemoryNetwork()
        self.agents = []
        initial = {
            "unchanged.txt": "same\n",
            "laptop-change.txt": "old laptop\n",
            "phone-change.txt": "old phone\n",
            "delete-on-laptop.txt": "delete laptop\n",
            "delete-on-phone.txt": "delete phone\n",
        }
        for device, peer in (("laptop", "phone"), ("phone", "laptop")):
            root = self.base / device / "collection"
            root.mkdir(parents=True)
            for name, content in initial.items():
                (root / name).write_text(content, encoding="utf-8")
            agent = Agent(
                device=device,
                peer=peer,
                collection="edge-test",
                root=root,
                work=self.base / device / "agent",
                quarantine=self.base / device / "quarantine",
                client=MemoryClient(self.network),
                allow_apply=True,
                allow_test_mutations=True,
            )
            self.agents.append(agent)
        self.coordinator = Coordinator(
            PumpingTransport(self.network, self.agents),
            self.base / "coordinator",
            "edge-test",
            timeout=5,
            max_delete_percent=100,
        )

    def tearDown(self):
        for agent in self.agents:
            agent.close()
        self.temporary.cleanup()

    def test_full_remote_cycle_converges_and_quarantines(self):
        baseline = self.coordinator.baseline()
        self.assertEqual(baseline["files"], 5)

        self.coordinator.mutate("laptop", [
            {"action": "write", "path": "laptop-change.txt", "content": "laptop changed\n"},
            {"action": "write", "path": "laptop-only.txt", "content": "only laptop\n"},
            {"action": "remove", "path": "delete-on-laptop.txt"},
            {"action": "mkdir", "path": "laptop-empty"},
        ])
        self.coordinator.mutate("phone", [
            {"action": "write", "path": "phone-change.txt", "content": "phone changed\n"},
            {"action": "write", "path": "phone-only.txt", "content": "only phone\n"},
            {"action": "remove", "path": "delete-on-phone.txt"},
            {"action": "mkdir", "path": "phone-empty"},
        ])

        result = self.coordinator.cycle(execute=True, confirm="edge-test")

        self.assertEqual(result["status"], "converged")
        self.assertEqual(result["summary"], {
            "conflict": 0,
            "mkdir": 2,
            "put": 4,
            "quarantine": 2,
            "unchanged": 1,
        })
        laptop = self.base / "laptop" / "collection"
        phone = self.base / "phone" / "collection"
        self.assertEqual(
            sorted((path.relative_to(laptop), path.read_bytes()) for path in laptop.rglob("*") if path.is_file()),
            sorted((path.relative_to(phone), path.read_bytes()) for path in phone.rglob("*") if path.is_file()),
        )
        plan_id = result["plan_id"]
        self.assertTrue(
            (self.base / "laptop" / "quarantine" / plan_id / "deleted" / "delete-on-phone.txt").is_file()
        )
        self.assertTrue(
            (self.base / "phone" / "quarantine" / plan_id / "deleted" / "delete-on-laptop.txt").is_file()
        )

        second = self.coordinator.cycle(execute=True, confirm="edge-test")
        self.assertEqual(second["status"], "converged")
        self.assertEqual(sum(second["summary"][name] for name in ("put", "mkdir", "quarantine", "conflict")), 0)

    def test_bootstrap_union_treats_one_sided_paths_as_additions(self):
        (self.base / "laptop" / "collection" / "laptop-only.txt").write_text(
            "laptop only\n", encoding="utf-8"
        )
        (self.base / "phone" / "collection" / "phone-only.txt").write_text(
            "phone only\n", encoding="utf-8"
        )

        bootstrap = self.coordinator.bootstrap_union(confirm="edge-test")
        self.assertEqual(bootstrap["laptop_only_paths"], 1)
        self.assertEqual(bootstrap["phone_only_paths"], 1)

        result = self.coordinator.cycle(execute=True, confirm="edge-test")
        self.assertEqual(result["status"], "converged")
        self.assertEqual(result["summary"]["put"], 2)
        self.assertEqual(
            (self.base / "phone" / "collection" / "laptop-only.txt").read_text(),
            "laptop only\n",
        )
        self.assertEqual(
            (self.base / "laptop" / "collection" / "phone-only.txt").read_text(),
            "phone only\n",
        )

    def test_agent_reuses_hashes_and_rehashes_changed_file(self):
        first = self.agents[0].scan()
        self.assertEqual(first["hashing"], {
            "hashed_files": 5,
            "reused_hashes": 0,
        })

        second = self.agents[0].scan()
        self.assertEqual(second["hashing"], {
            "hashed_files": 0,
            "reused_hashes": 5,
        })

        target = self.base / "laptop" / "collection" / "unchanged.txt"
        target.write_text("else\n", encoding="utf-8")
        third = self.agents[0].scan()
        self.assertEqual(third["hashing"], {
            "hashed_files": 1,
            "reused_hashes": 4,
        })
        db = sqlite3.connect(self.agents[0].state_path)
        try:
            self.assertEqual(
                db.execute("SELECT count(*) FROM snapshots").fetchone()[0], 2
            )
        finally:
            db.close()

        before = target.stat()
        cache = self.agents[0].agent_db
        with cache:
            cache.execute("DELETE FROM hash_cache WHERE path=?", ("unchanged.txt",))
        target.write_text("five\n", encoding="utf-8")
        os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))

        fourth = self.agents[0].scan()
        self.assertEqual(fourth["hashing"]["hashed_files"], 1)
        entry = next(
            item for item in fourth["snapshot"]["entries"]
            if item["path"] == "unchanged.txt"
        )
        self.assertEqual(entry["sha256"], hashlib.sha256(b"five\n").hexdigest())

    def test_exact_path_inspection_hashes_only_the_changed_file(self):
        self.agents[0].scan()
        target = self.base / "laptop" / "collection" / "unchanged.txt"
        target.write_text("targeted\n", encoding="utf-8")

        first = self.agents[0].inspect_paths(["unchanged.txt"])
        self.assertEqual(first["hashing"], {
            "hashed_files": 1,
            "reused_hashes": 0,
        })
        self.assertEqual([item["path"] for item in first["entries"]], [
            "unchanged.txt"
        ])

        second = self.agents[0].inspect_paths(["unchanged.txt"])
        self.assertEqual(second["hashing"], {
            "hashed_files": 0,
            "reused_hashes": 1,
        })


class MultiCollectionAuditTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary.name)
        self.network = MemoryNetwork()
        self.agents = []
        for device, peer in (("laptop", "phone"), ("phone", "laptop")):
            downloads = self.base / device / "downloads"
            pictures = self.base / device / "pictures"
            downloads.mkdir(parents=True)
            pictures.mkdir(parents=True)
            (downloads / "same.txt").write_text("same", encoding="utf-8")
            (pictures / "photo.jpg").write_text("photo", encoding="utf-8")
            (pictures / ".thumbnails").mkdir()
            (pictures / ".thumbnails" / f"{device}.cache").write_text(
                device, encoding="utf-8"
            )
            config_path = self.base / device / "config.json"
            config_path.write_text(json.dumps({
                "version": 1,
                "device": device,
                "peer": peer,
                "collections": {
                    "downloads": {
                        "root": str(downloads),
                        "mode": "read-only",
                        "exclude": [],
                    },
                    "pictures": {
                        "root": str(pictures),
                        "mode": "read-only",
                        "exclude": [".thumbnails"],
                    },
                },
            }), encoding="utf-8")
            self.agents.append(MultiAgent(
                load_config(config_path),
                self.base / device / "agent",
                MemoryClient(self.network),
                allow_apply=True,
                allow_test_mutations=True,
            ))
        self.transport = PumpingTransport(self.network, self.agents)

    def tearDown(self):
        for agent in self.agents:
            agent.close()
        self.temporary.cleanup()

    def test_routes_collections_excludes_cache_and_refuses_writes(self):
        downloads = Coordinator(
            self.transport, self.base / "coordinator", "downloads", timeout=5
        ).audit()
        pictures_coordinator = Coordinator(
            self.transport, self.base / "coordinator", "pictures", timeout=5
        )
        pictures = pictures_coordinator.audit()

        self.assertTrue(downloads["equal"])
        self.assertEqual(downloads["comparison"]["same_paths"], 1)
        self.assertTrue(pictures["equal"])
        self.assertEqual(pictures["comparison"]["same_paths"], 1)
        self.assertEqual(pictures["policy"]["exclude"], [".thumbnails"])
        with self.assertRaisesRegex(AutomationError, "test mutations require"):
            pictures_coordinator.mutate("phone", [
                {"action": "write", "path": "forbidden.txt", "content": "no"}
            ])
        self.assertFalse((self.base / "phone" / "pictures" / "forbidden.txt").exists())


class DirectCycleTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary.name)
        self.network = MemoryNetwork()
        self.agents = []
        for device, peer in (("laptop", "phone"), ("phone", "laptop")):
            root = self.base / device / "downloads"
            root.mkdir(parents=True)
            (root / "existing.txt").write_text("same", encoding="utf-8")
            self.agents.append(Agent(
                device=device,
                peer=peer,
                collection="downloads",
                root=root,
                work=self.base / device / "agent",
                quarantine=None,
                client=MemoryClient(self.network),
                allow_apply=True,
                allow_test_mutations=True,
                mode="direct",
            ))
        self.coordinator = Coordinator(
            PumpingTransport(self.network, self.agents),
            self.base / "coordinator",
            "downloads",
            timeout=5,
            max_delete_percent=100,
        )

    def tearDown(self):
        for agent in self.agents:
            agent.close()
        self.temporary.cleanup()

    def test_direct_cycle_syncs_then_unlinks_without_quarantine(self):
        self.coordinator.baseline()
        self.coordinator.mutate("laptop", [
            {"action": "write", "path": "_bridge_test/laptop.txt", "content": "laptop"}
        ])
        self.coordinator.mutate("phone", [
            {"action": "write", "path": "_bridge_test/phone.txt", "content": "phone"}
        ])
        first = self.coordinator.cycle(execute=True, confirm="downloads")
        self.assertEqual(first["status"], "converged")
        self.assertEqual(first["summary"]["put"], 2)

        self.coordinator.mutate("laptop", [
            {"action": "remove", "path": "_bridge_test/laptop.txt"}
        ])
        second = self.coordinator.cycle(execute=True, confirm="downloads")
        self.assertEqual(second["status"], "converged")
        self.assertEqual(second["summary"]["delete"], 1)
        self.assertEqual(second["applied"]["phone"]["applied"]["delete"], 1)
        self.assertFalse(
            (self.base / "phone" / "downloads" / "_bridge_test/laptop.txt").exists()
        )
        self.assertFalse((self.base / "laptop" / "quarantine").exists())
        self.assertFalse((self.base / "phone" / "quarantine").exists())

        third = self.coordinator.cycle(execute=True, confirm="downloads")
        self.assertEqual(third["summary"]["put"], 0)
        self.assertEqual(third["summary"]["delete"], 0)

        coordinator = self.base / "coordinator/collections/downloads"
        self.assertEqual(list((coordinator / "jobs").glob("*.json")), [])
        self.assertEqual(list((coordinator / "results").rglob("*.json")), [])
        for agent in self.agents:
            self.assertEqual(list(agent.results.glob("*.json")), [])
            staging = agent.inbox / "staging"
            self.assertEqual(list(staging.iterdir()) if staging.exists() else [], [])
        self.assertFalse(any(
            (path / "state.sqlite").exists()
            for path in (coordinator / "runs").iterdir()
        ))

    def test_direct_cycle_continues_large_changes_in_batches(self):
        self.coordinator.max_batch_bytes = 5
        self.coordinator.max_batch_files = 1
        self.coordinator.baseline()
        laptop = self.base / "laptop/downloads"
        (laptop / "one.txt").write_text("1111", encoding="utf-8")
        (laptop / "two.txt").write_text("2222", encoding="utf-8")

        first = self.coordinator.cycle(execute=True, confirm="downloads")
        self.assertEqual(first["status"], "partial")
        self.assertEqual(first["verified"], {
            "operations": 1, "files": 1, "bytes": 4,
        })
        self.assertEqual(first["deferred"], {
            "operations": 1, "files": 1, "bytes": 4,
        })
        (laptop / "one.txt").write_text("aaaa", encoding="utf-8")

        second = self.coordinator.cycle(execute=True, confirm="downloads")
        self.assertEqual(second["status"], "partial")
        self.assertEqual(second["summary"]["conflict"], 0)

        third = self.coordinator.cycle(execute=True, confirm="downloads")
        self.assertEqual(third["status"], "converged")
        self.assertEqual((self.base / "phone/downloads/one.txt").read_text(), "aaaa")
        self.assertEqual((self.base / "phone/downloads/two.txt").read_text(), "2222")

    def test_direct_cycle_blocks_one_file_larger_than_the_queue_budget(self):
        self.coordinator.max_batch_bytes = 3
        self.coordinator.baseline()
        laptop = self.base / "laptop/downloads"
        (laptop / "large.txt").write_text("1234", encoding="utf-8")

        result = self.coordinator.cycle(execute=True, confirm="downloads")

        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["blocked"]["paths"], ["large.txt"])
        self.assertFalse((self.base / "phone/downloads/large.txt").exists())

    def seed_files(self, count):
        for number in range(count):
            for device in ("laptop", "phone"):
                path = self.base / device / "downloads" / f"seed-{number:03}.txt"
                path.write_text(f"seed {number}\n", encoding="utf-8")

    def test_phone_deletion_propagates_to_laptop(self):
        self.coordinator.baseline()
        target = self.base / "phone/downloads/existing.txt"
        target.unlink()

        report = self.coordinator.cycle(execute=True, confirm="downloads")

        self.assertEqual(report["status"], "converged")
        self.assertEqual(report["summary"]["delete"], 1)
        self.assertFalse((self.base / "laptop/downloads/existing.txt").exists())

    def test_same_deletion_on_both_devices_needs_no_operation(self):
        self.coordinator.baseline()
        for device in ("laptop", "phone"):
            (self.base / device / "downloads/existing.txt").unlink()

        report = self.coordinator.cycle(execute=True, confirm="downloads")

        self.assertEqual(report["status"], "converged")
        self.assertEqual(report["summary"]["delete"], 0)

    def test_excluded_deletion_is_not_propagated(self):
        for device, agent in zip(("laptop", "phone"), self.agents):
            (self.base / device / "downloads/ignored.txt").write_text(
                "ignored\n", encoding="utf-8"
            )
            agent.excludes = ("ignored.txt",)
            agent.policy = policy("downloads", agent.excludes)
        self.coordinator.baseline()
        (self.base / "laptop/downloads/ignored.txt").unlink()

        report = self.coordinator.cycle(execute=True, confirm="downloads")

        self.assertEqual(report["status"], "converged")
        self.assertEqual(report["summary"]["delete"], 0)
        self.assertTrue((self.base / "phone/downloads/ignored.txt").exists())

    def test_exact_delete_limits_are_allowed(self):
        self.seed_files(100)
        self.coordinator.max_delete_entries = 100
        self.coordinator.max_delete_percent = 100
        self.coordinator.baseline()
        laptop = self.base / "laptop/downloads"
        for path in sorted(laptop.glob("seed-*.txt")):
            path.unlink()

        report = self.coordinator.cycle(execute=True, confirm="downloads")

        self.assertEqual(report["status"], "converged")
        self.assertEqual(report["summary"]["delete"], 100)

    def test_delete_percent_limit_and_exact_approval(self):
        self.seed_files(9)
        self.coordinator.max_delete_percent = 10
        self.coordinator.baseline()
        laptop = self.base / "laptop/downloads"
        (laptop / "seed-000.txt").unlink()

        allowed = self.coordinator.cycle(execute=True, confirm="downloads")

        self.assertEqual(allowed["status"], "converged")
        self.assertEqual(allowed["summary"]["delete"], 1)

        for name in ("seed-001.txt", "seed-002.txt"):
            (laptop / name).unlink()
        blocked = self.coordinator.cycle(execute=True, confirm="downloads")

        self.assertEqual(blocked["status"], "approval-required")
        self.assertEqual(blocked["deletion_guard"]["delete_entries"], 2)
        self.assertTrue((self.base / "phone/downloads/seed-001.txt").exists())
        pending = self.coordinator.pending_deletions()
        self.assertEqual(pending["plan_id"], blocked["plan_id"])
        with self.assertRaisesRegex(AutomationError, "exactly match"):
            self.coordinator.approve_deletions(blocked["plan_id"], "wrong")

        approved = self.coordinator.approve_deletions(
            blocked["plan_id"], blocked["plan_id"]
        )
        self.assertEqual(
            approved["expires_at"] - approved["approved_at"], 86400
        )
        applied = self.coordinator.cycle(execute=True, confirm="downloads")

        self.assertEqual(applied["status"], "converged")
        self.assertEqual(applied["summary"]["delete"], 2)
        self.assertFalse((self.base / "phone/downloads/seed-001.txt").exists())
        self.assertEqual(self.coordinator.pending_deletions()["status"], "none")
        with self.assertRaisesRegex(AutomationError, "no pending"):
            self.coordinator.approve_deletions(
                blocked["plan_id"], blocked["plan_id"]
            )

    def test_over_count_delete_blocks_without_writing(self):
        self.seed_files(101)
        self.coordinator.max_delete_entries = 100
        self.coordinator.max_delete_percent = 100
        self.coordinator.baseline()
        laptop = self.base / "laptop/downloads"
        for path in sorted(laptop.glob("seed-*.txt")):
            path.unlink()

        report = self.coordinator.cycle(execute=True, confirm="downloads")

        self.assertEqual(report["status"], "approval-required")
        self.assertEqual(report["deletion_guard"]["delete_entries"], 101)
        self.assertEqual(
            len(list((self.base / "phone/downloads").glob("seed-*.txt"))), 101
        )

    def test_one_approval_across_device_inspection_and_recovery_chunks(self):
        from scheduler import Scheduler
        self.seed_files(205)
        c = self.coordinator
        c.baseline()
        scheduler = Scheduler(c.transport, c.work, ['downloads'])
        self.addCleanup(scheduler.close)
        paths = [f"seed-{number:03}.txt" for number in range(205)]
        for path in paths:
            (self.agents[0].root / path).unlink()
        scheduler.schedule_paths('downloads', [{'path': p, 'action': 'delete'} for p in paths], 0)
        self.assertEqual(scheduler.next_paths('downloads'), paths)
        held = c.cycle(execute=True, confirm='downloads', paths=paths)
        self.assertEqual(held['status'], 'approval-required')
        self.assertEqual(held['deletion_guard']['delete_entries'], 205)
        self.assertEqual(len(c.pending_deletions()['deletions']), 205)
        scheduler.schedule_paths('downloads', [{'path': 'existing.txt', 'action': 'delete'}], 0)
        (self.agents[0].root / 'existing.txt').unlink()
        c.approve_deletions(held['plan_id'], held['plan_id'], expected_hash=held['plan_sha256'])
        self.assertEqual(scheduler.next_paths('downloads'), paths)
        report = c.cycle(execute=True, confirm='downloads', paths=paths)
        self.assertEqual(report['status'], 'converged')
        self.assertEqual(report['verified']['paths'], 205)
        self.assertEqual(len(report['trash_recovery']['laptop']), 205)
        self.assertTrue((self.agents[1].root / 'existing.txt').exists())
        scheduler.complete_paths('downloads', paths)
        self.assertEqual(scheduler.next_paths('downloads'), ['existing.txt'])

    def test_edit_on_second_page_invalidates_whole_review(self):
        self.seed_files(201)
        c = self.coordinator
        c.baseline()
        paths = [f"seed-{number:03}.txt" for number in range(201)]
        for path in paths:
            (self.agents[0].root / path).unlink()
        held = c.cycle(execute=True, confirm='downloads', paths=paths)
        c.approve_deletions(held['plan_id'], held['plan_id'], expected_hash=held['plan_sha256'])
        changed = self.agents[1].root / paths[-1]
        changed.write_text('keep this edit')
        report = c.cycle(execute=True, confirm='downloads', paths=paths)
        self.assertEqual(report['status'], 'approval-stale')
        self.assertTrue(all((self.agents[1].root / p).exists() for p in paths))
        self.assertEqual(changed.read_text(), 'keep this edit')

    def test_incremental_delete_batch_keeps_the_existing_guard(self):
        self.seed_files(101)
        self.coordinator.max_delete_entries = 100
        self.coordinator.max_delete_percent = 100
        self.coordinator.baseline()
        laptop = self.base / "laptop/downloads"
        paths = [f"seed-{number:03}.txt" for number in range(101)]
        for path in paths:
            (laptop / path).unlink()

        report = self.coordinator.cycle(
            execute=True, confirm="downloads", paths=paths,
        )

        self.assertEqual(report["status"], "approval-required")
        self.assertEqual(report["deletion_guard"]["delete_entries"], 101)
        self.assertEqual(
            len(list((self.base / "phone/downloads").glob("seed-*.txt"))), 101
        )

    def test_changed_snapshot_invalidates_approved_delete(self):
        self.seed_files(9)
        self.coordinator.max_delete_percent = 10
        self.coordinator.baseline()
        laptop = self.base / "laptop/downloads"
        (laptop / "seed-000.txt").unlink()
        (laptop / "seed-001.txt").unlink()
        blocked = self.coordinator.cycle(execute=True, confirm="downloads")
        self.coordinator.approve_deletions(
            blocked["plan_id"], blocked["plan_id"]
        )
        (self.base / "phone/downloads/new-after-approval.txt").write_text(
            "changed\n", encoding="utf-8"
        )

        stale = self.coordinator.cycle(execute=True, confirm="downloads")

        self.assertEqual(stale["status"], "approval-stale")
        self.assertTrue((self.base / "phone/downloads/seed-000.txt").exists())
        self.assertEqual(self.coordinator.pending_deletions()["status"], "none")

    def test_blocked_delete_waits_without_baseline_but_checks_it_after_approval(self):
        self.seed_files(9)
        self.coordinator.max_delete_percent = 10
        self.coordinator.baseline()
        laptop = self.base / "laptop/downloads"
        for name in ("seed-000.txt", "seed-001.txt"):
            (laptop / name).unlink()
        blocked = self.coordinator.cycle(execute=True, confirm="downloads")
        self.coordinator.baseline_path.unlink()

        waiting = self.coordinator.cycle(execute=True, confirm="downloads")

        self.assertEqual(waiting["status"], "approval-required")
        self.assertEqual(waiting["plan_id"], blocked["plan_id"])
        self.coordinator.approve_deletions(blocked["plan_id"], blocked["plan_id"])
        with self.assertRaisesRegex(AutomationError, "cannot read baseline"):
            self.coordinator.cycle(execute=True, confirm="downloads")
        self.assertTrue((self.base / "phone/downloads/seed-000.txt").exists())

    def test_deletion_approval_expires_after_twenty_four_hours(self):
        self.seed_files(9)
        self.coordinator.max_delete_percent = 10
        self.coordinator.baseline()
        laptop = self.base / "laptop/downloads"
        (laptop / "seed-000.txt").unlink()
        (laptop / "seed-001.txt").unlink()
        blocked = self.coordinator.cycle(execute=True, confirm="downloads")
        self.coordinator.approve_deletions(
            blocked["plan_id"], blocked["plan_id"], now=100
        )

        pending = self.coordinator.load_pending_deletion()
        state, _ = self.coordinator.approval_state(pending, now=86500)

        self.assertEqual(state, "expired")
        self.assertEqual(
            self.coordinator.pending_deletions(now=86500)["status"],
            "approval-expired",
        )


if __name__ == "__main__":
    unittest.main()
