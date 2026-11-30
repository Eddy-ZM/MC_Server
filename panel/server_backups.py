"""Reversible archival of an already-stopped registered Minecraft project.

The caller must hold its action/configuration locks and recheck process state.
This module never stops a process or removes original server files recursively.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import stat

from pack_analysis import _archive_path

MAX_TREE_ENTRIES = 500000
MAX_TREE_BYTES = 4 * 1024**4
MAX_ATTACHMENTS = 128
MAX_ATTACHMENT_BYTES = 32 * 1024**3
MIN_FREE_BYTES = 16 * 1024**2
MAX_METADATA_BYTES = 4 * 1024**2


class BackupError(ValueError):
    """A backup could not be safely completed or restored."""


def _checked(path, *, existing=True, directory=None):
    path = Path(path)
    if not path.is_absolute():
        raise BackupError('备份路径必须是绝对路径')
    # lstat also catches dangling links, unlike exists(). Check parents before
    # resolving so no external target is inspected through a reparse path.
    for item in (*reversed(path.parents), path):
        try:
            info = item.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise BackupError('备份路径不能包含链接或重解析点')
        if item != path and not stat.S_ISDIR(info.st_mode):
            raise BackupError('备份路径的父级不是普通目录')
    if path.resolve(strict=existing) != path:
        raise BackupError('备份路径不能包含重定向或非规范路径')
    if existing:
        info = path.lstat()
        if directory is True and not stat.S_ISDIR(info.st_mode):
            raise BackupError('备份源不是普通目录')
        if directory is False and not stat.S_ISREG(info.st_mode):
            raise BackupError('备份附件不是普通文件')
        if directory is None and not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
            raise BackupError('备份内容不是普通文件或目录')
    return path


def _within(path, root):
    try:
        return Path(path).is_relative_to(root)
    except (TypeError, ValueError):
        return False


def backup_source(entry, peers, server_root):
    """Archive the whole top-level project, including a nested cwd's siblings."""
    if not isinstance(entry, dict) or not isinstance(entry.get('id'), str):
        raise BackupError('服务器登记信息无效')
    root = _checked(server_root, directory=True)
    try:
        cwd = _checked(entry['cwd'], directory=True)
        script = _checked(entry['script'], directory=False)
    except (KeyError, TypeError) as error:
        raise BackupError('服务器登记路径无效') from error
    if cwd == root or not _within(cwd, root):
        raise BackupError('服务器目录必须位于开服根目录下的独立项目中')
    relative = cwd.relative_to(root)
    source = _checked(root/relative.parts[0], directory=True)
    if not _within(script, source):
        raise BackupError('启动文件不属于此服务器项目，未移动任何服务器文件')
    for peer in peers:
        if not isinstance(peer, dict):
            raise BackupError('服务器登记列表无效')
        if peer.get('id') == entry['id']:
            continue
        for key in ('cwd', 'script'):
            value = peer.get(key)
            if not isinstance(value, str):
                raise BackupError('其他服务器登记路径无效')
            path = _checked(value, existing=False)
            if _within(path, source):
                raise BackupError('此项目目录还包含其他服务器，不能整体删除')
    return source


def _tree_summary(source):
    source = _checked(source, directory=True)
    entries = total = 0
    def fail(error):
        raise error
    for folder, directories, files in os.walk(source, followlinks=False, onerror=fail):
        for name in directories+files:
            path = _checked(Path(folder)/name)
            info = path.lstat()
            entries += 1
            if stat.S_ISREG(info.st_mode):
                total += info.st_size
            if entries > MAX_TREE_ENTRIES or total > MAX_TREE_BYTES:
                raise BackupError('服务器备份内容超过检查上限，请联系主机管理员处理')
    return {'entries':entries, 'bytes':total}


def _digest(path):
    with Path(path).open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()


def _write_manifest(path, value):
    raw = (json.dumps(value, ensure_ascii=False, indent=2)+'\n').encode('utf-8')
    if len(raw) > MAX_METADATA_BYTES:
        raise BackupError('服务器恢复信息超过备份上限')
    temporary = path.with_name(path.name+'.'+secrets.token_hex(8)+'.tmp')
    try:
        with temporary.open('xb') as output:
            output.write(raw); output.flush(); os.fsync(output.fileno())
        temporary.replace(path)
    finally:
        if temporary.exists():
            temporary.unlink()


class ServerBackup:
    def __init__(self, path, source, manifest):
        self.path = path
        self.name = path.name
        self.source = source
        self.server_path = path/'server'
        self._manifest = manifest
        self._moved = False
        self._committed = False

    def commit(self):
        if self._committed:
            return
        if not self._moved:
            raise BackupError('服务器备份尚未移动完成')
        _checked(self.path, directory=True)
        _checked(self.server_path, directory=True)
        self._manifest['status'] = 'complete'
        _write_manifest(self.path/'backup.json', self._manifest)
        self._committed = True

    def rollback(self, *, allow_committed=False):
        if self._committed and not allow_committed:
            raise BackupError('备份已经提交，不能在事务中自动恢复')
        if not self._moved:
            return
        _checked(self.path, directory=True)
        _checked(self.server_path, directory=True)
        _checked(self.source, existing=False)
        if self.source.exists():
            raise BackupError('原服务器位置已被占用，备份保留但未覆盖现有目录')
        self.server_path.rename(self.source)
        self._moved = False
        self._committed = False
        self._manifest['status'] = 'rolled_back'
        _write_manifest(self.path/'backup.json', self._manifest)


def recover_backup(path, expected_source, operation_id, *, allow_committed=False):
    """Restore one journal-selected, matching uncommitted backup after a crash.

    The caller supplies the trusted original source and operation token. This
    function never discovers directories or trusts an arbitrary manifest source.
    A committed backup and a mismatching token are normally left intact. Only
    callers holding a matching recovery journal may set allow_committed=True.
    """
    if not isinstance(operation_id, str) or not operation_id:
        raise BackupError('服务器恢复操作标识无效')
    path = _checked(path, existing=False)
    source = _checked(expected_source, existing=False)
    if _within(path, source) or _within(source, path):
        raise BackupError('恢复备份与服务器原位置不能重叠')
    if not path.exists():
        return False
    _checked(path, directory=True)
    manifest_path = _checked(path/'backup.json', directory=False)
    if manifest_path.stat().st_size > MAX_METADATA_BYTES:
        raise BackupError('服务器恢复信息超过备份上限')
    try:
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    except (ValueError, UnicodeError) as error:
        raise BackupError('服务器恢复信息损坏') from error
    if not isinstance(manifest, dict) or manifest.get('schema') != 1:
        raise BackupError('服务器恢复信息格式无效')
    metadata = manifest.get('metadata')
    if (manifest.get('source') != str(source) or not isinstance(metadata, dict)
            or metadata.get('operation_id') != operation_id):
        return False
    status = manifest.get('status')
    if status == 'complete' and not allow_committed:
        return False
    if status not in ('prepared', 'archived', 'rolled_back', 'complete'):
        raise BackupError('服务器恢复事务状态无效')
    server = _checked(path/'server', existing=False)
    if not server.exists():
        return False
    _tree_summary(server)
    transaction = ServerBackup(path, source, manifest)
    transaction._moved = True
    transaction._committed = status == 'complete'
    transaction.rollback(allow_committed=allow_committed)
    return True


def backup_server(entry, peers, server_root, backup_root, metadata=None, attachments=None):
    """Move one verified project into a unique backup, returning a transaction.

    Attachments are copied and verified before the server moves. Failure before
    return restores the server; failure in the caller can use rollback().
    """
    source = backup_source(entry, peers, server_root)
    root = _checked(server_root, directory=True)
    backup_root = _checked(backup_root, existing=False)
    if _within(backup_root, root) or _within(root, backup_root):
        raise BackupError('备份根目录必须与开服根目录分离')
    summary = _tree_summary(source)
    attachments = {} if attachments is None else attachments
    if not isinstance(attachments, dict) or len(attachments) > MAX_ATTACHMENTS:
        raise BackupError('备份附件列表无效或数量过多')
    prepared = []
    seen_names = set()
    size = 0
    for name, file in attachments.items():
        if not isinstance(name, str):
            raise BackupError('备份附件名无效')
        try:
            relative = _archive_path(name)
        except ValueError as error:
            raise BackupError('备份附件名无效') from error
        if len(relative.parts) != 1 or name.endswith('/'):
            raise BackupError('备份附件名只能是普通文件名')
        if name.casefold() in seen_names:
            raise BackupError('备份附件名重复')
        seen_names.add(name.casefold())
        path = _checked(file, directory=False)
        if _within(path, source):
            raise BackupError('备份附件必须位于服务器项目之外，才能保留原附件位置')
        size += path.stat().st_size
        if size > MAX_ATTACHMENT_BYTES:
            raise BackupError('备份附件总大小超过上限')
        prepared.append((name, path))
    # Serialize before any filesystem mutation. This also creates an isolated
    # copy so later caller mutations cannot alter the recorded restore entry.
    try:
        recorded = json.loads(json.dumps({'server':entry, 'metadata':metadata or {}}, ensure_ascii=False))
    except (TypeError, ValueError) as error:
        raise BackupError('服务器恢复信息不可序列化') from error
    if len(json.dumps(recorded, ensure_ascii=False).encode('utf-8')) > MAX_METADATA_BYTES:
        raise BackupError('服务器恢复信息超过备份上限')
    backup_root.mkdir(parents=True, exist_ok=True)
    _checked(backup_root, directory=True)
    if source.stat().st_dev != backup_root.stat().st_dev:
        raise BackupError('服务器与备份目录必须位于同一卷，以便完整移动和恢复')
    if shutil.disk_usage(backup_root).free < size+MIN_FREE_BYTES:
        raise BackupError('服务器备份可用空间不足，未删除服务器')
    label = re.sub(r'[\x00-\x1f<>:"/\\|?*%&^!]', '_', source.name).strip(' .')[:80] or 'MinecraftServer'
    port = entry.get('port')
    if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
        raise BackupError('服务器端口无效')
    name = label+'_'+str(port)+'_'+datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')+'_'+secrets.token_hex(6)
    path = backup_root/name
    path.mkdir()
    manifest = {'schema':1, 'created_at':datetime.now(timezone.utc).isoformat(),
                'source':str(source), **recorded, 'tree':summary, 'attachments':{}, 'status':'prepared'}
    transaction = ServerBackup(path, source, manifest)
    try:
        if prepared:
            (path/'attachments').mkdir()
        for name, file in prepared:
            destination = path/'attachments'/name
            before = _digest(file)
            shutil.copy2(file, destination)
            _checked(destination, directory=False)
            if _digest(destination) != before or _digest(file) != before:
                raise BackupError('备份附件校验失败，未删除服务器')
            manifest['attachments'][name] = {'size':destination.stat().st_size, 'sha256':before}
        _write_manifest(path/'backup.json', manifest)
        # Recheck just before rename; no cross-volume copy/delete fallback.
        _tree_summary(source)
        _checked(path, directory=True)
        source.rename(transaction.server_path)
        transaction._moved = True
        _tree_summary(transaction.server_path)
        manifest['status'] = 'archived'
        _write_manifest(path/'backup.json', manifest)
        return transaction
    except BaseException:
        if transaction._moved:
            transaction.rollback()
        raise
