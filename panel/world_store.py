"""Bounded local world inventory and reversible server.properties selection.

Callers must confirm the game has stopped before create/switch/delete/recover.
Rename changes only the website label. Existing world data is never discarded.
"""
import base64
import codecs
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import threading
import uuid
from datetime import datetime, timezone

from pack_analysis import ExtractionLimits, PackError, _archive_path, safe_extract
from player_identity import LOGIN
from log_encoding import decode_log_bytes

MAX_BYTES = 8 * 1024**2
MAX_WORLDS = 256
MAX_SCAN = 20000
MAX_PLAYERS = 256
MAX_TEMPLATE_ENTRIES = 100000
MAX_TEMPLATE_BYTES = 8 * 1024**3
MAX_BACKUP_ENTRIES = 500000
MAX_BACKUP_BYTES = 4 * 1024**4
WORLD_BACKUP_ROOT = Path(r'D:\MinecraftServer_Backup\worlds')
META_NAME = '.panel-worlds.json'
JOURNAL_NAME = '.panel-world-pending.json'
_LOCKS = {}
_LOCK = threading.Lock()
_PLAYER = re.compile(r'[A-Za-z0-9_]{1,16}')


class WorldError(ValueError):
    pass


def _plain(path, *, existing=False, directory=None):
    path = Path(path)
    if not path.is_absolute():
        raise WorldError('存档路径必须是主机内的绝对路径')
    for item in (*reversed(path.parents), path):
        try:
            info = item.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info,'st_file_attributes',0) & 0x400:
            raise WorldError('存档路径不能包含链接或重解析点')
        if item != path and not stat.S_ISDIR(info.st_mode):
            raise WorldError('存档路径父级不是普通目录')
    if path.resolve(strict=existing) != path:
        raise WorldError('存档路径不能包含重定向或越界目录')
    if existing:
        info=path.stat()
        if directory is True and not stat.S_ISDIR(info.st_mode):
            raise WorldError('存档位置不是目录')
        if directory is False and not stat.S_ISREG(info.st_mode):
            raise WorldError('存档文件不是普通文件')
    return path


def _read(path, *, limit=MAX_BYTES):
    path=_plain(path)
    if not path.exists():return None
    _plain(path,existing=True,directory=False)
    if path.stat().st_size>limit:raise WorldError('存档管理文件超过大小上限')
    with path.open('rb') as stream:raw=stream.read(limit+1)
    if len(raw)>limit:raise WorldError('存档管理文件超过大小上限')
    return raw


def _write(path, value, expected):
    path=_plain(path)
    if _read(path)!=expected:raise WorldError('存档设置已被其他程序修改，请刷新后重试')
    if value is None:
        if expected is not None:path.unlink()
        return
    temporary=path.with_name(path.name+'.'+secrets.token_hex(8)+'.tmp')
    try:
        with temporary.open('xb') as stream:
            stream.write(value);stream.flush();os.fsync(stream.fileno())
        if _read(path)!=expected:raise WorldError('存档设置已被其他程序修改，请刷新后重试')
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _json(value):
    raw=(json.dumps(value,ensure_ascii=False,indent=2)+'\n').encode('utf-8')
    if len(raw)>MAX_BYTES:raise WorldError('存档目录记录过大')
    return raw


def _decode(raw):
    candidates = (['utf-8-sig'] if raw.startswith(codecs.BOM_UTF8) else
                  ['utf-16-le'] if raw.startswith(codecs.BOM_UTF16_LE) else
                  ['utf-16-be'] if raw.startswith(codecs.BOM_UTF16_BE) else
                  ['utf-8','gb18030','latin-1'])
    for encoding in candidates:
        try:
            text=raw.decode(encoding)
            if text.encode(encoding)==raw:return text,encoding
        except UnicodeError:pass
    raise WorldError('无法无损读取服务器属性编码')


def _unescape(text):
    out=[];index=0
    while index<len(text):
        char=text[index];index+=1
        if char!='\\':out.append(char);continue
        if index==len(text):raise WorldError('服务器世界名称的属性转义无效')
        char=text[index];index+=1
        if char=='u':
            digits=text[index:index+4]
            if not re.fullmatch('[0-9a-fA-F]{4}',digits):raise WorldError('服务器世界名称的属性转义无效')
            out.append(chr(int(digits,16)));index+=4
        else:out.append({'t':'\t','n':'\n','r':'\r','f':'\f'}.get(char,char))
    try:return ''.join(out).encode('utf-16','surrogatepass').decode('utf-16')
    except UnicodeError as error:raise WorldError('服务器世界名称包含无效字符') from error


def _logical(text):
    lines=text.splitlines(keepends=True);offset=0;start=0;value='';continued=False
    for line in lines:
        start=start if continued else offset
        body=line.rstrip('\r\n')
        if continued:body=body.lstrip(' \t\f')
        if not continued and body.lstrip(' \t\f\ufeff').startswith(('#','!')):
            offset+=len(line)
            yield start,offset,body
            value=''
            continue
        slashes=len(body)-len(body.rstrip('\\'))
        continued=bool(slashes%2)
        value += body[:-1] if continued else body
        offset+=len(line)
        if not continued:
            yield start,offset,value
            value=''
    if continued:raise WorldError('服务器属性包含未完成的续行')


def _property(value):
    value=value.lstrip(' \t\f\ufeff')
    if not value or value.startswith(('#','!')):return None,None
    escaped=False;end=len(value)
    for index,char in enumerate(value):
        if not escaped and char in '=:\t \f':end=index;break
        escaped=not escaped if char=='\\' else False
    tail=value[end:];tail=tail.lstrip(' \t\f')
    if tail.startswith(('=',':')):tail=tail[1:].lstrip(' \t\f')
    return _unescape(value[:end]),tail


def _folder(value):
    if not isinstance(value,str) or len(value)>240 or '\\' in value:
        raise WorldError('服务器世界目录名称无效')
    try:relative=_archive_path(value)
    except (ValueError,TypeError) as error:raise WorldError('服务器世界目录不能越界或使用特殊路径') from error
    if any(part.startswith('.') for part in relative.parts):raise WorldError('服务器世界目录不能使用隐藏管理目录')
    return relative.as_posix()


def _properties(raw, folder=None):
    if raw is None:raise WorldError('服务器缺少 server.properties，不能管理存档')
    text,encoding=_decode(raw);current='world';spans=[]
    marker='\ufeff' if text.startswith('\ufeff') else ''
    if marker:text=text[1:]
    for start,end,value in _logical(text):
        key,item=_property(value)
        if key=='level-name':current=_unescape(item);spans.append((start,end))
    current=_folder(current)
    if folder is None:return current
    folder=_folder(folder)
    escaped=''.join('\\ ' if char==' ' else char if 32<=ord(char)<127 and char not in '\\' else
                    ''.join('\\u'+format(unit,'04x') for unit in
                            [int.from_bytes(char.encode('utf-16-be')[i:i+2],'big') for i in range(0,len(char.encode('utf-16-be')),2)])
                    for char in folder)
    newline='\r\n' if '\r\n' in text else '\n'
    replacement='level-name='+escaped+newline
    if spans:
        for start,end in reversed(spans):text=text[:start]+replacement+text[end:]
    else:
        if text and not text.endswith(('\r','\n')):text+=newline
        text+=replacement
    return (marker+text).encode(encoding)


def _uid(value):
    try:
        parsed=uuid.UUID(value)
        return str(parsed) if parsed.int else None
    except (ValueError,TypeError,AttributeError):return None


def _name(value, default):
    if not isinstance(value,str) or len(value)>80 or any(ord(c)<32 or ord(c)==127 for c in value):
        raise WorldError('存档名称须为80字以内，不能包含控制字符')
    return value.strip() or default


class WorldStore:
    def __init__(self, entry):
        self.entry=dict(entry)
        self.root=_plain(Path(entry['cwd']),existing=True,directory=True)
        self.properties=self.root/'server.properties'
        self.meta=self.root/META_NAME
        self.journal=self.root/JOURNAL_NAME
        with _LOCK:self.lock=_LOCKS.setdefault(str(self.root).casefold(),threading.RLock())

    def has_pending(self):
        return self.journal.exists()

    def pending_recovery(self):
        return self.has_pending()

    def _path(self, folder):
        path=self.root/_folder(folder)
        _plain(path)
        if not path.is_relative_to(self.root) or path==self.root:raise WorldError('世界目录越界')
        if path.exists():_plain(path,existing=True,directory=True)
        return path

    def _load(self):
        if self.has_pending():raise WorldError('存档操作尚待恢复，请完全关服后重试')
        raw=_read(self.meta)
        if raw is None:return {'schema':1,'next_number':1,'worlds':[]},raw
        try:data=json.loads(raw.decode('utf-8'))
        except (ValueError,UnicodeError) as error:raise WorldError('存档编号记录损坏，未覆盖原文件') from error
        if (not isinstance(data,dict) or data.get('schema')!=1 or type(data.get('next_number')) is not int or
                not 1<=data['next_number']<=1000000 or not isinstance(data.get('worlds'),list) or len(data['worlds'])>MAX_WORLDS):
            raise WorldError('存档编号记录无效')
        numbers=set();folders=set()
        for item in data['worlds']:
            if not isinstance(item,dict) or set(item)!={'number','name','folder'} or type(item['number']) is not int or not 1<=item['number']<data['next_number']:
                raise WorldError('存档编号记录无效')
            self._path(item['folder']);_name(item['name'],'')
            if item['number'] in numbers or item['folder'].casefold() in folders:raise WorldError('存档编号或目录重复')
            numbers.add(item['number']);folders.add(item['folder'].casefold())
        return data,raw

    def _discover(self,data,current):
        known={item['folder'].casefold() for item in data['worlds']}
        def add(folder,name):
            self._path(folder)
            if folder.casefold() in known:return
            if len(data['worlds'])>=MAX_WORLDS:raise WorldError('此服务器存档数量已达到上限')
            data['worlds'].append({'number':data['next_number'],'name':name[:64], 'folder':folder})
            data['next_number']+=1;known.add(folder.casefold())
        add(current,'默认世界' if current=='world' else _name(current[:64],'当前世界'))
        children=[]
        for index,path in enumerate(self.root.iterdir()):
            if index>=MAX_SCAN:raise WorldError('服务器目录条目过多，无法安全检查存档')
            if path.name.startswith('.') or path.name in {'map-template','world-template','world-templates'}:continue
            if path.is_dir() and (path/'level.dat').exists():children.append(path)
        for path in sorted(children,key=lambda item:item.name.casefold()):
            self._path(path.name);_plain(path/'level.dat',existing=True,directory=False)
            add(path.name,_name(path.name[:64],'存档'))

    def _templates(self):
        result=[]
        for name in ('map-template','world-template'):
            path=self.root/name
            if path.exists():
                _plain(path,existing=True,directory=True)
                if (path/'level.dat').exists():
                    _plain(path/'level.dat',existing=True,directory=False)
                    result.append((name,path,'directory'))
        folder=self.root/'world-templates'
        if folder.exists():
            _plain(folder,existing=True,directory=True)
            paths=[]
            for index,path in enumerate(folder.iterdir()):
                if index>=256:raise WorldError('世界模板数量超过上限')
                if path.suffix.lower()=='.zip':_plain(path,existing=True,directory=False);paths.append(path)
            paths.sort(key=lambda path:(path.name.casefold()!='oneluckyblock.zip',path.name.casefold()))
            result.extend((path.stem,path,'zip') for path in paths)
        return [{'id':'template-'+hashlib.sha256(str(path.relative_to(self.root)).encode('utf-8')).hexdigest()[:16],
                 'name':name,'path':path,'kind':kind} for name,path,kind in result]

    def _participants(self,path,budget):
        found={};truncated=False
        for relative,suffix in (('playerdata','.dat'),('stats','.json'),('players','.dat'),('players/data','.dat'),('players/stats','.json')):
            folder=path/relative
            if not folder.exists():continue
            try:_plain(folder,existing=True,directory=True)
            except WorldError:truncated=True;continue
            try:
                for index,file in enumerate(folder.iterdir()):
                    if budget[0]<=0:truncated=True;break
                    budget[0]-=1
                    if file.suffix.lower()!=suffix:continue
                    try:_plain(file,existing=True,directory=False)
                    except WorldError:truncated=True;continue
                    identity=_uid(file.stem)
                    if identity:found[identity]={'name':None,'uuid':identity}
                    elif relative=='players' and _PLAYER.fullmatch(file.stem):
                        found['legacy:'+file.stem.casefold()]={'name':file.stem,'uuid':None}
            except OSError:truncated=True
            if budget[0]<=0:truncated=True;break
        count=len(found)
        selected=dict(sorted(found.items())[:MAX_PLAYERS])
        return selected,truncated,count

    def _identities(self,wanted):
        result={}
        for name in ('usercache.json','usernamecache.json'):
            try:
                raw=_read(self.root/name,limit=2*1024**2)
                data=json.loads(raw.decode('utf-8-sig')) if raw else []
                items=data if isinstance(data,list) else [{'uuid':key,'name':value} for key,value in data.items()] if isinstance(data,dict) else []
                for item in items[:MAX_SCAN]:
                    if isinstance(item,dict) and (identity:=_uid(item.get('uuid'))) in wanted and _PLAYER.fullmatch(str(item.get('name',''))):
                        result[identity]=item['name']
            except (ValueError,OSError,UnicodeError):pass
        if wanted<=result.keys():return result
        folder=self.root/'logs'
        try:
            _plain(folder,existing=True,directory=True)
            paths=[]
            for index,path in enumerate(folder.iterdir()):
                if index>=4096:break
                if path.name.endswith(('.log','.log.gz')):
                    _plain(path,existing=True,directory=False);paths.append(path)
            paths.sort(key=lambda path:path.stat().st_mtime,reverse=True)
        except (OSError,WorldError):return result
        consumed=0
        for path in paths[:32]:
            if wanted<=result.keys() or consumed>=8*1024**2:break
            try:
                opener=gzip.open if path.name.endswith('.gz') else open
                with opener(path,'rb') as stream:
                    raw=stream.read(min(1024**2,8*1024**2-consumed)+1)
                consumed+=len(raw)
                for line in decode_log_bytes(raw).splitlines():
                    match=LOGIN.fullmatch(line)
                    if match and (identity:=_uid(match[2])) in wanted:result.setdefault(identity,match[1])
            except (OSError,EOFError,ValueError):continue
        return result

    def _public(self,data,current):
        worlds=[];wanted=set();budget=[MAX_SCAN]
        for record in sorted(data['worlds'],key=lambda item:item['number']):
            path=self._path(record['folder'])
            players,truncated,count=self._participants(path,budget) if path.exists() else ({},False,0)
            wanted.update(value['uuid'] for value in players.values() if value['uuid'])
            level=path/'level.dat'
            generated=level.exists()
            if generated:_plain(level,existing=True,directory=False)
            worlds.append({'id':str(record['number']),'number':record['number'],'name':record['name'],
                'current':record['folder'].casefold()==current.casefold(),'generated':generated,
                'available':path.is_dir(),
                'can_switch':path.is_dir() or record['folder'].casefold()==current.casefold(),
                'participants':list(players.values()),'participant_count':count,
                'participant_count_exact':not truncated,
                'players_truncated':truncated or count>MAX_PLAYERS})
        names=self._identities(wanted)
        for world in worlds:
            for player in world['participants']:
                if player['uuid']:
                    player['name']=names.get(player['uuid']) or '未知玩家（'+player['uuid'][:8]+'）'
            world['participants'].sort(key=lambda item:(item['name'].casefold(),item['uuid'] or ''))
            world['participants']=world['participants'][:MAX_PLAYERS]
        templates=self._templates()
        return {'current_id':next(item['id'] for item in worlds if item['current']), 'worlds':worlds,
                'templates':[{key:item[key] for key in ('id','name')} for item in templates],
                'default_template_id':templates[0]['id'] if templates else None}

    def snapshot(self):
        with self.lock:
            data,old=self._load()
            current=_properties(_read(self.properties))
            self._path(current);self._discover(data,current)
            new=_json(data)
            if new!=old:_write(self.meta,new,old)
            return self._public(data,current)

    def _copy_template(self,template,target):
        if template['kind']=='zip':
            _plain(template['path'],existing=True,directory=False)
            safe_extract(template['path'],target,ExtractionLimits(max_entries=MAX_TEMPLATE_ENTRIES,max_total_bytes=MAX_TEMPLATE_BYTES))
        else:
            source=_plain(template['path'],existing=True,directory=True)
            entries=[];total=0;entry_count=0
            for folder,dirs,files in os.walk(source,followlinks=False):
                _plain(folder,existing=True,directory=True)
                entry_count+=len(dirs)+len(files)
                if entry_count>MAX_TEMPLATE_ENTRIES:raise WorldError('世界模板条目超过复制上限')
                for name in dirs:
                    _plain(Path(folder)/name,existing=True,directory=True)
                    directory=target/(Path(folder)/name).relative_to(source)
                    directory.mkdir(parents=True,exist_ok=True)
                for name in files:
                    file=_plain(Path(folder)/name,existing=True,directory=False)
                    size=file.stat().st_size;total+=size;entries.append(file)
                    if len(entries)>MAX_TEMPLATE_ENTRIES or total>MAX_TEMPLATE_BYTES or size>2*1024**3:
                        raise WorldError('世界模板超过复制上限')
            if shutil.disk_usage(self.root).free<total+16*1024**2:raise WorldError('磁盘空间不足，未新建存档')
            target.mkdir(exist_ok=True)
            for file in entries:
                destination=target/file.relative_to(source);destination.parent.mkdir(parents=True,exist_ok=True)
                _plain(file,existing=True,directory=False);shutil.copy2(file,destination)
        _plain(target/'level.dat',existing=True,directory=False)
        # Only this newly-created owned copy is cleaned. Never touch the template.
        for name in ('playerdata','players','stats','advancements','session.lock'):
            item=target/name
            if not item.exists():continue
            _plain(item,existing=True)
            if item.resolve().parent!=target.resolve():raise WorldError('模板玩家数据路径无效')
            if item.is_dir():
                for folder,dirs,files in os.walk(item,followlinks=False):
                    _plain(folder,existing=True,directory=True)
                    for child in dirs+files:_plain(Path(folder)/child,existing=True)
                shutil.rmtree(item)
            else:item.unlink()

    def _rollback(self,record):
        for name,field in ((self.properties,'properties'),(self.meta,'metadata')):
            old=None if record[field]['old'] is None else base64.b64decode(record[field]['old'],validate=True)
            new=base64.b64decode(record[field]['new'],validate=True)
            current=_read(name)
            if current not in (old,new):raise WorldError('存档恢复与主机手动修改冲突，请联系管理员')
        for name,field in ((self.properties,'properties'),(self.meta,'metadata')):
            old=None if record[field]['old'] is None else base64.b64decode(record[field]['old'],validate=True)
            current=_read(name)
            if current!=old:_write(name,old,current)
        folder=record.get('created_folder')
        if folder:
            if not re.fullmatch(r'panel-world-[0-9]{4,7}-[a-f0-9]{12}',folder):raise WorldError('存档恢复目录无效')
            source=self._path(folder)
            if source.exists():
                marker=_read(source/'.panel-world-origin')
                if marker==record['operation_id'].encode('ascii'):
                    target=_plain(self.root/('.panel-world-recovery-'+record['operation_id']))
                    if target.exists():raise WorldError('存档恢复目标已存在，未覆盖现有数据')
                    source.rename(target)
            staging=_plain(self.root/('.panel-world-staging-'+record['operation_id']))
            if staging.exists():
                _plain(staging,existing=True,directory=True)
                target=_plain(self.root/('.panel-world-recovery-staging-'+record['operation_id']))
                if target.exists():raise WorldError('存档临时恢复目标已存在，未覆盖现有数据')
                staging.rename(target)

    def recover(self):
        with self.lock:
            raw=_read(self.journal)
            if raw is None:return False
            try:record=json.loads(raw.decode('utf-8'))
            except (ValueError,UnicodeError) as error:raise WorldError('存档恢复记录损坏，请联系管理员') from error
            if (not isinstance(record,dict) or record.get('schema')!=1 or
                    not re.fullmatch('[a-f0-9]{32}',str(record.get('operation_id',''))) or
                    not all(isinstance(record.get(key),dict) and set(record[key])=={'old','new'} for key in ('properties','metadata'))):
                raise WorldError('存档恢复记录无效')
            if record.get('action') not in (None,'delete'):
                raise WorldError('存档恢复操作类型无效')
            try:
                if record.get('action')=='delete':self._rollback_delete(record)
                else:self._rollback(record)
            except (OSError,ValueError) as error:raise WorldError('存档恢复未完成，原文件和备份已保留，请联系管理员') from error
            _write(self.journal,None,raw)
            return True

    def _selected(self,data,world_id):
        if not isinstance(world_id,str) or not re.fullmatch('[1-9][0-9]{0,6}',world_id):
            raise WorldError('存档编号无效')
        record=next((item for item in data['worlds'] if str(item['number'])==world_id),None)
        if record is None:raise WorldError('指定存档不存在')
        return record

    def rename(self,world_id,name):
        """Change the website label only; safe while the game is running."""
        with self.lock:
            display=_name(name,'')
            if not display:raise WorldError('存档名称不能为空')
            data,old=self._load();current=_properties(_read(self.properties))
            self._discover(data,current)
            selected=self._selected(data,world_id)
            selected['name']=display
            new=_json(data)
            if new!=old:_write(self.meta,new,old)
            return self._public(data,current)

    def _delete_source(self,data,selected,current,peers=()):
        source=self._path(selected['folder'])
        if selected['folder'].casefold()==current.casefold():
            raise WorldError('请先切换到其他存档，再删除当前存档')
        _plain(source,existing=True,directory=True)
        protected=[self.properties,self.meta,self.journal,self._path(current)]
        script=self.entry.get('script')
        if script:protected.append(_plain(Path(script)))
        for item in data['worlds']:
            if item is not selected:protected.append(self._path(item['folder']))
        for name in ('map-template','world-template','world-templates','mods','config','libraries','plugins','logs'):
            protected.append(self.root/name)
        for peer in peers:
            if not isinstance(peer,dict):raise WorldError('服务器登记列表无效')
            if peer.get('id')==self.entry.get('id'):continue
            for name in ('cwd','script'):
                if not isinstance(peer.get(name),str):raise WorldError('其他服务器登记路径无效')
                path=_plain(Path(peer[name]))
                if source.is_relative_to(path) or path.is_relative_to(source):
                    raise WorldError('此存档目录与其他服务器重叠，不能删除')
        for path in protected:
            # Neither a container of another world nor a child of one can be
            # removed as an independent save. This also protects map templates.
            if source.is_relative_to(path) or path.is_relative_to(source):
                raise WorldError('此目录包含其他存档、模板或服务器文件，不能作为独立存档删除')
        return source

    def _world_tree(self,source):
        source=_plain(source,existing=True,directory=True)
        entries=total=0;device=source.stat().st_dev
        for folder,dirs,files in os.walk(source,followlinks=False):
            _plain(folder,existing=True,directory=True)
            for name in dirs+files:
                item=_plain(Path(folder)/name,existing=True)
                info=item.stat()
                if info.st_dev!=device:raise WorldError('存档中包含其他磁盘位置，不能归档')
                if name in {META_NAME,JOURNAL_NAME,'server.properties'}:
                    raise WorldError('存档目录中包含服务器管理文件，不能删除')
                if not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
                    raise WorldError('存档中存在非普通文件，不能归档')
                entries+=1
                if stat.S_ISREG(info.st_mode):total+=info.st_size
                if entries>MAX_BACKUP_ENTRIES or total>MAX_BACKUP_BYTES:
                    raise WorldError('存档内容超过归档检查上限')
        return {'entries':entries,'bytes':total}

    def _world_identity(self,path,expected):
        _plain(path,existing=True,directory=True)
        info=path.stat()
        if (info.st_dev,info.st_ino)!=tuple(expected):
            raise WorldError('存档目录已被其他程序替换，未完成删除')

    def _backup_root(self,path,server_root):
        path=_plain(Path(path));server_root=_plain(Path(server_root),existing=True,directory=True)
        if not self.root.is_relative_to(server_root):
            raise WorldError('存档不属于指定服务器根目录')
        if path.is_relative_to(server_root) or server_root.is_relative_to(path):
            raise WorldError('存档备份必须放在服务器根目录之外')
        return path

    def _delete_backup(self,record):
        if (not isinstance(record.get('folder'),str) or
                not isinstance(record.get('backup_root'),str) or not isinstance(record.get('server_root'),str) or
                not isinstance(record.get('backup_name'),str) or
                not re.fullmatch('[a-z0-9-]{1,40}_world-[1-9][0-9]{0,6}_[0-9]{8}-[0-9]{6}_[a-f0-9]{12}',record['backup_name']) or
                not isinstance(record.get('source_identity'),list) or len(record['source_identity'])!=2 or
                any(type(item) is not int or item<0 for item in record['source_identity'])):
            raise WorldError('存档删除恢复信息无效')
        root=self._backup_root(record['backup_root'],record['server_root'])
        path=_plain(root/record['backup_name'],existing=True,directory=True)
        manifest_raw=_read(path/'backup.json')
        try:manifest=json.loads(manifest_raw.decode('utf-8'))
        except (ValueError,UnicodeError,AttributeError) as error:
            raise WorldError('存档备份恢复信息损坏') from error
        source=self._path(record['folder'])
        if (not isinstance(manifest,dict) or manifest.get('schema')!=1 or manifest.get('kind')!='world' or
                not isinstance(manifest.get('server'),dict) or not isinstance(manifest.get('world'),dict) or
                manifest.get('operation_id')!=record['operation_id'] or manifest.get('source')!=str(source) or
                manifest.get('server',{}).get('id')!=self.entry.get('id') or
                manifest.get('server',{}).get('cwd')!=str(self.root) or
                manifest.get('world',{}).get('folder')!=record['folder'] or
                manifest.get('source_identity')!=record['source_identity'] or
                not record['backup_name'].startswith(self.entry['id']+'_world-'+str(manifest['world'].get('number'))+'_') or
                not record['backup_name'].endswith('_'+record['operation_id'][:12]) or
                manifest.get('status') not in {'prepared','archived','complete','rolled_back'}):
            raise WorldError('存档备份与恢复记录不匹配')
        return path,manifest,manifest_raw

    def _rollback_delete(self,record):
        path,manifest,manifest_raw=self._delete_backup(record)
        source=self._path(record['folder']);saved=_plain(path/'world')
        expected=tuple(record['source_identity'])
        for target,field in ((self.properties,'properties'),(self.meta,'metadata')):
            old=None if record[field]['old'] is None else base64.b64decode(record[field]['old'],validate=True)
            new=base64.b64decode(record[field]['new'],validate=True)
            if _read(target) not in (old,new):
                raise WorldError('存档恢复与主机手动修改冲突，请联系管理员')
        if source.exists() and saved.exists():raise WorldError('原存档位置已被占用，备份已保留')
        candidate=saved if saved.exists() else source
        _plain(candidate,existing=True,directory=True)
        info=candidate.stat()
        if (info.st_dev,info.st_ino)!=expected:
            raise WorldError('存档目录已发生变化，未覆盖现有文件')
        self._world_tree(candidate)
        if saved.exists():saved.rename(source)
        for target,field in ((self.properties,'properties'),(self.meta,'metadata')):
            old=None if record[field]['old'] is None else base64.b64decode(record[field]['old'],validate=True)
            current=_read(target)
            if current!=old:_write(target,old,current)
        manifest['status']='rolled_back'
        _write(path/'backup.json',_json(manifest),manifest_raw)

    def delete(self,world_id,*,backup_root=WORLD_BACKUP_ROOT,guard=None,actor_id=None,server_root=None,peers=()):
        """Archive an independent stopped world, then withdraw its fixed ID."""
        with self.lock:
            data,old_meta=self._load();old_properties=_read(self.properties)
            current=_properties(old_properties);self._discover(data,current)
            selected=self._selected(data,world_id)
            source=self._delete_source(data,selected,current,peers)
            info=source.stat();identity=[info.st_dev,info.st_ino]
            if server_root is None:server_root=Path(r'D:\MinecraftServer')
            backup_root=self._backup_root(backup_root,server_root)
            summary=self._world_tree(source)
            if guard is not None and not guard():raise WorldError('服务器已启动，不能删除存档')
            self._world_identity(source,identity)
            backup_root.mkdir(parents=True,exist_ok=True);_plain(backup_root,existing=True,directory=True)
            if source.stat().st_dev!=backup_root.stat().st_dev:
                raise WorldError('存档与备份必须位于同一磁盘卷')
            if shutil.disk_usage(backup_root).free<16*1024**2:
                raise WorldError('备份磁盘空间不足，未删除存档')
            key=self.entry.get('id')
            if not isinstance(key,str) or not re.fullmatch('[a-z0-9-]{1,40}',key):
                raise WorldError('服务器登记编号无效')
            operation=secrets.token_hex(16)
            name=key+'_world-'+str(selected['number'])+'_'+datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')+'_'+operation[:12]
            path=_plain(backup_root/name);path.mkdir();saved=path/'world'
            updated=dict(data,worlds=[item for item in data['worlds'] if item is not selected])
            new_meta=_json(updated)
            manifest={'schema':1,'kind':'world','operation_id':operation,'created_at':datetime.now(timezone.utc).isoformat(),
                      'source':str(source),'server':self.entry,'world':selected,'worlds_metadata':data,
                      'source_identity':identity,
                      'deleted_by':actor_id,'tree':summary,'status':'prepared'}
            manifest_raw=_json(manifest)
            _write(path/'backup.json',manifest_raw,None)
            record={'schema':1,'action':'delete','operation_id':operation,'folder':selected['folder'],
                    'backup_root':str(backup_root),'backup_name':name,'server_root':str(server_root),
                    'source_identity':identity,
                    'properties':{'old':base64.b64encode(old_properties).decode('ascii'),'new':base64.b64encode(old_properties).decode('ascii')},
                    'metadata':{'old':None if old_meta is None else base64.b64encode(old_meta).decode('ascii'),'new':base64.b64encode(new_meta).decode('ascii')}}
            journal=_json(record)
            _write(self.journal,journal,None)
            try:
                self._world_tree(source)
                if guard is not None and not guard():raise WorldError('服务器在备份期间启动，已取消删除')
                self._world_identity(source,identity)
                self._world_tree(source)
                source.rename(saved)
                self._world_identity(saved,identity)
                if guard is not None and not guard():raise WorldError('服务器在备份期间启动，已取消删除')
                self._world_identity(saved,identity)
                manifest['tree']=self._world_tree(saved)
                manifest['status']='archived';new_manifest=_json(manifest)
                _write(path/'backup.json',new_manifest,manifest_raw);manifest_raw=new_manifest
                if _read(self.properties)!=old_properties:raise WorldError('服务器配置已改变，未完成删除')
                _write(self.meta,new_meta,old_meta)
                manifest['status']='complete';new_manifest=_json(manifest)
                _write(path/'backup.json',new_manifest,manifest_raw)
                _write(self.journal,None,journal)
            except Exception as error:
                try:
                    self._rollback_delete(record)
                    _write(self.journal,None,journal)
                except (OSError,ValueError) as recovery:
                    raise WorldError('存档删除未完成，备份和恢复记录已保留，请联系管理员') from recovery
                raise WorldError('存档删除未完成，原存档已保留，请检查磁盘或文件占用') from error
            return {'snapshot':self._public(updated,current),'backup_name':name}

    def _commit(self,data,old_meta,old_properties,folder,*,created=False,template=None,guard=None):
        if guard is not None and not guard():raise WorldError('服务器已启动，不能修改存档')
        operation=secrets.token_hex(16)
        new_meta=_json(data);new_properties=_properties(old_properties,folder)
        record={'schema':1,'operation_id':operation,'created_folder':folder if created else None,
                'properties':{'old':base64.b64encode(old_properties).decode('ascii'),'new':base64.b64encode(new_properties).decode('ascii')},
                'metadata':{'old':None if old_meta is None else base64.b64encode(old_meta).decode('ascii'),'new':base64.b64encode(new_meta).decode('ascii')}}
        journal=_json(record)
        backup=self.root/'.panel-world-backups';_plain(backup)
        backup.mkdir(exist_ok=True);_plain(backup,existing=True,directory=True)
        _write(backup/(operation+'.properties'),old_properties,None)
        _write(self.journal,journal,None)
        try:
            if created:
                staging=_plain(self.root/('.panel-world-staging-'+operation))
                if staging.exists():raise WorldError('新存档临时目录冲突')
                if template:self._copy_template(template,staging)
                else:staging.mkdir()
                _write(staging/'.panel-world-origin',operation.encode('ascii'),None)
                target=self._path(folder)
                if target.exists():raise WorldError('新存档目录已存在，未覆盖')
                staging.rename(target)
            if guard is not None and not guard():raise WorldError('服务器在准备期间启动，已取消存档变更')
            _write(self.properties,new_properties,old_properties)
            _write(self.meta,new_meta,old_meta)
            _write(self.journal,None,journal)
        except Exception as error:
            try:
                self._rollback(record)
                _write(self.journal,None,journal)
            except (OSError,ValueError) as recovery:
                raise WorldError('存档操作未完成，已保留恢复记录，请完全关服后重试') from recovery
            raise WorldError('存档操作未完成，原存档已保留，请检查空间或文件占用后重试') from error
        return self._public(data,folder)

    def switch(self,world_id,*,guard=None):
        with self.lock:
            data,old=self._load();raw=_read(self.properties);current=_properties(raw)
            self._discover(data,current)
            if not isinstance(world_id,str) or not re.fullmatch('[1-9][0-9]{0,6}',world_id):raise WorldError('存档编号无效')
            record=next((item for item in data['worlds'] if str(item['number'])==world_id),None)
            if record is None:raise WorldError('指定存档不存在')
            target=self._path(record['folder'])
            if not target.exists() and record['folder'].casefold()!=current.casefold():raise WorldError('该存档文件已不在主机上，不能切换')
            if record['folder'].casefold()==current.casefold():
                if guard is not None and not guard():raise WorldError('服务器已启动，不能修改存档')
                new=_json(data)
                if new!=old:_write(self.meta,new,old)
                return self._public(data,current)
            return self._commit(data,old,raw,record['folder'],guard=guard)

    def create(self,name='',template_id=None,*,guard=None):
        with self.lock:
            data,old=self._load();raw=_read(self.properties);current=_properties(raw)
            self._discover(data,current)
            if len(data['worlds'])>=MAX_WORLDS:raise WorldError('此服务器存档数量已达到上限')
            templates=self._templates();template=None
            if template_id is not None and (not isinstance(template_id,str) or not re.fullmatch('template-[a-f0-9]{16}',template_id)):
                raise WorldError('世界模板编号无效')
            if templates:
                template=templates[0] if template_id is None else next((item for item in templates if item['id']==template_id),None)
                if template is None:raise WorldError('指定世界模板不存在')
            elif template_id is not None:raise WorldError('此服务器没有指定的世界模板')
            number=data['next_number'];folder='panel-world-'+str(number).zfill(4)+'-'+secrets.token_hex(6)
            data['worlds'].append({'number':number,'name':_name(name,'新存档 '+str(number)),'folder':folder});data['next_number']+=1
            return self._commit(data,old,raw,folder,created=True,template=template,guard=guard)
