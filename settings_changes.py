"""Pause affected collections while paired folder changes establish a safe baseline."""
from contextlib import ExitStack
import json
import hashlib
import re
from pathlib import Path
import shutil
import threading
import time
import uuid

from automation import Coordinator, LocalTransport
from device_agent import policy
from management import ManagementError, validate_settings
from queue_worker import Queue


class SettingsChanges:
    def __init__(self, management, work, queue, transport=None):
        self.management, self.work, self.queue = management, Path(work), Path(queue)
        self.transport = transport
        self.lock = threading.RLock()
        self.operation = management.load('settings-change.json', None)
        self.thread = None

    def read(self):
        with self.lock:
            return {**{key: self.operation[key] for key in ('id', 'phase', 'collections', 'error')},
                    'first_sync': bool(self.operation.get('first_sync')),
                    'can_restore': bool(self.operation.get('original'))} if self.operation else None

    def initial_state(self):
        with self.management.lock:
            left = self.management.devices.get('laptop', {}).get('report', {}).get('collections', {})
            right = self.management.devices.get('phone', {}).get('report', {}).get('collections', {})
            states = {}
            for name in sorted(set(left) & set(right)):
                if left[name].get('mode') != 'direct' or right[name].get('mode') != 'direct':
                    continue
                coordinator = Coordinator(None, self.work, name, initialize=False)
                paths = (coordinator.baseline_path, coordinator.baseline_meta_path, coordinator.pending_delete)
                states[name] = {'configured': any(path.exists() or path.is_symlink() for path in paths)}
            return states

    def first_sync_checks(self, operation, coordinator):
        """Called under both the collection guard and management lock before work."""
        name = operation['collections'][0]
        self.management.expire()
        if any(command['status'] == 'pending' for command in self.management.commands):
            raise ManagementError('Wait for pending device operations before starting first sync')
        for device in ('laptop', 'phone'):
            entry = self.management.devices.get(device, {})
            report = entry.get('report', {})
            if (entry.get('received_at', 0) < time.time() - 180 or report.get('sampled_at', 0) < time.time() - 180
                    or not report.get('available') or not report.get('running') or (report.get('agent_version') or 0) < 15):
                raise ManagementError('Connect and start both updated sync agents before first sync')
            wanted = operation['desired'][device]
            current = report.get('collections', {}).get(name, {})
            if (report.get('config_sha256') != wanted['expected_config'] or current.get('mode') != 'direct'
                    or current.get('root') != wanted['collections'][name]['root']
                    or sorted(current.get('exclude', [])) != sorted(wanted['collections'][name]['exclude'])):
                raise ManagementError('Folder settings changed. Refresh and review both devices again.')
        if coordinator.collection_work.is_symlink() or coordinator.pending_delete.exists() or coordinator.pending_delete.is_symlink():
            raise ManagementError('A held deletion plan or invalid collection state prevents first sync')
        owned = operation.get('baseline_hashes')
        paths = (coordinator.baseline_path, coordinator.baseline_meta_path)
        if owned:
            if any(path.is_symlink() or not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != owned[path.name] for path in paths):
                raise ManagementError('The initial baseline changed. Repair it before retrying; it will not be reset.')
        elif any(path.exists() or path.is_symlink() for path in paths):
            raise ManagementError('This collection already has a baseline; first sync will not reset it')

    def first_sync(self, value, actor):
        if (not isinstance(value, dict) or set(value) != {'collection', 'expected_configs', 'confirm'}
                or not isinstance(value['collection'], str) or value['confirm'] != value['collection']
                or not isinstance(value['expected_configs'], dict) or set(value['expected_configs']) != {'laptop', 'phone'}
                or any(not re.fullmatch('[0-9a-f]{64}', str(digest)) for digest in value['expected_configs'].values())):
            raise ManagementError('Review and confirm the selected first sync on both devices')
        name = value['collection']
        with self.lock, self.management.lock:
            if self.operation and self.operation['phase'] != 'completed':
                raise ManagementError('Finish or retry the current folder setup first')
            desired = {}
            for device in ('laptop', 'phone'):
                report = self.management.devices.get(device, {}).get('report', {})
                folder = report.get('collections', {}).get(name)
                if not folder:
                    raise ManagementError('Choose a configured folder shared by both devices')
                settings = {name: {key: folder[key] for key in ('root', 'exclude')}}
                validate_settings(settings)
                desired[device] = {'expected_config': value['expected_configs'][device], 'collections': settings}
            if sorted(desired['laptop']['collections'][name]['exclude']) != sorted(desired['phone']['collections'][name]['exclude']):
                raise ManagementError('Both devices need matching exclusion rules before first sync')
            operation = {'id': uuid.uuid4().hex, 'phase': 'baseline', 'first_sync': True,
                         'collections': [name], 'desired': desired, 'commands': {}, 'actor': actor,
                         'created_at': time.time(), 'error': ''}
            coordinator = Coordinator(None, self.work, name, initialize=False)
            self.first_sync_checks(operation, coordinator)
            coordinator = Coordinator(None, self.work, name)
            with coordinator.guard():
                self.first_sync_checks(operation, coordinator)
                self.operation = operation
                self.management.save('paused-collections.json', [name])
                self.save()
            self.start()
            return self.read()

    def run_first_sync(self, operation, coordinator):
        with self.management.lock:
            self.first_sync_checks(operation, coordinator)
        actual = coordinator.request_both('ping', {})
        name = coordinator.collection
        for device, ping in actual.items():
            folder = operation['desired'][device]['collections'][name]
            if ping.get('root') != folder['root'] or ping.get('mode') != 'direct' or ping.get('policy') != policy(name, folder['exclude']):
                raise ManagementError('The worker folders differ from the reviewed setup. Refresh both devices.')
        if not operation.get('baseline_hashes'):
            audit = coordinator.audit()
            if audit['comparison']['conflicting_paths']:
                raise ManagementError('Conflicting paths require review; both versions are preserved: ' +
                                      ', '.join(audit['samples']['conflicting_paths']))
            coordinator._bootstrap_union(confirm=name)
            operation['baseline_hashes'] = {path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                for path in (coordinator.baseline_path, coordinator.baseline_meta_path)}
            self.save()
        deadline = time.monotonic() + 7200
        while time.monotonic() < deadline:
            with self.management.lock:
                self.first_sync_checks(operation, coordinator)
            result = coordinator._cycle(execute=True, confirm=name, no_deletions=True)
            operation['baseline_hashes'] = {path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                for path in (coordinator.baseline_path, coordinator.baseline_meta_path)}
            operation['verified'] = result.get('verified')
            self.save()
            if result['status'] == 'converged':
                self.management.save('paused-collections.json', [])
                operation.update(phase='completed', error='')
                self.save()
                return
            if result['status'] != 'partial':
                raise ManagementError('Initial sync paused for review: ' + result['status'] + '. Files remain preserved.')
        raise ManagementError('Initial sync timed out; the collection remains paused')

    def active(self):
        return bool(self.operation and self.operation['phase'] not in ('completed', 'failed'))

    def save(self):
        self.management.save('settings-change.json', self.operation)

    def request(self, device, args, actor):
        if device not in ('laptop', 'phone') or not isinstance(args, dict) or set(args) != {'expected_config', 'collections'}:
            raise ManagementError('Review your folder settings before applying them')
        validate_settings(args['collections'])
        with self.lock, self.management.lock:
            if self.operation and self.operation['phase'] != 'completed':
                raise ManagementError('Finish or retry the existing folder change first')
            snapshots, desired = {}, {}
            for name in ('laptop', 'phone'):
                entry = self.management.devices.get(name, {})
                report = entry.get('report', {})
                if entry.get('received_at', 0) < time.time() - 180 or not report.get('available') or not report.get('running') or (report.get('agent_version') or 0) < 15:
                    raise ManagementError('Connect and update both sync agents before changing synced folders')
                if any(command['device'] == name and command['status'] == 'pending' for command in self.management.commands):
                    raise ManagementError('Wait for the device operation to finish first')
                snapshots[name] = report
            if snapshots[device]['config_sha256'] != args['expected_config']:
                raise ManagementError('Settings changed. Refresh and review again.')
            for name in ('laptop', 'phone'):
                folders = snapshots[name]['collections']
                values = {}
                for collection, edit in args['collections'].items():
                    if collection not in folders:
                        raise ManagementError('Edit an existing synced folder')
                    current = folders[collection]
                    if current['mode'] != 'direct':
                        raise ManagementError('These management controls apply to your normal synced folders')
                    values[collection] = {'root': edit['root'] if name == device else current['root'], 'exclude': edit['exclude']}
                desired[name] = {'expected_config': snapshots[name]['config_sha256'], 'collections': values}
            if all(all(snapshots[name]['collections'][collection]['root'] == edit['root']
                       and sorted(snapshots[name]['collections'][collection]['exclude']) == sorted(edit['exclude'])
                       for collection, edit in desired[name]['collections'].items()) for name in ('laptop', 'phone')):
                raise ManagementError('There are no folder changes to apply')
            self.operation = {'id': uuid.uuid4().hex, 'phase': 'waiting',
                              'collections': sorted(args['collections']), 'desired': desired,
                              'original': {name: {collection: {'root': snapshots[name]['collections'][collection]['root'],
                                                              'exclude': list(snapshots[name]['collections'][collection]['exclude'])}
                                                   for collection in args['collections']} for name in ('laptop', 'phone')},
                              'commands': {}, 'actor': actor, 'created_at': time.time(), 'error': ''}
            self.save()
            self.management.save('paused-collections.json', self.operation['collections'])
            self.start()
            return self.read()

    def start(self):
        with self.lock:
            if self.active() and not (self.thread and self.thread.is_alive()):
                self.thread = threading.Thread(target=self.run, daemon=True)
                self.thread.start()

    def retry(self, operation_id):
        with self.lock:
            if not self.operation or self.operation['id'] != operation_id or self.operation['phase'] != 'failed':
                raise ManagementError('Refresh the folder change before retrying it')
            for device, wanted in self.operation['desired'].items():
                entry = self.management.devices.get(device, {})
                report = entry.get('report', {})
                if entry.get('received_at', 0) < time.time() - 180 or not report.get('running'):
                    raise ManagementError('Connect both sync agents before retrying')
                for name, value in wanted['collections'].items():
                    actual = report.get('collections', {}).get(name, {})
                    if actual.get('root') != value['root'] or sorted(actual.get('exclude', [])) != sorted(value['exclude']):
                        raise ManagementError('The device settings differ. Repair or restore them before retrying.')
            self.operation.update(phase='baseline', error='')
            self.save()
            self.start()
            return self.read()

    def run(self):
        try:
            operation = self.operation
            transport = self.transport or LocalTransport(Queue(self.queue))
            coordinators = {name: Coordinator(transport, self.work, name, timeout=7200)
                            for name in operation['collections']}
            with ExitStack() as locks:
                for coordinator in coordinators.values():
                    locks.enter_context(coordinator.guard(blocking=True))
                if operation.get('first_sync'):
                    self.run_first_sync(operation, next(iter(coordinators.values())))
                    return
                if operation['phase'] in ('waiting', 'applying'):
                    operation['phase'] = 'applying'
                    self.save()
                    for device, args in operation['desired'].items():
                        if device not in operation['commands']:
                            with self.management.lock:
                                previous = next((command for command in self.management.commands
                                    if command['device'] == device and command['action'] == 'settings'
                                    and command['status'] in ('pending', 'completed')
                                    and command['args'] == args and command['requested_at'] >= operation['created_at']), None)
                                command = previous or self.management.enqueue(device, 'settings', args, operation['actor'])
                            operation['commands'][device] = command['id']
                            self.save()
                    self.wait_commands(operation['commands'].values())
                operation['phase'] = 'starting'
                operation.setdefault('starts', {})
                self.save()
                for device in ('laptop', 'phone'):
                    report = self.management.devices.get(device, {}).get('report', {})
                    if not report.get('running') and device not in operation['starts']:
                        command = self.management.enqueue(device, 'start', {}, operation['actor'])
                        operation['starts'][device] = command['id']
                        self.save()
                self.wait_commands(operation['starts'].values())
                operation['phase'] = 'baseline'
                self.save()
                for name, coordinator in coordinators.items():
                    archive = self.management.root / 'folder-history' / operation['id'] / name
                    if operation.get('rollback'):
                        for path in (coordinator.baseline_path, coordinator.baseline_meta_path):
                            original = archive / path.name
                            if original.exists():
                                staged = path.with_suffix('.restoring')
                                shutil.copy2(original, staged)
                                staged.replace(path)
                        original = archive / 'pending-delete'
                        if original.exists():
                            coordinator.clear_pending_deletion()
                            shutil.copytree(original, coordinator.pending_delete)
                        continue
                    archive.mkdir(parents=True, exist_ok=True, mode=0o700)
                    for path in (coordinator.baseline_path, coordinator.baseline_meta_path):
                        if path.exists() and not (archive / path.name).exists():
                            shutil.copy2(path, archive / path.name)
                    if coordinator.pending_delete.exists() and not (archive / 'pending-delete').exists():
                        shutil.copytree(coordinator.pending_delete, archive / 'pending-delete')
                    # The intersection baseline copies missing files on the next cycle;
                    # it does not interpret paths missing from a newly chosen folder as deletions.
                    coordinator._bootstrap_union(confirm=name)
                    coordinator.clear_pending_deletion()
                self.management.save('paused-collections.json', [])
                operation['phase'] = 'completed'
                self.save()
        except Exception as error:
            with self.lock:
                self.operation.update(phase='failed', error=str(error)[:240])
                self.save()

    def wait_commands(self, identities):
        identities = list(identities)
        deadline = time.monotonic() + 7200
        while True:
            with self.management.lock:
                self.management.expire()
                commands = [next(command for command in self.management.commands if command['id'] == key) for key in identities]
                if any(command['status'] in ('failed', 'expired', 'canceled') for command in commands):
                    raise ManagementError('Folder change failed; affected collections stay paused. ' +
                                          '; '.join(command['error'] or command['status'] for command in commands if command['status'] != 'completed'))
                if all(command['status'] == 'completed' for command in commands):
                    return
            if time.monotonic() >= deadline:
                raise ManagementError('Folder change timed out; affected collections stay paused')
            time.sleep(.5)

    def cancel(self, identity):
        with self.lock, self.management.lock:
            operation = self.operation
            if not operation or operation['id'] != identity or operation['phase'] != 'failed' or not operation.get('original'):
                raise ManagementError('Choose a failed folder change to restore')
            desired = {}
            for device in ('laptop', 'phone'):
                entry = self.management.devices.get(device, {})
                report = entry.get('report', {})
                if entry.get('received_at', 0) < time.time() - 180 or not report.get('available'):
                    raise ManagementError('Connect both device companions before restoring settings')
                desired[device] = {'expected_config': report['config_sha256'], 'collections': operation['original'][device]}
            old_commands = set(operation['commands'].values()) | set(operation.get('starts', {}).values())
            for command in self.management.commands:
                if command['status'] == 'pending':
                    if command['id'] not in old_commands:
                        raise ManagementError('Wait for the other device operation before restoring settings')
                    command['status'] = 'canceled'
            self.management.save('commands.json', self.management.commands)
            operation.update(phase='waiting', rollback=True, desired=desired, commands={}, starts={},
                             created_at=time.time(), error='')
            self.save()
            self.start()
            return self.read()
