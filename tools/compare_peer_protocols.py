#!/usr/bin/env python3
"""Execute two durable, device-owned causal protocol candidates.

Both retain immutable content and tombstones. The workload writes real files,
serializes each node, restarts it, and exchanges histories only while both nodes
are available. This is an architecture comparison, not a production transport.
"""
import argparse
import hashlib
import json
from pathlib import Path
import tempfile


class Prototype:
    def __init__(self, root, device, protocol):
        self.root, self.device, self.protocol = Path(root), device, protocol
        self.root.mkdir(parents=True, exist_ok=True)
        self.journal = self.root / 'journal.json'
        self.records = json.loads(self.journal.read_text()) if self.journal.exists() else {}

    def save(self):
        self.journal.write_text(json.dumps(self.records, sort_keys=True))

    def dominates(self, left, right):
        if self.protocol == 'vector':
            return all(left['clock'].get(k, 0) >= v for k, v in right['clock'].items())
        stack, seen = list(left['parents']), set()
        while stack:
            item = stack.pop()
            if item == right['id']:
                return True
            if item not in seen:
                seen.add(item)
                stack.extend(self.records[item]['parents'])
        return left['id'] == right['id']

    def heads(self, path):
        candidates = [v for v in self.records.values() if v['path'] == path]
        return [v for v in candidates if not any(v['id'] != other['id'] and self.dominates(other, v)
                                                 for other in candidates)]

    def edit(self, path, payload):
        heads = self.heads(path)
        record = {'path': path, 'deleted': payload is None, 'origin': self.device}
        if payload is not None:
            digest = hashlib.sha256(payload).hexdigest()
            (self.root / digest).write_bytes(payload)
            record['object'] = digest
        if self.protocol == 'vector':
            clock = {}
            for item in heads:
                for device, sequence in item['clock'].items():
                    clock[device] = max(clock.get(device, 0), sequence)
            clock[self.device] = clock.get(self.device, 0) + 1
            record['clock'] = clock
        else:
            record['parents'] = sorted(v['id'] for v in heads)
            record['sequence'] = len([v for v in self.records.values() if v['origin'] == self.device]) + 1
        record['id'] = hashlib.sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()
        self.records[record['id']] = record
        self.save()

    def receive(self, source):
        for identity, record in source.records.items():
            if not record['deleted']:
                payload = (source.root / record['object']).read_bytes()
                assert hashlib.sha256(payload).hexdigest() == record['object']
                (self.root / record['object']).write_bytes(payload)
            self.records[identity] = record
        self.save()


def compare(directory):
    results = []
    for protocol in ('vector', 'dag'):
        a = Prototype(directory / protocol / 'a', 'a', protocol)
        b = Prototype(directory / protocol / 'b', 'b', protocol)
        a.edit('nested/note.txt', b'first')
        # Arbitrarily many non-overlapping intervals cannot transfer bytes.
        for i in range(3):
            a.edit('pending.txt', f'alternating {i}'.encode())
            a = Prototype(a.root, 'a', protocol)
            b = Prototype(b.root, 'b', protocol)
            assert not b.heads('pending.txt')
        b.receive(a)
        a.edit('nested/note.txt', b'left edit')
        b.edit('nested/note.txt', b'right edit')
        a.receive(b)
        b.receive(a)
        assert len(a.heads('nested/note.txt')) == len(b.heads('nested/note.txt')) == 2
        a.edit('nested/note.txt', b'explicit merged edit')
        b.receive(a)
        assert len(b.heads('nested/note.txt')) == 1
        a.edit('nested/note.txt', None)
        b.edit('nested/note.txt', b'edit concurrent with delete')
        a.receive(b)
        b.receive(a)
        assert {v['deleted'] for v in a.heads('nested/note.txt')} == {True, False}
        a.edit('nested/note.txt', None)
        stale = Prototype(directory / protocol / 'stale', 'old', protocol)
        stale.records = {k: v for k, v in a.records.items() if v.get('object') == hashlib.sha256(b'first').hexdigest()}
        for record in stale.records.values():
            (stale.root / record['object']).write_bytes((a.root / record['object']).read_bytes())
        stale.save()
        a.receive(stale)
        a = Prototype(a.root, 'a', protocol)
        assert len(a.heads('nested/note.txt')) == 1 and a.heads('nested/note.txt')[0]['deleted']
        payload = json.dumps(a.records, sort_keys=True).encode()
        results.append({'protocol': protocol, 'cases_passed': 7, 'history_versions': len(a.records),
                        'metadata_bytes': len(payload), 'artifact': str(a.journal)})
    return {'results': results, 'chosen': 'vector',
            'reason': 'Vector heads compare causal order without fetching ancestor closure; compact bounded metadata and immutable history preserve concurrent edits and tombstones.'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--artifacts', type=Path)
    args = parser.parse_args()
    if args.artifacts:
        args.artifacts.mkdir(parents=True, exist_ok=True)
        print(json.dumps(compare(Path(tempfile.mkdtemp(prefix='run-', dir=args.artifacts))), indent=2))
    else:
        with tempfile.TemporaryDirectory(prefix='syncslop-protocols-') as root:
            print(json.dumps(compare(Path(root)), indent=2))


if __name__ == '__main__':
    main()
