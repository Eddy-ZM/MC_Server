"""Read-only Windows process observations for start-only Minecraft status.

No command line, process memory, stdin or control operation is accessed here.
The caller must verify the recorded launch PID's creation identity first.
"""
import ctypes
import os
import threading
import time

_cache_lock = threading.Lock()
_cache_at = -float('inf')
_cache_rows = None
_CONSOLE_HOSTS = {'conhost.exe', 'openconsole.exe', 'windowsterminal.exe'}
_JAVA_NAMES = {'java.exe', 'javaw.exe', 'java', 'javaw'}


def _snapshot():
    """Return (pid, parent_pid, executable_basename) rows or None on failure."""
    if os.name != 'nt':
        return None
    from ctypes import wintypes

    class ProcessEntry(ctypes.Structure):
        _fields_ = [
            ('dwSize', wintypes.DWORD),
            ('cntUsage', wintypes.DWORD),
            ('th32ProcessID', wintypes.DWORD),
            ('th32DefaultHeapID', ctypes.c_size_t),
            ('th32ModuleID', wintypes.DWORD),
            ('cntThreads', wintypes.DWORD),
            ('th32ParentProcessID', wintypes.DWORD),
            ('pcPriClassBase', wintypes.LONG),
            ('dwFlags', wintypes.DWORD),
            ('szExeFile', wintypes.WCHAR * 260),
        ]

    try:
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        kernel.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessEntry)]
        kernel.Process32FirstW.restype = wintypes.BOOL
        kernel.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessEntry)]
        kernel.Process32NextW.restype = wintypes.BOOL
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.CloseHandle.restype = wintypes.BOOL
        handle = kernel.CreateToolhelp32Snapshot(0x00000002, 0)  # TH32CS_SNAPPROCESS
        if handle == ctypes.c_void_p(-1).value:
            return None
        try:
            entry = ProcessEntry()
            entry.dwSize = ctypes.sizeof(entry)
            if not kernel.Process32FirstW(handle, ctypes.byref(entry)):
                return None
            rows = []
            while True:
                rows.append((entry.th32ProcessID, entry.th32ParentProcessID, entry.szExeFile))
                if not kernel.Process32NextW(handle, ctypes.byref(entry)):
                    # A failed iteration is valid only at the end of the snapshot.
                    if ctypes.get_last_error() != 18:  # ERROR_NO_MORE_FILES
                        return None
                    return rows
        finally:
            kernel.CloseHandle(handle)
    except (OSError, AttributeError, ValueError):
        return None


def descendants(pid):
    """Return descendants' PID and name, or None if observation is unavailable.

    A cached observation is at most one second old. Include all descendants,
    not only direct children, because some launchers put PowerShell between
    cmd.exe and java.exe. A missing root is unknown rather than an empty tree.
    """
    global _cache_at, _cache_rows
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return None
    with _cache_lock:
        now = time.monotonic()
        if now - _cache_at >= 1:
            _cache_rows = _snapshot()
            _cache_at = now
        rows = _cache_rows
    if rows is None or not any(row[0] == pid for row in rows):
        return None
    children = {}
    for child, parent, name in rows:
        children.setdefault(parent, []).append((child, name))
    result = []
    seen = {pid}
    pending = [pid]
    while pending:
        parent = pending.pop()
        for child, name in children.get(parent, []):
            if child not in seen:
                seen.add(child)
                result.append((child, name))
                pending.append(child)
    return result


def infer_finished(record, child_alive, busy, children, now):
    """Observe a previously verified launch record; detect a wrapper at pause.

    Mutates only ``game_seen`` and ``idle_since`` in the supplied record.
    The caller keeps these observations with that launch, and may persist
    ``game_seen`` so a gateway restart can still recognize an ended game.
    A True result never terminates the wrapper or its console.
    """
    if (not child_alive or record.get('pending') or record.get('identity') is None
            or children is None):
        record.pop('idle_since', None)
        return False
    work = [(pid, name) for pid, name in children if name.lower() not in _CONSOLE_HOSTS]
    if busy or any(name.lower() in _JAVA_NAMES for _, name in work):
        record['game_seen'] = True
    if busy or work:
        record.pop('idle_since', None)
        return False
    if not record.get('game_seen'):
        record.pop('idle_since', None)
        return False
    # A clock reset or corrupted observation cannot shorten the grace period.
    since = record.get('idle_since')
    if not isinstance(since, (int, float)) or since > now:
        record['idle_since'] = now
        return False
    return now - since >= 5
