#!/usr/bin/env python3
"""Sign and verify the exact GitHub Release asset set, without publishing it."""
import argparse
import base64
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import zipfile

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))
import peer_installer as installer
from tools.release_manifest import read_release
from tools.verify_peer_release import KIT_PACKAGE

ASSETS = ('syncslop-android.apk', 'syncslop-android.json', 'syncslop-linux.zip', 'syncslop-linux.json',
          'syncslop-termux.zip', 'syncslop-termux.json', 'syncslop-windows.zip', 'syncslop-windows.json',
          'syncslop-agent.zip', 'syncslop-agent.json', 'syncslop-web.zip', 'syncslop-install-laptop',
          'syncslop-source.tar.gz', 'syncslop-release-public.json')
SIGNED = ('SHA256SUMS', 'SHA256SUMS.sig', 'release-manifest.json')


def digest(path):
    checksum = hashlib.sha256()
    with path.open('rb') as source:
        for body in iter(lambda: source.read(1024 * 1024), b''):
            checksum.update(body)
    return checksum.hexdigest()


def inventory(directory):
    return {name: {'bytes': (directory / name).stat().st_size, 'sha256': digest(directory / name)} for name in ASSETS}


def sign(message, key):
    return subprocess.check_output(['openssl', 'dgst', '-sha256', '-sign', str(key)], input=message)


def verify_bytes(message, signature, public_key):
    key = installer._key(public_key)
    modulus = int(key['n'], 16)
    size = (modulus.bit_length() + 7) // 8
    digest_info = installer.SIGN_PREFIX + hashlib.sha256(message).digest()
    expected = b'\0\1' + b'\xff' * (size - len(digest_info) - 3) + b'\0' + digest_info
    if (len(signature) != size or int.from_bytes(signature, 'big') >= modulus or
            pow(int.from_bytes(signature, 'big'), key['e'], modulus).to_bytes(size, 'big') != expected):
        raise ValueError('Checksum signature is invalid')


def check_payloads(directory, identity, public_key):
    key = installer._key(public_key)
    if installer._key(directory / 'syncslop-release-public.json') != key:
        raise ValueError('Release public key differs from selected trust')
    for platform in ('linux', 'termux'):
        bundle = directory / ('syncslop-' + platform + '.zip')
        release = installer.verify_metadata(bundle.with_suffix('.json'), key)
        contents = installer._bundle(bundle, release, key)
        if release['version'] != identity['version_code']:
            raise ValueError('Device engine and release versions differ')
        for name in ('LICENSE', 'NOTICE'):
            if contents[name] != (SOURCE / name).read_bytes():
                raise ValueError('Engine license or notices differ from source')
    metadata = json.loads((directory / 'syncslop-windows.json').read_bytes())
    release = metadata['release']
    installer._signature(release, metadata['signature'], key)
    if release['package'] != KIT_PACKAGE or release['version'] != identity['version_code'] or release['sha256'] != digest(directory / 'syncslop-windows.zip'):
        raise ValueError('Windows kit and release identity differ')
    with zipfile.ZipFile(directory / 'syncslop-windows.zip') as archive:
        for name in ('LICENSE', 'NOTICE'):
            if archive.read(name) != (SOURCE / name).read_bytes():
                raise ValueError('Windows license or notices differ from source')
    app = json.loads((directory / 'syncslop-android.json').read_bytes())
    if (app['signed'] is not True or app['version_code'] != identity['version_code'] or
            app['version_name'] != identity['version'] or app['package'] != identity['android_package'] or
            app['sha256'] != digest(directory / 'syncslop-android.apk')):
        raise ValueError('Only a signed, matching Android APK can enter a release')
    with zipfile.ZipFile(directory / 'syncslop-android.apk') as archive:
        for name in ('LICENSE', 'NOTICE'):
            if archive.read('assets/' + name) != (SOURCE / name).read_bytes():
                raise ValueError('APK license or notices differ from source')
        # An APK upgrade must carry the exact matching engine, not just a link.
        if archive.read('assets/peer_bundle.zip') != (directory / 'syncslop-termux.zip').read_bytes():
            raise ValueError('APK does not contain the released Termux engine')
        if archive.read('assets/peer_bundle.json') != (directory / 'syncslop-termux.json').read_bytes():
            raise ValueError('APK engine metadata differs from the release')
    with tarfile.open(directory / 'syncslop-source.tar.gz') as archive:
        for name in ('LICENSE', 'NOTICE', 'release.json', 'android/AndroidManifest.xml', 'tools/build_reporter_apk.py'):
            source = archive.extractfile('syncslop/' + name)
            if source is None or source.read() != (SOURCE / name).read_bytes():
                raise ValueError('Corresponding source differs from the release checkout')


def verify(directory, public_key, tag=None):
    identity = read_release(tag=tag)
    if {path.name for path in directory.iterdir()} != set(ASSETS + SIGNED):
        raise ValueError('Release directory must contain exactly the approved assets')
    value = json.loads((directory / 'release-manifest.json').read_bytes())
    release = value['release']
    installer._signature(release, value['signature'], installer._key(public_key))
    if (release['identity'] != identity or release['assets'] != inventory(directory) or
            release['source_commit'] != subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=SOURCE, text=True).strip()):
        raise ValueError('Signed release inventory or source commit differs')
    sums = ''.join(release['assets'][name]['sha256'] + '  ' + name + '\n' for name in sorted(ASSETS)).encode()
    if (directory / 'SHA256SUMS').read_bytes() != sums:
        raise ValueError('Checksum list differs from signed inventory')
    verify_bytes(sums, (directory / 'SHA256SUMS.sig').read_bytes(), public_key)
    check_payloads(directory, identity, public_key)
    return release


def package(directory, signing_key, public_key, tag=None):
    identity = read_release(tag=tag)
    if {path.name for path in directory.iterdir()} != set(ASSETS):
        actual = {path.name for path in directory.iterdir()}
        raise ValueError('Release file set differs: missing=' + repr(sorted(set(ASSETS) - actual)) +
                         ', unexpected=' + repr(sorted(actual - set(ASSETS))))
    check_payloads(directory, identity, public_key)
    release = {'format': 1, 'identity': identity, 'source_commit': subprocess.check_output(
        ['git', 'rev-parse', 'HEAD'], cwd=SOURCE, text=True).strip(), 'assets': inventory(directory)}
    envelope = {'release': release, 'signature': base64.b64encode(sign(installer.encoded(release), signing_key)).decode()}
    (directory / 'release-manifest.json').write_bytes(installer.encoded(envelope) + b'\n')
    sums = ''.join(release['assets'][name]['sha256'] + '  ' + name + '\n' for name in sorted(ASSETS)).encode()
    (directory / 'SHA256SUMS').write_bytes(sums)
    (directory / 'SHA256SUMS.sig').write_bytes(sign(sums, signing_key))
    return verify(directory, public_key, tag)


def verify_uploaded(directory, metadata, identity):
    """Do not publish stale draft assets left over from an earlier attempt."""
    assets = metadata.get('assets', [])
    expected = set(ASSETS + SIGNED)
    if (metadata.get('draft') is not True or metadata.get('tag_name') != identity['tag'] or
            metadata.get('prerelease') != identity['prerelease'] or
            len(assets) != len(expected) or {asset['name'] for asset in assets} != expected):
        raise ValueError('GitHub draft identity or uploaded asset set differs')
    for asset in assets:
        path = directory / asset['name']
        if asset.get('size') != path.stat().st_size or asset.get('digest') != 'sha256:' + digest(path):
            raise ValueError('Uploaded release bytes differ from the signed local assets')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory', type=Path, required=True)
    parser.add_argument('--public-key', type=Path, required=True)
    parser.add_argument('--signing-key', type=Path)
    parser.add_argument('--tag')
    parser.add_argument('--uploaded-json', type=Path, help='GitHub draft response after upload, before publication')
    args = parser.parse_args()
    if args.signing_key and args.signing_key.resolve().is_relative_to(SOURCE):
        parser.error('Keep private signing keys outside the checkout')
    release = package(args.directory, args.signing_key, args.public_key, args.tag) if args.signing_key else verify(args.directory, args.public_key, args.tag)
    if args.uploaded_json:
        verify_uploaded(args.directory, json.loads(args.uploaded_json.read_bytes()), release['identity'])
    print(json.dumps({'tag': release['identity']['tag'], 'verified_assets': len(release['assets'])}))


if __name__ == '__main__':
    main()
