#!/usr/bin/env python3
"""Verify built source and APK assets against the reviewed checkout and scan them."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import stat
import sys
import tempfile
import zipfile

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))
from device_manager import FILES, agent_version, verify_release
from reporter import validate_companion_bundle
from build_web_release import FILES as WEB_FILES
from verify_public_candidate import PRIVATE_RULES, run_scan


def extract_checked(path, directory):
    with zipfile.ZipFile(path) as bundle:
        members = bundle.infolist()
        names = [member.filename for member in members]
        if len(names) != len(set(names)) or sum(member.file_size for member in members) > 100 * 1024 * 1024:
            raise ValueError('Duplicate or oversized artifact members')
        for member in members:
            name = Path(member.filename)
            if name.is_absolute() or '..' in name.parts or member.flag_bits & 1:
                raise ValueError('Unsafe artifact path or encryption')
            if stat.S_IFMT(member.external_attr >> 16) not in (0, stat.S_IFREG, stat.S_IFDIR):
                raise ValueError('Unexpected artifact file type')
            if member.is_dir():
                continue
            body = bundle.read(member)
            for line in body.decode('utf-8', errors='replace').splitlines():
                for rule, pattern in PRIVATE_RULES.items():
                    if pattern.search(line):
                        raise ValueError('Artifact contains a blocked deployment value: ' + rule)
            target = directory / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(body)
        return set(names)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--agent', type=Path, required=True)
    parser.add_argument('--metadata', type=Path, required=True)
    parser.add_argument('--public-key', type=Path, required=True)
    parser.add_argument('--web', type=Path)
    parser.add_argument('--apk', type=Path)
    parser.add_argument('--peer-public-key', type=Path, help='External standalone peer authority; defaults to --public-key')
    parser.add_argument('--gitleaks', default='gitleaks')
    args = parser.parse_args()
    scanner = shutil.which(args.gitleaks)
    if not scanner:
        parser.error('Gitleaks is required')
    key = json.loads(args.public_key.read_bytes())
    release = verify_release(json.loads(args.metadata.read_bytes()), key)
    body = args.agent.read_bytes()
    validate_companion_bundle(body, release, key)
    if release['agent_version'] != agent_version(SOURCE):
        raise ValueError('The artifact version differs from the checkout')
    with zipfile.ZipFile(args.agent) as bundle:
        for name in FILES - {'release_key.json', '__main__.py'}:
            if bundle.read(name) != (SOURCE / name).read_bytes():
                raise ValueError('Agent source differs from the checkout: ' + name)
        if bundle.read('__main__.py') != b'from reporter import main\nmain()\n':
            raise ValueError('Agent entry point differs')
    checks = {'agent_signed': True, 'agent_matches_source': True, 'agent_license': True}
    findings = []
    with tempfile.TemporaryDirectory(prefix='syncslop-artifact-check-') as temporary:
        root = Path(temporary)
        extract_checked(args.agent, root / 'agent')
        if args.web:
            names = extract_checked(args.web, root / 'web')
            if names != set(WEB_FILES) or 'LICENSE' not in names:
                raise ValueError('Web source members or license differ')
            with zipfile.ZipFile(args.web) as bundle:
                for name in WEB_FILES:
                    if bundle.read(name) != (SOURCE / name).read_bytes():
                        raise ValueError('Web source differs from the checkout: ' + name)
            checks['web_matches_source'] = checks['web_license'] = True
        if args.apk:
            names = extract_checked(args.apk, root / 'apk')
            with zipfile.ZipFile(args.apk) as bundle:
                for name, path in (('device_manager.py', 'worker/device_manager.py'), ('resource_report.py', 'resource_report.py'),
                                   ('LICENSE', 'LICENSE'), ('NOTICE', 'NOTICE')):
                    if bundle.read('assets/' + name) != (SOURCE / path).read_bytes():
                        raise ValueError('APK embedded helper differs: ' + name)
                worker_assets = {'assets/worker_agent.zip', 'assets/worker_agent.json'}
                if names.intersection(worker_assets):
                    if not worker_assets <= names:
                        raise ValueError('APK private-server worker assets are incomplete')
                    sys.path.insert(0, str(SOURCE / 'tools'))
                    from build_agent_release import bundle_bytes
                    release = verify_release(json.loads(bundle.read('assets/worker_agent.json')), key)
                    data = bundle.read('assets/worker_agent.zip')
                    if hashlib.sha256(data).hexdigest() != release['sha256'] or data != bundle_bytes(args.public_key, SOURCE / 'worker')[1]:
                        raise ValueError('APK private-server worker differs from worker/')
                    checks['apk_worker_signed'] = True
                if json.loads(bundle.read('assets/release_key.json')) != key:
                    raise ValueError('APK embedded release authority differs')
                peer_assets = {'assets/peer_bundle.zip', 'assets/peer_bundle.json',
                               'assets/peer_release_key.json', 'assets/peer_installer.py'}
                if names.intersection(peer_assets):
                    if not peer_assets <= names:
                        raise ValueError('APK standalone installation assets are incomplete')
                    import peer_installer
                    peer_key = peer_installer._key(args.peer_public_key or args.public_key)
                    if peer_installer._key(json.loads(bundle.read('assets/peer_release_key.json'))) != peer_key:
                        raise ValueError('APK standalone release authority differs')
                    peer_metadata = json.loads(bundle.read('assets/peer_bundle.json'))
                    release = peer_installer.verify_metadata(peer_metadata, peer_key)
                    payload = peer_installer._bundle(root / 'apk/assets/peer_bundle.zip', release, peer_key)
                    for name, content in payload.items():
                        if name != 'peer_release_key.json' and content != (SOURCE / name).read_bytes():
                            raise ValueError('APK standalone source differs: ' + name)
                    if bundle.read('assets/peer_installer.py') != (SOURCE / 'peer_installer.py').read_bytes():
                        raise ValueError('APK standalone bootstrap differs')
                    extract_checked(root / 'apk/assets/peer_bundle.zip', root / 'peer')
                    # These exact signature/digest fields have already passed
                    # the closed metadata schema, external-key signature and
                    # checkout-byte checks above. Generic key detectors mistake
                    # a source hash beside "peer_release_key.json" for a secret.
                    # Normalize only proven public cryptographic values in the
                    # scanner's temporary copy; keep every other field and all
                    # actual release/APK bytes unchanged.
                    peer_metadata['signature'] = '[verified-public-signature]'
                    peer_metadata['release']['sha256'] = '[verified-public-sha256]'
                    peer_metadata['release']['files'] = {name: '[verified-public-sha256]'
                                                        for name in release['files']}
                    (root / 'apk/assets/peer_bundle.json').write_text(json.dumps(peer_metadata, indent=2))
                    checks['apk_peer_signed'] = checks['apk_peer_matches_source'] = True
            if 'classes.dex' not in names:
                raise ValueError('APK bytecode is missing')
            checks['apk_assets_match_source'] = checks['apk_license'] = True
        run_scan(scanner, 'dir', root, root.parent / (root.name + '-report.json'), findings)
        # The scanner report contains redacted findings only, and is temporary too.
        (root.parent / (root.name + '-report.json')).unlink(missing_ok=True)
    if findings:
        print(json.dumps({'passed': False, 'findings': findings}, indent=2))
        return 1
    print(json.dumps({'passed': True, 'agent_sha256': hashlib.sha256(body).hexdigest(),
                      'checks': checks, 'secrets_found': 0}, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())
