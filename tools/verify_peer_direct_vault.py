#!/usr/bin/env python3
"""Prove direct vault deposits from unique originals over authenticated HTTP.

The sender has a vault-only collection with sender_bridge=False. Every byte is
generated into real image files and transferred; no deduplication substitutes
for the retained corpus. The CLI also checks mutation rejection independently.
A decimal 10 GB proof needs approximately 20 GB of disposable disk plus reserve.
"""
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import peer_transport
from peer_store import CHUNK_BYTES, MAX_VERSIONS
from tools.verify_peer_bulk_sync import (Measurements, byte_size, corpus_plan,
    directory_bytes, generate_corpus, hash_file, io_snapshot)
from tools.verify_peer_lifecycle import Lab


def direct_lab(root, devices=('a', 'b', 'c')):
    lab = Lab(root, devices=devices)
    lab.configs['a']['collections'][0].update(
        mode='vault', sender_bridge=False, archive_targets=list(devices[1:]))
    for device in devices[1:]:
        lab.configs[device]['vault_sources'] = ['a']
    for device in devices:
        lab.restart(device)
    return lab


def assert_no_sender_payload(lab):
    sender = lab.engines['a'].store
    for root in (sender.objects, sender.staging):
        assert not any(path.is_file() for path in root.rglob('*')), (
            'Direct sender created a payload copy', root)
    assert sender.db.execute('SELECT count(*) FROM versions').fetchone()[0] == 0, (
        'Vault-only discovery created ordinary sync versions')


@contextmanager
def observe_direct_sender(lab):
    """Inspect real disk at each request boundary without replacing I/O."""
    original = peer_transport.PeerClient.request
    checks = {'sender_payload_checks': 0}

    def request(client, *args, **kwargs):
        assert_no_sender_payload(lab)
        checks['sender_payload_checks'] += 1
        try:
            return original(client, *args, **kwargs)
        finally:
            assert_no_sender_payload(lab)
            checks['sender_payload_checks'] += 1

    with patch.object(peer_transport.PeerClient, 'request', request):
        yield checks


def archive_records(engine):
    records = []
    while True:
        batch = engine.list_archives(limit=MAX_VERSIONS, offset=len(records))
        records.extend(batch)
        if len(batch) < MAX_VERSIONS:
            return records


def source_records(engine):
    records = []
    while True:
        batch = engine.archive_status(limit=MAX_VERSIONS, offset=len(records))['records']
        records.extend(batch)
        if len(batch) < MAX_VERSIONS:
            return records


def target_pending(lab, target):
    return lab.engines['a'].archive_status(include_records=False)['targets_pending'].get(target, 0)


def settle_target(lab, target, *, timeout=600, progress=None):
    started = time.monotonic()
    rounds = 0
    while True:
        assert time.monotonic() - started < timeout, 'Direct vault delivery exceeded deadline'
        result = lab.engines['a'].sync_once(target)
        rounds += 1
        pending = target_pending(lab, target)
        assert not result.get('error'), ('Direct vault transport failed', result)
        assert result.get('archive_waiting') or not pending, ('False archive completion', result, pending)
        if progress and (rounds == 1 or rounds % 16 == 0 or not pending):
            progress({'target': target, 'round': rounds, 'pending': pending,
                      'elapsed_seconds': round(time.monotonic() - started, 2)})
        if not pending:
            return rounds


def verify_receiver(lab, manifest, device='b'):
    receiver = lab.engines[device]
    records = archive_records(receiver)
    assert len(records) == len(manifest), 'Receiver archive count differs'
    assert {record['path'] for record in records} == set(manifest), 'Receiver archive paths differ'
    for record in records:
        expected = manifest[record['path']]
        assert record['available'] is True, ('Archive is not available', record)
        assert (record['digest'], record['size']) == (expected['sha256'], expected['bytes'])
        payload = receiver.store.object_path(record['digest'])
        assert payload.stat().st_size == expected['bytes']
        assert hash_file(payload) == expected['sha256'], ('Vault bytes differ', record['path'])
        assert not lab.file(device, record['path']).exists(), 'Vault deposit installed an ordinary file'
    return len(records)


def run_scenario(root, *, total_bytes=256 * 1024**2, files=512,
                 faults=True, timeout=600, progress=None):
    """Retain source plus one vault copy, while a second vault stays offline."""
    lab = direct_lab(root)
    started = time.monotonic()
    try:
        manifest = generate_corpus(lab.file('a', ''), total_bytes, files)
        data_bytes = sum(item['bytes'] for item in manifest.values())
        generation_seconds = time.monotonic() - started
        # A peer with the identical collection ID has ordinary data of its own.
        # Neither side may exchange ordinary versions with a vault-only source.
        lab.write('b', 'ordinary-peer-only.txt', b'ordinary peer bytes stay on that peer')
        lab.scan('b')
        measurements = Measurements()
        io_before = io_snapshot()
        cpu_before = time.process_time()
        events = []
        with observe_direct_sender(lab) as checks, measurements.observe():
            scan_started = time.monotonic()
            if faults:
                lab.engines['a'].scan_once('shared', paths=[next(iter(manifest))], max_entries=4)
            else:
                lab.engines['a'].scan_complete('shared', max_entries=64)
            scan_seconds = time.monotonic() - scan_started
            assert_no_sender_payload(lab)
            lab.start('a')
            lab.start('b')
            transfer_started = time.monotonic()
            if faults:
                interrupted = []

                def after_chunk(event):
                    assert_no_sender_payload(lab)
                    if event == 'chunk_committed' and not interrupted:
                        interrupted.append(event)
                        raise OSError('Generated direct deposit interruption after durable chunk')

                lab.engines['b'].store.fault_hook = after_chunk
                result = lab.engines['a'].sync_once('b')
                assert interrupted and result.get('archive_waiting'), ('Fault missed direct transfer', result)
                partials = {path.name: path.stat().st_size for path in lab.engines['b'].store.staging.glob('*.part')}
                assert partials and max(partials.values()) >= CHUNK_BYTES, 'No durable direct upload checkpoint'
                assert not archive_records(lab.engines['b']), 'Interrupted archive received a premature receipt'
                events.append('interrupted_after_durable_chunk_without_receipt')
                lab.stop('b')
                assert lab.engines['a'].sync_once('b').get('waiting'), 'Disconnected vault claimed success'
                lab.restart('a')
                lab.restart('b')
                assert {path.name: path.stat().st_size for path in lab.engines['b'].store.staging.glob('*.part')} == partials
                assert_no_sender_payload(lab)
                events.extend(('network_disconnect', 'independent_sender_receiver_restarts'))
                scan_started = time.monotonic()
                lab.engines['a'].scan_complete('shared', max_entries=64)
                scan_seconds += time.monotonic() - scan_started
                lab.start('a')
                lab.start('b')
            rounds = settle_target(lab, 'b', timeout=timeout, progress=progress)
            transfer_seconds = time.monotonic() - transfer_started
            assert target_pending(lab, 'c') == files, 'Offline second vault was marked protected'
            offline = lab.engines['a'].sync_once('c')
            assert offline.get('waiting') and target_pending(lab, 'c') == files
            events.append('second_vault_offline_without_false_receipts')
            # Exercise the reverse ordinary exchange too, with the same folder
            # ID on both peers. Disk and causal-version assertions are decisive.
            reverse = lab.engines['b'].sync_once('a')
            assert not reverse.get('error'), reverse
            assert not lab.file('a', 'ordinary-peer-only.txt').exists()
            assert_no_sender_payload(lab)
            events.append('vault_only_excludes_both_directions_of_ordinary_exchange')
        measurements.verify_bounds()
        io_after = io_snapshot()
        cpu_seconds = time.process_time() - cpu_before
        verify_started = time.monotonic()
        for relative, expected in manifest.items():
            assert hash_file(lab.file('a', relative)) == expected['sha256'], ('Source changed', relative)
        verified = verify_receiver(lab, manifest)
        disk_with_originals = directory_bytes(root)
        # Remove the only original bytes. Custody on b must remain usable, while
        # c cannot be promoted from pending merely because b has a receipt.
        for relative in manifest:
            lab.file('a', relative).unlink()
        lab.engines['a'].scan_complete('shared', max_entries=64)
        assert lab.engines['a'].archive_status(include_records=False)['captured_count'] == files
        lab.restart('a')
        lab.restart('b')
        lab.start('b')
        lab.start('c')
        with observe_direct_sender(lab):
            for _ in range((files + MAX_VERSIONS - 1) // MAX_VERSIONS + 1):
                lab.engines['a'].sync_once('c')
            for _ in range((files + MAX_VERSIONS - 1) // MAX_VERSIONS + 1):
                lab.engines['a'].sync_once('b')
        records = source_records(lab.engines['a'])
        assert len(records) == files
        for record in records:
            assert record['sender_bridge'] is False and record['source_available'] is False, record
            assert record['targets']['b']['state'] == 'archived', record
            assert record['targets']['c']['state'] == 'source_unavailable', record
            assert record['complete'] is False, record
        assert not archive_records(lab.engines['c']), 'Missing original produced a false second-vault receipt'
        assert target_pending(lab, 'b') == 0 and target_pending(lab, 'c') == files
        lab.engines['b'].collect_garbage()
        verified_after_delete = verify_receiver(lab, manifest)
        assert_no_sender_payload(lab)
        assert not list(lab.engines['b'].store.staging.glob('*.part')), 'Finished vault leaked partials'
        events.append('originals_deleted_only_receipted_vault_remains_protected')
        verify_seconds = time.monotonic() - verify_started
        disk = directory_bytes(root)
        try:
            import resource
            peak_rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (1 if sys.platform == 'darwin' else 1024)
        except (ImportError, AttributeError):
            peak_rss = None
        return {'mode': 'vault', 'sender_bridge': False, 'requested_bytes': total_bytes,
                'dataset_bytes': data_bytes, 'unique_files': files, 'verified_files': verified,
                'verified_after_original_deletion': verified_after_delete,
                'largest_file_bytes': max(item['bytes'] for item in manifest.values()),
                'generation_seconds': round(generation_seconds, 3), 'scan_seconds': round(scan_seconds, 3),
                'transfer_seconds': round(transfer_seconds, 3), 'verify_seconds': round(verify_seconds, 3),
                'throughput_mib_per_second': round(data_bytes / 1024**2 / max(transfer_seconds, .000001), 3),
                'rounds_after_recovery': rounds, 'faults_verified': events,
                'sender_payload_checks_during_transfer': checks['sender_payload_checks'],
                'sender_object_bytes': directory_bytes(lab.engines['a'].store.objects)['logical_bytes'],
                'sender_staging_bytes': directory_bytes(lab.engines['a'].store.staging)['logical_bytes'],
                'http_and_hash_work': dict(measurements.counts), 'http_endpoints': dict(measurements.endpoints),
                'hash_measurement_scope': Measurements.HASH_SCOPE,
                'final_delivery_states': {'b': {'archived': files}, 'c': {'source_unavailable': files}},
                'process_peak_rss_bytes': peak_rss, 'disk_with_originals': disk_with_originals,
                'scan_and_transfer_cpu_seconds': round(cpu_seconds, 3),
                'space_amplification_with_originals': round(disk_with_originals['logical_bytes'] / data_bytes, 3),
                'disk_after_original_deletion': disk,
                'os_io_during_scan_and_transfer': {key: io_after[key] - value for key, value in io_before.items() if key in io_after}}
    finally:
        lab.close()


def run_mutation_case(root):
    """Mutate the live source after the first chunk, preserving length/mtime."""
    lab = direct_lab(root, devices=('a', 'b'))
    try:
        manifest = generate_corpus(lab.file('a', ''), 8 * 1024**2, 2)
        relative = next(iter(manifest))
        target = lab.file('a', relative)
        original = manifest[relative]
        lab.engines['a'].scan_once('shared', paths=[relative], max_entries=4)
        # This fault probe needs a prepared version before the first upload;
        # ordinary offline discovery deliberately records metadata only.
        lab.engines['a'].prepare_vault_sources('b')
        record_id = source_records(lab.engines['a'])[0]['id']
        lab.start('b')
        mutations = []

        def mutate_after_chunk(event):
            assert_no_sender_payload(lab)
            if event != 'transfer_chunk_sent' or mutations:
                return
            before = target.stat()
            with target.open('r+b') as output:
                output.seek(CHUNK_BYTES + 64)
                value = output.read(1)
                output.seek(CHUNK_BYTES + 64)
                output.write(bytes([value[0] ^ 255]))
                output.flush()
                os.fsync(output.fileno())
            os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))
            assert target.stat().st_size == before.st_size
            assert target.stat().st_mtime_ns == before.st_mtime_ns
            mutations.append(True)

        lab.engines['a'].store.fault_hook = mutate_after_chunk
        with observe_direct_sender(lab):
            result = lab.engines['a'].sync_once('b')
        assert mutations and result.get('archive_waiting'), ('Source mutation was not exercised', result)
        record = source_records(lab.engines['a'])[0]
        assert record['id'] == record_id
        assert record['targets']['b']['state'] == 'source_unavailable', record
        assert record['source_available'] is False
        assert not archive_records(lab.engines['b']), 'Mutated original received a false receipt'
        assert not lab.engines['b'].store.object_path(original['sha256']).exists()
        partial = lab.engines['b'].store.staging / (original['sha256'] + '.part')
        assert partial.stat().st_size == CHUNK_BYTES, 'Mutation lost the verified first-chunk checkpoint'
        new_hash = hash_file(target)
        assert new_hash != original['sha256']
        lab.restart('a')
        lab.restart('b')
        lab.start('b')
        lab.engines['a'].scan_once('shared', paths=[relative], max_entries=4)
        with observe_direct_sender(lab):
            for _ in range(4):
                lab.engines['a'].sync_once('b')
        received = archive_records(lab.engines['b'])
        assert len(received) == 1 and received[0]['digest'] == new_hash
        assert received[0]['id'] != record_id
        assert hash_file(lab.engines['b'].store.object_path(new_hash)) == new_hash
        old = next(record for record in source_records(lab.engines['a']) if record['id'] == record_id)
        assert old['targets']['b']['state'] == 'source_unavailable'
        assert_no_sender_payload(lab)
        return {'same_length': True, 'same_mtime': True, 'mutation_after_first_chunk': True,
                'stale_identity_received': False, 'new_identity_verified': True,
                'checkpoint_bytes': CHUNK_BYTES, 'sender_payload_bytes': 0}
    finally:
        lab.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--total-bytes', type=byte_size, default=256 * 1024**2)
    parser.add_argument('--files', type=int, default=512)
    parser.add_argument('--no-faults', action='store_true')
    parser.add_argument('--timeout', type=float, default=600)
    parser.add_argument('--work-dir', type=Path)
    parser.add_argument('--json-output', type=Path)
    args = parser.parse_args(argv)
    corpus_plan(args.total_bytes, args.files)
    parent = args.work_dir or Path(tempfile.gettempdir())
    free = shutil.disk_usage(parent).free
    required = args.total_bytes * 2 + 2 * 1024**3
    if free < required:
        parser.error(f'Insufficient disposable disk: need approximately {required:,} bytes, have {free:,}; lower --total-bytes or choose --work-dir')
    report = {'proof': 'real-loopback-http-direct-vault-unique-images',
              'free_disk_bytes_before': free, 'estimated_required_disk_bytes': required}
    with tempfile.TemporaryDirectory(prefix='syncslop-direct-vault-proof-', dir=parent) as root:
        report['direct_delivery'] = run_scenario(root, total_bytes=args.total_bytes, files=args.files,
            faults=not args.no_faults, timeout=args.timeout,
            progress=lambda update: print(json.dumps({'progress': update}), file=sys.stderr, flush=True))
    with tempfile.TemporaryDirectory(prefix='syncslop-direct-mutation-proof-', dir=parent) as root:
        report['source_mutation'] = run_mutation_case(root)
    rendered = json.dumps(report, sort_keys=True, indent=2)
    if args.json_output:
        args.json_output.write_text(rendered + '\n')
    print(rendered)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
