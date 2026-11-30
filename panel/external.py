"""Read-only discovery of Minecraft launchers started outside the web page."""
import os
from pathlib import Path
import re
import sys
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parent / 'vendor'))
import psutil


def canonical(value):
    return os.path.normcase(str(Path(value).resolve()))


def process_rows():
    """Never return command lines to callers or log them; retain only matching inputs."""
    rows = []
    try:
        for process in psutil.process_iter(['pid', 'ppid', 'name'], ad_value=None):
            info = process.info
            name = (info.get('name') or '').lower()
            row = {'pid': process.pid, 'ppid': info.get('ppid'), 'name': name}
            if name in {'java.exe', 'javaw.exe', 'cmd.exe', 'powershell.exe', 'pwsh.exe'}:
                try:
                    row['created'] = process.create_time()
                    row['cwd'] = process.cwd()
                    if name not in {'java.exe', 'javaw.exe'}:
                        row['args'] = process.cmdline()
                except psutil.NoSuchProcess:
                    continue
                except psutil.AccessDenied:
                    pass
            rows.append(row)
        return rows
    except (psutil.Error, OSError):
        return None


class ExternalDiscovery:
    def __init__(self, servers):
        self.servers = servers
        self.by_cwd = {canonical(server['cwd']): server['id'] for server in servers}
        self.launchers = {}
        for server in servers:
            root = Path(server['cwd'])
            # Only exact, existing launch scripts; idle terminals are not servers.
            paths = [Path(server['script']), root/'run.bat', root/'start.bat', root/'start.ps1',
                     root/'startserver.bat', root/'start-server.bat', root/'ServerStart.bat']
            for path in paths:
                if path.is_file():
                    self.launchers[canonical(path)] = server['id']
        self.cached_at = -float('inf')
        self.cached = {}
        self.failed = False
        self.history = {}
        self.lock = threading.RLock()

    def launcher_id(self, args):
        # cmd often returns one quoted /c string instead of individual arguments.
        # Require token boundaries, never a loose substring or executable basename.
        for value in args or []:
            value = value.replace('/', '\\').casefold()
            for path, key in self.launchers.items():
                pattern = r'(?:^|[\s\"])' + re.escape(path.replace('/', '\\').casefold()) + r'(?=$|[\s\"])'
                if re.search(pattern, value):
                    return key
        return None

    def classify(self, rows, now):
        if rows is None:
            return None
        java = {}
        launchers = []
        parents = {row['pid']: row.get('ppid') for row in rows}
        for row in rows:
            name = row.get('name', '').lower()
            if not row.get('cwd') or row.get('created') is None:
                continue
            try:
                key = self.by_cwd.get(canonical(row['cwd']))
            except (OSError, ValueError):
                continue
            if name in {'java.exe','javaw.exe'} and key:
                java.setdefault(key, []).append(row)
            elif name in {'cmd.exe','powershell.exe','pwsh.exe'}:
                script_key = self.launcher_id(row.get('args'))
                if script_key:
                    launchers.append((script_key,row))
        found = {key: {'java': True, 'pids': [row['pid'] for row in values]} for key,values in java.items()}
        live_history = {}
        for key,row in launchers:
            identity = (row['pid'], row['created'])
            previous = self.history.get(identity, {})
            seen = previous.get('had_java',False)
            child_java = False
            for process in java.get(key, []):
                current, visited = process['pid'], set()
                while current and current not in visited:
                    if current == row['pid']:
                        child_java = True
                        break
                    visited.add(current)
                    current = parents.get(current)
            if child_java:
                live_history[identity] = {'had_java': True}
            elif seen:
                since = previous.get('idle_since', now)
                live_history[identity] = {'had_java': True, 'idle_since': since}
                # A manual ATM9 launcher may restart Java after ten seconds.
                # Give it time to do so before treating its idle console as ended.
                if now - since >= 15:
                    continue
            else:
                live_history[identity] = {'had_java': False}
            found.setdefault(key, {'java': False, 'pids': []})
            found[key]['pids'].append(row['pid'])
        self.history = live_history
        return found

    def scan(self, force=False):
        with self.lock:
            now = time.monotonic()
            if force or now - self.cached_at >= 1:
                found = self.classify(process_rows(), now)
                if found is not None:
                    self.cached, self.cached_at = found, now
                    self.failed = False
                else:
                    # Retain a last known active observation when Windows cannot
                    # supply a new process table, rather than permitting duplicates.
                    self.cached_at = now
                    self.failed = True
            return self.cached
