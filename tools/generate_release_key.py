#!/usr/bin/env python3
"""Create a new external RSA signing identity and its public JSON trust record."""
import argparse
import json
from pathlib import Path
import re
import subprocess


def public_json(private_key):
    text = subprocess.check_output(['openssl', 'rsa', '-in', str(private_key), '-noout', '-text'], text=True, stderr=subprocess.DEVNULL)
    match = re.search(r'modulus:\s*(.*?)publicExponent:\s*(\d+)', text, re.DOTALL)
    if not match:
        raise ValueError('Expected an RSA signing key')
    return {'n': re.sub(r'[^0-9a-fA-F]', '', match[1]).lstrip('0'), 'e': int(match[2])}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--private-key', type=Path, required=True)
    parser.add_argument('--public-key', type=Path, required=True)
    args = parser.parse_args()
    source = Path(__file__).resolve().parents[1]
    if args.private_key.resolve().is_relative_to(source):
        parser.error('Keep the private signing key outside the source tree')
    if args.private_key.exists() or args.public_key.exists():
        parser.error('Refusing to replace an existing signing identity or public key')
    args.private_key.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    args.public_key.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(['openssl', 'genpkey', '-algorithm', 'RSA', '-pkeyopt', 'rsa_keygen_bits:3072',
                    '-out', str(args.private_key)], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    args.private_key.chmod(0o600)
    args.public_key.write_text(json.dumps(public_json(args.private_key)) + '\n')
    print(json.dumps({'public_key': str(args.public_key), 'algorithm': 'RSA-3072 / SHA-256'}))


if __name__ == '__main__':
    main()
