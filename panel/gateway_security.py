"""Authenticated local control traffic and ordinary private gateway files."""
import base64
import hashlib
import hmac
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import stat
import threading
import time

MAX_DOCUMENT = 16 * 1024**2


class GatewayError(ValueError):
    pass


def plain(path, *, exists=False, directory=None):
    path = Path(path)
    if not path.is_absolute():
        raise GatewayError('入口路径必须是主机绝对路径')
    for item in (*reversed(path.parents), path):
        try:
            info = item.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info,'st_file_attributes',0) & 0x400:
            raise GatewayError('入口路径不能包含链接或重解析点')
        if item != path and not stat.S_ISDIR(info.st_mode):
            raise GatewayError('入口路径的父级不是普通目录')
    if path.resolve(strict=exists) != path:
        raise GatewayError('入口路径被重定向')
    if exists:
        mode = path.stat().st_mode
        if directory is True and not stat.S_ISDIR(mode):
            raise GatewayError('入口位置不是普通目录')
        if directory is False and not stat.S_ISREG(mode):
            raise GatewayError('入口文件不是普通文件')
    return path


def read(path, limit=MAX_DOCUMENT):
    path = plain(path)
    if not path.exists():
        return None
    plain(path,exists=True,directory=False)
    with path.open('rb') as stream:
        raw = stream.read(limit+1)
    if len(raw) > limit:
        raise GatewayError('入口管理文件超过大小上限')
    return raw


def encode(value):
    raw = (json.dumps(value,ensure_ascii=False,indent=2)+'\n').encode('utf-8')
    if len(raw) > MAX_DOCUMENT:
        raise GatewayError('入口管理记录超过大小上限')
    return raw


def replace(path, raw, expected):
    path = plain(path)
    if read(path) != expected:
        raise GatewayError('入口设置已被其他程序修改，请刷新重试')
    temporary = path.with_name(path.name+'.'+secrets.token_hex(8)+'.tmp')
    try:
        with temporary.open('xb') as output:
            output.write(raw); output.flush(); os.fsync(output.fileno())
        if read(path) != expected:
            raise GatewayError('入口设置已被其他程序修改，请刷新重试')
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def digest(path):
    path = plain(path,exists=True,directory=False)
    with path.open('rb') as source:
        return hashlib.file_digest(source,'sha256').hexdigest()


def signature(secret, path, timestamp, nonce, body):
    message = 'POST\n'+path+'\n'+timestamp+'\n'+nonce+'\n'+hashlib.sha256(body).hexdigest()
    return hmac.new(secret.encode('utf-8'),message.encode('utf-8'),'sha256').hexdigest()


class ControlVerifier:
    def __init__(self, clock=time.time):
        self.clock, self.lock, self.seen = clock, threading.RLock(), {}

    def verify(self, secret, path, headers, body, address):
        try:
            if not ipaddress.ip_address(address).is_loopback or len(body)>65536:
                return False
            if not isinstance(path,str) or not re.fullmatch(r'/api/gateway-control/[a-z0-9-]{1,40}/(?:catalog|ensure|authorize|heartbeat)',path):
                return False
            if hasattr(headers,'get_all') and any(len(headers.get_all(name,[]))!=1 for name in
                    ('X-MC-Gateway-Time','X-MC-Gateway-Nonce','X-MC-Gateway-Signature')):
                return False
            stamp=headers.get('X-MC-Gateway-Time','')
            nonce=headers.get('X-MC-Gateway-Nonce','')
            supplied=headers.get('X-MC-Gateway-Signature','')
            if (not isinstance(secret,str) or len(secret)<32 or
                    not re.fullmatch('[0-9]{1,12}',stamp) or
                    not re.fullmatch('[a-f0-9]{32}',nonce) or
                    not re.fullmatch('[a-f0-9]{64}',supplied) or
                    abs(self.clock()-int(stamp))>30):
                return False
            if not hmac.compare_digest(signature(secret,path,stamp,nonce,body),supplied):
                return False
            with self.lock:
                now=self.clock()
                self.seen={key:at for key,at in self.seen.items() if now-at<=60}
                key=(path.split('/')[3],nonce)
                if key in self.seen or len(self.seen)>=4096:
                    return False
                self.seen[key]=now
            return True
        except (ValueError,TypeError,IndexError,AttributeError):
            return False
