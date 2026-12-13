"""Offline local controls and a single-owner device peer runtime.

Start: python -m peer_app --config PRIVATE_CONFIG start
The installed launcher opens private app controls without printing keys.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import hmac
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import queue
import re
import secrets
import signal
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
import subprocess

MAX_BODY = 64 * 1024
HERE = Path(__file__).resolve().parent
ACTIONS = {'sync.pause', 'sync.resume', 'trash.restore', 'trash.purge',
           'conflict.resolve', 'deletions.approve', 'network.plan', 'network.apply',
           'network.invite', 'network.join', 'network.approve',
           'pairing.create', 'pairing.import', 'pairing.confirm', 'settings.save'}
ACTIONS.update({'updates.check', 'updates.install', 'updates.stage'})
ACTIONS.update({'sync.retry', 'folders.add'})
ACTIONS.update({'archive.restore', 'archive.purge', 'archive.verify'})



def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':')).encode()


def load_config(path):
    value = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    if not isinstance(value, dict) or value.get('version', 1) not in (1, 2):
        raise ValueError('Unsupported app configuration')
    if not value.get('private_dir') or not value.get('syncslop_root'):
        raise ValueError('Configuration needs private state and Syncslop storage')
    data = Path(value['syncslop_root']).absolute()
    for folder in (Path(value['private_dir']).absolute(),
                   Path(value.get('secrets_dir', Path(value['private_dir']) / 'secrets')).absolute()):
        if folder == data or folder in data.parents or data in folder.parents:
            raise ValueError('Private state and Syncslop storage must be separate')
    collections = value.get('collections', [])
    if not isinstance(collections, list) or any(not isinstance(item, dict) for item in collections):
        raise ValueError('Collections must be a list of folder settings')
    for collection in collections:
        mode, bridge = collection.get('mode', 'sync'), collection.get('sender_bridge', True)
        if mode not in ('sync', 'vault'):
            raise ValueError('Collection mode must be sync or vault')
        if type(bridge) is not bool or mode == 'sync' and not bridge:
            raise ValueError('Only vault collections may disable the sender bridge')
    if value.get('version', 1) == 1 and any(item.get('mode') == 'vault' for item in collections):
        from peer_platform import durable_write_json
        # Older runtimes ignore folder modes. Persist their rejection marker
        # before any engine can observe or transfer an archive-only source.
        value['version'] = 2
        durable_write_json(path, value)
    return value


def _private(config):
    from peer_platform import make_private_directory
    return make_private_directory(config['private_dir'])


def _token(config):
    from peer_platform import SecureRoot, make_private_directory
    directory = make_private_directory(config.get('secrets_dir', Path(config['private_dir']) / 'secrets'))
    root = SecureRoot(directory)
    path = root.path('local-control.key')
    if not path.exists():
        root.atomic_write(path.name, secrets.token_hex(32).encode())
        if os.name != 'nt':
            path.chmod(0o600)
    value = path.read_text('ascii')
    if len(value) != 64:
        raise ValueError('Local control identity is damaged')
    return value


def gtk_window(url):
    """Show a single, ephemeral WebKit view without an external navigation handler."""
    import urllib.parse
    try:
        import gi
        gi.require_version('Gtk', '3.0')
        gi.require_version('WebKit2', '4.1')
        from gi.repository import Gtk, WebKit2, GLib
    except (ImportError, ValueError) as error:
        raise RuntimeError('Install Python GObject and WebKitGTK 4.1 to open Syncslop.') from error
    GLib.set_application_name('Syncslop')
    origin = urllib.parse.urlsplit(url)
    def decide(view, decision, kind):
        if kind == WebKit2.PolicyDecisionType.NEW_WINDOW_ACTION:
            decision.ignore()
            return True
        if kind == WebKit2.PolicyDecisionType.NAVIGATION_ACTION:
            target = urllib.parse.urlsplit(decision.get_navigation_action().get_request().get_uri())
            if (target.scheme, target.netloc) != (origin.scheme, origin.netloc):
                decision.ignore()
                return True
        return False
    window = Gtk.Window(title='Syncslop')
    window.set_default_size(1060, 760)
    view = WebKit2.WebView.new_with_context(WebKit2.WebContext.new_ephemeral())
    view.connect('decide-policy', decide)
    view.connect('permission-request', lambda _, request: (request.deny(), True)[1])
    view.get_context().connect('download-started', lambda _, download: download.cancel())
    window.connect('destroy', Gtk.main_quit)
    window.add(view)
    window.show_all()
    view.load_uri(url)
    Gtk.main()


def open_app_window(url, root):
    """Pass the ticket over a pipe. No default browser or external URL handler."""
    if os.name == 'nt':
        host = Path(root) / 'webview' / 'window.ps1'
        if not host.is_file():
            raise ValueError('Install the Windows desktop kit to open Syncslop controls.')
        command = [str(Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'),
                   '-NoProfile', '-STA', '-NonInteractive', '-File', str(host)]
    else:
        command = [sys.executable, '-B', str(HERE / 'peer_app.py'), '--window']
    process = subprocess.Popen(command, stdin=subprocess.PIPE, start_new_session=os.name != 'nt',
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
    process.stdin.write((url + '\n').encode('ascii'))
    process.stdin.close()
    try:
        if process.wait(timeout=0.5):
            raise ValueError('Cannot open the app window. Check the installed WebView runtime.')
    except subprocess.TimeoutExpired:
        pass
    return 'app-window'


class CommandJournal:
    """One dedicated writer owns the durable local control queue."""
    def __init__(self, root):
        self.root, self.queue = root, queue.Queue()
        self.ready = threading.Event()
        self.error = None
        self.thread = threading.Thread(target=self._run, name='syncslop-controls', daemon=True)
        self.thread.start()
        if not self.ready.wait(10) or self.error:
            raise RuntimeError('Cannot open the local control journal')

    def _run(self):
        try:
            database = self.root / 'controls.sqlite3'
            if database.is_symlink():
                raise ValueError('Control journal cannot be a symlink')
            db = sqlite3.connect(database)
            if os.name != 'nt':
                database.chmod(0o600)
            db.execute('PRAGMA synchronous=FULL')
            db.execute('CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY,action TEXT,args TEXT,state TEXT,result TEXT,created REAL)')
            with db:
                db.execute("UPDATE jobs SET state='queued' WHERE state='running'")
        except BaseException as error:
            self.error = type(error).__name__
            self.ready.set()
            return
        self.ready.set()
        while True:
            operation, values, response = self.queue.get()
            if operation == 'close':
                db.close()
                response.put(None)
                return
            try:
                if operation == 'submit':
                    identifier, action, args = values
                    existing = db.execute('SELECT action,args FROM jobs WHERE id=?', (identifier,)).fetchone()
                    payload = encoded(args).decode()
                    if existing and existing != (action, payload):
                        raise ValueError('This control request ID already has another action')
                    if not existing:
                        if db.execute("SELECT COUNT(*) FROM jobs WHERE state IN ('queued','running')").fetchone()[0] >= 1000:
                            raise ValueError('Too many pending local controls')
                        with db:
                            db.execute('INSERT INTO jobs VALUES(?,?,?,?,?,?)',
                                (identifier, action, payload, 'queued', '{}', time.time()))
                    value = {'id': identifier, 'state': 'queued'}
                elif operation == 'next':
                    row = db.execute("SELECT id,action,args FROM jobs WHERE state='queued' ORDER BY created LIMIT 1").fetchone()
                    if row:
                        with db:
                            db.execute("UPDATE jobs SET state='running' WHERE id=?", (row[0],))
                        value = {'id': row[0], 'action': row[1], 'args': json.loads(row[2])}
                    else:
                        value = None
                elif operation == 'finish':
                    identifier, state, result = values
                    with db:
                        db.execute('UPDATE jobs SET state=?,result=? WHERE id=?',
                                   (state, encoded(result).decode(), identifier))
                    value = None
                elif operation == 'get':
                    row = db.execute('SELECT id,action,state,result FROM jobs WHERE id=?', values).fetchone()
                    value = {'id': row[0], 'action': row[1], 'state': row[2], 'result': json.loads(row[3])} if row else None
                elif operation == 'accepted_updates':
                    value = [json.loads(row[0]).get('request_id') for row in db.execute(
                        "SELECT result FROM jobs WHERE action='updates.install' AND state='done'")]
                else:
                    raise ValueError('Unknown control journal operation')
                response.put((True, value))
            except Exception as error:
                response.put((False, type(error).__name__))

    def call(self, operation, *values):
        response = queue.Queue(maxsize=1)
        self.queue.put((operation, values, response))
        result = response.get(timeout=15)
        if operation == 'close':
            self.thread.join(timeout=5)
            return
        okay, value = result
        if not okay:
            raise ValueError(value)
        return value


class PeerApplication:
    def __init__(self, config_file):
        self.config_file = Path(config_file).absolute()
        self.config = load_config(self.config_file)
        self.private = _private(self.config)
        self.engine = None
        self.backend_error = None
        self.last_backend_attempt = 0
        self.control = _token(self.config)
        from peer_setup import CoordinatorClient
        self.coordinator = CoordinatorClient(self.config)
        self.stop = threading.Event()
        self.journal = CommandJournal(self.private)
        self.tickets = {}
        self.auth_lock = threading.Lock()
        self.status_lock = threading.Lock()
        self.snapshot = {}
        self.executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix='syncslop-transfer')
        self.local_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='syncslop-files')
        self.local_work = None
        self.next_local_attempt = 0
        self.transfers, self.last_sync = {}, {}
        self.http = None
        self.peer = None
        self.runtime_file = self.private / 'runtime.json'
        self.error = None
        self.next_purge = 0
        self.update_lock = threading.Lock()
        self.update_drain_until = 0
        self.open_backend()

    def create_session(self):
        # A signed, expiring cookie survives the app's own update/restart.
        # Browser tickets remain one-use and are never stored in this cookie.
        payload = secrets.token_hex(32) + '.' + str(int(time.time()) + 8 * 3600)
        signature = hmac.new(self.control.encode('ascii'), payload.encode('ascii'), hashlib.sha256).hexdigest()
        return payload + '.' + signature

    def valid_session(self, token):
        try:
            nonce, expiry, signature = token.split('.')
            if (len(nonce) != 64 or len(signature) != 64 or not expiry.isascii()
                    or not expiry.isdecimal() or len(expiry) > 10
                    or any(c not in '0123456789abcdef' for c in nonce + signature)
                    or int(expiry) <= time.time()):
                return False
            payload = nonce + '.' + expiry
            expected = hmac.new(self.control.encode('ascii'), payload.encode('ascii'), hashlib.sha256).hexdigest()
            return hmac.compare_digest(signature, expected)
        except (ValueError, TypeError):
            return False

    def release_accepted_updates(self):
        state = self.config.get('installer_state_dir')
        if not state:
            return
        from peer_installer import release_update_request
        for identifier in self.journal.call('accepted_updates'):
            if identifier:
                try:
                    release_update_request(state, identifier)
                except (OSError, RuntimeError):
                    # A candidate can start before its activating updater
                    # commits the installation manifest. Durable acceptance
                    # remains available for the next coherent app start.
                    self.error = 'Accepted update waits for the installer to restart'

    def open_backend(self):
        from peer_engine import PeerEngine
        from peer_store import PeerError
        self.last_backend_attempt = time.monotonic()
        if self.engine:
            return True
        candidate = None
        try:
            candidate = PeerEngine(self.config)
            if self.http:
                self.peer = candidate.serve(self.config.get('peer_host', '127.0.0.1'), self.config.get('peer_port', 8471))
                candidate.start_watching()
            self.engine = candidate
            if not self.config.get('device_id'):
                from peer_platform import durable_write_json
                self.config['device_id'] = candidate.device_id
                durable_write_json(self.config_file, self.config)
            self.backend_error = None
            return True
        except (PeerError, OSError) as error:
            if candidate:
                candidate.close()
            self.backend_error = str(error)[:400]
            self.peer = None
            return False

    def start_servers(self):
        if self.engine:
            self.peer = self.engine.serve(self.config.get('peer_host', '127.0.0.1'), self.config.get('peer_port', 8471))
        if self.peer and self.config.get('peer_port') == 0:
            from peer_platform import durable_write_json
            self.config['peer_port'] = self.peer.http.server_address[1]
            durable_write_json(self.config_file, self.config)
        application = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _origin(self):
                return 'http://127.0.0.1:' + str(application.http.server_address[1])

            def _reply(self, status, value, *, content_type='application/json', cookie=None):
                body = encoded(value) if content_type == 'application/json' else value
                self.send_response(status)
                self.send_header('Content-Type', content_type)
                self.send_header('Content-Length', str(len(body)))
                self.send_header('Cache-Control', 'no-store')
                self.send_header('X-Content-Type-Options', 'nosniff')
                self.send_header('Referrer-Policy', 'no-referrer')
                self.send_header('Content-Security-Policy', "default-src 'self'; style-src 'self'; script-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
                self.send_header('Connection', 'close')
                if cookie:
                    self.send_header('Set-Cookie', cookie)
                self.end_headers()
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass
                self.close_connection = True

            def _host(self):
                singletons = ('Host', 'Origin', 'Content-Length', 'Content-Type', 'Cookie',
                              'X-Syncslop-Control', 'Transfer-Encoding')
                return (len(self.headers.get_all('Host', [])) == 1 and
                    all(len(self.headers.get_all(name, [])) <= 1 for name in singletons) and
                    self.headers.get('Host') == self._origin().removeprefix('http://'))

            def _auth(self):
                if hmac.compare_digest(self.headers.get('X-Syncslop-Control', ''), application.control):
                    return True
                cookie = SimpleCookie()
                try:
                    cookie.load(self.headers.get('Cookie', ''))
                    token = cookie['syncslop_session'].value if 'syncslop_session' in cookie else ''
                except Exception:
                    return False
                return application.valid_session(token)

            def do_GET(self):
                if not self._host():
                    return self._reply(403, {'error': 'Wrong local address'})
                if self.path == '/api/health':
                    return self._reply(200, application.health())
                assets = {'/': ('peer_dashboard.html', 'text/html; charset=utf-8'),
                          '/peer_dashboard.js': ('peer_dashboard.js', 'text/javascript; charset=utf-8'),
                          '/peer_dashboard.css': ('peer_dashboard.css', 'text/css; charset=utf-8')}
                if self.path in assets:
                    name, mime = assets[self.path]
                    return self._reply(200, (HERE / name).read_bytes(), content_type=mime)
                if not self._auth():
                    return self._reply(401, {'error': 'Open Syncslop from its installed shortcut'})
                if self.path.split('?', 1)[0] in ('/api/archives', '/api/archive-outbox'):
                    import urllib.parse
                    try:
                        query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query, keep_blank_values=True)
                        if any(len(values) != 1 for values in query.values()) or set(query) - {'limit', 'offset', 'peer'}:
                            raise ValueError('Invalid archive page')
                        limit, offset = int(query.get('limit', ['100'])[0]), int(query.get('offset', ['0'])[0])
                        if not 1 <= limit <= 100 or not 0 <= offset <= 10000000:
                            raise ValueError('Invalid archive page')
                        engine = application.engine
                        if not engine:
                            return self._reply(503, {'message': 'Reconnect this device storage to view archives'})
                        if self.path.split('?', 1)[0] == '/api/archive-outbox':
                            if 'peer' in query:
                                raise ValueError('Choose a vault in the archive browser')
                            value = engine.archive_status(limit=limit, offset=offset)
                        elif 'peer' in query:
                            value = engine.list_remote_archives(query['peer'][0], limit=limit, offset=offset)
                        else:
                            with engine.lock:
                                records = engine.list_archives(limit=limit, offset=offset)
                                total = engine.status(include_records=False)['archive_count']
                            value = {'records': records, 'total': total, 'limit': limit, 'offset': offset}
                        return self._reply(200, value)
                    except (ValueError, TypeError, KeyError) as error:
                        return self._reply(400, {'message': str(error)[:400]})
                    except Exception as error:
                        message = str(error)[:400] if type(error).__module__ == 'peer_store' else 'This vault is unavailable; retry when its device is reachable'
                        return self._reply(503, {'message': message})
                if self.path == '/api/status' or self.path.startswith('/api/status?'):
                    import urllib.parse
                    try:
                        query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                        value = application.status()
                        engine = application.engine
                        for key, field in (('offset','trash'), ('conflicts','conflicts'), ('holds','held_deletions')):
                            offset = int(query.get(key, ['0'])[0])
                            if not 0 <= offset <= 10000000:
                                raise ValueError('Invalid recovery page')
                            if offset and engine:
                                if key == 'holds':
                                    value[field] = engine.held_page(offset=offset)
                                elif key == 'conflicts':
                                    value[field] = engine.list_conflicts(offset=offset)
                                else:
                                    value[field] = engine.list_trash(offset=offset)
                        return self._reply(200, value)
                    except (ValueError, TypeError):
                        return self._reply(400, {'error': 'Invalid recovery page'})
                if self.path.startswith('/api/jobs/'):
                    value = application.journal.call('get', self.path.split('/')[-1])
                    return self._reply(200 if value else 404, value or {'error': 'Unknown local control'})
                return self._reply(404, {'error': 'Unknown local page'})

            def do_POST(self):
                try:
                    self.connection.settimeout(10)
                    length = int(self.headers.get('Content-Length', '0'))
                    if self.path.startswith('/api/update-upload/'):
                        if (not self._host() or self.headers.get('Transfer-Encoding')
                                or not 0 < length <= 32 * 1024**2
                                or self.headers.get('Content-Type') != 'application/octet-stream'
                                or self.headers.get('Origin') != self._origin() or not self._auth()):
                            return self._reply(403, {'error': 'Invalid local update upload'})
                        identifier = self.path.removeprefix('/api/update-upload/')
                        if len(identifier) != 32 or any(c not in '0123456789abcdef' for c in identifier):
                            raise ValueError('Invalid update upload')
                        from peer_platform import SecureRoot
                        root = SecureRoot(application.private / 'update-inbox' / identifier)
                        if not root.path('metadata.json').is_file():
                            raise ValueError('Choose signed metadata before uploading its bundle')
                        body = self.rfile.read(length)
                        if len(body) != length:
                            raise ValueError('Interrupted update upload')
                        root.atomic_write('bundle.zip', body)
                        return self._reply(200, {'upload_id': identifier, 'uploaded': True})
                    if (not self._host() or self.headers.get('Transfer-Encoding') or not 0 < length <= MAX_BODY
                            or self.headers.get('Content-Type', '').split(';')[0] != 'application/json'):
                        return self._reply(400, {'error': 'Invalid local control request'})
                    direct = hmac.compare_digest(self.headers.get('X-Syncslop-Control', ''), application.control)
                    if not direct and self.headers.get('Origin') != self._origin():
                        return self._reply(403, {'error': 'Open controls from this device'})
                    body = self.rfile.read(length)
                    if len(body) != length:
                        raise ValueError('Interrupted request')
                    value = json.loads(body)
                    if not isinstance(value, dict):
                        raise ValueError('Expected local request object')
                    if self.path == '/api/session':
                        with application.auth_lock:
                            expiry = application.tickets.pop(value.get('ticket', ''), 0)
                            if expiry < time.time():
                                return self._reply(401, {'error': 'Reopen Syncslop to sign in locally'})
                            token = application.create_session()
                        return self._reply(200, {'signed_in': True}, cookie='syncslop_session=' + token + '; Path=/; HttpOnly; SameSite=Strict')
                    if not self._auth():
                        return self._reply(401, {'error': 'Reopen Syncslop to sign in locally'})
                    if self.path == '/api/stop' and direct:
                        application.stop.set()
                        return self._reply(200, {'stopping': True})
                    if self.path == '/api/update-drain' and direct:
                        # The main loop owns executor scheduling. HTTP only
                        # extends a short lease; a dead updater cannot pause
                        # synchronization indefinitely.
                        return self._reply(200, {'idle': application.drain_for_update()})
                    if self.path == '/api/ticket' and direct:
                        return self._reply(200, {'url': application.browser_url()})
                    if self.path in ('/api/coordinator/status', '/api/coordinator/deletions/list', '/api/coordinator/deletions/review',
                                      '/api/coordinator/deletions/approve'):
                        # Never persist a review or replay an approval after restart.
                        try:
                            return self._reply(200, application.coordinator.execute(
                                self.path.removeprefix('/api/').replace('/', '.'), value))
                        except ValueError as error:
                            return self._reply(400, {'message': str(error)})
                    if self.path in ('/api/coordinator/pair', '/api/coordinator/open'):
                        # Pairing codes and one-use web tickets must never enter
                        # the durable job journal or public runtime snapshots.
                        try:
                            if self.path.endswith('/pair'):
                                result = application.coordinator.pair(value)
                                application.refresh_status()
                            else:
                                if value:
                                    raise ValueError('Invalid server tools request')
                                result = application.coordinator.open_tools(application.dashboard_url)
                            return self._reply(200, result)
                        except ValueError as error:
                            return self._reply(400, {'message': str(error)})
                    if self.path != '/api/actions' or value.get('action') not in ACTIONS or not isinstance(value.get('args', {}), dict):
                        return self._reply(400, {'error': 'Unknown local control'})
                    identifier = value.get('id', uuid.uuid4().hex)
                    if not isinstance(identifier, str) or len(identifier) != 32 or any(c not in '0123456789abcdef' for c in identifier):
                        raise ValueError('Invalid control request ID')
                    job = application.journal.call('submit', identifier, value['action'], value.get('args', {}))
                    return self._reply(202, job)
                except (ValueError, TypeError, KeyError, OSError):
                    return self._reply(400, {'error': 'Local control could not be accepted'})

        self.http = ThreadingHTTPServer(('127.0.0.1', self.config.get('dashboard_port', 8472)), Handler)
        if self.config.get('dashboard_port') == 0:
            from peer_platform import durable_write_json
            self.config['dashboard_port'] = self.http.server_address[1]
            durable_write_json(self.config_file, self.config)
        self.http.daemon_threads = True
        self.http_thread = threading.Thread(target=self.http.serve_forever, name='syncslop-local-ui', daemon=True)
        self.http_thread.start()
        self.refresh_status()
        from peer_platform import durable_write_json, process_identity
        durable_write_json(self.runtime_file, {**self.health(), 'identity': process_identity(),
            'dashboard_url': self.dashboard_url, 'peer_url': self.peer.url if self.peer else None})

    @property
    def dashboard_url(self):
        return 'http://127.0.0.1:' + str(self.http.server_address[1]) + '/'

    def browser_url(self):
        with self.auth_lock:
            now = time.time()
            self.tickets = {k: v for k, v in self.tickets.items() if v > now}
            ticket = secrets.token_hex(32)
            self.tickets[ticket] = now + 120
        return self.dashboard_url + '#ticket=' + ticket

    def health(self):
        return {'running': not self.stop.is_set(), 'pid': os.getpid(),
                'engine_ready': self.engine is not None,
                'config_digest': hashlib.sha256(str(self.config_file).encode()).hexdigest()}

    def refresh_status(self):
        value = self.engine.status() if self.engine else {'device_id': self.config.get('device_id'),
            'peers': {p['id']: {'waiting': True} for p in self.config.get('peers', [])},
            'progress': {}, 'trash': [], 'conflicts': [], 'held_deletions': [], 'paused': {}}
        value.update(self.health())
        value.update({'dashboard_url': self.dashboard_url, 'peer_url': self.peer.url if self.peer else None,
            'native_folder_add': True,
            'coordinator': self.coordinator.public(),
            'device_name': self.config.get('device_name') or __import__('socket').gethostname(),
            'syncslop_root': self.config['syncslop_root'],
            'collections': [{**{k: v for k, v in collection.items() if k in ('id', 'root', 'excludes', 'archive_targets')},
                'mode': collection.get('mode', 'sync'), 'sender_bridge': collection.get('sender_bridge', True)}
                for collection in self.config.get('collections', [])],
            'vault_sources': self.config.get('vault_sources', []),
            'network': self.config.get('network', {'choice': 'existing'}),
            'runtime_error': self.error or self.backend_error})
        names = {peer['id']: peer.get('name') for peer in self.config.get('peers', [])}
        for peer_id, peer in value.get('peers', {}).items():
            peer['name'] = names.get(peer_id)
        with self.status_lock:
            self.snapshot = value

    def status(self):
        with self.status_lock:
            return json.loads(encoded(self.snapshot))

    def drain_for_update(self):
        # The lease and idle observation must share the scheduling lock: an
        # HTTP thread cannot report idle just before a new batch is submitted.
        with self.update_lock:
            self.update_drain_until = time.monotonic() + 30
            return (all(work.done() for work in self.transfers.values()) and
                    (self.local_work is None or self.local_work.done()))

    def _quiesce_transfers(self):
        stop_event = getattr(self.engine, 'stop_event', None) if self.engine else None
        if stop_event:
            stop_event.set()
        # No worker may retain the engine after reload closes its database.
        self.local_executor.shutdown(wait=True, cancel_futures=True)
        self.local_work = None
        self.executor.shutdown(wait=True, cancel_futures=True)
        self.transfers.clear()

    def reload(self):
        from peer_engine import PeerEngine
        from peer_platform import durable_write_json
        previous = self.config
        failure = None
        self._quiesce_transfers()
        if self.engine:
            self.engine.close()
        self.engine = None
        self.config = load_config(self.config_file)
        try:
            self.engine = PeerEngine(self.config)
            self.peer = self.engine.serve(self.config.get('peer_host', '127.0.0.1'), self.config.get('peer_port', 8471))
        except Exception as error:
            # A rejected folder/network change leaves the previously running
            # configuration usable; its journal and pairing remain intact.
            durable_write_json(self.config_file, previous)
            self.config = previous
            if self.engine:
                self.engine.close()
            self.engine = None
            self.open_backend()
            failure = error
        # Keep the existing advertised port stable across pairing/rule changes.
        self.executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix='syncslop-transfer')
        self.local_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='syncslop-files')
        self.next_local_attempt = 0
        self.last_sync.clear()
        if self.engine:
            self.engine.start_watching()
        self.refresh_status()
        from peer_platform import process_identity
        durable_write_json(self.runtime_file, {**self.health(), 'identity': process_identity(),
            'dashboard_url': self.dashboard_url, 'peer_url': self.peer.url if self.peer else None})
        if failure:
            raise failure

    def execute(self, action, args):
        if action.startswith('updates.'):
            from peer_installer import check_update, request_update, verify_metadata
            from peer_platform import SecureRoot, durable_write_json, make_private_directory
            state = self.config.get('installer_state_dir')
            if not state:
                raise ValueError('Install Syncslop with its signed installer to enable updates')
            options = {key: args[key] for key in ('metadata_path', 'channel_url') if args.get(key)}
            if action == 'updates.stage':
                metadata = args.get('metadata')
                if not isinstance(metadata, dict):
                    raise ValueError('Choose the signed release metadata file')
                # Read trust from the stable installer, never from the selected
                # update or a browser-provided key.
                import peer_installer
                trusted = peer_installer._manifest(Path(state))['trusted_key']
                release = verify_metadata(metadata, trusted)
                identifier = uuid.uuid4().hex
                inbox = make_private_directory(self.private / 'update-inbox' / identifier)
                durable_write_json(inbox / 'metadata.json', metadata)
                return {'upload_id': identifier, 'version': release['version']}
            upload = args.get('upload_id')
            if upload:
                if not isinstance(upload, str) or len(upload) != 32 or any(c not in '0123456789abcdef' for c in upload):
                    raise ValueError('Invalid update upload')
                root = SecureRoot(self.private / 'update-inbox' / upload)
                options = {'metadata_path': str(root.path('metadata.json'))}
            if action == 'updates.check':
                if not options and not self.config.get('update_channel_url'):
                    return {'available': False, 'message': 'Choose a signed release below, or enter its HTTPS update address.'}
                result = check_update(state, **options)
                result['available'] = result['update_available']
                result['message'] = ('Verified version ' + str(result['available_version']) + ' is available.'
                    if result['available'] else 'This installation already has the latest selected version.')
                return result
            if action == 'updates.install':
                if upload:
                    options['bundle_path'] = str(root.path('bundle.zip'))
                elif args.get('bundle_path'):
                    options['bundle_path'] = args['bundle_path']
                result = request_update(state, **options)
                result['_release_update'] = result['request_id']
                return result
            raise ValueError('Unknown update control')
        if action == 'sync.retry':
            if self.open_backend():
                self.engine.retry_scans()
            return {'engine_ready': self.engine is not None, 'message': self.backend_error}
        if action in ('sync.pause', 'sync.resume'):
            if not self.engine:
                raise ValueError('Reconnect this device storage before changing sync controls')
            collection = args.get('collection')
            for name in ([collection] if collection else self.engine.collections):
                self.engine.set_paused(name, action == 'sync.pause')
            paused = self.engine.status(include_records=False).get('paused', {})
            if paused and all(paused.values()):
                self.engine.cancel_transfers()
            elif action == 'sync.resume':
                self.engine.resume_transfers()
            return {'paused': action == 'sync.pause'}
        if action == 'trash.restore':
            if not self.engine:
                raise ValueError('Reconnect this device storage to manage trash')
            return self.engine.restore_trash(args['id'], args.get('target'))
        if action == 'archive.restore':
            if not self.engine:
                raise ValueError('Reconnect this device storage to restore archives')
            if args.get('peer'):
                return self.engine.restore_remote_archive(args['peer'], args['id'], args['target'])
            return self.engine.restore_archive(args['id'], args['target'])
        if action == 'archive.purge':
            if not self.engine:
                raise ValueError('Reconnect this device storage to manage archives')
            return self.engine.purge_archives(args.get('record_ids'), confirm=args.get('confirm'))
        if action == 'archive.verify':
            if not self.engine:
                raise ValueError('Reconnect this device storage to check archives')
            return self.engine.verify_archives(args.get('record_ids'),
                limit=args.get('limit',16),max_bytes=args.get('max_bytes',8*1024*1024),
                restart=args.get('restart',False))
        if action == 'trash.purge':
            if not self.engine:
                raise ValueError('Reconnect this device storage to manage trash')
            return self.engine.purge_trash(expired_only=args.get('expired_only', True), record_ids=args.get('record_ids'))
        if action == 'conflict.resolve':
            if not self.engine:
                raise ValueError('Reconnect this device storage to choose versions')
            return self.engine.resolve_conflict(args['collection'], args['path'], args.get('version_id'),
                deleted=args.get('deleted', False), expected_versions=args.get('expected_versions'))
        if action == 'deletions.approve':
            if not self.engine:
                raise ValueError('Reconnect this device storage to review deletions')
            return self.engine.approve_deletions(args['id'])
        from peer_setup import SetupController
        result = SetupController(self).execute(action, args)
        if result.pop('_reload', False):
            self.reload()
        return result

    def _work_local(self):
        """One filesystem worker advances discovery and apply independently."""
        engine = self.engine
        scanning = any(v['phase'] in ('not-scanned', 'scanning', 'blocked')
            for v in engine.progress.values())
        failure = None
        try:
            # Polling also records watcher events durably before inventory.
            # A single rotating scan shares the budget across collections.
            changes = engine.process_events(timeout=0.01 if scanning else 0.25,
                max_entries=64, scan=False)
            engine.scan_once(max_entries=64)
        except Exception as error:
            if not (engine._cancel.is_set() and all(engine.paused.values())):
                failure = error
        # A blocked discovery must still allow already received versions to
        # apply, and transfer scheduling must remain independent of both.
        engine.apply_pending(max_entries=64)
        now = time.time()
        if now >= self.next_purge:
            engine.purge_trash(expired_only=True)
            self.next_purge = now + 3600
        if failure:
            raise failure
        return changes

    def _schedule_transfers(self):
        now = time.time()
        for peer_id in tuple(self.engine.store.peers):
            future = self.transfers.get(peer_id)
            if future and future.done():
                self.transfers.pop(peer_id)
                result = future.result()
                if result.get('transfer_pending') and not result.get('error'):
                    self.last_sync.pop(peer_id, None)
            paused = self.engine.paused
            if paused and all(paused.values()):
                continue
            delay = self.engine._retry.get(peer_id, {}).get('retry_at', 0)
            if (peer_id not in self.transfers and now >= delay and
                    now - self.last_sync.get(peer_id, 0) >= max(0.2, float(self.config.get('sync_interval', 15)))):
                self.last_sync[peer_id] = now
                self.transfers[peer_id] = self.executor.submit(self.engine.sync_once, peer_id)

    def run(self, ready_file=None):
        from peer_platform import durable_write_json
        try:
            self.start_servers()
            self.release_accepted_updates()
            if self.engine:
                self.engine.start_watching()
            if ready_file:
                durable_write_json(ready_file, self.status())
            last_status = 0
            while not self.stop.is_set():
                job = self.journal.call('next')
                if job:
                    release_update = None
                    try:
                        result = self.execute(job['action'], job['args'])
                        release_update = result.pop('_release_update', None)
                        # A completed control must already be visible to the
                        # dashboard reading its cached status after the job.
                        self.refresh_status()
                        self.journal.call('finish', job['id'], 'done', result)
                    except Exception as error:
                        message = str(error)[:400] if isinstance(error, ValueError) or type(error).__module__ == 'peer_store' else 'This local operation failed; saved work remains available'
                        self.journal.call('finish', job['id'], 'failed', {'error': type(error).__name__, 'message': message})
                    if release_update:
                        # A failed worker launch does not revoke durable
                        # acceptance. The next app start releases it again.
                        try:
                            from peer_installer import release_update_request
                            release_update_request(self.config['installer_state_dir'], release_update)
                        except (OSError, RuntimeError):
                            self.error = 'Accepted update waits for the installer to restart'
                    last_status = 0
                try:
                    if not self.engine:
                        if time.monotonic() - self.last_backend_attempt >= 15:
                            self.open_backend()
                        if not self.engine:
                            self.refresh_status()
                            self.stop.wait(0.5)
                            continue
                    with self.update_lock:
                        draining = time.monotonic() < self.update_drain_until
                        if not draining:
                            self._schedule_transfers()
                        if self.local_work and self.local_work.done():
                            work, self.local_work = self.local_work, None
                            try:
                                if work.result():
                                    self.last_sync.clear()
                                self.error = None
                            except Exception as error:
                                self.error = str(error)[:400]
                                self.next_local_attempt = time.monotonic() + 1
                        if not draining and self.local_work is None and time.monotonic() >= self.next_local_attempt:
                            self.local_work = self.local_executor.submit(self._work_local)
                except Exception as error:
                    self.error = type(error).__name__
                    self.stop.wait(1)
                if time.monotonic() - last_status >= 2:
                    self.refresh_status()
                    last_status = time.monotonic()
                self.stop.wait(0.05)
        finally:
            self.stop.set()
            self._quiesce_transfers()
            if self.http:
                self.http.shutdown()
                self.http.server_close()
                self.http_thread.join(timeout=5)
            if self.engine:
                self.engine.close()
            self.journal.call('close')
            self.runtime_file.unlink(missing_ok=True)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def local_request(config, runtime, path, value=None):
    url = runtime.get('dashboard_url', '')
    import urllib.parse
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != 'http' or parsed.hostname != '127.0.0.1' or not parsed.port or parsed.username or parsed.password:
        raise ValueError('Invalid local dashboard address')
    request = urllib.request.Request(url.rstrip('/') + path,
        data=encoded(value) if value is not None else None,
        headers={'Content-Type': 'application/json', 'X-Syncslop-Control': _token(config)})
    with urllib.request.build_opener(NoRedirect).open(request, timeout=5) as response:
        return json.load(response)


def current_status(config_file, config):
    from peer_platform import process_matches
    path = Path(config['private_dir']) / 'runtime.json'
    try:
        runtime = json.loads(path.read_text())
        if not process_matches(runtime.get('identity')):
            return {'running': False}
        value = local_request(config, runtime, '/api/status')
        expected = hashlib.sha256(str(Path(config_file).absolute()).encode()).hexdigest()
        if value.get('config_digest') != expected or value.get('pid') != runtime['identity']['pid']:
            return {'running': False}
        return value
    except (OSError, ValueError, KeyError):
        return {'running': False}


def main(argv=None):
    if argv is None and sys.argv[1:] == ['--window']:
        url = sys.stdin.readline(4096).strip()
        if not re.fullmatch(r'http://127[.]0[.]0[.]1:[0-9]{1,5}/#ticket=[0-9a-f]{64}', url):
            raise ValueError('Invalid local Syncslop window')
        gtk_window(url)
        return 0
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('action', choices=('run', 'start', 'stop', 'status'))
    parser.add_argument('--ready-file', type=Path)
    args = parser.parse_args(argv)
    config = load_config(args.config)
    private = _private(config)
    if args.action == 'run':
        app = PeerApplication(args.config)
        for signum in (signal.SIGINT, signal.SIGTERM):
            signal.signal(signum, lambda *_: app.stop.set())
        app.run(args.ready_file)
        return 0
    from peer_platform import exclusive_lock, launch_background, process_matches
    if args.action == 'status':
        print(json.dumps(current_status(args.config, config)))
        return 0
    with exclusive_lock(private / 'launcher.lock'):
        current = current_status(args.config, config)
        if args.action == 'stop':
            if current.get('running'):
                runtime = json.loads((private / 'runtime.json').read_text())
                identity = runtime['identity']
                local_request(config, runtime, '/api/stop', {})
                deadline = time.monotonic() + 25
                while process_matches(identity) and time.monotonic() < deadline:
                    time.sleep(0.1)
                if process_matches(identity):
                    raise RuntimeError('Device is still saving pending work; stop did not finish')
            print(json.dumps({'running': False}))
            return 0
        if not current.get('running'):
            ready = private / 'startup-ready.json'
            ready.unlink(missing_ok=True)
            # Invoking this file directly also works from the embedded release
            # bootstrap, which need not add app to python313._pth globally.
            launch_background([sys.executable, str(HERE / 'peer_embedded_bootstrap.py')
                if (HERE / 'peer_embedded_bootstrap.py').is_file() else str(HERE / 'peer_app.py'),
                '--config', str(args.config.absolute()), 'run', '--ready-file', str(ready)],
                cwd=HERE, log_path=private / 'runtime.log')
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                current = current_status(args.config, config)
                if current.get('running'):
                    break
                time.sleep(0.1)
            if not current.get('running'):
                raise RuntimeError('Syncslop did not become ready; its private startup log is retained')
        if config.get('open_browser', True):
            runtime = json.loads((private / 'runtime.json').read_text())
            open_app_window(local_request(config, runtime, '/api/ticket', {})['url'], private.parent)
        print(json.dumps(current))
        return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except Exception as error:
        frame = error.__traceback__
        location = ''
        while frame:
            name = Path(frame.tb_frame.f_code.co_filename).name
            if re.fullmatch(r'peer_[a-z_]+\.py|network_setup\.py', name):
                location = ' at ' + name + ':' + str(frame.tb_lineno)
            frame = frame.tb_next
        print('Syncslop could not finish: ' + type(error).__name__ + location, file=sys.stderr)
        raise SystemExit(1)
