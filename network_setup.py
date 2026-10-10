"""Opt-in, resumable Tailscale/Headscale setup with an inspectable command plan.

No imports from the legacy installer, no remote shells, and no credential values
in argv, plans, progress, or exception messages. See templates/docs/network-setup.md.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
import base64
import errno
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import platform as platform_module
import re
import secrets
import shutil
import socket
import ssl
import stat
import subprocess
import tarfile
import tempfile
import time
from urllib import error, parse, request


HEADSCALE_VERSION = '0.29.4'
TAILSCALE_VERSION = '1.104.1'
TAILSCALE_CAPABILITY_VERSION = 148  # v1.104.1 tailcfg.CurrentCapabilityVersion.
CADDY_VERSION = '2.11.7'
HEADSCALE_SHA256 = {
    'amd64': '212ed0a884c0d3541e094c4bebbe94397df6f4e01bd3d7f059c520cb55e0d757',
    'arm64': 'cbad8f02524cc6a94955a107a72e1d4cc652ae3f22e740d5c60884e7f384d60e',
}
CADDY_SHA512 = {
    'amd64': 'a7a433a1b133efc3c8d10eb0b99d52a24b5ef5c322dc77f5282182b1c0402139ab83f3a99f0c52409df77d20123fb0b523edad8a66d8f5e49136197bf61ef0e7',
    'arm64': '3db36ba90c7a6e8dda40ee3dd71fa08844c76b5fb08f61b31e5e78d2ed38e71c51dc7baed875e50d1ca1279196e84302967237386ae87c91ae9f2aaceada682e',
}
WINDOWS_SHA256 = {
    'amd64': '6da8bcdb0d45a214cae0e8a88c2987ad48dec134bf04dffb9c05f1354c02b0b4',
    'arm64': 'cb9688912eb48faf2f752b084ee638d80545832634da5f1885514041071c95d0',
    'x86': '98f804a1d4ac3358d7dce484cf7c40787517ddab7ef134264143fdf83ad8a4fb',
}
TAILSCALE_APT_PUBLISHED_FILE_SHA256 = '3e03dacf222698c60b8e2f990b809ca1b3e104de127767864284e6c228f1fb39'
MARKER = '# Managed by Syncslop network setup.\n'
SERVICE_NAMES = ('syncslop-headscale.service', 'syncslop-network-https.service')


class NetworkSetupError(ValueError):
    """A safe, credential-free error intended for the local setup UI."""


class HeadscaleAPIError(NetworkSetupError):
    def __init__(self, status_code):
        self.status_code = status_code
        super().__init__('Headscale API request failed (HTTP ' + str(status_code)
                         + '). Verify the private API key, its expiry, and administrator permission.')


@dataclass(frozen=True)
class NetworkConfig:
    choice: str = 'existing'
    state_dir: str | Path = ''
    server_url: str = ''
    platform: str = 'auto'
    endpoint_urls: tuple[str, ...] = ()
    tailscale_binary: str = ''
    allow_install: bool = False
    allow_login: bool = False
    allow_host: bool = False
    replace_existing_login: bool = False
    auth_key_file: str | Path | None = None
    api_key_file: str | Path | None = None
    headscale_user: str = 'syncslop'
    host_root: str | Path = '/opt/syncslop-network'
    system_root: str | Path = '/'
    https_mode: str = 'caddy'
    public_ip: str = ''
    additional_public_ips: tuple[str, ...] = ()
    public_ports_confirmed: bool = False
    proxy_confirmed: bool = False
    backend_port: int = 18080
    unattended: bool = False


def _platform(value):
    if value != 'auto':
        if value not in ('linux', 'windows', 'android'):
            raise NetworkSetupError('Choose Linux, native Windows, or Android.')
        return value
    if os.environ.get('ANDROID_ROOT') or os.environ.get('TERMUX_VERSION'):
        return 'android'
    return 'windows' if os.name == 'nt' else ('linux' if platform_module.system() == 'Linux' else 'unsupported')


def _arch():
    return {'x86_64': 'amd64', 'AMD64': 'amd64', 'aarch64': 'arm64',
            'ARM64': 'arm64', 'i386': 'x86', 'i686': 'x86'}.get(platform_module.machine(), '')


def _plain_path(value):
    path = Path(value).expanduser().absolute()
    if any(c in str(path) for c in '\n\r\0'):
        raise NetworkSetupError('Paths cannot contain line breaks or NUL.')
    for item in (path, *path.parents):
        if item.is_symlink() or (hasattr(item, 'is_junction') and item.is_junction()):
            raise NetworkSetupError('Network setup paths must not contain symbolic links.')
    return path


def _url(value, *, https=True, base=True):
    parts = parse.urlsplit(value)
    try:
        port = parts.port
    except ValueError:
        raise NetworkSetupError('Use a valid network server port.') from None
    if (parts.scheme not in (('https',) if https else ('http', 'https')) or not parts.hostname
            or parts.username or parts.password or parts.query or parts.fragment
            or (base and parts.path not in ('', '/')) or any(c.isspace() for c in value)):
        raise NetworkSetupError('Use an HTTPS server base URL without credentials, query, or path.' if https
                                else 'Use an HTTP or HTTPS endpoint URL without credentials or query.')
    host = parts.hostname.encode('idna').decode('ascii').lower()
    if not re.fullmatch(r'[a-z0-9.:\-]+', host):
        raise NetworkSetupError('Use a valid DNS name or IP address.')
    authority = '[' + host + ']' if ':' in host else host
    if port and not (parts.scheme == 'https' and port == 443):
        authority += ':' + str(port)
    return parse.urlunsplit((parts.scheme, authority, parts.path.rstrip('/'), '', ''))


def _config(value):
    cfg = value if isinstance(value, NetworkConfig) else NetworkConfig(**value)
    d = asdict(cfg)
    if cfg.choice not in ('existing', 'connect', 'host'):
        raise NetworkSetupError('Choose existing, connect, or host.')
    d['platform'] = _platform(cfg.platform)
    state = cfg.state_dir or (Path(os.environ.get('LOCALAPPDATA', str(Path.home()))) / 'Syncslop/network'
                              if d['platform'] == 'windows' else Path.home() / '.local/state/syncslop-network')
    for key in ('state_dir', 'host_root', 'system_root'):
        d[key] = str(_plain_path(state if key == 'state_dir' else d[key]))
    source_root = Path(__file__).resolve().parent
    if Path(d['state_dir']) == source_root or source_root in Path(d['state_dir']).parents:
        raise NetworkSetupError('Keep private network state outside the published application source directory.')
    state_path = Path(d['state_dir'])
    broad_roots = {Path.home().absolute(), Path(os.environ.get('LOCALAPPDATA', str(Path.home()))).absolute(),
                   Path(os.environ.get('ProgramFiles', '/usr')).absolute(),
                   Path('/etc').absolute(), Path('/var').absolute(), Path('/tmp').absolute()}
    if state_path == state_path.parent or state_path in broad_roots:
        raise NetworkSetupError('Choose a dedicated private network state subdirectory.')
    for key in ('auth_key_file', 'api_key_file'):
        d[key] = str(_plain_path(d[key])) if d[key] else None
    d['endpoint_urls'] = [_url(u, https=False, base=False) for u in cfg.endpoint_urls]
    d['additional_public_ips'] = list(cfg.additional_public_ips)
    d['server_url'] = _url(cfg.server_url) if cfg.server_url else ''
    if cfg.choice in ('connect', 'host') and not d['server_url']:
        raise NetworkSetupError('Enter the Headscale HTTPS server address.')
    if not re.fullmatch(r'[a-z][a-z0-9_-]{0,62}', cfg.headscale_user):
        raise NetworkSetupError('Use a simple lowercase Headscale user name.')
    if cfg.https_mode not in ('caddy', 'existing') or not 1024 <= cfg.backend_port <= 65535:
        raise NetworkSetupError('Choose an existing HTTPS proxy or Caddy, and a backend port above 1023.')
    if cfg.tailscale_binary:
        d['tailscale_binary'] = str(_plain_path(cfg.tailscale_binary))
    return d


class CommandRunner:
    """The one subprocess boundary; overrides can run temporary fake executables."""
    def run(self, argv, *, timeout=45, input=None, env=None):
        try:
            proc = subprocess.run([str(x) for x in argv], input=input, capture_output=True,
                                  timeout=timeout, check=False, env={**os.environ, **env} if env else None)
            return {'code': proc.returncode, 'stdout': proc.stdout.decode(errors='replace'),
                    'stderr': proc.stderr.decode(errors='replace')}
        except subprocess.TimeoutExpired as exc:
            return {'code': 124, 'stdout': (exc.stdout or b'').decode(errors='replace'), 'stderr': ''}
        except OSError:
            return {'code': 127, 'stdout': '', 'stderr': ''}

    def which(self, name):
        return shutil.which(name)

    def privileged(self):
        if os.name != 'nt':
            return os.geteuid() == 0
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())


class _NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise NetworkSetupError('The server redirected the request; verify its configured base address.')


class NetworkProbe:
    """DNS, TLS, HTTP, and local listener checks; never disables TLS validation."""
    def http(self, url, *, method='GET', value=None, headers=None, timeout=8):
        body = json.dumps(value).encode() if value is not None else None
        req = request.Request(url, body, headers or {}, method=method)
        try:
            with request.build_opener(_NoRedirect()).open(req, timeout=timeout) as response:
                raw = response.read(1024 * 1024 + 1)
                if len(raw) > 1024 * 1024:
                    raise NetworkSetupError('The network server response is too large.')
                return {'code': response.status, 'body': raw}
        except error.HTTPError as exc:
            return {'code': exc.code, 'body': b''}
        except (error.URLError, TimeoutError, OSError, NetworkSetupError):
            return {'code': 0, 'body': b''}

    def dns(self, host):
        try:
            return sorted({x[4][0] for x in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)})
        except socket.gaierror:
            return []

    def tls(self, url):
        parts = parse.urlsplit(url)
        try:
            with socket.create_connection((parts.hostname, parts.port or 443), timeout=8) as stream:
                with ssl.create_default_context().wrap_socket(stream, server_hostname=parts.hostname):
                    return True
        except (OSError, ValueError):
            return False

    def port_free(self, port):
        # Bind both address families so an IPv6-only listener cannot be missed.
        for family, addr in ((socket.AF_INET, '0.0.0.0'), (socket.AF_INET6, '::')):
            try:
                with socket.socket(family) as stream:
                    if family == socket.AF_INET6:
                        stream.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
                    stream.bind((addr, port))
            except OSError as exc:
                if family == socket.AF_INET6 and exc.errno in (errno.EAFNOSUPPORT, errno.EPROTONOSUPPORT, errno.EADDRNOTAVAIL):
                    continue
                return False
        return True


def _run(runner, argv, message, *, timeout=45, env=None):
    result = runner.run(argv, timeout=timeout, **({'env': env} if env else {}))
    if result['code']:
        raise NetworkSetupError(message)
    return result['stdout']


def _json_result(runner, argv):
    result = runner.run(argv, timeout=8)
    try:
        return json.loads(result['stdout']) if result['code'] == 0 else None
    except (ValueError, TypeError):
        return None


def _client(cfg, runner):
    if cfg['tailscale_binary']:
        return cfg['tailscale_binary'] if Path(cfg['tailscale_binary']).is_file() else ''
    found = runner.which('tailscale.exe' if cfg['platform'] == 'windows' else 'tailscale')
    if found:
        return str(found)
    if cfg['platform'] == 'windows':
        path = Path(os.environ.get('ProgramFiles', r'C:\Program Files')) / 'Tailscale/tailscale.exe'
        return str(path) if path.is_file() else ''
    return ''


def _safe_ips(values):
    result = []
    for value in values or []:
        try:
            result.append(str(ipaddress.ip_address(value)))
        except ValueError:
            continue
    return result


def _discover(cfg, runner, probe):
    binary = '' if cfg['platform'] == 'android' else _client(cfg, runner)
    result = {'client_installed': bool(binary), 'client_binary': binary, 'backend_state': 'Unavailable',
              'control_url': '', 'device_addresses': [], 'peers': [], 'daemon_available': False,
              'endpoint_health': [], 'control_reachable': None, 'dns_addresses': []}
    if binary:
        status = _json_result(runner, [binary, 'status', '--json'])
        if isinstance(status, dict):
            result['daemon_available'] = True
            result['backend_state'] = status.get('BackendState', 'Unknown')
            result['device_addresses'] = _safe_ips(status.get('TailscaleIPs'))
            for peer in (status.get('Peer') or {}).values():
                result['peers'].append({'name': peer.get('HostName', ''), 'dns_name': peer.get('DNSName', ''),
                                        'addresses': _safe_ips(peer.get('TailscaleIPs')),
                                        'online': bool(peer.get('Online')), 'active': bool(peer.get('Active'))})
            result['peers'].sort(key=lambda p: (p['name'], p['dns_name']))
        prefs = _json_result(runner, [binary, 'debug', 'prefs'])
        if isinstance(prefs, dict) and prefs.get('ControlURL'):
            try:
                result['control_url'] = _url(prefs['ControlURL'])
            except NetworkSetupError:
                pass
    for url in cfg['endpoint_urls']:
        response = probe.http(url)
        result['endpoint_health'].append({'url': url, 'reachable': 200 <= response['code'] < 400,
                                           'http_status': response['code']})
    if cfg['server_url']:
        result['dns_addresses'] = probe.dns(parse.urlsplit(cfg['server_url']).hostname)
        response = probe.http(cfg['server_url'] + '/health')
        result['control_reachable'] = response['code'] == 200
    return result


def network_status(config, runner=None, probe=None):
    """Read current client addresses, peers, endpoint health, and saved progress."""
    cfg = _config(config)
    status = _discover(cfg, runner or CommandRunner(), probe or NetworkProbe())
    status['choice'] = cfg['choice']
    status['same_server'] = bool(cfg['server_url'] and cfg['server_url'] == status['control_url'])
    status['connected'] = status['backend_state'] == 'Running' and bool(status['device_addresses'])
    status['ready'] = (status['connected'] and status['same_server'] if cfg['choice'] == 'connect'
                       else (all(x['reachable'] for x in status['endpoint_health']) if status['endpoint_health']
                             else status['connected']))
    progress = _load(Path(cfg['state_dir']) / 'progress.json', {})
    status['saved_phase'] = progress.get('phase', 'not_started')
    # A control server outage does not discard cached peer identity or addresses.
    status['cached_peer_addresses_usable'] = status['connected']
    return status


def _system_path(cfg, relative):
    return Path(cfg['system_root']) / relative.lstrip('/')


def _host_paths(cfg):
    root = Path(cfg['host_root'])
    return {'binary': root / 'bin/headscale', 'config': root / 'config/headscale.yaml',
            'caddy': root / 'bin/caddy', 'caddy_config': root / 'config/Caddyfile',
            'data': _system_path(cfg, '/var/lib/syncslop-headscale'),
            'socket': _system_path(cfg, '/run/syncslop-headscale/headscale.sock'),
            'unit': _system_path(cfg, '/etc/systemd/system/' + SERVICE_NAMES[0]),
            'caddy_unit': _system_path(cfg, '/etc/systemd/system/' + SERVICE_NAMES[1])}


def render_host_files(config):
    """Deterministic version-specific config and independent systemd components."""
    cfg = _config(config)
    p = _host_paths(cfg)
    q = lambda v: json.dumps(str(v))  # JSON strings are valid YAML scalars.
    config_text = MARKER + f'''server_url: {q(cfg['server_url'])}
listen_addr: "127.0.0.1:{cfg['backend_port']}"
metrics_listen_addr: ""
grpc_listen_addr: "127.0.0.1:15043"
grpc_allow_insecure: false
trusted_proxies: ["127.0.0.1/32", "::1/128"]
noise:
  private_key_path: {q(p['data'] / 'noise_private.key')}
prefixes:
  v4: "100.64.0.0/10"
  v6: "fd7a:115c:a1e0::/48"
  allocation: sequential
derp:
  server:
    enabled: false
  urls: ["https://controlplane.tailscale.com/derpmap/default"]
  paths: []
  auto_update_enabled: true
  update_frequency: "3h"
disable_check_updates: true
node:
  expiry: "180d"
  ephemeral:
    inactivity_timeout: "30m"
database:
  type: sqlite
  sqlite:
    path: {q(p['data'] / 'db.sqlite')}
    write_ahead_log: true
    wal_autocheckpoint: 1000
tls_letsencrypt_hostname: ""
tls_cert_path: ""
tls_key_path: ""
log:
  level: warn
  format: json
policy:
  mode: file
  path: ""
dns:
  magic_dns: true
  base_domain: "syncslop.internal"
  override_local_dns: false
  nameservers:
    global: []
    split: {{}}
unix_socket: {q(p['socket'])}
unix_socket_permission: "0600"
'''
    unit = MARKER + f'''[Unit]
Description=Syncslop managed Headscale
Wants=network-online.target
After=network-online.target

[Service]
Type=simple
DynamicUser=yes
StateDirectory=syncslop-headscale
StateDirectoryMode=0700
RuntimeDirectory=syncslop-headscale
RuntimeDirectoryMode=0700
ExecStart={_unit_quote(p['binary'])} --config {_unit_quote(p['config'])} serve
WorkingDirectory={_unit_quote(p['data'])}
Restart=on-failure
RestartSec=5
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
ReadWritePaths={_unit_quote(p['data'])} {_unit_quote(p['socket'].parent)}

[Install]
WantedBy=multi-user.target
'''
    files = {str(p['config']): config_text, str(p['unit']): unit}
    if cfg['https_mode'] == 'caddy':
        host = parse.urlsplit(cfg['server_url']).hostname
        files[str(p['caddy_config'])] = MARKER + f'''{{
    admin off
}}
http://{host} {{
    handle /generate_204 {{
        respond 204
    }}
    handle {{
        redir https://{{host}}{{uri}} permanent
    }}
}}
{host} {{
    reverse_proxy 127.0.0.1:{cfg['backend_port']} {{
        header_up True-Client-IP {{remote_host}}
        header_up X-Real-IP {{remote_host}}
    }}
}}
'''
        files[str(p['caddy_unit'])] = MARKER + f'''[Unit]
Description=Syncslop managed HTTPS for Headscale
Wants=network-online.target
After=network-online.target syncslop-headscale.service

[Service]
Type=notify
DynamicUser=yes
StateDirectory=syncslop-network-https
StateDirectoryMode=0700
Environment=XDG_DATA_HOME=/var/lib/syncslop-network-https
Environment=XDG_CONFIG_HOME=/var/lib/syncslop-network-https
ExecStart={_unit_quote(p['caddy'])} run --config {_unit_quote(p['caddy_config'])} --adapter caddyfile
Restart=on-failure
RestartSec=5
AmbientCapabilities=CAP_NET_BIND_SERVICE
CapabilityBoundingSet=CAP_NET_BIND_SERVICE
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes

[Install]
WantedBy=multi-user.target
'''
    return files


def _unit_quote(value):
    return '"' + str(value).replace('\\', '\\\\').replace('"', '\\"').replace('%', '%%').replace('$', '$$') + '"'


def _load(path, default=None):
    _plain_path(path)
    return json.loads(Path(path).read_bytes()) if Path(path).exists() else default


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _identity(cfg):
    # Permissions can be granted on resume without resetting durable progress.
    return _digest(json.dumps({k: v for k, v in cfg.items() if k not in
                              ('allow_install', 'allow_login', 'allow_host', 'replace_existing_login',
                               'public_ports_confirmed', 'proxy_confirmed', 'auth_key_file', 'api_key_file')},
                             sort_keys=True).encode())


def _apt_paths(cfg):
    return (_system_path(cfg, '/usr/share/keyrings/syncslop-tailscale.gpg'),
            _system_path(cfg, '/etc/apt/sources.list.d/syncslop-tailscale.list'))


def _os_release(cfg):
    path = _system_path(cfg, '/etc/os-release')
    try:
        d = dict(re.findall(r'^([A-Z_]+)=[\"\']?([^\n\"\']*)', path.read_text(), re.M))
    except OSError:
        return None
    distro, codename = d.get('ID'), d.get('VERSION_CODENAME')
    if distro not in ('debian', 'ubuntu') or not re.fullmatch('[a-z]+', codename or ''):
        return None
    return distro, codename


def plan_network(config, runner=None, probe=None):
    """Inspect first; return a JSON-safe plan without creating files or services."""
    cfg = _config(config)
    runner, probe = runner or CommandRunner(), probe or NetworkProbe()
    discovery = _discover(cfg, runner, probe)
    plan = {'version': 1, 'identity': _identity(cfg), 'config': cfg, 'discovery': discovery,
            'steps': [], 'blockers': [], 'actions': []}
    steps, blockers, actions = plan['steps'], plan['blockers'], plan['actions']
    def step(name, description):
        steps.append({'id': name, 'description': description})
    def block(kind, description):
        blockers.append({'kind': kind, 'description': description})
    if cfg['choice'] == 'existing':
        step('inspect', 'Check selected LAN or VPN endpoints and discover existing Tailscale peers.')
        if not cfg['endpoint_urls'] and not discovery['device_addresses']:
            actions.append({'kind': 'supply_peer_endpoint', 'description': 'Enter a reachable peer URL on your LAN or existing VPN.'})
        return plan
    if cfg['platform'] not in ('linux', 'windows', 'android'):
        block('unsupported_platform', 'Automatic setup supports Linux, native Windows, and the Android Tailscale app.')
    if cfg['choice'] == 'host':
        if cfg['platform'] != 'linux':
            block('linux_host_required', 'Run this setup on a reachable Linux server; hosting does not install WSL or run a server on a phone.')
        if not cfg['allow_host']:
            block('host_permission_required', 'Choose Host Headscale and allow installation of the separately managed server services.')
        if not runner.privileged():
            block('administrator_required', 'Run the same saved setup with Linux administrator permission on the chosen host.')
        if not runner.which('systemctl') or not _system_path(cfg, '/run/systemd/system').is_dir():
            block('systemd_required', 'Choose a Linux host running systemd, or stage the files for a supported host.')
        parts = parse.urlsplit(cfg['server_url'])
        try:
            ipaddress.ip_address(parts.hostname)
            block('public_domain_required', 'Enter a public DNS domain with a trusted HTTPS certificate.')
        except ValueError:
            pass
        try:
            public_ip = ipaddress.ip_address(cfg['public_ip'])
            if not public_ip.is_global:
                raise ValueError()
            for address in cfg['additional_public_ips']:
                if not ipaddress.ip_address(address).is_global:
                    raise ValueError()
        except ValueError:
            block('public_address_required', 'Enter the public IP assigned to this host or its configured NAT gateway.')
        if not discovery['dns_addresses'] or cfg['public_ip'] not in discovery['dns_addresses']:
            block('dns_required', 'Point the server domain at the supplied public IP and wait for DNS to resolve before retrying.')
        elif set(discovery['dns_addresses']) - {cfg['public_ip'], *cfg['additional_public_ips']}:
            block('dns_other_address', 'Confirm every published A and AAAA address belongs to this reachable host; supply additional public IPs or remove stale DNS records.')
        if _arch() not in HEADSCALE_SHA256:
            block('unsupported_architecture', 'Managed Headscale binaries support Linux amd64 and arm64.')
        owned = _load(Path(cfg['state_dir']) / 'manifest.json', {}).get('files', {})
        paths = _host_paths(cfg)
        install_root = Path(cfg['host_root'])
        owns_root = any(install_root in Path(path).parents for path in owned)
        if install_root.exists() and not owns_root and (not install_root.is_dir() or any(install_root.iterdir())):
            block('unowned_directory', 'Choose a new or empty dedicated installation directory; this existing directory is preserved: ' + str(install_root))
        if cfg['system_root'] == str(Path('/').absolute()):
            if any(root == install_root or root in install_root.parents for root in (Path('/home'), Path('/root'), Path('/run/user'))):
                block('service_directory_required', 'Choose a system installation directory such as /opt/syncslop-network; the private service cannot read home directories.')
            elif any(parent.exists() and not parent.stat().st_mode & 0o001 for parent in install_root.parents):
                block('service_directory_unreachable', 'The dedicated service needs permission to traverse the installation directory parents; choose a reachable system directory.')
        targets = list(render_host_files(cfg)) + [str(paths['binary'])]
        if cfg['https_mode'] == 'caddy':
            targets.append(str(paths['caddy']))
            if parts.port not in (None, 443):
                block('https_port_required', 'Caddy provisioning uses the standard public HTTPS port 443.')
            if not cfg['public_ports_confirmed']:
                block('public_ports_required', 'Allow incoming public TCP ports 80 and 443 in the host firewall and NAT, then confirm that access.')
            for port in (80, 443):
                if str(paths['caddy_unit']) not in owned and not probe.port_free(port):
                    block('port_in_use', f'TCP port {port} is already used. Choose the existing HTTPS proxy option.')
        else:
            if not cfg['proxy_confirmed']:
                block('proxy_required', f'Configure the existing HTTPS proxy for {cfg["server_url"]} to 127.0.0.1:{cfg["backend_port"]}, including the Tailscale POST upgrade, then confirm.')
            if not probe.tls(cfg['server_url']):
                block('trusted_https_required', 'The existing proxy must be reachable with a trusted certificate for the server domain.')
        for path in targets:
            _plain_path(path)
            if Path(path).exists() and path not in owned:
                block('unowned_path', 'A target already exists outside this installation: ' + path)
            elif Path(path).exists() and _digest(Path(path).read_bytes()) not in (owned[path].get('sha256'), owned[path].get('pending_sha256')):
                block('edited_owned_path', 'A managed target was edited outside setup and is preserved: ' + path)
        if str(paths['unit']) not in owned and not probe.port_free(cfg['backend_port']):
            block('backend_port_in_use', 'Choose a free Headscale backend port.')
        if str(paths['unit']) not in owned and not probe.port_free(15043):
            block('admin_port_in_use', 'The managed local gRPC port 15043 is already occupied.')
        for name, description in [('host_prepare', 'Download verified Headscale and render the owned config and service files.'),
                                  ('host_validate', 'Run the official Headscale configtest before starting services.'),
                                  ('host_start', 'Enable the separately named Headscale and HTTPS services.'),
                                  ('host_bootstrap', 'Create a private local API key and the selected Headscale user.'),
                                  ('host_https_check', 'Verify the public HTTPS Headscale health endpoint.')]:
            step(name, description)
    already_connected = (discovery['control_url'] == cfg['server_url'] and discovery['backend_state'] == 'Running'
                         and bool(discovery['device_addresses']))
    if cfg['choice'] == 'connect' and not discovery['control_reachable'] and not already_connected:
        block('server_unreachable', 'The Headscale HTTPS health endpoint is unreachable. Verify the address, DNS, certificate, and server health.')
    if cfg['platform'] == 'android':
        if cfg['choice'] == 'connect':
            step('android_handoff', 'Hand off locally to the official Android app and request VPN consent on the device.')
        return plan
    if cfg['choice'] == 'connect' or cfg['allow_login']:
        same = discovery['control_url'] == cfg['server_url']
        if discovery['backend_state'] == 'Running' and discovery['device_addresses'] and same:
            step('inspect', 'Keep the existing connection to this Headscale server and check peer addresses.')
            return plan
        if discovery['backend_state'] == 'Running' and not discovery['control_url'] and not cfg['replace_existing_login']:
            block('control_server_unknown', 'The existing control server could not be inspected. Grant client inspection permission, or explicitly allow account switching.')
        if discovery['control_url'] and not same and discovery['backend_state'] not in ('NeedsLogin', 'NoState', 'Unavailable') and not cfg['replace_existing_login']:
            block('existing_login', 'The client uses another control server. Explicitly allow account switching before connecting.')
        if not cfg['allow_login']:
            block('login_permission_required', 'Allow this device to log in to the supplied Headscale server.')
        if not discovery['client_installed']:
            if not cfg['allow_install']:
                block('client_install_permission_required', 'Allow installation of the official Tailscale client.')
            if not runner.privileged():
                block('administrator_required', 'Resume this saved setup with administrator permission to install Tailscale.')
            if cfg['platform'] == 'linux' and not _os_release(cfg):
                block('supported_package_manager_required', 'Install the official Tailscale client for this Linux distribution, then resume. Automatic signed-package installation supports Debian and Ubuntu.')
            if cfg['platform'] == 'linux':
                owned = _load(Path(cfg['state_dir']) / 'manifest.json', {}).get('files', {})
                for target in _apt_paths(cfg):
                    if target.exists() and str(target) not in owned:
                        block('unowned_repository', 'An existing repository file is preserved: ' + str(target))
            if cfg['platform'] == 'windows' and _arch() not in WINDOWS_SHA256:
                block('unsupported_architecture', 'Native Windows MSI installation supports amd64, arm64, and x86.')
            step('install_client', 'Install the official signed Linux package or verified native Windows MSI.')
        elif not discovery['daemon_available']:
            actions.append({'kind': 'start_existing_client', 'description': 'Start the existing Tailscale service or app, then resume; existing services are not taken over.'})
            block('client_service_unavailable', 'The installed Tailscale daemon did not answer its status request.')
        step('connect_login', 'Log in using a private auth-key file, or open the local browser registration action.')
    step('inspect', 'Check the resulting addresses, peers, and selected endpoints.')
    return plan


def _private_dir(path, runner=None):
    path = _plain_path(path)
    created = not path.exists()
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.name == 'nt':
        _windows_private(path, runner or CommandRunner(), directory=True)
    else:
        owner = _private_owner()
        if created and os.geteuid() == 0 and owner != 0:
            import pwd
            try:
                group = pwd.getpwuid(owner).pw_gid
            except KeyError:
                group = -1
            os.chown(path, owner, group)
        if path.stat().st_uid not in (os.geteuid(), owner):
            raise NetworkSetupError('Private network state must belong to the current user.')
        path.chmod(0o700)
    return path


def _private_owner():
    # An explicitly elevated Linux invocation may resume the original user's
    # private state. No other users' credential files are accepted.
    polkit_uid = os.environ.get('PKEXEC_UID', '')
    if os.name != 'nt' and os.geteuid() == 0 and re.fullmatch(r'[0-9]+', polkit_uid):
        import pwd
        try:
            return pwd.getpwuid(int(polkit_uid)).pw_uid
        except KeyError:
            raise NetworkSetupError('The permission dialog did not identify a local account.') from None
    sudo_uid = os.environ.get('SUDO_UID', '')
    if os.name != 'nt' and os.geteuid() == 0 and re.fullmatch(r'[0-9]+', sudo_uid):
        return int(sudo_uid)
    return os.geteuid() if os.name != 'nt' else None


def _windows_private(path, runner, directory=False):
    # SID avoids localized account names and shell quoting. argv never contains a key.
    out = _run(runner, ['whoami', '/user', '/fo', 'csv', '/nh'], 'Cannot identify the Windows account.')
    sid = re.search(r'S-1-[0-9-]+', out)
    if not sid:
        raise NetworkSetupError('Cannot secure private files for the Windows account.')
    user_sid = sid.group()
    security = 'DirectorySecurity' if directory else 'FileSecurity'
    inheritance = 'ContainerInherit,ObjectInherit' if directory else 'None'
    # Replace the DACL rather than only removing inherited rules: pre-existing
    # explicit grants to another account must not remain on a private file.
    script = ("$ErrorActionPreference='Stop'; $p=" + _ps_path(path) + "; "
              "$a=New-Object System.Security.AccessControl." + security + "; "
              "$a.SetAccessRuleProtection($true,$false); "
              "$u=New-Object System.Security.Principal.SecurityIdentifier('" + user_sid + "'); "
              "$a.SetOwner($u); "
              "foreach($id in @('" + user_sid + "','S-1-5-18','S-1-5-32-544')) { "
              "$s=New-Object System.Security.Principal.SecurityIdentifier($id); "
              "$r=New-Object System.Security.AccessControl.FileSystemAccessRule($s,'FullControl','" + inheritance + "','None','Allow'); "
              "$a.AddAccessRule($r) }; [System.IO." + ("Directory" if directory else "File") + "]::SetAccessControl($p,$a)")
    _run(runner, _powershell_argv(script),
         'Windows could not restrict the private network file ACL.')


def _powershell_argv(script):
    # EncodedCommand avoids PowerShell's different treatment of arguments after
    # -Command. It encodes trusted code and safely quoted paths, never secrets.
    encoded = base64.b64encode(script.encode('utf-16-le')).decode('ascii')
    return ['powershell.exe', '-NoProfile', '-NonInteractive', '-EncodedCommand', encoded]


def _ps_path(path):
    return "'" + str(path).replace("'", "''") + "'"


def _atomic(path, data, mode=0o600, runner=None):
    path = _plain_path(path)
    if mode == 0o600:
        _private_dir(path.parent, runner)
    else:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not isinstance(data, bytes):
        data = data.encode()
    fd, temp = tempfile.mkstemp(prefix='.network-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            if os.name != 'nt':
                os.fchmod(stream.fileno(), mode)
                if mode == 0o600 and os.geteuid() == 0:
                    os.fchown(stream.fileno(), path.parent.stat().st_uid, path.parent.stat().st_gid)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if os.name == 'nt' and mode == 0o600:
            _windows_private(Path(temp), runner or CommandRunner())
        os.replace(temp, path)
        if os.name != 'nt':
            directory = os.open(path.parent, os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0))
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    finally:
        Path(temp).unlink(missing_ok=True)


def _save(path, value, runner=None):
    _atomic(path, json.dumps(value, indent=2, sort_keys=True) + '\n', runner=runner)


@contextmanager
def _lock(state_dir, runner):
    root = _private_dir(state_dir, runner)
    path = root / 'setup.lock'
    _plain_path(path)
    with path.open('a+b') as stream:
        if os.name == 'nt':
            import msvcrt
            if path.stat().st_size == 0:
                stream.write(b'0'); stream.flush()
            stream.seek(0)
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                raise NetworkSetupError('Another network setup is already running.') from None
        else:
            import fcntl
            os.fchmod(stream.fileno(), 0o600)
            if os.geteuid() == 0:
                os.fchown(stream.fileno(), root.stat().st_uid, -1)
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise NetworkSetupError('Another network setup is already running.') from None
        try:
            yield root
        finally:
            if os.name == 'nt':
                stream.seek(0); msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


def read_secret_file(path):
    """Read a user-owned private file; callers must never print the returned value."""
    path = _plain_path(path)
    if not path.is_file() or path.stat().st_size > 16384:
        raise NetworkSetupError('Provide a small private credential file.')
    if os.name != 'nt' and (path.stat().st_mode & 0o077 or path.stat().st_uid not in (os.geteuid(), _private_owner())):
        raise NetworkSetupError('Credential files must belong to the current user and have mode 0600.')
    if os.name == 'nt':
        # Supplied files allow only this account, SYSTEM, and Administrators.
        script = "$ErrorActionPreference='Stop'; $p=" + _ps_path(path) + "; $u=[System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value; $a=[System.IO.File]::GetAccessControl($p); $bad=$a.Access | Where-Object { $_.AccessControlType -eq 'Allow' -and $_.IdentityReference.Translate([System.Security.Principal.SecurityIdentifier]).Value -notin @($u,'S-1-5-18','S-1-5-32-544') }; if($bad){exit 1}"
        _run(CommandRunner(), _powershell_argv(script),
             'Remove broad read permissions from the Windows credential file.')
    value = path.read_text().strip()
    if not value or any(c.isspace() for c in value):
        raise NetworkSetupError('The credential file must contain one nonempty key.')
    return value


def store_secret(state_dir, name, value, runner=None):
    """Store a secret supplied through stdin/local UI; return only its private path."""
    if name not in ('auth-key', 'api-key', 'auth-id') or not isinstance(value, str) or not value.strip() or any(c.isspace() for c in value.strip()):
        raise NetworkSetupError('Provide one nonempty credential and a supported private credential name.')
    root = _private_dir(state_dir, runner)
    target = root / (name + '.secret')
    _atomic(target, value.strip() + '\n', runner=runner)
    return str(target)


def _download_verified(url, digest, algorithm='sha256', limit=120 * 1024 * 1024):
    # Release hashes are pinned in this module, not accepted from the same response.
    try:
        with request.urlopen(url, timeout=60) as response:
            data = response.read(limit + 1)
    except (error.URLError, OSError):
        raise NetworkSetupError('The official package download failed; resume when the network is available.') from None
    if len(data) > limit or hashlib.new(algorithm, data).hexdigest() != digest:
        raise NetworkSetupError('Official download checksum verification failed; no package was executed.')
    return data


def _allowed_files(cfg):
    p = _host_paths(cfg)
    return set(render_host_files(cfg)) | {str(p['binary']), str(p['caddy']), *(str(x) for x in _apt_paths(cfg))}


def _owned_write(path, data, cfg, manifest, root, mode=0o644, runner=None):
    """Journal before replace; reruns tolerate crashes between journal and write."""
    path = _plain_path(path)
    if str(path) not in _allowed_files(cfg):
        raise NetworkSetupError('Attempt to write a path outside the installation plan.')
    data = data if isinstance(data, bytes) else data.encode()
    files = manifest.setdefault('files', {})
    entry = files.get(str(path))
    old = path.read_bytes() if path.exists() else None
    if entry is None:
        if old is not None:
            raise NetworkSetupError('An unowned target already exists; it was preserved: ' + str(path))
        entry = files[str(path)] = {'original': None, 'sha256': None, 'mode': mode}
    if old is not None and _digest(old) not in (entry.get('sha256'), entry.get('pending_sha256')):
        raise NetworkSetupError('A managed file changed outside setup; it was preserved: ' + str(path))
    if old == data:
        entry['sha256'] = _digest(data)
        entry.pop('pending_sha256', None)
        _save(root / 'manifest.json', manifest, runner)
        return
    if old is not None:
        backup = root / 'backups' / _digest(old)
        _atomic(backup, old, runner=runner)
        entry.setdefault('backups', []).append(str(backup))
    entry['pending_sha256'] = _digest(data)
    _save(root / 'manifest.json', manifest, runner)
    _atomic(path, data, mode, runner)
    entry['sha256'] = entry.pop('pending_sha256')
    _save(root / 'manifest.json', manifest, runner)


def _install_client(cfg, runner, manifest, root):
    if _client(cfg, runner):
        return
    if not cfg['allow_install'] or not runner.privileged():
        raise NetworkSetupError('Official client installation needs explicit permission and administrator access.')
    if cfg['system_root'] != str(Path('/').absolute()):
        raise NetworkSetupError('Client packages cannot be installed from a staging root.')
    if cfg['platform'] == 'windows':
        arch = _arch()
        name = f'tailscale-setup-{TAILSCALE_VERSION}-{arch}.msi'
        data = _download_verified('https://pkgs.tailscale.com/stable/' + name, WINDOWS_SHA256[arch])
        target = root / name
        _atomic(target, data, runner=runner)
        # Authenticode independently checks Windows trust and publisher before MSI.
        script = "$ErrorActionPreference='Stop'; $s=Get-AuthenticodeSignature -LiteralPath " + _ps_path(target) + "; if($s.Status -ne 'Valid' -or $s.SignerCertificate.Subject -notmatch 'O=Tailscale(,| Inc)'){exit 1}"
        _run(runner, _powershell_argv(script),
             'The native Windows installer signature or Tailscale publisher is invalid.')
        result = runner.run(['msiexec.exe', '/i', str(target), '/quiet', '/norestart'], timeout=180)
        if result['code'] not in (0, 3010):
            raise NetworkSetupError('Windows MSI installation failed; resume with administrator permission.')
        manifest['client_reboot_required'] = result['code'] == 3010
    elif cfg['platform'] == 'linux':
        release = _os_release(cfg)
        if not release:
            raise NetworkSetupError('Automatic client packages require Debian or Ubuntu.')
        distro, codename = release
        key, source = _apt_paths(cfg)
        key_data = _download_verified(f'https://pkgs.tailscale.com/stable/{distro}/{codename}.noarmor.gpg',
                                      TAILSCALE_APT_PUBLISHED_FILE_SHA256)
        repo = MARKER + f'deb [signed-by={key}] https://pkgs.tailscale.com/stable/{distro} {codename} main\n'
        _owned_write(key, key_data, cfg, manifest, root, runner=runner)
        _owned_write(source, repo, cfg, manifest, root, runner=runner)
        _run(runner, ['apt-get', 'update'], 'Signed Tailscale repository update failed.', timeout=180)
        _run(runner, ['apt-get', 'install', '-y', 'tailscale=' + TAILSCALE_VERSION],
             'Installing the signed Tailscale package failed.', timeout=180)
        _run(runner, ['systemctl', 'enable', '--now', 'tailscaled.service'],
             'Tailscale installed, but its service could not be started.')
    else:
        raise NetworkSetupError('Use the official Tailscale Android app.')
    manifest['client_installed_by_setup'] = True
    _save(root / 'manifest.json', manifest, runner)
    if not _client(cfg, runner):
        raise NetworkSetupError('The package finished but the native Tailscale CLI is unavailable; resume after installation or reboot.')


def _prepare_host(cfg, runner, manifest, root):
    p = _host_paths(cfg)
    arch = _arch()
    if arch not in HEADSCALE_SHA256:
        raise NetworkSetupError('There is no pinned Headscale binary for this architecture.')
    directories = manifest.setdefault('directories', {})
    for path in (Path(cfg['host_root']), p['binary'].parent, p['config'].parent):
        path = _plain_path(path)
        if str(path) not in directories:
            directories[str(path)] = {'original_mode': stat.S_IMODE(path.stat().st_mode) if path.exists() else None}
    _save(root / 'manifest.json', manifest, runner)
    if not p['binary'].exists():
        data = _download_verified(f'https://github.com/juanfont/headscale/releases/download/v{HEADSCALE_VERSION}/headscale_{HEADSCALE_VERSION}_linux_{arch}', HEADSCALE_SHA256[arch])
        _owned_write(p['binary'], data, cfg, manifest, root, mode=0o755, runner=runner)
    if _digest(p['binary'].read_bytes()) != HEADSCALE_SHA256[arch]:
        raise NetworkSetupError('The managed Headscale binary no longer matches its pinned checksum.')
    for path, content in render_host_files(cfg).items():
        _owned_write(path, content, cfg, manifest, root, runner=runner)
    # Parent directories must be traversable by systemd's dedicated dynamic user.
    for path in (Path(cfg['host_root']), p['binary'].parent, p['config'].parent):
        _plain_path(path).chmod(0o755)
    if cfg['https_mode'] == 'caddy' and not p['caddy'].exists():
        data = _download_verified(f'https://github.com/caddyserver/caddy/releases/download/v{CADDY_VERSION}/caddy_{CADDY_VERSION}_linux_{arch}.tar.gz', CADDY_SHA512[arch], 'sha512')
        import io
        with tarfile.open(fileobj=io.BytesIO(data), mode='r:gz') as archive:
            member = archive.getmember('caddy')
            if not member.isfile() or member.size > 120 * 1024 * 1024:
                raise NetworkSetupError('The verified Caddy archive contains no ordinary binary.')
            binary = archive.extractfile(member).read()
        _owned_write(p['caddy'], binary, cfg, manifest, root, mode=0o755, runner=runner)


def _validate_host(cfg, runner, root):
    p = _host_paths(cfg)
    version = _run(runner, [str(p['binary']), 'version'], 'Cannot run the downloaded Headscale binary.')
    if HEADSCALE_VERSION not in version:
        raise NetworkSetupError('The managed Headscale binary has the wrong version.')
    _run(runner, [str(p['binary']), '--config', str(p['config']), 'configtest'],
         'Official Headscale configtest rejected the rendered configuration.')
    if cfg['https_mode'] == 'caddy':
        _run(runner, [str(p['caddy']), 'adapt', '--config', str(p['caddy_config']), '--adapter', 'caddyfile', '--validate'],
             'The managed Caddy HTTPS configuration is invalid.',
             env={'XDG_DATA_HOME': str(root / 'validation-caddy-data'),
                  'XDG_CONFIG_HOME': str(root / 'validation-caddy-config')})
    _save(root / 'validation.json', {'headscale_version': HEADSCALE_VERSION,
                                   'config_sha256': _digest(p['config'].read_bytes()),
                                   'headscale_configtest': 'passed',
                                   'caddy_config_validated': cfg['https_mode'] == 'caddy'}, runner)


def _start_host(cfg, runner, manifest, root):
    if not cfg['allow_host'] or not runner.privileged() or cfg['platform'] != 'linux':
        raise NetworkSetupError('Starting the managed server needs explicit Linux administrator permission.')
    services = [SERVICE_NAMES[0]] + ([SERVICE_NAMES[1]] if cfg['https_mode'] == 'caddy' else [])
    # Save intent before systemd; rollback can find a service after a process crash.
    manifest['services'] = services
    _save(root / 'manifest.json', manifest, runner)
    _run(runner, ['systemctl', 'daemon-reload'], 'systemd could not load the managed services.')
    for service in services:
        _run(runner, ['systemctl', 'enable', '--now', service], 'The managed service could not be started: ' + service)
        _run(runner, ['systemctl', 'is-active', '--quiet', service], 'The managed service is not active: ' + service)


def _bootstrap_host(cfg, runner, probe, root):
    p = _host_paths(cfg)
    api_file = root / 'api-key.secret'
    def create_key():
        raw = _run(runner, [str(p['binary']), '--config', str(p['config']), '--output', 'json',
                            'apikeys', 'create', '--expiration', '90d'], 'Could not create the private managed Headscale API key.')
        try:
            value = json.loads(raw)
        except ValueError:
            raise NetworkSetupError('Headscale returned an unexpected API-key format.') from None
        if not isinstance(value, str):
            raise NetworkSetupError('Headscale returned an unexpected API-key format.')
        if api_file.exists():
            old = api_file.read_bytes()
            _atomic(root / 'backups' / _digest(old), old, runner=runner)
        store_secret(root, 'api-key', value, runner)
    if not api_file.exists():
        create_key()
    # Bootstrap through loopback HTTP without exposing credentials to a process.
    api = HeadscaleAPI(cfg['server_url'], api_file, probe=probe,
                       local_url='http://127.0.0.1:' + str(cfg['backend_port']))
    try:
        user = api.ensure_user(cfg['headscale_user'], create=True)
    except HeadscaleAPIError as exc:
        if exc.status_code != 401:
            raise
        # This is the owned local host, with explicit administrator permission.
        # Remote client setup never renews an administrator's API credentials.
        create_key()
        user = api.ensure_user(cfg['headscale_user'], create=True)
    _save(root / 'server.json', {'server_url': cfg['server_url'], 'user_id': user['id'],
                                'user_name': cfg['headscale_user'], 'api_key_file': str(api_file)}, runner)


def _verify_public_host(cfg, probe):
    if probe.http(cfg['server_url'] + '/health')['code'] != 200:
        raise NetworkSetupError('Headscale is installed, but public HTTPS health is not reachable yet. Check DNS, firewall/NAT, and certificate issuance, then resume; the services and credentials are preserved.')
    path = '/key?v=' + str(TAILSCALE_CAPABILITY_VERSION)
    public = probe.http(cfg['server_url'] + path)
    local = probe.http('http://127.0.0.1:' + str(cfg['backend_port']) + path)
    try:
        public_key, local_key = json.loads(public['body']), json.loads(local['body'])
    except (ValueError, TypeError):
        public_key, local_key = None, None
    if (public['code'] != 200 or local['code'] != 200 or not isinstance(local_key, dict)
            or not local_key or public_key != local_key):
        raise NetworkSetupError('The public HTTPS proxy does not serve this managed Headscale identity. Correct its upstream and Tailscale protocol forwarding, then resume.')


def _action(root, kind, payload, runner):
    # Tokens identify a local private action, never grant remote admin access.
    token = secrets.token_urlsafe(24)
    path = root / 'actions' / (token + '.json')
    _atomic(path, json.dumps({'kind': kind, **payload}), runner=runner)
    return {'kind': kind, 'token': token, 'private_file': str(path)}


def read_action(state_dir, token):
    """Local UI only. Do not serialize the returned auth URLs/keys into telemetry."""
    if not re.fullmatch(r'[A-Za-z0-9_-]{32}', token):
        raise NetworkSetupError('Invalid local action token.')
    return _load(_plain_path(state_dir) / 'actions' / (token + '.json'))


def _android_handoff(cfg, root, runner):
    previous = _load(root / 'android-action.json', {})
    if previous.get('server_url') == cfg['server_url'] and previous.get('action'):
        return previous['action']
    action = _action(root, 'android_tailscale', {
        'server_url': cfg['server_url'], 'package': 'com.tailscale.ipn',
        'install_intent': {'action': 'android.intent.action.VIEW', 'uri': 'market://details?id=com.tailscale.ipn'},
        'open_intent': {'action': 'android.intent.action.MAIN', 'category': 'android.intent.category.LAUNCHER', 'package': 'com.tailscale.ipn'},
        'instructions': ['Open Tailscale Settings → Accounts → Use an alternate server.',
                         'Enter the supplied Headscale server URL and finish registration.',
                         'Approve the Android VPN permission in Tailscale on this device.'],
        'auth_key_file': cfg['auth_key_file'], 'requires_local_vpn_consent': True,
        'completion': 'Confirm using complete_android_handoff after checking the selected peer endpoint.'}, runner)
    _save(root / 'android-action.json', {'server_url': cfg['server_url'], 'action': action}, runner)
    return action


def complete_android_handoff(config, token, *, vpn_consent_confirmed, server_confirmed, probe=None):
    """Called by the APK after local user consent; endpoint health is verified here."""
    cfg = _config(config)
    action = read_action(cfg['state_dir'], token)
    if not action or action.get('kind') != 'android_tailscale' or action.get('server_url') != cfg['server_url']:
        raise NetworkSetupError('The Android handoff does not match this server.')
    if not vpn_consent_confirmed or not server_confirmed:
        raise NetworkSetupError('Finish Tailscale server selection and Android VPN consent locally.')
    if not cfg['endpoint_urls']:
        raise NetworkSetupError('Supply a peer endpoint to verify the Android VPN connection.')
    status = network_status(cfg, probe=probe)
    if not all(x['reachable'] for x in status['endpoint_health']):
        raise NetworkSetupError('Android consent is confirmed, but the selected peer is still unreachable.')
    with _lock(cfg['state_dir'], CommandRunner()) as root:
        progress = _load(root / 'progress.json', {})
        progress.update({'phase': 'ready', 'android_confirmed': True, 'actions': []})
        _save(root / 'progress.json', progress)
    return {'phase': 'ready', 'status': status, 'actions': []}


def _login(cfg, runner, probe, root, secret_provider):
    status = _discover(cfg, runner, probe)
    if status['control_url'] == cfg['server_url'] and status['backend_state'] == 'Running' and status['device_addresses']:
        return None
    if not cfg['allow_login']:
        raise NetworkSetupError('Device login requires explicit opt-in.')
    if status['control_url'] and status['control_url'] != cfg['server_url'] and status['backend_state'] not in ('NeedsLogin', 'NoState', 'Unavailable') and not cfg['replace_existing_login']:
        raise NetworkSetupError('Allow switching the existing Tailscale account before login.')
    binary = _client(cfg, runner)
    if not binary:
        raise NetworkSetupError('Install the native Tailscale client before login.')
    if not status['daemon_available']:
        raise NetworkSetupError('Start the native Tailscale service before login.')
    previous = _load(root / 'login-action.json', {})
    if (not cfg['auth_key_file'] and not cfg['api_key_file'] and not secret_provider
            and previous.get('server_url') == cfg['server_url'] and previous.get('action')
            and status['control_url'] == cfg['server_url'] and status['backend_state'] == 'NeedsLogin'):
        return previous['action']
    argv = [binary, 'login', '--login-server=' + cfg['server_url'], '--timeout=35s']
    key_path = cfg['auth_key_file']
    api_key_file = cfg['api_key_file'] or (str(root / 'api-key.secret') if cfg['choice'] == 'host' else None)
    if not key_path and api_key_file:
        scope = _digest((cfg['server_url'] + '\n' + cfg['headscale_user']).encode())[:16]
        key_path = str(root / ('enrollment-' + scope + '.secret'))
        api = HeadscaleAPI(cfg['server_url'], api_key_file, probe=probe,
                           local_url='http://127.0.0.1:' + str(cfg['backend_port']) if cfg['choice'] == 'host' else None)
        metadata = _load(Path(key_path).with_suffix('.secret.json'), {})
        if Path(key_path).exists() and metadata.get('expiration'):
            try:
                expired = datetime.fromisoformat(metadata['expiration'].replace('Z', '+00:00')) <= datetime.now(timezone.utc)
            except ValueError:
                expired = False
            if expired:
                Path(key_path).unlink()
        if not Path(key_path).exists():
            user = api.ensure_user(cfg['headscale_user'], create=False)
            api.create_enrollment(user['id'], key_path)
    if not key_path and secret_provider:
        value = secret_provider('auth_key')
        if value:
            key_path = store_secret(root, 'auth-key', value, runner)
    if key_path:
        read_secret_file(key_path)
        help_result = runner.run([binary, 'login', '--help'], timeout=8)
        if 'file:' not in help_result['stdout'] + help_result['stderr']:
            raise NetworkSetupError('Update the Tailscale client: its login command must support private auth-key files.')
        argv.append('--auth-key=file:' + str(key_path))
    if cfg['platform'] == 'windows' and cfg['unattended']:
        argv.append('--unattended=true')
    result = runner.run(argv, timeout=42)
    after = _discover(cfg, runner, probe)
    if after['backend_state'] == 'Running' and after['control_url'] == cfg['server_url'] and after['device_addresses']:
        return None
    if not key_path:
        # AuthURL is sensitive: keep only a local action token in public progress.
        match = re.search(r'https://[^\s<>\"\']+', result['stdout'] + '\n' + result['stderr'])
        auth_url = match.group().rstrip('.,)') if match else ''
        if auth_url and not auth_url.startswith(cfg['server_url'] + '/'):
            auth_url = ''
        action = _action(root, 'complete_browser_login', {'server_url': cfg['server_url'], 'auth_url': auth_url,
                                                        'description': 'Complete the browser registration locally, then resume setup.'}, runner)
        _save(root / 'login-action.json', {'server_url': cfg['server_url'], 'action': action}, runner)
        return action
    raise NetworkSetupError('Tailscale login did not reach the requested server. Check key expiry, server health, and the native service; saved setup is retained.')


def apply_network(plan, runner=None, probe=None, secret_provider=None):
    """Apply a freshly inspected plan, recording each completed step durably.

    Resume by calling plan_network with the same config. A staging system_root
    writes/verifies files but never calls systemd, package managers, or bootstrap.
    """
    if plan.get('version') != 1:
        raise NetworkSetupError('Unsupported network plan version.')
    cfg = _config(plan['config'])
    if plan.get('identity') != _identity(cfg):
        raise NetworkSetupError('The network plan no longer matches its configuration.')
    runner, probe = runner or CommandRunner(), probe or NetworkProbe()
    # Reinspect to catch new collisions, a lost server, or newly finished login.
    current = plan_network(cfg, runner, probe)
    if current['blockers']:
        return {'phase': 'blocked', 'completed': [], 'actions': current['blockers'] + current['actions'],
                'status': current['discovery']}
    with _lock(cfg['state_dir'], runner) as root:
        progress = _load(root / 'progress.json', {})
        manifest = _load(root / 'manifest.json', {'version': 1, 'identity': _identity(cfg), 'config': cfg, 'files': {}})
        if manifest.get('identity') != _identity(cfg):
            previous = manifest.get('config', {})
            host_targets = _host_paths(previous) if previous else {}
            owns_host = any(str(x) in manifest.get('files', {}) for x in host_targets.values())
            protected = ('platform', 'server_url', 'host_root', 'system_root', 'https_mode', 'backend_port', 'headscale_user') if owns_host else ('platform', 'system_root')
            if manifest.get('files') and any(previous.get(k) != cfg.get(k) for k in protected):
                raise NetworkSetupError('This private state owns another installation; use its saved configuration or a separate state directory.')
            manifest['identity'], manifest['config'] = _identity(cfg), cfg
            progress['completed'] = []
        progress.update({'identity': _identity(cfg), 'config': cfg, 'phase': 'applying', 'actions': []})
        completed = progress.setdefault('completed', [])
        _save(root / 'progress.json', progress, runner)
        _save(root / 'manifest.json', manifest, runner)
        try:
            for item in current['steps']:
                name = item['id']
                # Health, login, and service checks always rerun; static stages are
                # cheap and check their actual artifacts instead of trusting progress.
                progress['current_step'] = name
                _save(root / 'progress.json', progress, runner)
                if name == 'install_client':
                    _install_client(cfg, runner, manifest, root)
                elif name == 'host_prepare':
                    _prepare_host(cfg, runner, manifest, root)
                elif name == 'host_validate':
                    _validate_host(cfg, runner, root)
                elif cfg['system_root'] != str(Path('/').absolute()) and name.startswith('host_'):
                    progress['phase'] = 'staged'
                    progress['actions'] = [{'kind': 'run_on_linux_host', 'description': 'Files were verified in staging. Run this saved setup on the intended Linux host to start services.'}]
                    break
                elif name == 'host_start':
                    _start_host(cfg, runner, manifest, root)
                elif name == 'host_bootstrap':
                    _bootstrap_host(cfg, runner, probe, root)
                elif name == 'host_https_check':
                    _verify_public_host(cfg, probe)
                elif name == 'connect_login':
                    action = _login(cfg, runner, probe, root, secret_provider)
                    if action:
                        progress['phase'] = 'waiting_local_action'
                        progress['actions'] = [action]
                        break
                elif name == 'android_handoff':
                    if not progress.get('android_confirmed'):
                        progress['phase'] = 'waiting_local_action'
                        progress['actions'] = [_android_handoff(cfg, root, runner)]
                        break
                if name not in completed:
                    completed.append(name)
                _save(root / 'progress.json', progress, runner)
            status = network_status(cfg, runner, probe)
            if progress['phase'] == 'applying':
                if cfg['choice'] == 'host':
                    ready = status['control_reachable'] and (not cfg['allow_login'] or status['connected'] and status['same_server'])
                elif cfg['choice'] == 'connect':
                    ready = status['connected'] and status['same_server'] or progress.get('android_confirmed', False)
                else:
                    ready = status['ready'] or status['connected'] and not cfg['endpoint_urls']
                progress['phase'] = 'ready' if ready else 'waiting_network'
                progress['actions'] = current['actions']
            progress.pop('error', None)
        except NetworkSetupError as exc:
            progress['phase'] = 'failed'
            progress['error'] = str(exc)
            status = _discover(cfg, runner, probe)
        except (OSError, ValueError, KeyError):
            progress['phase'] = 'failed'
            progress['error'] = 'The local network setup operation failed. Saved progress is retained; inspect local permissions and retry.'
            status = _discover(cfg, runner, probe)
        _save(root / 'progress.json', progress, runner)
        return {'phase': progress['phase'], 'completed': list(completed), 'actions': progress['actions'],
                'status': status, **({'error': progress['error']} if 'error' in progress else {})}


def repair_network(config, runner=None, probe=None, secret_provider=None):
    """Resume only the user's selected automation; existing mode stays inspect-only."""
    return apply_network(plan_network(config, runner, probe), runner, probe, secret_provider)


def retry_browser_login(config, runner=None, probe=None):
    """Explicit local Retry action for an expired browser registration, no logout."""
    cfg = _config(config)
    if cfg['choice'] != 'connect' or not cfg['allow_login']:
        raise NetworkSetupError('Browser registration retry requires an opted-in connection.')
    with _lock(cfg['state_dir'], runner or CommandRunner()) as root:
        (root / 'login-action.json').unlink(missing_ok=True)
    return repair_network(cfg, runner, probe)


def rollback_network(state_dir, runner=None):
    """Disable only managed services and remove unchanged owned installation files.

    Headscale databases, cert state, backups and private credentials are preserved.
    Existing client login and the official Tailscale package are left intact.
    """
    runner = runner or CommandRunner()
    with _lock(state_dir, runner) as root:
        manifest = _load(root / 'manifest.json', {})
        if not manifest:
            return {'phase': 'not_installed', 'preserved': []}
        cfg = _config(manifest['config'])
        allowed = _allowed_files(cfg)
        p = _host_paths(cfg)
        allowed_directories = {str(Path(cfg['host_root'])), str(p['binary'].parent), str(p['config'].parent)}
        for path in manifest.get('directories', {}):
            if path not in allowed_directories:
                raise NetworkSetupError('Rollback manifest contains an unknown installation directory.')
            _plain_path(path)
        for path, entry in manifest.get('files', {}).items():
            target = _plain_path(path)
            if path not in allowed:
                raise NetworkSetupError('Rollback manifest contains a path outside the owned installation.')
            if target.exists() and _digest(target.read_bytes()) not in (entry.get('sha256'), entry.get('pending_sha256')):
                raise NetworkSetupError('Rollback preserved a managed file edited outside setup: ' + path)
        if cfg['system_root'] == str(Path('/').absolute()):
            for service in manifest.get('services', []):
                if service not in SERVICE_NAMES:
                    raise NetworkSetupError('Rollback contains an unknown service.')
                _run(runner, ['systemctl', 'disable', '--now', service], 'Could not stop an owned service during rollback.')
        for path, entry in manifest.get('files', {}).items():
            # Initial setup refuses unowned files. History backups retain all prior
            # managed versions; rollback removes the generated install, not data.
            Path(path).unlink(missing_ok=True)
        for path, entry in sorted(manifest.get('directories', {}).items(), key=lambda x: len(Path(x[0]).parts), reverse=True):
            target = Path(path)
            if entry.get('original_mode') is not None and target.exists():
                target.chmod(entry['original_mode'])
            elif target.is_dir():
                try:
                    target.rmdir()  # Unknown user files keep the directory intact.
                except OSError:
                    pass
        if cfg['system_root'] == str(Path('/').absolute()) and manifest.get('services'):
            _run(runner, ['systemctl', 'daemon-reload'], 'Could not reload systemd after rollback.')
        manifest['files'], manifest['services'], manifest['directories'], manifest['rolled_back'] = {}, [], {}, True
        _save(root / 'manifest.json', manifest, runner)
        _save(root / 'progress.json', {'phase': 'rolled_back', 'config': cfg, 'completed': [], 'actions': []}, runner)
        return {'phase': 'rolled_back', 'preserved': [str(_host_paths(cfg)['data']), str(root)],
                'client_left_installed': bool(manifest.get('client_installed_by_setup'))}


class HeadscaleAPI:
    """Official 0.29 REST API. Secret responses go only to private files."""
    def __init__(self, server_url, api_key_file, *, probe=None, local_url=None):
        self.server_url = _url(server_url)
        self.api_key_file = _plain_path(api_key_file)
        self.probe = probe or NetworkProbe()
        # Loopback exemption exists only for a managed host's local bootstrap.
        if local_url and not re.fullmatch(r'http://127\.0\.0\.1:[0-9]+', local_url):
            raise NetworkSetupError('Local Headscale API bootstrap must use loopback.')
        self.base_url = local_url or self.server_url

    def __repr__(self):
        return 'HeadscaleAPI(server_url=' + repr(self.server_url) + ', credential=<private file>)'

    def _call(self, method, path, value=None):
        key = read_secret_file(self.api_key_file)
        response = self.probe.http(self.base_url + '/api/v1' + path, method=method, value=value,
                                   headers={'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json'})
        if not 200 <= response['code'] < 300:
            raise HeadscaleAPIError(response['code'])
        try:
            return json.loads(response['body'])
        except (ValueError, TypeError):
            raise NetworkSetupError('Headscale API returned an invalid response.') from None

    def ensure_user(self, name, *, create=False):
        if not re.fullmatch(r'[a-z][a-z0-9_-]{0,62}', name):
            raise NetworkSetupError('Invalid Headscale user name.')
        users = self._call('GET', '/user?name=' + parse.quote(name)).get('users', [])
        matches = [u for u in users if u.get('name') == name]
        if not matches and create:
            matches = [self._call('POST', '/user', {'name': name})['user']]
        if len(matches) != 1 or not str(matches[0].get('id', '')).isdigit():
            raise NetworkSetupError('The selected Headscale user does not exist or is ambiguous. Have the administrator select or create it.')
        return {'id': str(matches[0]['id']), 'name': matches[0]['name']}

    def create_enrollment(self, user_id, output_file, *, ttl_minutes=30):
        if not str(user_id).isdigit() or not 1 <= ttl_minutes <= 60:
            raise NetworkSetupError('Select an existing Headscale user and a short enrollment expiry.')
        path = _plain_path(output_file)
        if path.exists():
            raise NetworkSetupError('An enrollment credential already exists; use or expire it before generating another.')
        expiration = (datetime.now(timezone.utc) + timedelta(minutes=ttl_minutes)).isoformat().replace('+00:00', 'Z')
        value = self._call('POST', '/preauthkey', {'user': str(user_id), 'reusable': False,
                                                'ephemeral': False, 'expiration': expiration})['preAuthKey']
        key = value.get('key')
        if not isinstance(key, str) or not key or any(c.isspace() for c in key):
            raise NetworkSetupError('Headscale did not return a usable enrollment key.')
        _private_dir(path.parent)
        _atomic(path, key + '\n')
        # Metadata allows deliberate revocation without persisting a second copy.
        metadata = {'id': str(value['id']), 'expiration': value.get('expiration', expiration), 'private_file': str(path)}
        _save(path.with_suffix(path.suffix + '.json'), metadata)
        return metadata

    def expire_enrollment(self, enrollment_id):
        if not str(enrollment_id).isdigit():
            raise NetworkSetupError('Invalid enrollment identifier.')
        self._call('POST', '/preauthkey/expire', {'id': str(enrollment_id)})
        return {'expired': str(enrollment_id)}

    def pair_pending(self, user_id, auth_id_file):
        if not str(user_id).isdigit():
            raise NetworkSetupError('Invalid Headscale user identifier.')
        auth_id = read_secret_file(auth_id_file)
        response = self._call('POST', '/auth/register', {'user': str(user_id), 'authId': auth_id})
        node = response.get('node', {})
        return {'id': str(node.get('id', '')), 'name': node.get('name', ''),
                'addresses': _safe_ips(node.get('ipAddresses', []))}
