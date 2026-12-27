#!/usr/bin/env python3
"""Verify public inventories, reproducibility and the real installed Linux peer."""
from __future__ import annotations

import argparse
import hashlib
import http.cookiejar
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.parse
import urllib.request
import zipfile

SOURCE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(SOURCE), str(SOURCE / 'tools')]
import build_desktop_release as builder


def invoke(command, env):
    result = subprocess.run([str(value) for value in command], env=env, capture_output=True, text=True, timeout=90)
    if result.returncode:
        raise AssertionError('Desktop entry failed: ' + result.stdout[-2000:] + result.stderr[-2000:])
    return result.stdout


def archive_entries(path):
    if path.suffix == '.zip':
        with zipfile.ZipFile(path) as archive:
            return {item.filename: archive.read(item) for item in archive.infolist() if not item.is_dir()}
    with tarfile.open(path) as archive:
        return {item.name: archive.extractfile(item).read() for item in archive if item.isfile()}


def verify_inventory(path, source, update_key=None):
    entries = archive_entries(path)
    prefix = 'Syncslop Desktop/'
    assert all(name.startswith(prefix) and '..' not in Path(name).parts for name in entries)
    entries = {name[len(prefix):]: data for name, data in entries.items()}
    manifest = json.loads(entries.pop('desktop-package.json'))
    assert manifest['signed'] is False
    assert {name: builder.digest(data) for name, data in entries.items()} == manifest['files']
    for name, data in builder.base_entries(source).items():
        assert entries[name] == data, 'Source mismatch: ' + name
    # Exact inventory: a plausible-looking config or credential filename still
    # fails even if someone regenerates the unsigned content manifest.
    expected = set(builder.base_entries(source))
    if manifest['platform'] == 'arch-linux':
        expected |= {'Install Syncslop.sh', 'Open Syncslop.sh'}
    else:
        from desktop.peer_windows_vendor import WHEEL_LOCKS
        selected = set(WHEEL_LOCKS)
        webview = {
            'Microsoft.Web.WebView2.Core.dll': '88a3b62f45225a811cdb85df6dfd95c2bff9a0e43e3b04f813b125eaca56cc9f',
            'Microsoft.Web.WebView2.WinForms.dll': '29fc954c3fde1749817d158f3dd5ebe9efd3b3ce9708d86092fb1e9f023a1cb0',
            'WebView2Loader.dll': '462b36fd1be6ca9f7563466a89e57c41ef4a4def3e0a84fa885d203aea4a3aaf',
            'LICENSE.txt': '0af8f1b807512aae39c2ac1aa4d0cae65cabecb6fd554b8439a5162a0d6eca55',
        }
        expected.add('desktop/webview/window.ps1')
        assert entries['desktop/webview/window.ps1'] == builder.public_file(source, 'desktop/window.ps1')
        for name, digest in webview.items():
            expected.add('desktop/webview/' + name)
            assert builder.digest(entries['desktop/webview/' + name]) == digest
        expected |= {'Install Syncslop.cmd', 'desktop/syncslop.ico', 'desktop/install-windows-desktop.ps1',
                     'runtime/' + builder.PYTHON_NAME, 'app/vendor/windows/manifest.json'}
        expected |= {'app/vendor/windows/' + name for name in selected}
        assert builder.digest(entries['runtime/' + builder.PYTHON_NAME]) == builder.PYTHON_SHA256
        for name in selected:
            assert builder.digest(entries['app/vendor/windows/' + name]) == WHEEL_LOCKS[name]
    if update_key:
        import peer_installer
        prefix = 'app/update/'
        expected.update(prefix + name for name in ('public.json', 'syncslop-peer.json', 'syncslop-peer.zip'))
        assert json.loads(entries[prefix + 'public.json']) == peer_installer._key(update_key)
        with tempfile.TemporaryDirectory() as folder:
            metadata, bundle = (Path(folder) / ('syncslop-peer.' + ext) for ext in ('json', 'zip'))
            for item in (metadata, bundle):
                item.write_bytes(entries[prefix + item.name])
            signed = peer_installer.verify_metadata(metadata, update_key)
            for name, content in peer_installer._bundle(bundle, signed, update_key).items():
                if name != 'peer_release_key.json':
                    assert entries['app/' + name] == content, name
    assert set(entries) == expected, 'Unexpected package entries'
    return {'platform': manifest['platform'], 'files': len(entries) + 1, 'sha256': builder.digest(path.read_bytes())}


def check_linux(archive, source):
    with tempfile.TemporaryDirectory(prefix='syncslop-desktop-check-') as temporary:
        base = Path(temporary)
        extract, home = base / 'extracted with spaces', base / 'home'
        extract.mkdir()
        home.mkdir()
        with tarfile.open(archive) as package:
            for item in package:
                assert item.isfile() and item.name.startswith('Syncslop Desktop/')
                assert '..' not in Path(item.name).parts and not Path(item.name).is_absolute()
                target = extract / item.name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(package.extractfile(item).read())
                target.chmod(item.mode)
        kit = extract / 'Syncslop Desktop'
        # Exercise GLib's Exec quoting with $, %, backticks and a real quote.
        root = home / 'state space % $ ` "'
        env = dict(os.environ, HOME=str(home), XDG_DATA_HOME=str(home / 'data'),
                   XDG_CONFIG_HOME=str(home / 'config'), PYTHONDONTWRITEBYTECODE='1')
        installer = kit / 'Install Syncslop.sh'
        launch = [sys.executable, root / 'peer_desktop.py', '--install-dir', root]
        try:
            result = json.loads(invoke([installer, '--install-dir', root, '--data-dir', home / 'files',
                                        '--autostart', '--no-window'], env))
            assert result['running'] and result['engine_ready']
            menu = home / 'data/applications/syncslop-desktop.desktop'
            startup = home / 'config/autostart/syncslop-desktop.desktop'
            assert ' open\n' in menu.read_text() and ' start\n' in startup.read_text()
            if shutil.which('desktop-file-validate'):
                invoke(['desktop-file-validate', menu, startup], env)
            activation = json.loads((root / 'activation.json').read_text())
            config = json.loads((root / 'state/config.json').read_text())
            assert config['open_browser'] is False
            assert Path(config['syncslop_root']) == home / 'files'
            runtime = json.loads((root / 'state/runtime.json').read_text())
            url = runtime['dashboard_url'].rstrip('/')
            token = (root / 'secrets/local-control.key').read_text()
            request = urllib.request.Request(url + '/api/ticket', data=b'{}',
                headers={'Content-Type': 'application/json', 'X-Syncslop-Control': token})
            with urllib.request.urlopen(request, timeout=5) as response:
                ticket_url = json.load(response)['url']
            ticket = urllib.parse.parse_qs(urllib.parse.urlsplit(ticket_url).fragment)['ticket'][0]
            cookies = http.cookiejar.CookieJar()
            browser = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cookies))
            request = urllib.request.Request(url + '/api/session', data=json.dumps({'ticket': ticket}).encode(),
                headers={'Content-Type': 'application/json', 'Origin': url})
            with browser.open(request, timeout=5) as response:
                assert json.load(response)['signed_in']
            with browser.open(url + '/api/status', timeout=5) as response:
                status = json.load(response)
                identity = status['device_id']
                assert status['engine_ready'] is True
            for endpoint, name in (('/', 'peer_dashboard.html'), ('/peer_dashboard.css', 'peer_dashboard.css'),
                                    ('/peer_dashboard.js', 'peer_dashboard.js')):
                with browser.open(url + endpoint, timeout=5) as response:
                    assert response.read() == (source / name).read_bytes()
            # Installed launch must no longer depend on the extracted archive.
            shutil.rmtree(extract)
            invoke([*launch, 'stop'], env)
            original = b'captured by the installed desktop peer\n'
            (home / 'files/files/desktop-proof.txt').write_bytes(original)
            invoke([*launch, 'start'], env)
            digest = hashlib.sha256(original).hexdigest()
            deadline = time.monotonic() + 20
            captured = False
            while time.monotonic() < deadline:
                if any(path.is_file() and path.read_bytes() == original
                       for path in (home / 'files').rglob(digest)):
                    captured = True
                    break
                time.sleep(0.1)
            assert captured, 'Installed worker never captured the fixture bytes'
            current = json.loads((root / 'state/config.json').read_text())
            assert current['device_id'] == identity
            # Launch the actual startup .desktop using GIO if available.
            gi_python = Path('/usr/bin/python3')
            gio = subprocess.run([str(gi_python), '-c', 'from gi.repository import Gio'], capture_output=True)
            gio_checked = False
            if gio.returncode == 0:
                invoke([*launch, 'stop'], env)
                invoke([gi_python, '-c',
                    'from gi.repository import Gio; import sys; app=Gio.DesktopAppInfo.new_from_filename(sys.argv[1]); assert app and app.launch([], None)', startup], env)
                deadline = time.monotonic() + 20
                while time.monotonic() < deadline:
                    if json.loads(invoke([*launch, 'status'], env))['running']:
                        gio_checked = True
                        break
                    time.sleep(0.1)
                assert gio_checked, 'GIO startup entry did not launch the installed peer'
            return {'installed_runtime': True, 'authenticated_dashboard': True, 'packaged_assets': True,
                    'durable_file_capture': True, 'restart': True, 'kit_removed': True, 'gio_launch': gio_checked}
        finally:
            if (root / 'activation.json').exists():
                invoke([*launch, 'stop'], env)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory', type=Path, required=True)
    parser.add_argument('--source', type=Path, default=SOURCE)
    parser.add_argument('--label', default='0.4.6.2')
    parser.add_argument('--update-key', type=Path)
    args = parser.parse_args()
    report = {'archives': []}
    for suffix in ('arch-linux.tar.gz', 'windows-x64.zip'):
        path = args.directory / ('syncslop-' + args.label + '-' + suffix)
        if not path.is_file():
            raise AssertionError('Missing desktop artifact: ' + path.name)
        report['archives'].append(verify_inventory(path, args.source, args.update_key))
        if suffix.startswith('arch') and sys.platform.startswith('linux'):
            report['linux'] = check_linux(path, args.source)
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
