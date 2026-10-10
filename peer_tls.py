"""Stable private TLS identity for paired devices using an existing LAN."""
from __future__ import annotations

import datetime
import hashlib
import ipaddress
from pathlib import Path
import re
import shutil
import ssl
import subprocess
import tempfile


def _certificate(data):
    match = re.search(rb'-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----', data, re.S)
    if not match:
        raise ValueError('Local TLS identity has no certificate')
    return match.group().decode('ascii')


def fingerprint(cert_file):
    return hashlib.sha256(ssl.PEM_cert_to_DER_cert(_certificate(Path(cert_file).read_bytes()))).hexdigest()


def ensure_tls(secrets_dir, device_id, hosts=()):
    """Create once, publish one atomic cert/key file, and return its pinned identity."""
    from peer_platform import SecureRoot, make_private_directory
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', device_id):
        raise ValueError('Invalid device identity')
    root = make_private_directory(secrets_dir)
    secure = SecureRoot(root)
    identity = secure.path('peer-identity.pem')
    if not identity.exists():
        names = ['localhost']
        for host in hosts:
            try:
                names.append(str(ipaddress.ip_address(host)))
            except ValueError:
                if not re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?', host):
                    raise ValueError('Invalid certificate hostname')
                names.append(host)
        names = list(dict.fromkeys(names + ['127.0.0.1', '::1']))
        try:
            from cryptography import x509
            from cryptography.hazmat.primitives import hashes, serialization
            from cryptography.hazmat.primitives.asymmetric import ec
            from cryptography.x509.oid import NameOID
        except ImportError:
            x509 = None
        if x509:
            key = ec.generate_private_key(ec.SECP256R1())
            subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'Syncslop-' + device_id)])
            alternatives = []
            for name in names:
                try:
                    alternatives.append(x509.IPAddress(ipaddress.ip_address(name)))
                except ValueError:
                    alternatives.append(x509.DNSName(name))
            now = datetime.datetime.now(datetime.timezone.utc)
            cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
                    .public_key(key.public_key()).serial_number(x509.random_serial_number())
                    .not_valid_before(now - datetime.timedelta(minutes=5))
                    .not_valid_after(now + datetime.timedelta(days=3650))
                    .add_extension(x509.SubjectAlternativeName(alternatives), critical=False)
                    .sign(key, hashes.SHA256()))
            data = cert.public_bytes(serialization.Encoding.PEM) + key.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption())
        else:
            openssl = shutil.which('openssl')
            if not openssl:
                raise RuntimeError('LAN connections need the TLS runtime in the Syncslop installer')
            with tempfile.TemporaryDirectory(prefix='tls-', dir=root) as temporary:
                key_file, cert_file = Path(temporary) / 'key.pem', Path(temporary) / 'cert.pem'
                san = []
                for name in names:
                    try:
                        ipaddress.ip_address(name)
                        san.append('IP:' + name)
                    except ValueError:
                        san.append('DNS:' + name)
                subprocess.run([openssl, 'req', '-x509', '-newkey', 'rsa:2048', '-nodes',
                    '-days', '3650', '-subj', '/CN=Syncslop-' + device_id,
                    '-addext', 'subjectAltName=' + ','.join(san),
                    '-keyout', str(key_file), '-out', str(cert_file)], check=True,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
                data = cert_file.read_bytes() + key_file.read_bytes()
        secure.atomic_write(identity.name, data)
        if identity.stat().st_mode & 0o077 and __import__('os').name != 'nt':
            identity.chmod(0o600)
    # Fail closed if a retained identity has been corrupted; do not replace the
    # identity behind previously paired devices' certificate pins.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(identity, identity)
    return {'cert_file': str(identity), 'key_file': str(identity),
            'tls_fingerprint': fingerprint(identity)}
