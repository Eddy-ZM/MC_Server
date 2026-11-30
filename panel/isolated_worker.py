"""Windows AppContainer execution for untrusted imported Minecraft content.

There is deliberately no fallback to ordinary subprocess execution. Only trusted
Java runtimes copied by the owner into IMPORT_ROOT/runtimes are executable.
Uploaded scripts are never executed. Each job receives a unique AppContainer SID.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time
from log_encoding import decode_log_bytes

IMPORT_ROOT = Path(r'D:\MinecraftImportWork')
SERVER_ROOT = Path(r'D:\MinecraftServer')
CONFIG = IMPORT_ROOT / 'worker-config.json'
DONE_PATTERN = r'Done \([^\r\n]*\)! For help|Done \([^\r\n]*\)!'
_STARTUP_FATAL = re.compile(
    r'(?m)^\[[^\r\n\]]+\]\s+\[(?:Server thread|ServerMain)/(?:ERROR|FATAL)\]'
    r'(?:\s+\[(?:minecraft/)?MinecraftServer\])?:\s*'
    r'(?:Encountered an unexpected exception|Failed to start (?:the )?minecraft server|Exception in server tick loop)\b',
    re.IGNORECASE)
_LOCK = threading.RLock()
_VENDOR = Path(__file__).resolve().parent/'vendor'
if _VENDOR.is_dir() and str(_VENDOR) not in sys.path:
    sys.path.insert(0,str(_VENDOR))


class SandboxUnavailable(RuntimeError):
    """Containment could not be established; no untrusted instruction has run."""


def _plain_path(path: Path, root: Path, *, must_exist=True) -> Path:
    path = Path(path)
    if not path.is_absolute() or path.resolve(strict=must_exist) != path:
        raise SandboxUnavailable('The sandbox path is redirected or is not absolute')
    if path != root and not path.is_relative_to(root):
        raise SandboxUnavailable('The sandbox path is outside the permitted root')
    for item in (path, *[parent for parent in path.parents if parent.is_relative_to(root)]):
        if item.exists():
            info=item.lstat()
            if item.is_symlink() or getattr(info,'st_file_attributes',0)&0x400:
                raise SandboxUnavailable('Reparse points are not sandbox locations')
    return path


def _read_config():
    if os.name != 'nt' or ctypes.sizeof(ctypes.c_void_p) != 8:
        raise SandboxUnavailable('The import worker requires 64-bit Windows')
    try:
        config=json.loads(CONFIG.read_text('utf-8-sig'))
    except (OSError,ValueError):
        raise SandboxUnavailable('The isolated import worker has not been provisioned')
    if config.get('backend')!='windows-appcontainer-v1' or config.get('active_process_limit')!=1:
        raise SandboxUnavailable('The import worker containment configuration is invalid')
    return config


def validate_request(java, arguments, cwd, mode='test'):
    config=_read_config()
    java=Path(java)
    allowed=[Path(value) for value in config.get('runtimes',{}).values()]
    if java not in allowed:
        raise SandboxUnavailable('Only a provisioned, trusted Java runtime may be executed')
    _plain_path(java,IMPORT_ROOT/'runtimes')
    if java.name.lower()!='java.exe' or not java.is_file():
        raise SandboxUnavailable('The trusted Java executable is unavailable')
    cwd=Path(cwd)
    if mode=='test':
        _plain_path(cwd,IMPORT_ROOT/'jobs')
        relative=cwd.relative_to(IMPORT_ROOT/'jobs')
        if len(relative.parts)!=2 or not re.fullmatch('[a-f0-9]{32}',relative.parts[0]) or relative.parts[1]!='sandbox':
            raise SandboxUnavailable('Tests must use one import job sandbox directory')
    elif mode=='server':
        _plain_path(cwd,SERVER_ROOT)
        if len(cwd.relative_to(SERVER_ROOT).parts)!=1:
            raise SandboxUnavailable('Imported servers must occupy a dedicated server directory')
        marker=cwd/'.isolated-server.json'
        try:
            metadata=json.loads(marker.read_text('utf-8'))
        except (OSError,ValueError):
            raise SandboxUnavailable('The imported server is not registered for isolated execution')
        if metadata.get('backend')!='windows-appcontainer-v1':
            raise SandboxUnavailable('The imported server containment marker is invalid')
        if not config.get('production_firewall_verified'):
            raise SandboxUnavailable('Production network containment has not been verified')
    elif mode=='gateway':
        # The owner-private gateway state, source registration and exact copied
        # launch plan are checked again in the independent supervisor and here.
        from gateway_isolation import validate_gateway_request
        validate_gateway_request(java,arguments,cwd,config=config)
    else:
        raise SandboxUnavailable('Unsupported isolated execution mode')
    if not isinstance(arguments,(list,tuple)) or len(arguments)>128 or any(not isinstance(arg,str) or '\x00' in arg or len(arg)>32768 for arg in arguments):
        raise SandboxUnavailable('Invalid Java arguments')
    if sum(len(arg)+1 for arg in arguments)>28000:
        raise SandboxUnavailable('Java command line exceeds the worker limit')
    return config,java,cwd,list(arguments)


def profile_name(cwd, mode):
    # ASCII-only case normalization is reproducible in the privileged .NET
    # broker without different Unicode case-folding tables changing an SID.
    normalized=str(Path(cwd)).translate(str.maketrans('ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz'))
    digest=hashlib.sha256(normalized.encode('utf-8')).hexdigest()[:32]
    return 'ZiwenMu.MinecraftImport.'+mode+'.'+digest


def _safe_log_path(cwd,mode,log_path):
    if mode=='test':
        private=cwd.parent
    else:
        private=IMPORT_ROOT/'managed'/hashlib.sha256(str(cwd).encode('utf-8')).hexdigest()[:32]
        if log_path is not None:
            private=Path(log_path).parent
            _plain_path(private,IMPORT_ROOT/'managed')
            if len(private.relative_to(IMPORT_ROOT/'managed').parts)!=1:
                raise SandboxUnavailable('Managed logs require one private owner directory')
        private.mkdir(parents=True,exist_ok=True)
    result=Path(log_path) if log_path is not None else private/'console.log'
    _plain_path(result,private,must_exist=False)
    if result.parent!=private or result==cwd or result.is_relative_to(cwd):
        raise SandboxUnavailable('Logs must remain outside AppContainer-writable directories')
    return result


def _run_acl(path, arguments):
    result=subprocess.run([str(Path(os.environ['SystemRoot'])/'System32'/'icacls.exe'),str(path),*arguments],
                          capture_output=True,creationflags=subprocess.CREATE_NO_WINDOW,timeout=60)
    if result.returncode:
        raise SandboxUnavailable('The worker could not apply its filesystem containment ACL')


class _Api:
    """Lazy ctypes declarations so unit tests can inspect policy without Win32 calls."""
    def __init__(self):
        if os.name!='nt':raise SandboxUnavailable('AppContainer is available only on Windows')
        self.k=ctypes.WinDLL('kernel32',use_last_error=True)
        self.u=ctypes.WinDLL('userenv',use_last_error=True)
        self.a=ctypes.WinDLL('advapi32',use_last_error=True)
        P=ctypes.c_void_p; D=wintypes.DWORD; H=wintypes.HANDLE; B=wintypes.BOOL; S=ctypes.c_size_t
        declarations={
            'CloseHandle':([H],B),'FreeLibrary':([H],B),
            'CreateJobObjectW':([P,wintypes.LPCWSTR],H),
            'SetInformationJobObject':([H,ctypes.c_int,P,D],B),
            'AssignProcessToJobObject':([H,H],B),'TerminateJobObject':([H,wintypes.UINT],B),
            'TerminateProcess':([H,wintypes.UINT],B),'ResumeThread':([H],D),
            'WaitForSingleObject':([H,D],D),'GetExitCodeProcess':([H,ctypes.POINTER(D)],B),
            'InitializeProcThreadAttributeList':([P,D,D,ctypes.POINTER(S)],B),
            'UpdateProcThreadAttribute':([P,D,S,P,S,P,P],B),
            'DeleteProcThreadAttributeList':([P],None),
            'CreatePipe':([ctypes.POINTER(H),ctypes.POINTER(H),P,D],B),
            'SetHandleInformation':([H,D,D],B),
            'ReadFile':([H,P,D,ctypes.POINTER(D),P],B),'WriteFile':([H,P,D,ctypes.POINTER(D),P],B),
            'CreateProcessW':([wintypes.LPCWSTR,wintypes.LPWSTR,P,P,B,D,P,wintypes.LPCWSTR,P,P],B),
            'LocalFree':([P],P),
        }
        for name,(args,result) in declarations.items():
            function=getattr(self.k,name);function.argtypes=args;function.restype=result
        self.u.CreateAppContainerProfile.argtypes=[wintypes.LPCWSTR,wintypes.LPCWSTR,wintypes.LPCWSTR,P,D,ctypes.POINTER(P)]
        self.u.CreateAppContainerProfile.restype=ctypes.c_long
        self.u.DeriveAppContainerSidFromAppContainerName.argtypes=[wintypes.LPCWSTR,ctypes.POINTER(P)]
        self.u.DeriveAppContainerSidFromAppContainerName.restype=ctypes.c_long
        self.u.DeleteAppContainerProfile.argtypes=[wintypes.LPCWSTR];self.u.DeleteAppContainerProfile.restype=ctypes.c_long
        self.a.ConvertSidToStringSidW.argtypes=[P,ctypes.POINTER(wintypes.LPWSTR)]
        self.a.ConvertSidToStringSidW.restype=B
        self.a.ConvertStringSidToSidW.argtypes=[wintypes.LPCWSTR,ctypes.POINTER(P)];self.a.ConvertStringSidToSidW.restype=B
        self.a.FreeSid.argtypes=[P];self.a.FreeSid.restype=P

    def check(self, value, message):
        if not value:raise SandboxUnavailable(message+' (Windows error '+str(ctypes.get_last_error())+')')
        return value


class _SecurityAttributes(ctypes.Structure):
    _fields_=[('length',wintypes.DWORD),('descriptor',ctypes.c_void_p),('inherit',wintypes.BOOL)]


class _StartupInfo(ctypes.Structure):
    _fields_=[('cb',wintypes.DWORD),('reserved',wintypes.LPWSTR),('desktop',wintypes.LPWSTR),('title',wintypes.LPWSTR),
              ('x',wintypes.DWORD),('y',wintypes.DWORD),('x_size',wintypes.DWORD),('y_size',wintypes.DWORD),
              ('x_count',wintypes.DWORD),('y_count',wintypes.DWORD),('fill',wintypes.DWORD),('flags',wintypes.DWORD),
              ('show',wintypes.WORD),('reserved2_count',wintypes.WORD),('reserved2',ctypes.c_void_p),
              ('stdin',wintypes.HANDLE),('stdout',wintypes.HANDLE),('stderr',wintypes.HANDLE)]


class _StartupInfoEx(ctypes.Structure):
    _fields_=[('base',_StartupInfo),('attributes',ctypes.c_void_p)]


class _ProcessInfo(ctypes.Structure):
    _fields_=[('process',wintypes.HANDLE),('thread',wintypes.HANDLE),('pid',wintypes.DWORD),('tid',wintypes.DWORD)]


class _SidAttributes(ctypes.Structure):
    _fields_=[('sid',ctypes.c_void_p),('attributes',wintypes.DWORD)]


class _SecurityCapabilities(ctypes.Structure):
    _fields_=[('sid',ctypes.c_void_p),('capabilities',ctypes.POINTER(_SidAttributes)),('count',wintypes.DWORD),('reserved',wintypes.DWORD)]


class _BasicLimit(ctypes.Structure):
    _fields_=[('process_time',ctypes.c_longlong),('job_time',ctypes.c_longlong),('flags',wintypes.DWORD),
              ('min_working_set',ctypes.c_size_t),('max_working_set',ctypes.c_size_t),('active',wintypes.DWORD),
              ('affinity',ctypes.c_size_t),('priority',wintypes.DWORD),('scheduling',wintypes.DWORD)]


class _IoCounters(ctypes.Structure):
    _fields_=[(name,ctypes.c_ulonglong) for name in ('read_ops','write_ops','other_ops','read_bytes','write_bytes','other_bytes')]


class _ExtendedLimit(ctypes.Structure):
    _fields_=[('basic',_BasicLimit),('io',_IoCounters),('process_memory',ctypes.c_size_t),('job_memory',ctypes.c_size_t),
              ('peak_process',ctypes.c_size_t),('peak_job',ctypes.c_size_t)]


class _CpuLimit(ctypes.Structure):
    _fields_=[('flags',wintypes.DWORD),('rate',wintypes.DWORD)]


def _create_profile(api, name):
    sid=ctypes.c_void_p()
    result=api.u.CreateAppContainerProfile(name,'Minecraft isolated importer','Untrusted Minecraft import execution',None,0,ctypes.byref(sid))
    if result!=0:
        result=api.u.DeriveAppContainerSidFromAppContainerName(name,ctypes.byref(sid))
        if result!=0:raise SandboxUnavailable('AppContainer profile could not be created or opened')
    text=wintypes.LPWSTR()
    try:
        api.check(api.a.ConvertSidToStringSidW(sid,ctypes.byref(text)),'Cannot inspect AppContainer identity')
        return sid,text.value
    finally:
        if text:api.k.LocalFree(text)


def _grant_profile_access(api, sid_string, java, cwd):
    runtime=java.parent.parent
    # No inherited access to other jobs: grant this identity only this runtime
    # read/execute and this specific instance write access.
    _run_acl(runtime,['/grant',f'*{sid_string}:(OI)(CI)RX','/T','/Q'])
    _run_acl(cwd,['/grant',f'*{sid_string}:(OI)(CI)M','/T','/Q'])
    _run_acl(cwd,['/setintegritylevel','(OI)(CI)L','/T','/Q'])
    # Java toRealPath inspects ancestors. These ACEs apply to the directories
    # themselves only and never grant access to private sibling files/jobs.
    for directory in dict.fromkeys((*cwd.parents,*runtime.parents)):
        if directory==Path(directory.anchor):continue  # Administrator setup grants drive-root attributes/traverse only.
        _run_acl(directory,['/grant',f'*{sid_string}:RX','/Q'])


def prepare_server_profile(cwd, java=None):
    """Register an owner-selected server identity, without executing its content.

    The privileged network broker must keep CheckNetIsolation -is -p=<sid>
    alive for this profile. Do not add an outbound (-a) loopback exemption.
    """
    config=_read_config()
    cwd=_plain_path(Path(cwd),SERVER_ROOT)
    if len(cwd.relative_to(SERVER_ROOT).parts)!=1:
        raise SandboxUnavailable('An isolated server must have one dedicated directory')
    try:metadata=json.loads((cwd/'.isolated-server.json').read_text('utf-8'))
    except (OSError,ValueError):raise SandboxUnavailable('Missing isolated server registration')
    if metadata.get('backend')!='windows-appcontainer-v1':
        raise SandboxUnavailable('Invalid isolated server registration')
    java=Path(java or config['runtimes']['java17'])
    if str(java) not in config.get('runtimes',{}).values():
        raise SandboxUnavailable('The server runtime is not provisioned')
    _plain_path(java,IMPORT_ROOT/'runtimes')
    api=_Api();sid=None;name=profile_name(cwd,'server')
    try:
        sid,sid_string=_create_profile(api,name)
        _grant_profile_access(api,sid_string,java,cwd)
        return {'backend':'windows-appcontainer-v1','profile':name,'sid':sid_string,
                'server_path':str(cwd),'loopback_inbound_requires_broker':True}
    finally:
        if sid:api.a.FreeSid(sid)


def prepare_gateway_profile(cwd,java,arguments):
    """Create only the verified copied instance's profile; execute nothing."""
    _,java,cwd,_=validate_request(java,arguments,cwd,'gateway')
    api=_Api();sid=None;name=profile_name(cwd,'gateway')
    try:
        sid,sid_string=_create_profile(api,name)
        _grant_profile_access(api,sid_string,java,cwd)
        return {'backend':'windows-appcontainer-v1','profile':name,'sid':sid_string,
                'server_path':str(cwd),'loopback_inbound_requires_broker':True}
    finally:
        if sid:api.a.FreeSid(sid)


class SandboxProcess:
    """Own one Job Object; closing it always terminates every sandbox child."""
    def __init__(self,api,process,job,stdin_write,stdout_read,profile,mode,log_path):
        self.api,self.handle,self.job=api,process.process,job
        self.pid=process.pid
        self.stdin_write,self.stdout_read=stdin_write,stdout_read
        self.profile,self.mode,self.log_path=profile,mode,Path(log_path)
        self.output=bytearray();self.output_lock=threading.Lock();self.closed=False
        self.reader=threading.Thread(target=self._read_output,daemon=True)
        self.reader.start()

    def _read_output(self):
        buffer=ctypes.create_string_buffer(65536)
        try:
            with self.log_path.open('ab',buffering=0) as log:
                while True:
                    count=wintypes.DWORD()
                    if not self.api.k.ReadFile(self.stdout_read,buffer,len(buffer),ctypes.byref(count),None) or not count.value:break
                    raw=buffer.raw[:count.value]
                    with self.output_lock:
                        self.output.extend(raw)
                        if len(self.output)>262144:del self.output[:-262144]
                    # Disk output is bounded as well as in-memory output.
                    if log.tell()<32*1024*1024:log.write(raw[:max(0,32*1024*1024-log.tell())])
        except OSError:
            pass

    def tail(self):
        with self.output_lock:return decode_log_bytes(self.output, start_truncated=len(self.output)>=262144)

    def poll(self):
        if self.closed:return None
        if self.api.k.WaitForSingleObject(self.handle,0)==0:
            code=wintypes.DWORD()
            if self.api.k.GetExitCodeProcess(self.handle,ctypes.byref(code)):return code.value
        return None

    def write_stdin(self,text):
        if text!='stop\n':raise ValueError('The sandbox controller only accepts graceful stop')
        raw=text.encode('ascii');count=wintypes.DWORD()
        self.api.check(self.api.k.WriteFile(self.stdin_write,raw,len(raw),ctypes.byref(count),None),'Cannot send sandbox graceful stop')

    def wait(self,timeout=None):
        deadline=None if timeout is None else time.monotonic()+timeout
        while True:
            code=self.poll()
            if code is not None:return code
            if deadline is not None and time.monotonic()>=deadline:raise TimeoutError('Isolated process wait expired')
            time.sleep(.1)

    def close(self):
        if self.closed:return
        self.closed=True
        # Kill-on-close and an explicit termination both apply only to this job.
        self.api.k.TerminateJobObject(self.job,124)
        for handle in (self.stdin_write,self.handle,self.job):
            if handle:self.api.k.CloseHandle(handle)
        self.reader.join(timeout=3)
        if self.stdout_read:self.api.k.CloseHandle(self.stdout_read)
        if self.mode=='test':self.api.u.DeleteAppContainerProfile(self.profile)

    def __enter__(self):return self
    def __exit__(self,*args):self.close()


def spawn_isolated(java,arguments,cwd,*,mode='test',log_path=None,memory_mb=4096,cpu_percent=50):
    config,java,cwd,arguments=validate_request(java,arguments,cwd,mode)
    if not 512<=memory_mb<=8192 or not 1<=cpu_percent<=80:raise SandboxUnavailable('Invalid isolation resource limits')
    log_path=_safe_log_path(cwd,mode,log_path)
    api=_Api();name=profile_name(cwd,mode)
    sid=None;allocated=[];attrs=None;process=_ProcessInfo();job=None
    child_stdin=parent_stdin=parent_stdout=child_stdout=None
    try:
        sid,sid_string=_create_profile(api,name)
        _grant_profile_access(api,sid_string,java,cwd)
        capabilities=[]
        if mode in {'server','gateway'}:
            # Both inbound capability classes are needed to cover public/CGNAT
            # Tailscale addresses. Provisioned firewall rules block all outbound
            # connections by these dedicated Java executables. A hard process
            # limit of one prevents child-program firewall bypass.
            for value in ('S-1-15-3-2','S-1-15-3-3'):
                pointer=ctypes.c_void_p()
                api.check(api.a.ConvertStringSidToSidW(value,ctypes.byref(pointer)),'Cannot create network capability')
                allocated.append(pointer);capabilities.append(_SidAttributes(pointer,4))
        capability_array=(_SidAttributes*len(capabilities))(*capabilities) if capabilities else None
        security=_SecurityCapabilities(sid,capability_array,len(capabilities),0)
        attributes_size=ctypes.c_size_t()
        api.k.InitializeProcThreadAttributeList(None,2,0,ctypes.byref(attributes_size))
        attrs=ctypes.create_string_buffer(attributes_size.value)
        api.check(api.k.InitializeProcThreadAttributeList(attrs,2,0,ctypes.byref(attributes_size)),'Cannot initialize process isolation attributes')
        api.check(api.k.UpdateProcThreadAttribute(attrs,0,0x20009,ctypes.byref(security),ctypes.sizeof(security),None,None),'Cannot set AppContainer security capabilities')
        attributes=_SecurityAttributes(ctypes.sizeof(_SecurityAttributes),None,True)
        child_stdin=wintypes.HANDLE();parent_stdin=wintypes.HANDLE();parent_stdout=wintypes.HANDLE();child_stdout=wintypes.HANDLE()
        api.check(api.k.CreatePipe(ctypes.byref(child_stdin),ctypes.byref(parent_stdin),ctypes.byref(attributes),0),'Cannot create isolated stdin')
        api.check(api.k.CreatePipe(ctypes.byref(parent_stdout),ctypes.byref(child_stdout),ctypes.byref(attributes),0),'Cannot create isolated stdout')
        api.check(api.k.SetHandleInformation(parent_stdin,1,0),'Cannot restrict stdin inheritance')
        api.check(api.k.SetHandleInformation(parent_stdout,1,0),'Cannot restrict stdout inheritance')
        handles=(wintypes.HANDLE*2)(child_stdin,child_stdout)
        api.check(api.k.UpdateProcThreadAttribute(attrs,0,0x20002,handles,ctypes.sizeof(handles),None,None),'Cannot restrict inherited handles')
        job=api.check(api.k.CreateJobObjectW(None,None),'Cannot establish resource containment')
        limits=_ExtendedLimit();limits.basic.flags=0x2000|0x200|0x8;limits.basic.active=1 if mode in {'server','gateway'} else 32;limits.job_memory=memory_mb*1024*1024
        api.check(api.k.SetInformationJobObject(job,9,ctypes.byref(limits),ctypes.sizeof(limits)),'Cannot set process or memory containment')
        cpu=_CpuLimit(0x1|0x4,cpu_percent*100)
        api.check(api.k.SetInformationJobObject(job,15,ctypes.byref(cpu),ctypes.sizeof(cpu)),'Cannot set CPU containment')
        startup=_StartupInfoEx();startup.base.cb=ctypes.sizeof(startup);startup.base.flags=0x100;startup.base.stdin=child_stdin;startup.base.stdout=startup.base.stderr=child_stdout;startup.attributes=ctypes.cast(attrs,ctypes.c_void_p)
        temporary=cwd/'.sandbox-tmp';temporary.mkdir(exist_ok=True)
        arguments=['-Djava.io.tmpdir='+str(temporary),'-Djna.tmpdir='+str(temporary),*arguments]
        if mode in {'server','gateway'}:
            # The official authentication firewall allowlist is IPv4 only.
            arguments=['-Djava.net.preferIPv4Stack=true',*arguments]
        environment={'SystemRoot':os.environ['SystemRoot'],'WINDIR':os.environ['SystemRoot'],
                     'PATH':str(java.parent)+';'+str(Path(os.environ['SystemRoot'])/'System32'),
                     'JAVA_HOME':str(java.parent.parent),'TEMP':str(temporary),'TMP':str(temporary),
                     'USERPROFILE':str(temporary),'APPDATA':str(temporary),'LOCALAPPDATA':str(temporary)}
        block=ctypes.create_unicode_buffer('\0'.join(key+'='+value for key,value in sorted(environment.items()))+'\0\0')
        command=ctypes.create_unicode_buffer(subprocess.list2cmdline([str(java),*arguments]))
        flags=0x80000|0x400|0x08000000|0x4  # attributes, Unicode env, no console, suspended
        api.check(api.k.CreateProcessW(str(java),command,None,None,True,flags,block,str(cwd),ctypes.byref(startup),ctypes.byref(process)),'Cannot create AppContainer Java process')
        # No untrusted instruction may run before the Job Object is attached.
        api.check(api.k.AssignProcessToJobObject(job,process.process),'Cannot attach isolated process to its resource job')
        if api.k.ResumeThread(process.thread)==0xffffffff:raise SandboxUnavailable('Cannot resume isolated process')
        api.k.CloseHandle(process.thread);process.thread=None
        for handle in (child_stdin,child_stdout):api.k.CloseHandle(handle)
        child_stdin=child_stdout=None
        result=SandboxProcess(api,process,job,parent_stdin,parent_stdout,name,mode,log_path)
        process.process=None;job=None;parent_stdin=parent_stdout=None
        return result
    except Exception:
        if process.process:api.k.TerminateProcess(process.process,125)
        if job:api.k.TerminateJobObject(job,125)
        for handle in (process.thread,process.process,job,child_stdin,parent_stdin,parent_stdout,child_stdout):
            if handle:api.k.CloseHandle(handle)
        if mode=='test':api.u.DeleteAppContainerProfile(name)
        raise
    finally:
        if attrs:api.k.DeleteProcThreadAttributeList(attrs)
        if sid:api.a.FreeSid(sid)
        for pointer in allocated:api.k.LocalFree(pointer)


def _owns_listener(pid,port):
    try:
        import psutil
    except ImportError as error:
        raise SandboxUnavailable('Listener ownership verification requires psutil') from error
    try:
        return any(item.pid==pid and item.status==psutil.CONN_LISTEN and item.laddr.port==port
                   for item in psutil.net_connections(kind='tcp'))
    except (psutil.Error,OSError):return False


def startup_failure(text):
    """Summarize a fatal marker from this process's log, not arbitrary mod errors.

    Files under crash-reports may be uploaded or left by another run, so they
    are never evidence of a new failure. Stack detail is read only after a
    Minecraft server fatal marker in the live output.
    """
    match = _STARTUP_FATAL.search(text)
    if not match:
        return None
    block = text[match.end():match.end()+65536]
    mod = re.search(r'Caught exception from\s+([^\r\n]+)', block)
    cause = re.search(r'Caused by:\s*([^\r\n]+)', block)
    parts = []
    if mod:
        parts.append('Caught exception from ' + mod[1].strip())
    if cause:
        parts.append(cause[1].strip())
    details = '；'.join(parts)
    details = ''.join(char for char in details if ord(char) >= 32 and ord(char) != 127)[:650]
    return '服务端启动异常' + ('：' + details if details else '，请查看检查与测试日志')


def run_isolated(java,arguments,cwd,timeout=600,log_path=None,*,stop_when_ready=False,ready_pattern=DONE_PATTERN,memory_mb=4096,expected_port=None):
    if not 1<=timeout<=1200:raise ValueError('Invalid isolation timeout')
    if expected_port is not None and (type(expected_port) is not int or not 1<=expected_port<=65535):
        raise ValueError('Invalid expected listener port')
    started=time.monotonic();ready=False;timed_out=False;exit_code=None;resource_failure=None;startup_error=None
    last_disk_check=last_size_check=0
    try:
        with spawn_isolated(java,arguments,cwd,log_path=log_path,memory_mb=memory_mb) as process:
            while True:
                now=time.monotonic()
                if now-last_disk_check>=3:
                    last_disk_check=now
                    if shutil.disk_usage(cwd).free<30*1024**3:
                        resource_failure='Insufficient free disk space for isolated execution';break
                if now-last_size_check>=10:
                    last_size_check=now
                    total=0
                    for base,dirs,files in os.walk(cwd,followlinks=False):
                        # Do not follow reparse directories created by a mod.
                        dirs[:]=[name for name in dirs if not (getattr((Path(base)/name).lstat(),'st_file_attributes',0)&0x400)]
                        for name in files:
                            try:total+=(Path(base)/name).lstat().st_size
                            except OSError:pass
                            if total>32*1024**3:break
                        if total>32*1024**3:break
                    if total>32*1024**3:
                        resource_failure='The isolated sandbox exceeded its disk allowance';break
                tail=process.tail()
                if stop_when_ready:
                    startup_error=startup_failure(tail)
                    if startup_error:
                        # Pipe output can deliver the fatal line before its
                        # stack. Allow one short reader turn, then terminate
                        # this contained job even if a background thread hangs.
                        time.sleep(.1)
                        tail=process.tail()
                        startup_error=startup_failure(tail) or startup_error
                        break
                if re.search(ready_pattern,tail) and (expected_port is None or _owns_listener(process.pid,expected_port)):
                    ready=True
                    if stop_when_ready:
                        process.write_stdin('stop\n')
                        try:exit_code=process.wait(timeout=45)
                        except TimeoutError:timed_out=True
                        break
                exit_code=process.poll()
                if exit_code is not None:break
                if time.monotonic()-started>=timeout:
                    timed_out=True
                    try:
                        process.write_stdin('stop\n');exit_code=process.wait(timeout=10)
                    except (OSError,TimeoutError):pass
                    break
                time.sleep(.25)
            tail=process.tail()
        return {'passed':not timed_out and not resource_failure and not startup_error and exit_code==0 and (ready if stop_when_ready else True),
                'backend':'windows-appcontainer-v1','exit_code':exit_code,'timed_out':timed_out,
                'resource_failure':resource_failure,'startup_failure':startup_error,
                'ready_detected':ready,'elapsed_seconds':round(time.monotonic()-started,2),'log_tail':tail[-65536:]}
    except (SandboxUnavailable,OSError) as error:
        return {'passed':False,'backend':'windows-appcontainer-v1','status':'sandbox_unavailable',
                'message':str(error),'exit_code':None,'timed_out':False,'ready_detected':False,'log_tail':''}


def readiness():
    try:
        config=_read_config();_Api()
        for executable in config.get('runtimes',{}).values():_plain_path(Path(executable),IMPORT_ROOT/'runtimes')
        return {'available':True,'backend':'windows-appcontainer-v1','production_enabled':bool(config.get('production_firewall_verified')),
                'test_network':'denied','production_outbound':config.get('auth_network_policy','denied'),'active_process_limit':1}
    except (SandboxUnavailable,OSError) as error:
        return {'available':False,'backend':'windows-appcontainer-v1','message':str(error)}


PROBE_JAVA_SOURCE = r'''import java.nio.file.*;
import java.nio.charset.StandardCharsets;
import java.net.*;
public class ImportIsolationProbe {
  static void denyRead(String name, String path) throws Exception {
    try { Files.readAllBytes(Paths.get(path)); System.out.println(name+"=FAIL"); }
    catch (java.nio.file.AccessDeniedException expected) { System.out.println(name+"=PASS"); }
    catch (java.nio.file.NoSuchFileException missing) { System.out.println(name+"=MISSING_FIXTURE"); }
  }
  static void denyConnect(String name, String host, int port) {
    try { Socket s=new Socket(); s.connect(new InetSocketAddress(host,port),1500); s.close(); System.out.println(name+"=FAIL"); }
    catch (Exception expected) { System.out.println(name+"=PASS"); }
  }
  public static void main(String[] args) throws Exception {
    try { Paths.get(".").toRealPath(); System.out.println("REAL_PATH=PASS"); }
    catch (Exception error) { System.out.println("REAL_PATH=FAIL:"+error.getClass().getSimpleName()); }
    try { Path temporary=Files.createTempFile("native-probe-",".dll"); Files.write(temporary,new byte[]{1,2});
      System.out.println("JAVA_TEMP_WRITE=PASS");Files.delete(temporary); }
    catch (Exception error) { System.out.println("JAVA_TEMP_WRITE=FAIL:"+error.getClass().getSimpleName()); }
    try { Path library=Files.createTempFile("native-load-probe-",".dll");
      Files.copy(Paths.get(System.getProperty("java.home"),"bin","zip.dll"),library,StandardCopyOption.REPLACE_EXISTING);
      System.load(library.toAbsolutePath().toString());System.out.println("JAVA_NATIVE_LOAD=PASS"); }
    catch (Throwable error) { System.out.println("JAVA_NATIVE_LOAD=FAIL:"+error.getClass().getSimpleName()); }
    Files.write(Paths.get("probe-write.txt"), "sandbox-write".getBytes(StandardCharsets.UTF_8));
    System.out.println("SANDBOX_WRITE=PASS");
    denyRead("PRIVATE_FILE_READ",args[0]);
    denyRead("PANEL_CONFIG_READ","D:\\MinecraftStartPanel\\config.json");
    denyRead("EXISTING_SERVER_READ","D:\\MinecraftServer\\BMC6_(25565)\\server.properties");
    denyConnect("HOST_LOOPBACK_CONNECT", "127.0.0.1", Integer.parseInt(args[1]));
    denyConnect("HOST_LAN_CONNECT", args[2], Integer.parseInt(args[3]));
    try { ServerSocket listener=new ServerSocket(); listener.bind(new InetSocketAddress("127.0.0.1",0));
      System.out.println("LOOPBACK_BIND=PASS"); listener.close(); }
    catch (Exception error) { System.out.println("LOOPBACK_BIND=BLOCKED"); }
    try { Process child=new ProcessBuilder("cmd.exe","/c","exit","0").start();
      int code=child.waitFor(); System.out.println("CHILD_PROCESS="+(code==0?"ALLOWED":"BLOCKED")); }
    catch (Exception error) { System.out.println("CHILD_PROCESS=BLOCKED"); }
    if (args.length >= 5) {
      final ServerSocket loopback=new ServerSocket(); loopback.bind(new InetSocketAddress("127.0.0.1",0));
      final ServerSocket lan=new ServerSocket(); lan.bind(new InetSocketAddress(args[2],Integer.parseInt(args[4])));
      for (final ServerSocket listener : new ServerSocket[]{loopback,lan}) {
        new Thread(new Runnable() { public void run() {
          try { listener.setSoTimeout(30000); Socket client=listener.accept();
            client.getOutputStream().write("ISOLATED_REPLY".getBytes(StandardCharsets.US_ASCII));
            client.close(); listener.close(); }
          catch (Exception error) { System.out.println("INBOUND_LISTENER=FAIL"); }
        }}).start();
      }
      System.out.println("SERVER_LOOPBACK_PORT="+loopback.getLocalPort());
      System.out.println("SERVER_TAILSCALE_PORT="+lan.getLocalPort());
      String line=new java.io.BufferedReader(new java.io.InputStreamReader(System.in)).readLine();
      System.out.println("STDIN_STOP="+("stop".equals(line)?"PASS":"FAIL"));
    }
  }
}'''
