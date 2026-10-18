#!/usr/bin/env python3
"""Verify peer vault history with disposable files and authenticated loopback HTTP."""
import argparse
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from peer_engine import PeerEngine
from peer_store import PeerError, RETENTION_SECONDS


class VaultLab:
    """Four independent device stores, generated keys, and real HTTP servers."""

    def __init__(self, root):
        self.root = Path(root)
        self.engines, self.servers, self.configs = {}, {}, {}
        devices = ('source', 'mirror', 'vault-one', 'vault-two')
        try:
            for device in devices:
                base = self.root / device
                private, files = base / 'private', base / 'files'
                private.mkdir(parents=True)
                files.mkdir()
                peers = []
                for other in devices:
                    if other == device:
                        continue
                    pair = ':'.join(sorted((device, other)))
                    key = hashlib.sha256(('generated-vault-fixture:' + pair).encode()).digest()
                    key_file = private / (other + '.key')
                    key_file.write_bytes(key)
                    key_file.chmod(0o600)
                    peers.append({'id': other, 'url': 'http://127.0.0.1:1', 'key_file': str(key_file)})
                collections = []
                if device in ('source', 'mirror'):
                    collections = [{'id': 'shared', 'root': str(files),
                        'archive_targets': ['vault-one', 'vault-two'] if device == 'source' else ['vault-one']}]
                elif device == 'vault-one':
                    # This vault's unrelated folder must never receive source heads.
                    collections = [{'id': 'unrelated', 'root': str(files)}]
                config = {'version': 1, 'device_id': device,
                    'private_dir': str(private), 'syncslop_root': str(base / 'Syncslop'),
                    'collections': collections, 'peers': peers,
                    'vault_sources': ['source', 'mirror'] if device.startswith('vault-') else [],
                    'deletion_guard': {'max_count': 100, 'max_fraction': 1.0}}
                self.configs[device] = config
                self.engines[device] = PeerEngine(config)
        except BaseException:
            self.close()
            raise

    def file(self, device, path):
        return self.root / device / 'files' / path

    def write(self, device, path, payload):
        target = self.file(device, path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payload)
        return target

    def scan(self, device):
        return self.engines[device].scan_complete(max_entries=4)

    def start(self, device):
        self.stop(device)
        server = self.servers[device] = self.engines[device].serve()
        for other, engine in self.engines.items():
            if other != device:
                engine.store.peers[device]['url'] = server.url
                for peer in self.configs[other]['peers']:
                    if peer['id'] == device:
                        peer['url'] = server.url
        return server

    def stop(self, device):
        if device in self.servers:
            self.servers.pop(device).close()

    def restart(self, device):
        self.stop(device)
        self.engines[device].close()
        self.engines[device] = PeerEngine(self.configs[device])
        return self.engines[device]

    def sync(self, source, target, *, rounds=12):
        result = None
        for _ in range(rounds):
            result = self.engines[source].sync_once(target)
            assert not result.get('error'), (source, target, result)
            # Ordinary unshared work can remain queued on a vault-only peer.
            status = self.engines[source].archive_status(include_records=False)
            if not status['targets_pending'].get(target, 0):
                return result
        raise AssertionError(('Vault work did not settle', source, target, result))

    def close(self):
        for server in self.servers.values():
            server.close()
        self.servers.clear()
        for engine in self.engines.values():
            engine.close()


@contextmanager
def vault_laboratory():
    with tempfile.TemporaryDirectory(prefix='syncslop-vault-fixture-') as root:
        lab = VaultLab(root)
        try:
            yield lab
        finally:
            lab.close()


def archive_rows(engine, *, page=1):
    """Read every page so this proof also checks the public paging contract."""
    result = []
    while True:
        rows = engine.list_archives(limit=page, offset=len(result))
        result.extend(rows)
        if len(rows) < page:
            return result


def source_rows(engine, *, page=1):
    result = []
    summary = engine.archive_status(limit=page, offset=0)
    while len(result) < summary['captured_count']:
        rows = engine.archive_status(limit=page, offset=len(result))['records']
        assert rows, 'Source archive pagination stopped before the reported total'
        result.extend(rows)
    return result


def require_bytes(engine, payload):
    digest = hashlib.sha256(payload).hexdigest()
    assert engine.store.object_path(digest).read_bytes() == payload
    return digest


def verify_vault_lifecycle(root):
    """Exercise V1/V2/delete, two vaults, expiry, restore, and local purge."""
    lab = VaultLab(root)
    passed = []
    payloads = (b'generated photograph version one\x00' * 701,
        b'generated photograph version two\x00' * 997)
    path = 'photos/generated.jpg'
    try:
        lab.start('mirror')
        lab.start('vault-one')
        for payload in payloads:
            lab.write('source', path, payload)
            lab.scan('source')
            lab.sync('source', 'mirror')
            assert lab.file('mirror', path).read_bytes() == payload
            lab.scan('mirror')
            assert lab.engines['mirror'].archive_status()['captured_count'] == 0
            lab.sync('source', 'vault-one')
        source = lab.engines['source']
        rows = source_rows(source)
        assert len(rows) == 2
        assert len({r['version_id'] for r in rows}) == 2
        assert {r['digest'] for r in rows} == {hashlib.sha256(p).hexdigest() for p in payloads}
        assert all(r['source'] == 'source' and r['path'] == path for r in rows)
        assert all(r['targets']['vault-one']['state'] == 'archived' for r in rows)
        assert all(r['targets']['vault-two']['state'] == 'pending' for r in rows)
        assert source.archive_status()['pending_count'] == 2
        assert len(archive_rows(lab.engines['vault-one'])) == 2
        assert not archive_rows(lab.engines['vault-two'])
        passed.append('two local versions captured; normal sync imports create no source archives')

        lab.file('source', path).unlink()
        lab.scan('source')
        lab.sync('source', 'mirror')
        assert not lab.file('source', path).exists()
        assert not lab.file('mirror', path).exists()
        assert source.archive_status()['captured_count'] == 2
        future = int(time.time()) + RETENTION_SECONDS + 86400
        for device in ('source', 'mirror', 'vault-one'):
            lab.engines[device].purge_trash(now=future)
        assert not source.list_trash()
        for payload in payloads:
            require_bytes(source, payload)
            require_bytes(lab.engines['vault-one'], payload)
        passed.append('deleted source versions stay pinned for the offline vault beyond 30-day trash expiry')

        for device in ('source', 'mirror', 'vault-one', 'vault-two'):
            lab.restart(device)
        source = lab.engines['source']
        source.collect_garbage(now=future + RETENTION_SECONDS)
        assert source.archive_status()['pending_count'] == 2
        for payload in payloads:
            require_bytes(source, payload)
        lab.start('vault-one')
        lab.start('vault-two')
        lab.start('mirror')
        lab.sync('source', 'vault-two')
        lab.sync('source', 'vault-one')
        lab.sync('source', 'mirror')
        assert source.archive_status()['pending_count'] == 0
        assert source.archive_status()['archived_count'] == 2
        assert all(r['complete'] for r in source_rows(source))
        for device in ('vault-one', 'vault-two'):
            vault = lab.engines[device]
            rows = archive_rows(vault)
            assert len(rows) == 2 and all(r['available'] for r in rows)
            assert all(r['source'] == 'source' for r in rows)
            assert not vault.store.heads('shared', path)
            assert not list((lab.root / device / 'files').iterdir())
            assert source.status()['peers'][device]['received'] == 0
            vault.collect_garbage(now=future + RETENTION_SECONDS)
            for payload in payloads:
                require_bytes(vault, payload)
        passed.append('restarts preserve pending work; the second vault receives without a matching sync collection')
        passed.append('archive receipts stay separate from ordinary sync receipts and heads')

        collected = source.collect_garbage(now=future + RETENTION_SECONDS)['collected']
        digests = {hashlib.sha256(p).hexdigest() for p in payloads}
        assert digests <= set(collected), (digests, collected)
        assert all(not source.store.object_path(d).exists() for d in digests)
        assert not lab.file('source', path).exists() and not lab.file('mirror', path).exists()
        local_rows = archive_rows(lab.engines['vault-one'])
        by_digest = {r['digest']: r for r in local_rows}
        first = by_digest[hashlib.sha256(payloads[0]).hexdigest()]
        second = by_digest[hashlib.sha256(payloads[1]).hexdigest()]
        remote_first = source.list_remote_archives('vault-one', limit=1, offset=0)
        remote_second = source.list_remote_archives('vault-one', limit=1, offset=1)
        assert remote_first['total'] == remote_second['total'] == 2
        assert {remote_first['records'][0]['id'], remote_second['records'][0]['id']} == {first['id'], second['id']}
        restored = lab.root / 'restored-local-v1.jpg'
        lab.engines['vault-one'].restore_archive(first['id'], str(restored))
        assert restored.read_bytes() == payloads[0]
        downloaded = lab.root / 'downloaded-v2.jpg'
        source.restore_remote_archive('vault-one', second['id'], str(downloaded))
        assert downloaded.read_bytes() == payloads[1]
        assert not lab.file('source', path).exists()
        passed.append('all source history bytes are collected; both vault versions remain restorable without resurrection')

        restored_sync = lab.file('source', 'restored/generated.jpg')
        restored_sync.parent.mkdir(parents=True)
        source.restore_remote_archive('vault-one', second['id'], str(restored_sync))
        assert restored_sync.read_bytes() == payloads[1]
        lab.scan('source')
        restored_row = next(r for r in source_rows(source) if r['path'] == 'restored/generated.jpg')
        assert restored_row['version_id'] not in {r['version_id'] for r in rows}
        passed.append('restoring into a synced folder captures a new local version')

        lab.configs['source']['collections'][0]['archive_targets'] = []
        lab.configs['vault-one']['vault_sources'] = []
        source = lab.restart('source')
        vault = lab.restart('vault-one')
        assert {r['id'] for r in archive_rows(vault)} == {r['id'] for r in local_rows}
        assert source.archive_status()['captured_count'] >= 2
        vault.collect_garbage(now=future + RETENTION_SECONDS * 2)
        for payload in payloads:
            require_bytes(vault, payload)
        remaining_restore = lab.root / 'restored-after-disabling.jpg'
        vault.restore_archive(second['id'], str(remaining_restore))
        assert remaining_restore.read_bytes() == payloads[1]
        passed.append('removing source targets and receiver permissions preserves existing local archives')

        try:
            vault.purge_archives([first['id']], confirm='wrong confirmation')
        except PeerError:
            pass
        else:
            raise AssertionError('Local archive purge accepted the wrong confirmation')
        assert len(archive_rows(vault)) == 2
        result = vault.purge_archives([first['id']], confirm='PURGE')
        assert first['id'] in result['purged']
        assert {r['id'] for r in archive_rows(vault)} == {second['id']}
        assert not vault.store.object_path(first['digest']).exists()
        require_bytes(vault, payloads[1])
        assert len(archive_rows(lab.engines['vault-two'])) == 2
        passed.append('confirmed local purge removes only the selected local archive and preserves the other vault')
        return {'passed': passed, 'count': len(passed), 'versions': 2, 'vaults': 2,
            'source_history_collected': len(digests), 'artifacts': str(root)}
    finally:
        lab.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--artifacts', type=Path,
        help='Keep generated configurations, keys, and files under this directory')
    args = parser.parse_args()
    if args.artifacts:
        args.artifacts.mkdir(parents=True, exist_ok=True)
        root = Path(tempfile.mkdtemp(prefix='run-', dir=args.artifacts))
        print(json.dumps(verify_vault_lifecycle(root), indent=2))
    else:
        with tempfile.TemporaryDirectory(prefix='syncslop-vault-proof-') as root:
            print(json.dumps(verify_vault_lifecycle(Path(root)), indent=2))


if __name__ == '__main__':
    main()
