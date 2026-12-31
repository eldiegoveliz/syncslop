"""Owned fixtures only: enrollment REST, typed requests, and OS command bounds."""
from dataclasses import replace
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import socket
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import network_setup as n
import peer_network as p
import peer_network_admin as a


class EnrollmentProbe(n.NetworkProbe):
    def __init__(self):
        self.calls=[]; self.created=[]
    def http(self,url,**kwargs):
        self.calls.append((url,kwargs))
        value=kwargs.get('value',{})
        if url.endswith('/preauthkey'):
            self.created.append(value)
            body={'preAuthKey':{'id':str(len(self.created)),'key':'hskey-auth-generated-private-fixture',
                'expiration':value['expiration']}}
        elif url.endswith('/auth/register'):
            body={'node':{'id':'9','name':'generated-device','ipAddresses':
                [str(ipaddress.ip_network('100.64.0.0/10').network_address+9)]}}
        else:
            body={}
        return {'code':200,'body':json.dumps(body).encode()}


class Runner(n.CommandRunner):
    def __init__(self,code=0,privileged=False):
        self.calls=[]; self.code=code; self.is_privileged=privileged
    def run(self,argv,**kwargs):
        self.calls.append((list(map(str,argv)),kwargs))
        if argv[0]=='whoami':
            return {'code':0,'stdout':'"fixture","S-1-5-21-1000-1000-1000-1001"','stderr':''}
        if argv[0]=='powershell.exe':
            import base64
            script=base64.b64decode(argv[-1]).decode('utf-16-le')
            if 'Start-Process' not in script:
                return {'code':0,'stdout':'','stderr':''}
        return {'code':self.code,'stdout':'','stderr':''}
    def which(self,name):
        return None
    def privileged(self):
        return self.is_privileged


class PeerNetworkTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='syncslop-network-ui-')
        self.root=Path(self.temp.name); self.host=self.root/'host-state'; n._private_dir(self.host)
        n.store_secret(self.host,'api-key','generated-private-api-fixture')
        n._save(self.host/'server.json',{'server_url':'https://headscale.example.com','user_id':'1',
            'user_name':'syncslop','api_key_file':str(self.host/'api-key.secret')})
        self.probe=EnrollmentProbe()
        self.factory=lambda url,key:n.HeadscaleAPI(url,key,probe=self.probe)
    def tearDown(self):
        self.temp.cleanup()

    def test_invite_uses_one_use_api_key_and_join_private_file_is_idempotent(self):
        invitation=p.create_invite(self.host,api_factory=self.factory)
        self.assertLessEqual(invitation['expires'],time.time()+600)
        self.assertFalse(self.probe.created[0]['reusable'])
        joined=p.join_invite(invitation['code'],self.root/'joining')
        self.assertEqual(joined,p.join_invite(invitation['code'],self.root/'joining'))
        self.assertEqual(n.read_secret_file(joined['auth_key_file']),'hskey-auth-generated-private-fixture')
        self.assertNotIn('hskey-auth-',json.dumps(joined))
        if os.name!='nt': self.assertEqual(Path(joined['auth_key_file']).stat().st_mode&0o777,0o600)

    def test_invitation_expired_http_oversized_and_conflicting_ticket_are_rejected(self):
        invitation=p.create_invite(self.host,api_factory=self.factory)
        raw=invitation['code'][len(p.INVITE_PREFIX):]
        import base64
        value=json.loads(base64.urlsafe_b64decode(raw+'='*(-len(raw)%4)))
        for change in ({'expires':int(time.time())-1},{'server_url':'http://headscale.example.com'},
                       {'auth_key':'hskey-auth-fixture\nmalformed'},{'extra':'command'}):
            encoded=p.INVITE_PREFIX+base64.urlsafe_b64encode(json.dumps({**value,**change}).encode()).decode()
            with self.subTest(change=list(change)),self.assertRaises(n.NetworkSetupError):
                p.join_invite(encoded,self.root/'reject')
        with self.assertRaises(n.NetworkSetupError): p.join_invite(p.INVITE_PREFIX+'a'*p.MAX_CODE,self.root/'reject')
        p.join_invite(invitation['code'],self.root/'joining')
        changed={**value,'auth_key':'hskey-auth-conflicting-fixture'}
        encoded=p.INVITE_PREFIX+base64.urlsafe_b64encode(json.dumps(changed).encode()).decode()
        with self.assertRaises(n.NetworkSetupError): p.join_invite(encoded,self.root/'joining')

    def test_pending_android_registration_uses_api_and_rejects_url_or_commands(self):
        result=p.approve_pending(self.host,'generated-registration-id',api_factory=self.factory)
        self.assertTrue(result['approved']); self.assertEqual(result['node']['id'],'9')
        self.assertEqual(self.probe.calls[-1][1]['value'],{'user':'1','authId':'generated-registration-id'})
        for auth in ('https://headscale.example.com/register/id','; command','../private'):
            with self.assertRaises(n.NetworkSetupError): p.approve_pending(self.host,auth,api_factory=self.factory)

    def test_host_metadata_cannot_point_at_another_private_api_file(self):
        foreign=self.root/'foreign.secret'; foreign.write_text('generated-other-key'); foreign.chmod(0o600)
        host=n._load(self.host/'server.json'); host['api_key_file']=str(foreign); n._save(self.host/'server.json',host)
        with self.assertRaises(n.NetworkSetupError): p.create_invite(self.host,api_factory=self.factory)
        self.assertFalse(self.probe.calls)

    def test_plan_consent_is_read_only_and_does_not_remove_other_blockers(self):
        cfg=n.NetworkConfig(choice='connect',state_dir=self.root/'not-created',server_url='https://headscale.example.com',
            allow_install=True,allow_login=True,platform='windows' if os.name=='nt' else 'linux')
        plan={'version':1,'config':n._config(cfg),'discovery':{},'steps':[],
            'blockers':[{'kind':'administrator_required'},{'kind':'server_unreachable'}],'actions':[]}
        with patch.object(n,'plan_network',return_value=plan),patch.object(p,'_linux_programs',return_value=('/usr/bin/pkexec','/usr/bin/python3')):
            result=p.plan_with_consent(cfg,runner=Runner())
        self.assertEqual(result['blockers'],[{'kind':'server_unreachable'}])
        self.assertEqual(result['actions'][0]['kind'],'administrator_permission_needed')
        self.assertFalse(Path(cfg.state_dir).exists())

    def test_missing_polkit_keeps_an_honest_administrator_blocker(self):
        cfg=n.NetworkConfig(choice='connect',state_dir=self.root/'state',server_url='https://headscale.example.com',
            allow_install=True,allow_login=True,platform='linux')
        plan={'blockers':[{'kind':'administrator_required'}],'actions':[]}
        with patch.object(n,'plan_network',return_value=plan),patch.object(p,'_linux_programs',side_effect=OSError()):
            self.assertEqual(p.plan_with_consent(cfg,runner=Runner())['blockers'],plan['blockers'])

    @unittest.skipIf(os.name=='nt','Fixed pkexec bootstrap command is a Linux-only boundary')
    def test_linux_first_use_bootstrap_is_fixed_and_cancellation_keeps_private_request(self):
        source=self.root/'reviewed-release'; source.mkdir()
        for name,module in (('peer_network_admin.py',a),('network_setup.py',n)):
            (source/name).write_bytes(Path(module.__file__).read_bytes())
        cfg=n.NetworkConfig(choice='connect',state_dir=self.root/'request-state',server_url='https://headscale.example.com',
            allow_install=True,allow_login=True,platform='linux',auth_key_file=self.host/'api-key.secret')
        runner=Runner(code=126)
        with (patch.object(p,'_linux_programs',return_value=('/usr/bin/pkexec','/usr/bin/python3')),
                patch.object(a,'__file__',str(source/'peer_network_admin.py')),
                patch.object(n,'__file__',str(source/'network_setup.py')),
                patch.object(a,'TRUSTED_DIR',self.root/'not-installed')):
            result=p._linux_invoke(cfg,runner)
        self.assertEqual(result['phase'],'waiting_local_action')
        argv,kwargs=runner.calls[-1]
        self.assertEqual(argv[:5],['/usr/bin/pkexec','/usr/bin/python3','-I','-B','-c'])
        self.assertEqual(set(json.loads(argv[-2])),set(a.HELPER_FILES))
        request=json.loads(Path(argv[-1]).read_bytes())
        self.assertNotIn('auth_key_file',request['config']); self.assertNotIn('api_key_file',request['config'])
        self.assertNotIn('generated-private-api-fixture',' '.join(argv))
        self.assertTrue(0<kwargs['timeout']<=1800)
        with self.assertRaises(n.NetworkSetupError): p._admin_options(replace(cfg,host_root='/other/root'))

    def test_windows_elevates_only_verified_msi_and_bounds_native_dialog(self):
        cfg=n.NetworkConfig(choice='connect',state_dir=self.root/'windows',server_url='https://headscale.example.com',
            allow_install=True,allow_login=True,platform='windows')
        runner=Runner(code=1223)
        with patch.object(n,'_download_verified',return_value=b'generated-installer-fixture'),patch.object(n,'_arch',return_value='amd64'):
            result=p._windows_install(cfg,runner)
        self.assertEqual(result['phase'],'waiting_local_action')
        argv,kwargs=runner.calls[-1]
        self.assertEqual(argv[:3],['powershell.exe','-NoProfile','-NonInteractive'])
        import base64
        script=base64.b64decode(argv[-1]).decode('utf-16-le')
        self.assertIn('Get-AuthenticodeSignature',script); self.assertIn('FileShare]::Read',script)
        self.assertIn(n.WINDOWS_SHA256['amd64'],script); self.assertIn('-Verb RunAs',script)
        self.assertIn("'msiexec.exe'",script); self.assertIn("'/i '",script)
        self.assertNotIn('python',script.lower()); self.assertNotIn('auth-key',script)
        self.assertTrue(0<kwargs['timeout']<=1800)

    def test_after_administrator_install_login_runs_on_the_original_runner(self):
        cfg=n.NetworkConfig(choice='connect',state_dir=self.root/'state',server_url='https://headscale.example.com',
            allow_install=True,allow_login=True,platform='linux')
        runner=Runner(); plan={'blockers':[],'actions':[{'kind':'administrator_permission_needed'}],'discovery':{}}
        seen=[]
        def inspect(config,*args): seen.append(config); return {'version':1,'config':n._config(config)}
        with (patch.object(p,'plan_with_consent',return_value=plan),
                patch.object(p,'_linux_invoke',return_value={'phase':'administrator_finished'}),
                patch.object(n,'plan_network',side_effect=inspect),
                patch.object(n,'apply_network',return_value={'phase':'ready'}) as apply):
            self.assertEqual(p.invoke_network(cfg,runner=runner)['phase'],'ready')
        self.assertFalse(seen[-1].allow_install); self.assertEqual(seen[-1].choice,'connect')
        self.assertIs(apply.call_args.args[1],runner); self.assertFalse(runner.privileged())


@unittest.skipIf(os.name=='nt','Linux descriptor and pkexec helper semantics')
class TypedHelperTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='syncslop-admin-request-'); self.root=Path(self.temp.name)
        self.root.chmod(0o700); self.uid=os.geteuid(); self.gid=os.getegid()
        self.ticket='a'*32; now=int(time.time())
        self.path=self.root/('admin-'+self.ticket+'.request.json')
        self.value={'version':1,'ticket':self.ticket,'created':now,'expires':now+600,
            'config':{'choice':'connect','server_url':'https://headscale.example.com','allow_install':True,'allow_login':True}}
        self.write(self.value)
    def write(self,value): self.path.write_text(json.dumps(value)); self.path.chmod(0o600)
    def tearDown(self): self.temp.cleanup()

    def test_typed_request_rejects_root_commands_paths_credentials_and_non_boolean_flags(self):
        fd,value=a.read_request(self.path,self.uid); os.close(fd); self.assertEqual(value,self.value)
        for option in ({'system_root':'/other'},{'tailscale_binary':'/other/command'},
                       {'host_root':'/other'},{'auth_key_file':'/other/secret'},{'command':['anything']},{'allow_install':'yes'}):
            self.write({**self.value,'config':{**self.value['config'],**option}})
            with self.subTest(option=list(option)),self.assertRaises(a.AdminError): a.read_request(self.path,self.uid)

    def test_request_symlink_hardlink_world_readable_and_expired_inputs_fail(self):
        original=self.path.read_bytes(); saved=self.root/'saved'; self.path.rename(saved); self.path.symlink_to(saved)
        with self.assertRaises((a.AdminError,OSError)): a.read_request(self.path,self.uid)
        self.path.unlink(); self.path.write_bytes(original); self.path.chmod(0o600)
        link=self.root/'hardlink'; os.link(self.path,link)
        with self.assertRaises(a.AdminError): a.read_request(self.path,self.uid)
        link.unlink(); self.path.chmod(0o644)
        with self.assertRaises(a.AdminError): a.read_request(self.path,self.uid)
        self.write({**self.value,'expires':int(time.time())-1})
        with self.assertRaises(a.AdminError): a.read_request(self.path,self.uid)

    def test_pinned_result_export_does_not_follow_parent_swap_or_target_symlink(self):
        destination=self.root/'private'; destination.mkdir(mode=0o700)
        fd=a._open_private(destination,self.uid)
        try:
            destination.rename(self.root/'original'); outside=self.root/'outside'; outside.mkdir()
            destination.symlink_to(outside,target_is_directory=True)
            a._atomic_export(fd,'result.json',b'owned result',self.uid,self.gid)
            self.assertFalse((outside/'result.json').exists())
            self.assertEqual((self.root/'original'/'result.json').read_bytes(),b'owned result')
            protected=outside/'keep'; protected.write_bytes(b'untouched')
            (self.root/'original'/'target').symlink_to(protected)
            with self.assertRaises(a.AdminError): a._atomic_export(fd,'target',b'replace',self.uid,self.gid)
            self.assertEqual(protected.read_bytes(),b'untouched')
        finally: os.close(fd)

    def test_original_uid_requires_root_and_passwd_primary_group(self):
        import pwd
        account=pwd.getpwuid(self.uid)
        with patch.dict(os.environ,{'PKEXEC_UID':str(self.uid),'SUDO_GID':'999999'}),patch.object(os,'geteuid',return_value=0):
            self.assertEqual(a._caller(),(self.uid,account.pw_gid))
        with patch.dict(os.environ,{'PKEXEC_UID':str(self.uid)}),patch.object(os,'geteuid',return_value=12345):
            with self.assertRaises(a.AdminError): a._caller()

    @unittest.skipUnless(os.name!='nt' and os.geteuid()==0,'Authoritative administrator-state proof requires root with generated private fixtures')
    def test_authoritative_root_state_ignores_forged_user_manifest_and_never_logs_in_as_root(self):
        with tempfile.TemporaryDirectory(prefix='syncslop-authority-',dir=Path.home()) as temp:
            work=Path(temp)/'authority'
            n._save(self.root/'manifest.json',{'files':{'/arbitrary/command':{'sha256':'forged'}}})
            seen=[]
            def install(cfg,runner,manifest,root):
                seen.append((cfg,dict(manifest)))
                self.assertEqual(root,work/str(self.uid)); self.assertFalse(cfg['allow_login'])
                self.assertEqual(cfg['host_root'],a.HOST_ROOT); self.assertEqual(cfg['system_root'],'/')
                self.assertNotIn('/arbitrary/command',manifest['files'])
                n._save(root/'manifest.json',manifest)
            plan={'blockers':[{'kind':'login_permission_required'}],'discovery':{},'steps':[]}
            with (patch.object(a,'WORK_DIR',work),patch.dict(os.environ,{'PKEXEC_UID':str(self.uid)}),
                    patch.object(n,'plan_network',return_value=plan),patch.object(n,'_install_client',side_effect=install),
                    patch.object(n,'network_status',return_value={}),
                    patch.object(n,'_login',side_effect=AssertionError('Root cannot log in a user device'))):
                result=a.apply_request(self.path,runner=Runner(privileged=True))
                self.assertEqual(result['phase'],'administrator_finished')
                self.assertEqual(a.apply_request(self.path,runner=Runner(privileged=True)),result)
            self.assertEqual(len(seen),1,'The same typed request cannot repeat administrator work')
            response=self.root/('admin-'+self.ticket+'.result.json')
            self.assertEqual(response.stat().st_uid,self.uid); self.assertEqual(response.stat().st_gid,self.gid)
            self.assertEqual(response.stat().st_mode&0o777,0o600)

    @unittest.skipUnless(os.name!='nt' and os.geteuid()==0,'Actual protected-copy bootstrap needs root, only generated private fixture is touched')
    def test_actual_isolated_bootstrap_pins_digest_and_rejects_unexpected_files(self):
        with tempfile.TemporaryDirectory(prefix='syncslop-admin-bootstrap-',dir=Path.home()) as temp:
            root=Path(temp); source=root/'release'; source.mkdir(); trusted=root/'trusted'
            helper=Path(a.__file__).read_text().replace("TRUSTED_DIR=Path('/usr/local/libexec/syncslop-network')",'TRUSTED_DIR=Path('+repr(str(trusted))+')')
            (source/'peer_network_admin.py').write_text(helper)
            (source/'network_setup.py').write_bytes(Path(n.__file__).read_bytes())
            digests={name:hashlib.sha256((source/name).read_bytes()).hexdigest() for name in a.HELPER_FILES}
            with patch.object(a,'TRUSTED_DIR',trusted): script=a.bootstrap_code()
            command=[sys.executable,'-I','-B','-c',script,str(source),json.dumps(digests),str(root/'not-a-request')]
            env={**os.environ,'PKEXEC_UID':str(self.uid),'PYTHONPATH':'/invalid/user/module'}
            result=subprocess.run(command,env=env,capture_output=True,timeout=10)
            self.assertEqual(result.returncode,1,result.stderr.decode()) # typed request rejected, installation itself completed
            self.assertEqual(json.loads((trusted/'installed.json').read_bytes()),digests)
            self.assertFalse((trusted/'__pycache__').exists())
            for name in a.HELPER_FILES:
                self.assertEqual((trusted/name).stat().st_uid,0); self.assertFalse((trusted/name).stat().st_mode&0o022)
            (source/'network_setup.py').write_text('raise RuntimeError("changed source")')
            before=(trusted/'network_setup.py').read_bytes()
            self.assertNotEqual(subprocess.run(command,env=env,capture_output=True,timeout=10).returncode,0)
            self.assertEqual((trusted/'network_setup.py').read_bytes(),before)
            (source/'network_setup.py').write_bytes(before); (trusted/'unknown').write_bytes(b'preserve')
            self.assertNotEqual(subprocess.run(command,env=env,capture_output=True,timeout=10).returncode,0)
            self.assertEqual((trusted/'unknown').read_bytes(),b'preserve')


@unittest.skipUnless(os.environ.get('HEADSCALE_TEST_BINARY'),'Set HEADSCALE_TEST_BINARY for real isolated official REST proof')
class OfficialEnrollmentTests(unittest.TestCase):
    def test_invite_join_and_server_revocation_against_official_headscale(self):
        binary=Path(os.environ['HEADSCALE_TEST_BINARY']).resolve()
        self.assertEqual(hashlib.sha256(binary.read_bytes()).hexdigest(),n.HEADSCALE_SHA256[n._arch()])
        with tempfile.TemporaryDirectory(prefix='syncslop-official-enrollment-') as temp:
            root=Path(temp)
            with socket.socket() as stream: stream.bind(('127.0.0.1',0)); port=stream.getsockname()[1]
            cfg=n.NetworkConfig(choice='host',state_dir=root/'state',host_root=root/'host',system_root=root/'system',
                server_url='https://headscale.example.com',backend_port=port,https_mode='existing')
            normalized=n._config(cfg); paths=n._host_paths(normalized)
            paths['data'].mkdir(parents=True); paths['socket'].parent.mkdir(parents=True)
            for path,content in n.render_host_files(cfg).items():
                Path(path).parent.mkdir(parents=True,exist_ok=True); Path(path).write_text(content)
            log=(root/'generated-service.log').open('wb')
            process=subprocess.Popen([str(binary),'--config',str(paths['config']),'serve'],stdout=log,stderr=log)
            try:
                local=f'http://127.0.0.1:{port}'; probe=n.NetworkProbe(); deadline=time.monotonic()+20
                while probe.http(local+'/health',timeout=1)['code']!=200:
                    if process.poll() is not None or time.monotonic()>deadline:
                        self.fail('Isolated official server failed: '+(root/'generated-service.log').read_text())
                    time.sleep(.1)
                paths['binary'].parent.mkdir(parents=True,exist_ok=True)
                paths['binary'].write_bytes(binary.read_bytes()); paths['binary'].chmod(0o700)
                n._bootstrap_host(normalized,n.CommandRunner(),probe,n._private_dir(cfg.state_dir))
                factory=lambda url,key:n.HeadscaleAPI(url,key,local_url=local)
                invitation=p.create_invite(cfg.state_dir,api_factory=factory)
                joined=p.join_invite(invitation['code'],root/'joining')
                api=factory(cfg.server_url,Path(cfg.state_dir)/'api-key.secret')
                keys=api._call('GET','/preauthkey')['preAuthKeys']
                self.assertEqual(len(keys),1); self.assertFalse(keys[0]['reusable']); self.assertFalse(keys[0]['used'])
                self.assertTrue(n.read_secret_file(joined['auth_key_file']).startswith(keys[0]['key'].removesuffix('***')))
                self.assertLessEqual(invitation['expires'],time.time()+600)
                api.expire_enrollment(keys[0]['id'])
                revoked=api._call('GET','/preauthkey')['preAuthKeys'][0]
                self.assertLess(datetime_timestamp(revoked['expiration']),time.time()+1)
            finally:
                process.terminate()
                try: process.wait(timeout=5)
                except subprocess.TimeoutExpired: process.kill(); process.wait()
                log.close()


def datetime_timestamp(value):
    from datetime import datetime
    return datetime.fromisoformat(value.replace('Z','+00:00')).timestamp()


if __name__=='__main__': unittest.main()
