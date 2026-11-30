"""Bounded, non-executing inspection of uploaded Minecraft packs.

This module treats archive names and metadata as data. It never launches Java,
runs an uploaded script, downloads a URL, or removes an installed mod.
"""
from dataclasses import dataclass
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import zipfile

try:
    import tomllib
except ImportError:  # Production uses Python 3.12.
    tomllib = None


class PackError(ValueError):
    pass


@dataclass(frozen=True)
class ExtractionLimits:
    max_entries: int = 100000
    max_file_bytes: int = 2 * 1024**3
    max_total_bytes: int = 32 * 1024**3
    max_ratio: int = 1000


_RESERVED = re.compile(r'(?i)^(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\.|$)')
_INVALID_CHARS = re.compile(r'[<>:"|?*\x00-\x1f\x7f]')
_METADATA_BYTES = 2 * 1024 * 1024
_MC_VERSION = re.compile(r'(?<![\d.])(?:1\.\d{1,2}(?:\.\d{1,2})?|2[6-9]\.\d{1,2}(?:\.\d{1,2})?)(?![\d.])')
_CLIENT_MOD_IDS = {
    # These are presentation/input/rendering tools, never game-content mods.
    'sodium', 'sodium_extra', 'reeses_sodium_options', 'iris', 'oculus',
    'embeddium', 'rubidium', 'rubidium_extra', 'entityculling', 'entity_model_features',
    'entity_texture_features', 'betterf3', 'fancymenu', 'drippyloadingscreen',
    'notenoughanimations', 'notenoughcrashes', 'controlling', 'mousetweaks',
    'modmenu', 'zoomify', 'ok_zoomer', 'justzoom', 'dynamic_fps', 'immediatelyfast',
    'shulkerboxtooltip', 'visuality', 'lambdynlights', 'betterclouds', 'eatinganimation',
}


def _ordinary(path):
    info = path.lstat()
    if path.is_symlink() or getattr(info, 'st_file_attributes', 0) & 0x400:
        raise PackError('不允许符号链接或 Windows 重解析点')
    return info


def _archive_path(name):
    if not isinstance(name, str) or not name or '\\' in name:
        raise PackError('压缩包路径必须使用正常的相对目录')
    if name.startswith(('/', '\\')) or ':' in name:
        raise PackError('压缩包中存在绝对路径或数据流路径')
    cleaned = name[:-1] if name.endswith('/') else name
    parts = cleaned.split('/')
    if not parts or any(not p or p in ('.', '..') for p in parts):
        raise PackError('压缩包中存在无效或越界路径')
    if len(cleaned) > 1000 or len(parts) > 80:
        raise PackError('压缩包路径过长')
    for part in parts:
        if part[-1:] in (' ', '.') or len(part) > 240 or _INVALID_CHARS.search(part) or _RESERVED.match(part):
            raise PackError('压缩包包含 Windows 不支持的文件名')
    return PurePosixPath(*parts)


def safe_extract(zip_path, destination, limits=None):
    """Validate the entire ZIP first, then stream ordinary files into an empty root.

    Existing destination directories are accepted only when empty. On failure the
    caller may remove that owned staging directory; existing files are never
    replaced. Archive-contained ZIP/JAR files are not recursively extracted.
    """
    limits = limits or ExtractionLimits()
    if isinstance(limits, dict):
        limits = ExtractionLimits(**limits)
    source, root = Path(zip_path), Path(destination)
    if root.exists():
        _ordinary(root)
        if not root.is_dir() or any(root.iterdir()):
            raise PackError('解包目标必须是空的工作目录')
    parent = root.parent.resolve(strict=True)
    if parent != root.parent.absolute():
        raise PackError('解包目标不能经过重解析目录')
    total = files = 0
    seen, file_names, spellings = {}, set(), {}
    try:
        with zipfile.ZipFile(source) as archive:
            entries = archive.infolist()
            if not entries or len(entries) > limits.max_entries:
                raise PackError('压缩包文件数量为空或超过上限')
            validated = []
            for item in entries:
                relative = _archive_path(item.filename)
                key = str(relative).casefold()
                for end in range(1, len(relative.parts) + 1):
                    spelling = '/'.join(relative.parts[:end])
                    folded = spelling.casefold()
                    if folded in spellings and spellings[folded] != spelling:
                        raise PackError('压缩包包含大小写不一致的目录或文件')
                    spellings[folded] = spelling
                # ZIPs sometimes contain the same explicit directory twice; that
                # is still ambiguous on Windows and is rejected consistently.
                if key in seen:
                    raise PackError('压缩包包含重复或大小写冲突的路径')
                seen[key] = item.is_dir()
                mode = (item.external_attr >> 16) & 0xffff
                kind = stat.S_IFMT(mode)
                if kind not in (0, stat.S_IFREG, stat.S_IFDIR) or item.external_attr & 0x400:
                    raise PackError('压缩包中存在链接或特殊文件')
                if item.flag_bits & 1:
                    raise PackError('不支持加密压缩包')
                if item.file_size < 0 or item.compress_size < 0 or item.file_size > limits.max_file_bytes:
                    raise PackError('压缩包单个文件超过大小上限')
                if item.is_dir() and item.file_size:
                    raise PackError('压缩包目录条目不正确')
                if item.file_size and item.file_size > max(1, item.compress_size) * limits.max_ratio:
                    raise PackError('压缩包解压比例过高')
                total += item.file_size
                if total > limits.max_total_bytes:
                    raise PackError('压缩包展开后超过空间上限')
                if not item.is_dir():
                    files += 1
                    file_names.add(key)
                validated.append((item, relative))
            for key in seen:
                parts = key.split('/')
                if any('/'.join(parts[:i]) in file_names for i in range(1, len(parts))):
                    raise PackError('压缩包文件与目录路径发生冲突')
            if not files:
                raise PackError('压缩包没有可导入的文件')
            root.mkdir(exist_ok=True)
            absolute = root.resolve(strict=True)
            for item, relative in validated:
                target = root.joinpath(*relative.parts)
                if not target.resolve().is_relative_to(absolute):
                    raise PackError('解包路径越过工作目录')
                if item.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                written = 0
                with archive.open(item) as input_file, target.open('xb') as output_file:
                    while chunk := input_file.read(1024 * 1024):
                        written += len(chunk)
                        if written > item.file_size or written > limits.max_file_bytes:
                            raise PackError('压缩包文件实际展开大小不正确')
                        output_file.write(chunk)
                if written != item.file_size:
                    raise PackError('压缩包文件不完整')
    except PackError:
        raise
    except (OSError, zipfile.BadZipFile, RuntimeError, NotImplementedError) as exc:
        raise PackError('压缩包不可读取、损坏或使用不支持的压缩格式') from exc
    return {'entries': len(entries), 'files': files, 'uncompressed_bytes': total,
            'archive_bytes': source.stat().st_size}


def _bounded_bytes(path, limit=_METADATA_BYTES):
    _ordinary(path)
    if not path.is_file() or path.stat().st_size > limit:
        raise PackError('整合包元数据文件超过大小上限')
    with path.open('rb') as source:
        data = source.read(limit + 1)
    if len(data) > limit:
        raise PackError('整合包元数据文件超过大小上限')
    return data


def _json_file(path):
    try:
        value = json.loads(_bounded_bytes(path).decode('utf-8-sig'))
    except (ValueError, UnicodeError) as exc:
        raise PackError('整合包 JSON 元数据无效') from exc
    if not isinstance(value, dict):
        raise PackError('整合包 JSON 元数据必须是对象')
    return value


def _jar_member(archive, name, limit=_METADATA_BYTES):
    try:
        info = archive.getinfo(name)
    except KeyError:
        return None
    if info.file_size > limit or info.file_size > max(1, info.compress_size) * 1000:
        raise PackError('模组元数据大小不合理')
    with archive.open(info) as source:
        value = source.read(limit + 1)
    if len(value) > limit:
        raise PackError('模组元数据超过大小上限')
    return value


def _text(data):
    return data.decode('utf-8-sig', errors='replace') if data is not None else ''


def _safe_string(value, default='', max_length=160):
    return str(value).strip()[:max_length] if isinstance(value, (str, int, float)) else default


def _exact_mc(requirement):
    """Only an exact version is evidence; broad dependency ranges are not."""
    if not isinstance(requirement, str):
        return None
    value = requirement.strip()
    match = re.fullmatch(r'(?:=|\[)?\s*((?:1\.\d+(?:\.\d+)?)|(?:2[6-9]\.\d+(?:\.\d+)?))\s*\]?', value)
    return match[1] if match else None


def _manifest_fields(raw):
    fields, previous = {}, None
    for line in _text(raw).splitlines():
        if line.startswith(' ') and previous:
            fields[previous] += line[1:]
        elif ': ' in line:
            key, value = line.split(': ', 1)
            fields[key.lower()] = value
            previous = key.lower()
    return fields


def inspect_mods(root):
    """Return metadata and conservative server-exclusion advice; mutate nothing."""
    root = Path(root).resolve(strict=True)
    mod_dir = root / 'mods'
    results, warnings = [], []
    if not mod_dir.is_dir():
        return {'mods': [], 'client_only': [], 'server_excluded': [], 'warnings': []}
    _ordinary(mod_dir)
    jars = sorted(mod_dir.rglob('*.jar'))
    if len(jars) > 10000:
        raise PackError('模组数量超过分析上限')
    for jar in jars:
        _ordinary(jar)
        relative = jar.relative_to(root).as_posix()
        item = {'path': relative, 'ids': [], 'version': '', 'loader': 'unknown',
                'environment': 'unknown', 'client_only': False, 'depends': [], 'minecraft_versions': []}
        try:
            with zipfile.ZipFile(jar) as archive:
                manifest = _manifest_fields(_jar_member(archive, 'META-INF/MANIFEST.MF'))
                raw = _jar_member(archive, 'fabric.mod.json')
                if raw:
                    meta = json.loads(raw.decode('utf-8-sig'))
                    if not isinstance(meta, dict):
                        raise ValueError('Invalid mod metadata')
                    item.update(ids=[_safe_string(meta.get('id'))], version=_safe_string(meta.get('version')),
                                loader='fabric', environment=_safe_string(meta.get('environment'), '*'))
                    item['client_only'] = item['environment'] == 'client'
                    depends = meta.get('depends', {})
                    if isinstance(depends, dict):
                        item['depends'] = [str(key) for key in depends if key not in ('minecraft', 'java', 'fabricloader')]
                        mc = _exact_mc(depends.get('minecraft'))
                        if mc: item['minecraft_versions'].append(mc)
                else:
                    raw = _jar_member(archive, 'quilt.mod.json')
                    if raw:
                        meta = json.loads(raw.decode('utf-8-sig'))
                        loader = meta.get('quilt_loader', {})
                        item.update(ids=[_safe_string(loader.get('id'))], version=_safe_string(loader.get('version')), loader='quilt')
                        item['environment'] = _safe_string(meta.get('minecraft', {}).get('environment'), '*')
                        item['client_only'] = item['environment'] == 'client'
                        for dep in loader.get('depends', []):
                            if isinstance(dep, dict) and isinstance(dep.get('id'), str):
                                if dep['id'] == 'minecraft':
                                    mc = _exact_mc(dep.get('versions'))
                                    if mc: item['minecraft_versions'].append(mc)
                                elif not dep.get('optional', False): item['depends'].append(dep['id'])
                    else:
                        raw = _jar_member(archive, 'META-INF/neoforge.mods.toml')
                        kind = 'neoforge' if raw else 'forge'
                        raw = raw or _jar_member(archive, 'META-INF/mods.toml')
                        if raw and tomllib:
                            meta = tomllib.loads(raw.decode('utf-8-sig'))
                            mods = meta.get('mods', [])
                            item.update(loader=kind, ids=[_safe_string(mod.get('modId')) for mod in mods if isinstance(mod, dict)])
                            if mods:
                                item['version'] = _safe_string(mods[0].get('version'))
                                if item['version'] == '${file.jarVersion}':
                                    item['version'] = manifest.get('implementation-version', '')
                            deps = meta.get('dependencies', {})
                            for values in deps.values() if isinstance(deps, dict) else []:
                                for dep in values if isinstance(values, list) else []:
                                    if not isinstance(dep, dict): continue
                                    dep_id = dep.get('modId')
                                    if dep_id == 'minecraft':
                                        mc = _exact_mc(dep.get('versionRange'))
                                        if mc: item['minecraft_versions'].append(mc)
                                    elif dep_id not in ('forge', 'neoforge') and (dep.get('mandatory') is True or dep.get('type') == 'required') and dep.get('side', 'BOTH') != 'CLIENT':
                                        item['depends'].append(_safe_string(dep_id))
                            # Loader dependency side=CLIENT is not proof that the
                            # entire mod is client-only. Use explicit feature metadata.
                            if meta.get('clientSideOnly') is True:
                                item.update(environment='client', client_only=True)
                        else:
                            raw = _jar_member(archive, 'mcmod.info')
                            if raw:
                                meta = json.loads(raw.decode('utf-8-sig'))
                                mods = meta if isinstance(meta, list) else meta.get('modList', []) if isinstance(meta, dict) else []
                                item.update(loader='forge', ids=[_safe_string(mod.get('modid')) for mod in mods if isinstance(mod, dict)])
                                for mod in mods:
                                    if not isinstance(mod, dict): continue
                                    mc = _exact_mc(mod.get('mcversion'))
                                    if mc: item['minecraft_versions'].append(mc)
                                if mods: item['version'] = _safe_string(mods[0].get('version'))
                item['ids'] = [identifier for identifier in item['ids'] if identifier]
                if any(identifier.lower() in _CLIENT_MOD_IDS for identifier in item['ids']):
                    item.update(environment='client', client_only=True)
                if manifest.get('fmlmodtype', '').upper() == 'LIBRARY': item['library'] = True
        except (OSError, ValueError, KeyError, TypeError, AttributeError, zipfile.BadZipFile, PackError) as exc:
            item['metadata_error'] = True
            warnings.append('模组元数据无法完整读取：' + jar.name)
        results.append(item)
    removed = {identifier for item in results if item['client_only'] for identifier in item['ids']}
    excluded = {item['path'] for item in results if item['client_only']}
    # A required dependency that will not exist on the server must not be left
    # behind. The complete chain is disclosed and verified by the eventual boot.
    changed = True
    while changed:
        changed = False
        for item in results:
            if item['path'] in excluded: continue
            unavailable = sorted(set(item['depends']) & removed)
            if unavailable:
                item['excluded_dependency'] = unavailable
                excluded.add(item['path'])
                removed.update(item['ids'])
                changed = True
    return {'mods': results, 'client_only': sorted(item['path'] for item in results if item['client_only']),
            'server_excluded': sorted(excluded), 'warnings': warnings}


def _java_major(minecraft):
    if not minecraft: return None
    try:
        parts = tuple(int(part) for part in minecraft.split('.'))
    except ValueError:
        return None
    if parts[0] >= 26: return 25
    if parts >= (1, 20, 5): return 21
    if parts >= (1, 18): return 17
    if parts >= (1, 17): return 16
    return 8


def _find_root(extracted):
    root = Path(extracted).resolve(strict=True)
    _ordinary(root)
    current = root
    for _ in range(12):
        markers = ('manifest.json', 'modrinth.index.json', 'server.properties', 'variables.txt', 'mods',
                   'libraries', 'fabric-server-launch.jar', 'fabric-server-launcher.properties', 'server.jar')
        if any((current / marker).exists() for marker in markers):
            return root, current
        children = [child for child in current.iterdir() if child.name not in ('__MACOSX', '.DS_Store')]
        directories = [child for child in children if child.is_dir()]
        files = [child for child in children if child.is_file() and child.suffix.lower() not in ('.md', '.txt', '.png', '.jpg')]
        if len(directories) != 1 or files:
            break
        _ordinary(directories[0])
        current = directories[0]
    return root, current


def _properties(path):
    output = {}
    for line in _bounded_bytes(path).decode('utf-8-sig', errors='replace').splitlines():
        if line.lstrip().startswith(('#', '!')): continue
        if '=' in line:
            key, value = line.split('=', 1)
            output[key.strip().upper()] = value.strip().strip('"\'')
    return output


def _loader_id(value):
    if not isinstance(value, str): return None, None
    for prefix in ('neoforge-', 'forge-', 'fabric-', 'quilt-'):
        if value.lower().startswith(prefix): return prefix[:-1], value[len(prefix):]
    return None, None


def _analyze_standard_pack(extracted, original_name, requested_kind='auto'):
    if requested_kind not in ('auto', 'server', 'client'):
        raise PackError('导入类型必须是自动、服务端或客户端')
    extracted, root = _find_root(extracted)
    info = {'name': _safe_string(Path(original_name).stem, 'Minecraft Server'), 'version': '',
            'minecraft': None, 'loader_kind': None, 'loader_version': None, 'loader': None,
            'source_kind': 'unknown', 'root_relative': root.relative_to(extracted).as_posix(),
            'content_relative': root.relative_to(extracted).as_posix(), 'java_major': None,
            'can_prepare': False, 'needs_info': False, 'issues': [], 'warnings': [],
            'downloads': [], 'references': [], 'launch_candidates': []}
    content = root
    try:
        if (root / 'modrinth.index.json').is_file():
            meta = _json_file(root / 'modrinth.index.json')
            if meta.get('formatVersion') != 1 or meta.get('game') != 'minecraft':
                raise PackError('不支持的 Modrinth 整合包格式')
            deps = meta.get('dependencies', {})
            if not isinstance(deps, dict): raise PackError('Modrinth 依赖元数据无效')
            info.update(name=_safe_string(meta.get('name'), info['name']), version=_safe_string(meta.get('versionId')),
                        minecraft=_exact_mc(deps.get('minecraft')), source_kind='client')
            for key, kind in (('neoforge', 'neoforge'), ('forge', 'forge'), ('fabric-loader', 'fabric'), ('quilt-loader', 'quilt')):
                if key in deps:
                    info.update(loader_kind=kind, loader_version=_safe_string(deps[key]))
                    break
            files = meta.get('files', [])
            if not isinstance(files, list) or len(files) > 100000: raise PackError('Modrinth 文件清单不正确')
            for item in files:
                if not isinstance(item, dict): raise PackError('Modrinth 文件条目无效')
                relative = _archive_path(item.get('path'))
                environment = item.get('env', {})
                if not isinstance(environment, dict): raise PackError('Modrinth 环境元数据无效')
                urls = item.get('downloads', [])
                if not isinstance(urls, list) or not urls or any(not isinstance(url, str) or not url.startswith('https://') for url in urls):
                    raise PackError('Modrinth 下载链接必须使用 HTTPS')
                hashes = item.get('hashes', {})
                if not isinstance(hashes, dict) or not any(re.fullmatch(r'[a-fA-F0-9]{'+str(length)+'}', str(hashes.get(kind, ''))) for kind, length in (('sha512', 128), ('sha1', 40))):
                    raise PackError('Modrinth 文件缺少可验证的校验和')
                info['downloads'].append({'path': str(relative), 'downloads': urls, 'hashes': hashes,
                                          'size': item.get('fileSize'), 'server': environment.get('server', 'required')})
            content = root / 'overrides'
            if not content.exists(): content = root
        elif (root / 'manifest.json').is_file():
            meta = _json_file(root / 'manifest.json')
            minecraft = meta.get('minecraft', {})
            if meta.get('manifestType') == 'minecraftModpack' and isinstance(minecraft, dict):
                if meta.get('manifestVersion', 1) != 1: raise PackError('不支持的 CurseForge 整合包格式')
                info.update(name=_safe_string(meta.get('name'), info['name']), version=_safe_string(meta.get('version')),
                            minecraft=_exact_mc(minecraft.get('version')), source_kind='client')
                loaders = minecraft.get('modLoaders', [])
                primary = [item for item in loaders if isinstance(item, dict) and item.get('primary')]
                if not primary: primary = [item for item in loaders if isinstance(item, dict)]
                if primary: info['loader_kind'], info['loader_version'] = _loader_id(primary[0].get('id'))
                files = meta.get('files', [])
                if not isinstance(files, list) or len(files) > 100000: raise PackError('CurseForge 模组清单不正确')
                for item in files:
                    if not isinstance(item, dict) or not isinstance(item.get('projectID'), int) or not isinstance(item.get('fileID'), int):
                        raise PackError('CurseForge 模组条目缺少项目或文件编号')
                    info['references'].append({'project_id': item['projectID'], 'file_id': item['fileID'], 'required': item.get('required', True) is not False})
                override = _archive_path(meta.get('overrides', 'overrides'))
                content = root.joinpath(*override.parts)
                if content.exists() and not content.is_dir(): raise PackError('CurseForge overrides 必须是目录')
                if not content.exists(): content = root
            else:
                info['warnings'].append('manifest.json 不是 CurseForge 客户端清单，将继续检查服务端结构')
        if info['source_kind'] == 'unknown':
            variables = _properties(root / 'variables.txt') if (root / 'variables.txt').is_file() else {}
            if variables:
                info.update(minecraft=_exact_mc(variables.get('MINECRAFT_VERSION')), loader_kind=variables.get('MODLOADER', '').lower() or None,
                            loader_version=variables.get('MODLOADER_VERSION') or None, source_kind='server')
            candidates = []
            for base, kind in (('net/neoforged/neoforge', 'neoforge'), ('net/minecraftforge/forge', 'forge')):
                directory = root / 'libraries' / base
                if not directory.is_dir(): continue
                for arguments in directory.glob('*/win_args.txt'):
                    version = arguments.parent.name
                    minecraft = None
                    loader_version = version
                    if kind == 'forge' and '-' in version:
                        minecraft, loader_version = version.split('-', 1)
                        minecraft = _exact_mc(minecraft)
                    elif kind == 'neoforge':
                        match = re.fullmatch(r'(\d+)\.(\d+)\.(\d+)(?:\.(\d+))?(?:[-+].*)?', version)
                        if match and int(match[1]) < 26:
                            minecraft = f'1.{int(match[1])}.{int(match[2])}' if int(match[2]) else f'1.{int(match[1])}'
                        elif match: minecraft = '.'.join(version.split('.')[:3] if match[4] else version.split('.')[:2])
                    candidates.append({'kind': 'argfile', 'path': arguments.relative_to(root).as_posix(),
                                       'loader_kind': kind, 'loader_version': loader_version, 'minecraft': minecraft})
            if len(candidates) == 1:
                plan = candidates[0]
                info.update(source_kind='server', loader_kind=plan['loader_kind'], loader_version=plan['loader_version'])
                info['minecraft'] = plan['minecraft'] or info['minecraft']
                info['launch_candidates'].append(plan)
            elif len(candidates) > 1:
                info['issues'].append('服务端包含多个加载器版本，无法安全自动选择')
            if (root / 'fabric-server-launch.jar').is_file():
                info.update(source_kind='server', loader_kind='fabric')
                properties = _properties(root / 'fabric-server-launcher.properties') if (root / 'fabric-server-launcher.properties').is_file() else {}
                info['minecraft'] = _exact_mc(properties.get('MINECRAFTVERSION')) or info['minecraft']
                info['loader_version'] = properties.get('LOADERVERSION') or info['loader_version']
                info['launch_candidates'].append({'kind': 'jar', 'path': 'fabric-server-launch.jar'})
            # Official Fabric server-launcher downloads encode both versions in
            # their filename. Retain them as evidence even when launcher.properties
            # contains only the downstream server JAR location.
            for launcher in root.glob('fabric-server-mc.*-loader.*-launcher.*.jar'):
                match = re.fullmatch(r'fabric-server-mc\.((?:1\.\d+(?:\.\d+)?))-loader\.([0-9.]+)-launcher\.([0-9.]+)\.jar', launcher.name)
                if match:
                    info.update(source_kind='server', loader_kind='fabric', loader_version=match[2], minecraft=match[1])
                    info['launch_candidates'].append({'kind':'jar','path':launcher.name})
            for kind, directory in (('fabric', root/'libraries/net/fabricmc/fabric-loader'), ('quilt', root/'libraries/org/quiltmc/quilt-loader')):
                if info['loader_kind'] != kind or info['loader_version'] or not directory.is_dir(): continue
                versions = [child.name for child in directory.iterdir() if child.is_dir() and re.fullmatch(r'[0-9.]+',child.name)]
                if len(versions)==1: info['loader_version']=versions[0]
            jar_files = [path for path in root.glob('*.jar') if 'installer' not in path.name.lower() and not path.name.lower().startswith('serverstarter')]
            for jar in jar_files:
                try:
                    with zipfile.ZipFile(jar) as archive:
                        raw = _jar_member(archive, 'version.json')
                        fields = _manifest_fields(_jar_member(archive, 'META-INF/MANIFEST.MF'))
                        if raw:
                            version = json.loads(raw.decode('utf-8-sig'))
                            mc = _exact_mc(version.get('id')) if isinstance(version, dict) else None
                            if mc:
                                info['minecraft'] = info['minecraft'] or mc
                                if info['loader_kind'] is None: info['loader_kind'] = 'vanilla'
                        if info['loader_kind'] == 'vanilla' and fields.get('main-class') in ('net.minecraft.server.Main', 'net.minecraft.bundler.Main', 'net.minecraft.server.MinecraftServer'):
                            info['source_kind'] = 'server'
                            info['launch_candidates'].append({'kind': 'jar', 'path': jar.name})
                        if fields.get('fmlcoreplugin') or 'forge' in jar.name.lower():
                            match = re.search(r'forge-((?:1\.\d+(?:\.\d+)?))-([0-9.]+)', jar.name, re.I)
                            if match:
                                info.update(source_kind='server', loader_kind='forge', loader_version=match[2], minecraft=match[1])
                                if not candidates: info['launch_candidates'].append({'kind': 'jar', 'path': jar.name})
                except (OSError, ValueError, zipfile.BadZipFile, PackError):
                    info['warnings'].append('无法从 JAR 元数据确认版本：' + jar.name)
        info['content_relative'] = content.relative_to(extracted).as_posix()
        mods = inspect_mods(content)
        info['mod_analysis'] = mods
        info['warnings'].extend(mods['warnings'])
        if not info['minecraft']:
            versions = {version for mod in mods['mods'] for version in mod['minecraft_versions']}
            if len(versions) == 1: info['minecraft'] = next(iter(versions))
        if not info['loader_kind']:
            kinds = {mod['loader'] for mod in mods['mods'] if mod['loader'] != 'unknown'}
            if len(kinds) == 1: info['loader_kind'] = next(iter(kinds))
        if info['source_kind'] == 'unknown' and mods['mods']:
            info['source_kind'] = 'client'
        if requested_kind == 'server' and info['source_kind'] == 'client':
            info['warnings'].append('检测到客户端清单，将按客户端转服务端流程准备')
        if not info['minecraft']:
            info['issues'].append('无法可靠确认 Minecraft 版本')
        if info['loader_kind'] not in ('vanilla', 'forge', 'neoforge', 'fabric', 'quilt'):
            info['issues'].append('未识别出受支持的服务端加载器')
        if info['loader_kind'] not in (None, 'vanilla') and not info['loader_version']:
            info['issues'].append('无法可靠确认加载器版本')
        if info['source_kind'] == 'unknown':
            info['issues'].append('没有找到可识别的客户端或服务端项目结构')
        info['java_major'] = _java_major(info['minecraft'])
        info['loader'] = {'kind': info['loader_kind'], 'version': info['loader_version']} if info['loader_kind'] else None
        info['can_prepare'] = not info['issues']
        info['needs_info'] = bool(info['issues'])
        if mods['server_excluded']:
            info['warnings'].append(f'将建议移除 {len(mods["server_excluded"])} 个明确不适用于服务端的模组；仍需启动测试验证')
    except PackError:
        raise
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise PackError('整合包元数据无法安全分析') from exc
    return info


def analyze_pack(extracted, original_name, requested_kind='auto'):
    if requested_kind not in ('auto','server','client'):raise PackError('导入类型必须是自动、服务端或客户端')
    root=Path(extracted).resolve(strict=True)
    # Explicit export manifests take precedence over launcher cache metadata.
    _,project=_find_root(root)
    if not any((project/name).is_file() for name in ('manifest.json','modrinth.index.json','server.properties')):
        from client_layout import detect_launcher_pack
        result=detect_launcher_pack(root,original_name,requested_kind)
        if result is not None:return result
    result=_analyze_standard_pack(extracted,original_name,requested_kind)
    result['source_format']='curseforge' if (project/'manifest.json').is_file() else 'modrinth' if (project/'modrinth.index.json').is_file() else 'directory'
    if result['source_format']=='modrinth':
        meta=_json_file(project/'modrinth.index.json')
        by_path={item['path']:(item.get('env') or {}).get('client') for item in meta.get('files',[])}
        for item in result['downloads']:item['client']=by_path.get(item['path'])
    return result
