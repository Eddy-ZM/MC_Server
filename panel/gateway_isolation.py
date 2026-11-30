"""Registered gateway backends, always AppContainer-contained and supervised.

The owner supervisor holds the kill-on-close Job Object, never the web process.
No uploaded script/executable or caller-supplied Java plan is run on the host.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time

from gateway_security import plain, read, encode, replace

PANEL_BASE=Path(__file__).resolve().parent
BACKEND='windows-appcontainer-v1'
SUPPORT='windows-appcontainer-gateway-v1'
_KEY=re.compile('[a-z0-9-]{1,40}')
_INSTANCE=re.compile(r'lobby|[1-9][0-9]{0,6}')


class GatewayIsolationError(ValueError):
    pass


class GatewayStartupPending(GatewayIsolationError):
    """The independently owned supervisor remains active; do not clear intent."""


def _json(path,limit=16*1024**2):
    raw=read(path,limit)
    if raw is None:raise GatewayIsolationError('隔离入口登记缺失，请联系管理员')
    try:
        value=json.loads(raw.decode('utf-8-sig'))
        if not isinstance(value,dict):raise ValueError()
        return value,raw
    except (ValueError,UnicodeError):raise GatewayIsolationError('隔离入口登记损坏，请联系管理员') from None


def _worker_config():
    import isolated_worker as worker
    try:config=worker._read_config()
    except (OSError,RuntimeError,ValueError):raise GatewayIsolationError('专用隔离运行时配置尚未就绪，请联系管理员') from None
    if config.get('production_firewall_verified') is not True or config.get('gateway_backend_support')!=SUPPORT:
        raise GatewayIsolationError('隔离入口网络代理尚未完成升级验证，请联系管理员')
    return config


def validate_source(entry):
    """Admit only an already registered isolated import; no profile is created."""
    import isolated_worker as worker
    try:
        if not isinstance(entry,dict) or not isinstance(entry.get('id'),str) or not _KEY.fullmatch(entry['id']):raise GatewayIsolationError('导入服编号无法验证')
        config=_worker_config();panel,_=_json(PANEL_BASE/'config.json')
        found=[item for item in panel.get('servers',[]) if isinstance(item,dict) and item.get('id')==entry['id']]
        if len(found)!=1 or found[0].get('managed') is not True or entry.get('managed') is not True:raise GatewayIsolationError('原服务端没有可信隔离登记，请联系管理员')
        source=found[0];cwd=worker._plain_path(Path(source['cwd']),worker.SERVER_ROOT)
        if len(cwd.relative_to(worker.SERVER_ROOT).parts)!=1 or Path(entry.get('cwd',''))!=cwd or entry.get('java')!=source.get('java'):raise GatewayIsolationError('原服务端路径或运行时登记不一致，请联系管理员')
        marker,_=_json(cwd/'.isolated-server.json',65536)
        if not isinstance(marker,dict) or marker.get('backend')!=BACKEND:raise GatewayIsolationError('原服务端隔离标记不正确，请联系管理员')
        java=Path(source['java']);worker._plain_path(java,worker.IMPORT_ROOT/'runtimes')
        if str(java) not in config.get('runtimes',{}).values() or java.name.lower()!='java.exe':raise GatewayIsolationError('入口需要已配置的专用隔离 Java，请联系管理员')
        return dict(source)
    except (OSError,ValueError,RuntimeError,TypeError,KeyError,AttributeError) as error:
        if isinstance(error,GatewayIsolationError):raise
        raise GatewayIsolationError('原服务端隔离条件无法安全验证，请联系管理员') from None


def isolation_ready(entry=None):
    try:
        validate_source(entry) if entry is not None else _worker_config()
        return {'supported':True,'backend':BACKEND,'reason':''}
    except Exception:
        return {'supported':False,'backend':BACKEND,'reason':'隔离入口运行时或网络代理尚未就绪，请联系管理员'}


def _registered(group_id,instance_id):
    try:return _registered_checked(group_id,instance_id)
    except (OSError,ValueError,RuntimeError,TypeError,KeyError,AttributeError) as error:
        if isinstance(error,GatewayIsolationError):raise
        raise GatewayIsolationError('隔离入口可信登记或运行文件校验失败，请联系管理员') from None


def _registered_checked(group_id,instance_id):
    import isolated_worker as worker
    from gateway_instances import _json as manifest_bytes, validate_prepared_group
    if not isinstance(group_id,str) or not _KEY.fullmatch(group_id) or not isinstance(instance_id,str) or not _INSTANCE.fullmatch(instance_id):raise GatewayIsolationError('隔离入口实例编号无效')
    state,_=_json(PANEL_BASE/'gateway-state'/'gateways.json')
    groups=state.get('groups')
    if state.get('schema')!=1 or not isinstance(groups,dict) or len(groups)>256:raise GatewayIsolationError('隔离入口登记结构无效，请联系管理员')
    group=groups.get(group_id)
    root=plain(worker.SERVER_ROOT/'.panel-gateways'/group_id,exists=True,directory=True)
    if not isinstance(group,dict) or group.get('id')!=group_id or Path(group.get('root',''))!=root:raise GatewayIsolationError('隔离入口尚未可信登记，请联系管理员')
    manifest,raw=_json(root/'gateway-group.json',32*1024**2)
    checksum=hashlib.sha256(raw).hexdigest()
    if group.get('manifest_sha256')!=checksum or manifest.get('source_managed') is not True or manifest.get('group_id')!=group_id or manifest.get('group_root')!=str(root):raise GatewayIsolationError('隔离入口配置校验失败，请联系管理员')
    if raw!=manifest_bytes(manifest):raise GatewayIsolationError('隔离入口配置不是规范登记，请联系管理员')
    panel,_=_json(PANEL_BASE/'config.json')
    sources=[item for item in panel.get('servers',[]) if isinstance(item,dict) and item.get('id')==group_id]
    if len(sources)!=1:raise GatewayIsolationError('隔离入口原项目登记不唯一，请联系管理员')
    source=validate_source(sources[0])
    if manifest.get('source_cwd')!=source['cwd']:raise GatewayIsolationError('隔离入口原项目位置不匹配，请联系管理员')
    validate_prepared_group(manifest,verify_files=True)
    instance=manifest['instances'].get(instance_id)
    leaf='lobby' if instance_id=='lobby' else 'world-'+instance_id
    cwd=plain(root/'instances'/leaf,exists=True,directory=True)
    if not isinstance(instance,dict) or instance.get('id')!=instance_id or instance.get('relative_cwd')!='instances/'+leaf or instance.get('cwd')!=str(cwd):raise GatewayIsolationError('隔离入口实例位置不匹配，请联系管理员')
    config=_worker_config();java=Path(instance['java']);worker._plain_path(java,worker.IMPORT_ROOT/'runtimes')
    if str(java) not in config.get('runtimes',{}).values() or java.name.lower()!='java.exe':raise GatewayIsolationError('隔离入口实例运行时不受信任')
    return manifest,instance,checksum


def validate_gateway_request(java,arguments,cwd,config=None):
    """Called by isolated_worker before any AppContainer/JVM instruction runs."""
    import isolated_worker as worker
    try:
        cwd=worker._plain_path(Path(cwd),worker.SERVER_ROOT/'.panel-gateways')
        parts=cwd.relative_to(worker.SERVER_ROOT/'.panel-gateways').parts
        if len(parts)!=3 or parts[1]!='instances' or not re.fullmatch(r'lobby|world-[1-9][0-9]{0,6}',parts[2]):raise GatewayIsolationError('隔离入口目录不符合实例范围')
        identifier='lobby' if parts[2]=='lobby' else parts[2][6:]
        manifest,instance,checksum=_registered(parts[0],identifier)
        if str(java)!=instance['java'] or list(arguments)!=instance['args']:raise GatewayIsolationError('隔离入口启动计划与可信登记不一致')
        return {'manifest':manifest,'instance':instance,'manifest_sha256':checksum}
    except (OSError,ValueError,RuntimeError,KeyError,TypeError,AttributeError) as error:
        if isinstance(error,GatewayIsolationError):raise
        raise GatewayIsolationError('隔离入口启动条件无法安全验证，请联系管理员') from None


def _private(cwd):
    import isolated_worker as worker
    normalized=str(Path(cwd)).translate(str.maketrans('ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz'))
    digest=hashlib.sha256(normalized.encode('utf-8')).hexdigest()[:32]
    root=plain(worker.IMPORT_ROOT/'managed'/('gateway-'+digest))
    root.mkdir(parents=True,exist_ok=True);return plain(root,exists=True,directory=True)


def log_path(manifest,instance_id):
    _,instance,_,_=_context(manifest,instance_id)
    return _private(instance['cwd'])/'console.log'


def _write(path,value):
    before=read(path);replace(path,encode(value),before)


def _identity(pid):
    from external import psutil,canonical
    try:
        process=psutil.Process(pid)
        with process.oneshot():return {'pid':pid,'created':process.create_time(),'cwd':str(Path(process.cwd()).resolve()),'java':str(Path(process.exe()).resolve()),'args':process.cmdline()}
    except psutil.NoSuchProcess:return None
    except (psutil.Error,OSError):raise GatewayIsolationError('隔离入口进程身份暂不可核实，请联系管理员') from None


def _alive(record,*,supervisor=False):
    if not isinstance(record,dict) or type(record.get('pid')) is not int or record['pid']<=0 or type(record.get('created')) not in (int,float) or not math.isfinite(record['created']) or record['created']<=0 or not all(isinstance(record.get(key),str) and record[key] for key in ('cwd','java')):raise GatewayIsolationError('隔离入口进程登记无效')
    observed=_identity(record['pid'])
    if observed is None:return False
    from external import canonical
    if observed['created']!=record['created']:return False
    if canonical(observed['cwd'])!=canonical(record['cwd']) or canonical(observed['java'])!=canonical(record['java']):raise GatewayIsolationError('隔离入口进程身份发生异常，已保留启动记录，请联系管理员')
    if supervisor:
        if not all(isinstance(record.get(key),str) and record[key] for key in ('group_id','instance_id','generation')):raise GatewayIsolationError('隔离入口监督进程登记无效')
        wanted=[str(Path(__file__).resolve()),'--group',record['group_id'],'--instance',record['instance_id'],'--generation',record['generation']]
        if len(observed['args'])!=len(wanted)+1 or observed['args'][1:]!=wanted:raise GatewayIsolationError('隔离入口监督进程命令不匹配，请联系管理员')
    return True


class ObservedJavaProcess:
    def __init__(self,record):self.record=dict(record);self.pid=record['pid']
    def poll(self):return None if _alive(self.record) else self.record.get('exit_code',0)
    def close(self):pass  # The web process deliberately owns no Job Object.
    def wait(self,timeout=None):
        deadline=None if timeout is None else time.monotonic()+timeout
        while self.poll() is None:
            if deadline is not None and time.monotonic()>=deadline:raise TimeoutError('Gateway backend remains active')
            time.sleep(.1)
        return self.poll()


def _context(manifest,instance_id):
    current,instance,checksum=_registered(manifest.get('group_id'),instance_id)
    from gateway_instances import _json as manifest_bytes
    if manifest_bytes(current)!=manifest_bytes(manifest):raise GatewayIsolationError('隔离入口启动前登记已变化，请刷新后重试')
    return current,instance,checksum,_private(instance['cwd'])


def _java_command(instance):
    temporary=Path(instance['cwd'])/'.sandbox-tmp'
    return [instance['java'],'-Djava.net.preferIPv4Stack=true',
            '-Djava.io.tmpdir='+str(temporary),'-Djna.tmpdir='+str(temporary),*instance['args']]


def _reservation(group_id,instance_id,generation=None):
    state,_=_json(PANEL_BASE/'gateway-state'/'gateways.json')
    groups=state.get('groups');group=groups.get(group_id) if isinstance(groups,dict) else None
    if not isinstance(group,dict) or not isinstance(group.get('backend_pending'),dict):raise GatewayIsolationError('隔离入口启动预留不存在，未启动 Java')
    pending=group['backend_pending'].get(instance_id)
    if not isinstance(pending,dict):raise GatewayIsolationError('隔离入口启动预留不存在，未启动 Java')
    nonce=pending.get('generation')
    if group.get('enabled') is not True or not isinstance(nonce,str) or not re.fullmatch('[a-f0-9]{32}',nonce) or (generation is not None and nonce!=generation):raise GatewayIsolationError('隔离入口启动预留已取消或改变，未启动 Java')
    return nonce


def recover(manifest,instance_id):
    current,instance,checksum,private=_context(manifest,instance_id)
    intent_path=private/'intent.json'
    if not intent_path.exists():return None
    intent,_=_json(intent_path,65536)
    if not isinstance(intent,dict) or not isinstance(intent.get('generation'),str) or not re.fullmatch('[a-f0-9]{32}',intent['generation']):raise GatewayIsolationError('隔离入口启动意图无法验证，请联系管理员')
    generation=intent['generation']
    if intent.get('group_id')!=current['group_id'] or intent.get('instance_id')!=instance_id or not re.fullmatch('[a-f0-9]{64}',str(intent.get('manifest_sha256',''))):raise GatewayIsolationError('隔离入口启动意图与可信配置不一致，请联系管理员')
    owner_path=private/'supervisor.json';java_path=private/'instance.json'
    if not owner_path.exists():owner_path=private/'launcher.json'
    owner=_json(owner_path,65536)[0] if owner_path.exists() else None
    java=_json(java_path,65536)[0] if java_path.exists() else None
    for record in (owner,java):
        if record is not None and (not isinstance(record,dict) or record.get('generation')!=generation or record.get('group_id')!=current['group_id'] or record.get('instance_id')!=instance_id or record.get('manifest_sha256')!=intent['manifest_sha256']):raise GatewayIsolationError('隔离入口存在未完成的不同启动记录，请联系管理员')
    # A controlled dependency/config upgrade may change the manifest after an
    # old generation has fully stopped. Archive it only with positive evidence
    # that neither its JVM nor its supervisor can execute again.
    if intent['manifest_sha256']!=checksum:
        if java is not None and _alive(java):raise GatewayIsolationError('旧配置的隔离 Java 尚未退出，已保留启动记录')
        if owner is not None:
            if _alive(owner,supervisor=True):raise GatewayIsolationError('旧配置的隔离监督程序尚未退出，已保留启动记录')
            return None
        if intent.get('state')=='failed':return None
        raise GatewayIsolationError('旧配置的隔离启动状态不明确，已保留记录，请联系管理员')
    if java is not None and java.get('state')=='running' and _alive(java):
        if java.get('manifest_sha256')!=checksum or java.get('cwd')!=instance['cwd'] or java.get('java')!=instance['java']:raise GatewayIsolationError('隔离入口 Java 与当前配置不一致，请联系管理员')
        observed=_identity(java['pid'])
        if observed is None:return {'state':'pending','record':owner,'generation':generation}
        if observed.get('args')!=_java_command(instance):raise GatewayIsolationError('隔离入口 Java 命令与可信启动计划不一致，请联系管理员')
        return ObservedJavaProcess(java)
    if owner is not None and _alive(owner,supervisor=True):return {'state':'pending','record':owner,'generation':generation}
    # A crash immediately around CreateProcess may leave an intent before the
    # independent supervisor self-registers. Never discard that possibility.
    if owner is None and intent.get('state')=='launching':return {'state':'pending','record':None,'generation':generation}
    if owner is None and intent.get('state')=='failed':return None
    if owner is not None:return None  # Verified PID exit; it cannot launch late.
    raise GatewayIsolationError('隔离入口启动状态不明确，已保留记录，请联系管理员')


def launch(manifest,instance_id,*,generation=None,on_supervisor=None,timeout=90):
    if type(timeout) not in (int,float) or not 0<timeout<=180:raise GatewayIsolationError('隔离入口等待时间无效')
    current,instance,checksum,private=_context(manifest,instance_id)
    existing=recover(current,instance_id)
    if isinstance(existing,ObservedJavaProcess):return existing
    if existing is None:
        generation=_reservation(current['group_id'],instance_id,generation)
        if not isinstance(generation,str) or not re.fullmatch('[a-f0-9]{32}',generation):raise GatewayIsolationError('隔离入口启动批次无效')
        # Old stopped records are retained separately rather than overwritten.
        for name in ('supervisor.json','launcher.json','instance.json','intent.json'):
            path=private/name
            if path.exists():
                archive=private/(name+'.'+secrets.token_hex(8)+'.previous');path.rename(archive)
        _write(private/'intent.json',{'schema':1,'state':'launching','generation':generation,'manifest_sha256':checksum,'group_id':current['group_id'],'instance_id':instance_id,'at':time.time()})
        executable=Path(sys.executable)
        if executable.name.lower()=='python.exe' and executable.with_name('pythonw.exe').is_file():executable=executable.with_name('pythonw.exe')
        command=[str(executable),str(Path(__file__).resolve()),'--group',current['group_id'],'--instance',instance_id,'--generation',generation]
        try:process=subprocess.Popen(command,cwd=str(PANEL_BASE),stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        except OSError:
            intent,_=_json(private/'intent.json',65536)
            if intent.get('generation')==generation:intent['state']='failed';_write(private/'intent.json',intent)
            raise GatewayIsolationError('隔离入口监督程序无法启动，请联系管理员') from None
        observed=_identity(process.pid)
        if observed is not None:
            owner={**observed,'schema':1,'kind':'gateway-supervisor','state':'starting','group_id':current['group_id'],'instance_id':instance_id,'generation':generation,'manifest_sha256':checksum}
            # A separate immutable launch record avoids overwriting a newer
            # state written concurrently by the independent supervisor.
            replace(private/'launcher.json',encode(owner),None)
            if on_supervisor is not None:on_supervisor(owner)
    elif on_supervisor is not None and existing.get('record') is not None:on_supervisor(existing['record'])
    deadline=time.monotonic()+timeout
    while time.monotonic()<deadline:
        value=recover(current,instance_id)
        if isinstance(value,ObservedJavaProcess):return value
        if value is None:raise GatewayIsolationError('隔离入口监督程序未能启动 Java，请联系管理员')
        time.sleep(.1)
    raise GatewayStartupPending('隔离入口仍在准备，请继续等待；启动记录已保留')


def supervise(group_id,instance_id,generation):
    import msvcrt
    import isolated_worker as worker
    current,instance,checksum=_registered(group_id,instance_id);private=_private(instance['cwd']);process=None
    with (private/'instance.lock').open('a+b') as lock:
        lock.seek(0)
        if not lock.read(1):lock.write(b'0');lock.flush()
        lock.seek(0)
        try:msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        except OSError:return 3
        owner=None
        try:
            intent,_=_json(private/'intent.json',65536)
            if intent.get('generation')!=generation or intent.get('manifest_sha256')!=checksum or intent.get('state')!='launching':raise GatewayIsolationError('隔离入口启动意图已变化')
            observed=_identity(os.getpid())
            owner={**observed,'schema':1,'kind':'gateway-supervisor','state':'starting','group_id':group_id,'instance_id':instance_id,'generation':generation,'manifest_sha256':checksum}
            _write(private/'supervisor.json',owner)
            _reservation(group_id,instance_id,generation)
            worker.prepare_gateway_profile(instance['cwd'],instance['java'],instance['args'])
            validate_gateway_request(instance['java'],instance['args'],instance['cwd'])
            latest,_=_json(private/'intent.json',65536)
            if latest!=intent:raise GatewayIsolationError('隔离入口启动意图在准备期间变化')
            _reservation(group_id,instance_id,generation)
            memory=int(instance.get('memory_mb',6144))
            if not 512<=memory<=8192:raise GatewayIsolationError('隔离入口内存限额超出安全运行范围')
            process=worker.spawn_isolated(instance['java'],instance['args'],instance['cwd'],mode='gateway',log_path=private/'console.log',memory_mb=memory,cpu_percent=80)
            identity=_identity(process.pid)
            if identity is None:raise GatewayIsolationError('隔离 Java 启动后无法核实身份')
            record={**identity,'schema':1,'kind':'backend','state':'running','group_id':group_id,'instance_id':instance_id,'generation':generation,'manifest_sha256':checksum,'at':time.time()}
            _write(private/'instance.json',record);owner['state']='running';_write(private/'supervisor.json',owner)
            while process.poll() is None:time.sleep(.25)
            record.update(state='ended',exit_code=process.poll() or 0);_write(private/'instance.json',record)
            owner['state']='ended';_write(private/'supervisor.json',owner);return record['exit_code']
        except Exception:
            if owner is not None:owner.update(state='failed',error='隔离入口启动失败，请联系管理员');_write(private/'supervisor.json',owner)
            return 2
        finally:
            if process is not None:process.close()
            lock.seek(0);msvcrt.locking(lock.fileno(),msvcrt.LK_UNLCK,1)


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--group',required=True);parser.add_argument('--instance',required=True);parser.add_argument('--generation',required=True)
    arguments=parser.parse_args();raise SystemExit(supervise(arguments.group,arguments.instance,arguments.generation))
