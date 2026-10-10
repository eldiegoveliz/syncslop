"""Dashboard network consent and expiring Headscale device enrollment.

Plans inspect only. Apply may open the OS permission dialog for a fixed Linux
installer or exact verified Windows MSI; login always returns to ordinary user
context. Invitation secrets appear only in the deliberate local code/private
file, never in subprocess arguments or ordinary status.
"""
from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import time

import network_setup as n
import peer_network_admin as admin

INVITE_PREFIX='syncslop-net1:'
INVITE_TTL=600
MAX_CODE=8192
_jobs=ThreadPoolExecutor(max_workers=1,thread_name_prefix='syncslop-network-consent')


def _configuration(value):
    cfg=value if isinstance(value,n.NetworkConfig) else n.NetworkConfig(**value)
    return n.NetworkConfig(**n._config(cfg))


def _result(phase,message,kind='administrator_permission_needed'):
    return {'phase':phase,'completed':[],'actions':[{'kind':kind,'description':message}], 'status':{}}


def _linux_programs(runner):
    # Fixed system executables, never PATH-selected user programs.
    for path in (Path('/usr/bin/pkexec'),Path('/usr/bin/python3').resolve()):
        for parent in (path,*path.parents):
            item=parent.lstat()
            if item.st_uid!=0 or item.st_mode&0o022:
                raise n.NetworkSetupError('Install the operating system polkit and Python components before automatic network setup')
    return '/usr/bin/pkexec','/usr/bin/python3'


def _admin_options(cfg):
    if (str(cfg.host_root)!=admin.HOST_ROOT or str(cfg.system_root)!='/'
            or cfg.tailscale_binary or cfg.endpoint_urls):
        raise n.NetworkSetupError('Graphical administrator setup uses the dedicated system network installation only')
    normalized=n._config(cfg)
    return {k:normalized[k] for k in admin.FIELDS if k in normalized}


def plan_with_consent(config, *, runner=None,probe=None):
    """Read-only plan with a native administrator-dialog action when viable."""
    cfg=_configuration(config); active=runner or n.CommandRunner()
    plan=n.plan_network(cfg,active,probe)
    if not any(item['kind']=='administrator_required' for item in plan['blockers']):
        return plan
    try:
        if cfg.platform=='linux':
            _admin_options(cfg); _linux_programs(active)
        elif cfg.platform!='windows':
            return plan
    except (OSError,n.NetworkSetupError):
        return plan
    plan['blockers']=[item for item in plan['blockers'] if item['kind']!='administrator_required']
    plan['actions'].append({'kind':'administrator_permission_needed',
        'description':'The operating system will ask permission for the selected network installation; device login stays with this user'})
    return plan


def _linux_invoke(cfg,runner):
    options=_admin_options(cfg); pkexec,python=_linux_programs(runner)
    root=n._private_dir(cfg.state_dir,runner)
    ticket=secrets.token_hex(16); now=int(time.time())
    request_file=root/('admin-'+ticket+'.request.json')
    n._save(request_file,{'version':1,'ticket':ticket,'created':now,'expires':now+600,'config':options},runner)
    source=Path(admin.__file__).resolve().parent
    if Path(n.__file__).resolve().parent!=source:
        raise n.NetworkSetupError('Install the complete reviewed application release before network setup')
    digests={name:hashlib.sha256((source/name).read_bytes()).hexdigest() for name in admin.HELPER_FILES}
    trusted=False
    try:
        with admin.trusted_installation():
            manifest=json.loads((admin.TRUSTED_DIR/'installed.json').read_bytes())
            trusted=manifest==digests
    except (OSError,ValueError):
        pass
    if trusted:
        argv=[pkexec,python,'-I','-B',str(admin.TRUSTED_DIR/'peer_network_admin.py'),'--request',str(request_file)]
    else:
        # Fixed embedded bootstrap copies only the two reviewed module names.
        # The user authorizes this software install in the ordinary OS dialog.
        argv=[pkexec,python,'-I','-B','-c',admin.bootstrap_code(),str(source),json.dumps(digests,sort_keys=True),str(request_file)]
    result=runner.run(argv,timeout=600)
    response=root/('admin-'+ticket+'.result.json')
    if response.exists():
        value=n._load(response)
        if not isinstance(value,dict) or value.get('phase') not in ('administrator_finished','failed','blocked'):
            raise n.NetworkSetupError('The administrator helper returned an invalid result')
        return value
    if result['code'] in (126,127):
        return _result('waiting_local_action','Administrator permission was cancelled or unavailable; choose Retry when ready')
    if result['code']==124:
        return _result('waiting_local_action','The permission or installation operation timed out; saved progress is retained, so choose Retry')
    return _result('failed','The fixed administrator helper could not complete setup; saved state is retained, so retry','administrator_install_failed')


def _windows_install(cfg,runner):
    arch=n._arch()
    if arch not in n.WINDOWS_SHA256:
        raise n.NetworkSetupError('This Windows architecture has no verified Tailscale installer')
    root=n._private_dir(cfg.state_dir,runner)
    target=root/f'tailscale-setup-{n.TAILSCALE_VERSION}-{arch}.msi'
    data=n._download_verified('https://pkgs.tailscale.com/stable/'+target.name,n.WINDOWS_SHA256[arch])
    n._atomic(target,data,runner=runner)
    # Hold the exact validated MSI against replacement while the OS installer
    # opens it; sharing permits read only. Never elevate a shell or Python.
    # Start-Process receives one explicitly quoted argument string.
    digest=n.WINDOWS_SHA256[arch]
    script=("$ErrorActionPreference='Stop'; $env:PSModulePath=Join-Path $PSHOME 'Modules'; "
        "Import-Module Microsoft.PowerShell.Security -ErrorAction Stop; $p="+n._ps_path(target)+"; "
        "$f=[IO.File]::Open($p,[IO.FileMode]::Open,[IO.FileAccess]::Read,[IO.FileShare]::Read); try { "
        "$h=[Security.Cryptography.SHA256]::Create(); $d=([BitConverter]::ToString($h.ComputeHash($f))).Replace('-','').ToLowerInvariant(); "
        "if($d -ne '"+digest+"'){exit 1}; "
        "$s=Get-AuthenticodeSignature -LiteralPath $p; "
        "if($s.Status -ne 'Valid' -or $s.SignerCertificate.Subject -notmatch 'O=Tailscale(,| Inc)'){exit 1}; "
        "$msi=Join-Path ([Environment]::GetFolderPath('System')) 'msiexec.exe'; "
        "$a='/i '+[char]34+$p+[char]34+' /quiet /norestart'; "
        "$proc=Start-Process -FilePath $msi -ArgumentList $a -Verb RunAs -PassThru; "
        "if(-not $proc.WaitForExit(180000)){exit 124}; exit $proc.ExitCode "
        "} finally { $f.Dispose() }")
    result=runner.run(n._powershell_argv(script),timeout=240)
    if result['code'] in (0,3010):
        return {'phase':'administrator_finished','completed':['install_client'],
            'actions':[],'status':{},'reboot_required':result['code']==3010}
    if result['code'] in (1223,124):
        return _result('waiting_local_action','Windows installation was cancelled or is still finishing; choose Retry after the native service is ready')
    return _result('failed','Windows did not finish the verified Tailscale installation; choose Retry','administrator_install_failed')


def invoke_network(config, *, runner=None,probe=None):
    """Bounded apply for an existing dashboard job; may show native OS consent."""
    cfg=_configuration(config); active=runner or n.CommandRunner()
    plan=plan_with_consent(cfg,runner=active,probe=probe)
    if plan['blockers']:
        return {'phase':'blocked','completed':[],'actions':plan['blockers']+plan['actions'],'status':plan['discovery']}
    needs_permission=any(v['kind']=='administrator_permission_needed' for v in plan['actions'])
    if needs_permission:
        result=_linux_invoke(cfg,active) if cfg.platform=='linux' else _windows_install(cfg,active)
        if result['phase']!='administrator_finished':
            return result
        if cfg.choice=='host' and not cfg.allow_login:
            return {**result,'phase':'ready'}
        # Native install/host work finished. Login reads private files under the
        # original account; it never inherits elevated helper execution.
        cfg=replace(cfg,choice='connect',allow_install=False,
            api_key_file=str(Path(cfg.state_dir)/'api-key.secret') if cfg.choice=='host' else cfg.api_key_file)
    return n.apply_network(n.plan_network(cfg,active,probe),active,probe)


def invoke_network_async(config, **kwargs):
    """Submit consent/install without blocking the local dashboard listener."""
    return _jobs.submit(invoke_network,config,**kwargs)


def _owned_server(state_dir):
    root=n._plain_path(state_dir)
    record=root/'server.json'
    if not record.is_file() or record.is_symlink() or record.stat().st_size>MAX_CODE:
        raise n.NetworkSetupError('This device has no managed Headscale host; open the host dashboard to enroll devices')
    if os.name!='nt' and (record.stat().st_uid!=os.geteuid() or record.stat().st_mode&0o077):
        raise n.NetworkSetupError('Managed server metadata must belong privately to this user')
    value=n._load(record)
    if not isinstance(value,dict) or set(value)!={'server_url','user_id','user_name','api_key_file'}:
        raise n.NetworkSetupError('Managed Headscale metadata is invalid')
    value['server_url']=n._url(value['server_url'])
    key=Path(os.path.abspath(value['api_key_file']))
    if key!=root/'api-key.secret' or not str(value['user_id']).isdigit():
        raise n.NetworkSetupError('The managed host credential does not belong to this private network state')
    n.read_secret_file(key)
    return root,value


def create_invite(state_dir, *, api_factory=None,ttl_seconds=INVITE_TTL):
    """Create an explicit sensitive code containing one-use, short-lived key."""
    if type(ttl_seconds) is not int or not 60<=ttl_seconds<=INVITE_TTL:
        raise n.NetworkSetupError('Network invitations expire within ten minutes')
    root,host=_owned_server(state_dir)
    with n._lock(root,n.CommandRunner()):
        ticket=secrets.token_hex(16); target=root/('invite-'+ticket+'.secret')
        api=(api_factory or n.HeadscaleAPI)(host['server_url'],host['api_key_file'])
        metadata=api.create_enrollment(host['user_id'],target,ttl_minutes=max(1,ttl_seconds//60))
        expires=int(datetime.fromisoformat(metadata['expiration'].replace('Z','+00:00')).timestamp())
        expires=min(expires,int(time.time())+ttl_seconds)
        value={'version':1,'ticket':ticket,'server_url':host['server_url'],
               'expires':expires,'auth_key':n.read_secret_file(target)}
        code=INVITE_PREFIX+base64.urlsafe_b64encode(json.dumps(value,sort_keys=True,separators=(',',':')).encode()).decode().rstrip('=')
        return {'code':code,'server_url':host['server_url'],'expires':expires,
            'next':'Paste this network invitation on the other device, then pair its shared folders'}


def join_invite(code,state_dir):
    if not isinstance(code,str) or not code.startswith(INVITE_PREFIX) or len(code)>MAX_CODE:
        raise n.NetworkSetupError('Paste a Syncslop network invitation')
    try:
        raw=code[len(INVITE_PREFIX):]
        value=json.loads(base64.b64decode(raw+'='*(-len(raw)%4),altchars=b'-_',validate=True))
        if (not isinstance(value,dict) or set(value)!={'version','ticket','server_url','expires','auth_key'}
                or value['version']!=1 or not re.fullmatch(r'[a-f0-9]{32}',value['ticket'])
                or type(value['expires']) is not int or not time.time()<value['expires']<=time.time()+INVITE_TTL+1
                or not isinstance(value['auth_key'],str) or not 1<=len(value['auth_key'])<=4096
                or not value['auth_key'].startswith('hskey-auth-') or any(c.isspace() or ord(c)<32 for c in value['auth_key'])):
            raise ValueError()
        server=n._url(value['server_url'])
    except (ValueError,TypeError,KeyError,UnicodeError):
        raise n.NetworkSetupError('This network invitation is invalid or expired; create another on the host dashboard') from None
    root=n._private_dir(state_dir)
    with n._lock(root,n.CommandRunner()):
        target=root/('joined-'+value['ticket']+'.secret')
        if target.exists():
            if n.read_secret_file(target)!=value['auth_key']:
                raise n.NetworkSetupError('This network invitation ticket has conflicting contents')
        else:
            n._atomic(target,value['auth_key']+'\n')
        metadata={'server_url':server,'auth_key_file':str(target),'expires':value['expires']}
        previous=n._load(target.with_suffix('.secret.json'))
        if previous and previous!=metadata:
            raise n.NetworkSetupError('This network invitation ticket has conflicting contents')
        n._save(target.with_suffix('.secret.json'),metadata)
        return metadata


def approve_pending(state_dir,auth_id, *, api_factory=None):
    """Approve Android/browser pending registration via owned Headscale REST."""
    if not isinstance(auth_id,str) or not re.fullmatch(r'[A-Za-z0-9_-]{8,256}',auth_id):
        raise n.NetworkSetupError('Paste the pending device registration ID from the official app')
    root,host=_owned_server(state_dir)
    with n._lock(root,n.CommandRunner()):
        target=root/('pending-'+hashlib.sha256(auth_id.encode()).hexdigest()+'.secret')
        if not target.exists():
            n._atomic(target,auth_id+'\n')
        api=(api_factory or n.HeadscaleAPI)(host['server_url'],host['api_key_file'])
        node=api.pair_pending(host['user_id'],target)
        return {'approved':True,'node':node,'server_url':host['server_url']}
