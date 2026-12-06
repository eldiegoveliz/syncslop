import json
from pathlib import Path
import shutil
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import peer_installer as installer
from tools.verify_peer_installation import keypair

SOURCE = Path(__file__).resolve().parents[1]


class SignedWindowsAdoptionTests(unittest.TestCase):
    """Check signed initial inventory/version; native activation runs in CI."""
    def test_initial_signed_version_is_recorded_only_for_matching_app_bytes(self):
        with tempfile.TemporaryDirectory(prefix='syncslop-signed-adoption-') as temporary:
            root = Path(temporary)
            private, public = keypair(root)
            built = installer.build_bundle(SOURCE, root / 'engine.zip', private, public, version=14)
            release = installer.verify_metadata(built['metadata_path'], public)
            data = installer._bundle(built['bundle_path'], release, public)
            state = root / 'state'
            app = state / 'releases/source/app'
            app.mkdir(parents=True)
            for name, content in data.items():
                if name not in ('peer_release_key.json', 'install-peer.sh'):
                    (app / name).write_bytes(content)
            (app / 'vendor').mkdir()
            (app / 'vendor/fixture.py').write_bytes(b'# bounded offline dependency fixture\n')
            (app / 'peer_embedded_bootstrap.py').write_bytes(b'# bounded native bootstrap fixture\n')
            config = root / 'device.json'
            config.write_text('{}')
            native = SimpleNamespace(_read_manifest=lambda _: {'app': str(app), 'version': 'source-fixture', 'config': str(config)})
            original = (app / 'peer_engine.py').read_bytes()
            (app / 'peer_engine.py').write_bytes(original + b'\n# altered\n')
            inputs = {'reviewed_source': True, 'bundle_path': built['bundle_path'], 'metadata_path': built['metadata_path']}
            with patch.object(installer, '_windows_launcher', return_value=native):
                with self.assertRaises(installer.InstallError):
                    installer.adopt_windows(state, public, **inputs)
                self.assertFalse((state / 'peer-updates.json').exists())
                (app / 'peer_engine.py').write_bytes(original)
                installer.adopt_windows(state, public, **inputs)
            saved = json.loads((state / 'peer-updates.json').read_bytes())
            self.assertEqual((saved['highest_version'], saved['release_version']), (14, 14))
            self.assertEqual(saved['release_versions'], {'source-fixture': 14})


if __name__ == '__main__':
    unittest.main()
