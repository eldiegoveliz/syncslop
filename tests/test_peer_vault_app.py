"""Vault controls exercised through installed app processes and local HTTP."""
import json
from pathlib import Path
import unittest
from urllib.parse import urlencode

from tests.test_peer_app import AppFixture, eventually


class VaultAppTests(AppFixture):
    def archive_page(self, device, **query):
        status, value, _ = device.request('GET', '/api/archives?' + urlencode(query))
        self.assertEqual(status, 200, value)
        return value

    def test_installed_archive_settings_transfer_remote_restore_and_local_purge(self):
        source, vault = self.device('vault-source'), self.device('vault-destination')
        self.pair(source, vault)
        source_id, vault_id = source.status()['device_id'], vault.status()['device_id']
        vault.action('settings.save', {'vault_sources': [source_id]})
        rules = source.status()['collections']
        rules[0]['archive_targets'] = [vault_id]
        source.action('settings.save', {'collections': rules})
        self.assertEqual(source.status()['collections'][0]['archive_targets'], [vault_id])
        self.assertEqual(vault.status()['vault_sources'], [source_id])

        content = b'archive app bytes survive deletion of the original'
        (source.files / 'archived.txt').write_bytes(content)
        eventually(lambda: source.status().get('archive_archived_count') == 1,
                   description='installed app receives durable vault confirmation')
        records = self.archive_page(vault)['records']
        self.assertEqual(len(records), 1)
        record = records[0]
        self.assertEqual(record['source'], source_id)
        self.assertEqual(record['path'], 'archived.txt')
        self.assertEqual(self.archive_page(source, peer=vault_id)['records'][0]['id'], record['id'])
        status, outbox, _ = source.request('GET', '/api/archive-outbox')
        self.assertEqual(status, 200)
        self.assertTrue(outbox['records'][0]['complete'])

        self.wait_bytes(vault, 'archived.txt', content)
        (source.files / 'archived.txt').unlink()
        batch = eventually(lambda: next(iter(vault.status().get('held_deletions', [])), None),
                           description='ordinary sync deletion guard remains active')
        vault.action('deletions.approve', {'id': batch['id']})
        eventually(lambda: not (vault.files / 'archived.txt').exists(),
                   description='normal sync deletion does not remove archive')
        source.restart()
        vault.restart()
        self.assertEqual(self.archive_page(vault)['total'], 1)
        target = source.base / 'recovered.txt'
        source.action('archive.restore', {'id': record['id'], 'peer': vault_id, 'target': str(target)})
        self.assertEqual(target.read_bytes(), content)
        self.assertFalse((source.files / 'archived.txt').exists())
        source.action('archive.restore', {'id': record['id'], 'peer': vault_id, 'target': str(target)}, failed=True)
        self.assertEqual(target.read_bytes(), content)

        # Editing ordinary folder rules cannot silently erase archive targets.
        rules = source.status()['collections']
        del rules[0]['archive_targets']
        rules[0]['excludes'] = ['*.tmp']
        source.action('settings.save', {'collections': rules})
        self.assertEqual(source.status()['collections'][0]['archive_targets'], [vault_id])
        vault.action('settings.save', {'vault_sources': []})
        self.assertEqual(self.archive_page(vault)['total'], 1)
        self.assertEqual(self.archive_page(source, peer=vault_id)['total'], 1)
        vault.action('archive.purge', {'record_ids': [record['id']]}, failed=True)
        self.assertEqual(self.archive_page(vault)['total'], 1)
        vault.action('archive.purge', {'record_ids': [record['id']], 'confirm': 'PURGE'})
        self.assertEqual(self.archive_page(vault)['total'], 0)
        vault.restart()
        self.assertEqual(self.archive_page(vault)['total'], 0)

    def test_archive_controls_validate_auth_paging_and_paired_devices(self):
        device = self.device('vault-validation')
        for path in ('/api/archives', '/api/archive-outbox'):
            self.assertEqual(device.request('GET', path, cookie=False)[0], 401)
            for query in ('?limit=0', '?limit=101', '?offset=-1', '?limit=x', '?limit=1&limit=2'):
                self.assertEqual(device.request('GET', path + query)[0], 400)
        original = json.loads(device.config.read_text())
        for args in ({'vault_sources': ['unpaired']}, {'vault_sources': 'unpaired'},
                     {'collections': [{**original['collections'][0], 'archive_targets': ['unpaired']}]},
                     {'collections': [{**original['collections'][0], 'archive_targets': 'unpaired'}]}):
            device.action('settings.save', args, failed=True)
            self.assertEqual(json.loads(device.config.read_text()), original)
        self.assertEqual(self.archive_page(device)['total'], 0)

    def test_dedicated_vault_pairs_without_shared_folder_and_can_disable_receiving(self):
        source = self.device('dedicated-source')
        vault = self.device('dedicated-vault', collections=[])
        self.pair(source, vault)
        source_id, vault_id = source.status()['device_id'], vault.status()['device_id']
        vault.action('settings.save', {'vault_sources': [source_id]})
        rules = source.status()['collections']
        rules[0]['archive_targets'] = [vault_id]
        source.action('settings.save', {'collections': rules})
        content = b'archive-only destination with no matching collection'
        (source.files / 'dedicated.txt').write_bytes(content)
        eventually(lambda: source.status().get('archive_archived_count') == 1,
                   description='archive-only pairing delivery')
        eventually(lambda: source.status()['peers'][vault_id]['pending'] == 0,
                   description='dedicated vault has no ordinary folder transfers pending')
        self.assertFalse((vault.files / 'dedicated.txt').exists())
        self.assertEqual(self.archive_page(vault)['total'], 1)
        vault.action('settings.save', {'vault_sources': []})
        vault.restart()
        self.assertTrue(vault.status()['engine_ready'])
        self.assertEqual(vault.status()['collections'], [])
        records = self.archive_page(source, peer=vault_id)['records']
        target = source.base / 'dedicated-recovered.txt'
        source.action('archive.restore', {'id': records[0]['id'], 'peer': vault_id, 'target': str(target)})
        self.assertEqual(target.read_bytes(), content)


if __name__ == '__main__':
    unittest.main()
