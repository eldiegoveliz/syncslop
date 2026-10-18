#!/usr/bin/env python3
"""Exercise signed APK-to-Termux updates on tiny, disposable installed peers."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import time
import uuid

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))
import peer_installer as installer
from peer_store import PeerStore, canonical
from tools.verify_peer_installation import keypair, eventually, capture, retained_plan, assert_plan
from tools.verify_peer_update_controls import Browser


def verify(root, old_engine=False):
    private, public = keypair(root)
    source = root / 'source'
    source.mkdir()
    for name in installer.ALLOWED - {'peer_release_key.json'}:
        shutil.copy2(SOURCE / name, source / name)
    app = source / 'peer_app.py'
    original = app.read_text()
    if old_engine:
        app.write_text(original.replace("'/api/update-drain'", "'/api/unsupported-drain'"))
    else:
        needle = '    def _work_local(self):\n'
        assert original.count(needle) == 1
        app.write_text(original.replace(needle, needle +
            "        if (self.private / 'proof-batch').exists():\n"
            "            (self.private / 'proof-entered').touch()\n"
            "            deadline = time.monotonic() + 20\n"
            "            while (self.private / 'proof-batch').exists() and time.monotonic() < deadline:\n"
            "                time.sleep(0.05)\n"))
    home = root / 'home'
    home.mkdir()
    config = installer.InstallConfig(home=home, platform='termux', startup=False, open_browser=False)
    state = config.state_dir
    try:
        installer.install_source(config, source, version=1, reviewed_source=True, trusted_public_key=public)
        saved = installer._read(state / 'device.json')
        identity = saved['device_id']
        payload = capture(state, b'saved outgoing work', 'queued.txt')
        database = retained_plan(state)
        browser = Browser(state)
        journal_result = browser.action('updates.check')
        assert journal_result['available'] is False
        journal = Path(saved['private_dir']) / 'controls.sqlite3'
        with closing(sqlite3.connect(journal)) as db:
            journal_rows = list(db.execute('SELECT id,action,state,result FROM jobs ORDER BY id'))
        installer.control(state, 'stop')
        partial = b'one small incoming transfer survives an engine update'
        digest = hashlib.sha256(partial).hexdigest()
        store = PeerStore(saved)
        try:
            version = {'collection': 'files', 'path': 'incoming.txt', 'kind': 'file', 'digest': digest,
                       'size': len(partial), 'clock': {'fixture-peer': 1}, 'origin': 'fixture-peer'}
            version['id'] = hashlib.sha256(canonical(version)).hexdigest()
            store.offer('fixture-peer', [version], {'files'})
            assert store.upload('fixture-peer', digest, len(partial), 0, partial[:7]) == {'offset': 7, 'complete': False}
        finally:
            store.close()
        installer.control(state, 'start')
        if not old_engine:
            (Path(saved['private_dir']) / 'proof-batch').touch()
            eventually(lambda: (Path(saved['private_dir']) / 'proof-entered').exists())
        # The candidate is a real signed source bundle from this checkout.
        release = installer.build_bundle(SOURCE, root / 'engine-2.zip', private, public, version=2)
        args = dict(trusted_public_key=public, home=home, bundle_path=release['bundle_path'], metadata_path=release['metadata_path'])
        inspected = installer.android_action({'action': 'bundle_status'}, **args)
        assert inspected['update_available'] and inspected['current_version'] == 1
        assert installer._manifest(state)['active']['version'] == 1, 'Inspection must never activate code'
        request_id = uuid.uuid4().hex
        accepted = installer.android_action({'action': 'bundle_update', 'request_id': request_id}, **args)
        assert accepted['accepted'] and accepted['request_id'] == request_id
        phase = 'waiting_stop' if old_engine else 'waiting_idle'
        eventually(lambda: installer.update_request_status(state, request_id)['phase'] == phase)
        assert installer._manifest(state)['active']['version'] == 1
        assert payload.read_bytes() == b'saved outgoing work'
        # Retry the same Android IPC after a lost callback: no second request.
        again = installer.android_action({'action': 'bundle_update', 'request_id': request_id}, **args)
        assert again['request_id'] == request_id
        if old_engine:
            installer.control(state, 'stop')
        else:
            (Path(saved['private_dir']) / 'proof-batch').unlink()
        installer.android_action({'action': 'resume_update', 'request_id': request_id}, trusted_public_key=public, home=home)
        eventually(lambda: installer.update_request_status(state, request_id)['phase'] == 'complete', seconds=35)
        assert installer._manifest(state)['active']['version'] == 2
        assert installer._read(state / 'device.json')['device_id'] == identity
        assert payload.read_bytes() == b'saved outgoing work'
        assert_plan(database)
        with closing(sqlite3.connect(journal)) as db:
            assert list(db.execute('SELECT id,action,state,result FROM jobs ORDER BY id')) == journal_rows
        # Simulate loss after the activation committed but before completion was
        # journaled. Resume recognizes exact signed code instead of reapplying.
        request_file = state / 'update-requests' / request_id / 'request.json'
        value = installer._read(request_file)
        value['phase'] = 'activating'
        installer._json(request_file, value)
        installer._worker(state, request_id)
        assert installer.update_request_status(state, request_id)['result']['already_active']
        installer.control(state, 'stop')
        store = PeerStore(saved)
        try:
            assert store.upload_offset(digest, len(partial)) == 7
            assert store.upload('fixture-peer', digest, len(partial), 7, partial[7:])['complete']
            assert store.object_path(digest).read_bytes() == partial
        finally:
            store.close()
        unchanged = installer.android_action({'action': 'bundle_status'}, **args)
        assert unchanged['engine_matches_apk'] and not unchanged['update_available']
    finally:
        (state / 'peer/proof-batch').unlink(missing_ok=True)
        if (state / 'installation.json').exists():
            installer.control(state, 'stop')


def main():
    with tempfile.TemporaryDirectory(prefix='syncslop-bundled-engine-') as temporary:
        for name, old in [('idle', False), ('old-engine', True)]:
            root = Path(temporary) / name
            root.mkdir()
            verify(root, old_engine=old)
    print(json.dumps({'signed_bundled_engine_activation': True, 'idle_batch_drain': True,
                      'old_engine_explicit_stop': True, 'interrupted_commit_retry': True,
                      'same_request_retry': True, 'identity_journal_queues_approvals_preserved': True,
                      'partial_transfer_resumed': True, 'physical_android': False}))


if __name__ == '__main__':
    main()
