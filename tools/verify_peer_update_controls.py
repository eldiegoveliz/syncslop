#!/usr/bin/env python3
"""Prove signed browser uploads and restart after accepted-update process loss."""
from http.cookiejar import CookieJar
from contextlib import closing
import json
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))
from tools.verify_peer_installation import keypair, eventually, capture
import peer_installer as installer


class Browser:
    def __init__(self, state):
        manifest = installer._manifest(state)
        ticket = installer._local(state, manifest, '/api/ticket', {})['url']
        parsed = urllib.parse.urlsplit(ticket)
        self.url = 'http://127.0.0.1:' + str(parsed.port)
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
        code = urllib.parse.parse_qs(parsed.fragment)['ticket'][0]
        self.request('/api/session', {'ticket': code})

    def request(self, path, value=None, *, raw=None):
        body = raw if raw is not None else installer.encoded(value) if value is not None else None
        request = urllib.request.Request(self.url + path, body, headers={
            'Origin': self.url, 'Content-Type': 'application/octet-stream' if raw is not None else 'application/json'})
        with self.opener.open(request, timeout=8) as response:
            return json.load(response)

    def action(self, action, args=None, *, wait=True):
        identifier = uuid.uuid4().hex
        accepted = self.request('/api/actions', {'id': identifier, 'action': action, 'args': args or {}})
        assert accepted['id'] == identifier
        if not wait:
            return identifier
        def finished():
            job = self.request('/api/jobs/' + identifier)
            if job['state'] == 'failed':
                raise AssertionError(action + ': ' + job['result'].get('message', 'Failed'))
            return job['result'] if job['state'] == 'done' else None
        return eventually(finished)


def verify(base, *, crash_after_acceptance):
    source = base / 'source'
    source.mkdir()
    for name in installer.REQUIRED - {'peer_release_key.json'}:
        shutil.copy2(SOURCE / name, source / name)
    private, public = keypair(base)
    normal_app = (source / 'peer_app.py').read_text()
    if crash_after_acceptance:
        # The fault happens after the journal commits acceptance but before the
        # external installer's release marker. Only this owned fixture exits.
        needle = "                    if release_update:\n"
        assert normal_app.count(needle) == 1
        (source / 'peer_app.py').write_text(normal_app.replace(needle,
            "                    if release_update:\n                        os._exit(91)\n"))
    home = base / 'home'
    home.mkdir()
    config = installer.InstallConfig(home=home, startup=False, open_browser=False)
    state = config.state_dir
    try:
        installed = installer.install_source(config, source, reviewed_source=True, trusted_public_key=public)
        identity = installed['device_id']
        payload = capture(state, b'pending local bytes survive GUI update', 'preserved.txt')
        candidate = base / 'candidate'
        shutil.copytree(source, candidate)
        (candidate / 'peer_app.py').write_text(normal_app)
        (candidate / 'peer_dashboard.html').write_bytes((candidate / 'peer_dashboard.html').read_bytes() +
                                                      b'\n<!-- real uploaded release two -->\n')
        release = installer.build_bundle(candidate, base / 'release-2.zip', private, public, 2)
        browser = Browser(state)
        staged = browser.action('updates.stage', {'metadata': installer._read(release['metadata_path'])})
        identifier = staged['upload_id']
        body = Path(release['bundle_path']).read_bytes()
        uploaded = browser.request('/api/update-upload/' + identifier, raw=body)
        assert uploaded['uploaded']
        selected = browser.action('updates.check', {'upload_id': identifier})
        assert selected['available'] and selected['signature_verified']
        request_id = browser.action('updates.install', {'upload_id': identifier}, wait=False)
        journal = Path(installer._read(state / 'device.json')['private_dir']) / 'controls.sqlite3'
        def accepted_update():
            with closing(sqlite3.connect(journal)) as database:
                row = database.execute('SELECT state,result FROM jobs WHERE id=?', (request_id,)).fetchone()
                if row and row[0] == 'failed':
                    raise AssertionError('Uploaded update control failed')
                return json.loads(row[1]) if row and row[0] == 'done' else None
        accepted = eventually(accepted_update)
        if crash_after_acceptance:
            directory = state / 'update-requests' / accepted['request_id']
            assert not (directory / 'released').exists()
            eventually(lambda: not installer.control(state, 'status')['running'])
            try:
                installer.control(state, 'start')
            except installer.InstallError:
                # The separate updater may replace the restarting process
                # after its journal recovery releases the accepted request.
                pass
        eventually(lambda: installer._manifest(state)['active']['version'] == 2, seconds=35)
        def healthy():
            try:
                current = installer.control(state, 'status')
                return current if current.get('engine_ready') else None
            except installer.InstallError:
                return None
        current = eventually(healthy, seconds=25)
        assert browser.request('/api/status')['device_id'] == identity
        assert current['device_id'] == identity and payload.read_bytes() == b'pending local bytes survive GUI update'
        eventually(lambda: installer.update_request_status(state, accepted['request_id'])['phase'] == 'complete')
        assert accepted_update()['request_id'] == accepted['request_id']
    finally:
        if (state / 'installation.json').exists():
            installer.control(state, 'stop')


def main():
    with tempfile.TemporaryDirectory(prefix='syncslop-gui-update-proof-') as temporary:
        for name, crash in [('ordinary', False), ('acknowledged-crash', True)]:
            root = Path(temporary) / name
            root.mkdir()
            verify(root, crash_after_acceptance=crash)
    print(json.dumps({'signed_browser_upload': True, 'actual_update_activation': True,
                      'accepted_update_crash_recovery': True, 'device_identity_and_bytes_preserved': True}))


if __name__ == '__main__':
    main()
