#!/usr/bin/env python3
"""Check one-code pairing in a real browser with two disposable installed apps.

Covers the honest waiting state, an unreachable device, retry and connection.
Needs Chromium and a playwright-core module; it opens no personal state.
"""
import argparse
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tests.test_peer_app import AppFixture  # noqa: E402


def ticket(device):
    status, value, _ = device.request('POST', '/api/ticket', {}, direct=True, cookie=False)
    assert status == 200
    return value['url']


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--playwright-module', required=True)
    parser.add_argument('--browser', default='/usr/bin/chromium')
    parser.add_argument('--output-dir', default='')
    args = parser.parse_args()
    if args.output_dir:
        Path(args.output_dir).mkdir(parents=True, exist_ok=True)
    fixture = AppFixture()
    fixture.setUp()
    try:
        first, second = fixture.device('phone'), fixture.device('computer')
        node = subprocess.Popen(['node', str(ROOT / 'tests/browser/verify_pairing.cjs'), args.playwright_module,
                                 args.browser, args.output_dir, ticket(first), ticket(second)],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        for line in node.stdout:
            command = line.strip()
            if command == 'stop-first':
                first.cli('stop')
            elif command == 'start-first':
                first.cli('start')
            else:
                continue
            node.stdin.write('ok\n')
            node.stdin.flush()
        assert node.wait(timeout=30) == 0, 'Browser check failed'
    finally:
        fixture.tearDown()
    print('One-code pairing verified in the browser')


if __name__ == '__main__':
    main()
