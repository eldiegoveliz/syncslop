#!/usr/bin/env python3
"""Exercise the shipped desktop launcher through GIO, including URI/path quoting.

Run with a Python that has PyGObject and desktop-file-validate installed.
The dummy zipapp records its launch; it never enrolls or installs a service.
"""
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import zipfile
import shutil

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from monitor import laptop_package
from tests._test_releases import SignedReleaseFixture
from gi.repository import Gio


def main():
    with SignedReleaseFixture(), tempfile.TemporaryDirectory(prefix='syncslop launcher ') as temporary:
        root = Path(temporary) / "spaces # percent % apostrophe '"
        root.mkdir()
        with zipfile.ZipFile(io.BytesIO(laptop_package('http://127.0.0.1', {'code': 'test-only'}))) as package:
            package.extractall(root)
        app = root / 'Syncslop'
        launcher = app / 'Install Syncslop.desktop'
        subprocess.run(['desktop-file-validate', launcher], check=True)
        marker = root / 'launched.json'
        program = app / 'syncslop-reporter.pyz'
        with zipfile.ZipFile(program, 'w') as dummy:
            dummy.writestr('__main__.py',
                'import json,sys\nfrom pathlib import Path\n'
                'Path(' + repr(str(marker)) + ').write_text(json.dumps(sys.argv))\n')
        desktop = Gio.DesktopAppInfo.new_from_filename(str(launcher))
        if desktop is None or not desktop.launch([], None):
            raise RuntimeError('Desktop launcher was not accepted')
        deadline = time.monotonic() + 5
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(.05)
        assert json.loads(marker.read_text()) == [str(program)], 'Launcher lost or altered its path'
        native = Path(__file__).resolve().parents[1] / 'dist/syncslop-install-laptop'
        if not native.exists():
            raise FileNotFoundError('Build the native launcher into downloads/ before this check')
        installed = app / 'Install Syncslop'
        shutil.copy2(native, installed)
        installed.chmod(0o755)
        marker.unlink()
        subprocess.run([installed], check=True, timeout=5)
        assert json.loads(marker.read_text()) == [str(program)], 'Native launcher altered its path'
        print(json.dumps({'desktop_validation': 'passed', 'gio_launch': 'passed',
                          'native_launch': 'passed', 'spaces_and_special_characters': 'passed'}))


if __name__ == '__main__':
    main()
