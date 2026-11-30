"""Find authenticated Minecraft identities in local server login logs."""
import gzip
import json
from pathlib import Path
import re
import uuid

NAME = re.compile(r'[A-Za-z0-9_]{3,16}')
LOGIN = re.compile(r'^\[[^\]\r\n]{1,80}\] \[User Authenticator #\d+/INFO\](?: \[[^\]\r\n]{0,180}\])?: UUID of player ([A-Za-z0-9_]{3,16}) is ([0-9a-fA-F-]{32,36})\s*$')


def normalized_uuid(value):
    parsed = uuid.UUID(str(value))
    # Offline-mode UUIDs are version 3 and must not identify a正版 account.
    if parsed.version != 4:
        raise ValueError('没有找到正版玩家 UUID')
    return str(parsed)


def find_identities(servers, names):
    wanted = {str(name).lower() for name in names if NAME.fullmatch(str(name))}
    found = {}
    candidates = []
    for server in servers:
        cwd = Path(server['cwd'])
        if cwd.is_symlink():
            continue
        folder = cwd / 'logs'
        if folder.is_dir() and not folder.is_symlink():
            for path in folder.iterdir():
                if (path.is_file() and not path.is_symlink() and
                        not getattr(path.lstat(), 'st_file_attributes', 0) & 0x400 and
                        (path.suffix == '.log' or path.name.endswith('.log.gz'))):
                    candidates.append(path)
    candidates.sort(key=lambda path: path.stat().st_mtime, reverse=True)
    total = 0
    for path in candidates[:400]:
        if wanted <= found.keys() or total >= 128 * 1024**2:
            break
        opener = gzip.open if path.name.endswith('.gz') else open
        newest = {}
        try:
            with opener(path, 'rb') as stream:
                consumed = 0
                while consumed < 16 * 1024**2:
                    line = stream.readline(65536)
                    if not line:
                        break
                    consumed += len(line); total += len(line)
                    for match in LOGIN.finditer(line.decode('utf-8', errors='replace')):
                        name, value = match.groups()
                        if name.lower() not in wanted:
                            continue
                        try:
                            identity = normalized_uuid(value)
                        except ValueError:
                            continue
                        newest[name.lower()] = {'name': name, 'uuid': identity, 'source': str(path)}
        except (OSError, EOFError):
            continue
        for name, identity in newest.items():
            found.setdefault(name, identity)
    return found


def creator_from_logs(user, servers):
    name = user.get('minecraft_name', '')
    identity = find_identities(servers, [name]).get(name.lower())
    if not identity:
        raise ValueError('服务器登录日志中未找到此玩家的正版 UUID，请联系管理员核对游戏名。')
    return {'id': user['id'], 'username': user['username'],
            'minecraft_name': identity['name'], 'minecraft_uuid': identity['uuid']}
