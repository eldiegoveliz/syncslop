"""Real native platform tests. Windows-only behavior runs on Windows CI."""
import json
import multiprocessing
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import peer_platform as platform


def hold_lock(path, pipe):
    with platform.exclusive_lock(path):
        pipe.send(platform.process_identity())
        pipe.recv()


class TemporaryRootTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="syncslop-native-")
        self.base = Path(self.temp.name)
        self.root = self.base / "root"
        self.root.mkdir()

    def tearDown(self):
        self.temp.cleanup()


class PlatformTests(TemporaryRootTests):
    def test_competing_spawn_process_and_crash_release(self):
        context = multiprocessing.get_context("spawn")
        parent, child = context.Pipe()
        worker = context.Process(target=hold_lock, args=(str(self.base / "worker.lock"), child))
        worker.start()
        try:
            self.assertTrue(parent.poll(10), "child lock startup timed out")
            identity = parent.recv()
            self.assertTrue(platform.process_matches(identity))
            with self.assertRaises(platform.LockBusy):
                platform.InstanceLock(self.base / "worker.lock").acquire()
            worker.terminate()
            worker.join(10)
            self.assertFalse(worker.is_alive())
            self.assertFalse(platform.process_matches(identity))
            deadline = time.monotonic() + 5
            while True:
                try:
                    with platform.InstanceLock(self.base / "worker.lock"):
                        break
                except platform.LockBusy:
                    if time.monotonic() > deadline:
                        raise
                    time.sleep(0.02)
        finally:
            if worker.is_alive():
                worker.terminate()
                worker.join(10)
            parent.close()
            child.close()

    def test_durable_json_survives_immediate_process_exit(self):
        target = self.base / "state.json"
        program = "import os,sys,peer_platform as p; p.durable_write_json(sys.argv[1],{'saved':'bytes','generation':7}); os._exit(0)"
        subprocess.run([sys.executable, "-c", program, str(target)], check=True,
                       cwd=Path(__file__).resolve().parent)
        self.assertEqual(json.loads(target.read_text()), {"saved": "bytes", "generation": 7})
        platform.durable_write_json(target, {"generation": 8})
        self.assertEqual(json.loads(target.read_text()), {"generation": 8})
        self.assertEqual(list(self.base.glob(".syncslop-write-*")), [])

    def test_atomic_copy_does_not_delete_original_on_read_failure(self):
        target = self.root / "document.txt"
        target.write_bytes(b"original")
        with self.assertRaises(FileNotFoundError):
            platform.atomic_copy(self.base / "missing", target)
        self.assertEqual(target.read_bytes(), b"original")
        with self.assertRaises((platform.UnsafePath, OSError)):
            platform.atomic_copy(self.base, target)
        self.assertEqual(target.read_bytes(), b"original")
        source = self.base / "source"
        source.write_bytes(b"replacement" * 1000)
        platform.atomic_copy(source, target)
        self.assertEqual(target.read_bytes(), source.read_bytes())

    def test_cancelled_copy_preserves_destination_and_cleans_staging(self):
        source, target = self.base / "source", self.root / "target"
        source.write_bytes(b"new bytes" * 1000)
        target.write_bytes(b"original")
        cancelled = threading.Event()
        cancelled.set()
        with self.assertRaises(InterruptedError):
            platform.SecureRoot(self.root).atomic_copy("target", source, cancellation=cancelled)
        self.assertEqual(target.read_bytes(), b"original")
        self.assertEqual(list(self.root.glob(".syncslop-write-*")), [])

    def test_source_changed_during_copy_preserves_destination(self):
        source, target = self.base / "source", self.root / "target"
        source.write_bytes(b"before" * 1000)
        target.write_bytes(b"original")
        original_atomic_stream = platform._atomic_stream

        def changed(target_path, writer, **kwargs):
            # The source handle/stat snapshot already exists; mutate the actual
            # inode before its bytes are read into the destination staging file.
            source.write_bytes(b"changed while copying" * 1000)
            return original_atomic_stream(target_path, writer, **kwargs)

        with patch.object(platform, "_atomic_stream", side_effect=changed), self.assertRaises(platform.StaleFile):
            platform.atomic_copy(source, target)
        self.assertEqual(target.read_bytes(), b"original")
        self.assertEqual(list(self.root.glob(".syncslop-write-*")), [])

    def test_stale_destination_is_preserved(self):
        root = platform.SecureRoot(self.root)
        target = self.root / "file"
        target.write_bytes(b"old")
        before = target.stat()
        target.write_bytes(b"a newer local edit")
        with self.assertRaises(platform.StaleFile):
            root.atomic_write("file", b"remote old edit", expected_stat=before)
        self.assertEqual(target.read_bytes(), b"a newer local edit")

    def test_expected_absence_and_pinned_remove_mkdir(self):
        secure = platform.SecureRoot(self.root)
        secure.mkdir("nested/deep")
        target = secure.atomic_write("nested/deep/file", b"new", expected_stat=False)
        with self.assertRaises(platform.StaleFile):
            secure.atomic_write("nested/deep/file", b"overwrite", expected_stat=False)
        before = target.stat()
        target.write_bytes(b"changed")
        with self.assertRaises(platform.StaleFile):
            secure.remove("nested/deep/file", expected_stat=before)
        self.assertTrue(secure.remove("nested/deep/file", expected_stat=target.stat()))
        self.assertTrue(secure.remove("nested/deep", directory=True))
        self.assertFalse(secure.remove("nested/deep/file", expected_stat=False))

    def test_safe_relative_portable_names(self):
        for value in ["../x", "a/../x", "a\\..\\x", "C:/x", "C:x", "/x", "//host/share",
                      "a//x", "a/./x", "a/", "NUL", "nul.txt", "aux.log", "COM1", "LPT².txt",
                      "CONIN$", "a.", "a ", "x:ads", "a\x00b", "a?", "\ud800"]:
            with self.subTest(value=repr(value)), self.assertRaises(platform.UnsafePath):
                platform.validate_relative(value)
        self.assertEqual(platform.validate_relative("notes/COM10.txt"), "notes/COM10.txt")
        self.assertEqual(platform.validate_relative("日本語/file.txt"), "日本語/file.txt")

    def test_secure_root_creation_and_read(self):
        secure = platform.SecureRoot(self.root)
        secure.atomic_write("nested/deep/file.txt", b"durable bytes")
        with secure.open_read("nested/deep/file.txt") as stream:
            self.assertEqual(stream.read(), b"durable bytes")
        target = self.root / "nested/deep/file.txt"
        staged = target.parent / "staged"
        staged.write_bytes(b"replace")
        platform.atomic_replace(staged, target)
        self.assertFalse(staged.exists())
        self.assertEqual(target.read_bytes(), b"replace")

    def _make_link(self, link, target):
        try:
            link.symlink_to(target, target_is_directory=target.is_dir())
        except OSError:
            if not platform.WINDOWS:
                raise
            result = subprocess.run(["cmd", "/d", "/c", "mklink", "/J", str(link), str(target)], capture_output=True)
            if result.returncode:
                self.fail("Windows runner cannot create either symlink or junction: " + result.stderr.decode(errors="replace"))

    def test_native_link_or_junction_never_escapes_root(self):
        outside = self.base / "outside"
        outside.mkdir()
        (outside / "keep.txt").write_bytes(b"outside original")
        self._make_link(self.root / "escape", outside)
        secure = platform.SecureRoot(self.root)
        for action in [lambda: secure.path("escape/keep.txt"),
                       lambda: secure.atomic_write("escape/keep.txt", b"overwrite"),
                       lambda: platform.atomic_copy(self.base / "source", self.root / "escape/new.txt")]:
            with self.assertRaises((platform.UnsafePath, OSError)):
                action()
        self.assertEqual((outside / "keep.txt").read_bytes(), b"outside original")
        self.assertFalse((outside / "new.txt").exists())
        with self.assertRaises(platform.UnsafePath):
            platform.validate_root(self.root / "escape")

    def test_private_state_is_separate_and_restricted(self):
        paths = platform.PrivatePaths.for_user(self.base / "private")
        self.assertNotEqual(paths.state, paths.secrets)
        self.assertNotIn(self.root, paths.root.parents)
        if platform.WINDOWS:
            program = "$a=Get-Acl -LiteralPath '" + str(paths.secrets).replace("'", "''") + "'; [pscustomobject]@{Protected=$a.AreAccessRulesProtected;Sids=@($a.Access | ForEach-Object {$_.IdentityReference.Translate([System.Security.Principal.SecurityIdentifier]).Value})}|ConvertTo-Json -Compress"
            value = json.loads(subprocess.check_output(["powershell.exe", "-NoProfile", "-Command", program,
                                                       ], text=True))
            self.assertTrue(value["Protected"])
            self.assertIn("S-1-5-18", value["Sids"])
            self.assertEqual(len(set(value["Sids"])), 2)
        else:
            self.assertEqual(paths.secrets.stat().st_mode & 0o777, 0o700)

    @unittest.skipUnless(platform.WINDOWS, "native Windows names/sharing")
    def test_windows_case_alias_and_open_destination(self):
        secure = platform.SecureRoot(self.root)
        (self.root / "Notes").mkdir()
        with self.assertRaises(platform.UnsafePath):
            secure.atomic_write("notes/file.txt", b"alias")
        target = secure.atomic_write("held.txt", b"keep original")
        handle = platform._win_open(target, access=0x80000000, share=1, flags=0)
        try:
            with self.assertRaises(OSError):
                secure.atomic_write("held.txt", b"replacement")
            self.assertEqual(target.read_bytes(), b"keep original")
        finally:
            platform._kernel.CloseHandle(handle)
        secure.atomic_write("held.txt", b"after close")
        self.assertEqual(target.read_bytes(), b"after close")

    @unittest.skipUnless(platform.WINDOWS, "native Windows extended-path names")
    def test_windows_real_restricted_names_are_rejected(self):
        secure = platform.SecureRoot(self.root)
        # The extended Win32 namespace can create names ordinary Windows APIs
        # alias or normalize. They must never become portable peer paths.
        for name in ("trailing.", "trailing ", "NUL.txt"):
            handle = platform._kernel.CreateFileW(platform._win_path(self.root / name),
                0x40000000, 7, None, 1, 0x80, None)
            if handle == platform._INVALID_HANDLE:
                self.fail("Native restricted-name fixture creation failed: " + str(platform.ctypes.get_last_error()))
            platform._kernel.CloseHandle(handle)
            try:
                self.assertIn(name, os.listdir(self.root))
                with self.assertRaises(platform.UnsafePath):
                    secure.atomic_write(name, b"must not write")
            finally:
                os.unlink(platform._win_path(self.root / name))


class NativeWatcherTests(TemporaryRootTests):
    def _wait_paths(self, watcher, paths, timeout=5):
        seen = set()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            seen.update(event.path for event in watcher.poll(0.2) if event.kind != "gap")
            if set(paths) <= seen:
                return seen
        self.fail("Missing native notifications: " + repr(set(paths) - seen))

    def _ready(self, watcher):
        deadline = time.monotonic() + 5
        while not watcher.ready:
            watcher.poll(0)
            self.assertLess(time.monotonic(), deadline)
        watcher.poll(0)

    def test_real_nested_create_write_rename_delete(self):
        (self.root / "existing/deep").mkdir(parents=True)
        with platform.watch({"files": self.root}) as watcher:
            self._ready(watcher)
            (self.root / "existing/deep/file.txt").write_bytes(b"one")
            self._wait_paths(watcher, ["existing/deep/file.txt"])
            (self.root / "existing/deep/file.txt").write_bytes(b"two")
            self._wait_paths(watcher, ["existing/deep/file.txt"])
            (self.root / "existing").rename(self.root / "renamed")
            self._wait_paths(watcher, ["existing", "renamed"])
            self._ready(watcher)
            (self.root / "renamed/deep/file.txt").write_bytes(b"three")
            self._wait_paths(watcher, ["renamed/deep/file.txt"])
            (self.root / "renamed/deep/file.txt").unlink()
            self._wait_paths(watcher, ["renamed/deep/file.txt"])
            (self.root / "new/deep").mkdir(parents=True)
            self._wait_paths(watcher, ["new"])
            self._ready(watcher)
            (self.root / "new/deep/new.txt").write_bytes(b"nested")
            self._wait_paths(watcher, ["new/deep/new.txt"])

    def test_idle_uses_native_wait_and_never_scans_or_hashes(self):
        with platform.watch(self.root) as watcher:
            self._ready(watcher)
            with patch.object(platform.os, "scandir", side_effect=AssertionError("idle tree enumeration")):
                begin = time.monotonic()
                cpu = time.process_time()
                self.assertEqual(watcher.poll(0.15), [])
                self.assertGreater(time.monotonic() - begin, 0.12)
                self.assertLess(time.process_time() - cpu, 0.08)

    def test_fast_close_cancels_native_wait(self):
        for _ in range(10):
            watcher = platform.watch(self.root)
            watcher.close()
            self.assertEqual(watcher.poll(0), [])

    def test_exclusions_and_bounded_overflow_signal(self):
        with platform.watch({"files": self.root}, {"files": ["ignored", "*.bak"]}, max_events=2) as watcher:
            self._ready(watcher)
            (self.root / "ignored").mkdir()
            (self.root / "ignored/private").write_text("excluded")
            (self.root / "file.bak").write_text("excluded")
            events = watcher.poll(0.2)
            self.assertFalse(any(event.path.startswith("ignored") or event.path.endswith(".bak") for event in events))
            # Queue capacity is an application-side overflow even if the native
            # kernel's much larger buffer has not overflowed. Both require gap.
            for index in range(20):
                (self.root / ("file" + str(index))).write_text("x")
            time.sleep(0.05)
            events = watcher.poll(0.2)
            self.assertTrue(any(event.kind == "gap" for event in events))
            self.assertLessEqual(len(events), 3)

    @unittest.skipIf(platform.WINDOWS, "Linux incremental registration")
    def test_startup_is_bounded_and_constructor_does_not_walk(self):
        for index in range(20):
            (self.root / ("directory" + str(index))).mkdir()
        with patch.object(platform.os, "scandir", side_effect=AssertionError("constructor tree walk")):
            watcher = platform.watch(self.root, startup_entries=3)
        try:
            self.assertEqual(len(watcher.paths), 1)
            watcher.poll(0)
            self.assertLessEqual(len(watcher.paths), 4)
            self.assertFalse(watcher.ready)
            self._ready(watcher)
            self.assertEqual(len(watcher.paths), 21)
        finally:
            watcher.close()


if __name__ == "__main__":
    unittest.main()
