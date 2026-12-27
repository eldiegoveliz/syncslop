"""Real signed desktop installation and upgrade, without any network downloads."""
import json
import os
from pathlib import Path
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
