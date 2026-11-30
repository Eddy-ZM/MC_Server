"""Upgrade only the stopped proxy's trusted selector JAR, with crash recovery."""
import copy
import hashlib
import json
from pathlib import Path
import re

from gateway_security import GatewayError, encode, plain, read, replace

TARGET = 'plugins/gateway-selector.jar'
JOURNAL = '.selector-upgrade.json'
BACKUPS = '.selector-backups'
SHA = re.compile(r'[a-f0-9]{64}')


def _sha(raw):
    return hashlib.sha256(raw).hexdigest() if raw is not None else None


def _valid_hash(value):
    return isinstance(value, str) and SHA.fullmatch(value) is not None


def _clear(path, expected):
    if read(path) != expected:
        raise GatewayError('入口组件升级记录已变化，已保留现场')
    path.unlink()


def _record(raw):
    def unique(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError('Duplicate field')
            result[key] = value
        return result
    try:
        value = json.loads(raw, object_pairs_hook=unique)
        if (not isinstance(value, dict) or set(value) != {'schema', 'target', 'old', 'new'} or
                type(value['schema']) is not int or value['schema'] != 1 or value['target'] != TARGET or
                not _valid_hash(value['old']) or not _valid_hash(value['new']) or value['old'] == value['new']):
            raise ValueError('Invalid journal')
        return value
    except (ValueError, TypeError, UnicodeError) as error:
        raise GatewayError('入口组件升级记录无效，已保留全部文件') from error


def _stopped(guard):
    if guard() is not True:
        raise GatewayError('请先停止入口代理，再升级组件；后台存档可以保留运行')


def _recover(info, root, target, journal, raw, guard):
    record = _record(raw)
    expected = info['hashes'][TARGET]
    if expected not in (record['old'], record['new']):
        raise GatewayError('入口组件登记与升级记录冲突，已保留全部文件')
    current = read(target)
    if _sha(current) not in (record['old'], record['new']):
        raise GatewayError('入口组件在升级期间被手动修改，已保留全部文件')
    saved = {}
    for checksum in (record['old'], record['new']):
        saved[checksum] = read(root / BACKUPS / ('gateway-selector-' + checksum + '.jar'))
        if _sha(saved[checksum]) != checksum:
            raise GatewayError('入口组件升级备份无法核实，已保留全部文件')
    _stopped(guard)
    if _sha(current) != expected:
        replace(target, saved[expected], current)
    _clear(journal, raw)


def upgrade_selector(info, artifact_path, metadata, *, guard, commit):
    """Return whether a trusted version was committed; caller holds its locks.

    guard() must return True only while the proxy is stopped. commit(info)
    persists the caller's original proxy dictionary. Backends are never touched.
    """
    if (not isinstance(info, dict) or not isinstance(info.get('cwd'), (str, Path)) or not isinstance(info.get('hashes'), dict) or
            not _valid_hash(info['hashes'].get(TARGET)) or not callable(guard) or not callable(commit)):
        raise GatewayError('入口代理组件登记无效')
    if (not isinstance(metadata, dict) or type(metadata.get('schema')) is not int or metadata['schema'] != 1 or
            type(metadata.get('protocol')) is not int or metadata['protocol'] != 1 or
            type(metadata.get('java_major')) is not int or metadata['java_major'] != 21 or
            not _valid_hash(metadata.get('sha256'))):
        raise GatewayError('可信入口组件校验清单无效')
    root = plain(Path(info.get('cwd', '')), exists=True, directory=True)
    target = plain(root / TARGET, exists=True, directory=False)
    artifact = plain(Path(artifact_path), exists=True, directory=False)
    new = read(artifact)
    if _sha(new) != metadata['sha256']:
        raise GatewayError('可信入口组件文件与校验清单不一致')
    journal = plain(root / JOURNAL)
    try:
        raw = read(journal, 8192)
        if raw is not None:
            _recover(info, root, target, journal, raw, guard)
        old = read(target)
        old_hash, new_hash = info['hashes'][TARGET], metadata['sha256']
        if _sha(old) != old_hash:
            raise GatewayError('现有入口组件被手动修改，未覆盖任何文件')
        if old_hash == new_hash:
            return False
        _stopped(guard)
        backups = plain(root / BACKUPS)
        backups.mkdir(exist_ok=True)
        plain(backups, exists=True, directory=True)
        for checksum, content in ((old_hash, old), (new_hash, new)):
            backup = plain(backups / ('gateway-selector-' + checksum + '.jar'))
            existing = read(backup)
            if existing is None:
                replace(backup, content, None)
            elif _sha(existing) != checksum:
                raise GatewayError('入口组件备份已有不同内容，未覆盖任何文件')
        raw = encode({'schema': 1, 'target': TARGET, 'old': old_hash, 'new': new_hash})
        replace(journal, raw, None)
        before = copy.deepcopy(info)
        try:
            _stopped(guard)
            replace(target, new, old)
            info['hashes'][TARGET] = new_hash
            commit(info)
        except Exception:
            info.clear()
            info.update(before)
            current = read(target)
            if _sha(current) == new_hash:
                _stopped(guard)
                replace(target, old, current)
            elif _sha(current) != old_hash:
                raise GatewayError('入口组件升级发生冲突，已保留恢复记录和全部文件')
            # The commit could have reached disk before raising. Keep the journal
            # so persisted old/new identity, rather than a guess, decides recovery.
            raise
        _clear(journal, raw)
        return True
    except OSError as error:
        raise GatewayError('入口组件升级暂时无法完成，原组件或恢复记录已保留，请联系管理员。') from error
