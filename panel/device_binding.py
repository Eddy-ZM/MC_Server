"""Private Tailscale device ownership and a two-device limit per account.

This module does not trust browser metadata as identity, resolve Tailscale nodes,
authenticate users, or log login attempts. Callers must verify user/device first.
"""
from __future__ import annotations

import hashlib
import copy
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import stat
import tempfile
import threading
import time

MAX_FILE_BYTES = 8*1024**2
MAX_BINDINGS = 10000
MAX_DEVICES_PER_USER = 2
MAX_METADATA_BYTES = 8192
CONFLICT_MESSAGE = '此设备已绑定其他账号，无法登录；Admin 和 EdwardMu 不受此限制。'
LIMIT_MESSAGE = '此账号已绑定两个设备，无法在新设备登录。'
STORAGE_MESSAGE = '设备绑定信息暂时不可用，请联系管理员。'
DEVICE_MESSAGE = '无法确认有效设备信息，请重新连接 Tailscale 后登录。'
_NAMES = re.compile(r'[A-Za-z0-9_]{3,16}')
_USER_ID = re.compile(r'[A-Za-z0-9_-]{1,128}')
_DEVICE_KEY = re.compile(r'tailscale:[A-Za-z0-9_-]{1,160}')
_HASH = re.compile(r'[a-f0-9]{64}')
_LOCKS = {}
_LOCKS_GUARD = threading.Lock()
_BROWSER_TEXT = {'ua':2048,'platform':80,'language':40,'timezone':80}
_BROWSER_NUMBERS = {'screen_width':65536,'screen_height':65536,'color_depth':128,
                    'hardware_concurrency':1024,'device_memory':4096,'max_touch_points':1024}


class DeviceBoundError(ValueError):
    def __init__(self):
        super().__init__(CONFLICT_MESSAGE)


class DeviceLimitError(ValueError):
    def __init__(self):
        super().__init__(LIMIT_MESSAGE)


def _exempt(username):
    return username.casefold() in ('admin','edwardmu')


def _record_id(device_id,user_id):
    return hashlib.sha256((device_id+':'+user_id).encode('utf-8')).hexdigest()


def _text(value, maximum):
    if not isinstance(value,str) or len(value)>maximum or any(ord(char)<32 or ord(char)==127 for char in value):
        raise ValueError(DEVICE_MESSAGE)
    try:
        value.encode('utf-8')
    except UnicodeError as exc:
        raise ValueError(DEVICE_MESSAGE) from exc
    return value


def _metadata(device):
    if not isinstance(device,dict):
        raise ValueError(DEVICE_MESSAGE)
    tailscale, browser = device.get('tailscale'), device.get('browser',{})
    if not isinstance(tailscale,dict) or not isinstance(browser,dict):
        raise ValueError(DEVICE_MESSAGE)
    node_id = tailscale.get('node_id')
    if type(node_id) is int and node_id>0:
        node_id = str(node_id)
    node_id = _text(node_id,160)
    if not node_id or not re.fullmatch(r'[A-Za-z0-9_-]+',node_id):
        raise ValueError(DEVICE_MESSAGE)
    ts = {'node_id':node_id}
    for key,limit in (('hostname',256),('os',64),('ip',64)):
        if key in tailscale:
            ts[key] = _text(tailscale[key],limit)
    if ts.get('ip'):
        try:
            ipaddress.ip_address(ts['ip'])
        except ValueError as exc:
            raise ValueError(DEVICE_MESSAGE) from exc
    details = {}
    for key,limit in _BROWSER_TEXT.items():
        if key in browser:
            details[key] = _text(browser[key],limit)
    for key,maximum in _BROWSER_NUMBERS.items():
        if key not in browser:
            continue
        value = browser[key]
        if type(value) not in (int,float) or not 0<=value<=maximum or not math.isfinite(value):
            raise ValueError(DEVICE_MESSAGE)
        if key!='device_memory' and value!=int(value):
            raise ValueError(DEVICE_MESSAGE)
        details[key] = value
    result = {'tailscale':ts,'browser':details}
    if len(json.dumps(result,ensure_ascii=False).encode('utf-8'))>MAX_METADATA_BYTES:
        raise ValueError(DEVICE_MESSAGE)
    return result


class DeviceBindings:
    def __init__(self,path):
        self.path = Path(os.path.abspath(os.fspath(path)))
        canonical = os.path.normcase(str(self.path)).casefold()
        with _LOCKS_GUARD:
            self.lock = _LOCKS.setdefault(canonical,threading.RLock())

    def _plain(self):
        try:
            for item in (self.path,*self.path.parents):
                try:
                    info = item.lstat()
                except FileNotFoundError:
                    continue
                if item.is_symlink() or getattr(info,'st_file_attributes',0)&0x400:
                    raise ValueError(STORAGE_MESSAGE)
                if stat.S_ISREG(info.st_mode) and info.st_nlink>1:
                    raise ValueError(STORAGE_MESSAGE)
        except OSError as exc:
            raise ValueError(STORAGE_MESSAGE) from exc

    def _read(self):
        self._plain()
        if not self.path.exists():
            return {}
        try:
            if not self.path.is_file() or self.path.stat().st_size>MAX_FILE_BYTES:
                raise ValueError(STORAGE_MESSAGE)
            with self.path.open('rb') as source:
                raw = source.read(MAX_FILE_BYTES+1)
            if len(raw)>MAX_FILE_BYTES:
                raise ValueError(STORAGE_MESSAGE)
            def unique_pairs(pairs):
                result = {}
                for key,value in pairs:
                    if key in result:
                        raise ValueError(STORAGE_MESSAGE)
                    result[key] = value
                return result
            payload = json.loads(raw.decode('utf-8'),object_pairs_hook=unique_pairs)
            if not isinstance(payload,dict) or set(payload)!={'version','bindings'} or type(payload['version']) is not int or payload['version'] not in (1,2):
                raise ValueError(STORAGE_MESSAGE)
            bindings = payload['bindings']
            if not isinstance(bindings,dict) or len(bindings)>MAX_BINDINGS:
                raise ValueError(STORAGE_MESSAGE)
            normalized = {}
            owners = {}
            for key,record in bindings.items():
                fields = {'user_id','username','first_seen','last_seen','first_device','last_device'}
                if payload['version']==2:
                    fields.add('device_id')
                if not _HASH.fullmatch(key) or not isinstance(record,dict) or set(record)!=fields:
                    raise ValueError(STORAGE_MESSAGE)
                if not isinstance(record['user_id'],str) or not _USER_ID.fullmatch(record['user_id']):
                    raise ValueError(STORAGE_MESSAGE)
                if not isinstance(record['username'],str) or not _NAMES.fullmatch(record['username']):
                    raise ValueError(STORAGE_MESSAGE)
                first,last = record['first_seen'],record['last_seen']
                if any(type(value) not in (int,float) or not math.isfinite(value) or value<0 for value in (first,last)) or last<first:
                    raise ValueError(STORAGE_MESSAGE)
                for field in ('first_device','last_device'):
                    if record[field]!=_metadata(record[field]):
                        raise ValueError(STORAGE_MESSAGE)
                device_id = key if payload['version']==1 else record['device_id']
                if not isinstance(device_id,str) or not _HASH.fullmatch(device_id):
                    raise ValueError(STORAGE_MESSAGE)
                record_id = _record_id(device_id,record['user_id'])
                if payload['version']==2 and key!=record_id or record_id in normalized:
                    raise ValueError(STORAGE_MESSAGE)
                if not _exempt(record['username']):
                    if device_id in owners and owners[device_id]!=record['user_id']:
                        raise ValueError(STORAGE_MESSAGE)
                    owners[device_id] = record['user_id']
                normalized[record_id] = dict(record,device_id=device_id)
            # A v1 file is converted only in memory. A failed/denied bind leaves
            # the exact old bytes intact; the next successful write emits v2.
            return normalized
        except (OSError,UnicodeError,ValueError,TypeError,OverflowError,RecursionError) as exc:
            raise ValueError(STORAGE_MESSAGE) from exc

    def _write(self,bindings):
        self._plain()
        raw = json.dumps({'version':2,'bindings':bindings},ensure_ascii=False,indent=2,allow_nan=False).encode('utf-8')
        if len(bindings)>MAX_BINDINGS or len(raw)>MAX_FILE_BYTES:
            raise ValueError(STORAGE_MESSAGE)
        temporary = None
        try:
            self.path.parent.mkdir(parents=True,exist_ok=True)
            self._plain()
            # Same private owner directory and its inherited Windows ACL; no
            # permission broadening or movement through a public temp directory.
            handle,name = tempfile.mkstemp(prefix=self.path.name+'.',suffix='.tmp',dir=self.path.parent)
            temporary = Path(name)
            with os.fdopen(handle,'wb') as target:
                target.write(raw)
                target.flush()
                os.fsync(target.fileno())
            self._plain()
            os.replace(temporary,self.path)
        except OSError as exc:
            raise ValueError(STORAGE_MESSAGE) from exc
        finally:
            if temporary is not None:
                try:temporary.unlink(missing_ok=True)
                except OSError:pass

    def bind(self,user,device):
        if not isinstance(user,dict) or not isinstance(user.get('username'),str) or not _NAMES.fullmatch(user['username']):
            raise ValueError(DEVICE_MESSAGE)
        if not isinstance(user.get('id'),str) or not _USER_ID.fullmatch(user['id']):
            raise ValueError(DEVICE_MESSAGE)
        if not isinstance(device,dict) or not isinstance(device.get('key'),str) or not _DEVICE_KEY.fullmatch(device['key']):
            raise ValueError(DEVICE_MESSAGE)
        metadata = _metadata(device)
        device_id = hashlib.sha256(device['key'].encode('utf-8')).hexdigest()
        key = _record_id(device_id,user['id'])
        with self.lock:
            bindings = self._read()
            record = bindings.get(key)
            if not _exempt(user['username']):
                for existing in bindings.values():
                    if existing['device_id']==device_id and existing['user_id']!=user['id'] and not _exempt(existing['username']):
                        raise DeviceBoundError()
            # Count unique stable nodes, independently of IP/browser changes.
            devices = {existing['device_id'] for existing in bindings.values() if existing['user_id']==user['id']}
            if not record and device_id not in devices and len(devices)>=MAX_DEVICES_PER_USER:
                raise DeviceLimitError()
            now = time.time()
            if not math.isfinite(now) or now<0:
                raise ValueError(STORAGE_MESSAGE)
            if record:
                record['last_seen'] = max(now,record['last_seen'])
                record['last_device'] = metadata
            else:
                if len(bindings)>=MAX_BINDINGS:
                    raise ValueError(STORAGE_MESSAGE)
                bindings[key] = {'device_id':device_id,'user_id':user['id'],'username':user['username'],
                                 'first_seen':now,'last_seen':now,'first_device':metadata,'last_device':metadata}
            self._write(bindings)
        return None

    def public_list(self,user_id=None):
        """Return safe detached records; authorization belongs to the HTTP layer."""
        if user_id is not None and (not isinstance(user_id,str) or not _USER_ID.fullmatch(user_id)):
            raise ValueError(DEVICE_MESSAGE)
        with self.lock:
            records = self._read()
            fields = ('user_id','username','first_seen','last_seen','first_device','last_device')
            return [dict(id=key,**{field:copy.deepcopy(record[field]) for field in fields})
                    for key,record in sorted(records.items(),key=lambda item:(item[1]['first_seen'],item[0]))
                    if user_id is None or record['user_id']==user_id]
