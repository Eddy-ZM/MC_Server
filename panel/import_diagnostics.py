"""Bounded, read-only diagnoses of a failed current import boot attempt.

Reports describe evidence and next steps. They never execute suggestions, delete
mods, fetch files or claim an unknown failure can be repaired automatically.
"""
from __future__ import annotations

import re
import unicodedata

MAX_LOG_CHARS = 262144
MAX_DETAIL_CHARS = 1200
_FATAL = re.compile(
    r'(?m)^\[[^\r\n\]]+\]\s+\[(?:Server thread|ServerMain)/(?:ERROR|FATAL)\]'
    r'(?:\s+\[(?:minecraft/)?MinecraftServer\])?:\s*'
    r'(?:Encountered an? unexpected exception|Failed to start (?:the )?minecraft server|Exception in server tick loop)\b',
    re.IGNORECASE)
_SECRETS = re.compile(
    r'''(?ix)(\b(?:rcon[._-]?password|password|passwd|pwd|api[ _-]?key|access[ _-]?token|token|secret|client[ _-]?secret|authorization)\b|登录密码|口令|密钥)
    ["']?\s*[:=：]\s*(?:"[^"\r\n]*"|'[^'\r\n]*'|[^\s,;\r\n]+)''')


def _text(value, limit=MAX_LOG_CHARS):
    return value[-limit:] if isinstance(value, str) else ''


def _public(value, limit=MAX_DETAIL_CHARS):
    value = _text(value)
    # Normalize before matching sensitive labels so zero-width or bidi control
    # characters cannot hide an otherwise recognizable credential assignment.
    value = ''.join(char for char in value if char in '\n\t' or not unicodedata.category(char).startswith('C'))
    value = re.sub(r'(?i)\bBearer\s+[^\s,;\r\n]+', 'Bearer [已隐藏]', value)
    value = _SECRETS.sub(lambda match: match[1]+'=[已隐藏]', value)
    value = re.sub(r'(?i)(https?://)[^\s/:@]+:[^\s/@]+@', r'\1[已隐藏]@', value)
    value = re.sub(r'''["'](?:[A-Za-z]:[\\/]|/)[^"'\r\n]*["']''', '[本机路径已隐藏]', value)
    value = re.sub(r'(?i)(?:file:/+)?[A-Z]:[\\/][^\r\n"<>;]*', '[本机路径已隐藏]', value)
    value = re.sub(r'\\\\[^\r\n"<>;]+', '[本机路径已隐藏]', value)
    # The boundary excludes slash-separated Java class names, such as
    # net/minecraft/client/WorldClient, while accepting absolute Unix paths.
    value = re.sub(r'''(?<![\w./:])/(?:[^\s/"'<>;]+(?:/[^\s/"'<>;]+)*)/?''', '[本机路径已隐藏]', value)
    return value[:limit]


def _evidence(log, startup):
    match = _FATAL.search(log)
    if match:
        block = log[match.end():match.end()+65536]
        # Later failures during cleanup do not replace the first crashing mod.
        mods = list(re.finditer(r'Caught exception from\s+[^\r\n]+', block))
        if len(mods) > 1:
            block = block[:mods[1].start()]
        next_fatal = _FATAL.search(block)
        if next_fatal:
            block = block[:next_fatal.start()]
        return block, True
    if startup:
        return startup, True
    return log, False


def _details(block):
    selected = []
    for line in block.splitlines():
        if re.search(r'Caught exception from|Caused by:|Exception|Error:|Error\b|FAILED TO BIND|[Dd]uplicate [Mm]ods|[Mm]issing.*dependencies|class file version', line):
            value = _public(line.strip(), 400)
            if value and value not in selected:
                selected.append(value)
            if len(selected) == 3:
                break
    return _public('\n'.join(selected))


def public_diagnosis(value):
    """Revalidate persisted reports before exposing them through a public API.

    This is display data only. The automatic_repair flag never authorizes a
    repair; execution still requires matching a separately verified rule.
    """
    if not isinstance(value, dict):
        return None
    for name in ('code','title','summary'):
        if not isinstance(value.get(name), str) or not value[name].strip():
            return None
    if not re.fullmatch(r'[a-z][a-z0-9_]{0,63}', value['code']):
        return None
    for name in ('mod','details'):
        if name in value and not isinstance(value[name], str):
            return None
    suggestions = value.get('suggestions', [])
    if not isinstance(suggestions, list) or any(not isinstance(item, str) for item in suggestions):
        return None
    if 'automatic_repair' in value and type(value['automatic_repair']) is not bool:
        return None
    return {'code':value['code'], 'title':_public(value['title'],120),
            'summary':_public(value['summary'],500), 'mod':_public(value.get('mod',''),160),
            'details':_public(value.get('details',''),MAX_DETAIL_CHARS),
            'suggestions':[_public(item,300) for item in suggestions[:8] if item.strip()],
            'automatic_repair':value.get('automatic_repair',False)}


def diagnose_failure(outcome, analysis=None):
    """Return a JSON-safe public report for the latest isolated boot outcome."""
    outcome = outcome if isinstance(outcome, dict) else {}
    analysis = analysis if isinstance(analysis, dict) else {}
    log = _text(outcome.get('log_tail'))
    startup = _text(outcome.get('startup_failure'), 4096)
    block, fatal = _evidence(log, startup)
    phase = outcome.get('stage') if isinstance(outcome.get('stage'), str) else ''
    phases = {
        'analyzing':('analysis_failure', '整合包分析未完成', '整合包结构或版本信息未能完成分析，尚未进行开服测试。'),
        'preparing':('preparation_failure', '服务端准备未完成', '服务端文件或运行环境准备步骤未完成，尚未进行开服测试。'),
        'packaging':('client_packaging_failure', '客户端下载制作未完成', '客户端文件整理或压缩步骤未完成。'),
        'registering':('registration_failure', '服务器登记未完成', '开服测试后的服务器目录、访问名单或登记步骤未完成。'),
    }
    # _pipeline also uses startup_failure to carry PackError text from phases
    # that do not run the game. Such a string is not evidence of a server crash.
    if phase in phases:
        fatal = False
    mod_match = re.search(r'Caught exception from\s+([^\r\n；]+)', block)
    mod = _public(mod_match[1].strip(), 160) if mod_match else ''

    def report(code, title, summary, suggestions, details=None):
        return {'code':code, 'title':title, 'summary':_public(summary, 500), 'mod':mod,
                'details':_details(block) if details is None else _public(details),
                'suggestions':[_public(value, 300) for value in suggestions[:4]],
                'automatic_repair':False}

    if outcome.get('passed') is True:
        return report('not_failed', '测试未报告失败', '本次隔离测试已通过。', [], details='')
    if outcome.get('status') == 'sandbox_unavailable':
        return report('sandbox_unavailable', '隔离环境不可用', '主机无法建立本次导入所需的隔离环境。',
                      ['请管理员检查导入工作程序、指定 Java 与目录权限。', '修复隔离环境后重新提交，不应改用未隔离方式运行。'], details=outcome.get('message', ''))
    resource = _text(outcome.get('resource_failure'), 2048)
    if resource:
        if re.search(r'insufficient.*disk|free disk|disk space', resource, re.I):
            return report('insufficient_disk', '主机磁盘空间不足', '隔离测试因主机剩余空间不足而停止。',
                          ['请管理员清理已确认不再需要的历史导入数据或增加磁盘空间。', '保留原始整合包，空间充足后重新提交。'], details=resource)
        return report('resource_limit', '隔离资源达到上限', '本次隔离任务达到配置的资源上限。',
                      ['请管理员查看内存或目录占用，并核实整合包资源需求。', '不要直接取消隔离限制或反复创建相同任务。'], details=resource)

    if re.search(r'CurseForge\s+API|API\s+key|缺少密钥|未配置[^\r\n]*(?:API|密钥)', block, re.I):
        return report('download_configuration', '清单文件无法补齐', '本次包内仍有未解决文件，需要完整文件或有效的下载配置。',
                      ['上传含对应 mods 和安装记录的完整客户端包，避免只上传下载清单。', '若确实缺少文件，请管理员配置有效的 CurseForge API 密钥并核对下载授权。'], details=block)
    if re.search(r'无法获取清单|清单文件无法下载|依赖文件校验失败|校验和格式无效|缺少受支持的完整性校验和', block):
        return report('dependency_download', '依赖下载或校验失败', '所需文件未能从受支持来源取得，或未通过完整性校验。',
                      ['保留原整合包版本清单，核对下载来源、清单校验和及文件是否完整。', '请管理员检查官方源连接或下载权限；不要跳过文件校验。'], details=block)

    # A timeout alone cannot promote an earlier recoverable mod warning to the
    # root cause. Direct JVM launcher failures and bind failures are explicit.
    direct = re.search(r'(?im)^\s*(?:Error: (?:Unable to access jarfile|Invalid or corrupt jarfile)|Error: A JNI error has occurred|Exception in thread [^\r\n]+(?:UnsupportedClassVersionError|OutOfMemoryError)|java\.lang\.OutOfMemoryError\b|[^\r\n]*FAILED TO BIND TO PORT)', block)
    if outcome.get('timed_out') and not fatal and not direct:
        return report('startup_timeout', '启动或保存退出超时', '未在时间限制内完成启动及保存退出，现有信息不足以确认单一故障模组。',
                      ['请检查最后一段测试日志是否仍在生成世界、等待网络或保存数据。', '请管理员核实内存、CPU 和依赖完整性后处理，不要反复点击导入。'], details='')

    # Match the first actual cause before considering other trace content.
    cause = re.search(r'Caused by:\s*([^\r\n]+)', block)
    candidates = [cause[1], block] if cause else [block]
    for evidence in candidates:
        if re.search(r'net[./]minecraft[./]client[./]|invalid (?:side|dist) (?:DEDICATED_)?SERVER', evidence, re.I):
            return report('client_only_class', '模组加载了客户端专用类',
                          (mod+'：' if mod else '')+'专用服务端加载了仅客户端存在的类，需检查该模组的服务端兼容性。',
                          ['优先匹配已验证的兼容修复或模组官方服务端版本。', '不要仅凭这个异常删除整项模组；它可能同时包含服务端玩法。', '没有已验证方案时请管理员核对原包版本，修复后重新隔离测试。'])
        if re.search(r'MissingModsException|Missing or unsupported mandatory dependencies|Missing mandatory dependencies|requires.*(?:which is missing|not installed)', evidence, re.I):
            return report('missing_dependencies', '缺少必需依赖或版本不匹配', '整合包需要的模组、加载器或依赖版本未满足。',
                          ['按日志给出的依赖名称和版本范围补齐原整合包所需文件。', '优先复用包内文件与受校验清单下载，不要混用其他整合包的版本。', '补齐后重新隔离测试，客户端下载也需保持相同内容版本。'])
        if re.search(r'DuplicateModsFoundException|DuplicateModsFound|Duplicate Mods|Found duplicate mods', evidence, re.I):
            return report('duplicate_mods', '发现重复模组', '同一模组存在多个加载文件或冲突版本。',
                          ['请根据日志核对重复的模组 ID、文件和版本。', '保留整合包实际要求的唯一版本；确认后再重新提交，不应随机删除文件。'])
        if re.search(r'UnsupportedClassVersionError|only recognizes class file versions|class file version \d+.*runtime', evidence, re.I):
            major = analysis.get('java_major')
            java = f'本包识别为需要 Java {major}，请管理员核实已配置的对应运行时。' if type(major) is int and major in {8,16,17,21,25} else '请根据 Minecraft、加载器及日志中的 class file version 核实 Java 版本。'
            return report('java_version', 'Java 版本不兼容', '当前 Java 无法加载模组或加载器要求的字节码版本。',
                          [java, '使用主机已配置的正确隔离 Java 后重新测试，不要修改模组字节码版本号。'])
        if re.search(r'OutOfMemoryError|GC overhead limit exceeded|Could not reserve enough space for', evidence, re.I):
            return report('out_of_memory', '运行内存不足', 'Java 堆、原生内存或隔离内存额度不足。',
                          ['请管理员检查整合包内存需求、主机剩余内存及隔离额度。', '核实需求后调整测试资源，再重新提交；不要只扩大 Java 堆而忽略隔离总额度。'])
        if re.search(r'BindException|FAILED TO BIND TO PORT|Address already in use|Cannot assign requested address', evidence, re.I):
            return report('bind_failure', '监听地址或端口不可用', '服务端未能绑定测试所需的地址或端口。',
                          ['请管理员检查端口占用、地址配置及本次隔离网络配置。', '释放已确认冲突的端口或修正监听地址后重新测试。'])
        if re.search(r'TOML(?:Parse|Decode)Error|ParsingException|JsonSyntaxException|JSONDecodeError|YamlException|YAMLException|Failed to (?:load|read|parse)[^\r\n]*config', evidence, re.I):
            return report('invalid_configuration', '配置文件无法解析', '某个配置文件格式错误或与当前模组版本不兼容。',
                          ['根据日志核对配置项、行号和对应模组版本。', '保留原文件备份，再恢复该整合包对应版本的正确配置。'])
        if re.search(r'Invalid or corrupt jarfile|Unable to access jarfile|ZipException|zip END header not found|InvalidModFileException|invalid (?:CEN|LOC) header', evidence, re.I):
            return report('invalid_archive', 'JAR 缺失或损坏', '加载器或模组文件不存在、不可读取，或压缩结构损坏。',
                          ['重新取得原整合包对应文件，并核对发布方清单校验和。', '不要把改后缀的文件或下载错误页面当作 JAR；重新打包后提交。'])
        if re.search(r'NoClassDefFoundError|ClassNotFoundException', evidence):
            return report('missing_class', '依赖类缺失或不兼容', '运行时无法找到所需类，可能存在依赖缺失或版本冲突。',
                          ['核对异常中的类名及所属模组、必需依赖和加载器版本。', '使用整合包配套版本，不要因单个类缺失就安装任意最新依赖。'])
        if re.search(r'AccessDeniedException|PermissionError|Access is denied', evidence, re.I):
            return report('file_access', '文件访问被拒绝', '本次任务无法访问所需文件或目录。',
                          ['请管理员检查任务目录及指定运行时的隔离访问权限。', '不要放开整个主机磁盘权限；只修正该任务必需的访问。'])
    if phase in phases:
        code, title, summary = phases[phase]
        return report(code, title, summary,
                      ['请管理员核对下方具体错误和当前阶段所需的文件或设置。',
                       '保留原始包和任务日志，确认原因后再重新提交。'], details=startup or block)
    if fatal:
        return report('server_crash', '服务端启动崩溃', (mod+'：' if mod else '')+'本次测试记录了明确的服务端致命异常。',
                      ['请管理员核对下方首个异常和对应模组版本，匹配已验证的修复方案。', '没有验证过的修复时保留原包与日志，人工确认后重新测试。'])
    return report('unknown_failure', '导入测试未通过', '目前日志不足以确认具体原因，需要管理员进一步检查。',
                  ['保留本次原包和测试日志，核对进程退出情况及最后有效日志。', '没有已验证方案时不自动升级或删除模组；确认原因后再修复并测试。'])
