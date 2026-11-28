"""Rerunnable clipboard transport and desktop behavior checks, no real clipboard read."""
import http.client
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import patch
from clipboard_relay import ClipboardRelay
from reporter import ClipboardClient, DesktopClipboard
from monitor import Monitor, handler_for


class ClipboardTest(unittest.TestCase):
    def setUp(self):
        self.now = 1000
        self.relay = ClipboardRelay(lambda: self.now)

    def exchange(self, device, text=None, enabled=True, after='', identity='a'*32):
        r = {'enabled': enabled, 'after': after}
        if text is not None:
            r['publish'] = {'id': identity, 'text': text}
        return self.relay.exchange(device, r)

    def test_opt_in_expiry_disable_and_no_echo(self):
        self.assertFalse(self.exchange('laptop', 'before consent')['accepted'])
        self.exchange('phone')
        self.assertTrue(self.exchange('laptop', 'hello\n世界')['accepted'])
        self.assertIsNone(self.exchange('laptop')['item'])
        item = self.exchange('phone')['item']
        self.assertEqual(item['text'], 'hello\n世界')
        self.assertIsNone(self.exchange('phone', after=item['id'])['item'])
        self.exchange('phone', enabled=False)
        self.assertIsNone(self.relay.item)
        self.exchange('phone')
        self.exchange('laptop', 'expires', identity='c'*32)
        self.now += 121
        self.exchange('phone')
        self.assertIsNone(self.exchange('laptop')['item'])
        self.assertIsNone(self.relay.item)

    def test_retry_does_not_extend_expiry_or_allow_identity_collision(self):
        self.exchange('phone')
        self.exchange('laptop', 'same')
        deadline = self.relay.item['deadline']
        self.now += 2
        self.exchange('laptop', 'same')
        self.assertEqual(self.relay.item['deadline'], deadline)
        with self.assertRaises(ValueError):
            self.exchange('phone', 'other')
        self.assertEqual(self.relay.item['text'], 'same')

    def test_lost_response_retry_does_not_replace_newer_peer_clipboard(self):
        self.exchange('phone')
        self.exchange('laptop', 'first')
        self.exchange('phone', 'newer', identity='b'*32)
        retry = self.exchange('laptop', 'first')
        self.assertTrue(retry['accepted'])
        self.assertEqual(retry['item']['text'], 'newer')
        self.assertEqual(self.relay.sent, {'phone': 1, 'laptop': 1})

    def test_latest_wins_and_disconnected_peer_cannot_receive(self):
        self.exchange('phone')
        self.exchange('laptop', 'first')
        self.exchange('laptop', 'second', identity='b'*32)
        self.assertEqual(self.exchange('phone')['item']['text'], 'second')
        self.now += 31
        self.assertFalse(self.exchange('phone')['peer_enabled'])
        self.assertIsNone(self.exchange('phone')['item'])

    def test_invalid_payloads_and_utf8_bound(self):
        for text in ('x'*8193, '世'*2731, '\0', ''):
            with self.subTest(text_length=len(text)), self.assertRaises(ValueError):
                self.exchange('phone', text)
        for request in ({}, {'enabled': 1, 'after': ''}, {'enabled': True, 'after': [], 'publish': {}},
                        {'enabled': True, 'after': '', 'command': 'anything'}):
            with self.assertRaises(ValueError):
                self.relay.exchange('phone', request)
        with self.assertRaises(ValueError):
            self.exchange('stranger')

    def test_desktop_roundtrip_no_startup_leak_no_echo(self):
        class Desktop:
            text = 'preexisting secret'
            writes = 0
            def read(self): return self.text
            def write(self, value): self.text = value; self.writes += 1
        desktop = Desktop()
        client = ClipboardClient({}, desktop, lambda r: self.relay.exchange('laptop', r), lambda: self.now)
        client.tick()
        self.exchange('phone')
        client.tick()
        self.assertIsNone(self.relay.item)
        desktop.text = 'copied now'
        client.tick()
        self.assertEqual(self.exchange('phone')['item']['text'], 'copied now')
        self.exchange('phone', 'from Android', identity='b'*32)
        client.tick()
        self.assertEqual(desktop.text, 'from Android')
        client.tick()
        self.assertEqual(desktop.writes, 1)
        self.assertEqual(self.relay.item['source'], 'phone')
        client.tick(False)
        self.assertIsNone(self.relay.item)

    def test_copy_during_network_roundtrip_is_not_overwritten(self):
        class Desktop:
            text = 'before'
            def read(self): return self.text
            def write(self, value): self.text = value
        desktop = Desktop()
        client = ClipboardClient({}, desktop, lambda r: self.relay.exchange('laptop', r))
        self.exchange('phone'); client.tick()
        self.exchange('phone', 'remote')
        def delayed(request):
            result = self.relay.exchange('laptop', request)
            desktop.text = 'new local copy'
            return result
        client.exchange = delayed
        client.tick()
        self.assertEqual(desktop.text, 'new local copy')
        client.exchange = lambda r: self.relay.exchange('laptop', r)
        client.tick()
        self.assertEqual(self.relay.item['text'], 'new local copy')

    def test_native_adapter_real_process_preserves_text_and_bounds_reads(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / 'clipboard'
            state.write_text('Unicode 世界\nwith newline\n')
            for name, body in [('wl-paste', 'cat "$CLIP_TEST"'), ('wl-copy', 'cat > "$CLIP_TEST"')]:
                p=root/name; p.write_text('#!/bin/sh\n'+body+'\n');p.chmod(0o700)
            with patch.dict(os.environ, {'PATH': tmp+':'+os.environ['PATH'], 'WAYLAND_DISPLAY': 'test', 'CLIP_TEST': str(state)}):
                adapter=DesktopClipboard()
                self.assertEqual(adapter.read(),state.read_text())
                adapter.write('`literal` $text\n世界')
                self.assertEqual(state.read_text(),'`literal` $text\n世界')
                state.write_bytes(b'a'*20000)
                self.assertIsNone(adapter.read())


class ClipboardHTTPTest(unittest.TestCase):
    def test_authenticated_address_bound_exchange_and_no_public_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            monitor=Monitor(root/'queue', root/'work', addresses={'phone':'127.0.0.1','laptop':'127.0.0.2'})
            token=monitor.devices.redeem(monitor.devices.issue('phone')['code'],'127.0.0.1')['token']
            server=ThreadingHTTPServer(('127.0.0.1',0),handler_for(monitor,b'ok','clipboard.test'))
            thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
            def request(method, path, value, auth=None, source='127.0.0.1', origin=None):
                client=http.client.HTTPConnection('127.0.0.1',server.server_port,source_address=(source,0),timeout=3)
                headers={'Host':'clipboard.test','Content-Type':'application/json'}
                if auth: headers['Authorization']='Bearer '+auth
                if origin: headers['Origin']=origin
                client.request(method,path,json.dumps(value),headers)
                response=client.getresponse(); result=(response.status,response.read());client.close();return result
            try:
                poll={'enabled':True,'after':''}
                self.assertEqual(request('POST','/api/clipboard',poll)[0],400)
                self.assertEqual(request('POST','/api/clipboard',poll,token,source='127.0.0.2')[0],400)
                self.assertEqual(request('POST','/api/clipboard',poll,token,origin='https://evil.test')[0],400)
                self.assertEqual(request('POST','/api/clipboard',poll,token)[0],200)
                monitor.clipboard.exchange('laptop',{'enabled':True,'after':'','publish':{'id':'a'*32,'text':'private marker'}})
                status,body=request('POST','/api/clipboard',poll,token)
                self.assertEqual(status,200);self.assertEqual(json.loads(body)['item']['text'],'private marker')
                self.assertNotIn(b'private marker',request('GET','/api/status',{})[1])
                self.assertEqual(request('GET','/api/clipboard',{},token)[0],404)
            finally:
                server.shutdown();server.server_close();thread.join()


if __name__=='__main__': unittest.main()
