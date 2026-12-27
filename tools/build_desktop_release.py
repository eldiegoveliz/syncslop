#!/usr/bin/env python3
"""Build deterministic, credential-free Windows x64 and Arch desktop kits.

External public binaries live in an explicit cache, never in the source export.
Use --download-dependencies once; later runs reuse and verify those exact inputs.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import urllib.request
import zipfile

SOURCE = Path(__file__).resolve().parents[1]
PUBLIC_FILES = (
    'LICENSE', 'NOTICE', 'peer_app.py', 'peer_engine.py', 'peer_store.py',
    'peer_transport.py', 'peer_platform.py', 'peer_setup.py', 'peer_tls.py',
    'peer_network.py', 'peer_network_admin.py', 'network_setup.py', 'peer_installer.py',
    'desktop/peer_windows_launcher.py', 'desktop/peer_windows_vendor.py', 'desktop/peer_desktop.py',
    'peer_dashboard.html', 'peer_dashboard.css', 'peer_dashboard.js', 'install-peer.sh',
)
PYTHON_NAME = 'python-3.13.16-embed-amd64.zip'
PYTHON_SHA256 = '97dae5274cc54867065e8d5a3226e48c35017ed332a0fdb0e27d5b5821961297'


def digest(data):
    return hashlib.sha256(data).hexdigest()


def public_file(source, relative):
    path = source / relative
    if path.is_symlink() or not path.is_file():
        raise ValueError('Required public input is missing or a symlink: ' + relative)
    return path.read_bytes()


def base_entries(source):
    # Never glob the source tree: no keys, saved configuration, Android assets,
    # test fixtures, exports or mutable peer state enter a desktop package.
    entries = {'app/' + Path(name).name: public_file(source, name) for name in PUBLIC_FILES}
    entries['app/syncslop.svg'] = public_file(source, 'desktop/syncslop.svg')
    entries['README.md'] = public_file(source, 'docs/desktop.md')
    return entries


def windows_dependencies(source, cache, download):
    cache.mkdir(parents=True, exist_ok=True)
    runtime = cache / PYTHON_NAME
    if runtime.is_symlink():
        raise ValueError('The runtime cache cannot be a symlink')
    if not runtime.exists() and download:
        url = 'https://www.python.org/ftp/python/3.13.16/' + PYTHON_NAME
        with urllib.request.urlopen(url, timeout=45) as response:
            data = response.read(32 * 1024 * 1024 + 1)
        if digest(data) != PYTHON_SHA256:
            raise ValueError('Official embedded Python failed its pinned SHA-256 check')
        runtime.write_bytes(data)
    if not runtime.is_file() or digest(runtime.read_bytes()) != PYTHON_SHA256:
        raise ValueError('Missing or modified embedded Python; use --download-dependencies with a clean external cache')
    sdk = cache / 'webview2.nupkg'
    if download and not sdk.exists():
        url = 'https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/1.0.2903.40/microsoft.web.webview2.1.0.2903.40.nupkg'
        with urllib.request.urlopen(url, timeout=45) as response:
            sdk.write_bytes(response.read(16 * 1024 * 1024))
    if not sdk.is_file() or digest(sdk.read_bytes()) != 'ef128016dd1e51c59178c827ed5b8aa3322c57afa8675d930f8109505542ad74':
        raise ValueError('Missing or modified WebView2 SDK. Use --download-dependencies with a clean cache.')
    vendor = cache / 'windows-tls'
    if download:
        subprocess.run([sys.executable, str(source / 'tools/fetch_windows_tls.py'), '--output', str(vendor)], check=True)
    sys.path.insert(0, str(source))
    from desktop.peer_windows_vendor import bundle_entries
    selected = {item['filename']: item for version in ((3, 11), (3, 13))
                for item in bundle_entries(vendor, python_version=version)}
    if len(selected) != 4:
        raise ValueError('Windows desktop requires the pinned offline TLS kit; use --download-dependencies')
    selected = [selected[name] for name in sorted(selected)]
    entries = {'runtime/' + PYTHON_NAME: runtime.read_bytes()}
    entries['desktop/webview/window.ps1'] = public_file(source,'desktop/window.ps1')
    with zipfile.ZipFile(sdk) as package:
        for name in ('lib/net462/Microsoft.Web.WebView2.Core.dll', 'lib/net462/Microsoft.Web.WebView2.WinForms.dll',
                     'runtimes/win-x64/native/WebView2Loader.dll', 'LICENSE.txt'):
            entries['desktop/webview/' + Path(name).name] = package.read(name)
    entries['app/vendor/windows/manifest.json'] = (json.dumps({'schema': 1, 'wheels': [
        {'filename': item['filename'], 'sha256': item['sha256']} for item in selected
    ]}, sort_keys=True, indent=2) + '\n').encode()
    for item in selected:
        entries['app/vendor/windows/' + item['filename']] = item['path'].read_bytes()
    return entries


def manifest(entries, platform):
    # Files can be compared to reviewed inputs without an unsigned checksum
    # being mistaken for a release signature or an update authority.
    return (json.dumps({'format': 1, 'platform': platform, 'signed': False,
        'files': {name: digest(data) for name, data in sorted(entries.items())}},
        sort_keys=True, indent=2) + '\n').encode()


def zip_bytes(entries):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for name, data in sorted(entries.items()):
            item = zipfile.ZipInfo('Syncslop Desktop/' + name, date_time=(2020, 1, 1, 0, 0, 0))
            item.create_system = 3
            item.external_attr = 0o100644 << 16
            item.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(item, data)
    return buffer.getvalue()


def tar_bytes(entries):
    buffer = io.BytesIO()
    with gzip.GzipFile(fileobj=buffer, mode='wb', filename='', mtime=0, compresslevel=9) as compressed:
        with tarfile.open(fileobj=compressed, mode='w', format=tarfile.USTAR_FORMAT) as archive:
            for name, data in sorted(entries.items()):
                item = tarfile.TarInfo('Syncslop Desktop/' + name)
                item.size = len(data)
                item.mode = 0o755 if name.endswith('.sh') else 0o644
                item.mtime = 0
                archive.addfile(item, io.BytesIO(data))
    return buffer.getvalue()


def build(source, output, label, *, platform='all', cache=None, download=False, update_key=None):
    if not re.fullmatch(r'[0-9][a-zA-Z0-9.-]{0,63}', label):
        raise ValueError('Invalid artifact label')
    source, output = Path(source).resolve(), Path(output).resolve()
    common = base_entries(source)
    output.mkdir(parents=True, exist_ok=True)
    if update_key:
        sys.path.insert(0, str(source))
        import peer_installer
        metadata = output / 'syncslop-peer.json'
        bundle = output / 'syncslop-peer.zip'
        signed = peer_installer.verify_metadata(metadata, update_key)
        engine = peer_installer._bundle(bundle, signed, update_key)
        for name, content in engine.items():
            if name != 'peer_release_key.json' and common.get('app/' + name) != content:
                raise ValueError('Desktop files differ from the signed peer: ' + name)
        common['app/update/public.json'] = peer_installer.encoded(peer_installer._key(update_key))
        for item in (metadata, bundle):
            common['app/update/' + item.name] = item.read_bytes()
    artifacts = []
    for target in ('arch-linux', 'windows-x64'):
        if platform not in ('all', target):
            continue
        entries = dict(common)
        if target == 'arch-linux':
            entries['Install Syncslop.sh'] = public_file(source, 'desktop/install-linux.sh')
            entries['Open Syncslop.sh'] = public_file(source, 'desktop/open-linux.sh')
            encode, suffix = tar_bytes, '.tar.gz'
        else:
            if cache is None:
                raise ValueError('Windows packaging requires an external --dependency-cache')
            entries['desktop/syncslop.ico'] = public_file(source, 'desktop/syncslop.ico')
            entries.update(windows_dependencies(source, Path(cache), download))
            entries['Install Syncslop.cmd'] = public_file(source, 'desktop/install-windows.cmd').replace(b'\r\n', b'\n').replace(b'\n', b'\r\n')
            entries['desktop/install-windows-desktop.ps1'] = public_file(source, 'desktop/install-windows-desktop.ps1')
            encode, suffix = zip_bytes, '.zip'
        entries['desktop-package.json'] = manifest(entries, target)
        data = encode(entries)
        name = 'syncslop-' + label + '-' + target + suffix
        (output / name).write_bytes(data)
        artifacts.append({'filename': name, 'bytes': len(data), 'sha256': digest(data)})
    (output / 'desktop-artifacts.json').write_text(json.dumps({'label': label, 'signed': False, 'artifacts': artifacts}, indent=2) + '\n')
    (output / 'desktop-SHA256SUMS.txt').write_text(''.join(item['sha256'] + '  ' + item['filename'] + '\n' for item in artifacts))
    return artifacts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=SOURCE)
    parser.add_argument('--output', type=Path, default=SOURCE / 'dist/desktop')
    parser.add_argument('--label', default='0.4.6.2', help='Artifact filename only; does not change release metadata')
    parser.add_argument('--platform', choices=('all', 'arch-linux', 'windows-x64'), default='all')
    parser.add_argument('--dependency-cache', type=Path)
    parser.add_argument('--download-dependencies', action='store_true')
    parser.add_argument('--update-key', type=Path, help='Verify and include the signed peer already built in output')
    args = parser.parse_args()
    print(json.dumps(build(args.source, args.output, args.label, platform=args.platform,
                           cache=args.dependency_cache, download=args.download_dependencies, update_key=args.update_key), indent=2))


if __name__ == '__main__':
    main()
