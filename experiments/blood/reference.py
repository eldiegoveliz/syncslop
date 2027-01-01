#!/usr/bin/env python3
"""The Python side of the comparison: wire format, production engine, plain engine.

Reads one comparison from stdin and writes one plan to stdout. See README.md for
the format. `production` calls the shipped functions; `memory` is a separate
implementation without SQLite, so a fast candidate is not credited with merely
avoiding a database.
"""
import argparse
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
HEADER = b'syncslop-compare 1'
SIDES = ('baseline', 'left', 'right')
LIMIT = 2 ** 63 - 1
NUMBER = re.compile(rb'0|-?[1-9][0-9]{0,18}')
COUNT = re.compile(rb'0|[1-9][0-9]{0,8}')
SHA = re.compile(rb'[0-9a-f]{64}')
HEX = re.compile(rb'(?:[0-9a-f]{2})+')
REASONS = {
    'new path': 'new',
    'source changed; destination matches baseline': 'changed',
    'deleted on source; destination matches baseline': 'deleted',
    'file and directory types differ': 'types',
    'both devices changed from the baseline': 'both',
}


class Invalid(Exception):
    """The input breaks the contract; every engine must answer `invalid`."""


def encode(sides):
    """Wire bytes for {side: [(path, size or None for a directory, mtime, sha)]}."""
    lines = [HEADER]
    for side in SIDES:
        lines.append(b'S %s %d' % (side.encode(), len(sides[side])))
        for path, size, mtime, sha in sides[side]:
            name = path.encode().hex().encode()
            lines.append(b'D %d %s' % (mtime, name) if size is None
                         else b'F %d %d %s %s' % (size, mtime, sha.encode(), name))
    return b'\n'.join(lines + [b'E', b''])


def number(value, low):
    if not NUMBER.fullmatch(value) or not low <= int(value) <= LIMIT:
        raise Invalid('number')
    return int(value)


def decode(data):
    """Check the wire syntax only. Path, duplicate and Git rules belong to the engines."""
    lines = data.split(b'\n')
    if len(lines) < 6 or lines[0] != HEADER or lines[-1] != b'' or lines[-2] != b'E':
        raise Invalid('frame')
    at, sides = 1, {}
    for side in SIDES:
        head = lines[at].split(b' ')
        if len(head) != 3 or head[:2] != [b'S', side.encode()] or not COUNT.fullmatch(head[2]):
            raise Invalid('section')
        end = at + 1 + int(head[2])
        if end > len(lines) - 2:
            raise Invalid('count')
        entries = []
        for line in lines[at + 1:end]:
            part = line.split(b' ')
            if part[0] == b'F' and len(part) == 5 and SHA.fullmatch(part[3]):
                size, sha = number(part[1], 0), part[3].decode()
            elif part[0] == b'D' and len(part) == 3:
                size, sha = None, None
            else:
                raise Invalid('entry')
            if not HEX.fullmatch(part[-1]):
                raise Invalid('path encoding')
            try:
                path = bytes.fromhex(part[-1].decode()).decode('utf-8')
            except UnicodeDecodeError as error:
                raise Invalid('path encoding') from error
            entries.append((path, size, number(part[1 if size is None else 2], -LIMIT - 1), sha))
        if sum(entry[1] or 0 for entry in entries) > LIMIT:
            raise Invalid('total size')
        sides[side], at = entries, end
    if at != len(lines) - 2:
        raise Invalid('trailing data')
    return sides


def snapshot(side, entries):
    device = {'baseline': 'laptop', 'left': 'laptop', 'right': 'phone'}[side]
    return {
        'version': 1, 'device': device, 'collection': 'synthetic', 'root': '/synthetic',
        'summary': {
            'files': sum(size is not None for _, size, _, _ in entries),
            'directories': sum(size is None for _, size, _, _ in entries),
            'bytes': sum(size or 0 for _, size, _, _ in entries),
            'ignored_symlinks': 0, 'ignored_specials': 0, 'ignored_mounts': 0,
        },
        'entries': [{'path': path, 'kind': 'directory' if size is None else 'file',
                     'size': size or 0, 'mtime_ns': mtime, 'sha256': sha}
                    for path, size, mtime, sha in entries],
    }


def production(sides):
    """Validate, drop .git on all three sides, import, plan: the server's own order."""
    sys.path.insert(0, str(ROOT))
    import automation
    import cloud
    values = {side: snapshot(side, entries) for side, entries in sides.items()}
    try:
        for value in values.values():
            cloud.validate_snapshot(value)
    except cloud.CloudError as error:
        raise Invalid(str(error)) from error
    state = cloud.State(':memory:')
    try:
        ids = [state.import_snapshot(automation.without_git(values[side])) for side in SIDES]
        plan = state.export_plan(cloud.build_plan(state, 'synthetic', *ids)['id'])
    finally:
        state.close()
    kind = {'file': 'f', 'directory': 'd', None: '-'}
    return plan['summary']['unchanged'], [(
        item['action'], 'lr' if item['source_device'] == 'laptop' else 'rl',
        kind[item['source_kind']], kind[item['destination_kind']], item['size'],
        item['source_sha256'], item['destination_sha256'], item['baseline_sha256'],
        REASONS[item['reason']], item['path'],
    ) for item in plan['operations']]


def memory(sides):
    """The same rules on dictionaries. Imports nothing from the product on purpose."""
    tables = []
    for side in SIDES:
        table = {}
        for path, size, _, sha in sides[side]:
            parts = path.split('/')
            if '\0' in path or (path != '.' and any(part in ('', '.', '..') for part in parts)):
                raise Invalid('path')
            if path in table:
                raise Invalid('duplicate')
            table[path] = (size, sha)
        tables.append(table)
    base_table, left_table, right_table = tables
    unchanged, operations = 0, []
    for path in sorted(set(base_table) | set(left_table) | set(right_table)):
        if any(part.lower() == '.git' for part in path.split('/')):
            continue
        base, left, right = (table.get(path) for table in tables)
        if left == right:
            unchanged += 1
            continue
        if right == base:
            way, source, target = 'lr', left, right
        elif left == base:
            way, source, target = 'rl', right, left
        else:
            way, source, target = 'both', left, right
        kinds = ['-' if item is None else 'd' if item[0] is None else 'f'
                 for item in (source, target)]
        if way == 'both':
            action, way, reason = 'conflict', 'lr', 'both'
        elif source is None:
            action, reason = 'quarantine', 'deleted'
        elif target is not None and kinds[0] != kinds[1]:
            action, reason = 'conflict', 'types'
        else:
            action = 'mkdir' if kinds[0] == 'd' else 'put'
            reason = 'new' if target is None else 'changed'
        operations.append((action, way, *kinds, source and source[0], source and source[1],
                           target and target[1], base and base[1], reason, path))
    return unchanged, operations


def render(result):
    unchanged, operations = result
    lines = [b'syncslop-plan 1', b'unchanged %d' % unchanged]
    for operation in operations:
        fields = ['-' if value is None else str(value) for value in operation[:-1]]
        lines.append(' '.join(fields + [operation[-1].encode().hex()]).encode())
    return b'\n'.join(lines + [b'end', b''])


def answer(data, engine=production):
    try:
        return render(engine(decode(data)))
    except Invalid:
        return b'invalid\n'


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--engine', choices=('production', 'memory'), default='production')
    chosen = {'production': production, 'memory': memory}[parser.parse_args().engine]
    sys.stdout.buffer.write(answer(sys.stdin.buffer.read(), chosen))
