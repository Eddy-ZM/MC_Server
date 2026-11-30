"""Authenticated pack upload, isolated boot verification and transactional registration."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import sys
import threading
import time

from pack_analysis import PackError, safe_extract, analyze_pack
from archive_extract import safe_unpack
from pack_exports import build_client_export
from downloads import DownloadCatalog
from pack_prepare import prepare_pack
from import_diagnostics import diagnose_failure, public_diagnosis
from name_policy import valid_project_name, PROJECT_NAME_ERROR
from access_policy import ACCESS_PROPERTIES, apply_creator_access, validate_creator
from log_encoding import decode_log_bytes
import isolated_worker

CHUNK_SIZE = 4 * 1024**2
MAX_UPLOAD = 10 * 1024**3
MAX_STORAGE = 100 * 1024**3
MIN_FREE = 30 * 1024**3
ACTIVE = {'analyzing', 'preparing', 'testing', 'packaging', 'registering'}
ID = re.compile(r'[a-f0-9]{32}')
_PIPELINE = threading.Lock()


def atomic_json(path, value):
    path = Path(path)
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2), 'utf-8')
    temp.replace(path)


def clean_name(value):
    name = re.sub(r'[\x00-\x1f\\/:*?"<>|%&^!]', '_', str(value)).strip(' .')[:72]
    if not name or name.split('.')[0].upper() in {'CON', 'PRN', 'AUX', 'NUL', *(f'COM{x}' for x in range(10)), *(f'LPT{x}' for x in range(10))}:
        name = 'Minecraft'
    return name


def tree_bytes(root, maximum=MAX_STORAGE):
    total = 0
    for folder, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = [d for d in dirs if not Path(folder, d).is_symlink()]
        for name in files:
            path = Path(folder, name)
            if not path.is_symlink():
                try:
                    total += path.stat().st_size
                except FileNotFoundError:
                    pass
            if total > maximum:
                return total
    return total


def port_free(port):
    try:
        with socket.socket() as listener:
            listener.bind(('0.0.0.0', port))
        return True
    except OSError:
        return False


def next_port(servers, root, available=None, *, reserved_ports=()):
    """Fill the lowest free game/RCON pair without renumbering existing servers."""
    servers = list(servers)
    ports = {int(s['port']) for s in servers}
    for directory in Path(root).iterdir():
        match = re.search(r'_\((\d{4,5})\)$', directory.name)
        if match and directory.is_dir():
            ports.add(int(match[1]))
    reserved = ports | {p + 20 for p in ports} | set(reserved_ports)
    reserved.update(int(s['rcon_port']) for s in servers if s.get('rcon_port') is not None)
    available = available or port_free
    for candidate in range(25565, 65516):
        if candidate not in reserved and candidate + 20 not in reserved and available(candidate) and available(candidate + 20):
            return candidate
    raise PackError('没有可分配的服务器和 RCON 端口')


def properties(name, port, password='', testing=False):
    # Production requires Mojang authentication; private smoke tests accept no
    # players and remain offline inside their zero-network AppContainer.
    values = {'server-port': port, 'server-ip': '127.0.0.1' if testing else '', 'enable-rcon': str(not testing).lower(),
              'rcon.port': port+20, 'rcon.password': password,
              'broadcast-rcon-to-ops': 'false', 'enable-query': 'false',
              'online-mode': 'false' if testing else 'true', 'enforce-secure-profile': 'false',
              'motd': name, 'max-players': 20, 'view-distance': 8,
              'simulation-distance': 6, 'spawn-protection': 16,
              'level-name': '__import_test_world' if testing else 'world'}
    values.update(ACCESS_PROPERTIES)
    return '\n'.join(f'{key}={str(value).encode("unicode_escape").decode("ascii")}' for key, value in values.items())+'\n'


class ImportService:
    def __init__(self, config, manager, config_path=None):
        self.config, self.manager = config, manager
        self.config_path = Path(config_path or Path(__file__).parent/'config.json')
        self.root = Path(config.get('import_root', r'D:\MinecraftImportWork'))
        self.server_root = Path(config['server_root'])
        self.jobs = {}
        self.lock = threading.RLock()
        self.upload_slots = threading.BoundedSemaphore(2)
        self.loaded = False
        self.upload_locks = {}
        production = self.root == Path(r'D:\MinecraftImportWork')
        self.client_catalog = DownloadCatalog(Path(config.get('client_download_root',r'D:\MinecraftClientDownloads' if production else str(self.root/'client-downloads'))))

    def _load(self):
        if self.loaded:
            return
        with self.lock:
            if self.loaded:
                return
            for path in (self.root, self.root/'jobs'):
                if path.exists() and (path.is_symlink() or getattr(path.lstat(), 'st_file_attributes', 0)&0x400):
                    raise PackError('导入工作目录不可用')
            (self.root/'jobs').mkdir(parents=True, exist_ok=True)
            for folder in (self.root/'jobs').iterdir():
                if not ID.fullmatch(folder.name) or not folder.is_dir() or folder.is_symlink():
                    continue
                try:
                    job = json.loads((folder/'job.json').read_text('utf-8'))
                    if job.get('id') != folder.name:
                        continue
                    if job.get('status') in ACTIVE or job.get('processing'):
                        registered = next((s for s in self.manager.servers.values() if s.get('import_id')==job['id']), None)
                        if registered:
                            job.update(status='ready', stage='ready', message='服务器已成功加入列表', result={k: registered[k] for k in ('id','name','port')})
                            job['result']['rcon_port'] = registered['port']+20
                            job['result']['client']=next((item for item in self.client_catalog.public_list() if item['id']==registered['id']),None)
                        else:
                            job.update(status='interrupted', stage='interrupted', message='网站重启使导入中断，请重新上传；未发布的项目不会启动')
                        atomic_json(folder/'job.json', job)
                    self.jobs[job['id']] = job
                except (OSError, ValueError):
                    continue
            self.loaded = True

    def _dir(self, key):
        if not isinstance(key, str) or not ID.fullmatch(key):
            raise PackError('导入任务不存在')
        path = self.root/'jobs'/key
        if path.resolve() != path or path.is_symlink():
            raise PackError('导入任务目录不可用')
        return path

    def _save(self, job):
        job['updated_at'] = time.time()
        atomic_json(self._dir(job['id'])/'job.json', job)

    def _public(self, job):
        fields = ('id', 'filename', 'name', 'status', 'stage', 'message', 'size', 'uploaded', 'created_at', 'updated_at', 'result')
        result = {key: job[key] for key in fields if key in job}
        if 'analysis' in job:
            result['analysis'] = {key: job['analysis'].get(key) for key in ('name', 'minecraft', 'loader_kind', 'loader_version', 'source_format', 'removed_client_mods')}
            fixes=job['analysis'].get('compatibility_fixes')
            if isinstance(fixes,list):result['analysis']['compatibility_fixes']=[self._redact(value)[:1000] for value in fixes[:100] if isinstance(value,str)]
        report=public_diagnosis(job.get('diagnosis'))
        if report:
            result['diagnosis']={key:([self._redact(value) for value in values] if isinstance(values,list) else self._redact(values) if isinstance(values,str) else values) for key,values in report.items()}
        attempts=job.get('repair_attempts')
        if type(attempts) is int:result['repair_attempts']=min(1,max(0,attempts))
        try:
            with (self._dir(job['id'])/'progress.log').open('rb') as source:
                offset=max(0, source.seek(0, 2)-40000)
                source.seek(offset)
                log = decode_log_bytes(source.read(40000), start_truncated=bool(offset))
            if job.get('status') == 'testing':
                boot = self._dir(job['id'])/'boot.log'
                if boot.is_file():
                    with boot.open('rb') as source:
                        offset=max(0, source.seek(0,2)-30000)
                        source.seek(offset)
                        log += '\n'+decode_log_bytes(source.read(30000), start_truncated=bool(offset))
            result['log_tail'] = self._redact(log)
        except FileNotFoundError:
            result['log_tail'] = ''
        return result

    def _redact(self, text):
        text = re.sub(r'(?i)(rcon\.password|password|token|secret|api[_-]?key)\s*[:=]\s*[^\s,;]+', r'\1=[已隐藏]', str(text))
        text = re.sub(r'(?i)[a-z]:[\\/][^\s\r\n"<>]+', '[本机路径]', text)
        for server in self.manager.servers.values():
            try:
                data = (Path(server['cwd'])/'server.properties').read_text('utf-8-sig')
                for password in re.findall(r'(?m)^rcon\.password=([^\r\n]+)', data):
                    text = text.replace(password, '[已隐藏]')
            except (OSError, UnicodeError):
                pass
        return text

    def _note(self, key, text, **changes):
        with self.lock:
            job = self.jobs[key]
            if changes:
                job.update(**changes)
            job['message'] = self._redact(text)[:1000]
            path = self._dir(key)/'progress.log'
            if path.exists() and path.stat().st_size > 250000:
                with path.open('rb') as source:
                    source.seek(-100000, 2)
                    tail = source.read()
                path.write_bytes(tail)
            with path.open('a', encoding='utf-8') as source:
                source.write(time.strftime('[%H:%M:%S] ')+self._redact(text)+'\n')
            self._save(job)

    def list(self):
        self._load()
        with self.lock:
            return [self._public(j) for j in sorted(self.jobs.values(), key=lambda j: j['created_at'], reverse=True)[:50]]

    def get(self, key):
        self._load()
        with self.lock:
            if key not in self.jobs:
                return 404, {'error': '导入任务不存在'}
            return 200, {'job': self._public(self.jobs[key])}

    def create(self, payload, creator=None):
        if not isinstance(payload, dict) or set(payload) != {'filename', 'size', 'kind', 'name', 'accept_eula'} or payload.get('accept_eula') is not True:
            return 400, {'error': '请确认文件信息并接受 Minecraft EULA'}
        filename, size, kind, name = (payload.get(k) for k in ('filename', 'size', 'kind', 'name'))
        if not valid_project_name(name):
            return 400, {'code':'invalid_project_name', 'error':PROJECT_NAME_ERROR}
        if not isinstance(filename, str) or len(filename) > 240 or '/' in filename or '\\' in filename or not filename.lower().endswith(('.zip','.mrpack','.7z','.rar','.tar','.tar.gz','.tgz')) or any(ord(c)<32 for c in filename):
            return 400, {'error': '请上传 ZIP、MRPACK、7Z、RAR、TAR、TAR.GZ 或 TGZ 整合包'}
        if type(size) is not int or not 1 <= size <= MAX_UPLOAD or kind not in ('auto', 'server', 'client'):
            return 400, {'error': '文件信息不正确，压缩包最大 10 GB'}
        if creator is not None or self.config.get('users_required'):
            try:creator=validate_creator(creator)
            except PackError as error:
                return 422, {'code':'creator_identity_required','error':str(error)}
        self._load()
        with self.lock:
            if len(self.jobs)>=100 or sum(j['status'] in {'queued', 'uploading'} | ACTIVE for j in self.jobs.values())>=8:
                return 409, {'error': '待处理任务较多，请稍后再上传'}
            if shutil.disk_usage(self.root).free < MIN_FREE + size*3 or tree_bytes(self.root/'jobs')+size*3 > MAX_STORAGE:
                return 507, {'error': '主机导入空间不足，请联系管理员清理历史任务'}
            key = secrets.token_hex(16)
            self._dir(key).mkdir()
            now = time.time()
            job = dict(id=key, filename=filename, size=size, kind=kind, name=name, requested_name=name.strip(), accept_eula=True,
                       uploaded=0, status='uploading', stage='uploading', message='等待上传文件', created_at=now, updated_at=now)
            if creator is not None:job['creator']=creator
            self.jobs[key] = job
            self._save(job)
            return 201, {'job': self._public(job), 'chunk_size': CHUNK_SIZE}

    def upload(self, key, offset, size, stream):
        self._load()
        if type(offset) is not int or type(size) is not int or not 0<=offset or not 0<size<=CHUNK_SIZE:
            return 400, {'error': '上传分片格式不正确'}
        if not self.upload_slots.acquire(blocking=False):
            return 503, {'error': '上传通道繁忙，请稍后重试'}
        try:
            with self.lock:
                job = self.jobs.get(key)
                if not job:
                    return 404, {'error': '导入任务不存在'}
                if job['status'] != 'uploading' or offset != job['uploaded'] or offset+size > job['size']:
                    return 409, {'error': '上传进度不匹配，请重新选择文件上传'}
                chunk_lock = self.upload_locks.setdefault(key, threading.Lock())
            if not chunk_lock.acquire(blocking=False):
                return 409, {'error': '该任务正在接收文件'}
            try:
                path = self._dir(key)/'upload.zip'
                with path.open('r+b' if path.exists() else 'w+b') as target:
                    target.seek(offset)
                    try:
                        remaining = size
                        while remaining:
                            data = stream.read(min(1024**2, remaining))
                            if not data:
                                raise OSError('Incomplete upload')
                            target.write(data)
                            remaining -= len(data)
                        target.flush()
                    except BaseException:
                        target.truncate(offset)
                        raise
                with self.lock:
                    job['uploaded'] = offset+size
                    if job['uploaded'] == job['size']:
                        job.update(status='queued', stage='queued', message='上传完成，等待检查')
                    self._save(job)
                    return 200, {'job': self._public(job), 'uploaded': job['uploaded']}
            except OSError:
                return 400, {'error': '上传中断，请重新上传整合包'}
            finally:
                chunk_lock.release()
        finally:
            self.upload_slots.release()

    def start(self, key):
        self._load()
        with self.lock:
            job = self.jobs.get(key)
            if not job:
                return 404, {'error': '导入任务不存在'}
            if job['status'] != 'queued' or job['uploaded'] != job['size'] or job.get('processing'):
                return 409, {'error': '任务未上传完成或已经处理'}
            self._note(key, '已进入检查队列，前一个任务完成后会自动处理', processing=True, status='queued', stage='queued')
            try:
                threading.Thread(target=self._run_queued, args=(key,), daemon=True, name='pack-import').start()
            except BaseException:
                job['processing'] = False
                self._save(job)
                raise
            return 202, {'job': self._public(job)}

    def _run_queued(self, key):
        _PIPELINE.acquire()
        self._note(key, '开始解压并检查项目', status='analyzing', stage='analyzing')
        self._pipeline(key)

    def _pipeline(self, key):
        try:
            self._process(key)
        except PackError as error:
            self._failure_diagnosis(key, {'startup_failure':str(error),'stage':self.jobs[key].get('stage')})
            self._note(key, str(error), status='failed', stage='failed')
        except isolated_worker.SandboxUnavailable:
            self._failure_diagnosis(key, {'status':'sandbox_unavailable'})
            self._note(key, '隔离运行环境尚未就绪，已停止处理；请联系主机管理员检查导入工作程序', status='failed', stage='failed')
        except BaseException as error:
            # Full private traceback is useful to the owner; never send it to players.
            import traceback
            (self._dir(key)/'failure-private.log').write_text(traceback.format_exc(), 'utf-8')
            self._failure_diagnosis(key, {'startup_failure':'处理失败（'+type(error).__name__+'）','stage':self.jobs[key].get('stage')})
            self._note(key, '处理失败，已保留检查日志，请联系主机管理员（'+type(error).__name__+'）', status='failed', stage='failed')
        finally:
            with self.lock:
                self.jobs[key]['processing'] = False
                self._save(self.jobs[key])
            _PIPELINE.release()

    def _failure_diagnosis(self, key, outcome):
        # Keep an already specific boot report when the pipeline catches the
        # resulting PackError. Preparation/publishing failures get reports too.
        job=self.jobs[key]
        if not isinstance(job.get('diagnosis'),dict):
            job['diagnosis']=diagnose_failure(outcome,job.get('analysis'))
            self._save(job)

    def _process(self, key):
        job, directory = self.jobs[key], self._dir(key)
        safe_unpack(directory/'upload.zip', directory/'extracted', job['filename'])
        analysis = analyze_pack(directory/'extracted', job['filename'], job['kind'])
        if getattr(self.manager,'config',{}).get('gateway_default_enabled',False):analysis['gateway_entry_required']=True
        if job['name'].strip():
            analysis['name'] = job['name'].strip()
        with self.lock:
            job.update(name=analysis['name'], analysis=analysis)
            self._save(job)
        if not analysis.get('can_prepare'):
            raise PackError('；'.join(analysis.get('issues') or ['未能可靠确认 Minecraft 和加载器版本，请上传完整整合包']))
        self._note(key, f"识别到 {analysis['name']}，Minecraft {analysis['minecraft']}，{analysis['loader_kind']} {analysis.get('loader_version','')}", status='preparing', stage='preparing')
        plan = prepare_pack(analysis, directory/'extracted', directory/'sandbox', self.root/'cache', lambda message: self._note(key, message))
        analysis['removed_client_mods'] = plan.get('removed_client_mods', [])
        analysis['compatibility_fixes'] = plan.get('compatibility_fixes', [])
        job['repair_attempts']=0
        self._save(job)
        config = isolated_worker._read_config()
        java = config.get('runtimes', {}).get('java'+str(plan['java_major']))
        if not java:
            raise PackError('未配置此版本所需的隔离 Java 环境')
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            test_port = listener.getsockname()[1]
        sandbox = directory/'sandbox'
        (sandbox/'server.properties').write_text(properties(analysis['name'], test_port, testing=True), 'ascii')
        args = ['-Xms256M', '-Xmx3G', '-Djava.awt.headless=true', '-Dfile.encoding=UTF-8', *plan['arguments'], 'nogui']
        self._note(key, '开始隔离开服测试，首次生成世界可能需要数分钟', status='testing', stage='testing')
        job['repair_attempts']=1 if analysis['compatibility_fixes'] else 0
        self._save(job)
        outcome = isolated_worker.run_isolated(java, args, sandbox, timeout=600, log_path=directory/'boot.log', stop_when_ready=True, expected_port=test_port)
        self._note(key, outcome.get('log_tail', ''))
        if not outcome.get('passed'):
            self._failure_diagnosis(key,outcome)
            reason = outcome.get('startup_failure') or ('测试超时' if outcome.get('timed_out') else '启动未达到就绪状态或未能正常保存退出')
            raise PackError(reason+'；请查看测试日志中的缺失依赖、客户端模组或版本不兼容信息')
        if shutil.disk_usage(self.root).free < MIN_FREE:
            raise PackError('测试通过，但主机剩余空间不足，未发布服务器')
        self._note(key,'开服测试已通过，正在制作 CurseForge 客户端下载，服务端仅保留在主机',status='packaging',stage='packaging')
        artifact_dir=directory/'exports'
        artifact_dir.mkdir()
        notify=lambda message:self._note(key,message)
        client_artifact=build_client_export(analysis,directory/'extracted',artifact_dir/'client.zip',self.root/'cache',notify)
        job['artifacts']={'client':client_artifact}
        self._save(job)
        self._promote(key, analysis, plan, java, sandbox)

    def _promote(self, key, analysis, plan, java, sandbox):
        if not valid_project_name(self.jobs[key].get('requested_name', '')):
            raise PackError(PROJECT_NAME_ERROR)
        creator=self.jobs[key].get('creator')
        if creator is not None or self.config.get('users_required'):
            creator=validate_creator(creator)
        worker_config = isolated_worker._read_config()
        if not worker_config.get('production_firewall_verified'):
            raise PackError('开服测试已通过，生产隔离网络尚未配置，未发布服务器；请联系管理员')
        self._note(key, '开服测试通过，正在建立服务器目录并分配端口', stage='registering', status='registering')
        # The contained process is now gone. Refuse any link it may have created
        # before the owner performs filesystem operations or moves this tree.
        for folder, dirs, files in os.walk(sandbox, followlinks=False):
            for name in dirs+files:
                path = Path(folder, name)
                if path.is_symlink() or getattr(path.lstat(), 'st_file_attributes', 0)&0x400:
                    raise PackError('测试包创建了链接或重定向路径，未发布服务器')
        with self.manager.lock:
            port = next_port(self.manager.servers.values(), self.server_root,
                             reserved_ports=self._reserved_ports(key))
            with self.lock:
                job = self.jobs[key]
                job['reserved_port'] = port
                self._save(job)
            name = clean_name(analysis['name'])
            destination = self.server_root/f'{name}_({port})'
            if destination.exists():
                raise PackError('目标目录已存在，未覆盖任何文件')
            # No uploaded startup script or world is carried into this directory.
            test_world = sandbox/'__import_test_world'
            if test_world.exists():
                if test_world.resolve().parent != sandbox.resolve() or test_world.is_symlink():
                    raise PackError('测试世界目录异常')
                shutil.rmtree(test_world)
            password = self._rcon_password()
            (sandbox/'server.properties').write_text(properties(name, port, password), 'ascii')
            if creator is not None:apply_creator_access(sandbox,creator)
            server_id = 'import-'+key[:20]
            marker = {'backend': 'windows-appcontainer-v1', 'id': server_id, 'java_major': plan['java_major'],
                      'arguments': plan['arguments'], 'import_id': key}
            atomic_json(sandbox/'.isolated-server.json', marker)
            supervisor = Path(__file__).parent/'managed_server.py'
            # Server uploads and converted client packs share this wrapper.
            # Discard uploaded launchers and always return immediately when the
            # isolated server stops, preserving its exit status without prompts.
            python = str(Path(sys.executable).with_name('python.exe'))
            bat = ('@echo off\r\nsetlocal\r\n"'+python+'" "'+str(supervisor)+
                   '" --id '+server_id+' --config "'+str(self.config_path)+'"\r\n'
                   'exit /b %ERRORLEVEL%\r\n')
            (sandbox/'run.bat').write_text(bat, 'utf-8')
            sandbox.rename(destination)
            entry = {'id': server_id, 'name': analysis['name'], 'cwd': str(destination), 'script': str(destination/'run.bat'),
                     'java': java, 'port': port, 'args': [], 'managed': True,
                     'managed_arguments': plan['arguments'], 'import_id': key, 'java_major': plan['java_major']}
            if creator is not None:entry['creator_id']=creator['id']
            client_published=False
            try:
                isolated_worker.prepare_server_profile(destination, java)
                artifacts=self.jobs[key]['artifacts']
                client=self.client_catalog.publish(server_id,artifacts['client'])
                client_published=True
                self.manager.add_server(entry, self.config_path)
            except BaseException:
                if client_published:self.client_catalog.unpublish(server_id)
                destination.rename(sandbox)
                raise
            result = {'id': server_id, 'name': analysis['name'], 'port': port, 'rcon_port': port+20,
                      'client':client}
            with self.lock:
                self.jobs[key]['result'] = result
            self._note(key, f'已创建服务器，游戏端口 {port}，RCON 端口 {port+20}；可在服务器列表启动。新导入服仅供 Tailscale 访问，要求正版身份验证。', status='ready', stage='ready')

    def _reserved_ports(self, current_key):
        # The global import pipeline serializes publication. Persisted active
        # reservations also protect recovery and any other pending publisher;
        # completed task history must not hold a deleted server's port forever.
        reserved = set()

        def pair(value):
            if isinstance(value, bool) or not re.fullmatch(r'[0-9]{1,5}', str(value)):
                return
            port = int(value)
            if 1 <= port <= 65535:
                reserved.add(port)
                if port + 20 <= 65535:
                    reserved.add(port + 20)

        with self.lock:
            for key, job in self.jobs.items():
                if key == current_key or not (job.get('status') in ACTIVE or
                        (job.get('status') == 'queued' and job.get('processing'))):
                    continue
                result = job.get('result') if isinstance(job.get('result'), dict) else {}
                for value in (job.get('reserved_port'), job.get('port'), result.get('port')):
                    pair(value)
                rcon = result.get('rcon_port')
                if type(rcon) is int and 1 <= rcon <= 65535:
                    reserved.add(rcon)
        gateway = getattr(self.manager, 'gateway', None)
        if gateway is not None:
            with gateway.lock:
                for group in gateway.groups.values():
                    for port in group.get('allocated_ports', []):
                        pair(port)
        return reserved

    def _rcon_password(self):
        # Respect the owner's fleet credential policy without storing it in job JSON.
        for server in self.manager.servers.values():
            try:
                text = (Path(server['cwd'])/'server.properties').read_text('utf-8-sig')
                values = re.findall(r'(?m)^rcon\.password=([^\r\n]+)', text)
                if len(values)==1:
                    return values[0]
            except OSError:
                pass
        return secrets.token_urlsafe(32)
