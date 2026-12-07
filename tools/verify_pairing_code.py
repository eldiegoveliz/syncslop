#!/usr/bin/env python3
"""Run the production Android pairing parser without an Android device."""
import argparse
import os
from pathlib import Path
import subprocess
import tempfile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--json-jar', type=Path, default=Path.home() / '.cache/syncslop/android-json.jar')
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory(prefix='syncslop-pairing-code-') as folder:
        subprocess.run(['javac', '-encoding', 'UTF-8', '--release', '8', '-cp', str(args.json_jar), '-d', folder,
                        str(root / 'android/src/dev/syncslop/reporter/PairingCode.java'),
                        str(root / 'tests/android/VerifyPairingCode.java')], check=True)
        subprocess.run(['java', '-cp', folder + os.pathsep + str(args.json_jar),
                        'dev.syncslop.reporter.VerifyPairingCode'], check=True)


if __name__ == '__main__':
    main()
