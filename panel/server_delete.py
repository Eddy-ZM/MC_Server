"""Administrator deletion: archive first, then withdraw registration and downloads.

The HTTP caller owns the account and action locks. This service serializes with
launch/import registration, shutdown processing and catalog publication as well.
"""
import base64
import json
import logging
import os
from pathlib import Path
import secrets

from downloads import CATALOG_LOCK
from external import ExternalDiscovery
from server_backups import backup_server, backup_source

LOG = logging.getLogger('mc-start')
BACKUP_ROOT = Path(r'D:\MinecraftServer_Backup')
CLIENT_ROOT = Path(r'D:\MinecraftClientDownloads')
MAX_STATE_BYTES = 4 * 1024**2


def _read(path):
    path = Path(path)
    if path.resolve() != path or path.is_symlink():
        raise ValueError('管理文件路径无效')
    for item in (path, *path.parents):
        if item.exists() and getattr(item.lstat(), 'st_file_attributes', 0) & 0x400:
            raise ValueError('管理文件路径不能包含重解析点')
    if not path.exists():
        return None
    if not path.is_file() or path.stat().st_size > MAX_STATE_BYTES:
        raise ValueError('管理文件无法安全读取')
    return path.read_bytes()


def _encoded(data):
    return json.dumps(data, ensure_ascii=False, indent=2).encode('utf-8')


def _write(path, data, expected):
    """Replace exactly the version inspected; never clobber a manual edit."""
    path = Path(path)
    if _read(path) != expected:
        raise ValueError('管理文件已被其他程序修改，请刷新后重试')
    if data is None:
        if expected is not None:
            path.unlink()
        return
    temporary = path.with_name(path.name+'.delete-'+secrets.token_hex(8)+'.tmp')
    try:
        with temporary.open('xb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if _read(path) != expected:
            raise ValueError('管理文件已被其他程序修改，请刷新后重试')
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


class ServerDeletion:
    def __init__(self, manager, shutdowns, downloads, config_path, backup_root=BACKUP_ROOT):
        self.manager, self.shutdowns, self.downloads = manager, shutdowns, downloads
        self.config_path, self.backup_root = Path(config_path), Path(backup_root)
        self.journal = self.config_path.parent/'server-delete-pending.json'

    def _stopped(self, entry):
        self.manager.discovery.scan(force=True)
        current = self.manager.status(entry)
        plan = self.shutdowns.snapshot(entry['id'])
        return (current['state'] in {'stopped', 'ended'} and current['can_start'] and
                not self.manager.discovery.failed and
                not (plan and plan['status'] in {'scheduled', 'stopping'}))

    def delete(self, key, actor_id):
        with self.shutdowns.lock, self.manager.lock, CATALOG_LOCK, self.downloads.lock:
            return self._delete(key, actor_id)

    def _delete(self, key, actor_id):
        entry = self.manager.servers.get(key)
        if entry is None:
            return 404, {'error':'服务器不存在'}
        if self.journal.exists():
            return 503, {'error':'之前的删除操作需要恢复，请联系主机管理员重启网站'}
        archive = None
        changed = []
        records = []
        previous = None
        journal_written = False
        try:
            if not self._stopped(entry):
                return 409, {'error':'请等待服务器完全关闭后再删除；状态不明时不能删除'}
            config_bytes = _read(self.config_path)
            config = json.loads(config_bytes.decode('utf-8-sig'))
            if (config['servers'] != self.manager.config['servers'] or
                    config['server_root'] != self.manager.config['server_root']):
                return 409, {'error':'服务器配置已变化，请先重启网站刷新目录'}
            peers = list(self.manager.servers.values())
            source = backup_source(entry, peers, Path(config['server_root']))
            remaining = [item for item in config['servers'] if item['id'] != key]
            discovery = ExternalDiscovery(remaining)
            config['servers'] = remaining
            state_bytes = _read(self.manager.state_path)
            shutdown_bytes = _read(self.shutdowns.state_path)
            # Do not publish a stale in-memory state over a manual disk edit.
            if (state_bytes is not None and json.loads(state_bytes) != self.manager.started or
                    shutdown_bytes is not None and json.loads(shutdown_bytes) != self.shutdowns.plans):
                return 409, {'error':'服务器状态文件已变化，请刷新网站后重试'}
            state = {k:v for k,v in self.manager.started.items() if k != key}
            plans = {k:v for k,v in self.shutdowns.plans.items() if k != key}
            records = [(self.config_path, config_bytes, _encoded(config)),
                       (self.manager.state_path, state_bytes, _encoded(state)),
                       (self.shutdowns.state_path, shutdown_bytes, _encoded(plans))]
            attachments, client = {}, None
            catalog_path = self.downloads.root/'catalog.json'
            catalog_bytes = _read(catalog_path)
            if catalog_bytes is not None:
                catalog = json.loads(catalog_bytes.decode('utf-8-sig'))
                client = catalog['packages'].pop(key, None)
                if client is not None:
                    attachments['client.zip'] = self.downloads.safe_path(client['filename'])
                    records.append((catalog_path, catalog_bytes, _encoded(catalog)))
            operation = secrets.token_hex(16)
            metadata = {'operation_id':operation, 'deleted_by':actor_id,
                        'launch_state':self.manager.started.get(key),
                        'shutdown':self.shutdowns.plans.get(key), 'client_package':client}
            for path, _, _ in records:
                if Path(path).is_relative_to(source):
                    raise ValueError('管理文件位于待删除目录内，无法安全删除')
            journal = {'schema':1, 'operation_id':operation, 'server_id':key,
                       'source':str(source), 'backup_root':str(self.backup_root),
                       'files':[{'path':str(path),
                                 'old':None if old is None else base64.b64encode(old).decode('ascii'),
                                 'new':base64.b64encode(new).decode('ascii')}
                                for path, old, new in records]}
            journal_bytes = _encoded(journal)
            if len(journal_bytes) > MAX_STATE_BYTES:
                raise ValueError('服务器删除恢复记录过大')
            _write(self.journal, journal_bytes, None)
            journal_written = True
            archive = backup_server(entry, peers, Path(config['server_root']), self.backup_root,
                                    metadata=metadata, attachments=attachments)
            # Tree inspection and client copying can take time. Recheck host
            # processes before withdrawing the registration, and restore on a race.
            if not self._stopped(entry):
                raise ValueError('服务器在备份期间启动，已取消删除')
            for record in records:
                _write(record[0], record[2], record[1])
                changed.append(record)
            previous = (list(self.manager.config['servers']), self.manager.servers,
                        self.manager.discovery, self.manager.started, self.manager.children,
                        self.shutdowns.plans)
            self.manager.config['servers'] = remaining
            self.manager.servers = {item['id']:item for item in remaining}
            self.manager.discovery, self.manager.started = discovery, state
            self.manager.children = {k:v for k,v in self.manager.children.items() if k != key}
            self.shutdowns.plans = plans
            self.shutdowns._publish()
            self.downloads.stamp = None
            archive.commit()
            _write(self.journal, None, journal_bytes)
            return 200, {'message':'服务器已删除并保留备份。', 'backup_name':archive.name}
        except Exception:
            if previous is not None:
                (servers, self.manager.servers, self.manager.discovery, self.manager.started,
                 self.manager.children, self.shutdowns.plans) = previous
                self.manager.config['servers'] = servers
                self.shutdowns._publish()
            rollback_failed = False
            for path, old, new in reversed(changed):
                try:
                    _write(path, old, new)
                except Exception:
                    rollback_failed = True
                    LOG.exception('Server deletion metadata rollback requires recovery')
            if archive is not None:
                try:
                    archive.rollback(allow_committed=True)
                except Exception:
                    rollback_failed = True
                    LOG.exception('Server deletion backup requires recovery')
            if 'source' in locals() and not source.is_dir():
                rollback_failed = True
            self.downloads.stamp = None
            if not rollback_failed and journal_written:
                try:
                    _write(self.journal, None, journal_bytes)
                except (OSError, ValueError):
                    rollback_failed = True
            LOG.exception('Server deletion did not complete')
            return 503, {'error':('删除未完成，备份已保留，请联系主机管理员恢复' if rollback_failed else
                                  '删除未完成，原服务器已保留，请检查磁盘空间和文件占用后重试')}


def recover_pending(config_path, state_path, shutdown_path, catalog_path, backup_root=BACKUP_ROOT):
    """Roll back only our private unfinished transaction before loading inventory.

    A process interruption between moving the project and replacing config must
    not leave the gateway unable to boot. No completed, unrelated backup is moved.
    Unexpected manual edits or duplicate sources require operator intervention.
    """
    from server_backups import recover_backup
    config_path, backup_root = Path(config_path), Path(backup_root)
    journal_path = config_path.parent/'server-delete-pending.json'
    raw = _read(journal_path)
    if raw is None:
        return False
    journal = json.loads(raw.decode('utf-8'))
    allowed = {str(Path(path)) for path in (config_path, state_path, shutdown_path, catalog_path)}
    if (journal.get('schema') != 1 or journal.get('backup_root') != str(backup_root) or
            not isinstance(journal.get('operation_id'), str) or
            len(journal['operation_id']) != 32 or
            not isinstance(journal.get('files'), list) or not 3 <= len(journal['files']) <= 4):
        raise ValueError('Unrecognized server deletion recovery record')
    records, seen = [], set()
    for item in journal['files']:
        path = Path(item['path'])
        if str(path) not in allowed or str(path) in seen:
            raise ValueError('Unexpected server deletion recovery path')
        seen.add(str(path))
        old = None if item['old'] is None else base64.b64decode(item['old'], validate=True)
        new = base64.b64decode(item['new'], validate=True)
        current = _read(path)
        if current not in (old, new):
            raise ValueError('Server deletion recovery conflicts with a manual edit')
        records.append((path, old, current))
    config_record = next((item for item in records if item[0] == config_path), None)
    if config_record is None or config_record[1] is None:
        raise ValueError('Missing original server deletion configuration')
    original = json.loads(config_record[1].decode('utf-8-sig'))
    entry = next((item for item in original['servers'] if item['id'] == journal['server_id']), None)
    if entry is None:
        raise ValueError('Missing original server deletion entry')
    source = Path(journal['source'])
    root = Path(original['server_root'])
    if (source.parent != root or source == root or
            not Path(entry['cwd']).is_relative_to(source) or
            not Path(entry['script']).is_relative_to(source)):
        raise ValueError('Invalid server deletion recovery source')
    matches = []
    if backup_root.exists():
        _read(backup_root/'nonexistent-recovery-check')
        for index, candidate in enumerate(backup_root.iterdir()):
            if index >= 10000:
                raise ValueError('Too many backup entries to recover safely')
            if not candidate.is_dir() or candidate.is_symlink():
                continue
            try:
                manifest_raw = _read(candidate/'backup.json')
                if manifest_raw is None:
                    continue
                manifest = json.loads(manifest_raw.decode('utf-8'))
                if not isinstance(manifest, dict) or not isinstance(manifest.get('metadata'), dict):
                    continue
            except (OSError, ValueError):
                # A damaged, unrelated historical backup cannot block recovery
                # of a valid transaction. A missing matching source still fails.
                continue
            if manifest.get('metadata', {}).get('operation_id') == journal['operation_id']:
                matches.append(candidate)
    if len(matches) > 1:
        raise ValueError('Ambiguous server deletion recovery backup')
    if matches:
        recover_backup(matches[0], source, journal['operation_id'], allow_committed=True)
    if not source.is_dir():
        raise ValueError('Server deletion recovery source is unavailable')
    # Validate the restored registered project before making it visible again.
    backup_source(entry, original['servers'], root)
    for path, old, current in reversed(records):
        if current != old:
            _write(path, old, current)
    _write(journal_path, None, raw)
    LOG.warning('Recovered an interrupted server deletion; original server restored')
    return True
