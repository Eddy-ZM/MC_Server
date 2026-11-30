"""Private, atomic website maintenance state and a self-contained 503 page."""
import json
from pathlib import Path
import threading

from gateway_security import plain, read, replace

MESSAGE = 'Your request has been received. The website is undergoing routine maintenance. Please try again later.'
RETRY_AFTER = 300
_LOCK = threading.RLock()
_MAX_STATE = 4096


class MaintenanceError(ValueError):
    pass


def _pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise MaintenanceError('维护记录包含重复字段')
        result[key] = value
    return result


def _decode(raw):
    if raw is None:
        return False
    try:
        value = json.loads(raw.decode('utf-8-sig'), object_pairs_hook=_pairs)
    except (ValueError, UnicodeError) as error:
        raise MaintenanceError('维护记录损坏，原文件已保留') from error
    if (not isinstance(value, dict) or set(value) != {'schema', 'enabled'} or
            type(value['schema']) is not int or value['schema'] != 1 or
            type(value['enabled']) is not bool):
        raise MaintenanceError('维护记录格式无效，原文件已保留')
    return value['enabled']


class MaintenanceStore:
    def __init__(self, path):
        self.path = Path(path)
        self.lock = _LOCK
        self.error = None
        self._bytes = None
        self._enabled = False
        self.snapshot()

    def _public(self):
        return {'enabled': self._enabled, 'retry_after': RETRY_AFTER, 'message': MESSAGE}

    def _failed_read(self, error):
        self._enabled = True
        self.error = '维护设置无法安全读取，已进入维护状态；请由管理员检查原文件。'
        return MaintenanceError(self.error)

    def snapshot(self):
        """Refresh current disk state; unreadable or damaged state fails closed."""
        with self.lock:
            try:
                raw = read(self.path, _MAX_STATE)
                enabled = _decode(raw)
            except (OSError, ValueError) as error:
                self._failed_read(error)
            else:
                self._bytes, self._enabled, self.error = raw, enabled, None
            return self._public()

    def set_enabled(self, enabled):
        """Compare against this instance's last read before an atomic write.

        A stale caller must refresh its snapshot before retrying. Other live
        instances share the write lock, so concurrent stale writes cannot win.
        """
        if type(enabled) is not bool:
            raise MaintenanceError('维护开关必须是布尔值')
        with self.lock:
            if self.error:
                raise MaintenanceError(self.error)
            try:
                current = read(self.path, _MAX_STATE)
                _decode(current)
            except (OSError, ValueError) as error:
                raise self._failed_read(error) from error
            if current != self._bytes:
                raise MaintenanceError('维护设置已被其他操作修改，请刷新后重试')
            if enabled == self._enabled:
                return self._public()
            raw = (json.dumps({'schema': 1, 'enabled': enabled}, separators=(',', ':')) + '\n').encode('ascii')
            try:
                parent = plain(self.path.parent)
                parent.mkdir(parents=True, exist_ok=True)
                plain(parent, exists=True, directory=True)
                replace(self.path, raw, current)
            except (OSError, ValueError) as error:
                raise MaintenanceError('维护设置未能安全保存，原文件已保留；请刷新后重试') from error
            self._bytes, self._enabled = raw, enabled
            return self._public()


def maintenance_page():
    return ('''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>503 Service Unavailable · 网站维护</title>
<style>
*{box-sizing:border-box}body{margin:0;min-height:100vh;min-height:100dvh;display:flex;flex-direction:column;background-color:#e9e7df;background-image:linear-gradient(90deg,#00000012 2px,transparent 2px),linear-gradient(#ffffff0c 2px,transparent 2px);background-size:48px 48px;color:#242b20;font-family:system-ui,-apple-system,"Segoe UI",sans-serif}
main{flex:1;display:grid;place-items:center;padding:28px 20px}.notice{width:100%;max-width:580px;text-align:center;padding:32px 24px;background:#faf9f5;border:4px solid #302c22;border-top:12px solid #3c8527;box-shadow:inset 0 4px #28591b,inset 0 -8px #9b7752;clip-path:polygon(0 8px,8px 8px,8px 0,calc(100% - 8px) 0,calc(100% - 8px) 8px,100% 8px,100% calc(100% - 8px),calc(100% - 8px) calc(100% - 8px),calc(100% - 8px) 100%,8px 100%,8px calc(100% - 8px),0 calc(100% - 8px))}
.code{font-size:14px;color:#4b5545;letter-spacing:.04em;font-family:ui-monospace,Consolas,monospace}h1{font-size:clamp(24px,5vw,34px);margin:16px 0}p{font-size:17px;line-height:1.8;margin:16px 0 26px}
.actions{display:flex;gap:14px;justify-content:center;flex-wrap:wrap}a{display:inline-block;padding:12px 22px;text-decoration:none;border:3px solid #383023;background:#ab8359;color:#201c15;box-shadow:inset 3px 3px #d2af80,inset -3px -3px #755235}a.primary{background:#3c8527;color:#fff;box-shadow:inset 3px 3px #64a74d,inset -3px -3px #28591b}a:active{transform:translateY(2px)}a:focus-visible{outline:3px solid #153f87;outline-offset:4px}
footer{text-align:center;font-size:12px;padding:16px 12px;border-top:1px solid #000;color:#f0ebda;background:#5f4734}
</style><script defer src="/maintenance.js"></script></head><body data-maintenance-page="true"><main><section class="notice" aria-labelledby="title">
<div class="code">HTTP 503 Service Unavailable</div><h1 id="title">网站正在维护</h1>
<p>''' + MESSAGE + '''</p><nav class="actions" aria-label="维护页面操作">
<a class="primary" href="/">重试</a><a href="/admin?login=1">管理员入口</a>
</nav></section></main><footer>© 2026 Minecraft Server Manage System</footer></body></html>
''').encode('utf-8')
