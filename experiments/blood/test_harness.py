"""Checks that the harness is repeatable and catches wrong candidates."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import cases
from reference import ROOT, SIDES, answer, decode, encode, memory
import run

# Each is a believable bug, applied to the plain engine's source.
BUGS = {
    'keeps .git': ("== '.git'", "== 'never'"),
    'matches .git with exact case only': ('part.lower()', 'part'),
    'hides everything starting with .git': (".lower() == '.git'", ".lower().startswith('.git')"),
    'compares size only': ('table[path] = (size, sha)', 'table[path] = (size, sha and "0" * 64)'),
    'compares hash only': ('if left == right:', 'if (left and left[1]) == (right and right[1]) and bool(left) == bool(right):'),
    'treats a time change as an edit': ('for path, size, _, sha in', 'for path, size, sha, _ in'),
    'overwrites instead of reporting a conflict': ("way == 'both'", "way == 'never'"),
    'swaps the direction': ("way, source, target = 'rl'", "way, source, target = 'lr'"),
    'sorts by UTF-16': ('set(right_table)):', "set(right_table), key=lambda p: p.encode('utf-16-be')):"),
    'accepts duplicates': ('if path in table:', 'if False:'),
    'accepts parent paths': ("('', '.', '..')", "('', '.')"),
    'accepts bad input': ("return b'invalid\\n'", "return b'syncslop-plan 1\\nunchanged 0\\nend\\n'"),
}


class HarnessTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.out = Path(temporary.name)

    def program(self, text):
        path = self.out / 'candidate.py'
        path.write_text(text)
        return [sys.executable, '-B', str(path)]

    def test_same_seed_gives_the_same_bytes(self):
        data = b''.join(cases.random_case(7, index) for index in range(50)) + cases.tree(7, 2000)
        self.assertEqual(run.digest(data), '94a76febbeb983accd69ad8d3b4c66239a938450953af1cf6530d7caf1965667')
        self.assertNotEqual(cases.random_case(7, 1), cases.random_case(8, 1))

    def test_both_python_engines_agree(self):
        for name, data in cases.fixed().items():
            with self.subTest(name):
                self.assertEqual(answer(data, memory), answer(data))
                self.assertEqual(answer(data) == b'invalid\n', name.startswith('bad-'))
        for index in range(300):
            data = cases.random_case(1, index)
            self.assertEqual(answer(data, memory), answer(data), index)
        data = cases.tree(1, 3000)
        plan = answer(data)
        self.assertEqual(answer(data, memory), plan)
        for action in (b'\nput lr', b'\nput rl', b'\nquarantine lr', b'\nquarantine rl', b'\nconflict'):
            self.assertIn(action, plan)

    def test_git_content_never_changes_the_plan(self):
        for index in range(100):
            sides = decode(cases.random_case(2, index))
            for side in SIDES:
                changed = {**sides, side: sides[side] + [cases.file(f'new/.GIT/{index}', index)]}
                self.assertEqual(answer(encode(changed)), answer(encode(sides)))

    def test_git_rule_stays_on_the_server(self):
        for path in (ROOT / 'worker').rglob('*.py'):
            text = path.read_text()
            self.assertNotIn('is_git_path', text, path)
            self.assertNotIn('without_git', text, path)

    def test_only_ascii_letters_fold_to_git(self):
        folds = {chr(code) for code in range(0x110000) if chr(code).casefold() in tuple('git')}
        self.assertEqual(folds, set('gitGIT'))

    def test_every_planted_bug_is_caught_with_evidence(self):
        source = (HERE / 'reference.py').read_text().replace("default='production'", "default='memory'")
        for name, (old, new) in BUGS.items():
            with self.subTest(name):
                self.assertEqual(source.count(old), 1)
                out = self.out / name.replace(' ', '-')
                out.mkdir()
                check = run.Differential(self.program(source.replace(old, new)), out, 3)
                caught = [case for case, data in cases.fixed().items() if check.wrong(data)]
                self.assertTrue(caught)
                check.check(caught[0], cases.fixed()[caught[0]])
                self.assertEqual(len(check.failures), 1)
                folder = out / 'failures' / caught[0]
                self.assertTrue(check.wrong((folder / 'smallest.in').read_bytes()))
                self.assertLessEqual((folder / 'smallest.in').stat().st_size, (folder / 'case.in').stat().st_size)
                self.assertEqual(json.loads((folder / 'failure.json').read_text())['seed'], 3)

    def test_crash_hang_and_unstable_answers_fail(self):
        data = cases.fixed()['empty']
        flip = self.out / 'flip'
        for status, text in (
                ('exit 3', 'raise SystemExit(3)'),
                ('signal 9', 'import os; os.kill(os.getpid(), 9)'),
                ('timeout', 'import time; time.sleep(30)'),
                ('ok', f'import pathlib; p=pathlib.Path({str(flip)!r}); seen=p.exists(); p.touch(); '
                       f'print("no" if seen else {answer(data).decode()[:-1]!r})')):
            with self.subTest(status):
                out = self.out / status.replace(' ', '-')
                out.mkdir()
                check = run.Differential(self.program(text), out, 0, timeout=1)
                self.assertFalse(check.check('empty', data))
                self.assertEqual(check.failures[0]['status'], status)
                self.assertEqual(check.failures[0]['attempt'], 2 if status == 'ok' else 1)

    def test_no_timing_without_matching_answers(self):
        with self.assertRaisesRegex(SystemExit, 'no timing: candidate'):
            run.benchmark(self.program('print("invalid")'), self.out, 1, (200,), 1)

    def test_heavy_run_needs_the_vaio_power_and_a_pinned_toolchain(self):
        system = self.out / 'class'
        for name, value in (('dmi/id/sys_vendor', 'Sony Corporation'), ('power_supply/AC/type', 'Mains'),
                            ('power_supply/AC/online', '1')):
            (system / name).parent.mkdir(parents=True, exist_ok=True)
            (system / name).write_text(value + '\n')
        record = {'version': 'x', 'source': 'x', 'sha256': 'x', 'verified_by': 'x',
                  'build_command': 'BLOOD_CPU=generic build'}
        ready = ([sys.executable], record, {'BLOOD_CPU': 'generic'}, system)
        self.assertEqual(run.heavy_problems(*ready), [])
        self.assertEqual(run.heavy_problems(ready[0], record, {}, system), ['BLOOD_CPU must be generic'])
        self.assertTrue(run.heavy_problems(ready[0], {}, ready[2], system))
        (system / 'power_supply/AC/online').write_text('0\n')
        self.assertEqual(run.heavy_problems(*ready), ['AC power is not confirmed'])
        (system / 'dmi/id/sys_vendor').write_text('Other\n')
        self.assertIn('this is not the VAIO', run.heavy_problems(*ready))


if __name__ == '__main__':
    unittest.main()
