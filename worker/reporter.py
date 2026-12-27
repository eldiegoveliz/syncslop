#!/usr/bin/env python3
"""Click-to-install Linux reporter and its independent background worker."""
import argparse
import ast
import hashlib
import html
import http.client
import io
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import threading
import uuid
import urllib.request
import zipfile
import zlib

from resource_report import Collector
from device_manager import DeviceManager, FILES, MANAGED_VERSION, fetch, public_key, verify_release


UPDATE_INTERVAL = 60 * 60
STATUS_INTERVAL = 30
STATUS_MAX_AGE = 90
SYNC_STATES = {'syncing', 'up_to_date', 'retrying', 'attention', 'waiting', 'paused', 'unknown'}


def sync_directory(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def staged_file(directory, body, mode):
    descriptor, name = tempfile.mkstemp(prefix='.reporter-update-', dir=directory)
    path = Path(name)
    try:
        with os.fdopen(descriptor, 'wb') as output:
            os.fchmod(output.fileno(), mode)
            output.write(body)
            output.flush()
            os.fsync(output.fileno())
        return path
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def bundle_version(body, name):
    tree = ast.parse(body)
    values = [ast.literal_eval(node.value) for node in tree.body
              if isinstance(node, ast.Assign) and
              any(isinstance(target, ast.Name) and target.id == name for target in node.targets)]
    if len(values) != 1 or type(values[0]) is not int:
        raise ValueError('Companion update version is missing or ambiguous')
    return values[0]


def validate_companion_bundle(data, release, key):
    if len(data) != release['bytes'] or hashlib.sha256(data).hexdigest() != release['sha256']:
        raise ValueError('Companion update hash differs')
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as bundle:
            members = bundle.infolist()
            names = [item.filename for item in members]
            if set(names) != FILES or len(names) != len(FILES) or sum(item.file_size for item in members) > 10 * 1024 * 1024:
                raise ValueError('Unexpected files in companion update')
            if any(item.is_dir() or item.external_attr & 0x10 or item.flag_bits & 1 or
                   item.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED) or
                   stat.S_IFMT(item.external_attr >> 16) not in (0, stat.S_IFREG) for item in members):
                raise ValueError('Unexpected companion update file type')
            # Read every member to check CRCs and parse source without executing it.
            source = {item.filename: bundle.read(item) for item in members}
        for name, body in source.items():
            if name.endswith('.py'):
                ast.parse(body)
        if (json.loads(source['release_key.json']) != key or
                bundle_version(source['device_agent.py'], 'AGENT_VERSION') != release['agent_version'] or
                bundle_version(source['device_manager.py'], 'MANAGED_VERSION') != release['agent_version']):
            raise ValueError('Companion update identity differs')
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError, SyntaxError, TypeError, zlib.error, EOFError) as error:
        raise ValueError('Invalid companion update bundle: ' + str(error)) from error


class CompanionUpdater:
    """Updates only this installed reporter, independently of worker readiness."""
    def __init__(self, server, config):
        self.server = server
        self.config = Path(config).resolve()
        self.home = Path.home().resolve()
        self.installed = self.home / '.local/share/syncslop-reporter/reporter.pyz'
        self.root = self.home / '.local/state/syncslop-reporter'
        self.path = self.root / 'update.json'
        self.last_check = None

    def is_installed(self):
        try:
            return (self.installed.resolve(strict=True) == self.installed and
                    Path(sys.argv[0]).resolve(strict=True) == self.installed and
                    self.installed.is_file() and self.installed.stat().st_uid == os.getuid())
        except OSError:
            return False

    def save(self, state):
        if self.root.resolve() != self.root or self.path.is_symlink():
            raise ValueError('Companion update state path is not a private local directory')
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        staged = staged_file(self.root, json.dumps(state, allow_nan=False).encode(), 0o600)
        try:
            os.replace(staged, self.path)
            sync_directory(self.root)
        finally:
            staged.unlink(missing_ok=True)

    def check(self):
        if not self.is_installed():
            return
        state = {}
        if self.path.exists():
            try:
                with self.path.open('rb') as source:
                    state = json.loads(source.read(16385))
                if not isinstance(state, dict):
                    state = {}
            except (OSError, ValueError):
                state = {}
        now = int(time.time())
        previous = state.get('last_check')
        if type(previous) is int and previous >= 0:
            self.last_check = max(self.last_check or 0, previous)
        if self.last_check is not None and self.last_check > now:
            # A clock correction must not suppress updates indefinitely.
            self.save({'last_check': now})
            self.last_check = now
            return
        if self.last_check is not None and now - self.last_check < UPDATE_INTERVAL:
            return
        self.last_check = now
        state = {'last_check': now}
        # Save before network access, including failed attempts, to bound retries
        # across reporter restarts. Manager state and pairing are separate.
        self.save(state)
        try:
            key = public_key()
            release = verify_release(json.loads(fetch(self.server, '/api/agent-update', 16384)), key)
        except TypeError as error:
            raise ValueError('Invalid signed companion release') from error
        if release['agent_version'] <= MANAGED_VERSION:
            return
        data = fetch(self.server, release['download_path'], release['bytes'])
        validate_companion_bundle(data, release, key)
        backup = self.installed.with_name('reporter-before-update.pyz')
        old = staged_file(self.installed.parent, self.installed.read_bytes(), 0o700)
        staged = None
        replaced = False
        try:
            os.replace(old, backup)
            sync_directory(self.installed.parent)
            staged = staged_file(self.installed.parent, data, 0o700)
            os.replace(staged, self.installed)
            replaced = True
            sync_directory(self.installed.parent)
            state['installed_version'] = release['agent_version']
            self.save(state)
            os.execv(sys.executable, [sys.executable, str(self.installed), '--run', '--config', str(self.config)])
            raise ValueError('Companion restart returned unexpectedly')
        except Exception as error:
            if replaced:
                try:
                    os.replace(backup, self.installed)
                    sync_directory(self.installed.parent)
                except OSError as rollback:
                    raise ValueError('Companion restart failed; restoring the previous reporter failed: ' + str(rollback)) from error
                state.pop('installed_version', None)
                try:
                    self.save(state)
                except (OSError, ValueError):
                    pass
            raise ValueError('Companion replacement or restart failed: ' + str(error)) from error
        finally:
            old.unlink(missing_ok=True)
            if staged is not None:
                staged.unlink(missing_ok=True)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError('The dashboard redirected this request. Check its address.')


def post(server, route, value, token=None):
    headers = {'Content-Type': 'application/json'}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    request = urllib.request.Request(server.rstrip('/') + route,
                                     json.dumps(value, allow_nan=False).encode(), headers, method='POST')
    with urllib.request.build_opener(NoRedirect).open(request, timeout=10) as response:
        return json.loads(response.read(65537))


def atomic_config(path, value):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    staged = path.with_suffix('.tmp')
    with open(staged, 'w', encoding='utf-8') as file:
        os.chmod(staged, 0o600)
        json.dump(value, file)
        file.flush()
        os.fsync(file.fileno())
    os.replace(staged, path)


def install(bundle, setup, home=None):
    home = Path(home or Path.home())
    app = home / '.local/share/syncslop-reporter'
    config_path = home / '.config/syncslop-reporter/config.json'
    settings = json.loads(config_path.read_bytes()) if config_path.exists() else None
    if setup.get('upgrade'):
        if not settings or setup['server'] != settings['server']:
            raise ValueError('Connect the laptop reporter first using the dashboard installer')
        post(settings['server'], '/api/web-ticket', {}, settings['token'])
    else:
        setup_hash = hashlib.sha256(setup['code'].encode()).hexdigest()
    if not setup.get('upgrade') and (not settings or setup['server'] != settings['server'] or settings.get('setup_hash') != setup_hash):
        credentials = post(setup['server'], '/api/enroll', {'code': setup['code']})
        if credentials['device'] != 'laptop':
            raise ValueError('This setup belongs to a different device')
        settings = {'server': setup['server'], 'setup_hash': setup_hash, **credentials}
        atomic_config(config_path, settings)
    app.mkdir(parents=True, exist_ok=True, mode=0o700)
    installed = app / 'reporter.pyz'
    shutil.copy2(bundle, installed)
    installed.chmod(0o700)
    units = home / '.config/systemd/user'
    units.mkdir(parents=True, exist_ok=True)
    quote = lambda value: '"' + str(value).replace('\\', '\\\\').replace('"', '\\"').replace('%', '%%') + '"'
    (units / 'syncslop-reporter.service').write_text(
        '[Unit]\nDescription=Syncslop resource reporter\nAfter=network-online.target\n'
        '[Service]\nType=simple\nExecStart=' + quote(sys.executable) + ' ' + quote(installed) +
        ' --run --config ' + quote(config_path) + '\nRestart=on-failure\nRestartSec=30\n'
        'Nice=10\nNoNewPrivileges=true\nMemoryMax=64M\n'
        '[Install]\nWantedBy=default.target\n')
    subprocess.run(['systemctl', '--user', 'daemon-reload'], check=True, timeout=10)
    subprocess.run(['systemctl', '--user', 'enable', '--now', 'syncslop-reporter'], check=True, timeout=15)
    subprocess.run(['systemctl', '--user', 'restart', 'syncslop-reporter'], check=True, timeout=15)
    applications = home / '.local/share/applications'
    applications.mkdir(parents=True, exist_ok=True)
    desktop_quote = lambda value: '"' + str(value).replace('\\', '\\\\').replace('"', '\\"').replace('`', '\\`').replace('$', '\\$').replace('%', '%%') + '"'
    (applications / 'syncslop.desktop').write_text('[Desktop Entry]\nType=Application\nName=Syncslop\nComment=Open Syncslop\nTerminal=false\nExec=' +
        desktop_quote(sys.executable) + ' ' + desktop_quote(installed) + ' --dashboard --config ' + desktop_quote(config_path) + '\nIcon=utilities-system-monitor\n')
    return settings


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


def dashboard(settings):
    desktop_root = Path(os.environ.get('XDG_DATA_HOME', Path.home() / '.local/share')) / 'syncslop-desktop'
    launcher = desktop_root / 'peer_desktop.py'
    if launcher.is_file():
        subprocess.Popen([sys.executable, str(launcher), '--install-dir', str(desktop_root), 'open'])
        return
    result = post(settings['server'], '/api/web-ticket', {}, settings['token'])
    gtk_window(settings['server'].rstrip('/') + '/#login=' + result['ticket'])


def desktop_environment():
    """Use the login session even when launched by the user systemd service."""
    env = dict(os.environ)
    runtime = Path(env.get('XDG_RUNTIME_DIR', '/run/user/' + str(os.getuid())))
    if not env.get('WAYLAND_DISPLAY') and runtime.is_dir():
        sockets = [p for p in runtime.glob('wayland-*') if p.is_socket() and p.stat().st_uid == os.getuid()]
        if len(sockets) == 1:
            env.update(XDG_RUNTIME_DIR=str(runtime), WAYLAND_DISPLAY=sockets[0].name)
    bus = runtime / 'bus'
    if not env.get('DBUS_SESSION_BUS_ADDRESS') and bus.is_socket() and bus.stat().st_uid == os.getuid():
        env.update(XDG_RUNTIME_DIR=str(runtime), DBUS_SESSION_BUS_ADDRESS='unix:path=' + str(bus))
    return env


def unavailable_sync_status():
    # Never retain a previous success after a failed request or an old sample.
    return {'version': 1, 'state': 'unknown', 'sampled_at': None, 'last_success_at': None,
            'pending_checks': 0, 'retrying_paths': 0, 'collections': [],
            'devices': {'phone': {'online': False}, 'laptop': {'online': False}}}


def checked_sync_status(value, now):
    """Reject malformed/stale replies before they can announce success."""
    def timestamp(item, nullable=False):
        return ((item is None and nullable) or
                (type(item) in (int, float) and 0 <= item <= now + 30))

    def counts(item):
        return all(type(item.get(key)) is int and item[key] >= 0
                   for key in ('pending_checks', 'retrying_paths'))

    if (not isinstance(value, dict) or type(value.get('version')) is not int or value['version'] != 1 or
            not isinstance(value.get('state'), str) or value['state'] not in SYNC_STATES or
            not all(isinstance(value.get(key), str) for key in ('title', 'detail')) or
            not timestamp(value.get('sampled_at')) or now - value['sampled_at'] > STATUS_MAX_AGE or
            'last_success_at' not in value or not timestamp(value['last_success_at'], True) or not counts(value) or
            not isinstance(value.get('collections'), list)):
        raise ValueError('Invalid or stale sync status')
    devices = value.get('devices')
    if not isinstance(devices, dict) or any(
            not isinstance(devices.get(name), dict) or type(devices[name].get('online')) is not bool
            for name in ('phone', 'laptop')):
        raise ValueError('Invalid sync devices')
    for item in value['collections']:
        if (not isinstance(item, dict) or not isinstance(item.get('name'), str) or
                not isinstance(item.get('state'), str) or item['state'] not in SYNC_STATES or not counts(item) or
                'last_success_at' not in item or not timestamp(item['last_success_at'], True) or
                'last_error' not in item or item['last_error'] is not None and not isinstance(item['last_error'], str)):
            raise ValueError('Invalid sync collection')
    # Keep top-level display text local and do not mutate the response.
    result = {key: value[key] for key in unavailable_sync_status()}
    state = result['state']
    if state == 'up_to_date' and (result['pending_checks'] or result['retrying_paths'] or
                                 any(item['state'] != 'up_to_date' or item['pending_checks'] or
                                     item['retrying_paths'] for item in result['collections'])):
        result['state'] = 'unknown'
    elif state in ('up_to_date', 'syncing', 'retrying') and not all(devices[name]['online'] for name in ('phone', 'laptop')):
        result['state'] = 'waiting'
    return result


def sync_status_text(status):
    """Fixed desktop text: never expose server errors, collection names or paths."""
    title, detail = {
        'syncing': ('Sync in progress', 'Checking and transferring changes.'),
        'up_to_date': ('Sync up to date', 'Both devices are connected; all reported checks are complete.'),
        'retrying': ('Sync retrying', 'Some changes need another attempt. Open Syncslop for details.'),
        'attention': ('Sync needs attention', 'Open Syncslop to review the sync status.'),
        'waiting': ('Sync waiting', 'Waiting for the devices or connection. Completion is not confirmed.'),
        'paused': ('Sync paused', 'Open Syncslop to resume syncing.'),
        'unknown': ('Sync status unavailable', 'Cannot confirm current sync progress. Check the private connection.'),
    }[status['state']]
    if status['state'] in ('syncing', 'retrying'):
        detail += ' Pending checks: {}; retrying paths: {}.'.format(status['pending_checks'], status['retrying_paths'])
    return title, detail


class DesktopNotifier:
    """One expiring notification slot; notify-send is optional and bounded."""
    def __init__(self):
        self.notification_id = None

    def send(self, title, detail, urgency, progress=False):
        try:
            command = shutil.which('notify-send')
            if not command:
                return False
            args = [command, '--app-name=Syncslop', '--icon=folder-sync', '--print-id',
                    '--urgency=' + urgency, '--expire-time=' + ('65000' if progress else '10000'),
                    '--hint=string:x-canonical-private-synchronous:syncslop-sync',
                    '--hint=boolean:transient:true', '--hint=boolean:suppress-sound:true']
            if self.notification_id is not None:
                args += ['--replace-id=' + str(self.notification_id)]
            result = subprocess.run(args + ['--', title, detail], env=desktop_environment(),
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                                    timeout=3, check=True)
            identifier = result.stdout.strip()
            if not identifier.isascii() or not identifier.isdigit() or not 0 < int(identifier) <= 0xffffffff:
                return False
            self.notification_id = int(identifier)
            return True
        except (OSError, ValueError, subprocess.SubprocessError):
            return False


class SyncNotifications:
    """Coalesce progress, failures and recovery, including flapping connections."""
    def __init__(self, desktop, clock=time.monotonic):
        self.desktop, self.clock = desktop, clock
        self.previous = None
        self.pending = None
        self.dirty = False
        self.last_emit = self.last_normal = float('-inf')

    def update(self, status):
        state, now = status['state'], self.clock()
        title, detail = sync_status_text(status)
        changed = state != self.previous
        if changed:
            self.dirty = self.previous is not None
            self.pending = None
            if state in ('attention', 'retrying'):
                self.pending = title
            elif state == 'up_to_date' and self.previous in ('syncing', 'retrying'):
                self.pending = 'Sync complete'
            elif state in ('syncing', 'up_to_date') and self.previous in ('attention', 'unknown', 'waiting', 'paused'):
                self.pending = 'Sync resumed' if state == 'syncing' else 'Sync status restored'
        self.previous = state
        if now - self.last_emit < 60:
            return
        normal = self.pending is not None and now - self.last_normal >= 120
        # Initial success and persistent idle/offline states stay silent.
        if not normal and not (state in ('syncing', 'retrying') or self.dirty or self.pending):
            return
        self.last_emit = now  # Throttle failed notification attempts too.
        self.dirty = False
        if normal:
            self.last_normal = now
        if self.desktop.send(self.pending if normal else title, detail, 'normal' if normal else 'low',
                             progress=not normal and state in ('syncing', 'retrying')) and normal:
            self.pending = None


class SyncStatusClient:
    def __init__(self, settings, notifications=None, exchange=None, wall_clock=time.time):
        if exchange is None and (not isinstance(settings, dict) or
                                 any(not isinstance(settings.get(key), str) or not settings[key]
                                     for key in ('server', 'token'))):
            raise ValueError('Sync status needs reporter credentials')
        self.exchange = exchange or (lambda value: post(settings['server'], '/api/sync-status', value, settings['token']))
        self.notifications, self.wall_clock = notifications, wall_clock
        self.status = unavailable_sync_status()

    def tick(self):
        try:
            self.status = checked_sync_status(self.exchange({}), self.wall_clock())
        except (OSError, ValueError, TypeError, http.client.HTTPException):
            self.status = unavailable_sync_status()
        if self.notifications is not None:
            self.notifications.update(self.status)
        return self.status


def sync_status_worker(config, stop=None):
    stop = stop if stop is not None else threading.Event()
    notifications = SyncNotifications(DesktopNotifier())
    previous = None
    while not stop.is_set():
        started = time.monotonic()
        try:
            settings = json.loads(Path(config).read_bytes())
            if not isinstance(settings, dict):
                raise ValueError('Invalid reporter settings')
            if settings.get('device', 'laptop') != 'laptop':
                return
            status = SyncStatusClient(settings, notifications).tick()
        except (OSError, ValueError, KeyError, TypeError):
            status = unavailable_sync_status()
            notifications.update(status)
        title, _ = sync_status_text(status)
        if title != previous:
            print(title, flush=True)
            previous = title
        stop.wait(max(0, STATUS_INTERVAL - (time.monotonic() - started)))


def print_sync_status(config):
    try:
        settings = json.loads(config.read_bytes())
        status = SyncStatusClient(settings).tick()
    except (OSError, ValueError, KeyError, TypeError):
        status = unavailable_sync_status()
    print('\n'.join(sync_status_text(status)))
    if status['sampled_at'] is not None:
        print('Sample age: {} seconds'.format(max(0, int(time.time() - status['sampled_at']))))
    if status['last_success_at'] is not None:
        print('Last successful sync (historical): ' + time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime(status['last_success_at'])))


class DesktopClipboard:
    """Bounded text-only clipboard access; no shell or selection polling."""
    def __init__(self):
        self.env = desktop_environment()
        if self.env.get('WAYLAND_DISPLAY') and shutil.which('wl-paste') and shutil.which('wl-copy'):
            self.read_command = ['wl-paste', '--no-newline', '--type', 'text']
            self.write_command = ['wl-copy', '--type', 'text/plain;charset=utf-8']
        elif self.env.get('DISPLAY') and shutil.which('xclip'):
            self.read_command = ['xclip', '-selection', 'clipboard', '-out']
            self.write_command = ['xclip', '-selection', 'clipboard', '-in']
        else:
            raise ValueError('Clipboard needs wl-clipboard on Wayland or xclip on X11 and a desktop session')

    def read(self):
        # The reader runs in a helper thread; bound both bytes and wall time.
        process = subprocess.Popen(self.read_command, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, env=self.env)
        timer = threading.Timer(2, process.kill)
        timer.start()
        try:
            body = process.stdout.read(8193)
            if len(body) > 8192:
                return None
            process.wait(timeout=2)
            if process.returncode or not body or b'\0' in body:
                return None
            return body.decode('utf-8', errors='strict')
        except (UnicodeError, subprocess.TimeoutExpired):
            return None
        finally:
            timer.cancel()
            if process.poll() is None:
                process.kill()
            process.wait()
            process.stdout.close()

    def write(self, text):
        body = text.encode('utf-8')
        if not 0 < len(body) <= 8192 or b'\0' in body:
            raise ValueError('Invalid clipboard text')
        subprocess.run(self.write_command, input=body, env=self.env,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=2, check=True)


class ClipboardClient:
    def __init__(self, settings, desktop, exchange=None, clock=time.monotonic):
        self.settings, self.desktop, self.clock = settings, desktop, clock
        self.exchange = exchange or (lambda value: post(settings['server'], '/api/clipboard', value, settings['token']))
        self.after = ''
        self.last = None
        self.active = False
        self.pending = None
        self.pending_at = 0

    def tick(self, enabled=True):
        if not enabled:
            self.active, self.pending, self.last = False, None, None
        if self.pending and self.clock() - self.pending_at >= 120:
            self.pending = None
        value = None
        if enabled and self.active:
            value = self.desktop.read()
            if value != self.last:
                self.last = value
                self.pending = ({'id': uuid.uuid4().hex, 'text': value} if value is not None else None)
                self.pending_at = self.clock()
        request = {'enabled': enabled, 'after': self.after}
        if self.pending:
            request['publish'] = self.pending
        response = self.exchange(request)
        if response.get('accepted'):
            self.pending = None
        available = enabled and response.get('peer_enabled', False)
        if available and not self.active:
            # Never broadcast clipboard contents that predate enabling sharing.
            self.last = self.desktop.read()
        if not available:
            self.pending = None
        self.active = available
        item = response.get('item')
        if available and item:
            text = item['text']
            # A local copy made during the network request takes priority.
            current = self.desktop.read()
            if current == self.last:
                self.desktop.write(text)
                self.last = text
            self.after = item['id']
        return 'Clipboard connected' if available else 'Waiting for clipboard sharing on phone'


def clipboard_worker(config):
    desktop = client = None
    last_status = None
    while True:
        try:
            settings = json.loads(Path(config).read_bytes())
            if settings.get('device', 'laptop') != 'laptop':
                return
            if desktop is None:
                desktop = DesktopClipboard()
                client = ClipboardClient(settings, desktop)
            status = client.tick(settings.get('clipboard_enabled', True))
        except (OSError, ValueError, KeyError, subprocess.SubprocessError):
            # Do not log clipboard contents, credentials, or raw server responses.
            status = 'Clipboard unavailable: check desktop tools and private connection'
        if status != last_status:
            print(status, flush=True)
            last_status = status
        threading.Event().wait(2)


def run(config):
    settings = json.loads(Path(config).read_bytes())
    if settings.get('device', 'laptop') == 'laptop':
        threading.Thread(target=sync_status_worker, args=(config,), daemon=True).start()
        threading.Thread(target=clipboard_worker, args=(config,), daemon=True).start()
    collector = Collector()
    updater = CompanionUpdater(settings['server'], config)
    manager = None
    while True:
        try:
            post(settings['server'], '/api/report', collector.sample(Path.home()), settings['token'])
        except (OSError, ValueError) as error:
            print('Resource report deferred: ' + str(error), flush=True)
        try:
            updater.check()
        except (OSError, ValueError) as error:
            print('Companion update deferred: ' + str(error), flush=True)
        try:
            if manager is None:
                manager = DeviceManager('laptop', settings['server'])
            manager.ensure_ready()
            result = post(settings['server'], '/api/management/report', manager.probe(), settings['token'])
            if result.get('command'):
                manager.execute(result['command'])
                post(settings['server'], '/api/management/report', manager.probe(), settings['token'])
                if manager.state.pop('restart_reporter', False):
                    manager.save()
                    subprocess.run(['systemctl', '--user', 'restart', 'syncslop-reporter.service'], check=True, timeout=30)
        except (OSError, ValueError) as error:
            print('Management connection deferred: ' + str(error), flush=True)
        time.sleep(60)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', action='store_true')
    parser.add_argument('--config', type=Path, default=Path.home() / '.config/syncslop-reporter/config.json')
    parser.add_argument('--dashboard', action='store_true')
    parser.add_argument('--status', action='store_true', help='Print live sync status without desktop notifications')
    args = parser.parse_args()
    if args.status:
        print_sync_status(args.config)
        return
    if args.run:
        run(args.config)
        return
    if args.dashboard:
        dashboard(json.loads(args.config.read_bytes()))
        return
    bundle = Path(sys.argv[0]).resolve()
    try:
        setup = json.loads((bundle.parent / 'setup.json').read_bytes())
        settings = install(bundle, setup)
        dashboard(settings)
    except Exception as error:
        try:
            import gi
            gi.require_version('Gtk', '3.0')
            from gi.repository import Gtk
            dialog = Gtk.MessageDialog(message_type=Gtk.MessageType.ERROR,
                buttons=Gtk.ButtonsType.CLOSE, text='Syncslop setup could not finish')
            dialog.format_secondary_text(str(error) + '\nCheck the private network and retry setup.')
            dialog.run()
            dialog.destroy()
        except (ImportError, ValueError):
            raise SystemExit('Install Python GObject and WebKitGTK 4.1 to open Syncslop.') from error


if __name__ == '__main__':
    main()
