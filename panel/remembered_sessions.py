"""Private remembered-login token digests; never store bearer tokens or passwords.

The HTTP layer authenticates the restored account/device and issues fresh CSRF
state. This store supplies only persisted identity, device and absolute expiry.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import tempfile
import threading
import time

MAX_FILE_BYTES = 1024*1024
MAX_SESSIONS = 1000
MAX_LIFETIME = 31*24*60*60
_TOKEN = re.compile(r'[A-Za-z0-9_-]{32,128}')
_HASH = re.compile(r'[a-f0-9]{64}')
_USER = re.compile(r'[a-f0-9]{32}')
_DEVICE = re.compile(r'tailscale:[A-Za-z0-9_-]{1,160}')
_LOCKS = {}
_LOCKS_GUARD = threading.Lock()
STORAGE_ERROR = '自动登录信息暂时不可用，请重新登录或联系管理员。'
INVALID_ERROR = '自动登录信息无效，请重新登录。'


def _digest(token):
    if not isinstance(token,str) or not _TOKEN.fullmatch(token):
        raise ValueError(INVALID_ERROR)
    return hashlib.sha256(token.encode('ascii')).hexdigest()


def _now():
    current = time.time()
    if type(current) not in (int,float) or not 0<=current<=10**15 or not math.isfinite(current):
        raise ValueError(STORAGE_ERROR)
    return current


def _record(value, *, now=None):
    if not isinstance(value,dict) or set(value) not in ({'user_id','device_key','expires'}, {'user_id','device_key','expires','auth_version'}):
        raise ValueError(INVALID_ERROR)
    if 'auth_version' in value and (not isinstance(value['auth_version'],str) or not _HASH.fullmatch(value['auth_version'])):
        raise ValueError(INVALID_ERROR)
    if not isinstance(value['user_id'],str) or not _USER.fullmatch(value['user_id']):
        raise ValueError(INVALID_ERROR)
    if not isinstance(value['device_key'],str) or not _DEVICE.fullmatch(value['device_key']):
        raise ValueError(INVALID_ERROR)
    expires = value['expires']
    if type(expires) not in (int,float) or not 0<expires<=10**15 or not math.isfinite(expires):
        raise ValueError(INVALID_ERROR)
    if now is not None and not now<expires<=now+MAX_LIFETIME:
        raise ValueError(INVALID_ERROR)
    return dict(value)


class RememberedSessions:
    def __init__(self,path):
        self.path = Path(os.path.abspath(os.fspath(path)))
        canonical = os.path.normcase(str(self.path)).casefold()
        with _LOCKS_GUARD:
            self.lock = _LOCKS.setdefault(canonical,threading.RLock())

    def _plain(self):
        try:
            for path in (self.path,*self.path.parents):
                try:
                    info = path.lstat()
                except FileNotFoundError:
                    continue
                if path.is_symlink() or getattr(info,'st_file_attributes',0)&0x400 or stat.S_ISREG(info.st_mode) and info.st_nlink>1:
                    raise ValueError(STORAGE_ERROR)
        except OSError as exc:
            raise ValueError(STORAGE_ERROR) from exc

    def _read(self,now):
        self._plain()
        if not self.path.exists():
            return {},False
        try:
            if not self.path.is_file() or self.path.stat().st_size>MAX_FILE_BYTES:
                raise ValueError(STORAGE_ERROR)
            with self.path.open('rb') as source:
                raw = source.read(MAX_FILE_BYTES+1)
            if len(raw)>MAX_FILE_BYTES:
                raise ValueError(STORAGE_ERROR)
            def unique_pairs(pairs):
                result = {}
                for key,value in pairs:
                    if key in result:
                        raise ValueError(STORAGE_ERROR)
                    result[key] = value
                return result
            payload = json.loads(raw.decode('utf-8'),object_pairs_hook=unique_pairs)
            if not isinstance(payload,dict) or set(payload)!={'version','sessions'} or type(payload['version']) is not int or payload['version']!=1:
                raise ValueError(STORAGE_ERROR)
            sessions = payload['sessions']
            if not isinstance(sessions,dict) or len(sessions)>MAX_SESSIONS:
                raise ValueError(STORAGE_ERROR)
            # Validate every record before pruning, so corrupt expired records do
            # not cause a broken store to be silently rewritten or accepted.
            for key,value in sessions.items():
                if not _HASH.fullmatch(key):
                    raise ValueError(STORAGE_ERROR)
                _record(value)
                if value['expires']>now+MAX_LIFETIME:
                    raise ValueError(STORAGE_ERROR)
            active = {key:dict(value) for key,value in sessions.items() if value['expires']>now}
            return active,len(active)!=len(sessions)
        except (OSError,UnicodeError,ValueError,TypeError,OverflowError,RecursionError) as exc:
            raise ValueError(STORAGE_ERROR) from exc

    def _write(self,sessions):
        self._plain()
        raw = json.dumps({'version':1,'sessions':sessions},ensure_ascii=False,indent=2,allow_nan=False).encode('utf-8')
        if len(sessions)>MAX_SESSIONS or len(raw)>MAX_FILE_BYTES:
            raise ValueError(STORAGE_ERROR)
        temporary = None
        try:
            self.path.parent.mkdir(parents=True,exist_ok=True)
            self._plain()
            handle,name = tempfile.mkstemp(prefix=self.path.name+'.',suffix='.tmp',dir=self.path.parent)
            temporary = Path(name)
            with os.fdopen(handle,'wb') as target:
                target.write(raw)
                target.flush()
                os.fsync(target.fileno())
            self._plain()
            os.replace(temporary,self.path)
        except OSError as exc:
            raise ValueError(STORAGE_ERROR) from exc
        finally:
            if temporary is not None:
                try:temporary.unlink(missing_ok=True)
                except OSError:pass

    def save(self,token,session):
        key = _digest(token)
        with self.lock:
            now = _now()
            record = _record(session,now=now)
            sessions,pruned = self._read(now)
            if key not in sessions and len(sessions)>=MAX_SESSIONS:
                raise ValueError(STORAGE_ERROR)
            if sessions.get(key)!=record or pruned:
                sessions[key] = record
                self._write(sessions)

    def get(self,token):
        key = _digest(token)
        with self.lock:
            sessions,_ = self._read(_now())
            # No write on any read, including expired/missing tokens. Status
            # polling should not rewrite the private store every few seconds.
            record = sessions.get(key)
            return dict(record) if record else None

    def delete(self,token):
        key = _digest(token)
        with self.lock:
            sessions,pruned = self._read(_now())
            if key in sessions:
                del sessions[key]
                self._write(sessions)
            elif pruned:
                self._write(sessions)

    def delete_user(self,user_id):
        if not isinstance(user_id,str) or not _USER.fullmatch(user_id):
            raise ValueError(INVALID_ERROR)
        with self.lock:
            sessions,pruned = self._read(_now())
            kept = {key:record for key,record in sessions.items() if record['user_id']!=user_id}
            if len(kept)!=len(sessions) or pruned:
                self._write(kept)
