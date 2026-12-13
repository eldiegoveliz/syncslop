#!/usr/bin/env python3
"""Build a deterministic standalone peer release with external signing trust."""
import argparse
import json
from pathlib import Path
import re
import sys

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))


def main():
    from peer_installer import build_bundle
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=SOURCE)
    parser.add_argument('--output', type=Path, default=SOURCE / 'dist/syncslop-peer.zip')
    parser.add_argument('--signing-key', type=Path, required=True)
    parser.add_argument('--public-key', type=Path, required=True)
    parser.add_argument('--version', type=int, help='Monotone release number; defaults to the bundled Android version code')
    parser.add_argument('--bundle-url', help='Optional HTTPS address included in signed metadata')
    args = parser.parse_args()
    if args.version is None:
        from release_manifest import read_release
        release = read_release(args.source)
        args.version = release['version_code']
        if args.bundle_url is None and args.output.name == 'syncslop-peer.zip':
            args.bundle_url = ('https://github.com/eldiegoveliz/syncslop/releases/download/v'
                               + release['version'] + '/syncslop-peer.zip')
    print(json.dumps(build_bundle(args.source, args.output, args.signing_key,
                                 args.public_key, args.version, bundle_url=args.bundle_url)))


if __name__ == '__main__':
    main()
