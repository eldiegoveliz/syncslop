#!/usr/bin/env python3
"""Fetch exactly pinned official wheels for the Windows release kit, without pip."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import urllib.parse
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from desktop.peer_windows_vendor import WHEEL_LOCKS


def download(url, limit):
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != 'https' or parsed.hostname not in ('pypi.org', 'files.pythonhosted.org'):
        raise ValueError('Dependency URL is outside the pinned official package host')
    with urllib.request.urlopen(url, timeout=45) as response:
        final = urllib.parse.urlsplit(response.url)
        if final.scheme != 'https' or final.hostname not in ('pypi.org', 'files.pythonhosted.org'):
            raise ValueError('Dependency redirected outside the official package host')
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError('Dependency exceeds the bounded download size')
    return data


def atomic(path, data):
    fd, name = tempfile.mkstemp(prefix='download-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as output:
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=Path(__file__).resolve().parents[1] / 'dist/windows-tls')
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    metadata, entries, total = {}, [], 0
    for filename, checksum in WHEEL_LOCKS.items():
        path = args.output / filename
        if path.is_symlink():
            raise ValueError('Wheel cache cannot be a symlink')
        if path.exists():
            if hashlib.sha256(path.read_bytes()).hexdigest() != checksum:
                raise ValueError('Cached dependency differs from its pinned hash')
        else:
            package, version = filename.split('-', 2)[:2]
            if package not in metadata:
                metadata[package] = json.loads(download('https://pypi.org/pypi/' + package + '/' + version + '/json', 4 * 1024 * 1024))
            item = next((entry for entry in metadata[package]['urls'] if entry['filename'] == filename), None)
            if not item or item['digests']['sha256'] != checksum:
                raise ValueError('Official dependency metadata differs from the source lock')
            data = download(item['url'], 32 * 1024 * 1024)
            if hashlib.sha256(data).hexdigest() != checksum:
                raise ValueError('Downloaded dependency failed its pinned hash')
            atomic(path, data)
        total += path.stat().st_size
        entries.append({'filename': filename, 'sha256': checksum})
    atomic(args.output / 'manifest.json', json.dumps({'schema': 1, 'wheels': entries}, indent=2).encode() + b'\n')
    print(json.dumps({'packages': len(entries), 'bytes': total, 'output': str(args.output)}))


if __name__ == '__main__':
    main()
