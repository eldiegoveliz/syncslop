"""Installed app coverage for selecting direct vault sending."""
import json
import unittest

from tests.test_peer_app import AppFixture, eventually


class DirectVaultAppTests(AppFixture):
    def test_direct_mode_settings_receipt_restart_and_restore(self):
        source, vault = self.device('direct-source'), self.device('direct-vault')
        self.pair(source, vault)
        source_id, vault_id = source.status()['device_id'], vault.status()['device_id']
        vault.action('settings.save', {'vault_sources': [source_id]})
        rules = source.status()['collections']
        rules[0].update(mode='vault', sender_bridge=False, archive_targets=[vault_id])
        source.action('settings.save', {'collections': rules})
        content = b'direct original photo bytes\n' * 100000
        original = source.files / 'photo.jpg'
        original.write_bytes(content)
        eventually(lambda: source.status().get('archive_archived_count') == 1,
                   description='direct original receives a vault receipt')
        self.assertFalse((vault.files / 'photo.jpg').exists())
        for name in ('objects', 'staging'):
            self.assertFalse(any(p.is_file() for p in (source.base / 'data/bridge' / name).rglob('*')))
        original.unlink()
        source.restart()
        vault.restart()
        self.assertEqual(source.status()['collections'][0]['mode'], 'vault')
        self.assertFalse(source.status()['collections'][0]['sender_bridge'])
        status, page, _ = vault.request('GET', '/api/archives')
        self.assertEqual(status, 200)
        self.assertEqual(page['total'], 1)
        target = source.base / 'restored.jpg'
        source.action('archive.restore', {'id': page['records'][0]['id'],
                                         'peer': vault_id, 'target': str(target)})
        self.assertEqual(target.read_bytes(), content)
        # Partial settings clients must preserve both explicit choices.
        rules = source.status()['collections']
        del rules[0]['mode']
        del rules[0]['sender_bridge']
        rules[0]['excludes'] = ['*.tmp']
        source.action('settings.save', {'collections': rules})
        saved = json.loads(source.config.read_text())['collections'][0]
        self.assertEqual(saved['mode'], 'vault')
        self.assertIs(saved['sender_bridge'], False)
        self.assertEqual(json.loads(source.config.read_text())['version'], 2)

    def test_rejects_direct_normal_sync_and_non_boolean_bridge(self):
        source = self.device('direct-validation')
        original = json.loads(source.config.read_text())
        for change in ({'mode': 'sync', 'sender_bridge': False},
                       {'mode': 'vault', 'sender_bridge': 'false'},
                       {'mode': 'unknown', 'sender_bridge': True}):
            rules = [{**original['collections'][0], **change}]
            source.action('settings.save', {'collections': rules}, failed=True)
            self.assertEqual(json.loads(source.config.read_text()), original)


if __name__ == '__main__':
    unittest.main()
