"""Portable server archives and CurseForge client exports, never executable input."""
from pathlib import Path
import hashlib
import json
import os
import re
import shlex
import zipfile
from pack_analysis import PackError, inspect_mods
from pack_prepare import CONTENT_FOLDERS, fetch, safe_relative
from bundled_mods import content_sources, resolve_references, matches_file
from pack_compatibility import compatible_files

CLIENT_FOLDERS=set(CONTENT_FOLDERS)|{'shaderpacks','schematics','journeymap','xaero','fancymenu','essential'}
PRIVATE_DIRS={'saves','world','worlds','logs','crash-reports','screenshots','backups','accounts','auth','cache',
             'session','sessions','playerdata','stats','advancements','waypoints','web','browser','localstorage'}
PRIVATE_NAME=re.compile(r'(?i)(?:^|[._-])(?:account|accounts|token|tokens|session|sessions|credential|credentials|password|passwords|secret|secrets|private[-_]?key)(?:[._-]|$)')
BAD_SUFFIX={'.bat','.cmd','.ps1','.exe','.dll','.so','.dylib','.log','.lck','.lock','.bak','.sqlite','.db','.key','.pem','.pfx'}
MAX_BYTES=32*1024**3
MAX_FILES=100000


def plain(path):
    if path.is_symlink() or getattr(path.lstat(),'st_file_attributes',0)&0x400:
        raise PackError('导出内容中存在链接或重解析路径')


def allowed(relative):
    return (not any(part.lower() in PRIVATE_DIRS or part.startswith('.') for part in relative.parts)
            and not PRIVATE_NAME.search(relative.name) and relative.suffix.lower() not in BAD_SUFFIX
            and relative.name.lower() not in {'options.txt','optionsof.txt','servers.dat','servers.dat_old','usercache.json','ops.json','banned-players.json','banned-ips.json','whitelist.json','server.properties'})


def content_files(root, folders):
    root=Path(root);plain(root)
    if root.resolve()!=root:raise PackError('导出内容路径被重定向')
    for top in sorted(root.iterdir()):
        plain(top)
        if not top.is_dir() or top.name not in folders:continue
        for folder,dirs,files in os.walk(top,followlinks=False):
            for name in dirs+files:plain(Path(folder,name))
            dirs[:]=[name for name in dirs if allowed(Path(folder,name).relative_to(root))]
            for name in sorted(files):
                path=Path(folder,name);relative=path.relative_to(root)
                if path.is_file() and allowed(relative):
                    safe_relative(relative.as_posix())
                    yield relative.as_posix(),path


def _metadata(analysis):
    mc=analysis.get('minecraft');kind=analysis.get('loader_kind');version=analysis.get('loader_version')
    if not isinstance(mc,str) or not re.fullmatch(r'[0-9][A-Za-z0-9._-]{0,45}',mc):raise PackError('无法生成客户端下载：缺少可靠的 Minecraft 版本')
    if kind not in {'forge','neoforge','fabric','quilt','vanilla'}:raise PackError('无法生成 CurseForge 客户端：不支持此加载器')
    if kind!='vanilla' and (not isinstance(version,str) or not re.fullmatch(r'[A-Za-z0-9._+-]{1,60}',version)):
        raise PackError('无法生成 CurseForge 客户端：缺少准确加载器版本')
    return mc,kind,version


def _finish(path,analysis,kind,warnings=None):
    digest=hashlib.sha256()
    with path.open('rb') as stream:
        while chunk:=stream.read(1024**2):digest.update(chunk)
    with zipfile.ZipFile(path) as archive:
        if archive.testzip() is not None:raise PackError('生成的下载压缩包完整性校验失败')
        for name in archive.namelist():safe_relative(name.rstrip('/'))
        if kind=='client':
            manifest=json.loads(archive.read('manifest.json'))
            if manifest['minecraft']['version']!=analysis['minecraft']:raise PackError('客户端 Minecraft 版本不匹配')
            if manifest['overrides']!='overrides':raise PackError('CurseForge overrides 无效')
    return {'path':str(path),'name':analysis['name'],'version':analysis.get('version') or 'generated',
            'minecraft':analysis['minecraft'],'loader_kind':analysis['loader_kind'],'loader_version':analysis.get('loader_version'),
            'size':path.stat().st_size,'sha256':digest.hexdigest(),'warnings':warnings or [],
            'validation':{'zip_integrity':True,'metadata_match':True,'client_launched':False}}


def _write_zip(path,mapping,generated):
    path=Path(path)
    path.parent.mkdir(parents=True,exist_ok=True)
    if path.exists():raise PackError('下载包目标已存在')
    total=sum(file.stat().st_size for file in mapping.values())+sum(len(data) for data in generated.values())
    if total>MAX_BYTES or len(mapping)+len(generated)>MAX_FILES:raise PackError('导出包超过资源限制')
    try:
        with zipfile.ZipFile(path,'x',zipfile.ZIP_DEFLATED,compresslevel=1,allowZip64=True) as archive:
            for name,file in sorted(mapping.items()):
                plain(file);safe_relative(name);archive.write(file,name)
            for name,data in generated.items():safe_relative(name);archive.writestr(name,data)
    except BaseException:
        if path.exists():path.unlink()
        raise


def build_client_export(analysis,extracted,destination,cache,notify):
    mc,kind,version=_metadata(analysis)
    extracted=Path(extracted).resolve(strict=True)
    root=extracted/safe_relative(analysis.get('root_relative') or '.',allow_root=True)
    source=extracted/safe_relative(analysis.get('content_relative') or analysis.get('root_relative') or '.',allow_root=True)
    mapping={};warnings=[]
    for content in content_sources(analysis,extracted):mapping.update(dict(content_files(content,CLIENT_FOLDERS)))
    if (root/'modrinth.index.json').is_file():
        override=root/'client-overrides'
        if override.is_dir():mapping.update(dict(content_files(override,CLIENT_FOLDERS)))
    local=resolve_references(analysis,extracted,mapping)
    warnings.extend(local['warnings'])
    for warning in local['warnings']:notify(warning)
    refs=[{'projectID':int(r.get('project_id',r.get('projectID',0))),
           'fileID':int(r.get('file_id',r.get('fileID',0))),'required':bool(r.get('required',True))} for r in local['missing']]
    if any(r['projectID']<=0 or r['fileID']<=0 for r in refs):raise PackError('CurseForge 清单模组编号无效')
    for index,item in enumerate(analysis.get('downloads') or [],1):
        if item.get('client',(item.get('env') or {}).get('client'))=='unsupported':continue
        relative=safe_relative(item['path'])
        if not relative.parts or relative.parts[0] not in CLIENT_FOLDERS or not allowed(relative):continue
        hashes=item.get('hashes') or {}
        if not hashes:raise PackError('客户端清单文件缺少校验和')
        if relative.as_posix() in mapping and matches_file(mapping[relative.as_posix()],hashes):continue
        notify(f'正在准备客户端文件 {index}/{len(analysis["downloads"])}')
        errors=[]
        for url in item.get('downloads') or []:
            try:
                key=hashlib.sha256(json.dumps(hashes,sort_keys=True).encode()).hexdigest()
                file=fetch(url,Path(cache)/'client-files'/(key+relative.suffix),hashes)
                mapping[relative.as_posix()]=file;break
            except (OSError,ValueError) as error:errors.append(type(error).__name__)
        else:raise PackError('客户端清单文件无法下载：'+relative.name)
    mapping,fixes=compatible_files(analysis,mapping,cache,notify)
    warnings.extend(fixes)
    # A server-only archive can seed a minimal client, but do not ship mods
    # whose own metadata explicitly declares server-only execution.
    if analysis.get('source_kind')=='server':
        for mod in inspect_mods(source)['mods']:
            if str(mod.get('environment','')).lower()=='server':mapping.pop(mod['path'],None)
        warnings.append('客户端基于服务端内容生成；客户端专用优化或界面模组可能需要自行补充，尚未实际启动客户端验证')
    from gateway_client_components import add_to_client_export, ClientComponentError
    try:selector=add_to_client_export(analysis,mapping)
    except ClientComponentError as error:raise PackError(str(error)) from error
    if selector:notify('已加入匹配版本的连接前存档选择组件')
    gateway_overrides={}
    if selector:
        from gateway_compression import KRYPTON_CONFIG,MAX_CONFIG_BYTES,normalize_krypton_config,has_krypton
        if KRYPTON_CONFIG in mapping:
            original=mapping[KRYPTON_CONFIG]
            plain(original)
            with original.open('rb') as stream:before=stream.read(MAX_CONFIG_BYTES+1)
            try:after=normalize_krypton_config(before)
            except ValueError as error:raise PackError(str(error)) from error
            if after!=before:
                mapping.pop(KRYPTON_CONFIG)
                gateway_overrides['overrides/'+KRYPTON_CONFIG]=after
                warning='Krypton 已在生成的客户端中使用存档入口支持的标准 ZLIB 压缩；原始整合包保持不变'
                warnings.append(warning);notify(warning)
        elif has_krypton(mapping):
            gateway_overrides['overrides/'+KRYPTON_CONFIG]=b'[compression]\nalgorithm = "ZLIB"\n'
            warning='Krypton 已在生成的客户端中配置存档入口支持的标准 ZLIB 压缩；原始整合包保持不变'
            warnings.append(warning);notify(warning)
    loader=[] if kind=='vanilla' else [{'id':kind+'-'+version,'primary':True}]
    manifest={'minecraft':{'version':mc,'modLoaders':loader},'manifestType':'minecraftModpack','manifestVersion':1,
              'name':analysis['name'],'version':analysis.get('version') or 'generated','author':'Ziwen Mu',
              'files':refs,'overrides':'overrides'}
    generated={'manifest.json':json.dumps(manifest,ensure_ascii=False,indent=2).encode('utf-8'),
        'overrides/README_导入说明.txt':('使用 CurseForge → Import → Import Profile .zip 选择本压缩包。\n'
            f'Minecraft {mc} / {kind} {version or ""}\n'
            '需登录 Minecraft Java 正版账号。多人游戏请使用网站显示的 Tailscale 地址和端口。\n'
            +('本包包含存档选择组件；加入服务器后先选择存档，再进入世界。\n' if selector else '')+
            '本包已校验结构、文件完整性及版本；尚未实际启动客户端或进行真人入服测试。\n'+'\n'.join(warnings)).encode('utf-8')}
    generated.update(gateway_overrides)
    if not mapping:generated['overrides/.pack-marker.txt']=b'Generated CurseForge client overrides\n'
    _write_zip(Path(destination),{'overrides/'+name:path for name,path in mapping.items()},generated)
    return _finish(Path(destination),analysis,'client',warnings)


def build_server_export(analysis,prepared,plan,destination,notify,port=None):
    mc,kind,version=_metadata(analysis)
    prepared=Path(prepared).resolve(strict=True)
    folders=set(CONTENT_FOLDERS)|{'libraries','versions'}
    mapping=dict(content_files(prepared,folders))
    for file in prepared.iterdir():
        plain(file)
        if file.is_file() and (file.suffix.lower()=='.jar' or file.name=='fabric-server-launcher.properties'):
            mapping[file.name]=file
    arguments=plan.get('arguments',plan.get('args'))
    if not isinstance(arguments,list) or not arguments:raise PackError('没有可移植服务端启动入口')
    for arg in arguments:
        if not isinstance(arg,str) or re.search(r'[\r\n"%&|<>^!]',arg) or re.search(r'[A-Za-z]:[\\/]',arg):raise PackError('服务端启动参数包含不可移植路径或字符')
        if arg.startswith('@'):safe_relative(arg[1:])
    command=' '.join('"'+arg+'"' if ' ' in arg else arg for arg in arguments)
    run='@echo off\r\nsetlocal\r\ncd /d "%~dp0"\r\njava -Xms256M -Xmx4G -Dfile.encoding=UTF-8 '+command+' nogui\r\nexit /b %ERRORLEVEL%\r\n'
    unix_args=[arg.replace('win_args.txt','unix_args.txt') if arg.startswith('@') and (prepared/arg[1:].replace('win_args.txt','unix_args.txt')).is_file() else arg.replace(';',':') for arg in arguments]
    shell='#!/bin/sh\ncd -- "$(dirname -- "$0")"\nexec java -Xms256M -Xmx4G -Dfile.encoding=UTF-8 '+' '.join(shlex.quote(arg) for arg in unix_args)+' nogui\n'
    generated={'run.bat':run.encode('utf-8'),'start.sh':shell.encode('utf-8'),'eula.txt':b'eula=false\n',
        'server.properties':f'online-mode=true\nenable-rcon=false\nrcon.password=\nserver-port={port or 25565}\n'.encode('ascii'),
        'README_开服说明.txt':(f'{analysis["name"]}\nMinecraft {mc} / {kind} {version or ""}\n需要 Java {plan.get("java_major",analysis.get("java_major"))}。\n'
            '阅读并接受 Minecraft EULA 后，将 eula.txt 改为 eula=true。\nWindows 使用 run.bat；macOS/Linux 使用 start.sh。\n'
            '停服后自动退出，无需按任意键。默认要求正版身份，下载包未携带网站主机的 RCON 密码、账户信息或世界存档。\n').encode('utf-8')}
    notify('正在压缩配套服务端下载包')
    _write_zip(Path(destination),mapping,generated)
    return _finish(Path(destination),analysis,'server')
