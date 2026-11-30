"""Private, atomic local account storage. Passwords and attempts are never logged."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import stat
import tempfile
import threading

ITERATIONS = 600000
MAX_USERS = 64
MAX_FILE_BYTES = 1024*1024
_USERNAME = re.compile(r'[A-Za-z0-9_]{3,16}')
_ID = re.compile(r'[a-f0-9]{32}')
_HEX64 = re.compile(r'[a-f0-9]{64}')
_LOCKS = {}
_LOCKS_GUARD = threading.Lock()


def _name(value, label='账号名'):
    if not isinstance(value, str) or not _USERNAME.fullmatch(value):
        raise ValueError(label+'须为 3 至 16 位英文字母、数字或下划线')
    return value


def _password(value):
    if not isinstance(value, str) or not 8<=len(value)<=128:
        raise ValueError('密码长度须为 8 至 128 个字符')
    if not re.fullmatch(r'[\x21-\x7e]{8,128}',value):
        raise ValueError('密码只能包含英文字母、数字和英文符号，且不能包含空格')
    return value


def _public(record):
    return {key:record[key] for key in ('id', 'username', 'role', 'minecraft_name')}


def _hash(password, salt):
    return hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), salt, ITERATIONS).hex()


class UserStore:
    def __init__(self, path):
        self.path = Path(os.path.abspath(os.fspath(path)))
        canonical = os.path.normcase(str(self.path)).casefold()
        with _LOCKS_GUARD:
            self.lock = _LOCKS.setdefault(canonical,threading.RLock())

    def _plain(self):
        for item in (self.path, *self.path.parents):
            try:
                info = item.lstat()
            except FileNotFoundError:
                continue
            except OSError as exc:
                raise ValueError('账号存储路径无法安全读取') from exc
            if item.is_symlink() or getattr(info, 'st_file_attributes', 0)&0x400:
                raise ValueError('账号存储不能使用链接或重解析路径')
            if stat.S_ISREG(info.st_mode) and info.st_nlink>1:
                raise ValueError('账号存储不能使用硬链接文件')

    def _read(self):
        self._plain()
        if not self.path.exists():
            return []
        try:
            if not self.path.is_file() or self.path.stat().st_size>MAX_FILE_BYTES:
                raise ValueError('账号存储文件无效或超过大小限制')
            with self.path.open('rb') as source:
                raw = source.read(MAX_FILE_BYTES+1)
            if len(raw)>MAX_FILE_BYTES:
                raise ValueError('账号存储文件超过大小限制')
            payload = json.loads(raw.decode('utf-8'))
            if not isinstance(payload, dict) or payload.get('version')!=1 or not isinstance(payload.get('users'), list):
                raise ValueError('账号存储格式无效')
            records = payload['users']
            if len(records)>MAX_USERS:
                raise ValueError('账号数量超过上限')
            ids, names = set(), set()
            for record in records:
                if not isinstance(record, dict):
                    raise ValueError('账号存储记录无效')
                _name(record.get('username'))
                _name(record.get('minecraft_name'), 'Minecraft 名称')
                key = record.get('id')
                if not isinstance(key, str) or not _ID.fullmatch(key) or key in ids or record['username'].lower() in names:
                    raise ValueError('账号存储存在重复或无效记录')
                if record.get('role') not in ('admin', 'user') or record.get('iterations')!=ITERATIONS:
                    raise ValueError('账号权限或密码算法无效')
                if record.get('algorithm')!='pbkdf2-sha256' or any(not isinstance(record.get(field), str) or not _HEX64.fullmatch(record[field]) for field in ('salt','password_hash')):
                    raise ValueError('账号密码校验信息无效')
                ids.add(key)
                names.add(record['username'].lower())
            return records
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise ValueError('账号存储无法安全读取，请联系管理员') from exc

    def _write(self, records):
        self._plain()
        raw = json.dumps({'version':1, 'users':records}, ensure_ascii=False, indent=2).encode('utf-8')
        if len(raw)>MAX_FILE_BYTES:
            raise ValueError('账号存储文件超过大小限制')
        temp = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._plain()
            handle, name = tempfile.mkstemp(prefix=self.path.name+'.', suffix='.tmp', dir=self.path.parent)
            temp = Path(name)
            with os.fdopen(handle, 'wb') as output:
                output.write(raw)
                output.flush()
                os.fsync(output.fileno())
            self._plain()
            os.replace(temp, self.path)
        except OSError as exc:
            raise ValueError('账号保存失败，原有账号未更改') from exc
        finally:
            if temp is not None:
                try:
                    temp.unlink(missing_ok=True)
                except OSError:
                    pass

    @staticmethod
    def _record(username, password, minecraft_name, role):
        _name(username)
        _password(password)
        _name(minecraft_name, 'Minecraft 名称')
        if role not in ('admin','user'):
            raise ValueError('账号权限须为 admin 或 user')
        salt = secrets.token_bytes(32)
        return {'id':secrets.token_hex(16), 'username':username, 'minecraft_name':minecraft_name, 'role':role,
                'algorithm':'pbkdf2-sha256', 'iterations':ITERATIONS, 'salt':salt.hex(), 'password_hash':_hash(password,salt)}

    def bootstrap(self, users):
        """Install initial accounts once; an existing store is never replaced."""
        with self.lock:
            self._plain()
            if self.path.exists():
                self._read()
                return
            if not isinstance(users, list) or len(users)>MAX_USERS:
                raise ValueError('初始账号须为列表，最多 64 个账号')
            prepared, names = [], set()
            # Validate the entire seed before hashing or writing any account.
            for user in users:
                if not isinstance(user, dict):
                    raise ValueError('初始账号格式无效')
                username = _name(user.get('username'))
                _password(user.get('password'))
                minecraft_name = _name(user.get('minecraft_name') or username, 'Minecraft 名称')
                role = user.get('role', 'user')
                if role not in ('admin','user'):
                    raise ValueError('账号权限须为 admin 或 user')
                if username.lower() in names:
                    raise ValueError('账号名已存在（不区分大小写）')
                names.add(username.lower())
                prepared.append((username,user['password'],minecraft_name,role))
            self._write([self._record(*values) for values in prepared])

    def public_list(self, admin=False):
        with self.lock:
            records = self._read()
            if admin:
                return [_public(record) for record in records]
            return [{key:record[key] for key in ('id','username')} for record in records]

    def authenticate(self, username, password):
        if not isinstance(username,str) or not _USERNAME.fullmatch(username) or not isinstance(password,str) or not 8<=len(password)<=128:
            return None
        try:
            password.encode('utf-8')
        except UnicodeError:
            return None
        with self.lock:
            records = self._read()
            record = next((item for item in records if item['username'].lower()==username.lower()), None)
            # Unknown names still incur the same password derivation work.
            salt = bytes.fromhex(record['salt']) if record else bytes(32)
            derived = _hash(password,salt)
            expected = record['password_hash'] if record else '0'*64
            return _public(record) if hmac.compare_digest(derived,expected) and record else None

    def get(self, account_id):
        with self.lock:
            record = next((item for item in self._read() if item['id']==account_id), None)
            return _public(record) if record else None

    def create(self, username, password, minecraft_name=None):
        username = _name(username)
        password = _password(password)
        minecraft_name = _name(username if minecraft_name is None else minecraft_name, 'Minecraft 名称')
        with self.lock:
            records = self._read()
            if any(record['username'].lower()==username.lower() for record in records):
                raise ValueError('账号名已存在（不区分大小写）')
            if len(records)>=MAX_USERS:
                raise ValueError('最多允许 64 个账号')
            record = self._record(username,password,minecraft_name,'user')
            self._write([*records,record])
            return _public(record)

    def delete(self, account_id):
        with self.lock:
            records = self._read()
            record = next((item for item in records if item['id']==account_id), None)
            if record is None:
                raise ValueError('账号不存在')
            if record['role']=='admin':
                raise ValueError('管理员账号不能删除')
            self._write([item for item in records if item['id']!=account_id])

    def set_role(self, account_id, role):
        """Change only the stored role, retaining identity and password material."""
        if not isinstance(account_id,str) or not _ID.fullmatch(account_id):
            raise ValueError('账号不存在')
        if not isinstance(role,str) or role not in ('user','admin'):
            raise ValueError('账号权限须为 admin 或 user')
        with self.lock:
            records = self._read()
            record = next((item for item in records if item['id']==account_id),None)
            if record is None:
                raise ValueError('账号不存在')
            if record['username'].casefold()=='admin' and role!='admin':
                raise ValueError('内置 Admin 账号不能降为普通用户')
            if record['role']==role:
                return _public(record)
            if record['role']=='admin' and role=='user' and sum(item['role']=='admin' for item in records)<=1:
                raise ValueError('不能降级最后一个管理员账号')
            record['role'] = role
            self._write(records)
            return _public(record)

    def credential_tag(self, account_id):
        """Private credential version for revoking sessions after password changes."""
        if not isinstance(account_id,str) or not _ID.fullmatch(account_id):
            return None
        with self.lock:
            record = next((item for item in self._read() if item['id']==account_id),None)
            if record is None:
                return None
            material = '\0'.join(record[field] for field in ('id','salt','password_hash'))
            return hashlib.sha256(material.encode('ascii')).hexdigest()

    def change_password(self, account_id, current_password, new_password):
        """Verify this immutable account's current password before rotating it."""
        if not isinstance(account_id,str) or not _ID.fullmatch(account_id):
            raise ValueError('账号不存在')
        new_password = _password(new_password)
        try:
            # Existing credentials can still be verified to migrate them to the
            # new ASCII-only policy without locking their owner out.
            if not isinstance(current_password,str) or not 8<=len(current_password)<=128:
                raise ValueError()
            current_password.encode('utf-8')
        except (ValueError,UnicodeError) as exc:
            raise ValueError('当前密码不正确') from exc
        with self.lock:
            records = self._read()
            record = next((item for item in records if item['id']==account_id),None)
            if record is None:
                raise ValueError('账号不存在')
            derived = _hash(current_password,bytes.fromhex(record['salt']))
            if not hmac.compare_digest(derived,record['password_hash']):
                raise ValueError('当前密码不正确')
            salt = secrets.token_bytes(32)
            record['salt'] = salt.hex()
            record['password_hash'] = _hash(new_password,salt)
            self._write(records)
            return _public(record)
