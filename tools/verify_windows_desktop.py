#!/usr/bin/env python3
"""Native Windows proof for the built desktop kit, with disposable state only."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import zipfile


def run(command):
    result = subprocess.run([str(item) for item in command], capture_output=True, text=True, timeout=180)
    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-3000:]
    return result.stdout


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--kit', type=Path, required=True)
    args = parser.parse_args()
    if os.name != 'nt':
        raise SystemExit('Run this verifier on native Windows 10 x64.')
    with tempfile.TemporaryDirectory(prefix='syncslop-desktop-native-') as temporary:
        base = Path(temporary)
        kit = base / 'extracted/Syncslop Desktop'
        with zipfile.ZipFile(args.kit) as archive:
            for item in archive.infolist():
                assert item.filename.startswith('Syncslop Desktop/') and '..' not in Path(item.filename).parts
            archive.extractall(kit.parent)
        root = base / 'private with spaces'
        script = kit / 'desktop/install-windows-desktop.ps1'
        shortcuts = base / 'shortcuts'
        install = ['powershell.exe', '-NoLogo', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', script,
                   '-InstallDir', root, '-DataDir', base / 'files', '-ShortcutRoot', shortcuts, '-Autostart', '-NoWindow']
        launcher = None
        try:
            run(install)
            activation = json.loads((root / 'activation.json').read_text())
            launcher = [activation['python'], root / 'peer_desktop.py', '--install-dir', root]
            assert json.loads(run([*launcher, 'status']))['engine_ready']
            first = json.loads((root / 'state/config.json').read_text())['device_id']
            for path in ('Start Menu/Syncslop.lnk', 'Start Menu/Stop Syncslop.lnk',
                         'Desktop/Syncslop.lnk', 'Startup/Syncslop Desktop.lnk'):
                assert (shortcuts / path).is_file()
            run([*launcher, 'stop'])
            os.startfile(str(shortcuts / 'Startup/Syncslop Desktop.lnk'))
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                if json.loads(run([*launcher, 'status']))['running']:
                    break
                time.sleep(0.2)
            assert json.loads(run([*launcher, 'status']))['running']
            run(install)
            assert json.loads((root / 'state/config.json').read_text())['device_id'] == first
            print(json.dumps({'embedded_runtime': True, 'installed_engine': True,
                'native_shortcuts': True, 'startup_shortcut_launch': True, 'identity_preserved': True,
                'window': 'Requires interactive manual app-window check'}))
        finally:
            if launcher:
                run([*launcher, 'stop'])


if __name__ == '__main__':
    main()
