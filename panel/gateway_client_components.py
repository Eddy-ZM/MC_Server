"""Verified per-version client components for pre-world storage selection."""
import hashlib
import json
from pathlib import Path
import re
import zipfile
import io
import shutil
import copy

from gateway_security import plain, read

ROOT=Path(__file__).resolve().parent/'client-selectors'
MARKER='META-INF/mc-server-selector.json'
COMPONENT='mc-world-selector-client'


class ClientComponentError(ValueError):
    pass


def marker(path):
    try:
        with zipfile.ZipFile(path) as archive:
            info=archive.getinfo(MARKER)
            if info.file_size>8192:return None
            value=json.loads(archive.read(info))
        return value if isinstance(value,dict) and value.get('component')==COMPONENT and value.get('protocol')==1 else None
    except (OSError,ValueError,KeyError,zipfile.BadZipFile):return None


def select_component(minecraft,loader,*,root=None,required=False):
    root=plain(Path(root) if root is not None else ROOT)
    raw=read(root/'catalog.json',1024*1024)
    if raw is None:
        if required:raise ClientComponentError('客户端存档选择组件尚未准备，请联系管理员')
        return None
    try:
        data=json.loads(raw)
        if data.get('schema')!=1 or not isinstance(data.get('components'),list) or len(data['components'])>64:raise ValueError()
        matches=[item for item in data['components'] if isinstance(item,dict) and item.get('minecraft')==minecraft and item.get('loader')==loader]
        if not matches:
            if required:raise ClientComponentError('此 Minecraft 与加载器版本尚无客户端存档选择组件，请联系管理员')
            return None
        if len(matches)!=1:raise ValueError()
        item=matches[0];name=item['filename'];checksum=item['sha256']
        if not isinstance(name,str) or not re.fullmatch('[A-Za-z0-9][A-Za-z0-9._+-]{0,160}[.]jar',name):raise ValueError()
        if not isinstance(checksum,str) or not re.fullmatch('[a-f0-9]{64}',checksum):raise ValueError()
        path=plain(root/name,exists=True,directory=False)
        if not 0<path.stat().st_size<=8*1024*1024:raise ValueError()
        with path.open('rb') as stream:actual=hashlib.file_digest(stream,'sha256').hexdigest()
        meta=marker(path)
        if actual!=checksum or not meta or meta.get('minecraft')!=minecraft or meta.get('loader')!=loader:raise ValueError()
        return dict(item,path=str(path))
    except (OSError,ValueError,KeyError,TypeError,zipfile.BadZipFile) as error:
        if isinstance(error,ClientComponentError):raise
        raise ClientComponentError('客户端存档选择组件校验未通过，请联系管理员') from error


def add_to_client_export(analysis,mapping,*,root=None):
    component=select_component(analysis.get('minecraft'),analysis.get('loader_kind'),root=root,
                               required=bool(analysis.get('gateway_entry_required')))
    if component is None:return None
    # Replace only our marked managed component, never an unrelated mod.
    for name,path in list(mapping.items()):
        if name.startswith('mods/') and name.lower().endswith('.jar'):
            if marker(path):del mapping[name]
    name='mods/'+component['filename']
    if name in mapping:raise ClientComponentError('客户端存在同名组件文件，未覆盖原有模组')
    mapping[name]=Path(component['path'])
    return component


def upgrade_client_archive(source,destination,*,root=None):
    """Add an exact verified selector to a CurseForge export; retain its content."""
    source=plain(Path(source),exists=True,directory=False)
    destination=plain(Path(destination))
    if destination.exists():raise ClientComponentError('客户端更新目标已存在')
    created=False
    try:
        with zipfile.ZipFile(source) as old:
            entries=old.infolist()
            if len(entries)>100000 or sum(item.file_size for item in entries)>32*1024**3:
                raise ClientComponentError('客户端压缩包超过更新限制')
            names=[item.filename for item in entries]
            if len(names)!=len(set(names)):raise ClientComponentError('客户端包包含重复路径')
            for name in names:
                path=Path(name.replace('\\','/'))
                if path.is_absolute() or '..' in path.parts or ':' in name or '\\' in name:
                    raise ClientComponentError('客户端包包含无效路径')
            info=old.getinfo('manifest.json')
            if info.file_size>1024*1024:raise ClientComponentError('客户端清单过大')
            manifest=json.loads(old.read(info))
            if manifest.get('manifestType')!='minecraftModpack':raise ClientComponentError('客户端不是 CurseForge 整合包')
            mc=manifest['minecraft']['version']
            loaders=[item['id'].split('-',1)[0] for item in manifest['minecraft'].get('modLoaders',[]) if item.get('primary')]
            if len(loaders)!=1:raise ClientComponentError('客户端加载器不明确')
            component=select_component(mc,loaders[0],root=root,required=True)
            overrides=manifest.get('overrides','overrides')
            if not re.fullmatch('[A-Za-z0-9_-]{1,64}',overrides):raise ClientComponentError('客户端覆盖目录无效')
            prefix=overrides+'/mods/';target=prefix+component['filename']
            removed=set()
            for item in entries:
                if item.filename.startswith(prefix) and item.filename.endswith('.jar') and item.file_size<=8*1024*1024:
                    if marker(io.BytesIO(old.read(item))):removed.add(item.filename)
            if target in names and target not in removed:raise ClientComponentError('客户端存在同名组件文件，未覆盖原有模组')
            destination.parent.mkdir(parents=True,exist_ok=True)
            with zipfile.ZipFile(destination,'x',allowZip64=True) as new:
                created=True
                for item in entries:
                    if item.filename in removed:continue
                    # zipfile checks each original entry's CRC while streaming.
                    with old.open(item) as incoming,new.open(copy.copy(item),'w',force_zip64=True) as outgoing:
                        shutil.copyfileobj(incoming,outgoing,1024*1024)
                new.write(component['path'],target,compress_type=zipfile.ZIP_DEFLATED,compresslevel=1)
            with zipfile.ZipFile(destination) as result:
                if result.read('manifest.json')!=old.read('manifest.json') or hashlib.sha256(result.read(target)).hexdigest()!=component['sha256']:
                    raise ClientComponentError('客户端更新校验失败')
        with destination.open('rb') as stream:checksum=hashlib.file_digest(stream,'sha256').hexdigest()
        return {'path':str(destination),'filename':destination.name,'size':destination.stat().st_size,
                'sha256':checksum,'selector_version':component.get('version','1.1.0'),
                'minecraft':mc,'loader':loaders[0],'preserved_entries':len(entries)-len(removed)}
    except BaseException:
        if created and destination.exists():destination.unlink()
        raise
