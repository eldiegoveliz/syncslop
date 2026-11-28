#!/usr/bin/env python3
"""Run Android sync-status host checks; optionally compile all app sources and DEX.

python3 android/tests/check_sync_status.py --sdk "$ANDROID_HOME"
Uses the existing pinned Android JSON host dependency. Creates no APK or release.
These checks do not establish Android permission, notification, or screen-off behavior.
"""
import argparse
import hashlib
from pathlib import Path
import subprocess
import tempfile

JSON_SHA256 = 'dfb7bae2f404cfe0b72b4d23944698cb716b7665171812a0a4d0f5926c0fac79'
ANDROID = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--json-jar', type=Path,
                        default=Path.home() / '.cache/syncslop/android-json.jar')
    parser.add_argument('--sdk', type=Path, help='Also compile app sources and DEX using Android 35')
    args = parser.parse_args()
    if not args.json_jar.is_file():
        parser.error('Pass --json-jar with the Android JSON dependency used by tools/verify_termux_helper.py')
    if hashlib.sha256(args.json_jar.read_bytes()).hexdigest() != JSON_SHA256:
        parser.error('Android JSON dependency digest differs')
    with tempfile.TemporaryDirectory(prefix='syncslop-status-check-') as temporary:
        work = Path(temporary)
        classes = work / 'host'
        classes.mkdir()
        source = ANDROID / 'src/dev/syncslop/reporter'
        subprocess.run(['javac', '--release', '8', '-encoding', 'UTF-8', '-cp', str(args.json_jar),
                        '-d', str(classes), str(source / 'SyncStatus.java'), str(source / 'Net.java'),
                        str(ANDROID / 'tests/dev/syncslop/reporter/VerifySyncStatus.java')], check=True)
        subprocess.run(['java', '-cp', str(classes) + ':' + str(args.json_jar),
                        'dev.syncslop.reporter.VerifySyncStatus'], check=True)
        if args.sdk:
            android_jar = args.sdk / 'platforms/android-35/android.jar'
            app = work / 'app'
            app.mkdir()
            subprocess.run(['javac', '--release', '8', '-encoding', 'UTF-8', '-cp', str(android_jar),
                            '-d', str(app), *map(str, sorted((ANDROID / 'src').rglob('*.java')))], check=True)
            dex = work / 'dex'
            dex.mkdir()
            subprocess.run([str(args.sdk / 'build-tools/35.0.0/d8'), '--min-api', '26', '--lib',
                            str(android_jar), '--output', str(dex),
                            *map(str, sorted(app.rglob('*.class')))], check=True)
            if not (dex / 'classes.dex').is_file():
                raise RuntimeError('DEX output missing')
            print('All Android production sources compiled and converted to DEX; no APK built.')


if __name__ == '__main__':
    main()
