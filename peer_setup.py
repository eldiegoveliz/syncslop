"""Typed setup actions: private pairing, network choices, and safe folder rules."""
from __future__ import annotations

import base64
import copy
import hashlib
import hmac
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import socket
import time
import urllib.parse

def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':')).encode()


def encode_code(value):
    return 'syncslop1:' + base64.urlsafe_b64encode(encoded(value)).decode().rstrip('=')


def decode_code(code):
    if not isinstance(code, str) or not code.startswith('syncslop1:') or len(code) > 16000:
        raise ValueError('This is not a Syncslop pairing code')
    text = code.split(':', 1)[1]
    value = json.loads(base64.b64decode(text + '=' * (-len(text) % 4), altchars=b'-_', validate=True))
    if not isinstance(value, dict) or value.get('version') != 1:
        raise ValueError('Unsupported pairing code')
    if not re.fullmatch(r'[a-f0-9]{32}', value.get('ticket', '')):
        raise ValueError('Invalid pairing ticket')
    expires = value.get('expires')
    if type(expires) is not int or not time.time() < expires <= time.time() + 901:
        raise ValueError('This pairing code expired; create another')
    return value


def _endpoint(value, *, allow_loopback=False):
    from peer_transport import _overlay_address
    url = value.get('url', '')
    parsed = urllib.parse.urlsplit(url)
    if (parsed.scheme not in ('http', 'https') or not parsed.hostname or not parsed.port
            or parsed.username or parsed.password or parsed.path not in ('', '/')
            or parsed.query or parsed.fragment):
        raise ValueError('Invalid device connection address')
    try:
        local = ipaddress.ip_address(parsed.hostname).is_loopback
    except ValueError:
        local = parsed.hostname == 'localhost'
    if local and not allow_loopback:
        raise ValueError('Choose a device network before creating a pairing code')
    if parsed.scheme == 'http' and not (allow_loopback and local or value.get('transport') == 'vpn' and _overlay_address(parsed.hostname)):
        raise ValueError('LAN pairing needs the certificate in a HTTPS pairing code')
    if parsed.scheme == 'https' and not re.fullmatch(r'[a-f0-9]{64}', value.get('tls_fingerprint', '')):
        raise ValueError('HTTPS pairing code has no valid certificate identity')
    return {k: value[k] for k in ('url', 'transport', 'tls_fingerprint') if k in value}


class SetupController:
    def __init__(self, app):
        from peer_platform import SecureRoot, make_private_directory
        self.app, self.config = app, copy.deepcopy(app.config)
        self.private = app.private
        self.secrets = make_private_directory(self.config.get('secrets_dir', self.private / 'secrets'))
        self.secure = SecureRoot(self.secrets)
        self.pending = SecureRoot(make_private_directory(self.private / 'pairing'))

    def save(self):
        from peer_platform import durable_write_json
        durable_write_json(self.app.config_file, self.config)

    def advertised(self):
        endpoint = {'url': self.app.peer.url}
        if self.config.get('network_mode') == 'vpn':
            endpoint['transport'] = 'vpn'
        if self.config.get('server_tls'):
            from peer_tls import fingerprint
            endpoint['tls_fingerprint'] = fingerprint(self.config['server_tls']['cert_file'])
        return _endpoint(endpoint, allow_loopback=self.config.get('allow_loopback_pairing', False))

    def _peer(self, value, key):
        from peer_store import identifier
        peer_id = identifier(value['device_id'], 'device identity')
        if peer_id == self.app.engine.device_id:
            raise ValueError('This pairing code belongs to this device')
        endpoint = _endpoint(value, allow_loopback=self.config.get('allow_loopback_pairing', False))
        shared = value.get('collections')
        if not isinstance(shared, list) or len(shared) > 64:
            raise ValueError('Invalid paired folder identities')
        for collection in shared:
            identifier(collection, 'paired folder identity')
        if len(set(shared)) != len(shared):
            raise ValueError('Duplicate paired folder identity')
        # Pairing establishes device identity. Ordinary sync still negotiates
        # common folders; a vault needs no common folder and separately opts
        # into deposits from this source in its receiving settings.
        peers = self.config.setdefault('peers', [])
        existing = next((p for p in peers if p['id'] == peer_id), None)
        name = value.get('device_name', 'Device ' + peer_id[:6])
        if not isinstance(name, str) or not 1 <= len(name) <= 64:
            raise ValueError('Invalid device name')
        if existing:
            existing_key = Path(existing['key_file']).read_bytes()
            if not hmac.compare_digest(existing_key, key):
                raise ValueError('This device is already paired; remove the old pairing explicitly first')
            existing.update({**endpoint, 'name': name})
        else:
            key_file = self.secure.atomic_write('peer-' + peer_id + '.key', key)
            if __import__('os').name != 'nt':
                key_file.chmod(0o600)
            peers.append({'id': peer_id, 'name': name, 'key_file': str(key_file), **endpoint})

    def create_pairing(self):
        ticket = secrets.token_hex(16)
        key = secrets.token_bytes(32)
        value = {'version': 1, 'kind': 'invite', 'ticket': ticket,
            'expires': int(time.time()) + 600, 'device_id': self.app.engine.device_id,
            'device_name': str(self.app.config.get('device_name') or socket.gethostname())[:64],
            'collections': [v['id'] for v in self.config['collections']],
            **self.advertised(), 'key': key.hex()}
        self.pending.atomic_write(ticket + '.json', encoded({'invite': value, 'used': False}))
        return {'code': encode_code(value), 'expires': value['expires'], 'next': 'Paste this code on the other device, then paste its reply here'}

    def import_pairing(self, code):
        invite = decode_code(code)
        if invite.get('kind') != 'invite' or not re.fullmatch(r'[a-f0-9]{64}', invite.get('key', '')):
            raise ValueError('Paste an invitation code from the other device')
        marker = self.pending.path('received-' + invite['ticket'] + '.json')
        if marker.exists():
            previous = json.loads(marker.read_text())
            if previous['invite_digest'] != hashlib.sha256(encoded(invite)).hexdigest():
                raise ValueError('This invitation ticket has conflicting contents')
            return {'reply': previous['reply'], '_reload': True}
        key = bytes.fromhex(invite['key'])
        self._peer(invite, key)
        reply = {'version': 1, 'kind': 'reply', 'ticket': invite['ticket'], 'expires': invite['expires'],
            'invited_by': invite['device_id'], 'device_id': self.app.engine.device_id,
            'device_name': str(self.app.config.get('device_name') or socket.gethostname())[:64],
            'collections': [v['id'] for v in self.config['collections']], **self.advertised()}
        reply['proof'] = hmac.new(key, encoded(reply), hashlib.sha256).hexdigest()
        code = encode_code(reply)
        # Config is committed before the reusable reply is acknowledged locally.
        self.save()
        self.pending.atomic_write(marker.name, encoded({'invite_digest': hashlib.sha256(encoded(invite)).hexdigest(), 'reply': code}))
        return {'reply': code, '_reload': True}

    def confirm_pairing(self, code):
        reply = decode_code(code)
        if reply.get('kind') != 'reply' or reply.get('invited_by') != self.app.engine.device_id:
            raise ValueError('Paste the reply to this device invitation')
        path = self.pending.path(reply['ticket'] + '.json')
        value = json.loads(path.read_text())
        key = bytes.fromhex(value['invite']['key'])
        proof = reply.pop('proof', '')
        if not hmac.compare_digest(proof, hmac.new(key, encoded(reply), hashlib.sha256).hexdigest()):
            raise ValueError('Pairing reply did not match this invitation')
        if value.get('used'):
            if value.get('peer_id') != reply['device_id']:
                raise ValueError('This invitation was already used by another device')
            return {'paired': reply['device_id']}
        self._peer(reply, key)
        self.save()
        value.update({'used': True, 'peer_id': reply['device_id']})
        self.pending.atomic_write(path.name, encoded(value))
        return {'paired': reply['device_id'], '_reload': True}

    def network(self, action, args, *, auth_key_file=None):
        from network_setup import NetworkConfig
        from peer_network import invoke_network, plan_with_consent
        allowed = {'choice', 'server_url', 'allow_install', 'allow_login', 'allow_host',
            'replace_existing_login', 'https_mode', 'public_ip', 'public_ports_confirmed', 'proxy_confirmed'}
        options = {k: v for k, v in args.items() if k in allowed}
        choice = options.get('choice', 'existing')
        if choice == 'manual':
            self.config['network'] = {'choice': 'manual'}
            self.save()
            return {'phase': 'waiting_network', '_reload': True, 'actions': [{'kind': 'manual_setup',
                'message': 'Set up your VPN or local network, then choose Use current network to connect it'}]}
        if choice == 'existing' and args.get('local_network'):
            host = args.get('device_address')
            if not host:
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route:
                    route.connect(('192.0.2.1', 9))
                    host = route.getsockname()[0]
            address = ipaddress.ip_address(host)
            if address.is_loopback or address.is_unspecified or address.is_multicast:
                raise ValueError('Choose this device Wi-Fi or Ethernet address')
            # Prove that this device owns the address; do not accept an arbitrary
            # remote endpoint as a local bind address.
            family = socket.AF_INET6 if address.version == 6 else socket.AF_INET
            with socket.socket(family, socket.SOCK_STREAM) as check:
                check.bind((str(address), 0))
            plan = {'version': 1, 'steps': [{'description': 'Enable encrypted direct connections on this device local network'}],
                    'blockers': [], 'actions': [], 'device_address': str(address)}
            if action == 'network.plan':
                return plan
            from peer_tls import ensure_tls
            tls = ensure_tls(self.secrets, self.config['device_id'], [str(address)])
            self.config.update({'peer_host': str(address), 'network_mode': 'lan',
                'server_tls': {k: tls[k] for k in ('cert_file', 'key_file')},
                'network': {'choice': 'existing', 'local_network': True}})
            self.save()
            return {'phase': 'ready', 'status': {'device_addresses': [str(address)]}, '_reload': True}
        cfg = NetworkConfig(state_dir=self.private / 'network', auth_key_file=auth_key_file, **options)
        if action == 'network.plan':
            return plan_with_consent(cfg)
        result = invoke_network(cfg)
        if result['phase'] == 'ready':
            addresses = result['status'].get('device_addresses', [])
            # Existing LAN also works; its listener is pinned TLS. An overlay
            # address lets the already encrypted VPN carry the peer protocol.
            from peer_transport import _overlay_address
            host = next((a for a in addresses if _overlay_address(a)), None)
            requested = args.get('device_address')
            if not host and requested:
                host = str(ipaddress.ip_address(requested))
            if not host:
                result['phase'] = 'waiting_local_action'
                result['actions'].append({'kind': 'choose_device_address',
                    'message': 'Choose this device local network address to enable direct LAN connections'})
                return result
            self.config['peer_host'] = host
            self.config['network_mode'] = 'vpn' if _overlay_address(host) else 'lan'
            if self.config['network_mode'] == 'lan':
                from peer_tls import ensure_tls
                tls = ensure_tls(self.secrets, self.config['device_id'], [host])
                self.config['server_tls'] = {k: tls[k] for k in ('cert_file', 'key_file')}
            else:
                self.config.pop('server_tls', None)
            self.config['network'] = {k: v for k, v in options.items() if k not in ('replace_existing_login',)}
            self.save()
            result['_reload'] = True
        return result

    def join_network(self, args):
        from peer_network import join_invite
        invitation = join_invite(args.get('code'), self.private / 'network')
        # Browser arguments cannot choose a privileged helper or credential
        # path. Only the validated invitation creates this private key file.
        return self.network('network.apply', {
            'choice': 'connect', 'server_url': invitation['server_url'],
            'allow_install': True, 'allow_login': True,
            'replace_existing_login': args.get('replace_existing_login') is True,
        }, auth_key_file=invitation['auth_key_file'])

    def settings(self, args):
        from peer_platform import validate_root
        from peer_store import identifier
        paired = {peer['id'] for peer in self.config.get('peers', [])}

        def devices(value, label):
            if not isinstance(value, list) or len(value) > 256:
                raise ValueError('Choose paired devices for ' + label)
            ids = [identifier(item, label + ' device') for item in value]
            if len(set(ids)) != len(ids) or not set(ids) <= paired:
                raise ValueError('Choose each paired device at most once for ' + label)
            return ids

        sources = devices(args.get('vault_sources', self.config.get('vault_sources', [])), 'vault receiving')
        rules = args.get('collections', self.config.get('collections', []))
        if not isinstance(rules, list) or len(rules) > 64:
            raise ValueError('Choose up to 64 folders')
        current = {v['id']: v for v in self.config['collections']}
        final = []
        for value in rules:
            name = identifier(value['id'], 'folder identity')
            root = validate_root(value['root'])
            for other in rules:
                if other is value:
                    continue
                other_root = Path(other['root']).absolute()
                if root == other_root or root in other_root.parents or other_root in root.parents:
                    raise ValueError('This folder overlaps another shared folder and is already included')
            data = Path(self.config['syncslop_root']).absolute()
            for protected in (self.private, self.secrets, data / 'bridge', data / 'trash'):
                if root == protected or root in protected.parents or protected in root.parents:
                    raise ValueError('Choose a files folder separate from bridge, trash, and private app state')
            if root == data or data in root.parents and not (root == data / 'files' or data / 'files' in root.parents):
                raise ValueError('Use Syncslop/files or an existing folder outside the Syncslop directory')
            if name in current and root != Path(current[name]['root']).absolute():
                raise ValueError('Add a new folder identity when changing its root; existing history stays attached to its original folder')
            excluded = value.get('excludes', [])
            if (not isinstance(excluded, list) or len(excluded) > 256 or any(not isinstance(p, str) or
                    len(p) > 1024 or p.startswith(('/', '\\')) or '..' in p.replace('\\', '/').split('/') for p in excluded)):
                raise ValueError('Invalid folder exclusion rules')
            targets = devices(value.get('archive_targets', current.get(name, {}).get('archive_targets', [])), 'archive destinations')
            mode = value.get('mode', current.get(name, {}).get('mode', 'sync'))
            sender_bridge = value.get('sender_bridge', current.get(name, {}).get('sender_bridge', True))
            if mode not in ('sync', 'vault') or type(sender_bridge) is not bool:
                raise ValueError('Choose a valid folder mode and sender bridge setting')
            if mode != 'vault' and not sender_bridge:
                raise ValueError('Direct sending without a bridge requires vault-only mode')
            final.append({'id': name, 'root': str(root), 'excludes': excluded, 'archive_targets': targets,
                          'mode': mode, 'sender_bridge': sender_bridge})
        if len({v['id'] for v in final}) != len(final) or not set(current).issubset({v['id'] for v in final}):
            raise ValueError('Preserve existing folders and use pause to stop a folder')
        self.config['collections'] = final
        self.config['vault_sources'] = sources
        if any(value['mode'] == 'vault' for value in final):
            # Older runtimes must refuse this configuration, not silently
            # turn archive-only sources back into ordinary synced folders.
            self.config['version'] = 2
        self.save()
        return {'saved': True, '_reload': True}

    def execute(self, action, args):
        if action == 'folders.add':
            folder = dict(args)
            root = Path(folder['root'])
            if not root.is_absolute() or not root.is_dir() or not os.access(root, os.R_OK | os.W_OK | os.X_OK):
                raise ValueError('Allow storage access for the sync engine or choose a different folder.')
            if folder.get('mode') == 'vault' and not folder.get('archive_targets'):
                raise ValueError('Choose the computer that will keep the backup.')
            return self.settings({'collections': [*self.config['collections'], folder]})
        if action == 'pairing.create':
            return self.create_pairing()
        if action == 'pairing.import':
            return self.import_pairing(args['code'])
        if action == 'pairing.confirm':
            return self.confirm_pairing(args['code'])
        if action in ('network.plan', 'network.apply'):
            return self.network(action, args)
        if action == 'network.invite':
            from peer_network import create_invite
            return create_invite(self.private / 'network')
        if action == 'network.join':
            return self.join_network(args)
        if action == 'network.approve':
            from peer_network import approve_pending
            return approve_pending(self.private / 'network', args.get('auth_id'))
        if action == 'settings.save':
            return self.settings(args)
        raise ValueError('Unknown setup control')
