#!/usr/bin/env python3
"""Maintain reviewed source hashes after inspecting a publishable tree.

Run the source/secret verifier separately before publishing. This records a
review checkpoint; it does not establish that a source or dependency is safe.
"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument('--change', required=True, help='Description of the reviewed change')
    parser.add_argument('--include-new', action='store_true', help='Record newly reviewed source files')
    parser.add_argument('--prune-removed', action='store_true', help='Remove reviewed entries whose source file was deleted')
    parser.add_argument('--paths', nargs='*', help='Limit the checkpoint to these reviewed source paths')
    args = parser.parse_args()
    root = args.root.resolve()
    path = root / 'SOURCE_EXPORT.json'
    metadata = json.loads(path.read_text())
    entries = {entry['path']: entry for entry in metadata['files']}
    removed = []
    if args.prune_removed:
        for name in list(entries):
            if args.paths is not None and name not in args.paths:
                continue
            if not (root / name).exists():
                removed.append(name)
                del entries[name]
    names = subprocess.check_output(['git', 'ls-files', '-c', '-o', '--exclude-standard', '-z'], cwd=root)
    changed = 0
    for name in sorted(set(names.decode().split('\0')) - {'', path.name}):
        if args.paths is not None and name not in args.paths:
            continue
        source = root / name
        if not source.is_file():
            continue
        if source.is_symlink():
            raise ValueError('Review symbolic links separately: ' + name)
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        if name not in entries:
            if not args.include_new:
                continue
            entries[name] = {'path': name, 'origin': 'reviewed-new-source',
                             'source_sha256': digest, 'export_sha256': digest, 'changes': [args.change]}
            changed += 1
        elif entries[name]['export_sha256'] != digest:
            entry = entries[name]
            entry['export_sha256'] = digest
            if args.change not in entry.setdefault('changes', []):
                entry['changes'].append(args.change)
            changed += 1
    metadata['files'] = sorted(entries.values(), key=lambda entry: entry['path'])
    path.write_text(json.dumps(metadata, indent=2, sort_keys=True) + '\n')
    print(json.dumps({'reviewed_hashes_updated': changed, 'files': len(entries), 'removed': sorted(removed)}))


if __name__ == '__main__':
    main()
