#!/usr/bin/env python3
"""The heavy run in resumable steps, for a machine that may be switched off.

  batches.py parity --out DIR --candidate PROGRAM --toolchain FILE [--workers 3]
  batches.py timing --out DIR --candidate PROGRAM --toolchain FILE --size PATHS --rounds N

Uses run.py's checks and refuses for the same reasons. Each finished batch is one file in DIR;
run the same command again and only missing batches run. Timing needs every parity batch first.
Each timed round is `warm` (input already cached) or `cold` (the input, the candidate and the Python
sources were dropped from the page cache; the Python program and its libraries stay cached).
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shlex
import statistics
import subprocess
import sys

import cases
import run

COUNT, STEP = 20000, 1000


def save(path, value):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, indent=1) + '\n')
    os.replace(temporary, path)


def batch(arguments, command, start):
    """One slice of the random cases; the first also holds every named case."""
    done = arguments.out / f'parity-{start:05}.json'
    about = run.about(command)
    if done.exists():
        old = json.loads(done.read_text())
        if old['parity'] and old['candidate_sha256'] == about['candidate_sha256']:
            return old
    work = arguments.out / f'work-{start:05}-{os.getpid()}'
    work.mkdir(parents=True)
    check = run.Differential(command, work, arguments.seed)
    if start == 0:
        for name, data in cases.fixed().items():
            check.check(name, data)
    for index in range(start, start + STEP):
        if len(check.failures) >= 5:
            break
        check.check(f'random-{arguments.seed}-{index}', cases.random_case(arguments.seed, index))
    check.scratch.unlink(missing_ok=True)
    value = {**about, 'seed': arguments.seed, 'first': start, 'cases': check.checked,
             'parity': not check.failures, 'failures': check.failures, 'corpus_sha256': check.corpus.hexdigest()}
    save(done, value)
    return value


def drop(paths):
    for path in paths:
        with open(path, 'rb') as stream:
            os.fsync(stream.fileno())
            os.posix_fadvise(stream.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)


def timing(arguments, command):
    """Engines take turns. A wrong answer in any round voids the size."""
    done = arguments.out / f'timing-{arguments.size}.json'
    if done.exists():
        return json.loads(done.read_text())
    for start in range(0, COUNT, STEP):
        path = arguments.out / f'parity-{start:05}.json'
        value = json.loads(path.read_text()) if path.exists() else {}
        if not value.get('parity') or value['candidate_sha256'] != run.about(command)['candidate_sha256']:
            raise SystemExit(f'no timing: parity batch {start} is missing, failed or from another build')
    launcher, source, answer = (arguments.out / name for name in ('measure', f'tree-{arguments.size}.in', 'answer.out'))
    subprocess.run(['cc', '-O2', '-o', str(launcher), str(run.HERE / 'measure.c')], check=True)
    subprocess.run([sys.executable, '-B', str(run.HERE / 'run.py'), 'generate', str(arguments.size),
                    '--seed', str(arguments.seed), '--out', str(source)], check=True)
    commands = {**run.ENGINES, 'candidate': command}
    dropped = [source, command[0], *(run.HERE / name for name in ('reference.py',)),
               *(run.ROOT / name for name in run.REFERENCE)]
    wanted, samples = None, {state: {name: [] for name in commands} for state in ('warm', 'cold')}
    for turn in range(-1, arguments.rounds * 2):
        state = 'warm' if turn < arguments.rounds else 'cold'
        order = list(commands)
        for name in order[turn % 3:] + order[:turn % 3]:
            if state == 'cold':
                drop(dropped)
            else:
                source.read_bytes()
            result = subprocess.run([str(launcher), str(source), str(answer), *commands[name]],
                                    capture_output=True, text=True, timeout=900)
            code, *numbers = result.stderr.splitlines()[-1].split()
            output = answer.read_bytes()
            wanted = wanted or run.digest(output)
            if code != '0' or output == b'invalid\n' or run.digest(output) != wanted:
                raise SystemExit(f'timing void: {name} exit {code} or wrong answer at {arguments.size}; kept {source}')
            if turn >= 0:       # The first turn only checks that every answer matches.
                samples[state][name].append([float(number) for number in numbers])
    value = {**run.about(command), 'seed': arguments.seed, 'paths': arguments.size, 'rounds': arguments.rounds,
             'input_sha256': run.digest(source.read_bytes()), 'input_bytes': source.stat().st_size, 'output_sha256': wanted,
             'results': {state: {name: {
                 'median_s': round(statistics.median(x[0] for x in rows), 4), 'min_s': round(min(x[0] for x in rows), 4),
                 'max_s': round(max(x[0] for x in rows), 4), 'cpu_median_s': round(statistics.median(x[1] + x[2] for x in rows), 4),
                 'peak_mib': round(max(x[3] for x in rows) / 1024, 1)} for name, rows in engines.items()}
                 for state, engines in samples.items()}, 'samples': samples}
    save(done, value)
    source.unlink()
    answer.unlink()
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('mode', choices=('parity', 'timing'))
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--candidate', required=True)
    parser.add_argument('--toolchain', type=Path, required=True)
    parser.add_argument('--seed', type=int, default=20270101)
    parser.add_argument('--workers', type=int, default=3)
    parser.add_argument('--size', type=int, default=1000)
    parser.add_argument('--rounds', type=int, default=9)
    arguments = parser.parse_args()
    command = shlex.split(arguments.candidate)
    problems = run.heavy_problems(command, json.loads(arguments.toolchain.read_text()))
    if problems:
        raise SystemExit('heavy run refused: ' + '; '.join(problems))
    arguments.out.mkdir(parents=True, exist_ok=True)
    if arguments.mode == 'timing':
        value = timing(arguments, command)
        print(json.dumps({key: value[key] for key in ('paths', 'rounds', 'input_bytes', 'results')}, indent=1))
        return 0
    # Each batch is its own process: run.py's time limit uses a signal, which needs a main thread.
    if arguments.workers:
        def start(first):
            return subprocess.run([sys.executable, '-B', __file__, *sys.argv[1:], '--workers', '0', '--size', str(first)]).returncode
        with ThreadPoolExecutor(arguments.workers) as pool:
            return int(any(pool.map(start, range(0, COUNT, STEP))))
    value = batch(arguments, command, arguments.size)
    print(value['first'], value['cases'], 'parity' if value['parity'] else 'FAILED', value['corpus_sha256'][:16], flush=True)
    return 0 if value['parity'] else 1


if __name__ == '__main__':
    sys.exit(main())
