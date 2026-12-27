#!/usr/bin/env python3
"""Build an explicit source bundle signed with an externally supplied release key."""
import argparse
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import zipfile

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))
from device_manager import FILES, agent_version, verify_release


def bundle_bytes(public_key, source=SOURCE):
    """The exact, reproducible bundle for a source tree; signing never changes these bytes."""
    key = json.loads(Path(public_key).read_bytes())
    source = Path(source)
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, 'w') as bundle:
        for name in sorted(FILES):
            body = (b'from reporter import main\nmain()\n' if name == '__main__.py' else
                    json.dumps(key).encode() if name == 'release_key.json' else (source / name).read_bytes())
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.external_attr = 0o100600 << 16
            bundle.writestr(info, body, compress_type=zipfile.ZIP_DEFLATED)
    return key, stream.getvalue()


def build(output, signing_key, public_key, created_at=0, source=SOURCE):
    key, data = bundle_bytes(public_key, source)
    release = {'version': 1, 'package': 'syncslop-agent', 'agent_version': agent_version(source),
               'download_path': '/download/agent.zip', 'bytes': len(data),
               'sha256': hashlib.sha256(data).hexdigest(), 'created_at': created_at}
    message = json.dumps(release, sort_keys=True, separators=(',', ':')).encode()
    signature = subprocess.check_output(['openssl', 'dgst', '-sha256', '-sign', str(signing_key)], input=message)
    metadata = {'release': release, 'signature': base64.b64encode(signature).decode()}
    verify_release(metadata, key)
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(data)
    output.with_suffix('.json').write_text(json.dumps(metadata, indent=2) + '\n')
    return release


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--signing-key', type=Path, required=True)
    parser.add_argument('--public-key', type=Path, required=True)
    parser.add_argument('--output', type=Path, default=SOURCE / 'dist/syncslop-agent.zip')
    parser.add_argument('--created-at', type=int, default=int(os.environ.get('SOURCE_DATE_EPOCH', '0')))
    parser.add_argument('--source', type=Path, default=SOURCE,
                        help='worker source tree; worker/ holds the private-server worker')
    args = parser.parse_args()
    if args.signing_key.resolve().is_relative_to(SOURCE):
        parser.error('Keep private signing keys outside the source tree')
    release = build(args.output, args.signing_key, args.public_key, args.created_at, args.source.resolve())
    print(json.dumps({'artifact': str(args.output), **release}))


if __name__ == '__main__':
    main()
