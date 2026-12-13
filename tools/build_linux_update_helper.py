"""Build a standalone migration helper using the existing signed release."""
import argparse
from pathlib import Path
import sys
import zipfile

source = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(source))
import peer_installer


def build(directory, key):
    metadata = directory / 'syncslop-peer.json'
    bundle = directory / 'syncslop-peer.zip'
    release = peer_installer.verify_metadata(metadata, key)
    peer_installer._bundle(bundle, release, key)
    with zipfile.ZipFile(directory / 'syncslop-update.pyz', 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.write(source / 'desktop/enable_linux_updates.py', '__main__.py')
        archive.write(source / 'peer_installer.py', 'peer_installer.py')
        archive.write(key, 'public.json')
        for item in (metadata, bundle):
            archive.write(item, item.name)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('directory', type=Path)
    parser.add_argument('--public-key', required=True, type=Path)
    args = parser.parse_args()
    build(args.directory, args.public_key)
