"""Normalize the gateway's supported Krypton compression without rewriting TOML."""
import math
from pathlib import Path
import re
import tomllib
import zipfile
import zlib

KRYPTON_CONFIG = 'config/krypton_fnp-common.toml'
MAX_CONFIG_BYTES = 64 * 1024
_KEY = r'(?:algorithm|"algorithm"|\'algorithm\')'
_PREFIX = r'(?:(?:compression|"compression"|\'compression\')[ \t]*\.[ \t]*)?'
_VALUE = re.compile(r'(?m)^[ \t]*' + _PREFIX + _KEY +
                    r'[ \t]*=[ \t]*(?P<value>"(?:[^"\\\r\n]|\\.)*"|\'[^\'\r\n]*\')')


def has_krypton(mapping) -> bool:
    """Recognize Forge's exact mod ID from bounded archive metadata, not its name."""
    for name, path in mapping.items():
        if not name.startswith('mods/') or not name.lower().endswith('.jar'):
            continue
        try:
            path = Path(path)
            if path.is_symlink() or getattr(path.lstat(), 'st_file_attributes', 0) & 0x400:
                continue
            if path.stat().st_size > 64 * 1024 * 1024:
                continue
            with zipfile.ZipFile(path) as archive:
                if len(archive.infolist()) > 16384:
                    continue
                entries = [entry for entry in archive.infolist() if entry.filename == 'META-INF/mods.toml']
                if len(entries) != 1 or entries[0].file_size > MAX_CONFIG_BYTES:
                    continue
                with archive.open(entries[0]) as stream:
                    raw = stream.read(MAX_CONFIG_BYTES + 1)
                if len(raw) > MAX_CONFIG_BYTES:
                    continue
            metadata = tomllib.loads(raw.decode('utf-8-sig'))
            mods = metadata.get('mods')
            if isinstance(mods, list) and any(isinstance(mod, dict) and mod.get('modId') == 'krypton_fnp' for mod in mods):
                return True
        except (OSError, ValueError, UnicodeError, zipfile.BadZipFile, RuntimeError, EOFError, zlib.error):
            continue
    return False


def _same(left, right):
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(_same(left[key], right[key]) for key in left)
    if isinstance(left, list):
        return len(left) == len(right) and all(_same(a, b) for a, b in zip(left, right))
    if isinstance(left, float) and math.isnan(left):
        return math.isnan(right)
    return left == right


def normalize_krypton_config(raw: bytes) -> bytes:
    """Return identical bytes or change only compression.algorithm from ZSTD to ZLIB."""
    if not isinstance(raw, bytes) or len(raw) > MAX_CONFIG_BYTES:
        raise ValueError('Krypton 配置必须为不超过 64 KiB 的 UTF-8 文件')
    try:
        text = raw.decode('utf-8-sig')
        model = tomllib.loads(text)
    except (UnicodeError, tomllib.TOMLDecodeError, RecursionError) as error:
        raise ValueError('Krypton 配置不是有效的 UTF-8 TOML') from error
    compression = model.get('compression')
    algorithm = compression.get('algorithm') if isinstance(compression, dict) else None
    if algorithm not in ('ZSTD', 'ZLIB'):
        raise ValueError('Krypton compression.algorithm 缺失或不是受支持的 ZSTD/ZLIB')
    if algorithm == 'ZLIB':
        return raw
    wanted = dict(model)
    wanted['compression'] = dict(compression, algorithm='ZLIB')
    matches = list(_VALUE.finditer(text))
    if len(matches) > 64:
        raise ValueError('Krypton algorithm 配置项过多，无法安全定位')
    candidates = []
    for match in matches:
        token = match['value']
        try:
            if tomllib.loads('value=' + token)['value'] != 'ZSTD':
                continue
            replacement = token[0] + 'ZLIB' + token[0]
            changed = text[:match.start('value')] + replacement + text[match.end('value'):]
            if _same(tomllib.loads(changed), wanted):
                candidates.append(changed)
        except (tomllib.TOMLDecodeError, RecursionError):
            continue
    if len(candidates) != 1:
        raise ValueError('无法唯一定位 Krypton compression.algorithm 配置项')
    bom = b'\xef\xbb\xbf' if raw.startswith(b'\xef\xbb\xbf') else b''
    return bom + candidates[0].encode('utf-8')
