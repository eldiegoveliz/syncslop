"""Exercise migration and a subsequent signed update in a disposable Arch home."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest

import peer_installer as installer
from tools.build_desktop_release import build as build_desktop
from tools.build_linux_update_helper import build
from tools.verify_peer_installation import keypair

SOURCE = Path(__file__).resolve().parents[1]


@unittest.skipUnless(sys.platform.startswith('linux'), 'Arch desktop')
class LinuxUpdateTest(unittest.TestCase):
    def test_upgrade_then_signed_worker(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            home = base / 'home'
            home.mkdir()
            env = dict(os.environ, HOME=str(home), XDG_DATA_HOME=str(home / 'data'),
                       XDG_CONFIG_HOME=str(home / 'config'))
            root = home / 'data/syncslop-desktop'
            artifact, = build_desktop(SOURCE, base, '0-test', platform='arch-linux')
            with tarfile.open(base / artifact['filename']) as archive:
                archive.extractall(base, filter='data')
            kit = base / 'Syncslop Desktop'
            # The helper recognizes a preview by its released dashboard. Install
            # those bytes, so later dashboard edits cannot affect this proof.
            shutil.copyfile(SOURCE / 'tests/fixtures/desktop-0.4.6.9/peer_dashboard.js', kit / 'app/peer_dashboard.js')
            private, public = keypair(base)
            bundle = base / 'syncslop-peer.zip'
            installer.build_bundle(SOURCE, bundle, private, public, version=38)
            build(base, public)
            command = [sys.executable, '-I', str(base / 'syncslop-update.pyz')]
            try:
                subprocess.run([str(kit / 'Install Syncslop.sh'), '--no-window'], env=env, check=True)
                file = home / 'Syncslop Desktop/files/keep.txt'
                file.write_text('keep')
                subprocess.run(command, env=env, check=True)
                subprocess.run(command, env=env, check=True)
                self.assertEqual(installer._manifest(root)['highest_version'], 38)
                with self.assertRaises(installer.InstallError):
                    installer.request_update(root, metadata_path=bundle.with_suffix('.json'), bundle_path=bundle)
                installer.build_bundle(SOURCE, bundle, private, public, version=39)
                result = installer.request_update(root, metadata_path=bundle.with_suffix('.json'), bundle_path=bundle)
                installer.release_update_request(root, result['request_id'])
                for _ in range(300):
                    request = installer.update_request_status(root, result['request_id'])
                    if request['phase'] in ('complete', 'failed'):
                        break
                    time.sleep(.2)
                self.assertEqual(request['phase'], 'complete', request)
                self.assertEqual(installer._manifest(root)['highest_version'], 39)
                self.assertEqual(file.read_text(), 'keep')
            finally:
                if (root / 'activation.json').exists():
                    subprocess.run([sys.executable, str(root / 'peer_desktop.py'), 'stop'], env=env, check=True)
