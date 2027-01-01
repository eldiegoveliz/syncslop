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
import stat
import threading
import urllib.error
import urllib.request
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


def deliver_reply(value):
    """Offer one saved reply: 'delivered', 'refused', or 'unreachable' when trying later can help."""
    from peer_transport import deliver_pairing
    try:
        accepted = deliver_pairing(value['endpoint'], value['reply'], bytes.fromhex(value['key']), value['ticket'])
    except OSError:
        return 'unreachable'
    except ValueError:
        return 'refused'
    return 'delivered' if accepted else 'refused'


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
        peer = self.app.peer
        if peer is None:
            raise ValueError("This device's network address is unavailable. Reconnect before pairing.")
        endpoint = {'url': peer.url}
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
                # A pairing that never connected may only exist on this side,
                # for example when its invitation expired. Let it be repeated.
                if not self.app.engine.confirmed(peer_id):
                    key_file = self.secure.atomic_write('peer-' + peer_id + '.key', key)
                    if __import__('os').name != 'nt':
                        key_file.chmod(0o600)
                    existing.update({**endpoint, 'name': name, 'key_file': str(key_file)})
                    return
                raise ValueError('This device is already paired; remove the old pairing explicitly first')
            existing.update({**endpoint, 'name': name})
        else:
            key_file = self.secure.atomic_write('peer-' + peer_id + '.key', key)
            if __import__('os').name != 'nt':
                key_file.chmod(0o600)
            peers.append({'id': peer_id, 'name': name, 'key_file': str(key_file), **endpoint})

    def create_pairing(self, args=None):
        args = args or {}
        for option in ('direct', 'vault'):
            if type(args.get(option, False)) is not bool:
                raise ValueError('Invalid pairing option')
        ticket = secrets.token_hex(16)
        key = secrets.token_bytes(32)
        value = {'version': 1, 'kind': 'invite', 'ticket': ticket,
            'expires': int(time.time()) + 600, 'device_id': self.app.engine.device_id,
            'device_name': str(self.app.config.get('device_name') or socket.gethostname())[:64],
            'collections': [v['id'] for v in self.config['collections']],
            **self.advertised(), 'key': key.hex()}
        # direct: this device accepts the reply over the network, so nobody
        # carries a second code back. vault: the new device may store backups.
        value.update({option: True for option in ('direct', 'vault') if args.get(option)})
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
            return {'reply': previous['reply'], 'peer_id': invite['device_id'],
                **self._offer_reply(invite, previous['reply']), '_reload': True}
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
        # delivered means the other device accepted it. It still has to apply it;
        # the first authenticated exchange is what confirms the pairing.
        return {'reply': code, 'peer_id': invite['device_id'],
            **self._offer_reply(invite, code), '_reload': True}

    def _offer_reply(self, invite, reply):
        """Return the reply directly when invited to; otherwise a person carries it."""
        # A newer invitation from the same device replaces an unfinished one:
        # its late reply would bring back the older key.
        self.app.forget_replies(invite['device_id'])
        if invite.get('direct') is not True:
            return {'delivered': False}
        value = {'peer_id': invite['device_id'], 'ticket': invite['ticket'], 'expires': invite['expires'],
            'endpoint': _endpoint(invite, allow_loopback=self.config.get('allow_loopback_pairing', False)),
            'key': invite['key'], 'reply': reply}
        result = deliver_reply(value)
        if result == 'unreachable':
            self.app.keep_reply(value)
        return {'delivered': result == 'delivered', 'retrying': result == 'unreachable'}

    def accept_direct_reply(self, code):
        """Check a reply received from the network. Returns its ticket and proof."""
        reply = decode_code(code)
        if reply.get('kind') != 'reply' or reply.get('invited_by') != self.app.engine.device_id:
            raise ValueError('Unexpected pairing reply')
        value = json.loads(self.pending.path(reply['ticket'] + '.json').read_text())
        if value['invite'].get('direct') is not True:
            raise ValueError('This invitation needs confirmation on its device')
        if value.get('used') and value.get('peer_id') != reply['device_id']:
            raise ValueError('This invitation was already used by another device')
        key = bytes.fromhex(value['invite']['key'])
        proof = reply.pop('proof', '')
        if not hmac.compare_digest(proof, hmac.new(key, encoded(reply), hashlib.sha256).hexdigest()):
            raise ValueError('Pairing reply did not match this invitation')
        return reply['ticket'], hmac.new(key, b'accepted:' + reply['ticket'].encode(), hashlib.sha256).hexdigest()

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
        if value['invite'].get('vault') is True:
            sources = self.config.setdefault('vault_sources', [])
            if reply['device_id'] not in sources:
                sources.append(reply['device_id'])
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
            return self.create_pairing(args)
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


# Private server pairing and review share the existing signed setup module.
class CoordinatorError(ValueError):
    pass


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise CoordinatorError('The server redirected this request. Check its address before reconnecting.')


def server_address(value):
    if not isinstance(value, str) or len(value) > 2048 or any(ord(c) <= 32 for c in value):
        raise CoordinatorError('Enter the private server address, including http:// or https://.')
    try:
        url = urllib.parse.urlsplit(value)
        port = url.port
        if (url.scheme not in ('http', 'https') or not url.hostname or url.username is not None
                or url.password is not None or url.path not in ('', '/') or url.query or url.fragment):
            raise ValueError()
    except ValueError:
        raise CoordinatorError('Use the server address without a path, login, or query.') from None
    return urllib.parse.urlunsplit((url.scheme, url.netloc, '', '', ''))


def private_http(server):
    """HTTP credentials are allowed only on the existing private network."""
    url = urllib.parse.urlsplit(server)
    if url.scheme != 'http':
        return
    try:
        addresses = {ipaddress.ip_address(item[4][0]) for item in
                     socket.getaddrinfo(url.hostname, url.port or 80, type=socket.SOCK_STREAM)}
    except (OSError, ValueError):
        raise CoordinatorError('Cannot reach the server. Connect to its private network and retry.') from None
    if not addresses or any(not ((address.is_private or address.is_loopback
            or address in ipaddress.ip_network('100.64.0.0/10'))
            and not (address.is_unspecified or address.is_multicast or address.is_reserved))
            for address in addresses):
        raise CoordinatorError('Use HTTPS for a public server, or connect through its private network address.')


class CoordinatorClient:
    def __init__(self, config):
        self.config = config
        self.lock = threading.RLock()
        self.reviewed = {}
        self.comparison = None
        from peer_platform import SecureRoot, make_private_directory
        self.root = SecureRoot(make_private_directory(config.get('secrets_dir',
            Path(config['private_dir']) / 'secrets')))

    def credentials(self):
        explicit = self.config.get('coordinator_credentials')
        paths = [self.root.path('coordinator.json'), Path(explicit) if explicit else
            Path.home() / '.config/syncslop-reporter/config.json']
        for path in paths:
            if not path.exists() and not path.is_symlink():
                continue
            try:
                from peer_platform import check_real_path, validate_root
                validate_root(path.parent)
                check_real_path(path.parent, path.name)
                info = path.stat()
                if (not stat.S_ISREG(info.st_mode) or info.st_size > 65536 or os.name != 'nt'
                        and (info.st_uid != os.getuid() or info.st_mode & 0o077)):
                    raise ValueError()
                value = json.loads(path.read_bytes())
                if (not isinstance(value, dict) or value.get('device') != 'laptop'
                        or not isinstance(value.get('token'), str)
                        or not re.fullmatch(r'[A-Za-z0-9_-]{20,100}', value['token'])):
                    raise ValueError()
                return {'device': 'laptop', 'server': server_address(value.get('server')), 'token': value['token']}
            except (OSError, ValueError):
                raise CoordinatorError('The saved laptop pairing cannot be read safely. Reconnect the server in Devices.') from None
        return None

    def public(self):
        try:
            credentials = self.credentials()
            return {'paired': bool(credentials), 'server': credentials['server'] if credentials else None}
        except CoordinatorError as error:
            return {'paired': False, 'server': None, 'message': str(error)}

    def post(self, server, path, value, token=None):
        server = server_address(server)
        private_http(server)
        headers = {'Content-Type': 'application/json'}
        if token:
            headers['Authorization'] = 'Bearer ' + token
        request = urllib.request.Request(server + path,
            json.dumps(value, allow_nan=False).encode(), headers, method='POST')
        try:
            # Never send device credentials via a system proxy or a redirect.
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
            with opener.open(request, timeout=150 if path.startswith('/api/device/conflicts/') else 10) as response:
                body = response.read(2 * 1024 * 1024 + 1)
                if len(body) > 2 * 1024 * 1024:
                    raise ValueError()
                result = json.loads(body)
                if not isinstance(result, dict):
                    raise ValueError()
                return result
        except urllib.error.HTTPError as error:
            code = error.code
            error.close()
            if path == '/api/enroll':
                message = 'The setup code was not accepted. Check the private network and use a fresh laptop code.'
            elif code in (401, 403):
                message = 'Laptop pairing was not accepted. Check the private network or reconnect in Devices.'
            elif path.startswith('/api/device/conflicts/') and code in (400, 409):
                message = 'Could not complete the review. Check pending deletions and compare the latest versions again.'
            elif path.endswith('/approve') and code in (400, 404, 409):
                message = 'The deletion plan changed or expired. Refresh the list and review it again.'
            elif path.endswith('/review') and code in (400, 404, 409):
                message = 'This deletion plan is no longer available. Refresh the list.'
            elif code == 404:
                message = 'This server does not provide these app controls yet.'
            else:
                message = 'The server could not finish this request. Retry when it is available.'
            raise CoordinatorError(message) from None
        except (OSError, urllib.error.URLError):
            raise CoordinatorError('Cannot reach the server. Check the private network and retry.') from None
        except (ValueError, TypeError):
            raise CoordinatorError('The server returned an invalid response. Refresh and retry.') from None

    def paired_post(self, path, value):
        credentials = self.credentials()
        if not credentials:
            raise CoordinatorError('Connect your private server in Devices to review its deletions.')
        return self.post(credentials['server'], path, value, credentials['token'])

    def pair(self, args):
        with self.lock:
            server = server_address(args.get('server'))
            code = args.get('code')
            if not isinstance(code, str) or not re.fullmatch(r'[A-Za-z0-9_-]{20,100}', code):
                raise CoordinatorError('Enter a fresh laptop setup code.')
            result = self.post(server, '/api/enroll', {'code': code})
            if (result.get('device') != 'laptop' or not isinstance(result.get('token'), str)
                    or not re.fullmatch(r'[A-Za-z0-9_-]{20,100}', result['token'])):
                raise CoordinatorError('This setup is not a laptop pairing. Use a laptop setup code.')
            saved = {'server': server, 'device': 'laptop', 'token': result['token']}
            self.root.atomic_write('coordinator.json', json.dumps(saved).encode())
            self.reviewed.clear()
            self.comparison = None
            return {'paired': True, 'server': server}

    def open_tools(self, return_url):
        with self.lock:
            credentials = self.credentials()
            result = self.paired_post('/api/web-ticket', {})
            ticket = result.get('ticket')
            if not isinstance(ticket, str) or not re.fullmatch(r'[A-Za-z0-9_-]{20,100}', ticket):
                raise CoordinatorError('The server did not issue an app session. Retry.')
            return {'url': credentials['server'] + '/#login=' + ticket
                + '&return=' + urllib.parse.quote(return_url, safe='')}

    def sync_status(self):
        # Poll independently of the review lock. A slow status request must
        # never block an approval or reset the reviewed page sequence.
        result = self.paired_post('/api/sync-status', {})
        def select(item, keys):
            if not isinstance(item, dict):
                raise CoordinatorError('Invalid server status.')
            return {key: item[key] for key in keys.split()
                    if key in item and type(item[key]) in (str, int, bool)}
        status = select(result, 'state title detail sampled_at pending_checks retrying_paths')
        devices = result.get('devices')
        folders = result.get('collections')
        deliveries = result.get('deliveries', [])
        if (not isinstance(devices, dict) or not isinstance(folders, list)
                or not isinstance(deliveries, list) or not isinstance(status.get('title'), str)):
            raise CoordinatorError('Invalid server status.')
        status['devices'] = {name: select(devices[name], 'online worker_recent app_recent')
                             for name in ('phone', 'laptop') if name in devices}
        status['collections'] = [select(folder, 'name state pending_checks last_error review')
                                 for folder in folders]
        status['deliveries'] = [select(item, 'path source destination size state started ended')
                                for item in deliveries[:12]]
        return status

    def execute(self, action, args):
        if action == 'coordinator.status':
            return self.sync_status()
        with self.lock:
            if action == 'coordinator.deletions.list':
                self.reviewed.clear()
                result = self.paired_post('/api/device/deletions/list', {})
                names = result.get('collections')
                if (not isinstance(names, list) or len(names) > 1000 or any(
                        not isinstance(name, str) or not 1 <= len(name) <= 200 for name in names)):
                    raise CoordinatorError('The server returned an invalid deletion list.')
                return {'collections': names}
            collection = args.get('collection')
            if not isinstance(collection, str) or not 1 <= len(collection) <= 200:
                raise CoordinatorError('Choose a server folder to review.')
            if action in ('coordinator.conflicts.list', 'coordinator.conflicts.compare', 'coordinator.conflicts.resolve'):
                operation = action.split('.')[-1]
                fields = {'list': {'collection'}, 'compare': {'collection', 'id'},
                          'resolve': {'collection', 'id', 'keep', 'original', 'expected'}}
                if set(args) != fields[operation]:
                    raise CoordinatorError('Invalid file review.')
                comparison, self.comparison = self.comparison, None
                if operation == 'resolve':
                    if (args['original'] not in (('laptop', 'phone') if args['keep'] == 'both' else (None,))
                            or comparison != (collection, args['id'], args['keep'], args['expected'])):
                        raise CoordinatorError('Compare the current versions before choosing.')
                result = self.paired_post('/api/device/conflicts/' + operation, args)
                if operation == 'compare' and result.get('resolvable') and result.get('current'):
                    if (result.get('id') != args['id'] or result.get('git_repository')
                            or result.get('action') not in ('restore', 'both', 'remove_lock')
                            or not all(isinstance(result.get(d), dict) for d in ('laptop', 'phone'))):
                        raise CoordinatorError('Invalid file comparison.')
                    self.comparison = (collection, args['id'], result['action'],
                                       {d: result[d].get('sha256') for d in ('laptop', 'phone')})
                return result
            if action == 'coordinator.deletions.review':
                offset = args.get('offset', 0)
                if type(offset) is not int or not 0 <= offset <= 10000000:
                    raise CoordinatorError('Invalid deletion review page.')
                result = self.paired_post('/api/device/deletions/review', {'collection': collection, 'offset': offset})
                plan_id, sha = result.get('plan_id'), result.get('plan_sha256')
                deletions, total, next_offset = result.get('deletions'), result.get('total'), result.get('next_offset')
                if (result.get('collection') != collection or not isinstance(plan_id, str) or not 1 <= len(plan_id) <= 200
                        or not isinstance(sha, str) or not re.fullmatch(r'[a-f0-9]{64}', sha)
                        or type(total) is not int or not 0 <= total <= 10000000 or type(result.get('approved')) is not bool
                        or not isinstance(deletions, list) or len(deletions) > 1000
                        or offset + len(deletions) > total
                        or (next_offset is not None and (type(next_offset) is not int
                            or next_offset != offset + len(deletions) or not offset < next_offset < total))
                        or (next_offset is None and offset + len(deletions) != total)
                        or any(not isinstance(item, dict) or any(not isinstance(item.get(key), str)
                            for key in ('path', 'device', 'kind')) for item in deletions)):
                    self.reviewed.pop(collection, None)
                    raise CoordinatorError('The server returned an invalid deletion plan. Refresh the list.')
                identity = (plan_id, sha, total, result['approved'])
                old = self.reviewed.get(collection)
                if offset and (not old or old['identity'] != identity or old['next'] != offset):
                    self.reviewed.pop(collection, None)
                    raise CoordinatorError('The deletion plan changed while paging. Start the review again.')
                if offset == 0:
                    self.reviewed[collection] = {'identity': identity, 'next': next_offset}
                elif old and old['next'] == offset:
                    old['next'] = next_offset
                return {key: result[key] for key in ('collection', 'plan_id', 'plan_sha256', 'deletions', 'total', 'next_offset', 'approved')}
            if action == 'coordinator.deletions.approve':
                reviewed = self.reviewed.get(collection)
                if (not reviewed or not reviewed['identity'][2] or reviewed['identity'][3]
                        or reviewed['next'] is not None or reviewed['identity'][:2]
                        != (args.get('plan_id'), args.get('plan_sha256')) or args.get('confirm') != args.get('plan_id')):
                    raise CoordinatorError('Review every page of the current plan and confirm its plan ID before approving.')
                self.reviewed.pop(collection, None)
                result = self.paired_post('/api/device/deletions/approve', {key: args[key]
                    for key in ('collection', 'plan_id', 'plan_sha256', 'confirm')})
                if result.get('approved') is not True:
                    raise CoordinatorError('The server did not confirm approval. Refresh and review the plan again.')
                return {'approved': True, 'collection': collection, 'plan_id': args['plan_id']}
            raise CoordinatorError('Unknown server control.')
