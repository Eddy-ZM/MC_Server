"""Register owner-added local server directories on panel startup."""
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import re

from server_inventory import discover_servers
from access_policy import ACCESS_PROPERTIES

LOG=logging.getLogger('mc-start')


def plain_properties(cwd):
    cwd=Path(cwd)
    path=cwd/'server.properties'
    if path.resolve(strict=True)!=path or path.is_symlink() or getattr(path.lstat(),'st_file_attributes',0)&0x400:
        raise ValueError('Redirected server configuration')
    if path.stat().st_size>1024**2:
        raise ValueError('Oversized server configuration')
    return path


def set_properties(raw, values):
    if b'\x00' in raw:
        raise ValueError('Unsupported server properties encoding')
    newline=b'\r\n' if b'\r\n' in raw else b'\n'
    output=[];seen=set()
    patterns={key:re.compile(rb'^[ \t\f]*'+re.escape(key.encode())+rb'(?:[ \t\f]*[=:][ \t\f]*|[ \t\f]+|$)') for key in values}
    for line in raw.splitlines(keepends=True):
        body=line.rstrip(b'\r\n')
        key=next((key for key,pattern in patterns.items() if pattern.match(body)),None)
        if key is None:
            output.append(line)
        elif key not in seen:
            output.append(key.encode()+b'='+values[key]+(line[len(body):] or newline));seen.add(key)
    if output and not output[-1].endswith((b'\n',b'\r')):
        output.append(newline)
    output.extend(key.encode()+b'='+value+newline for key,value in values.items() if key not in seen)
    return b''.join(output)


def fleet_rcon_password(manager):
    for server in manager.servers.values():
        try:
            path=plain_properties(server['cwd'])
            values=re.findall(rb'(?m)^[ \t]*rcon\.password[ \t]*=[ \t]*([^\r\n]+)',path.read_bytes())
            if len(values)==1 and values[0].strip():
                return values[0].strip()
        except (OSError,ValueError):
            continue
    raise ValueError('No existing fleet RCON credential is configured')


def atomic_bytes(path, data):
    temporary=path.with_name(path.name+'.discovery.tmp')
    created=False
    try:
        with temporary.open('xb') as target:
            created=True;target.write(data)
        temporary.replace(path)
    finally:
        if created and temporary.exists():temporary.unlink()


def synchronize_inventory(manager, config_path, report_path):
    report_path=Path(report_path)
    config_path=Path(config_path)
    found=discover_servers(manager.config)
    report={'checked_at':datetime.now(timezone.utc).isoformat(),'added':[],'skipped':list(found['skipped'])}
    stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    backup=config_path.parent/'backups'/('directory-scan-'+stamp)
    credential=None
    for entry in found['servers']:
        original=None;changed=False;path=None
        relative=str(Path(entry['cwd']).relative_to(Path(manager.config['server_root'])))
        try:
            manager.validate_server(entry)
            games={s['port'] for s in manager.servers.values()}
            if entry['port'] in {p+20 for p in games} or entry['port']+20 in games:
                raise ValueError('Game/RCON port collision')
            credential=credential or fleet_rcon_password(manager)
            path=plain_properties(entry['cwd']);original=path.read_bytes()
            if not (backup/'config.json').exists():
                backup.mkdir(parents=True,exist_ok=True)
                (backup/'config.json').write_bytes(config_path.read_bytes())
            replacement=set_properties(original,{'online-mode':b'true','enable-rcon':b'true',
                'rcon.port':str(entry['port']+20).encode(),'rcon.password':credential,
                **{key:value.encode('ascii') for key,value in ACCESS_PROPERTIES.items()}})
            if replacement!=original:
                destination=backup/Path(relative)/'server.properties'
                destination.parent.mkdir(parents=True,exist_ok=True)
                destination.write_bytes(original)
                if path.read_bytes()!=original:raise ValueError('Configuration changed during discovery')
                atomic_bytes(path,replacement);changed=True
            manager.add_server(entry,config_path,allow_shared_port=True)
            report['added'].append({'id':entry['id'],'name':entry['name'],'directory':relative,'port':entry['port'],
                                    'rcon_port':entry['port']+20,'online_mode':True,'white_list':True})
            LOG.info('Registered manually added server id=%s port=%s',entry['id'],entry['port'])
        except Exception as error:
            if changed and path is not None and original is not None:
                atomic_bytes(path,original)
            reason={'ValueError':'目录、配置或端口不符合注册条件','OSError':'文件暂时无法读取或写入'}.get(type(error).__name__,'检测或注册失败')
            report['skipped'].append({'directory':relative,'reason':reason})
            LOG.warning('Directory server registration skipped type=%s directory=%s',type(error).__name__,relative)
    atomic_bytes(report_path,json.dumps(report,ensure_ascii=False,indent=2).encode('utf-8'))
    LOG.info('Startup directory scan complete added=%s skipped=%s',len(report['added']),len(report['skipped']))
    return report
