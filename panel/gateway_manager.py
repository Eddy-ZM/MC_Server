"""Same-pack authenticated gateways, owned copies, and bounded lifecycle control.

Original server files are never rewritten. A disabled/prepared gateway never
changes the existing launch path. Enabling requires a completely stopped source.
"""
from __future__ import annotations
import copy
import hashlib
import json
import logging
import math
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import threading
import time
import uuid

from external import canonical, psutil
from gateway_security import GatewayError, ControlVerifier, plain, read, encode, replace, digest
from rcon_shutdown import send_rcon, parse_player_count, PlayersOnlineError, SAFETY_MESSAGE, SAFETY_TITLE, WARN_ONE, WARN_TEN
from world_store import WorldStore
from gateway_backend_lifecycle import BackendLifecycle

LOG=logging.getLogger('mc-start')
KEY=re.compile('[a-z0-9-]{1,40}')
WORLD=re.compile('[1-9][0-9]{0,6}')
NAME=re.compile('[A-Za-z0-9_]{1,16}')
BUSY={'checking','preparing'}
START_TIMEOUT=600
BACKEND_START_MESSAGES={
    'insufficient_memory':'内存不足，暂未启动新的存档实例，请联系管理员。',
    'backend_port_busy':'存档内部端口已被占用，未启动重复实例，请联系管理员。',
    'backend_start_failed':'存档实例启动未完成，请联系管理员检查服务端日志。',
}


class GatewayBackendBlocked(GatewayError):
    """A safe, retryable refusal before any backend Java is accepted."""
    def __init__(self,code):
        self.code=code
        super().__init__(BACKEND_START_MESSAGES[code])


def process_state(record):
    """False means exited; None is an unverifiable process and blocks reuse."""
    if not record:return False
    try:
        process=psutil.Process(record['pid'])
        with process.oneshot():
            if process.create_time()!=record['created']:return False
            if canonical(process.cwd())!=canonical(record['cwd']):return None
            if canonical(process.exe())!=canonical(record['java']):return None
            return process.is_running() and process.status()!=psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:return False
    except (psutil.Error,OSError,KeyError,ValueError):return None


class GatewayManager(BackendLifecycle):
    def __init__(self, manager, shutdowns, action_lock, base, *, runtime_root=None,
                 state_root=None, components=None, clock=time.time, port_check=None, backup_root=None):
        self.manager,self.shutdowns,self.action_lock=manager,shutdowns,action_lock
        self.base=plain(Path(base),exists=True,directory=True)
        self.runtime_root=plain(Path(runtime_root) if runtime_root else Path(manager.config['server_root'])/'.panel-gateways')
        self.state_root=plain(Path(state_root) if state_root else self.base/'gateway-state')
        self.path=self.state_root/'gateways.json'
        self.backup_root=Path(backup_root) if backup_root else Path(r'D:\MinecraftServer_Backup\gateways')
        self.cache=self.state_root/'component-cache'
        self.clock,self.port_check=clock,port_check
        self.components=components
        self.lock=threading.RLock();self.groups={};self.children={};self.jobs={};self.hearts={}
        self.backend_threads={}
        self._last_inventory=0
        self.verifier=ControlVerifier(clock);self.error=None
        self._bytes=None
        try:
            from gateway_archive import recover_gateway_removal
            recover_gateway_removal(self.runtime_root,self.backup_root,self.path)
            self._bytes=read(self.path)
            data=json.loads(self._bytes) if self._bytes else {'schema':1,'groups':{}}
            if data.get('schema')!=1 or not isinstance(data.get('groups'),dict) or len(data['groups'])>256:
                raise GatewayError('入口状态记录无效')
            for key,group in data['groups'].items():
                if not KEY.fullmatch(key) or not isinstance(group,dict) or group.get('id')!=key:
                    raise GatewayError('入口身份记录无效')
                if group.get('root')!=str(self.runtime_root/key):raise GatewayError('入口运行路径不匹配')
                if group.get('status') in BUSY:
                    group.update(status='failed',reason='上次准备任务已中断，原服和原存档未改动，可重新准备。')
                self.groups[key]=group
            for key,group in self.groups.items():
                if group.get('sync_pending') and self._all_stopped(group):
                    self._recover_sync(key)
        except (ValueError,OSError):
            self.error='入口状态记录无法安全读取，请联系主机管理员检查；原服保持现状。'
            LOG.exception('Gateway state unavailable; original servers retained')

    def _module(self):
        if self.components is None:
            import gateway_components
            self.components=gateway_components
        return self.components

    def _save(self):
        if self.error:raise GatewayError(self.error)
        self.state_root.mkdir(parents=True,exist_ok=True);plain(self.state_root,exists=True,directory=True)
        raw=encode({'schema':1,'groups':self.groups})
        replace(self.path,raw,self._bytes);self._bytes=raw

    def _busy_port(self,port):
        if self.port_check:return self.port_check(port)
        from panel import port_busy
        return port_busy(port)

    def _entry(self,key):
        if not isinstance(key,str) or not KEY.fullmatch(key) or key not in self.manager.servers:
            raise GatewayError('服务器不存在')
        return self.manager.servers[key]

    def _source_stopped(self,key):
        entry=self._entry(key)
        self.manager.discovery.scan(force=True)
        status=self.manager.original_status(entry) if hasattr(self.manager,'original_status') else self.manager.status(entry)
        plan=self.shutdowns.snapshot(key)
        return bool(not self.manager.discovery.failed and status['can_start'] and
                    status['state'] in {'stopped','ended'} and not (plan and plan['status'] in {'scheduled','stopping'}))

    def enabled(self,key):
        with self.lock:return bool(not self.error and self.groups.get(key,{}).get('enabled'))

    def busy(self,key):
        with self.lock:return bool(self.groups.get(key,{}).get('status')=='preparing')

    def exists(self,key):
        with self.lock:return bool(self.groups.get(key,{}).get('manifest_sha256') or (self.runtime_root/key).exists())

    def _manifest(self,key):
        group=self.groups.get(key)
        if not group or not group.get('manifest_sha256'):raise GatewayError('入口实例尚未准备')
        from gateway_legacy_support import UPGRADE_JOURNAL, recover_prepared_upgrade
        root=self.runtime_root/key
        if (root/UPGRADE_JOURNAL).exists():
            recover_prepared_upgrade(root,group['manifest_sha256'],guard=lambda:self._all_stopped(group))
        from gateway_runtime_integrity import JOURNAL, recover_runtime_integrity
        if (root/JOURNAL).exists():
            recover_runtime_integrity(root,group['manifest_sha256'],guard=lambda:self._all_stopped(group))
        path=plain(self.runtime_root/key/'gateway-group.json',exists=True,directory=False)
        raw=read(path)
        if hashlib.sha256(raw).hexdigest()!=group['manifest_sha256']:
            raise GatewayError('入口实例计划已改变，请联系主机管理员检查')
        result=json.loads(raw)
        if result.get('group_id')!=key or result.get('group_root')!=str(self.runtime_root/key):
            raise GatewayError('入口实例身份不匹配')
        if result.get('source_managed',False) is not (self._entry(key).get('managed') is True):
            raise GatewayError('入口隔离登记与原服务器不一致，请联系管理员；不会以普通进程启动导入内容')
        if not group.get('sync_pending') and self._all_stopped(group):
            result=self._upgrade_runtime_log_integrity(key,result)
        return result

    def _upgrade_runtime_log_integrity(self,key,manifest):
        from gateway_runtime_integrity import is_runtime_log, upgrade_runtime_integrity
        if not any(is_runtime_log(name) for value in manifest['instances'].values() for name in value.get('launch_integrity',{})):
            return manifest
        return upgrade_runtime_integrity(manifest,guard=lambda:self._all_stopped(self.groups[key]),
            commit=lambda updated:self._commit_dependency_manifest(key,updated))

    def _commit_dependency_manifest(self,key,manifest):
        group=self.groups[key];old=group['manifest_sha256']
        group['manifest_sha256']=digest(self.runtime_root/key/'gateway-group.json')
        try:self._save()
        except Exception:
            group['manifest_sha256']=old
            raise

    def _upgrade_legacy_dependencies(self,key):
        from gateway_legacy_support import MIXIN, has_mixin_bootstrap, upgrade_prepared_group
        manifest=self._manifest(key);launch=manifest.get('launch_plan',{})
        minecraft=launch.get('minecraft')
        if launch.get('kind')!='forge' or minecraft not in MIXIN:return manifest
        if launch.get('args',[])[:1]!=['-jar']:return manifest
        if has_mixin_bootstrap(self.runtime_root/key/'base-runtime',minecraft,launch.get('args',[])):return manifest
        artifact=self._module().fetch_component(MIXIN[minecraft],self.cache)
        return upgrade_prepared_group(manifest,artifact,guard=lambda:self._all_stopped(self.groups[key]),
            commit=lambda updated:self._commit_dependency_manifest(key,updated))

    def world_entry(self,key):
        with self.lock:
            if not self.enabled(key):return None
            return dict(self._manifest(key)['catalog_entry'])

    def _all_stopped(self,group):
        if group.get('backend_pending'):return False
        if not all(process_state(item) is False for item in group.get('processes',{}).values()):return False
        root=group.get('root')
        if not root:return True
        images=None
        def registered_images():
            # Do not call _manifest here: its recovery guard calls us. Only a
            # hash-pinned owned manifest can prove which Java images belong to
            # this tree, including the narrower backend-only repair guard.
            owner=plain(self.runtime_root/group['id'],exists=True,directory=True)
            if canonical(root) not in {canonical(owner),canonical(owner/'instances')}:
                raise ValueError('Unrecognized process-scan root')
            raw=read(plain(owner/'gateway-group.json',exists=True,directory=False))
            if hashlib.sha256(raw).hexdigest() not in {
                    group.get('manifest_sha256'),group.get('sync_expected_sha256')}:
                raise ValueError('Unverified process-scan manifest')
            manifest=json.loads(raw)
            if manifest.get('group_id')!=group['id'] or canonical(manifest['group_root'])!=canonical(owner):
                raise ValueError('Unrecognized process-scan manifest')
            paths=[manifest['launch_plan']['java']]
            paths.extend(item['java'] for item in manifest['instances'].values())
            # Conservatively retain every other configured/recorded image too:
            # denied cwd access for a known runtime is never an exclusion.
            paths.extend(item['java'] for item in self.manager.servers.values())
            for item in self.groups.values():
                if item.get('proxy'):paths.append(item['proxy']['java'])
                paths.extend(record['java'] for record in item.get('processes',{}).values())
            if not paths or any(not isinstance(value,str) or not value or not Path(value).is_absolute() for value in paths):
                raise ValueError('Unverified Java image identity')
            return {canonical(value) for value in paths}
        try:
            root=Path(root)
            plain(root)
            if not root.exists():return True
            for process in psutil.process_iter(['name']):
                if str(process.info.get('name','')).lower() not in {'java.exe','javaw.exe','java'}:continue
                try:
                    if Path(process.cwd()).resolve().is_relative_to(root):return False
                except psutil.NoSuchProcess:continue
                except (psutil.Error,OSError):
                    # A host service may expose its image via Windows limited
                    # process-query rights while denying cwd access. Service
                    # birth time changes at reboot, so tree age alone cannot
                    # distinguish it from an unregistered owned Java child.
                    try:
                        if process.create_time()<group.get('root_created_after',0):continue
                        image=process.exe()
                        if not isinstance(image,str) or not image or not Path(image).is_absolute():return False
                        if images is None:images=registered_images()
                        if Path(image).resolve().is_relative_to(self.runtime_root/group['id']):return False
                        if canonical(image) in images:return False
                        if not process.is_running():continue
                        # A positively different kernel-reported Java image
                        # cannot be one of our admitted launch identities.
                        continue
                    except psutil.NoSuchProcess:continue
                    except (psutil.Error,OSError,KeyError,TypeError,ValueError):return False
        except (psutil.Error,OSError):return False
        return True

    def _plan_public(self,plan):
        facts=plan.get('facts')
        if not isinstance(facts,dict):facts={}
        return {'minecraft':facts.get('minecraft'),'loader':facts.get('loader'),
                'forwarding_mode':plan.get('forwarding'),
                'components':[{'name':item.get('name',item.get('filename','组件')),'version':item.get('version','')}
                              for item in plan.get('artifacts',[]) if isinstance(item,dict)],
                'warnings':list(plan.get('warnings',[]))+list(plan.get('reasons',[]))+list(plan.get('requirements',[]))}

    def snapshot(self,key,*,is_admin=False):
        with self.action_lock,self.manager.lock,self.lock:
            entry=self._entry(key);group=self.groups.get(key,{})
            status=group.get('status','unprepared');enabled=bool(group.get('enabled'))
            stopped=self._all_stopped(group)
            source_stopped=self._source_stopped(key) if not enabled else True
            if enabled and not stopped and status!='failed':
                status='stopping' if group.get('shutdown',{}).get('status')=='stopping' else (
                    'running' if self._proxy_alive(group) is True and self._busy_port(entry['port']) else 'starting')
            if group.get('backend_repair') and status not in {'failed','stopping'}:status='preparing'
            result={'id':key,'status':status,'enabled':enabled,'is_admin':bool(is_admin),
                    'public_address':self._public_address(entry),
                    'can_prepare':bool(is_admin and source_stopped and not enabled and not group.get('manifest_sha256') and status not in BUSY and stopped and not self.error),
                    'can_enable':bool(is_admin and source_stopped and not enabled and status=='prepared' and stopped and not self.error),
                    'can_disable':bool(is_admin and enabled and stopped and not self.error),
                    'can_remove':bool(is_admin and not enabled and stopped and (self.runtime_root/key).exists() and status not in BUSY and not self.error),
                    'reason':self.error or group.get('reason',''),
                    'progress':copy.deepcopy(group.get('progress',{})),
                    'failure':self._public_failure(group),
                    'runtime_verified':bool(group.get('runtime_verified')),'worlds':[]}
            if group.get('plan'):result['plan']=self._plan_public(group['plan'])
            if group.get('manifest_sha256'):
                try:
                    manifest=self._manifest(key)
                    catalog=WorldStore(manifest['catalog_entry'])
                    if not catalog.pending_recovery():
                        for world in catalog.snapshot()['worlds']:
                            live=process_state(group.get('processes',{}).get(world['id']))
                            result['worlds'].append({k:world[k] for k in ('id','number','name')})
                            result['worlds'][-1].update(state='running' if live is True else 'unknown' if live is None else 'stopped')
                except (ValueError,OSError):result['reason']='入口副本需要恢复或检查，原服及原档保留。'
            return result

    def _public_address(self,entry):
        host=next((value for value in self.manager.config['bind_addresses'] if value not in {'127.0.0.1','::1'}),'127.0.0.1')
        return host+':'+str(entry['port'])

    def action(self,key,action):
        with self.action_lock,self.manager.lock,self.lock:
            entry=dict(self._entry(key))
            if self.error:return 503,{'error':self.error}
            group=self.groups.get(key)
            if action in {'check','prepare'}:
                if group and (group.get('enabled') or not self._all_stopped(group) or group.get('status') in BUSY):
                    return 409,{'error':'入口正在使用或准备中，请等待操作完成'}
                if action=='prepare' and not self._source_stopped(key):
                    return 409,{'error':'请先完全关闭原服务器，再创建入口副本'}
                if action=='prepare' and group and group.get('manifest_sha256'):
                    return 409,{'error':'已有入口副本会保留进度，请先备份移除后再重新准备'}
                group=self.groups.setdefault(key,{'id':key,'root':str(self.runtime_root/key),'enabled':False,'processes':{}})
                group.update(status='checking' if action=='check' else 'preparing',reason='',
                             progress={'stage':'checking','message':'正在核对运行版本和适配组件'})
                self._save()
                thread=threading.Thread(target=self._prepare_job,args=(entry,action),daemon=True)
                self.jobs[key]=thread;thread.start()
                return 202,{'message':'正在检查适配。' if action=='check' else '正在准备组件和独立存档副本。'}
            if not group:return 409,{'error':'请先检查并准备入口组件'}
            if group.get('status') in BUSY:return 409,{'error':'入口正在准备或修复依赖，请等待任务完成'}
            if not self._all_stopped(group):return 409,{'error':'请先保存并关闭入口及所有存档实例'}
            if action=='enable':
                if group.get('status')!='prepared' or group.get('enabled') or not self._source_stopped(key):
                    return 409,{'error':'请先准备入口，并等待原服务器完全关闭'}
                if any(other.get('enabled') and (not self.manager.config.get('gateway_default_enabled',False) or not self._all_stopped(other))
                       and self.manager.servers.get(other_key,{}).get('port')==entry['port']
                       for other_key,other in self.groups.items() if other_key!=key):
                    return 409,{'error':'同端口已有其他整合包入口，请先停用它'}
                self._manifest(key)
                if not group.get('used'):
                    import gateway_instances
                    if not gateway_instances.source_matches(self._manifest(key),entry):
                        return 409,{'error':'原服存档或组件已更新，请备份移除旧副本后重新准备，避免使用过期进度'}
                group.update(enabled=True,entry_requested=True,status='enabled',reason='入口使用独立副本，原服和原档保留。')
                self._save();return 200,{'message':'存档入口已启用，点击启动服务器即可启动入口。'}
            if action=='disable':
                if entry.get('managed') and self.manager.config.get('gateway_default_enabled'):
                    return 409,{'error':'导入服务器统一使用正版存档入口，不能切换为直连模式。'}
                group.update(enabled=False,entry_requested=False,status='prepared',reason='已返回原服务端；入口副本的游戏进度已保留。')
                self._save();return 200,{'message':'入口已停用，独立存档副本仍保留。'}
            if action=='remove':return self._remove(key)
            return 400,{'error':'入口操作无效'}

    def _progress(self,key,stage,message,detail=None):
        value={'stage':stage,'message':message}
        if isinstance(detail,dict):
            percent=detail.get('percent')
            value['percent']=percent if type(percent) in (int,float) and math.isfinite(percent) and 0<=percent<=100 else None
            completed,total=detail.get('completed'),detail.get('total')
            if (type(completed) is int and type(total) is int and 0<=completed<=total<=2**63-1
                    and detail.get('unit') in {'bytes','items','files'}):
                value.update(completed=completed,total=total,unit=detail['unit'])
        with self.lock:
            self.groups[key]['progress']=value;self._save()

    def _progress_event(self,key,value):
        if not isinstance(value,dict):return
        stage,message=value.get('stage'),value.get('message')
        if not isinstance(stage,str) or not re.fullmatch('[a-z][a-z0-9_-]{0,39}',stage):return
        if not isinstance(message,str) or not 0<len(message)<=700:return
        if re.search(r'[\x00-\x1f\x7f]|[A-Za-z]:[\\/]|\\\\|(?:password|secret|token|api[_-]?key)\s*[:=]',message,re.I):return
        if any(self.groups[key].get(name) and self.groups[key][name] in message for name in ('control_secret','forwarding_secret')):return
        self._progress(key,stage,message,value)

    def _allocate_ports(self,key,world_ids):
        reserved={value for entry in self.manager.servers.values() for value in (entry['port'],entry['port']+20)}
        for other_key,group in self.groups.items():
            if other_key==key:continue
            for value in group.get('allocated_ports',[]):reserved.update((value,value+20))
        allocated=[]
        for _ in range(len(world_ids)+1):
            for port in range(32000,65516):
                if port not in reserved and port+20 not in reserved and not self._busy_port(port) and not self._busy_port(port+20):break
            else:raise GatewayError('没有可用的本机实例端口')
            allocated.append(port);reserved.update((port,port+20))
        self.groups[key]['allocated_ports']=allocated;self._save()
        return {'lobby':allocated[0],'worlds':dict(zip(world_ids,allocated[1:])),'reserved':sorted(reserved-set(allocated)-{value+20 for value in allocated})}

    def _prepare_job(self,entry,action):
        key=entry['id']
        try:
            module=self._module();plan=module.plan_components(entry,cache=self.cache)
            with self.lock:
                self.groups[key]['plan']=plan
                if plan.get('status')!='candidate':
                    self.groups[key].update(status='blocked',reason='；'.join(plan.get('reasons',[])) or '此版本尚无已验证的适配组件')
                    self._save();return
                if action=='check':
                    prepared=bool(self.groups[key].get('manifest_sha256'))
                    self.groups[key].update(status='prepared' if prepared else 'unprepared',
                        reason='适配检查通过，已准备的入口副本已保留。' if prepared else '适配检查通过，可以准备组件和存档副本。',progress={})
                    self._save();return
            self._progress(key,'components','正在获取并验证固定版本组件')
            provisioned=module.provision(plan,self.cache,progress=lambda value:self._progress_event(key,value))
            import gateway_instances
            with self.action_lock,self.manager.lock,self.lock:
                if not self._source_stopped(key):raise GatewayError('原服已启动，准备已取消')
                source=gateway_instances.read_source_catalog(entry)
                creation_lower_bound=time.time()
                if not (self.runtime_root/key).exists():
                    self.groups[key]['root_created_after']=creation_lower_bound
                ports=self._allocate_ports(key,[item['id'] for item in source['worlds']])
                forwarding=self.groups[key].setdefault('forwarding_secret',secrets.token_hex(32))
                control=self.groups[key].setdefault('control_secret',secrets.token_hex(32))
                self._save()
            components=module.instance_components(plan,provisioned,forwarding)
            self._progress(key,'copying','正在创建独立实例和存档副本，原存档保持原位')
            guard=lambda:self._source_stopped(key)
            manifest=gateway_instances.prepare_group(entry,source,self.runtime_root/key,components,ports,guard=guard,
                progress=lambda value:self._progress_event(key,value))
            self._progress(key,'publishing','正在生成并验证入口配置')
            self._configure_proxy(key,manifest,provisioned,forwarding,control)
            manifest_path=self.runtime_root/key/'gateway-group.json'
            with self.action_lock,self.manager.lock,self.lock:
                if not self._source_stopped(key):raise GatewayError('原服在准备期间启动，入口保持停用')
                self.groups[key].update(status='prepared',manifest_sha256=digest(manifest_path),
                                        progress={},runtime_verified=False,used=False,
                                        reason='独立副本已准备，需实际正版客户端验证登录与选档。')
                self._save()
        except Exception as error:
            LOG.exception('Gateway preparation failed id=%s',key)
            with self.lock:
                self.groups[key].update(status='failed',reason=self._preparation_error(key,action,error),progress={})
                try:self._save()
                except Exception:LOG.exception('Gateway preparation error state could not be saved')

    def _preparation_error(self,key,action,error):
        """Publish curated domain errors, never raw filesystem/network traces."""
        from gateway_components import ComponentError
        from gateway_instances import InstanceError
        from world_store import WorldError
        from gateway_legacy_support import LegacySupportError
        from gateway_runtime_integrity import RuntimeIntegrityError
        text='操作未完成，请重试或联系主机管理员检查。'
        if isinstance(error,(GatewayError,ComponentError,InstanceError,WorldError,LegacySupportError,RuntimeIntegrityError)):
            candidate=str(error)
            group=self.groups.get(key,{})
            private=[group.get('control_secret'),group.get('forwarding_secret')]
            if (0<len(candidate)<=350 and not re.search(r'[\x00-\x1f\x7f]|[A-Za-z]:[\\/]|\\\\|(?:password|secret|token|api[_-]?key)\s*[:=]',candidate,re.I)
                    and not any(value and value in candidate for value in private)):
                text=candidate
        elif isinstance(error,TimeoutError):text='操作超时，请检查主机网络和磁盘后重试。'
        elif isinstance(error,PermissionError):text='主机无法读取或写入入口文件，请检查权限及文件占用。'
        elif isinstance(error,OSError):text='读取、复制或下载未完成，请检查主机网络、磁盘及文件占用后重试。'
        return ('适配检查失败：' if action=='check' else '准备失败：')+text

    def _proxy_java(self):
        candidates=[]
        for entry in self.manager.servers.values():
            path=Path(entry['java']).resolve(strict=True);release=read(path.parent.parent/'release',1024**2)
            if release:
                match=re.search(rb'JAVA_VERSION="([0-9]+)',release)
                if match and int(match[1])>=21:candidates.append((int(match[1]),str(path)))
        if not candidates:raise GatewayError('缺少运行入口所需的Java21或更新版本')
        return min(candidates)[1]

    def _configure_proxy(self,key,manifest,provisioned,forwarding,control):
        if not re.fullmatch('[a-f0-9]{64}',control):raise GatewayError('入口控制密钥格式无效，未生成不安全入口')
        root=plain(self.runtime_root/key/'proxy');root.mkdir(parents=True,exist_ok=True)
        artifacts=provisioned['artifacts'];hashes={}
        for item in artifacts:
            if item['role'] not in {'proxy','selector','proxy_bridge'}:continue
            relative='proxy.jar' if item['role']=='proxy' else 'plugins/'+item['filename']
            target=root/relative;target.parent.mkdir(parents=True,exist_ok=True)
            source=plain(Path(item['path']),exists=True,directory=False)
            if digest(source)!=item['sha256']:raise GatewayError('入口组件校验不一致')
            if target.exists():
                if digest(target)!=item['sha256']:raise GatewayError('入口组件目标已改变，未覆盖')
            else:shutil.copy2(source,target)
            if digest(target)!=item['sha256']:raise GatewayError('入口组件复制校验失败')
            hashes[relative]=item['sha256']
        group=self.groups[key];entry=self._entry(key)
        group['prejoin_selection']=self._prejoin_available()
        config=self._proxy_config_bytes(key,manifest)
        for path,value in ((root/'velocity.toml',config),(root/'forwarding.secret',(forwarding+'\n').encode('ascii'))):
            current=read(path)
            if current not in (None,value):raise GatewayError('入口配置目标已改变，未覆盖')
            if current is None:replace(path,value,None)
        selector=root/'plugins'/'world-selector';selector.mkdir(parents=True,exist_ok=True)
        certificate=plain(self.base/'certificate.pem',exists=True,directory=False)
        selector_config=encode({'schema':1,'group_id':key,'endpoint_base':'https://127.0.0.1:'+str(self.manager.config['port']),
                   'shared_secret':control,'certificate_path':str(certificate),'lobby_server':'lobby',
                   'request_timeout_seconds':10,'start_timeout_seconds':600,'prejoin_enabled':group['prejoin_selection']})
        current=read(selector/'config.json')
        if current not in (None,selector_config):raise GatewayError('入口控制配置已改变，未覆盖')
        if current is None:replace(selector/'config.json',selector_config,None)
        stats=root/'plugins'/'bStats';stats.mkdir(exist_ok=True)
        if read(stats/'config.txt') is None:replace(stats/'config.txt',b'enabled=false\n',None)
        info={'java':self._proxy_java(),'cwd':str(root),'hashes':hashes,'config_sha256':hashlib.sha256(config).hexdigest(),
              'selector_sha256':digest(selector/'config.json'),'secret_sha256':digest(root/'forwarding.secret')}
        with self.lock:group['proxy']=info

    def _proxy_config_bytes(self,key,manifest):
        entry=self._entry(key)
        prejoin=bool(self.groups[key].get('prejoin_selection'))
        lines=['config-version = "2.8"','bind = "'+self._public_address(entry)+'"',
               'motd = "Minecraft World Selector"','online-mode = true','force-key-authentication = true',
               'player-info-forwarding-mode = "'+manifest['forwarding']+'"',
               'forwarding-secret-file = "forwarding.secret"','announce-forge = true',
               '[servers]']
        for instance in manifest['instances'].values():
            lines.append(instance['server_name']+' = "127.0.0.1:'+str(instance['port'])+'"')
        lines.extend(['try = []' if prejoin else 'try = ["lobby"]','[forced-hosts]'])
        if not prejoin:lines.append('"'+self._public_address(entry).rsplit(':',1)[0]+'" = ["lobby"]')
        lines.extend(['[advanced]','login-ratelimit = 0','bungee-plugin-message-channel = true',
                      'show-ping-requests = false','[query]','enabled = false',
                      '[packet-limiter]','interval = 7','packets-per-second = -1','bytes-per-second = -1',
                      'decompressed-bytes-per-second = 5242880',''])
        return '\n'.join(lines).encode('utf-8')

    def _prejoin_available(self):
        path=self.base/'gateway-selector.json'
        raw=read(path)
        if not raw:return False
        try:metadata=json.loads(raw)
        except ValueError:raise GatewayError('入口选档组件版本记录无效，请联系管理员')
        enabled=metadata.get('prejoin_selection') is True or 'prejoin_selection' in metadata.get('features',[])
        if enabled and (metadata.get('schema')!=1 or metadata.get('protocol')!=1 or
                        digest(self.base/'gateway-selector.jar')!=metadata.get('sha256')):
            raise GatewayError('入口选档组件校验失败，请联系管理员')
        return enabled

    def _remove(self,key):
        group=self.groups[key]
        if group.get('enabled'):return 409,{'error':'请先停用入口，再备份移除'}
        from gateway_archive import remove_gateway
        # Even an interrupted copy with no completed manifest must be archivable.
        # Archive identity comes from the fixed owned root, never from its files.
        root=plain(self.runtime_root/key,exists=True,directory=True)
        script=root/'run.bat'
        if not script.exists():
            script=root/'.gateway-archive-only.bat'
            if read(script) is None:replace(script,b'@exit /b 1\r\n',None)
        entry={'id':key,'name':self._entry(key)['name'],'port':self._entry(key)['port'],
               'cwd':str(root),'script':str(script)}
        remaining={k:v for k,v in self.groups.items() if k!=key}
        new_bytes=encode({'schema':1,'groups':remaining})
        peers=[{'id':k,'cwd':str(self.runtime_root/k),'script':str(self.runtime_root/k/'run.bat')} for k in self.groups]
        try:
            result=remove_gateway(key,self.runtime_root,self.backup_root,self.path,self._bytes,new_bytes,
                                  entry,peers=peers,
                                  guard=lambda:not group.get('enabled') and self._all_stopped(group))
        except Exception:
            if (self.state_root/'gateway-removal.json').exists():self.error='入口归档尚待恢复，请重启网站或联系主机管理员检查'
            raise
        self.groups=remaining;self._bytes=result['new_state_bytes']
        return 200,{'message':'入口副本已完整备份并移除，原服保持不变。','backup_name':result['backup_name']}

    def _proxy_alive(self,group):
        return process_state(group.get('processes',{}).get('proxy'))

    def _public_failure(self,group):
        value=group.get('failure')
        if not isinstance(value,dict):return None
        identifier,kind,message=value.get('id'),value.get('kind'),value.get('message')
        stamp=value.get('occurred_at')
        if (not isinstance(identifier,str) or not re.fullmatch('[a-f0-9]{32}',identifier)
                or kind not in {'lobby','proxy','backend'} or not isinstance(message,str)
                or not 0<len(message)<=350 or type(stamp) not in (int,float) or not math.isfinite(stamp)):
            return None
        if re.search(r'[\x00-\x1f\x7f]|[A-Za-z]:[\\/]|\\\\|(?:password|secret|token|api[_-]?key)\s*[:=]',message,re.I):return None
        if any(group.get(name) and group[name] in message for name in ('control_secret','forwarding_secret')):return None
        result={key:value[key] for key in ('id','kind','message','occurred_at')}
        if isinstance(value.get('launch_id'),str) and re.fullmatch('[a-f0-9]{32}',value['launch_id']):
            result['launch_id']=value['launch_id']
        return result

    def _launch_failure(self,key,kind,message):
        group=self.groups[key]
        previous=self._public_failure(group)
        if group.get('status')=='failed' and previous and previous.get('launch_id')==group.get('launch_id'):
            return
        diagnosis=self._startup_diagnosis(key,kind)
        if diagnosis:message=diagnosis['summary']+'。'+message
        message=message[:330]
        if '请联系管理员' not in message:message=message.rstrip('。')+'。请联系管理员。'
        group.update(launch_requested=False,launch_monitoring=False,status='failed',reason=message,
            failure={'id':uuid.uuid4().hex,'kind':kind,'message':message,'occurred_at':self.clock(),
                     'launch_id':group.get('launch_id')})
        self._save()
        return diagnosis

    def _startup_diagnosis(self,key,kind):
        try:
            group=self.groups[key];identifier='proxy' if kind=='proxy' else 'lobby'
            record=group.get('startup_logs',{}).get(identifier)
            if group.get('launch_id') and not record:return None
            if kind=='proxy':path=plain(self.runtime_root/key/'proxy/gateway-console.log',exists=True,directory=False)
            else:
                from gateway_instances import instance_log_path
                path=plain(instance_log_path(self._manifest(key),'lobby'),exists=True,directory=False)
            with path.open('rb') as stream:
                size=stream.seek(0,os.SEEK_END)
                offset=record.get('offset',0) if isinstance(record,dict) else 0
                if type(offset) is not int or not 0<=offset<=size:offset=0
                stream.seek(max(offset,size-512*1024))
                text=stream.read(512*1024).decode('utf-8','replace')
            from gateway_diagnostics import diagnose_startup
            return diagnose_startup(text,minecraft=self._manifest(key).get('launch_plan',{}).get('minecraft'))
        except (ValueError,OSError,KeyError):return None

    def _remember_log_offset(self,key,identifier,path):
        path=plain(path)
        try:offset=path.stat().st_size
        except FileNotFoundError:offset=0
        self.groups[key].setdefault('startup_logs',{})[identifier]={'offset':offset}

    def _start_dependency_repair(self,key,diagnosis):
        group=self.groups[key]
        if not diagnosis or diagnosis.get('code') not in {'missing_mixin','missing_dependency'}:return
        history=group.setdefault('repair_history',[])
        identity={name:diagnosis.get(name) for name in ('code','dependency','required_version')}
        if len(history)>=3 or identity in history or not self._all_stopped(group):return
        history.append(identity)
        group.update(status='preparing',progress={'stage':'dependency_search','message':'正在匹配缺少的依赖，原存档保持不变','percent':None})
        self._save();launch_id=group.get('launch_id')
        thread=threading.Thread(target=self._dependency_repair_job,args=(key,diagnosis,launch_id),daemon=True)
        self.jobs[key]=thread;thread.start()

    def _dependency_repair_job(self,key,diagnosis,launch_id):
        try:
            with self.action_lock,self.manager.lock,self.lock:
                group=self.groups[key]
                if group.get('launch_id')!=launch_id or not self._all_stopped(group):return
                manifest=self._manifest(key);launch=manifest.get('launch_plan',{})
            def progress(value):
                with self.lock:
                    if self.groups[key].get('launch_id')==launch_id:self._progress_event(key,value)
            if diagnosis['code']=='missing_mixin':
                from gateway_legacy_support import MIXIN
                artifact=self._module().fetch_component(MIXIN[launch['minecraft']],self.cache,progress=progress)
            else:
                from gateway_dependency_resolver import resolve_dependency, ensure_dependency_absent
                ensure_dependency_absent(manifest,diagnosis.get('dependency'))
                artifact=resolve_dependency(diagnosis,minecraft=launch.get('minecraft'),loader=launch.get('kind'),
                    cache=self.cache/'dependencies',progress=progress)
            with self.action_lock,self.manager.lock,self.lock:
                group=self.groups[key]
                if group.get('launch_id')!=launch_id:return
                from gateway_legacy_support import upgrade_prepared_group, install_prepared_dependency
                install=upgrade_prepared_group if diagnosis['code']=='missing_mixin' else install_prepared_dependency
                self._progress(key,'installing','正在安装并校验已确认的依赖，原存档保持不变')
                install(self._manifest(key),artifact,guard=lambda:self._all_stopped(group),
                    commit=lambda updated:self._commit_dependency_manifest(key,updated))
                group.update(status='enabled',progress={},reason='已补齐确认的依赖，正在重新启动大厅。')
                self._save()
                self.launch(key,_repair_retry=True)
        except Exception as error:
            LOG.exception('Automatic gateway dependency repair incomplete id=%s',key)
            with self.lock:
                group=self.groups.get(key,{})
                if group.get('launch_id')!=launch_id:return
                text='自动补齐依赖未完成，请检查可用来源、版本和文件占用。'
                from gateway_dependency_resolver import DependencyResolutionError
                if isinstance(error,DependencyResolutionError):text='自动补齐依赖未完成：'+str(error)
                group['progress']={}
                self._launch_failure(key,'lobby',text)

    def public_status(self,key):
        with self.lock:
            group=self.groups.get(key,{})
            def reply(**value):return dict(value,gateway_failure=self._public_failure(group))
            if group.get('status')=='preparing':
                return reply(state='preparing',label='正在准备组件或修复入口依赖',can_start=False,can_stop=False)
            if not group.get('enabled'):
                if group.get('status')=='preparing':
                    return reply(state='preparing',label='正在准备存档入口',can_start=False,can_stop=False)
                return None
            states=[process_state(item) for item in group.get('processes',{}).values()]
            if any(value is None for value in states):
                return reply(state='unknown',label='入口进程状态待核实',can_start=False,can_stop=False)
            active=any(states)
            if not active and not self._all_stopped(group):
                return reply(state='unknown',label='检测到未登记的入口实例进程，请在主机检查',can_start=False,can_stop=False)
            proxy=self._proxy_alive(group)
            plan=group.get('shutdown',{})
            if not active and self._busy_port(self._entry(key)['port']):
                return reply(state='blocked',label='同端口的其他服务器或入口正在运行',can_start=False,can_stop=False)
            if group.get('status')=='failed':
                failure=self._public_failure(group)
                return reply(state='failed',label=failure['message'] if failure else '入口启动未完成，请查看入口日志。',
                    can_start=not active and not self.error,can_stop=active and plan.get('status')!='stopping')
            if active:
                running=proxy is True and self._busy_port(self._entry(key)['port'])
                return reply(state='running' if running else 'starting',
                        label='存档入口运行中' if running else '入口大厅正在启动',
                        can_start=False,can_stop=running and plan.get('status')!='stopping')
            return reply(state='stopped',label='未启动',can_start=not self.error,can_stop=False)

    def _record_process(self,key,instance,process,*,kind):
        try:created=psutil.Process(process.pid).create_time()
        except psutil.Error:
            try:process.poll()
            finally:raise GatewayError('新进程无法核实，未发布可用状态')
        record={'pid':process.pid,'created':created,'cwd':instance['cwd'],'java':instance['java'],
                'at':self.clock(),'kind':kind}
        self.groups[key].setdefault('processes',{})[instance['id']]=record
        self.children[(key,instance['id'])]=process;self._save()

    def _memory_available(self,instance):
        required=int(instance.get('memory_mb',6144))*1024**2
        memory=psutil.virtual_memory()
        active=0
        for key,group in self.groups.items():
            try:manifest=self._manifest(key)
            except (ValueError,OSError):continue
            for identifier,record in group.get('processes',{}).items():
                if identifier!='proxy' and process_state(record) is not False:
                    active+=int(manifest['instances'].get(identifier,{}).get('memory_mb',6144))*1024**2
            for identifier in group.get('backend_pending',{}):
                if process_state(group.get('processes',{}).get(identifier)) is False:
                    active+=int(manifest['instances'].get(identifier,{}).get('memory_mb',6144))*1024**2
        return memory.available>=required+1024**3 and active+required+2*1024**3<=memory.total*.85

    def _spawn_backend(self,key,identifier,manifest):
        group=self.groups[key];instance=manifest['instances'].get(identifier)
        if instance is None:raise GatewayError('指定存档实例尚未准备')
        if identifier in group.get('backend_pending',{}):return
        previous=group.get('processes',{}).get(identifier)
        if process_state(previous) is not False:return
        if not self._memory_available(instance):raise GatewayBackendBlocked('insufficient_memory')
        if self._busy_port(instance['port']) or self._busy_port(instance['rcon_port']):
            raise GatewayBackendBlocked('backend_port_busy')
        import gateway_instances
        if identifier=='lobby':self._sync_lobby_whitelist(key,manifest,reload_live=False)
        self._remember_log_offset(key,identifier,gateway_instances.instance_log_path(manifest,identifier))
        if manifest.get('source_managed'):
            self._start_isolated_backend(key,identifier,manifest)
            self._clear_backend_start_block(key,identifier)
            return
        process=gateway_instances.launch_instance(manifest,identifier)
        self._record_process(key,dict(instance,id=identifier),process,kind='backend')
        if identifier!='lobby' and hasattr(self,'track_backend_startup'):self.track_backend_startup(key,identifier)
        self._clear_backend_start_block(key,identifier)

    def _clear_backend_start_block(self,key,identifier):
        group=self.groups[key]
        previous=group.get('backend_start_blocks',{}).pop(identifier,None)
        if previous is None:return
        current=group.get('failure')
        if isinstance(current,dict) and current.get('id')==previous.get('failure',{}).get('id'):
            group.pop('failure',None)
        self._save()

    def _backend_start_blocked(self,key,identifier,code):
        group=self.groups[key];message=BACKEND_START_MESSAGES[code]
        blocks=group.setdefault('backend_start_blocks',{})
        previous=blocks.get(identifier)
        if (not previous or previous.get('code')!=code
                or previous.get('failure',{}).get('launch_id')!=group.get('launch_id')
                or not self._public_failure({'failure':previous.get('failure')})):
            failure={'id':uuid.uuid4().hex,'kind':'backend','message':'存档 #'+identifier+'：'+message,
                     'occurred_at':self.clock(),'launch_id':group.get('launch_id')}
            blocks[identifier]={'code':code,'failure':failure}
            group['failure']=failure
            self._save()
        else:failure=previous['failure']
        # This uses the existing transient event/banner path. It deliberately
        # never marks failed_worlds: freeing memory/ports permits a normal retry.
        return 503,{'ready':False,'code':code,'error':message,
                    'failure':self._public_failure({'failure':failure})}

    def _start_isolated_backend(self,key,identifier,manifest):
        group=self.groups[key];generation=uuid.uuid4().hex
        group.setdefault('backend_pending',{})[identifier]={'generation':generation,'at':self.clock()}
        self._save()
        def supervisor(record):
            with self.lock:
                pending=self.groups.get(key,{}).get('backend_pending',{}).get(identifier)
                if pending and pending['generation']==generation:
                    pending['supervisor']=record;self._save()
        def run():
            from gateway_isolation import launch, GatewayStartupPending
            try:
                process=launch(manifest,identifier,generation=generation,on_supervisor=supervisor)
                with self.action_lock,self.lock:
                    pending=self.groups.get(key,{}).get('backend_pending',{}).get(identifier)
                    if not pending or pending['generation']!=generation:return
                    self._record_process(key,dict(manifest['instances'][identifier],id=identifier),process,kind='backend')
                    self._complete_backend_pending(key,identifier)
                    if identifier!='lobby' and hasattr(self,'track_backend_startup'):self.track_backend_startup(key,identifier)
            except GatewayStartupPending:
                LOG.info('Isolated gateway startup still pending id=%s world=%s',key,identifier)
            except Exception:
                # Recovery must establish that no supervisor can launch late
                # before clearing this durable reservation.
                LOG.exception('Isolated gateway startup incomplete id=%s world=%s',key,identifier)
                with self.lock:
                    pending=group.get('backend_pending',{}).get(identifier)
                    if pending and pending['generation']==generation:
                        pending['error']=True;self._save()
        thread=threading.Thread(target=run,daemon=True)
        self.backend_threads[(key,identifier)]=thread;thread.start()

    def _recover_isolated_backends(self,key):
        group=self.groups[key]
        for identifier in list(group.get('backend_pending',{})):
            thread=self.backend_threads.get((key,identifier))
            if thread and thread.is_alive():continue
            from gateway_isolation import recover
            result=recover(self._manifest(key),identifier)
            if isinstance(result,dict):continue
            if result is None:
                self._complete_backend_pending(key,identifier)
                if hasattr(self,'backend_failure'):self.backend_failure(key,identifier,'隔离存档实例未能启动，请联系管理员。')
            else:
                manifest=self._manifest(key)
                self._record_process(key,dict(manifest['instances'][identifier],id=identifier),result,kind='backend')
                self._complete_backend_pending(key,identifier)
                if identifier!='lobby' and hasattr(self,'track_backend_startup'):self.track_backend_startup(key,identifier)

    def _complete_backend_pending(self,key,identifier):
        pending=self.groups[key].setdefault('backend_pending',{})
        old=pending.pop(identifier)
        try:self._save()
        except Exception:
            pending[identifier]=old
            raise

    def _sync(self,key):
        import gateway_instances
        if self.groups[key].get('sync_pending'):self._recover_sync(key)
        manifest=self._manifest(key)
        store=WorldStore(manifest['catalog_entry']);store.recover()
        wanted={world['id'] for world in store.snapshot()['worlds']}
        existing=set(manifest['instances'])-{'lobby'}
        missing=sorted(wanted-existing,key=int)
        ports=None
        if missing:
            reserved={value for entry in self.manager.servers.values() for value in (entry['port'],entry['port']+20)}
            for group in self.groups.values():
                for port in group.get('allocated_ports',[]):reserved.update((port,port+20))
            assigned={}
            for identifier in missing:
                for port in range(32000,65516):
                    if port not in reserved and port+20 not in reserved and not self._busy_port(port) and not self._busy_port(port+20):break
                else:raise GatewayError('没有可用的新存档内部端口')
                assigned[identifier]=port;reserved.update((port,port+20))
                self.groups[key].setdefault('allocated_ports',[]).append(port)
            ports={'worlds':assigned,'reserved':sorted(reserved-set(assigned.values())-{v+20 for v in assigned.values()})}
        self.groups[key]['sync_pending']=True;self._save()
        def before_commit(updated):
            self.groups[key]['sync_expected_sha256']=digest(self.runtime_root/key/'gateway-group.json')
            self._save()
        manifest=gateway_instances.sync_group(manifest,guard=lambda:self._all_stopped(self.groups[key]),ports=ports,before_commit=before_commit)
        self.groups[key]['manifest_sha256']=digest(self.runtime_root/key/'gateway-group.json')
        self._refresh_proxy_servers(key,manifest)
        self.groups[key]['sync_pending']=False
        self.groups[key].pop('sync_expected_sha256',None)
        self.groups[key].pop('sync_proxy_sha256',None)
        self._save()
        return manifest

    def _recover_sync(self,key):
        """Recover only a journaled, fully stopped owned copy after a crash."""
        import gateway_instances
        group=self.groups[key]
        if not group.get('sync_pending'):return
        if not self._all_stopped(group):raise GatewayError('请先完全停止入口，再恢复实例同步')
        gateway_instances.recover_group_sync(self.runtime_root/key,guard=lambda:self._all_stopped(group))
        from gateway_runtime_integrity import JOURNAL, recover_runtime_integrity
        if (self.runtime_root/key/JOURNAL).exists():
            recover_runtime_integrity(self.runtime_root/key,group['manifest_sha256'],guard=lambda:self._all_stopped(group))
        checksum=digest(self.runtime_root/key/'gateway-group.json')
        if checksum not in {group.get('manifest_sha256'),group.get('sync_expected_sha256')}:
            raise GatewayError('入口同步恢复与手动修改冲突，全部文件已保留')
        manifest=gateway_instances.load_manifest(self.runtime_root/key,verify_files=False)
        if checksum!=group['manifest_sha256']:
            self._commit_dependency_manifest(key,manifest)
        manifest=self._upgrade_runtime_log_integrity(key,manifest)
        gateway_instances.validate_prepared_group(manifest,verify_files=True)
        checksum=digest(self.runtime_root/key/'gateway-group.json')
        self._verified_proxy_config(key,(group.get('sync_proxy_sha256'),))
        self._refresh_proxy_servers(key,manifest)
        group.update(manifest_sha256=checksum,sync_pending=False)
        group.pop('sync_expected_sha256',None);group.pop('sync_proxy_sha256',None)
        self._save()

    def _refresh_proxy_servers(self,key,manifest):
        info=self.groups[key]['proxy'];path=Path(info['cwd'])/'velocity.toml'
        self._verified_proxy_config(key)
        raw=read(path)
        if hashlib.sha256(raw).hexdigest()!=info['config_sha256']:raise GatewayError('入口配置已被其他程序修改')
        new=self._proxy_config_bytes(key,manifest)
        if self.groups[key].get('sync_pending'):
            self.groups[key]['sync_proxy_sha256']=hashlib.sha256(new).hexdigest();self._save()
        replace(path,new,raw);info['config_sha256']=hashlib.sha256(new).hexdigest()

    def _verified_proxy_config(self,key,additional_hashes=()):
        from gateway_proxy_config import recognized_velocity_rewrite
        info=self.groups[key]['proxy'];raw=read(Path(info['cwd'])/'velocity.toml')
        if not any(recognized_velocity_rewrite(raw,value) for value in (info.get('config_sha256'),*additional_hashes)):
            raise GatewayError('入口配置与已登记的安全配置不一致，请联系管理员')
        checksum=hashlib.sha256(raw).hexdigest()
        if checksum!=info.get('config_sha256'):
            old=info.get('config_sha256');info['config_sha256']=checksum
            try:self._save()
            except Exception:
                info['config_sha256']=old
                raise
        return checksum

    def launch(self,key,*,_repair_retry=False):
        with self.action_lock,self.manager.lock,self.lock:
            self._entry(key);group=self.groups.get(key,{})
            if not group.get('enabled'):return 409,{'error':'存档入口尚未启用'}
            if group.get('status') in BUSY:return 409,{'error':'入口正在准备或修复依赖，请等待任务完成'}
            if not self._all_stopped(group):return 409,{'error':'入口或存档实例已启动，请勿重复点击'}
            if any(other_key!=key and self.manager.servers.get(other_key,{}).get('port')==self._entry(key)['port']
                   and not self._all_stopped(other) for other_key,other in self.groups.items()):
                return 409,{'error':'同端口的其他整合包正在启动或运行，请先完全关闭它'}
            if self._busy_port(self._entry(key)['port']):return 409,{'error':'公开入口端口已被占用，未修改原服'}
            if group.get('shutdown',{}).get('status') in {'scheduled','stopping'}:
                return 409,{'error':'当前有待完成的入口关服计划'}
            group.pop('shutdown',None)
            group.update(launch_id=uuid.uuid4().hex,launch_started_at=self.clock(),launch_monitoring=True,startup_logs={})
            if not _repair_retry:
                group.pop('failure',None);group['repair_history']=[]
                for name in ('failed_worlds','backend_startups','backend_repair','backend_repair_history'):group.pop(name,None)
            try:
                group['prejoin_selection']=self._prejoin_available()
                self._upgrade_legacy_dependencies(key)
                manifest=self._sync(key)
                if group['prejoin_selection']:self._spawn_proxy(key)
                else:self._spawn_backend(key,'lobby',manifest)
            except Exception as error:
                detail=self._preparation_error(key,'start',error).removeprefix('准备失败：')
                title='存档入口启动失败' if group.get('prejoin_selection') else '大厅启动失败'
                message=title+'：'+detail if re.search('[\u4e00-\u9fff]',detail) else title+'，请查看入口日志并检查组件、内存和端口。'
                self._launch_failure(key,'proxy' if group.get('prejoin_selection') else 'lobby',message)
                raise
            group.update(launch_requested=not group['prejoin_selection'],used=True,
                         status='running' if group['prejoin_selection'] else 'enabled',
                         reason='入口已启动，连接时选择存档后直接进入世界。' if group['prejoin_selection'] else '正在启动独立大厅；就绪后开放入口。')
            self._save()
            return 202,{'message':'正在启动存档选择入口，请稍候。' if group['prejoin_selection'] else '正在启动存档入口大厅，请稍候。','launch_id':group['launch_id']}

    def _spawn_proxy(self,key):
        group=self.groups[key];info=group['proxy'];root=plain(Path(info['cwd']),exists=True,directory=True)
        if self._proxy_alive(group) is not False:return
        if self._busy_port(self._entry(key)['port']):raise GatewayError('公开入口端口已被占用')
        artifact=self.base/'gateway-selector.jar';metadata=self.base/'gateway-selector.json'
        if artifact.exists() and metadata.exists():
            from gateway_selector_upgrade import upgrade_selector
            upgrade_selector(info,artifact,json.loads(read(metadata)),guard=lambda:self._proxy_alive(group) is False,
                commit=lambda updated:self._save())
        for relative,expected in info['hashes'].items():
            if digest(root/relative)!=expected:raise GatewayError('入口组件文件已改变，拒绝启动')
        self._verified_proxy_config(key)
        if digest(root/'velocity.toml')!=info['config_sha256'] or digest(root/'plugins/world-selector/config.json')!=info['selector_sha256']:
            raise GatewayError('入口配置已改变，拒绝启动')
        if digest(root/'forwarding.secret')!=info['secret_sha256']:raise GatewayError('入口转发验证文件已改变')
        config=read(root/'velocity.toml').decode('utf-8')
        if config.count('online-mode = true')!=1 or '\nonline-mode = false' in config:
            raise GatewayError('入口必须保留正版验证')
        env=os.environ.copy()
        for name in ('JAVA_TOOL_OPTIONS','_JAVA_OPTIONS','JDK_JAVA_OPTIONS','CLASSPATH'):env.pop(name,None)
        log=root/'gateway-console.log'
        self._remember_log_offset(key,'proxy',log)
        with plain(log).open('ab') as output:
            process=subprocess.Popen([info['java'],'-Xms128M','-Xmx512M','-Dfile.encoding=UTF-8',
                       '-Dterminal.jline=false','-Dterminal.ansi=false','-jar','proxy.jar'],cwd=str(root),env=env,
                       stdin=subprocess.PIPE,stdout=output,stderr=subprocess.STDOUT,
                       creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        self._record_process(key,dict(info,id='proxy'),process,kind='proxy')
        group.update(launch_requested=False,status='running',reason='入口已启动；等待真实正版客户端登录与选档验证。')
        self._save()

    def _rcon_target(self,key,identifier):
        with self.lock:
            group=self.groups[key];record=group.get('processes',{}).get(identifier)
            if process_state(record) is not True:return None
            instance=self._manifest(key)['instances'].get(identifier)
            if not instance:return None
            try:
                connections=psutil.net_connections(kind='tcp')
                for port in (instance['port'],instance['rcon_port']):
                    listeners=[item for item in connections if item.status==psutil.CONN_LISTEN and item.laddr.port==port]
                    if not listeners or {item.pid for item in listeners}!={record['pid']}:
                        return None
                    if any(item.laddr.ip not in {'127.0.0.1','::1'} for item in listeners):return None
            except (psutil.Error,OSError):return None
            target={'host':'127.0.0.1','port':instance['rcon_port'],'password':instance['rcon_password']}
            target['guard']=lambda:self._rcon_identity(key,identifier,record)
            return target

    def _rcon_identity(self,key,identifier,expected):
        with self.lock:
            current=self.groups.get(key,{}).get('processes',{}).get(identifier)
            if current!=expected or process_state(current) is not True:return False
            try:
                profile=self._manifest(key)['instances'][identifier]
                listeners=psutil.net_connections(kind='tcp')
                for port in (profile['port'],profile['rcon_port']):
                    matches=[row for row in listeners if row.status==psutil.CONN_LISTEN and row.laddr.port==port]
                    if not matches or {row.pid for row in matches}!={current['pid']}:return False
                    if any(row.laddr.ip not in {'127.0.0.1','::1'} for row in matches):return False
                return True
            except (psutil.Error,OSError,ValueError,KeyError):return False

    def _backend_online(self,key,identifier):
        target=self._rcon_target(key,identifier)
        if target is None:raise GatewayError('无法确认入口实例已就绪')
        count=parse_player_count('\n'.join(send_rcon(target,['list']) or []))
        if count is None:raise GatewayError('无法确认实例在线玩家人数')
        return count

    def _online_total(self,key):
        group=self.groups[key];total=0
        if group.get('backend_pending'):raise GatewayError('隔离存档实例仍在启动，暂不能确认全部玩家人数')
        proxy_state=self._proxy_alive(group)
        if proxy_state is None:raise GatewayError('入口代理进程身份待确认，未发送关服命令')
        for identifier,record in group.get('processes',{}).items():
            if identifier=='proxy':continue
            alive=process_state(record)
            if alive is None:raise GatewayError('实例进程状态待确认')
            if alive:total+=self._backend_online(key,identifier)
        if proxy_state is True:
            heartbeat=self.hearts.get(key)
            if not heartbeat or self.clock()-heartbeat['at']>15:raise GatewayError('入口心跳暂不可用，未发送关服命令')
            total=max(total,len(heartbeat['players']))
        return total

    def shutdown_snapshot(self,key):
        with self.lock:
            plan=self.groups.get(key,{}).get('shutdown')
            return None if plan is None else {k:v for k,v in plan.items() if k in {'status','deadline','message','code'}}

    def request_shutdown(self,key):
        with self.action_lock,self.manager.lock,self.lock:
            group=self.groups.get(key)
            if not group or not group.get('enabled'):return 409,{'error':'入口未启用'}
            if group.get('backend_pending'):return 409,{'code':'backend_preparing','error':'存档实例仍在启动，请等待启动完成后关服。'}
            if group.get('shutdown',{}).get('status') in {'scheduled','stopping'}:
                return 202,self.shutdown_snapshot(key)
            try:
                if self._all_stopped(group):return 409,{'error':'入口尚未启动'}
                if self._online_total(key)>0:return 409,{'code':'players_online','title':SAFETY_TITLE,'error':SAFETY_MESSAGE}
                group['shutdown']={'status':'scheduled','deadline':self.clock()+60,'message':'已安排1分钟后保存并关闭入口及存档实例','notified':[]}
                self._save();return 202,self.shutdown_snapshot(key)
            except (GatewayError,OSError,ValueError):
                return 503,{'error':'无法确认全部实例玩家人数，请稍后重试'}

    def cancel_shutdown(self,key):
        with self.action_lock,self.lock:
            group=self.groups.get(key,{})
            if group.get('shutdown',{}).get('status')!='scheduled':return 409,{'error':'当前没有可取消的入口关服计划'}
            group['shutdown'].update(status='cancelled',message='已取消入口关服计划')
            self._save();return 200,self.shutdown_snapshot(key)

    def _tick_group(self,key):
        with self.action_lock,self.lock:
            group=self.groups.get(key,{})
            if not group.get('enabled'):return
            if group.get('backend_pending'):self._recover_isolated_backends(key)
            if group.get('launch_requested'):
                state=process_state(group.get('processes',{}).get('lobby'))
                if state is False:
                    diagnosis=self._launch_failure(key,'lobby','大厅启动未完成，请查看入口日志。')
                    self._start_dependency_repair(key,diagnosis)
                elif state is True:
                    try:self._backend_online(key,'lobby')
                    except (ValueError,OSError):
                        if self.clock()-group.get('launch_started_at',self.clock())>=START_TIMEOUT:
                            self._launch_failure(key,'lobby','大厅启动超时，仍未就绪，请查看入口日志；不会强制结束进程。')
                    else:
                        try:self._spawn_proxy(key)
                        except Exception:
                            self._launch_failure(key,'proxy','入口代理启动失败，请查看入口日志并检查端口和组件。')
                            LOG.exception('Gateway proxy startup failed id=%s',key)
            elif group.get('launch_monitoring') and group.get('shutdown',{}).get('status') not in {'stopping','completed'}:
                watched=(('proxy','proxy','入口代理'),) if group.get('prejoin_selection') else (('lobby','lobby','大厅'),('proxy','proxy','入口代理'))
                for identifier,kind,title in watched:
                    if process_state(group.get('processes',{}).get(identifier)) is False:
                        self._launch_failure(key,kind,title+'进程意外退出，请查看入口日志。')
                        break
            self.tick_backends(key)
            plan=group.get('shutdown',{})
            if plan.get('status')=='scheduled':
                remaining=plan['deadline']-self.clock()
                if remaining<=0:
                    if group.get('backend_pending'):
                        plan.update(status='cancelled',code='backend_preparing',message='存档实例仍在启动，已取消关服计划，请稍后重试。');self._save();return
                    if self._online_total(key)>0:
                        plan.update(status='cancelled',code='players_online',message=SAFETY_MESSAGE);self._save();return
                    plan.update(status='stopping',message='正在保存并关闭全部存档实例',sent_at=self.clock());self._save()
                    for identifier,record in group.get('processes',{}).items():
                        if identifier=='proxy' or process_state(record) is False:continue
                        target=self._rcon_target(key,identifier)
                        if target is None:raise GatewayError('实例关服身份暂不可验证')
                        # Admission is already closed; recheck each backend at
                        # its stop boundary so earlier observations cannot stop
                        # a world that a player has just entered.
                        import gateway_instances
                        try:
                            profile=self._manifest(key)['instances'][identifier]
                            gateway_instances.graceful_stop(profile,target['guard'],transport=lambda _,commands:send_rcon(target,commands))
                        except PlayersOnlineError:
                            plan.update(status='cancelled',code='players_online',message=SAFETY_MESSAGE)
                            self._save();return
                else:
                    mark='ten' if remaining<=10 else 'one'
                    if mark not in plan['notified']:
                        for identifier in group.get('processes',{}):
                            if identifier=='proxy':continue
                            target=self._rcon_target(key,identifier)
                            if target:send_rcon(target,[WARN_TEN if mark=='ten' else WARN_ONE])
                        plan['notified'].append(mark);self._save()
            elif plan.get('status')=='stopping':
                if self._all_stopped(group):
                    plan.update(status='completed',message='入口及存档实例已保存并关闭');self._save()
                elif self.clock()-plan.get('sent_at',self.clock())>180:
                    plan.update(status='failed',message='部分实例仍未退出，请在主机检查；不会强制结束进程');self._save()

    def run(self,stop_event):
        while not stop_event.wait(2):
            if not self.error and self.clock()-self._last_inventory>30:
                self._last_inventory=self.clock()
                for key in list(self.manager.servers):
                    if key not in self.groups:
                        try:self.action(key,'check')
                        except Exception:LOG.exception('Automatic gateway version check failed id=%s',key)
            for key in list(self.groups):
                try:self._tick_group(key)
                except Exception:
                    LOG.exception('Gateway lifecycle check failed id=%s',key)
                    with self.lock:
                        group=self.groups.get(key,{})
                        plan=group.get('shutdown',{})
                        if plan.get('status') in {'scheduled','stopping'}:
                            plan.update(status='failed',message='入口关服暂未完成，请在主机检查；不会强制结束进程')
                        try:self._save()
                        except Exception:LOG.exception('Gateway lifecycle state could not be saved')
            if self.manager.config.get('gateway_default_enabled',False):
                for key in list(self.manager.servers):
                    try:self._apply_default_entry(key)
                    except Exception:LOG.exception('Default gateway preparation incomplete id=%s',key)

    def _apply_default_entry(self,key):
        with self.action_lock,self.manager.lock,self.lock:
            group=self.groups.get(key)
            if not group or group.get('entry_requested') is False or group.get('enabled') or self.error:return
            if self.clock()-group.get('default_entry_checked_at',-1000)<30:return
            group['default_entry_checked_at']=self.clock()
            group['entry_requested']=True
            if group.get('status')=='unprepared' and group.get('plan',{}).get('status')=='candidate':
                if self._source_stopped(key) and self._all_stopped(group):self.action(key,'prepare')
            elif group.get('status')=='prepared' and self._all_stopped(group):
                code,value=self.action(key,'enable')
                if code!=200 and isinstance(value.get('error'),str):
                    group['reason']='自动启用入口未完成：'+value['error']+'。请联系管理员。'
                    self._save()

    def _allowed_uuid(self,key,identifier,identity):
        manifest=self._manifest(key)
        if identifier=='lobby':
            profiles=[item for name,item in manifest['instances'].items() if name!='lobby']
        else:
            profile=manifest['instances'].get(identifier)
            if profile is None:return False
            profiles=[profile]
        for profile in profiles:
            raw=read(Path(profile['cwd'])/'whitelist.json',2*1024**2)
            try:whitelist=json.loads(raw) if raw else []
            except (ValueError,UnicodeError):continue
            if isinstance(whitelist,list) and any(isinstance(item,dict) and isinstance(item.get('uuid'),str) and item['uuid'].lower()==identity for item in whitelist):
                return True
        return False

    def _sync_lobby_whitelist(self,key,manifest,*,reload_live=True):
        allowed={}
        for identifier,profile in manifest['instances'].items():
            if identifier=='lobby':continue
            raw=read(Path(profile['cwd'])/'whitelist.json',2*1024**2)
            data=json.loads(raw) if raw else []
            if not isinstance(data,list):raise GatewayError('存档白名单格式无效')
            for item in data:
                if not isinstance(item,dict) or not NAME.fullmatch(str(item.get('name',''))):continue
                try:identity=str(uuid.UUID(item['uuid']))
                except (ValueError,TypeError,KeyError):continue
                allowed[identity]={'uuid':identity,'name':item['name']}
        if len(allowed)>10000:raise GatewayError('入口白名单超过安全上限')
        path=Path(manifest['instances']['lobby']['cwd'])/'whitelist.json'
        value=encode(list(allowed.values()));current=read(path)
        if current!=value:replace(path,value,current)
        checksum=hashlib.sha256(value).hexdigest();group=self.groups[key]
        if reload_live and group.get('lobby_whitelist_sha256')!=checksum and process_state(group.get('processes',{}).get('lobby')) is True:
            target=self._rcon_target(key,'lobby')
            if not target:raise GatewayError('大厅白名单暂不可同步，请稍后重试')
            send_rcon(target,['whitelist reload'])
        group['lobby_whitelist_sha256']=checksum

    def _validate_player(self,payload,fields):
        if not isinstance(payload,dict) or set(payload)!=set(fields):raise GatewayError('入口控制请求格式不正确')
        if not isinstance(payload.get('name'),str) or not NAME.fullmatch(payload['name']):raise GatewayError('玩家名称无效')
        try:
            identity=str(uuid.UUID(payload['uuid']))
            if identity!=payload['uuid'].lower():raise ValueError()
        except (ValueError,TypeError,AttributeError,KeyError):raise GatewayError('玩家身份无效')
        return identity

    def control(self,key,action,payload,headers,body,address,path):
        with self.action_lock,self.manager.lock,self.lock:
            group=self.groups.get(key)
            if not group or not group.get('enabled') or not self.verifier.verify(group.get('control_secret'),path,headers,body,address):
                return 403,{'error':'入口控制请求校验失败'}
            if action=='heartbeat':
                if not isinstance(payload,dict) or set(payload)!={'players'} or not isinstance(payload['players'],list) or len(payload['players'])>256:
                    return 400,{'error':'入口心跳格式不正确'}
                seen=set();players=[]
                for item in payload['players']:
                    identity=self._validate_player(item,{'uuid','name','server_name'})
                    if identity in seen or not re.fullmatch(r'lobby|pending-selection|world-[1-9][0-9]{0,6}',str(item['server_name'])):
                        return 400,{'error':'入口玩家状态无效'}
                    seen.add(identity);players.append({'uuid':identity,'name':item['name'],'server_name':item['server_name']})
                self.hearts[key]={'at':self.clock(),'players':players}
                plan=group.get('shutdown',{})
                backends_stopped=all(process_state(value) is False for name,value in group.get('processes',{}).items() if name!='proxy')
                stop=bool(plan.get('status')=='stopping' and backends_stopped and not group.get('backend_pending') and not players)
                return 200,{'ok':True,'stop_proxy':stop}
            expected={'uuid','name'}|({'world_id'} if action=='ensure' else {'server_name'} if action=='authorize' else set())
            identity=self._validate_player(payload,expected)
            if group.get('shutdown',{}).get('status')=='stopping':return 403,{'allowed':False,'ready':False,'code':'gateway_stopping','error':'入口正在关服，请稍后重连或联系管理员。'}
            manifest=self._manifest(key)
            if action=='catalog':
                if not self._allowed_uuid(key,'lobby',identity):return 403,{'allowed':False,'code':'not_whitelisted','error':'该账号尚未加入存档白名单，请联系管理员。'}
                self._sync_lobby_whitelist(key,manifest)
                catalog=WorldStore(manifest['catalog_entry']).snapshot()
                worlds=[]
                for world in catalog['worlds']:
                    identifier=world['id']
                    if identifier not in manifest['instances'] or not self._allowed_uuid(key,identifier,identity):continue
                    live=process_state(group.get('processes',{}).get(identifier))
                    worlds.append({'id':identifier,'number':world['number'],'name':world['name'],'available':True,
                                   'server_name':'world-'+identifier,'state':'running' if live is True else 'stopped'})
                return 200,{'allowed':True,'lobby_server':'lobby','default_world_id':catalog['current_id'],'worlds':worlds}
            if action=='authorize':
                name=payload['server_name'];identifier='lobby' if name=='lobby' else name[6:] if re.fullmatch('world-[1-9][0-9]{0,6}',str(name)) else None
                if identifier=='lobby' and group.get('prejoin_selection'):return 403,{'allowed':False}
                if identifier is None or identifier not in manifest['instances']:
                    return 404,{'allowed':False,'code':'world_not_found','error':'该存档实例不存在，请联系管理员。'}
                allowed=bool(identifier and identifier in manifest['instances'] and self._allowed_uuid(key,identifier,identity))
                if not allowed:return 403,{'allowed':False,'code':'not_whitelisted','error':'该账号不在此存档白名单中，请联系管理员。'}
                return 200,{'allowed':True}
            if action=='ensure':
                identifier=payload['world_id']
                if not isinstance(identifier,str) or not WORLD.fullmatch(identifier) or identifier not in manifest['instances']:
                    return 404,{'ready':False,'code':'world_not_found','error':'该存档实例不存在，请联系管理员。'}
                if not self._allowed_uuid(key,identifier,identity):return 403,{'ready':False,'code':'not_whitelisted','error':'该账号不在此存档白名单中，请联系管理员。'}
                if group.get('status') in BUSY:return 202,{'ready':False,'state':'repairing'}
                decision=self.can_ensure_backend(key,identifier)
                if decision is not None:return decision
                try:self._spawn_backend(key,identifier,manifest)
                except GatewayBackendBlocked as blocked:
                    return self._backend_start_blocked(key,identifier,blocked.code)
                except (ValueError,OSError):
                    LOG.exception('Gateway backend start failed id=%s world=%s',key,identifier)
                    return self._backend_start_blocked(key,identifier,'backend_start_failed')
                try:self._backend_online(key,identifier)
                except (ValueError,OSError):return 202,{'ready':False,'state':'starting','retry_after':2}
                self._clear_backend_start_block(key,identifier)
                return 200,{'ready':True,'server_name':'world-'+identifier}
            return 400,{'error':'入口控制操作无效'}

    def read_logs(self,key):
        with self.lock:
            group=self.groups.get(key,{})
            root=Path(group.get('proxy',{}).get('cwd',self.runtime_root/key/'proxy'))
            paths=[('入口代理',root/'gateway-console.log')]
            manifest=self._manifest(key);secrets_to_hide=[group.get('control_secret'),group.get('forwarding_secret')]
            for identifier,instance in manifest['instances'].items():
                from gateway_instances import instance_log_path
                paths.append(('大厅' if identifier=='lobby' else '存档 #'+identifier,instance_log_path(manifest,identifier)))
                secrets_to_hide.append(instance.get('rcon_password'))
            from log_encoding import decode_log_bytes
            from panel import format_log_dates
            sections=[];updated=None;truncated=False
            for label,path in paths:
                plain(path)
                if not path.exists():continue
                plain(path,exists=True,directory=False)
                with path.open('rb') as stream:
                    info=os.fstat(stream.fileno());stream.seek(max(0,info.st_size-12000));raw=stream.read(12000)
                text=decode_log_bytes(raw,start_truncated=info.st_size>12000)
                for secret in secrets_to_hide:
                    if secret:text=text.replace(secret,'[redacted]')
                sections.append('['+label+']\n'+format_log_dates(text))
                updated=max(updated or 0,info.st_mtime);truncated=truncated or info.st_size>12000
            joined='\n\n'.join(sections)
            if len(joined)>65536:joined=joined[-65536:];truncated=True
            return 200,{'id':key,'name':self._entry(key)['name']+' · 存档入口','text':joined,
                        'updated_at':updated,'exists':bool(sections),'truncated':truncated}
