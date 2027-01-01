"""Synthetic comparisons. Same seed, same bytes, on every Python version."""
import hashlib
from itertools import product

from reference import LIMIT, SIDES, encode

MASK = 2 ** 64 - 1
# Names that break common shortcuts: case, near-misses of .git, byte order against
# UTF-16 order, composed and decomposed accents, separators and control characters.
NAMES = (
    'a', 'A', 'b', 'a b', 'a.txt', 'a-b', 'a!', 'a0', 'src', 'notes', '.gitignore', '.github',
    '.gitattributes', '.gitmodules', 'x.git', '.git ', '.git.', '..git', '.gıt', '.gİt', '.git',
    '.GIT', '.Git', '.gIt', '\u00e9', 'e\u0301', '\u00df', '\uff5e', '\ue000', '\ufffd',
    '\U0001f600', '\U00010000', 'tab\tname', 'line\nname', 'back\\slash', '%2F', '-', '...',
    '\x01', '\x7f', "quote'\"", 'z' * 200,
)


class Random:
    """SplitMix64. Python's own generator does not promise the same choices forever."""

    def __init__(self, label):
        self.state = int.from_bytes(hashlib.sha256(label.encode()).digest()[:8], 'big')

    def next(self):
        self.state = (self.state + 0x9E3779B97F4A7C15) & MASK
        value = self.state
        value = ((value ^ (value >> 30)) * 0xBF58476D1CE4E5B9) & MASK
        value = ((value ^ (value >> 27)) * 0x94D049BB133111EB) & MASK
        return value ^ (value >> 31)

    def below(self, count):
        return self.next() % count

    def pick(self, values):
        return values[self.below(len(values))]

    def shuffle(self, values):
        for at in range(len(values) - 1, 0, -1):
            other = self.below(at + 1)
            values[at], values[other] = values[other], values[at]


def sha(label):
    return hashlib.sha256(str(label).encode()).hexdigest()


def file(path, size=1, content='one', mtime=0):
    return (path, size, mtime, sha(content))


def folder(path, mtime=0):
    return (path, None, mtime, None)


def compare(baseline=(), left=(), right=()):
    return encode(dict(zip(SIDES, (baseline, left, right))))


def decision_table():
    """Every combination of five states on three sides, visible and under .git."""
    sides = {side: [] for side in SIDES}
    for number, states in enumerate(product(range(5), repeat=3)):
        for prefix in ('p', '.git/p', 'repo/.GIT/p'):
            path = f'{prefix}{number:03}'
            for side, state in zip(SIDES, states):
                item = (None, folder(path), file(path, 7, 'one'), file(path, 7, 'two'),
                        file(path, 8, 'one'))[state]
                if item:
                    sides[side].append(item)
    return encode(sides)


def fixed():
    """Named cases, each about one way to get the comparison wrong."""
    f, d = file, folder
    good = compare([f('a')], [f('a')], [f('a', 2, 'two')])
    line = good.split(b'\n')[2]
    cases = {
        'empty': compare(),
        'decision-table': decision_table(),
        'first-sync-same-and-different': compare([], [f('same'), f('x')], [f('same'), f('x', 2)]),
        'mtime-only-is-not-a-change': compare([f('a')], [f('a', mtime=5)], [f('a', mtime=-9)]),
        'directory-mtime-ignored': compare([d('a')], [d('a', 5)], [d('a', 6)]),
        'same-size-new-content': compare([f('a')], [f('a', 1, 'two')], [f('a')]),
        'both-deleted': compare([f('a')], [], []),
        'delete-against-edit': compare([f('a')], [], [f('a', 2, 'two')]),
        'file-becomes-directory': compare([f('a')], [d('a')], [f('a')]),
        'directory-becomes-file-with-child': compare(
            [d('a'), f('a/b')], [f('a')], [d('a'), f('a/b')]),
        'deleted-folder-gains-a-child': compare(
            [d('a'), f('a/b')], [], [d('a'), f('a/b'), f('a/new')]),
        'one-sided-git-deletion-is-invisible': compare(
            [d('r'), d('r/.git'), f('r/.git/HEAD'), f('r/code')], [d('r'), f('r/code')],
            [d('r'), d('r/.git'), f('r/.git/HEAD'), f('r/code')]),
        'git-pointer-file-and-odd-case': compare(
            [], [f('w/.git'), f('w/.GiT/x'), f('.git')], [f('w/.git', 2, 'two')]),
        'git-lookalikes-still-sync': compare([], [f(name) for name in (
            '.gitignore', '.github/x', 'x.git/HEAD', '.git ', '.gıt', '.gİt', 'a.git', '.git\n')], []),
        'byte-order-not-utf16-order': compare(
            [], [f('\U00010000'), f('\uff5e'), f('a/b'), f('a-b'), f('a'), f('B')], []),
        'unicode-forms-stay-different': compare([], [f('\u00e9')], [f('e\u0301')]),
        'newline-and-control-names': compare([], [f('a\nb'), f('\x01'), f('a\tb')], []),
        'single-dot-path': compare([d('.')], [d('.')], []),
        'long-path': compare([], [f('/'.join(['d' * 200] * 20))], []),
        'deep-path': compare([], [f('/'.join(['d'] * 2000))], []),
        'largest-size': compare([f('a', LIMIT)], [f('a', LIMIT - 1)], [f('a', LIMIT)]),
        'size-beyond-double-precision': compare([f('a', 2**53)], [f('a', 2**53 + 1)], [f('a', 2**53)]),
        'mtime-limits': compare([f('a', mtime=LIMIT)], [f('a', mtime=-LIMIT - 1)], [f('a')]),
        'hash-differs-in-last-digit': compare(
            [('a', 1, 0, '0' * 64)], [('a', 1, 0, '0' * 63 + '1')], [('a', 1, 0, '0' * 64)]),
        'bad-empty-input': b'',
        'bad-truncated': good[:-3],
        'bad-trailing-data': good + b'x\n',
        'bad-crlf': good.replace(b'\n', b'\r\n'),
        'bad-count-high': good.replace(b'S right 1', b'S right 2'),
        'bad-count-low': good.replace(b'S right 1', b'S right 0'),
        'bad-count-huge': good.replace(b'S right 1', b'S right 999999999'),
        'bad-section-order': good.replace(b'S left', b'S right'),
        'bad-version': good.replace(b'compare 1', b'compare 2'),
        'bad-duplicate': compare([], [f('a'), f('a')], []),
        'bad-duplicate-kinds': compare([], [f('a'), d('a')], []),
        'bad-git-duplicate-is-still-invalid': compare([], [f('.git'), f('.git')], []),
        'bad-total-size': compare([], [f('a', LIMIT), f('b', 1)], []),
        'bad-utf8': good.replace(b' 61\n', b' ff\n', 1),
        'bad-utf8-surrogate': good.replace(b' 61\n', b' eda080\n', 1),
        'bad-utf8-overlong': good.replace(b' 61\n', b' c0af\n', 1),
        'bad-path-hex-case': good.replace(b' 61\n', b' 6A\n', 1),
        'bad-path-odd-hex': good.replace(b' 61\n', b' 616\n', 1),
        'bad-path-missing': good.replace(b' 61\n', b' \n', 1),
        'bad-hash-case': good.replace(line, line.replace(sha('one').encode(), b'A' * 64), 1),
        'bad-hash-short': good.replace(line, line.replace(sha('one').encode(), b'a' * 63), 1),
    }
    for label, text in (('negative', b'-1'), ('plus', b'+1'), ('zero-padded', b'01'),
                        ('overflow', b'9223372036854775808'), ('wraps-to-one', b'18446744073709551617'),
                        ('negative-zero', b'-0')):
        cases['bad-size-' + label] = good.replace(b'F 1 ', b'F ' + text + b' ', 1)
    for label, path in (('absolute', '/a'), ('double-absolute', '//a'), ('parent', '../a'),
                        ('inner-parent', 'a/../b'), ('final-parent', 'a/..'), ('dot', './a'),
                        ('inner-dot', 'a/./b'), ('final-dot', 'a/.'), ('double-slash', 'a//b'),
                        ('final-slash', 'a/'), ('nul', 'a\0b'), ('parent-in-git', '.git/../a')):
        cases['bad-path-' + label] = compare([], [f(path)], [])
    return cases


def random_case(seed, index):
    """A small hostile comparison: odd names, all states, unsorted entries."""
    random = Random(f'case:{seed}:{index}')
    sides = {side: [] for side in SIDES}
    paths = sorted({'/'.join(random.pick(NAMES) for _ in range(1 + random.below(4)))
                    for _ in range(random.below(40))})
    for path in paths:
        original = random.below(5)
        for side in SIDES:
            state = original if random.below(3) else random.below(5)
            mtime = random.below(1000) - 500
            item = (None, folder(path, mtime), file(path, 3, 'one', mtime),
                    file(path, 3, 'two', mtime), file(path, 4, 'one', mtime))[state]
            if item:
                sides[side].append(item)
    for entries in sides.values():
        random.shuffle(entries)
    return encode(sides)


def tree(seed, count, edits=100, git=30):
    """A large plausible tree. About edits per 10,000 paths differ; git per 1,000 is .git."""
    random = Random(f'tree:{seed}:{count}:{edits}:{git}')
    sides = {side: [] for side in SIDES}
    for number in range(count):
        parent = f'area-{number % 37:02}/project-{number // 200:05}'
        if number % 200 == 0:
            original = folder(parent)
        elif random.below(1000) < git:
            original = file(f'{parent}/.git/objects/{number:08}', random.below(1 << 20), number)
        else:
            original = file(f'{parent}/folder-{number % 11}/document-{number:08}.txt',
                            random.below(1 << 24), number)
        changed = {side: original for side in SIDES}
        if random.below(10000) < edits and original[1] is not None:
            targets = (('left',), ('right',), ('left', 'right'))[random.below(3)]
            for side in targets:
                changed[side] = (None if random.below(3) == 0 else
                                 file(original[0], original[1] + 1, f'{side}{number}'))
            if random.below(4) == 0:
                changed['baseline'] = None
        for side, item in changed.items():
            if item:
                sides[side].append(item)
    for entries in sides.values():
        random.shuffle(entries)
    return encode(sides)
