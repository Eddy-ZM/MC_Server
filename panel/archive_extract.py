"""Bounded, non-executing extraction for supported player upload archives."""
from contextlib import contextmanager
from pathlib import Path
import re
import subprocess
import tarfile
import threading
import time

from pack_analysis import PackError, ExtractionLimits, safe_extract, _archive_path, _ordinary

SEVEN_ZIP = Path(r'C:\Program Files\7-Zip\7z.exe')
COMMAND_TIMEOUT = 120
ARCHIVE_TIMEOUT = 600
LIST_LIMIT = 64*1024**2


def _limits(value):
    return ExtractionLimits(**value) if isinstance(value, dict) else value or ExtractionLimits()


def _destination(destination):
    root = Path(destination)
    if root.exists():
        _ordinary(root)
        if not root.is_dir() or any(root.iterdir()):
            raise PackError('解包目标必须是空的工作目录')
    if root.parent.resolve(strict=True)!=root.parent.absolute():
        raise PackError('解包目标不能经过重解析目录')
    return root


def _validate(entries, limits, source_size):
    if not entries or len(entries)>limits.max_entries:
        raise PackError('压缩包文件数量为空或超过上限')
    seen, spellings, files, total = {}, {}, set(), 0
    for item in entries:
        relative = _archive_path(item['name'])
        item['relative'] = relative
        key = relative.as_posix().casefold()
        if key in seen:
            raise PackError('压缩包包含重复或大小写冲突的路径')
        seen[key] = item['directory']
        for end in range(1,len(relative.parts)+1):
            spelling = '/'.join(relative.parts[:end])
            folded = spelling.casefold()
            if folded in spellings and spellings[folded]!=spelling:
                raise PackError('压缩包包含大小写不一致的目录或文件')
            spellings[folded] = spelling
        size = item['size']
        if size<0 or size>limits.max_file_bytes or item['directory'] and size:
            raise PackError('压缩包单个文件或目录大小无效')
        packed = item.get('packed')
        if packed is not None and packed<0:
            raise PackError('压缩包文件压缩大小无效')
        if size and packed and size>packed*limits.max_ratio:
            raise PackError('压缩包解压比例过高')
        total += size
        if total>limits.max_total_bytes:
            raise PackError('压缩包展开后超过空间上限')
        if not item['directory']:
            files.add(key)
    if not files:
        raise PackError('压缩包没有可导入的文件')
    for key in seen:
        parts = key.split('/')
        if any('/'.join(parts[:end]) in files for end in range(1,len(parts))):
            raise PackError('压缩包文件与目录路径发生冲突')
    if total>max(1,source_size)*limits.max_ratio:
        raise PackError('压缩包整体解压比例过高')
    return {'entries':len(entries), 'files':len(files), 'uncompressed_bytes':total, 'archive_bytes':source_size}


def _write(source, target, size, limits):
    target.parent.mkdir(parents=True,exist_ok=True)
    written = 0
    with target.open('xb') as destination:
        while chunk := source.read(min(1024**2, size-written+1)):
            written += len(chunk)
            if written>size or written>limits.max_file_bytes:
                raise PackError('压缩包文件实际展开大小不正确')
            destination.write(chunk)
    if written!=size:
        raise PackError('压缩包文件不完整或分卷缺失')


class _SafeTarInfo(tarfile.TarInfo):
    def _proc_pax(self, archive):
        if self.size>2*1024**2:
            raise PackError('TAR 扩展元数据过大')
        result = super()._proc_pax(archive)
        if result and (result.sparse is not None or any(key.startswith('GNU.sparse') for key in result.pax_headers)):
            raise PackError('不支持 TAR 稀疏文件')
        return result

    def _proc_gnulong(self, archive):
        if self.size>2*1024**2:
            raise PackError('TAR 扩展文件名过大')
        return super()._proc_gnulong(archive)

    def _proc_sparse(self, archive):
        raise PackError('不支持 TAR 稀疏文件')


def _tar(source, root, limits):
    entries = []
    def name(value):
        while value.startswith('./'):value=value[2:]
        return value
    with tarfile.open(source, 'r:*', tarinfo=_SafeTarInfo) as archive:
        for item in archive:
            if len(entries)>=limits.max_entries:
                raise PackError('压缩包文件数量超过上限')
            if not (item.isfile() or item.isdir()) or item.sparse is not None:
                raise PackError('TAR 只能包含普通文件或目录，不能包含链接、设备或稀疏文件')
            if item.isdir() and item.name in ('.','./'):continue
            entries.append({'name':name(item.name), 'size':item.size, 'directory':item.isdir()})
    result = _validate(entries, limits, source.stat().st_size)
    root.mkdir(exist_ok=True)
    with tarfile.open(source, 'r:*', tarinfo=_SafeTarInfo) as archive:
        index=0
        for item in archive:
            if item.isdir() and item.name in ('.','./'):continue
            if index>=len(entries):
                raise PackError('压缩包在解包过程中发生变化')
            expected = entries[index]
            if name(item.name)!=expected['name'] or item.size!=expected['size'] or item.isdir()!=expected['directory']:
                raise PackError('压缩包在解包过程中发生变化')
            target = root.joinpath(*expected['relative'].parts)
            if item.isdir():
                target.mkdir(parents=True,exist_ok=True)
            else:
                with archive.extractfile(item) as stream:
                    _write(stream,target,item.size,limits)
            index+=1
    return result


@contextmanager
def _command(arguments, timeout):
    if not SEVEN_ZIP.is_file():
        raise PackError('主机尚未安装可信 7-Zip，暂不支持此压缩格式')
    process = subprocess.Popen([str(SEVEN_ZIP),*arguments], stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    timed_out = threading.Event()
    def stop():
        timed_out.set()
        try:process.kill()
        except OSError:pass
    timer = threading.Timer(timeout,stop)
    timer.daemon = True
    timer.start()
    try:
        yield process.stdout
        code = process.wait(timeout=5)
        if timed_out.is_set():
            raise PackError('压缩包检查或解包超时')
        if code!=0:
            raise PackError('压缩包损坏、已加密或分卷缺失；请上传完整未加密的单文件压缩包')
    finally:
        timer.cancel()
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        process.stdout.close()


def _seven_entries(source, limits):
    with _command(['l','-slt','-ba','-sccUTF-8','-p-','--',str(source)],COMMAND_TIMEOUT) as stream:
        raw = stream.read(LIST_LIMIT+1)
        if len(raw)>LIST_LIMIT:
            raise PackError('压缩包目录清单超过大小上限')
    try:
        listing = raw.decode('utf-8').replace('\r\r\n','\n').replace('\r\n','\n')
    except UnicodeError as exc:
        raise PackError('压缩包文件名编码无法安全读取') from exc
    records = []
    record = {}
    for line in listing.split('\n')+['']:
        if not line:
            if record:
                records.append(record)
                if len(records)>limits.max_entries:
                    raise PackError('压缩包文件数量超过上限')
                record = {}
            continue
        if ' = ' not in line:
            raise PackError('压缩包目录清单格式不安全')
        key,value = line.split(' = ',1)
        if key in record:
            raise PackError('压缩包目录清单存在歧义')
        record[key] = value
    entries = []
    for record in records:
        if 'Path' not in record or 'Size' not in record:
            raise PackError('压缩包目录清单不完整')
        name = record['Path'].replace('\\','/')
        if any(character in name for character in '@*?[]') or name.startswith('-'):
            raise PackError('压缩包文件名包含通配符或列表文件歧义')
        if record.get('Encrypted','-')!='-' or any(record.get(key) for key in ('Symbolic Link','Hard Link','Reparse Point')):
            raise PackError('不支持加密、链接或重解析压缩条目')
        attributes = record.get('Attributes','')
        if re.search(r'(?:^|\s)[lbcps][rwxstST-]{9}(?:\s|$)',attributes) or record.get('Anti','-')=='+':
            raise PackError('不支持链接、设备或特殊压缩条目')
        try:
            size = int(record['Size'])
            packed = int(record['Packed Size']) if record.get('Packed Size') else None
        except ValueError as exc:
            raise PackError('压缩包文件大小无效') from exc
        directory = record.get('Folder')=='+' or bool(re.match(r'^D',attributes)) or attributes.startswith('D_')
        entries.append({'name':name, 'selector':record['Path'], 'size':size, 'packed':packed, 'directory':directory})
    return entries


def _seven(source, root, limits):
    deadline = time.monotonic()+ARCHIVE_TIMEOUT
    entries = _seven_entries(source,limits)
    result = _validate(entries,limits,source.stat().st_size)
    root.mkdir(exist_ok=True)
    for item in entries:
        target = root.joinpath(*item['relative'].parts)
        if item['directory']:
            target.mkdir(parents=True,exist_ok=True)
            continue
        remaining = deadline-time.monotonic()
        if remaining<=0:
            raise PackError('压缩包解包超时')
        # -spd disables wildcard matching; validated filenames cannot become
        # switches or @listfiles. stdout is the sole extraction channel.
        with _command(['x','-so','-spd','-y','-p-','--',str(source),item['selector']],min(COMMAND_TIMEOUT,remaining)) as stream:
            _write(stream,target,item['size'],limits)
    return result


def safe_unpack(source, destination, filename, limits=None):
    """Extract a supported complete archive into an empty owned staging tree."""
    limits = _limits(limits)
    source = Path(source).absolute()
    lower = str(filename).lower()
    try:
        if lower.endswith(('.zip','.mrpack')):
            return safe_extract(source,destination,limits)
        root = _destination(destination)
        if lower.endswith(('.tar','.tar.gz','.tgz')):
            return _tar(source,root,limits)
        if lower.endswith(('.7z','.rar')):
            if re.search(r'(?i)(?:\.part\d+\.rar|\.r\d\d|\.7z\.\d+)$',lower):
                raise PackError('不支持分卷压缩包，请合并为完整单文件后上传')
            return _seven(source,root,limits)
        raise PackError('支持 ZIP、MRPACK、7Z、RAR、TAR、TAR.GZ 或 TGZ 压缩包')
    except PackError:
        raise
    except (OSError,tarfile.TarError,EOFError,subprocess.SubprocessError) as exc:
        raise PackError('压缩包不可读取、已损坏或使用不支持的格式') from exc
