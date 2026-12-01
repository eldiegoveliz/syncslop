#!/usr/bin/env python3
"""Validate the one release identity shared by source, APK, and signed engines."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tomllib
import xml.etree.ElementTree as ET

SOURCE = Path(__file__).resolve().parents[1]
GPL_SHA256 = '3972dc9744f6499f0f9b2dbf76696f2ae7ad8af9b23dde66d6af86c9dfb36986'


def read_release(root=SOURCE, tag=None):
    root = Path(root)
    value = json.loads((root / 'release.json').read_bytes())
    if set(value) != {'version', 'version_code', 'android_package', 'license'}:
        raise ValueError('Unsupported release identity')
    component = r'(?:0|[1-9][0-9]*)'
    match = re.fullmatch(
        rf'(?P<base>{component}\.{component}\.{component}(?:\.[1-9][0-9]*)?)(?:-beta\.(?P<beta>[1-9][0-9]*))?',
        value['version'])
    if not match or type(value['version_code']) is not int or not 14 <= value['version_code'] <= 2100000000:
        raise ValueError('Expected a stable or beta version and an Android code above 13')
    if value['android_package'] != 'dev.syncslop.reporter' or value['license'] != 'GPL-3.0-only':
        raise ValueError('Release package or license changed')
    if tag is not None and tag != 'v' + value['version']:
        raise ValueError('Tag does not match release.json')
    project = tomllib.loads((root / 'pyproject.toml').read_text())['project']
    python_version = match['base'] + ('b' + match['beta'] if match['beta'] else '')
    if project['version'] != python_version or project['license'] != value['license'] or project['license-files'] != ['LICENSE', 'NOTICE']:
        raise ValueError('Python project version or licensing differs from release.json')
    manifest = ET.parse(root / 'android/AndroidManifest.xml').getroot()
    namespace = '{http://schemas.android.com/apk/res/android}'
    if (manifest.get('package'), manifest.get(namespace + 'versionName'), int(manifest.get(namespace + 'versionCode'))) != (
            value['android_package'], value['version'], value['version_code']):
        raise ValueError('Android identity differs from release.json')
    if hashlib.sha256((root / 'LICENSE').read_bytes()).hexdigest() != GPL_SHA256:
        raise ValueError('LICENSE must contain the unmodified GNU GPLv3 text')
    notice = (root / 'NOTICE').read_text()
    if not all(text in notice for text in ('GPL-3.0-only', 'Copyright (c) 2026 Syncslop contributors', 'MIT License', 'External software')):
        raise ValueError('Copyright, prior grant, or third-party notices are missing')
    return {**value, 'tag': 'v' + value['version'], 'prerelease': bool(match['beta'])}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=SOURCE)
    parser.add_argument('--tag')
    parser.add_argument('--github-output', type=Path)
    parser.add_argument('--check-history', action='store_true', help='Require an unused monotone code across version tags')
    args = parser.parse_args()
    value = read_release(args.root, args.tag)
    if args.check_history:
        tags = subprocess.check_output(['git', 'tag', '--list', 'v*'], cwd=args.root, text=True).splitlines()
        for tag in tags:
            if tag == value['tag']:
                continue
            result = subprocess.run(['git', 'show', tag + ':release.json'], cwd=args.root, capture_output=True, text=True)
            if not result.returncode and json.loads(result.stdout)['version_code'] >= value['version_code']:
                raise ValueError('Release version code must exceed every earlier tagged release')
    if args.github_output:
        with args.github_output.open('a') as output:
            for name in ('tag', 'version', 'version_code', 'prerelease'):
                output.write(name + '=' + str(value[name]).lower() + '\n')
    print(json.dumps(value, sort_keys=True))


if __name__ == '__main__':
    main()
