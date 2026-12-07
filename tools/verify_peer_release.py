#!/usr/bin/env python3
"""Build and prove signed peer source and standalone Windows bootstrap artifacts.

The bootstrap kit has a distinct signed package and exact inventory. Its core
update ZIP remains the narrow peer_installer format. Private signing keys never
enter either archive. Optional activation proofs use disposable owned devices.
"""
from __future__ import annotations
from contextlib import closing
import argparse
import base64
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
import zipfile

SOURCE = Path(__file__).resolve().parents[1]
KIT_PACKAGE = "syncslop-peer-windows-bootstrap"
EMBEDDED_NAME = "python-3.13.16-embed-amd64.zip"
EMBEDDED_SHA256 = "97dae5274cc54867065e8d5a3226e48c35017ed332a0fdb0e27d5b5821961297"
WINDOWS_SOURCES = {
    "peer_windows_launcher.py": "desktop/peer_windows_launcher.py",
    "peer_windows_vendor.py": "desktop/peer_windows_vendor.py",
    "install-windows.ps1": "install-windows.ps1",
    "README-Windows.md": "docs/windows-install.md",
}
MAX_KIT = 128 * 1024 * 1024


def module(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    value = importlib.util.module_from_spec(spec)
    sys.modules[name] = value
    spec.loader.exec_module(value)
    return value


def digest(content):
    return hashlib.sha256(content).hexdigest()


def checked_file(path, maximum=MAX_KIT):
    path = Path(path)
    if path.is_symlink() or not path.is_file() or path.stat().st_size > maximum:
        raise ValueError("Expected a bounded regular artifact file")
    return path.read_bytes()


def fetch_embedded(target):
    target = Path(target)
    if target.exists():
        content = checked_file(target)
    else:
        url = "https://www.python.org/ftp/python/3.13.16/" + EMBEDDED_NAME
        with urllib.request.urlopen(url, timeout=45) as response:
            final = urllib.parse.urlsplit(response.url)
            if final.scheme != "https" or final.hostname != "www.python.org":
                raise ValueError("Embedded Python redirected outside its official host")
            content = response.read(32 * 1024 * 1024 + 1)
        if len(content) > 32 * 1024 * 1024:
            raise ValueError("Embedded runtime exceeds the download bound")
    if digest(content) != EMBEDDED_SHA256:
        raise ValueError("Embedded Python failed its official pinned hash")
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    return target


def core_proof(installer, source, bundle, metadata, public_key):
    release = installer.verify_metadata(metadata, public_key)
    data = installer._bundle(bundle, release, public_key)
    for name, content in data.items():
        if name == "peer_release_key.json":
            if installer._key(json.loads(content)) != installer._key(public_key):
                raise ValueError("Embedded release authority differs from external trust")
        elif content != checked_file(source / name, installer.MAX_FILE):
            raise ValueError("Peer artifact source differs from checkout: " + name)
    if "LICENSE" not in data or not data["LICENSE"]:
        raise ValueError("Peer source license is missing")
    altered = json.loads(Path(metadata).read_bytes())
    altered["release"]["version"] += 1
    try:
        installer.verify_metadata(altered, public_key)
    except installer.InstallError:
        pass
    else:
        raise ValueError("Modified release metadata was accepted")
    wrong = installer._key(public_key)
    wrong["n"] = format(int(wrong["n"], 16) ^ 2, "x")
    try:
        installer.verify_metadata(metadata, wrong)
    except installer.InstallError:
        pass
    else:
        raise ValueError("Unrelated external authority was accepted")
    return release, data


def bootstrap_sources():
    command = (b'@echo off\r\nsetlocal\r\n'
               b'powershell.exe -NoLogo -NoProfile -STA -ExecutionPolicy Bypass -File "%~dp0Install-Syncslop.ps1" %*\r\n'
               b'set "syncslop_exit=%ERRORLEVEL%"\r\n'
               b'exit /b %syncslop_exit%\r\n')
    script = ("[CmdletBinding()]\n"
              "param(\n"
              "    [string]$InstallDir, [string]$SyncslopRoot, [string]$CollectionRoot,\n"
              "    [ValidateSet('Sync', 'ReceiveVault', 'SendDirect')][string]$SetupMode,\n"
              "    [string]$PythonExe, [string]$ShortcutRoot,\n"
              "    [switch]$NonInteractive, [switch]$NoStartup, [switch]$NoDesktopShortcut\n"
              ")\n"
              "$ErrorActionPreference = 'Stop'\n"
              "try {\n"
              "if ($env:OS -ne 'Windows_NT') { throw 'Run this installer on Windows after extracting the entire ZIP.' }\n"
              "if ($env:PROCESSOR_ARCHITECTURE -eq 'ARM64' -or $env:PROCESSOR_ARCHITEW6432 -eq 'ARM64') { throw 'This release kit supports x64 Windows. Native ARM64 TLS is not included.' }\n"
              "$archive = Join-Path $PSScriptRoot 'runtime/" + EMBEDDED_NAME + "'\n"
              "if ((Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash.ToLowerInvariant() -ne '" + EMBEDDED_SHA256 + "') { throw 'Embedded runtime digest mismatch' }\n"
              "& (Join-Path $PSScriptRoot 'install-windows.ps1') -SourceDir $PSScriptRoot -EmbeddedArchive $archive @PSBoundParameters\n"
              "if ($LASTEXITCODE -ne 0) { throw 'Syncslop installation did not finish' }\n"
              "} catch {\n"
              "Write-Host ('Syncslop setup stopped: ' + $_.Exception.Message)\n"
              "if (-not $NonInteractive) {\n"
              "    Add-Type -AssemblyName System.Windows.Forms\n"
              "    [void][System.Windows.Forms.MessageBox]::Show(\n"
              "        ($_.Exception.Message + \"`r`n`r`nKeep all files together in the extracted folder and run Install-Syncslop.cmd again. If Syncslop was already configured, its saved folders and pairing are kept.\"),\n"
              "        'Syncslop setup stopped', [System.Windows.Forms.MessageBoxButtons]::OK, [System.Windows.Forms.MessageBoxIcon]::Information)\n"
              "}\n"
              "exit 1\n"
              "}\n"
              "exit 0\n")
    return {"Install-Syncslop.cmd": command, "Install-Syncslop.ps1": script.encode()}


def kit_contents(installer, source, bundle, metadata, public_key, embedded):
    release, contents = core_proof(installer, source, bundle, metadata, public_key)
    contents = dict(contents)
    for name, relative in WINDOWS_SOURCES.items():
        contents[name] = checked_file(source / relative, installer.MAX_FILE)
    if EMBEDDED_SHA256.encode() not in contents["install-windows.ps1"]:
        raise ValueError("PowerShell runtime pin differs from the kit lock")
    vendor = module(source / WINDOWS_SOURCES["peer_windows_vendor.py"], "kit_vendor_under_test")
    wheel_root = source / "vendor/windows"
    wheel_manifest = checked_file(wheel_root / "manifest.json", 65536)
    declared = json.loads(wheel_manifest)
    expected = {"schema": 1, "wheels": [{"filename": name, "sha256": checksum}
                 for name, checksum in vendor.WHEEL_LOCKS.items()]}
    if declared != expected:
        raise ValueError("Windows dependency manifest differs from the complete source lock")
    contents["vendor/windows/manifest.json"] = wheel_manifest
    for name, checksum in vendor.WHEEL_LOCKS.items():
        content = checked_file(wheel_root / name, 32 * 1024 * 1024)
        if digest(content) != checksum:
            raise ValueError("Windows wheel differs from its pinned hash")
        contents["vendor/windows/" + name] = content
    runtime = checked_file(embedded, 32 * 1024 * 1024)
    if digest(runtime) != EMBEDDED_SHA256:
        raise ValueError("Standalone Windows runtime differs from its official pin")
    contents["runtime/" + EMBEDDED_NAME] = runtime
    contents[release["bundle_name"]] = checked_file(bundle)
    contents[Path(release["bundle_name"]).with_suffix(".json").name] = checked_file(metadata, 65536)
    contents.update(bootstrap_sources())
    contents["source-manifest.json"] = installer.encoded({"format": 1, "package": KIT_PACKAGE,
        "architecture": "amd64", "files": {name: digest(content) for name, content in sorted(contents.items())}}) + b"\n"
    return release, contents


def build_kit(installer, output, contents, version, signing_key):
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for name, content in sorted(contents.items()):
            entry = zipfile.ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0))
            entry.external_attr = 0o100600 << 16
            entry.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(entry, content)
    payload = {"format": 1, "package": KIT_PACKAGE, "version": version, "architecture": "amd64",
               "bundle_name": output.name, "bytes": output.stat().st_size, "sha256": digest(output.read_bytes()),
               "files": {name: digest(content) for name, content in sorted(contents.items())}}
    signature = subprocess.run(["openssl", "dgst", "-sha256", "-sign", str(signing_key)],
                              input=installer.encoded(payload), capture_output=True, check=True).stdout
    output.with_suffix(".json").write_bytes(installer.encoded({"release": payload,
                                          "signature": base64.b64encode(signature).decode()}) + b"\n")


def verify_kit(installer, kit, expected, public_key, version):
    metadata = json.loads(checked_file(Path(kit).with_suffix(".json"), 65536))
    if not isinstance(metadata, dict) or set(metadata) != {"release", "signature"}:
        raise ValueError("Unsupported bootstrap signature envelope")
    value = metadata["release"]
    fields = {"format", "package", "version", "architecture", "bundle_name", "bytes", "sha256", "files"}
    if set(value) != fields or value["format"] != 1 or value["package"] != KIT_PACKAGE or value["version"] != version or value["architecture"] != "amd64":
        raise ValueError("Unsupported standalone Windows kit")
    installer._signature(value, metadata["signature"], installer._key(public_key))
    content = checked_file(kit)
    if value["bundle_name"] != Path(kit).name or value["bytes"] != len(content) or value["sha256"] != digest(content):
        raise ValueError("Bootstrap archive differs from its signed metadata")
    if value["files"] != {name: digest(body) for name, body in sorted(expected.items())}:
        raise ValueError("Bootstrap signed inventory differs from source and dependency locks")
    with zipfile.ZipFile(kit) as archive:
        names = archive.namelist()
        if len(names) != len(set(names)) or set(names) != set(expected):
            raise ValueError("Bootstrap members differ from the exact allowlist")
        total = 0
        for entry in archive.infolist():
            total += entry.file_size
            if total > MAX_KIT or entry.file_size > 32 * 1024 * 1024:
                raise ValueError("Bootstrap expansion exceeds its bound")
            if entry.flag_bits & 1 or stat.S_IFMT(entry.external_attr >> 16) not in (0, stat.S_IFREG):
                raise ValueError("Bootstrap entry is encrypted or nonregular")
            if archive.read(entry) != expected[entry.filename]:
                raise ValueError("Bootstrap bytes differ from the reviewed source")
    # Distinct formats cannot accidentally feed privileged bootstrap files to
    # the live portable updater.
    try:
        installer.verify_metadata(metadata, public_key)
    except installer.InstallError:
        pass
    else:
        raise ValueError("Portable updater accepted a bootstrap package")


def scan_source(source, contents, scanner, installer, public_key):
    checker = module(source / "tools/verify_public_candidate.py", "kit_public_scan")
    findings = []
    with tempfile.TemporaryDirectory(prefix="syncslop-peer-release-scan-") as temporary:
        root = Path(temporary)
        for name, content in contents.items():
            if Path(name).suffix not in (".py", ".ps1", ".cmd", ".sh", ".html", ".js", ".css", ".json") and name != "LICENSE":
                continue
            for line in content.decode("utf-8").splitlines():
                for rule, pattern in checker.PRIVATE_RULES.items():
                    if pattern.search(line):
                        raise ValueError("Release contains a blocked deployment value: " + rule)
            if name == "source-manifest.json":
                proven = json.loads(content)
                expected = {key: digest(body) for key, body in sorted(contents.items()) if key != name}
                if (set(proven) != {"format", "package", "architecture", "files"} or
                    proven["format"] != 1 or proven["package"] != KIT_PACKAGE or
                    proven["architecture"] != "amd64" or proven["files"] != expected):
                    raise ValueError("Scanner source manifest was not verified against exact artifact bytes")
                proven["files"] = {key: "[verified-public-sha256]" for key in proven["files"]}
                content = installer.encoded(proven)
            elif Path(name).suffix == ".json":
                value = json.loads(content)
                if isinstance(value, dict) and isinstance(value.get("release"), dict) and value["release"].get("package") == "syncslop-peer":
                    proven = installer.verify_metadata(value, public_key)
                    if digest(contents[proven["bundle_name"]]) != proven["sha256"] or any(
                        digest(contents[key]) != checksum for key, checksum in proven["files"].items()):
                        raise ValueError("Scanner signed metadata was not verified against artifact bytes")
                    # Only schema/signature/source-proven public values change
                    # in this temporary scanner copy. URLs and all other fields
                    # retain normal credential detection.
                    value["signature"] = "[verified-public-signature]"
                    value["release"]["sha256"] = "[verified-public-sha256]"
                    value["release"]["files"] = {key: "[verified-public-sha256]" for key in proven["files"]}
                    content = installer.encoded(value)
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
        report = root / "scan-report.json"
        checker.run_scan(scanner, "dir", root, report, findings)
    if findings:
        raise ValueError("Release scanner found redacted findings")


def activation_proof(source, *, native_windows, crash_only=False):
    """Real signed browser updates; crash the external worker after activation.

    The Windows mode invokes the PowerShell installer itself. The adapter mode
    exercises the same activation layout on Linux and requires cryptography
    50.0.2 in the selected interpreter for the staged TLS proof.
    """
    # Running tools/<script>.py puts tools, not the reviewed source root, on
    # sys.path. Recovery imports its platform adapter just as the installed
    # application does; do not depend on the caller's ambient PYTHONPATH.
    sys.path.insert(0, str(source))
    installer = module(source / "peer_installer.py", "activation_installer")
    helper = module(source / "tests/test_peer_app.py", "activation_app_fixture")
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    with tempfile.TemporaryDirectory(prefix="syncslop-native-update-proof-") as temporary:
        base = Path(temporary)
        private = base / "fixture-signing.pem"
        public = base / "fixture-public.json"
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        private.write_bytes(key.private_bytes(serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        if os.name != "nt":
            private.chmod(0o600)
        public.write_bytes(installer.encoded({"n": format(key.public_key().public_numbers().n, "x"), "e": 65537}))
        for crash in ((True,) if crash_only else (False, True)):
            owned = base / ("activation-crash" if crash else "ordinary")
            stage = owned / "source"
            stage.mkdir(parents=True)
            for name in installer.REQUIRED - {"peer_release_key.json"}:
                shutil.copy2(source / name, stage / name)
            for name, relative in WINDOWS_SOURCES.items():
                shutil.copy2(source / relative, stage / name)
            shutil.copy2(public, stage / "peer_release_key.json")
            if native_windows:
                shutil.copytree(source / "vendor/windows", stage / "vendor/windows")
            normal_installer = (stage / "peer_installer.py").read_text()
            diagnostic_installer = normal_installer.replace("        except Exception as error:\n            request['phase'] = 'failed'",
                "        except Exception as error:\n            import traceback; traceback.print_exc()\n            request['phase'] = 'failed'")
            assert diagnostic_installer != normal_installer
            (stage / "peer_installer.py").write_text(diagnostic_installer)
            if crash:
                needle = "            native.activate(Path(state), candidate)\n"
                if normal_installer.count(needle) != 1:
                    raise AssertionError("External native activation fault boundary moved")
                injected = (needle + "            marker=Path(state)/'fixture-activation-crashed'\n"
                    "            if not marker.exists():\n"
                    "                _write(marker,b'crashed after native activation before sidecar commit')\n"
                    "                os._exit(93)\n")
                (stage / "peer_installer.py").write_text(diagnostic_installer.replace(needle, injected))
            if native_windows:
                # Exercise actual PowerShell adoption of the version carried
                # by the signed bootstrap's engine, before testing updates.
                installer.build_bundle(stage, stage / 'initial-peer.zip', private, public, 1)
            device = helper.InstalledDevice.__new__(helper.InstalledDevice)
            try:
                if native_windows:
                    device.base, device.source = owned / "device", stage
                    device.install = device.base / "private"
                    device.state, device.secrets = device.install / "state", device.install / "secrets"
                    device.files = device.base / "data/files"
                    device.config = device.state / "config.json"
                    device.cookie = None
                    command = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                        str(stage / "install-windows.ps1"), "-SourceDir", str(stage), "-InstallDir", str(device.install),
                        "-SyncslopRoot", str(device.base / "data"), "-CollectionRoot", str(device.files),
                        "-PythonExe", sys.executable, "-NonInteractive", "-NoStartup", "-NoDesktopShortcut"]
                    installed = subprocess.run(command, capture_output=True, text=True, timeout=120)
                    if installed.returncode:
                        raise AssertionError("Native signed PowerShell install failed:\n" +
                            re.sub(r"[A-Za-z0-9_-]{40,}", "[fixture-token]", installed.stderr[-6000:]))
                    config = installer._read(device.config)
                    config["sync_interval"] = 0.25
                    installer._json(device.config, config)
                    device.restart()
                else:
                    helper.InstalledDevice.__init__(device, owned / "device", stage, "Adapter proof")
                    manifest = json.loads((device.install / "activation.json").read_bytes())
                    (device.install / "releases" / manifest["version"] / "app/vendor").mkdir()
                    adopted = module(stage / "peer_installer.py", "fixture_adoption_" + str(crash))
                    adopted.adopt_windows(device.install, public, reviewed_source=True)
                    device.restart()
                state = device.install
                assert installer._read(state / 'peer-updates.json', installer.MAX_FILE)['release_version'] == (1 if native_windows else 0)
                before = device.status()
                assert before["engine_ready"] and before["running"]
                # A real competing process uses the generic installer's lock.
                # Recovery's native LockFileEx/flock adapter must exclude it.
                hold = ("import sys;sys.path.insert(0,sys.argv[1]);import peer_installer as p\n"
                        "with p._lock(sys.argv[2]):\n print('held',flush=True)\n sys.stdin.read()\n")
                owner = subprocess.Popen([sys.executable, "-c", hold, str(stage), str(device.install)],
                                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                try:
                    assert owner.stdout.readline().strip() == "held", "Competing installer did not acquire its lease"
                    pointer = (device.install / "activation.json").read_bytes()
                    assert installer.recover_windows(device.install) == {"recovered": False, "busy": True}
                    assert (device.install / "activation.json").read_bytes() == pointer
                finally:
                    owner.communicate(input="release", timeout=10)
                assert owner.returncode == 0
                identity, origin, cookie = before["device_id"], device.origin, device.cookie
                inventory = installer._read(state / "peer-updates.json", installer.MAX_FILE)["vendor"]
                content = b"immutable pending bytes preserved across native signed updates"
                local = device.files / "retained.txt"
                local.write_bytes(content)
                config = installer._read(device.config)
                checksum = digest(content)
                object_file = Path(config["syncslop_root"]) / "bridge/objects" / checksum[:2] / checksum
                helper.eventually(lambda: object_file.is_file() and object_file.read_bytes() == content,
                                  timeout=35, description="native watcher byte capture")

                def gui_update(candidate, version):
                    bundle = installer.build_bundle(candidate, owned / ("release-" + str(version) + ".zip"),
                                                    private, public, version)
                    staged = device.action("updates.stage", {"metadata": installer._read(bundle["metadata_path"])})
                    upload_id = staged["upload_id"]
                    status, uploaded, _ = device.request("POST", "/api/update-upload/" + upload_id,
                        raw_body=Path(bundle["bundle_path"]).read_bytes(), headers={"Content-Type": "application/octet-stream"})
                    assert status == 200 and uploaded["uploaded"]
                    checked = device.action("updates.check", {"upload_id": upload_id})
                    assert checked["available"] and checked["signature_verified"]
                    job = device.submit("updates.install", {"upload_id": upload_id})
                    journal = device.state / "controls.sqlite3"
                    def acknowledged():
                        with closing(sqlite3.connect(journal)) as database:
                            row = database.execute("SELECT state,result FROM jobs WHERE id=?", (job,)).fetchone()
                        if row and row[0] == "failed":
                            raise AssertionError("Signed GUI update acceptance failed")
                        return json.loads(row[1]) if row and row[0] == "done" else None
                    accepted = helper.eventually(acknowledged, timeout=35, description="durable GUI update acknowledgment")
                    assert accepted["accepted"]
                    return accepted["request_id"]

                def finished(identifier, expected):
                    value = installer.update_request_status(state, identifier)
                    if value["phase"] == expected:
                        return value
                    if value["phase"] in ("complete", "failed"):
                        log = state / "update-requests" / identifier / "worker.log"
                        diagnostic = re.sub(r"[A-Za-z0-9_-]{40,}", "[fixture-token]", log.read_text(errors="replace")[-6000:])
                        raise AssertionError("Unexpected native update terminal phase: " + str(value) + "\n" + diagnostic)
                    return None

                candidate = owned / "candidate"
                shutil.copytree(stage, candidate)
                (candidate / "peer_installer.py").write_text(normal_installer)
                (candidate / "peer_dashboard.html").write_bytes((candidate / "peer_dashboard.html").read_bytes() +
                                                               b"\n<!-- signed native release two -->\n")
                request_id = gui_update(candidate, 2)
                if crash:
                    helper.eventually(lambda: (state / "fixture-activation-crashed").exists(), timeout=40,
                                      description="hard exit after native activation")
                    pointer = json.loads((state / "activation.json").read_bytes())
                    saved = installer._read(state / "peer-updates.json", installer.MAX_FILE)
                    assert pointer["version"].startswith("peer-2-") and saved["release_version"] == (1 if native_windows else 0)
                    assert pointer["version"] != saved["active_native_version"]
                    # This is the actual stable desktop/startup command. It
                    # must recover the incoherent commit before manifest use.
                    try:
                        device.cli("start")
                    except AssertionError:
                        # Durable accepted-command recovery may restart the
                        # predecessor while its CLI is still checking health.
                        pass
                helper.eventually(lambda: finished(request_id, "complete"),
                                  timeout=60, description="native signed activation completion")

                def healthy():
                    try:
                        value = device.status()
                        return value if value.get("running") and value.get("engine_ready") else None
                    except (OSError, ValueError):
                        return None
                current = helper.eventually(healthy, timeout=35, description="healthy restored native engine")
                assert current["device_id"] == identity and device.origin == origin and device.cookie == cookie
                page_status, page, _ = device.request("GET", "/", cookie=False)
                assert page_status == 200 and b"signed native release two" in page, "Activated source was not served by the running worker"
                assert object_file.read_bytes() == content and local.read_bytes() == content
                assert installer._read(state / "peer-updates.json", installer.MAX_FILE)["release_version"] == 2
                assert installer._read(state / "peer-updates.json", installer.MAX_FILE)["vendor"] == inventory
                if not crash:
                    # A signed candidate passes the isolated staging probe,
                    # then attempts a bad live configuration migration. Its UI
                    # remains up while the real engine rejects overlapping roots.
                    normal_app = (candidate / "peer_app.py").read_text()
                    needle = "            candidate = PeerEngine(self.config)\n"
                    assert normal_app.count(needle) == 1
                    migration = ("            if self.config.get('installer_state_dir'):\n"
                        "                from peer_platform import durable_write_json\n"
                        "                self.config['collections'][0]['root']=self.config['private_dir']\n"
                        "                durable_write_json(self.config_file,self.config)\n"
                        "                durable_write_json(Path(self.config['private_dir'])/'fixture-bad-migration.json',{'attempted':True})\n" + needle)
                    (candidate / "peer_app.py").write_text(normal_app.replace(needle, migration))
                    original_config = device.config.read_bytes()
                    failed_id = gui_update(candidate, 3)
                    helper.eventually(lambda: finished(failed_id, "failed"),
                                      timeout=60, description="failed backend rollback")
                    assert (device.state / "fixture-bad-migration.json").is_file()
                    restored = helper.eventually(healthy, timeout=35, description="predecessor engine restored")
                    assert restored["device_id"] == identity and device.config.read_bytes() == original_config
                    assert local.read_bytes() == content and object_file.read_bytes() == content
                    assert installer._read(state / "peer-updates.json", installer.MAX_FILE)["release_version"] == 2
                    # Re-running the original signed bootstrap cannot silently
                    # downgrade release two or invalidate the updater sidecar.
                    if native_windows:
                        rerun = subprocess.run(command, capture_output=True, text=True, timeout=120)
                        if rerun.returncode:
                            raise AssertionError("Signed installer rerun failed:\n" +
                                re.sub(r"[A-Za-z0-9_-]{40,}", "[fixture-token]", rerun.stderr[-6000:]))
                        assert installer._read(state / "peer-updates.json", installer.MAX_FILE)["release_version"] == 2
                        helper.eventually(healthy, timeout=35, description="signed rerun retains healthy release")
            finally:
                device.close()
    return {"native_windows": native_windows, "signed_gui_upload_and_activation": True,
        "initial_signed_version_adopted": native_windows,
        "external_worker_hard_exit_recovered": True, "unhealthy_backend_rollback_exercised": not crash_only,
        "durable_acknowledgment_preserved": True, "identity_pending_bytes_and_vendor_preserved": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=SOURCE)
    parser.add_argument("--installer-module", type=Path, help="Unmerged development installer module")
    parser.add_argument("--bundle", type=Path)
    parser.add_argument("--metadata", type=Path)
    parser.add_argument("--public-key", type=Path)
    parser.add_argument("--signing-key", type=Path)
    parser.add_argument("--build", action="store_true")
    parser.add_argument("--version", type=int, default=1)
    parser.add_argument("--windows-output", type=Path)
    parser.add_argument("--windows-kit", type=Path)
    parser.add_argument("--embedded-archive", type=Path)
    parser.add_argument("--fetch-embedded", type=Path)
    parser.add_argument("--gitleaks")
    parser.add_argument("--activation-proof", action="store_true")
    parser.add_argument("--native-windows", action="store_true")
    parser.add_argument("--activation-crash-only", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.native_windows and os.name != "nt":
        parser.error("--native-windows requires actual native Windows; this host provides no Windows coverage")
    if args.activation_proof:
        print(json.dumps(activation_proof(args.source.resolve(), native_windows=args.native_windows,
                                         crash_only=args.activation_crash_only)))
        if not args.bundle:
            return 0
    if args.fetch_embedded:
        fetch_embedded(args.fetch_embedded)
        if not args.bundle:
            print(json.dumps({"embedded_runtime_pinned": True, "sha256": EMBEDDED_SHA256}))
            return 0
    if not args.bundle or not args.public_key:
        parser.error("Artifact proof requires --bundle and external --public-key")
    source = args.source.resolve()
    installer = module(args.installer_module or source / "peer_installer.py", "peer_release_installer")
    if args.signing_key and args.signing_key.resolve().is_relative_to(source):
        parser.error("Keep the private signing key outside the published source")
    if args.build:
        if not args.signing_key:
            parser.error("--build needs an external --signing-key")
        installer.build_bundle(source, args.bundle, args.signing_key, args.public_key, args.version)
    metadata = args.metadata or args.bundle.with_suffix(".json")
    release, contents = core_proof(installer, source, args.bundle, metadata, args.public_key)
    report = {"signed_peer": True, "source_matches": True, "external_authority": True,
              "altered_metadata_rejected": True, "version": release["version"]}
    if args.windows_output or args.windows_kit:
        embedded = args.embedded_archive or args.fetch_embedded
        if not embedded:
            parser.error("Standalone Windows proof needs --embedded-archive")
        _, expected = kit_contents(installer, source, args.bundle, metadata, args.public_key, embedded)
        if args.windows_output:
            if not args.signing_key:
                parser.error("Windows kit creation needs an external --signing-key")
            build_kit(installer, args.windows_output, expected, release["version"], args.signing_key)
        verify_kit(installer, args.windows_output or args.windows_kit, expected, args.public_key, release["version"])
        contents = expected
        report.update({"signed_windows_kit": True, "windows_source_matches": True,
                       "pinned_wheels": True, "embedded_runtime_pinned": True,
                       "offline_bootstrap_assembled": True, "native_windows_install_executed": False})
    if args.gitleaks:
        scanner = shutil.which(args.gitleaks)
        if not scanner:
            parser.error("The requested Gitleaks executable is unavailable")
        scan_source(source, contents, scanner, installer, args.public_key)
        report["artifact_scan"] = True
    print(json.dumps(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
