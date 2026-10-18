#!/usr/bin/env python3
"""Build the optional Linux reporter bootstrap for the current architecture."""
import argparse
import json
from pathlib import Path
import platform
import subprocess


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=Path(__file__).resolve().parents[1] / 'dist/syncslop-install-laptop')
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    source = Path(__file__).resolve().parents[1]
    license_text = (source / 'NOTICE').read_text() + '\n' + (source / 'LICENSE').read_text()
    subprocess.run(['cc', '-O2', '-Wall', '-Wextra', '-Werror', '-fPIE', '-pie', '-D_FORTIFY_SOURCE=2',
                    '-Wl,-z,relro,-z,now', '-DSYNCSLOP_LICENSE=' + json.dumps(license_text),
                    str(Path(__file__).with_name('laptop_launcher.c')), '-o', str(args.output)], check=True)
    args.output.chmod(0o755)
    print(json.dumps({'launcher': str(args.output), 'architecture': platform.machine(), 'bytes': args.output.stat().st_size}))


if __name__ == '__main__':
    main()
