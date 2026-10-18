#!/usr/bin/env python3
"""Tiny, real-HTTP proof of metadata-only discovery and cached vault receipts.

The entire corpus is three generated 2x2 PNGs and one 1 MiB binary file.
Read observers delegate to real file objects: they never supply fixture bytes.
"""
import argparse
from collections import Counter
from contextlib import ExitStack
import builtins
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import struct
import sys
import tempfile
import threading
from unittest.mock import patch
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import peer_store
import peer_transport
from tools.verify_peer_lifecycle import Lab


def tiny_photo(seed):
    """A valid, distinct PNG; no image libraries or external data required."""
    def chunk(kind, data):
        return (struct.pack('>I', len(data)) + kind + data +
                struct.pack('>I', zlib.crc32(kind + data) & 0xffffffff))
    rows = b''.join(b'\0' + bytes((seed, 80 + row, 160)) * 2 for row in range(2))
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', 2, 2, 8, 2, 0, 0, 0)) +
            chunk(b'IDAT', zlib.compress(rows)) + chunk(b'IEND', b''))


class _ObservedFile:
    def __init__(self, stream, observer, label):
        self.stream, self.observer, self.label = stream, observer, label

    def __getattr__(self, name):
        return getattr(self.stream, name)

    def __enter__(self):
        self.stream.__enter__()
        return self

    def __exit__(self, *args):
        return self.stream.__exit__(*args)

    def _read(self, method, *args, **kwargs):
        data = getattr(self.stream, method)(*args, **kwargs)
        self.observer.add(self.label, len(data) if data is not None else 0)
        return data

    def read(self, *args, **kwargs):
        return self._read('read', *args, **kwargs)

    def read1(self, *args, **kwargs):
        return self._read('read1', *args, **kwargs)

    def readline(self, *args, **kwargs):
        return self._read('readline', *args, **kwargs)

    def readlines(self, *args, **kwargs):
        values = self.stream.readlines(*args, **kwargs)
        self.observer.add(self.label, sum(map(len, values)))
        return values

    def readinto(self, *args, **kwargs):
        count = self.stream.readinto(*args, **kwargs)
        self.observer.add(self.label, count or 0)
        return count

    def readinto1(self, *args, **kwargs):
        count = self.stream.readinto1(*args, **kwargs)
        self.observer.add(self.label, count or 0)
        return count

    def __iter__(self):
        return self

    def __next__(self):
        value = next(self.stream)
        self.observer.add(self.label, len(value))
        return value


class PayloadReads:
    """Count bytes returned by actual Python file I/O, including secure fd opens.

    Only original, object and staging paths are watched. SQLite, config, keys,
    stat calls and network response buffers are deliberately outside the count.
    Counts are bytes delivered to the application, independent of OS page cache.
    """
    def __init__(self, lab):
        self.roots = {
            'original': lab.file('phone', ''),
            'phone_object': lab.engines['phone'].store.objects,
            'phone_staging': lab.engines['phone'].store.staging,
            'vault_object': lab.engines['laptop'].store.objects,
            'vault_staging': lab.engines['laptop'].store.staging,
        }
        self.bytes, self.endpoints, self.hashes = Counter(), Counter(), []
        self.lock = threading.Lock()
        self.stack = ExitStack()

    def _label(self, path):
        try:
            path = Path(os.path.abspath(os.fspath(path)))
        except (TypeError, ValueError):
            return None
        for category, root in self.roots.items():
            try:
                return category + '/' + path.relative_to(root).as_posix()
            except ValueError:
                pass
        return None

    def _wrap(self, stream):
        if isinstance(stream, _ObservedFile):
            return stream
        label = self._label(getattr(stream, 'name', None))
        if label is None:
            try:
                item = os.fstat(stream.fileno())
            except (AttributeError, OSError, ValueError, io.UnsupportedOperation):
                return stream
            if not stat.S_ISREG(item.st_mode):
                return stream
            # SecureRoot opens by fd. Match the real inode to watched files;
            # this fallback is portable and performs metadata reads only.
            for category, root in self.roots.items():
                for candidate in root.rglob('*'):
                    try:
                        current = candidate.stat()
                    except FileNotFoundError:
                        continue
                    if (current.st_dev, current.st_ino) == (item.st_dev, item.st_ino):
                        label = category + '/' + candidate.relative_to(root).as_posix()
                        break
                if label:
                    break
        return _ObservedFile(stream, self, label) if label else stream

    def add(self, label, count):
        with self.lock:
            self.bytes[label] += count

    def __enter__(self):
        for owner, name in ((builtins, 'open'), (io, 'open'), (os, 'fdopen')):
            original = getattr(owner, name)
            def observed(*args, _open=original, **kwargs):
                return self._wrap(_open(*args, **kwargs))
            self.stack.enter_context(patch.object(owner, name, observed))
        request = peer_transport.PeerClient.request
        def observed_request(client, method, endpoint, *args, **kwargs):
            with self.lock:
                self.endpoints[method + ' ' + endpoint.split('?')[0]] += 1
            return request(client, method, endpoint, *args, **kwargs)
        self.stack.enter_context(patch.object(peer_transport.PeerClient, 'request', observed_request))
        digest_file = peer_store.digest_file
        def observed_hash(path, *args, **kwargs):
            label = self._label(path)
            before = self.bytes[label] if label else 0
            digest = digest_file(path, *args, **kwargs)
            if label:
                with self.lock:
                    self.hashes.append({'path': label, 'sha256': digest,
                                        'read_bytes': self.bytes[label] - before})
            return digest
        self.stack.enter_context(patch.object(peer_store, 'digest_file', observed_hash))
        return self

    def __exit__(self, *args):
        return self.stack.__exit__(*args)

    def total(self, category=None):
        return sum(count for label, count in self.bytes.items()
                   if category is None or label.startswith(category + '/'))

    def report(self):
        return {'payload_read_bytes': self.total(), 'bytes_by_file': dict(self.bytes),
                'bytes_by_category': {category: self.total(category) for category in self.roots},
                'http_requests': dict(self.endpoints), 'full_file_hashes': self.hashes}


def queue_lab(root):
    lab = Lab(root, devices=('phone', 'laptop'))
    lab.configs['phone']['collections'][0].update(
        mode='vault', sender_bridge=False, archive_targets=['laptop'])
    lab.configs['laptop']['collections'] = []
    lab.configs['laptop']['vault_sources'] = ['phone']
    for name in lab.devices:
        lab.restart(name)
    return lab


def no_sender_copies(lab):
    store = lab.engines['phone'].store
    assert not any(path.is_file() for path in store.objects.rglob('*')), 'Phone created an object copy'
    assert not any(path.is_file() for path in store.staging.rglob('*')), 'Phone created a staging copy'
    assert store.db.execute('SELECT count(*) FROM versions').fetchone()[0] == 0


def settle(lab, *, unavailable=0):
    for _ in range(8):
        result = lab.engines['phone'].sync_once('laptop')
        assert not result.get('error'), result
        status = lab.engines['phone'].archive_status()
        if status['pending_count'] == unavailable:
            return status
    raise AssertionError(('Archive work did not settle', result, status))


def verify_fresh_hashes(observer, manifest):
    verified = {value['sha256']: value['read_bytes'] for value in observer.hashes
                if value['path'].startswith(('vault_object/', 'vault_staging/'))}
    for payload in manifest.values():
        digest = hashlib.sha256(payload).hexdigest()
        assert verified.get(digest, -1) >= len(payload), ('New receipt skipped disk SHA-256', digest, verified)


def verify_queue_lifecycle(root):
    """No bulk corpus: exercise the full protocol with ~1 MiB total input."""
    lab = queue_lab(root)
    phases = {}
    manifest = {'photo-one.png': tiny_photo(21), 'photo-two.png': tiny_photo(47),
                'one-mib.bin': bytes(range(256)) * 4096}
    try:
        for name, payload in manifest.items():
            lab.write('phone', name, payload)
        with PayloadReads(lab) as observed:
            lab.scan('phone')
            queued = lab.engines['phone'].archive_status()
            assert queued['discovery_pending_count'] == len(manifest), queued
            assert queued['captured_count'] == 0 and not queued['records'], queued
            assert {row['path'] for row in queued['discovery_records']} == set(manifest)
            assert all('digest' not in row and 'id' not in row for row in queued['discovery_records'])
            assert observed.total() == 0, observed.report()
            offline = lab.engines['phone'].sync_once('laptop')
            assert offline['waiting'] and observed.total() == 0, offline
            no_sender_copies(lab)
        phases['offline_metadata_discovery'] = observed.report()

        with PayloadReads(lab) as observed:
            phone = lab.restart('phone')
            queued = phone.archive_status()
            assert queued['discovery_pending_count'] == len(manifest), queued
            lab.scan('phone')
            assert phone.archive_status()['discovery_pending_count'] == len(manifest)
            assert observed.total() == 0, observed.report()
        phases['discovery_restart'] = observed.report()

        lab.start('laptop')
        with PayloadReads(lab) as observed:
            status = settle(lab)
            assert status['captured_count'] == len(manifest) and status['discovery_pending_count'] == 0
            assert all(row['targets']['laptop']['state'] == 'archived' for row in status['records'])
            verify_fresh_hashes(observed, manifest)
            no_sender_copies(lab)
        phases['first_authenticated_delivery'] = observed.report()
        receiver = lab.engines['laptop']
        records = receiver.list_archives()
        assert len(records) == len(manifest)
        for record in records:
            expected = manifest[record['path']]
            assert record['digest'] == hashlib.sha256(expected).hexdigest()
            assert receiver.store.object_path(record['digest']).read_bytes() == expected

        with PayloadReads(lab) as observed:
            lab.restart('phone')
            lab.restart('laptop')
            lab.scan('phone')
            lab.start('laptop')
            settle(lab)
            records = lab.engines['laptop'].list_archives()
            assert all(record['receipt_saved'] for record in records), records
            assert observed.total() == 0, observed.report()
            assert observed.endpoints['POST /v1/archive/receipts'] > 0
        phases['cold_both_restarted_unchanged_reconnect'] = observed.report()

        added = {'photo-three.png': tiny_photo(83)}
        for name, payload in added.items():
            lab.write('phone', name, payload)
        with PayloadReads(lab) as observed:
            lab.scan('phone')
            assert lab.engines['phone'].archive_status()['discovery_pending_count'] == 1
            assert observed.total() == 0
            settle(lab)
            assert observed.total('original') > 0
            for name in manifest:
                assert observed.bytes['original/' + name] == 0, observed.report()
            old_digests = {hashlib.sha256(value).hexdigest() for value in manifest.values()}
            assert not any(count and any(digest in label for digest in old_digests)
                           for label, count in observed.bytes.items()), observed.report()
            verify_fresh_hashes(observed, added)
        phases['one_new_photo_only'] = observed.report()
        manifest.update(added)

        # Stat-only receipt reconciliation flags the changed object. Repair
        # may reread that one source, but must never sweep unrelated payloads.
        receiver = lab.engines['laptop']
        changed = next(record for record in receiver.list_archives() if record['path'] == 'photo-one.png')
        target = receiver.store.object_path(changed['digest'])
        before = target.stat()
        os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000_000_000))
        with PayloadReads(lab) as observed:
            attention = next(record for record in receiver.list_archives() if record['id'] == changed['id'])
            assert attention['needs_check'], attention
            assert observed.total() == 0
            settle(lab)
            for name, payload in manifest.items():
                if name == changed['path']:
                    continue
                assert observed.bytes['original/' + name] == 0, observed.report()
                digest = hashlib.sha256(payload).hexdigest()
                assert not any(count and digest in label for label, count in observed.bytes.items()), observed.report()
        phases['one_archive_stat_change'] = observed.report()

        for name in manifest:
            lab.file('phone', name).unlink()
        with PayloadReads(lab) as observed:
            lab.scan('phone')
            lab.restart('phone')
            lab.restart('laptop')
            lab.start('laptop')
            status = settle(lab)
            assert all(row['targets']['laptop']['state'] == 'archived' for row in status['records'])
            assert observed.total() == 0, observed.report()
        phases['receipted_originals_deleted'] = observed.report()
        receiver = lab.engines['laptop']
        records = receiver.list_archives()
        assert len(records) == len(manifest)
        for record in records:
            assert receiver.store.object_path(record['digest']).read_bytes() == manifest[record['path']]

        # A zero-byte missing path adds no corpus payload and cannot receive a
        # fake digest or custody receipt merely by disappearing from the walk.
        missing = lab.write('phone', 'vanished-before-preparation.empty', b'')
        with PayloadReads(lab) as observed:
            lab.scan('phone')
            missing.unlink()
            lab.restart('phone')
            lab.scan('phone')
            status = settle(lab, unavailable=1)
            assert status['captured_count'] == len(manifest), status
            assert status['discovery_pending_count'] == status['discovery_unavailable_count'] == 1, status
            assert status['pending_count'] == 1 and status['archived_count'] == len(manifest), status
            unavailable = status['discovery_records'][0]
            assert unavailable['path'] == missing.name and unavailable['state'] == 'source_unavailable'
            assert len(lab.engines['laptop'].list_archives()) == len(manifest)
            assert observed.total() == 0, observed.report()
        phases['missing_queued_original'] = observed.report()

        # Explicit checking hashes real retained bytes after deletion. Preserve
        # length and mtime to ensure neither is accepted as integrity evidence.
        corrupt = next(record for record in receiver.list_archives() if record['path'] == 'photo-two.png')
        target = receiver.store.object_path(corrupt['digest'])
        receiver.verify_archives([corrupt['id']])  # Populate the actual verified object cache.
        before = target.stat()
        with target.open('r+b') as stream:
            first = stream.read(1)
            stream.seek(0)
            stream.write(bytes([first[0] ^ 255]))
            stream.flush()
            os.fsync(stream.fileno())
        os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))
        with PayloadReads(lab) as observed:
            current = next(record for record in receiver.list_archives() if record['id'] == corrupt['id'])
            assert current['needs_check'] and observed.total() == 0, current
            # A metadata shim models a filesystem preserving every cached stat
            # field. Payload opens/reads remain real and independently counted.
            # The explicit check must bypass even that matching warm cache.
            stat_path = peer_store.stat_path
            def same_cached_stat(path):
                return before if Path(path) == target else stat_path(path)
            with patch.object(peer_store, 'stat_path', same_cached_stat):
                outcome = receiver.verify_archives([corrupt['id']])
            current = next(record for record in receiver.list_archives() if record['id'] == corrupt['id'])
            assert current['integrity'] == 'corrupt' and current['receipt_saved'], (outcome, current)
            assert observed.total('vault_object') == corrupt['size'], observed.report()
            assert observed.total('original') == 0
        phases['explicit_integrity_detects_corruption'] = observed.report()
        no_sender_copies(lab)
        return {'proof': 'tiny-real-http-metadata-queue-and-cached-receipts',
                'photos': 3, 'initial_files': 3, 'final_archived_files': len(manifest),
                'generated_payload_bytes': sum(map(len, manifest.values())),
                'phases': phases}
    finally:
        lab.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--json-output', type=Path)
    args = parser.parse_args(argv)
    with tempfile.TemporaryDirectory(prefix='syncslop-vault-queue-proof-') as root:
        report = verify_queue_lifecycle(Path(root))
    rendered = json.dumps(report, sort_keys=True, indent=2)
    if args.json_output:
        args.json_output.write_text(rendered + '\n')
    print(rendered)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
