#!/usr/bin/env python3
"""Run isolated Headscale enrollment against the exact official binary pin.

The temporary server listens only on loopback. No installed VPN, service,
device credentials, or production registration is changed.
"""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))


def main():
    import network_setup as network
    if os.name == 'nt':
        raise SystemExit('The isolated official Headscale host proof runs on Linux')
    architecture = network._arch()
    name = 'headscale_' + network.HEADSCALE_VERSION + '_linux_' + architecture
    url = ('https://github.com/juanfont/headscale/releases/download/v'
           + network.HEADSCALE_VERSION + '/' + name)
    body = network._download_verified(url, network.HEADSCALE_SHA256[architecture])
    with tempfile.TemporaryDirectory(prefix='syncslop-enrollment-proof-') as temporary:
        binary = Path(temporary) / 'headscale'
        binary.write_bytes(body)
        binary.chmod(0o700)
        environment = {**os.environ, 'HEADSCALE_TEST_BINARY': str(binary)}
        # Generated fixtures belong to the actual test process. Production
        # caller exports are tested separately with explicit fixture identities.
        for name in ('SUDO_UID', 'SUDO_GID', 'SUDO_USER', 'PKEXEC_UID'):
            environment.pop(name, None)
        return subprocess.run([sys.executable, '-m', 'unittest', 'tests.test_peer_network', '-q'],
            cwd=SOURCE, env=environment).returncode


if __name__ == '__main__':
    raise SystemExit(main())
