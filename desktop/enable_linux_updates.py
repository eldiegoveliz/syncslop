"""One-time transition for the Arch desktop previews with no trusted update key."""
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import zipfile

CHANNEL = 'https://github.com/eldiegoveliz/syncslop/releases/latest/download/syncslop-peer.json'
PREVIEWS = {
    '348707f459830ba1b7c30924971ee491f065a740c3a5ef64de91018852dbd82b',  # 0.4.6.8
    'f05053c1640ae3339dc703487b4fe7439fd78c80b168e020959a79da05c528d2',  # 0.4.6.9
}


def enable(root, stage):
    import peer_installer as installer
    root = installer._plain(root)
    if not (root / 'activation.json').is_file():
        raise RuntimeError('No existing Syncslop desktop installation found for this user.')
    key = stage / 'public.json'
    metadata = stage / 'syncslop-peer.json'
    bundle = stage / 'syncslop-peer.zip'
    release = installer.verify_metadata(metadata, key)
    installer._bundle(bundle, release, key)
    native = installer._windows_launcher(root)
    from peer_platform import exclusive_lock
    with exclusive_lock(root / 'desktop-install.lock'):
        active = native._read_manifest(root)
        config = root / 'state/config.json'
        if Path(active['config']) != config or not config.is_file():
            raise RuntimeError('Unexpected installation layout. No changes made.')
        if (root / 'peer-updates.json').exists():
            saved = installer._windows_manifest(root)
            if saved['trusted_key'] != installer._key(key):
                raise RuntimeError('This installation uses another signing key.')
            if saved['highest_version'] >= release['version']:
                print('Signed updates are already enabled.')
                return
        elif hashlib.sha256((Path(active['app']) / 'peer_dashboard.js').read_bytes()).hexdigest() not in PREVIEWS:
            raise RuntimeError('This helper is for Arch previews 0.4.6.8 and 0.4.6.9 only.')
        # The native launcher and its activation journal are shared by both desktops.
        installer.adopt_windows(root, key, reviewed_source=True)
        settings = installer._read(config)
        settings['update_channel_url'] = CHANNEL
        installer._json(config, settings)
        installer.update_bundle(root, bundle, metadata, key)
        print('Syncslop updated. Reopen the app. Future updates are in Devices → App updates.')


def main():
    if not sys.platform.startswith('linux'):
        raise RuntimeError('Run this on the Linux laptop.')
    root = Path(os.environ.get('XDG_DATA_HOME', Path.home() / '.local/share')) / 'syncslop-desktop'
    with tempfile.TemporaryDirectory(prefix='syncslop-enable-') as folder:
        stage = Path(folder)
        with zipfile.ZipFile(sys.argv[0]) as archive:
            for name in ('peer_installer.py', 'public.json', 'syncslop-peer.zip', 'syncslop-peer.json'):
                (stage / name).write_bytes(archive.read(name))
        sys.path.insert(0, folder)
        enable(root, stage)


if __name__ == '__main__':
    main()
