"""Per-user desktop entry point for the existing peer and shared dashboard."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

# CPython's Windows embedded distribution deliberately ignores PYTHONPATH.
sys.path.insert(0, str(Path(__file__).resolve().parent))


def default_install_dir():
    if os.name == 'nt':
        return Path(os.environ['LOCALAPPDATA']) / 'SyncslopDesktop'
    return Path(os.environ.get('XDG_DATA_HOME', Path.home() / '.local/share')) / 'syncslop-desktop'


def open_window(root, manifest):
    sys.path[:0] = [manifest['app'], str(Path(manifest['app']) / 'vendor')]
    from peer_app import load_config, local_request, open_app_window
    config = load_config(manifest['config'])
    runtime = json.loads((Path(config['private_dir']) / 'runtime.json').read_text())
    return open_app_window(local_request(config, runtime, '/api/ticket', {})['url'], root)


def desktop_quote(value):
    # Desktop Exec is parsed by GLib, not a shell. Escape reserved characters,
    # including expansion of % field codes and the second escaping of backslash.
    value = str(value)
    if any(ord(c) < 32 for c in value):
        raise ValueError('Desktop paths cannot contain control characters')
    return '"' + value.replace('\\', '\\\\\\\\').replace('"', '\\\\"').replace('`', '\\\\`').replace('$', '\\\\$').replace('%', '%%') + '"'


def linux_integration(root, *, autostart=False, menu_dir=None, autostart_dir=None):
    from peer_platform import durable_write_json
    menu_dir = menu_dir or Path(os.environ.get('XDG_DATA_HOME', Path.home() / '.local/share')) / 'applications'
    autostart_dir = autostart_dir or Path(os.environ.get('XDG_CONFIG_HOME', Path.home() / '.config')) / 'autostart'
    command = ' '.join(desktop_quote(value) for value in
                       (sys.executable, str(root / 'peer_desktop.py'), '--install-dir', str(root)))
    entry = ('[Desktop Entry]\nType=Application\nName=Syncslop\nComment=Sync files between your devices\n'
             'Exec=' + command + ' open\nIcon=' + str(root / 'syncslop.svg') + '\n'
             'Terminal=false\nCategories=Utility;FileTools;\nStartupWMClass=Syncslop\n'
             'Actions=Stop;\n\n[Desktop Action Stop]\nName=Stop syncing\nExec=' + command + ' stop\n')
    files = {str(menu_dir / 'syncslop-desktop.desktop'): entry}
    if autostart:
        files[str(autostart_dir / 'syncslop-desktop.desktop')] = (
            '[Desktop Entry]\nType=Application\nName=Syncslop\nExec=' + command +
            ' start\nTerminal=false\nX-GNOME-Autostart-enabled=true\n')
    ledger = root / 'desktop-integration.json'
    owned = json.loads(ledger.read_text()) if ledger.exists() else {}
    for filename, content in files.items():
        path = Path(filename)
        if path.exists() and path.read_text() not in (content, owned.get(filename)):
            raise RuntimeError('An existing desktop entry belongs to another installation')
    # Preserve the explicit login preference when rerunning an installation.
    for filename, content in files.items():
        path = Path(filename)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        path.chmod(0o644)
        owned[filename] = content
    durable_write_json(ledger, owned)


def install(root, source, *, data_dir=None, hidden_data=False, autostart=False, menu_dir=None, autostart_dir=None):
    import peer_windows_launcher as native
    from peer_platform import atomic_copy, durable_write_json, exclusive_lock, make_private_directory, validate_root
    root, source = Path(root).absolute(), validate_root(source)
    if hidden_data and (not sys.platform.startswith('linux') or data_dir is not None):
        raise ValueError('--hidden-data requires Linux and cannot be combined with --data-dir')
    if root == source or root in source.parents or source in root.parents:
        raise ValueError('Installation state must be outside the extracted application')
    make_private_directory(root)
    with exclusive_lock(root / 'desktop-install.lock'):
        state = make_private_directory(root / 'state')
        secrets = make_private_directory(root / 'secrets')
        config = state / 'config.json'
        if not config.exists():
            data = Path(data_dir or Path.home() / ('.Syncslop' if hidden_data else 'Syncslop Desktop')).absolute()
            if root == data or root in data.parents or data in root.parents:
                raise ValueError('File storage and private installation must be separate')
            for ancestor in reversed((data, *data.parents)):
                if ancestor.exists() or ancestor.is_symlink():
                    validate_root(ancestor)
            if hidden_data and data.exists() and any(data.iterdir()):
                raise ValueError('The hidden data folder is already populated; choose an empty folder for a new installation')
            data.mkdir(parents=True, exist_ok=True)
            validate_root(data)
            files = data / 'files'
            if files.exists() or files.is_symlink():
                validate_root(files)
            files.mkdir(exist_ok=True)
            durable_write_json(config, {'version': 1, 'private_dir': str(state),
                'secrets_dir': str(secrets), 'syncslop_root': str(data), 'mode': 'device',
                'collections': [{'id': 'files', 'root': str(data / 'files'), 'excludes': []}],
                'peers': [], 'open_browser': False, 'dashboard_port': 0, 'peer_port': 0})
        updates = source / 'update'
        if updates.is_dir():
            import peer_installer as installer
            key = updates / 'public.json'
            metadata = updates / 'syncslop-peer.json'
            bundle = updates / 'syncslop-peer.zip'
            release = installer.verify_metadata(metadata, key)
            contents = installer._bundle(bundle, release, key)
            for filename, body in contents.items():
                if filename != 'peer_release_key.json' and (source / filename).read_bytes() != body:
                    raise ValueError('Signed desktop content differs from ' + filename)
        existing = (root / 'peer-updates.json').exists()
        if existing:
            if not updates.is_dir():
                raise ValueError('A signed installation requires a signed desktop kit')
            if installer.recover_windows(root)['busy']:
                raise ValueError('An update is in progress. Try again when it finishes')
            saved = installer._read(root / 'peer-updates.json', installer.MAX_FILE)
            if saved['trusted_key'] != installer._key(key):
                raise ValueError('Desktop kit signing identity differs')
            if release['version'] < saved['highest_version']:
                raise ValueError('An older kit cannot replace an updated desktop')
            # Unsigned kits could activate themselves over a signed install,
            # which stops its updates. This verified kit takes over again.
            existing = native._read_manifest(root)['version'] == saved['active_native_version']
        for name in ('peer_desktop.py', 'peer_platform.py', 'peer_windows_launcher.py', 'peer_windows_vendor.py'):
            atomic_copy(source / name, root / name)
        icon = source / 'syncslop.svg'
        if icon.is_file():
            atomic_copy(icon, root / icon.name)
        if existing:
            if release['version'] > saved['highest_version']:
                installer.update_bundle(root, bundle, metadata, key)
            manifest = native._read_manifest(root)
        else:
            manifest = native.install_source(root, source, Path(sys.executable), config)
            manifest = native.activate(root, manifest)
            if updates.is_dir():
                installer.adopt_windows(root, key, reviewed_source=True, bundle_path=bundle, metadata_path=metadata)
        if updates.is_dir():
            settings = installer._read(config)
            settings.setdefault('update_channel_url', installer.STABLE_CHANNEL)
            installer._json(config, settings)
            # First activation ran before the trust pin was written. Reload
            # the saved configuration without changing any folder selections.
            if not existing:
                native._run(manifest, 'stop', capture=True, timeout=40)
        if os.name != 'nt':
            linux_integration(root, autostart=autostart, menu_dir=menu_dir, autostart_dir=autostart_dir)
    return manifest


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--install-dir', type=Path, default=default_install_dir())
    parser.add_argument('action', nargs='?', default='open', choices=('install', 'open', 'start', 'stop', 'status'))
    parser.add_argument('--source', type=Path, default=Path(__file__).resolve().parent)
    storage = parser.add_mutually_exclusive_group()
    storage.add_argument('--data-dir', type=Path)
    storage.add_argument('--hidden-data', action='store_true',
                         help='Linux first install: use ~/.Syncslop; existing data is never moved')
    parser.add_argument('--autostart', action='store_true', help='Start syncing at login without opening a window')
    parser.add_argument('--no-window', action='store_true', help='Install/start without opening a window')
    # Explicit locations let packaging checks use disposable desktop directories.
    parser.add_argument('--menu-dir', type=Path, help=argparse.SUPPRESS)
    parser.add_argument('--autostart-dir', type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    import peer_windows_launcher as native
    root = args.install_dir.absolute()
    if args.action == 'status' and not (root / 'activation.json').exists():
        print(json.dumps({'installed': False, 'running': False}))
        return 0
    if args.action == 'install':
        manifest = install(root, args.source, data_dir=args.data_dir, hidden_data=args.hidden_data, autostart=args.autostart,
                           menu_dir=args.menu_dir, autostart_dir=args.autostart_dir)
    else:
        manifest = native._read_manifest(root)
    if args.action in ('install', 'open', 'start'):
        result = native._run(manifest, 'start', capture=True)
        if result.returncode:
            raise RuntimeError('The peer did not start; see state/runtime.log inside the installation folder')
        status = native._health(manifest, require_engine=True)
        window = None
        if args.action != 'start' and not args.no_window:
            window = open_window(root, manifest)
        # The one-use URL and control key are never printed or logged.
        print(json.dumps({'running': True, 'engine_ready': status['engine_ready'], 'window': window}))
        return 0
    result = native._run(manifest, args.action, capture=True)
    if result.returncode:
        raise RuntimeError('The local peer command failed')
    value = json.loads(result.stdout)
    # Status can be shared without leaking local session credentials.
    print(json.dumps({'running': value.get('running', False), 'engine_ready': value.get('engine_ready', False)}))
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except Exception as error:
        message = 'Syncslop desktop could not open: ' + type(error).__name__
        if isinstance(error, RuntimeError):
            message += ': ' + str(error)
        if os.name == 'nt':
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, message, 'Syncslop', 0x10)
        print(message, file=sys.stderr)
        raise SystemExit(1)
