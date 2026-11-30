"""Read-only identification of common launcher instance exports."""
import configparser
import json
import os
from pathlib import Path
import re


def detect_launcher_pack(extracted,original_name,requested_kind):
    from pack_analysis import PackError, _java_major, inspect_mods
    root=Path(extracted).resolve(strict=True)
    def metadata(path):
        if path.is_symlink() or getattr(path.lstat(),'st_file_attributes',0)&0x400 or path.stat().st_size>2*1024**2:
            raise PackError('启动器实例元数据路径或大小无效')
        return json.loads(path.read_text('utf-8-sig'))
    instances=[];versions=[];count=0
    skipped={'mods','libraries','assets','runtime','runtimes','logs','crash-reports','saves','world','config','resourcepacks','shaderpacks','backups'}
    for folder,dirs,files in os.walk(root,followlinks=False):
        current=Path(folder);depth=len(current.relative_to(root).parts);count+=1
        if count>1000:raise PackError('启动器实例目录过多，请仅上传一个整合包实例')
        kept=[]
        for name in dirs:
            path=current/name
            if path.is_symlink() or getattr(path.lstat(),'st_file_attributes',0)&0x400:raise PackError('启动器实例不能包含重解析目录')
            if depth<6 and name.lower() not in skipped:kept.append(name)
        dirs[:]=kept
        if 'mmc-pack.json' in files:instances.append(('prism',current,metadata(current/'mmc-pack.json')))
        elif 'minecraftinstance.json' in files:instances.append(('minecraftinstance',current,metadata(current/'minecraftinstance.json')))
        if current.parent.name=='versions' and current.name+'.json' in files:
            versions.append((current,metadata(current/(current.name+'.json'))))
    if len(instances)>1:raise PackError('包含多个启动器实例，请分别上传每个整合包')
    if not instances and not versions:return None
    name=Path(original_name).name
    for suffix in ('.tar.gz','.mrpack','.zip','.7z','.rar','.tgz','.tar'):
        if name.lower().endswith(suffix):name=name[:-len(suffix)];break
    mc=loader=loader_version=None;version='';source_format='launcher-instance'
    if instances:
        source_format,project,data=instances[0]
        if source_format=='prism':
            components=data.get('components',[])
            if not isinstance(components,list):raise PackError('Prism/MultiMC 组件清单无效')
            for component in components:
                uid=component.get('uid');value=str(component.get('version',''))
                if uid=='net.minecraft':mc=value
                kinds={'net.minecraftforge':'forge','net.neoforged':'neoforge','net.fabricmc.fabric-loader':'fabric','org.quiltmc.quilt-loader':'quilt'}
                if uid in kinds:
                    if loader is not None:raise PackError('实例包含多个加载器，无法确定唯一服务端')
                    loader=kinds[uid];loader_version=value
                    if loader=='forge' and '-' in value:
                        prefix,value=value.split('-',1)
                        if re.fullmatch(r'1\.\d+(?:\.\d+)?',prefix):loader_version=value;mc=mc or prefix
            cfg=project/'instance.cfg'
            if cfg.is_file():
                if cfg.stat().st_size>1024**2:raise PackError('实例配置文件过大')
                for line in cfg.read_text('utf-8-sig',errors='replace').splitlines():
                    if line.startswith('name='):name=line[5:].strip() or name
        else:
            name=data.get('name') or name
            mc=data.get('gameVersion') or data.get('minecraftVersion')
            base=data.get('baseModLoader') or {}
            mc=base.get('minecraftVersion') or mc
            label=str(base.get('name') or base.get('forgeVersion') or '')
            kind=base.get('modLoaderType')
            for candidate in ('neoforge','forge','fabric','quilt'):
                if label.lower().startswith(candidate+'-'):
                    loader=candidate;loader_version=label[len(candidate)+1:];break
            if loader is None and base.get('forgeVersion'):
                loader={1:'forge',4:'fabric',5:'quilt',6:'neoforge'}.get(kind)
                loader_version=str(base['forgeVersion']) if loader else None
            version=str(data.get('version') or (data.get('manifest') or {}).get('version') or '')
        options=[project/folder for folder in ('.minecraft','minecraft') if (project/folder).is_dir()]
        content=options[0] if len(options)==1 else project
    else:
        isolated=[item for item in versions if (item[0]/'mods').is_dir()]
        if len(isolated)==1:versions=isolated
        elif not isolated:
            modded=[item for item in versions if any(re.match(r'(?:net\.fabricmc:fabric-loader|net\.minecraftforge:forge|net\.neoforged:neoforge|org\.quiltmc:quilt-loader):',library.get('name','')) for library in item[1].get('libraries',[]))]
            if len(modded)==1:versions=modded
        if len(versions)!=1:raise PackError('包含多个 Minecraft 版本，请仅压缩目标整合包实例')
        directory,data=versions[0];project=directory.parent.parent
        mc=data.get('inheritsFrom') or data.get('id')
        library_loaders=[]
        for library in data.get('libraries',[]):
            value=library.get('name','')
            match=re.match(r'net\.fabricmc:fabric-loader:([^:]+)',value)
            if match:library_loaders.append(('fabric',match[1]))
            match=re.match(r'net\.minecraftforge:forge:((1\.\d+(?:\.\d+)?)-)?([^:]+)',value)
            if match:
                mc=match[2] or mc;library_loaders.append(('forge',match[3]))
            match=re.match(r'net\.neoforged:neoforge:([^:]+)',value)
            if match:library_loaders.append(('neoforge',match[1]))
            match=re.match(r'org\.quiltmc:quilt-loader:([^:]+)',value)
            if match:library_loaders.append(('quilt',match[1]))
        if len(set(library_loaders))>1:raise PackError('版本文件包含多个加载器')
        if library_loaders:loader,loader_version=library_loaders[0]
        content=directory if (directory/'mods').is_dir() else project
    if loader is None and (content/'mods').is_dir() and any((content/'mods').glob('*.jar')):
        raise PackError('实例含有模组但缺少准确加载器信息，请保留完整的启动器版本配置')
    loader=loader or 'vanilla'
    if not isinstance(mc,str) or not re.fullmatch(r'(?:1\.\d+(?:\.\d+)?|26\.\d+(?:\.\d+)?)',mc):
        raise PackError('启动器实例缺少准确的 Minecraft 版本')
    if loader!='vanilla' and (not loader_version or not re.fullmatch(r'[A-Za-z0-9._+-]{1,60}',loader_version)):
        raise PackError('启动器实例缺少准确的加载器版本')
    mods=inspect_mods(content)
    return dict(name=str(name)[:120],version=version,minecraft=mc,loader_kind=loader,loader_version=loader_version,
        loader={'kind':loader,'version':loader_version},source_kind='client',source_format=source_format,
        root_relative=project.relative_to(root).as_posix(),content_relative=content.relative_to(root).as_posix(),
        java_major=_java_major(mc),can_prepare=True,needs_info=False,issues=[],warnings=mods['warnings'],
        downloads=[],references=[],mod_analysis=mods,launch_candidates=[])
