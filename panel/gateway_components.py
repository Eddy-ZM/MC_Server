"""Pinned, non-executing component selection for same-pack world gateways.

Only the adapter matrix below is supported. Candidate means provisionable, never
that a modpack has passed a real authenticated client login/switch test.
"""
from __future__ import annotations
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import threading
import urllib.parse
import urllib.request
import zipfile

from gateway_progress import ProgressReporter
from gateway_legacy_support import MIXIN, missing_mixin_artifact

USER_AGENT = 'MC_Server-Gateway/1.0 (https://github.com/Eddy-ZM/MC_Server)'
CLIENT_ROOT = Path(r'D:\MinecraftClientDownloads')
DEFAULT_CACHE = Path(r'D:\MinecraftGatewayCache')
OFFICIAL_HOSTS = frozenset({'fill-data.papermc.io','cdn.modrinth.com','github.com','release-assets.githubusercontent.com','repo.spongepowered.org'})
MAX_ARTIFACT = 128*1024**2
_LOCK = threading.RLock()


class ComponentError(ValueError):
    pass


def _plain(path, *, directory=None, existing=True):
    path=Path(path)
    if not path.is_absolute():raise ComponentError('组件路径必须为绝对路径')
    for item in (*reversed(path.parents),path):
        try:info=item.lstat()
        except FileNotFoundError:continue
        if stat.S_ISLNK(info.st_mode) or getattr(info,'st_file_attributes',0)&0x400:
            raise ComponentError('组件路径不能包含链接或重解析点')
        if item!=path and not stat.S_ISDIR(info.st_mode):raise ComponentError('组件父路径无效')
    if path.resolve(strict=existing)!=path:raise ComponentError('组件路径不能重定向')
    if existing:
        mode=path.stat().st_mode
        if directory is True and not stat.S_ISDIR(mode):raise ComponentError('组件位置不是目录')
        if directory is False and not stat.S_ISREG(mode):raise ComponentError('组件不是普通文件')
    return path


def _text(path, limit=1024**2):
    path=_plain(path,directory=False)
    if path.stat().st_size>limit:raise ComponentError('组件元数据过大')
    with path.open('rb') as stream:raw=stream.read(limit+1)
    if len(raw)>limit:raise ComponentError('组件元数据过大')
    return raw.decode('utf-8-sig')


def _jar_json(path, name):
    path=_plain(path,directory=False)
    with zipfile.ZipFile(path) as archive:
        info=archive.getinfo(name)
        if info.file_size>1024**2:raise ComponentError('运行时版本数据过大')
        return json.loads(archive.read(info).decode('utf-8-sig'))


def read_client_manifest(key, root=CLIENT_ROOT):
    if not re.fullmatch('[a-z0-9-]{1,40}',str(key)):raise ComponentError('服务器编号无效')
    root=_plain(root,directory=True)
    catalog=json.loads(_text(root/'catalog.json'))['packages']
    item=catalog.get(key)
    if not isinstance(item,dict):raise ComponentError('缺少对应客户端清单，无法交叉验证')
    filename=item.get('filename','')
    if not re.fullmatch('[A-Za-z0-9][A-Za-z0-9._-]{0,150}[.]zip',filename):raise ComponentError('客户端清单位置无效')
    return _jar_json(root/filename,'manifest.json')


def _client_facts(value):
    if not isinstance(value,dict):raise ComponentError('客户端版本信息无效')
    minecraft=value.get('minecraft')
    if isinstance(minecraft,dict):
        loaders=minecraft.get('modLoaders',[])
        chosen=next((item for item in loaders if isinstance(item,dict) and item.get('primary')),
                    loaders[0] if loaders else {})
        match=re.fullmatch(r'(forge|neoforge|fabric)-([0-9][A-Za-z0-9.+_-]{0,60})',chosen.get('id',''))
        if not match:raise ComponentError('客户端加载器未受支持')
        return minecraft.get('version'),*match.groups()
    return minecraft,value.get('loader_kind',value.get('loader')),value.get('loader_version')


def _java_major(path):
    # The owner-selected Java may use Jabba's version alias. Resolve that one
    # trusted executable first; data/artifact paths never get this exception.
    path=_plain(Path(path).resolve(strict=True),directory=False)
    release=path.parent.parent/'release'
    if not release.exists():return None
    text=_text(release,65536)
    match=re.search(r'^JAVA_VERSION="([0-9]+)(?:\.([0-9]+))?',text,re.M)
    if not match:return None
    return int(match[2]) if match[1]=='1' and match[2] else int(match[1])


def inspect_runtime(entry, client_manifest=None):
    """Infer only fixed library/JAR launch plans; never evaluate batch commands."""
    root=_plain(Path(entry['cwd']),directory=True)
    candidates=[]
    for kind,relative in [('neoforge','libraries/net/neoforged/neoforge'),('forge','libraries/net/minecraftforge/forge')]:
        parent=root/relative
        if not parent.exists():continue
        _plain(parent,directory=True)
        for index,folder in enumerate(parent.iterdir()):
            if index>=32:raise ComponentError('存在过多加载器版本，无法自动选择')
            if not folder.is_dir() or not (folder/'win_args.txt').is_file():continue
            _plain(folder,directory=True);_text(folder/'win_args.txt')
            if kind=='forge':
                match=re.fullmatch(r'((?:1|2[6-9])\.[0-9]+(?:\.[0-9]+)?)-([0-9][A-Za-z0-9.+_-]+)',folder.name)
                if not match:continue
                mc,version=match.groups()
            else:
                version=folder.name
                if not re.fullmatch(r'[0-9]+(?:\.[0-9]+){2,3}',version):continue
                bits=version.split('.')
                loader_mc='1.'+bits[0]+'.'+bits[1] if int(bits[0])<26 else '.'.join(bits[:3])
                mc=None
                if (root/'server.jar').is_file():
                    try:mc=_jar_json(root/'server.jar','version.json')['id']
                    except (KeyError,ValueError,zipfile.BadZipFile):pass
                if mc is None:
                    mc=loader_mc
                if mc!=loader_mc:raise ComponentError('服务端Minecraft元数据与实际NeoForge版本冲突')
            candidates.append({'minecraft':mc,'loader':kind,'loader_version':version,
                               'args':['@'+(folder/'win_args.txt').relative_to(root).as_posix()]})
    if not candidates:
        jars=[]
        for index,path in enumerate(root.iterdir()):
            if index>=20000:raise ComponentError('服务端目录条目过多')
            if not path.is_file():continue
            match=re.fullmatch(r'forge-((?:1|2[6-9])\.[0-9]+(?:\.[0-9]+)?)-([0-9.]+)(?:-(?:1\.[0-9]+(?:\.[0-9]+)?))?(?:-universal)?\.jar',path.name)
            if match:
                _plain(path,directory=False);jars.append({'minecraft':match[1],'loader':'forge','loader_version':match[2],'args':['-jar',path.name]})
        candidates.extend(jars)
    fabric=root/'fabric-server-launch.jar'
    if fabric.is_file():
        loaders=root/'libraries/net/fabricmc/fabric-loader';intermediaries=root/'libraries/net/fabricmc/intermediary'
        if loaders.exists() and intermediaries.exists():
            versions=[path.name for path in _plain(loaders,directory=True).iterdir() if path.is_dir()]
            games=[path.name for path in _plain(intermediaries,directory=True).iterdir() if path.is_dir()]
            if len(versions)==len(games)==1:
                _plain(fabric,directory=False)
                candidates.append({'minecraft':games[0],'loader':'fabric','loader_version':versions[0], 'args':['-jar',fabric.name]})
    if len(candidates)!=1:raise ComponentError('实际运行时缺失或存在多个启动版本，拒绝猜测')
    facts=candidates[0]
    if not re.fullmatch(r'(?:1|2[6-9])\.[0-9]+(?:\.[0-9]+)?',facts['minecraft'] or ''):raise ComponentError('实际Minecraft版本无效')
    if client_manifest is not None and tuple(facts[key] for key in ('minecraft','loader','loader_version'))!=_client_facts(client_manifest):
        raise ComponentError('客户端与实际服务端加载器版本不一致')
    mc=tuple(map(int,facts['minecraft'].split('.')))
    required=25 if mc[0]>=26 else 21 if mc>=(1,20,5) else 17 if mc>=(1,18) else 16 if mc>=(1,17) else 8
    actual=_java_major(entry['java'])
    if actual is not None and actual<required:raise ComponentError('配置Java版本不足以运行该服务端')
    facts.update(java_major=required,actual_java_major=actual,java=str(Path(entry['java']).resolve(strict=True)),runtime_verified=True,
                 client_crosschecked=client_manifest is not None)
    return facts


def _artifact(role, filename, url, sha256):
    return {'role':role,'filename':filename,'url':url,'sha256':sha256}


PROXY=_artifact('proxy','velocity-3.5.1-615.jar','https://fill-data.papermc.io/v1/objects/b4e3164df5377346854dc6cb9e6a78022b1946ff69e89676313f5f6f1c6f0fb3/velocity-3.5.1-615.jar','b4e3164df5377346854dc6cb9e6a78022b1946ff69e89676313f5f6f1c6f0fb3')
PCF=_artifact('backend_bridge','proxy-compatible-forge-1.3.1.jar','https://cdn.modrinth.com/data/vDyrHl8l/versions/qiZ49HIW/proxy-compatible-forge-1.3.1.jar','ea541aff6276970d98506965c8e71bd4ad7329452f631b2f45eb08edea425271')
AMBASSADOR=_artifact('proxy_bridge','Ambassador-Velocity-1.4.5-all.jar','https://cdn.modrinth.com/data/cOj6YqJM/versions/YeQbhgna/Ambassador-Velocity-1.4.5-all.jar','7c57a649c3948672cbef35a3baa8f73b046ac509ea8ffa6ee3008890d36f2c17')
NEO={
 '1.21.1':_artifact('backend_bridge','velocity-support-1.0.0-1.21.1.jar','https://cdn.modrinth.com/data/BIU6vvRc/versions/HSTSnkvv/velocity-support-1.0.0-1.21.1.jar','7cf71b7e406ca280055fa04e10e98a850e0f6ed3a9174d62e2723f3765121c35'),
 '26.1.2':_artifact('backend_bridge','velocity-support-1.0.0-26.1.2.jar','https://cdn.modrinth.com/data/BIU6vvRc/versions/VpKqk8Ln/velocity-support-1.0.0-26.1.2.jar','5e84756c8c108560522b48728b6abb719ca190cec9660cbbd2cf6122e410d110')}
LEGACY={mc:_artifact('backend_bridge','bungeeforge-'+mc+'.jar','https://github.com/caunt/BungeeForge/releases/download/v1.0.6/bungeeforge-'+mc+'.jar',digest)
        for mc,digest in [('1.7.10','635d04c43d279f5a648e1ae0b12abd7a2c30e7e9f4279b24a02d847ad5c25463'),('1.12.2','54ececa6c5971950b0a84823ed8f2047eccbaeab88cb181d3ceeb486408435b5')]}
FABRIC=_artifact('backend_bridge','FabricProxy-Lite-2.3.0.jar','https://cdn.modrinth.com/data/8dI2tmqs/versions/v2.3.0/FabricProxy-Lite-2.3.0.jar','d1b8026b8b9da6e70ef15f2e6e409e0d0b1ced6a78af4a77523cabfb56663341')
CROSSSTITCH=_artifact('backend_support','crossstitch-0.1.5.jar','https://cdn.modrinth.com/data/YkOyn1Pn/versions/0.1.5/crossstitch-0.1.5.jar','c26c37ccab2045ac595e51b9ad9186893a3f2b3be734ffd41c8dceed3a9ac181')
_PINNED={item['sha256']:item for item in [PROXY,PCF,AMBASSADOR,*NEO.values(),*LEGACY.values(),*MIXIN.values(),FABRIC,CROSSSTITCH]}


def plan_components(entry, client_manifest=None, cache=None):
    plan={'schema':1,'status':'blocked','adapter_id':None,'forwarding':None,'facts':None,
          'requirements':[],'disabled_mods':[],'reasons':[],'runtime_client_tested':False,'proxy_java_major':21}
    try:
        if entry.get('managed') is True:
            from gateway_isolation import validate_source
            try:validate_source(entry)
            except (ValueError,OSError) as error:
                raise ComponentError('导入服入口的 AppContainer 隔离运行及本地网络组件尚未就绪，请联系管理员') from error
        if client_manifest is None:client_manifest=read_client_manifest(entry['id'])
        facts=inspect_runtime(entry,client_manifest);plan['facts']=facts
        mc,loader=facts['minecraft'],facts['loader']
        if loader=='neoforge' and mc in NEO:
            plan.update(adapter_id='neoforge-modern-'+mc,forwarding='modern',backend_config='neoforge-secret-file')
            bridge=[NEO[mc]]
        elif loader=='forge' and mc=='1.20.1':
            plan.update(adapter_id='forge-modern-1.20.1',forwarding='modern',backend_config='pcf-toml')
            bridge=[PCF,AMBASSADOR]
        elif loader=='forge' and mc in LEGACY:
            plan.update(adapter_id='forge-legacy-'+mc,forwarding='legacy',backend_config='legacy-loopback')
            bridge=[LEGACY[mc]]
            support=missing_mixin_artifact(entry,facts)
            if support:bridge.append(support)
            plan['requirements'].append('旧版转发无MAC密钥校验，后台必须仅绑定127.0.0.1并由正版代理独占连接')
        elif loader=='fabric' and mc=='1.19.2':
            plan.update(adapter_id='fabric-modern-1.19.2',forwarding='modern',backend_config='fabric-toml')
            bridge=[FABRIC,CROSSSTITCH]
        else:raise ComponentError('该Minecraft与加载器组合尚无固定适配器')
        mods=_plain(Path(entry['cwd'])/'mods',directory=True)
        for index,path in enumerate(mods.iterdir()):
            if index>=20000:raise ComponentError('模组条目超过组件分析上限')
            if path.is_file() and path.suffix.lower()=='.jar':
                _plain(path,directory=False)
                name=path.name.lower()
                if name.startswith('better-compat'):
                    plan['disabled_mods'].append(path.name)
        plan.update(status='candidate',artifacts=[dict(item) for item in [PROXY,*bridge]],
                    launch_plan={'args':list(facts['args']),'java':facts['java']})
        plan['requirements'].extend(['入口保持online-mode=true','后台仅监听127.0.0.1','真实正版客户端登录与跨存档连接仍须验收'])
    except ComponentError as error:
        plan['reasons'].append(str(error))
    except (OSError,ValueError,KeyError,TypeError,zipfile.BadZipFile):
        # No raw OS errors, local paths, mod text or credentials reach the UI.
        plan['reasons'].append('运行时与客户端版本无法交叉验证，或该组合尚未适配；请检查组件诊断')
    return plan


def checked_url(url):
    if not isinstance(url,str) or any(ord(c)<33 or ord(c)==127 for c in url) or '\\' in url:raise ComponentError('组件下载地址无效')
    try:
        parts=urllib.parse.urlsplit(url)
        valid=parts.scheme=='https' and parts.hostname in OFFICIAL_HOSTS and not parts.username and not parts.password and parts.port in (None,443)
    except ValueError as error:raise ComponentError('组件下载地址无效') from error
    if not valid:
        raise ComponentError('组件下载仅允许固定官方源')
    return url


class _Redirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,request,fp,code,msg,headers,newurl):
        checked_url(newurl)
        return super().redirect_request(request,fp,code,msg,headers,newurl)


def fetch_component(artifact, cache, *, progress=None, component_label=''):
    pinned=_PINNED.get(artifact.get('sha256'))
    if pinned is None or any(artifact.get(key)!=pinned[key] for key in ('url','filename','role')):
        raise ComponentError('组件不在固定校验清单中')
    checked_url(pinned['url'])
    cache=_plain(Path(cache),existing=False);cache.mkdir(parents=True,exist_ok=True);_plain(cache,directory=True)
    path=cache/pinned['filename']
    def valid():
        _plain(path,existing=False)
        if not path.exists():return False
        _plain(path,directory=False)
        if not 0<path.stat().st_size<=MAX_ARTIFACT:return False
        with path.open('rb') as stream:return hashlib.file_digest(stream,'sha256').hexdigest()==pinned['sha256']
    reporter=ProgressReporter(progress)
    label=component_label or '入口组件'
    with _LOCK:
        reporter.emit('component_validation','正在校验'+label,force=True)
        cached=valid()
        if not cached:
            if shutil.disk_usage(cache).free<MAX_ARTIFACT*2:raise ComponentError('组件缓存磁盘空间不足')
            temporary=cache/(pinned['filename']+'.'+os.urandom(8).hex()+'.tmp')
            try:
                request=urllib.request.Request(pinned['url'],headers={'User-Agent':USER_AGENT})
                with urllib.request.build_opener(_Redirects()).open(request,timeout=60) as response,temporary.open('xb') as output:
                    checked_url(response.geturl());digest=hashlib.sha256();size=0
                    headers=getattr(response,'headers',None)
                    try:total=int(headers.get('Content-Length')) if headers is not None else None
                    except (TypeError,ValueError):total=None
                    if total is not None and not 0<total<=MAX_ARTIFACT:total=None
                    reporter.emit('downloading','正在下载'+label,completed=0,total=total,unit='bytes',force=True)
                    while chunk:=response.read(1024**2):
                        size+=len(chunk)
                        if size>MAX_ARTIFACT:raise ComponentError('组件超过下载大小上限')
                        digest.update(chunk);output.write(chunk)
                        if total is not None and size>total:total=None
                        if total is None or size<total:
                            reporter.emit('downloading','正在下载'+label,completed=size,total=total,unit='bytes')
                    output.flush();os.fsync(output.fileno())
                reporter.emit('component_validation','正在验证'+label+'的完整性',force=True)
                if digest.hexdigest()!=pinned['sha256']:raise ComponentError('组件完整性校验失败')
                with zipfile.ZipFile(temporary) as archive:
                    if 'META-INF/MANIFEST.MF' not in archive.namelist():raise ComponentError('组件不是有效JAR')
                temporary.replace(path)
            finally:temporary.unlink(missing_ok=True)
        size=path.stat().st_size
        reporter.emit('components',('已验证缓存中的' if cached else '已下载并验证')+label,
                      completed=size,total=size,unit='bytes',force=True,finished=True)
        return dict(pinned,path=str(path))


def provision(plan, cache=DEFAULT_CACHE, notify=None, *, progress=None):
    if plan.get('status')!='candidate':raise ComponentError('该服务器尚不能准备入口组件')
    notify=notify or (lambda text:None)
    artifacts=[]
    reporter=ProgressReporter(progress)
    count=len(plan['artifacts'])+1
    for index,item in enumerate(plan['artifacts'],1):
        notify('校验入口组件 '+item['filename'])
        label='组件 '+str(index)+'/'+str(count)+'（'+item['filename']+'）'
        artifacts.append(fetch_component(item,cache,progress=progress,component_label=label))
    selector=Path(__file__).resolve().parent/'gateway-selector.jar'
    selector_manifest=selector.with_suffix('.json')
    if not selector.is_file() or not selector_manifest.is_file():raise ComponentError('存档选择组件尚未构建')
    metadata=json.loads(_text(selector_manifest))
    reporter.emit('component_validation','正在校验存档选择组件 '+str(count)+'/'+str(count),force=True)
    digest=hashlib.sha256(_plain(selector,directory=False).read_bytes()).hexdigest()
    if metadata.get('sha256')!=digest or metadata.get('protocol')!=1:raise ComponentError('存档选择组件校验失败')
    artifacts.append({'role':'selector','path':str(selector),'filename':'gateway-selector.jar','sha256':digest})
    reporter.emit('components','全部入口组件已完成校验',completed=count,total=count,unit='items',force=True,finished=True)
    return dict(plan,artifacts=artifacts,status='provisioned')


def instance_components(plan, provisioned, forwarding_secret):
    if (plan.get('status')!='candidate' or provisioned.get('status')!='provisioned' or
            plan.get('adapter_id')!=provisioned.get('adapter_id')):raise ComponentError('入口组件计划不匹配')
    if not isinstance(forwarding_secret,str) or not re.fullmatch('[a-f0-9]{64}',forwarding_secret):raise ComponentError('转发密钥格式无效')
    files={}
    if plan['backend_config']=='neoforge-secret-file':files['forwarding.secret']=forwarding_secret+'\n'
    elif plan['backend_config']=='pcf-toml':
        files['config/proxy-compatible-forge.toml']='[forwarding]\nenabled=true\nmode="MODERN"\nsecret="'+forwarding_secret+'"\napprovedProxyHosts=["127.0.0.1"]\n[crossStitch]\nenabled=true\n'
    elif plan['backend_config']=='fabric-toml':
        files['config/FabricProxy-Lite.toml']='hackOnlineMode=true\nhackEarlySend=false\nhackMessageChain=true\nsecret="'+forwarding_secret+'"\n'
    mods=[dict(item) for item in provisioned['artifacts'] if item['role'] in {'backend_bridge','backend_support'}]
    return {'adapter_id':plan['adapter_id'],'forwarding':plan['forwarding'],'forwarding_secret':forwarding_secret,
            'backend_mods':mods,'backend_files':files,'disabled_mods':list(plan['disabled_mods']),
            'launch_plan':dict(plan['launch_plan']),'facts':dict(plan['facts'])}
