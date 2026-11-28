"""Authenticated callers exchange one short-lived clipboard, never disk history."""
import re
import hashlib
import threading
import time

MAX_TEXT_BYTES = 8192
TTL = 120
LEASE = 30


class ClipboardRelay:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.lock = threading.Lock()
        self.item = None
        self.leases = {}
        self.sent = {'phone': 0, 'laptop': 0}
        self.delivered = {'phone': 0, 'laptop': 0}
        self.acknowledged = {}
        self.last_publish = {}

    def read(self):
        with self.lock:
            now = self.clock()
            if self.item and self.item['deadline'] <= now:
                self.item = None
            return {device: {'connected': self.leases.get(device, 0) > now,
                             'sent': self.sent[device], 'received': self.delivered[device]}
                    for device in ('phone', 'laptop')}

    def exchange(self, device, request):
        if device not in ('phone', 'laptop'):
            raise ValueError('Unsupported clipboard device')
        if (not isinstance(request, dict) or
                not {'enabled', 'after'} <= request.keys() or
                request.keys() - {'enabled', 'after', 'publish'} or
                type(request['enabled']) is not bool or
                not isinstance(request['after'], str) or len(request['after']) > 32):
            raise ValueError('Invalid clipboard request')
        publish = request.get('publish')
        if publish is not None:
            if (not request['enabled'] or not isinstance(publish, dict) or
                    set(publish) != {'id', 'text'} or
                    not isinstance(publish['id'], str) or
                    not re.fullmatch('[a-f0-9]{32}', publish['id']) or
                    not isinstance(publish['text'], str) or
                    not 0 < len(publish['text'].encode('utf-8')) <= MAX_TEXT_BYTES or
                    '\x00' in publish['text']):
                raise ValueError('Clipboard must be text of at most 8 KiB')
        with self.lock:
            now = self.clock()
            if self.item and self.item['deadline'] <= now:
                self.item = None
            if (self.item and self.item['source'] != device and
                    request['after'] == self.item['id'] and self.acknowledged.get(device) != request['after']):
                self.delivered[device] += 1
                self.acknowledged[device] = request['after']
            peer = 'phone' if device == 'laptop' else 'laptop'
            peer_enabled = self.leases.get(peer, 0) > now
            self.leases[device] = now + LEASE if request['enabled'] else 0
            if not request['enabled']:
                # Disabling either endpoint cancels pending delivery in both directions.
                self.item = None
            accepted = False
            if publish and peer_enabled:
                fingerprint = hashlib.sha256(publish['text'].encode('utf-8')).hexdigest()
                previous = self.last_publish.get(device)
                if previous and previous[0] == publish['id']:
                    if previous[1] != fingerprint:
                        raise ValueError('Clipboard identity mismatch')
                    # A lost response must not replay old text over a newer peer copy.
                    accepted = True
                elif self.item and publish['id'] == self.item['id']:
                    if self.item['source'] != device or self.item['text'] != publish['text']:
                        raise ValueError('Clipboard identity mismatch')
                else:
                    self.item = {**publish, 'source': device, 'deadline': now + TTL}
                    self.sent[device] += 1
                self.last_publish[device] = (publish['id'], fingerprint)
                accepted = True
            item = self.item
            result = None
            if (request['enabled'] and peer_enabled and item and
                    item['source'] != device and item['id'] != request['after']):
                result = {k: item[k] for k in ('id', 'text', 'source')}
            return {'peer_enabled': peer_enabled, 'accepted': accepted, 'item': result}
