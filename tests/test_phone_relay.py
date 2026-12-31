import json
import os
from pathlib import Path
import shlex
import shutil
import tempfile
import time
import unittest
from unittest.mock import patch


from automation import Coordinator, LocalTransport
from tests.released_worker import bridge_client, device_agent

from queue_worker import Queue, digest
from scheduler import Scheduler


class QueueClient(bridge_client.Client):
    """Use the production client commands against an isolated queue."""

    def __init__(self, queue, device, temporary):
        self.queue = queue
        self.device = device
        self.temporary_root = temporary
        self.phone_relay = None
        self.uploads = 0

    def sftp(self, commands, *, timeout=60):
        def local(path):
            return self.queue.root / path.removeprefix('/queue/') if path.startswith('/queue/') else Path(path)

        for command in commands:
            verb, *args = shlex.split(command)
            if verb in ('get', 'put'):
                if verb == 'put' and args[-1].endswith('.relay.part'):
                    self.uploads += 1
                shutil.copyfile(local(args[-2]), local(args[-1]))
            elif verb == 'rename':
                if len(args) != 2:
                    raise AssertionError(command)
                os.replace(local(args[-2]), local(args[-1]))
            elif verb == '-rm':
                local(args[-1]).unlink(missing_ok=True)
            else:
                raise AssertionError(command)


class ConnectedTransport(LocalTransport):
    agents = ()

    def manifests(self, destination, **selection):
        self.queue.process()
        for agent in self.agents:
            agent.process_once()
        self.queue.process()
        return super().manifests(destination, **selection)


class PhoneRelayTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.queue = Queue(self.base / 'queue', shared_gid=os.getgid())
        self.transport = ConnectedTransport(self.queue)
        self.agents = {}
        for device, peer in (('phone', 'laptop'), ('laptop', 'phone')):
            home = self.base / device
            for name in ('documents', 'spool'):
                (home / name).mkdir(parents=True)
            client = QueueClient(self.queue, device, home / 'spool')
            config = {'device': device, 'peer': peer, 'collections': {'documents': {
                'mode': 'direct', 'root': home / 'documents', 'quarantine': None, 'exclude': [],
            }}}
            agent = device_agent.MultiAgent(config, home / 'work', client, allow_apply=True)
            self.addCleanup(agent.close)
            self.agents[device] = agent
        self.transport.agents = tuple(self.agents.values())
        self.work = self.base / 'coordinator'
        self.coordinator = Coordinator(self.transport, self.work, 'documents', timeout=6)
        self.coordinator.baseline()
        self.scheduler = Scheduler(self.transport, self.work, ['documents'], timeout=6)
        self.addCleanup(self.scheduler.close)

    def status(self):
        return json.loads((self.queue.phone_relay.root / 'status.json').read_bytes())

    def poll_phone(self):
        self.queue.process()
        phone = self.agents['phone']
        phone.process_once()
        phone.next_relay_offer = 0
        phone.publish_changes()
        self.queue.process()

    def test_phone_stages_while_laptop_is_off_and_catches_up_when_online(self):
        phone = self.agents['phone']
        phone_root = phone.handlers['documents'].root
        laptop = self.agents['laptop']
        laptop_root = laptop.handlers['documents'].root
        self.transport.agents = (phone,)
        (phone_root / 'top.txt').write_bytes(b'latest')
        (phone_root / 'second.txt').write_bytes(b'second')
        with patch('queue_worker.CAPACITY', 6):
            with patch.object(device_agent, 'file_digest', side_effect=AssertionError('phone hashed file while staging')):
                self.poll_phone()
                self.assertEqual(self.status()['state'], 'ready')
                self.poll_phone()
                self.poll_phone()
                self.assertEqual(self.status()['state'], 'waiting_space')
                self.assertEqual(self.status()['saved_bytes'], 6)
                self.assertEqual(self.status()['waiting'], 1)
                self.assertEqual(phone.client.uploads, 1)
                self.assertEqual(list(laptop_root.iterdir()), [])
            self.transport.agents = (phone, laptop)
            self.assertEqual(self.scheduler.receive_events(), {'documents'})
            paths = self.scheduler.next_paths('documents')
            self.assertEqual(len(paths), 1)
            file_digest = device_agent.file_digest

            def reject_phone_reread(path, before):
                self.assertFalse(Path(path).is_relative_to(phone_root), 'Active mode rehashed the staged source')
                return file_digest(path, before)

            with patch.object(device_agent, 'file_digest', side_effect=reject_phone_reread):
                report = self.scheduler.cycle('documents', paths)
            self.assertEqual(report['status'], 'converged')
            self.scheduler.complete_paths('documents', paths)
            self.assertEqual(phone.client.uploads, 1)
            self.assertEqual(digest(laptop_root / paths[0]), digest(phone_root / paths[0]))
            self.assertEqual(self.status()['state'], 'ready')
            self.poll_phone()
            self.poll_phone()
            self.assertEqual(phone.client.uploads, 2)
            self.assertEqual(self.status()['saved_bytes'], 6)

    def test_pause_blocks_grants_and_preexisting_uploads(self):
        token = 'b' * 32
        phone = self.agents['phone'].client
        offer = {'files': [[token, 'documents', 'report.txt', 6]], 'pending': 1, 'bytes': 6, 'oversized': 0}
        phone.offer_phone_relay(offer)
        self.queue.process()
        phone.fetch_index('agent-phone')
        self.assertIn(token, phone.phone_relay['grants'])
        document = self.base / 'report.txt'
        document.write_bytes(b'report')
        self.queue.phone_relay.set_paused(['documents'])
        phone.upload_phone_relay(token, document)
        phone.commit_phone_relay(token)
        self.queue.process()
        phone.fetch_index('agent-phone')
        self.assertEqual((phone.phone_relay['grants'], phone.phone_relay['receipts']), ({}, {}))
        self.assertEqual(self.status()['state'], 'paused')
        self.queue.phone_relay.set_paused([])
        self.queue.process()
        phone.fetch_index('agent-phone')
        self.assertIn(token, phone.phone_relay['grants'])

    def test_expired_partial_is_reclaimed_and_bad_upload_gets_no_receipt(self):
        token = 'a' * 32
        offer = {'files': [[token, 'documents', 'bad.txt', 3]], 'pending': 1, 'bytes': 3, 'oversized': 0}
        phone = self.agents['phone'].client
        phone.offer_phone_relay(offer)
        self.queue.process()
        bad = self.base / 'bad.txt'
        bad.write_bytes(b'x')
        phone.upload_phone_relay(token, bad)
        phone.commit_phone_relay(token)
        self.queue.process()
        phone.fetch_index('agent-phone')
        self.assertNotIn(token, phone.phone_relay['receipts'])
        partial = self.queue.incoming / (token + '.relay.part')
        partial.write_bytes(b'x')
        with patch('queue_worker.time.time', return_value=time.time()+1800):
            self.queue.process()
        self.assertFalse(partial.exists())
        self.assertEqual(self.status()['saved_bytes'], 0)
