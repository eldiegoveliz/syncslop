#!/usr/bin/env python3
"""Build the optional Android helper from explicit SDK and public trust inputs."""
import argparse
import hashlib
import json
import os
import sys
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import zipfile


def worker_release(source, public_key, bundle, metadata):
    """Check the signed private-server worker the APK installs through Termux.

    Returns None when no signed worker is present or it is not signed by this
    APK's release key (a test build). A worker that is signed by that key must
    be exactly the bundle of worker/ at its declared version.
    """
    if not bundle.is_file() or not metadata.is_file():
        return None
    sys.path.insert(0, str(source / 'tools'))
    from build_agent_release import agent_version, bundle_bytes, verify_release
    key, expected = bundle_bytes(public_key, source / 'worker')
    value = json.loads(metadata.read_bytes())
    try:
        release = verify_release(value, key)
    except ValueError:
        return None
    data = bundle.read_bytes()
    if len(data) != release['bytes'] or hashlib.sha256(data).hexdigest() != release['sha256']:
        raise ValueError('Signed worker metadata does not describe its bundle')
    if data != expected:
        raise ValueError('Signed worker differs from worker/; sign the current worker again')
    if release['agent_version'] != agent_version(source / 'worker'):
        raise ValueError('Signed worker version differs from worker/')
    if json.loads((source / 'worker/release_key.json').read_bytes()) != key:
        raise ValueError('worker/release_key.json differs from the APK release key')
    return release


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sdk', type=Path, required=True, help='Android SDK containing the selected platform and build tools')
    parser.add_argument('--public-key', type=Path, required=True, help='External JSON RSA agent-release public key')
    parser.add_argument('--peer-bundle', type=Path, help='Complete externally signed portable peer ZIP')
    parser.add_argument('--peer-metadata', type=Path)
    parser.add_argument('--peer-public-key', type=Path)
    parser.add_argument('--worker-bundle', type=Path, help='Signed private-server worker ZIP (default worker/release/)')
    parser.add_argument('--worker-metadata', type=Path)
    parser.add_argument('--build-tools', default='35.0.0')
    parser.add_argument('--platform', default='android-35')
    parser.add_argument('--keystore', type=Path, help='Existing external APK signing keystore; omit for an unsigned build')
    parser.add_argument('--password-file', type=Path, help='External keystore password file')
    parser.add_argument('--alias', default='syncslop')
    parser.add_argument('--expected-cert-sha256', help='Previously established APK signer fingerprint (hex)')
    parser.add_argument('--output', type=Path, default=Path(__file__).resolve().parents[1] / 'dist/syncslop-reporter.apk')
    args = parser.parse_args()
    source = Path(__file__).resolve().parents[1]
    if bool(args.keystore) != bool(args.password_file):
        parser.error('Pass both --keystore and --password-file for a signed APK')
    for path in (args.keystore, args.password_file):
        if path and path.resolve().is_relative_to(source):
            parser.error('Keep APK signing credentials outside the source tree')
    key = json.loads(args.public_key.read_bytes())
    if not isinstance(key, dict) or type(key.get('e')) is not int or not re.fullmatch('[0-9a-fA-F]{512,}', str(key.get('n'))):
        parser.error('Expected a JSON RSA public key with n and e')
    peer_inputs = (args.peer_bundle, args.peer_metadata, args.peer_public_key)
    if any(peer_inputs) and not all(peer_inputs):
        parser.error('Pass all three peer bundle, metadata, and public-key inputs, or omit all three')
    if all(peer_inputs):
        sys.path.insert(0, str(source))
        import peer_installer
        peer_key = peer_installer._key(args.peer_public_key)
        peer_release = peer_installer.verify_metadata(args.peer_metadata, peer_key)
        peer_installer._bundle(args.peer_bundle, peer_release, peer_key)
        if args.keystore:
            from release_manifest import read_release
            if peer_release['version'] != read_release(source)['version_code']:
                parser.error('Production APK and bundled engine versions differ')
    worker = worker_release(source, args.public_key,
                            args.worker_bundle or source / 'worker/release/syncslop-agent.zip',
                            args.worker_metadata or source / 'worker/release/syncslop-agent.json')
    if args.expected_cert_sha256 and worker is None:
        parser.error('Production APKs carry the private-server worker signed by the APK release key')
    build_tools = args.sdk / 'build-tools' / args.build_tools
    android = args.sdk / 'platforms' / args.platform / 'android.jar'
    for path in (android, *(build_tools / name for name in ('aapt2', 'd8', 'zipalign', 'apksigner'))):
        if not path.is_file():
            parser.error('Missing SDK input: ' + str(path))
    env = {**os.environ, 'JAVA_TOOL_OPTIONS': '-Xmx256m'}
    def run(*command, **kwargs):
        subprocess.run([str(value) for value in command], check=True, env=env, **kwargs)
    with tempfile.TemporaryDirectory(prefix='syncslop-apk-') as temporary:
        work = Path(temporary)
        assets = work / 'assets'
        assets.mkdir()
        shutil.copy2(source / 'resource_report.py', assets / 'resource_report.py')
        # The Termux manager is the private-server worker's own, so installs and reports agree.
        shutil.copy2(source / 'worker/device_manager.py', assets / 'device_manager.py')
        if worker is not None:
            shutil.copy2(args.worker_bundle or source / 'worker/release/syncslop-agent.zip', assets / 'worker_agent.zip')
            shutil.copy2(args.worker_metadata or source / 'worker/release/syncslop-agent.json', assets / 'worker_agent.json')
        if all(peer_inputs):
            shutil.copy2(source / 'peer_installer.py', assets / 'peer_installer.py')
            shutil.copy2(args.peer_bundle, assets / 'peer_bundle.zip')
            shutil.copy2(args.peer_metadata, assets / 'peer_bundle.json')
            (assets / 'peer_release_key.json').write_text(json.dumps(peer_key))
        (assets / 'release_key.json').write_text(json.dumps(key))
        for name in ('LICENSE', 'NOTICE'):
            shutil.copy2(source / name, assets / name)
        run(build_tools / 'aapt2', 'compile', '--dir', source / 'android/res', '-o', work / 'resources.zip')
        generated = work / 'generated'
        generated.mkdir()
        run(build_tools / 'aapt2', 'link', '--java', generated, '-o', work / 'unsigned.apk', '-I', android,
            '--manifest', source / 'android/AndroidManifest.xml', '-A', assets, work / 'resources.zip')
        classes = work / 'classes'
        classes.mkdir()
        run('javac', '-encoding', 'UTF-8', '--release', '8', '-classpath', android, '-d', classes,
            *sorted((source / 'android/src').rglob('*.java')), *sorted(generated.rglob('*.java')))
        dex = work / 'dex'
        dex.mkdir()
        run(build_tools / 'd8', '--min-api', '26', '--lib', android, '--output', dex, *sorted(classes.rglob('*.class')))
        with zipfile.ZipFile(work / 'unsigned.apk', 'a', zipfile.ZIP_DEFLATED) as bundle:
            bundle.write(dex / 'classes.dex', 'classes.dex')
        run(build_tools / 'zipalign', '-f', '-p', '4', work / 'unsigned.apk', work / 'aligned.apk')
        args.output.parent.mkdir(parents=True, exist_ok=True)
        if args.keystore:
            run(build_tools / 'apksigner', 'sign', '--ks', args.keystore, '--ks-key-alias', args.alias,
                '--ks-pass', 'file:' + str(args.password_file), '--v4-signing-enabled', 'false',
                '--out', args.output, work / 'aligned.apk')
            run(build_tools / 'apksigner', 'verify', '--verbose', args.output)
            certificates = subprocess.check_output([str(build_tools / 'apksigner'), 'verify', '--print-certs',
                                                    str(args.output)], env=env, text=True)
            actual = re.findall(r'Signer #\d+ certificate SHA-256 digest: ([0-9a-fA-F]+)', certificates)
            if args.expected_cert_sha256 and actual != [args.expected_cert_sha256.replace(':', '').lower()]:
                raise ValueError('APK signing identity differs from the established release certificate')
        else:
            shutil.copy2(work / 'aligned.apk', args.output)
        badging = subprocess.check_output([str(build_tools / 'aapt2'), 'dump', 'badging', str(args.output)], env=env, text=True)
        package = re.search(r"^package: name='([^']+)' versionCode='([0-9]+)' versionName='([^']+)'", badging, re.MULTILINE)
        if not package:
            raise RuntimeError('Could not read the actual APK version')
        metadata = {'package': package[1], 'version_code': int(package[2]), 'version_name': package[3],
                    'download_path': '/download/phone.apk', 'bytes': args.output.stat().st_size,
                    'sha256': hashlib.sha256(args.output.read_bytes()).hexdigest(), 'signed': bool(args.keystore)}
        args.output.with_suffix('.json').write_text(json.dumps(metadata, indent=2) + '\n')
    print(json.dumps({'apk': str(args.output), **metadata, 'worker_version': worker and worker['agent_version']}))


if __name__ == '__main__':
    main()
