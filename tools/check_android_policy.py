#!/usr/bin/env python3
"""Compile and run the Android update consent policy without a device."""
from pathlib import Path
import hashlib
import subprocess
import tempfile


def main():
    root = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory(prefix='syncslop-policy-') as temporary:
        directory = Path(temporary)
        apk = directory / 'fixture.apk'
        apk.write_bytes(b'public synthetic APK payload')
        certificate = directory / 'synthetic.der'
        certificate.write_bytes(b'public synthetic certificate identity')
        subprocess.run(['javac', '--release', '8', '-d', temporary,
            str(root / 'android/src/dev/syncslop/reporter/UpdatePolicy.java'),
            str(root / 'android/src/dev/syncslop/reporter/UpdateChoice.java'),
            str(root / 'tests/android/VerifyUpdatePolicy.java'),
            str(root / 'tests/android/VerifyUpdateChoice.java')], check=True)
        subprocess.run(['java', '-cp', temporary, 'dev.syncslop.reporter.VerifyUpdatePolicy',
            str(apk), '2', '1', 'dev.syncslop.reporter', hashlib.sha256(apk.read_bytes()).hexdigest(),
            str(certificate), str(certificate)], check=True)
        subprocess.run(['java', '-cp', temporary, 'dev.syncslop.reporter.VerifyUpdateChoice'], check=True)


if __name__ == '__main__':
    main()
