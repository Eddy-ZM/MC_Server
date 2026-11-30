"""Bounded startup evidence only; no guessing or downloading unknown artifacts."""
from __future__ import annotations

import re

MAX_LOG_CHARS=512*1024
MAX_LINE_CHARS=4096
_ID=r'[A-Za-z][A-Za-z0-9_.-]{0,63}'
_NUMBER=r'[0-9][A-Za-z0-9_.+*-]{0,47}'
_RANGE=r'[\[(][A-Za-z0-9_.+*, <>=-]{1,70}[\])]'
_VERSION=r'(?:'+_RANGE+r'|[<>=~^]{0,2}\s*'+_NUMBER+r')(?:\s+(?:or (?:above|later|newer)|and above))?'
_CLASS=r'[A-Za-z_$][A-Za-z0-9_$]{0,63}(?:[./][A-Za-z_$][A-Za-z0-9_$]{0,63}){1,12}'
_CLASS_ERROR=re.compile(r'\b(?:ClassNotFoundException|NoClassDefFoundError):\s*('+_CLASS+r')(?=$|[\s:;(])')


def _java_version(major):
    if not 45<=major<=100:return None
    return str(major-44) if major>=49 else '1.'+str(major-44)


def _dependency(name,version=None):
    result={'code':'missing_dependency','dependency':name,
            'summary':'缺少或不满足必需依赖：'+name+('，要求版本 '+version if version else '')+'。'}
    if version:result['required_version']=version
    return result


def diagnose_startup(text, *, minecraft=None):
    """Return only tightly matched names/ranges/classes from a failed attempt.

    The caller decides whether startup failed. Ordinary log lines do not prove
    failure; unrecognized evidence returns None and never authorizes a repair.
    """
    if not isinstance(text,str):return None
    # Overlong lines are discarded, rather than truncating a private path into
    # an apparently valid dependency/class token. No raw line reaches the API.
    lines=[line for line in text[-MAX_LOG_CHARS:].splitlines() if len(line)<=MAX_LINE_CHARS]
    log='\n'.join(lines)

    for line in lines:
        if 'UnsupportedClassVersionError' not in line:continue
        if re.search(r'preview features are not enabled|enable-preview',line,re.I):continue
        compiled=re.search(r'(?:class file version\s+|Unsupported major[.]minor version\s+)([0-9]{2,3})(?:[.][0-9]+)?',line,re.I)
        if not compiled:continue
        required=_java_version(int(compiled[1]))
        if required is None:continue
        runtime=re.search(r'only recognizes class file versions up to\s+([0-9]{2,3})(?:[.][0-9]+)?',line,re.I)
        current=_java_version(int(runtime[1])) if runtime else None
        summary='Java 版本不兼容：依赖要求 Java '+required+' 或更新版本'
        if current:summary+='，当前运行时为 Java '+current
        result={'code':'java_version','dependency':'Java','required_version':required,'summary':summary+'。'}
        if current:result['current_version']=current
        return result

    for index,line in enumerate(lines):
        # Forge/NeoForge's explicit dependency report keeps names and expected
        # ranges separate. A missing/incompatible actual value is mandatory.
        if 'Mod ID:' in line:
            match=re.search(r"Mod ID:\s*['\"]("+_ID+r")[\"']",line,re.I)
            expected=re.search(r"Expected range:\s*['\"]("+_VERSION+r")[\"']",line,re.I)
            actual=re.search(r"Actual version:\s*['\"]([^\r\n'\"]{1,80})[\"']",line,re.I)
            context='\n'.join(lines[max(0,index-3):index+1])
            if match and expected and actual and ('MISSING' in actual[1].upper() or re.search(r'missing or unsupported mandatory dependencies',context,re.I)):
                return _dependency(match[1],expected[1].strip())
        if 'MissingModsException' in line:
            context='\n'.join(lines[index:index+4])
            match=re.search(r'\brequires\s+\[\s*('+_ID+r')@('+_VERSION+r')',context,re.I)
            if match:return _dependency(match[1],match[2].strip())

    for index,line in enumerate(lines):
        # Plain exception text and Failure message are accepted. INFO/DEBUG
        # requirement listings without a missing/error marker are not failures.
        match=re.search(r'\bMod\s+'+_ID+r'\s+requires\s+('+_ID+r')\s+('+_VERSION+r')(?=$|[\s,.;])',line,re.I)
        if not match:continue
        context='\n'.join(lines[max(0,index-1):index+3])
        explicit=bool(re.search(r'\b(?:ERROR|FATAL|MissingModsException)\b|Failure message:|which is missing|not installed|mandatory dependencies',context,re.I))
        if explicit or line.strip().lower().startswith('mod '):return _dependency(match[1],match[2].strip())

    missing=[]
    for line in lines:
        match=_CLASS_ERROR.search(line)
        if match and len(match[1])<=200:missing.append(match[1].replace('/','.'))
    mixin='org.spongepowered.asm.launch.MixinTweaker'
    if mixin in missing:
        version={'1.7.10':'0.7.11','1.12.2':'0.8.5'}.get(minecraft) if isinstance(minecraft,str) else None
        result={'code':'missing_mixin','dependency':'Mixin','missing_class':mixin,
                'summary':'缺少 Mixin 启动依赖'+('，此 Minecraft 版本需要已适配的 Mixin '+version if version else '')+'（'+mixin+'）。'}
        if version:result['required_version']=version
        return result
    if missing:
        name=missing[0]
        return {'code':'missing_class','dependency':None,'missing_class':name,
                'summary':'无法加载依赖类：'+name+'；现有日志不能确认其所属依赖文件。'}
    return None
