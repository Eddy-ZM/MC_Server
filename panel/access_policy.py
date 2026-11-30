"""Bounded local Minecraft access lists; never resolve identities on the network."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import secrets
import uuid

from pack_analysis import PackError

MAX_LIST_BYTES=1024*1024
MAX_PLAYERS=10000
ACCESS_PROPERTIES={'white-list':'true','enforce-whitelist':'true','op-permission-level':'4'}
_PLAYER=re.compile(r'[A-Za-z0-9_]{3,16}')
# Forge's built-in automation profile is written to ops.json by server mods.
# It is not a playable account; accept only its exact upstream name and UUID.
_FORGE_MINECRAFT_UUID='41c82c87-7afb-4024-ba57-13d2c99cae77'
_UUID=re.compile(r'(?:[0-9a-fA-F]{32}|[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12})')


def player_uuid(value):
    if not isinstance(value,str) or not _UUID.fullmatch(value):
        raise PackError('创建者尚未绑定从 Minecraft 日志确认的玩家 UUID，请先联系管理员完成绑定')
    parsed=uuid.UUID(value)
    if parsed.int==0:raise PackError('Minecraft 玩家 UUID 无效')
    return str(parsed)


def validate_creator(creator):
    """Accept only the trusted account record supplied separately by the HTTP layer."""
    if not isinstance(creator,dict):raise PackError('请先登录并绑定 Minecraft 玩家身份后创建服务器')
    identity=creator.get('id')
    username=creator.get('username','')
    name=creator.get('minecraft_name')
    if not isinstance(identity,str) or not 1<=len(identity)<=128 or any(ord(c)<32 or ord(c)==127 for c in identity):
        raise PackError('创建者账号标识无效')
    if not isinstance(username,str) or len(username)>64 or any(ord(c)<32 or ord(c)==127 for c in username):
        raise PackError('创建者账号名称无效')
    if not isinstance(name,str) or not _PLAYER.fullmatch(name):
        raise PackError('创建者尚未绑定有效的 Minecraft 玩家名')
    return {'id':identity,'username':username,'minecraft_name':name,'minecraft_uuid':player_uuid(creator.get('minecraft_uuid'))}


def _plain(path,*,existing=True):
    path=Path(path)
    if not path.is_absolute() or path.resolve(strict=existing)!=path:
        raise PackError('访问名单不可使用链接或重定向路径')
    for item in (path,*path.parents):
        if item.exists():
            stat=item.lstat()
            if item.is_symlink() or getattr(stat,'st_file_attributes',0)&0x400:
                raise PackError('访问名单不可使用链接或重解析点')
    return path


def read_access_list(path,*,operators=False):
    path=_plain(path,existing=False)
    if not path.exists():return []
    if not path.is_file() or path.stat().st_size>MAX_LIST_BYTES:
        raise PackError('Minecraft 访问名单过大或不是普通文件')
    try:
        with path.open('rb') as source:raw=source.read(MAX_LIST_BYTES+1)
        if len(raw)>MAX_LIST_BYTES:raise PackError('Minecraft 访问名单超过大小上限')
        entries=json.loads(raw.decode('utf-8-sig'))
    except (UnicodeError,ValueError) as error:
        raise PackError('Minecraft 访问名单 JSON 无效，未覆盖现有名单') from error
    if not isinstance(entries,list) or len(entries)>MAX_PLAYERS:
        raise PackError('Minecraft 访问名单结构无效或人数超过上限')
    result={}
    for entry in entries:
        if not isinstance(entry,dict) or not isinstance(entry.get('name'),str):
            raise PackError('Minecraft 访问名单玩家条目无效')
        normalized=dict(entry,uuid=player_uuid(entry.get('uuid')))
        forge_profile=operators and entry['name']=='[Minecraft]' and normalized['uuid']==_FORGE_MINECRAFT_UUID
        if not _PLAYER.fullmatch(entry['name']) and not forge_profile:
            raise PackError('Minecraft 访问名单玩家条目无效')
        if operators and (type(entry.get('level')) is not int or not 0<=entry['level']<=4 or type(entry.get('bypassesPlayerLimit')) is not bool):
            raise PackError('Minecraft 管理员条目权限无效')
        previous=result.get(normalized['uuid'])
        if previous is None:result[normalized['uuid']]=normalized
        elif operators:
            previous['level']=max(previous['level'],normalized['level'])
            previous['bypassesPlayerLimit'] |= normalized['bypassesPlayerLimit']
    return list(result.values())


def _encode(entries):
    raw=(json.dumps(entries,ensure_ascii=False,indent=2)+'\n').encode('utf-8')
    if len(raw)>MAX_LIST_BYTES or len(entries)>MAX_PLAYERS:raise PackError('Minecraft 访问名单超过上限')
    return raw


def atomic_access_json(path,entries):
    path=_plain(path,existing=False)
    raw=_encode(entries)
    temporary=path.with_name(path.name+'.'+secrets.token_hex(12)+'.tmp')
    created=False
    try:
        descriptor=os.open(temporary,os.O_WRONLY|os.O_CREAT|os.O_EXCL|getattr(os,'O_NOFOLLOW',0),0o600)
        created=True
        with os.fdopen(descriptor,'wb') as target:
            target.write(raw);target.flush();os.fsync(target.fileno())
        _plain(path,existing=False)
        os.replace(temporary,path)
    finally:
        if created and temporary.exists():temporary.unlink()


def apply_creator_access(cwd,creator):
    """Merge one verified owner into both lists without deleting existing players.

    Call after the isolated test has exited and all uploaded links were rejected.
    Each file is atomically replaced; both lists are validated before either write.
    """
    creator=validate_creator(creator)
    cwd=_plain(Path(cwd))
    whitelist=read_access_list(cwd/'whitelist.json')
    operators=read_access_list(cwd/'ops.json',operators=True)
    uid,name=creator['minecraft_uuid'],creator['minecraft_name']
    for entries,is_operator in ((whitelist,False),(operators,True)):
        entry=next((item for item in entries if item['uuid']==uid),None)
        if entry is None:
            entry={'uuid':uid,'name':name};entries.append(entry)
        entry['name']=name
        if is_operator:entry.update(level=4,bypassesPlayerLimit=True)
        _encode(entries)
    atomic_access_json(cwd/'whitelist.json',whitelist)
    atomic_access_json(cwd/'ops.json',operators)
    return {'minecraft_name':name,'minecraft_uuid':uid,'whitelisted':True,'op_level':4}
