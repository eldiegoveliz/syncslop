"""Installed-app proofs that a missing listener address is a recoverable state."""
import json
import os
import socket
import unittest

from tests.test_peer_app import AppFixture, eventually


class ListenerRecoveryTests(AppFixture):
    def reserve(self, device):
        """Stop the app and hold its saved port, as another program would."""
        port=json.loads(device.config.read_text())['peer_port']
        device.cli('stop')
        blocker=socket.socket(); self.addCleanup(blocker.close)
        if os.name!='nt':
            blocker.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
        blocker.bind(('127.0.0.1',port)); blocker.listen()
        return blocker

    def test_busy_address_keeps_folders_and_controls_and_recovers(self):
        left,right=self.device('bind-left'),self.device('bind-right')
        self.pair(left,right)
        blocker=self.reserve(left)
        left.cli('start'); left.refresh_runtime(); left.sign_in()
        status=left.status()
        self.assertTrue(status['running']); self.assertIsNone(status['peer_url'])
        self.assertIn('cannot reach this one yet',status['runtime_error'])
        # Outgoing exchanges carry both directions without a listener.
        (left.files/'from-left.txt').write_bytes(b'local work continues')
        self.wait_bytes(right,'from-left.txt',b'local work continues')
        (right.files/'from-right.txt').write_bytes(b'still arrives')
        self.wait_bytes(left,'from-right.txt',b'still arrives')
        # An unrelated folder change is saved, not rolled back.
        folder=left.base/'added'; folder.mkdir()
        folders=json.loads(left.config.read_text())['collections']+[{'id':'added','root':str(folder),'excludes':[]}]
        left.action('settings.save',{'collections':folders})
        self.assertIn('added',[item['id'] for item in json.loads(left.config.read_text())['collections']])
        blocker.close()
        recovered=eventually(lambda:left.status()['peer_url'] and left.status(),timeout=40,description='listener recovery')
        self.assertFalse(recovered['runtime_error'])
        self.assertEqual(json.loads((left.state/'runtime.json').read_text())['peer_url'],recovered['peer_url'])

    def test_address_missing_from_this_device_does_not_stop_the_app(self):
        with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as route:
            route.connect(('192.0.2.1',9)); address=route.getsockname()[0]
        device=self.device('address-gone',allow_loopback_pairing=False)
        device.action('network.apply',{'choice':'existing','local_network':True,'device_address':address})
        device.cli('stop')
        config=json.loads(device.config.read_text()); config['peer_host']='10.255.254.253'
        device.config.write_text(json.dumps(config))
        device.cli('start'); device.refresh_runtime(); device.sign_in()
        status=device.status()
        self.assertTrue(status['running']); self.assertIsNone(status['peer_url'])
        self.assertTrue(status['runtime_error'])
        # Choosing the address this device has now repairs it from the app.
        device.action('network.apply',{'choice':'existing','local_network':True,'device_address':address})
        self.assertIn(address,device.status()['peer_url'])
        self.assertFalse(device.status()['runtime_error'])


if __name__=='__main__': unittest.main()
