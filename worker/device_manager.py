#!/usr/bin/env python3
"""Local, defined sync operations; never accepts a shell command from the server."""
import argparse
import ast
import base64
import fcntl
import hashlib
import hmac
import io
import json
import os
from pathlib import Path
import pkgutil
import re
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
import uuid
import zipfile

FILES = {'device_agent.py', 'cloud.py', 'bridge_client.py', 'local_trash.py',
         'device_manager.py', 'reporter.py', 'resource_report.py', 'release_key.json', '__main__.py'}
LAPTOP_UNITS = ('bridge-agent.service', 'bridge-agent-laptop.service')
MANAGED_VERSION = 33


def atomic(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    with open(temporary, 'w') as output:
        os.chmod(temporary, 0o600)
        json.dump(value, output)
        output.flush()
        os.fsync(output.fileno())
    os.replace(temporary, path)


def public_key():
    if 'SYNCSLOP_RELEASE_KEY' in globals():
        return SYNCSLOP_RELEASE_KEY
    try:
        embedded = pkgutil.get_data('device_manager', 'release_key.json')
    except OSError as error:
        # zipimport reports a missing archive member as OSError(0, '').
        if not isinstance(error, FileNotFoundError) and error.errno != 0:
            raise
        embedded = None
    if embedded is not None:
        return json.loads(embedded)
    external = os.environ.get('SYNCSLOP_RELEASE_PUBLIC_KEY')
    if external:
        return json.loads(Path(external).read_bytes())
    raise ValueError('Configure an external release public key before using signed updates')


def verify_release(value, key=None):
    if not isinstance(value, dict) or set(value) != {'release', 'signature'}:
        raise ValueError('Invalid signed release')
    release = value['release']
    if not isinstance(release, dict) or set(release) != {'version', 'package', 'agent_version', 'download_path', 'bytes', 'sha256', 'created_at'}:
        raise ValueError('Invalid release metadata')
    if release['version'] != 1 or release['package'] != 'syncslop-agent' or release['download_path'] != '/download/agent.zip':
        raise ValueError('Unexpected sync release')
    if type(release['agent_version']) is not int or not 15 <= release['agent_version'] <= 100000:
        raise ValueError('Invalid sync release version')
    if type(release['bytes']) is not int or not 1 <= release['bytes'] <= 5 * 1024 * 1024:
        raise ValueError('Sync release is too large')
    if not re.fullmatch('[0-9a-f]{64}', str(release['sha256'])) or type(release['created_at']) is not int:
        raise ValueError('Invalid release digest')
    key = key or public_key()
    modulus, exponent = int(key['n'], 16), key['e']
    size = (modulus.bit_length() + 7) // 8
    signature = base64.b64decode(value['signature'], validate=True)
    if len(signature) != size or int.from_bytes(signature, 'big') >= modulus:
        raise ValueError('Release signature differs')
    digest = hashlib.sha256(json.dumps(release, sort_keys=True, separators=(',', ':')).encode()).digest()
    digest_info = bytes.fromhex('3031300d060960864801650304020105000420') + digest
    expected = b'\0\1' + b'\xff' * (size - len(digest_info) - 3) + b'\0' + digest_info
    actual = pow(int.from_bytes(signature, 'big'), exponent, modulus).to_bytes(size, 'big')
    if not hmac.compare_digest(actual, expected):
        raise ValueError('Release signature differs')
    return release


def fetch(server, path, limit):
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            raise ValueError('Unexpected redirect during sync update')
    with urllib.request.build_opener(NoRedirect).open(server.rstrip('/') + path, timeout=20) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError('Sync update response too large')
    return data


def agent_version(bundle):
    tree = ast.parse((Path(bundle) / 'device_agent.py').read_text())
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == 'AGENT_VERSION' for target in node.targets):
            return ast.literal_eval(node.value)
    raise ValueError('Sync agent version is missing')


def manager_version(code):
    for node in ast.parse(code).body:
        if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == 'MANAGED_VERSION' for target in node.targets):
            version = ast.literal_eval(node.value)
            if type(version) is int:
                return version
    raise ValueError('Sync manager version is missing')


def argv_for(pid):
    try:
        if Path('/proc/' + str(pid)).stat().st_uid != os.getuid():
            return []
        return [item.decode() for item in Path('/proc/' + str(pid) + '/cmdline').read_bytes().split(b'\0') if item]
    except (OSError, UnicodeError):
        return []


def bounded_record(path):
    if path.is_symlink():
        raise ValueError('Invalid diagnostic record')
    with open(path, 'rb') as source:
        raw = source.read(4097)
    if len(raw) > 4096:
        raise ValueError('Invalid diagnostic record')
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError('Invalid diagnostic record')
    return value


class DeviceManager:
    def __init__(self, device, server, home=None):
        if device not in ('laptop', 'phone'):
            raise ValueError('Unknown device')
        self.device, self.server = device, server
        self.home = Path(home or Path.home()).resolve()
        self.root = self.home / '.local/state/syncslop-manager'
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = self.root / 'local.json'
        self.state = json.loads(self.path.read_bytes()) if self.path.exists() else {}

    def save(self):
        atomic(self.path, self.state)

    def worker_work(self):
        argv = self.state['argv']
        return Path(argv[argv.index('--work') + 1]).expanduser()

    def trash_locks(self, collection):
        return self.worker_work() / 'collections' / collection / 'trash-locks'

    def health_rejection(self, pid, version, digest):
        try:
            health = bounded_record(self.worker_work() / 'worker-status.json')
        except FileNotFoundError:
            return 'missing'
        except OSError as error:
            number = error.errno
            return 'read errno ' + str(number) if type(number) is int and 0 <= number <= 4096 else 'read failed'
        except (ValueError, KeyError, IndexError, TypeError):
            return 'invalid'
        if (not {'pid', 'start_ticks', 'config_sha256', 'agent_version'} <= health.keys()
                or any(type(health[key]) is not int for key in ('pid', 'start_ticks', 'agent_version'))):
            return 'invalid'
        if health['pid'] != pid:
            return 'PID mismatch'
        try:
            ticks = int(Path('/proc/' + str(pid) + '/stat').read_text().rsplit(')', 1)[1].split()[19])
        except OSError as error:
            number = error.errno
            return 'process read errno ' + str(number) if type(number) is int and 0 <= number <= 4096 else 'process read failed'
        except (ValueError, IndexError):
            return 'invalid process identity'
        if health['start_ticks'] != ticks:
            return 'start ticks mismatch'
        if health['config_sha256'] != digest:
            return 'config mismatch'
        if health['agent_version'] != version:
            return 'version mismatch'
        return ''

    def running(self):
        expected = self.state.get('config')
        for entry in Path('/proc').iterdir():
            if not entry.name.isdigit():
                continue
            argv = argv_for(int(entry.name))
            if not any(Path(value).name == 'device_agent.py' for value in argv) or '--config' not in argv:
                continue
            try:
                config = Path(argv[argv.index('--config') + 1]).resolve()
                config.relative_to(self.home)
                value = json.loads(config.read_bytes())
                if value['device'] != self.device or (expected and str(config) != expected):
                    continue
                if not expected:
                    script = next(value for value in argv if Path(value).name == 'device_agent.py')
                    self.state.update(config=str(config), bundle=str(Path(script).resolve().parent),
                                      argv=argv, desired=True)
                    self.save()
                return int(entry.name)
            except (OSError, ValueError, KeyError, IndexError):
                continue
        return None

    def probe(self):
        error, folders, version, digest = self.state.get('bootstrap_error', ''), {}, None, None
        pid = self.running()
        available = bool(self.state.get('config'))
        if available:
            try:
                raw = Path(self.state['config']).read_bytes()
                config = json.loads(raw)
                digest = hashlib.sha256(raw).hexdigest()
                version = agent_version(self.state['bundle'])
                for name, item in config['collections'].items():
                    root = Path(item['root']).expanduser().resolve(strict=True)
                    usage = shutil.disk_usage(root)
                    trash = None
                    if item['mode'] == 'direct' and version >= 15:
                        directory = root.parent / 'trash'
                        summary = directory / '.syncslop' / name / 'status.json'
                        data = json.loads(summary.read_bytes()) if summary.exists() else {}
                        if data.get('root') == str(directory) and data.get('retention_days') == 30 and data.get('recovery') == 'peer-relay':
                            trash = {'root': str(directory), 'retention_days': 30,
                                     'entries': data.get('entries', 0), 'recovery': 'peer-relay'}
                    folders[name] = {'root': str(root), 'mode': item['mode'], 'exclude': item['exclude'],
                                     'trash': trash, 'disk_free_bytes': usage.free, 'disk_total_bytes': usage.total}
            except (OSError, ValueError, KeyError, TypeError) as exception:
                available = False
                error = str(exception)[:240]
        healthy = pid is not None
        if healthy and version is not None and version >= 15:
            healthy = not self.health_rejection(pid, version, digest)
        return {'version': 1, 'sampled_at': int(time.time()), 'available': available,
                'running': healthy, 'agent_version': version, 'config_sha256': digest,
                'collections': folders, 'last_result': self.state.get('last_result'), 'error': error}

    def ensure_ready(self):
        try:
            self.resume_interrupted()
        except Exception as error:
            self.state['bootstrap_error'] = str(error)[:240]
            self.save()
        report = self.probe()
        if report['available'] and (report['agent_version'] or 0) >= MANAGED_VERSION:
            failed = False
            try:
                if self.device == 'phone' and self.state.get('boot_ready') != 16:
                    self.install_startup()
                if self.state.get('desired') and not report['running'] and self.running() is None:
                    self.start()
            except Exception as error:
                failed = True
                self.state['bootstrap_error'] = str(error)[:240]
                self.save()
            if self.state.get('next_cleanup', 0) <= time.time():
                self.state['next_cleanup'] = time.time() + 3600
                try:
                    sys.path.insert(0, self.state['bundle'])
                    from local_trash import LocalTrash
                    for name, item in report['collections'].items():
                        if item['mode'] == 'direct':
                            root = Path(item['root'])
                            LocalTrash(root.parent / 'trash', name, root,
                                       lock_directory=self.trash_locks(name)).cleanup(force=True)
                except Exception as error:
                    failed = True
                    from device_agent import failure_identity
                    value = failure_identity(error)
                    detail = value['error']
                    if value['errno'] is not None:
                        detail += ' errno ' + str(value['errno'])
                    if value['module'] and value['line']:
                        detail += ' in ' + value['module'] + ':' + str(value['line'])
                    self.state['bootstrap_error'] = 'Local trash cleanup failed (' + detail + ')'
                self.save()
            if not failed and self.state.get('bootstrap_error'):
                current = self.probe()
                protected = all(item['mode'] != 'direct' or item.get('trash')
                                for item in current['collections'].values())
                if current['available'] and current['running'] and protected:
                    self.state.pop('bootstrap_error', None)
                    self.save()
            return
        if not report['available'] or self.state.get('next_bootstrap', 0) > time.time():
            return
        if globals().get('SYNCSLOP_LOCAL_UPDATES'):
            # The app carries a signed worker and installs it under the same lock.
            return
        self.state['next_bootstrap'] = time.time() + 300
        self.save()
        try:
            self.update()
            self.state.pop('bootstrap_error', None)
        except Exception as error:
            self.state['bootstrap_error'] = str(error)[:240]
        self.save()

    def phone_startup_path(self):
        directory = self.home / '.termux/boot'
        legacy = directory / '20-bridge-agent'
        # Keep supervising an existing owned worker through its original entry.
        if legacy.is_file() and not legacy.is_symlink():
            existing = legacy.read_bytes()
            if (('path=Path(' + repr(str(self.path)) + ')').encode() in existing
                    and b'--supervise' in existing):
                return legacy
        return directory / '20-syncslop-agent'

    def install_startup(self):
        if self.device != 'phone':
            return
        directory = self.home / '.termux/boot'
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        boot = self.phone_startup_path()
        if boot.is_symlink() or (boot.name == '20-syncslop-agent' and boot.exists()
                                 and '# Managed by Syncslop' not in boot.read_text()):
            raise ValueError('The Syncslop startup path is already in use')
        backup = self.root / 'boot-before-manager'
        if boot.exists() and not backup.exists():
            shutil.copy2(boot, backup)
        code = '#!' + sys.executable + '\n# Managed by Syncslop\nimport json,os,sys\nfrom pathlib import Path\n'
        code += 'path=Path(' + repr(str(self.path)) + ')\n'
        code += 'if path.exists():\n state=json.loads(path.read_bytes())\n'
        code += ' if state.get("desired") or state.get("resume"):\n'
        argv = [sys.executable, None, '--device', self.device, '--server', self.server, '--state-home', str(self.home), '--supervise']
        code += '  argv=' + repr(argv) + '\n  argv[1]=str(Path(state["bundle"])/"device_manager.py")\n  os.execv(sys.executable,argv)\n'
        temporary = boot.with_suffix('.new')
        with open(temporary, 'w') as output:
            output.write(code)
            output.flush()
            os.fsync(output.fileno())
        temporary.chmod(0o700)
        temporary.replace(boot)
        self.state['boot_ready'] = 16
        self.save()

    def laptop_unit(self):
        saved = self.state.get('unit')
        if saved in LAPTOP_UNITS:
            return saved
        pid = self.running()
        name = None
        if pid:
            groups = Path('/proc/' + str(pid) + '/cgroup').read_text().splitlines()
            name = next((part for group in groups for part in group.split('/') if part in LAPTOP_UNITS), None)
            if name is None:
                for candidate in LAPTOP_UNITS:
                    result = subprocess.run(['systemctl', '--user', 'show', candidate, '--property=MainPID', '--value'],
                                            check=False, capture_output=True, text=True, timeout=10)
                    if result.returncode == 0 and result.stdout.strip() == str(pid):
                        name = candidate
                        break
        else:
            for candidate in LAPTOP_UNITS:
                unit = self.home / '.config/systemd/user' / candidate
                if unit.is_file() and 'device_agent.py' in unit.read_text() and '--config' in unit.read_text():
                    name = candidate
                    break
        if name is None:
            raise ValueError('Could not identify the installed sync service; other services were left alone')
        self.state['unit'] = name
        self.save()
        return name

    def hold_restart(self, was_running):
        """Record before stopping that the worker must come back, even if this process dies."""
        if was_running:
            self.state['resume'] = True
            self.save()

    def release_restart(self):
        changed = self.state.pop('resume', None) is not None
        changed = self.state.pop('previous', None) is not None or changed
        if changed:
            self.save()

    def settle_candidate(self):
        """After an interrupted switch, keep the new worker if it runs, else go back to the last good one."""
        try:
            if self.running() is None:
                self.start()
            healthy = self.probe()['running']
        except Exception:
            healthy = False
        if healthy:
            self.release_restart()
            return
        try:
            self.stop()
        except Exception:
            pass
        previous = self.state.pop('previous')
        unit = previous.pop('unit', None)
        self.state.update(previous)
        self.state['resume'] = True
        self.save()
        if self.device == 'phone':
            self.install_startup()
        elif unit is not None:
            (self.home / '.config/systemd/user' / self.laptop_unit()).write_text(unit)
            subprocess.run(['systemctl', '--user', 'daemon-reload'], check=True, capture_output=True, timeout=15)
        self.start()
        self.release_restart()

    def resume_interrupted(self):
        """Finish a restart an interrupted update or settings change left undone.

        Only a worker that was running or meant to run carries the mark, so a
        paused worker stays paused. A switch that died before its new worker was
        confirmed falls back to the last good worker kept on disk. Call with the
        manager lock held.
        """
        if self.state.get('previous') and (self.state.get('resume') or self.state.get('desired')):
            self.settle_candidate()
            return True
        if not self.state.get('resume'):
            return False
        if self.running() is None:
            self.start()
        elif not self.state.get('desired'):
            self.state['desired'] = True
        self.state.pop('resume', None)
        self.save()
        return True

    def stop(self):
        pid = self.running()
        self.state['desired'] = False
        self.save()
        if self.device == 'laptop':
            subprocess.run(['systemctl', '--user', 'disable', '--now', self.laptop_unit()],
                           check=True, capture_output=True, timeout=30)
        else:
            wrapper = self.home / '.local/state/bridge-agent/agent.pid'
            if wrapper.exists():
                old = int(wrapper.read_text().strip())
                argv = argv_for(old)
                if any(Path(item).name == 'termux-agent-run' for item in argv):
                    os.kill(old, signal.SIGTERM)
            supervisor = self.root / 'supervisor.pid'
            if supervisor.exists():
                old = int(supervisor.read_text().strip())
                argv = argv_for(old)
                if '--supervise' in argv and any(Path(item).name == 'device_manager.py' for item in argv):
                    os.kill(old, signal.SIGTERM)
            if pid and self.running() == pid:
                try:
                    os.kill(pid, signal.SIGINT)
                except ProcessLookupError:
                    pass
        deadline = time.monotonic() + 20
        while self.running() and time.monotonic() < deadline:
            time.sleep(.2)
        if self.running():
            raise ValueError('Sync did not stop cleanly; update or settings were not applied')
        child = getattr(self, 'supervisor_process', None)
        if child is not None:
            child.wait(timeout=10)
            self.supervisor_process = None

    def runner(self):
        bundled = Path(self.state['bundle']) / 'device_manager.py'
        if (bundled.is_file() and not bundled.is_symlink()
                and manager_version(bundled.read_text()) >= MANAGED_VERSION):
            return bundled
        directory = self.home / '.local/share/syncslop-manager'
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        source = globals().get('SYNCSLOP_MANAGER_SOURCE')
        if source is None:
            source = pkgutil.get_data('device_manager', 'device_manager.py').decode()
        (directory / 'device_manager.py').write_text(source)
        atomic(directory / 'release_key.json', public_key())
        return directory / 'device_manager.py'

    def startup_diagnostic(self, since):
        try:
            value = bounded_record(self.worker_work() / 'worker-failure.json')
            if (value.get('agent_version') != agent_version(self.state['bundle'])
                    or value.get('config_sha256') != hashlib.sha256(Path(self.state['config']).read_bytes()).hexdigest()
                    or type(value.get('sampled_at')) is not int
                    or not since - 1 <= value['sampled_at'] <= time.time() + 60):
                return ''
            kind = value.get('error')
            if kind not in {'AgentError', 'CloudError', 'TrashError', 'ClientError', 'PermissionError',
                    'FileNotFoundError', 'FileExistsError', 'NotADirectoryError', 'IsADirectoryError', 'OSError', 'ValueError', 'TypeError', 'KeyError', 'RuntimeError',
                    'ImportError', 'ModuleNotFoundError', 'OperationalError', 'Exception'}:
                return ''
            text = kind
            number = value.get('errno')
            if type(number) is int and 0 <= number <= 4096:
                text += ' errno ' + str(number)
            module, line = value.get('module'), value.get('line')
            if module in {'device_agent.py', 'device_manager.py', 'cloud.py', 'local_trash.py', 'bridge_client.py'} and type(line) is int and 0 < line <= 100000:
                text += ' in ' + module + ':' + str(line)
            return text
        except (OSError, ValueError, KeyError, IndexError, TypeError):
            return ''

    def startup_details(self, since):
        """Describe the real candidate and health gate using approved fields only."""
        pid, phase = self.running(), 'unknown'
        try:
            version = agent_version(self.state['bundle'])
            digest = hashlib.sha256(Path(self.state['config']).read_bytes()).hexdigest()
        except (OSError, ValueError, KeyError, TypeError):
            return 'worker not observed, phase unknown, health invalid'
        try:
            value = bounded_record(self.worker_work() / 'worker-startup.json')
            marker_pid, marker_ticks = value.get('pid'), value.get('start_ticks')
            valid = (value.get('agent_version') == version and value.get('config_sha256') == digest
                and type(value.get('sampled_at')) is int and since - 1 <= value['sampled_at'] <= time.time() + 60
                and type(marker_pid) is int and 0 < marker_pid <= 2147483647
                and type(marker_ticks) is int and 0 <= marker_ticks <= 18446744073709551615
                and value.get('phase') in {'initializing', 'collections', 'watcher', 'index', 'initialized', 'ready'})
            if valid:
                if pid is None:
                    pid, phase = marker_pid, value['phase']
                elif marker_pid == pid:
                    ticks = int(Path('/proc/' + str(pid) + '/stat').read_text().rsplit(')', 1)[1].split()[19])
                    if marker_ticks == ticks:
                        phase = value['phase']
        except (OSError, ValueError, KeyError, IndexError, TypeError):
            pass
        health = self.health_rejection(pid, version, digest)
        if pid is None:
            candidate = 'worker not observed'
        else:
            alive = self.running() == pid
            candidate = 'worker pid ' + str(pid) + (' alive' if alive else ' dead')
            if not alive and not health:
                health = 'worker dead'
        return candidate + ', phase ' + phase + ', health ' + (health or 'valid')

    def startup_context(self, since):
        return '; '.join(filter(None, (self.startup_diagnostic(since), self.startup_details(since))))

    def start(self):
        if not self.state.get('config'):
            raise ValueError('Connect the existing sync worker before starting it')
        self.state['desired'] = True
        self.save()
        if self.running():
            return
        started_at = time.time()
        if self.device == 'laptop':
            subprocess.run(['systemctl', '--user', 'enable', '--now', self.laptop_unit()],
                           check=True, capture_output=True, timeout=30)
        else:
            log = open(self.root / 'supervisor.log', 'ab')
            try:
                self.supervisor_process = subprocess.Popen([sys.executable, str(self.runner()), '--device', self.device,
                                  '--server', self.server, '--state-home', str(self.home), '--supervise'], stdin=subprocess.DEVNULL,
                                 stdout=log, stderr=log, start_new_session=True)
            finally:
                log.close()
        deadline = time.monotonic() + 30
        while not self.probe()['running'] and time.monotonic() < deadline:
            child = getattr(self, 'supervisor_process', None)
            if child is not None and child.poll() is not None:
                diagnostic = self.startup_context(started_at)
                raise ValueError('Sync supervisor exited before startup (code ' + str(child.returncode) +
                                 (', ' + diagnostic if diagnostic else '') + ')')
            time.sleep(.2)
        if not self.probe()['running']:
            diagnostic = self.startup_context(started_at)
            raise ValueError('Sync did not start' + (' (' + diagnostic + ')' if diagnostic else '') + '. Check its resource and management status.')

    def update(self):
        if globals().get('SYNCSLOP_LOCAL_UPDATES'):
            # The app installs its signed worker under the manager lock; never race it from the server.
            raise ValueError('This phone gets worker updates from the Syncslop app')
        current = agent_version(self.state['bundle'])
        metadata = json.loads(fetch(self.server, '/api/agent-update', 16384))
        release = verify_release(metadata)
        if release['agent_version'] <= current:
            return
        data = fetch(self.server, release['download_path'], release['bytes'])
        self.install_release(metadata, data)

    def install_release(self, metadata, data):
        """Install a signed worker release from bytes, with every check and rollback of a server update."""
        release = verify_release(metadata)
        if release['agent_version'] <= agent_version(self.state['bundle']):
            return False
        if len(data) != release['bytes'] or hashlib.sha256(data).hexdigest() != release['sha256']:
            raise ValueError('Sync update hash differs')
        target = self.home / '.local/share/syncslop/agent/releases' / (str(release['agent_version']) + '-' + release['sha256'][:16])
        if target.exists():
            shutil.rmtree(target)
        target.mkdir(parents=True, mode=0o700)
        with zipfile.ZipFile(io.BytesIO(data)) as bundle:
            names = [item.filename for item in bundle.infolist()]
            if set(names) != FILES or len(names) != len(FILES) or sum(item.file_size for item in bundle.infolist()) > 10 * 1024 * 1024:
                raise ValueError('Unexpected files in sync update')
            for item in bundle.infolist():
                if item.is_dir() or (item.external_attr >> 16) & 0o170000 not in (0, 0o100000):
                    raise ValueError('Unexpected sync update file type')
                path = target / item.filename
                path.write_bytes(bundle.read(item))
                path.chmod(0o600)
        if agent_version(target) != release['agent_version'] or json.loads((target / 'release_key.json').read_bytes()) != public_key():
            raise ValueError('Sync update identity differs')
        # Establish recovery storage before stopping the existing worker.
        sys.path.insert(0, str(target))
        try:
            from local_trash import LocalTrash
            from cloud import CloudError
            configuration = json.loads(Path(self.state['config']).read_bytes())
            for name, item in configuration['collections'].items():
                if item['mode'] != 'direct':
                    continue
                try:
                    root = Path(item['root']).expanduser().resolve(strict=True)
                    LocalTrash(root.parent / 'trash', name, root,
                               lock_directory=self.trash_locks(name))
                except (OSError, ValueError, CloudError) as error:
                    kind = type(error).__name__
                    if kind not in {'PermissionError', 'FileExistsError', 'NotADirectoryError', 'FileNotFoundError', 'TrashError', 'CloudError', 'OSError', 'ValueError'}:
                        kind = 'Exception'
                    number = getattr(error, 'errno', None)
                    detail = kind + (' errno ' + str(number) if type(number) is int and 0 <= number <= 4096 else '')
                    raise ValueError('Local trash setup failed for ' + name + ' (' + detail + ')') from error
        finally:
            sys.path.pop(0)
        was_running = self.running() is not None or bool(self.state.get('desired'))
        unit = self.home / '.config/systemd/user' / self.laptop_unit() if self.device == 'laptop' else None
        old_state = dict(self.state)
        old_unit = unit.read_bytes() if unit is not None and unit.exists() else None
        boot = self.phone_startup_path()
        old_boot = boot.read_bytes() if self.device == 'phone' and boot.exists() else None
        # Keep the last good worker on disk until the new one is confirmed running.
        previous = {name: old_state[name] for name in ('bundle', 'config', 'argv')}
        if old_unit is not None:
            previous['unit'] = old_unit.decode()
        self.state['previous'] = previous
        if was_running:
            self.state['resume'] = True
        self.save()
        self.stop()
        try:
            config = self.home / '.config/syncslop-agent/config.json'
            config.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            if Path(self.state['config']).resolve() != config.resolve():
                shutil.copy2(self.state['config'], config)
            config.chmod(0o600)
            argv = list(self.state['argv'])
            for index, item in enumerate(argv):
                if Path(item).name == 'device_agent.py':
                    argv[index] = str(target / 'device_agent.py')
            argv[argv.index('--config') + 1] = str(config)
            self.state.update(bundle=str(target), config=str(config), argv=argv)
            self.save()
            if self.device == 'phone':
                self.install_startup()
            if self.device == 'laptop':
                quote = lambda value: '"' + value.replace('\\', '\\\\').replace('"', '\\"').replace('%', '%%') + '"'
                if unit.exists():
                    shutil.copy2(unit, self.root / ('unit-before-' + str(int(time.time()))))
                unit.write_text('[Unit]\nDescription=Syncslop sync worker\nAfter=network-online.target\n[Service]\nType=simple\nEnvironment=PYTHONDONTWRITEBYTECODE=1\nExecStart=' + ' '.join(quote(item) for item in argv) + '\nRestart=always\nRestartSec=5\nKillSignal=SIGINT\nTimeoutStopSec=20\nNice=5\n[Install]\nWantedBy=default.target\n')
                subprocess.run(['systemctl', '--user', 'daemon-reload'], check=True, capture_output=True, timeout=15)
            if was_running:
                self.start()
            self.release_restart()
        except Exception as failure:
            try:
                self.stop()
            except Exception:
                pass
            self.state = old_state
            if was_running:
                self.state['resume'] = True
            self.save()
            if self.device == 'phone':
                if old_boot is not None:
                    boot.write_bytes(old_boot)
                    boot.chmod(0o700)
                else:
                    boot.unlink(missing_ok=True)
            if old_unit is not None:
                unit.write_bytes(old_unit)
                subprocess.run(['systemctl', '--user', 'daemon-reload'], check=True, capture_output=True, timeout=15)
            if was_running:
                try:
                    self.start()
                except Exception as rollback:
                    raise ValueError('Sync update failed and the old worker needs a restart: ' + str(rollback)) from failure
            self.release_restart()
            raise
        return True

    def settings(self, args):
        if set(args) != {'expected_config', 'collections'}:
            raise ValueError('Invalid folder settings')
        path = Path(self.state['config'])
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != args['expected_config']:
            raise ValueError('Folder settings changed. Refresh and review again.')
        config = json.loads(raw)
        for name, changes in args['collections'].items():
            if name not in config['collections'] or set(changes) != {'root', 'exclude'}:
                raise ValueError('Change an existing synced folder')
            root = Path(changes['root']).expanduser().resolve(strict=True)
            if not root.is_dir() or self.home / '.ssh' == root or self.home / '.ssh' in root.parents:
                raise ValueError('Choose an existing folder outside SSH credentials')
            config['collections'][name].update(root=str(root), exclude=changes['exclude'])
        candidate = self.root / 'candidate.json'
        atomic(candidate, config)
        sys.path.insert(0, self.state['bundle'])
        from device_agent import load_config
        parsed = load_config(candidate)
        from local_trash import LocalTrash
        for name, item in parsed['collections'].items():
            if item['mode'] == 'direct':
                root = Path(item['root']).resolve(strict=True)
                LocalTrash(root.parent / 'trash', name, root,
                           lock_directory=self.trash_locks(name))
        # Validate root/work/trash relationships without starting any transfer.
        roots = [Path(item['root']).resolve(strict=True) for item in parsed['collections'].values()]
        work = Path(self.state['argv'][self.state['argv'].index('--work') + 1]).expanduser().resolve()
        private = [self.root, self.home / '.ssh', self.home / '.local/share/syncslop',
                   self.home / '.local/share/syncslop-manager', self.home / '.local/share/syncslop-reporter',
                   self.home / '.termux/boot', self.home / '.config/systemd/user',
                   self.home / '.config/syncslop-agent', self.home / '.config/syncslop-reporter',
                   Path(self.state['bundle']), path, work]
        if '--key' in self.state['argv']:
            private.append(Path(self.state['argv'][self.state['argv'].index('--key') + 1]).expanduser())
        for root in roots:
            for protected in private:
                protected = protected.resolve()
                if root == protected or root in protected.parents or protected in root.parents:
                    raise ValueError('Synced folders must be separate from Syncslop code, credentials, and state')
        if any(left == right or left in right.parents or right in left.parents for index, left in enumerate(roots) for right in roots[index + 1:]):
            raise ValueError('Synced folders must not overlap')
        was_running = self.running() is not None
        self.hold_restart(was_running)
        self.stop()
        try:
            shutil.copy2(path, self.root / ('config-before-' + str(int(time.time())) + '.json'))
            atomic(path, config)
            if was_running:
                self.start()
            self.release_restart()
        except Exception as failure:
            self.stop()
            path.write_bytes(raw)
            path.chmod(0o600)
            if was_running:
                try:
                    self.start()
                except Exception as rollback:
                    raise ValueError('Folder change failed and the previous sync worker needs a restart: ' + str(rollback)) from failure
            self.release_restart()
            raise
        finally:
            candidate.unlink(missing_ok=True)

    def execute(self, command):
        if not isinstance(command, dict) or set(command) != {'id', 'action', 'args', 'requested_at', 'expires_at'}:
            raise ValueError('Invalid operation')
        if not re.fullmatch('[0-9a-f]{32}', str(command['id'])) or type(command['expires_at']) is not int or not time.time() < command['expires_at'] <= command['requested_at'] + 7200:
            raise ValueError('Operation expired')
        if command['id'] == (self.state.get('last_result') or {}).get('id'):
            return
        result = {'id': command['id'], 'ok': False, 'error': ''}
        try:
            if not self.probe()['available']:
                raise ValueError('Connect the existing sync worker first')
            action, args = command['action'], command['args']
            if action == 'settings':
                self.settings(args)
            elif args:
                raise ValueError('This operation cannot run extra commands')
            elif action == 'start':
                self.start()
                self.release_restart()
            elif action == 'stop':
                # A deliberate stop overrides a restart an interrupted operation left pending.
                self.state.pop('resume', None)
                self.stop()
            elif action == 'restart':
                self.hold_restart(True)
                self.stop()
                self.start()
                self.release_restart()
            elif action == 'update':
                self.update()
            else:
                raise ValueError('Unknown operation')
            result['ok'] = True
        except Exception as error:
            result['error'] = str(error)[:240]
        self.state['last_result'] = result
        self.save()

    def supervise(self):
        lock = open(self.root / 'supervisor.lock', 'a+')
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        state = json.loads(self.path.read_bytes())
        if state.get('resume') and not state.get('desired'):
            # Started at boot after an update or settings change died between stop and start.
            # A live operation holds the manager lock and restarts the worker itself.
            with open(self.root / 'manager.lock', 'a+') as guard:
                try:
                    fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    return
                state['desired'] = True
                state.pop('resume', None)
                self.state = state
                self.save()
        (self.root / 'supervisor.pid').write_text(str(os.getpid()))
        child = None
        def stop(_signal, _frame):
            if child and child.poll() is None:
                os.killpg(child.pid, signal.SIGINT)
            raise SystemExit(0)
        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)
        try:
            while True:
                self.state = json.loads(self.path.read_bytes())
                if not self.state.get('desired'):
                    break
                log = self.root / 'agent.log'
                if log.exists() and log.stat().st_size > 5 * 1024 * 1024:
                    with open(log, 'rb') as source:
                        source.seek(-2 * 1024 * 1024, os.SEEK_END)
                        tail = source.read()
                    log.write_bytes(tail)
                with open(log, 'ab') as output:
                    try:
                        child = subprocess.Popen(self.state['argv'], stdin=subprocess.DEVNULL, stdout=output, stderr=output, start_new_session=True)
                    except OSError as error:
                        from device_agent import startup_failure
                        work = Path(self.state['argv'][self.state['argv'].index('--work') + 1]).expanduser()
                        startup_failure(work, self.state['config'], error)
                        raise
                    child.wait()
                time.sleep(5)
        finally:
            (self.root / 'supervisor.pid').unlink(missing_ok=True)


def install_local(device, server, metadata, data, home=None):
    """Install a signed worker the app carries, without the server.

    Nothing is installed unless a managed worker already exists. The caller's
    trusted key verifies the release exactly as for a server update; folders,
    config, pairing and the paused or running choice are kept, and a failed
    start restores the previous worker.
    """
    manager = DeviceManager(device, server, home)
    with open(manager.root / 'manager.lock', 'a+') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {'result': 'busy'}
        try:
            manager.resume_interrupted()
        except Exception:
            # A failed recovery must not block a newer worker; installing it restarts the worker.
            pass
        before = manager.probe()
        if not before['available'] or not manager.state.get('bundle'):
            return {'result': 'absent'}
        release = verify_release(metadata)
        current = before['agent_version'] or 0
        if release['agent_version'] <= current:
            return {'result': 'current', 'agent_version': current, 'running': before['running'],
                    'desired': bool(manager.state.get('desired'))}
        desired = bool(manager.state.get('desired'))
        manager.install_release(metadata, data)
        after = manager.probe()
        if desired and not after['running']:
            manager.start()
            after = manager.probe()
        return {'result': 'installed', 'previous_version': current, 'agent_version': after['agent_version'],
                'running': after['running'], 'desired': bool(manager.state.get('desired'))}


def manager_for(device, server, home=None):
    manager = DeviceManager(device, server, home)
    bundle = Path(manager.state.get('bundle', '/'))
    try:
        bundle.resolve().relative_to(manager.home / '.local/share/syncslop/agent/releases')
    except ValueError:
        return manager
    source = bundle / 'device_manager.py'
    if source.is_file() and not source.is_symlink():
        code = source.read_text()
        if manager_version(code) < MANAGED_VERSION:
            return manager
        namespace = {'__name__': 'syncslop_installed_manager', 'SYNCSLOP_RELEASE_KEY': public_key(), 'SYNCSLOP_MANAGER_SOURCE': code}
        if globals().get('SYNCSLOP_LOCAL_UPDATES'):
            namespace['SYNCSLOP_LOCAL_UPDATES'] = True
        exec(compile(code, str(source), 'exec'), namespace)
        return namespace['DeviceManager'](device, server, manager.home)
    return manager


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--device', choices=('laptop', 'phone'), required=True)
    parser.add_argument('--server', required=True)
    parser.add_argument('--command')
    parser.add_argument('--supervise', action='store_true')
    parser.add_argument('--state-home', type=Path)
    args = parser.parse_args()
    manager = manager_for(args.device, args.server, args.state_home)
    lock = open(manager.root / 'manager.lock', 'a+')
    if args.supervise:
        manager.supervise()
        return
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit('Another device operation is running')
    if args.command:
        command = json.loads(base64.b64decode(args.command, validate=True))
        if not (isinstance(command, dict) and command.get('action') == 'stop'):
            manager.resume_interrupted()
        manager.execute(command)
    print(json.dumps(manager.probe()))


if __name__ == '__main__':
    main()
