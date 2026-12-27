#!/usr/bin/env python3
import argparse
import hashlib
import json
import os
import re
import sqlite3
import stat
import subprocess
import tempfile
import uuid
from pathlib import Path, PurePosixPath


ID_RE = re.compile(r"[0-9a-f]{32}")
DEVICE_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")
SHA_RE = re.compile(r"[0-9a-f]{64}")
INVENTORY_LIMIT = 16 * 1024 * 1024
INVENTORY_FILE_LIMIT = 100_000
PHONE_RELAY_CAPACITY = 1_000_000_000
PHONE_RELAY_OFFER_LIMIT = 24
PHONE_RELAY_PRIORITY = ("documents", "pictures")


class ClientError(Exception):
    pass


def digest(path):
    value = hashlib.sha256()
    with open(path, "rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            value.update(chunk)
    return value.hexdigest()


def safe_path(value):
    path = PurePosixPath(value)
    if path.is_absolute() or not path.parts or ".." in path.parts:
        raise ClientError("path must be relative and cannot contain '..'")
    if any("\n" in part or "\r" in part for part in path.parts):
        raise ClientError("path cannot contain a newline")
    return path.as_posix()


def quote(value):
    return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"') + '"'


def generated_name(name, suffix, max_bytes=255):
    if len(os.fsencode(name + suffix)) <= max_bytes:
        return name + suffix
    allowed = max_bytes - len(os.fsencode(suffix))
    shortened = ""
    used = 0
    for character in name:
        size = len(os.fsencode(character))
        if used + size > allowed:
            break
        shortened += character
        used += size
    return (shortened or "file") + suffix


class Client:
    def __init__(self, host, user, key):
        self.phone_relay = None
        self.host = host
        self.user = user
        self.key = Path(key).expanduser()
        if not self.key.is_file():
            raise ClientError(f"private key not found: {self.key}")
        self.temporary_root = Path.home().resolve() / '.local/state/syncslop-transfer'
        self.temporary_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        item = self.temporary_root.lstat()
        if (self.temporary_root.resolve() != self.temporary_root or not stat.S_ISDIR(item.st_mode)
                or item.st_uid != os.getuid()):
            raise ClientError('transfer work directory must be private and owned by this user')
        self.temporary_root.chmod(0o700)
        self.reset_connection()

    def reset_connection(self):
        # Keep multiplexing within this client without inheriting an old SSH master.
        self.control_path = self.temporary_root / f"bridge-{uuid.uuid4().hex[:16]}.sock"

    def sftp(self, commands, *, timeout=60):
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False, dir=self.temporary_root) as batch:
            batch.write("\n".join(commands) + "\n")
            batch_path = batch.name
        try:
            result = subprocess.run(
                [
                    "sftp", "-q", "-b", batch_path,
                    "-o", "BatchMode=yes",
                    "-o", "StrictHostKeyChecking=yes",
                    "-o", "IdentitiesOnly=yes",
                    "-o", "ConnectTimeout=10",
                    "-o", "ServerAliveInterval=10",
                    "-o", "ServerAliveCountMax=3",
                    "-o", "ControlMaster=auto",
                    "-o", "ControlPersist=60",
                    "-o", f"ControlPath={self.control_path}",
                    "-i", str(self.key),
                    f"{self.user}@{self.host}",
                ],
                text=True,
                capture_output=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired as error:
            self.reset_connection()
            raise ClientError("SFTP connection timed out") from error
        finally:
            Path(batch_path).unlink(missing_ok=True)
        if result.returncode:
            lines = result.stderr.strip().splitlines()
            message = lines[-1] if lines else "SFTP failed"
            if result.returncode == 255:
                self.reset_connection()
                raise ClientError(f"SFTP connection failed: {message}")
            raise ClientError(message)

    def upload_json(self, value, remote_part, remote_final):
        self.upload_json_batch([(value, remote_part, remote_final)])

    def replace_json(self, value, remote_part, remote_final):
        with tempfile.TemporaryDirectory(dir=self.temporary_root) as temporary:
            local = Path(temporary) / "value.json"
            local.write_text(
                json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n",
                encoding="utf-8",
            )
            os.chmod(local, 0o600)
            self.sftp([
                f"put {quote(local)} {quote(remote_part)}",
                f"rename {quote(remote_part)} {quote(remote_final)}",
            ])

    def upload_json_batch(self, entries):
        commands = []
        with tempfile.TemporaryDirectory(dir=self.temporary_root) as temporary:
            temporary = Path(temporary)
            for number, (value, remote_part, remote_final) in enumerate(entries):
                local = temporary / f"{number}.json"
                local.write_text(
                    json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n",
                    encoding="utf-8",
                )
                os.chmod(local, 0o600)
                commands.extend([
                    f"put {quote(local)} {quote(remote_part)}",
                    f"rename {quote(remote_part)} {quote(remote_final)}",
                ])
            if commands:
                self.sftp(commands, timeout=min(900, 60 + len(entries) * 2))

    def make_manifest(self, source, destination, file, relative_path, sha256=None):
        if not DEVICE_RE.fullmatch(source) or not DEVICE_RE.fullmatch(destination):
            raise ClientError("device name is invalid")
        if source == destination:
            raise ClientError("source and destination must differ")
        file = Path(file).expanduser().resolve()
        if not file.is_file():
            raise ClientError(f"source file not found: {file}")
        return {
            "version": 1,
            "id": uuid.uuid4().hex,
            "source": source,
            "destination": destination,
            "path": safe_path(relative_path or file.name),
            "size": file.stat().st_size,
            "sha256": sha256 or digest(file),
        }

    def upload_batch(self, entries):
        commands = []
        with tempfile.TemporaryDirectory(dir=self.temporary_root) as temporary:
            temporary = Path(temporary)
            for manifest, file in entries:
                transfer_id = manifest["id"]
                local_manifest = temporary / f"{transfer_id}.json"
                local_manifest.write_text(
                    json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n",
                    encoding="utf-8",
                )
                os.chmod(local_manifest, 0o600)
                remote_blob = f"/queue/incoming/{transfer_id}.blob"
                remote_manifest = f"/queue/incoming/{transfer_id}.manifest.json"
                commands.extend([
                    f"put {quote(file)} {quote(remote_blob + '.part')}",
                    f"rename {quote(remote_blob + '.part')} {quote(remote_blob)}",
                    f"put {quote(local_manifest)} {quote(remote_manifest + '.part')}",
                    f"rename {quote(remote_manifest + '.part')} {quote(remote_manifest)}",
                ])
            if commands:
                self.sftp(commands, timeout=900)

    def send(self, source, destination, file, relative_path=None):
        return self.send_many(
            source, destination, [(file, relative_path, None)]
        )[0]

    def send_many(self, source, destination, files):
        entries = []
        manifests = []
        for file, relative_path, sha256 in files:
            file = Path(file).expanduser().resolve()
            manifest = self.make_manifest(
                source, destination, file, relative_path, sha256
            )
            manifests.append(manifest)
            entries.append((manifest, file))
        self.upload_batch(entries)
        return manifests

    def publish_inventory(self, device, directory, state):
        if not DEVICE_RE.fullmatch(device):
            raise ClientError("device name is invalid")
        directory = Path(directory).expanduser().resolve()
        if not directory.is_dir():
            raise ClientError(f"source directory not found: {directory}")
        files = []
        total_bytes = 0
        ignored = 0
        for current, directories, names in os.walk(directory, followlinks=False):
            directories[:] = sorted(
                name for name in directories
                if not (Path(current) / name).is_symlink()
            )
            for name in sorted(names):
                file = Path(current) / name
                if file.is_symlink() or not file.is_file():
                    ignored += 1
                    continue
                relative = safe_path(file.relative_to(directory).as_posix())
                before = file.stat()
                sha256 = digest(file)
                after = file.stat()
                if before.st_size != after.st_size or before.st_mtime_ns != after.st_mtime_ns:
                    raise ClientError(f"source changed while hashing: {relative}")
                files.append({
                    "path": relative,
                    "size": after.st_size,
                    "sha256": sha256,
                })
                total_bytes += after.st_size
                if len(files) > INVENTORY_FILE_LIMIT:
                    raise ClientError("inventory has too many files")

        known = {}
        state = Path(state).expanduser()
        if state.is_file():
            db = sqlite3.connect(state.resolve().as_uri() + "?mode=ro", uri=True)
            table = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sent_files'"
            ).fetchone()
            if table:
                rows = db.execute(
                    """SELECT path,size,sha256 FROM sent_files
                       WHERE root=? AND substr(route,1,?)=? ORDER BY updated_at""",
                    (str(directory), len(device) + 2, f"{device}->"),
                )
                for path, size, sha256 in rows:
                    known[path] = {"path": path, "size": size, "sha256": sha256}
            db.close()

        inventory = {
            "version": 1,
            "device": device,
            "files": files,
            "known_files": [known[path] for path in sorted(known)],
        }
        encoded = json.dumps(inventory, sort_keys=True, separators=(",", ":")).encode()
        if len(encoded) > INVENTORY_LIMIT:
            raise ClientError("inventory exceeds 16 MiB")
        remote = f"/queue/incoming/{device}.inventory.json"
        self.replace_json(inventory, remote + ".part", remote)
        return {
            "files": len(files),
            "bytes": total_bytes,
            "known_files": len(known),
            "ignored_files": ignored,
        }

    def fetch_inventory(self, device):
        if not DEVICE_RE.fullmatch(device):
            raise ClientError("device name is invalid")
        with tempfile.TemporaryDirectory(dir=self.temporary_root) as temporary:
            local = Path(temporary) / "inventory.json"
            remote = f"/queue/incoming/{device}.inventory.json"
            self.sftp([f"get {quote(remote)} {quote(local)}"])
            if local.stat().st_size > INVENTORY_LIMIT:
                raise ClientError("inventory exceeds 16 MiB")
            with open(local, encoding="utf-8") as file:
                inventory = json.load(file)
        if inventory.get("version") != 1 or inventory.get("device") != device:
            raise ClientError("inventory is invalid")

        result = {}
        for field in ("files", "known_files"):
            values = inventory.get(field)
            if not isinstance(values, list) or len(values) > INVENTORY_FILE_LIMIT:
                raise ClientError("inventory is invalid")
            mapped = {}
            for item in values:
                if not isinstance(item, dict):
                    raise ClientError("inventory is invalid")
                if not isinstance(item.get("path"), str):
                    raise ClientError("inventory is invalid")
                path = safe_path(item["path"])
                size = item.get("size")
                sha256 = item.get("sha256")
                if type(size) is not int or size < 0 or not SHA_RE.fullmatch(str(sha256)):
                    raise ClientError("inventory is invalid")
                if path in mapped:
                    raise ClientError("inventory has a duplicate path")
                mapped[path] = (size, sha256)
            result[field] = mapped
        return result

    def send_tree(
        self, source, destination, directory, state, max_bytes,
        max_files=400, compare_inventory=False,
    ):
        if max_bytes < 1 or max_bytes > 900_000_000:
            raise ClientError("max-bytes must be between 1 and 900000000")
        if max_files < 1 or max_files > 1000:
            raise ClientError("max-files must be between 1 and 1000")
        directory = Path(directory).expanduser().resolve()
        if not directory.is_dir():
            raise ClientError(f"source directory not found: {directory}")
        state = Path(state).expanduser()
        state.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(state.parent, 0o700)
        db = sqlite3.connect(state)
        with db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS sent_files (
                    route TEXT NOT NULL,
                    root TEXT NOT NULL,
                    path TEXT NOT NULL,
                    size INTEGER NOT NULL,
                    mtime_ns INTEGER NOT NULL,
                    sha256 TEXT NOT NULL,
                    transfer_id TEXT NOT NULL,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (route, root, path)
                )
            """)
        os.chmod(state, 0o600)

        route = f"{source}->{destination}"
        root_name = str(directory)
        pending = sum(
            item.get("size", 0) for item in self.fetch_index(destination)
            if item.get("source") == source
        )
        inventory = self.fetch_inventory(destination) if compare_inventory else {
            "files": {}, "known_files": {},
        }
        budget = max(0, max_bytes - pending)
        entries = []
        selected = []
        matched = []
        selected_bytes = 0
        unchanged = 0
        destination_matches = 0
        origin_matches = 0
        deferred = 0
        oversized = 0
        ignored = 0

        for current, directories, files in os.walk(directory, followlinks=False):
            directories[:] = sorted(
                name for name in directories
                if not (Path(current) / name).is_symlink()
            )
            for name in sorted(files):
                file = Path(current) / name
                if file.is_symlink() or not file.is_file():
                    ignored += 1
                    continue
                relative = safe_path(file.relative_to(directory).as_posix())
                before = file.stat()
                row = db.execute(
                    """SELECT size,mtime_ns,sha256 FROM sent_files
                       WHERE route=? AND root=? AND path=?""",
                    (route, root_name, relative),
                ).fetchone()
                same_stat = bool(
                    row and row[0] == before.st_size and row[1] == before.st_mtime_ns
                )
                sha256 = row[2] if same_stat else None
                after = before
                if same_stat:
                    unchanged += 1
                    continue
                if compare_inventory:
                    current_item = inventory["files"].get(relative)
                    known_item = inventory["known_files"].get(relative)
                    candidates = [
                        item for item in (current_item, known_item)
                        if item and item[0] == before.st_size
                    ]
                    if candidates and sha256 is None:
                        sha256 = digest(file)
                        after = file.stat()
                        if (
                            before.st_size != after.st_size
                            or before.st_mtime_ns != after.st_mtime_ns
                        ):
                            db.close()
                            raise ClientError(f"source changed while hashing: {relative}")
                    if current_item in candidates and current_item[1] == sha256:
                        destination_matches += 1
                        matched.append((relative, after.st_size, after.st_mtime_ns, sha256))
                        continue
                    if known_item in candidates and known_item[1] == sha256:
                        origin_matches += 1
                        matched.append((relative, after.st_size, after.st_mtime_ns, sha256))
                        continue
                if before.st_size > max_bytes:
                    oversized += 1
                    continue
                if len(selected) >= max_files:
                    deferred += 1
                    continue
                if before.st_size > budget - selected_bytes:
                    deferred += 1
                    continue
                if sha256 is None:
                    sha256 = digest(file)
                    after = file.stat()
                    if (
                        before.st_size != after.st_size
                        or before.st_mtime_ns != after.st_mtime_ns
                    ):
                        db.close()
                        raise ClientError(f"source changed while hashing: {relative}")
                if not compare_inventory and row and row[2] == sha256:
                    with db:
                        db.execute(
                            """UPDATE sent_files SET size=?,mtime_ns=?,updated_at=CURRENT_TIMESTAMP
                               WHERE route=? AND root=? AND path=?""",
                            (after.st_size, after.st_mtime_ns, route, root_name, relative),
                        )
                    unchanged += 1
                    continue
                manifest = self.make_manifest(
                    source, destination, file, relative, sha256=sha256
                )
                entries.append((manifest, file))
                selected.append((manifest, after.st_mtime_ns))
                selected_bytes += after.st_size

        self.upload_batch(entries)
        with db:
            for relative, size, mtime_ns, sha256 in matched:
                db.execute(
                    """INSERT INTO sent_files
                       (route,root,path,size,mtime_ns,sha256,transfer_id)
                       VALUES (?,?,?,?,?,?,?)
                       ON CONFLICT(route,root,path) DO UPDATE SET
                         size=excluded.size,
                         mtime_ns=excluded.mtime_ns,
                         sha256=excluded.sha256,
                         transfer_id=excluded.transfer_id,
                         updated_at=CURRENT_TIMESTAMP""",
                    (route, root_name, relative, size, mtime_ns, sha256, "inventory"),
                )
            for manifest, mtime_ns in selected:
                db.execute(
                    """INSERT INTO sent_files
                       (route,root,path,size,mtime_ns,sha256,transfer_id)
                       VALUES (?,?,?,?,?,?,?)
                       ON CONFLICT(route,root,path) DO UPDATE SET
                         size=excluded.size,
                         mtime_ns=excluded.mtime_ns,
                         sha256=excluded.sha256,
                         transfer_id=excluded.transfer_id,
                         updated_at=CURRENT_TIMESTAMP""",
                    (
                        route, root_name, manifest["path"], manifest["size"],
                        mtime_ns, manifest["sha256"], manifest["id"],
                    ),
                )
        db.close()
        return {
            "sent_files": len(selected),
            "sent_bytes": selected_bytes,
            "pending_bytes_before": pending,
            "unchanged_files": unchanged,
            "inventory_files": len(inventory["files"]),
            "destination_matches": destination_matches,
            "origin_matches": origin_matches,
            "deferred_files": deferred,
            "oversized_files": oversized,
            "ignored_files": ignored,
        }

    def fetch_index(self, device):
        if not DEVICE_RE.fullmatch(device):
            raise ClientError("device name is invalid")
        with tempfile.TemporaryDirectory(dir=self.temporary_root) as temporary:
            local = Path(temporary) / "index.json"
            self.sftp([f"get {quote(f'/queue/outgoing/{device}/index.json')} {quote(local)}"])
            if local.stat().st_size > 1024 * 1024:
                raise ClientError("queue index exceeds 1 MiB")
            with open(local, encoding="utf-8") as file:
                index = json.load(file)
        if index.get("version") != 1 or not isinstance(index.get("transfers"), list):
            raise ClientError("queue index is invalid")
        if device == "agent-phone":
            self.phone_relay = index.get("phone_relay")
        return index["transfers"]

    def offer_phone_relay(self, value):
        # Leave room for JSON escaping when a batch contains unusually long paths.
        files = value["files"]
        while len(json.dumps({**value, "files": files}).encode()) > 60 * 1024:
            files = files[:-1]
        value = {**value, "files": files}
        self.replace_json(value, '/queue/incoming/phone.relay-offer.part',
                          '/queue/incoming/phone.relay-offer.json')

    def upload_phone_relay(self, token, file, resume=False):
        remote = '/queue/incoming/' + token + '.relay'
        flag = ' -a' if resume else ''
        self.sftp([f'put{flag} {quote(file)} {quote(remote + ".part")}',
                   f'rename {quote(remote + ".part")} {quote(remote + ".blob")}'], timeout=900)

    def commit_phone_relay(self, token):
        remote = '/queue/incoming/' + token + '.relay'
        self.replace_json({}, remote + '.ready.part', remote + '.ready')

    def cancel_phone_relay(self, token):
        remote = '/queue/incoming/' + token + '.relay'
        self.sftp([f'-rm {quote(remote + ".blob")}'])

    def target_for(self, root, manifest):
        relative = safe_path(manifest["path"])
        target = Path(root).expanduser().joinpath(*PurePosixPath(relative).parts)
        if not target.exists() or digest(target) == manifest["sha256"]:
            return target
        suffix = f".conflict-{manifest['id'][:8]}"
        conflict = target.with_name(generated_name(target.name, suffix))
        if conflict.exists() and digest(conflict) != manifest["sha256"]:
            raise ClientError(f"destination conflict already exists: {conflict}")
        return conflict

    def receive(self, device, directory, manifests=None):
        directory = Path(directory).expanduser()
        plans = []
        reserved = {}
        if manifests is None:
            manifests = self.fetch_index(device)
        for manifest in manifests:
            required = {"version", "id", "source", "destination", "path", "size", "sha256"}
            if not required.issubset(manifest) or manifest["version"] != 1:
                raise ClientError("transfer manifest is invalid")
            if not ID_RE.fullmatch(str(manifest["id"])) or manifest["destination"] != device:
                raise ClientError("transfer id or destination is invalid")
            if not SHA_RE.fullmatch(str(manifest["sha256"])):
                raise ClientError("transfer sha256 is invalid")
            original = directory.joinpath(*PurePosixPath(safe_path(manifest["path"])).parts)
            target = self.target_for(directory, manifest)
            target_key = str(target)
            if target_key in reserved and reserved[target_key] != manifest["sha256"]:
                suffix = f".conflict-{manifest['id'][:8]}"
                target = original.with_name(generated_name(original.name, suffix))
                if target.exists() and digest(target) != manifest["sha256"]:
                    raise ClientError(f"destination conflict already exists: {target}")
                target_key = str(target)
            duplicate_plan = target_key in reserved
            if duplicate_plan and reserved[target_key] != manifest["sha256"]:
                raise ClientError(f"duplicate destination conflict: {target}")
            reserved[target_key] = manifest["sha256"]
            target.parent.mkdir(parents=True, exist_ok=True)
            present = target.exists() and digest(target) == manifest["sha256"]
            part = target.parent / f".{manifest['id']}.part"
            plans.append({
                "manifest": manifest,
                "original": original,
                "target": target,
                "part": part,
                "download": not present and not duplicate_plan,
            })

        download_commands = []
        for plan in plans:
            if plan["download"]:
                manifest = plan["manifest"]
                part = plan["part"]
                part.unlink(missing_ok=True)
                remote_blob = f"/queue/outgoing/{device}/{manifest['id']}.blob"
                download_commands.append(f"get {quote(remote_blob)} {quote(part)}")
        if download_commands:
            self.sftp(download_commands, timeout=900)

        received_files = 0
        received_bytes = 0
        already_present = 0
        conflicts = 0
        for plan in plans:
            manifest = plan["manifest"]
            target = plan["target"]
            part = plan["part"]
            if plan["download"]:
                if part.stat().st_size != manifest["size"] or digest(part) != manifest["sha256"]:
                    part.unlink(missing_ok=True)
                    raise ClientError(f"download verification failed: {manifest['id']}")
                os.replace(part, target)
                received_files += 1
                received_bytes += manifest["size"]
            else:
                already_present += 1
            if digest(target) != manifest["sha256"]:
                raise ClientError(f"destination verification failed: {target}")
            if target != plan["original"]:
                conflicts += 1

        acknowledgements = []
        for plan in plans:
            manifest = plan["manifest"]
            ack = {
                "version": 1,
                "id": manifest["id"],
                "destination": device,
                "sha256": manifest["sha256"],
            }
            acknowledgements.append((
                ack,
                f"/queue/incoming/{manifest['id']}.ack.json.part",
                f"/queue/incoming/{manifest['id']}.ack.json",
            ))
        self.upload_json_batch(acknowledgements)
        return {
            "received_files": received_files,
            "received_bytes": received_bytes,
            "already_present_files": already_present,
            "conflict_files": conflicts,
            "acknowledged_files": len(plans),
        }


def main():
    parser = argparse.ArgumentParser(description="send and receive files through the VPS bridge")
    parser.add_argument("--host", required=True)
    parser.add_argument("--user", default="bridge-sftp")
    parser.add_argument("--key", required=True)
    commands = parser.add_subparsers(dest="command", required=True)

    send = commands.add_parser("send")
    send.add_argument("source")
    send.add_argument("destination")
    send.add_argument("file", type=Path)
    send.add_argument("--path")

    receive = commands.add_parser("receive")
    receive.add_argument("device")
    receive.add_argument("directory", type=Path)

    tree = commands.add_parser("send-tree")
    tree.add_argument("source")
    tree.add_argument("destination")
    tree.add_argument("directory", type=Path)
    tree.add_argument(
        "--state",
        type=Path,
        default=Path("~/.local/state/vps-bridge/send-tree.sqlite"),
    )
    tree.add_argument("--max-bytes", type=int, default=800_000_000)
    tree.add_argument("--max-files", type=int, default=400)
    tree.add_argument("--compare-inventory", action="store_true")

    inventory = commands.add_parser("publish-inventory")
    inventory.add_argument("device")
    inventory.add_argument("directory", type=Path)
    inventory.add_argument(
        "--state",
        type=Path,
        default=Path("~/.local/state/vps-bridge/send-tree.sqlite"),
    )

    args = parser.parse_args()
    try:
        client = Client(args.host, args.user, args.key)
        if args.command == "send":
            print(json.dumps(client.send(args.source, args.destination, args.file, args.path), indent=2))
        elif args.command == "receive":
            print(json.dumps(client.receive(args.device, args.directory), indent=2))
        elif args.command == "publish-inventory":
            print(json.dumps(client.publish_inventory(
                args.device, args.directory, args.state,
            ), indent=2))
        else:
            print(json.dumps(client.send_tree(
                args.source, args.destination, args.directory,
                args.state, args.max_bytes, args.max_files, args.compare_inventory,
            ), indent=2))
    except (ClientError, OSError, json.JSONDecodeError, sqlite3.Error) as error:
        print(f"error: {error}", file=os.sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
