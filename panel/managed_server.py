"""Owner supervisor for registered imports. Java always runs in its AppContainer."""
from __future__ import annotations
import argparse
import json
import msvcrt
import os
from pathlib import Path
import re
import shutil
import time

from isolated_worker import spawn_isolated, prepare_server_profile, SandboxUnavailable, IMPORT_ROOT, SERVER_ROOT


def load_server(config_path, key):
    # The panel directory is owner-only; mods cannot edit this trusted plan.
    expected = Path(__file__).resolve().parent/'config.json'
    if Path(config_path).resolve() != expected:
        raise ValueError('Only the installed panel configuration is allowed')
    if not re.fullmatch(r'import-[a-f0-9]{20}', key):
        raise ValueError('Invalid imported server identity')
    config = json.loads(expected.read_text('utf-8-sig'))
    candidates = [s for s in config['servers'] if s['id']==key and s.get('managed') is True]
    if len(candidates)!=1:
        raise ValueError('The imported server is not registered')
    server = candidates[0]
    if config.get('gateway_default_enabled'):
        raise ValueError('Imported servers use authenticated world entries; start them from the panel')
    cwd = Path(server['cwd'])
    if cwd.resolve()!=cwd or cwd.parent!=SERVER_ROOT or cwd.is_symlink():
        raise ValueError('Invalid registered import directory')
    args = server.get('managed_arguments')
    if not isinstance(args,list) or not args or any(not isinstance(arg,str) or '\x00' in arg or '\r' in arg or '\n' in arg for arg in args):
        raise ValueError('Invalid managed Java plan')
    return server


def supervise(config_path, key):
    server = load_server(config_path,key)
    private = IMPORT_ROOT/'managed'/key
    private.mkdir(parents=True,exist_ok=True)
    # The lifetime lock also covers a double click on run.bat outside the panel.
    with (private/'instance.lock').open('a+b') as lock:
        lock.seek(0)
        if not lock.read(1):
            lock.write(b'0');lock.flush()
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        except OSError:
            return 3
        process = None
        try:
            # Listener occupation also blocks a manual duplicate on restart.
            import socket
            with socket.socket() as listener:
                listener.bind(('0.0.0.0',server['port']))
            prepare_server_profile(server['cwd'],server['java'])
            arguments = ['-Xms256M','-Xmx6G','-Djava.awt.headless=true','-Dfile.encoding=UTF-8',*server['managed_arguments'],'nogui']
            process = spawn_isolated(server['java'],arguments,server['cwd'],mode='server',log_path=private/'console.log',memory_mb=8192,cpu_percent=80)
            (private/'instance.json').write_text(json.dumps({'pid':process.pid,'supervisor':os.getpid(),'started_at':time.time()}),'utf-8')
            while process.poll() is None:
                if shutil.disk_usage(SERVER_ROOT).free < 10*1024**3:
                    process.write_stdin('stop\n')
                    try: process.wait(60)
                    except TimeoutError: pass
                    return 4
                time.sleep(3)
            return process.poll() or 0
        except (OSError,ValueError,SandboxUnavailable) as error:
            (private/'supervisor-error.log').write_text(type(error).__name__+': '+str(error),'utf-8')
            return 2
        finally:
            if process is not None:
                process.close()
            lock.seek(0)
            msvcrt.locking(lock.fileno(),msvcrt.LK_UNLCK,1)


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--config',required=True)
    parser.add_argument('--id',required=True)
    args=parser.parse_args()
    raise SystemExit(supervise(args.config,args.id))
