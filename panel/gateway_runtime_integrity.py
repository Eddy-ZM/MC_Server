"""Recoverable removal of mutable log hashes; no runtime files are rewritten."""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import re

JOURNAL='.gateway-runtime-integrity-upgrade.json'
BACKUPS='.gateway-runtime-integrity-backups'


class RuntimeIntegrityError(ValueError):
    pass


def is_runtime_log(relative):
    if not isinstance(relative,str) or not 1<=len(relative)<=512 or any(ord(char)<32 or ord(char)==127 for char in relative):return False
    value=relative.replace('\\','/')
    if value.startswith('/') or ':' in value or any(part in {'','.','..'} for part in value.split('/')):return False
    name=value.rsplit('/',1)[-1].casefold()
    return name.endswith('.log') or name=='ruins_log.txt'


def _stopped(guard):
    if not callable(guard) or not guard():raise RuntimeIntegrityError('请先完全停止入口和全部存档实例，再修正运行日志校验')


def _description(manifest):
    from gateway_instances import _relative
    result=copy.deepcopy(manifest)
    protected={_relative(name).as_posix().casefold() for name in manifest.get('backend_config_paths',[])}
    for instance in result['instances'].values():
        checks=instance.get('launch_integrity')
        if not isinstance(checks,dict) or not checks:raise RuntimeIntegrityError('入口运行校验记录无效，未修改配置')
        owned=set(protected)
        for arg in [*manifest.get('launch_plan',{}).get('args',[]),*instance['args']]:
            if isinstance(arg,str) and arg.startswith('@'):owned.add(_relative(arg[1:]).as_posix().casefold())
        for name in list(checks):
            relative=_relative(name).as_posix()
            if is_runtime_log(relative) and relative.casefold() not in owned:del checks[name]
        if not checks:raise RuntimeIntegrityError('入口缺少保留的受保护运行文件，未修改配置')
    return result


def _verify_nonlog(manifest):
    from gateway_instances import _digest, _relative, _verify_base, validate_prepared_group
    validate_prepared_group(manifest,verify_files=False)
    expected=_description(manifest)
    for instance in expected['instances'].values():
        for name,checksum in instance['launch_integrity'].items():
            if not isinstance(checksum,str) or not re.fullmatch('[a-f0-9]{64}',checksum) or _digest(Path(instance['cwd'])/_relative(name))!=checksum:
                raise RuntimeIntegrityError('入口受保护运行文件已改变，未放宽校验')
    _verify_base(manifest)


def _record(root):
    from gateway_instances import _bytes, _json
    path=root/JOURNAL
    if not path.exists():return None
    raw=_bytes(path)
    try:
        record=json.loads(raw)
        if set(record)!={'schema','kind','group_id','old_sha256','new_sha256'} or record['schema']!=1 or record['kind']!='runtime-integrity-upgrade':raise ValueError()
        if any(not isinstance(record[key],str) or not re.fullmatch('[a-f0-9]{64}',record[key]) for key in ('old_sha256','new_sha256')):raise ValueError()
        old_raw=_bytes(root/BACKUPS/(record['old_sha256']+'.json'));new_raw=_bytes(root/BACKUPS/(record['new_sha256']+'.json'))
        if hashlib.sha256(old_raw).hexdigest()!=record['old_sha256'] or hashlib.sha256(new_raw).hexdigest()!=record['new_sha256']:raise ValueError()
        old,new=json.loads(old_raw),json.loads(new_raw)
        if old.get('group_root')!=str(root) or old.get('group_id')!=record['group_id'] or not re.fullmatch('[a-z0-9-]{1,40}',str(record['group_id'])):raise ValueError()
        if old_raw!=_json(old) or new_raw!=_json(_description(old)) or old_raw==new_raw:raise ValueError()
        return raw,record,old_raw,new_raw,old,new
    except (OSError,ValueError,KeyError,TypeError,UnicodeError) as error:
        raise RuntimeIntegrityError('运行日志校验修正记录无法验证，全部文件已保留') from error


def recover_runtime_integrity(group_root,expected_sha,*,guard):
    from gateway_instances import _bytes, _plain, _replace, validate_prepared_group
    root=_plain(Path(group_root),exists=True,directory=True);loaded=_record(root)
    if loaded is None:return None
    _stopped(guard)
    raw,record,old_raw,new_raw,old,new=loaded;path=root/'gateway-group.json';current=_bytes(path)
    if expected_sha==record['new_sha256']:
        if current!=new_raw:raise RuntimeIntegrityError('已登记的运行校验配置被修改，全部文件已保留')
        validate_prepared_group(new,verify_files=True);_verify_nonlog(new);result=new;wanted=new_raw
    elif expected_sha==record['old_sha256']:
        if current not in (old_raw,new_raw):raise RuntimeIntegrityError('运行校验恢复遇到手动配置改动，全部文件已保留')
        _verify_nonlog(old if current==old_raw else new)
        _stopped(guard)
        if current!=old_raw:_replace(path,old_raw,current)
        _verify_nonlog(old);result=old;wanted=old_raw
    else:raise RuntimeIntegrityError('运行校验恢复与入口登记不一致，全部文件已保留')
    _stopped(guard)
    if _bytes(path)!=wanted:raise RuntimeIntegrityError('运行校验配置在恢复期间改变，全部文件已保留')
    _replace(root/JOURNAL,None,raw)
    return result


def upgrade_runtime_integrity(manifest,*,guard,commit):
    """Commit must persist the new manager SHA, restoring old state on error.

    Ordinary exceptions roll back metadata. A process crash leaves the journal
    to be recovered using the manager's durably recorded old/new manifest SHA.
    """
    from gateway_instances import _bytes, _json, _plain, _replace, validate_prepared_group
    _stopped(guard)
    if not callable(commit):raise RuntimeIntegrityError('运行校验修正缺少可靠的登记步骤')
    validate_prepared_group(manifest,verify_files=False)
    root=_plain(Path(manifest['group_root']),exists=True,directory=True)
    if (root/JOURNAL).exists():raise RuntimeIntegrityError('运行校验修正尚待恢复，未覆盖记录')
    updated=_description(manifest);old_raw,new_raw=_json(manifest),_json(updated)
    _verify_nonlog(manifest)
    if old_raw==new_raw:
        validate_prepared_group(manifest,verify_files=True)
        return manifest
    old_sha,new_sha=hashlib.sha256(old_raw).hexdigest(),hashlib.sha256(new_raw).hexdigest()
    backups=_plain(root/BACKUPS);backups.mkdir(exist_ok=True)
    for checksum,value in ((old_sha,old_raw),(new_sha,new_raw)):
        path=backups/(checksum+'.json');before=_bytes(path) if path.exists() else None
        if before is None:_replace(path,value,None)
        elif before!=value:raise RuntimeIntegrityError('运行校验备份存在冲突，未修改入口配置')
    journal=_json({'schema':1,'kind':'runtime-integrity-upgrade','group_id':manifest['group_id'],'old_sha256':old_sha,'new_sha256':new_sha})
    _stopped(guard);_replace(root/JOURNAL,journal,None)
    try:
        _stopped(guard);_replace(root/'gateway-group.json',new_raw,old_raw)
        validate_prepared_group(updated,verify_files=True);_verify_nonlog(updated)
        _stopped(guard);commit(updated)
    except Exception:
        recover_runtime_integrity(root,old_sha,guard=guard)
        raise
    # A cleanup failure must never undo the manager's now-durable registration.
    _replace(root/JOURNAL,None,journal)
    return updated
