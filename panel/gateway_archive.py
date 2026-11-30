"""Recoverable archival of one stopped gateway and its private state record.

The caller holds lifecycle/configuration locks and supplies the fixed state and
runtime roots. Original Minecraft server projects are never moved by this code.
"""
import base64
import json
from pathlib import Path
import re
import secrets

from gateway_security import GatewayError, plain, read, replace, encode
from server_backups import backup_server, backup_source, recover_backup, _tree_summary

KEY=re.compile(r'[a-z0-9-]{1,40}')
MAX_JOURNAL=64*1024**2
MAX_SCAN=10000


def _unique_pairs(items):
    result={}
    for key,value in items:
        if key in result:raise GatewayError('入口归档记录包含重复字段')
        result[key]=value
    return result


def _json(raw):
    try:
        return json.loads(raw.decode('utf-8-sig'),object_pairs_hook=_unique_pairs,
                          parse_constant=lambda value:(_ for _ in ()).throw(ValueError(value)))
    except (ValueError,UnicodeError,AttributeError) as error:
        raise GatewayError('入口归档状态无法安全读取') from error


def _state_pair(key,old_bytes,new_bytes,runtime_root):
    before,after=_json(old_bytes),_json(new_bytes)
    for value in (before,after):
        if (not isinstance(value,dict) or set(value)!={'schema','groups'} or type(value['schema']) is not int or value['schema']!=1 or
                not isinstance(value['groups'],dict) or len(value['groups'])>256):
            raise GatewayError('入口归档状态格式无效')
        for group_id,group in value['groups'].items():
            if (not isinstance(group_id,str) or not KEY.fullmatch(group_id) or not isinstance(group,dict) or
                    group.get('id')!=group_id or group.get('root')!=str(runtime_root/group_id)):
                raise GatewayError('入口归档状态与运行目录不匹配')
    if key not in before['groups'] or key in after['groups']:
        raise GatewayError('入口归档状态缺少正确的移除目标')
    expected=dict(before,groups={name:group for name,group in before['groups'].items() if name!=key})
    if after!=expected:raise GatewayError('入口归档不能修改其他实例状态')
    return before,after


def _paths(key,runtime_root,backup_root,state_path):
    if not isinstance(key,str) or not KEY.fullmatch(key):raise GatewayError('入口归档身份无效')
    runtime_root=plain(Path(runtime_root),exists=True,directory=True)
    backup_root=plain(Path(backup_root))
    if backup_root.exists():plain(backup_root,exists=True,directory=True)
    state_path=plain(Path(state_path))
    source=plain(runtime_root/key)
    journal=plain(state_path.parent/'gateway-removal.json')
    if (backup_root.is_relative_to(runtime_root) or runtime_root.is_relative_to(backup_root) or
            state_path.is_relative_to(source) or journal.is_relative_to(source) or
            state_path==journal):
        raise GatewayError('入口归档与管理文件路径不能重叠')
    return runtime_root,backup_root,state_path,source,journal


def _identity(path):
    path=plain(path,exists=True,directory=True)
    info=path.stat()
    return [info.st_dev,info.st_ino]


def _clear(path,expected):
    if read(path,MAX_JOURNAL)!=expected:raise GatewayError('入口恢复记录已变化，未移除它')
    path.unlink()


def remove_gateway(key,runtime_root,backup_root,state_path,old_bytes,new_bytes,entry,peers=(),*,guard=None):
    runtime_root,backup_root,state_path,source,journal=_paths(key,runtime_root,backup_root,state_path)
    before,_=_state_pair(key,old_bytes,new_bytes,runtime_root)
    if not isinstance(entry,dict) or entry.get('id')!=key or entry.get('cwd')!=str(source):
        raise GatewayError('入口归档目标与登记身份不一致')
    peers=list(peers)
    try:
        if backup_source(entry,peers,runtime_root)!=source:raise GatewayError('入口归档源不匹配')
    except (OSError,ValueError) as error:raise GatewayError('入口归档源无法安全确认') from error
    if read(state_path)!=old_bytes:raise GatewayError('入口状态已变化，请刷新后重试')
    if journal.exists():raise GatewayError('上次入口归档尚待恢复，请先重启网站检查')
    identity=_identity(source)
    if guard is not None and not guard():raise GatewayError('入口仍在运行，不能归档')
    operation=secrets.token_hex(16)
    record={'schema':1,'kind':'gateway-removal','operation_id':operation,'key':key,
            'runtime_root':str(runtime_root),'backup_root':str(backup_root),'state_path':str(state_path),
            'source':str(source),'source_identity':identity,'entry':entry,'peers':peers,
            'old':base64.b64encode(old_bytes).decode('ascii'),'new':base64.b64encode(new_bytes).decode('ascii')}
    journal_bytes=(json.dumps(record,ensure_ascii=False,indent=2)+'\n').encode('utf-8')
    if len(journal_bytes)>MAX_JOURNAL:raise GatewayError('入口归档恢复信息过大')
    replace(journal,journal_bytes,None)
    try:
        if _identity(source)!=identity:raise GatewayError('入口目录已被其他程序替换')
        if guard is not None and not guard():raise GatewayError('入口在归档期间启动，已取消归档')
        if _identity(source)!=identity:raise GatewayError('入口目录在检查期间被替换')
        archive=backup_server(entry,peers,runtime_root,backup_root,
                              metadata={'kind':'gateway-removal','operation_id':operation,
                                        'gateway_id':key,'group':before['groups'][key]})
        if _identity(archive.server_path)!=identity:raise GatewayError('入口目录在归档期间被替换')
        if guard is not None and not guard():raise GatewayError('入口在归档期间启动，已取消归档')
        if _identity(archive.server_path)!=identity:raise GatewayError('入口备份在检查期间被替换')
        _tree_summary(archive.server_path)
        replace(state_path,new_bytes,old_bytes)
        archive.commit()
        _clear(journal,journal_bytes)
        return {'backup_name':archive.name,'new_state_bytes':new_bytes}
    except Exception as error:
        try:recover_gateway_removal(runtime_root,backup_root,state_path)
        except (OSError,ValueError) as recovery:
            raise GatewayError('入口移除未完成，备份及恢复记录已保留，请联系管理员检查') from recovery
        raise GatewayError('入口移除未完成，原入口副本已恢复，请稍后重试') from error


def recover_gateway_removal(runtime_root,backup_root,state_path):
    """Restore one journal-selected transaction before loading gateway state."""
    state_path=plain(Path(state_path));journal=plain(state_path.parent/'gateway-removal.json')
    raw=read(journal,MAX_JOURNAL)
    if raw is None:return False
    record=_json(raw)
    if (not isinstance(record,dict) or type(record.get('schema')) is not int or record.get('schema')!=1 or record.get('kind')!='gateway-removal' or
            not isinstance(record.get('operation_id'),str) or not re.fullmatch('[a-f0-9]{32}',record['operation_id'])):
        raise GatewayError('入口归档恢复记录无效')
    key=record.get('key')
    runtime_root,backup_root,state_path,source,expected_journal=_paths(key,runtime_root,backup_root,state_path)
    if (record.get('runtime_root')!=str(runtime_root) or record.get('backup_root')!=str(backup_root) or
            record.get('state_path')!=str(state_path) or record.get('source')!=str(source) or journal!=expected_journal):
        raise GatewayError('入口归档恢复路径与本机配置不一致')
    identity=record.get('source_identity')
    if not isinstance(identity,list) or len(identity)!=2 or any(type(value) is not int or value<0 for value in identity):
        raise GatewayError('入口归档目录身份记录无效')
    try:
        old_bytes=base64.b64decode(record['old'],validate=True)
        new_bytes=base64.b64decode(record['new'],validate=True)
    except (ValueError,TypeError,KeyError) as error:raise GatewayError('入口恢复状态无法读取') from error
    _state_pair(key,old_bytes,new_bytes,runtime_root)
    entry=record.get('entry');peers=record.get('peers')
    if (not isinstance(entry,dict) or entry.get('id')!=key or entry.get('cwd')!=str(source) or
            not isinstance(entry.get('script'),str) or not Path(entry['script']).is_relative_to(source) or
            not isinstance(peers,list)):
        raise GatewayError('入口恢复登记无效')
    current=read(state_path)
    if current not in (old_bytes,new_bytes):raise GatewayError('入口恢复与主机手动修改冲突，未覆盖现有状态')
    matches=[]
    if backup_root.exists():
        plain(backup_root,exists=True,directory=True)
        prefix=key+'_'+str(entry.get('port'))+'_'
        for index,candidate in enumerate(backup_root.iterdir()):
            if index>=MAX_SCAN:raise GatewayError('入口备份数量过多，需管理员定位恢复记录')
            if not candidate.name.startswith(prefix):continue
            try:
                plain(candidate,exists=True,directory=True)
                manifest_raw=read(candidate/'backup.json')
                manifest=_json(manifest_raw) if manifest_raw is not None else None
                metadata=manifest.get('metadata') if isinstance(manifest,dict) else None
                if not isinstance(metadata,dict) or metadata.get('operation_id')!=record['operation_id']:continue
            except (OSError,ValueError):continue
            if (metadata.get('kind')!='gateway-removal' or metadata.get('gateway_id')!=key or
                    manifest.get('source')!=str(source) or manifest.get('server',{}).get('id')!=key or
                    manifest.get('server',{}).get('cwd')!=str(source)):
                raise GatewayError('入口备份身份与恢复记录不匹配')
            matches.append(candidate)
    if len(matches)>1:raise GatewayError('存在多个匹配入口备份，未自动覆盖任何目录')
    if source.exists() and _identity(source)!=identity:
        raise GatewayError('入口原位置已由其他目录占用，备份保留但未覆盖')
    if matches:
        archived=plain(matches[0]/'server')
        if archived.exists() and _identity(archived)!=identity:
            raise GatewayError('入口备份目录身份已变化，未恢复外来目录')
        if source.exists() and archived.exists():raise GatewayError('入口原位置和备份均存在，未覆盖')
        recover_backup(matches[0],source,record['operation_id'],allow_committed=True)
        manifest_raw=read(matches[0]/'backup.json');manifest=_json(manifest_raw)
        if manifest.get('status')!='rolled_back':
            manifest['status']='rolled_back';replace(matches[0]/'backup.json',encode(manifest),manifest_raw)
    if not source.exists() or _identity(source)!=identity:
        raise GatewayError('入口恢复源未找到，备份及恢复记录已保留')
    if backup_source(entry,peers,runtime_root)!=source:raise GatewayError('入口恢复目录检查未通过')
    if current!=old_bytes:replace(state_path,old_bytes,current)
    _clear(journal,raw)
    return True
