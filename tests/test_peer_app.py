"""Independent installed-app proofs using real processes, HTTP and owned files.

No personal Syncslop state is opened. Set SYNCSLOP_APP_SOURCE and optionally
SYNCSLOP_PEER_CORE_SOURCE while assembling an unmerged development bundle.
"""
import base64
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.parse
import uuid


HERE = Path(__file__).resolve().parents[1]


def eventually(predicate, *, timeout=25, description="condition"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = predicate()
        if result:
            return result
        time.sleep(0.1)
    raise AssertionError("Timed out waiting for " + description)


def code_value(code):
    encoded = code.split(":", 1)[1]
    return json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))


def make_code(value):
    payload = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    return "syncslop1:" + base64.urlsafe_b64encode(payload).decode().rstrip("=")


class InstalledDevice:
    def __init__(self, base, source, name, **overrides):
        self.base, self.source = Path(base), Path(source)
        self.install = self.base / "private"
        self.state = self.install / "state"
        self.secrets = self.install / "secrets"
        self.files = self.base / "data/files"
        self.files.mkdir(parents=True)
        self.state.mkdir(parents=True)
        self.secrets.mkdir()
        self.config = self.state / "config.json"
        initial_files = overrides.pop("initial_files", 0)
        secondary_collection = overrides.pop("secondary_collection", False)
        for index in range(initial_files):
            (self.files / ("initial-" + str(index) + ".txt")).write_bytes(b"initial discovery bytes")
        value = {"version": 1, "private_dir": str(self.state), "secrets_dir": str(self.secrets),
                 "syncslop_root": str(self.base / "data"),
                 "collections": [{"id": "files", "root": str(self.files), "excludes": []}],
                 "peers": [], "device_name": name, "open_browser": False,
                 "peer_port": 0, "dashboard_port": 0, "sync_interval": 0.25,
                 "allow_loopback_pairing": True}
        if secondary_collection:
            second = self.base / "notes"
            second.mkdir()
            value["collections"].append({"id": "notes", "root": str(second), "excludes": []})
        value.update(overrides)
        self.config.write_text(json.dumps(value), encoding="utf-8")
        for filename in ("peer_platform.py", "peer_windows_launcher.py", "peer_windows_vendor.py"):
            shutil.copyfile(self.source / filename, self.install / filename)
        self.cookie = None
        self.cli("install", "--source", str(self.source), "--python", sys.executable,
                 "--config", str(self.config), timeout=60)
        self.refresh_runtime()
        self.sign_in()

    def cli(self, action, *args, timeout=40):
        result = subprocess.run([sys.executable, str(self.install / "peer_windows_launcher.py"),
                                 "--install-dir", str(self.install), action, *args],
                                capture_output=True, text=True, timeout=timeout)
        if result.returncode:
            # These are disposable fixture processes. Preserve the traceback
            # while redacting token-like values before it reaches CI output.
            diagnostic = re.sub(r"[A-Za-z0-9_-]{40,}", "[fixture-token]", result.stderr[-6000:])
            raise AssertionError("Installed CLI " + action + " failed: exit " + str(result.returncode) +
                                 "\n" + diagnostic)
        return json.loads(result.stdout) if result.stdout.strip() else None

    def refresh_runtime(self):
        self.runtime = json.loads((self.state / "runtime.json").read_text(encoding="utf-8"))
        endpoint = urllib.parse.urlsplit(self.runtime["dashboard_url"])
        self.port = endpoint.port
        self.origin = "http://127.0.0.1:" + str(self.port)

    def request(self, method, path, value=None, *, headers=None, cookie=True, direct=False,
                raw_body=None):
        request_headers = {}
        if value is not None or raw_body is not None:
            request_headers.update({"Content-Type": "application/json", "Origin": self.origin})
        if cookie and self.cookie:
            request_headers["Cookie"] = self.cookie
        if direct:
            request_headers["X-Syncslop-Control"] = (self.secrets / "local-control.key").read_text().strip()
        if headers:
            request_headers.update(headers)
        body = raw_body if raw_body is not None else json.dumps(value).encode() if value is not None else None
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=8)
        try:
            connection.request(method, path, body=body, headers=request_headers)
            response = connection.getresponse()
            payload = response.read()
            response_headers = dict(response.getheaders())
            try:
                result = json.loads(payload)
            except (ValueError, UnicodeDecodeError):
                result = payload
            return response.status, result, response_headers
        finally:
            connection.close()

    def sign_in(self):
        status, value, _ = self.request("POST", "/api/ticket", {}, direct=True, cookie=False)
        assert status == 200
        ticket = urllib.parse.urlsplit(value["url"]).fragment.split("=", 1)[1]
        status, _, headers = self.request("POST", "/api/session", {"ticket": ticket}, cookie=False)
        assert status == 200
        self.cookie = headers["Set-Cookie"].split(";", 1)[0]
        self.session_cookie_header = headers["Set-Cookie"]
        return ticket

    def raw_request(self, method, path, headers, body=b""):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=8)
        try:
            connection.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            for key, value in headers:
                connection.putheader(key, value)
            connection.endheaders(body)
            response = connection.getresponse()
            return response.status, response.read()
        finally:
            connection.close()

    def status(self):
        status, value, _ = self.request("GET", "/api/status")
        assert status == 200
        return value

    def submit(self, action, args=None, identifier=None):
        identifier = identifier or uuid.uuid4().hex
        status, value, _ = self.request("POST", "/api/actions",
                                      {"id": identifier, "action": action, "args": args or {}})
        assert status == 202, "GUI control was rejected with HTTP " + str(status)
        assert value["id"] == identifier
        return identifier

    def job(self, identifier):
        status, value, _ = self.request("GET", "/api/jobs/" + identifier)
        assert status == 200
        return value

    def action(self, action, args=None, *, failed=False):
        identifier = self.submit(action, args)
        result = eventually(lambda: (value if (value := self.job(identifier))["state"] in ("done", "failed") else None),
                            description=action + " completion")
        assert result["state"] == ("failed" if failed else "done"), "GUI " + action + " ended " + result["state"]
        return result["result"]

    def restart(self):
        self.cli("stop")
        self.cli("start")
        self.refresh_runtime()
        self.sign_in()

    def crash(self):
        self.refresh_runtime()
        pid = self.runtime["pid"]
        if os.name == "nt":
            result = subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True)
            assert result.returncode == 0
        else:
            os.kill(pid, signal.SIGKILL)
        # The installed CLI verifies creation-time identity before restarting.
        eventually(lambda: not self.cli("status")["running"], timeout=10, description="crashed worker exit")
        self.cli("start")
        self.refresh_runtime()
        self.sign_in()

    def close(self):
        if hasattr(self, "install") and (self.install / "activation.json").exists():
            self.cli("stop")


class AppFixture(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="syncslop-app-proof-")
        self.base = Path(self.temporary.name)
        self.source = self.base / "public-source"
        self.source.mkdir()
        source = Path(os.environ.get("SYNCSLOP_APP_SOURCE", HERE))
        for path in source.iterdir():
            if path.is_file() and path.suffix in (".py", ".html", ".css", ".js") and not path.name.startswith(("test_", "_test_")):
                shutil.copyfile(path, self.source / path.name)
        core = os.environ.get("SYNCSLOP_PEER_CORE_SOURCE")
        if core:
            for filename in ("peer_engine.py", "peer_store.py", "peer_transport.py"):
                shutil.copyfile(Path(core) / filename, self.source / filename)
        # Allows the separate worktree to supply its frozen platform artifacts.
        if not (self.source / "peer_platform.py").exists():
            shutil.copyfile(HERE / "peer_platform.py", self.source / "peer_platform.py")
        for filename in ("peer_windows_launcher.py", "peer_windows_vendor.py"):
            if not (self.source / filename).exists():
                supplied = source / "desktop" / filename
                shutil.copyfile(supplied if supplied.is_file() else HERE / "desktop" / filename,
                                self.source / filename)
        if (source / "vendor/windows").is_dir():
            shutil.copytree(source / "vendor/windows", self.source / "vendor/windows")
        self.devices = []

    def tearDown(self):
        errors = []
        for device in reversed(self.devices):
            try:
                device.close()
            except Exception as error:
                errors.append(type(error).__name__)
        self.temporary.cleanup()
        self.assertFalse(errors, "Fixture workers failed to stop: " + ", ".join(errors))

    def device(self, name, **overrides):
        device = InstalledDevice.__new__(InstalledDevice)
        self.devices.append(device)
        InstalledDevice.__init__(device, self.base / name, self.source, name, **overrides)
        return device

    def pair(self, left, right):
        invitation = left.action("pairing.create", {"name": "Proof left"})["code"]
        reply = right.action("pairing.import", {"code": invitation})["reply"]
        left.action("pairing.confirm", {"code": reply})
        eventually(lambda: bool(left.status()["peers"]) and bool(right.status()["peers"]), description="two-way pairing")
        return invitation, reply

    def place(self, device, name, content):
        """Add a file already complete; a vault rightly keeps any partial version it sees."""
        ready = device.base / name
        ready.write_bytes(content)
        return ready.rename(device.files / name)

    def wait_bytes(self, device, relative, content):
        path = device.files / relative
        return eventually(lambda: path.is_file() and path.read_bytes() == content,
                          description="watcher-discovered file " + relative)


class InstalledAppTests(AppFixture):
    def test_paused_folder_receives_durable_bytes_while_another_folder_is_active(self):
        left = self.device("partial-pause-left", secondary_collection=True)
        right = self.device("partial-pause-right", secondary_collection=True)
        self.pair(left, right)
        right.action("sync.pause", {"collection": "files"})
        self.assertFalse(right.status()["paused"]["notes"])
        payload = b"received durably without applying to a paused folder"
        (left.files / "received-paused.bin").write_bytes(payload)
        eventually(lambda: right.status()["pending_apply"] > 0,
                   description="paused folder accepts a durable incoming version")
        self.assertFalse((right.files / "received-paused.bin").exists())
        right.crash()
        self.assertTrue(right.status()["paused"]["files"])
        self.assertGreater(right.status()["pending_apply"], 0)
        self.assertFalse((right.files / "received-paused.bin").exists())
        right.action("sync.resume", {"collection": "files"})
        self.wait_bytes(right, "received-paused.bin", payload)
        eventually(lambda: right.status()["pending_apply"] == 0,
                   description="resumed durable incoming bytes applied")

    def test_unavailable_storage_keeps_dashboard_and_retries_without_recreation(self):
        left, right = self.device("mounted-left"), self.device("mounted-right")
        self.pair(left, right)
        identity = left.status()["device_id"]
        peer_endpoint = urllib.parse.urlsplit(left.status()["peer_url"])
        right.cli("stop")
        payload = b"pending bytes stay on disconnected storage"
        (left.files / "saved-pending.txt").write_bytes(payload)
        digest = hashlib.sha256(payload).hexdigest()
        captured = left.base / "data/bridge/objects" / digest[:2] / digest
        eventually(lambda: captured.is_file() and captured.read_bytes() == payload,
                   description="pending bytes captured before storage disconnect")
        left.cli("stop")
        storage = left.base / "data"
        disconnected = left.base / "disconnected-storage"
        storage.rename(disconnected)
        right.cli("start")
        right.refresh_runtime()
        right.sign_in()
        (right.files / "waiting-for-mounted.txt").write_bytes(b"waiting for the mounted device")
        eventually(lambda: any(p["pending"] for p in right.status()["peers"].values()),
                   description="peer retains unacknowledged changes")
        left.cli("start")
        left.refresh_runtime()
        left.sign_in()
        status, health, _ = left.request("GET", "/api/health", cookie=False)
        self.assertEqual(status, 200)
        self.assertTrue(health["running"])
        self.assertFalse(health["engine_ready"])
        self.assertFalse(left.status()["engine_ready"])
        self.assertEqual(left.status()["device_id"], identity)
        self.assertFalse(storage.exists(), "Disconnected storage must never be replaced by an empty directory")
        with self.assertRaises(OSError):
            socket.create_connection((peer_endpoint.hostname, peer_endpoint.port), timeout=2)
        self.assertTrue(any(p["pending"] for p in right.status()["peers"].values()))
        disconnected.rename(storage)
        self.assertTrue(left.action("sync.retry", {})["engine_ready"])
        eventually(lambda: left.status()["engine_ready"], description="GUI reconnect storage")
        self.assertEqual(left.status()["device_id"], identity)
        self.wait_bytes(right, "saved-pending.txt", payload)
        self.wait_bytes(left, "waiting-for-mounted.txt", b"waiting for the mounted device")

    def test_cold_health_and_dashboard_ready_before_bounded_discovery(self):
        device = self.device("cold-start", initial_files=1500)
        ready = json.loads((device.state / "startup-ready.json").read_text())
        self.assertTrue(ready["running"])
        self.assertEqual(ready["progress"]["files"]["scanned"], 0)
        self.assertEqual(ready["progress"]["files"]["phase"], "not-scanned")
        self.assertEqual(device.request("GET", "/api/health", cookie=False)[0], 200)
        self.assertEqual(device.request("GET", "/", cookie=False)[0], 200)
        self.assertLess(device.status()["progress"]["files"]["scanned"], 1500)

    def test_lan_tls_pairing_without_vpn_and_pinned_identity_restart(self):
        # UDP connect asks the kernel for its interface choice without sending
        # a packet or contacting a public service.
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route:
            route.connect(("192.0.2.1", 9))
            address = route.getsockname()[0]
        self.assertFalse(address.startswith("127."), "LAN proof requires a local interface")
        left = self.device("tls-left", allow_loopback_pairing=False)
        right = self.device("tls-right", allow_loopback_pairing=False)
        for device in (left, right):
            options = {"choice": "existing", "local_network": True, "device_address": address}
            self.assertFalse(device.action("network.plan", options)["blockers"])
            self.assertEqual(device.action("network.apply", options)["phase"], "ready")
            self.assertTrue(device.status()["peer_url"].startswith("https://"))
        invitation, reply = self.pair(left, right)
        invite_value, reply_value = code_value(invitation), code_value(reply)
        for value in (invite_value, reply_value):
            self.assertTrue(value["url"].startswith("https://"))
            self.assertEqual(len(value["tls_fingerprint"]), 64)
            self.assertNotEqual(value.get("transport"), "vpn")
        (left.files / "tls-transfer.bin").write_bytes(b"encrypted LAN bytes\x00\xff")
        self.wait_bytes(right, "tls-transfer.bin", b"encrypted LAN bytes\x00\xff")
        left.restart()
        self.assertEqual(code_value(left.action("pairing.create", {})["code"])["tls_fingerprint"],
                         invite_value["tls_fingerprint"])
        (right.files / "after-tls-restart.txt").write_bytes(b"stable pinned identity")
        self.wait_bytes(left, "after-tls-restart.txt", b"stable pinned identity")

    def test_two_way_pairing_native_watch_offline_restart_and_restore(self):
        left, right = self.device("left"), self.device("right")
        self.pair(left, right)
        identities = left.status()["device_id"], right.status()["device_id"]
        (left.files / "nested").mkdir()
        (left.files / "nested/from-left.bin").write_bytes(b"left\x00watcher\xff")
        (right.files / "from-right.txt").write_bytes(b"right watcher bytes")
        self.wait_bytes(right, "nested/from-left.bin", b"left\x00watcher\xff")
        self.wait_bytes(left, "from-right.txt", b"right watcher bytes")

        right.cli("stop")
        offline = b"durable while peer offline"
        (left.files / "offline.txt").write_bytes(offline)
        digest = hashlib.sha256(offline).hexdigest()
        captured = left.base / "data/bridge/objects" / digest[:2] / digest
        eventually(lambda: captured.is_file() and captured.read_bytes() == offline,
                   description="exact offline bytes captured durably before restart")
        left.restart()
        self.assertEqual(left.status()["device_id"], identities[0])
        right.cli("start")
        right.refresh_runtime()
        right.sign_in()
        self.wait_bytes(right, "offline.txt", b"durable while peer offline")
        self.assertEqual(right.status()["device_id"], identities[1])

        right.action("sync.pause", {"collection": "files"})
        (left.files / "paused.txt").write_bytes(b"received while paused")
        eventually(lambda: right.status()["pending_apply"] > 0 or
                   any(p["pending"] > 0 for p in left.status()["peers"].values()),
                   description="durable paused change at either owning peer")
        self.assertFalse((right.files / "paused.txt").exists())
        right.crash()
        self.assertTrue(right.status()["paused"]["files"])
        self.assertFalse((right.files / "paused.txt").exists())
        right.action("sync.resume", {"collection": "files"})
        self.wait_bytes(right, "paused.txt", b"received while paused")

        (left.files / "offline.txt").unlink()
        record = eventually(lambda: next((r for r in left.status()["trash"]
                                          if r["path"] == "offline.txt" and r["reason"] == "manual-deletion"), None),
                            description="manual deletion retained in trash")
        held = eventually(lambda: next((r for r in right.status()["held_deletions"]
                                        if any(d["path"] == "offline.txt" for d in r["deletions"])), None),
                          description="small-folder deletion approval")
        self.assertTrue((right.files / "offline.txt").is_file())
        right.action("deletions.approve", {"id": held["id"]})
        eventually(lambda: not (right.files / "offline.txt").exists(), description="approved peer deletion")
        left.action("trash.restore", {"id": record["id"]})
        self.wait_bytes(left, "offline.txt", b"durable while peer offline")
        self.wait_bytes(right, "offline.txt", b"durable while peer offline")

    def test_local_ui_auth_origin_host_body_and_private_assets(self):
        device = self.device("security")
        status, health, _ = device.request("GET", "/api/health", cookie=False)
        self.assertEqual(status, 200)
        self.assertEqual(set(health), {"running", "pid", "config_digest", "engine_ready"})
        self.assertEqual(device.request("GET", "/api/status", cookie=False)[0], 401)
        self.assertEqual(device.request("GET", "/api/status", headers={"Host": "attacker.example"})[0], 403)
        ticket = device.sign_in()
        self.assertEqual(device.request("POST", "/api/session", {"ticket": ticket}, cookie=False)[0], 401)
        self.assertIn("HttpOnly", device.session_cookie_header)
        self.assertIn("SameSite=Strict", device.session_cookie_header)
        action = {"action": "sync.pause", "args": {"collection": "files"}}
        for headers in ({"Origin": "http://attacker.example"}, {"Origin": "null"},
                        {"Content-Type": "text/plain"}, {"Transfer-Encoding": "chunked"},
                        {"Host": "attacker.example"}):
            self.assertIn(device.request("POST", "/api/actions", action, headers=headers)[0], (400, 403))
        self.assertEqual(device.request("POST", "/api/actions", action, cookie=False)[0], 401)
        self.assertEqual(device.request("POST", "/api/actions", raw_body=b"{")[0], 400)
        self.assertEqual(device.request("POST", "/api/actions", raw_body=b"x" * 65537)[0], 400)
        self.assertEqual(device.request("GET", "/api/status?offset=100")[0], 200)
        self.assertEqual(device.request("GET", "/api/status?offset=-1")[0], 400)
        for asset in ("/", "/peer_dashboard.js", "/peer_dashboard.css"):
            status, body, headers = device.request("GET", asset, cookie=False)
            self.assertEqual(status, 200)
            self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
            self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
            self.assertEqual(headers["Referrer-Policy"], "no-referrer")
            self.assertEqual(headers["Cache-Control"], "no-store")
            key = (device.secrets / "local-control.key").read_bytes().strip()
            self.assertNotIn(key, body)
        self.assertFalse(device.status()["paused"]["files"])

    def test_pairing_rejects_malformed_expired_conflicting_and_forged_codes(self):
        left, right = self.device("inviter"), self.device("invitee")
        invitation = left.action("pairing.create", {})["code"]
        for invalid in ("not-a-code", "syncslop1:***", make_code({**code_value(invitation), "expires": int(time.time()) - 1})):
            right.action("pairing.import", {"code": invalid}, failed=True)
        self.assertFalse(right.status()["peers"])
        reply = right.action("pairing.import", {"code": invitation})["reply"]
        same = right.action("pairing.import", {"code": invitation})["reply"]
        self.assertEqual(reply, same)
        altered = code_value(invitation)
        altered["name"] = "conflicting invitation"
        right.action("pairing.import", {"code": make_code(altered)}, failed=True)
        forged = code_value(reply)
        forged["proof"] = "0" * 64
        left.action("pairing.confirm", {"code": make_code(forged)}, failed=True)
        self.assertFalse(left.status()["peers"])
        left.action("pairing.confirm", {"code": reply})
        left.action("pairing.confirm", {"code": reply})
        self.assertEqual(len(left.status()["peers"]), 1)
        self.assertEqual(len(right.status()["peers"]), 1)

    def test_failed_folder_and_network_changes_restore_running_peer(self):
        left, right = self.device("rollback-left"), self.device("rollback-right")
        self.pair(left, right)
        original = json.loads(left.config.read_text())
        folders = original["collections"] + [{"id": "private", "root": str(left.state), "excludes": []}]
        left.action("settings.save", {"collections": folders}, failed=True)
        self.assertEqual(json.loads(left.config.read_text()), original)
        self.assertTrue(left.status()["running"])
        left.action("network.apply", {"choice": "existing", "local_network": True,
                                      "device_address": "192.0.2.199"}, failed=True)
        self.assertEqual(json.loads(left.config.read_text()), original)
        self.assertTrue(left.status()["running"])
        (right.files / "after-rejected-change.txt").write_bytes(b"worker still synchronizes")
        self.wait_bytes(left, "after-rejected-change.txt", b"worker still synchronizes")

    def test_acknowledged_controls_survive_process_crash_and_id_replay(self):
        device = self.device("journal")
        identifiers = [device.submit("sync.pause", {"collection": "files"}) for _ in range(12)]
        # A real worker executes at most one control per event-loop iteration;
        # acknowledged controls left queued must survive abrupt termination.
        self.assertEqual(device.job(identifiers[-1])["state"], "queued")
        device.crash()
        eventually(lambda: device.job(identifiers[-1])["state"] == "done", description="durable queued control replay")
        self.assertTrue(device.status()["paused"]["files"])
        device.action("sync.resume", {"collection": "files"})
        eventually(lambda: not device.status()["paused"]["files"], description="completed resume in status snapshot")
        device.submit("sync.pause", {"collection": "files"}, identifiers[-1])
        self.assertEqual(device.job(identifiers[-1])["state"], "done")
        time.sleep(0.4)
        self.assertFalse(device.status()["paused"]["files"])
        status, _, _ = device.request("POST", "/api/actions", {"id": identifiers[-1],
                                    "action": "sync.resume", "args": {"collection": "files"}})
        self.assertEqual(status, 400)

    def test_ambiguous_security_headers_are_rejected(self):
        device = self.device("headers")
        host = "127.0.0.1:" + str(device.port)
        code, _ = device.raw_request("GET", "/api/health", [("Host", host), ("Host", "attacker.example")])
        self.assertIn(code, (400, 403))
        body = json.dumps({"action": "sync.pause", "args": {"collection": "files"}}).encode()
        required = [("Host", host), ("Origin", device.origin), ("Cookie", device.cookie),
                    ("Content-Type", "application/json"), ("Content-Length", str(len(body)))]
        for duplicate in (("Origin", "http://attacker.example"), ("Content-Length", "1"),
                          ("Content-Type", "text/plain"), ("Cookie", "syncslop_session=untrusted")):
            code, _ = device.raw_request("POST", "/api/actions", required + [duplicate], body)
            self.assertIn(code, (400, 403))
        self.assertFalse(device.status()["paused"]["files"])

    def test_control_retry_after_lost_ack_and_process_crash(self):
        device = self.device("lost-ack")
        identifier = uuid.uuid4().hex
        body = json.dumps({"id": identifier, "action": "sync.pause", "args": {"collection": "files"}}).encode()
        connection = http.client.HTTPConnection("127.0.0.1", device.port, timeout=5)
        # The client deliberately never reads an acknowledgment. The request
        # may or may not have committed before the real process is killed.
        connection.request("POST", "/api/actions", body=body, headers={"Origin": device.origin,
                           "Cookie": device.cookie, "Content-Type": "application/json"})
        connection.close()
        device.crash()
        device.submit("sync.pause", {"collection": "files"}, identifier)
        eventually(lambda: device.job(identifier)["state"] == "done", description="retry after lost acknowledgment")
        eventually(lambda: device.status()["paused"]["files"], description="retried control effect")
        device.action("sync.resume", {"collection": "files"})
        eventually(lambda: not device.status()["paused"]["files"], description="resume after retried control")
        device.submit("sync.pause", {"collection": "files"}, identifier)
        self.assertEqual(device.job(identifier)["state"], "done")
        time.sleep(0.4)
        self.assertFalse(device.status()["paused"]["files"])


if __name__ == "__main__":
    unittest.main()
