"""Recognize the pinned Velocity 2.7-to-2.8 config migration without trust loss.

Acceptance requires reproducing the exact original generator bytes and matching
the manager's already-trusted SHA-256. Unknown fields or changed settings cannot
be approved merely because a TOML parser accepts them.
"""
import hashlib
import re
import tomllib


PACKET_LIMITER = {'interval': 7, 'packets-per-second': -1,
                  'bytes-per-second': -1, 'decompressed-bytes-per-second': 5242880}


def _original_config(data):
    keys = {'config-version', 'bind', 'motd', 'online-mode', 'force-key-authentication',
            'player-info-forwarding-mode', 'forwarding-secret-file', 'announce-forge',
            'servers', 'forced-hosts', 'advanced', 'query', 'packet-limiter'}
    if set(data) != keys or data['config-version'] != '2.8':
        raise ValueError()
    for key, expected in (('motd', 'Minecraft World Selector'), ('online-mode', True),
                          ('force-key-authentication', True), ('forwarding-secret-file', 'forwarding.secret'),
                          ('announce-forge', True)):
        if type(data[key]) is not type(expected) or data[key] != expected:
            raise ValueError()
    address = data['bind']
    if not isinstance(address, str) or not re.fullmatch(r'[A-Za-z0-9.\[\]:-]{1,255}:[0-9]{1,5}', address):
        raise ValueError()
    if not 1 <= int(address.rsplit(':', 1)[1]) <= 65535:
        raise ValueError()
    forwarding = data['player-info-forwarding-mode']
    if forwarding not in {'modern', 'legacy'}:
        raise ValueError()
    limiter = data['packet-limiter']
    if not isinstance(limiter, dict) or limiter != PACKET_LIMITER or any(type(value) is not int for value in limiter.values()):
        raise ValueError()
    advanced = data['advanced']
    expected_advanced = {'login-ratelimit': 0, 'bungee-plugin-message-channel': True, 'show-ping-requests': False}
    if (not isinstance(advanced, dict) or advanced != expected_advanced or
            any(type(advanced.get(name)) is not type(value) for name, value in expected_advanced.items())):
        raise ValueError()
    if data['query'] != {'enabled': False} or type(data['query']['enabled']) is not bool:
        raise ValueError()
    servers = data['servers']
    if not isinstance(servers, dict) or not 2 <= len(servers) <= 258 or servers.get('try') != ['lobby'] or 'lobby' not in servers:
        raise ValueError()
    rendered = []
    for name, target in servers.items():
        if name == 'try':
            continue
        if not isinstance(name, str) or not re.fullmatch('[a-z0-9-]{1,40}', name):
            raise ValueError()
        if not isinstance(target, str) or not re.fullmatch(r'127\.0\.0\.1:[0-9]{1,5}', target):
            raise ValueError()
        if not 32000 <= int(target.rsplit(':', 1)[1]) <= 65515:
            raise ValueError()
        rendered.append(name + ' = "' + target + '"')
    host = address.rsplit(':', 1)[0]
    if data['forced-hosts'] != {host: ['lobby']}:
        raise ValueError()
    lines = ['config-version = "2.7"', 'bind = "' + address + '"',
             'motd = "Minecraft World Selector"', 'online-mode = true', 'force-key-authentication = true',
             'player-info-forwarding-mode = "' + forwarding + '"',
             'forwarding-secret-file = "forwarding.secret"', 'announce-forge = true', '[servers]', *rendered,
             'try = ["lobby"]', '[forced-hosts]', '"' + host + '" = ["lobby"]',
             '[advanced]', 'login-ratelimit = 0', 'bungee-plugin-message-channel = true',
             'show-ping-requests = false', '[query]', 'enabled = false', '']
    return '\n'.join(lines).encode('utf-8')


def recognized_velocity_rewrite(raw, expected_sha256):
    """True only for exact recorded bytes or the exact pinned safe migration."""
    if (not isinstance(raw, bytes) or len(raw) > 1024 * 1024 or
            not isinstance(expected_sha256, str) or not re.fullmatch('[a-f0-9]{64}', expected_sha256)):
        return False
    if hashlib.sha256(raw).hexdigest() == expected_sha256:
        return True
    try:
        original = _original_config(tomllib.loads(raw.decode('utf-8')))
    except (ValueError, TypeError, KeyError, UnicodeError):
        return False
    return hashlib.sha256(original).hexdigest() == expected_sha256
