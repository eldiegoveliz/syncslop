#!/usr/bin/env python3
"""Serve cached sync status and device reporting on a configured private address."""
import argparse
from contextlib import closing
import datetime
import fcntl
import hashlib
import io
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import socket
import socketserver
import sqlite3
import stat
import struct
import subprocess
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit
from sync_status import read_issues, recent_deliveries, sync_status
from device_reports import DeviceReports, ReportError
from automation import Coordinator, AutomationError, LocalTransport, value_digest
import bridge_conflicts
from queue_worker import Queue
from management import Management, ManagementError
from web_sessions import WebSessions, SessionError
from settings_changes import SettingsChanges
from cloud import CloudError, valid_name
from device_manager import public_key

SERVICES = ('syncslop-scheduler', 'syncslop-queue', 'syncslop-monitor')


def private_update_path(path, socket_required=False):
    path = Path(path)
    if not path.is_absolute():
        raise ValueError('Local update socket must use an absolute path')
    for parent in (path.parent, *path.parent.parents):
        item = parent.lstat()
        if not stat.S_ISDIR(item.st_mode):
            raise ValueError('Local update socket parents must be real directories')
    directory = path.parent.stat()
    if directory.st_uid != os.geteuid() or stat.S_IMODE(directory.st_mode) != 0o700:
        raise ValueError('Local update directory must be private and owned by the daemon')
    if socket_required:
        item = path.lstat()
        if not stat.S_ISSOCK(item.st_mode) or item.st_uid != os.geteuid() or stat.S_IMODE(item.st_mode) != 0o600:
            raise ValueError('Local update socket must be private and owned by the daemon')
    return path


def update_peer(connection):
    _, uid, _ = struct.unpack('3i', connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize('3i')))
    if uid not in (0, os.geteuid()):
        raise PermissionError('Local administrator identity required')
    return uid


def update_document(raw):
    def unique(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ValueError('Duplicate local update field')
            value[key] = item
        return value
    value = json.loads(raw, object_pairs_hook=unique)
    if (not isinstance(value, dict) or set(value) != {'device', 'action', 'args'}
            or value['device'] not in ('laptop', 'phone') or value['action'] != 'update'
            or type(value['args']) is not dict or value['args']):
        raise ValueError('Local control permits only a signed device update')
    return value


class LocalUpdates:
    """Root/daemon-only updates queued through the monitor's existing writer."""
    def __init__(self, monitor, path):
        self.path = private_update_path(path)
        self.lock = os.open(self.path.parent / 'update.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        self.server = None
        try:
            item = os.fstat(self.lock)
            if not stat.S_ISREG(item.st_mode) or item.st_uid != os.geteuid() or stat.S_IMODE(item.st_mode) != 0o600:
                raise ValueError('Local update lock must be private and owned by the daemon')
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if self.path.exists() or self.path.is_symlink():
                item = self.path.lstat()
                if not stat.S_ISSOCK(item.st_mode) or item.st_uid != os.geteuid():
                    raise ValueError('Local update socket path is occupied')
                self.path.unlink()  # Only the exclusive owner can remove a stale socket.
            class Handler(socketserver.BaseRequestHandler):
                def handle(self):
                    try:
                        uid = update_peer(self.request)
                        deadline = time.monotonic() + 2
                        raw = bytearray()
                        while True:
                            if time.monotonic() >= deadline:
                                raise TimeoutError('Local update request timed out')
                            self.request.settimeout(deadline - time.monotonic())
                            part = self.request.recv(1025 - len(raw))
                            if not part:
                                break
                            raw.extend(part)
                            if len(raw) > 1024:
                                raise ValueError('Local update request is too large')
                        value = update_document(bytes(raw))
                        if monitor.settings.active():
                            raise ManagementError('Wait for the folder change to finish')
                        command = monitor.management.enqueue(value['device'], 'update', {}, 'local-admin:' + str(uid))
                        response = {'accepted': True, 'command': {key: command[key] for key in ('id', 'device', 'action', 'status', 'requested_at')}}
                    except (PermissionError, ValueError, OSError):
                        response = {'accepted': False, 'error': 'Local signed update unavailable'}
                    self.request.sendall(json.dumps(response, separators=(',', ':')).encode() + b'\n')
            self.server = socketserver.UnixStreamServer(str(self.path), Handler)
            self.path.chmod(0o600)
            self.identity = (self.path.stat().st_dev, self.path.stat().st_ino)
            self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
            self.thread.start()
        except Exception:
            if self.server is not None:
                self.server.server_close()
            os.close(self.lock)
            raise

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        try:
            item = self.path.lstat()
            if stat.S_ISSOCK(item.st_mode) and (item.st_dev, item.st_ino) == self.identity:
                self.path.unlink()
        except FileNotFoundError:
            pass
        os.close(self.lock)


def request_local_update(path, device):
    path = private_update_path(path, socket_required=True)
    value = update_document(json.dumps({'device': device, 'action': 'update', 'args': {}}))
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(4)
        connection.connect(str(path))
        update_peer(connection)
        connection.sendall(json.dumps(value, separators=(',', ':')).encode() + b'\n')
        connection.shutdown(socket.SHUT_WR)
        raw = connection.makefile('rb').read(2049)
    if len(raw) > 2048:
        raise ValueError('Local update response is too large')
    result = json.loads(raw)
    if not result.get('accepted'):
        raise ValueError('Local signed update was not accepted')
    return result


def readonly_db(path):
    return sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True, timeout=1)


def queue_status(root):
    with closing(readonly_db(root / 'state/bridge.sqlite')) as db:
        states = dict(db.execute('SELECT state,count(*) FROM transfers GROUP BY state'))
        ready = [dict(zip(('destination', 'count', 'bytes'), row)) for row in db.execute(
            "SELECT destination,count(*),sum(size) FROM transfers WHERE state='ready' GROUP BY destination"
        )]
        # Only the sender's submission and the receiver's acknowledgment prove activity.
        activity = dict(db.execute("""
            SELECT device, CAST(strftime('%s', max(stamp)) AS INTEGER) FROM (
                SELECT source AS device, max(created_at) AS stamp FROM transfers
                WHERE source IN ('agent-laptop','agent-phone') GROUP BY source
                UNION ALL
                SELECT destination, max(acknowledged_at) FROM transfers
                WHERE destination IN ('agent-laptop','agent-phone') AND acknowledged_at IS NOT NULL
                GROUP BY destination
            ) GROUP BY device
        """))
    return {'states': states, 'ready': ready, 'worker_activity': activity}


def collection_status(work):
    with closing(readonly_db(work / 'scheduler.sqlite')) as db:
        pending = {}
        for collection, action, count in db.execute(
            'SELECT collection,action,count(*) FROM pending_paths GROUP BY collection,action'
        ):
            pending.setdefault(collection, {})[action] = count
    collections = []
    for directory in sorted((work / 'collections').iterdir()):
        if not directory.is_dir() or directory.is_symlink():
            continue
        item = {'name': directory.name, 'pending': pending.get(directory.name, {}), 'hold': None}
        context = directory / 'pending-delete/context.json'
        if context.exists():
            value = json.loads(context.read_bytes())
            item['hold'] = {
                'plan_id': value['plan_id'], 'created_at': value['created_at'],
                'guard': value['guard'],
                'approval_present': Coordinator(None, work, directory.name, initialize=False)
                    .approval_state({'context': value})[0] == 'valid',
            }
        collections.append(item)
    return collections


def pending_deletions(work, collection):
    if not re.fullmatch(r'[a-zA-Z0-9_-]{1,64}', collection):
        raise ValueError('invalid collection')
    directory = work / 'collections' / collection
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError('unknown collection')
    path = directory / 'pending-delete/plan.json'
    plan = json.loads(path.read_bytes())
    context = json.loads((directory / 'pending-delete/context.json').read_bytes())
    return {'collection': collection, 'plan_id': plan['id'],
            'plan_sha256': context.get('plan_sha256', value_digest(plan)), 'deletions': [
        {'path': item['path'], 'device': item['destination_device'], 'kind': item['destination_kind'],
         'deleted_on': item.get('source_device')}
        for item in plan['operations'] if item['action'] == 'quarantine'
    ]}


DELETION_PAGE_SIZE = 200


def deletion_coordinator(work, collection):
    if not isinstance(collection, str):
        raise ManagementError('Invalid collection')
    try:
        valid_name(collection, 'collection')
    except CloudError as error:
        raise ManagementError('Invalid collection') from error
    root = Path(work) / 'collections'
    directory = root / collection
    if root.is_symlink() or not root.is_dir() or directory.is_symlink() or not directory.is_dir():
        raise ManagementError('Unknown collection')
    return Coordinator(None, work, collection, initialize=False)


def deletion_collections(work):
    root = Path(work) / 'collections'
    if not root.exists():
        return {'collections': []}
    if root.is_symlink() or not root.is_dir():
        raise ManagementError('Invalid collection state')
    names = []
    for directory in sorted(root.iterdir()):
        if directory.is_symlink() or not directory.is_dir():
            continue
        try:
            valid_name(directory.name, 'collection')
        except CloudError:
            continue
        pending = directory / 'pending-delete'
        if (not pending.is_symlink() and pending.is_dir()
                and all((pending / name).is_file() and not (pending / name).is_symlink()
                        for name in ('plan.json', 'context.json'))):
            names.append(directory.name)
    return {'collections': names}


def review_device_deletions(work, value):
    if (set(value) != {'collection', 'offset'} or type(value['offset']) is not int
            or value['offset'] < 0):
        raise ManagementError('Use a collection and a non-negative integer offset')
    coordinator = deletion_coordinator(work, value['collection'])
    with coordinator.guard():
        pending = coordinator.pending_deletions()
    if pending['status'] == 'none':
        raise AutomationError('There is no pending deletion plan')
    offset = value['offset']
    end = offset + DELETION_PAGE_SIZE
    deletions = pending['deletions']
    return {'collection': coordinator.collection, 'plan_id': pending['plan_id'],
            'plan_sha256': pending['plan_sha256'],
            'deletions': [{'path': item['path'], 'device': item['destination_device'], 'kind': item['kind']}
                          for item in deletions[offset:end]],
            'total': len(deletions), 'next_offset': end if end < len(deletions) else None,
            'approved': pending['status'] == 'approval-valid'}


def device_conflicts(monitor, action, value):
    """Device-token conflict routes: list and compare read; keep_both preserves both versions."""
    fields = {'list': {'collection'}, 'compare': {'collection', 'id'},
              'resolve': {'collection', 'id', 'keep', 'original', 'expected'}}[action]
    if not isinstance(value, dict) or set(value) != fields:
        raise ManagementError('Invalid conflict request')
    collection = deletion_coordinator(monitor.work, value['collection']).collection
    if action == 'list':
        return bridge_conflicts.list_conflicts(monitor.work, collection)
    coordinator = Coordinator(LocalTransport(Queue(monitor.queue)), monitor.work, collection,
                              timeout=120, initialize=False)
    if action == 'compare':
        return bridge_conflicts.compare(coordinator, monitor.work, collection, value['id'])
    if value['keep'] not in ('both', 'restore', 'remove_lock'):
        raise ManagementError('Choose keep both, restore or remove a leftover lock file')
    if monitor.settings.active():
        raise bridge_conflicts.ConflictError('Wait for the folder change to finish')
    if value['keep'] in ('restore', 'remove_lock'):
        if value['original'] is not None:
            raise ManagementError('This choice does not name an original')
        action = bridge_conflicts.restore if value['keep'] == 'restore' else bridge_conflicts.remove_lock
        return action(coordinator, monitor.work, collection, value['id'], value['expected'])
    return bridge_conflicts.keep_both(coordinator, monitor.work, collection, value['id'],
                                      value['original'], value['expected'])


def approve_deletion_plan(monitor, value):
    if monitor.settings.operation and monitor.settings.operation['phase'] != 'completed':
        raise ManagementError('Finish the folder change before reviewing deletions')
    if (set(value) != {'collection', 'plan_id', 'plan_sha256', 'confirm'}
            or any(not isinstance(value[key], str) for key in ('plan_id', 'plan_sha256', 'confirm'))
            or not re.fullmatch('[0-9a-f]{32}', value['plan_id'])
            or not re.fullmatch('[0-9a-f]{64}', value['plan_sha256'])):
        raise ManagementError('Review the exact deletion plan before approving')
    result = deletion_coordinator(monitor.work, value['collection']).approve_deletions(
        value['plan_id'], value['confirm'], expected_hash=value['plan_sha256'])
    return {'approved': True, **result}


def service_status(scope='user'):
    if not shutil.which('systemctl'):
        return [{'name': name, 'scope': scope, 'state': 'unavailable', 'pid': 0} for name in SERVICES]
    result = subprocess.run(
        ['systemctl', *(['--user'] if scope == 'user' else []), 'show', *(name + '.service' for name in SERVICES),
         '--property=Id', '--property=ActiveState', '--property=MainPID'],
        check=False, capture_output=True, text=True, timeout=3,
    )
    if result.returncode:
        return [{'name': name, 'scope': scope, 'state': 'unavailable', 'pid': 0} for name in SERVICES]
    items = []
    for section in result.stdout.strip().split('\n\n'):
        fields = dict(line.split('=', 1) for line in section.splitlines() if '=' in line)
        items.append({'name': fields['Id'].removesuffix('.service'), 'scope': scope,
                      'state': fields['ActiveState'], 'pid': int(fields['MainPID'])})
    return items


def peer_status():
    if not shutil.which('tailscale'):
        return []
    result = subprocess.run(['tailscale', 'status', '--json'], check=True,
                            capture_output=True, text=True, timeout=3)
    value = json.loads(result.stdout)
    return [{'name': item.get('HostName'), 'os': item.get('OS'),
             'online': item.get('Online', False), 'addresses': item.get('TailscaleIPs', []),
             'resources': None} for item in value.get('Peer', {}).values()]


class Resources:
    def __init__(self):
        self.previous_cpu = None
        self.previous_processes = {}
        self.previous_time = None

    def sample(self, storage):
        now = time.monotonic()
        fields = list(map(int, Path('/proc/stat').read_text().splitlines()[0].split()[1:9]))
        total, idle = sum(fields), fields[3] + fields[4]
        cpu = None
        if self.previous_cpu:
            delta = total - self.previous_cpu[0]
            if delta:
                cpu = round(100 * (1 - (idle - self.previous_cpu[1]) / delta), 1)
        self.previous_cpu = total, idle
        memory = {}
        for line in Path('/proc/meminfo').read_text().splitlines():
            name, value = line.split(':', 1)
            memory[name] = int(value.strip().split()[0]) * 1024
        processes, raw = [], {}
        for directory in Path('/proc').iterdir():
            if not directory.name.isdigit():
                continue
            try:
                data = (directory / 'stat').read_text()
                name = data[data.index('(') + 1:data.rindex(')')]
                fields = data.rsplit(')', 1)[1].split()
                pid = int(directory.name)
                ticks, started = int(fields[11]) + int(fields[12]), int(fields[19])
                rss = int(fields[21]) * os.sysconf('SC_PAGE_SIZE')
                raw[pid] = ticks, started
                previous = self.previous_processes.get(pid)
                process_cpu = None
                if previous and previous[1] == started and self.previous_time is not None:
                    process_cpu = round(100 * (ticks - previous[0]) / os.sysconf('SC_CLK_TCK')
                                        / (now - self.previous_time), 2)
                processes.append({'pid': pid, 'name': name, 'cpu_percent_one_core': process_cpu,
                                  'rss_bytes': rss})
            except (OSError, ValueError, IndexError):
                continue  # A process may exit while /proc is being read.
        self.previous_processes, self.previous_time = raw, now
        disk = shutil.disk_usage(storage)
        resources = {
            'cpu_percent': cpu, 'logical_cpus': os.cpu_count(),
            'memory_total_bytes': memory['MemTotal'],
            'memory_used_bytes': memory['MemTotal'] - memory['MemAvailable'],
            'swap_used_bytes': memory['SwapTotal'] - memory['SwapFree'],
            'disk_total_bytes': disk.total, 'disk_free_bytes': disk.free,
        }
        return resources, sorted(processes, key=lambda p: (
            p['cpu_percent_one_core'] or 0, p['rss_bytes']), reverse=True)


MAX_CLIPBOARD_BYTES = 8192
CLIPBOARD_TTL = 120
CLIPBOARD_LEASE = 30


class ClipboardRelay:
    """Authenticated devices exchange one short-lived clipboard, never disk history."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.lock = threading.Lock()
        self.item = None
        self.leases = {}
        self.sent = {'phone': 0, 'laptop': 0}
        self.delivered = {'phone': 0, 'laptop': 0}
        self.acknowledged = {}
        self.last_publish = {}

    def read(self):
        with self.lock:
            now = self.clock()
            if self.item and self.item['deadline'] <= now:
                self.item = None
            return {device: {'connected': self.leases.get(device, 0) > now,
                             'sent': self.sent[device], 'received': self.delivered[device]}
                    for device in ('phone', 'laptop')}

    def exchange(self, device, request):
        if device not in ('phone', 'laptop'):
            raise ValueError('Unsupported clipboard device')
        if (not isinstance(request, dict) or
                not {'enabled', 'after'} <= request.keys() or
                request.keys() - {'enabled', 'after', 'publish'} or
                type(request['enabled']) is not bool or
                not isinstance(request['after'], str) or len(request['after']) > 32):
            raise ValueError('Invalid clipboard request')
        publish = request.get('publish')
        if publish is not None:
            if (not request['enabled'] or not isinstance(publish, dict) or
                    set(publish) != {'id', 'text'} or
                    not isinstance(publish['id'], str) or
                    not re.fullmatch('[a-f0-9]{32}', publish['id']) or
                    not isinstance(publish['text'], str) or
                    not 0 < len(publish['text'].encode('utf-8')) <= MAX_CLIPBOARD_BYTES or
                    '\x00' in publish['text']):
                raise ValueError('Clipboard must be text of at most 8 KiB')
        with self.lock:
            now = self.clock()
            if self.item and self.item['deadline'] <= now:
                self.item = None
            if (self.item and self.item['source'] != device and
                    request['after'] == self.item['id'] and self.acknowledged.get(device) != request['after']):
                self.delivered[device] += 1
                self.acknowledged[device] = request['after']
            peer = 'phone' if device == 'laptop' else 'laptop'
            peer_enabled = self.leases.get(peer, 0) > now
            self.leases[device] = now + CLIPBOARD_LEASE if request['enabled'] else 0
            if not request['enabled']:
                # Disabling either endpoint cancels pending delivery in both directions.
                self.item = None
            accepted = False
            if publish and peer_enabled:
                fingerprint = hashlib.sha256(publish['text'].encode('utf-8')).hexdigest()
                previous = self.last_publish.get(device)
                if previous and previous[0] == publish['id']:
                    if previous[1] != fingerprint:
                        raise ValueError('Clipboard identity mismatch')
                    # A lost response must not replay old text over a newer peer copy.
                    accepted = True
                elif self.item and publish['id'] == self.item['id']:
                    if self.item['source'] != device or self.item['text'] != publish['text']:
                        raise ValueError('Clipboard identity mismatch')
                else:
                    self.item = {**publish, 'source': device, 'deadline': now + CLIPBOARD_TTL}
                    self.sent[device] += 1
                self.last_publish[device] = (publish['id'], fingerprint)
                accepted = True
            item = self.item
            result = None
            if (request['enabled'] and peer_enabled and item and
                    item['source'] != device and item['id'] != request['after']):
                result = {k: item[k] for k in ('id', 'text', 'source')}
            return {'peer_enabled': peer_enabled, 'accepted': accepted, 'item': result}


class Monitor:
    def __init__(self, queue, work, interval=10, report_root=None, addresses=None, service_scope='user'):
        self.queue, self.work, self.interval = Path(queue), Path(work), interval
        self.resources = Resources()
        self.service_scope = service_scope
        self.lock = threading.Lock()
        self.snapshot = {}
        self.sync_clients = {}
        self.stopped = threading.Event()
        self.clipboard = ClipboardRelay()
        self.management_address = '127.0.0.1'
        self.devices = DeviceReports(report_root or self.work / 'monitor-state', addresses)
        self.sessions = WebSessions(self.devices)
        self.management = Management(self.devices.root)
        self.settings = SettingsChanges(self.management, self.work, self.queue)

    def refresh(self):
        self.settings.start()
        problems = []
        value = {'clipboard': self.clipboard.read(), 'sampled_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
                 'sample_interval_seconds': self.interval}
        for name, read in (('queue', lambda: queue_status(self.queue)),
                           ('collections', lambda: collection_status(self.work)),
                           ('services', lambda: service_status(self.service_scope)), ('peers', peer_status)):
            try:
                value[name] = read()
            except (OSError, ValueError, KeyError, AutomationError, sqlite3.Error, subprocess.SubprocessError) as error:
                value[name] = None
                problems.append(name + ': ' + str(error))
        try:
            value['resources'], processes = self.resources.sample(self.queue)
            by_pid = {item['pid']: item for item in processes}
            for item in value['services'] or []:
                item['resources'] = by_pid.get(item['pid'])
            value['processes'] = processes[:12]
        except (OSError, ValueError, KeyError) as error:
            value['resources'], value['processes'] = None, []
            problems.append('resources: ' + str(error))
        value['problems'] = problems
        value['devices'] = self.devices.read()
        with self.lock:
            self.snapshot = value

    def run(self):
        while not self.stopped.wait(self.interval):
            self.refresh()

    def read(self):
        with self.lock:
            value = {**self.snapshot, 'devices': self.devices.read(), 'management': self.management.read(),
                     'first_sync': self.settings.initial_state(),
                     'settings_change': self.settings.read(), 'sync_status_clients': dict(self.sync_clients)}
        value['sync'] = sync_status(self.work, self.devices.root, value)
        if value['sync']['state'] != 'unknown':
            try:
                relay = json.loads((self.queue / 'state/phone-relay/status.json').read_bytes())
                relay['mode'] = ('active' if relay['state'] == 'ready' or
                                 (value['sync']['devices']['laptop']['worker_recent'] and
                                  value['sync']['state'] == 'syncing') else 'lazy')
                value['sync']['phone_relay'] = relay
                if value['sync']['state'] in ('up_to_date', 'syncing', 'waiting'):
                    if relay['state'] == 'waiting_space':
                        value['sync'].update(state='waiting', title='Waiting for server space',
                                             detail='Queued files are still on the phone')
                    elif relay['state'] == 'ready':
                        value['sync'].update(state='syncing', title='VPS space reserved',
                                             detail='The phone can send the next batch')
                    elif relay['saved'] and not value['sync']['devices']['laptop']['worker_recent']:
                        value['sync'].update(state='waiting', title='Files saved on server',
                                             detail='Waiting for the laptop worker. The server is holding verified copies')
            except (OSError, ValueError, TypeError, KeyError):
                pass
        return value


def device_key():
    """The key laptops check worker updates with. A moved server signs itself with another one."""
    path = os.environ.get('SYNCSLOP_AGENT_PUBLIC_KEY')
    return json.loads(Path(path).read_bytes()) if path else public_key()


def laptop_package(server, pairing, downloads=None):
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as bundle:
        program = io.BytesIO()
        with zipfile.ZipFile(program, 'w', zipfile.ZIP_DEFLATED) as code:
            for name in ('reporter.py', 'resource_report.py', 'device_manager.py'):
                code.writestr(name, Path(__file__).with_name(name).read_bytes())
            code.writestr('release_key.json', json.dumps(device_key()))
            for name in ('LICENSE', 'NOTICE'):
                code.writestr(name, Path(__file__).with_name(name).read_bytes())
            code.writestr('__main__.py', 'from reporter import main\nmain()\n')
        bundle.writestr('Syncslop/syncslop-reporter.pyz', program.getvalue())
        setup = {'server': server, 'upgrade': True} if pairing.get('upgrade') else {'server': server, 'code': pairing['code']}
        bundle.writestr('Syncslop/setup.json', json.dumps(setup))
        for name in ('LICENSE', 'NOTICE'):
            bundle.writestr('Syncslop/' + name, Path(__file__).with_name(name).read_bytes())
        launcher = zipfile.ZipInfo('Syncslop/Install Syncslop.desktop')
        launcher.external_attr = (0o100755 << 16)
        bundle.writestr(launcher, '[Desktop Entry]\nType=Application\nName=Install Syncslop reporter\n'
                        'Comment=Connect laptop resources to your private dashboard\nTerminal=false\n'
                        'Exec=python3 -c "import runpy,sys; from pathlib import Path; '
                        'from urllib.parse import urlsplit,unquote; source=sys.argv[1]; '
                        'path=Path(unquote(urlsplit(source).path) if source.startswith(\'file:\') else source).parent/'
                        '\'syncslop-reporter.pyz\'; sys.argv=[str(path)]; '
                        'runpy.run_path(str(path),run_name=\'__main__\')" %k\nIcon=utilities-system-monitor\n')
        native = (downloads or Path(__file__).with_name('downloads')) / 'syncslop-install-laptop'
        if native.exists():
            executable = zipfile.ZipInfo('Syncslop/Install Syncslop')
            executable.external_attr = (0o100755 << 16)
            bundle.writestr(executable, native.read_bytes(), compress_type=zipfile.ZIP_DEFLATED)
        bundle.writestr('Syncslop/Read me.txt', 'Extract this folder and open Install Syncslop.\n'
                        'If your desktop asks, allow the launcher to run. No terminal commands are needed.\n'
                        'The native launcher matches the server build architecture. A desktop entry is also included.\n' +
                        ('This upgrade keeps your existing reporter connection.\n' if pairing.get('upgrade') else
                         'The setup code expires after 10 minutes. Download a new installer if needed.\n'))
    return output.getvalue()


APP_ENTRY = b"""<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Syncslop</title><style>
:root{color-scheme:light dark;font:100% system-ui}main{max-width:32rem;margin:12vh auto;padding:1rem}
button,a{font:inherit;margin:.25rem .5rem .25rem 0}output{display:block;overflow-wrap:anywhere}
</style><main><h1>Syncslop</h1><p>Open Syncslop on your phone or computer to manage files.</p>
<a href="/download/phone.apk">Android</a>
<a href="https://github.com/eldiegoveliz/syncslop/releases/latest">Windows and Linux</a>
<p id="open-status" role="status"></p><details><summary>Pair a new device</summary><p>Choose the device you are setting up. In Syncslop there, open Devices, then Private server, and enter this address and code. Devices that already work need no new code.</p>
<button data-device="phone">Phone code</button><button data-device="laptop">Computer code</button>
<dl id="pair-code" hidden><dt>Address</dt><dd><code id="pair-address"></code></dd><dt>Code</dt><dd><code id="pair-value"></code> <button id="pair-copy">Copy code</button></dd></dl>
<output id="pair-status" role="status"></output></details></main>
<script>
async function enterApp(){
  const fragment=new URLSearchParams(location.hash.slice(1));
  if(!fragment.has('login'))return;
  history.replaceState({},'',location.pathname);
  const status=document.querySelector('#open-status');status.textContent='Opening Syncslop...';
  try{
    const response=await fetch('/api/web-login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({ticket:fragment.get('login')})});
    const result=await response.json();if(!response.ok)throw Error(result.error||'Could not open Syncslop');
    fragment.delete('login');
    const back=fragment.get('return');
    location.replace('/app/'+(back?'#return='+encodeURIComponent(back):''));
  }catch(error){status.textContent=error.message}
}
enterApp();
const pairStatus=document.querySelector('#pair-status'),pairCode=document.querySelector('#pair-code');
let pairing=0;
async function pairRequest(path,body){
  const response=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  const result=await response.json();if(!response.ok)throw Error(result.error||'Pairing failed');return result;
}
async function followPairing(code,name,run){
  let accepted=0;
  while(run===pairing){
    let progress;
    try{progress=await pairRequest('/api/pairing-status',{code});}
    catch(error){pairStatus.textContent='The server is not answering. Checking again...';}
    if(run!==pairing)return;
    if(progress?.state==='connected'){pairCode.hidden=true;pairStatus.textContent='Connected. The '+name+' is reporting to this server.';return;}
    if(progress?.state==='expired'){pairCode.hidden=true;pairStatus.textContent='This code expired or the server restarted. Request another code to try again.';return;}
    if(progress?.state==='paired'){
      accepted=accepted||Date.now();pairCode.hidden=true;
      pairStatus.textContent=Date.now()-accepted>60000?'The '+name+' accepted the code but has not reported yet. Open Syncslop there and check its network. This page keeps checking.':'The '+name+' accepted the code. Waiting for its first report...';
    }else if(progress)pairStatus.textContent='Waiting for the '+name+'. The code works once, for ten minutes.'+(progress.already_paired?' Using it replaces the current pairing of that device.':'');
    await new Promise(resolve=>setTimeout(resolve,2000));
  }
}
for(const button of document.querySelectorAll('button[data-device]')) button.onclick=async()=>{
  const run=++pairing,name=button.dataset.device==='phone'?'phone':'computer';
  button.disabled=true;pairCode.hidden=true;pairStatus.textContent='Requesting code...';
  try{
    const result=await pairRequest('/api/pairing',{device:button.dataset.device});
    document.querySelector('#pair-address').textContent=location.origin;
    document.querySelector('#pair-value').textContent=result.code;
    pairCode.hidden=false;followPairing(result.code,name,run);
  }catch(error){pairStatus.textContent=error.message}finally{button.disabled=false}
};
document.querySelector('#pair-copy').onclick=async()=>{
  const code=document.querySelector('#pair-value');
  try{await navigator.clipboard.writeText(code.textContent);pairStatus.textContent='Code copied.';}
  catch{getSelection().selectAllChildren(code);pairStatus.textContent='Select and copy the code.';}
};
</script></html>"""


def handler_for(monitor, html, host, downloads=None):
    monitor.sessions.devices = monitor.devices
    download_root = Path(downloads) if downloads is not None else Path(__file__).with_name('downloads')
    class Handler(BaseHTTPRequestHandler):
        def reply(self, status, content, kind, headers=None):
            self.send_response(status)
            self.send_header('Content-Type', kind)
            self.send_header('Content-Length', str(len(content)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('X-Frame-Options', 'DENY')
            self.send_header('Referrer-Policy', 'no-referrer')
            for key, value in (headers or {}).items():
                self.send_header(key, value)
            self.send_header('Content-Security-Policy',
                             "default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'unsafe-inline'; "
                             "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")
            self.end_headers()
            self.wfile.write(content)

        def do_GET(self):
            if self.headers.get('Host') != host:
                self.reply(421, b'Unexpected host', 'text/plain; charset=utf-8')
                return
            url = urlsplit(self.path)
            if url.path in ('/api/status', '/api/deletions'):
                try:
                    monitor.sessions.require(self.headers.get('Cookie'), self.client_address[0])
                except SessionError:
                    self.reply(401, b'{"error":"Sign in through Syncslop"}', 'application/json')
                    return
            if url.path == '/api/health':
                self.reply(200, b'{"ok":true}', 'application/json')
            elif url.path == '/':
                self.reply(200, APP_ENTRY, 'text/html; charset=utf-8')
            elif url.path == '/app/':
                try:
                    monitor.sessions.require(self.headers.get('Cookie'), self.client_address[0])
                except SessionError:
                    self.reply(200, APP_ENTRY, 'text/html; charset=utf-8')
                else:
                    self.reply(200, html, 'text/html; charset=utf-8')
            elif url.path == '/management.js':
                self.reply(200, Path(__file__).with_name('management_ui.js').read_bytes(), 'text/javascript; charset=utf-8')
            elif url.path == '/api/status':
                self.reply(200, json.dumps(monitor.read()).encode(), 'application/json')
            elif url.path == '/api/session':
                try:
                    result = monitor.sessions.require(self.headers.get('Cookie'), self.client_address[0])
                except SessionError:
                    result = {'authenticated': False}
                self.reply(200, json.dumps(result).encode(), 'application/json')
            elif url.path == '/api/deletions':
                try:
                    collection = parse_qs(url.query)['collection'][0]
                    value = pending_deletions(monitor.work, collection)
                    self.reply(200, json.dumps(value).encode(), 'application/json')
                except (OSError, ValueError, KeyError):
                    self.reply(404, b'No pending plan for this collection', 'text/plain; charset=utf-8')
            elif url.path == '/download/phone.apk':
                path = download_root / 'syncslop-reporter.apk'
                if path.exists():
                    self.reply(200, path.read_bytes(), 'application/vnd.android.package-archive')
                else:
                    self.reply(404, b'Phone build is not available yet', 'text/plain')
            elif url.path == '/api/app-update':
                path = download_root / 'syncslop-reporter.json'
                if path.exists():
                    self.reply(200, path.read_bytes(), 'application/json')
                else:
                    self.reply(404, b'App update metadata is not available yet', 'text/plain')
            elif url.path in ('/api/agent-update', '/download/agent.zip'):
                path = download_root / ('syncslop-agent.json' if url.path == '/api/agent-update' else 'syncslop-agent.zip')
                if path.exists():
                    self.reply(200, path.read_bytes(), 'application/json' if path.suffix == '.json' else 'application/zip')
                else:
                    self.reply(404, b'Sync release is not available yet', 'text/plain')
            elif url.path == '/download/laptop-upgrade.zip':
                if self.client_address[0] not in (*monitor.devices.addresses.values(), monitor.management_address, '127.0.0.1'):
                    self.reply(403, b'Open the private dashboard from your connected device', 'text/plain')
                else:
                    self.reply(200, laptop_package('http://' + host, {'upgrade': True}, download_root), 'application/zip')
            elif url.path == '/download/laptop.zip':
                try:
                    code = parse_qs(url.query)['code'][0]
                    with monitor.devices.lock:
                        pairing = monitor.devices.pending.get(code)
                        if not pairing or pairing['device'] != 'laptop' or pairing['expires_at'] < time.time():
                            raise ReportError('Download a fresh installer from the dashboard')
                        if self.client_address[0] not in (*monitor.devices.addresses.values(), monitor.management_address, '127.0.0.1'):
                            raise ReportError('Device is not allowed')
                        self.reply(200, laptop_package('http://' + host, {**pairing, 'code': code}, download_root), 'application/zip')
                except (ReportError, KeyError):
                    self.reply(404, b'Setup expired. Download a fresh installer.', 'text/plain')
            else:
                self.reply(404, b'Not found', 'text/plain; charset=utf-8')

        def do_POST(self):
            if self.headers.get('Host') != host:
                self.reply(421, b'Unexpected host', 'text/plain')
                return
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 65536 or self.headers.get('Content-Type') != 'application/json':
                    raise ReportError('Use a small JSON request')
                self.connection.settimeout(5)
                value = json.loads(self.rfile.read(length))
                if not isinstance(value, dict):
                    raise ReportError('Invalid request')
                origin = self.headers.get('Origin')
                if origin is not None and origin != 'http://' + host:
                    raise ReportError('Unexpected website origin')
                path = urlsplit(self.path).path
                reply_headers = {}
                if path in ('/api/pairing', '/api/pairing-status'):
                    if origin != 'http://' + host or self.client_address[0] not in (
                        *monitor.devices.addresses.values(), monitor.management_address, '127.0.0.1'):
                        raise ReportError('Open setup from your private dashboard')
                    if path.endswith('-status'):
                        if set(value) != {'code'} or not isinstance(value['code'], str):
                            raise ReportError('Invalid pairing request')
                        result = monitor.devices.progress(value['code'])
                    else:
                        if set(value) != {'device'}:
                            raise ReportError('Invalid pairing request')
                        result = monitor.devices.issue(value['device'])
                elif path == '/api/enroll':
                    if set(value) != {'code'} or not isinstance(value['code'], str):
                        raise ReportError('Invalid setup code')
                    result = monitor.devices.redeem(value['code'], self.client_address[0])
                elif path == '/api/sync-status':
                    auth = self.headers.get('Authorization', '')
                    if not auth.startswith('Bearer '):
                        raise ReportError('Device credential required')
                    device = monitor.devices.authenticate(auth[7:], self.client_address[0])
                    if value:
                        raise ReportError('Sync status request must be empty')
                    with monitor.lock:
                        monitor.sync_clients[device] = int(time.time())
                    snapshot = monitor.read()
                    result = snapshot['sync']
                    if result['state'] != 'unknown':
                        try:
                            result = {**result, 'deliveries': recent_deliveries(monitor.queue)}
                        except (OSError, ValueError, sqlite3.Error):
                            pass
                    if device == 'phone' and result['state'] != 'unknown':
                        try:
                            paused = {c['name'] for c in result['collections'] if c['state'] == 'paused'}
                            result = {**result, 'issues': read_issues(
                                monitor.work, monitor.queue / 'state/phone-relay', paused=paused)}
                        except (OSError, ValueError, sqlite3.Error):
                            pass  # The summary remains usable during a diagnostics read failure.
                elif path == '/api/clipboard':
                    auth = self.headers.get('Authorization', '')
                    if not auth.startswith('Bearer '):
                        raise ReportError('Device credential required')
                    device = monitor.devices.authenticate(auth[7:], self.client_address[0])
                    result = monitor.clipboard.exchange(device, value)
                elif path in ('/api/device/deletions/list', '/api/device/deletions/review', '/api/device/deletions/approve'):
                    auth = self.headers.get('Authorization', '')
                    if not auth.startswith('Bearer '):
                        raise SessionError('Device credential required')
                    try:
                        monitor.devices.authenticate(auth[7:], self.client_address[0])
                    except ReportError as error:
                        raise SessionError(str(error)) from error
                    if path.endswith('/list'):
                        if value:
                            raise ManagementError('Deletion list request must be empty')
                        result = deletion_collections(monitor.work)
                    elif path.endswith('/review'):
                        result = review_device_deletions(monitor.work, value)
                    else:
                        result = approve_deletion_plan(monitor, value)
                elif path in ('/api/device/conflicts/list', '/api/device/conflicts/compare',
                              '/api/device/conflicts/resolve'):
                    auth = self.headers.get('Authorization', '')
                    if not auth.startswith('Bearer '):
                        raise SessionError('Device credential required')
                    try:
                        monitor.devices.authenticate(auth[7:], self.client_address[0])
                    except ReportError as error:
                        raise SessionError(str(error)) from error
                    result = device_conflicts(monitor, path.rsplit('/', 1)[1], value)
                elif path == '/api/report':
                    auth = self.headers.get('Authorization', '')
                    if not auth.startswith('Bearer ') or not 20 <= len(auth[7:]) <= 100:
                        raise ReportError('Device credential required')
                    monitor.devices.accept(auth[7:], self.client_address[0], value)
                    result = {'accepted': True}
                elif path in ('/api/web-ticket', '/api/management/report'):
                    auth = self.headers.get('Authorization', '')
                    if not auth.startswith('Bearer '):
                        raise ReportError('Device credential required')
                    device = monitor.devices.authenticate(auth[7:], self.client_address[0])
                    if path == '/api/web-ticket':
                        if value:
                            raise SessionError('Invalid dashboard link request')
                        result = monitor.sessions.ticket(auth[7:], self.client_address[0])
                    else:
                        result = monitor.management.accept(device, value)
                elif path == '/api/web-login':
                    if origin != 'http://' + host or set(value) != {'ticket'}:
                        raise SessionError('Open your private dashboard from Syncslop')
                    session, result = monitor.sessions.redeem(value['ticket'], self.client_address[0])
                    reply_headers['Set-Cookie'] = 'syncslop_session=' + session + '; Path=/; HttpOnly; SameSite=Strict; Max-Age=1800'
                elif path in ('/api/manage', '/api/approve', '/api/logout', '/api/settings', '/api/settings/retry', '/api/settings/cancel', '/api/initial-sync'):
                    if origin != 'http://' + host:
                        raise SessionError('Open your private dashboard to make changes')
                    owner = monitor.sessions.require(self.headers.get('Cookie'), self.client_address[0], self.headers.get('X-Syncslop-CSRF'), True)
                    if path == '/api/initial-sync':
                        result = monitor.settings.first_sync(value, owner['device'])
                    elif path == '/api/logout':
                        if value:
                            raise SessionError('Invalid logout request')
                        monitor.sessions.logout(self.headers.get('Cookie'), self.client_address[0], self.headers.get('X-Syncslop-CSRF'))
                        reply_headers['Set-Cookie'] = 'syncslop_session=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0'
                        result = {'authenticated': False}
                    elif path == '/api/settings':
                        if set(value) != {'device', 'args'}:
                            raise ManagementError('Invalid folder change')
                        result = monitor.settings.request(value['device'], value['args'], owner['device'])
                    elif path in ('/api/settings/retry', '/api/settings/cancel'):
                        if set(value) != {'id'}:
                            raise ManagementError('Invalid folder retry')
                        result = (monitor.settings.cancel if path.endswith('/cancel') else monitor.settings.retry)(value['id'])
                    elif path == '/api/manage':
                        if set(value) != {'device', 'action', 'args'}:
                            raise ManagementError('Invalid management request')
                        if value['action'] == 'settings':
                            raise ManagementError('Use the folder settings review to apply changes safely')
                        if monitor.settings.active():
                            raise ManagementError('Wait for the folder change to finish')
                        result = monitor.management.enqueue(value['device'], value['action'], value['args'], owner['device'])
                    else:
                        result = approve_deletion_plan(monitor, value)
                else:
                    self.reply(404, b'Not found', 'text/plain')
                    return
                self.reply(200, json.dumps(result).encode(), 'application/json', reply_headers)
            except SessionError as error:
                self.reply(401, json.dumps({'error': str(error)}).encode(), 'application/json')
            except (AutomationError, CloudError) as error:
                self.reply(409, json.dumps({'error': str(error)}).encode(), 'application/json')
            except (OSError, ValueError, TypeError, KeyError) as error:
                self.reply(400, json.dumps({'error': str(error)}).encode(), 'application/json')

        def log_message(self, *_args):
            pass
    return Handler


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--listen', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8787)
    parser.add_argument('--interval', type=int, default=10)
    parser.add_argument('--queue', type=Path, required=True)
    parser.add_argument('--work', type=Path, required=True)
    parser.add_argument('--state', type=Path, required=True)
    parser.add_argument('--devices', type=Path, required=True, help='JSON map of laptop and phone to their private IP addresses')
    parser.add_argument('--artifacts', type=Path, default=Path(__file__).with_name('dist'))
    parser.add_argument('--service-scope', choices=('user', 'system'), default='user')
    parser.add_argument('--local-update-socket', type=Path)
    args = parser.parse_args()
    if args.listen in ('0.0.0.0', '::') or args.interval < 10:
        parser.error('use a specific private address and a sampling interval of at least 10 seconds')
    try:
        addresses = json.loads(args.devices.read_bytes())
        if not isinstance(addresses, dict) or set(addresses) != {'laptop', 'phone'}:
            raise ValueError('devices must map laptop and phone to private IP addresses')
        for address in (args.listen, *addresses.values()):
            parsed = ipaddress.ip_address(address)
            if parsed.is_unspecified or parsed.is_multicast:
                raise ValueError('use specific unicast addresses')
        if len(set(addresses.values())) != 2:
            raise ValueError('devices must have separate private IP addresses')
    except (OSError, ValueError, TypeError) as error:
        parser.error(str(error))
    monitor = Monitor(args.queue, args.work, args.interval, args.state, addresses, args.service_scope)
    monitor.management_address = args.listen
    monitor.settings.start()
    monitor.refresh()
    html = Path(__file__).with_name('monitor.html').read_bytes()
    server = ThreadingHTTPServer((args.listen, args.port), handler_for(
        monitor, html, f'{args.listen}:{args.port}', args.artifacts))
    local_updates = LocalUpdates(monitor, args.local_update_socket) if args.local_update_socket else None
    threading.Thread(target=monitor.run, daemon=True).start()
    print(f'Syncslop status: http://{args.listen}:{args.port}', flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        monitor.stopped.set()
        if local_updates:
            local_updates.close()
        server.server_close()


if __name__ == '__main__':
    main()
