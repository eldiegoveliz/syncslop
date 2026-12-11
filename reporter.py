#!/usr/bin/env python3
"""Click-to-install Linux reporter and its independent background worker."""
import argparse
import ast
import hashlib
import html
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
import urllib.request
import zipfile
import zlib

from resource_report import Collector
from device_manager import DeviceManager, FILES, MANAGED_VERSION, fetch, public_key, verify_release


UPDATE_INTERVAL = 60 * 60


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


def diagnostics_allowed(config, settings):
    try:
        current = json.loads(Path(config).read_bytes())
        return (isinstance(current, dict) and bool(settings.get('server')) and bool(settings.get('token'))
                and current.get('server') == current.get('diagnostic_server') == settings['server']
                and current.get('token') == settings['token'])
    except (OSError, ValueError):
        return False


def run(config):
    settings = json.loads(Path(config).read_bytes())
    device = settings.get('device', 'laptop')
    if device not in ('laptop', 'phone'):
        raise ValueError('Unknown reporter device')
    collector = None
    updater = CompanionUpdater(settings['server'], config)
    manager = None
    while True:
        try:
            if diagnostics_allowed(config, settings):
                if collector is None:
                    collector = Collector()
                report = collector.sample(Path.home(), platform='android' if device == 'phone' else 'linux')
                if diagnostics_allowed(config, settings):
                    post(settings['server'], '/api/report', report, settings['token'])
            else:
                collector = None
        except (OSError, ValueError) as error:
            print('Resource report deferred: ' + str(error), flush=True)
        try:
            updater.check()
        except (OSError, ValueError) as error:
            print('Companion update deferred: ' + str(error), flush=True)
        try:
            if manager is None:
                manager = DeviceManager(device, settings['server'])
            manager.ensure_ready()
            if diagnostics_allowed(config, settings):
                result = post(settings['server'], '/api/management/report', manager.probe(), settings['token'])
                if result.get('command') and diagnostics_allowed(config, settings):
                    manager.execute(result['command'])
                    if diagnostics_allowed(config, settings):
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
    parser.add_argument('--config', type=Path)
    parser.add_argument('--dashboard', action='store_true')
    parser.add_argument('--telemetry', choices=['on', 'off'], help='Send diagnostic reports to the paired private dashboard')
    args = parser.parse_args()
    if args.telemetry:
        path = args.config or Path.home() / '.config/syncslop-reporter/config.json'
        settings = json.loads(path.read_bytes())
        if args.telemetry == 'on':
            settings['diagnostic_server'] = settings['server']
        else:
            settings.pop('diagnostic_server', None)
        atomic_config(path, settings)
        print('Private dashboard diagnostics ' + args.telemetry)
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
