import json
import os
import grp
import pwd
import shlex
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from bridge_client import Client, generated_name
from queue_worker import Queue, QueueError, digest


class QueueWorkerTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "queue"
        self.queue = Queue(self.root, shared_gid=os.getgid())
        self.queue.init()

    def tearDown(self):
        self.temp.cleanup()

    def test_explicit_missing_queue_group_is_rejected_before_initialization(self):
        root = self.root / 'not-created'
        with patch.dict(os.environ, {'SYNCSLOP_QUEUE_GROUP': 'missing-synthetic-queue-group'}), \
             patch('queue_worker.grp.getgrnam', side_effect=KeyError):
            with self.assertRaisesRegex(QueueError, 'Configured SFTP queue group'):
                Queue(root)
        self.assertFalse(root.exists())

    @unittest.skipUnless(os.geteuid() == 0, 'Real privilege drop requires root; regular engine tests do not')
    def test_user_coordinator_assigns_selected_member_group_to_outgoing_files(self):
        account = pwd.getpwnam('nobody')
        group = next(group.gr_gid for group in grp.getgrall() if group.gr_gid not in (0, account.pw_gid))
        base = Path(self.temp.name)
        base.chmod(0o755)
        owned = base / 'unprivileged-coordinator'
        owned.mkdir()
        os.chown(owned, account.pw_uid, account.pw_gid)
        pid = os.fork()
        if pid == 0:
            try:
                os.setgroups([group])
                os.setgid(account.pw_gid)
                os.setuid(account.pw_uid)
                queue = Queue(owned / 'queue', shared_gid=group)
                queue.init()
                queue.atomic_json(queue.outgoing / 'phone/fixture.json', {'version': 1})
                assert queue.outgoing.stat().st_gid == group
                assert (queue.outgoing / 'phone').stat().st_gid == group
                assert queue.outgoing.stat().st_uid == account.pw_uid
                assert (queue.outgoing / 'phone/fixture.json').stat().st_gid == group
                assert (queue.outgoing / 'phone/fixture.json').stat().st_uid == account.pw_uid
            except BaseException:
                os._exit(1)
            os._exit(0)
        _, status = os.waitpid(pid, 0)
        self.assertEqual(os.waitstatus_to_exitcode(status), 0)
        self.assertEqual((owned / 'queue/outgoing').stat().st_gid, group)
        self.assertEqual((owned / 'queue/outgoing').stat().st_uid, account.pw_uid)

    def upload(self, content=b"hello", path="docs/hello.txt"):
        transfer_id = uuid.uuid4().hex
        blob = self.queue.incoming / f"{transfer_id}.blob"
        blob.write_bytes(content)
        manifest = {
            "version": 1,
            "id": transfer_id,
            "source": "laptop",
            "destination": "phone",
            "path": path,
            "size": len(content),
            "sha256": digest(blob),
        }
        (self.queue.incoming / f"{transfer_id}.manifest.json").write_text(
            json.dumps(manifest), encoding="utf-8"
        )
        return manifest

    def test_ingest_verifies_and_publishes_one_copy(self):
        manifest = self.upload()
        self.assertEqual(self.queue.process(), [])
        object_path = self.queue.objects / f"{manifest['id']}.blob"
        outgoing = self.queue.outgoing / "phone" / f"{manifest['id']}.blob"
        self.assertTrue(object_path.samefile(outgoing))
        self.assertEqual(self.queue.status()[0]["state"], "ready")
        self.assertFalse((self.queue.incoming / f"{manifest['id']}.manifest.json").exists())

    def test_matching_ack_is_required_before_cleanup(self):
        manifest = self.upload()
        self.queue.process()
        bad = {
            "version": 1,
            "id": manifest["id"],
            "destination": "phone",
            "sha256": "0" * 64,
        }
        ack = self.queue.incoming / f"{manifest['id']}.ack.json"
        ack.write_text(json.dumps(bad), encoding="utf-8")
        self.assertTrue(self.queue.process())
        self.assertEqual(self.queue.status()[0]["state"], "ready")
        self.assertTrue((self.queue.objects / f"{manifest['id']}.blob").exists())

        bad["sha256"] = manifest["sha256"]
        ack.write_text(json.dumps(bad), encoding="utf-8")
        self.assertEqual(self.queue.process(), [])
        self.assertEqual(self.queue.status()[0]["state"], "acknowledged")
        self.assertFalse((self.queue.objects / f"{manifest['id']}.blob").exists())

    def test_manifest_without_blob_is_rejected_once(self):
        manifest = self.upload()
        (self.queue.incoming / f"{manifest['id']}.blob").unlink()
        errors = self.queue.process()
        self.assertTrue(errors)
        self.assertEqual(self.queue.status(), [])
        self.assertFalse(
            (self.queue.incoming / f"{manifest['id']}.manifest.json").exists()
        )
        self.assertTrue(
            (self.queue.rejected / f"{manifest['id']}.manifest.json").exists()
        )
        self.assertEqual(self.queue.process(), [])

    def test_stale_partial_upload_is_removed(self):
        partial = self.queue.incoming / "abandoned.blob.part"
        partial.write_bytes(b"partial")
        old = time.time() - 90000
        os.utime(partial, (old, old))

        self.assertEqual(self.queue.process(), [])
        self.assertFalse(partial.exists())

    def test_unmanaged_file_is_ignored(self):
        manual = self.queue.incoming / "test.txt"
        manual.write_bytes(b"manual")
        self.assertEqual(self.queue.process(), [])
        self.assertEqual(manual.read_bytes(), b"manual")

    def test_idle_queue_reads_preserve_index_files(self):
        self.assertEqual(self.queue.process_if_changed(), [])
        indexes = list(self.queue.outgoing.glob("*/index.json"))
        before = {path: (path.stat().st_ino, path.stat().st_mtime_ns) for path in indexes}
        for _ in range(20):
            self.assertEqual(self.queue.process_if_changed(), [])
        self.assertEqual(
            {path: (path.stat().st_ino, path.stat().st_mtime_ns) for path in indexes},
            before,
        )

    def test_upload_rewrites_only_changed_destination_index(self):
        unchanged = self.queue.outgoing / "coordinator" / "index.json"
        before = unchanged.stat().st_ino, unchanged.stat().st_mtime_ns
        manifest = self.upload()
        self.assertEqual(self.queue.process_if_changed(), [])
        self.assertEqual((unchanged.stat().st_ino, unchanged.stat().st_mtime_ns), before)
        index = json.loads((self.queue.outgoing / "phone" / "index.json").read_text())
        self.assertEqual(index["transfers"], [manifest])

    def test_upload_arriving_during_processing_is_consumed_next_pass(self):
        original = self.queue.rebuild_indexes
        uploads = []

        def publish_then_upload():
            original()
            if not uploads:
                uploads.append(self.upload())

        with patch.object(self.queue, "rebuild_indexes", publish_then_upload):
            self.assertEqual(self.queue.process_if_changed(), [])
            self.assertEqual(self.queue.status(), [])
            self.assertEqual(self.queue.process_if_changed(), [])
        self.assertEqual(self.queue.status()[0]["id"], uploads[0]["id"])

    def acknowledge_upload(self, manifest):
        (self.queue.incoming / f"{manifest['id']}.ack.json").write_text(json.dumps({
            "version": 1, "id": manifest["id"], "destination": "phone",
            "sha256": manifest["sha256"],
        }), encoding="utf-8")

    def test_ack_cleanup_recovers_after_interruption_and_restart(self):
        manifest = self.upload()
        self.queue.process()
        self.acknowledge_upload(manifest)
        with patch.object(self.queue, "cleanup_transfer", side_effect=OSError("interrupted")):
            self.assertTrue(self.queue.process())
        self.assertEqual(self.queue.status()[0]["state"], "acknowledged")
        self.assertTrue((self.queue.objects / f"{manifest['id']}.blob").exists())

        restarted = Queue(self.root, shared_gid=os.getgid())
        self.assertEqual(restarted.process_if_changed(), [])
        self.assertFalse((self.queue.objects / f"{manifest['id']}.blob").exists())
        self.assertEqual(json.loads(
            (self.queue.outgoing / "phone" / "index.json").read_text()
        )["transfers"], [])

    def test_ack_cleanup_recovers_on_fallback_without_restart(self):
        manifest = self.upload()
        self.queue.process()
        self.acknowledge_upload(manifest)
        with patch.object(self.queue, "cleanup_transfer", side_effect=OSError("interrupted")):
            self.assertTrue(self.queue.process())
        self.assertEqual(self.queue.process_if_changed(fallback=0), [])
        self.assertFalse((self.queue.objects / f"{manifest['id']}.blob").exists())

    def test_replayed_acknowledged_upload_does_not_recreate_objects(self):
        manifest = self.upload()
        self.queue.process()
        self.acknowledge_upload(manifest)
        self.queue.process()
        (self.queue.incoming / f"{manifest['id']}.blob").write_bytes(b"hello")
        (self.queue.incoming / f"{manifest['id']}.manifest.json").write_text(
            json.dumps(manifest), encoding="utf-8"
        )
        self.assertEqual(self.queue.process(), [])
        self.assertEqual(self.queue.status()[0]["state"], "acknowledged")
        self.assertFalse((self.queue.objects / f"{manifest['id']}.blob").exists())
        self.assertEqual(list(self.queue.incoming.iterdir()), [])

    def test_queue_wait_wakes_for_new_upload_without_tree_scan(self):
        marker = self.queue.incoming_marker()
        uploaded = []

        def upload():
            time.sleep(0.02)
            uploaded.append(self.upload())

        worker = threading.Thread(target=upload)
        worker.start()
        changed = self.queue.wait_for_input(marker, timeout=1, interval=0.005)
        worker.join()

        self.assertIsNotNone(changed)
        self.assertEqual(self.queue.process(), [])
        self.assertEqual(self.queue.status()[0]["id"], uploaded[0]["id"])

    def test_queue_wait_times_out_without_rewriting_indexes(self):
        marker = self.queue.incoming_marker()
        index = self.queue.outgoing / "phone" / "index.json"
        before = index.stat().st_mtime_ns

        self.assertIsNone(
            self.queue.wait_for_input(marker, timeout=0.02, interval=0.005)
        )
        self.assertEqual(index.stat().st_mtime_ns, before)

    def test_conflict_name_preserves_both_files(self):
        root = Path(self.temp.name) / "phone"
        target = root / "same.txt"
        target.parent.mkdir()
        target.write_bytes(b"old")
        wanted = Path(self.temp.name) / "wanted"
        wanted.write_bytes(b"new")
        manifest = {
            "id": "a" * 32,
            "path": "same.txt",
            "sha256": digest(wanted),
        }
        client = object.__new__(Client)
        conflict = client.target_for(root, manifest)
        self.assertEqual(conflict.name, "same.txt.conflict-aaaaaaaa")
        self.assertEqual(target.read_bytes(), b"old")

    def test_generated_conflict_name_fits_filesystem_limit(self):
        suffix = ".conflict-aaaaaaaa"
        result = generated_name("x" * 250 + ".pdf", suffix)
        self.assertLessEqual(len(os.fsencode(result)), 255)
        self.assertTrue(result.endswith(suffix))

    def test_send_tree_batches_and_remembers_sent_files(self):
        source = Path(self.temp.name) / "documents"
        source.mkdir()
        (source / "a.txt").write_bytes(b"a" * 6)
        (source / "b.txt").write_bytes(b"b" * 6)
        key = Path(self.temp.name) / "key"
        key.write_text("test", encoding="utf-8")
        state = Path(self.temp.name) / "state" / "bridge.sqlite"
        client = Client("example", "bridge-sftp", key)
        batches = []
        client.sftp = lambda commands: batches.append(commands)
        client.fetch_index = lambda destination: []

        first = client.send_tree("phone", "laptop", source, state, 10)
        self.assertEqual(first["sent_files"], 1)
        self.assertEqual(first["sent_bytes"], 6)
        self.assertEqual(first["deferred_files"], 1)
        self.assertTrue((source / "a.txt").exists())
        self.assertEqual(len(batches[0]), 4)

        second = client.send_tree("phone", "laptop", source, state, 10)
        self.assertEqual(second["sent_files"], 1)
        self.assertEqual(second["unchanged_files"], 1)

        third = client.send_tree("phone", "laptop", source, state, 10)
        self.assertEqual(third["sent_files"], 0)
        self.assertEqual(third["unchanged_files"], 2)

    def test_send_many_uses_one_sftp_batch(self):
        first = Path(self.temp.name) / "first.txt"
        second = Path(self.temp.name) / "second.txt"
        first.write_text("first", encoding="utf-8")
        second.write_text("second", encoding="utf-8")
        key = Path(self.temp.name) / "key"
        key.write_text("test", encoding="utf-8")
        client = Client("example", "bridge-sftp", key)
        batches = []
        client.sftp = lambda commands: batches.append(commands)

        manifests = client.send_many("laptop", "phone", [
            (first, "first.txt", digest(first)),
            (second, "second.txt", digest(second)),
        ])

        self.assertEqual(len(manifests), 2)
        self.assertEqual(len(batches), 1)
        self.assertEqual(len(batches[0]), 8)

    def test_send_tree_respects_pending_and_oversized_files(self):
        source = Path(self.temp.name) / "documents"
        source.mkdir()
        (source / "large.bin").write_bytes(b"x" * 11)
        key = Path(self.temp.name) / "key"
        key.write_text("test", encoding="utf-8")
        client = Client("example", "bridge-sftp", key)
        client.sftp = lambda commands: self.fail("nothing should upload")
        client.fetch_index = lambda destination: [{"source": "phone", "size": 5}]

        result = client.send_tree(
            "phone", "laptop", source,
            Path(self.temp.name) / "state.sqlite", 10,
        )
        self.assertEqual(result["pending_bytes_before"], 5)
        self.assertEqual(result["oversized_files"], 1)
        self.assertEqual(result["sent_files"], 0)

    def test_send_tree_caps_file_count(self):
        source = Path(self.temp.name) / "documents"
        source.mkdir()
        for name in ("a", "b", "c"):
            (source / name).write_bytes(name.encode())
        key = Path(self.temp.name) / "key"
        key.write_text("test", encoding="utf-8")
        client = Client("example", "bridge-sftp", key)
        client.fetch_index = lambda destination: []
        batches = []
        client.sftp = lambda commands: batches.append(commands)

        result = client.send_tree(
            "laptop", "phone", source,
            Path(self.temp.name) / "state.sqlite", 100, max_files=2,
        )

        self.assertEqual(result["sent_files"], 2)
        self.assertEqual(result["deferred_files"], 1)
        self.assertEqual(len(batches[0]), 8)

    def test_publish_inventory_includes_current_and_known_files(self):
        source = Path(self.temp.name) / "Documents"
        nested = source / "folder"
        nested.mkdir(parents=True)
        kept = nested / "kept.txt"
        gone = nested / "gone.txt"
        kept.write_bytes(b"kept")
        gone.write_bytes(b"gone")
        key = Path(self.temp.name) / "key"
        key.write_text("test", encoding="utf-8")
        state = Path(self.temp.name) / "state.sqlite"
        client = Client("example", "bridge-sftp", key)
        client.fetch_index = lambda destination: []
        uploaded_inventory = {}

        def fake_sftp(commands):
            for command in commands:
                parts = shlex.split(command)
                if (
                    parts[0] == "put"
                    and parts[2] == "/queue/incoming/phone.inventory.json.part"
                ):
                    uploaded_inventory.update(json.loads(Path(parts[1]).read_text()))

        client.sftp = fake_sftp
        client.send_tree("phone", "laptop", source, state, 100)
        gone.unlink()

        result = client.publish_inventory("phone", source, state)

        self.assertEqual(result["files"], 1)
        self.assertEqual(result["known_files"], 2)
        self.assertEqual(uploaded_inventory["device"], "phone")
        self.assertEqual(
            [item["path"] for item in uploaded_inventory["files"]],
            ["folder/kept.txt"],
        )
        self.assertEqual(
            {item["path"] for item in uploaded_inventory["known_files"]},
            {"folder/gone.txt", "folder/kept.txt"},
        )

    def test_send_tree_compares_inventory_and_seeds_ledger(self):
        source = Path(self.temp.name) / "documents"
        source.mkdir()
        values = {
            "same.txt": b"same",
            "returned.txt": b"old-phone",
            "changed.txt": b"laptop",
            "new.txt": b"new",
        }
        for name, content in values.items():
            (source / name).write_bytes(content)
        key = Path(self.temp.name) / "key"
        key.write_text("test", encoding="utf-8")
        state = Path(self.temp.name) / "state.sqlite"
        client = Client("example", "bridge-sftp", key)
        client.fetch_index = lambda destination: []
        client.fetch_inventory = lambda destination: {
            "files": {
                "same.txt": (len(values["same.txt"]), digest(source / "same.txt")),
                "changed.txt": (6, digest(source / "same.txt")),
            },
            "known_files": {
                "returned.txt": (
                    len(values["returned.txt"]), digest(source / "returned.txt")
                ),
                "changed.txt": (6, digest(source / "same.txt")),
            },
        }
        batches = []
        client.sftp = lambda commands: batches.append(commands)

        result = client.send_tree(
            "laptop", "phone", source, state, 100,
            compare_inventory=True,
        )

        self.assertEqual(result["inventory_files"], 2)
        self.assertEqual(result["destination_matches"], 1)
        self.assertEqual(result["origin_matches"], 1)
        self.assertEqual(result["sent_files"], 2)
        self.assertEqual(len(batches[0]), 8)

        again = client.send_tree(
            "laptop", "phone", source, state, 100,
            compare_inventory=True,
        )
        self.assertEqual(again["sent_files"], 0)
        self.assertEqual(again["unchanged_files"], 4)

    def test_receive_batches_acknowledgements_for_existing_files(self):
        destination = Path(self.temp.name) / "documents"
        destination.mkdir()
        existing = destination / "same.txt"
        existing.write_bytes(b"same")
        key = Path(self.temp.name) / "key"
        key.write_text("test", encoding="utf-8")
        client = Client("example", "bridge-sftp", key)
        manifest = {
            "version": 1,
            "id": "a" * 32,
            "source": "phone",
            "destination": "laptop",
            "path": "same.txt",
            "size": 4,
            "sha256": digest(existing),
        }
        second = dict(manifest, id="b" * 32)
        client.fetch_index = lambda device: [manifest, second]
        batches = []
        client.sftp = lambda commands: batches.append(commands)

        result = client.receive("laptop", destination)
        self.assertEqual(result["received_files"], 0)
        self.assertEqual(result["already_present_files"], 2)
        self.assertEqual(result["acknowledged_files"], 2)
        self.assertEqual(len(batches), 1)
        self.assertEqual(len(batches[0]), 4)
        self.assertEqual(existing.read_bytes(), b"same")

    def test_receive_long_filename_uses_short_temporary_name(self):
        destination = Path(self.temp.name) / "documents"
        destination.mkdir()
        key = Path(self.temp.name) / "key"
        key.write_text("test", encoding="utf-8")
        client = Client("example", "bridge-sftp", key)
        content = b"long name"
        name = "x" * 240 + ".pdf"
        manifest = {
            "version": 1,
            "id": "c" * 32,
            "source": "phone",
            "destination": "laptop",
            "path": name,
            "size": len(content),
            "sha256": __import__("hashlib").sha256(content).hexdigest(),
        }
        client.fetch_index = lambda device: [manifest]
        batches = []

        def fake_sftp(commands):
            batches.append(commands)
            for command in commands:
                parts = shlex.split(command)
                if parts[0] == "get":
                    Path(parts[2]).write_bytes(content)

        client.sftp = fake_sftp
        result = client.receive("laptop", destination)

        self.assertEqual(result["received_files"], 1)
        self.assertEqual(result["acknowledged_files"], 1)
        self.assertEqual((destination / name).read_bytes(), content)
        self.assertFalse((destination / f".{manifest['id']}.part").exists())
        self.assertEqual(len(shlex.split(batches[0][0])[2].rsplit("/", 1)[-1]), 38)


if __name__ == "__main__":
    unittest.main()
