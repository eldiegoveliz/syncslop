import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from cloud import (
    CloudError,
    Entry,
    ScanResult,
    State,
    apply_plan,
    build_plan,
    read_plan_file,
    read_snapshot_file,
    scan_tree,
    validate_plan,
    validate_snapshot,
    write_plan_file,
    write_snapshot_file,
)


def file_entry(path, content):
    return Entry(
        path=path,
        kind="file",
        size=len(content),
        mtime_ns=1,
        sha256=hashlib.sha256(content).hexdigest(),
    )


def directory_entry(path):
    return Entry(path=path, kind="directory", size=0, mtime_ns=1, sha256=None)


class CloudTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.state = State(self.root / "state.sqlite")

    def tearDown(self):
        self.state.close()
        self.temporary.cleanup()

    def save(self, device, entries, collection="documents", root=None):
        entries = tuple(sorted(entries, key=lambda entry: entry.path))
        result = ScanResult(
            root=str(root or self.root / device),
            entries=entries,
            files=sum(entry.kind == "file" for entry in entries),
            directories=sum(entry.kind == "directory" for entry in entries),
            bytes=sum(entry.size for entry in entries if entry.kind == "file"),
            ignored_symlinks=0,
            ignored_specials=0,
            ignored_mounts=0,
        )
        return self.state.save_snapshot(device, collection, result)

    def operations(self, baseline, left, right, collection="documents"):
        result = build_plan(self.state, collection, baseline, left, right)
        return self.state.plan(result["id"])["operations"]

    def test_scanner_records_empty_directories_and_ignores_non_files(self):
        source = self.root / "source"
        source.mkdir()
        (source / "empty").mkdir()
        (source / "hello.txt").write_bytes(b"hello")
        (source / "link").symlink_to("hello.txt")
        fifo = source / "pipe"
        os.mkfifo(fifo)

        result = scan_tree(source)

        self.assertEqual(result.files, 1)
        self.assertEqual(result.directories, 1)
        self.assertEqual(result.bytes, 5)
        self.assertEqual(result.ignored_symlinks, 1)
        self.assertEqual(result.ignored_specials, 1)
        self.assertEqual(
            [(entry.path, entry.kind) for entry in result.entries],
            [("empty", "directory"), ("hello.txt", "file")],
        )

    def test_scanner_excludes_exact_relative_subtrees(self):
        source = self.root / "source"
        source.mkdir()
        (source / "keep").mkdir()
        (source / "keep" / "file.txt").write_text("keep", encoding="utf-8")
        (source / ".thumbnails").mkdir()
        (source / ".thumbnails" / "cache.jpg").write_text("cache", encoding="utf-8")
        (source / ".thumbnails-old").mkdir()
        (source / ".thumbnails-old" / "keep.jpg").write_text("keep", encoding="utf-8")

        result = scan_tree(source, excludes=(".thumbnails",))

        self.assertEqual(
            [entry.path for entry in result.entries],
            [".thumbnails-old", ".thumbnails-old/keep.jpg", "keep", "keep/file.txt"],
        )

    def test_scanner_excludes_anchored_relative_globs(self):
        source = self.root / "source"
        source.mkdir()
        (source / "signal-old.backup").write_text("old", encoding="utf-8")
        (source / "signal-new.backup").write_text("new", encoding="utf-8")
        (source / "signal-note.txt").write_text("keep", encoding="utf-8")
        nested = source / "nested"
        nested.mkdir()
        (nested / "signal-nested.backup").write_text("keep", encoding="utf-8")

        result = scan_tree(source, excludes=("signal-*.backup",))

        self.assertEqual(
            [entry.path for entry in result.entries],
            ["nested", "nested/signal-nested.backup", "signal-note.txt"],
        )

    def test_scanner_excludes_fat_invalid_names(self):
        source = self.root / "portable"
        source.mkdir()
        (source / "keep.txt").write_text("keep", encoding="utf-8")
        for name in ("bad:name", "bad|name", "bad?name", "bad*name"):
            (source / name).write_text("skip", encoding="utf-8")

        result = scan_tree(
            source, excludes=("*:*", "*|*", "*[?]*", "*[*]*")
        )

        self.assertEqual([entry.path for entry in result.entries], ["keep.txt"])

    def test_scanner_refuses_case_insensitive_collision(self):
        source = self.root / "collision"
        source.mkdir()
        (source / "Photo.jpg").write_text("one", encoding="utf-8")
        (source / "photo.jpg").write_text("two", encoding="utf-8")

        with self.assertRaisesRegex(CloudError, "case-insensitive path collision"):
            scan_tree(source)

    def test_snapshots_are_immutable_and_collection_scoped(self):
        first = self.save("laptop", [file_entry("a", b"one")])
        second = self.save("laptop", [file_entry("a", b"two")])
        self.save("laptop", [file_entry("x", b"x")], collection="pictures")

        self.assertNotEqual(
            self.state.entries(first)["a"].sha256,
            self.state.entries(second)["a"].sha256,
        )
        self.assertEqual(len(self.state.snapshots("documents")), 2)
        self.assertEqual(len(self.state.snapshots("pictures")), 1)

    def test_snapshot_retention_keeps_two_latest_unreferenced_snapshots(self):
        snapshots = [
            self.save("laptop", [file_entry("a", str(number).encode())])
            for number in range(4)
        ]

        removed = self.state.prune_snapshots("laptop", "documents", keep=2)

        self.assertEqual(removed, 2)
        self.assertEqual(
            [item["id"] for item in self.state.snapshots("documents")],
            snapshots[-2:],
        )

    def test_left_change_is_put_to_right(self):
        baseline = self.save("baseline", [file_entry("a", b"old")])
        left = self.save("laptop", [file_entry("a", b"new")])
        right = self.save("phone", [file_entry("a", b"old")])

        operations = self.operations(baseline, left, right)

        self.assertEqual(len(operations), 1)
        self.assertEqual(operations[0]["action"], "put")
        self.assertEqual(operations[0]["source_device"], "laptop")
        self.assertEqual(operations[0]["destination_device"], "phone")

    def test_right_addition_is_put_to_left(self):
        baseline = self.save("baseline", [])
        left = self.save("laptop", [])
        right = self.save("phone", [file_entry("new", b"phone")])

        operations = self.operations(baseline, left, right)

        self.assertEqual(operations[0]["action"], "put")
        self.assertEqual(operations[0]["source_device"], "phone")
        self.assertEqual(operations[0]["destination_device"], "laptop")

    def test_deletion_becomes_quarantine_plan(self):
        old = file_entry("gone", b"data")
        baseline = self.save("baseline", [old])
        left = self.save("laptop", [])
        right = self.save("phone", [old])

        operations = self.operations(baseline, left, right)

        self.assertEqual(operations[0]["action"], "quarantine")
        self.assertEqual(operations[0]["destination_device"], "phone")
        self.assertEqual(operations[0]["destination_sha256"], old.sha256)

    def test_two_edits_are_a_conflict(self):
        baseline = self.save("baseline", [file_entry("a", b"old")])
        left = self.save("laptop", [file_entry("a", b"left")])
        right = self.save("phone", [file_entry("a", b"right")])

        operations = self.operations(baseline, left, right)

        self.assertEqual(operations[0]["action"], "conflict")
        self.assertIn("both devices changed", operations[0]["reason"])

    def test_delete_against_edit_is_a_conflict(self):
        baseline = self.save("baseline", [file_entry("a", b"old")])
        left = self.save("laptop", [])
        right = self.save("phone", [file_entry("a", b"changed")])

        operations = self.operations(baseline, left, right)

        self.assertEqual(operations[0]["action"], "conflict")

    def test_new_empty_directory_is_planned(self):
        baseline = self.save("baseline", [])
        left = self.save("laptop", [directory_entry("empty")])
        right = self.save("phone", [])

        operations = self.operations(baseline, left, right)

        self.assertEqual(operations[0]["action"], "mkdir")
        self.assertEqual(operations[0]["path"], "empty")

    def test_type_change_is_a_conflict(self):
        old = file_entry("item", b"old")
        baseline = self.save("baseline", [old])
        left = self.save("laptop", [directory_entry("item")])
        right = self.save("phone", [old])

        operations = self.operations(baseline, left, right)

        self.assertEqual(operations[0]["action"], "conflict")
        self.assertIn("types differ", operations[0]["reason"])

    def test_collection_mismatch_is_rejected(self):
        baseline = self.save("baseline", [])
        left = self.save("laptop", [])
        right = self.save("phone", [], collection="pictures")

        with self.assertRaisesRegex(CloudError, "requested collection"):
            build_plan(self.state, "documents", baseline, left, right)

    def test_cli_scans_without_changing_collection(self):
        source = self.root / "cli-source"
        source.mkdir()
        file = source / "file.txt"
        file.write_text("untouched", encoding="utf-8")
        state_path = self.root / "cli.sqlite"

        result = subprocess.run(
            [
                sys.executable,
                str(Path(__file__).resolve().parents[1] / 'cloud.py'),
                "--state", str(state_path),
                "scan", "laptop", "documents", str(source),
            ],
            text=True,
            capture_output=True,
            check=True,
        )
        output = json.loads(result.stdout)

        self.assertEqual(output["files"], 1)
        self.assertEqual(file.read_text(encoding="utf-8"), "untouched")
        self.assertTrue(state_path.is_file())

    def test_newer_state_schema_is_rejected(self):
        path = self.root / "future.sqlite"
        db = sqlite3.connect(path)
        db.execute("PRAGMA user_version=99")
        db.close()

        with self.assertRaisesRegex(CloudError, "unsupported state schema"):
            State(path)

    def test_exported_snapshot_can_be_planned_in_another_database(self):
        baseline = self.save("baseline", [file_entry("a", b"old")])
        left = self.save("laptop", [file_entry("a", b"new")])
        phone_state = State(self.root / "phone.sqlite")
        try:
            phone_result = ScanResult(
                root="/phone/test",
                entries=(file_entry("a", b"old"),),
                files=1,
                directories=0,
                bytes=3,
                ignored_symlinks=0,
                ignored_specials=0,
                ignored_mounts=0,
            )
            phone_snapshot = phone_state.save_snapshot("phone", "documents", phone_result)
            exchange = self.root / "phone-snapshot.json"
            write_snapshot_file(exchange, phone_state.export_snapshot(phone_snapshot))
        finally:
            phone_state.close()

        value, sha256, size = read_snapshot_file(exchange)
        imported = self.state.import_snapshot(value)
        result = build_plan(self.state, "documents", baseline, left, imported)
        operations = self.state.plan(result["id"])["operations"]

        self.assertEqual(len(sha256), 64)
        self.assertGreater(size, 0)
        self.assertEqual(operations[0]["action"], "put")
        self.assertEqual(operations[0]["destination_device"], "phone")

    def test_snapshot_validation_rejects_bad_paths_and_summaries(self):
        snapshot = {
            "version": 1,
            "device": "phone",
            "collection": "documents",
            "root": "/test",
            "summary": {
                "files": 1,
                "directories": 0,
                "bytes": 1,
                "ignored_symlinks": 0,
                "ignored_specials": 0,
                "ignored_mounts": 0,
            },
            "entries": [
                {
                    "path": "../escape",
                    "kind": "file",
                    "size": 1,
                    "mtime_ns": 1,
                    "sha256": hashlib.sha256(b"x").hexdigest(),
                }
            ],
        }
        with self.assertRaisesRegex(CloudError, "path is invalid"):
            validate_snapshot(snapshot)

        snapshot["entries"][0]["path"] = "safe"
        snapshot["summary"]["bytes"] = 2
        with self.assertRaisesRegex(CloudError, "bytes summary"):
            validate_snapshot(snapshot)

    def test_snapshot_export_refuses_to_overwrite(self):
        path = self.root / "snapshot.json"
        path.write_text("keep", encoding="utf-8")

        with self.assertRaisesRegex(CloudError, "already exists"):
            write_snapshot_file(path, {"value": 1})
        self.assertEqual(path.read_text(encoding="utf-8"), "keep")

    def test_plan_file_round_trip_and_overwrite_guard(self):
        baseline = self.save("baseline", [])
        left = self.save("laptop", [file_entry("new.txt", b"new")])
        right = self.save("phone", [])
        planned = build_plan(self.state, "documents", baseline, left, right)
        value = self.state.export_plan(planned["id"])
        path = self.root / "plan.json"

        sha256, size = write_plan_file(path, value)
        loaded, loaded_sha256, loaded_size = read_plan_file(path)

        self.assertEqual(loaded, value)
        self.assertEqual(loaded_sha256, sha256)
        self.assertEqual(loaded_size, size)
        with self.assertRaisesRegex(CloudError, "already exists"):
            write_plan_file(path, value)

    def test_plan_validation_rejects_tampered_operation(self):
        baseline = self.save("baseline", [])
        left = self.save("laptop", [file_entry("new.txt", b"new")])
        right = self.save("phone", [])
        planned = build_plan(self.state, "documents", baseline, left, right)
        value = self.state.export_plan(planned["id"])
        value["operations"][0]["path"] = "../escape"

        with self.assertRaisesRegex(CloudError, "path is invalid"):
            validate_plan(value)

    def test_apply_put_mkdir_and_quarantine_is_recoverable_and_idempotent(self):
        laptop = self.root / "laptop-live"
        phone = self.root / "phone-live"
        staging = self.root / "phone-staging"
        quarantine = self.root / "phone-quarantine"
        for directory in (laptop, phone, staging, quarantine):
            directory.mkdir()

        old_replace = file_entry("replace.txt", b"old")
        deleted = file_entry("deleted.txt", b"delete me")
        new_replace = file_entry("replace.txt", b"new")
        added = file_entry("added.txt", b"added")
        baseline = self.save("baseline", [old_replace, deleted])
        left = self.save(
            "laptop", [added, directory_entry("empty"), new_replace], root=laptop
        )
        right = self.save("phone", [old_replace, deleted], root=phone)
        planned = build_plan(self.state, "documents", baseline, left, right)
        plan = self.state.export_plan(planned["id"])

        (phone / "replace.txt").write_bytes(b"old")
        (phone / "deleted.txt").write_bytes(b"delete me")
        (staging / "replace.txt").write_bytes(b"new")
        (staging / "added.txt").write_bytes(b"added")

        checked = apply_plan(plan, "phone", phone, staging, quarantine)
        self.assertEqual(checked["ready"], {
            "put": 2, "mkdir": 1, "quarantine": 1,
        })
        self.assertEqual((phone / "replace.txt").read_bytes(), b"old")
        self.assertTrue((phone / "deleted.txt").is_file())

        applied = apply_plan(
            plan, "phone", phone, staging, quarantine,
            execute=True, confirm=plan["id"],
        )

        self.assertEqual(applied["applied"], {
            "put": 2, "mkdir": 1, "quarantine": 1,
        })
        self.assertEqual((phone / "replace.txt").read_bytes(), b"new")
        self.assertEqual((phone / "added.txt").read_bytes(), b"added")
        self.assertTrue((phone / "empty").is_dir())
        self.assertFalse((phone / "deleted.txt").exists())
        plan_quarantine = quarantine / plan["id"]
        self.assertEqual(
            (plan_quarantine / "deleted/deleted.txt").read_bytes(), b"delete me"
        )
        self.assertEqual(
            (plan_quarantine / "replaced/replace.txt").read_bytes(), b"old"
        )

        repeated = apply_plan(
            plan, "phone", phone, staging, quarantine,
            execute=True, confirm=plan["id"],
        )
        self.assertEqual(repeated["applied"], {
            "put": 0, "mkdir": 0, "quarantine": 0,
        })
        self.assertEqual(repeated["already_applied"], 4)

    def test_direct_apply_replaces_and_deletes_without_backups(self):
        laptop = self.root / "direct-laptop"
        phone = self.root / "direct-phone"
        staging = self.root / "direct-staging"
        for directory in (laptop, phone, staging):
            directory.mkdir()

        old_replace = file_entry("replace.txt", b"old")
        deleted = file_entry("deleted.txt", b"delete me")
        baseline = self.save("baseline", [old_replace, deleted])
        left = self.save(
            "laptop",
            [file_entry("replace.txt", b"new"), file_entry("added.txt", b"added")],
            root=laptop,
        )
        right = self.save("phone", [old_replace, deleted], root=phone)
        planned = build_plan(self.state, "documents", baseline, left, right)
        plan = self.state.export_plan(planned["id"])
        (phone / "replace.txt").write_bytes(b"old")
        (phone / "deleted.txt").write_bytes(b"delete me")
        (staging / "replace.txt").write_bytes(b"new")
        (staging / "added.txt").write_bytes(b"added")

        checked = apply_plan(
            plan, "phone", phone, staging, None, delete_mode="direct"
        )
        self.assertEqual(checked["ready"], {"put": 2, "mkdir": 0, "delete": 1})

        applied = apply_plan(
            plan, "phone", phone, staging, None,
            execute=True, confirm=plan["id"], delete_mode="direct",
        )

        self.assertEqual(applied["applied"], {"put": 2, "mkdir": 0, "delete": 1})
        self.assertEqual((phone / "replace.txt").read_bytes(), b"new")
        self.assertEqual((phone / "added.txt").read_bytes(), b"added")
        self.assertFalse((phone / "deleted.txt").exists())
        self.assertFalse(any(path.name == plan["id"] for path in self.root.iterdir()))

        repeated = apply_plan(
            plan, "phone", phone, staging, None,
            execute=True, confirm=plan["id"], delete_mode="direct",
        )
        self.assertEqual(repeated["applied"], {"put": 0, "mkdir": 0, "delete": 0})
        self.assertEqual(repeated["already_applied"], 3)

    def test_direct_apply_deletes_files_before_empty_directories(self):
        laptop = self.root / "directory-delete-laptop"
        phone = self.root / "directory-delete-phone"
        staging = self.root / "directory-delete-staging"
        for directory in (laptop, phone, staging):
            directory.mkdir()
        (phone / "gone/child").mkdir(parents=True)
        (phone / "gone/child/file.txt").write_bytes(b"old")

        entries = [
            directory_entry("gone"),
            directory_entry("gone/child"),
            file_entry("gone/child/file.txt", b"old"),
        ]
        baseline = self.save("baseline", entries)
        left = self.save("laptop", [], root=laptop)
        right = self.save("phone", entries, root=phone)
        planned = build_plan(self.state, "documents", baseline, left, right)
        plan = self.state.export_plan(planned["id"])

        applied = apply_plan(
            plan, "phone", phone, staging, None,
            execute=True, confirm=plan["id"], delete_mode="direct",
        )

        self.assertEqual(applied["applied"]["delete"], 3)
        self.assertFalse((phone / "gone").exists())

    def test_direct_apply_refuses_non_empty_directory(self):
        laptop = self.root / "nonempty-laptop"
        phone = self.root / "nonempty-phone"
        staging = self.root / "nonempty-staging"
        for directory in (laptop, phone, staging):
            directory.mkdir()
        (phone / "gone").mkdir()
        (phone / "gone/unmanaged.txt").write_text("keep", encoding="utf-8")

        entry = directory_entry("gone")
        baseline = self.save("baseline", [entry])
        left = self.save("laptop", [], root=laptop)
        right = self.save("phone", [entry], root=phone)
        planned = build_plan(self.state, "documents", baseline, left, right)
        plan = self.state.export_plan(planned["id"])

        with self.assertRaisesRegex(CloudError, "non-empty directory"):
            apply_plan(
                plan, "phone", phone, staging, None,
                execute=True, confirm=plan["id"], delete_mode="direct",
            )
        self.assertEqual(
            (phone / "gone/unmanaged.txt").read_text(encoding="utf-8"), "keep"
        )

    def test_apply_refuses_conflict_without_writing(self):
        laptop = self.root / "conflict-laptop"
        phone = self.root / "conflict-phone"
        staging = self.root / "conflict-staging"
        quarantine = self.root / "conflict-quarantine"
        for directory in (laptop, phone, staging, quarantine):
            directory.mkdir()
        old = file_entry("both.txt", b"old")
        baseline = self.save("baseline", [old])
        left = self.save("laptop", [file_entry("both.txt", b"left")], root=laptop)
        right = self.save("phone", [file_entry("both.txt", b"right")], root=phone)
        planned = build_plan(self.state, "documents", baseline, left, right)
        plan = self.state.export_plan(planned["id"])
        target = phone / "both.txt"
        target.write_bytes(b"right")

        with self.assertRaisesRegex(CloudError, "contains 1 conflict"):
            apply_plan(
                plan, "phone", phone, staging, quarantine,
                execute=True, confirm=plan["id"],
            )
        self.assertEqual(target.read_bytes(), b"right")

    def test_apply_preflight_refuses_stale_destination_before_any_write(self):
        laptop = self.root / "stale-laptop"
        phone = self.root / "stale-phone"
        staging = self.root / "stale-staging"
        quarantine = self.root / "stale-quarantine"
        for directory in (laptop, phone, staging, quarantine):
            directory.mkdir()
        old_a = file_entry("a.txt", b"old-a")
        old_z = file_entry("z.txt", b"old-z")
        new_a = file_entry("a.txt", b"new-a")
        new_z = file_entry("z.txt", b"new-z")
        baseline = self.save("baseline", [old_a, old_z])
        left = self.save("laptop", [new_a, new_z], root=laptop)
        right = self.save("phone", [old_a, old_z], root=phone)
        planned = build_plan(self.state, "documents", baseline, left, right)
        plan = self.state.export_plan(planned["id"])
        (phone / "a.txt").write_bytes(b"old-a")
        (phone / "z.txt").write_bytes(b"changed-after-scan")
        (staging / "a.txt").write_bytes(b"new-a")
        (staging / "z.txt").write_bytes(b"new-z")

        with self.assertRaisesRegex(CloudError, "destination changed since scan: z.txt"):
            apply_plan(
                plan, "phone", phone, staging, quarantine,
                execute=True, confirm=plan["id"],
            )
        self.assertEqual((phone / "a.txt").read_bytes(), b"old-a")
        self.assertFalse(any(quarantine.iterdir()))

    def test_apply_refuses_bad_staging_and_wrong_confirmation(self):
        laptop = self.root / "hash-laptop"
        phone = self.root / "hash-phone"
        staging = self.root / "hash-staging"
        quarantine = self.root / "hash-quarantine"
        for directory in (laptop, phone, staging, quarantine):
            directory.mkdir()
        baseline = self.save("baseline", [])
        left = self.save("laptop", [file_entry("new.txt", b"right")], root=laptop)
        right = self.save("phone", [], root=phone)
        planned = build_plan(self.state, "documents", baseline, left, right)
        plan = self.state.export_plan(planned["id"])
        staged = staging / "new.txt"
        staged.write_bytes(b"wrong")

        with self.assertRaisesRegex(CloudError, "staged file does not match"):
            apply_plan(plan, "phone", phone, staging, quarantine)
        self.assertFalse((phone / "new.txt").exists())

        staged.write_bytes(b"right")
        with self.assertRaisesRegex(CloudError, "--confirm"):
            apply_plan(
                plan, "phone", phone, staging, quarantine,
                execute=True, confirm="wrong",
            )
        self.assertFalse((phone / "new.txt").exists())

    def test_apply_refuses_missing_unplanned_parent(self):
        laptop = self.root / "parent-laptop"
        phone = self.root / "parent-phone"
        staging = self.root / "parent-staging"
        quarantine = self.root / "parent-quarantine"
        for directory in (laptop, phone, staging, quarantine):
            directory.mkdir()
        folder = directory_entry("folder")
        baseline = self.save("baseline", [folder])
        left = self.save(
            "laptop", [folder, file_entry("folder/new.txt", b"new")], root=laptop
        )
        right = self.save("phone", [folder], root=phone)
        planned = build_plan(self.state, "documents", baseline, left, right)
        plan = self.state.export_plan(planned["id"])
        (staging / "folder").mkdir()
        (staging / "folder/new.txt").write_bytes(b"new")

        with self.assertRaisesRegex(CloudError, "destination changed since scan: folder"):
            apply_plan(plan, "phone", phone, staging, quarantine)
        self.assertFalse((phone / "folder").exists())

    def test_apply_refuses_directory_quarantine(self):
        laptop = self.root / "dir-laptop"
        phone = self.root / "dir-phone"
        staging = self.root / "dir-staging"
        quarantine = self.root / "dir-quarantine"
        for directory in (laptop, phone, staging, quarantine):
            directory.mkdir()
        old = directory_entry("gone")
        baseline = self.save("baseline", [old])
        left = self.save("laptop", [], root=laptop)
        right = self.save("phone", [old], root=phone)
        planned = build_plan(self.state, "documents", baseline, left, right)
        plan = self.state.export_plan(planned["id"])
        (phone / "gone").mkdir()

        with self.assertRaisesRegex(CloudError, "directory quarantine is not supported"):
            apply_plan(plan, "phone", phone, staging, quarantine)
        self.assertTrue((phone / "gone").is_dir())


if __name__ == "__main__":
    unittest.main()
