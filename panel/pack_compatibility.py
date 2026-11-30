"""Narrow, hash-pinned fixes for known upstream dedicated-server defects."""
from pathlib import Path
import shutil

from bundled_mods import matches_file
from pack_analysis import PackError

# Upstream release: https://www.curseforge.com/minecraft/mc-mods/tombstone-revived/files/3012755
# DarkPacks' 4.2.2 / SevTech 3.1.5 changelog identifies this server-startup fix.
TOMBSTONE_OLD_SHA256 = 'e1994aab0608426d4e5dc5d6867a6777e686031e600d73d6fc507f8f4bd17966'
TOMBSTONE_FIXED_SHA256 = '175b89b99b44ade810ef22a8294333d949f3f2e1a456fba9f3ae7f93f5b4e352'
TOMBSTONE_FIXED_SHA1 = '5e534abf6073f1d4386afd45878852925399fb66'
TOMBSTONE_FIXED_NAME = 'tombstone-4.0.1-3.jar'
TOMBSTONE_URL = 'https://mediafilez.forgecdn.net/files/3012/755/'+TOMBSTONE_FIXED_NAME
FIX_MESSAGE = '已将 Tombstone 4.0.0-2 替换为官方 4.0.1-3，修复专用服务端加载 WorldClient 崩溃；客户端下载同步使用修复版。'


def compatible_files(analysis, files, cache, notify):
    """Return a new mapping; never mutate uploaded originals or unrelated mods."""
    mapping = dict(files)
    if analysis.get('minecraft') != '1.12.2' or analysis.get('loader_kind') != 'forge':
        return mapping, []
    affected = []
    for relative, file in mapping.items():
        path = Path(relative)
        if len(path.parts) < 2 or path.parts[0] != 'mods' or path.suffix.lower() != '.jar' or not path.name.lower().startswith('tombstone'):
            continue
        if matches_file(file, {'sha256':TOMBSTONE_OLD_SHA256}, jar=True):
            affected.append(relative)
    if not affected:
        return mapping, []
    from pack_prepare import fetch
    artifact = fetch(TOMBSTONE_URL, Path(cache)/'compatibility'/TOMBSTONE_FIXED_NAME,
                     {'sha256':TOMBSTONE_FIXED_SHA256, 'sha1':TOMBSTONE_FIXED_SHA1})
    if not matches_file(artifact, {'sha256':TOMBSTONE_FIXED_SHA256}, jar=True):
        raise PackError('Tombstone 官方兼容文件校验失败，未应用修复')
    target = 'mods/'+TOMBSTONE_FIXED_NAME
    if target in mapping and target not in affected and not matches_file(mapping[target], {'sha256':TOMBSTONE_FIXED_SHA256}, jar=True):
        raise PackError('Tombstone 兼容文件与包内其他版本冲突，请先检查模组版本')
    for relative in affected:
        mapping.pop(relative)
    mapping[target] = artifact
    notify(FIX_MESSAGE)
    return mapping, [FIX_MESSAGE]


def apply_server_fixes(analysis, destination, cache, notify):
    destination = Path(destination)
    files = {path.relative_to(destination).as_posix():path for path in (destination/'mods').rglob('*.jar') if path.is_file()}
    updated, warnings = compatible_files(analysis, files, cache, notify)
    if not warnings:
        return []
    # Write the verified replacement before removing only the exact bad artifact.
    for relative, artifact in updated.items():
        target = destination/relative
        if target != artifact:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(artifact, target)
    for relative in files.keys()-updated.keys():
        (destination/relative).unlink()
    return warnings
