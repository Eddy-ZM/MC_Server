"""Narrow, hash-pinned fixes for known upstream dedicated-server defects."""
from pathlib import Path
import re
import shutil

from bundled_mods import matches_file
from pack_analysis import PackError, _archive_path

# Upstream release: https://www.curseforge.com/minecraft/mc-mods/tombstone-revived/files/3012755
# DarkPacks' 4.2.2 / SevTech 3.1.5 changelog identifies this server-startup fix.
TOMBSTONE_OLD_SHA256 = 'e1994aab0608426d4e5dc5d6867a6777e686031e600d73d6fc507f8f4bd17966'
TOMBSTONE_FIXED_SHA256 = '175b89b99b44ade810ef22a8294333d949f3f2e1a456fba9f3ae7f93f5b4e352'
TOMBSTONE_FIXED_SHA1 = '5e534abf6073f1d4386afd45878852925399fb66'
TOMBSTONE_FIXED_NAME = 'tombstone-4.0.1-3.jar'
TOMBSTONE_URL = 'https://mediafilez.forgecdn.net/files/3012/755/'+TOMBSTONE_FIXED_NAME
FIX_MESSAGE = '已将 Tombstone 4.0.0-2 替换为官方 4.0.1-3，修复专用服务端加载 WorldClient 崩溃；客户端下载同步使用修复版。'

# Owner-reviewed rules ship with the program. Uploaded packs cannot add rules,
# executable hooks, arbitrary URLs or unverified version substitutions.
EXTRA_REPAIR_RULES = ()


def compatibility_rules():
    return ({'id':'tombstone-1122-server-startup', 'minecraft':('1.12.2',), 'loaders':('forge',),
             'filename_prefixes':('tombstone',), 'old_sha256':(TOMBSTONE_OLD_SHA256,),
             'target':TOMBSTONE_FIXED_NAME, 'url':TOMBSTONE_URL,
             'hashes':{'sha256':TOMBSTONE_FIXED_SHA256,'sha1':TOMBSTONE_FIXED_SHA1},
             'message':FIX_MESSAGE}, *EXTRA_REPAIR_RULES)


def _validated_rules():
    from pack_prepare import checked_url
    rules = compatibility_rules()
    if len(rules)>100:
        raise PackError('兼容修复规则数量超过上限')
    ids, targets = set(), set()
    for rule in rules:
        if not isinstance(rule,dict) or set(rule)!={'id','minecraft','loaders','filename_prefixes','old_sha256','target','url','hashes','message'}:
            raise PackError('兼容修复规则格式无效')
        identity=rule['id'];target=rule['target'];hashes=rule['hashes']
        if not isinstance(identity,str) or not re.fullmatch(r'[a-z0-9-]{1,80}',identity) or identity in ids:
            raise PackError('兼容修复规则标识无效或重复')
        if not isinstance(target,str):raise PackError('兼容修复目标文件名无效')
        relative=_archive_path(target)
        if len(relative.parts)!=1 or relative.suffix.lower()!='.jar':raise PackError('兼容修复目标文件名无效')
        if target.casefold() in targets:raise PackError('兼容修复规则目标冲突')
        ids.add(identity);targets.add(target.casefold())
        for key in ('minecraft','loaders','filename_prefixes','old_sha256'):
            values=rule[key]
            if not isinstance(values,(list,tuple)) or not 1<=len(values)<=100 or any(not isinstance(value,str) or not value or len(value)>128 for value in values):
                raise PackError('兼容修复匹配条件无效')
        if any(not re.fullmatch(r'[0-9a-fA-F]{64}',value) for value in rule['old_sha256']):
            raise PackError('兼容修复原文件校验和无效')
        if not isinstance(hashes,dict) or set(hashes)!={'sha256','sha1'} or any(
                not isinstance(hashes[kind],str) or not re.fullmatch(r'[a-fA-F0-9]{'+str(length)+'}',hashes[kind])
                for kind,length in (('sha256',64),('sha1',40))):
            raise PackError('兼容修复目标校验和无效')
        if not isinstance(rule['message'],str) or not 1<=len(rule['message'])<=1000:
            raise PackError('兼容修复说明无效')
        checked_url(rule['url'])
    return rules


def compatible_files(analysis, files, cache, notify):
    """Return a new mapping; never mutate uploaded originals or unrelated mods."""
    mapping = dict(files)
    from pack_prepare import fetch
    warnings=[]
    for rule in _validated_rules():
        if analysis.get('minecraft') not in rule['minecraft'] or analysis.get('loader_kind') not in rule['loaders']:
            continue
        affected=[]
        for relative,file in mapping.items():
            path=Path(relative)
            if len(path.parts)<2 or path.parts[0]!='mods' or path.suffix.lower()!='.jar' or not path.name.lower().startswith(tuple(value.lower() for value in rule['filename_prefixes'])):
                continue
            if any(matches_file(file,{'sha256':digest},jar=True) for digest in rule['old_sha256']):affected.append(relative)
        if not affected:continue
        target='mods/'+rule['target']
        if target in mapping and target not in affected and not matches_file(mapping[target],rule['hashes'],jar=True):
            raise PackError('兼容文件与包内其他版本冲突，请先检查模组版本')
        artifact=fetch(rule['url'],Path(cache)/'compatibility'/rule['target'],rule['hashes'])
        if not matches_file(artifact,rule['hashes'],jar=True):
            raise PackError('官方兼容文件校验失败，未应用修复')
        for relative in affected:mapping.pop(relative)
        mapping[target]=artifact
        warnings.append(rule['message'])
    for warning in warnings:notify(warning)
    return mapping,warnings


def apply_server_fixes(analysis, destination, cache, notify):
    destination = Path(destination)
    files = {path.relative_to(destination).as_posix():path for path in (destination/'mods').rglob('*.jar') if path.is_file()}
    updated, warnings = compatible_files(analysis, files, cache, notify)
    if not warnings:
        return []
    # Write the verified replacement before removing only the exact bad artifact.
    for relative, artifact in updated.items():
        target = destination/relative
        if target != artifact:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(artifact, target)
    for relative in files.keys()-updated.keys():
        (destination/relative).unlink()
    return warnings
