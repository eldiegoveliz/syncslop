"""Device-local recoverable deletion, with expiry measured from trash placement."""
import hashlib
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import stat
import time
import uuid

from cloud import (CloudError, copy_staged_file, fsync_directory, inspect_local_entry,
                   local_path, open_directory, safe_mkdir_parents, valid_name, valid_path)

RETENTION_SECONDS = 30 * 24 * 3600


class TrashError(CloudError):
    pass


class LocalTrash:
    def __init__(self, directory, collection, collection_root, lock_directory=None):
        directory = Path(directory).expanduser()
        if directory.is_symlink():
            raise TrashError('Trash cannot be a symlink')
        directory.mkdir(parents=True, exist_ok=True)
        self.root, item = open_directory(directory, 'trash')
        self.collection = valid_name(collection, 'collection')
        self.collection_root, source = open_directory(collection_root, 'collection')
        if self.root == self.collection_root or self.root in self.collection_root.parents or self.collection_root in self.root.parents:
            raise TrashError('Trash must be outside the synced folder')
        if item.st_dev != source.st_dev:
            raise TrashError('Trash must be on the synced folder filesystem')
        self.identity = (item.st_dev, item.st_ino)
        self.records = self.root / '.syncslop' / self.collection
        safe_mkdir_parents(self.root, self.records)
        # Android's external-storage filesystem need not implement flock.
        # Keep payloads and expiry records there, but coordinate their writers
        # through the configured private work directory on the device.
        private = Path(lock_directory) if lock_directory is not None else Path.home() / '.local/state/syncslop-trash-locks'
        private = private.expanduser()
        if private.is_symlink():
            raise TrashError('Private trash locks cannot be a symlink')
        private.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.lock_root, lock_item = open_directory(private, 'private trash locks')
        for folder in (self.root, self.collection_root):
            if self.lock_root == folder or folder in self.lock_root.parents or self.lock_root in folder.parents:
                raise TrashError('Private trash locks must be outside synced and trash folders')
        os.chmod(self.lock_root, 0o700)
        self.lock_identity = (lock_item.st_dev, lock_item.st_ino)
        key = json.dumps([str(self.root), self.collection, os.getuid()], separators=(',', ':')).encode()
        self.lock_path = self.lock_root / (hashlib.sha256(key).hexdigest() + '.lock')
        self.last_cleanup = 0
        summary = self.records / 'status.json'
        value = json.loads(summary.read_bytes()) if summary.exists() else {}
        self.count = value.get('entries', 0)
        if type(self.count) is not int or self.count < 0:
            raise TrashError('Trash summary is invalid')

    def check(self):
        root, item = open_directory(self.root, 'trash')
        if (item.st_dev, item.st_ino) != self.identity:
            raise TrashError('Trash directory changed; restart after checking it')
        safe_mkdir_parents(root, self.records)

    def locations(self, plan_id, relative, reason):
        if not isinstance(plan_id, str) or not re.fullmatch('[0-9a-f]{32}', plan_id):
            raise TrashError('Invalid trash plan')
        valid_path(relative)
        if reason not in ('manual-deletion', 'sync-deletion', 'sync-replacement'):
            raise TrashError('Invalid trash reason')
        key = hashlib.sha256((plan_id + '\0' + relative + '\0' + reason).encode()).hexdigest()
        payload = f'{self.collection}/{plan_id}/{reason}/{relative}'
        return self.records / (key + '.json'), payload

    def write_record(self, path, value):
        temporary = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
        try:
            with open(temporary, 'x', encoding='utf-8') as output:
                json.dump(value, output)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, path)
            fsync_directory(path.parent)
        finally:
            temporary.unlink(missing_ok=True)

    @contextmanager
    def guard(self):
        self.check()
        _, item = open_directory(self.lock_root, 'private trash locks')
        if (item.st_dev, item.st_ino) != self.lock_identity:
            raise TrashError('Private trash locks changed; restart after checking them')
        descriptor = os.open(self.lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            item = os.fstat(descriptor)
            if not stat.S_ISREG(item.st_mode) or item.st_uid != os.getuid():
                raise TrashError('Private trash lock must be an owned regular file')
            os.fchmod(descriptor, 0o600)
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            summary = self.records / 'status.json'
            if summary.exists():
                self.count = json.loads(summary.read_bytes())['entries']
            yield
        finally:
            os.close(descriptor)

    def retain(self, source, plan_id, relative, sha256, reason, move=False,
               kind='file', now=None):
        with self.guard():
            return self._retain(source, plan_id, relative, sha256, reason, move, kind, now)

    def _retain(self, source, plan_id, relative, sha256, reason, move=False,
                kind='file', now=None):
        self.check()
        now = int(time.time()) if now is None else now
        record, payload = self.locations(plan_id, relative, reason)
        if record.is_symlink():
            raise TrashError('Trash metadata cannot be a symlink')
        existing = json.loads(record.read_bytes()) if record.exists() else None
        if existing and (existing.get('path') != relative or existing.get('sha256') != sha256 or existing.get('kind') != kind):
            raise TrashError('Trash record differs from this deletion')
        target = local_path(self.root, payload)
        entry = inspect_local_entry(self.root, payload)
        if entry is not None:
            if entry.kind != kind or (kind == 'file' and entry.sha256 != sha256):
                raise TrashError('Trash payload differs; refusing to replace it')
            if not existing:
                # Parent folders may already exist for retained child files.
                if kind != 'directory':
                    raise TrashError('An untracked trash payload already exists')
            elif existing.get('complete'):
                return existing
        created = existing is None
        if existing is None:
            existing = {'version': 1, 'collection': self.collection, 'plan_id': plan_id,
                        'original_root': str(self.collection_root),
                        'path': relative, 'payload': payload, 'kind': kind, 'sha256': sha256,
                        'reason': reason, 'deleted_at': now,
                        'expires_at': now + RETENTION_SECONDS, 'complete': False}
            self.write_record(record, existing)
        try:
            self._place(source, target, payload, entry, sha256, move, kind)
        except BaseException:
            # A refused placement (a late edit, no space) leaves nothing to recover. Drop only the
            # record this call created, and only while no payload exists; never touch a payload.
            if created and inspect_local_entry(self.root, payload) is None:
                record.unlink(missing_ok=True)
            raise
        existing['complete'] = True
        self.write_record(record, existing)
        self.count += 1
        self.write_record(self.records / 'status.json', self.status())
        return existing

    def _place(self, source, target, payload, entry, sha256, move, kind):
        safe_mkdir_parents(self.root, target.parent)
        if entry is None:
            if kind == 'directory':
                target.mkdir()
            else:
                source = Path(source)
                before = source.lstat()
                if not stat.S_ISREG(before.st_mode):
                    raise TrashError('Trash source is not a regular file')
                if move:
                    # The caller has verified the source hash immediately before this call.
                    if before.st_dev != self.root.stat().st_dev:
                        raise TrashError('Cannot move a file across filesystems into trash')
                    if inspect_local_entry(source.parent, source.name).sha256 != sha256:
                        raise TrashError('File changed before trash placement')
                    os.replace(source, target)
                    fsync_directory(source.parent)
                else:
                    reserve = min(1024 * 1024 * 1024, max(64 * 1024 * 1024, shutil.disk_usage(self.root).total // 100))
                    if shutil.disk_usage(self.root).free < before.st_size + reserve:
                        raise TrashError('Not enough local space for the recovery copy; the sync change remains pending')
                    # Keep this independent of the file name, which may already
                    # be close to the filesystem's 255-byte limit.
                    temporary = target.with_name('.' + uuid.uuid4().hex + '.tmp')
                    copy_staged_file(source, temporary, before.st_size, sha256, 0o600)
                    os.replace(temporary, target)
                fsync_directory(target.parent)
        if kind == 'directory' and move:
            # Keep unknown/new children: only empty directories may be removed.
            Path(source).rmdir()
            fsync_directory(Path(source).parent)

    def cleanup(self, now=None, force=False):
        now = int(time.time()) if now is None else now
        if not force and now - self.last_cleanup < 3600:
            return 0
        with self.guard():
            return self._cleanup(now, force)

    def _cleanup(self, now=None, force=False):
        now = int(time.time()) if now is None else now
        if not force and now - self.last_cleanup < 3600:
            return 0
        self.check()
        removed = 0
        # Files expire before directories, so nested retained paths remain safe.
        records = []
        complete_count = 0
        for path in self.records.glob('*.json'):
            if path.is_symlink():
                continue
            try:
                value = json.loads(path.read_bytes())
                expected_record, expected_payload = self.locations(value['plan_id'], value['path'], value['reason'])
                if expected_record != path or value['payload'] != expected_payload or value['collection'] != self.collection:
                    continue
                if value.get('complete') is not True or type(value['expires_at']) is not int or value['expires_at'] != value['deleted_at'] + RETENTION_SECONDS:
                    continue
                complete_count += 1
                if now >= value['expires_at']:
                    records.append((value['kind'] == 'directory', -len(Path(value['payload']).parts), path, value))
            except (OSError, ValueError, KeyError, TypeError, CloudError):
                continue  # A damaged/unowned record must never authorize removal.
        for _, _, record, value in sorted(records):
            target = local_path(self.root, value['payload'])
            try:
                entry = inspect_local_entry(self.root, value['payload'])
                if entry is not None:
                    if entry.kind != value['kind'] or (entry.kind == 'file' and entry.sha256 != value['sha256']):
                        continue
                    if entry.kind == 'directory':
                        target.rmdir()
                    else:
                        target.unlink()
                    fsync_directory(target.parent)
                record.unlink()
                removed += 1
            except (OSError, CloudError):
                continue
        self.last_cleanup = now
        self.count = complete_count - removed
        self.write_record(self.records / 'status.json', self.status())
        return removed

    def status(self):
        return {'root': str(self.root), 'retention_days': 30,
                'entries': self.count, 'recovery': 'peer-relay'}
