"""Device enrollment and latest-value telemetry, separate from the sync queue."""
import hashlib
import hmac
import json
import math
import os
from pathlib import Path
import secrets
import threading
import time

METRICS = {'cpu_percent', 'logical_cpus', 'memory_total_bytes', 'memory_used_bytes',
           'swap_used_bytes', 'disk_total_bytes', 'disk_free_bytes', 'battery_percent'}


class ReportError(ValueError):
    pass


def number(value, limit, nullable=True):
    if value is None and nullable:
        return
    if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= limit:
        raise ReportError('Invalid numeric measurement')


def validate_report(value, platform):
    fields = {'version', 'platform', 'sampled_at', 'scope', 'resources', 'processes', 'unavailable'}
    if not isinstance(value, dict) or not fields <= set(value) or set(value) - fields - {'client'} or value['version'] != 1:
        raise ReportError('Invalid report structure')
    if value['platform'] != platform or value['scope'] not in (
        'readable-processes', 'termux-processes', 'app-only', 'app-and-termux'):
        raise ReportError('Invalid measurement scope')
    number(value['sampled_at'], time.time() + 300, False)
    if value['sampled_at'] < time.time() - 300:
        raise ReportError('Measurement is too old')
    resources = value['resources']
    if not isinstance(resources, dict) or set(resources) != METRICS:
        raise ReportError('Invalid resources')
    for key, item in resources.items():
        number(item, 100 if key.endswith('percent') else 1024 if key == 'logical_cpus' else 2**60)
    if type(resources['logical_cpus']) is not int or resources['logical_cpus'] < 1:
        raise ReportError('Invalid CPU count')
    for used, total in (('memory_used_bytes', 'memory_total_bytes'), ('disk_free_bytes', 'disk_total_bytes')):
        if resources[used] is not None and resources[total] is not None and resources[used] > resources[total]:
            raise ReportError('Measurement exceeds total')
    if not isinstance(value['processes'], list) or len(value['processes']) > 32:
        raise ReportError('Too many processes')
    pids = set()
    for process in value['processes']:
        if not isinstance(process, dict) or set(process) != {'pid', 'name', 'cpu_percent_one_core', 'rss_bytes', 'role', 'sampled_at'}:
            raise ReportError('Invalid process')
        number(process['pid'], 2**31, False)
        if type(process['pid']) is not int or process['pid'] < 1 or process['pid'] in pids:
            raise ReportError('Invalid process ID')
        pids.add(process['pid'])
        if not isinstance(process['name'], str) or not 1 <= len(process['name']) <= 64:
            raise ReportError('Invalid process name')
        if process['role'] not in ('process', 'sync-worker', 'reporter'):
            raise ReportError('Invalid process role')
        number(process['cpu_percent_one_core'], 102400)
        number(process['rss_bytes'], 2**60)
        number(process['sampled_at'], value['sampled_at'] + 300, False)
    if not isinstance(value['unavailable'], list) or len(value['unavailable']) > 16 or any(
        not isinstance(item, str) or len(item) > 100 for item in value['unavailable']):
        raise ReportError('Invalid capability details')
    if 'client' in value:
        client = value['client']
        required_client = {'app_version_code', 'app_version_name', 'termux_status', 'update_status', 'auto_updates'}
        if (platform != 'android' or not isinstance(client, dict) or not required_client <= set(client)
                or set(client) - required_client - {'peer_status'}):
            raise ReportError('Invalid app diagnostics')
        if type(client['app_version_code']) is not int or not 1 <= client['app_version_code'] < 2**31:
            raise ReportError('Invalid app version')
        if type(client['auto_updates']) is not bool:
            raise ReportError('Invalid app update setting')
        for key, maximum in (('app_version_name', 32), ('termux_status', 240), ('update_status', 240)):
            if not isinstance(client[key], str) or not 1 <= len(client[key]) <= maximum:
                raise ReportError('Invalid app diagnostic text')
        if 'peer_status' in client and (not isinstance(client['peer_status'], str)
                or not 1 <= len(client['peer_status']) <= 240):
            raise ReportError('Invalid standalone app diagnostic text')
    return value


class DeviceReports:
    def __init__(self, root, addresses=None):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.root, 0o700)
        self.addresses = dict(addresses or {})
        self.lock = threading.RLock()
        self.pending = {}
        self.redeemed = {}
        path = self.root / 'credentials.json'
        self.credentials = json.loads(path.read_bytes()) if path.exists() else {}
        path = self.root / 'reports.json'
        self.reports = json.loads(path.read_bytes()) if path.exists() else {}

    def save(self, name, value):
        staged = self.root / (name + '.tmp')
        with open(staged, 'w', encoding='utf-8') as file:
            os.chmod(staged, 0o600)
            json.dump(value, file, allow_nan=False)
            file.flush()
            os.fsync(file.fileno())
        os.replace(staged, self.root / name)

    def issue(self, device):
        if device not in self.addresses:
            raise ReportError('Unknown device')
        with self.lock:
            now = time.time()
            self.pending = {k: v for k, v in self.pending.items() if v['expires_at'] > now}
            # One outstanding setup per device; existing credentials remain valid until redemption.
            self.pending = {k: v for k, v in self.pending.items() if v['device'] != device}
            code = secrets.token_urlsafe(24)
            self.pending[code] = {'device': device, 'expires_at': now + 600}
            return {'device': device, 'code': code, 'expires_at': now + 600}

    def redeem(self, code, address):
        with self.lock:
            pairing = self.pending.get(code)
            if not pairing or pairing['expires_at'] < time.time():
                raise ReportError('Setup expired. Get a new setup from the dashboard.')
            device = pairing['device']
            if address != self.addresses[device]:
                raise ReportError('Connect this device through its configured private network connection.')
            token = secrets.token_urlsafe(32)
            credentials = dict(self.credentials)
            credentials[device] = hashlib.sha256(token.encode()).hexdigest()
            self.save('credentials.json', credentials)
            self.credentials = credentials
            del self.pending[code]
            self.redeemed = {k: v for k, v in self.redeemed.items() if v['at'] > time.time() - 3600}
            self.redeemed[code] = {'device': device, 'at': time.time()}
            return {'device': device, 'token': token}

    def progress(self, code):
        """Tell whoever holds this code whether its device really connected."""
        with self.lock:
            waiting = self.pending.get(code)
            if waiting and waiting['expires_at'] > time.time():
                return {'state': 'waiting', 'already_paired': waiting['device'] in self.credentials}
            used = self.redeemed.get(code)
            if not used:
                return {'state': 'expired'}
            report = self.reports.get(used['device'], {}).get('received_at', 0)
            return {'state': 'connected' if report >= used['at'] else 'paired'}

    def authenticate(self, token, address):
        if not isinstance(token, str) or not 20 <= len(token) <= 100:
            raise ReportError('Device credential required')
        fingerprint = hashlib.sha256(token.encode()).hexdigest()
        with self.lock:
            device = next((device for device, saved in self.credentials.items()
                           if hmac.compare_digest(saved, fingerprint)), None)
            if not device or address != self.addresses[device]:
                raise ReportError('Device credential not accepted')
            return device

    def accept(self, token, address, value):
        with self.lock:
            device = self.authenticate(token, address)
            value = validate_report(value, 'android' if device == 'phone' else 'linux')
            previous = self.reports.get(device)
            now = time.time()
            if previous and now - previous['received_at'] < 5:
                raise ReportError('Report again after five seconds')
            if previous and value['sampled_at'] < previous['report']['sampled_at']:
                raise ReportError('Out-of-order measurement')
            reports = dict(self.reports)
            reports[device] = {'received_at': now, 'report': value}
            self.save('reports.json', reports)
            self.reports = reports

    def read(self):
        with self.lock:
            now = time.time()
            return {device: {'paired': device in self.credentials,
                             'received_at': self.reports.get(device, {}).get('received_at'),
                             'stale': now - self.reports.get(device, {}).get('received_at', 0) > 180,
                             'report': self.reports.get(device, {}).get('report')}
                    for device in self.addresses}
