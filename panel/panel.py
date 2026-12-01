"""Start-only Minecraft LAN gateway. No file browser or command/console API."""
import ctypes
import hashlib
import hmac
import http.server
import ipaddress
import json
import logging
import os
from pathlib import Path
import re
import secrets
import socket
import ssl
import subprocess
import sys
import threading
import time
from datetime import datetime
from downloads import DownloadCatalog
from external import ExternalDiscovery, canonical, psutil
from rcon_shutdown import ShutdownScheduler
from lifecycle import descendants, infer_finished
from users import UserStore
from player_identity import creator_from_logs
from log_encoding import decode_log_bytes
from device_binding import DeviceBindings, DeviceBoundError, DeviceLimitError
from tailscale_devices import TailscaleDevices, DeviceIdentityUnavailable
from remembered_sessions import RememberedSessions
from server_delete import ServerDeletion, recover_pending
from world_store import WorldStore, WorldError
from world_management import WorldManagement
from gateway_manager import GatewayManager
from gateway_security import GatewayError, plain as plain_gateway_file, read as read_gateway_file
import gateway_client_components as client_components
from maintenance import MaintenanceStore, MaintenanceError, maintenance_page
from import_policy import ImportPolicyStore, ImportPolicyError

BASE = Path(__file__).resolve().parent
LOG = logging.getLogger('mc-start')
MAX_LOG_BYTES = 65536
MAX_LOG_LINES = 200
IMPORT_CHUNK_BYTES = 4 * 1024 * 1024


def format_log_dates(text):
    """Normalize existing log dates without inventing dates for time-only lines."""
    def iso(match):
        try:
            return datetime.strptime(match[0], '%Y-%m-%d').strftime('%d/%m/%Y')
        except ValueError:
            return match[0]
    def chinese(match):
        try:
            return datetime(int(match[3]), int(match[2]), int(match[1])).strftime('%d/%m/%Y')
        except ValueError:
            return match[0]
    def english(match):
        months = {'jan':1,'feb':2,'mar':3,'apr':4,'may':5,'jun':6,'jul':7,'aug':8,'sep':9,'oct':10,'nov':11,'dec':12}
        try:
            return datetime(int(match[3]), months[match[2].lower()], int(match[1])).strftime('%d/%m/%Y')
        except (ValueError, KeyError):
            return match[0]
    text = re.sub(r'(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)', iso, text)
    text = re.sub(r'(?<!\d)(\d{2})(\d{1,2})月(\d{4})(?!\d)', chinese, text)
    return re.sub(r'(?i)(?<!\d)(\d{2})[ -]?(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[ -]?(\d{4})(?!\d)', english, text)


def checked_log_path(cwd, relative):
    """Only a fixed, ordinary file beneath this specific server may be read."""
    root = Path(cwd)
    candidate = root / relative
    if root.resolve(strict=True) != root or not candidate.resolve().is_relative_to(root):
        raise PermissionError('Unsafe log location')
    for component in (root, *[root.joinpath(*relative.parts[:i]) for i in range(1, len(relative.parts) + 1)]):
        try:
            info = component.lstat()
        except FileNotFoundError:
            continue
        if component.is_symlink() or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise PermissionError('Reparse points are not log sources')
    return candidate


def redact_log(text, properties):
    """Mask configured RCON credentials and common credential-bearing log fields."""
    def unescape(value):
        def replace(match):
            item = match.group(1)
            if item.startswith('u') and len(item) == 5:
                return chr(int(item[1:], 16))
            return {'t': '\t', 'r': '\r', 'n': '\n', 'f': '\f'}.get(item, item)
        return re.sub(r'\\(u[0-9a-fA-F]{4}|.)', replace, value)
    # Java properties can continue a line with an unescaped trailing backslash.
    logical, pending = [], ''
    for line in properties.splitlines():
        line = pending + (line.lstrip() if pending else line)
        trailing = len(line) - len(line.rstrip('\\'))
        if trailing % 2:
            pending = line[:-1]
        else:
            logical.append(line)
            pending = ''
    if pending:
        logical.append(pending)
    known_secrets = []
    for line in logical:
        match = re.match(r'^\s*rcon[.]password\s*(?:[=:]|\s)\s*(.*)$', line, re.I)
        if match:
            value = unescape(match.group(1))
            if value:
                known_secrets.append(value)
    text = re.sub(r'\x1b\[[0-?]*[ -/]*[@-~]', '', text)
    text = re.sub(r'''(?ix)(["']?(?:rcon[.]password|password|passwd|pwd|secret|token|api[_-]?key|authorization)["']?\s*[:=]\s*)("[^"\r\n]*"|'[^'\r\n]*'|(?:Bearer\s+)?[^\s,;\r\n]+)''',
                  lambda match: match.group(1) + '[已隐藏]', text)
    text = re.sub(r'(?i)(/(?:login|register)\s+)[^\r\n]*', r'\1[已隐藏]', text)
    for value in sorted(known_secrets, key=len, reverse=True):
        text = text.replace(value, '[已隐藏]')
    return text


def process_identity(pid):
    """PID plus Windows creation time avoids confusing a reused PID with a server."""
    if os.name != 'nt':
        return None
    from ctypes import wintypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenProcess(0x1000, False, int(pid))
    if not handle:
        return None
    try:
        code = wintypes.DWORD()
        if not kernel.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value != 259:
            return None
        times = [wintypes.FILETIME() for _ in range(4)]
        if not kernel.GetProcessTimes(handle, *[ctypes.byref(t) for t in times]):
            return None
        return (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
    finally:
        kernel.CloseHandle(handle)


def port_busy(port):
    # Inspect the OS table without briefly occupying a game's listening port.
    if os.name == 'nt':
        from ctypes import wintypes
        class Row(ctypes.Structure):
            _fields_ = [(name, wintypes.DWORD) for name in
                        ('state', 'local_addr', 'local_port', 'remote_addr', 'remote_port', 'pid')]
        class Row6(ctypes.Structure):
            _fields_ = [('local_addr', wintypes.DWORD * 4), ('local_scope', wintypes.DWORD),
                        ('local_port', wintypes.DWORD), ('remote_addr', wintypes.DWORD * 4),
                        ('remote_scope', wintypes.DWORD), ('remote_port', wintypes.DWORD),
                        ('state', wintypes.DWORD), ('pid', wintypes.DWORD)]
        library = ctypes.WinDLL('iphlpapi')
        query = library.GetExtendedTcpTable
        query.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD), wintypes.BOOL,
                          wintypes.ULONG, ctypes.c_int, wintypes.ULONG]
        for family, row_type in ((socket.AF_INET, Row), (socket.AF_INET6, Row6)):
            size = wintypes.DWORD()
            query(None, ctypes.byref(size), False, family, 3, 0)
            for attempt in range(3):
                buffer = ctypes.create_string_buffer(size.value)
                result = query(buffer, ctypes.byref(size), False, family, 3, 0)
                if result == 122:
                    continue
                if result:
                    raise OSError(result, 'Unable to inspect TCP listeners')
                count = wintypes.DWORD.from_buffer(buffer).value
                for index in range(count):
                    row = row_type.from_buffer(buffer, 4 + index * ctypes.sizeof(row_type))
                    if socket.ntohs(row.local_port & 0xffff) == port:
                        return True
                break
            else:
                raise OSError('TCP table changed repeatedly')
        return False
    # Test portability; production is Windows and always uses the read-only path.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind(('0.0.0.0', port))
        except OSError:
            return True
    return False


class Manager:
    def __init__(self, config, state_path=None):
        self.config = config
        self.servers = {s['id']: s for s in config['servers']}
        self.discovery = ExternalDiscovery(config['servers'])
        self.lock = threading.RLock()
        self.state_path = state_path or BASE / 'state.json'
        try:
            self.started = json.loads(self.state_path.read_text('utf-8'))
            if not isinstance(self.started, dict):
                raise ValueError('Invalid launch state')
        except FileNotFoundError:
            self.started = {}
        self.children = {}
        for key, server in self.servers.items():
            self.validate_server(server)

    def validate_server(self, server):
        key = server['id']
        root = Path(self.config['server_root']).resolve(strict=True)
        if not re.fullmatch(r'[a-z0-9-]{1,40}', key):
            raise ValueError('Invalid server ID')
        script = Path(server['script']).resolve(strict=True)
        cwd = Path(server['cwd']).resolve(strict=True)
        if not script.is_relative_to(root) or not cwd.is_relative_to(root):
            raise ValueError('Launch paths must be inside the configured server root')
        if script != Path(server['script']) or cwd != Path(server['cwd']):
            raise ValueError('Redirected launch paths are not allowed')
        if script.suffix.lower() != '.bat' or script.parent != cwd:
            raise ValueError('Only fixed batch files in their own working directory are allowed')
        if any(ch in str(script) for ch in '\r\n\"%&|<>^!'):
            raise ValueError('Unsupported shell characters in configured path')
        if server.get('args', []) not in ([], ['nogui']):
            raise ValueError('Only the fixed nogui argument is allowed')
        if not Path(server['java']).is_file():
            raise ValueError('Configured Java executable is missing: ' + key)
        port = server['port']
        if not isinstance(port, int) or isinstance(port, bool) or not 1024 <= port <= 65515:
            raise ValueError('Invalid server port')
        if 'managed' in server and not isinstance(server['managed'], bool):
            raise ValueError('Invalid managed launch setting')

    def add_server(self, entry, config_path, *, allow_shared_port=False):
        """Publish one verified server atomically, then update live discovery."""
        with self.lock:
            self.validate_server(entry)
            path = Path(config_path)
            original = path.read_bytes()
            current = json.loads(original.decode('utf-8-sig'))
            if canonical(current['server_root']) != canonical(self.config['server_root']):
                raise ValueError('Server root changed during import')
            existing = next((item for item in current['servers'] if item['id'] == entry['id']), None)
            if existing is not None:
                if existing != entry:
                    raise ValueError('Server ID is already registered')
                self.servers[entry['id']] = entry
                self.config['servers'] = current['servers']
                self.discovery = ExternalDiscovery(current['servers'])
                return entry
            games = {item['port'] for item in current['servers']}
            rcons = {port+20 for port in games}
            if entry['port'] in rcons or entry['port']+20 in games or (not allow_shared_port and entry['port'] in games):
                raise ValueError('Game or RCON port is already allocated')
            if any(canonical(item['cwd']) == canonical(entry['cwd']) for item in current['servers']):
                raise ValueError('Server directory is already registered')
            current['servers'].append(dict(entry))
            discovery = ExternalDiscovery(current['servers'])
            temporary = path.with_name(path.name + '.import.tmp')
            created = False
            try:
                with temporary.open('xb') as output:
                    created = True
                    output.write(json.dumps(current, ensure_ascii=False, indent=2).encode('utf-8'))
                    output.flush()
                    os.fsync(output.fileno())
                if path.read_bytes() != original:
                    raise ValueError('Website configuration changed during import')
                temporary.replace(path)
            finally:
                if created and temporary.exists():
                    temporary.unlink()
            self.config['servers'] = current['servers']
            self.servers[entry['id']] = dict(entry)
            self.discovery = discovery
            return entry

    def alive(self, key):
        record = self.started.get(key)
        if not record:
            return False
        if record.get('pending') or record.get('identity') is None:
            return True  # Interrupted launch: owner must inspect; never risk a duplicate.
        if record.get('finished'):
            return False
        child = self.children.get(key)
        wrapper_alive = child.poll() is None if child is not None else process_identity(record['pid']) == record['identity']
        if not wrapper_alive:
            return False
        previously_seen = record.get('game_seen', False)
        children = descendants(record['pid'])
        finished = infer_finished(record, True, port_busy(self.servers[key]['port']), children, time.time())
        if finished:
            record['finished'] = True
        if finished or (record.get('game_seen') and not previously_seen):
            self.save_state()
        return not finished

    def save_state(self):
        temporary = self.state_path.with_suffix('.tmp')
        temporary.write_text(json.dumps(self.started), encoding='utf-8')
        temporary.replace(self.state_path)

    def snapshot(self):
        with self.lock:
            return [self.status(s) for s in self.servers.values()]

    def read_logs(self, key):
        gateway=getattr(self,'gateway',None)
        if gateway and gateway.enabled(key):return gateway.read_logs(key)
        server = self.servers.get(key)
        if server is None:
            return 404, {'error': '服务器不存在'}
        result = {'id': key, 'name': server['name'], 'text': '', 'updated_at': None,
                  'exists': False, 'truncated': False}
        try:
            path = checked_log_path(server['cwd'], Path('logs') / 'latest.log')
            properties_path = checked_log_path(server['cwd'], Path('server.properties'))
            properties = ''
            try:
                with properties_path.open('rb') as source:
                    raw = source.read(MAX_LOG_BYTES + 1)
                if len(raw) > MAX_LOG_BYTES:
                    return 503, {'error': '无法安全显示日志，请联系主机管理员'}
                properties = raw.decode('utf-8-sig', errors='replace')
            except FileNotFoundError:
                return 503, {'error': '无法安全显示日志，请联系主机管理员'}
            try:
                with path.open('rb') as source:
                    stat = os.fstat(source.fileno())
                    header = source.read(3)
                    encoding = 'utf-16-le' if header.startswith(b'\xff\xfe') else 'utf-16-be' if header.startswith(b'\xfe\xff') else None
                    tail_bytes = MAX_LOG_BYTES - len(header)
                    offset = max(0, stat.st_size - tail_bytes)
                    source.seek(offset)
                    raw = source.read(tail_bytes)
            except FileNotFoundError:
                return 200, result
            # A tail may begin inside a Chinese character or a credential.
            decoded = decode_log_bytes(raw, encoding_hint=encoding, start_truncated=bool(offset))
            lines = decoded.splitlines()
            result.update(exists=True, updated_at=stat.st_mtime,
                          truncated=bool(offset or len(lines) > MAX_LOG_LINES),
                          text=format_log_dates(redact_log('\n'.join(lines[-MAX_LOG_LINES:]), properties)))
            return 200, result
        except PermissionError:
            return 403, {'error': '此日志位置不可访问'}
        except (OSError, ValueError):
            return 503, {'error': '日志暂时不可用，请稍后刷新'}

    def status(self, server):
        result=self.original_status(server)
        gateway=getattr(self,'gateway',None)
        if gateway:
            overlay=gateway.public_status(server['id'])
            if overlay:
                if gateway.enabled(server['id']) and result['state'] in {'running','starting'}:
                    overlay=dict(overlay,state='blocked',label='检测到原服务端进程，请先停用入口并在原服处理',can_start=False,can_stop=False)
                result.update(overlay)
        if server.get('managed') and self.config.get('gateway_default_enabled') and not (gateway and gateway.enabled(server['id'])) and result.get('can_start'):
            result.update(state='blocked',label='正版存档入口尚未就绪',can_start=False,can_stop=False)
        return result

    def original_status(self, server):
        group = [s for s in self.servers.values() if s['port'] == server['port']]
        external = self.discovery.scan()
        detected = [s for s in group if s['id'] in external]
        active = next((s for s in group if self.alive(s['id'])), None)
        busy = port_busy(server['port'])
        state, label = 'stopped', '未启动'
        if len(detected) > 1:
            state, label = 'blocked', '同端口有多个服务器进程，请在主机检查'
        elif detected:
            if server['id'] in external:
                game = external[server['id']]['java']
                state, label = ('running', '端口已监听') if busy and game else ('starting', '服务器正在启动')
            else:
                state, label = 'blocked', '同端口服务器正在运行或启动'
        elif active and active['id'] != server['id']:
            state, label = 'blocked', '同端口服务器正在运行或启动'
        elif active:
            state, label = ('running', '端口已监听') if busy else ('starting', '控制台已打开，等待服务器就绪')
        elif busy:
            state, label = 'blocked', '端口已被占用'
        elif self.discovery.failed:
            state, label = 'unknown', '暂时无法确认状态，请稍后刷新'
        record = self.started.get(server['id'], {})
        if state == 'stopped' and record:
            remaining = max(0, int(60 - (time.time() - record.get('at', 0))) + 1)
            if remaining:
                state, label = 'cooldown', f'未启动，{remaining}秒后可再次启动'
            else:
                state, label = 'ended', '未启动'
        return {'id': server['id'], 'name': server['name'], 'port': server['port'],
                'state': state, 'label': label, 'can_start': state in ('stopped', 'ended'),
                'rcon_port': server['port']+20,
                'can_stop': state=='running' and self.shutdown_target(server['id']) is not None}

    def shutdown_target(self, key, expected=None):
        """Confirm that game and RCON listeners belong to this exact Java instance."""
        server=self.servers.get(key)
        if server is None:
            return None
        try:
            path=checked_log_path(server['cwd'],Path('server.properties'))
            with path.open('rb') as source:
                raw=source.read(MAX_LOG_BYTES+1)
            if len(raw)>MAX_LOG_BYTES:
                return None
            text=raw.decode('utf-8-sig')
            def property_value(name):
                values=re.findall(r'(?m)^\s*'+re.escape(name)+r'\s*=([^\r\n]*)',text)
                if len(values)!=1:
                    raise ValueError('Invalid RCON property')
                return values[0].strip()
            if property_value('enable-rcon')!='true':
                return None
            game_port=int(property_value('server-port'))
            rcon_port=int(property_value('rcon.port'))
            if game_port!=server['port'] or rcon_port!=game_port+20:
                return None
            password=property_value('rcon.password')
            if not password:
                return None
            listeners=psutil.net_connections(kind='tcp')
            games={item.pid for item in listeners if item.status==psutil.CONN_LISTEN and item.laddr.port==game_port}
            rcons={item.pid for item in listeners if item.status==psutil.CONN_LISTEN and item.laddr.port==rcon_port}
            if len(games)!=1 or games!=rcons or None in games:
                return None
            pid=next(iter(games))
            process=psutil.Process(pid)
            with process.oneshot():
                if process.name().lower() not in {'java.exe','javaw.exe'} or canonical(process.cwd())!=canonical(server['cwd']):
                    return None
                identity=[[pid,process.create_time()]]
            if expected is not None and identity!=expected:
                return None
            # Imported AppContainers accept only the dedicated Tailscale
            # listener rule; keep control traffic on that same permitted route.
            host = '100.100.100.100' if server.get('managed') is True else '127.0.0.1'
            return {'host':host,'port':rcon_port,'password':password,'identity':identity}
        except (OSError,ValueError,UnicodeError,psutil.Error):
            return None

    def shutdown_alive(self, identity):
        try:
            return all(psutil.Process(pid).create_time()==created for pid,created in identity)
        except psutil.NoSuchProcess:
            return False
        except (psutil.AccessDenied,OSError):
            return None

    def launch(self, key):
        gateway=getattr(self,'gateway',None)
        if gateway:
            if gateway.enabled(key):return gateway.launch(key)
            if gateway.busy(key):return 409,{'error':'正在准备该服务器的独立入口副本，请稍后启动'}
        with self.lock:
            server = self.servers.get(key)
            if server is None:
                return 404, {'error': '服务器不存在'}
            if server.get('managed') and self.config.get('gateway_default_enabled'):
                return 409,{'error':'正版存档入口正在准备或尚未就绪，请等待入口启用后再启动。'}
            # A player may click before the page's next three-second refresh.
            # Always inspect manual launches again inside the launch lock.
            self.discovery.scan(force=True)
            current = self.status(server)
            if not current['can_start']:
                return 409, {'error': current['label']}
            try:
                WorldStore(server).recover()
            except (WorldError, OSError):
                LOG.exception('World transaction recovery prevents launch id=%s',key)
                return 503, {'error':'存档操作尚未安全完成，请联系主机管理员检查后再启动'}
            # Revalidate the trusted local file immediately before launch.
            script = Path(server['script']).resolve(strict=True)
            if script != Path(server['script']) or not script.is_file():
                return 409, {'error': '启动文件已变化，请联系主机管理员'}
            env = os.environ.copy()
            env['JAVA_HOME'] = str(Path(server['java']).parent.parent)
            env['PATH'] = str(Path(server['java']).parent) + os.pathsep + env.get('PATH', '')
            env['ATM9_RESTART'] = 'false'
            env['ATM9_JAVA'] = server['java']
            env['JAVA8_HOME'] = str(Path(server['java']).parent.parent)
            env['OLB_NO_PAUSE'] = '1'
            env.pop('ATM9_INSTALL_ONLY', None)
            for variable in ('JAVA_TOOL_OPTIONS', '_JAVA_OPTIONS', 'JDK_JAVA_OPTIONS', 'CLASSPATH'):
                env.pop(variable, None)
            if server.get('managed') is True:
                supervisor = BASE / 'managed_server.py'
                if not supervisor.is_file():
                    return 503, {'error': '隔离开服程序暂不可用，请联系主机管理员'}
                python = Path(sys.executable).with_name('python.exe')
                if not python.is_file():
                    return 503, {'error': '隔离开服程序暂不可用，请联系主机管理员'}
                command = [str(python), str(supervisor), '--id', key, '--config', str(BASE/'config.json')]
                creationflags = subprocess.CREATE_NO_WINDOW
            else:
                command = '"' + str(Path(os.environ['SystemRoot']) / 'System32' / 'cmd.exe') + '" /d /s /c "call "' + str(script) + '"'
                if server.get('args'):
                    command += ' nogui'
                command += '"'
                creationflags = subprocess.CREATE_NEW_CONSOLE
            # The console belongs to the host owner; friends have no console endpoint.
            self.started[key] = {'pending': True, 'at': time.time()}
            self.save_state()
            try:
                child = subprocess.Popen(command, cwd=server['cwd'], env=env,
                                         creationflags=creationflags)
            except Exception:
                self.started.pop(key, None)
                self.save_state()
                raise
            self.children[key] = child
            self.started[key] = {'pid': child.pid, 'identity': process_identity(child.pid), 'at': time.time()}
            self.save_state()
            LOG.info('start id=%s pid=%s', key, child.pid)
            return 202, {'message': '服务器正在隔离环境中启动' if server.get('managed') is True else '已打开开服控制台，服务器正在启动'}


class Application:
    def __init__(self, config, manager):
        self.config, self.manager = config, manager
        from read_snapshots import BoundedReadSnapshots
        self.read_snapshots = BoundedReadSnapshots()
        self.sessions = {}
        self.maintenance=MaintenanceStore(manager.state_path.parent/'maintenance.json')
        self.import_policy=ImportPolicyStore(manager.state_path.parent/'import-policy.json')
        self.users = UserStore(config.get('users_path', BASE/'users.json')) if config.get('users_required') or config.get('users_path') else None
        if self.users:
            # Invalid or missing account data must prevent an insecure fallback.
            self.users.public_list()
        self.devices = DeviceBindings(config.get('device_bindings_path', BASE/'device-bindings.json')) if self.users and config.get('device_binding_required') else None
        self.device_resolver = TailscaleDevices() if self.devices else None
        self.remembered = RememberedSessions(config.get('remembered_sessions_path',manager.state_path.parent/'remembered-sessions.json')) if self.users else None
        self.downloads = DownloadCatalog()
        self.shutdowns = ShutdownScheduler(manager,manager.state_path.parent/'shutdowns.json')
        self._imports = None
        self.action_lock = threading.RLock()
        self.worlds = WorldManagement(manager, self.shutdowns, self.action_lock)
        self.gateways = GatewayManager(manager,self.shutdowns,self.action_lock,BASE,
                                      state_root=manager.state_path.parent/'gateway-state')
        manager.gateway=self.gateways
        self.worlds.gateways=self.gateways
        self.lock = threading.RLock()
        self.network = ipaddress.ip_network(config['subnet'])
        self.hosts = {f"{ip}:{config['port']}" for ip in config['bind_addresses']}
        self.assets = {'/': ('text/html; charset=utf-8', (BASE / 'index.html').read_bytes()),
                       '/app.js': ('text/javascript; charset=utf-8', (BASE / 'app.js').read_bytes()),
                       '/loading.js': ('text/javascript; charset=utf-8', (BASE / 'loading.js').read_bytes()),
                       '/notifications.js': ('text/javascript; charset=utf-8', (BASE / 'notifications.js').read_bytes()),
                       '/style.css': ('text/css; charset=utf-8', (BASE / 'style.css').read_bytes()),
                       '/imports.js': ('text/javascript; charset=utf-8', (BASE / 'imports.js').read_bytes()),
                       '/imports.css': ('text/css; charset=utf-8', (BASE / 'imports.css').read_bytes()),
                       '/worlds.js': ('text/javascript; charset=utf-8', (BASE / 'worlds.js').read_bytes()),
                       '/worlds.css': ('text/css; charset=utf-8', (BASE / 'worlds.css').read_bytes()),
                       '/gateways.js': ('text/javascript; charset=utf-8', (BASE / 'gateways.js').read_bytes()),
                       '/gateways.css': ('text/css; charset=utf-8', (BASE / 'gateways.css').read_bytes())}
        self.assets['/admin']=self.assets['/']
        for name,kind in (('admin.js','text/javascript'),('maintenance.js','text/javascript'),('admin.css','text/css'),('minecraft-theme.css','text/css')):
            self.assets['/'+name]=(kind+'; charset=utf-8',(BASE/name).read_bytes())

    @property
    def imports(self):
        with self.lock:
            if self._imports is None:
                from pack_imports import ImportService
                self._imports = ImportService(self.config, self.manager, config_path=BASE/'config.json')
            return self._imports

    def collect_server_status(self):
        """Collect UI data under the existing safety locks, on a worker only."""
        clients = {item['id']: item for item in self.downloads.public_list()}
        servers = []
        for server in self.manager.snapshot():
            enabled = self.gateways.enabled(server['id'])
            plan = (self.gateways.shutdown_snapshot(server['id']) if enabled
                    else self.shutdowns.snapshot(server['id']))
            server = dict(server, client=clients.get(server['id']), shutdown=plan,
                          gateway_enabled=enabled,
                          client_selector=self.public_client_selector(server['id']))
            if plan and plan['status'] in {'scheduled', 'stopping'}:
                server['can_start'] = False
                server['can_stop'] = False
            servers.append(server)
        return 200, {'servers': servers}

    def poll_snapshot(self, key, producer):
        """Bound HTTP waiting without caching authorization or mutation guards."""
        result = self.read_snapshots.get(key, producer, wait_timeout=0.25, max_age=2)
        if result['value'] is None:
            if result['failed']:
                return 503, {'code': 'snapshot_unavailable', 'error': '状态暂时无法读取，请稍后重试。'}
            return 202, {'pending': True, 'retry_after': 1}
        code, payload = result['value']
        if code != 200:
            return code, payload
        payload = dict(payload)
        refreshing = bool(result['refreshing'] or result['failed'])
        age = result['age_seconds'] or 0
        if refreshing and age >= 5:
            def readonly(value):
                if isinstance(value, dict):
                    return {name: False if name.startswith('can_') else readonly(item)
                            for name, item in value.items()}
                if isinstance(value, list):
                    return [readonly(item) for item in value]
                return value
            payload = readonly(payload)
        payload.update(refreshing=refreshing, snapshot_age_seconds=round(age, 3))
        return code, payload

    def client_selector(self, key):
        """Return only the verified client component for an enabled known server."""
        with self.manager.lock, self.gateways.lock:
            if key not in self.manager.servers:
                raise KeyError(key)
            if self.gateways.error:
                raise client_components.ClientComponentError('存档入口组件暂不可用，请联系管理员。')
            group = self.gateways.groups.get(key, {})
            if not group.get('enabled'):
                return None
            facts = dict((group.get('plan') or {}).get('facts') or {})
        return client_components.select_component(facts.get('minecraft'), facts.get('loader'))

    def public_client_selector(self, key):
        try:
            item = self.client_selector(key)
            if item is None:
                return None
            size = Path(item['path']).stat().st_size
            return {'available':True, 'download_url':'/api/client-components/'+key,
                    'filename':item['filename'], 'version':str(item.get('version', '1.1.0'))[:40],
                    'size':size, 'sha256':item['sha256']}
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def delete_server(self, key, actor_id):
        with self.action_lock:
            if self.gateways.exists(key):
                return 409,{'error':'请先关闭并备份移除该服的存档入口副本，再删除原服务器'}
            return ServerDeletion(self.manager, self.shutdowns, self.downloads,
                                  BASE/'config.json').delete(key, actor_id)

    def allowed_client(self, address):
        ip = ipaddress.ip_address(address)
        return ip.is_loopback or ip in self.network

    def can_import(self,session):
        return bool(session and session.get('user',{}).get('role')=='admin' or self.import_policy.snapshot()['enabled'])

    def get_session(self, cookie, address=None):
        from http.cookies import SimpleCookie, CookieError
        try:
            cookies = SimpleCookie(cookie or '')
            token = cookies['__Host-mcstart'].value
        except (KeyError, ValueError, CookieError):
            return None
        with self.lock:
            now = time.time()
            self.sessions = {k: v for k, v in self.sessions.items() if v['expires'] > now}
            session = self.sessions.get(token)
            if self.remembered and (session is None or session.get('remembered')):
                try:
                    saved = self.remembered.get(token)
                except (ValueError,OSError):
                    return None
                if saved:
                    if session is None:
                        session = dict(saved,csrf=secrets.token_urlsafe(32),remembered=True)
                elif session and session.get('remembered'):
                    self.sessions.pop(token,None)
                    return None
            if session and self.users:
                with self.users.lock:
                    user = self.users.get(session['user_id'])
                    version = self.users.credential_tag(session['user_id']) if user else None
                if user is None or not session.get('auth_version') or not hmac.compare_digest(session['auth_version'],version):
                    self.sessions.pop(token, None)
                    return None
                session['user'] = user
                if session.get('device_key'):
                    try:
                        if self.device_resolver.resolve(address)['key'] != session['device_key']:
                            return None
                    except DeviceIdentityUnavailable:
                        return None
                self.sessions[token] = session
            return session

    def login(self, ip, password, username=None, device=None, user_agent='', remember=False, *, admin_only=False):
        with self.lock:
            now = time.time()
            user = None
            maintaining=self.maintenance.snapshot()['enabled']
            if maintaining or admin_only:
                names=set()
                if self.users:
                    with self.users.lock:
                        names={u['username'].lower() for u in self.users.public_list(admin=True) if u['role']=='admin'}
                if not isinstance(username,str) or username.lower() not in names:
                    return (503 if maintaining else 403),None,None
            if self.users:
                with self.users.lock:
                    user = self.users.authenticate(username, password)
                    user = self.users.get(user['id']) if user else None
                    version = self.users.credential_tag(user['id']) if user else None
                valid = user is not None
            else:
                # Compatibility for explicitly configured legacy installations.
                expected = self.config['password_hash']
                actual = hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), bytes.fromhex(self.config['salt']), 600000).hex()
                valid = hmac.compare_digest(expected, actual)
            if not valid:
                return 401, None, None
            if admin_only and (not user or user['role']!='admin'):
                return (503 if self.maintenance.snapshot()['enabled'] else 403),None,None
            if self.maintenance.snapshot()['enabled'] and (not user or user['role']!='admin'):
                return 503,None,None
            self.sessions = {k: v for k, v in self.sessions.items() if v['expires'] > now}
            if len(self.sessions) >= 100:
                return 503, None, None
            identity = None
            if self.devices:
                identity = self.device_resolver.resolve(ip)
                identity['browser'] = dict(device or {}, ua=user_agent[:512])
                self.devices.bind(user, identity)
            token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
            if remember and (not user or not identity or not self.remembered):
                raise ValueError('Remembered login requires a verified device')
            session = {'csrf': csrf, 'expires': now + (30*24*3600 if remember else 8*3600)}
            if user:
                session.update(user_id=user['id'], user=user, auth_version=version)
            if identity:
                session['device_key'] = identity['key']
            if remember:
                self.remembered.save(token,{key:session[key] for key in ('user_id','device_key','expires','auth_version')})
                session['remembered'] = True
            self.sessions[token] = session
            return 200, token, csrf


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = 'MinecraftStart'
    sys_version = ''
    protocol_version = 'HTTP/1.0'

    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    @property
    def app(self):
        return self.server.app

    def log_message(self, fmt, *args):
        # Only status codes, never paths, bodies, headers, cookies, or passwords.
        return

    def respond(self, code, payload, content_type='application/json; charset=utf-8', cookie=None, *, headers=None, csp=None):
        if self.command == 'POST' and 200 <= code < 300 and not self.path.startswith('/api/gateway-control/'):
            snapshots = getattr(self.app, 'read_snapshots', None)
            if snapshots is not None:
                snapshots.invalidate()
        data = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Content-Security-Policy', csp or "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        for name,value in (headers or {}).items():self.send_header(name,value)
        if cookie:
            self.send_header('Set-Cookie', cookie)
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(data)

    def guard(self, post=False):
        if not self.app.allowed_client(self.client_address[0]):
            self.respond(403, {'error': '仅限本地子网'})
            return False
        host = self.headers.get('Host', '')
        if len(self.headers.get_all('Host', [])) != 1 or host not in self.app.hosts:
            self.respond(403, {'error': '访问地址不正确'})
            return False
        if post and self.headers.get('Origin', '') != 'https://' + host:
            self.respond(403, {'error': '请求来源不正确'})
            return False
        return True

    def do_GET(self):
        if not self.guard():
            return
        if self.path=='/api/maintenance':return self.respond(200,self.app.maintenance.snapshot())
        if self.path=='/admin?login=1':
            maintaining=self.app.maintenance.snapshot()['enabled']
            session=self.app.get_session(self.headers.get('Cookie'),self.client_address[0])
            administrator=bool(session and session.get('user',{}).get('role')=='admin')
            html=self.app.assets['/'][1]
            if maintaining and not administrator:
                marker=b'id="admin-maintenance-notice" hidden'
                if marker not in html or b'<body>' not in html:return self._maintenance_reply(html=True)
                html=html.replace(b'<body>',b'<body data-maintenance-entry="true">',1).replace(marker,b'id="admin-maintenance-notice"',1)
                return self.respond(503,html,'text/html; charset=utf-8',headers={'Retry-After':'300'})
            return self.respond(200,html,'text/html; charset=utf-8')
        if self._maintenance_gate():return
        if self.path in self.app.assets:
            kind, data = self.app.assets[self.path]
            return self.respond(200, data, kind)
        if self.path in {'/api/session','/api/admin/session'}:
            session = self.app.get_session(self.headers.get('Cookie'), self.client_address[0])
            maintaining=self.app.maintenance.snapshot()['enabled']
            if not session or self.path=='/api/admin/session' and maintaining and session.get('user',{}).get('role')!='admin':
                return self.respond(401, {'error':'请先登录','maintenance_enabled':maintaining})
            return self.respond(200, {'csrf':session['csrf'],'user':session.get('user'),'can_import':self.app.can_import(session),'maintenance_enabled':maintaining})
        if self.path=='/api/admin/accounts':
            accounts=self.app.users.public_list(admin=True) if self.app.users else []
            maintaining=self.app.maintenance.snapshot()['enabled']
            return self.respond(200,{'users':[{k:u[k] for k in ('id','username')} for u in accounts if not maintaining or u['role']=='admin'],'maintenance_enabled':maintaining})
        if self.path=='/api/admin/maintenance':
            session=self.app.get_session(self.headers.get('Cookie'),self.client_address[0])
            if not session:return self.respond(401,{'error':'请先登录'})
            if session.get('user',{}).get('role')!='admin':return self.respond(403,{'error':'只有管理员可以管理网站'})
            return self.respond(200,dict(self.app.maintenance.snapshot(),is_admin=True))
        if self.path=='/api/admin/import-policy':
            session=self.app.get_session(self.headers.get('Cookie'),self.client_address[0])
            if not session:return self.respond(401,{'error':'请先登录'})
            if session.get('user',{}).get('role')!='admin':return self.respond(403,{'error':'只有管理员可以管理玩家导入'})
            return self.respond(200,dict(self.app.import_policy.snapshot(),is_admin=True))
        if self.path == '/api/users/devices':
            session = self.app.get_session(self.headers.get('Cookie'), self.client_address[0])
            if not session:
                return self.respond(401, {'error':'请先登录'})
            try:
                with self.app.users.lock:
                    user = self.app.users.get(session['user_id'])
                    if not user or user['role'] != 'admin':
                        return self.respond(403, {'error':'只有管理员可以查看用户设备信息'})
                    records = self.app.devices.public_list() if self.app.devices else []
                    return self.respond(200, {'devices':records, 'max_devices':2})
            except (ValueError,OSError):
                return self.respond(503, {'error':'设备信息暂时无法安全读取'})
        if self.path == '/api/users':
            session = self.app.get_session(self.headers.get('Cookie'), self.client_address[0])
            admin = bool(session and session.get('user', {}).get('role') == 'admin')
            return self.respond(200, {'users': self.app.users.public_list(admin=admin) if self.app.users else []})
        import_match = re.fullmatch(r'/api/imports/([a-f0-9]{32})', self.path)
        if self.path == '/api/imports' or import_match:
            if not self.app.get_session(self.headers.get('Cookie'), self.client_address[0]):
                return self.respond(401, {'error': '请先登录'})
            try:
                if import_match:
                    code, result = self.app.imports.get(import_match.group(1))
                else:
                    code, result = 200, {'jobs': self.app.imports.list()}
            except Exception:
                return self.respond(500, {'error': '整合包处理暂时失败，请稍后重试。'})
            return self.respond(code, result)
        download_match = re.fullmatch(r'/api/downloads/([a-z0-9-]{1,40})', self.path)
        if download_match:
            if not self.app.get_session(self.headers.get('Cookie'), self.client_address[0]):
                return self.respond(401, {'error': '请先登录'})
            if download_match.group(1) not in self.app.manager.servers:
                return self.respond(404, {'error': '客户端整合包不存在'})
            return self.app.downloads.serve(self, download_match.group(1), head_only=self.command == 'HEAD')
        component_match = re.fullmatch(r'/api/client-components/([a-z0-9-]{1,40})', self.path)
        if component_match:
            if not self.app.get_session(self.headers.get('Cookie'),self.client_address[0]):
                return self.respond(401, {'error':'请先登录'})
            try:
                component = self.app.client_selector(component_match.group(1))
                if component is None:
                    return self.respond(404, {'error':'此服务器的选档组件暂不可用，请联系管理员。'})
                root = plain_gateway_file(client_components.ROOT,exists=True,directory=True)
                filename = component['filename']
                if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._+-]{0,160}[.]jar',filename):
                    raise GatewayError('Invalid component name')
                path = plain_gateway_file(root/filename,exists=True,directory=False)
                if path != Path(component['path']):
                    raise GatewayError('Invalid component path')
                data = read_gateway_file(path,8*1024*1024)
                if not data or hashlib.sha256(data).hexdigest()!=component['sha256']:
                    raise GatewayError('Component changed during download')
                return self.respond(200,data,'application/java-archive',headers={
                    'Content-Disposition':'attachment; filename="'+filename+'"',
                    'X-Content-SHA256':component['sha256']})
            except KeyError:
                return self.respond(404, {'error':'服务器或选档组件不存在'})
            except (OSError,ValueError,TypeError):
                return self.respond(503, {'error':'选档组件暂时无法安全下载，请联系管理员。'})
        gateway_match = re.fullmatch(r'/api/servers/([a-z0-9-]{1,40})/gateway', self.path)
        if gateway_match:
            session=self.app.get_session(self.headers.get('Cookie'),self.client_address[0])
            if not session:return self.respond(401,{'error':'请先登录'})
            key=gateway_match.group(1)
            if key not in self.app.manager.servers:return self.respond(404,{'error':'入口记录不存在或暂不可用'})
            admin=session.get('user',{}).get('role')=='admin'
            def collect_gateway():
                try:return 200,self.app.gateways.snapshot(key,is_admin=admin)
                except GatewayError:return 404,{'error':'入口记录不存在或暂不可用'}
                except Exception:
                    LOG.exception('Gateway snapshot unavailable')
                    return 503,{'error':'存档入口状态暂不可用，请稍后重试'}
            code,payload=self.app.poll_snapshot(('gateway',key,admin),collect_gateway)
            return self.respond(code,payload)
        world_match = re.fullmatch(r'/api/servers/([a-z0-9-]{1,40})/worlds', self.path)
        if world_match:
            session = self.app.get_session(self.headers.get('Cookie'), self.client_address[0])
            if not session:
                return self.respond(401, {'error':'请先登录'})
            try:
                code, payload = self.app.worlds.list(world_match.group(1),
                                                     is_admin=session.get('user',{}).get('role')=='admin')
            except WorldError:
                return self.respond(422, {'error':'存档信息无法安全读取，请联系主机管理员检查'})
            except Exception:
                LOG.exception('World list unavailable')
                return self.respond(503, {'error':'存档暂时无法读取，请稍后重试'})
            return self.respond(code, payload)
        log_match = re.fullmatch(r'/api/logs/([a-z0-9-]{1,40})', self.path)
        if self.path == '/api/status' or log_match:
            session = self.app.get_session(self.headers.get('Cookie'), self.client_address[0])
            if not session:
                return self.respond(401, {'error': '请先登录'})
            if log_match:
                code, payload = self.app.manager.read_logs(log_match.group(1))
                return self.respond(code, payload)
            code,payload=self.app.poll_snapshot(('status',),self.app.collect_server_status)
            if code in {200,202}:
                payload=dict(payload,csrf=session['csrf'],user=session.get('user'),
                             can_import=self.app.can_import(session),
                             maintenance_enabled=self.app.maintenance.snapshot()['enabled'])
            return self.respond(code,payload)
        self.respond(404, {'error': '页面不存在'})

    def do_HEAD(self):
        self.do_GET()

    def _maintenance_reply(self, *, html=False):
        state=self.app.maintenance.snapshot()
        headers={'Retry-After':str(state['retry_after'])}
        if html:
            return self.respond(503,maintenance_page(),'text/html; charset=utf-8',headers=headers,
                csp="default-src 'none'; script-src 'self'; connect-src 'self'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        return self.respond(503,{'code':'maintenance','error':state['message'],'retry_after':state['retry_after'],'maintenance_enabled':True},headers=headers)

    def _maintenance_gate(self, *, post=False):
        if not self.app.maintenance.snapshot()['enabled']:return False
        if post:
            if self.path in {'/api/login','/api/admin/login','/api/logout'}:return False
            if re.fullmatch(r'/api/gateway-control/[a-z0-9-]{1,40}/(catalog|ensure|authorize|heartbeat)',self.path):return False
        elif ((self.path in self.app.assets and self.path not in {'/','/admin'}) or
              self.path in {'/api/admin/session','/api/admin/accounts'}):return False
        session=self.app.get_session(self.headers.get('Cookie'),self.client_address[0])
        if session and session.get('user',{}).get('role')=='admin':return False
        self._maintenance_reply(html=not self.path.startswith('/api/'))
        return True

    def _import_gate(self):
        if self.path!='/api/imports' and not re.fullmatch(r'/api/imports/[a-f0-9]{32}/(upload|start)',self.path):return False
        session=self.app.get_session(self.headers.get('Cookie'),self.client_address[0])
        if session and not self.app.can_import(session):
            self.respond(503,{'code':'import_disabled','error':'Service Unavailable'},headers={'Retry-After':'300'})
            return True
        return False

    def do_POST(self):
        if not self.guard(post=True):
            return
        if self._maintenance_gate(post=True):return
        if self._import_gate():return
        control_match=re.fullmatch(r'/api/gateway-control/([a-z0-9-]{1,40})/(catalog|ensure|authorize|heartbeat)',self.path)
        if control_match:
            try:
                if not ipaddress.ip_address(self.client_address[0]).is_loopback:
                    return self.respond(403,{'error':'入口控制仅允许本机连接'})
                lengths=self.headers.get_all('Content-Length',[])
                if self.headers.get('Transfer-Encoding') or len(lengths)!=1 or not re.fullmatch('[0-9]{1,6}',lengths[0]):
                    return self.respond(400,{'error':'入口控制请求格式不正确'})
                size=int(lengths[0])
                if not 0<size<=65536:return self.respond(413,{'error':'入口控制请求过大'})
                raw=self.rfile.read(size)
                if len(raw)!=size:return self.respond(400,{'error':'入口控制请求不完整'})
                payload=json.loads(raw)
                code,result=self.app.gateways.control(*control_match.groups(),payload,self.headers,raw,self.client_address[0],self.path)
                return self.respond(code,result)
            except (ValueError,KeyError,TypeError):return self.respond(400,{'error':'入口控制请求无效'})
            except Exception:
                LOG.exception('Gateway control failed')
                return self.respond(503,{'error':'入口控制暂不可用'})
        upload_match = re.fullmatch(r'/api/imports/([a-f0-9]{32})/upload', self.path)
        if upload_match:
            # Authenticate before consuming even one byte of an archive upload.
            session = self.app.get_session(self.headers.get('Cookie'), self.client_address[0])
            if not session:
                return self.respond(401, {'error': '请先登录'})
            if not hmac.compare_digest(self.headers.get('X-CSRF-Token', ''), session['csrf']):
                return self.respond(403, {'error': '请求校验失败，请重新登录'})
            try:
                lengths = self.headers.get_all('Content-Length', [])
                offsets = self.headers.get_all('X-Upload-Offset', [])
                if (self.headers.get_all('Transfer-Encoding', []) or
                        self.headers.get('Content-Type', '').split(';')[0] != 'application/octet-stream' or
                        len(lengths) != 1 or not re.fullmatch(r'[0-9]{1,8}', lengths[0]) or
                        len(offsets) != 1 or not re.fullmatch(r'[0-9]{1,12}', offsets[0])):
                    raise ValueError()
                size, offset = int(lengths[0]), int(offsets[0])
                if not 1 <= size <= IMPORT_CHUNK_BYTES:
                    raise ValueError()
            except ValueError:
                return self.respond(400, {'error': '上传格式不正确'})
            try:
                self.connection.settimeout(30)
                code, result = self.app.imports.upload(upload_match.group(1), offset, size, self.rfile)
            except Exception:
                return self.respond(500, {'error': '整合包上传失败，请重新上传。'})
            return self.respond(code, result)
        if self.headers.get('Transfer-Encoding') or self.headers.get('Content-Type', '').split(';')[0] != 'application/json':
            return self.respond(400, {'error': '请求格式不正确'})
        try:
            if len(self.headers.get_all('Content-Length', [])) != 1:
                raise ValueError()
            size = int(self.headers['Content-Length'])
            limit = 8192 if self.path == '/api/account/password' else 2048
            if size < 2 or size > limit:
                raise ValueError()
            payload = json.loads(self.rfile.read(size))
            if not isinstance(payload, dict):
                raise ValueError()
        except (ValueError, OSError):
            return self.respond(400, {'error': '请求格式不正确'})
        if self.path in {'/api/login','/api/admin/login'}:
            expected_fields = {'username', 'password'} if self.app.users else {'password'}
            if (not expected_fields <= set(payload) or set(payload)-expected_fields-{'device','remember'} or
                    type(payload.get('remember',False)) is not bool or not isinstance(payload.get('password'), str) or len(payload['password']) > 128 or
                    self.app.users and (not isinstance(payload.get('username'), str) or not re.fullmatch(r'[A-Za-z0-9_]{3,16}', payload['username']))):
                return self.respond(400, {'error': '请求格式不正确'})
            device = payload.get('device', {})
            if not isinstance(device, dict) or set(device)-{'platform','language','timezone','screen_width','screen_height','color_depth','hardware_concurrency','device_memory','max_touch_points'}:
                return self.respond(400, {'error': '设备信息格式不正确'})
            try:
                arguments=(self.client_address[0], payload['password'], payload.get('username'), device, self.headers.get('User-Agent',''), payload.get('remember',False))
                code, token, csrf = (self.app.login(*arguments,admin_only=self.app.maintenance.snapshot()['enabled']) if self.path=='/api/admin/login' else self.app.login(*arguments))
            except DeviceBoundError:
                return self.respond(403, {'code':'device_bound','error':'此设备已绑定其他账号，无法登录；Admin 和 EdwardMu 不受此限制。'})
            except DeviceLimitError:
                return self.respond(403, {'code':'device_limit','error':'此账号已绑定两个设备，无法在新设备登录。'})
            except DeviceIdentityUnavailable as error:
                return self.respond(403, {'code':'device_unverified','error':str(error)})
            except (ValueError, OSError):
                return self.respond(503, {'error':'登录或设备记录暂时无法安全读取或保存，请联系管理员。'})
            if code != 200:
                if code==503 and self.app.maintenance.snapshot()['enabled']:return self._maintenance_reply()
                if code==403:return self.respond(403,{'error':'只有管理员可以登录后台'})
                return self.respond(code, {'error': '在线会话已满，请稍后重试' if code == 503 else '用户名或密码不正确','maintenance_enabled':self.app.maintenance.snapshot()['enabled']})
            age = '; Max-Age=2592000' if payload.get('remember') else ''
            return self.respond(200, {'csrf': csrf, 'user': self.app.sessions[token].get('user'),'can_import':self.app.can_import(self.app.sessions[token]),'maintenance_enabled':self.app.maintenance.snapshot()['enabled']}, cookie=f'__Host-mcstart={token}; Path=/{age}; Secure; HttpOnly; SameSite=Strict')
        session = self.app.get_session(self.headers.get('Cookie'), self.client_address[0])
        if not session:
            return self.respond(401, {'error': '请先登录'})
        if not hmac.compare_digest(self.headers.get('X-CSRF-Token', ''), session['csrf']):
            return self.respond(403, {'error': '请求校验失败，请重新登录'})
        if self.path=='/api/admin/import-policy':
            if not self.app.users:return self.respond(403,{'error':'只有管理员可以管理玩家导入'})
            if set(payload)!={'enabled'} or type(payload.get('enabled')) is not bool:
                return self.respond(400,{'error':'导入设置格式不正确'})
            try:
                with self.app.users.lock,self.app.action_lock:
                    actor=self.app.users.get(session['user_id'])
                    if not actor or actor['role']!='admin':return self.respond(403,{'error':'只有管理员可以管理玩家导入'})
                    self.app.import_policy.snapshot()
                    result=self.app.import_policy.set_enabled(payload['enabled'])
                return self.respond(200,dict(result,is_admin=True,message='玩家导入已开启' if result['enabled'] else '玩家导入已关闭'))
            except (ImportPolicyError,OSError):
                LOG.exception('Player import setting could not be saved')
                return self.respond(503,{'error':'导入设置未能安全保存，请刷新后重试'})
        if self.path=='/api/admin/maintenance':
            if not self.app.users:return self.respond(403,{'error':'只有管理员可以管理网站'})
            if set(payload)!={'enabled'} or type(payload.get('enabled')) is not bool:
                return self.respond(400,{'error':'维护设置格式不正确'})
            try:
                with self.app.users.lock,self.app.action_lock:
                    actor=self.app.users.get(session['user_id'])
                    if not actor or actor['role']!='admin':return self.respond(403,{'error':'只有管理员可以管理网站'})
                    self.app.maintenance.snapshot()
                    result=self.app.maintenance.set_enabled(payload['enabled'])
                return self.respond(200,dict(result,is_admin=True,message='维护模式已开启' if result['enabled'] else '维护模式已关闭'))
            except (MaintenanceError,OSError):
                LOG.exception('Website maintenance setting could not be saved')
                return self.respond(503,{'error':'维护设置未能安全保存，请刷新后重试'})
        gateway_action=re.fullmatch(r'/api/servers/([a-z0-9-]{1,40})/gateway/(check|prepare|enable|disable|remove)',self.path)
        if gateway_action:
            if not self.app.users:return self.respond(403,{'error':'只有管理员可以管理存档入口'})
            if payload!={}:return self.respond(400,{'error':'入口请求格式不正确'})
            try:
                with self.app.users.lock:
                    actor=self.app.users.get(session.get('user_id'))
                    if not actor or actor['role']!='admin':return self.respond(403,{'error':'只有管理员可以管理存档入口'})
                    code,result=self.app.gateways.action(*gateway_action.groups())
                return self.respond(code,result)
            except GatewayError as error:return self.respond(409,{'error':str(error)})
            except Exception:
                LOG.exception('Gateway action failed')
                return self.respond(503,{'error':'入口操作未完成，原服务端与原存档保持现状'})
        world_change = re.fullmatch(r'/api/servers/([a-z0-9-]{1,40})/worlds/(create|switch|rename|delete)', self.path)
        if world_change:
            key, action = world_change.groups()
            valid = (action == 'create' and set(payload) in ({'name'},{'name','template_id'}) and
                     isinstance(payload.get('name'),str) and len(payload['name']) <= 80 and
                     (payload.get('template_id') is None or isinstance(payload['template_id'],str) and
                      re.fullmatch('[a-z0-9-]{1,80}',payload['template_id'])))
            valid = valid or (action in {'switch','delete'} and set(payload) == {'world_id'} and
                             isinstance(payload.get('world_id'),str) and
                             re.fullmatch('[1-9][0-9]{0,8}',payload['world_id']))
            valid = valid or (action == 'rename' and set(payload) == {'world_id','name'} and
                             isinstance(payload.get('world_id'),str) and
                             re.fullmatch('[1-9][0-9]{0,8}',payload['world_id']) and
                             isinstance(payload.get('name'),str) and 0<len(payload['name'].strip())<=80 and
                             len(payload['name'])<=80 and
                             not any(ord(char)<32 or ord(char)==127 for char in payload['name']))
            if not valid:
                return self.respond(400, {'error':'存档请求格式不正确'})
            try:
                if action == 'delete':
                    if not self.app.users:
                        return self.respond(403, {'error':'只有管理员可以删除存档'})
                    # Authority and mutation share the role-store lock, so a
                    # demotion cannot leave a stale privileged request usable.
                    with self.app.users.lock:
                        actor = self.app.users.get(session.get('user_id'))
                        if not actor or actor['role'] != 'admin':
                            return self.respond(403, {'error':'只有管理员可以删除存档'})
                        code, result = self.app.worlds.change(key,action,payload,actor_id=actor['id'])
                else:
                    code, result = self.app.worlds.change(key,action,payload)
            except WorldError as error:
                # Store errors contain reviewed user-facing messages only.
                return self.respond(422, {'error':str(error)})
            except Exception:
                LOG.exception('World change did not complete id=%s',key)
                return self.respond(503, {'error':'存档操作未完成，请重新检查列表；原存档已保留'})
            return self.respond(code,result)
        if self.path == '/api/account/password':
            if not self.app.users or set(payload)!={'current_password','new_password','confirm_password'} or any(not isinstance(payload[key],str) or len(payload[key])>128 for key in payload):
                return self.respond(400, {'error':'请填写当前密码及两次新密码'})
            if payload['new_password'] != payload['confirm_password']:
                return self.respond(400, {'error':'两次输入的新密码不一致'})
            try:
                with self.app.lock:
                    self.app.users.change_password(session['user_id'],payload['current_password'],payload['new_password'])
                    self.app.sessions = {key:value for key,value in self.app.sessions.items() if value.get('user_id')!=session['user_id']}
                    if self.app.remembered:
                        try:
                            self.app.remembered.delete_user(session['user_id'])
                        except (ValueError,OSError):
                            # The changed credential version already rejects all
                            # old tokens, even if their disk cleanup must wait.
                            LOG.warning('Old remembered-login cleanup deferred after password change')
                return self.respond(200, {'message':'密码已修改，请重新登录'},cookie='__Host-mcstart=; Path=/; Max-Age=0; Secure; HttpOnly; SameSite=Strict')
            except ValueError as error:
                return self.respond(400, {'error':str(error)})
            except OSError:
                return self.respond(503, {'error':'密码暂时无法保存，请稍后重试'})
        if self.path in {'/api/users', '/api/users/delete', '/api/users/role'}:
            if not self.app.users:
                return self.respond(403, {'error': '只有管理员可以管理用户'})
            try:
                deleted_id = None
                # Re-read authority while holding the same lock as the mutation.
                # A concurrently demoted administrator cannot use a stale role.
                with self.app.users.lock:
                    actor = self.app.users.get(session.get('user_id'))
                    if not actor or actor['role'] != 'admin':
                        return self.respond(403, {'error': '只有管理员可以管理用户'})
                    if self.path == '/api/users':
                        if set(payload) not in ({'username', 'password', 'minecraft_name'}, {'username', 'password'}):
                            return self.respond(400, {'error': '请求格式不正确'})
                        user = self.app.users.create(payload['username'], payload['password'], payload.get('minecraft_name'))
                        code, result = 201, {'user': user}
                    elif self.path == '/api/users/role':
                        if set(payload) != {'id','role'} or not isinstance(payload['id'],str) or not isinstance(payload['role'],str):
                            return self.respond(400, {'error': '请求格式不正确'})
                        user = self.app.users.set_role(payload['id'], payload['role'])
                        code, result = 200, {'user': user, 'message':'用户权限已更新'}
                    else:
                        if set(payload) != {'id'} or not isinstance(payload['id'], str):
                            return self.respond(400, {'error': '请求格式不正确'})
                        self.app.users.delete(payload['id'])
                        deleted_id = payload['id']
                        code, result = 200, {'message': '用户已删除'}
                if deleted_id:
                    with self.app.lock:
                        self.app.sessions = {key: value for key, value in self.app.sessions.items() if value.get('user_id') != deleted_id}
                    if self.app.remembered:
                        self.app.remembered.delete_user(deleted_id)
                return self.respond(code, result)
            except ValueError as error:
                return self.respond(400, {'error': str(error)})
            except OSError:
                return self.respond(500, {'error': '用户数据暂时无法保存'})
        if self.path == '/api/servers/delete':
            if not self.app.users:
                return self.respond(403, {'error':'只有管理员可以删除服务器'})
            with self.app.users.lock:
                actor = self.app.users.get(session.get('user_id'))
                if not actor or actor['role'] != 'admin':
                    return self.respond(403, {'error':'只有管理员可以删除服务器'})
                if (set(payload) != {'id'} or not isinstance(payload['id'],str) or
                        not re.fullmatch('[a-z0-9-]{1,40}',payload['id'])):
                    return self.respond(400, {'error':'请求格式不正确'})
                try:
                    code, result = self.app.delete_server(payload['id'], actor['id'])
                except Exception:
                    LOG.exception('Server deletion request failed')
                    return self.respond(503, {'error':'删除暂时无法完成，请稍后重试'})
            return self.respond(code, result)
        import_start = re.fullmatch(r'/api/imports/([a-f0-9]{32})/start', self.path)
        if self.path == '/api/imports' or import_start:
            if ((import_start and payload != {}) or
                    (not import_start and set(payload) != {'filename', 'size', 'kind', 'name', 'accept_eula'})):
                return self.respond(400, {'error': '请求格式不正确'})
            try:
                if import_start:
                    code, result = self.app.imports.start(import_start.group(1))
                else:
                    if self.app.users:
                        try:
                            creator = creator_from_logs(session['user'], self.app.manager.servers.values())
                        except ValueError as error:
                            return self.respond(422, {'error': str(error)})
                        code, result = self.app.imports.create(payload, creator=creator)
                    else:
                        code, result = self.app.imports.create(payload)
            except Exception:
                return self.respond(500, {'error': '整合包处理暂时失败，请稍后重试。'})
            return self.respond(code, result)
        if self.path == '/api/start':
            if set(payload) != {'id'} or not isinstance(payload['id'], str) or not re.fullmatch('[a-z0-9-]{1,40}', payload['id']):
                return self.respond(400, {'error': '请求格式不正确'})
            try:
                with self.app.action_lock:
                    plan=(self.app.gateways.shutdown_snapshot(payload['id']) if self.app.gateways.enabled(payload['id']) else self.app.shutdowns.snapshot(payload['id']))
                    if plan and plan['status'] in {'scheduled','stopping'}:
                        return self.respond(409,{'error':'当前有待完成的关服计划'})
                    code, result = self.app.manager.launch(payload['id'])
            except Exception:
                LOG.exception('Launch failed')
                return self.respond(500, {'error': '启动失败，请联系主机管理员'})
            return self.respond(code, result)
        if self.path in {'/api/shutdown','/api/cancel-shutdown'}:
            if set(payload)!={'id'} or not isinstance(payload['id'],str) or not re.fullmatch('[a-z0-9-]{1,40}',payload['id']):
                return self.respond(400,{'error':'请求格式不正确'})
            with self.app.action_lock:
                if self.app.gateways.enabled(payload['id']):
                    method=self.app.gateways.request_shutdown if self.path=='/api/shutdown' else self.app.gateways.cancel_shutdown
                    code,result=method(payload['id'])
                    return self.respond(code,result)
                operation=self.app.shutdowns.request if self.path=='/api/shutdown' else self.app.shutdowns.cancel
                code,result=operation(payload['id'])
            return self.respond(code,result)
        if self.path == '/api/logout' and payload == {}:
            from http.cookies import SimpleCookie
            cookie = SimpleCookie(self.headers['Cookie'])
            with self.app.lock:
                if self.app.remembered:
                    try:
                        self.app.remembered.delete(cookie['__Host-mcstart'].value)
                    except (ValueError,OSError):
                        return self.respond(503, {'error':'退出登录暂时失败，请重试。'})
                self.app.sessions.pop(cookie['__Host-mcstart'].value, None)
            return self.respond(200, {}, cookie='__Host-mcstart=; Path=/; Max-Age=0; Secure; HttpOnly; SameSite=Strict')
        self.respond(404, {'error': '操作不存在'})


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, address, app, context):
        self.app = app
        self.capacity = threading.BoundedSemaphore(24)
        super().__init__(address, Handler)
        # TLS handshake happens in request threads, not in the single accept loop.
        self.context = context

    def process_request(self, request, address):
        if not self.app.allowed_client(address[0]) or not self.capacity.acquire(blocking=False):
            request.close()
            return
        try:
            super().process_request(request, address)
        except BaseException:
            self.capacity.release()
            raise

    def process_request_thread(self, request, address):
        try:
            request.settimeout(10)
            if self.context:
                request = self.context.wrap_socket(request, server_side=True)
            super().process_request_thread(request, address)
        except (OSError, ssl.SSLError):
            request.close()
        finally:
            self.capacity.release()


def main():
    from logging.handlers import RotatingFileHandler
    handler = RotatingFileHandler(BASE / 'panel.log', maxBytes=1000000, backupCount=2, encoding='utf-8')
    logging.basicConfig(level=logging.INFO, handlers=[handler], format='%(asctime)s %(levelname)s %(message)s')
    recover_pending(BASE/'config.json', BASE/'state.json', BASE/'shutdowns.json',
                    Path(r'D:\MinecraftClientDownloads')/'catalog.json')
    config = json.loads((BASE / 'config.json').read_text('utf-8-sig'))
    manager = Manager(config)
    # Local owner-supplied directories become fixed registered entries before
    # the HTTP listener starts. Scanning never launches a game process.
    try:
        from startup_inventory import synchronize_inventory
        synchronize_inventory(manager, BASE/'config.json', BASE/'inventory-report.json')
    except Exception:
        LOG.exception('Startup server directory discovery failed; existing entries retained')
    from fleet_policy import enforce_fleet_whitelists
    enforce_fleet_whitelists(manager, BASE/'backups')
    app = Application(config, manager)
    app.worlds.recover_all()
    scheduler_stop=threading.Event()
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(BASE / 'certificate.pem', BASE / 'private-key.pem')
    servers = []
    try:
        for address in config['bind_addresses']:
            server = Server((address, config['port']), app, context)
            servers.append(server)
        for server in servers:
            threading.Thread(target=server.serve_forever, daemon=True).start()
        threading.Thread(target=app.shutdowns.run,args=(scheduler_stop,),daemon=True).start()
        threading.Thread(target=app.gateways.run,args=(scheduler_stop,),daemon=True).start()
        LOG.info('Panel ready on configured LAN and loopback addresses')
        threading.Event().wait()
    except BaseException:
        LOG.exception('Panel stopped')
        raise
    finally:
        scheduler_stop.set()
        for server in servers:
            server.server_close()


if __name__ == '__main__':
    main()
