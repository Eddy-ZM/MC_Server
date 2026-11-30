"""Authenticated fixed-catalog ZIP downloads; caller must check session and Host."""
import json
import os
from pathlib import Path
import re
import stat
import threading
import hashlib
import shutil

CATALOG_LOCK = threading.RLock()


class DownloadCatalog:
    def __init__(self, root=Path(r'D:\MinecraftClientDownloads'), download_prefix='/api/downloads/'):
        self.root = Path(root)
        self.lock = threading.RLock()
        self.capacity = threading.BoundedSemaphore(4)
        self.stamp = None
        self.packages = {}
        self.download_prefix = download_prefix

    def safe_path(self, name):
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,150}[.]zip', name):
            raise ValueError('Invalid catalog filename')
        path = self.root / name
        if self.root.resolve(strict=True) != self.root or path.resolve(strict=True) != path:
            raise ValueError('Reparse locations are not download sources')
        for item in (self.root, path):
            info = item.lstat()
            if item.is_symlink() or getattr(info, 'st_file_attributes', 0) & 0x400:
                raise ValueError('Reparse locations are not download sources')
        if not stat.S_ISREG(path.stat().st_mode):
            raise ValueError('Only ordinary ZIP files may be downloaded')
        return path

    def refresh(self):
        try:
            source = self.root / 'catalog.json'
            stamp = (source.stat().st_mtime_ns, source.stat().st_size)
            if stamp == self.stamp:
                return
            if stamp[1] > 1024*1024:
                raise ValueError('Catalog is too large')
            raw = json.loads(source.read_text('utf-8-sig'))['packages']
            packages = {}
            for key, item in raw.items():
                if not re.fullmatch('[a-z0-9-]{1,40}', key):
                    raise ValueError('Invalid catalog ID')
                if not re.fullmatch('[a-f0-9]{64}', item['sha256']):
                    raise ValueError('Invalid checksum')
                path = self.safe_path(item['filename'])
                if not isinstance(item['size'], int) or item['size'] <= 0 or path.stat().st_size != item['size']:
                    raise ValueError('Download size mismatch')
                packages[key] = {k: item[k] for k in ('filename', 'name', 'version', 'size', 'sha256')}
            self.packages, self.stamp = packages, stamp
        except (OSError, ValueError, KeyError, TypeError):
            self.packages, self.stamp = {}, None

    def public_list(self):
        with self.lock:
            self.refresh()
            return [dict(id=key, **{k: item[k] for k in ('name', 'version', 'size', 'sha256')},
                         download_url=self.download_prefix + key) for key, item in self.packages.items()]

    def publish(self, key, artifact):
        """Publish a verified generated ZIP. Caller owns registration rollback."""
        if not re.fullmatch('[a-z0-9-]{1,40}', key):
            raise ValueError('Invalid generated package ID')
        source=Path(artifact['path'])
        if source.resolve()!=source or not source.is_file() or source.is_symlink():
            raise ValueError('Invalid generated package source')
        with CATALOG_LOCK, self.lock:
            self.root.mkdir(parents=True,exist_ok=True)
            if self.root.resolve()!=self.root or self.root.is_symlink() or getattr(self.root.lstat(),'st_file_attributes',0)&0x400:
                raise ValueError('Generated catalog root is redirected')
            catalog=self.root/'catalog.json'
            data=json.loads(catalog.read_text('utf-8-sig')) if catalog.exists() else {'packages':{}}
            if key in data['packages']:
                raise ValueError('Generated package already exists')
            name=key+'-package.zip'
            target=self.root/name
            if target.exists():raise ValueError('Generated ZIP target already exists')
            temporary=self.root/(name+'.partial')
            pending=catalog.with_suffix('.publish.tmp')
            owns_pending=False
            try:
                with source.open('rb') as stream, temporary.open('xb') as output:
                    shutil.copyfileobj(stream,output,1024**2)
                digest=hashlib.sha256()
                with temporary.open('rb') as stream:
                    while chunk:=stream.read(1024**2):digest.update(chunk)
                if temporary.stat().st_size!=artifact['size'] or digest.hexdigest()!=artifact['sha256']:
                    raise ValueError('Generated ZIP integrity mismatch')
                temporary.rename(target)
                data['packages'][key]={'filename':name,'name':artifact['name'],'version':artifact['version'],
                    'size':artifact['size'],'sha256':artifact['sha256']}
                with pending.open('x',encoding='utf-8') as output:
                    owns_pending=True
                    json.dump(data,output,ensure_ascii=False,indent=2)
                pending.replace(catalog)
                self.stamp=None
                return next(item for item in self.public_list() if item['id']==key)
            except BaseException:
                if target.exists() and key not in (json.loads(catalog.read_text('utf-8-sig'))['packages'] if catalog.exists() else {}):target.unlink()
                raise
            finally:
                if temporary.exists():temporary.unlink()
                if owns_pending and pending.exists():pending.unlink()

    def unpublish(self, key):
        with CATALOG_LOCK, self.lock:
            catalog=self.root/'catalog.json'
            if not catalog.exists():return
            data=json.loads(catalog.read_text('utf-8-sig'))
            item=data['packages'].pop(key,None)
            if item is None:return
            path=self.safe_path(item['filename'])
            pending=catalog.with_suffix('.remove.tmp')
            with pending.open('x',encoding='utf-8') as output:json.dump(data,output,ensure_ascii=False,indent=2)
            pending.replace(catalog)
            path.unlink();self.stamp=None

    def serve(self, handler, key, head_only=False):
        with self.lock:
            self.refresh()
            item = self.packages.get(key)
        if not item:
            return handler.respond(404, {'error': '客户端整合包不存在'})
        if not self.capacity.acquire(blocking=False):
            return handler.respond(503, {'error': '下载连接已满，请稍后重试'})
        try:
            try:
                path = self.safe_path(item['filename'])
                stream = path.open('rb')
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_size != item['size']:
                    stream.close()
                    raise ValueError('Download changed')
            except (OSError, ValueError):
                return handler.respond(404, {'error': '客户端整合包暂不可用'})
            with stream:
                size, start, end, code = info.st_size, 0, info.st_size - 1, 200
                etag = '"' + item['sha256'] + '"'
                value = handler.headers.get('Range') if not head_only else None
                if value and handler.headers.get('If-Range', etag) == etag:
                    match = re.fullmatch(r'bytes=(\d*)-(\d*)', value) if len(value) <= 128 else None
                    valid = bool(match and (match[1] or match[2]))
                    if valid:
                        if match[1]:
                            start = int(match[1])
                            end = min(int(match[2]), end) if match[2] else end
                        else:
                            amount = int(match[2])
                            start = max(0, size - amount)
                            valid = amount > 0
                        valid = valid and 0 <= start <= end < size
                    if not valid:
                        handler.send_response(416)
                        handler.send_header('Content-Range', f'bytes */{size}')
                        handler.send_header('Content-Length', '0')
                        handler.send_header('Cache-Control', 'private, no-store')
                        handler.end_headers()
                        return
                    code = 206
                handler.send_response(code)
                handler.send_header('Content-Type', 'application/zip')
                handler.send_header('Content-Disposition', f'attachment; filename="{item["filename"]}"')
                handler.send_header('Content-Length', str(end - start + 1))
                handler.send_header('Accept-Ranges', 'bytes')
                handler.send_header('ETag', etag)
                handler.send_header('Cache-Control', 'private, no-store')
                handler.send_header('X-Content-Type-Options', 'nosniff')
                handler.send_header('Referrer-Policy', 'no-referrer')
                if code == 206:
                    handler.send_header('Content-Range', f'bytes {start}-{end}/{size}')
                handler.end_headers()
                if head_only:
                    return
                handler.connection.settimeout(30)
                stream.seek(start)
                remaining = end - start + 1
                while remaining:
                    data = stream.read(min(1024 * 1024, remaining))
                    if not data:
                        break
                    handler.wfile.write(data)
                    remaining -= len(data)
        except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError):
            # A cancelled download does not affect server state or other requests.
            pass
        finally:
            self.capacity.release()
