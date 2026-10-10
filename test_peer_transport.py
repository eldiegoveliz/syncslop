import hashlib
import http.client
import ipaddress
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from peer_store import CHUNK_BYTES, PeerError, canonical
from peer_transport import PeerClient, request_signature
from tools.verify_peer_lifecycle import laboratory


class PeerTransportTests(unittest.TestCase):
    def test_private_identity_is_stable_and_second_owner_is_rejected(self):
        with laboratory() as lab:
            engine=lab.engines['a']
            identity=engine.device_id
            with self.assertRaises((PeerError,OSError,RuntimeError)):
                from peer_engine import PeerEngine
                PeerEngine(lab.configs['a'])
            self.assertEqual(lab.restart('a').device_id,identity)

    def test_replay_rejected_across_server_restart(self):
        with laboratory() as lab:
            server=lab.start('b')
            path='/v1/changes'; timestamp=int(time.time()); nonce='a'*32
            signature=request_signature(lab.key,'GET',path,'a',timestamp,nonce,b'')
            headers={'X-Syncslop-Device':'a','X-Syncslop-Time':str(timestamp),'X-Syncslop-Nonce':nonce,
                     'X-Syncslop-Signature':signature,'Content-Length':'0'}
            def send(server):
                port=int(server.url.rsplit(':',1)[1]); connection=http.client.HTTPConnection('127.0.0.1',port)
                try:
                    connection.request('GET',path,headers=headers); response=connection.getresponse(); response.read()
                    return response.status
                finally: connection.close()
            self.assertEqual(send(server),200)
            self.assertEqual(send(server),400)
            lab.restart('b'); server=lab.start('b')
            self.assertEqual(send(server),400)

    def test_wrong_pair_key_never_releases_outgoing_work(self):
        with laboratory() as lab:
            lab.write('a','queued',b'pending'); lab.scan('a'); lab.start('b')
            lab.engines['a'].store.peers['b']['key']=b'wrong generated key'*2
            self.assertTrue(lab.engines['a'].sync_once('b')['waiting'])
            self.assertGreater(lab.engines['a'].status()['peers']['b']['pending'],0)
            self.assertFalse(lab.file('b','queued').exists())

    def test_plaintext_arbitrary_lan_is_rejected(self):
        with laboratory() as lab:
            peer=lab.engines['a'].store.peers['b']
            peer['url']='http://'+str(ipaddress.ip_network('192.0.2.0/24').network_address+3)+':8452'
            with self.assertRaises(PeerError): PeerClient(lab.engines['a'],'b')
            peer['transport']='vpn'
            with self.assertRaises(PeerError): PeerClient(lab.engines['a'],'b')
            peer['url']='http://'+str(ipaddress.ip_network('100.64.0.0/10').network_address+10)+':8452'
            self.assertIsInstance(PeerClient(lab.engines['a'],'b'),PeerClient)
            with self.assertRaises(PeerError): lab.engines['a'].serve('0.0.0.0')

    def test_request_and_response_signatures_protect_acknowledgment(self):
        with laboratory() as lab:
            lab.start('b'); client=PeerClient(lab.engines['a'],'b')
            with patch('peer_transport.response_signature',return_value='b'*64):
                # Client and server use the patched signature, so patch the
                # actual response header to model a forged wire acknowledgment.
                from http.client import HTTPResponse
                original=HTTPResponse.getheader
                def altered(response,name,default=None):
                    return 'c'*64 if name=='X-Syncslop-Response' else original(response,name,default)
                with patch.object(HTTPResponse,'getheader',altered):
                    with self.assertRaises(PeerError): client.request('GET','/v1/changes')

    def test_missing_or_corrupt_receiver_object_cannot_be_acknowledged(self):
        with laboratory() as lab:
            lab.write('a','offered',b'object'); lab.scan('a')
            a,b=lab.engines['a'],lab.engines['b']; version=a.store.heads('shared','offered')[0]
            b.offer('a',[version])
            with self.assertRaises(PeerError): b.accept('a',[version['id']])
            destination=b.store.object_path(version['digest']); destination.parent.mkdir(parents=True,exist_ok=True)
            destination.write_bytes(b'broken')
            with self.assertRaises(PeerError): b.accept('a',[version['id']])
            self.assertFalse(b.store.db.execute('SELECT 1 FROM receipts').fetchone())

    def test_receiver_disk_failure_never_releases_source_copy(self):
        with laboratory() as lab:
            lab.write('a','file',b'durable source'); lab.scan('a'); lab.start('b')
            a,b=lab.engines['a'],lab.engines['b']
            with patch.object(b.store,'require_space',side_effect=OSError('generated no space')):
                result=a.sync_once('b')
            self.assertTrue(result['waiting'])
            version=a.store.heads('shared','file')[0]
            self.assertTrue(a.store.object_valid(version['digest'],version['size']))
            self.assertFalse(b.store.db.execute('SELECT 1 FROM receipts').fetchone())

    def test_duplicate_offer_upload_commit_and_receipts_are_idempotent(self):
        with laboratory() as lab:
            lab.write('a','duplicate',b'exact'); lab.scan('a'); lab.start('b')
            a,b=lab.engines['a'],lab.engines['b']; client=PeerClient(a,'b')
            version=a.store.heads('shared','duplicate')[0]
            for i in range(2):
                client.request('POST','/v1/offer',canonical({'versions':[version]}))
                endpoint=f"/v1/object/{version['digest']}?size={version['size']}&offset=0"
                client.request('PUT',endpoint,b'exact')
                result=client.request('POST','/v1/commit',canonical({'ids':[version['id']]}))
                self.assertEqual(result['received'],[version['id']])
            self.assertEqual(b.store.db.execute('SELECT count(*) FROM versions').fetchone()[0],1)
            self.assertEqual(lab.file('b','duplicate').read_bytes(),b'exact')

    def test_transfer_checkpoints_and_memory_are_bounded_by_chunk_size(self):
        with laboratory() as lab:
            payload=os.urandom(CHUNK_BYTES*2+123)
            lab.write('a','large',payload); lab.scan('a'); lab.start('b')
            original=PeerClient.request; observed=[]
            def measured(client,method,path,body=b'',**kwargs):
                observed.append(len(body))
                return original(client,method,path,body,**kwargs)
            with patch.object(PeerClient,'request',measured): lab.sync('a','b')
            self.assertLessEqual(max(observed),CHUNK_BYTES)
            self.assertEqual(lab.file('b','large').read_bytes(),payload)

    def test_unknown_path_command_and_unoffered_object_are_rejected(self):
        with laboratory() as lab:
            lab.start('b'); client=PeerClient(lab.engines['a'],'b')
            for method,path,body in [('GET','/bin/sh',b''),('GET','/v1/object/'+'1'*64+'?size=1&offset=0',b''),
                                     ('PUT','/v1/object/'+'1'*64+'?size=1&offset=0',b'x')]:
                with self.subTest(path=path):
                    with self.assertRaises(PeerError): client.request(method,path,body)

    def test_local_apply_failure_still_returns_durable_receipt_separately(self):
        with laboratory() as lab:
            lab.write('a','file',b'bytes'); lab.scan('a'); lab.start('b')
            a,b=lab.engines['a'],lab.engines['b']
            with patch.object(b,'_apply',side_effect=OSError('generated target failure')):
                result=a.sync_once('b')
            self.assertFalse(result['waiting'])
            self.assertFalse(lab.file('b','file').exists())
            self.assertEqual(a.status()['peers']['b']['received'],1)
            self.assertEqual(a.status()['peers']['b']['applied'],0)
            self.assertEqual(b.status()['pending_apply'],1)
            b.apply_pending()
            self.assertEqual(lab.file('b','file').read_bytes(),b'bytes')

    @unittest.skipUnless(shutil_available := __import__('shutil').which('openssl'), 'openssl provides generated TLS fixture')
    def test_https_with_pinned_self_signed_certificate_transfers_real_bytes(self):
        with laboratory() as lab:
            private=lab.root/'b'/'private'; cert=private/'fixture-cert.pem'; key=private/'fixture-tls.key'
            subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','1','-subj','/CN=localhost',
                            '-keyout',str(key),'-out',str(cert)],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            import ssl
            pin=hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert.read_text())).hexdigest()
            lab.engines['b'].config['server_tls']={'cert_file':str(cert),'key_file':str(key)}
            server=lab.start('b'); a=lab.engines['a']; a.store.peers['b']['tls_fingerprint']=pin
            lab.write('a','tls.txt',b'actual TLS bytes'); lab.scan('a'); lab.sync('a','b')
            self.assertEqual(lab.file('b','tls.txt').read_bytes(),b'actual TLS bytes')
            a.store.peers['b']['tls_fingerprint']='0'*64
            self.assertTrue(a.sync_once('b')['waiting'])


if __name__=='__main__': unittest.main()
