"""Private, persistent permission switch for ordinary players' pack imports."""
import json
from pathlib import Path
import threading

from gateway_security import plain, read, replace

_LOCK = threading.RLock()
_MAX_STATE = 4096


class ImportPolicyError(ValueError):
    pass


def _pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ImportPolicyError('玩家导入设置包含重复字段')
        result[key] = value
    return result


def _decode(raw):
    if raw is None:
        return True
    try:
        value = json.loads(raw.decode('utf-8-sig'), object_pairs_hook=_pairs)
    except (ValueError, UnicodeError) as error:
        raise ImportPolicyError('玩家导入设置损坏，原文件已保留') from error
    if (not isinstance(value, dict) or set(value) != {'schema', 'enabled'} or
            type(value['schema']) is not int or value['schema'] != 1 or
            type(value['enabled']) is not bool):
        raise ImportPolicyError('玩家导入设置格式无效，原文件已保留')
    return value['enabled']


class ImportPolicyStore:
    def __init__(self, path):
        self.path = Path(path)
        self.lock = _LOCK
        self.error = None
        self._bytes = None
        self._enabled = True
        self.snapshot()

    def _public(self):
        return {'enabled': self._enabled}

    def _failed_read(self):
        self._enabled = False
        self.error = '玩家导入设置无法安全读取，已暂停普通玩家导入；请由管理员检查原文件。'
        return ImportPolicyError(self.error)

    def snapshot(self):
        """Refresh disk state; invalid state disables ordinary-player imports."""
        with self.lock:
            try:
                raw = read(self.path, _MAX_STATE)
                enabled = _decode(raw)
            except (OSError, ValueError):
                self._failed_read()
            else:
                self._bytes, self._enabled, self.error = raw, enabled, None
            return self._public()

    def set_enabled(self, enabled):
        """Atomically update only the last observed version of the state file."""
        if type(enabled) is not bool:
            raise ImportPolicyError('玩家导入开关必须是布尔值')
        with self.lock:
            if self.error:
                raise ImportPolicyError(self.error)
            try:
                current = read(self.path, _MAX_STATE)
                _decode(current)
            except (OSError, ValueError) as error:
                raise self._failed_read() from error
            if current != self._bytes:
                raise ImportPolicyError('玩家导入设置已被其他操作修改，请刷新后重试')
            if enabled == self._enabled:
                return self._public()
            raw = (json.dumps({'schema': 1, 'enabled': enabled}, separators=(',', ':')) + '\n').encode('ascii')
            try:
                parent = plain(self.path.parent)
                parent.mkdir(parents=True, exist_ok=True)
                plain(parent, exists=True, directory=True)
                replace(self.path, raw, current)
            except (OSError, ValueError) as error:
                raise ImportPolicyError('玩家导入设置未能安全保存，原文件已保留；请刷新后重试') from error
            self._bytes, self._enabled = raw, enabled
            return self._public()
