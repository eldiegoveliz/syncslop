"""When a pairing reply is offered again, and when it is dropped."""
import json
from pathlib import Path
import tempfile
import time
import types
import unittest
from unittest import mock

import peer_app
import peer_setup


class Now:
    """Runs submitted work at once."""
    def submit(self, work, *args):
        result = work(*args)
        return types.SimpleNamespace(done=lambda: True, cancelled=lambda: False, exception=lambda: None, result=lambda: result)


class PairingReplyTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.private = Path(folder.name)
        self.private.chmod(0o700)
        self.clock = time.time()
        timer = mock.patch.object(peer_app.time, 'time', lambda: self.clock)
        timer.start(); self.addCleanup(timer.stop)
        self.app = self.open()

    def open(self):
        app = object.__new__(peer_app.PeerApplication)
        app.private, app.executor, app.offering, app.last_sync = self.private, Now(), None, {'peer': self.clock}
        app.engine = types.SimpleNamespace(store=types.SimpleNamespace(peers={'peer': {}, 'other': {}}),
                                           confirmed=lambda peer: False, _retry={'peer': {'failures': 8}})
        app.replies = app._saved_replies()
        return app

    def value(self, ticket='a' * 32, peer='peer', seconds=600):
        return {'peer_id': peer, 'ticket': ticket, 'expires': self.clock + seconds, 'endpoint': {'url': 'http://127.0.0.1:9'},
                'key': '0' * 64, 'reply': 'syncslop1:fixture'}

    def files(self):
        return sorted(path.name for path in (self.private / 'pairing').glob('undelivered-*'))

    def offers(self, seconds, answer='unreachable'):
        """The moments a reply is offered, with the app's own loop simulated every quarter second."""
        start, times = self.clock, []
        with mock.patch.object(peer_setup, 'deliver_reply', lambda value: times.append(round(self.clock - start)) or answer):
            while self.clock < start + seconds:
                self.app._offer_replies()
                self.clock += .25
        return times

    def test_waits_grow_to_thirty_seconds_and_end_with_the_invitation(self):
        self.app.keep_reply(self.value())
        times = self.offers(700)
        gaps = [after - before for before, after in zip(times, times[1:])]
        self.assertEqual(2, times[0])
        self.assertTrue(all(gap <= 31 for gap in gaps), gaps)
        self.assertLess(len(times), 30)
        self.assertLess(times[-1], 600)
        self.assertEqual(({}, []), (self.app.replies, self.files()))

    def test_delivery_ends_it_and_sync_does_not_wait(self):
        self.app.keep_reply(self.value())
        self.assertEqual(1, len(self.offers(60, 'delivered')))
        self.assertEqual(({}, []), (self.app.replies, self.files()))
        self.assertNotIn('peer', self.app.engine._retry)
        self.assertNotIn('peer', self.app.last_sync)

    def test_a_refusal_is_final(self):
        self.app.keep_reply(self.value())
        self.assertEqual(1, len(self.offers(60, 'refused')))
        self.assertEqual([], self.files())
        self.assertIn('peer', self.app.engine._retry)

    def test_manual_pairing_or_removal_ends_it(self):
        self.app.keep_reply(self.value())
        self.app.engine.confirmed = lambda peer: True
        self.assertEqual([], self.offers(10))
        self.app.engine.confirmed = lambda peer: False
        self.app.keep_reply(self.value())
        del self.app.engine.store.peers['peer']
        self.assertEqual([], self.offers(10))
        self.assertEqual([], self.files())

    def test_restart_keeps_open_replies_and_removes_expired_and_damaged_ones(self):
        self.app.keep_reply(self.value())
        self.app.keep_reply(self.value('b' * 32, 'other', seconds=5))
        (self.private / 'pairing/undelivered-damaged.json').write_text('{')
        self.clock += 10
        self.app = self.open()
        self.assertEqual(['a' * 32], list(self.app.replies))
        self.assertEqual(['undelivered-' + 'a' * 32 + '.json'], self.files())
        self.assertEqual(1, len(self.offers(5, 'delivered')))

    def test_a_newer_invitation_replaces_the_older_reply(self):
        self.app.keep_reply(self.value())
        self.app.keep_reply(self.value('b' * 32, 'other'))
        self.app.forget_replies('peer')
        self.assertEqual(['b' * 32], list(self.app.replies))

    def test_only_an_unreachable_device_is_tried_again(self):
        import peer_transport
        for outcome, expected in ((True, 'delivered'), (False, 'refused'), (ConnectionRefusedError(), 'unreachable'),
                                  (TimeoutError(), 'unreachable'), (ValueError(), 'refused')):
            with mock.patch.object(peer_transport, 'deliver_pairing', **(
                    {'side_effect': outcome} if isinstance(outcome, Exception) else {'return_value': outcome})):
                self.assertEqual(expected, peer_setup.deliver_reply(self.value()))


if __name__ == '__main__':
    unittest.main()
