import json
from pathlib import Path
import shutil
import tempfile
import unittest
import urllib.request
import xml.etree.ElementTree as ET

import peer_installer
from tools.release_manifest import read_release, SOURCE
from tools.package_release import ASSETS, SIGNED, digest, verify_uploaded


class ReleaseIdentityTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='syncslop-release-identity-')
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        for name in ('release.json', 'pyproject.toml', 'android/AndroidManifest.xml', 'LICENSE', 'NOTICE'):
            target = self.root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(SOURCE / name, target)

    def test_beta_and_stable_identity_are_consistent(self):
        original = read_release(self.root)
        source = {name: (self.root / name).read_text() for name in
                  ('pyproject.toml', 'android/AndroidManifest.xml', 'release.json')}
        for version in ('0.4.0-beta.2', '0.4.0', '0.4.6.1'):
            with self.subTest(version=version):
                for name, contents in source.items():
                    previous, current = original['version'], version
                    if name == 'pyproject.toml':
                        previous, current = (v.replace('-beta.', 'b') for v in (previous, current))
                    (self.root / name).write_text(contents.replace(previous, current))
                release = read_release(self.root, 'v' + version)
                self.assertEqual(release['prerelease'], '-beta.' in version)
                with self.assertRaises(ValueError):
                    read_release(self.root, 'v0.0.0')

    def test_version_package_license_and_notices_cannot_drift(self):
        for name in ('LICENSE', 'NOTICE', 'android/AndroidManifest.xml', 'pyproject.toml'):
            file = self.root / name
            original = file.read_bytes()
            file.write_bytes(b'')
            with self.assertRaises((ValueError, KeyError, ET.ParseError)):
                read_release(self.root)
            file.write_bytes(original)
        file = self.root / 'release.json'
        original = json.loads(file.read_text())
        for key, value in [('version_code', 13), ('version_code', True), ('license', 'MIT'),
                           ('android_package', 'other.package'), ('version', '0.4.0-beta.0'), ('version', '0.4.0;echo')]:
            file.write_text(json.dumps({**original, key: value}))
            with self.assertRaises(ValueError):
                read_release(self.root)

    def test_release_download_redirect_preserves_https(self):
        handler = peer_installer._HTTPSRedirect()
        request = urllib.request.Request('https://github.com/example/releases/file.zip')
        redirected = handler.redirect_request(request, None, 302, '', {}, 'https://release-assets.githubusercontent.com/file.zip')
        self.assertEqual(redirected.host, 'release-assets.githubusercontent.com')
        for address in ('http://example.invalid/file.zip', 'https://user:password@example.invalid/file.zip'):
            with self.assertRaises(peer_installer.InstallError):
                handler.redirect_request(request, None, 302, '', {}, address)

    def test_uploaded_draft_has_exact_signed_assets(self):
        release = read_release(self.root)
        assets = []
        for name in ASSETS + SIGNED:
            path = self.root / name
            path.write_bytes(b'small uploaded asset fixture')
            assets.append({'name': name, 'size': path.stat().st_size, 'digest': 'sha256:' + digest(path)})
        metadata = {'draft': True, 'prerelease': release['prerelease'], 'tag_name': release['tag'], 'assets': assets}
        verify_uploaded(self.root, metadata, release)
        with self.assertRaises(ValueError):
            verify_uploaded(self.root, {**metadata, 'draft': False}, release)
        with self.assertRaises(ValueError):
            verify_uploaded(self.root, {**metadata, 'assets': assets + [{'name': 'unsigned.apk'}]}, release)
        assets[0]['digest'] = 'sha256:' + '0' * 64
        with self.assertRaises(ValueError):
            verify_uploaded(self.root, metadata, release)


if __name__ == '__main__':
    unittest.main()
