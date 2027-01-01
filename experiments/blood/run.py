#!/usr/bin/env python3
"""Compare a candidate manifest comparison with Syncslop's, then time it.

  run.py smoke [--candidate PROGRAM]   small check, safe on any machine
  run.py replay CASE --candidate PROGRAM
  run.py heavy --candidate PROGRAM --toolchain FILE --out DIRECTORY

Nothing is timed unless every comparison matched first.
"""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import resource
import shlex
import signal
import statistics
import subprocess
import sys
import tempfile
import time

import cases
from reference import ROOT, SIDES, Invalid, answer, decode, encode, memory

HERE = Path(__file__).resolve().parent
# The reviewed production rules (v0.4.6.23). A heavy run against others is refused.
REFERENCE = {
    'automation.py': 'cef827cb45a3a40e17ce7ea19b6badb94043c76de488dba5bc013e365f234b56',
    'cloud.py': '417c87702626a93bb39c9370836a4f3382d14a843db24522f20cd7a6065fef32',
}
ENGINES = {name: [sys.executable, '-B', str(HERE / 'reference.py'), '--engine', name]
           for name in ('production', 'memory')}


def digest(data):
    return hashlib.sha256(data).hexdigest()


class Result:
    def __init__(self, status, output, errors, seconds, peak_kib):
        self.status, self.output, self.errors = status, output, errors
        self.seconds, self.peak_kib = seconds, peak_kib


def execute(command, source, timeout):
    """Run one process with files for every stream. status is ok, exit N, signal N or timeout."""
    with open(source, 'rb') as stdin, tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        started = time.perf_counter()
        child = subprocess.Popen(command, stdin=stdin, stdout=out, stderr=err,
                                 env={**os.environ, 'BLOOD_CPU': 'generic'}, start_new_session=True)
        late = False

        def stop(*_):
            nonlocal late
            late = True
            os.killpg(child.pid, signal.SIGKILL)

        previous = signal.signal(signal.SIGALRM, stop)
        signal.setitimer(signal.ITIMER_REAL, timeout)
        try:
            _, code, usage = os.wait4(child.pid, 0)
        except BaseException:
            os.killpg(child.pid, signal.SIGKILL)
            raise
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, previous)
        seconds = time.perf_counter() - started
        child.returncode = os.waitstatus_to_exitcode(code)
        out.seek(0)
        err.seek(0)
        status = ('timeout' if late else 'ok' if child.returncode == 0 else
                  f'exit {child.returncode}' if child.returncode > 0 else f'signal {-child.returncode}')
        return Result(status, out.read(), err.read(65536), seconds, usage.ru_maxrss)


class Differential:
    def __init__(self, command, out, seed, timeout=20):
        self.command, self.out, self.seed, self.timeout = command, Path(out), seed, timeout
        self.checked, self.failures = 0, []
        self.corpus = hashlib.sha256()
        self.scratch = self.out / 'current.in'

    def ask(self, data):
        self.scratch.write_bytes(data)
        return execute(self.command, self.scratch, self.timeout)

    def wrong(self, data):
        result = self.ask(data)
        return result.status != 'ok' or result.output != answer(data)

    def check(self, name, data):
        """Compare once, and once more so an unstable answer also counts as a failure."""
        expected = answer(data)
        if answer(data, memory) != expected:
            raise SystemExit(f'the two Python engines disagree on {name}: fix the harness first')
        self.corpus.update(name.encode() + b'\0' + digest(data).encode() + digest(expected).encode())
        self.checked += 1
        for attempt in (1, 2):
            result = self.ask(data)
            if result.status != 'ok' or result.output != expected:
                self.keep(name, data, expected, result, attempt)
                return False
        return True

    def keep(self, name, data, expected, result, attempt):
        folder = self.out / 'failures' / name
        folder.mkdir(parents=True)
        small = self.shrink(data)
        for label, content in (('case.in', data), ('expected.out', expected),
                               ('actual.out', result.output), ('stderr.txt', result.errors),
                               ('smallest.in', small), ('smallest-expected.out', answer(small))):
            (folder / label).write_bytes(content)
        detail = {'case': name, 'seed': self.seed, 'status': result.status, 'attempt': attempt,
                  'input_sha256': digest(data), 'expected_sha256': digest(expected),
                  'actual_sha256': digest(result.output), 'command': self.command,
                  'replay': f'python3 -B experiments/blood/run.py replay {shlex.quote(str(folder / "smallest.in"))}'
                            f' --candidate {shlex.quote(shlex.join(self.command))}'}
        (folder / 'failure.json').write_text(json.dumps(detail, indent=2) + '\n')
        self.failures.append(detail)

    def shrink(self, data, budget=150):
        """Drop paths while the candidate still fails. Malformed inputs stay whole."""
        try:
            sides = decode(data)
        except Invalid:
            return data
        paths = sorted({item[0] for side in SIDES for item in sides[side]})

        def only(chosen):
            chosen = set(chosen)
            return encode({side: [item for item in sides[side] if item[0] in chosen] for side in SIDES})

        step = max(1, len(paths) // 2)
        while budget and paths:
            at, removed = 0, False
            while at < len(paths) and budget:
                rest = paths[:at] + paths[at + step:]
                budget -= 1
                if self.wrong(only(rest)):
                    paths, removed = rest, True
                else:
                    at += step
            if step == 1 and not removed:
                break
            step = max(1, step // 2)
        smallest = only(paths)
        return smallest if self.wrong(smallest) else data

    def run(self, count, stop_after=20):
        for name, data in cases.fixed().items():
            self.check(name, data)
        for index in range(count):
            if len(self.failures) >= stop_after:
                break
            self.check(f'random-{self.seed}-{index}', cases.random_case(self.seed, index))
        return not self.failures


def benchmark(candidate, out, seed, sizes, rounds, timeout=900):
    """Each size: every engine must match on the same bytes, then take turns being timed.

    Times include starting the process and reading and writing the wire format.
    A wrong answer in any timed round voids the benchmark.
    """
    commands = {**ENGINES, **({'candidate': candidate} if candidate else {})}
    rows = []
    # Linux counts this process's own memory in a child's peak, so lower peaks are not visible.
    floor = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)
    for size in sizes:
        source = Path(out) / f'tree-{size}.in'
        # In its own process, so this one stays small and does not inflate peak memory.
        subprocess.run([sys.executable, '-B', str(Path(__file__).resolve()), 'generate', str(size),
                        '--seed', str(seed), '--out', str(source)], check=True)
        wanted = None
        for name, command in commands.items():
            result = execute(command, source, timeout)
            wanted = digest(result.output) if wanted is None else wanted
            if result.status != 'ok' or result.output == b'invalid\n' or digest(result.output) != wanted:
                raise SystemExit(f'no timing: {name} differs at {size} paths ({result.status}); kept {source}')
        samples = {name: [] for name in commands}
        for turn in range(rounds):
            order = list(commands)
            order = order[turn % len(order):] + order[:turn % len(order)]
            for name in order:
                result = execute(commands[name], source, timeout)
                if result.status != 'ok' or digest(result.output) != wanted:
                    raise SystemExit(f'timing void: {name} changed its answer at {size} paths; kept {source}')
                samples[name].append((result.seconds, result.peak_kib))
        with source.open('rb') as stream:
            source_hash = hashlib.file_digest(stream, 'sha256').hexdigest()
        rows.append({'paths': size, 'input_sha256': source_hash, 'output_sha256': wanted, 'peak_floor_mib': floor, 'engines': {
            name: {'median_s': round(statistics.median(x[0] for x in values), 4),
                   'min_s': round(min(x[0] for x in values), 4), 'max_s': round(max(x[0] for x in values), 4),
                   'peak_mib': round(max(x[1] for x in values) / 1024, 1)}
            for name, values in samples.items()}})
        source.unlink()
    return rows


def read(path):
    try:
        return Path(path).read_text().strip()
    except OSError:
        return ''


def heavy_problems(candidate, toolchain, environment=os.environ, system=Path('/sys/class')):
    """Why this machine or setup must not run the heavy suite. Empty means it may."""
    problems = []
    identity = ' '.join(read(system / 'dmi/id' / name) for name in ('sys_vendor', 'product_name', 'product_version'))
    if not any(word in identity.lower() for word in ('vaio', 'sony')):
        problems.append('this is not the VAIO')
    mains = [read(item / 'online') for item in system.glob('power_supply/*') if read(item / 'type') == 'Mains']
    if '1' not in mains:
        problems.append('AC power is not confirmed')
    if environment.get('BLOOD_CPU') != 'generic':
        problems.append('BLOOD_CPU must be generic')
    for name, wanted in REFERENCE.items():
        if digest((ROOT / name).read_bytes()) != wanted:
            problems.append(f'{name} is not the reviewed reference')
    missing = [key for key in ('version', 'source', 'sha256', 'verified_by', 'build_command') if not toolchain.get(key)]
    if missing:
        problems.append('toolchain record lacks ' + ', '.join(missing))
    if 'BLOOD_CPU=generic' not in str(toolchain.get('build_command', '')):
        problems.append('the build command does not show BLOOD_CPU=generic')
    if not candidate or not Path(candidate[0]).is_file():
        problems.append('the candidate program does not exist')
    return problems


def about(command):
    def git(*arguments):
        return subprocess.run(['git', *arguments], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    program = Path(command[0]) if command else None
    return {'commit': git('rev-parse', 'HEAD'), 'uncommitted': bool(git('status', '--porcelain')),
            'python': platform.python_version(), 'machine': platform.machine(), 'kernel': platform.release(),
            'reference_sha256': {name: digest((ROOT / name).read_bytes()) for name in REFERENCE},
            'candidate': command,
            'candidate_sha256': digest(program.read_bytes()) if program and program.is_file() else None}


def suite(arguments, command, out, count, sizes, rounds, extra):
    report = {**about(command), **extra, 'seed': arguments.seed}
    check = Differential(command, out, arguments.seed)
    report['parity'] = check.run(count)
    check.scratch.unlink(missing_ok=True)
    report.update(cases=check.checked, corpus_sha256=check.corpus.hexdigest(), failures=check.failures,
                  benchmark=None)
    path = Path(out) / 'report.json'
    path.write_text(json.dumps(report, indent=2) + '\n')
    if report['parity']:
        report['benchmark'] = benchmark(command, out, arguments.seed, sizes, rounds)
        path.write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps({key: report[key] for key in ('commit', 'parity', 'cases', 'corpus_sha256', 'benchmark')}, indent=2))
    print(f'{len(check.failures)} failures; report: {path}')
    return 0 if report['parity'] else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('mode', choices=('smoke', 'heavy', 'replay', 'generate'))
    parser.add_argument('target', nargs='?', help='case file for replay, path count for generate')
    parser.add_argument('--candidate', default='', help='program and arguments, quoted as one value')
    parser.add_argument('--seed', type=int, default=20270101)
    parser.add_argument('--out', type=Path)
    parser.add_argument('--toolchain', type=Path)
    arguments = parser.parse_args()
    command = shlex.split(arguments.candidate)
    if arguments.mode == 'generate':
        arguments.out.write_bytes(cases.tree(arguments.seed, int(arguments.target)))
        return 0
    if arguments.mode == 'replay':
        data = Path(arguments.target).read_bytes()
        result = execute(command, arguments.target, 60)
        same = result.status == 'ok' and result.output == answer(data)
        sys.stdout.buffer.write(b'expected:\n' + answer(data) + b'actual (' + result.status.encode() + b'):\n'
                                + result.output + result.errors)
        print('match' if same else 'MISMATCH')
        return 0 if same else 1
    with open(Path(tempfile.gettempdir()) / f'syncslop-blood-{os.getuid()}.lock', 'w') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit('another run is active')
        if arguments.mode == 'smoke':
            # Without a candidate the plain Python engine stands in for one.
            out = arguments.out or Path(tempfile.mkdtemp(prefix='blood-smoke-'))
            out.mkdir(parents=True, exist_ok=True)
            return suite(arguments, command or ENGINES['memory'], out, 20, (1000,), 2, {'mode': 'smoke'})
        toolchain = json.loads(arguments.toolchain.read_text()) if arguments.toolchain else {}
        problems = heavy_problems(command, toolchain)
        if not arguments.out:
            problems.append('--out is required')
        if problems:
            raise SystemExit('heavy run refused: ' + '; '.join(problems))
        arguments.out.mkdir(parents=True)
        return suite(arguments, command, arguments.out, 20000, (1000, 10000, 50000, 200000), 9,
                     {'mode': 'heavy', 'toolchain': toolchain})


if __name__ == '__main__':
    sys.exit(main())
