#!/usr/bin/env python3
"""Prove file sync and local trash behavior without touching live device state.

All data, databases, jobs, and trash live in one temporary directory. The real
Agent, Coordinator, and LocalTrash execute; the existing test transport carries
their jobs and payload bytes in memory. An unavailable laptop is represented by
not pumping its worker. This does not prove real phone/network availability.
"""
import argparse
import hashlib
import json
from pathlib import Path
import resource
import shutil
import sys
import tempfile
import time

sys.dont_write_bytecode = True
SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))

from automation import AutomationError, Coordinator
from device_agent import AGENT_VERSION, Agent
from local_trash import LocalTrash, RETENTION_SECONDS
from tests.test_automation import MemoryClient, MemoryNetwork, PumpingTransport


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def sha256(content):
    return hashlib.sha256(content).hexdigest()


def peak_rss_kib():
    # Linux getrusage can include the tool runner's high-water mark before exec.
    # VmHWM belongs to this executable's own address space.
    try:
        for line in Path('/proc/self/status').read_text().splitlines():
            if line.startswith('VmHWM:'):
                return int(line.split()[1])
    except (OSError, ValueError):
        pass
    value = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return value // 1024 if sys.platform == 'darwin' else value


def tree(root):
    result = {}
    for path in sorted(root.rglob('*')):
        relative = path.relative_to(root).as_posix()
        require(not path.is_symlink(), 'Unexpected collection symlink: ' + relative)
        if path.is_dir():
            result[relative] = {'kind': 'directory'}
        elif path.is_file():
            content = path.read_bytes()
            result[relative] = {
                'kind': 'file', 'bytes': len(content), 'sha256': sha256(content),
            }
        else:
            raise AssertionError('Unexpected collection entry: ' + relative)
    return result


def expected_tree(files, directories):
    result = {path: {'kind': 'directory'} for path in directories}
    for relative, content in files.items():
        result[relative] = {
            'kind': 'file', 'bytes': len(content), 'sha256': sha256(content),
        }
    for relative in list(result):
        for parent in Path(relative).parents:
            if parent != Path('.'):
                result[parent.as_posix()] = {'kind': 'directory'}
    return result


def verify_trees(agents, files, directories):
    expected = expected_tree(files, directories)
    for agent in agents.values():
        actual = tree(agent.root)
        difference = {
            'missing': sorted(set(expected) - set(actual)),
            'unexpected': sorted(set(actual) - set(expected)),
            'changed': sorted(path for path in set(actual) & set(expected) if actual[path] != expected[path]),
        }
        require(actual == expected, agent.device + ' file/folder mismatch: ' + json.dumps(difference))
        for relative, content in files.items():
            require((agent.root / relative).read_bytes() == content,
                    agent.device + ' byte mismatch: ' + relative)
    return {
        'files_per_device': len(files),
        'directories_per_device': sum(item['kind'] == 'directory' for item in expected.values()),
        'bytes_per_device': sum(map(len, files.values())),
        'tree_sha256': sha256(json.dumps(expected, sort_keys=True).encode()),
    }


class CountingNetwork(MemoryNetwork):
    def __init__(self):
        super().__init__()
        self.transfers = 0
        self.bytes = 0

    def send(self, source, destination, file, relative):
        manifest = super().send(source, destination, file, relative)
        self.transfers += 1
        self.bytes += manifest['size']
        return manifest


class ObservedAgent(Agent):
    """Observe the real apply boundary, then run the unmodified implementation."""
    def apply(self, plan, execute, confirm):
        if execute:
            self.before_apply(self, plan)
        return super().apply(plan, execute, confirm)


def read_archive(agent, plan_id, relative, reason, content=None, kind='file'):
    metadata, payload = agent.trash.locations(plan_id, relative, reason)
    record = json.loads(metadata.read_bytes())
    target = agent.trash.root / payload
    require(record['complete'] is True, 'Incomplete local trash record: ' + relative)
    require(record['reason'] == reason and record['kind'] == kind,
            'Wrong local trash ownership: ' + relative)
    require(record['expires_at'] - record['deleted_at'] == RETENTION_SECONDS,
            'Trash expiry is not 30 days after placement')
    if kind == 'file':
        actual = target.read_bytes()
        require(actual == content and sha256(actual) == record['sha256'],
                'Retained bytes/hash differ: ' + relative)
    else:
        require(target.is_dir(), 'Retained directory missing: ' + relative)
    return target


def lifecycle(base, steps):
    network = CountingNetwork()
    agents = {}
    observations = []
    original = {
        '_bridge_test/from-laptop/report.txt': 'laptop report — café\n'.encode(),
        '_bridge_test/from-laptop/deep/payload.bin': b'laptop\x00payload\n',
        '_bridge_test/from-phone/report.txt': 'phone report — 雪\n'.encode(),
        '_bridge_test/from-phone/deep/payload.bin': b'phone\x00payload\n',
    }
    directories = {
        '_bridge_test/from-laptop/empty', '_bridge_test/from-phone/empty',
    }
    # A file deletion leaves its now-empty parent folder in the collection.
    directories = {path for path, item in expected_tree(original, directories).items()
                   if item['kind'] == 'directory'}

    def before_apply(agent, plan):
        for operation in plan['operations']:
            if operation['action'] != 'quarantine' or operation['destination_device'] != agent.device:
                continue
            source = agents[operation['source_device']]
            relative, kind = operation['path'], operation['destination_kind']
            require(not (source.root / relative).exists(), 'Deleted source path reappeared')
            read_archive(source, plan['id'], relative, 'manual-deletion',
                         original.get(relative), kind)
            peer = agent.root / relative
            if kind == 'file':
                require(peer.read_bytes() == original[relative],
                        'Peer copy lost before source recovery')
            else:
                require(peer.is_dir(), 'Peer directory lost before source recovery')
            observations.append((plan['id'], relative))

    try:
        for device, peer in [('laptop', 'phone'), ('phone', 'laptop')]:
            root = base / device / 'documents'
            root.mkdir(parents=True)
            agent = ObservedAgent(device, peer, 'documents', root,
                                  base / device / 'work', None, MemoryClient(network),
                                  allow_apply=True, allow_test_mutations=True, mode='direct')
            agent.before_apply = before_apply
            agents[device] = agent
        transport = PumpingTransport(network, list(agents.values()))
        coordinator = Coordinator(transport, base / 'coordinator', 'documents',
                                  timeout=3, max_delete_percent=100)
        baseline = coordinator.baseline()
        require(baseline['files'] == 0 and baseline['directories'] == 0,
                'Initial sandbox baseline is not empty')
        for device in agents:
            prefix = '_bridge_test/from-' + device
            operations = [{'action': 'mkdir', 'path': prefix + '/empty'}]
            operations.extend({'action': 'write', 'path': path, 'content': content.decode()}
                              for path, content in original.items() if path.startswith(prefix + '/'))
            coordinator.mutate(device, operations)
        first = coordinator.cycle(execute=True, confirm='documents')
        require(first['status'] == 'converged' and first['summary']['put'] == 4,
                'Initial bidirectional file creation did not converge')
        steps.append({'name': 'create_nested_files_and_empty_folders_both_directions',
                      'status': 'passed', **verify_trees(agents, original, directories)})

        # Stop only the fixture laptop worker. Keep the actual phone worker online.
        phone_file = '_bridge_test/from-phone/deep/payload.bin'
        transport.agents = [agents['phone']]
        ping = coordinator.request('phone', 'ping', {})
        require(ping['mode'] == 'direct' and ping['trash_enabled'], 'Phone fixture is not responding')
        (agents['phone'].root / phone_file).unlink()
        old_baseline = coordinator.baseline_path.read_bytes()
        old_laptop_tree = tree(agents['laptop'].root)
        coordinator.timeout = 1
        try:
            coordinator.cycle(execute=True, confirm='documents')
        except AutomationError as error:
            require('timed out waiting for laptop scan' in str(error),
                    'Offline cycle failed for an unexpected reason: ' + str(error))
        else:
            raise AssertionError('A cycle applied while the laptop worker was unavailable')
        require(coordinator.baseline_path.read_bytes() == old_baseline,
                'Offline cycle advanced the baseline')
        require(tree(agents['laptop'].root) == old_laptop_tree,
                'Offline cycle changed the surviving laptop copy')
        require(not list(agents['phone'].trash.records.glob('[0-9a-f]' * 64 + '.json')),
                'Unavailable peer unexpectedly supplied a source recovery copy')
        steps.append({'name': 'phone_online_laptop_worker_unavailable', 'status': 'passed',
                      'phone_responded': True, 'cycle_timed_out': True,
                      'surviving_copy_and_baseline_unchanged': True,
                      'recovery_waits_for_peer': True})

        transport.agents = list(agents.values())
        coordinator.timeout = 3
        deleted = coordinator.cycle(execute=True, confirm='documents')
        require(deleted['status'] == 'converged' and deleted['summary']['delete'] == 1,
                'Manual file deletion did not converge after reconnect')
        reduced = dict(original)
        del reduced[phone_file]
        verify_trees(agents, reduced, directories)
        recovered = read_archive(agents['phone'], deleted['plan_id'], phone_file,
                                 'manual-deletion', original[phone_file])
        read_archive(agents['laptop'], deleted['plan_id'], phone_file,
                     'sync-deletion', original[phone_file])
        require((deleted['plan_id'], phone_file) in observations,
                'Source recovery was not observed before peer deletion')
        steps.append({'name': 'manual_file_delete_recover_before_peer_apply', 'status': 'passed',
                      'source_and_peer_trash_sha256': sha256(original[phone_file]),
                      'retained_on_both_devices': True})

        # There is no restore API. Exercise the documented recovery primitive:
        # copy the retained file back into the collection, then run normal sync.
        shutil.copy2(recovered, agents['phone'].root / phone_file)
        restored = coordinator.cycle(execute=True, confirm='documents')
        require(restored['status'] == 'converged' and restored['summary']['put'] == 1,
                'Manually restored file did not sync back to the peer')
        verify_trees(agents, original, directories)
        require(recovered.read_bytes() == original[phone_file], 'Restore consumed local trash')
        steps.append({'name': 'manual_file_restore_and_resync', 'status': 'passed',
                      'method': 'copy-retained-file-back-to-collection', 'dedicated_restore_api': False,
                      'restored_sha256': sha256(original[phone_file]), 'trash_copy_preserved': True})

        folder = '_bridge_test/from-laptop'
        shutil.rmtree(agents['laptop'].root / folder)
        deleted_folder = coordinator.cycle(execute=True, confirm='documents')
        require(deleted_folder['status'] == 'converged', 'Manual nested folder deletion did not converge')
        plan = json.loads((coordinator.runs / deleted_folder['run_id'] / 'plan.json').read_bytes())
        deletion_paths = [(item['path'], item['destination_kind']) for item in plan['operations']
                          if item['action'] == 'quarantine']
        require(len(deletion_paths) == 5, 'Nested folder deletion did not include its empty/deep folders')
        for relative, kind in deletion_paths:
            read_archive(agents['laptop'], plan['id'], relative, 'manual-deletion', original.get(relative), kind)
            read_archive(agents['phone'], plan['id'], relative, 'sync-deletion', original.get(relative), kind)
            require((plan['id'], relative) in observations,
                    'Folder source recovery was not observed before peer deletion')
        remaining = {path: content for path, content in original.items() if not path.startswith(folder + '/')}
        verify_trees(agents, remaining, {path for path in directories
                                        if path != folder and not path.startswith(folder + '/')})
        steps.append({'name': 'manual_nested_folder_delete_and_empty_folder_recovery', 'status': 'passed',
                      'retained_entries_per_device': len(deletion_paths),
                      'every_source_archive_verified_before_peer_apply': True})

        archive = read_archive(agents['laptop'], plan['id'], folder, 'manual-deletion', kind='directory')
        shutil.copytree(archive, agents['laptop'].root / folder)
        restored_folder = coordinator.cycle(execute=True, confirm='documents')
        require(restored_folder['status'] == 'converged', 'Recovered nested folder did not resync')
        steps.append({'name': 'manual_nested_folder_restore_and_resync', 'status': 'passed',
                      'method': 'copy-retained-folder-back-to-collection',
                      **verify_trees(agents, original, directories)})
        return {'transfers': network.transfers, 'bytes_including_control_messages': network.bytes}
    finally:
        for agent in agents.values():
            agent.close()


def retention(base, steps):
    root = base / 'documents'
    root.mkdir(parents=True)
    locks = base / 'private-locks'
    trash = LocalTrash(base / 'trash', 'documents', root, lock_directory=locks)
    plan, placed_at = '1' * 32, 1_700_000_000
    content = b'owned retention payload\n'
    (root / 'owned').mkdir()
    source = root / 'owned/file.txt'
    source.write_bytes(content)
    import os
    os.utime(source, (1, 1))
    clean = trash.retain(source, plan, 'owned/file.txt', sha256(content),
                         'sync-deletion', move=True, now=placed_at)
    for relative in ['owned', 'known-empty']:
        source = root / relative
        source.mkdir(exist_ok=True)
        trash.retain(source, plan, relative, None, 'sync-deletion',
                     move=True, kind='directory', now=placed_at)
    targets = {}
    for relative in ['modified.txt', 'link.txt']:
        source = root / relative
        source.write_bytes(content)
        record = trash.retain(source, plan, relative, sha256(content),
                              'sync-deletion', move=True, now=placed_at)
        targets[relative] = trash.root / record['payload']
    targets['modified.txt'].write_bytes(b'unrecognized edited payload\n')
    outside = base / 'outside-trash.txt'
    outside.write_bytes(content)
    targets['link.txt'].unlink()
    targets['link.txt'].symlink_to(outside)
    unknown = trash.root / clean['payload']
    unknown = unknown.parent / 'unrecognized.txt'
    unknown.write_bytes(b'unrecognized child\n')
    untracked = trash.root / 'untracked.txt'
    untracked.write_bytes(b'untracked trash data\n')
    invalid_record = trash.records / ('f' * 64 + '.json')
    invalid_record.write_text(json.dumps({'plan_id': plan, 'path': '../untracked.txt',
                                        'reason': 'sync-deletion', 'complete': True, 'expires_at': 0}))
    # Restoring an original path must not make its new collection copy subject
    # to the expiry of the independently retained trash payload.
    restored = root / 'owned/file.txt'
    restored.parent.mkdir()
    restored.write_bytes(content)
    restarted = LocalTrash(trash.root, 'documents', root, lock_directory=locks)
    expiry = placed_at + RETENTION_SECONDS
    require(restarted.cleanup(now=expiry - 1, force=True) == 0,
            'Trash was purged before 30 days after deletion')
    require((trash.root / clean['payload']).read_bytes() == content,
            'Retained bytes changed before expiry')
    require((trash.root / 'documents' / plan / 'sync-deletion/known-empty').is_dir(),
            'Retained empty directory removed before expiry')
    steps.append({'name': 'retention_just_before_30_days_after_restart', 'status': 'passed',
                  'age_seconds': RETENTION_SECONDS - 1, 'removed_entries': 0,
                  'old_original_mtime_did_not_shorten_retention': True})
    removed = restarted.cleanup(now=expiry, force=True)
    require(removed == 2, 'Cleanup did not remove exactly the owned file and empty directory')
    require(not (trash.root / clean['payload']).exists(), 'Owned file survived exact expiry')
    require(not (trash.root / 'documents' / plan / 'sync-deletion/known-empty').exists(),
            'Owned empty directory survived exact expiry')
    require(unknown.read_bytes() == b'unrecognized child\n', 'Cleanup removed unrecognized child data')
    require(untracked.read_bytes() == b'untracked trash data\n', 'Cleanup removed untracked data')
    require(targets['modified.txt'].read_bytes() == b'unrecognized edited payload\n',
            'Cleanup removed a modified retained payload')
    require(targets['link.txt'].is_symlink() and outside.read_bytes() == content,
            'Cleanup followed or removed a replaced symlink')
    require(invalid_record.exists(), 'Cleanup accepted invalid ownership metadata')
    require(restored.read_bytes() == content, 'Trash cleanup removed the restored collection file')
    require(restarted.cleanup(now=expiry + 1, force=True) == 0,
            'Cleanup retry removed protected/unrecognized payloads')
    steps.append({'name': 'retention_at_30_days_removes_only_owned_payload', 'status': 'passed',
                  'age_seconds': RETENTION_SECONDS, 'removed_entries': removed,
                  'unrecognized_child_and_parent_preserved': True, 'untracked_file_preserved': True,
                  'modified_payload_preserved': True, 'symlink_and_target_preserved': True,
                  'invalid_metadata_cannot_authorize_removal': True,
                  'restored_collection_file_preserved': True, 'cleanup_retry_removed_entries': 0})


def exercise():
    started, cpu_started = time.monotonic(), time.process_time()
    result = {
        'status': 'passed', 'agent_version': AGENT_VERSION,
        'scope': {'filesystem': 'isolated-temporary-two-device-fixtures',
                  'worker_coordinator_and_trash': 'real-implementations',
                  'transport': 'existing-in-memory-test-delivery',
                  'offline_laptop': 'fixture-worker-not-pumped', 'live_device_access': False,
                  'global_clock_changed': False, 'dedicated_restore_api': False},
        'steps': [], 'failures': [],
    }
    with tempfile.TemporaryDirectory(prefix='syncslop-file-lifecycle-') as temporary:
        base = Path(temporary)
        for name, function in [('file_lifecycle', lifecycle), ('trash_retention', retention)]:
            try:
                value = function(base / name, result['steps'])
                if value is not None:
                    result['transport_cost'] = value
            except Exception as error:
                result['status'] = 'failed'
                result['failures'].append({'phase': name, 'type': type(error).__name__, 'message': str(error)})
        files = [path for path in base.rglob('*') if path.is_file() and not path.is_symlink()]
        result['resource_cost'] = {
            'elapsed_seconds': round(time.monotonic() - started, 3),
            'cpu_seconds': round(time.process_time() - cpu_started, 3),
            'peak_rss_kib': peak_rss_kib(),
            'final_fixture_files': len(files),
            'final_fixture_bytes': sum(path.stat().st_size for path in files),
        }
    result['temporary_sandbox_removed'] = not base.exists()
    require(result['temporary_sandbox_removed'], 'Temporary lifecycle sandbox was not removed')
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pretty', action='store_true', help='Indent the JSON proof report')
    args = parser.parse_args()
    result = exercise()
    print(json.dumps(result, sort_keys=True, indent=2 if args.pretty else None))
    return 0 if result['status'] == 'passed' else 1


if __name__ == '__main__':
    sys.exit(main())
