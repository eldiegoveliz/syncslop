"""Real signed desktop installation and upgrade, without any network downloads."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import peer_installer as installer
from tools.build_desktop_release import build
from tools.verify_peer_installation import keypair

SOURCE = Path(__file__).resolve().parents[1]


@unittest.skipUnless(sys.platform.startswith('linux'), 'native desktop kit')
class DesktopUpdate(unittest.TestCase):
    def test_install_drain_upgrade_and_preserve_user_files(self):
        with tempfile.TemporaryDirectory(prefix='desktop-auto-') as folder:
            base = Path(folder)
            key, public = keypair(base)
            for version in (11, 12, 13):
                out = base / str(version)
                out.mkdir()
                installer.build_bundle(SOURCE, out / 'syncslop-peer.zip', key, public, version,
                                       bundle_url='https://example.org/syncslop-peer.zip')
            kit, = build(SOURCE, base / '11', '11', platform='arch-linux', update_key=public)
            with tarfile.open(base / '11' / kit['filename']) as archive:
                archive.extractall(base, filter='data')
            env = dict(os.environ, HOME=folder, XDG_DATA_HOME=str(base / 'data'), XDG_CONFIG_HOME=str(base / 'config'))
            root = base / 'data/syncslop-desktop'
            launch = [sys.executable, str(root / 'peer_desktop.py'), '--install-dir', str(root)]
            try:
                result = subprocess.run([str(base / 'Syncslop Desktop/Install Syncslop.sh'), '--no-window'],
                                        env=env, capture_output=True, text=True, timeout=90)
                self.assertEqual(result.returncode, 0, result.stderr)
                config = json.loads((root / 'state/config.json').read_text())
                self.assertEqual(config['update_channel_url'], installer.STABLE_CHANNEL)
                user = Path(config['collections'][0]['root']) / 'file.txt'
                user.write_text('preserve')
                stop = threading.Event()
                stop.set()
                self.assertEqual(installer.desktop_update_once(root, stop), 'stopped')
                stop.clear()
                with patch.object(installer, '_download', side_effect=lambda url, _: (base / '12' / url.split('/')[-1]).read_bytes()), \
                     patch.object(installer, '_launch_worker'):
                    identifier = installer.desktop_update_once(root, stop)
                    installer._worker(root, identifier)
                    status = installer.update_request_status(root, identifier)
                    self.assertEqual(status['phase'], 'complete', status)
                    self.assertEqual(installer.desktop_update_once(root, stop), 'current')
                    self.assertEqual(installer._windows_manifest(root)['highest_version'], 12)
                # Exercise a genuine detached dispatcher too, with only local signed bytes.
                release = base / '13'
                request = installer.request_update(root, bundle_path=release / 'syncslop-peer.zip',
                    metadata_path=release / 'syncslop-peer.json', wait_for_idle=True)
                identifier = request['request_id']
                installer.release_update_request(root, identifier)
                deadline = time.monotonic() + 40
                while time.monotonic() < deadline:
                    status = installer.update_request_status(root, identifier)
                    if status['phase'] in ('complete', 'failed'):
                        break
                    time.sleep(.2)
                self.assertEqual(status['phase'], 'complete', status)
                self.assertEqual(installer._windows_manifest(root)['highest_version'], 13)
                self.assertEqual(user.read_text(), 'preserve')
                self.assertTrue(installer._windows_control(root, 'status')['engine_ready'])
            finally:
                if (root / 'activation.json').exists():
                    subprocess.run([*launch, 'stop'], env=env, timeout=40, capture_output=True)

    def test_signed_kit_repairs_an_install_replaced_by_an_unsigned_one(self):
        with tempfile.TemporaryDirectory(prefix='desktop-repair-') as folder:
            base = Path(folder)
            key, public = keypair(base)
            (base / 'other').mkdir()
            other = keypair(base / 'other')
            kits = {}
            for name, version, (private, trusted) in (('old', 10, (key, public)), ('first', 11, (key, public)),
                                                      ('repair', 12, (key, public)), ('foreign', 13, other)):
                out = base / name
                out.mkdir(exist_ok=True)
                installer.build_bundle(SOURCE, out / 'syncslop-peer.zip', private, trusted, version,
                                       bundle_url='https://example.org/syncslop-peer.zip')
                kit, = build(SOURCE, out, str(version), platform='arch-linux', update_key=trusted)
                with tarfile.open(out / kit['filename']) as archive:
                    archive.extractall(out, filter='data')
                kits[name] = out / 'Syncslop Desktop'
            env = dict(os.environ, HOME=folder, XDG_DATA_HOME=str(base / 'data'), XDG_CONFIG_HOME=str(base / 'config'))
            root = base / 'data/syncslop-desktop'

            def install(name):
                return subprocess.run([str(kits[name] / 'Install Syncslop.sh'), '--no-window'],
                                      env=env, capture_output=True, text=True, timeout=90)
            try:
                self.assertEqual(install('first').returncode, 0)
                config = root / 'state/config.json'
                before = json.loads(config.read_text())
                user = Path(before['collections'][0]['root']) / 'file.txt'
                user.write_text('preserve')
                # Earlier unsigned kits activated themselves over a signed install.
                unsigned = base / 'unsigned'
                shutil.copytree(kits['first'] / 'app', unsigned, ignore=shutil.ignore_patterns('update'))
                with (unsigned / 'peer_dashboard.css').open('a') as style:
                    style.write('\n')
                native = installer._windows_launcher(root)
                native.activate(root, native.install_source(root, unsigned, Path(sys.executable), config))
                with self.assertRaises(installer.InstallError):
                    installer._windows_manifest(root)
                with (root / 'peer_installer.py').open('a') as dispatcher:
                    dispatcher.write('# An older release wrote this dispatcher.\n')
                pinned = (root / 'peer-updates.json').read_bytes()
                for name in ('old', 'foreign'):
                    self.assertNotEqual(install(name).returncode, 0)
                    self.assertEqual((root / 'peer-updates.json').read_bytes(), pinned)

                result = install('repair')
                self.assertEqual(result.returncode, 0, result.stderr)
                manifest = installer._windows_manifest(root)
                self.assertEqual((manifest['highest_version'], manifest['release_version']), (12, 12))
                self.assertEqual(manifest['trusted_key'], installer._key(public))
                self.assertEqual((root / 'peer_installer.py').read_bytes(), (SOURCE / 'peer_installer.py').read_bytes())
                after = json.loads(config.read_text())
                self.assertEqual([after[k] for k in ('device_id', 'collections')],
                                 [before[k] for k in ('device_id', 'collections')])
                self.assertEqual(user.read_text(), 'preserve')
                self.assertTrue(installer._windows_control(root, 'status')['engine_ready'])
                self.assertEqual(install('repair').returncode, 0)  # Running it again is harmless.
            finally:
                if (root / 'activation.json').exists():
                    subprocess.run([sys.executable, str(root / 'peer_desktop.py'), '--install-dir', str(root), 'stop'],
                                   env=env, timeout=40, capture_output=True)

    def test_failed_release_is_not_installed_again_automatically(self):
        with tempfile.TemporaryDirectory(prefix='desktop-loop-') as folder:
            base = Path(folder)
            key, public = keypair(base)
            broken = base / 'broken'
            shutil.copytree(SOURCE, broken, ignore=shutil.ignore_patterns(
                '.*', '__pycache__', 'android', 'dist', 'tests', 'worker'))
            with (broken / 'peer_engine.py').open('a') as engine:
                # Passes the installer's checks, then ends as the app starts.
                engine.write("\n\ndef _cannot_start(engine):\n    raise RuntimeError('This release cannot start')\n"
                             '\n\nPeerEngine.start_watching = _cannot_start\n')
            for version, files in ((11, SOURCE), (12, broken), (13, SOURCE)):
                (base / str(version)).mkdir()
                installer.build_bundle(files, base / str(version) / 'syncslop-peer.zip', key, public, version,
                                       bundle_url='https://example.org/syncslop-peer.zip')
            kit, = build(SOURCE, base / '11', '11', platform='arch-linux', update_key=public)
            with tarfile.open(base / '11' / kit['filename']) as archive:
                archive.extractall(base, filter='data')
            env = dict(os.environ, HOME=folder, XDG_DATA_HOME=str(base / 'data'), XDG_CONFIG_HOME=str(base / 'config'))
            root = base / 'data/syncslop-desktop'
            channel = [12]

            def pid():
                self.assertTrue(installer._windows_control(root, 'status')['engine_ready'])
                return json.loads((root / 'state/runtime.json').read_text())['pid']

            def requests():
                return set((root / 'update-requests').glob('*'))

            def automatic():
                return installer.desktop_update_once(root, threading.Event())

            def run(identifier):
                (installer._request_dir(root, identifier) / 'released').touch()
                installer._worker(root, identifier)
                return installer.update_request_status(root, identifier)['phase']

            try:
                result = subprocess.run([str(base / 'Syncslop Desktop/Install Syncslop.sh'), '--no-window'],
                                        env=env, capture_output=True, text=True, timeout=90)
                self.assertEqual(result.returncode, 0, result.stderr)
                with patch.object(installer, '_launch_worker'), patch.object(installer, '_download',
                        side_effect=lambda url, _: (base / str(channel[0]) / url.split('/')[-1]).read_bytes()):
                    first = pid()
                    self.assertEqual(run(automatic()), 'failed')
                    restored, seen = pid(), requests()
                    self.assertNotEqual(restored, first)  # The rollback restarted the app.

                    self.assertEqual(automatic(), 'failed_before')
                    self.assertEqual((pid(), requests()), (restored, seen))
                    installer._windows_control(root, 'stop')
                    installer._windows_control(root, 'start')
                    self.assertEqual(automatic(), 'failed_before')  # Remembered across restarts.

                    # A person may still choose the same release.
                    self.assertTrue(installer.check_update(root)['failed_before'])
                    self.assertEqual(run(installer.request_update(root)['request_id']), 'failed')
                    self.assertEqual(automatic(), 'failed_before')

                    # Losing power during the switch counts as a failure as well.
                    (root / 'failed-update.json').unlink()
                    identifier = automatic()
                    (installer._request_dir(root, identifier) / 'released').touch()
                    # Downloaded beforehand: the separate worker has no patched network.
                    request = installer._request_dir(root, identifier) / 'request.json'
                    installer._json(request, {**installer._read(request),
                                              'bundle_path': str(base / '12/syncslop-peer.zip')})
                    worker = subprocess.Popen([sys.executable, '-B', str(installer._dispatcher(root)),
                        '--state-dir', str(root), 'worker', '--request-id', identifier], cwd=root, env=env,
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    journal = root / 'peer-update-activation.json'
                    deadline = time.monotonic() + 40
                    while not journal.exists() and worker.poll() is None and time.monotonic() < deadline:
                        time.sleep(.01)
                    worker.kill()
                    worker.wait()
                    self.assertTrue(journal.exists())
                    installer._windows_control(root, 'start')
                    self.assertFalse(journal.exists())
                    self.assertEqual(automatic(), 'failed_before')

                    channel[0] = 13
                    self.assertEqual(run(automatic()), 'complete')
                    self.assertIsNone(installer.failed_release(root))
                    self.assertEqual(installer._windows_manifest(root)['highest_version'], 13)
                    self.assertEqual(automatic(), 'current')
                    pid()
            finally:
                if (root / 'activation.json').exists():
                    subprocess.run([sys.executable, str(root / 'peer_desktop.py'), '--install-dir', str(root), 'stop'],
                                   env=env, timeout=40, capture_output=True)
