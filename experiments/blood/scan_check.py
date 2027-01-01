#!/usr/bin/env python3
"""Compare the Blood scanner with cloud.scan_tree on generated folders, and prove it only reads.

  scan_check.py --candidate build/scan --out DIR [--seeds 12] [--files 4000] [--rounds 5]

Every folder is generated under DIR, made read-only and fingerprinted before and after.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import statistics
import subprocess
import sys
import time

import cases
from reference import ROOT

sys.path.insert(0, str(ROOT))
import cloud

CHANGES = re.compile(r'O_(?:WRONLY|RDWR|CREAT|TRUNC|APPEND)|\b(?:unlink|rename|mkdir|rmdir|link|symlink|chmod|fchmod|'
                     r'chown|fchown|lchown|utimensat|truncate|ftruncate|setxattr|removexattr|mknod)[a-z0-9]*\(')
REFERENCE = ('import sys; sys.path[:0] = [{0!r}, {1!r}]; import scan_check as s; '
             'sys.stdout.buffer.write(s.expected(sys.argv[1]))').format(str(Path(__file__).resolve().parent), str(ROOT))


def build(top, seed, count, size):
    """Odd names, links, pipes, sockets, empty and multi-megabyte files."""
    random = cases.Random(f'scan:{seed}:{count}')
    top.mkdir(parents=True)
    folders, names = [top], [name for name in cases.NAMES if name.lower() == name or name == '.GIT']
    for number in range(count):
        if random.below(8) == 0:
            folder = random.pick(folders) / f'{random.pick(names)[:40]}-d{number}'
            folder.mkdir()
            folders.append(folder)
            continue
        path = random.pick(folders) / f'{random.pick(names)[:40]}-{number}'
        kind = random.below(60)
        if kind == 0:
            path.symlink_to(random.pick(('/etc', 'missing', '.')))
        elif kind == 1:
            os.mkfifo(path)
        else:
            length = 0 if kind == 2 else 3 * 2**20 + 17 if kind == 3 and count < 1000 else random.below(size)
            block = hashlib.sha256(f'{seed}:{number}'.encode()).digest()
            path.write_bytes((block * (length // 32 + 1))[:length])
        if kind != 0:
            when = random.below(2**61) - 2**59
            os.utime(path, ns=(when, when))
    repository = top / 'project' / '.git'
    repository.mkdir(parents=True)
    (repository / 'HEAD').write_text('ref: refs/heads/main\n')
    here = os.getcwd()
    os.chdir(top)                       # A socket's own path has a short limit.
    with socket.socket(socket.AF_UNIX) as item:
        item.bind('socket')
    os.chdir(here)
    for path in sorted(top.rglob('*'), reverse=True):
        if not path.is_symlink():
            path.chmod(0o555 if path.is_dir() else 0o444)
    top.chmod(0o555)


def fingerprint(top):
    value = hashlib.sha256()
    for path in [top, *sorted(top.rglob('*'))]:
        s = path.lstat()
        value.update(repr((os.fsencode(path), s.st_mode, s.st_ino, s.st_nlink, s.st_uid, s.st_size, s.st_mtime_ns, s.st_ctime_ns)).encode())
        if path.is_symlink():
            value.update(os.fsencode(os.readlink(path)))
        elif path.is_file():
            value.update(hashlib.sha256(path.read_bytes()).digest())
    return value.hexdigest()


def expected(top):
    result = cloud.scan_tree(top)
    lines = [(f'D {e.mtime_ns} ' if e.kind == 'directory' else f'F {e.size} {e.mtime_ns} {e.sha256} ') + e.path.encode().hex()
             for e in result.entries]
    return '\n'.join(['syncslop-scan 1', *lines, f'ignored {result.ignored_symlinks} {result.ignored_specials} '
                      f'{result.ignored_mounts}', 'end', '']).encode()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--candidate', required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--seeds', type=int, default=12)
    parser.add_argument('--files', type=int, default=4000)
    parser.add_argument('--rounds', type=int, default=5)
    a = parser.parse_args()
    candidate = str(Path(a.candidate).resolve())
    a.out.mkdir(parents=True)
    report = {'cases': [], 'candidate_sha256': hashlib.sha256(Path(candidate).read_bytes()).hexdigest()}
    for seed in range(a.seeds):
        top = a.out / f'tree-{seed}'
        build(top, seed, 300, 20000)
        before, want, trace = fingerprint(top), expected(top), a.out / f'trace-{seed}.txt'
        got = subprocess.run(['strace', '-f', '-o', str(trace), candidate, str(top)], capture_output=True)
        changes = [line for line in trace.read_text(errors='replace').splitlines() if CHANGES.search(line)]
        report['cases'].append({'seed': seed, 'entries': want.count(b'\n') - 3, 'same': got.returncode == 0 and got.stdout == want,
                                'untouched': fingerprint(top) == before, 'write_calls': changes[:5]})
        trace.unlink()
    # Both sides must refuse what they cannot read instead of leaving it out.
    top = a.out / 'unreadable'
    top.mkdir()
    (top / 'secret').write_text('x')
    (top / 'secret').chmod(0)
    try:
        cloud.scan_tree(top)
        python = False
    except cloud.CloudError:
        python = True
    report['unreadable_refused'] = python and subprocess.run([candidate, str(top)], capture_output=True).returncode == 1
    report['missing_refused'] = subprocess.run([candidate, str(top / 'none')], capture_output=True).returncode == 1
    (top / 'secret').unlink()
    (top / os.fsdecode(b'bad\xff')).write_text('x')
    report['invalid_name_refused'] = subprocess.run([candidate, str(top)], capture_output=True).returncode == 1
    report['parity'] = (all(c['same'] and c['untouched'] and not c['write_calls'] for c in report['cases'])
                        and report['unreadable_refused'] and report['missing_refused'] and report['invalid_name_refused'])
    if report['parity']:
        report['timing_warm'] = []
        for label, size in (('small files', 4000), ('larger files', 120000)):
            top = a.out / label.replace(' ', '-')
            build(top, 99, a.files, size)
            want, commands = expected(top), {'python': [sys.executable, '-B', '-c', REFERENCE, str(top)], 'candidate': [candidate, str(top)]}
            times = {name: [] for name in commands}
            for turn in range(a.rounds):
                for name in sorted(commands, reverse=bool(turn % 2)):
                    began = time.perf_counter()
                    got = subprocess.run(commands[name], capture_output=True)
                    times[name].append(time.perf_counter() - began)
                    if got.stdout != want:
                        raise SystemExit(f'timing void: {name} changed its answer')
            report['timing_warm'].append({'tree': label, 'entries': want.count(b'\n') - 3, 'bytes': sum(
                int(line.split()[1]) for line in want.splitlines() if line.startswith(b'F ')),
                **{name: {'median_s': round(statistics.median(v), 4), 'min_s': round(min(v), 4), 'max_s': round(max(v), 4)} for name, v in times.items()}})
    (a.out / 'report.json').write_text(json.dumps(report, indent=1) + '\n')
    print(json.dumps(report, indent=1))
    return 0 if report['parity'] else 1


if __name__ == '__main__':
    sys.exit(main())
