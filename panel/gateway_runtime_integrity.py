"""Runtime integrity with narrow, authenticated component normalization."""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import re
import tomllib

JOURNAL='.gateway-runtime-integrity-upgrade.json'
BACKUPS='.gateway-runtime-integrity-backups'
PCF_CONFIG='config/proxy-compatible-forge.toml'
_PCF_DEFAULTS={'version':2.0,'debug':{'enabled':False,'disabledMixins':[]},
    'advanced':{'modernForwardingVersion':'NO_OVERRIDE'},
    'crossStitch':{'forceWrapVanillaArguments':False,'forceWrappedArguments':[]}}


class RuntimeIntegrityError(ValueError):
    pass


def _same_typed(left,right):
    if type(left) is not type(right):return False
    if isinstance(left,dict):return left.keys()==right.keys() and all(_same_typed(left[key],right[key]) for key in left)
    if isinstance(left,list):return len(left)==len(right) and all(_same_typed(a,b) for a,b in zip(left,right))
    return left==right


def _pcf_model(raw):
    if not isinstance(raw,bytes) or len(raw)>65536:raise ValueError('Invalid component configuration size')
    value=tomllib.loads(raw.decode('utf-8-sig'))
    if set(value)-{'forwarding','crossStitch','version','debug','advanced'}:raise ValueError('Unknown component configuration section')
    forwarding=value.get('forwarding');cross=value.get('crossStitch')
    if not isinstance(forwarding,dict) or set(forwarding)!={'enabled','mode','secret','approvedProxyHosts'}:raise ValueError('Invalid forwarding configuration')
    if forwarding['enabled'] is not True or forwarding['mode']!='MODERN' or not isinstance(forwarding['secret'],str) or not re.fullmatch('[a-f0-9]{64}',forwarding['secret']) or not _same_typed(forwarding['approvedProxyHosts'],['127.0.0.1']):raise ValueError('Unsafe forwarding configuration')
    if not isinstance(cross,dict) or cross.get('enabled') is not True or set(cross)-{'enabled','forceWrapVanillaArguments','forceWrappedArguments'}:raise ValueError('Invalid CrossStitch configuration')
    # PCF 1.3.1 fills these exact defaults and rewrites comments/whitespace
    # during its first boot. No additional value or unknown key is equivalent.
    for section,defaults in _PCF_DEFAULTS.items():
        if section=='crossStitch':
            for key,default in defaults.items():
                if key in cross and not _same_typed(cross[key],default):raise ValueError('Changed CrossStitch default')
        elif section in value and not _same_typed(value[section],defaults):raise ValueError('Changed component default')
    return forwarding


def runtime_file_matches(manifest,instance,relative,checksum):
    """Keep exact hashes except fixed PCF's authenticated TOML normalization.

    The original expected hash stays in the canonical private manifest. The
    baseline and actual pinned bridge JAR are rechecked, never rebaselined.
    """
    from gateway_instances import _bytes,_digest,_relative
    if not isinstance(checksum,str) or not re.fullmatch('[a-f0-9]{64}',checksum):return False
    path=Path(instance['cwd'])/_relative(relative)
    if _digest(path)==checksum:return True
    if relative!=PCF_CONFIG:return False
    try:
        if manifest.get('forwarding')!='modern' or relative not in manifest.get('backend_config_paths',[]):return False
        for argument in [*manifest.get('launch_plan',{}).get('args',[]),*instance['args']]:
            if isinstance(argument,str) and argument.startswith('@') and _relative(argument[1:]).as_posix().casefold()==relative:return False
        if manifest.get('base_integrity',{}).get(relative)!=checksum:return False
        root=Path(manifest['group_root']);baseline=root/'base-runtime'/relative
        if _digest(baseline)!=checksum:return False
        from gateway_components import PCF
        if PCF.get('filename')!='proxy-compatible-forge-1.3.1.jar':return False
        jar='mods/'+PCF['filename'];pinned=PCF['sha256']
        if instance.get('launch_integrity',{}).get(jar)!=pinned or manifest['base_integrity'].get(jar)!=pinned or _digest(Path(instance['cwd'])/jar)!=pinned:return False
        expected=_pcf_model(_bytes(baseline));actual=_pcf_model(_bytes(path))
        return _same_typed(expected,actual)
    except (OSError,ValueError,KeyError,TypeError,UnicodeError):return False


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
            if not runtime_file_matches(manifest,instance,name,checksum):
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
