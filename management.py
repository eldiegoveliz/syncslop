"""Durable, bounded management operations delivered to independent companions."""
import json
import os
from pathlib import Path
import re
import threading
import time
import uuid


class ManagementError(ValueError):
    pass


def text(value, maximum=1024):
    if not isinstance(value, str) or not 1 <= len(value) <= maximum or '\0' in value:
        raise ManagementError('Invalid management text')
    return value


def validate_settings(value):
    if not isinstance(value, dict) or not 1 <= len(value) <= 16:
        raise ManagementError('Choose at least one synced folder')
    for name, item in value.items():
        if not isinstance(name, str) or not re.fullmatch('[a-zA-Z0-9_-]{1,64}', name):
            raise ManagementError('Invalid collection')
        if not isinstance(item, dict) or set(item) != {'root', 'exclude'}:
            raise ManagementError('Invalid folder settings')
        if not Path(text(item['root'])).is_absolute():
            raise ManagementError('Use an absolute folder path on that device')
        rules = item['exclude']
        if not isinstance(rules, list) or len(rules) > 128:
            raise ManagementError('Too many exclusion rules')
        for rule in rules:
            text(rule)
            if rule.startswith('/') or any(part in ('.', '..') for part in rule.split('/')):
                raise ManagementError('Exclusion rules must stay inside the synced folder')
    return value


def validate_status(value):
    if not isinstance(value, dict) or set(value) != {'version', 'sampled_at', 'available', 'running',
            'agent_version', 'config_sha256', 'collections', 'last_result', 'error'} or value['version'] != 1:
        raise ManagementError('Invalid management report')
    if type(value['available']) is not bool or type(value['running']) is not bool:
        raise ManagementError('Invalid manager state')
    if type(value['sampled_at']) is not int or not time.time() - 300 <= value['sampled_at'] <= time.time() + 60:
        raise ManagementError('Manager measurement is stale')
    version = value['agent_version']
    if version is not None and (type(version) is not int or not 1 <= version <= 100000):
        raise ManagementError('Invalid sync agent version')
    digest = value['config_sha256']
    if digest is not None and (not isinstance(digest, str) or not re.fullmatch('[0-9a-f]{64}', digest)):
        raise ManagementError('Invalid settings version')
    if not isinstance(value['error'], str) or len(value['error']) > 240:
        raise ManagementError('Invalid manager diagnostic')
    collections = value['collections']
    if not isinstance(collections, dict) or len(collections) > 16:
        raise ManagementError('Invalid managed folders')
    for name, folder in collections.items():
        if not isinstance(folder, dict) or set(folder) != {'root', 'exclude', 'mode', 'trash', 'disk_free_bytes', 'disk_total_bytes'}:
            raise ManagementError('Invalid folder state')
        validate_settings({name: {key: folder[key] for key in ('root', 'exclude')}})
        if folder['mode'] not in ('direct', 'read-only', 'read-write', 'test'):
            raise ManagementError('Invalid collection mode')
        for key in ('disk_free_bytes', 'disk_total_bytes'):
            if type(folder[key]) is not int or not 0 <= folder[key] <= 2**60:
                raise ManagementError('Invalid folder storage measurement')
        trash = folder['trash']
        if trash is not None:
            if not isinstance(trash, dict) or set(trash) != {'root', 'retention_days', 'entries', 'recovery'}:
                raise ManagementError('Invalid trash state')
            if not Path(text(trash['root'])).is_absolute() or trash['retention_days'] != 30 or trash['recovery'] != 'peer-relay':
                raise ManagementError('Invalid trash retention')
            if type(trash['entries']) is not int or not 0 <= trash['entries'] <= 2**31:
                raise ManagementError('Invalid trash entry count')
    result = value['last_result']
    if result is not None:
        if not isinstance(result, dict) or set(result) != {'id', 'ok', 'error'} or type(result['ok']) is not bool:
            raise ManagementError('Invalid command receipt')
        if not isinstance(result['id'], str) or not re.fullmatch('[0-9a-f]{32}', result['id']):
            raise ManagementError('Invalid command identity')
        if not isinstance(result['error'], str) or len(result['error']) > 240:
            raise ManagementError('Invalid command diagnostic')
    return value


class Management:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.lock = threading.RLock()
        self.commands = self.load('commands.json', [])
        self.devices = self.load('management.json', {})

    def load(self, name, fallback):
        path = self.root / name
        return json.loads(path.read_bytes()) if path.exists() else fallback

    def save(self, name, value):
        path = self.root / name
        temporary = path.with_suffix('.tmp')
        with open(temporary, 'w') as output:
            os.chmod(temporary, 0o600)
            json.dump(value, output)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)

    def enqueue(self, device, action, args, actor):
        if device not in ('laptop', 'phone') or action not in ('start', 'stop', 'restart', 'update', 'settings'):
            raise ManagementError('Choose a supported device operation')
        if not isinstance(args, dict):
            raise ManagementError('Invalid operation settings')
        if action == 'settings':
            if set(args) != {'expected_config', 'collections'} or not re.fullmatch('[0-9a-f]{64}', str(args['expected_config'])):
                raise ManagementError('Refresh folder settings before saving')
            validate_settings(args['collections'])
        elif args:
            raise ManagementError('This operation does not accept extra commands')
        with self.lock:
            self.expire()
            if any(command['device'] == device and command['status'] == 'pending' for command in self.commands):
                raise ManagementError('Wait for this device to finish its current operation')
            report = self.devices.get(device, {})
            if report.get('received_at', 0) < time.time() - 180 or not report.get('report', {}).get('available'):
                raise ManagementError('Wait for a fresh management connection from this device')
            if action == 'settings' and report['report']['config_sha256'] != args['expected_config']:
                raise ManagementError('Folder settings changed. Refresh and review them again.')
            command = {'id': uuid.uuid4().hex, 'device': device, 'action': action,
                       'args': args, 'requested_at': time.time(), 'expires_at': int(time.time()) + 7200,
                       'status': 'pending', 'actor': actor, 'error': ''}
            self.commands.append(command)
            self.commands = self.commands[-100:]
            self.save('commands.json', self.commands)
            return dict(command)

    def expire(self):
        changed = False
        for command in self.commands:
            if command['status'] == 'pending' and command['expires_at'] <= time.time():
                command['status'] = 'expired'
                changed = True
        if changed:
            self.save('commands.json', self.commands)

    def accept(self, device, value):
        if device not in ('laptop', 'phone'):
            raise ManagementError('Unknown device')
        validate_status(value)
        with self.lock:
            self.devices[device] = {'received_at': time.time(), 'report': value}
            self.save('management.json', self.devices)
            result = value['last_result']
            if result:
                for command in self.commands:
                    if command['id'] == result['id'] and command['device'] == device and command['status'] in ('pending', 'expired'):
                        command.update(status='completed' if result['ok'] else 'failed', error=result['error'])
                        self.save('commands.json', self.commands)
                        break
            self.expire()
            pending = next((command for command in self.commands if command['device'] == device and command['status'] == 'pending'), None)
            return {'command': {key: pending[key] for key in ('id', 'action', 'args', 'requested_at', 'expires_at')} if pending else None}

    def read(self):
        with self.lock:
            self.expire()
            return {'devices': {device: {**value, 'stale': value['received_at'] < time.time() - 180}
                                for device, value in self.devices.items()},
                    'commands': [{key: command[key] for key in ('id', 'device', 'action', 'status', 'error', 'requested_at')}
                                 for command in self.commands[-12:]]}
