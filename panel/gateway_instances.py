"""Prepare independent, loopback-only backend copies for a verified proxy.

Nothing here executes a source pack script, modifies an original world, or
falls back from the imported-server sandbox to an unrestricted Java process.
The returned manifest is private: it contains backend RCON credentials.
"""
from __future__ import annotations

import hashlib
import base64
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import stat
import subprocess
import zipfile

from pack_analysis import _archive_path
from world_store import WorldStore, _decode, _logical, _property, _unescape
from gateway_progress import ProgressReporter, CopyProgress

GROUP_ROOT = Path(r'D:\MinecraftServer\.panel-gateways')
MAX_ENTRIES = 500000
MAX_BYTES = 1024**4
MAX_FILE_BYTES = 32 * 1024**3
MAX_METADATA = 32 * 1024**2
MIN_FREE = 512 * 1024**2
MAX_WORLDS = 256
DATA_FOLDERS = {'libraries','mods','config','defaultconfigs','scripts','kubejs','resources',
                'resourcepacks','datapacks','data','global_packs','openloader','structures',
                'patchouli_books','packmenu','fancymenu_data','emotecraft','blueprints',
                'schematics','local','.fabric','showdown','pixelmon','journeymap','emotes',
                'generated_datapacks','mod_data','moonlight-global-datapacks','quests_structures',
                'tacz','DLC','overrides','skyblockbuilder','tlm_custom_pack','ldlib','potionblender',
                'asm','imcScripts','addons'}
ROOT_SUFFIXES = {'.jar','.json','.toml','.properties','.cfg','.conf','.xml','.yml','.yaml'}
ROOT_FILES = {'eula.txt','whitelist.json','ops.json','banned-players.json','banned-ips.json'}
ROOT_EXCLUDED = {'server.properties','manifest.json',
                 'minecraftinstance.json','version.json','trusted-runtime.json'}
SECRET = re.compile(r'[A-Za-z0-9_-]{32,256}')
GROUP_ID = re.compile('[a-z0-9-]{1,40}')


class InstanceError(ValueError):
    pass


def _plain(value, *, exists=False, directory=None):
    path = Path(value)
    if not path.is_absolute():
        raise InstanceError('入口实例路径必须是绝对路径')
    for item in (*reversed(path.parents),path):
        try: info=item.lstat()
        except FileNotFoundError: continue
        if stat.S_ISLNK(info.st_mode) or getattr(info,'st_file_attributes',0)&0x400:
            raise InstanceError('入口实例不能使用链接或重解析路径')
        if item!=path and not stat.S_ISDIR(info.st_mode):
            raise InstanceError('入口实例父路径不是目录')
    if path.resolve(strict=exists)!=path:
        raise InstanceError('入口实例路径必须使用规范路径')
    if exists:
        info=path.stat()
        if directory is True and not stat.S_ISDIR(info.st_mode):raise InstanceError('入口实例位置不是目录')
        if directory is False and not stat.S_ISREG(info.st_mode):raise InstanceError('入口实例文件不是普通文件')
    return path


def _relative(value):
    try: path=_archive_path(value)
    except (ValueError,TypeError) as error:raise InstanceError('入口实例相对路径无效') from error
    return Path(*path.parts)


def _bytes(path, limit=MAX_METADATA):
    path=_plain(path,exists=True,directory=False)
    if path.stat().st_size>limit:raise InstanceError('入口管理文件超过大小上限')
    with path.open('rb') as source:raw=source.read(limit+1)
    if len(raw)>limit:raise InstanceError('入口管理文件超过大小上限')
    return raw


def _digest(path):
    with _plain(path,exists=True,directory=False).open('rb') as stream:
        return hashlib.file_digest(stream,'sha256').hexdigest()


def _json(value):
    raw=(json.dumps(value,ensure_ascii=False,indent=2)+'\n').encode('utf-8')
    if len(raw)>MAX_METADATA:raise InstanceError('入口实例记录过大')
    return raw


def _write(path,raw):
    path=_plain(path)
    path.parent.mkdir(parents=True,exist_ok=True)
    with path.open('xb') as output:
        output.write(raw);output.flush();os.fsync(output.fileno())


def _replace(path,raw,expected):
    path=_plain(path)
    before=_bytes(path) if path.exists() else None
    if before!=expected:raise InstanceError('入口配置已被其他程序修改，请刷新后重试')
    if raw is None:
        if before is not None:path.unlink()
        return
    temporary=path.with_name(path.name+'.'+secrets.token_hex(8)+'.tmp')
    try:
        _write(temporary,raw)
        if (_bytes(path) if path.exists() else None)!=expected:raise InstanceError('入口配置已被其他程序修改')
        temporary.replace(path)
    finally:temporary.unlink(missing_ok=True)


def _properties(raw,values):
    text,encoding=_decode(raw)
    bom='\ufeff' if text.startswith('\ufeff') else ''
    if bom:text=text[1:]
    newline='\r\n' if '\r\n' in text else '\n'
    replacements=[];seen=set()
    for start,end,line in _logical(text):
        key,_=_property(line)
        if key in values:
            replacements.append((start,end,key+'='+str(values[key])+newline));seen.add(key)
    for start,end,replacement in reversed(replacements):text=text[:start]+replacement+text[end:]
    if text and not text.endswith(('\r','\n')):text+=newline
    text+=''.join(key+'='+str(value)+newline for key,value in values.items() if key not in seen)
    return (bom+text).encode(encoding)


def property_values(raw):
    text,_=_decode(raw);output={}
    for _,_,line in _logical(text):
        key,value=_property(line)
        if key is not None:output[key]=_unescape(value)
    return output


def read_source_catalog(entry):
    """Read/discover stable world identities without writing the original tree."""
    store=WorldStore(entry)
    with store.lock:
        data,_=store._load()
        current=property_values(_bytes(store.properties)).get('level-name','world')
        store._path(current);store._discover(data,current)
        worlds=[]
        for item in data['worlds']:
            path=store._path(item['folder'])
            if path.exists():_plain(path,exists=True,directory=True)
            worlds.append(dict(item,id=str(item['number']),generated=(path/'level.dat').is_file()))
        return {'current_id':next(item['id'] for item in worlds if item['folder'].casefold()==current.casefold()),
                'next_number':data['next_number'],'worlds':worlds}


def _scan_tree(root, *, skip=None):
    root=_plain(root,exists=True,directory=True)
    records=[];directories=[];total=0
    for folder,dirs,files in os.walk(root,followlinks=False):
        _plain(folder,exists=True,directory=True)
        for name in list(dirs):
            path=Path(folder)/name
            _plain(path,exists=True,directory=True)
            relative=path.relative_to(root)
            if skip and skip(relative,True):dirs.remove(name);continue
            directories.append(relative.as_posix())
        for name in files:
            path=_plain(Path(folder)/name,exists=True,directory=False)
            relative=path.relative_to(root)
            if skip and skip(relative,False):continue
            info=path.stat();size=info.st_size;total+=size
            if size>MAX_FILE_BYTES or total>MAX_BYTES or len(records)+len(directories)>=MAX_ENTRIES:
                raise InstanceError('入口实例内容超过复制上限')
            records.append({'path':relative.as_posix(),'size':size,'mtime':info.st_mtime_ns,
                            'device':info.st_dev,'inode':info.st_ino})
    return {'files':records,'directories':sorted(directories),'bytes':total}


def _copy_tree(source,target,*,skip=None,progress=None,step='正在复制运行文件'):
    before=_scan_tree(source,skip=skip)
    if progress is not None:progress.begin(step)
    target=_plain(target)
    target.mkdir(parents=True,exist_ok=False)
    for name in before['directories']:(target/_relative(name)).mkdir(parents=True,exist_ok=True)
    checks={}
    for item in before['files']:
        src=_plain(source/_relative(item['path']),exists=True,directory=False)
        info=src.stat()
        if (info.st_size,info.st_mtime_ns,info.st_dev,info.st_ino)!=(item['size'],item['mtime'],item['device'],item['inode']):
            raise InstanceError('原项目在复制期间发生变化，已取消准备')
        dest=target/_relative(item['path']);dest.parent.mkdir(parents=True,exist_ok=True)
        digest=hashlib.sha256()
        with src.open('rb') as reader,dest.open('xb') as writer:
            while chunk:=reader.read(1024**2):
                writer.write(chunk);digest.update(chunk)
                if progress is not None:progress.advance(len(chunk))
        value=digest.hexdigest()
        if _digest(dest)!=value or _digest(src)!=value:
            raise InstanceError('入口实例复制校验失败，原项目未修改')
        checks[item['path']]=value
        if progress is not None:progress.file_verified()
    if _scan_tree(source,skip=skip)!=before:
        raise InstanceError('原项目在复制期间发生变化，已取消准备')
    if progress is not None:progress.tree_verified()
    return {'files':checks,'bytes':before['bytes']}


def _source_skip(world_folders,disabled):
    def skip(relative,directory):
        parts=relative.parts;top=parts[0]
        if any(relative==folder or relative.is_relative_to(folder) for folder in world_folders):return True
        if len(parts)==1:
            if directory:return top not in DATA_FOLDERS
            return top in ROOT_EXCLUDED or top.startswith('.') or not (top in ROOT_FILES or relative.suffix.lower() in ROOT_SUFFIXES)
        if top=='mods' and len(parts)==2 and relative.name in disabled:return True
        return False
    return skip


def _validate_argfile(root,relative):
    relative=_relative(relative);path=_plain(root/relative,exists=True,directory=False)
    text=_bytes(path,2*1024**2).decode('utf-8-sig')
    for line in text.splitlines():
        if line.lstrip().startswith('#'):continue
        if re.search(r'(?i)(?:^|\s)(?:--world|--universe|--gameDir|--port|--server-ip)(?:\s|=|$)',line):
            raise InstanceError('原加载器参数固定了世界或端口，不能安全复制')
        if re.search(r'(?i)(?:-javaagent:|-agentlib:|-agentpath:|https?://|[A-Z]:[\\/]|(?:^|[\s;=])\.\.[\\/])',line):
            raise InstanceError('加载器入口包含外部或动态参数，不能自动生成实例')
    return relative.as_posix()


def detect_launch_plan(entry, facts):
    root=_plain(entry['cwd'],exists=True,directory=True)
    # The Java field comes from the owner's private, fixed launch registry.
    # JDK managers commonly use junction aliases; freeze their actual target in
    # the generated plan. Source packs, worlds and all copied paths still reject
    # every link/reparse component.
    java=_plain(Path(entry['java']).resolve(strict=True),exists=True,directory=False)
    kind=facts.get('loader') or facts.get('kind');version=facts.get('loader_version') or facts.get('version');mc=facts.get('minecraft')
    if kind not in {'forge','neoforge','fabric'} or not all(isinstance(value,str) and re.fullmatch('[A-Za-z0-9.+_-]{1,80}',value) for value in (version,mc)):
        raise InstanceError('缺少已核对的加载器版本')
    if kind in {'forge','neoforge'}:
        relative=(Path('libraries/net/neoforged/neoforge')/version/'win_args.txt' if kind=='neoforge' else
                  Path('libraries/net/minecraftforge/forge')/(mc+'-'+version)/'win_args.txt')
        if (root/relative).exists():
            value=_validate_argfile(root,relative.as_posix())
            content=_bytes(root/relative,2*1024**2).decode('utf-8-sig')
            marker='neoForgeVersion' if kind=='neoforge' else 'forgeVersion'
            match=re.search(r'--fml[.]'+marker+r'\s+(\S+)',content)
            game=re.search(r'--fml[.]mcVersion\s+(\S+)',content)
            if match and match[1]!=version or game and game[1]!=mc:
                raise InstanceError('实际加载器入口与组件版本不一致')
            args=['@'+value]
        else:
            names=[f'forge-{mc}-{version}.jar',f'forge-{mc}-{version}-universal.jar',
                   f'forge-{mc}-{version}-{mc}-universal.jar',f'forge-{mc}-{version}-shim.jar'] if kind=='forge' else [f'neoforge-{version}-server.jar']
            candidates=[root/name for name in names if (root/name).is_file()]
            if len(candidates)!=1:
                chosen=facts.get('args')
                if (isinstance(chosen,list) and len(chosen)==2 and chosen[0]=='-jar' and
                        isinstance(chosen[1],str) and root/chosen[1] in candidates):
                    candidates=[root/chosen[1]]
                else:raise InstanceError('无法确定唯一可信的服务端 JAR 入口')
            jar=_plain(candidates[0],exists=True,directory=False)
            with zipfile.ZipFile(jar) as archive:
                if archive.getinfo('META-INF/MANIFEST.MF').file_size>4*1024**2:raise InstanceError('服务端 JAR 元数据过大')
                manifest=archive.read('META-INF/MANIFEST.MF').decode('utf-8','replace')
            # Signed Forge jars contain a large section per class. Only the
            # leading main section defines the launch class.
            main=re.split(r'\r?\n\r?\n',manifest,maxsplit=1)[0]
            if not re.search(r'^Main-Class:\s*[A-Za-z0-9_.$]+\s*$',main,re.M):raise InstanceError('服务端 JAR 入口无效')
            args=['-jar',jar.name]
    else:
        choices=[root/name for name in ('fabric-server-launch.jar','fabric-server-launcher.jar') if (root/name).is_file()]
        if len(choices)!=1:raise InstanceError('无法确定 Fabric 固定启动入口')
        jar=_plain(choices[0],exists=True,directory=False)
        if (root/'fabric-server-launcher.properties').exists():
            values=property_values(_bytes(root/'fabric-server-launcher.properties'))
            target=values.get('serverJar','server.jar');_relative(target)
            _plain(root/_relative(target),exists=True,directory=False)
        args=['-jar',jar.name]
    return {'java':str(java),'args':args,'kind':kind,'minecraft':mc,'loader_version':version}


def _components(components):
    adapter=components.get('adapter_id') if isinstance(components,dict) else None
    if not isinstance(adapter,str) or len(adapter)>100 or not re.fullmatch(r'[a-z0-9]+(?:[-.][a-z0-9]+)*',adapter):
        raise InstanceError('入口适配组件记录无效')
    forwarding=components.get('forwarding')
    if forwarding not in {'modern','legacy'}:raise InstanceError('入口缺少可用身份转发方式')
    secret=components.get('forwarding_secret','')
    if not isinstance(secret,str) or not SECRET.fullmatch(secret):raise InstanceError('入口身份转发密钥无效')
    mods=components.get('backend_mods')
    if not isinstance(mods,list) or not mods or len(mods)>32:raise InstanceError('入口缺少已校验的身份转发组件')
    result=[];seen=set()
    for artifact in mods:
        name=artifact.get('filename');checksum=artifact.get('sha256')
        if not isinstance(name,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._+~-]{0,170}[.]jar',name) or name.casefold() in seen:
            raise InstanceError('入口组件文件名无效或重复')
        path=_plain(artifact.get('path',''),exists=True,directory=False)
        if not isinstance(checksum,str) or not re.fullmatch('[a-f0-9]{64}',checksum) or _digest(path)!=checksum:
            raise InstanceError('入口身份转发组件校验失败')
        result.append({'path':path,'filename':name,'sha256':checksum});seen.add(name.casefold())
    files={};contains_secret=False
    for name,value in (components.get('backend_files') or {}).items():
        relative=_relative(name)
        if any(part.startswith('.') for part in relative.parts):raise InstanceError('入口组件配置不能引用隐藏管理文件')
        if relative.as_posix()!='forwarding.secret' and not (relative.parts[0]=='config' and relative.suffix in {'.toml','.json','.properties','.conf'}):
            raise InstanceError('入口组件不能覆盖任意实例文件')
        if isinstance(value,bytes):value=value.decode('utf-8')
        if not isinstance(value,str) or len(value)>65536:raise InstanceError('入口组件配置无效')
        contains_secret=contains_secret or '${FORWARDING_SECRET}' in value or secret in value
        files[relative.as_posix()]=value.replace('${FORWARDING_SECRET}',secret).encode('utf-8')
    if forwarding=='modern' and not contains_secret:raise InstanceError('现代身份转发配置未绑定密钥')
    disabled=components.get('disabled_mods') or []
    if not isinstance(disabled,list) or any(not isinstance(name,str) or Path(name).name!=name or not name.endswith('.jar') for name in disabled):
        raise InstanceError('入口兼容调整文件名无效')
    return result,files,set(disabled)


def _ports(catalog,ports,entry):
    if not isinstance(ports,dict) or set(ports.get('worlds',{}))!={world['id'] for world in catalog['worlds']}:
        raise InstanceError('入口实例端口计划与存档列表不一致')
    values={'lobby':ports.get('lobby'),**ports['worlds']};used=set(ports.get('reserved',[]))|{entry['port'],entry['port']+20}
    for value in values.values():
        if type(value) is not int or not 32000<=value<=65515 or value in used or value+20 in used:
            raise InstanceError('入口实例端口冲突或超出范围')
        used.update((value,value+20))
    return values


def _install_backend_components(cwd,mods,backend_files):
    for artifact in mods:
        destination=cwd/'mods'/artifact['filename'];destination.parent.mkdir(exist_ok=True)
        if destination.exists():
            if _digest(destination)!=artifact['sha256']:raise InstanceError('原项目存在冲突的入口组件版本')
        else:shutil.copyfile(artifact['path'],destination)
        if _digest(destination)!=artifact['sha256']:raise InstanceError('入口组件复制校验失败')
    for name,raw in backend_files.items():
        destination=cwd/_relative(name)
        if destination.exists():destination.unlink()
        _write(destination,raw)


def _instance_values(port,password,*,lobby=False,legacy=False,spectator=True):
    values={'server-ip':'127.0.0.1','server-port':port,'online-mode':'false','level-name':'world',
            'enable-rcon':'true','rcon.port':port+20,'rcon.password':password,'enable-query':'false',
            'white-list':'true','enforce-whitelist':'true'}
    if lobby:
        values.update({'level-type':'FLAT' if legacy else 'minecraft:flat','generator-settings':'',
                       'level-seed':'0','gamemode':('3' if spectator else '2') if legacy else 'spectator','force-gamemode':'true',
                       'hardcore':'false','difficulty':'0' if legacy else 'peaceful','allow-flight':'true',
                       'spawn-animals':'false','spawn-monsters':'false','spawn-npcs':'false',
                       'generate-structures':'false','view-distance':'2','simulation-distance':'2','enable-command-block':'false'})
    return values


def _source_state(entry,catalog,disabled):
    source=_plain(entry['cwd'],exists=True,directory=True)
    folders=[_relative(world['folder']) for world in catalog['worlds']]
    worlds={}
    for world in catalog['worlds']:
        path=source/_relative(world['folder'])
        worlds[world['id']]=_scan_tree(path) if path.exists() else {'files':[],'directories':[],'bytes':0}
        for item in worlds[world['id']]['files']:item['sha256']=_digest(path/_relative(item['path']))
    runtime=_scan_tree(source,skip=_source_skip(folders,disabled))
    for item in runtime['files']:item['sha256']=_digest(source/_relative(item['path']))
    state={'entry':entry,'catalog':catalog,'runtime':runtime,
           'worlds':worlds,'properties':hashlib.sha256(_bytes(source/'server.properties')).hexdigest()}
    return hashlib.sha256(_json(state)).hexdigest()


def source_matches(manifest,entry):
    """Used only before first activation; never replaces a played gateway copy."""
    try:
        if manifest.get('source_cwd')!=entry['cwd'] or manifest.get('group_id')!=entry['id']:return False
        catalog=read_source_catalog(entry)
        return _source_state(entry,catalog,set(manifest.get('disabled_mods',[])))==manifest.get('source_signature')
    except (OSError,ValueError,KeyError,TypeError):return False


def _make_instance(base,cwd,final_cwd,instance_id,port,launch,source_properties,memory,world_source=None,world_number=None,auth_paths=(),progress=None):
    label='大厅' if instance_id=='lobby' else '存档 #'+str(world_number)+' '
    copied=_copy_tree(base,cwd,progress=progress,step='正在复制'+label+'运行文件')
    password=secrets.token_urlsafe(36)
    legacy=launch['minecraft'].startswith(('1.7.','1.8.','1.9.','1.10.','1.11.','1.12.'))
    _write(cwd/'server.properties',_properties(source_properties,_instance_values(port,password,lobby=instance_id=='lobby',legacy=legacy,spectator=not launch['minecraft'].startswith('1.7.'))))
    if instance_id!='lobby':
        if world_source is not None and world_source.exists():_copy_tree(world_source,cwd/'world',progress=progress,step='正在复制'+label+'世界数据')
        else:(cwd/'world').mkdir()
    integrity={}
    from gateway_runtime_integrity import is_runtime_log
    for name,checksum in copied['files'].items():
        if is_runtime_log(name) and name not in auth_paths:continue
        if name.startswith(('libraries/','.fabric/','mods/')) or name.endswith(('.jar','.secret')) or name in auth_paths:
            integrity[name]=checksum
    for arg in launch['args']:
        if arg.startswith('@'):integrity[arg[1:]]=_digest(cwd/_relative(arg[1:]))
    args=['-Xms256M','-Xmx'+str(memory)+'M','-Dfile.encoding=UTF-8','-Djava.awt.headless=true',*launch['args'],'nogui']
    return {'id':instance_id,'server_name':'lobby' if instance_id=='lobby' else 'world-'+instance_id,
            'cwd':str(final_cwd),'relative_cwd':('instances/lobby' if instance_id=='lobby' else 'instances/world-'+str(world_number)),
            'port':port,'rcon_port':port+20,'rcon_password':password,'java':launch['java'],'args':args,
            'launch_integrity':integrity,'source_world_id':None if instance_id=='lobby' else instance_id,'memory_mb':memory}


def prepare_group(entry,source_snapshot,group_root,components,ports,guard=None,*,progress=None):
    """Copy a stopped pack and its worlds into an all-or-nothing private group."""
    reporter=ProgressReporter(progress)
    reporter.emit('scanning','正在扫描并核对源文件，计算实际复制总量',force=True)
    if entry.get('managed') is True:
        from gateway_isolation import validate_source
        try:validate_source(entry)
        except (ValueError,OSError) as error:
            raise InstanceError('导入服需要已验证的入口沙箱配置，不能降级为普通 Java 启动') from error
    key=entry.get('id')
    if not isinstance(key,str) or not GROUP_ID.fullmatch(key):raise InstanceError('入口服务端编号无效')
    source=_plain(entry['cwd'],exists=True,directory=True);target=_plain(group_root)
    if target.is_relative_to(source) or source.is_relative_to(target):raise InstanceError('入口实例必须与原项目目录分离')
    if guard is not None and not guard():raise InstanceError('请先完全关闭原服务器，再准备入口实例')
    catalog=read_source_catalog(entry)
    expected=[(item['id'],item['number'],item['name']) for item in catalog['worlds']]
    provided=[(item['id'],item['number'],item['name']) for item in source_snapshot.get('worlds',[])]
    if expected!=provided or source_snapshot.get('current_id')!=catalog['current_id']:
        raise InstanceError('原存档列表已变化，请刷新后重新准备')
    mods,backend_files,disabled=_components(components)
    launch=detect_launch_plan(entry,components.get('facts') or components.get('launch_plan') or {})
    from gateway_legacy_support import supplement_launch
    launch=supplement_launch(launch,components.get('backend_mods',[]))
    assigned=_ports(catalog,ports,entry)
    world_folders=[_relative(world['folder']) for world in catalog['worlds']]
    skip=_source_skip(world_folders,disabled)
    runtime_scan=_scan_tree(source,skip=skip)
    world_scans={}
    for world in catalog['worlds']:
        path=source/_relative(world['folder'])
        world_scans[world['id']]=_scan_tree(path) if path.exists() else {'files':[],'directories':[],'bytes':0}
    source_signature=_source_state(entry,catalog,disabled)
    input_record={'entry':entry,'catalog':catalog,'runtime':runtime_scan,'worlds':world_scans,'source_signature':source_signature,
                  'adapter':components['adapter_id'],'forwarding':components['forwarding'],
                  'artifacts':[{k:item[k] for k in ('filename','sha256')} for item in mods],
                  'files':{name:hashlib.sha256(value).hexdigest() for name,value in backend_files.items()},
                  'ports':assigned,'disabled_mods':sorted(disabled)}
    fingerprint=hashlib.sha256(_json(input_record)).hexdigest()
    if target.exists():
        reporter.emit('validating','正在核对已有入口副本，原有进度保持不变',force=True)
        existing=json.loads(_bytes(target/'gateway-group.json'))
        if existing.get('input_fingerprint')!=fingerprint:
            raise InstanceError('已有入口副本与当前项目不一致，请先备份移除旧入口，不能覆盖存档')
        validate_prepared_group(existing)
        return existing
    target.parent.mkdir(parents=True,exist_ok=True);_plain(target.parent,exists=True,directory=True)
    template_scans={name:_scan_tree(source/name) for name in ('map-template','world-template','world-templates') if (source/name).is_dir()}
    templates_total=sum(item['bytes'] for item in template_scans.values())
    component_total=sum(item['path'].stat().st_size for item in mods)
    required=(runtime_scan['bytes']+component_total)*(len(catalog['worlds'])+2)+sum(item['bytes'] for item in world_scans.values())+templates_total
    if shutil.disk_usage(target.parent).free<required+MIN_FREE:
        raise InstanceError('磁盘空间不足，原项目未修改')
    # Every tree copy has an exact, pre-scanned byte/file budget. Component
    # installation changes base-runtime before each backend receives its copy.
    base_sizes={item['path']:item['size'] for item in runtime_scan['files']}
    for item in mods:base_sizes['mods/'+item['filename']]=item['path'].stat().st_size
    for name,raw in backend_files.items():base_sizes[name]=len(raw)
    instance_count=len(catalog['worlds'])+1
    copy_bytes=runtime_scan['bytes']+sum(base_sizes.values())*instance_count+sum(item['bytes'] for item in world_scans.values())+templates_total
    copy_files=len(runtime_scan['files'])+len(base_sizes)*instance_count+sum(len(item['files']) for item in world_scans.values())+sum(len(item['files']) for item in template_scans.values())
    copying=CopyProgress(reporter,copy_bytes,copy_files)
    operation=secrets.token_hex(16);staging=_plain(target.parent/('.gateway-staging-'+key+'-'+operation));staging.mkdir()
    try:
        manifest={'schema':1,'kind':'gateway-group','private':True,'status':'prepared','group_id':key,
                  'group_root':str(target),'source_cwd':str(source),'input_fingerprint':fingerprint,
                  'forwarding':components['forwarding'],'adapter_id':components['adapter_id'],
                  'instances':{},'disabled_mods':sorted(disabled),'catalog_entry':dict(entry,cwd=str(target),script=str(target/'run.bat'),managed=False),
                  'source_managed':entry.get('managed') is True}
        manifest['source_signature']=source_signature
        source_properties=_bytes(source/'server.properties')
        base=staging/'base-runtime';_copy_tree(source,base,skip=skip,progress=copying,step='正在复制基础运行文件')
        reporter.emit('installing','正在安装并验证固定版本入口组件',force=True)
        _install_backend_components(base,mods,backend_files)
        base_files=_scan_tree(base)
        if {item['path']:item['size'] for item in base_files['files']}!=base_sizes:
            raise InstanceError('入口运行文件在准备期间改变，副本未发布')
        reporter.emit('validating','正在核对基础运行文件和启动组件',force=True)
        manifest['base_integrity']={item['path']:_digest(base/_relative(item['path'])) for item in base_files['files']}
        manifest['source_properties']=base64.b64encode(source_properties).decode('ascii')
        manifest['launch_plan']=launch
        manifest['backend_config_paths']=sorted(backend_files)
        memory=components.get('memory_mb',6144)
        if type(memory) is not int or not 1024<=memory<=32768:raise InstanceError('入口实例内存设置无效')
        manifest['memory_mb']=memory
        worlds_meta=[]
        instances=[('lobby',None),*((world['id'],world) for world in catalog['worlds'])]
        for instance_id,world in instances:
            relative=Path('instances')/('lobby' if world is None else 'world-'+str(world['number']))
            cwd=staging/relative
            original=None if world is None else source/_relative(world['folder'])
            instance=_make_instance(base,cwd,target/relative,instance_id,assigned[instance_id],launch,source_properties,memory,
                                    world_source=original,world_number=None if world is None else world['number'],auth_paths=backend_files,progress=copying)
            if world is not None:
                worlds_meta.append({'number':world['number'],'name':world['name'],'folder':(relative/'world').as_posix()})
            manifest['instances'][instance_id]=instance
        for name in ('map-template','world-template','world-templates'):
            if name in template_scans:_copy_tree(source/name,staging/name,progress=copying,step='正在复制存档模板')
        reporter.emit('configuring','正在写入独立实例配置和存档目录',force=True)
        for name in ('usercache.json','usernamecache.json'):
            if (source/name).is_file():_write(staging/name,_bytes(source/name))
        current=next(world for world in worlds_meta if str(world['number'])==catalog['current_id'])
        _write(staging/'server.properties',_properties(source_properties,{'level-name':current['folder'],'online-mode':'true'}))
        _write(staging/'.panel-worlds.json',_json({'schema':1,'next_number':catalog['next_number'],'worlds':worlds_meta}))
        _write(staging/'run.bat',b'@echo off\r\necho Use the authenticated gateway manager to start this group.\r\nexit /b 1\r\n')
        _write(staging/'gateway-group.json',_json(manifest))
        reporter.emit('validating','正在完成源文件与副本一致性检查',force=True)
        if guard is not None and not guard():raise InstanceError('原服务器在准备期间启动，入口副本未发布')
        if read_source_catalog(entry)!=catalog or _scan_tree(source,skip=skip)!=runtime_scan:
            raise InstanceError('原项目在准备期间改变，入口副本未发布')
        for world in catalog['worlds']:
            path=source/_relative(world['folder'])
            observed=_scan_tree(path) if path.exists() else {'files':[],'directories':[],'bytes':0}
            if observed!=world_scans[world['id']]:raise InstanceError('原存档在准备期间改变，入口副本未发布')
        if not source_matches(manifest,entry):raise InstanceError('原项目内容在准备期间改变，入口副本未发布')
        if target.exists():raise InstanceError('入口目标已被其他操作创建，未覆盖现有数据')
        reporter.emit('publishing','正在提交已验证的入口副本',force=True)
        staging.rename(target)
        result=validate_prepared_group(manifest)
        reporter.emit('complete','入口组件和存档副本已准备完成',completed=1,total=1,unit='items',force=True,finished=True)
        return result
    except BaseException:
        # Retain this owned staging copy for diagnosis/recovery. Never recursively
        # remove a tree containing possible game data, or touch the original.
        raise


def validate_prepared_group(manifest, *, verify_files=True):
    if not isinstance(manifest,dict) or manifest.get('schema')!=1 or manifest.get('kind')!='gateway-group' or manifest.get('private') is not True:
        raise InstanceError('入口实例记录无效')
    root=_plain(manifest['group_root'],exists=True,directory=True)
    if (root/'.gateway-sync-pending.json').exists():raise InstanceError('入口实例同步尚待恢复，不能启动')
    if not GROUP_ID.fullmatch(str(manifest.get('group_id',''))) or not isinstance(manifest.get('instances'),dict) or 'lobby' not in manifest['instances']:
        raise InstanceError('入口实例登记无效')
    if _bytes(root/'gateway-group.json')!=_json(manifest):raise InstanceError('入口私有配置已改变，不能启动')
    seen=set()
    for key,instance in manifest['instances'].items():
        relative=_relative(instance['relative_cwd']);cwd=_plain(root/relative,exists=True,directory=True)
        if str(cwd)!=instance['cwd'] or not cwd.is_relative_to(root/'instances'):
            raise InstanceError('入口实例目录无效')
        port=instance['port']
        if type(port) is not int or not 32000<=port<=65515 or instance['rcon_port']!=port+20 or port in seen or port+20 in seen:
            raise InstanceError('入口实例端口记录冲突')
        seen.update((port,port+20))
        values=property_values(_bytes(cwd/'server.properties'))
        required={'server-ip':'127.0.0.1','server-port':str(port),'online-mode':'false','level-name':'world',
                  'enable-rcon':'true','rcon.port':str(port+20),'rcon.password':instance['rcon_password'],
                  'white-list':'true'}
        if any(values.get(name)!=value for name,value in required.items()):
            raise InstanceError('入口后端认证或监听配置已改变，不能启动')
        java=_plain(instance['java'],exists=True,directory=False)
        args=instance.get('args')
        if not isinstance(args,list) or not args or any(not isinstance(arg,str) or '\x00' in arg or '\n' in arg or '\r' in arg for arg in args):
            raise InstanceError('入口 Java 启动计划无效')
        if verify_files:
            from gateway_runtime_integrity import runtime_file_matches
            checks=instance.get('launch_integrity')
            if not isinstance(checks,dict) or not checks:raise InstanceError('入口缺少受信运行文件校验')
            for name,checksum in checks.items():
                if not runtime_file_matches(manifest,instance,name,checksum):
                    raise InstanceError('入口运行文件或身份转发组件已改变，不能启动')
    return manifest


def load_manifest(group_root,*,verify_files=False):
    root=_plain(group_root,exists=True,directory=True)
    try:manifest=json.loads(_bytes(root/'gateway-group.json'))
    except (ValueError,UnicodeError) as error:raise InstanceError('入口实例配置损坏') from error
    if manifest.get('group_root')!=str(root):raise InstanceError('入口实例配置路径不一致')
    return validate_prepared_group(manifest,verify_files=verify_files)


validate_manifest=validate_prepared_group


def instance_log_path(manifest,instance_id):
    validate_prepared_group(manifest,verify_files=False)
    instance=manifest['instances'].get(instance_id)
    if instance is None:raise InstanceError('指定入口实例不存在')
    if manifest.get('source_managed'):
        from gateway_isolation import log_path
        return log_path(manifest,instance_id)
    return _plain(Path(instance['cwd'])/'logs'/'gateway-console.log')


def _verify_base(manifest):
    root=_plain(manifest['group_root'],exists=True,directory=True)
    base=_plain(root/'base-runtime',exists=True,directory=True)
    checks=manifest.get('base_integrity')
    if not isinstance(checks,dict) or not checks:raise InstanceError('入口缺少不可变运行快照')
    scan=_scan_tree(base)
    if {item['path'] for item in scan['files']}!=set(checks):raise InstanceError('入口运行快照文件集合已改变')
    for name,checksum in checks.items():
        if not isinstance(checksum,str) or not re.fullmatch('[a-f0-9]{64}',checksum) or _digest(base/_relative(name))!=checksum:
            raise InstanceError('入口运行快照已改变，不能生成新存档实例')
    return base


def _recover_sync(root,guard):
    journal=root/'.gateway-sync-pending.json'
    if not journal.exists():return False
    if guard is None or not guard():raise InstanceError('请先完全停止入口，再恢复实例同步')
    raw=_bytes(journal)
    try:data=json.loads(raw)
    except (ValueError,UnicodeError) as error:raise InstanceError('入口同步恢复记录损坏') from error
    if (data.get('schema')!=1 or not re.fullmatch('[a-f0-9]{32}',str(data.get('operation',''))) or
            not isinstance(data.get('files'),list) or not isinstance(data.get('moves'),list)):
        raise InstanceError('入口同步恢复记录无效')
    allowed={'server.properties','.panel-worlds.json','gateway-group.json'}
    records=[]
    for item in data['files']:
        if item.get('name') not in allowed:raise InstanceError('入口同步恢复文件无效')
        path=root/item['name'];old=base64.b64decode(item['old'],validate=True);new=base64.b64decode(item['new'],validate=True)
        current=_bytes(path)
        if current not in (old,new):raise InstanceError('入口同步恢复与手动修改冲突，已保留全部文件')
        records.append((path,old,current))
    recovery=root/('.gateway-sync-recovery-'+data['operation'])
    if not recovery.exists():recovery.mkdir()
    for item in reversed(data['moves']):
        kind=item.get('kind');source=_plain(root/_relative(item['source']));target=_plain(root/_relative(item['target']))
        if kind=='instance':
            if not target.is_relative_to(root/'instances') or not source.is_relative_to(root/('gateway-sync-'+data['operation'])):
                raise InstanceError('入口同步恢复实例路径无效')
            if target.exists():
                marker=target/'.gateway-instance-origin'
                if not marker.exists() or _bytes(marker)!=data['operation'].encode():raise InstanceError('入口同步恢复目标已被其他目录占用')
                destination=recovery/target.name
                if destination.exists():raise InstanceError('入口同步恢复目录冲突')
                target.rename(destination)
        elif kind=='world':
            if not target.is_relative_to(root/'gateway-imported-worlds') or source.is_relative_to(root/'instances'):
                raise InstanceError('入口同步恢复存档路径无效')
            if target.exists():
                if source.exists():raise InstanceError('新存档原位置已被占用，未覆盖')
                source.parent.mkdir(parents=True,exist_ok=True);target.rename(source)
        else:raise InstanceError('入口同步恢复移动类型无效')
    for path,old,current in reversed(records):
        if current!=old:_replace(path,old,current)
    _replace(journal,None,raw)
    return True


def recover_group_sync(group_root,guard):
    return _recover_sync(_plain(group_root,exists=True,directory=True),guard)


def sync_group(manifest,guard=None,ports=None,*,before_commit=None):
    """Materialize only newly-created copied worlds; never overwrite played data.

    New WorldStore folders live inside the gateway catalog. Their original copy
    is retained under a hidden archive after the profile and mapping commit.
    Deleted metadata IDs are withdrawn, while their retired runtime files stay.
    """
    root=_plain(manifest['group_root'],exists=True,directory=True)
    if guard is None or not guard():raise InstanceError('请先完全停止入口，再同步存档实例')
    if _recover_sync(root,guard):manifest=load_manifest(root)
    validate_prepared_group(manifest,verify_files=False)
    base=_verify_base(manifest)
    store=WorldStore(manifest['catalog_entry'])
    with store.lock:
        data,meta_old=store._load()
        if meta_old is None:raise InstanceError('入口缺少存档编号记录')
        properties_old=_bytes(store.properties);current=property_values(properties_old).get('level-name','world')
        store._discover(data,current)
        active={str(item['number']):item for item in data['worlds']}
        missing={key:item for key,item in active.items() if key not in manifest['instances']}
        stale=set(manifest['instances'])-set(active)-{'lobby'}
        if not missing and not stale:return manifest
        provided=(ports or {}).get('worlds',ports or {})
        if not isinstance(provided,dict) or any(key not in provided for key in missing):
            raise InstanceError('新存档需要先分配独立的内部端口')
        reserved=set((ports or {}).get('reserved',[]))|{manifest['catalog_entry']['port'],manifest['catalog_entry']['port']+20}
        for instance in manifest['instances'].values():reserved.update((instance['port'],instance['rcon_port']))
        assigned={}
        for key in missing:
            port=provided[key]
            if type(port) is not int or not 32000<=port<=65515 or port in reserved or port+20 in reserved:
                raise InstanceError('新存档实例端口冲突')
            assigned[key]=port;reserved.update((port,port+20))
        updated=json.loads(_json(manifest));updated['instances']={key:value for key,value in updated['instances'].items() if key not in stale}
        updated.setdefault('retired_instances',[]).extend(manifest['instances'][key] for key in sorted(stale))
        operation=secrets.token_hex(16)
        # No leading dot in relative move records; WorldStore ignores this folder
        # because it has no level.dat and the prepared marker identifies it.
        staging=root/('gateway-sync-'+operation);staging.mkdir()
        moves=[];new_worlds=[];new_current=current
        try:
            for key,world in missing.items():
                original=store._path(world['folder'])
                if (original.is_relative_to(root/'instances') or original.is_relative_to(base) or
                        original==root or not original.exists()):
                    raise InstanceError('新存档目录不适合作为独立实例来源')
                if not (original/'level.dat').is_file() and not (original/'.panel-world-origin').is_file():
                    raise InstanceError('新存档缺少可验证的生成记录')
                source_info=original.stat()
                relative=Path('instances')/('world-'+key);cwd=staging/('world-'+key)
                if (root/relative).exists():raise InstanceError('新存档实例目录已存在，未覆盖')
                instance=_make_instance(base,cwd,root/relative,key,assigned[key],manifest['launch_plan'],
                    base64.b64decode(manifest['source_properties'],validate=True),manifest['memory_mb'],
                    world_source=original,world_number=world['number'],auth_paths=manifest.get('backend_config_paths',[]))
                _write(cwd/'.gateway-instance-origin',operation.encode())
                updated['instances'][key]=instance
                archived=Path('gateway-imported-worlds')/(key+'-'+operation)
                moves.append({'kind':'instance','source':cwd.relative_to(root).as_posix(),'target':relative.as_posix()})
                moves.append({'kind':'world','source':original.relative_to(root).as_posix(),'target':archived.as_posix(),
                              'identity':[source_info.st_dev,source_info.st_ino]})
                new_folder=(relative/'world').as_posix()
                new_worlds.append((key,new_folder))
                if world['folder'].casefold()==current.casefold():new_current=new_folder
            for key,new_folder in new_worlds:active[key]['folder']=new_folder
            new_meta=_json(data);new_properties=_properties(properties_old,{'level-name':new_current})
            old_manifest=_bytes(root/'gateway-group.json');new_manifest=_json(updated)
            files=[{'name':name,'old':base64.b64encode(old).decode(),'new':base64.b64encode(new).decode()}
                   for name,old,new in (('server.properties',properties_old,new_properties),('.panel-worlds.json',meta_old,new_meta),
                                        ('gateway-group.json',old_manifest,new_manifest))]
            record={'schema':1,'operation':operation,'files':files,'moves':moves}
            journal_raw=_json(record);journal=root/'.gateway-sync-pending.json';_write(journal,journal_raw)
            if not guard():raise InstanceError('入口在准备期间启动，未完成存档同步')
            for move in moves:
                source=_plain(root/_relative(move['source']),exists=True,directory=True)
                target=_plain(root/_relative(move['target']))
                if target.exists():raise InstanceError('入口同步目标被占用，未覆盖')
                if move['kind']=='world':
                    info=source.stat()
                    if [info.st_dev,info.st_ino]!=move['identity']:raise InstanceError('新存档目录在准备期间被替换')
                target.parent.mkdir(parents=True,exist_ok=True);source.rename(target)
            for item in files:_replace(root/item['name'],base64.b64decode(item['new']),base64.b64decode(item['old']))
            if before_commit is not None:before_commit(updated)
            _replace(journal,None,journal_raw)
            return validate_prepared_group(updated)
        except Exception:
            if (root/'.gateway-sync-pending.json').exists():_recover_sync(root,guard)
            raise


def _gateway_compression(instance):
    """Use the proxy's codec only in a verified copied backend, never its source."""
    from gateway_compression import KRYPTON_CONFIG, has_krypton, normalize_krypton_config
    cwd=Path(instance['cwd']);mods=_plain(cwd/'mods')
    if not mods.is_dir():return
    mapping={}
    for index,path in enumerate(mods.iterdir()):
        if index>=20000:raise InstanceError('入口网络组件条目超过上限')
        path=_plain(path)
        if path.is_file() and path.suffix.lower()=='.jar':mapping['mods/'+path.name]=path
    if not has_krypton(mapping):return
    path=_plain(cwd/_relative(KRYPTON_CONFIG))
    before=_bytes(path,65536) if path.exists() else None
    try:
        after=normalize_krypton_config(before if before is not None else b'[compression]\nalgorithm="ZLIB"\n')
    except ValueError as error:
        raise InstanceError('入口网络压缩配置无法适配，请联系管理员。') from error
    if before==after:return
    if KRYPTON_CONFIG in instance.get('launch_integrity',{}):
        raise InstanceError('入口网络压缩配置受到完整性保护，请联系管理员修复，未修改校验。')
    _replace(path,after,before)


def launch_instance(manifest,instance_id,*,popen=None):
    """Launch one verified copied backend directly, without any BAT or shell."""
    validate_prepared_group(manifest)
    instance=manifest['instances'].get(instance_id)
    if instance is None:raise InstanceError('指定入口实例不存在')
    _gateway_compression(instance)
    if manifest.get('source_managed'):
        from gateway_isolation import launch
        return launch(manifest,instance_id)
    cwd=Path(instance['cwd']);log=cwd/'logs'/'gateway-console.log'
    log.parent.mkdir(exist_ok=True);_plain(log)
    env=os.environ.copy()
    for name in ('JAVA_TOOL_OPTIONS','_JAVA_OPTIONS','JDK_JAVA_OPTIONS','CLASSPATH'):env.pop(name,None)
    env['JAVA_HOME']=str(Path(instance['java']).parent.parent)
    env['PATH']=str(Path(instance['java']).parent)+os.pathsep+env.get('PATH','')
    spawn=popen or subprocess.Popen
    with log.open('ab') as output:
        return spawn([instance['java'],*instance['args']],cwd=str(cwd),env=env,stdin=subprocess.PIPE,
                     stdout=output,stderr=subprocess.STDOUT,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))


def graceful_stop(instance,guard,*,transport=None):
    """Refuse occupied/unknown worlds; only the existing fixed RCON stop path."""
    from rcon_shutdown import send_rcon,parse_player_count,PlayersOnlineError
    if not callable(guard) or not guard():raise InstanceError('入口实例进程已变化，未发送关服命令')
    target={'host':'127.0.0.1','port':instance['rcon_port'],'password':instance['rcon_password'],'guard':guard}
    call=transport or send_rcon
    count=parse_player_count('\n'.join(call(target,['list']) or []))
    if count is None:raise InstanceError('无法确认入口存档玩家人数，未发送关服命令')
    if count:raise PlayersOnlineError(count)
    if not guard():raise InstanceError('入口实例进程已变化，未发送关服命令')
    return call(target,['save-all','stop'])
