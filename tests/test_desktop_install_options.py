"""Public desktop entrypoints and first-install storage choices."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tarfile
import unittest
import zipfile

import peer_installer as installer
from tools.verify_peer_installation import keypair
from tools.verify_peer_release import bootstrap_sources
from tools.build_desktop_release import build as build_desktop

SOURCE = Path(__file__).resolve().parents[1]


class InstallerOptionTests(unittest.TestCase):
    def test_storage_choice_is_explicit_and_linux_only(self):
        home = Path('/example/home')
        self.assertEqual(installer.InstallConfig(home=home).data_dir, home / 'Syncslop')
        self.assertEqual(installer.InstallConfig(home=home, platform='linux', hidden_data=True).data_dir,
                         home / '.Syncslop')
        for platform in ('termux', 'windows'):
            with self.subTest(platform=platform), self.assertRaisesRegex(installer.InstallError, 'only on Linux'):
                installer.InstallConfig(home=home, platform=platform, hidden_data=True).data_dir
        with self.assertRaisesRegex(installer.InstallError, 'either'):
            installer.InstallConfig(home=home, platform='linux', data_root=home / 'other', hidden_data=True).data_dir

    def test_public_windows_wrapper_retains_errors_and_passes_options(self):
        sources = bootstrap_sources()
        command = sources['Install-Syncslop.cmd'].decode()
        script = sources['Install-Syncslop.ps1'].decode()
        self.assertIn('-STA', command)
        self.assertIn('"%~dp0Install-Syncslop.ps1" %*', command)
        self.assertIn('exit /b %syncslop_exit%', command)
        self.assertIn('@PSBoundParameters', script)
        self.assertIn('-EmbeddedArchive $archive', script)
        self.assertIn('if (-not $NonInteractive)', script)
        self.assertIn('Syncslop setup stopped', script)
        self.assertIn('exit 1', script)

    def test_cli_rejects_conflicting_storage_options_without_writing(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            result = subprocess.run([sys.executable, str(SOURCE / 'peer_installer.py'),
                '--home', str(home), '--hidden-data', '--data-root', str(home / 'other'), 'inspect'],
                capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 2)
            self.assertFalse(list(home.iterdir()))


@unittest.skipUnless(sys.platform.startswith('linux'), 'Real Linux installer entrypoint')
class PublicLinuxInstallTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory(prefix='syncslop-public-options-')
        cls.addClassCleanup(cls.temporary.cleanup)
        cls.base = Path(cls.temporary.name)
        private, public = keypair(cls.base)
        result = installer.build_bundle(SOURCE, cls.base / 'reviewed.zip', private, public, 1)
        cls.kit = cls.base / 'extracted public kit'
        with zipfile.ZipFile(result['bundle_path']) as archive:
            archive.extractall(cls.kit)

    def setUp(self):
        self.home = self.base / self.id().rsplit('.', 1)[-1]
        self.home.mkdir()
        self.env = dict(os.environ, HOME=str(self.home), PYTHONDONTWRITEBYTECODE='1')
        self.state = self.home / '.local/share/syncslop-peer'
        self.addCleanup(self.stop_peer)

    def stop_peer(self):
        if (self.state / 'installation.json').exists():
            subprocess.run([sys.executable, str(self.kit / 'peer_installer.py'),
                '--home', str(self.home), 'stop'], env=self.env,
                capture_output=True, text=True, timeout=45, check=True)

    def run_install(self, *options, success=True):
        result = subprocess.run(['/bin/sh', str(self.kit / 'install-peer.sh'),
            '--no-startup', '--no-browser', *map(str, options)], env=self.env,
            capture_output=True, text=True, timeout=90)
        if success:
            self.assertEqual(result.returncode, 0, result.stdout[-1500:] + result.stderr[-1500:])
            return json.loads(result.stdout)
        self.assertNotEqual(result.returncode, 0)
        return result

    def test_hidden_install_and_rerun_keep_saved_config_and_bytes(self):
        self.run_install('--hidden-data')
        config_path = self.state / 'device.json'
        before = config_path.read_bytes()
        config = json.loads(before)
        root = self.home / '.Syncslop'
        self.assertEqual(Path(config['syncslop_root']), root)
        self.assertTrue(all((root / child).is_dir() for child in ('files', 'bridge', 'trash')))
        self.assertFalse((self.home / 'Syncslop').exists())
        retained = root / 'files/keep.txt'
        retained.write_bytes(b'keep these user bytes')
        self.run_install('--data-root', self.home / 'ignored replacement')
        self.assertEqual(config_path.read_bytes(), before)
        self.assertEqual(retained.read_bytes(), b'keep these user bytes')
        self.assertFalse((self.home / 'ignored replacement').exists())
        self.run_install()
        self.assertEqual(config_path.read_bytes(), before)

    def test_install_succeeds_without_the_window_libraries_and_names_them(self):
        fake = self.home / 'no-webkit/gi'
        fake.mkdir(parents=True)
        (fake / '__init__.py').write_text("def require_version(name, version):\n    raise ValueError('Namespace ' + name + ' not available')\n")
        result = subprocess.run(['/bin/sh', str(self.kit / 'install-peer.sh'), '--no-startup'],
            env=dict(self.env, PYTHONPATH=str(fake.parent)), capture_output=True, text=True, timeout=90)
        self.assertEqual(0, result.returncode, result.stderr[-1500:])
        self.assertTrue(json.loads(result.stdout)['running'])
        self.assertIn('gir1.2-webkit2-4.1', result.stderr)
        # Said by the window itself, so a slow computer shows it too.
        self.assertIn('Syncslop is running, but its window needs', result.stderr)
        self.assertNotIn('Error', result.stderr)

    def test_visible_default_is_not_moved_by_hidden_option_on_rerun(self):
        self.run_install()
        before = (self.state / 'device.json').read_bytes()
        self.assertEqual(json.loads(before)['syncslop_root'], str(self.home / 'Syncslop'))
        self.run_install('--hidden-data')
        self.assertEqual((self.state / 'device.json').read_bytes(), before)
        self.assertFalse((self.home / '.Syncslop').exists())

    def test_populated_hidden_directory_is_not_adopted(self):
        root = self.home / '.Syncslop'
        root.mkdir()
        sentinel = root / 'existing.txt'
        sentinel.write_bytes(b'from another installation')
        result = self.run_install('--hidden-data', success=False)
        self.assertIn('populated', result.stderr)
        self.assertEqual(sentinel.read_bytes(), b'from another installation')
        self.assertEqual(list(root.iterdir()), [sentinel])
        self.assertFalse(self.state.exists())


@unittest.skipUnless(sys.platform.startswith('linux'), 'Real Linux desktop kit')
class DesktopKitStorageTests(unittest.TestCase):
    def test_packaged_hidden_choice_and_default_preserve_saved_roots(self):
        with tempfile.TemporaryDirectory(prefix='syncslop-desktop-options-') as temporary:
            base = Path(temporary)
            artifact, = build_desktop(SOURCE, base / 'dist', '0-options-test', platform='arch-linux')
            kit = base / 'extracted/Syncslop Desktop'
            with tarfile.open(base / 'dist' / artifact['filename']) as archive:
                for entry in archive:
                    target = kit.parent / entry.name
                    self.assertTrue(target.resolve().is_relative_to(kit))
                    self.assertTrue(entry.isfile())
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(archive.extractfile(entry).read())
                    target.chmod(entry.mode & 0o777)
            for hidden in (False, True):
                with self.subTest(hidden=hidden):
                    home = base / ('hidden' if hidden else 'visible')
                    home.mkdir()
                    env = dict(os.environ, HOME=str(home), XDG_DATA_HOME=str(home / 'data'),
                               XDG_CONFIG_HOME=str(home / 'config'), PYTHONDONTWRITEBYTECODE='1')
                    root = home / 'data/syncslop-desktop'
                    command = [str(kit / 'Install Syncslop.sh'), '--no-window']
                    if hidden:
                        command.append('--hidden-data')
                    launcher = [sys.executable, str(root / 'peer_desktop.py'), '--install-dir', str(root)]
                    try:
                        result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=90)
                        self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertTrue(json.loads(result.stdout)['engine_ready'])
                        before = (root / 'state/config.json').read_bytes()
                        data = home / ('.Syncslop' if hidden else 'Syncslop Desktop')
                        self.assertEqual(json.loads(before)['syncslop_root'], str(data))
                        retained = data / 'files/retained.txt'
                        retained.write_bytes(b'desktop file survives rerun')
                        # Apply the opposite preference. Saved roots win.
                        rerun = [str(kit / 'Install Syncslop.sh'), '--no-window']
                        if not hidden:
                            rerun.append('--hidden-data')
                        result = subprocess.run(rerun, env=env, capture_output=True, text=True, timeout=90)
                        self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertEqual((root / 'state/config.json').read_bytes(), before)
                        self.assertEqual(retained.read_bytes(), b'desktop file survives rerun')
                        other = home / ('Syncslop Desktop' if hidden else '.Syncslop')
                        self.assertFalse(other.exists())
                    finally:
                        if (root / 'activation.json').exists():
                            subprocess.run([*launcher, 'stop'], env=env, capture_output=True,
                                           text=True, check=True, timeout=45)


if __name__ == '__main__':
    unittest.main()
