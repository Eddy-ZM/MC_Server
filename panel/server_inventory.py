"""Read-only discovery of owner-installed servers; never executes pack content."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re

from pack_analysis import PackError, analyze_pack, _java_major
from pack_prepare import select_java

MAX_PROPERTIES = 1024**2
MAX_SCRIPT = 256*1024
MAX_DEPTH = 4
MAX_DIRECTORIES = 10000
EXCLUDED = {'.panel-gateways','world', 'worlds', 'saves', 'playerdata', 'players', 'mods', 'libraries', 'logs',
            'crash-reports', 'runtime', 'runtimes', 'versions', 'cache', '.cache', '.git',
            'node_modules', 'uploads', 'jobs', 'sandbox', 'extracted', 'resourcepacks', 'assets',
            'config', 'defaultconfigs', 'kubejs', 'scripts', 'datapacks', 'verification', 'maintenance'}
ARCHIVE = re.compile(r'backup|archive|diagnostic', re.I)
SCRIPTS = ('run.bat', 'startserver.bat', 'serverstart.bat', 'start-server.bat', 'start.bat')
HELPER_SCRIPT = re.compile(r'install|uninstall|update|setup|repair|backup|restore|cleanup|client|stop|diagnostic|卸载|安装|修复|更新|备份|恢复|客户端|关服|停止', re.I)
PROP = re.compile(r'^\s*(server-port|online-mode|enable-rcon|rcon\.port)\s*(?:[=:]\s*|\s+)(.*?)\s*$')
PORT_SUFFIX = re.compile(r'_\((\d{4,5})\)$')


def _plain(path):
    return not path.is_symlink() and not (getattr(path.lstat(), 'st_file_attributes', 0)&0x400)


def _canonical(path):
    return os.path.normcase(os.path.abspath(os.fspath(path))).casefold()


def _text(path, limit):
    if not _plain(path) or not path.is_file():
        raise PackError('文件不是普通文件')
    with path.open('rb') as source:
        raw = source.read(limit+1)
    if len(raw)>limit:
        raise PackError('配置或启动脚本超过大小限制')
    if b'\x00' in raw:
        raise PackError('配置或启动脚本编码不受支持')
    try:
        return raw.decode('utf-8-sig')
    except UnicodeDecodeError:
        return raw.decode('latin-1')


def _properties(path):
    result = {}
    for line in _text(path, MAX_PROPERTIES).splitlines():
        if line.lstrip().startswith(('#', '!')):
            continue
        match = PROP.fullmatch(line)
        if not match:
            continue
        key, value = match.groups()
        if key in result and result[key]!=value:
            raise PackError('服务端配置存在冲突的重复键')
        result[key] = value
    raw_port = result.get('server-port', '')
    if not re.fullmatch(r'[0-9]{4,5}', raw_port) or not 1024<=int(raw_port)<=65515:
        raise PackError('server-port 必须为 1024 至 65515')
    online = result.get('online-mode')
    if online not in ('true', 'false'):
        raise PackError('online-mode 缺失或无效')
    return {'port':int(raw_port), 'online':online=='true'}


def _script(root):
    files = {}
    fallback = []
    for path in root.iterdir():
        if path.name.lower() in SCRIPTS:
            if not _plain(path) or not path.is_file():
                raise PackError('启动脚本不可使用链接')
            files.setdefault(path.name.lower(), []).append(path)
        elif path.suffix.lower()=='.bat' and _plain(path) and path.is_file() and not HELPER_SCRIPT.search(path.stem):
            fallback.append(path)
    for name in SCRIPTS:
        choices = files.get(name, [])
        if len(choices)>1:
            raise PackError('启动脚本名称存在大小写冲突')
        if choices:
            chosen = choices[0]
            text = _text(chosen, MAX_SCRIPT)
            # These are trusted local owner scripts. Select a known conventional
            # entry, without executing it or rewriting its commands.
            if not text.strip():
                raise PackError('启动脚本为空')
            return chosen, text
    if len(fallback)>64:
        raise PackError('可选 BAT 脚本过多，无法安全确定开服入口')
    launchers=[]
    for path in sorted(fallback,key=lambda item:item.name.casefold()):
        text=_text(path,MAX_SCRIPT)
        for line in text.splitlines():
            # A custom-named owner BAT is eligible only with a Java launch
            # command, not ECHO/REM text or an installer/helper invocation.
            line=re.sub(r'^\s*@?\s*call\s+', '',line,flags=re.I)
            command=re.match(r'^\s*@?\s*(?:"([^"]+)"|(\S+))\s+(.+)$',line)
            if not command:continue
            executable=(command[1] or command[2]).replace('\\','/').rsplit('/',1)[-1]
            if not (executable.lower() in ('java','java.exe') or re.fullmatch(r'%(?:java|java_exe|java_bin|java_cmd|javacmd)%',executable,re.I)):continue
            arguments=command[3]
            if re.search(r'--install(?:server|client)\b',arguments,re.I):continue
            if re.search(r'(?:^|\s)(?:-jar\s+|@\S|(?:cpw\.mods\.|net\.(?:minecraft|neoforged|fabricmc)\.|org\.quiltmc\.))',arguments,re.I):
                launchers.append((path,text));break
    if len(launchers)==1:return launchers[0]
    if len(launchers)>1:raise PackError('存在多个自定义 BAT 开服入口，请保留一个或使用 run.bat 等常用名称')
    raise PackError('未找到常用或可唯一识别的本地 BAT 开服入口')


def _metadata_plain(root):
    # analyze_pack reads JAR metadata in these locations. Refuse links before it
    # sees those files, even though the scanner itself never descends into mods.
    for top in root.iterdir():
        if not _plain(top):
            raise PackError('项目含链接或重解析点')
    for name in ('libraries', 'mods'):
        tree = root/name
        if not tree.is_dir():
            continue
        count = 0
        for folder, dirs, files in os.walk(tree, followlinks=False):
            for item in dirs+files:
                count += 1
                if count>100000:
                    raise PackError('项目元数据文件过多')
                if not _plain(Path(folder)/item):
                    raise PackError('元数据目录含链接或重解析点')


def _java_release(java):
    release = java.parent.parent/'release'
    if not release.is_file():
        return None
    match = re.search(r'^JAVA_VERSION="(\d+)(?:\.(\d+))?', _text(release, MAX_SCRIPT), re.M)
    if not match:
        return None
    return int(match[2]) if match[1]=='1' and match[2] else int(match[1])


def _java_path(path, root):
    value = path.replace('%~dp0', str(root)+os.sep)
    if '%' in value or any(char in value for char in '\r\n&|<>'):
        return None
    java = Path(value.replace('\\', os.sep))
    if not java.is_absolute():
        java = root/java
    java = Path(os.path.abspath(java))
    try:
        if java.name.lower()!='java.exe' or not java.is_file() or not _plain(java):
            return None
        # Resolve every ancestor so a runtime junction cannot redirect metadata.
        if java.resolve()!=java:
            return None
        return java
    except OSError:
        return None


def _java(root, script_text, analysis):
    required = analysis.get('java_major')
    candidates = []
    # Read only actual command positions, not IF NOT EXIST or ECHO text.
    for line in script_text.splitlines():
        match = re.match(r'^\s*@?\s*(?:"([^"]*java\.exe)"|([^\s"]*java\.exe))\s+', line, re.I)
        if match:
            java = _java_path(match[1] or match[2], root)
            if java and java not in candidates:
                candidates.append(java)
    if len(candidates)>1:
        raise PackError('启动脚本包含多个 Java 运行时，无法确定默认入口')
    if candidates:
        java = candidates[0]
        actual = _java_release(java)
        if actual and required and actual<required:
            raise PackError('脚本指定的 Java 版本低于服务端要求')
        if actual or required:
            return java, actual or required
    if not required:
        raise PackError('无法可靠确认 Minecraft 或 Java 版本')
    return Path(select_java(required)), required


def _fallback(root, script_text):
    # No filename/title guesses: only explicit version assignments or a vanilla
    # server's own version metadata are reliable enough to choose Java.
    versions = set(re.findall(r'(?im)^\s*set\s+"?MINECRAFT_VERSION=((?:1\.\d+(?:\.\d+)?))"?\s*$', script_text))
    properties = root/'minecraft.properties'
    if properties.is_file():
        versions.update(re.findall(r'(?m)^minecraft_version=((?:1\.\d+(?:\.\d+)?))\s*$', _text(properties, MAX_PROPERTIES)))
    return {'java_major':_java_major(next(iter(versions))) if len(versions)==1 else None,
            'source_kind':'server' if versions else 'unknown'}


def discover_servers(config):
    """Return unregistered owner-installed entries, without writing any file.

    Shared game ports are intentionally discoverable. Cross collisions between a
    game's listener and another server's game+20 RCON listener are refused.
    Existing entries are identified by canonical cwd, independent of display name.
    """
    skipped, candidates, entries = [], [], []
    root = Path(config.get('server_root', r'D:\MinecraftServer')).absolute()
    existing = config.get('servers', [])
    if isinstance(existing, dict):
        existing = list(existing.values())
    known = {_canonical(server['cwd']) for server in existing if server.get('cwd')}
    ports = {int(server['port']) for server in existing if str(server.get('port','')).isdigit()}
    def skip(path, reason):
        try:
            directory = path.relative_to(root).as_posix()
        except ValueError:
            directory = '.'
        skipped.append({'directory':directory, 'reason':reason})
    if not root.is_dir():
        return {'servers':[], 'skipped':[{'directory':'.', 'reason':'服务器根目录不存在'}]}
    if not _plain(root) or root.resolve()!=root:
        return {'servers':[], 'skipped':[{'directory':'.', 'reason':'服务器根目录不可使用重解析路径'}]}
    import_root = config.get('import_root')
    count = 0
    for folder, dirs, files in os.walk(root, followlinks=False):
        current = Path(folder)
        depth = len(current.relative_to(root).parts)
        count += 1
        if count>MAX_DIRECTORIES:
            skip(current, '扫描目录数量达到上限')
            break
        kept = []
        for name in sorted(dirs, key=str.casefold):
            child = current/name
            try:
                if not _plain(child):
                    skip(child, '跳过链接或重解析目录')
                elif depth>=MAX_DEPTH or name.lower() in EXCLUDED or ARCHIVE.search(name):
                    continue
                elif import_root and _canonical(child)==_canonical(import_root):
                    skip(child, '跳过网站上传工作目录')
                else:
                    kept.append(name)
            except OSError:
                skip(child, '目录无法读取')
        dirs[:] = kept
        if depth==0 or 'server.properties' not in files or _canonical(current) in known:
            continue
        if (current/'.isolated-server.json').exists():
            skip(current, '隔离导入项目需由原有配置恢复，不能作为普通 BAT 服务器注册')
            continue
        try:
            details = _properties(current/'server.properties')
            top = root/current.relative_to(root).parts[0]
            for location in (top, current):
                match = PORT_SUFFIX.search(location.name)
                if match and int(match[1])!=details['port']:
                    raise PackError('目录端口后缀与 server-port 不一致')
            candidates.append((current, details, top))
        except (OSError, ValueError, PackError):
            # Specific safe reasons never include file text or RCON credentials.
            try:
                raise
            except PackError as error:
                skip(current, str(error))
            except (OSError, ValueError):
                skip(current, '服务端配置无法读取')
    all_ports = ports | {details['port'] for _, details, _ in candidates}
    for current, details, top in candidates:
        port = details['port']
        if port-20 in all_ports or port+20 in all_ports:
            skip(current, '游戏端口与其他服务器 RCON 端口冲突')
            continue
        try:
            script, script_text = _script(current)
            _metadata_plain(current)
            try:
                analysis = analyze_pack(current, current.name, 'server')
            except PackError:
                analysis = _fallback(current, script_text)
            if not analysis.get('java_major'):
                fallback = _fallback(current, script_text)
                if fallback.get('java_major'):
                    analysis = fallback
            java, major = _java(current, script_text, analysis)
            if analysis.get('source_kind')!='server' and not any((current/name).is_file() for name in ('server.jar','fabric-server-launch.jar')):
                raise PackError('缺少可识别的服务端入口或版本元数据')
            name = PORT_SUFFIX.sub('', top.name).strip('_ ') or current.name
            key = _canonical(current)
            entry = {'id':'manual-'+hashlib.sha256(key.encode('utf-8')).hexdigest()[:20],
                     'name':name, 'cwd':str(current), 'script':str(script), 'java':str(java),
                     'port':port, 'args':[], 'java_major':major}
            entries.append(entry)
            known.add(key)
        except PackError as error:
            skip(current, str(error))
        except (OSError, ValueError, TypeError, KeyError):
            skip(current, '项目元数据或本地 Java 配置无法可靠确认')
    return {'servers':entries, 'skipped':skipped}
