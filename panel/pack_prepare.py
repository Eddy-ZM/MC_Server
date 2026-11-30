"""Prepare uploaded modpacks using fixed launch plans and trusted loader runtimes."""
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import threading
import time
import urllib.parse
import urllib.request
import zipfile

from pack_analysis import PackError, inspect_mods, _archive_path
from bundled_mods import content_sources, resolve_references, matches_file
from pack_compatibility import apply_server_fixes

OFFICIAL_HOSTS = {'piston-meta.mojang.com','piston-data.mojang.com','launchermeta.mojang.com',
                  'launcher.mojang.com','libraries.minecraft.net','resources.download.minecraft.net',
                  'maven.minecraftforge.net','files.minecraftforge.net','maven.neoforged.net',
                  'maven.fabricmc.net','meta.fabricmc.net','maven.quiltmc.org',
                  'api.modrinth.com','cdn.modrinth.com','api.curseforge.com',
                  'mediafilez.forgecdn.net','media.forgecdn.net','edge.forgecdn.net'}
CURSEFORGE_AUTH_HOSTS = {'api.curseforge.com','mediafilez.forgecdn.net',
                         'media.forgecdn.net','edge.forgecdn.net'}
_runtime_lock = threading.RLock()


def checked_url(url):
    if not isinstance(url,str) or any(ord(char)<33 or ord(char)==127 for char in url) or '\\' in url:
        raise PackError('下载地址不属于支持的官方文件源')
    try:
        parsed=urllib.parse.urlsplit(url)
        valid=parsed.scheme=='https' and parsed.hostname in OFFICIAL_HOSTS and not parsed.username and not parsed.password and parsed.port in (None,443)
    except ValueError:
        valid=False
    if not valid:
        raise PackError('下载地址不属于支持的官方文件源')
    return url


class OfficialRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,request,fp,code,msg,headers,newurl):
        checked_url(newurl)
        redirected=super().redirect_request(request,fp,code,msg,headers,newurl)
        if redirected is not None:
            # urllib copies ordinary headers across hosts. Keep credentials
            # only between exact, trusted CurseForge API/CDN endpoints.
            key=request.get_header('X-api-key')
            for name in list(redirected.headers):
                if name.lower()=='x-api-key':redirected.remove_header(name)
            if (key and urllib.parse.urlsplit(request.full_url).hostname in CURSEFORGE_AUTH_HOSTS
                    and urllib.parse.urlsplit(newurl).hostname in CURSEFORGE_AUTH_HOSTS):
                redirected.add_header('x-api-key',key)
        return redirected


def fetch(url,destination,hashes=None,max_size=2*1024**3,*,curseforge_api_key=''):
    checked_url(url)
    destination=Path(destination)
    verified_hashes={}
    if hashes:
        if not isinstance(hashes,dict):raise PackError('依赖文件校验和格式无效')
        for kind,digest in hashes.items():
            if kind not in {'sha1','sha256','sha512'}:continue
            length={'sha1':40,'sha256':64,'sha512':128}[kind]
            if not isinstance(digest,str) or not re.fullmatch('[a-fA-F0-9]{'+str(length)+'}',digest):
                raise PackError('依赖文件校验和格式无效')
            verified_hashes[kind]=digest
        if not verified_hashes:raise PackError('依赖文件缺少受支持的完整性校验和')
    if max_size<=0:raise PackError('下载大小上限无效')
    destination.parent.mkdir(parents=True,exist_ok=True)
    if destination.is_symlink() or destination.parent.resolve()!=destination.parent.absolute():
        raise PackError('下载缓存位置不可使用重解析路径')
    if destination.exists() and getattr(destination.lstat(),'st_file_attributes',0)&0x400:
        raise PackError('下载缓存位置不可使用重解析路径')
    def valid():
        if not destination.is_file():return False
        if verified_hashes:
            for kind,digest in verified_hashes.items():
                with destination.open('rb') as source:
                    if hashlib.file_digest(source,kind).hexdigest().lower()!=str(digest).lower():return False
        return 0<destination.stat().st_size<=max_size
    if valid():return destination
    if shutil.disk_usage(destination.parent).free < 32*1024**3:
        raise PackError('主机缓存空间不足，已停止下载依赖')
    opener=urllib.request.build_opener(OfficialRedirects())
    temporary=destination.with_name(destination.name+'.download')
    if temporary.is_symlink() or temporary.exists() and getattr(temporary.lstat(),'st_file_attributes',0)&0x400:
        raise PackError('下载临时文件不可使用重解析路径')
    request=urllib.request.Request(url,headers={'User-Agent':'MinecraftStartPanel/2.0 (private modpack import)'})
    if curseforge_api_key and urllib.parse.urlsplit(url).hostname in CURSEFORGE_AUTH_HOSTS:
        request.add_header('x-api-key',curseforge_api_key)
    try:
        with opener.open(request,timeout=60) as response,temporary.open('wb') as output:
            final_url=response.geturl() if hasattr(response,'geturl') else url
            checked_url(final_url)
            size=0
            while chunk:=response.read(1024*1024):
                size+=len(chunk)
                if size>max_size:raise PackError('依赖文件超过允许大小')
                if size%(16*1024**2)<1024**2 and shutil.disk_usage(destination.parent).free<30*1024**3:
                    raise PackError('主机剩余空间不足，已停止下载依赖')
                output.write(chunk)
        temporary.replace(destination)
        if not valid():
            destination.unlink(missing_ok=True)
            raise PackError('依赖文件校验失败，请重新导入')
        return destination
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


def fetch_json(url,cache):
    name=hashlib.sha256(url.encode()).hexdigest()+'.json'
    return json.loads(fetch(url,Path(cache)/name,max_size=16*1024**2).read_text('utf-8'))


def safe_relative(value,allow_root=False):
    if allow_root and value=='.':return Path('.')
    if not isinstance(value,str):raise PackError('整合包中存在不允许的相对路径')
    path=_archive_path(value)
    return Path(*path.parts)


def select_java(major):
    major=int(major)
    home=Path.home()
    options={8:[Path(r'C:\Program Files\Java\jre1.8.0_513\bin\java.exe')],
             17:[home/'.jabba/jdk/temurin@17.0/bin/java.exe'],
             21:[Path(r'C:\Program Files\Java\jdk-21.0.10\bin\java.exe')],
             25:[home/'.jabba/jdk/temurin@25.0/bin/java.exe']}
    configured=os.environ.get('JAVA'+str(major)+'_HOME')
    if configured:options.setdefault(major,[]).insert(0,Path(configured)/'bin/java.exe')
    for path in options.get(major,[]):
        if Path(path).is_file():return Path(path)
    raise PackError('当前主机未安装此版本需要的 Java '+str(major))


def minecraft_metadata(version,cache):
    if not re.fullmatch(r'[0-9][A-Za-z0-9._-]{0,45}',version):
        raise PackError('Minecraft 版本号不受支持')
    manifest=fetch_json('https://piston-meta.mojang.com/mc/game/version_manifest_v2.json',cache)
    entry=next((entry for entry in manifest['versions'] if entry['id']==version),None)
    if entry is None:raise PackError('无法找到此 Minecraft 版本的官方服务端')
    path=fetch(entry['url'],Path(cache)/('mc-'+version+'.json'),{'sha1':entry['sha1']} if entry.get('sha1') else None,max_size=16*1024**2)
    return json.loads(path.read_text('utf-8'))


def install_official_runtime(analysis,cache,java,notify):
    """Only official installers run here, in an empty cache with no uploaded code."""
    kind=analysis['loader_kind']
    version=analysis.get('loader_version') or ''
    mc=analysis['minecraft']
    if kind not in {'vanilla','forge','neoforge','fabric','quilt'} or not re.fullmatch(r'[0-9][A-Za-z0-9._-]{0,45}',mc):
        raise PackError('加载器或 Minecraft 版本无效')
    if not re.fullmatch(r'[A-Za-z0-9._+-]{1,60}',version or 'vanilla'):
        raise PackError('加载器版本号不受支持')
    cache=Path(cache)
    runtime=cache/'runtimes'/(kind+'-'+mc+'-'+(version or 'vanilla'))
    ready=runtime/'trusted-runtime.json'
    with _runtime_lock:
        if ready.is_file():
            return runtime,json.loads(ready.read_text('utf-8'))
        if runtime.exists():
            if not runtime.resolve().is_relative_to((cache/'runtimes').resolve()):raise PackError('缓存路径无效')
            shutil.rmtree(runtime)
        runtime.mkdir(parents=True)
        metadata=minecraft_metadata(mc,cache/'metadata')
        download=metadata.get('downloads',{}).get('server')
        if not download:raise PackError('该 Minecraft 版本没有官方 Java 服务端')
        fetched=fetch(download['url'],cache/'artifacts'/(download['sha1']+'.jar'),{'sha1':download['sha1']})
        if kind=='vanilla':
            shutil.copy2(fetched,runtime/'server.jar')
            plan={'args':['-jar','server.jar'],'minecraft':mc,'kind':kind,'version':version}
        elif kind in {'forge','neoforge'}:
            if kind=='forge':
                full=mc+'-'+version
                url=f'https://maven.minecraftforge.net/net/minecraftforge/forge/{full}/forge-{full}-installer.jar'
            else:
                url=f'https://maven.neoforged.net/releases/net/neoforged/neoforge/{version}/neoforge-{version}-installer.jar'
            notify('正在安装官方 '+kind+' '+version+'，首次准备可能需要几分钟')
            installer=fetch(url,cache/'installers'/(kind+'-'+mc+'-'+version+'.jar'))
            # The installer directory contains only a downloaded, official loader.
            # Uploaded scripts/JARs never enter this trusted bootstrap phase.
            log=runtime/'installer.log'
            env={key:value for key,value in os.environ.items() if key.upper() not in {'JAVA_TOOL_OPTIONS','_JAVA_OPTIONS','JDK_JAVA_OPTIONS','CLASSPATH','CURSEFORGE_API_KEY'}}
            with log.open('wb') as output:
                process=subprocess.Popen([str(java),'-Djava.awt.headless=true','-jar',str(installer),'--installServer'],
                                         cwd=runtime,env=env,stdin=subprocess.DEVNULL,stdout=output,stderr=subprocess.STDOUT,
                                         creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                try:code=process.wait(timeout=1200)
                except subprocess.TimeoutExpired:
                    process.kill();process.wait()
                    raise PackError('官方加载器安装超时，请稍后重试')
            if code!=0:raise PackError('官方加载器安装失败；请检查任务的准备日志')
            candidates=list((runtime/'libraries').glob('net/*/forge/*/win_args.txt'))+list((runtime/'libraries').glob('net/neoforged/neoforge/*/win_args.txt'))
            if candidates:
                if len(candidates)!=1:raise PackError('无法确定唯一的服务端加载器入口')
                plan={'args':['@'+candidates[0].relative_to(runtime).as_posix()],'minecraft':mc,'kind':kind,'version':version}
            else:
                candidates=[p for p in runtime.glob('*.jar') if 'installer' not in p.name.lower() and ('forge' in p.name.lower() or 'neoforge' in p.name.lower())]
                if len(candidates)!=1:raise PackError('加载器未生成可使用的服务端入口')
                plan={'args':['-jar',candidates[0].name],'minecraft':mc,'kind':kind,'version':version}
        elif kind=='fabric':
            loaders=fetch_json(f'https://meta.fabricmc.net/v2/versions/loader/{urllib.parse.quote(mc)}/{urllib.parse.quote(version)}/server/json',cache/'metadata')
            # Build a fixed official classpath; do not run the uploaded launcher.
            shutil.copy2(fetched,runtime/'server.jar')
            jars=[]
            for library in loaders.get('libraries',[]):
                parts=library['name'].split(':')
                if len(parts)<3:raise PackError('Fabric 依赖元数据无效')
                group,artifact,ver=parts[:3]
                relative=Path(*group.split('.'))/artifact/ver/(artifact+'-'+ver+'.jar')
                url=library.get('url','https://maven.fabricmc.net/').rstrip('/')+'/'+relative.as_posix()
                file=fetch(url,runtime/'libraries'/relative)
                jars.append(file.relative_to(runtime).as_posix())
            main=loaders.get('mainClass')
            if isinstance(main,dict):main=main.get('server')
            if not isinstance(main,str) or not re.fullmatch('[A-Za-z0-9_.$]+',main):raise PackError('Fabric 服务端入口无效')
            plan={'args':['-Dfabric.gameJarPath=server.jar','-cp',';'.join(jars),main],
                  'minecraft':mc,'kind':kind,'version':version}
        else:
            raise PackError('暂不支持自动准备此加载器，请上传 Forge、NeoForge、Fabric 或原版整合包')
        ready.write_text(json.dumps(plan,indent=2),'utf-8')
        return runtime,plan


CONTENT_FOLDERS={'mods','config','defaultconfigs','scripts','kubejs','resources','resourcepacks','datapacks','data',
                 'global_packs','openloader','structures','patchouli_books','packmenu','fancymenu_data','emotes',
                 'tacz','tlm_custom_pack','DLC','quests_structures','skyblockbuilder','bendspacks','liteconfig','imcScripts','template'}
PRIVATE_FOLDERS={'saves','logs','crash-reports','screenshots','backups','backup','cache','.cache','journeymap','xaero','playerdata','players','stats','accounts','essential'}
PRIVATE_NAMES=re.compile(r'(?i)(?:^|[._-])(?:accounts?|sessions?|credentials?|tokens?|auth|secrets?|passwords?|usercache|usernamecache|servers|command_history)(?:[._-]|$)')
FORBIDDEN_SUFFIXES={'.bat','.cmd','.ps1','.exe','.dll','.so','.log','.bak','.old','.sqlite','.sqlite3','.db','.lnk','.url'}


def _ordinary_path(path):
    if path.is_symlink() or getattr(path.lstat(),'st_file_attributes',0)&0x400:
        raise PackError('整合包内容不能包含符号链接或重解析点')


def _content_allowed(relative):
    return (not any(part.lower() in PRIVATE_FOLDERS or part.startswith('.') for part in relative.parts)
            and not PRIVATE_NAMES.search(relative.name) and relative.suffix.lower() not in FORBIDDEN_SUFFIXES)


def copy_content(source,destination):
    source,destination=Path(source),Path(destination)
    _ordinary_path(source)
    if source.resolve()!=source.absolute() or destination.resolve()!=destination.absolute():
        raise PackError('整合包工作目录不能经过重解析路径')
    if destination.exists():
        _ordinary_path(destination)
        for parent,directories,files in os.walk(destination,followlinks=False):
            for name in directories+files:_ordinary_path(Path(parent)/name)
    for top in source.iterdir():
        if not top.is_dir() or top.name not in CONTENT_FOLDERS:continue
        _ordinary_path(top)
        def ignore(directory,names):
            for name in names:_ordinary_path(Path(directory)/name)
            return [name for name in names if not _content_allowed((Path(directory)/name).relative_to(source))]
        shutil.copytree(top,destination/top.name,dirs_exist_ok=True,ignore=ignore)
    # Original properties can contain arbitrary resource-pack URLs/credentials;
    # server properties are generated by the trusted importer instead.


def materialize_manifest(analysis,extracted,destination,cache,notify):
    downloads=analysis.get('downloads') or []
    for index,item in enumerate(downloads,1):
        env=item.get('env') or {}
        if item.get('server',env.get('server'))=='unsupported':continue
        relative=safe_relative(item.get('path',''))
        if not relative.parts or relative.parts[0] not in CONTENT_FOLDERS or not _content_allowed(relative):continue
        urls=item.get('downloads') or ([item['url']] if item.get('url') else [])
        hashes=item.get('hashes') or {}
        if not hashes:raise PackError('模组清单中的文件缺少完整性校验信息')
        target=Path(destination)/relative
        if matches_file(target,hashes):
            notify(f'使用包内已有清单文件 {relative.as_posix()}')
            continue
        notify(f'正在获取清单文件 {index}/{len(downloads)}')
        failures=[]
        for url in urls:
            try:
                key=hashlib.sha256(json.dumps(hashes,sort_keys=True).encode()).hexdigest()
                fetched=fetch(url,Path(cache)/'mod-files'/(key+relative.suffix),hashes)
                target=Path(destination)/relative
                target.parent.mkdir(parents=True,exist_ok=True)
                shutil.copy2(fetched,target)
                break
            except Exception as error:failures.append(type(error).__name__)
        else:raise PackError('无法获取清单中的模组文件 '+relative.name)
    files={path.relative_to(destination).as_posix():path for path in (Path(destination)/'mods').rglob('*') if path.is_file()}
    if analysis.get('references'):notify('正在核对包内模组与 CurseForge 清单…')
    local=resolve_references(analysis,extracted,files)
    for warning in local['warnings']:notify(warning)
    if local['bundled']:notify(f'已使用包内模组：{local["bundled"]} 项，无需重复下载')
    references=local['missing']
    if references:
        key=os.environ.get('CURSEFORGE_API_KEY','')
        if not key:
            credential=Path(__file__).parent/'curseforge-api-key.txt'
            if credential.is_file():
                if credential.stat().st_size>4096:raise PackError('CurseForge API 配置无效')
                key=credential.read_text('utf-8-sig').strip()
        if not key:
            raise PackError(f'已检查包内模组，仍有 {len(references)} 项 CurseForge 清单文件缺失或无法核对，且主机未配置 CurseForge API；请上传包含对应 mods 和安装记录的完整客户端，或配置 API 后重试')
        opener=urllib.request.build_opener(OfficialRedirects())
        for index,item in enumerate(references,1):
            project=int(item.get('project_id',item.get('projectID',0)));file_id=int(item.get('file_id',item.get('fileID',0)))
            if project<=0 or file_id<=0:raise PackError('CurseForge 模组编号无效')
            request=urllib.request.Request(f'https://api.curseforge.com/v1/mods/{project}/files/{file_id}',headers={'x-api-key':key,'User-Agent':'MinecraftStartPanel/2.0'})
            with opener.open(request,timeout=30) as response:
                raw=response.read(4*1024*1024+1)
            if len(raw)>4*1024*1024:raise PackError('模组下载元数据过大')
            meta=json.loads(raw)['data']
            filename=safe_relative(meta['fileName']).name
            if filename!=meta['fileName'] or not filename.lower().endswith('.jar'):raise PackError('模组清单文件名无效')
            hashes={'sha1':h['value'] for h in meta['hashes'] if h['algo']==1}
            if not hashes:raise PackError('CurseForge 模组缺少可验证的 SHA-1 校验和')
            target=Path(destination)/'mods'/filename
            if matches_file(target,hashes,meta.get('fileLength'),jar=True):
                notify('使用包内已有 CurseForge 模组 '+filename)
                continue
            if not meta.get('downloadUrl'):
                raise PackError('该 CurseForge 模组未提供第三方下载地址；请从作者页面下载对应文件并放入完整客户端后重试')
            notify(f'正在获取 CurseForge 模组 {index}/{len(references)}')
            artifact=fetch(meta['downloadUrl'],Path(cache)/'mod-files'/f'cf-{project}-{file_id}.jar',hashes,curseforge_api_key=key)
            (Path(destination)/'mods').mkdir(exist_ok=True)
            shutil.copy2(artifact,Path(destination)/'mods'/filename)


def prepare_pack(analysis,extracted,destination,cache,notify):
    if not analysis.get('can_prepare'):raise PackError('；'.join(analysis.get('issues') or ['无法自动准备此整合包']))
    java=select_java(analysis['java_major'])
    runtime,plan=install_official_runtime(analysis,cache,java,notify)
    destination=Path(destination)
    destination.mkdir(parents=True,exist_ok=False)
    shutil.copytree(runtime,destination,dirs_exist_ok=True,ignore=shutil.ignore_patterns('installer.log','trusted-runtime.json'))
    for source in content_sources(analysis,extracted):
        copy_content(source,destination)
    # Modrinth's client-overrides are deliberately ignored for server generation.
    manifest_root=Path(extracted)/safe_relative(analysis.get('root_relative') or '.',allow_root=True)
    if (manifest_root/'modrinth.index.json').is_file():
        server_overrides=manifest_root/'server-overrides'
        if server_overrides.is_dir():copy_content(server_overrides,destination)
    materialize_manifest(analysis,extracted,destination,cache,notify)
    fixes=apply_server_fixes(analysis,destination,cache,notify)
    mods=inspect_mods(destination)
    removed=[]
    for value in mods.get('server_excluded',mods.get('client_only',[])):
        if isinstance(value,dict):value=value.get('path','')
        relative=safe_relative(value)
        file=destination/relative
        if relative.parts[0]!='mods' or not file.is_file():raise PackError('客户端模组分析结果包含无效路径')
        file.unlink()
        removed.append(relative.as_posix())
    (destination/'eula.txt').write_text('eula=true\n','ascii')
    return {'java':str(java),'java_major':analysis['java_major'],'arguments':plan['args'],
            'removed_client_mods':removed,'compatibility_fixes':fixes,'warnings':mods.get('warnings',[])+fixes}
