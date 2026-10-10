"""Fixed Linux network installer invoked through the native polkit dialog.

Only the reviewed helper and network_setup are bootstrapped, under ordinary
software installation consent. Subsequent requests cannot select executables,
system paths, credentials, or shell commands. Root work never trusts a mutable
user manifest. The caller receives selected private artifacts through a pinned
directory descriptor, with its passwd UID and primary GID.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import time
import uuid

TRUSTED_DIR=Path('/usr/local/libexec/syncslop-network')
WORK_DIR=Path('/var/lib/syncslop-network')
HOST_ROOT='/opt/syncslop-network'
HELPER_FILES=('peer_network_admin.py','network_setup.py')
MAX_REQUEST=32768
MAX_SOURCE=1024*1024
FIELDS={'choice','server_url','allow_install','allow_login','allow_host',
        'replace_existing_login','https_mode','public_ip','additional_public_ips',
        'public_ports_confirmed','proxy_confirmed','headscale_user','backend_port'}


class AdminError(ValueError):
    pass


def _caller():
    if os.name=='nt' or os.geteuid()!=0:
        raise AdminError('Administrator permission is required for this fixed helper')
    value=os.environ.get('PKEXEC_UID','')
    if not re.fullmatch(r'[0-9]{1,10}',value):
        raise AdminError('This helper must be opened through the native permission dialog')
    import pwd
    try:
        account=pwd.getpwuid(int(value))
    except KeyError:
        raise AdminError('The permission dialog did not identify a local account') from None
    return account.pw_uid,account.pw_gid


def _trusted(path, *, directory=False):
    item=Path(path).lstat()
    if item.st_uid!=0 or item.st_mode&0o022 or not (stat.S_ISDIR(item.st_mode) if directory else stat.S_ISREG(item.st_mode)):
        raise AdminError('The installed administrator helper is not protected')
    return item


def _root_directory(path):
    path=Path(os.path.abspath(path))
    for parent in (*reversed(path.parents),path):
        if not parent.exists() and not parent.is_symlink():
            parent.mkdir(mode=0o700)
        _trusted(parent,directory=True)
    return path


@contextmanager
def trusted_installation():
    """Pin installation against a simultaneous approved helper update."""
    import fcntl
    for parent in (*TRUSTED_DIR.parents,TRUSTED_DIR):
        _trusted(parent,directory=True)
    descriptor=os.open(TRUSTED_DIR/'install.lock',os.O_RDONLY|os.O_NOFOLLOW)
    try:
        _trusted(TRUSTED_DIR/'install.lock')
        fcntl.flock(descriptor,fcntl.LOCK_SH)
        _trusted(TRUSTED_DIR/'installed.json')
        manifest=json.loads((TRUSTED_DIR/'installed.json').read_bytes())
        if set(manifest)!=set(HELPER_FILES):
            raise AdminError('The administrator helper installation is incomplete')
        for name in HELPER_FILES:
            _trusted(TRUSTED_DIR/name)
            if hashlib.sha256((TRUSTED_DIR/name).read_bytes()).hexdigest()!=manifest[name]:
                raise AdminError('The administrator helper changed; approve its installation again')
        yield
    finally:
        os.close(descriptor)


def bootstrap_code():
    """Fixed isolated Python bootstrap; argv carries paths/digests, never code.

    Digest capture protects the reviewed release against replacement between
    showing OS consent and copying. The first approved install is the same
    trust decision as installing the application itself.
    """
    return r'''
import fcntl,hashlib,json,os,pathlib,pwd,re,stat,sys,uuid
sys.dont_write_bytecode=True
DEST=pathlib.Path(DESTINATION)
NAMES=('peer_network_admin.py','network_setup.py')
def fail():raise SystemExit('The approved network helper could not be installed safely')
if os.geteuid()!=0 or not re.fullmatch(r'[0-9]{1,10}',os.environ.get('PKEXEC_UID','')):fail()
try:uid=pwd.getpwuid(int(os.environ['PKEXEC_UID'])).pw_uid
except KeyError:fail()
if len(sys.argv)!=4:fail()
source=pathlib.Path(os.path.abspath(sys.argv[1]))
try:expected=json.loads(sys.argv[2])
except ValueError:fail()
if set(expected)!=set(NAMES) or any(not re.fullmatch(r'[a-f0-9]{64}',x) for x in expected.values()):fail()
fd=os.open('/',os.O_RDONLY|os.O_DIRECTORY)
try:
 for part in source.parts[1:]:
  nextfd=os.open(part,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=fd);os.close(fd);fd=nextfd
 data={}
 for name in NAMES:
  itemfd=os.open(name,os.O_RDONLY|os.O_NOFOLLOW,dir_fd=fd)
  try:
   before=os.fstat(itemfd)
   if not stat.S_ISREG(before.st_mode) or before.st_uid not in (0,uid) or before.st_nlink!=1 or before.st_size>1048576:fail()
   with os.fdopen(os.dup(itemfd),'rb') as stream:raw=stream.read(1048577)
   after=os.fstat(itemfd)
   if len(raw)>1048576 or (before.st_ino,before.st_size,before.st_mtime_ns,before.st_ctime_ns)!=(after.st_ino,after.st_size,after.st_mtime_ns,after.st_ctime_ns) or hashlib.sha256(raw).hexdigest()!=expected[name]:fail()
   data[name]=raw
  finally:os.close(itemfd)
finally:os.close(fd)
for folder in (*reversed(DEST.parents),DEST):
 if not folder.exists() and not folder.is_symlink():folder.mkdir(mode=0o755)
 st=folder.lstat()
 if not stat.S_ISDIR(st.st_mode) or st.st_uid!=0 or st.st_mode&0o022:fail()
lockfd=os.open(DEST/'install.lock',os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o644)
try:
 st=os.fstat(lockfd)
 if not stat.S_ISREG(st.st_mode) or st.st_uid!=0 or st.st_mode&0o022:fail()
 fcntl.flock(lockfd,fcntl.LOCK_EX)
 if any(p.name not in (*NAMES,'installed.json','install.lock') for p in DEST.iterdir()):fail()
 for name in (*NAMES,'installed.json'):
  target=DEST/name
  if target.exists() or target.is_symlink():
   st=target.lstat()
   if not stat.S_ISREG(st.st_mode) or st.st_uid!=0 or st.st_mode&0o022:fail()
  raw=data[name] if name in data else json.dumps(expected,sort_keys=True).encode()
  temporary=DEST/('.install-'+uuid.uuid4().hex)
  out=os.open(temporary,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o644)
  try:
   with os.fdopen(out,'wb') as stream:stream.write(raw);stream.flush();os.fsync(stream.fileno())
   os.replace(temporary,target)
  finally:temporary.unlink(missing_ok=True)
 directory=os.open(DEST,os.O_RDONLY|os.O_DIRECTORY)
 try:os.fsync(directory)
 finally:os.close(directory)
finally:os.close(lockfd)
sys.path.insert(0,str(DEST))
import peer_network_admin
raise SystemExit(peer_network_admin.main(['--request',sys.argv[3]]))
'''.replace('DESTINATION',repr(str(TRUSTED_DIR)))


def _open_private(path,uid):
    """Every component is pinned and refuses symlinks; final dir is private."""
    path=Path(os.path.abspath(path))
    descriptor=os.open('/',os.O_RDONLY|os.O_DIRECTORY)
    try:
        for part in path.parts[1:]:
            nextfd=os.open(part,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=descriptor)
            os.close(descriptor); descriptor=nextfd
        item=os.fstat(descriptor)
        if item.st_uid!=uid or item.st_mode&0o077:
            raise AdminError('The network request directory must belong privately to the requesting user')
        return descriptor
    except BaseException:
        os.close(descriptor)
        raise


def read_request(path,uid):
    path=Path(os.path.abspath(path))
    match=re.fullmatch(r'admin-([a-f0-9]{32})\.request\.json',path.name)
    if not match:
        raise AdminError('Invalid typed network request filename')
    descriptor=_open_private(path.parent,uid)
    try:
        fd=os.open(path.name,os.O_RDONLY|os.O_NOFOLLOW,dir_fd=descriptor)
        try:
            item=os.fstat(fd)
            if not stat.S_ISREG(item.st_mode) or item.st_uid!=uid or item.st_mode&0o077 or item.st_nlink!=1 or item.st_size>MAX_REQUEST:
                raise AdminError('The typed network request must be a bounded private regular file')
            with os.fdopen(os.dup(fd),'rb') as stream:
                raw=stream.read(MAX_REQUEST+1)
            value=json.loads(raw)
        finally:
            os.close(fd)
        now=time.time()
        if (not isinstance(value,dict) or set(value)!={'version','ticket','created','expires','config'}
                or value['version']!=1 or value['ticket']!=match[1]
                or type(value['created']) is not int or type(value['expires']) is not int
                or not now-600<=value['created']<=now+10 or not now<value['expires']<=now+601):
            raise AdminError('This typed network request expired or is invalid; try again')
        options=value['config']
        if not isinstance(options,dict) or set(options)-FIELDS or options.get('choice') not in ('connect','host'):
            raise AdminError('This request cannot select commands, credentials, or system paths')
        for key in ('allow_install','allow_login','allow_host','replace_existing_login','public_ports_confirmed','proxy_confirmed'):
            if key in options and type(options[key]) is not bool:
                raise AdminError('Network permission choices must be boolean')
        if options['choice']=='host' and not options.get('allow_host') or options['choice']=='connect' and not options.get('allow_install'):
            raise AdminError('The network installation was not explicitly selected')
        return descriptor,value
    except BaseException:
        os.close(descriptor)
        raise


def _atomic_export(descriptor,name,data,uid,gid):
    if not re.fullmatch(r'[a-zA-Z0-9_.-]{1,128}',name):
        raise AdminError('Invalid private network result filename')
    try:
        before=os.stat(name,dir_fd=descriptor,follow_symlinks=False)
    except FileNotFoundError:
        before=None
    if before and (not stat.S_ISREG(before.st_mode) or before.st_uid!=uid or before.st_nlink!=1):
        raise AdminError('A private result target changed; preserving it')
    temporary='.admin-'+uuid.uuid4().hex
    fd=os.open(temporary,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=descriptor)
    try:
        os.fchown(fd,uid,gid)
        with os.fdopen(fd,'wb') as stream:
            stream.write(data); stream.flush(); os.fsync(stream.fileno())
        try:
            after=os.stat(name,dir_fd=descriptor,follow_symlinks=False)
        except FileNotFoundError:
            after=None
        if (None if before is None else (before.st_dev,before.st_ino,before.st_mtime_ns,before.st_ctime_ns)) != (None if after is None else (after.st_dev,after.st_ino,after.st_mtime_ns,after.st_ctime_ns)):
            raise AdminError('A private result target changed; preserving it')
        os.replace(temporary,name,src_dir_fd=descriptor,dst_dir_fd=descriptor)
        os.fsync(descriptor)
    finally:
        os.unlink(temporary,dir_fd=descriptor) if _exists(descriptor,temporary) else None


def _exists(descriptor,name):
    try:
        os.stat(name,dir_fd=descriptor,follow_symlinks=False)
        return True
    except FileNotFoundError:
        return False


def _export_paths(value,root,target):
    if isinstance(value,dict):
        return {key:_export_paths(item,root,target) for key,item in value.items()}
    if isinstance(value,list):
        return [_export_paths(item,root,target) for item in value]
    if isinstance(value,str) and (value==str(root) or value.startswith(str(root)+'/')):
        return str(target)+value[len(str(root)):]
    return value


def apply_request(path, *, runner=None,probe=None):
    """Root system steps only; no client login or user-selected executable."""
    uid,gid=_caller()
    descriptor,value=read_request(path,uid)
    try:
        import network_setup as n
        root=_root_directory(WORK_DIR/str(uid))
        # Authoritative state is deliberately root-owned. Polkit's original UID
        # applies only to exported files; never make root work caller-writable.
        previous_owner=n._private_owner
        n._private_owner=lambda:0
        try:
            with n._lock(root,runner or n.CommandRunner()):
                ticket=root/('admin-'+value['ticket']+'.done.json')
                if ticket.exists():
                    result=n._load(ticket)
                else:
                    options={**value['config'],'state_dir':str(root),'host_root':HOST_ROOT,
                        'system_root':'/','platform':'linux','allow_login':False}
                    cfg=n._config(n.NetworkConfig(**options))
                    active=runner or n.CommandRunner(); inspection=probe or n.NetworkProbe()
                    manifest=n._load(root/'manifest.json',{'version':1,'identity':n._identity(cfg),'config':cfg,'files':{}})
                    previous=manifest.get('config',{})
                    owns_host=any(str(target) in manifest.get('files',{}) for target in n._host_paths(previous).values()) if previous else False
                    protected=('platform','server_url','host_root','system_root','https_mode','backend_port','headscale_user') if owns_host else ('platform','system_root')
                    if manifest.get('files') and any(previous.get(key)!=cfg.get(key) for key in protected):
                        raise AdminError('This user already owns another system network installation; preserve its saved configuration')
                    plan=n.plan_network(cfg,active,inspection)
                    blockers=[item for item in plan['blockers'] if item['kind']!='login_permission_required']
                    if blockers:
                        result={'phase':'blocked','completed':[],'actions':blockers,'status':plan['discovery']}
                    else:
                        completed=[]
                        try:
                            if cfg['choice']=='connect':
                                n._install_client(cfg,active,manifest,root); completed.append('install_client')
                            else:
                                for name,function in (('host_prepare',n._prepare_host),('host_validate',n._validate_host),('host_start',n._start_host)):
                                    if name=='host_validate': function(cfg,active,root)
                                    else: function(cfg,active,manifest,root)
                                    completed.append(name)
                                n._bootstrap_host(cfg,active,inspection,root); completed.append('host_bootstrap')
                                n._verify_public_host(cfg,inspection); completed.append('host_https_check')
                                if value['config'].get('allow_login') and cfg['allow_install']:
                                    n._install_client(cfg,active,manifest,root); completed.append('install_client')
                            result={'phase':'administrator_finished','completed':completed,'actions':[],
                                    'status':n.network_status(cfg,active,inspection)}
                        except (n.NetworkSetupError,OSError,ValueError):
                            result={'phase':'failed','completed':completed,'actions':[],
                                'error':'Network installation did not finish; saved administrator progress is retained for retry',
                                'status':plan['discovery']}
                    n._save(ticket,result)
                for name in ('api-key.secret','server.json','manifest.json','validation.json'):
                    source=root/name
                    if source.exists():
                        _trusted(source)
                        data=source.read_bytes()
                        if len(data)>1024*1024:
                            raise AdminError('Administrator result is too large')
                        if name.endswith('.json'):
                            # Metadata points at the exported credential/state,
                            # never an unreadable root-private path.
                            data=json.dumps(_export_paths(json.loads(data),root,Path(os.path.abspath(path)).parent)).encode()
                        _atomic_export(descriptor,name,data,uid,gid)
                _atomic_export(descriptor,'admin-'+value['ticket']+'.result.json',json.dumps(result).encode(),uid,gid)
                return result
        finally:
            n._private_owner=previous_owner
    finally:
        os.close(descriptor)


def main(argv=None):
    args=sys.argv[1:] if argv is None else argv
    if len(args)!=2 or args[0]!='--request':
        print('Open network installation from the Syncslop dashboard',file=sys.stderr)
        return 2
    try:
        _caller()
        os.environ['PATH']='/usr/sbin:/usr/bin:/sbin:/bin'
        with trusted_installation():
            # Isolated Python excludes user code; add only the checked root copy.
            sys.path.insert(0,str(TRUSTED_DIR))
            apply_request(args[1])
        return 0
    except (AdminError,OSError,ValueError,KeyError):
        print('Network administrator request failed safely; retry from the dashboard',file=sys.stderr)
        return 1


if __name__=='__main__':
    raise SystemExit(main())
