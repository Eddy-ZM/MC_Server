"""Bounded Modrinth dependency resolution, never an arbitrary JAR installer.

API contract verified against the official Modrinth documentation:
https://docs.modrinth.com/api/operations/searchprojects/
https://docs.modrinth.com/api/operations/getprojectversions/
The returned artifact is private input for a separate transactional installer.
"""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import threading
import tomllib
import urllib.error
import urllib.parse
import urllib.request
import zipfile

from gateway_progress import ProgressReporter
from gateway_security import GatewayError, plain

API='https://api.modrinth.com/v2'
USER_AGENT='Eddy-ZM/MC_Server/1.0 (https://github.com/Eddy-ZM/MC_Server)'
MAX_PROJECTS=3
MAX_VERSIONS=5
MAX_DOWNLOADS=5
MAX_JSON=2*1024**2
MAX_METADATA=1024**2
MAX_ARTIFACT=128*1024**2
_LOCK=threading.RLock()
_ID=re.compile(r'[A-Za-z][A-Za-z0-9_.-]{0,63}')
_API_ID=re.compile(r'[A-Za-z0-9]{1,64}')
_NUMERIC=re.compile(r'[0-9]{1,9}(?:[.][0-9]{1,9}){0,7}(?:[+][A-Za-z0-9_.-]{1,40})?')
_SERVER_ENV={'client_and_server','client_only_server_optional','server_only',
             'server_only_client_optional','dedicated_server_only','client_or_server','client_or_server_prefers_both'}


class DependencyResolutionError(ValueError):
    def __init__(self,message,code='dependency_resolution_failed'):
        super().__init__(message);self.code=code


class _CandidateMismatch(Exception):
    pass


class _IdentityMismatch(_CandidateMismatch):
    pass


class _NoModMetadata(_CandidateMismatch):
    pass


def _version(value):
    if not isinstance(value,str) or not _NUMERIC.fullmatch(value):raise DependencyResolutionError('依赖版本格式无法可靠比较，未自动下载')
    values=[int(part) for part in value.split('+',1)[0].split('.')]
    while len(values)>1 and values[-1]==0:values.pop()
    return tuple(values)


def _compare(left,right):
    count=max(len(left),len(right));left=left+(0,)*(count-len(left));right=right+(0,)*(count-len(right))
    return (left>right)-(left<right)


def version_predicate(requirement):
    """Accept only understood numeric Maven ranges/exact/comparator clauses."""
    if not isinstance(requirement,str) or not 1<=len(requirement)<=128:raise DependencyResolutionError('缺少可靠的依赖版本范围，未自动下载')
    value=requirement.strip()
    words=re.fullmatch(r'('+_NUMERIC.pattern+r')\s+(?:or (?:above|later|newer)|and above)',value)
    if words:value='>='+words[1]
    clauses=[]
    if value.startswith(('[','(')):
        if value.startswith('[') and value.endswith(']') and ',' not in value:
            clauses=[('==',_version(value[1:-1].strip()))]
        else:
            match=re.fullmatch(r'([\[(])([^,]*),([^,]*)([\])])',value)
            if not match or not (match[2].strip() or match[3].strip()):raise DependencyResolutionError('依赖版本范围暂不支持自动比较，未自动下载')
            if match[2].strip():clauses.append(('>=' if match[1]=='[' else '>',_version(match[2].strip())))
            if match[3].strip():clauses.append(('<=' if match[4]==']' else '<',_version(match[3].strip())))
    elif _NUMERIC.fullmatch(value):clauses=[('==',_version(value))]
    else:
        pattern=re.compile(r'\s*(>=|<=|==|>|<|=)\s*('+_NUMERIC.pattern+r')')
        position=0
        while position<len(value):
            match=pattern.match(value,position)
            if match is None or len(clauses)>=4:raise DependencyResolutionError('依赖版本范围暂不支持自动比较，未自动下载')
            clauses.append(('==' if match[1]=='=' else match[1],_version(match[2])));position=match.end()
    def matches(version):
        try:observed=_version(version)
        except DependencyResolutionError:return False
        comparisons={'==':lambda n:n==0,'>=':lambda n:n>=0,'<=':lambda n:n<=0,'>':lambda n:n>0,'<':lambda n:n<0}
        return bool(clauses) and all(comparisons[operator](_compare(observed,bound)) for operator,bound in clauses)
    return matches


def _url(value,host):
    if not isinstance(value,str) or len(value)>2048 or any(ord(char)<33 or ord(char)==127 for char in value) or '\\' in value:
        raise DependencyResolutionError('依赖来源地址无效')
    try:
        parts=urllib.parse.urlsplit(value)
        valid=parts.scheme=='https' and parts.hostname==host and parts.port in (None,443) and not parts.username and not parts.password and not parts.fragment
    except ValueError:valid=False
    if not valid:raise DependencyResolutionError('依赖来源不在官方 API 或下载域名中')
    return value


class _Redirects(urllib.request.HTTPRedirectHandler):
    max_redirections=3
    max_repeats=1
    def __init__(self,host):super().__init__();self.host=host
    def redirect_request(self,request,fp,code,msg,headers,newurl):
        _url(newurl,self.host)
        return super().redirect_request(request,fp,code,msg,headers,newurl)


def _open(url,host):
    _url(url,host)
    request=urllib.request.Request(url,headers={'User-Agent':USER_AGENT,'Accept':'application/json' if host=='api.modrinth.com' else 'application/java-archive'})
    return urllib.request.build_opener(urllib.request.ProxyHandler({}),_Redirects(host)).open(request,timeout=30)


def _json(path,query=None,*,not_found=False):
    url=API+path+('?' + urllib.parse.urlencode(query) if query else '')
    try:
        with _open(url,'api.modrinth.com') as response:
            _url(response.geturl(),'api.modrinth.com');raw=response.read(MAX_JSON+1)
        if len(raw)>MAX_JSON:raise DependencyResolutionError('官方依赖清单超过处理上限')
        return json.loads(raw.decode('utf-8'))
    except urllib.error.HTTPError as error:
        if error.code==404 and not_found:return None
        raise DependencyResolutionError('官方依赖查询暂不可用，未修改服务器') from None
    except (OSError,ValueError,UnicodeError,TypeError,RecursionError) as error:
        if isinstance(error,DependencyResolutionError):raise
        raise DependencyResolutionError('官方依赖清单无法可靠读取，未修改服务器') from None


def _server(value,*,project=False,fallback=False):
    side=value.get('server_side')
    if side not in {None,'required','optional','unknown'}:return False
    environment=value.get('environment')
    if environment is not None:
        values=environment if project and isinstance(environment,list) else [environment]
        if any(not isinstance(item,str) for item in values):return False
        if any(item in _SERVER_ENV for item in values):return True
        if any(item!='unknown' for item in values):return False
    # Existing v2 listings have been migrated to environment="unknown" while
    # retaining an explicit server_side. That is not a client-only declaration.
    return side in {'required','optional'} or fallback


def _supports(value,key,expected):
    items=value.get(key)
    return isinstance(items,list) and len(items)<=1000 and all(isinstance(item,str) for item in items) and expected in items


def _member(archive,name):
    try:info=archive.getinfo(name)
    except KeyError:return None
    if info.file_size>MAX_METADATA or info.compress_size>MAX_METADATA or info.flag_bits&1:raise _CandidateMismatch()
    with archive.open(info) as stream:raw=stream.read(MAX_METADATA+1)
    if len(raw)>MAX_METADATA:raise _CandidateMismatch()
    return raw.decode('utf-8-sig')


def _minecraft_matches(value,minecraft):
    if value=='*':return True
    if not isinstance(value,str) or len(value)>128:return False
    wildcard=re.fullmatch(r'([0-9]+(?:[.][0-9]+)*)[.](?:x|\*)',value)
    if wildcard:return minecraft.startswith(wildcard[1]+'.') or minecraft==wildcard[1]
    try:return version_predicate(value)(minecraft)
    except DependencyResolutionError:return False


def _jar_version(path,mod_id,loader,matches,*,minecraft=None):
    try:
        with zipfile.ZipFile(path) as archive:
            names=archive.namelist()
            if len(names)>100000 or len(set(names))!=len(names):raise _CandidateMismatch()
            manifest=_member(archive,'META-INF/MANIFEST.MF') or ''
            def declared(value):
                if value=='${file.jarVersion}':
                    value=next((line.split(':',1)[1].strip() for line in manifest.splitlines() if line.lower().startswith('implementation-version:')),'')
                if not isinstance(value,str) or not matches(value):raise _CandidateMismatch()
                return value
            if loader=='fabric':
                raw=_member(archive,'fabric.mod.json')
                if raw is None:raise _CandidateMismatch()
                meta=json.loads(raw)
                if not isinstance(meta,dict) or meta.get('environment','*') not in {'*','server'}:raise _CandidateMismatch()
                if meta.get('id')!=mod_id:raise _IdentityMismatch()
                depends=meta.get('depends',{})
                if not isinstance(depends,dict):raise _CandidateMismatch()
                if minecraft is not None and 'minecraft' in depends and not _minecraft_matches(depends['minecraft'],minecraft):raise _CandidateMismatch()
                return declared(meta.get('version'))
            if loader not in {'forge','neoforge'}:raise _CandidateMismatch()
            raw=_member(archive,'META-INF/neoforge.mods.toml') if loader=='neoforge' else None
            raw=raw or _member(archive,'META-INF/mods.toml')
            if raw:
                meta=tomllib.loads(raw)
                if meta.get('modLoader') not in {'javafml','lowcodefml'} or meta.get('clientSideOnly') is True:raise _CandidateMismatch()
                mods=meta.get('mods')
                if not isinstance(mods,list) or len(mods)>100:raise _CandidateMismatch()
                found=[item for item in mods if isinstance(item,dict) and item.get('modId')==mod_id]
                dependencies=meta.get('dependencies',{})
                if not isinstance(dependencies,dict):raise _CandidateMismatch()
                own=dependencies.get(mod_id,[])
                if not isinstance(own,list) or len(own)>100:raise _CandidateMismatch()
                for dependency in own:
                    if not isinstance(dependency,dict):raise _CandidateMismatch()
                    identity=dependency.get('modId')
                    if minecraft is not None and identity=='minecraft' and not _minecraft_matches(dependency.get('versionRange'),minecraft):raise _CandidateMismatch()
                    if identity in {'forge','neoforge'} and identity!=loader and (dependency.get('mandatory') is True or dependency.get('type')=='required'):raise _CandidateMismatch()
            elif loader=='forge':
                raw=_member(archive,'mcmod.info')
                if raw is None:raise _CandidateMismatch()
                meta=json.loads(raw);mods=meta if isinstance(meta,list) else meta.get('modList') if isinstance(meta,dict) else None
                if not isinstance(mods,list) or len(mods)>100:raise _CandidateMismatch()
                found=[item for item in mods if isinstance(item,dict) and item.get('modid')==mod_id and item.get('clientSideOnly') is not True]
            else:raise _CandidateMismatch()
            if not found:raise _IdentityMismatch()
            if len(found)!=1:raise _CandidateMismatch()
            if minecraft is not None and found[0].get('mcversion') and not _minecraft_matches(found[0]['mcversion'],minecraft):raise _CandidateMismatch()
            return declared(found[0].get('version'))
    except (OSError,ValueError,KeyError,TypeError,zipfile.BadZipFile,UnicodeError):raise _CandidateMismatch() from None


def _installed_ids(path):
    """Read IDs without requiring installed versions to be valid/compatible."""
    try:
        with zipfile.ZipFile(path) as archive:
            names=archive.namelist()
            if len(names)>100000 or len(set(names))!=len(names):raise _CandidateMismatch()
            raw=_member(archive,'fabric.mod.json')
            if raw is not None:
                value=json.loads(raw)
                ids=[value.get('id')] if isinstance(value,dict) else []
            else:
                raw=_member(archive,'META-INF/neoforge.mods.toml')
                if raw is None:raw=_member(archive,'META-INF/mods.toml')
                if raw is not None:
                    value=tomllib.loads(raw);mods=value.get('mods')
                    ids=[item.get('modId') for item in mods if isinstance(item,dict)] if isinstance(mods,list) else []
                else:
                    raw=_member(archive,'mcmod.info')
                    if raw is None:
                        manifest=_member(archive,'META-INF/MANIFEST.MF') or ''
                        if re.search(r'(?im)^FMLModType:\s*LIBRARY\s*$',manifest):return []
                        raise _NoModMetadata()
                    value=json.loads(raw);mods=value if isinstance(value,list) else value.get('modList') if isinstance(value,dict) else None
                    ids=[item.get('modid') for item in mods if isinstance(item,dict)] if isinstance(mods,list) else []
            if not ids or len(ids)>100 or any(not isinstance(item,str) or not _ID.fullmatch(item) for item in ids):raise _CandidateMismatch()
            return ids
    except (OSError,ValueError,KeyError,TypeError,zipfile.BadZipFile,UnicodeError):raise _CandidateMismatch() from None


def _known_backend_library(path):
    # Import lazily: component planning may itself use dependency resolution.
    # Filenames and a manifest's tweak-class are not proof of ownership.
    from gateway_components import _PINNED
    with path.open('rb') as stream:checksum=hashlib.file_digest(stream,'sha256').hexdigest()
    item=_PINNED.get(checksum)
    return isinstance(item,dict) and item.get('sha256')==checksum and item.get('role') in {'backend_bridge','backend_support'}


def ensure_dependency_absent(manifest,mod_id):
    """Refuse upgrades/duplicate IDs before searching or downloading anything."""
    if not isinstance(manifest,dict) or not isinstance(mod_id,str) or not _ID.fullmatch(mod_id):raise DependencyResolutionError('依赖冲突检查参数无效，未下载')
    try:
        root=plain(Path(manifest['group_root']),exists=True,directory=True)
        base=plain(root/'base-runtime',exists=True,directory=True)
        mods=plain(base/'mods')
        if not mods.exists():return True
        plain(mods,exists=True,directory=True)
        count=0;directories=0
        def inaccessible(error):raise error
        for folder,dirs,files in os.walk(mods,followlinks=False,onerror=inaccessible):
            current=plain(Path(folder),exists=True,directory=True);directories+=1
            if len(current.relative_to(mods).parts)>2 or directories>4096:raise DependencyResolutionError('已安装模组目录超过核对上限，未下载')
            for name in dirs:plain(current/name,exists=True,directory=True)
            for name in files:
                path=plain(current/name,exists=True,directory=False)
                if path.suffix.lower()!='.jar':continue
                count+=1
                if count>4096:raise DependencyResolutionError('已安装模组数量超过核对上限，未下载')
                try:ids=_installed_ids(path)
                except _NoModMetadata:
                    if _known_backend_library(path):continue
                    raise DependencyResolutionError('部分已安装模组缺少可靠标识，无法排除版本冲突，未下载') from None
                except _CandidateMismatch:raise DependencyResolutionError('部分已安装模组缺少可靠标识，无法排除版本冲突，未下载') from None
                if mod_id in ids:raise DependencyResolutionError('依赖 '+mod_id+' 已安装，可能是版本不兼容；不会自动覆盖或添加同标识的第二个文件')
        return True
    except (OSError,ValueError,KeyError,TypeError,RecursionError) as error:
        if isinstance(error,DependencyResolutionError):raise
        raise DependencyResolutionError('已有模组无法安全完成冲突核对，未下载') from None


def _file(value):
    if not isinstance(value,dict):raise _CandidateMismatch()
    name=value.get('filename');size=value.get('size');hashes=value.get('hashes')
    if not isinstance(name,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._+()\[\] -]{0,140}[.]jar',name) or re.search(r'(?i)(?:^|[-_. ])installer(?:[-_. ]|$)',name):raise _CandidateMismatch()
    if name.split('.')[0].upper() in {'CON','PRN','AUX','NUL',*(f'COM{i}' for i in range(1,10)),*(f'LPT{i}' for i in range(1,10))}:raise _CandidateMismatch()
    if type(size) is not int or not 1<=size<=MAX_ARTIFACT or not isinstance(hashes,dict):raise _CandidateMismatch()
    approved={}
    for kind,length in (('sha512',128),('sha1',40)):
        if kind not in hashes:continue
        digest=hashes[kind]
        if not isinstance(digest,str) or not re.fullmatch('[a-fA-F0-9]{'+str(length)+'}',digest):raise _CandidateMismatch()
        approved[kind]=digest.lower()
    if not approved:raise _CandidateMismatch()
    _url(value.get('url'),'cdn.modrinth.com')
    return name,size,approved


def _download(file,cache,reporter,budget):
    name,size,hashes=_file(file)
    cache=plain(Path(cache))/ 'dependencies';cache.mkdir(parents=True,exist_ok=True);plain(cache,exists=True,directory=True)
    identity=hashes.get('sha512') or hashes['sha1'];path=plain(cache/(identity+'--'+name))
    def verified(candidate):
        plain(candidate,exists=True,directory=False)
        if candidate.stat().st_size!=size:return False
        for kind,expected in hashes.items():
            with candidate.open('rb') as stream:
                if hashlib.file_digest(stream,kind).hexdigest()!=expected:return False
        return True
    with _LOCK:
        if path.exists():
            if not verified(path):raise DependencyResolutionError('依赖缓存与官方校验不一致，未覆盖已有文件')
            return path,name,hashes
        if budget[0]>=MAX_DOWNLOADS:raise DependencyResolutionError('依赖候选验证数量达到上限，未修改服务器')
        budget[0]+=1
        temporary=plain(cache/('.dependency-'+secrets.token_hex(16)+'.tmp'))
        try:
            reporter.emit('downloading','正在下载并核对依赖文件',completed=0,total=size,unit='bytes',force=True)
            with _open(file['url'],'cdn.modrinth.com') as response,temporary.open('xb') as writer:
                _url(response.geturl(),'cdn.modrinth.com');completed=0
                while chunk:=response.read(min(1024**2,size-completed+1)):
                    completed+=len(chunk)
                    if completed>size:raise DependencyResolutionError('依赖下载大小与官方清单不符，未安装')
                    writer.write(chunk)
                    if completed<size:reporter.emit('downloading','正在下载并核对依赖文件',completed=completed,total=size,unit='bytes')
                writer.flush();os.fsync(writer.fileno())
            reporter.emit('component_validation','正在验证依赖文件的官方校验和',force=True)
            if not verified(temporary):raise DependencyResolutionError('依赖文件未通过官方完整性校验，未安装')
            # Only the content-addressed private cache is written, never mods/.
            # Exclusive creation also prevents another process being replaced.
            created=False
            try:
                with path.open('xb') as writer,temporary.open('rb') as reader:
                    created=True
                    while chunk:=reader.read(1024**2):writer.write(chunk)
                    writer.flush();os.fsync(writer.fileno())
            except FileExistsError:
                if not verified(path):raise DependencyResolutionError('依赖缓存发生并发冲突，未覆盖已有文件') from None
            except BaseException:
                if created:path.unlink(missing_ok=True)
                raise
            return path,name,hashes
        finally:temporary.unlink(missing_ok=True)


def _project_artifact(project,mod_id,minecraft,loader,matches,cache,reporter,budget):
    identifier=project.get('id')
    if not isinstance(identifier,str) or not _API_ID.fullmatch(identifier):raise DependencyResolutionError('官方依赖项目身份无效')
    if project.get('project_type')!='mod' or project.get('status')!='approved' or not _server(project,project=True):return None
    if not _supports(project,'game_versions',minecraft) or not _supports(project,'loaders',loader):return None
    versions=_json('/project/'+identifier+'/version',{'loaders':json.dumps([loader]),'game_versions':json.dumps([minecraft]),'include_changelog':'false'})
    if not isinstance(versions,list) or len(versions)>2000:raise DependencyResolutionError('官方依赖版本列表超过处理范围')
    candidates=[]
    for version in versions:
        if not isinstance(version,dict) or version.get('project_id')!=identifier or version.get('version_type')!='release' or version.get('status')!='listed':continue
        if not _supports(version,'game_versions',minecraft) or not _supports(version,'loaders',loader):continue
        if ('environment' in version or 'server_side' in version) and not _server(version,fallback=True):continue
        version_id=version.get('id')
        if not isinstance(version_id,str) or not _API_ID.fullmatch(version_id):continue
        try:date=datetime.fromisoformat(version['date_published'].replace('Z','+00:00'))
        except (KeyError,AttributeError,ValueError):continue
        if date.tzinfo is None:continue
        candidates.append((date,version))
    for _,version in sorted(candidates,key=lambda item:item[0],reverse=True)[:MAX_VERSIONS]:
        files=version.get('files')
        if not isinstance(files,list) or not 1<=len(files)<=8:continue
        primary=[item for item in files if isinstance(item,dict) and item.get('primary') is True]
        chosen=primary if len(primary)==1 else files if not primary and len(files)==1 else []
        if not chosen:continue
        try:
            path,name,hashes=_download(chosen[0],cache,reporter,budget)
            reporter.emit('component_validation','正在核对依赖模组标识与声明版本',force=True)
            declared=_jar_version(path,mod_id,loader,matches,minecraft=minecraft)
        except _IdentityMismatch:
            # A project whose current matching release declares another mod ID
            # is not an identity mapping for this dependency. Do not speculate
            # that one of its historical releases represented a different ID.
            return None
        except _CandidateMismatch:continue
        with path.open('rb') as stream:sha256=hashlib.file_digest(stream,'sha256').hexdigest()
        return {'role':'backend_support','filename':name,'path':str(path),'sha256':sha256,'api_hashes':hashes,
                'mod_id':mod_id,'version':declared,'source':'modrinth','project_id':identifier,'version_id':version['id'],'size':path.stat().st_size}
    return None


def resolve_dependency(diagnosis, *, minecraft, loader, cache, progress=None):
    """Resolve one declared missing dependency; install/retry belongs to caller."""
    if not isinstance(diagnosis,dict) or diagnosis.get('code')!='missing_dependency' or not isinstance(diagnosis.get('dependency'),str) or not _ID.fullmatch(diagnosis['dependency']):
        raise DependencyResolutionError('现有诊断没有可确认的依赖模组名称，不能自动下载')
    mod_id=diagnosis['dependency'];matches=version_predicate(diagnosis.get('required_version'))
    if mod_id.casefold() in {'minecraft','java','forge','neoforge','fabricloader','quilt_loader'}:
        raise DependencyResolutionError('Minecraft、Java 或加载器版本不能作为普通模组自动下载安装')
    if not isinstance(minecraft,str) or not re.fullmatch(r'[0-9]{1,3}[.][0-9]{1,3}(?:[.][0-9]{1,3})?',minecraft) or not isinstance(loader,str) or loader not in {'forge','neoforge','fabric'}:
        raise DependencyResolutionError('Minecraft 或加载器版本无法确认，不能自动下载')
    reporter=ProgressReporter(progress);reporter.emit('dependency_search','正在官方来源查找依赖 '+mod_id,force=True)
    try:
        exact=_json('/project/'+urllib.parse.quote(mod_id,safe=''),not_found=True)
        budget=[0];attempted={}
        if isinstance(exact,dict) and exact.get('slug')==mod_id:
            found=_project_artifact(exact,mod_id,minecraft,loader,matches,cache,reporter,budget)
            attempted[exact['id']]=found
            if found:
                reporter.emit('component_validation','已验证依赖 '+mod_id+' '+found['version'],completed=1,total=1,unit='items',finished=True,force=True)
                return found
        search=_json('/search',{'query':mod_id,'limit':str(MAX_PROJECTS),'facets':json.dumps([['project_type:mod'],['versions:'+minecraft],['categories:'+loader]],separators=(',',':'))})
        if not isinstance(search,dict) or not isinstance(search.get('hits'),list) or type(search.get('total_hits')) is not int:raise DependencyResolutionError('官方依赖搜索清单无效')
        if len(search['hits'])>MAX_PROJECTS:raise DependencyResolutionError('依赖名称对应的项目过多，无法唯一确认官方来源')
        normalized=lambda value:re.sub(r'[-_.]','',value.lower()) if isinstance(value,str) else ''
        aliases={normalized(mod_id)+suffix for suffix in ('','api','lib','library')}
        # Common IDs omit punctuation or an "-api" suffix from their project
        # slug. These are discovery candidates only: the downloaded JAR must
        # still prove its exact mod ID, version and server compatibility.
        alias_hit=any(isinstance(hit,dict) and normalized(hit.get('slug')) in aliases for hit in search['hits'])
        if search['total_hits']>MAX_PROJECTS and not alias_hit:raise DependencyResolutionError('依赖名称对应的项目过多，无法唯一确认官方来源')
        projects={}
        for hit in search['hits']:
            identifier=hit.get('project_id') if isinstance(hit,dict) else None
            if not isinstance(identifier,str) or not _API_ID.fullmatch(identifier):raise DependencyResolutionError('官方依赖项目身份无效')
            if identifier not in projects:
                if len(projects)>=MAX_PROJECTS:raise DependencyResolutionError('依赖项目候选超过处理上限，无法唯一确认')
                project=_json('/project/'+identifier)
                if not isinstance(project,dict) or project.get('id')!=identifier:raise DependencyResolutionError('官方依赖项目身份不一致')
                projects[identifier]=project
        selected=[]
        for identifier,project in projects.items():
            found=attempted[identifier] if identifier in attempted else _project_artifact(project,mod_id,minecraft,loader,matches,cache,reporter,budget)
            if found:selected.append(found)
            if len(selected)>1:raise DependencyResolutionError('多个项目声明相同依赖，无法唯一确认，未安装任何文件')
        if not selected:raise DependencyResolutionError('Modrinth 上未找到同时满足依赖标识、版本、Minecraft 和加载器的服务端文件')
        reporter.emit('component_validation','已验证依赖 '+mod_id+' '+selected[0]['version'],completed=1,total=1,unit='items',finished=True,force=True)
        return selected[0]
    except (OSError,ValueError,UnicodeError,TypeError,RecursionError,zipfile.BadZipFile) as error:
        if isinstance(error,DependencyResolutionError):raise
        raise DependencyResolutionError('依赖来源或本地缓存无法安全验证，未修改服务器') from None
