"""Decode original log bytes without attempting to repair already-damaged text.

UTF-8 and Windows GB18030/GBK records may coexist after a console redirection or
server upgrade. Detection therefore operates per line. Incomplete final code
points remain invisible until the next poll obtains their remaining bytes.
"""
import codecs


def _hint(value):
    if value is None:
        return None
    try:
        normalized = codecs.lookup(value).name
    except (LookupError,TypeError) as exc:
        raise ValueError('不支持的日志编码提示') from exc
    if normalized in ('utf-8','utf-8-sig'):
        return 'utf-8'
    if normalized in ('gbk','gb18030'):
        return 'gb18030'
    if normalized in ('utf-16','utf-16-le','utf-16-be'):
        return normalized
    raise ValueError('不支持的日志编码提示')


def _incremental(raw, encoding, errors='strict'):
    # final=False is deliberate: a file can be sampled between writes of the
    # bytes making up one Unicode code point. The next full tail poll retries it.
    return codecs.getincrementaldecoder(encoding)(errors=errors).decode(raw,final=False)


def _skip_first_line(raw, encoding):
    if encoding in ('utf-16-le','utf-16-be'):
        newline = '\n'.encode(encoding)
        carriage = '\r'.encode(encoding)
    else:
        newline,carriage = b'\n',b'\r'
    separator = raw.find(newline)
    if separator>=0:
        return raw[separator+len(newline):]
    separator = raw.find(carriage)
    return raw[separator+len(carriage):] if separator>=0 else b''


def decode_log_bytes(raw, *, encoding_hint=None, start_truncated=False):
    """Return text for a bounded whole-file or tail snapshot of original bytes.

    BOMs take precedence. A GBK/GB18030 hint selects that decoder explicitly;
    otherwise each byte-oriented line tries UTF-8 before GB18030. UTF-16 tails
    lacking the BOM must supply the endian hint learned from the file header.

    Set start_truncated only when the snapshot begins at a nonzero file offset.
    It drops the first partial record, including any partial character or secret.
    Callers that already removed that record should leave the flag false. This
    function intentionally performs no redaction; redact the decoded text next.
    """
    if not isinstance(raw,(bytes,bytearray,memoryview)):
        raise TypeError('日志内容必须是字节')
    raw = bytes(raw)
    encoding = _hint(encoding_hint)
    if raw.startswith(codecs.BOM_UTF8):
        raw,encoding = raw[len(codecs.BOM_UTF8):],'utf-8'
    elif raw.startswith(codecs.BOM_UTF16_LE):
        raw,encoding = raw[len(codecs.BOM_UTF16_LE):],'utf-16-le'
    elif raw.startswith(codecs.BOM_UTF16_BE):
        raw,encoding = raw[len(codecs.BOM_UTF16_BE):],'utf-16-be'
    elif encoding=='utf-16':
        # Endianness cannot be reliably recovered from a detached UTF-16 tail.
        raise ValueError('UTF-16 日志尾部需要明确字节序提示')
    if not raw:
        return ''
    if start_truncated:
        raw = _skip_first_line(raw,encoding)
    if encoding in ('utf-16-le','utf-16-be','gb18030'):
        return _incremental(raw,encoding,errors='replace')
    decoded = []
    for line in raw.splitlines(keepends=True):
        try:
            text = _incremental(line,'utf-8')
        except UnicodeDecodeError:
            text = _incremental(line,'gb18030',errors='replace')
        decoded.append(text)
    return ''.join(decoded)
