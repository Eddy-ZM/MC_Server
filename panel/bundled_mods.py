"""Resolve bundled CurseForge content without networking or executing uploads."""
import hashlib
import json
from pathlib import Path
import re
import zipfile

from pack_analysis import PackError, _archive_path, _bounded_bytes, _ordinary


def content_sources(analysis, extracted):
    extracted = Path(extracted).absolute()
    _ordinary(extracted)
    if extracted.resolve() != extracted:
        raise PackError('整合包内容路径不能经过链接或重解析目录')
    def relative(value):
        return Path('.') if not value or value == '.' else Path(*_archive_path(value).parts)
    root = extracted / relative(analysis.get('root_relative'))
    source = extracted / relative(analysis.get('content_relative') or analysis.get('root_relative'))
    roots = [root, source] if root != source and (root/'manifest.json').is_file() else [source]
    for path in roots:
        _ordinary(path)
        if path.resolve() != path or not path.is_dir():
            raise PackError('整合包内容路径不能经过链接或重解析目录')
    return roots


def _hashes(value):
    if isinstance(value, list):
        result = {}
        for item in value:
            if not isinstance(item, dict):
                raise PackError('模组文件校验和格式无效')
            kind = {1:'sha1', 2:'md5'}.get(item.get('algo', item.get('type')))
            if kind:
                result[kind] = item.get('value')
        if value and not result:
            raise PackError('模组文件缺少受支持的完整性校验和')
        value = result
    if not isinstance(value, dict):
        raise PackError('模组文件校验和格式无效')
    result = {}
    for kind, digest in value.items():
        length = {'md5':32, 'sha1':40, 'sha256':64, 'sha512':128}.get(kind)
        if length is None:
            continue
        if not isinstance(digest, str) or not re.fullmatch('[a-fA-F0-9]{'+str(length)+'}', digest):
            raise PackError('模组文件校验和格式无效')
        result[kind] = digest.lower()
    if value and not result:
        raise PackError('模组文件缺少受支持的完整性校验和')
    return result


def matches_file(path, hashes=None, length=None, jar=False):
    """Use ordinary local bytes, not filenames alone when hashes are available."""
    expected = _hashes(hashes or {})
    path = Path(path)
    if not path.exists():
        return False
    _ordinary(path)
    if path.resolve() != path.absolute():
        raise PackError('模组文件路径不能经过链接或重解析目录')
    if not path.is_file() or path.stat().st_size <= 0:
        return False
    if type(length) is int and length > 0 and path.stat().st_size != length:
        return False
    if jar and not zipfile.is_zipfile(path):
        return False
    for kind, digest in expected.items():
        with path.open('rb') as stream:
            if hashlib.file_digest(stream, kind).hexdigest().lower() != digest:
                return False
    return True


def _filename(value):
    if not isinstance(value, str) or not value:
        return None
    path = _archive_path(value)
    if len(path.parts) != 1 or path.suffix.lower() != '.jar':
        raise PackError('本地模组安装记录中的文件名无效')
    return path.name


def resolve_references(analysis, extracted, files):
    """Return unresolved references; never infer ID coverage from a JAR count."""
    references = analysis.get('references') or []
    for item in references:
        if not isinstance(item, dict) or any(type(value) is not int or value <= 0 for value in
                (item.get('project_id', item.get('projectID')), item.get('file_id', item.get('fileID')))):
            raise PackError('CurseForge 模组编号无效')
    if not references:
        return {'missing':[], 'bundled':0, 'warnings':[]}
    sources = content_sources(analysis, extracted)
    local = {name.casefold():Path(file) for name, file in files.items()
             if name.startswith('mods/') and Path(name).suffix.lower() == '.jar'}
    records = {}
    # The launcher keeps exact project/file IDs next to its installed filenames.
    # These records are data only; paths, URLs and account fields are never used.
    for source in sources:
        metadata = source/'minecraftinstance.json'
        if not metadata.is_file():
            continue
        # Launcher records are larger than an export manifest: a normal pack
        # with hundreds of mods can exceed the generic 2 MiB metadata limit.
        try:
            data = json.loads(_bounded_bytes(metadata, 16*1024**2).decode('utf-8-sig'))
        except (ValueError, UnicodeError) as error:
            raise PackError('CurseForge 本地模组安装记录无效') from error
        if not isinstance(data, dict):
            raise PackError('CurseForge 本地模组安装记录无效')
        addons = data.get('installedAddons', []) if isinstance(data, dict) else []
        if not isinstance(addons, list) or len(addons) > 10000:
            raise PackError('CurseForge 本地模组安装记录无效')
        for addon in addons:
            if not isinstance(addon, dict):
                continue
            installed = addon.get('installedFile') or {}
            if not isinstance(installed, dict):
                continue
            project, file_id = addon.get('addonID', installed.get('projectId')), installed.get('id')
            if type(project) is not int or type(file_id) is not int or project <= 0 or file_id <= 0:
                continue
            # Texture packs and other launcher addons do not describe mods.
            names = [value for value in (addon.get('fileNameOnDisk'), installed.get('fileNameOnDisk'), installed.get('fileName'))
                     if isinstance(value, str) and value.lower().endswith('.jar')]
            names = list(dict.fromkeys(_filename(value) for value in names))
            if names:
                records[(project, file_id)] = {'names':names, 'hashes':_hashes(installed.get('hashes') or {}),
                                              'length':installed.get('fileLength')}
    if not records:
        usable = sum(matches_file(file, jar=True) for file in local.values())
        if usable:
            return {'missing':[], 'bundled':usable, 'warnings':[
                f'优先使用包内 {usable} 个模组；清单仅含项目/文件编号，缺少本地安装映射，无法逐项核对，将继续隔离开服测试验证依赖。']}
    # Hash indexes are built only if a named file is absent or mismatched. This
    # also handles a renamed JAR without scanning every file per reference.
    indexes = {}
    def bundled_record(record):
        if any(matches_file(local['mods/'+name.casefold()], record['hashes'], record['length'], jar=True)
               for name in record['names'] if 'mods/'+name.casefold() in local):
            return True
        if not record['hashes']:
            return False
        kind = next(kind for kind in ('sha512','sha256','sha1','md5') if kind in record['hashes'])
        if kind not in indexes:
            index = {}
            for file in local.values():
                if matches_file(file, jar=True):
                    with file.open('rb') as stream:
                        digest = hashlib.file_digest(stream, kind).hexdigest().lower()
                    index.setdefault(digest, []).append(file)
            indexes[kind] = index
        return any(matches_file(file, record['hashes'], record['length'], jar=True)
                   for file in indexes[kind].get(record['hashes'][kind], []))
    missing, bundled = [], 0
    for item in references:
        identity = item.get('project_id', item.get('projectID')), item.get('file_id', item.get('fileID'))
        record = records.get(identity)
        if record and bundled_record(record):
            bundled += 1
        else:
            missing.append(item)
    return {'missing':missing, 'bundled':bundled, 'warnings':[]}
