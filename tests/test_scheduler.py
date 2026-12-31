import hashlib
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from automation import AutomationError, Coordinator, LocalTransport
from queue_worker import Queue
from cloud import CloudError, file_digest
from device_agent import MultiAgent, load_config
from scheduler import (
    Scheduler, SchedulerError, report_delay, validate_event,
)
from tests.test_automation import MemoryClient, MemoryNetwork, PumpingTransport


class SchedulerTest(unittest.TestCase):
    def test_change_event_survives_crash_after_commit_before_ack(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            transport = LocalTransport(Queue(base / "queue", shared_gid=os.getgid()))
            event = self.event()
            event["created_at"] = int(time.time())
            payload = base / "event.json"
            payload.write_text(json.dumps(event))
            transport.send("agent-phone", "coordinator", payload,
                           f"events/phone/downloads/{event['id']}.json")
            pid = os.fork()
            if pid == 0:
                scheduler = Scheduler(transport, base / "work", ["downloads"])
                transport.acknowledge = lambda *args: os._exit(18)
                scheduler.receive_events()
                os._exit(99)
            _, status = os.waitpid(pid, 0)
            self.assertEqual(os.waitstatus_to_exitcode(status), 18)
            restarted = Scheduler(transport, base / "work", ["downloads"])
            try:
                self.assertEqual(restarted.next_paths("downloads"), ["photo.jpg"])
                self.assertEqual(restarted.receive_events(), {"downloads"})
                self.assertEqual(restarted.next_paths("downloads"), ["photo.jpg"])
                self.assertEqual(transport.manifests("coordinator"), [])
            finally:
                restarted.close()

    def test_event_is_received_while_unclaimed_results_stay_untouched(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            transport = LocalTransport(Queue(base / "queue", shared_gid=os.getgid()))
            payload = base / "payload.json"
            payload.write_text("{}")
            late = [transport.send("agent-phone", "coordinator", payload, f"results/{n}.json")
                    for n in range(3)]
            scheduler = Scheduler(transport, base / "work", ["downloads"])
            try:
                self.assertEqual(scheduler.receive_events(), set())
                event = self.event()
                event["created_at"] = int(time.time())
                payload.write_text(json.dumps(event))
                # A device upload is ingested by the separate queue service.
                LocalTransport(Queue(base / "queue", shared_gid=os.getgid())).send(
                    "agent-phone", "coordinator", payload, f"events/phone/downloads/{event['id']}.json")
                self.assertEqual(scheduler.receive_events(), {"downloads"})
                self.assertEqual(scheduler.next_paths("downloads"), ["photo.jpg"])
                self.assertEqual(scheduler.receive_events(), set())
                self.assertCountEqual(transport.manifests("coordinator"), late)
            finally:
                scheduler.close()

    def test_invalid_event_is_retained_without_blocking_valid_work(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            transport = LocalTransport(Queue(base / "queue", shared_gid=os.getgid()))
            event = self.event()
            event["created_at"] = int(time.time())
            invalid = dict(event, device="laptop")
            payload = base / "event.json"
            payload.write_text(json.dumps(invalid))
            manifest = transport.send("agent-phone", "coordinator", payload,
                           f"events/phone/downloads/{event['id']}.json")
            payload.write_text(json.dumps(event))
            transport.send("agent-phone", "coordinator", payload,
                           f"events/phone/downloads/{event['id']}.json")
            scheduler = Scheduler(transport, base / "work", ["downloads"])
            try:
                self.assertEqual(scheduler.receive_events(), {"downloads"})
                self.assertEqual(scheduler.next_paths("downloads"), ["photo.jpg"])
                self.assertEqual(transport.manifests("coordinator"), [])
                kept = scheduler.events / "rejected" / f"{manifest['id']}.json"
                self.assertEqual(json.loads(kept.read_text()), invalid)
                self.assertEqual(scheduler.db.execute("SELECT count(*) FROM rejected_events").fetchone()[0], 1)
            finally:
                scheduler.close()

    def test_old_queued_event_remains_valid_after_long_offline_period(self):
        self.assertEqual(
            validate_event(self.event(), self.manifest(), {"downloads"}, now=200000),
            ("downloads", [{"path": "photo.jpg", "action": "upsert"}]),
        )

    def test_change_event_survives_crash_before_pending_commit(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            queue = Queue(base / "queue", shared_gid=os.getgid())
            transport = LocalTransport(queue)
            event = self.event()
            event["created_at"] = int(time.time())
            payload = base / "event.json"
            payload.write_text(json.dumps(event))
            transport.send("agent-phone", "coordinator", payload,
                           f"events/phone/downloads/{event['id']}.json")
            pid = os.fork()
            if pid == 0:
                scheduler = Scheduler(transport, base / "work", ["downloads"])
                scheduler.schedule_paths = lambda *args: os._exit(17)
                scheduler.receive_events()
                os._exit(99)
            _, status = os.waitpid(pid, 0)
            self.assertEqual(os.waitstatus_to_exitcode(status), 17)
            self.assertEqual(len(transport.manifests("coordinator")), 1)
            restarted = Scheduler(transport, base / "work", ["downloads"])
            try:
                self.assertEqual(restarted.receive_events(), {"downloads"})
                self.assertEqual(restarted.next_paths("downloads"), ["photo.jpg"])
                self.assertEqual(transport.manifests("coordinator"), [])
            finally:
                restarted.close()

    def test_pending_commit_failure_keeps_the_event_for_retry(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            transport = LocalTransport(Queue(base / "queue", shared_gid=os.getgid()))
            event = self.event()
            event["created_at"] = int(time.time())
            payload = base / "event.json"
            payload.write_text(json.dumps(event))
            transport.send("agent-phone", "coordinator", payload,
                           f"events/phone/downloads/{event['id']}.json")
            scheduler = Scheduler(transport, base / "work", ["downloads"])
            try:
                with patch.object(scheduler, "schedule_paths", side_effect=OSError("disk full")):
                    with self.assertRaisesRegex(OSError, "disk full"):
                        scheduler.receive_events()
                self.assertEqual(len(transport.manifests("coordinator")), 1)
                self.assertEqual(scheduler.receive_events(), {"downloads"})
                self.assertEqual(scheduler.next_paths("downloads"), ["photo.jpg"])
            finally:
                scheduler.close()

    def test_unfinished_copy_remains_pending_then_retries_soon(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            source = base / "example.pdf"
            source.write_bytes(b"copy in progress")
            before = source.stat()
            source.write_bytes(b"completed copy with different contents")
            with self.assertRaisesRegex(CloudError, "source changed while hashing:") as failure:
                file_digest(source, before)

            error = AutomationError(f"phone inspect-paths failed: {failure.exception}")
            scheduler = Scheduler(object(), base / "coordinator", ["downloads"])
            try:
                scheduler.schedule_paths("downloads", ["example.pdf"], 0)
                with patch("scheduler.time.time", return_value=1000):
                    scheduler.recover_failure("downloads", ["example.pdf"], error)
            finally:
                scheduler.close()

            restarted = Scheduler(object(), base / "coordinator", ["downloads"])
            try:
                self.assertEqual(restarted.pending(), ["downloads"])
                # Not a busy loop, and not a wait the person would notice.
                self.assertEqual(restarted.ready(now=1001), [])
                self.assertEqual(restarted.ready(now=1030), ["downloads"])
                self.assertEqual(restarted.next_paths("downloads", now=1030), ["example.pdf"])
                digest, _ = file_digest(source, source.stat())
                self.assertEqual(digest, hashlib.sha256(source.read_bytes()).hexdigest())
            finally:
                restarted.close()

    def test_approval_reports_keep_collection_pending(self):
        for status in ("approval-required", "approval-expired", "approval-stale", "partial"):
            with self.subTest(status=status):
                self.assertGreater(report_delay(status), 0)
        # Only a person can finish these, so checking often would just use CPU.
        for status in ("approval-required", "approval-expired"):
            self.assertGreaterEqual(report_delay(status), 10)
        self.assertIsNone(report_delay("converged"))

    def event(self):
        return {
            "version": 2,
            "id": "a" * 32,
            "device": "phone",
            "collection": "downloads",
            "created_at": 100,
            "changes": [{"path": "photo.jpg", "action": "upsert"}],
        }

    def manifest(self):
        return {
            "version": 1,
            "id": "a" * 32,
            "source": "agent-phone",
            "destination": "coordinator",
            "path": f"events/phone/downloads/{'a' * 32}.json",
            "size": 1,
            "sha256": hashlib.sha256(b"x").hexdigest(),
        }

    def test_valid_event_is_routed_to_collection(self):
        self.assertEqual(
            validate_event(self.event(), self.manifest(), {"downloads"}, now=100),
            ("downloads", [{"path": "photo.jpg", "action": "upsert"}]),
        )

    def test_v12_event_is_safely_consumed_without_scheduling_a_full_scan(self):
        event = self.event()
        event["version"] = 1
        event.pop("changes")
        self.assertEqual(
            validate_event(event, self.manifest(), {"downloads"}, now=100),
            ("downloads", []),
        )

    def test_wrong_source_and_unknown_collection_are_rejected(self):
        manifest = self.manifest()
        manifest["source"] = "agent-laptop"
        with self.assertRaisesRegex(SchedulerError, "route"):
            validate_event(self.event(), manifest, {"downloads"}, now=100)
        with self.assertRaisesRegex(SchedulerError, "target"):
            validate_event(self.event(), self.manifest(), {"pictures"}, now=100)

    def test_pending_collection_survives_restart_and_keeps_priority(self):
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            scheduler = Scheduler(
                object(), work, ["downloads", "pictures", "documents"]
            )
            scheduler.schedule_paths("documents", ["z.txt"], 1)
            scheduler.schedule_paths("downloads", ["a.txt"], 1)
            self.assertEqual(
                scheduler.ready(now=2), ["downloads", "documents"]
            )
            scheduler.close()

            restarted = Scheduler(
                object(), work, ["downloads", "pictures", "documents"]
            )
            try:
                self.assertEqual(
                    restarted.ready(now=2), ["downloads", "documents"]
                )
                restarted.complete_paths("downloads", ["a.txt"])
                self.assertEqual(restarted.pending(), ["documents"])
            finally:
                restarted.close()

    def test_path_batches_grow_without_losing_pending_work(self):
        with tempfile.TemporaryDirectory() as temporary:
            scheduler = Scheduler(object(), Path(temporary), ["pictures"])
            try:
                paths = [f"photo-{index:03}.jpg" for index in range(90)]
                scheduler.schedule_paths("pictures", paths, 1)
                batches = []
                while batch := scheduler.next_paths("pictures", now=2):
                    batches.append(batch)
                    scheduler.complete_paths("pictures", batch)
                # A small first batch gives an early result; later ones are larger.
                self.assertLess(len(batches[0]), 30)
                self.assertGreater(max(map(len, batches)), len(batches[0]))
                self.assertCountEqual([path for batch in batches for path in batch], paths)
                self.assertEqual(scheduler.pending(), [])
            finally:
                scheduler.close()

    def test_large_delete_burst_reaches_the_guard_in_one_batch(self):
        with tempfile.TemporaryDirectory() as temporary:
            scheduler = Scheduler(object(), Path(temporary), ["documents"])
            try:
                changes = [
                    {"path": f"old-{index:03}.txt", "action": "delete"}
                    for index in range(101)
                ]
                scheduler.schedule_paths("documents", changes, 1)
                self.assertEqual(
                    len(scheduler.next_paths("documents", now=2)), 101
                )
            finally:
                scheduler.close()

    def test_watcher_event_runs_automatic_direct_cycle(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            network = MemoryNetwork()
            agents = []
            for device, peer in (("laptop", "phone"), ("phone", "laptop")):
                root = base / device / "downloads"
                root.mkdir(parents=True)
                (root / "same.txt").write_text("same\n", encoding="utf-8")
                config = base / device / "config.json"
                config.write_text(json.dumps({
                    "version": 1,
                    "device": device,
                    "peer": peer,
                    "collections": {
                        "downloads": {
                            "root": str(root),
                            "mode": "direct",
                            "exclude": [],
                        }
                    },
                }), encoding="utf-8")
                agents.append(MultiAgent(
                    load_config(config), base / device / "work",
                    MemoryClient(network), allow_apply=True,
                ))
            try:
                transport = PumpingTransport(network, agents)
                scheduler = Scheduler(
                    transport, base / "coordinator", ["downloads"], timeout=5
                )
                Coordinator(
                    transport, base / "coordinator", "downloads", timeout=5
                ).baseline()
                for agent in agents:
                    agent.handlers["downloads"].scan = lambda: self.fail(
                        "incremental cycle attempted a full scan"
                    )

                phone_file = base / "phone" / "downloads" / "new.txt"
                phone_file.write_text("from phone\n", encoding="utf-8")
                events = agents[1].publish_changes()
                self.assertEqual([event["collection"] for event in events], ["downloads"])
                self.assertEqual(scheduler.receive_events(), {"downloads"})

                paths = scheduler.next_paths("downloads")
                self.assertEqual(paths, ["new.txt"])
                report = scheduler.cycle("downloads", paths)
                self.assertEqual(report["status"], "converged")
                self.assertEqual(
                    (base / "laptop" / "downloads" / "new.txt").read_text(),
                    "from phone\n",
                )
                scheduler.close()
            finally:
                for agent in agents:
                    agent.close()


if __name__ == "__main__":
    unittest.main()
