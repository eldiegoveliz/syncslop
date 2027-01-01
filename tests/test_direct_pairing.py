"""One-code pairing for servers, with installed apps on loopback."""
import http.client
import json
import time
from urllib.parse import urlsplit

from tests.test_peer_app import AppFixture, code_value, eventually, make_code


def post_pair(url, code):
    endpoint = urlsplit(url)
    connection = http.client.HTTPConnection(endpoint.hostname, endpoint.port, timeout=8)
    try:
        connection.request('POST', '/v1/pair', body=json.dumps({'code': code}).encode(),
                           headers={'Content-Type': 'application/json'})
        response = connection.getresponse()
        return response.status, response.read()
    finally:
        connection.close()


class DirectPairingTests(AppFixture):
    def test_one_code_pairs_both_sides_and_the_vault_stores_copies(self):
        vault, laptop = self.device('vault', collections=[]), self.device('laptop')
        code = vault.action('pairing.create', {'direct': True, 'vault': True})['code']
        self.assertIs(code_value(code)['vault'], True)
        result = laptop.action('pairing.import', {'code': code})
        self.assertIs(result['delivered'], True)
        eventually(lambda: vault.status()['peers'] and laptop.status()['peers'], description='pairing')
        source = laptop.status()['device_id']
        config = json.loads(vault.config.read_text())
        self.assertEqual([source], [peer['id'] for peer in config['peers']])
        self.assertEqual([source], config['vault_sources'])
        # Accepted is not connected: both sides prove it with a real exchange.
        for device in (vault, laptop):
            eventually(lambda: all(peer['confirmed'] for peer in device.status()['peers'].values()),
                       description='first authenticated exchange')
        self.assertEqual({'ticket': code_value(code)['ticket'], 'peer_id': source}, vault.status()['last_pairing'])
        # A lost answer is repeated without creating anything new.
        self.assertIs(laptop.action('pairing.import', {'code': code})['delivered'], True)
        self.assertEqual(config['peers'], json.loads(vault.config.read_text())['peers'])
        # The same invitation cannot admit a second device.
        phone = self.device('phone')
        self.assertIs(phone.action('pairing.import', {'code': code})['delivered'], False)
        self.assertEqual(1, len(json.loads(vault.config.read_text())['peers']))

    def test_one_code_vault_keeps_a_backup_the_source_lost(self):
        vault, laptop = self.device('vault', collections=[]), self.device('laptop')
        code = vault.action('pairing.create', {'direct': True, 'vault': True})['code']
        peer = laptop.action('pairing.import', {'code': code})['peer_id']
        rules = laptop.status()['collections']
        rules[0]['archive_targets'] = [peer]
        laptop.action('settings.save', {'collections': rules})
        content = b'only the vault still has this' * 5000
        original = self.place(laptop, 'photo.bin', content)
        eventually(lambda: laptop.status().get('archive_archived_count') == 1, description='vault receipt')
        original.unlink()
        vault.restart()
        status, page, _ = laptop.request('GET', '/api/archives?peer=' + peer)
        self.assertEqual((200, 1), (status, page['total']))
        target = laptop.base / 'restored.bin'
        laptop.action('archive.restore', {'id': page['records'][0]['id'], 'peer': peer, 'target': str(target)})
        self.assertEqual(content, target.read_bytes())

    def test_an_invitation_that_expired_half_way_can_be_repeated(self):
        left, right = self.device('left'), self.device('right')
        # The first device never confirms, so only one side remembers a key.
        right.action('pairing.import', {'code': left.action('pairing.create')['code']})
        self.assertIs(next(iter(right.status()['peers'].values()))['confirmed'], False)
        right.restart()
        again = left.action('pairing.create', {'direct': True})['code']
        self.assertIs(right.action('pairing.import', {'code': again})['delivered'], True)
        for device in (left, right):
            eventually(lambda: device.status()['peers'] and all(
                peer['confirmed'] for peer in device.status()['peers'].values()), description='recovered pairing')
        # Once connected, another invitation cannot silently replace the key.
        other = left.action('pairing.create', {'direct': True})['code']
        right.action('pairing.import', {'code': other}, failed=True)

    def test_network_replies_need_the_invitation_key_and_a_direct_invitation(self):
        left, right = self.device('left'), self.device('right')
        ordinary = left.action('pairing.create')['code']
        reply = right.action('pairing.import', {'code': ordinary})
        self.assertIs(reply['delivered'], False)
        url = code_value(ordinary)['url']
        self.assertNotEqual(200, post_pair(url, reply['reply'])[0])
        self.assertFalse(left.status()['peers'])
        direct = code_value(left.action('pairing.create', {'direct': True})['code'])
        forged = {'version': 1, 'kind': 'reply', 'ticket': direct['ticket'], 'expires': int(time.time()) + 300,
                  'invited_by': direct['device_id'], 'device_id': 'f' * 32, 'device_name': 'Forged',
                  'collections': [], 'url': 'http://127.0.0.1:9', 'proof': '0' * 64}
        self.assertNotEqual(200, post_pair(url, make_code(forged))[0])
        self.assertNotEqual(200, post_pair(url, 'x' * 20001)[0])
        self.assertFalse(left.status()['peers'])
        # The manual second step still works for the ordinary invitation.
        left.action('pairing.confirm', {'code': reply['reply']})
        eventually(lambda: left.status()['peers'], description='manual confirmation')
        self.assertEqual([], json.loads(left.config.read_text()).get('vault_sources', []))

    def test_unreachable_inviter_leaves_a_reply_to_carry(self):
        left, right = self.device('left'), self.device('right')
        code = left.action('pairing.create', {'direct': True})['code']
        left.cli('stop')
        result = right.action('pairing.import', {'code': code})
        self.assertIs(result['delivered'], False)
        left.cli('start'); left.refresh_runtime(); left.sign_in()
        left.action('pairing.confirm', {'code': result['reply']})
        eventually(lambda: left.status()['peers'], description='carried reply')

    def test_a_reply_is_delivered_when_the_inviter_comes_back(self):
        left, right = self.device('left'), self.device('right')
        code = left.action('pairing.create', {'direct': True})['code']
        left.cli('stop')
        result = right.action('pairing.import', {'code': code})
        self.assertEqual((False, True), (result['delivered'], result['retrying']))
        waiting = right.state / 'pairing' / ('undelivered-' + code_value(code)['ticket'] + '.json')
        self.assertEqual(0o600, waiting.stat().st_mode & 0o777)
        # The wait survives a restart of the device that joined.
        right.restart()
        self.assertTrue(waiting.exists())
        left.cli('start'); left.refresh_runtime(); left.sign_in()
        for device in (left, right):
            eventually(lambda: device.status()['peers'] and all(
                peer['confirmed'] for peer in device.status()['peers'].values()), timeout=60, description='late reply')
        self.assertEqual(1, len(json.loads(left.config.read_text())['peers']))
        eventually(lambda: not waiting.exists(), description='delivered reply removed')


del AppFixture
