#!/usr/bin/env python3
"""Prove large first sync with generated images and real authenticated HTTP.

The default is a bounded 256 MiB corpus. For a larger local proof, use e.g.
``--total-bytes 2GiB --files 1024 --direction push``. A 10 GB retained initial
dataset is opt-in and requires approximately four times its size in free disk
space, plus reserve. Every fixture lives in a newly generated temporary folder.
"""
import argparse
from collections import Counter
from contextlib import ExitStack, contextmanager
import hashlib
import http.client
import json
import os
from pathlib import Path
import random
import shutil
import sys
import tempfile
import threading
import time
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import peer_engine
import peer_store
import peer_transport
from peer_store import CHUNK_BYTES, MAX_METADATA_BYTES, MAX_VERSIONS, canonical
from tools.verify_peer_lifecycle import Lab


def byte_size(value):
    """Accept decimal bytes and common explicit SI/IEC units."""
    units = {'kib': 1024, 'mib': 1024**2, 'gib': 1024**3,
             'kb': 1000, 'mb': 1000**2, 'gb': 1000**3}
    value = str(value).strip().lower()
    for suffix, multiplier in units.items():
        if value.endswith(suffix):
            return int(float(value[:-len(suffix)]) * multiplier)
    return int(value)


def corpus_plan(total_bytes, files):
    if files < 2 or total_bytes < files * 2048 or total_bytes < 4 * CHUNK_BYTES:
        raise ValueError('Use at least two files, 4 MiB total, and 2048 bytes per file')
    # Half the bytes in a few multi-chunk images, half in many smaller images.
    large_count = min(4, files - 1, max(1, total_bytes // (4 * CHUNK_BYTES)))
    large_bytes = total_bytes // 2
    sizes = [large_bytes // large_count] * large_count
    sizes[-1] += large_bytes - sum(sizes)
    small_count = files - large_count
    small_bytes = total_bytes - sum(sizes)
    sizes.extend([small_bytes // small_count] * small_count)
    sizes[-1] += total_bytes - sum(sizes)
    return sizes


def generate_corpus(root, total_bytes, files):
    """Stream distinct valid P6 images; memory never grows with image size."""
    manifest = {}
    for index, requested in enumerate(corpus_plan(total_bytes, files)):
        # A PPM row is 3 * width bytes. Width one permits a close byte budget
        # without padding or a fake image extension on arbitrary file data.
        height = max(1, (requested - 32) // 3)
        header = f'P6\n1 {height}\n255\n'.encode('ascii')
        remaining = height * 3
        relative = f'image-{index:06d}.ppm'
        target = Path(root) / relative
        rng = random.Random(1031 + index)
        digest = hashlib.sha256(header)
        with target.open('xb') as output:
            output.write(header)
            while remaining:
                block = rng.randbytes(min(CHUNK_BYTES, remaining))
                output.write(block)
                digest.update(block)
                remaining -= len(block)
        manifest[relative] = {'sha256': digest.hexdigest(), 'bytes': target.stat().st_size}
    assert len({item['sha256'] for item in manifest.values()}) == files
    return manifest


def hash_file(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as source:
        for block in iter(lambda: source.read(CHUNK_BYTES), b''):
            digest.update(block)
    return digest.hexdigest()


def io_snapshot():
    try:
        return {key: int(value) for key, value in
                (line.split(':') for line in Path('/proc/self/io').read_text().splitlines())}
    except (OSError, ValueError):
        return {}


class Measurements:
    """Observe real calls without replacing disk reads or HTTP responses."""
    HASH_SCOPE = ('Completed digest_file helper calls, source capture passes, and source '
                  'precondition checks are separate counters, not an additive total. '
                  'Streaming receive hashes and fixture/final verification are excluded.')

    def __init__(self):
        self.lock = threading.Lock()
        self.counts = Counter()
        self.endpoints = Counter()

    @contextmanager
    def observe(self):
        original_request = peer_transport.PeerClient.request
        original_digest = peer_store.digest_file
        original_entry = peer_engine.PeerEngine._entry
        original_capture = peer_store.PeerStore.capture
        original_send = http.client.HTTPConnection.send
        original_read = http.client.HTTPResponse.read
        measured = self

        def send(connection, data):
            result = original_send(connection, data)
            if isinstance(data, (bytes, bytearray, memoryview)):
                with measured.lock:
                    measured.counts['http_request_bytes_including_headers'] += len(data)
            return result

        def read(response, *args, **kwargs):
            data = original_read(response, *args, **kwargs)
            with measured.lock:
                measured.counts['response_body_bytes'] += len(data)
            return data

        def request(client, method, path, body=b'', **kwargs):
            endpoint = urlsplit(path).path
            is_object = '/object/' in endpoint or '/content/' in endpoint
            with measured.lock:
                measured.endpoints[method + ' ' + endpoint.split('/object/')[0]] += 1
                measured.counts['http_requests'] += 1
                measured.counts['request_body_bytes'] += len(body)
                key = 'max_chunk_request_bytes' if is_object else 'max_metadata_request_bytes'
                measured.counts[key] = max(measured.counts[key], len(body))
                if is_object and method == 'PUT':
                    measured.counts['object_upload_bytes'] += len(body)
                    if int(parse_qs(urlsplit(path).query).get('offset', ['0'])[0]):
                        measured.counts['nonzero_offset_upload_requests'] += 1
                if not is_object and body:
                    for key, value in json.loads(body).items():
                        if key in ('versions', 'records', 'ids') and isinstance(value, list):
                            measured.counts['max_batch_records'] = max(measured.counts['max_batch_records'], len(value))
            result = original_request(client, method, path, body, **kwargs)
            response = canonical(result) if isinstance(result, dict) else result
            with measured.lock:
                key = 'max_metadata_response_bytes' if isinstance(result, dict) else 'max_chunk_response_bytes'
                measured.counts[key] = max(measured.counts[key], len(response))
                if is_object and method == 'GET':
                    measured.counts['object_download_bytes'] += len(response)
                if isinstance(result, dict):
                    for key in ('versions', 'records'):
                        if isinstance(result.get(key), list):
                            measured.counts['max_batch_records'] = max(measured.counts['max_batch_records'], len(result[key]))
            return result

        def digest(path, *args, **kwargs):
            size = Path(path).stat().st_size
            result = original_digest(path, *args, **kwargs)
            with measured.lock:
                measured.counts['digest_file_helper_calls'] += 1
                measured.counts['digest_file_helper_bytes'] += size
            return result

        def entry(engine, *args, **kwargs):
            result = original_entry(engine, *args, **kwargs)
            if kwargs.get('hash_content') and result['kind'] == 'file':
                with measured.lock:
                    measured.counts['source_precondition_hash_calls'] += 1
                    measured.counts['source_precondition_hash_bytes'] += result['size']
            return result

        def capture(store, *args, **kwargs):
            result = original_capture(store, *args, **kwargs)
            with measured.lock:
                measured.counts['source_capture_hash_calls'] += 1
                measured.counts['source_capture_hash_bytes'] += result[1]
            return result

        with ExitStack() as stack:
            stack.enter_context(patch.object(peer_transport.PeerClient, 'request', request))
            stack.enter_context(patch.object(http.client.HTTPConnection, 'send', send))
            stack.enter_context(patch.object(http.client.HTTPResponse, 'read', read))
            stack.enter_context(patch.object(peer_engine.PeerEngine, '_entry', entry))
            stack.enter_context(patch.object(peer_store.PeerStore, 'capture', capture))
            for module in (peer_store, peer_engine, peer_transport):
                if hasattr(module, 'digest_file'):
                    stack.enter_context(patch.object(module, 'digest_file', digest))
            yield self

    def verify_bounds(self):
        for key in ('max_chunk_request_bytes', 'max_chunk_response_bytes'):
            assert self.counts[key] <= CHUNK_BYTES, (key, self.counts)
        for key in ('max_metadata_request_bytes', 'max_metadata_response_bytes'):
            assert self.counts[key] <= MAX_METADATA_BYTES, (key, self.counts)
        assert self.counts['max_batch_records'] <= MAX_VERSIONS, self.counts


def directory_bytes(root):
    logical = allocated = 0
    for current, _, names in os.walk(root):
        for name in names:
            item = (Path(current) / name).stat()
            logical += item.st_size
            allocated += getattr(item, 'st_blocks', (item.st_size + 511) // 512) * 512
    return {'logical_bytes': logical, 'allocated_bytes': allocated}


def remaining(lab, archive_only):
    if archive_only:
        return lab.engines['a'].archive_status(include_records=False)['targets_pending'].get('b', 0)
    return sum(lab.engines[device].store.pending_count(other)
               for device, other in (('a', 'b'), ('b', 'a')))


def verify_every_file(lab, manifest, archive_only):
    receiver = lab.engines['b']
    if archive_only:
        archives = []
        while True:
            batch = receiver.list_archives(limit=MAX_VERSIONS, offset=len(archives))
            archives.extend(batch)
            if len(batch) < MAX_VERSIONS:
                break
        assert {row['path'] for row in archives} == set(manifest), 'Archive file list differs'
        assert len(archives) == len(manifest), 'Duplicate or missing archive identities'
        by_path = {row['path']: row for row in archives}
        assert not any(lab.file('b', '').iterdir()), 'Archive-only receiver unexpectedly installed files'
    else:
        actual = {str(path.relative_to(lab.file('b', ''))) for path in lab.file('b', '').rglob('*') if path.is_file()}
        assert actual == set(manifest), 'Receiver file list differs'
    for relative, expected in manifest.items():
        assert hash_file(lab.file('a', relative)) == expected['sha256'], ('Source bytes differ', relative)
        if archive_only:
            row = by_path[relative]
            assert (row['digest'], row['size']) == (expected['sha256'], expected['bytes'])
            destination = receiver.store.object_path(row['digest'])
        else:
            destination = lab.file('b', relative)
            version = receiver.store.heads('shared', relative)
            assert len(version) == 1 and version[0]['digest'] == expected['sha256'], relative
        assert destination.stat().st_size == expected['bytes'], ('Size differs', relative)
        assert hash_file(destination) == expected['sha256'], ('Receiver bytes differ', relative)
        # Verify both durable immutable copies as well as installed source and
        # receiver paths; a receipt cannot merely hide a missing cache object.
        for engine in lab.engines.values():
            immutable = engine.store.object_path(expected['sha256'])
            assert immutable.stat().st_size == expected['bytes'], ('Immutable size differs', relative)
            assert hash_file(immutable) == expected['sha256'], ('Immutable bytes differ', relative)
    return len(manifest)


def run_scenario(root, *, total_bytes=256 * 1024**2, files=512, direction='push',
                 faults=True, archive_only=False, timeout=600, progress=None):
    """One retained initial dataset; never substitutes dedup or cumulative waves."""
    if direction not in ('push', 'pull') or archive_only and direction != 'push':
        raise ValueError('Archive-only delivery requires push')
    lab = Lab(root)
    started = time.monotonic()
    try:
        if archive_only:
            lab.configs['a']['collections'][0]['archive_targets'] = ['b']
            lab.configs['b']['collections'] = []
            lab.configs['b']['vault_sources'] = ['a']
            lab.restart('a')
            lab.restart('b')
        manifest = generate_corpus(lab.file('a', ''), total_bytes, files)
        data_bytes = sum(item['bytes'] for item in manifest.values())
        generation_seconds = time.monotonic() - started
        # Quota covers immutable cache and partial uploads, with no borrowing
        # from unacknowledged content or from retained archive data.
        limited_budget = max(CHUNK_BYTES + 1, max(item['bytes'] for item in manifest.values()) // 2)
        lab.configs['a']['storage_budget_bytes'] = data_bytes
        lab.configs['b']['storage_budget_bytes'] = data_bytes
        lab.restart('a')
        lab.restart('b')
        measurements = Measurements()
        io_before = io_snapshot()
        cpu_before = time.process_time()
        events = []
        rounds = 0
        initiator, listener = ('a', 'b') if direction == 'push' else ('b', 'a')
        with measurements.observe():
            scan_started = time.monotonic()
            if faults:
                # Interrupt the first discovered large image before discovering
                # the rest. Small-file fairness may reorder complete batches;
                # this single-image first slice makes the fault deterministic.
                lab.engines['a'].scan_once('shared', paths=[next(iter(manifest))], max_entries=4)
            else:
                lab.engines['a'].scan_complete('shared', max_entries=64)
            scan_seconds = time.monotonic() - scan_started
            lab.start(listener)
            transfer_started = time.monotonic()
            if faults:
                tripped = []

                def interrupted(event):
                    if event == 'chunk_committed' and not tripped:
                        tripped.append(event)
                        raise OSError('Generated interrupted transfer after a durable chunk')

                lab.engines['b'].store.fault_hook = interrupted
                result = lab.engines[initiator].sync_once(listener)
                assert tripped and (result['archive_waiting'] if archive_only else result['waiting']), ('Fault did not interrupt durable work', result)
                partials = {path.name: path.stat().st_size for path in lab.engines['b'].store.staging.glob('*.part')}
                assert partials and max(partials.values()) >= CHUNK_BYTES, 'No durable checkpoint'
                events.append('interrupted_after_durable_chunk')
                lab.stop(listener)
                assert lab.engines[initiator].sync_once(listener)['waiting'], 'Disconnected peer claimed completion'
                # Restart the sender and receiver independently. The quota and
                # upload checkpoints must survive both instance boundaries.
                lab.configs['b']['storage_budget_bytes'] = limited_budget
                lab.restart('a')
                lab.restart('b')
                assert {path.name: path.stat().st_size for path in lab.engines['b'].store.staging.glob('*.part')} == partials
                events.extend(('network_disconnect', 'independent_sender_receiver_restarts'))
                scan_started = time.monotonic()
                lab.engines['a'].scan_complete('shared', max_entries=64)
                scan_seconds += time.monotonic() - scan_started
                assert remaining(lab, archive_only) >= files
                lab.start(listener)
                lab.engines[initiator].sync_once(listener)
                assert remaining(lab, archive_only) > 0, 'Finite quota did not leave work pending'
                assert lab.engines['b'].store.storage_usage() <= limited_budget
                events.append('finite_storage_budget_preserved_pending_work')
                lab.configs['b']['storage_budget_bytes'] = data_bytes
                lab.restart('b')
                lab.start(listener)
                events.append('storage_budget_increased_after_receiver_restart')
            while True:
                assert time.monotonic() - transfer_started < timeout, 'Bulk transfer exceeded deadline'
                result = lab.engines[initiator].sync_once(listener)
                rounds += 1
                if result.get('error') == 'TimeoutError':
                    # Slow hosts can time out after committing durable work.
                    # Exercise the engine's retry contract within the same
                    # overall deadline instead of rejecting recoverable work.
                    assert result['waiting'], ('Timeout claimed completion', result)
                    delay = max(0, result['retry_at'] - time.time())
                    time.sleep(min(delay, max(0, timeout - (time.monotonic() - transfer_started))))
                    continue
                assert not result.get('error'), ('Bulk delivery failed after recovery', result)
                backlog = remaining(lab, archive_only)
                waiting = result['archive_waiting'] if archive_only else result['waiting']
                assert waiting or not backlog, ('False completion with remaining remote work', backlog, result)
                if progress and (rounds == 1 or rounds % 16 == 0 or not backlog):
                    progress({'direction': direction, 'round': rounds, 'pending': backlog,
                              'elapsed_seconds': round(time.monotonic() - transfer_started, 2)})
                if not backlog:
                    break
            transfer_seconds = time.monotonic() - transfer_started
        measurements.verify_bounds()
        io_after = io_snapshot()
        cpu_seconds = time.process_time() - cpu_before
        verify_started = time.monotonic()
        verified = verify_every_file(lab, manifest, archive_only)
        verify_seconds = time.monotonic() - verify_started
        assert not remaining(lab, archive_only)
        if not archive_only:
            assert not lab.engines['b'].status(include_records=False)['pending_apply']
        for engine in lab.engines.values():
            assert not list(engine.store.staging.glob('*.part')), 'Completed run leaked partial uploads'
        disk = directory_bytes(root)
        try:
            import resource
            peak_rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (1 if sys.platform == 'darwin' else 1024)
        except (ImportError, AttributeError):
            peak_rss = None
        return {'direction': direction, 'archive_only': archive_only, 'requested_bytes': total_bytes,
                'dataset_bytes': data_bytes, 'unique_files': files, 'verified_files': verified,
                'largest_file_bytes': max(item['bytes'] for item in manifest.values()),
                'generation_seconds': round(generation_seconds, 3), 'scan_seconds': round(scan_seconds, 3),
                'transfer_seconds': round(transfer_seconds, 3), 'verify_seconds': round(verify_seconds, 3),
                'throughput_mib_per_second': round(data_bytes / 1024**2 / max(transfer_seconds, .000001), 3),
                'rounds_after_recovery': rounds, 'faults_verified': events,
                'http_and_hash_work': dict(measurements.counts), 'http_endpoints': dict(measurements.endpoints),
                'hash_measurement_scope': Measurements.HASH_SCOPE,
                'process_peak_rss_bytes': peak_rss, 'disk': disk,
                'scan_and_transfer_cpu_seconds': round(cpu_seconds, 3),
                'space_amplification': round(disk['logical_bytes'] / data_bytes, 3),
                'os_io_during_scan_and_transfer': {key: io_after[key] - value for key, value in io_before.items() if key in io_after}}
    finally:
        lab.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--total-bytes', type=byte_size, default=256 * 1024**2, help='Bytes per retained dataset; accepts MiB/GiB/GB')
    parser.add_argument('--files', type=int, default=512)
    parser.add_argument('--direction', choices=('push', 'pull', 'both'), default='both')
    parser.add_argument('--archive-only', action='store_true', help='Push archives to a receiver sharing no folders')
    parser.add_argument('--no-faults', action='store_true', help='Skip disconnect, restart and finite-quota recovery')
    parser.add_argument('--timeout', type=float, default=600, help='Transfer deadline per scenario in seconds')
    parser.add_argument('--work-dir', type=Path, help='Parent for a new disposable fixture folder')
    parser.add_argument('--json-output', type=Path, help='Write the complete machine-readable report')
    args = parser.parse_args(argv)
    corpus_plan(args.total_bytes, args.files)
    parent = args.work_dir or Path(tempfile.gettempdir())
    free = shutil.disk_usage(parent).free
    # Source and receiver both retain original/installed files and cache.
    required = args.total_bytes * (3 if args.archive_only else 4) + max(256 * 1024**2, args.files * 16384)
    if free < required:
        parser.error(f'Insufficient disposable disk: need approximately {required:,} bytes, have {free:,}; lower --total-bytes or choose --work-dir')
    directions = ('push',) if args.archive_only else ('push', 'pull') if args.direction == 'both' else (args.direction,)
    report = {'proof': 'real-loopback-http-generated-unique-images', 'free_disk_bytes_before': free,
              'estimated_required_disk_bytes': required, 'scenarios': []}
    for direction in directions:
        with tempfile.TemporaryDirectory(prefix='syncslop-bulk-proof-', dir=parent) as root:
            report['scenarios'].append(run_scenario(root, total_bytes=args.total_bytes, files=args.files,
                direction=direction, faults=not args.no_faults, archive_only=args.archive_only, timeout=args.timeout,
                progress=lambda update: print(json.dumps({'progress': update}), file=sys.stderr, flush=True)))
    rendered = json.dumps(report, sort_keys=True, indent=2)
    if args.json_output:
        args.json_output.write_text(rendered + '\n')
    print(rendered)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
