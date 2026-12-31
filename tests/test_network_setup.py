"""Rerunnable executable-boundary and real official Headscale verification.

HEADSCALE_TEST_BINARY=/private/tmp/headscale python3 -m unittest tests.test_network_setup
enables the offline config test and a completely isolated loopback API server.
No tests read installed credentials, install a package, or touch system services.
"""
from dataclasses import replace
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import network_setup as n


def overlay(n):
    return str(ipaddress.ip_network('100.64.0.0/10').network_address + n)


FAKE_CLIENT = r'''#!PYTHON
import json,pathlib,sys,ipaddress
def overlay(n):return str(ipaddress.ip_network("100.64.0.0/10").network_address+n)
root=pathlib.Path(__file__).parent
state=json.loads((root/'fake-state.json').read_text())
args=sys.argv[1:]
with (root/'calls.jsonl').open('a') as f:f.write(json.dumps(args)+'\n')
if args==['status','--json']:
 print(json.dumps({'BackendState':state['state'],'TailscaleIPs':state.get('ips',[]),'Peer':{'peer-a':{'HostName':'peer-a','DNSName':'peer-a.syncslop.internal.','TailscaleIPs':[overlay(13)],'Online':False,'Active':False}}}))
elif args==['debug','prefs']:
 if state.get('hide_prefs'):sys.exit(1)
 print(json.dumps({'ControlURL':state.get('server',''),'Persist':{'PrivateKey':'never-expose-private-test-value'}}))
elif args==['login','--help']:
 print('--login-server --auth-key node authorization key; if it begins with file:, read a file --timeout --unattended')
elif args[0]=='login':
 state['server']=next(a.split('=',1)[1] for a in args if a.startswith('--login-server='))
 auth=next((a for a in args if a.startswith('--auth-key=')),'')
 if auth:
  assert auth.startswith('--auth-key=file:')
  secret=pathlib.Path(auth.split('file:',1)[1]).read_text().strip()
  assert secret and secret not in ' '.join(args)
  if state.get('fail_login'):
   print(secret,file=sys.stderr);sys.exit(1)
  state['state']='Running';state['ips']=[overlay(12),'fd7a:115c:a1e0::2']
 else:
  state['state']='NeedsLogin';state['ips']=[]
  print(state['server']+'/register/local-private-auth-id')
 (root/'fake-state.json').write_text(json.dumps(state))
else:
 sys.exit(1)
'''


class Probe:
    def __init__(self, reachable=True):
        self.reachable = reachable
        self.calls = []
    def dns(self, host):
        return ['8.8.8.8']
    def tls(self, url):
        return self.reachable
    def port_free(self, port):
        return True
    def http(self, url, **kw):
        self.calls.append((url, kw))
        return {'code': 200 if self.reachable else 0, 'body': b'{}'}


class APIProbe(Probe):
    def __init__(self):
        super().__init__()
        self.users = []
        self.key = 'hskey-auth-test-private-value'
    def http(self, url, **kw):
        self.calls.append((url, kw))
        method, value = kw.get('method', 'GET'), kw.get('value')
        if '/user' in url:
            if method == 'POST':
                self.users.append({'id': '1', 'name': value['name']})
                body = {'user': self.users[-1]}
            else:
                body = {'users': self.users}
        elif url.endswith('/preauthkey/expire'):
            body = {}
        elif url.endswith('/preauthkey'):
            body = {'preAuthKey': {'id': '2', 'key': self.key, 'expiration': value['expiration']}}
        elif url.endswith('/auth/register'):
            body = {'node': {'id': '3', 'name': 'peer-a', 'ipAddresses': [overlay(13)]}}
        else:
            body = {}
        return {'code': 200, 'body': json.dumps(body).encode()}


class RecordingRunner(n.CommandRunner):
    def __init__(self, privileged=True):
        self.commands = []
        self.is_privileged = privileged
    def run(self, argv, **kw):
        self.commands.append(list(map(str, argv)))
        return super().run(argv, **kw)
    def privileged(self):
        return self.is_privileged


@unittest.skipIf(os.name == 'nt', 'POSIX fake executable tests; native Windows CLI is checked separately.')
class NetworkTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.client = self.root / 'tailscale'
        self.client.write_text(FAKE_CLIENT.replace('PYTHON', sys.executable))
        self.client.chmod(0o700)
        self.write_state('NeedsLogin')
        self.runner = RecordingRunner()
        self.probe = Probe()
        self.cfg = n.NetworkConfig(state_dir=self.root / 'private', tailscale_binary=str(self.client))
    def tearDown(self):
        self.temp.cleanup()
    def write_state(self, state, server='', **extra):
        (self.root / 'fake-state.json').write_text(json.dumps({'state': state, 'server': server, **extra}))
    def calls(self):
        path = self.root / 'calls.jsonl'
        return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []
    def connect(self, **kw):
        return replace(self.cfg, choice='connect', server_url='https://headscale.example.com', allow_login=True, **kw)
    def private_key(self, name='key', key='hskey-auth-fixture-private-value'):
        path = self.root / name
        path.write_text(key + '\n'); path.chmod(0o600)
        return path

    def test_existing_is_inspect_only_and_private_prefs_are_filtered(self):
        self.write_state('Running', 'https://headscale.example.com', ips=[overlay(12)])
        cfg = replace(self.cfg, endpoint_urls=('http://127.0.0.1:8787/health',))
        before = (self.root / 'fake-state.json').read_bytes()
        plan = n.plan_network(cfg, self.runner, self.probe)
        self.assertFalse((self.root / 'private').exists(), 'planning must be read-only')
        result = n.apply_network(plan, self.runner, self.probe)
        self.assertEqual(result['phase'], 'ready')
        self.assertEqual((self.root / 'fake-state.json').read_bytes(), before)
        self.assertTrue(all(x in (['status', '--json'], ['debug', 'prefs']) for x in self.calls()))
        self.assertNotIn('never-expose', json.dumps([plan, result]))
        self.assertEqual(result['status']['peers'][0]['addresses'], [overlay(13)])

    def test_existing_lan_http_checks_actual_endpoint(self):
        from http.server import HTTPServer, BaseHTTPRequestHandler
        import threading
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200); self.end_headers(); self.wfile.write(b'healthy')
            def log_message(self, *args):
                pass
        server = HTTPServer(('127.0.0.1', 0), Handler)
        worker = threading.Thread(target=server.serve_forever, daemon=True); worker.start()
        try:
            cfg = replace(self.cfg, endpoint_urls=(f'http://127.0.0.1:{server.server_port}/health',))
            result = n.repair_network(cfg, self.runner)
            self.assertEqual(result['phase'], 'ready')
            server.shutdown(); worker.join(); server.server_close()
            self.assertEqual(n.network_status(cfg, self.runner)['endpoint_health'][0]['reachable'], False)
        finally:
            server.server_close()

    def test_inspect_then_connect_reuses_private_setup_without_reasking(self):
        first = n.repair_network(self.cfg, self.runner, self.probe)
        self.assertEqual(first['phase'], 'waiting_network')
        cfg = self.connect(auth_key_file=self.private_key())
        self.assertEqual(n.repair_network(cfg, self.runner, self.probe)['phase'], 'ready')
        cfg = replace(cfg, endpoint_urls=('http://127.0.0.1:8787/health',))
        self.assertEqual(n.repair_network(cfg, self.runner, self.probe)['phase'], 'ready')

    def test_encoded_powershell_quotes_paths_without_shell_interpolation(self):
        import base64
        path = "C:\\Users\\Example's Folder\\installer.msi"
        script = '$p=' + n._ps_path(path) + '; Get-AuthenticodeSignature -LiteralPath $p'
        argv = n._powershell_argv(script)
        self.assertEqual(argv[-2], '-EncodedCommand')
        self.assertEqual(base64.b64decode(argv[-1]).decode('utf-16-le'), script)
        self.assertIn("Example''s", script)

    def test_login_reads_file_at_real_executable_boundary_and_rerun_does_not_login(self):
        key = self.private_key()
        cfg = self.connect(auth_key_file=key)
        result = n.repair_network(cfg, self.runner, self.probe)
        self.assertEqual(result['phase'], 'ready')
        logins = [x for x in self.calls() if x[0] == 'login' and '--help' not in x]
        self.assertEqual(len(logins), 1)
        self.assertIn('--login-server=https://headscale.example.com', logins[0])
        self.assertIn('--auth-key=file:' + str(key), logins[0])
        self.assertNotIn(key.read_text().strip(), ' '.join(logins[0]))
        self.assertTrue(any(item.startswith('--timeout=') for item in logins[0]), 'login cannot wait forever')
        again = n.repair_network(cfg, self.runner, self.probe)
        self.assertEqual(again['phase'], 'ready')
        self.assertEqual(len([x for x in self.calls() if x[0] == 'login' and '--help' not in x]), 1)
        self.assertNotIn(key.read_text().strip(), json.dumps(result))
        self.assertNotIn(key.read_text().strip(), (self.root / 'private/progress.json').read_text())

    def test_native_windows_argument_generation_uses_client_not_wsl(self):
        key = self.private_key()
        cfg = self.connect(auth_key_file=key, platform='windows', unattended=True)
        result = n.repair_network(cfg, self.runner, self.probe)
        self.assertEqual(result['phase'], 'ready')
        command = next(x for x in self.runner.commands if 'login' in x and '--help' not in x)
        self.assertEqual(command[0], str(self.client))
        self.assertIn('--unattended=true', command)
        self.assertIn('--auth-key=file:' + str(key), command)
        self.assertNotIn('wsl', ' '.join(command).lower())

    def test_failed_login_never_exposes_secret_and_keeps_progress(self):
        key = self.private_key()
        self.write_state('NeedsLogin', fail_login=True)
        result = n.repair_network(self.connect(auth_key_file=key), self.runner, self.probe)
        self.assertEqual(result['phase'], 'failed')
        self.assertNotIn(key.read_text().strip(), json.dumps(result))
        self.assertNotIn(key.read_text().strip(), (self.root / 'private/progress.json').read_text())
        self.assertTrue(key.exists())

    def test_different_server_requires_explicit_account_switch(self):
        self.write_state('Running', 'https://other.example.com', ips=[overlay(12)])
        cfg = self.connect(auth_key_file=self.private_key())
        plan = n.plan_network(cfg, self.runner, self.probe)
        self.assertIn('existing_login', [x['kind'] for x in plan['blockers']])
        result = n.apply_network(plan, self.runner, self.probe)
        self.assertEqual(result['phase'], 'blocked')
        self.assertFalse(any(x[0] == 'login' for x in self.calls()))
        self.assertEqual(n.repair_network(replace(cfg, replace_existing_login=True), self.runner, self.probe)['phase'], 'ready')

    def test_uninspectable_running_server_does_not_silently_switch_accounts(self):
        self.write_state('Running', 'https://other.example.com', ips=[overlay(12)], hide_prefs=True)
        cfg = self.connect(auth_key_file=self.private_key())
        plan = n.plan_network(cfg, self.runner, self.probe)
        self.assertIn('control_server_unknown', {x['kind'] for x in plan['blockers']})
        self.assertEqual(n.apply_network(plan, self.runner, self.probe)['phase'], 'blocked')
        self.assertFalse(any(x[0] == 'login' for x in self.calls()))

    def test_owned_local_host_repairs_expired_api_key_without_disclosing_it(self):
        cfg = self.host_config(); normalized = n._config(cfg)
        paths = n._host_paths(normalized)
        paths['binary'].parent.mkdir(parents=True)
        paths['binary'].write_text('#!' + sys.executable + '\nimport json; print(json.dumps("renewed-fixture-admin-value"))\n')
        paths['binary'].chmod(0o700)
        root = n._private_dir(cfg.state_dir)
        old = n.store_secret(root, 'api-key', 'expired-fixture-admin-value')
        class ExpiredProbe(APIProbe):
            def http(self, url, **kw):
                if kw.get('headers', {}).get('Authorization') == 'Bearer expired-fixture-admin-value':
                    return {'code': 401, 'body': b'private error body'}
                return super().http(url, **kw)
        probe = ExpiredProbe()
        n._bootstrap_host(normalized, self.runner, probe, root)
        self.assertEqual(n.read_secret_file(old), 'renewed-fixture-admin-value')
        self.assertEqual(len(probe.users), 1)
        self.assertEqual(n._load(root / 'server.json')['user_id'], '1')
        self.assertNotIn('renewed-fixture-admin-value', (root / 'server.json').read_text())
        self.assertFalse(any('fixture-admin-value' in ' '.join(x) for x in self.runner.commands))

    def test_control_outage_preserves_running_cached_peers_without_login(self):
        self.write_state('Running', 'https://headscale.example.com', ips=[overlay(12)])
        cfg = self.connect()
        result = n.repair_network(cfg, self.runner, Probe(reachable=False))
        self.assertEqual(result['phase'], 'ready')
        self.assertFalse(result['status']['control_reachable'])
        self.assertTrue(result['status']['cached_peer_addresses_usable'])
        self.assertFalse(any(x[0] == 'login' for x in self.calls()))

    def test_browser_action_is_private_and_reruns_preserve_same_registration(self):
        cfg = self.connect()
        first = n.repair_network(cfg, self.runner, self.probe)
        second = n.repair_network(cfg, self.runner, self.probe)
        self.assertEqual(first['phase'], 'waiting_local_action')
        self.assertEqual(first['actions'], second['actions'])
        self.assertNotIn('local-private-auth-id', json.dumps(first))
        action = n.read_action(cfg.state_dir, first['actions'][0]['token'])
        self.assertEqual(action['auth_url'], cfg.server_url + '/register/local-private-auth-id')
        self.assertEqual(len([x for x in self.calls() if x[0] == 'login']), 1)
        self.write_state('Running', cfg.server_url, ips=[overlay(12)])
        self.assertEqual(n.repair_network(cfg, self.runner, self.probe)['phase'], 'ready')

    def test_android_handoff_requires_local_consent_and_verifiable_peer(self):
        cfg = self.connect(platform='android', endpoint_urls=('http://127.0.0.1:8787/health',))
        first = n.repair_network(cfg, self.runner, self.probe)
        self.assertEqual(first['phase'], 'waiting_local_action')
        token = first['actions'][0]['token']
        payload = n.read_action(cfg.state_dir, token)
        self.assertEqual(payload['package'], 'com.tailscale.ipn')
        self.assertTrue(payload['requires_local_vpn_consent'])
        with self.assertRaises(n.NetworkSetupError):
            n.complete_android_handoff(cfg, token, vpn_consent_confirmed=False, server_confirmed=True, probe=self.probe)
        with self.assertRaises(n.NetworkSetupError):
            n.complete_android_handoff(cfg, token, vpn_consent_confirmed=True, server_confirmed=True, probe=Probe(False))
        self.assertEqual(n.complete_android_handoff(cfg, token, vpn_consent_confirmed=True, server_confirmed=True, probe=self.probe)['phase'], 'ready')
        self.assertEqual(n.repair_network(cfg, self.runner, self.probe)['phase'], 'ready')
        self.assertEqual(self.calls(), [])

    def test_planned_host_refuses_windows_and_unconfirmed_dns_or_ports(self):
        cfg = replace(self.cfg, choice='host', platform='windows', server_url='https://headscale.example.com', allow_host=True)
        plan = n.plan_network(cfg, self.runner, self.probe)
        kinds = {x['kind'] for x in plan['blockers']}
        self.assertIn('linux_host_required', kinds)
        self.assertIn('public_address_required', kinds)
        self.assertIn('public_ports_required', kinds)
        self.assertFalse((self.root / 'private').exists())

    def host_config(self):
        system = self.root / 'system'
        (system / 'run/systemd/system').mkdir(parents=True)
        return replace(self.cfg, choice='host', server_url='https://headscale.example.com', platform='linux',
                       allow_host=True, host_root=self.root / 'host', system_root=system,
                       public_ip='8.8.8.8', https_mode='existing', proxy_confirmed=True)

    def test_unowned_host_files_and_external_edits_are_detected_before_mutation(self):
        cfg = self.host_config()
        path = Path(n.render_host_files(cfg).keys().__iter__().__next__())
        path.parent.mkdir(parents=True); path.write_text('user managed config\n')
        plan = n.plan_network(cfg, self.runner, self.probe)
        self.assertIn('unowned_path', {x['kind'] for x in plan['blockers']})
        result = n.apply_network(plan, self.runner, self.probe)
        self.assertEqual(result['phase'], 'blocked')
        self.assertEqual(path.read_text(), 'user managed config\n')
        path.unlink()
        normalized = n._config(cfg)
        with n._lock(cfg.state_dir, self.runner) as root:
            manifest = {'config': normalized, 'files': {}, 'identity': n._identity(normalized)}
            n._owned_write(path, 'managed\n', normalized, manifest, root)
        path.write_text('outside edit\n')
        plan = n.plan_network(cfg, self.runner, self.probe)
        self.assertIn('edited_owned_path', {x['kind'] for x in plan['blockers']})
        with self.assertRaises(n.NetworkSetupError):
            n.rollback_network(cfg.state_dir, self.runner)
        self.assertEqual(path.read_text(), 'outside edit\n')

    def test_existing_nonempty_installation_directory_permissions_are_preserved(self):
        cfg = self.host_config(); root = Path(cfg.host_root)
        root.mkdir(mode=0o700); (root / 'private.note').write_text('user-owned directory')
        result = n.apply_network(n.plan_network(cfg, self.runner, self.probe), self.runner, self.probe)
        self.assertEqual(result['phase'], 'blocked')
        self.assertIn('unowned_directory', {x['kind'] for x in result['actions']})
        self.assertEqual(root.stat().st_mode & 0o777, 0o700)
        self.assertEqual((root / 'private.note').read_text(), 'user-owned directory')

    def test_owned_updates_backup_actual_before_bytes_and_rollback_preserves_private_data(self):
        cfg = self.host_config(); normalized = n._config(cfg)
        path = n._host_paths(normalized)['config']
        with n._lock(cfg.state_dir, self.runner) as root:
            manifest = {'config': normalized, 'files': {}, 'identity': n._identity(normalized)}
            n._owned_write(path, 'before\n', normalized, manifest, root)
            n._owned_write(path, 'after\n', normalized, manifest, root)
            backups = manifest['files'][str(path)]['backups']
            self.assertEqual(Path(backups[0]).read_bytes(), b'before\n')
            private = n.store_secret(root, 'api-key', 'fixture-private-admin-value')
            data = n._host_paths(normalized)['data'];data.mkdir(parents=True)
            (data / 'db.sqlite').write_bytes(b'persistent headscale data')
        result = n.rollback_network(cfg.state_dir, self.runner)
        self.assertEqual(result['phase'], 'rolled_back')
        self.assertFalse(path.exists())
        self.assertEqual(Path(private).read_text().strip(), 'fixture-private-admin-value')
        self.assertEqual((data / 'db.sqlite').read_bytes(), b'persistent headscale data')
        self.assertEqual(Path(backups[0]).read_bytes(), b'before\n')

    def test_crash_after_journal_before_write_resumes(self):
        cfg = self.host_config(); normalized = n._config(cfg)
        path = n._host_paths(normalized)['config']
        with n._lock(cfg.state_dir, self.runner) as root:
            manifest = {'config': normalized, 'files': {}, 'identity': n._identity(normalized)}
            n._owned_write(path, 'one\n', normalized, manifest, root)
            actual_atomic = n._atomic
            def crash(target, *a, **kw):
                if Path(target) == path:
                    raise OSError('injected crash')
                return actual_atomic(target, *a, **kw)
            with patch.object(n, '_atomic', side_effect=crash):
                with self.assertRaises(OSError):
                    n._owned_write(path, 'two\n', normalized, manifest, root)
            self.assertEqual(path.read_bytes(), b'one\n')
            saved = n._load(root / 'manifest.json')
            n._owned_write(path, 'two\n', normalized, saved, root)
            self.assertEqual(path.read_bytes(), b'two\n')

    def test_checksum_failure_prevents_execution_and_write(self):
        import io
        with patch.object(n.request, 'urlopen', return_value=io.BytesIO(b'altered payload')):
            with self.assertRaisesRegex(n.NetworkSetupError, 'checksum'):
                n._download_verified('https://example.com/release', '0' * 64)

    def test_private_files_permissions_and_symlink_rejection(self):
        path = self.private_key(); path.chmod(0o644)
        with self.assertRaisesRegex(n.NetworkSetupError, '0600'):
            n.read_secret_file(path)
        symlink = self.root / 'linked'; symlink.symlink_to(path)
        with self.assertRaisesRegex(n.NetworkSetupError, 'symbolic'):
            n.store_secret(symlink, 'api-key', 'private-value')
        private = n.store_secret(self.root / 'private', 'auth-key', 'private-value')
        self.assertEqual(Path(private).stat().st_mode & 0o777, 0o600)
        self.assertEqual(Path(private).parent.stat().st_mode & 0o777, 0o700)

    def test_concurrent_setup_is_rejected(self):
        with n._lock(self.cfg.state_dir, self.runner):
            result = subprocess.run([sys.executable, '-c',
                'import network_setup as n,sys;\nwith n._lock(sys.argv[1],n.CommandRunner()): pass', str(self.cfg.state_dir)],
                capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('already running', result.stderr)

    @unittest.skipUnless(os.name != 'nt' and os.geteuid() == 0, 'Verifies sudo-user ownership with temporary generated files only.')
    def test_elevated_resume_preserves_original_users_private_files(self):
        sudo_uid = 23456
        # This ownership fixture represents a previous user invocation. It is
        # unrelated to installed accounts, credentials, or home directories.
        state = self.root / 'sudo-state'; state.mkdir(mode=0o700);os.chown(state, sudo_uid, -1)
        with patch.dict(os.environ, {'SUDO_UID': str(sudo_uid)}):
            with n._lock(state, self.runner):
                key = n.store_secret(state, 'api-key', 'fixture-private-value')
                n._save(state / 'progress.json', {'phase': 'ready'})
            self.assertEqual(n.read_secret_file(key), 'fixture-private-value')
        for name in ('setup.lock', 'api-key.secret', 'progress.json'):
            self.assertEqual((state / name).stat().st_uid, sudo_uid)

    def test_plan_identity_cannot_be_changed_after_inspection(self):
        plan = n.plan_network(self.connect(), self.runner, self.probe)
        plan['config']['server_url'] = 'https://other.example.com'
        with self.assertRaisesRegex(n.NetworkSetupError, 'configuration'):
            n.apply_network(plan, self.runner, self.probe)

    def test_public_host_health_must_match_managed_server_identity(self):
        cfg = n._config(self.host_config())
        class WrongIdentity(Probe):
            def http(self, url, **kw):
                if '/key?' in url:
                    return {'code': 200, 'body': json.dumps({'publicKey': 'public-a' if url.startswith('https:') else 'public-b'}).encode()}
                return {'code': 200, 'body': b'{}'}
        with self.assertRaisesRegex(n.NetworkSetupError, 'identity'):
            n._verify_public_host(cfg, WrongIdentity())


class HeadscaleAPITests(unittest.TestCase):
    def test_current_official_endpoints_and_private_key_response(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            api_key = n.store_secret(root, 'api-key', 'fixture-admin-value')
            probe = APIProbe()
            api = n.HeadscaleAPI('https://headscale.example.com', api_key, probe=probe)
            with self.assertRaisesRegex(n.NetworkSetupError, 'does not exist'):
                api.ensure_user('syncslop')
            user = api.ensure_user('syncslop', create=True)
            self.assertEqual(api.ensure_user('syncslop', create=True), user)
            self.assertEqual(len(probe.users), 1)
            enrollment = api.create_enrollment(user['id'], root / 'enrollment.secret')
            self.assertNotIn(probe.key, json.dumps(enrollment))
            self.assertEqual(n.read_secret_file(enrollment['private_file']), probe.key)
            with self.assertRaises(n.NetworkSetupError):
                api.create_enrollment(user['id'], root / 'enrollment.secret')
            payload = next(kw['value'] for url, kw in probe.calls if url.endswith('/preauthkey'))
            self.assertEqual(payload['user'], '1')
            self.assertFalse(payload['reusable']); self.assertFalse(payload['ephemeral'])
            auth = n.store_secret(root, 'auth-id', 'local-auth-id-value')
            node = api.pair_pending('1', auth)
            self.assertEqual(node['addresses'], [overlay(13)])
            self.assertEqual(api.expire_enrollment(enrollment['id']), {'expired': '2'})
            self.assertTrue(any(url.endswith('/api/v1/auth/register') for url, _ in probe.calls))
            self.assertNotIn('fixture-admin-value', repr(api))

    def test_errors_do_not_include_server_response_or_credentials(self):
        with tempfile.TemporaryDirectory() as temp:
            key = n.store_secret(temp, 'api-key', 'fixture-admin-value')
            class Reject(Probe):
                def http(self, *a, **kw):
                    return {'code': 401, 'body': b'fixture-admin-value'}
            api = n.HeadscaleAPI('https://headscale.example.com', key, probe=Reject())
            with self.assertRaises(n.NetworkSetupError) as caught:
                api.ensure_user('syncslop')
            self.assertNotIn('fixture-admin-value', str(caught.exception))
            self.assertIn('401', str(caught.exception))


@unittest.skipUnless(os.name == 'nt', 'Native Windows ACL verification requires Windows.')
class NativeWindowsCredentialTests(unittest.TestCase):
    def test_generated_private_credential_acl_and_broad_grant_rejection(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / 'private'
            value = 'fixture-private-windows-value'
            key = n.store_secret(root, 'api-key', value)
            self.assertEqual(n.read_secret_file(key), value)
            # Grant a broad principal read access to this temporary fixture to
            # prove the real native ACL inspection rejects supplied unsafe files.
            runner = n.CommandRunner()
            n._run(runner, ['icacls', str(key), '/grant', '*S-1-1-0:R'], 'Could not create the temporary ACL fixture.')
            with self.assertRaisesRegex(n.NetworkSetupError, 'permissions'):
                n.read_secret_file(key)
            n._windows_private(Path(key), runner)
            self.assertEqual(n.read_secret_file(key), value)


@unittest.skipUnless(os.environ.get('HEADSCALE_TEST_BINARY'), 'Set HEADSCALE_TEST_BINARY for official binary verification.')
class OfficialHeadscaleTests(unittest.TestCase):
    @unittest.skipUnless(os.environ.get('NETWORK_DOWNLOAD_TEST') == '1', 'Opt in to official verified hosting downloads.')
    def test_verified_full_host_staging_and_idempotent_rerun(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); system = root / 'system'
            (system / 'run/systemd/system').mkdir(parents=True)
            cfg = n.NetworkConfig(choice='host', state_dir=root / 'private', host_root=root / 'host',
                                  system_root=system, server_url='https://headscale.example.com',
                                  allow_host=True, public_ip='8.8.8.8', public_ports_confirmed=True)
            Path(cfg.host_root).mkdir(mode=0o700)
            runner, probe = RecordingRunner(), Probe()
            with patch.object(n, '_download_verified', wraps=n._download_verified) as downloads:
                plan = n.plan_network(cfg, runner, probe)
                self.assertEqual(plan['blockers'], [])
                self.assertEqual(n.plan_network(cfg, runner, probe), plan, 'read-only plans are deterministic')
                result = n.apply_network(plan, runner, probe)
                self.assertEqual(result['phase'], 'staged', result)
                self.assertEqual(downloads.call_count, 2)
                validation = n._load(Path(cfg.state_dir) / 'validation.json')
                self.assertEqual(validation['headscale_configtest'], 'passed')
                self.assertTrue(validation['caddy_config_validated'])
                before = {path: Path(path).read_bytes() for path in n._load(Path(cfg.state_dir) / 'manifest.json')['files']}
                self.assertEqual(n.repair_network(cfg, runner, probe)['phase'], 'staged')
                self.assertEqual(downloads.call_count, 2, 'rerun must use the verified existing artifacts')
                self.assertTrue(all(Path(path).read_bytes() == data for path, data in before.items()))
                self.assertFalse(any(x[0] in ('systemctl', 'apt-get', 'msiexec.exe') for x in runner.commands))
                self.assertEqual(n.rollback_network(cfg.state_dir, runner)['phase'], 'rolled_back')
                self.assertTrue(all(not Path(path).exists() for path in before))
                self.assertEqual(Path(cfg.host_root).stat().st_mode & 0o777, 0o700)

    def test_offline_config_and_isolated_real_api(self):
        binary = Path(os.environ['HEADSCALE_TEST_BINARY']).resolve()
        self.assertEqual(hashlib.sha256(binary.read_bytes()).hexdigest(), n.HEADSCALE_SHA256[n._arch()])
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with socket.socket() as stream:
                stream.bind(('127.0.0.1', 0)); port = stream.getsockname()[1]
            cfg = n.NetworkConfig(choice='host', state_dir=root / 'private', host_root=root / 'host',
                                  system_root=root / 'system', server_url='https://headscale.example.com',
                                  backend_port=port, https_mode='existing')
            normalized = n._config(cfg); paths = n._host_paths(normalized)
            paths['data'].mkdir(parents=True); paths['socket'].parent.mkdir(parents=True)
            for path, content in n.render_host_files(cfg).items():
                Path(path).parent.mkdir(parents=True, exist_ok=True); Path(path).write_text(content)
            configtest = subprocess.run([str(binary), '--config', str(paths['config']), 'configtest'],
                                        capture_output=True, text=True)
            self.assertEqual(configtest.returncode, 0, configtest.stderr)
            log = (root / 'service.log').open('wb')
            process = subprocess.Popen([str(binary), '--config', str(paths['config']), 'serve'], stdout=log, stderr=log)
            try:
                probe = n.NetworkProbe()
                local_url = f'http://127.0.0.1:{port}'
                until = time.monotonic() + 20
                while probe.http(local_url + '/health', timeout=1)['code'] != 200:
                    if process.poll() is not None or time.monotonic() > until:
                        self.fail('Isolated official Headscale did not become healthy: ' + (root / 'service.log').read_text())
                    time.sleep(0.1)
                class LoopbackPublicProbe(n.NetworkProbe):
                    def http(self, url, **kw):
                        return super().http(url.replace(cfg.server_url, local_url), **kw)
                n._verify_public_host(normalized, LoopbackPublicProbe())
                runner = n.CommandRunner()
                normalized['host_root'] = str(root / 'host')
                paths['binary'].parent.mkdir(parents=True, exist_ok=True)
                # Symlinks are deliberately forbidden in managed paths.
                paths['binary'].write_bytes(binary.read_bytes()); paths['binary'].chmod(0o700)
                n._bootstrap_host(normalized, runner, probe, n._private_dir(cfg.state_dir))
                api = n.HeadscaleAPI(cfg.server_url, Path(cfg.state_dir) / 'api-key.secret', local_url=local_url)
                user = api.ensure_user('syncslop')
                enrollment = api.create_enrollment(user['id'], Path(cfg.state_dir) / 'preauth.secret')
                self.assertTrue(n.read_secret_file(enrollment['private_file']).startswith('hskey-auth-'))
                keys = api._call('GET', '/preauthkey')['preAuthKeys']
                self.assertEqual(len(keys), 1)
                self.assertFalse(keys[0]['reusable'])
                api.expire_enrollment(enrollment['id'])
                n._bootstrap_host(normalized, runner, probe, Path(cfg.state_dir))
                self.assertEqual(len(api._call('GET', '/user')['users']), 1)
                self.assertTrue(paths['data'].joinpath('db.sqlite').exists())
            finally:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill(); process.wait()
                log.close()


if __name__ == '__main__':
    unittest.main()
