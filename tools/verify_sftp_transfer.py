#!/usr/bin/env python3
"""Verify real SFTP, queue publication and acknowledgements in a temporary chroot.

Requires Linux root and installed OpenSSH tools. Starts only a loopback daemon
on an ephemeral port. Does not edit accounts, SSH configuration or known_hosts.
"""
import json
import os
from pathlib import Path
import pwd
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import time

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))
from bridge_client import Client, ClientError
from queue_worker import Queue, digest


def main():
    if os.geteuid() != 0:
        raise SystemExit('This isolated chroot check requires root; ordinary source tests do not.')
    tools = {name: shutil.which(name) for name in ('sshd', 'ssh-keygen', 'sftp')}
    if not all(tools.values()):
        raise SystemExit('Install OpenSSH server and client to run this optional check.')
    # OpenSSH requires every chroot ancestor to be root-owned and non-writable
    # by other users. The usual shared temporary directory does not qualify.
    with tempfile.TemporaryDirectory(prefix='syncslop-sftp-proof-', dir='/run') as temporary, \
            tempfile.TemporaryDirectory(prefix='syncslop-sftp-client-') as client_temporary:
        root = Path(temporary)
        jail = root / 'jail'
        jail.mkdir(mode=0o755)
        queue = Queue(jail / 'queue', shared_gid=os.getgid())
        queue.init()
        for name in ('host', 'client', 'wrong-host'):
            subprocess.run([tools['ssh-keygen'], '-q', '-t', 'ed25519', '-N', '', '-f', str(root / name)], check=True)
        (root / 'authorized_keys').write_bytes((root / 'client.pub').read_bytes())
        (root / 'authorized_keys').chmod(0o600)
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0))
            port = probe.getsockname()[1]
        user = pwd.getpwuid(os.getuid()).pw_name
        config = '\n'.join([
            'Port ' + str(port), 'ListenAddress 127.0.0.1', 'HostKey ' + str(root / 'host'),
            'PidFile ' + str(root / 'sshd.pid'), 'AuthorizedKeysFile ' + str(root / 'authorized_keys'),
            'AllowUsers ' + user, 'PermitRootLogin prohibit-password', 'PubkeyAuthentication yes',
            'PasswordAuthentication no', 'KbdInteractiveAuthentication no', 'UsePAM yes',
            'AuthenticationMethods publickey', 'StrictModes yes', 'LogLevel ERROR',
            'ChrootDirectory ' + str(jail), 'ForceCommand internal-sftp', 'Subsystem sftp internal-sftp', ''])
        (root / 'sshd_config').write_text(config)
        subprocess.run([tools['sshd'], '-t', '-f', str(root / 'sshd_config')], check=True)
        known = root / 'known_hosts'
        def trust(name):
            known.write_text('[127.0.0.1]:' + str(port) + ' ' + (root / (name + '.pub')).read_text())
        trust('host')
        # The runtime directory may be mounted noexec; keep the client wrapper
        # on the normal executable temporary filesystem, outside the chroot.
        wrappers = Path(client_temporary) / 'bin'
        wrappers.mkdir()
        options = [tools['sftp'], '-F', '/dev/null', '-P', str(port), '-o', 'UserKnownHostsFile=' + str(known),
                   '-o', 'GlobalKnownHostsFile=/dev/null', '-o', 'StrictHostKeyChecking=yes',
                   '-o', 'ControlMaster=no', '-o', 'ControlPath=none']
        (wrappers / 'sftp').write_text('#!/bin/sh\nexec ' + shlex.join(options) + ' "$@"\n')
        (wrappers / 'sftp').chmod(0o700)
        old_path = os.environ['PATH']
        daemon = None
        with open(root / 'sshd.log', 'w+') as log:
            try:
                daemon = subprocess.Popen([tools['sshd'], '-D', '-e', '-f', str(root / 'sshd_config')],
                                          stdout=log, stderr=log)
                deadline = time.monotonic() + 5
                while True:
                    try:
                        with socket.create_connection(('127.0.0.1', port), timeout=.2):
                            break
                    except OSError:
                        if daemon.poll() is not None or time.monotonic() >= deadline:
                            raise RuntimeError('The isolated SFTP daemon did not start')
                        time.sleep(.05)
                os.environ['PATH'] = str(wrappers) + os.pathsep + old_path
                client = Client('127.0.0.1', user, root / 'client')
                client.sftp(['ls /queue/incoming'])
                source = root / 'source.txt'
                source.write_bytes(b'actual isolated SFTP transfer\n' * 100)
                manifest = client.send('laptop', 'phone', source, 'documents/transfer.txt')
                assert queue.process() == []
                assert queue.status()[0]['state'] == 'ready'
                assert (queue.objects / (manifest['id'] + '.blob')).exists()
                result = client.receive('phone', root / 'destination')
                assert result['received_files'] == result['acknowledged_files'] == 1
                assert digest(root / 'destination/documents/transfer.txt') == digest(source)
                assert source.exists(), 'Transfer removed the source file'
                assert queue.process() == []
                assert queue.status()[0]['state'] == 'acknowledged'
                assert not (queue.objects / (manifest['id'] + '.blob')).exists()
                trust('wrong-host')
                try:
                    client.sftp(['ls /queue/incoming'])
                except ClientError:
                    pass
                else:
                    raise AssertionError('A different SSH host identity was accepted')
                print(json.dumps({'passed': True, 'real_sftp': True, 'remote_queue_path': '/queue',
                                  'sha256_verified': True, 'acknowledgement_cleanup': True,
                                  'source_preserved': True, 'changed_host_rejected': True}, indent=2))
            except Exception:
                log.flush()
                log.seek(0)
                print('Isolated test daemon diagnostic: ' + log.read()[-2000:], file=sys.stderr)
                raise
            finally:
                os.environ['PATH'] = old_path
                if daemon:
                    daemon.terminate()
                    try:
                        daemon.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        daemon.kill()
                        daemon.wait()


if __name__ == '__main__':
    main()
