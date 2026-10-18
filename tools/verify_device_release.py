#!/usr/bin/env python3
"""Build a full device release with disposable keys; publish nothing."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))
import peer_installer as installer
from tools.release_manifest import read_release
from tools.package_release import package, verify
from tools.verify_peer_installation import keypair
from tools.verify_peer_release import kit_contents, build_kit, verify_kit


def run(*arguments):
    result = subprocess.run(list(map(str, arguments)), cwd=SOURCE, capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(result.stderr[-4000:])
    return result.stdout


def rejects(check):
    try:
        check()
    except (ValueError, installer.InstallError):
        return
    raise AssertionError('Altered release was accepted')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sdk', type=Path, required=True)
    parser.add_argument('--embedded-archive', type=Path, required=True, help='Previously fetched pinned Windows runtime')
    parser.add_argument('--gitleaks', required=True)
    args = parser.parse_args()
    identity = read_release()
    with tempfile.TemporaryDirectory(prefix='syncslop-device-release-') as temporary:
        root = Path(temporary)
        directory = root / 'dist'
        directory.mkdir()
        private, public = keypair(root)
        for platform in ('linux', 'termux'):
            installer.build_bundle(SOURCE, directory / ('syncslop-' + platform + '.zip'), private, public, identity['version_code'])
        linux = directory / 'syncslop-linux.zip'
        release, contents = kit_contents(installer, SOURCE, linux, linux.with_suffix('.json'), public, args.embedded_archive)
        windows = directory / 'syncslop-windows.zip'
        build_kit(installer, windows, contents, release['version'], private)
        verify_kit(installer, windows, contents, public, release['version'])
        password = root / 'password.txt'
        password.write_text('temporary-release-fixture')
        keystore = root / 'fixture.keystore'
        run('keytool', '-genkeypair', '-alias', 'fixture', '-keyalg', 'RSA', '-keysize', '2048',
            '-validity', '2', '-dname', 'CN=Syncslop disposable fixture', '-keystore', keystore,
            '-storepass:file', password, '-keypass:file', password)
        certificate = subprocess.check_output(['keytool', '-exportcert', '-alias', 'fixture', '-keystore', str(keystore),
                                              '-storepass:file', str(password)])
        fingerprint = hashlib.sha256(certificate).hexdigest()
        run(sys.executable, SOURCE / 'tools/build_reporter_apk.py', '--sdk', args.sdk, '--public-key', public,
            '--peer-bundle', directory / 'syncslop-termux.zip', '--peer-metadata', directory / 'syncslop-termux.json',
            '--peer-public-key', public, '--keystore', keystore, '--password-file', password, '--alias', 'fixture',
            '--expected-cert-sha256', fingerprint, '--output', directory / 'syncslop-android.apk')
        from tools.build_agent_release import build
        build(directory / 'syncslop-agent.zip', private, public)
        run(sys.executable, SOURCE / 'tools/build_web_release.py', '--output', directory / 'syncslop-web.zip')
        run(sys.executable, SOURCE / 'tools/build_laptop_launcher.py', '--output', directory / 'syncslop-install-laptop')
        shutil.copy2(public, directory / 'syncslop-release-public.json')
        run('git', 'archive', '--format=tar.gz', '--prefix=syncslop/', '--output=' + str(directory / 'syncslop-source.tar.gz'), 'HEAD')
        run(sys.executable, SOURCE / 'tools/verify_release_artifacts.py', '--agent', directory / 'syncslop-agent.zip',
            '--metadata', directory / 'syncslop-agent.json', '--public-key', public, '--web', directory / 'syncslop-web.zip',
            '--apk', directory / 'syncslop-android.apk', '--gitleaks', args.gitleaks)
        # Capture an independently checked DER certificate from the real APK.
        signer = run(args.sdk / 'build-tools/35.0.0/apksigner', 'verify', '--print-certs', directory / 'syncslop-android.apk')
        assert fingerprint in signer
        package(directory, private, public, identity['tag'])
        signature = directory / 'SHA256SUMS.sig'
        actual = signature.read_bytes()
        signature.write_bytes(bytes([actual[0] ^ 1]) + actual[1:])
        rejects(lambda: verify(directory, public))
        signature.write_bytes(actual)
        apk = directory / 'syncslop-android.apk'
        with apk.open('ab') as output:
            output.write(b'altered')
        rejects(lambda: verify(directory, public))
        unexpected = directory / 'unsigned.apk'
        unexpected.write_bytes(b'never a published asset')
        rejects(lambda: verify(directory, public))
    print(json.dumps({'real_signed_apk_certificate_checked': True, 'matching_bundled_termux_engine': True,
                      'linux_termux_windows_packages_verified': True, 'corresponding_source_license_and_notices': True,
                      'signed_manifest_and_checksums': True, 'tampering_and_unexpected_assets_rejected': True,
                      'published': False}))


if __name__ == '__main__':
    main()
