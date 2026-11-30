"""Start only an owned loopback proxy to verify binary plugin loading; no backend."""
import argparse
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time

root=Path(__file__).resolve().parent
workspace=root.parent
panel_dir=next((path for path in (workspace/'panel-src',workspace/'panel') if (path/'gateway_components.py').is_file()),None)
if panel_dir is None:raise SystemExit('Trusted gateway_components.py is missing')
parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('--java-home',type=Path,default=Path(os.environ['JAVA_HOME']) if os.environ.get('JAVA_HOME') else None)
args=parser.parse_args()
java=args.java_home/'bin'/('java.exe' if os.name=='nt' else 'java') if args.java_home else shutil.which('java')
if not java or not Path(java).is_file():raise SystemExit('Supply --java-home with a trusted JDK 21')
sys.path.insert(0,str(panel_dir))
from gateway_components import PROXY, AMBASSADOR, fetch_component

cache=(root/'cache').resolve()
artifacts=[fetch_component(item,cache) for item in (PROXY,AMBASSADOR)]
proxy_artifact,bridge=artifacts
stage_parent=root/'smoke-runs';stage_parent.mkdir(exist_ok=True)
with tempfile.TemporaryDirectory(prefix='proxy-',dir=stage_parent) as temporary:
    stage=Path(temporary).resolve()
    assert stage.is_relative_to(stage_parent.resolve())
    with socket.socket() as reserve:
        reserve.bind(('127.0.0.1',0));port=reserve.getsockname()[1]
    plugins=stage/'plugins';plugins.mkdir()
    shutil.copy2(bridge['path'],plugins/bridge['filename'])
    shutil.copy2(panel_dir/'gateway-selector.jar',plugins/'gateway-selector.jar')
    (stage/'forwarding.secret').write_text('a'*64,'ascii')
    (stage/'velocity.toml').write_text('''config-version="2.7"
bind="127.0.0.1:'''+str(port)+'''"
motd="Private component smoke test"
show-max-players=1
online-mode=true
force-key-authentication=true
player-info-forwarding-mode="modern"
forwarding-secret-file="forwarding.secret"
announce-forge=true
[servers]
lobby="127.0.0.1:9"
try=["lobby"]
[forced-hosts]
"127.0.0.1"=["lobby"]
[advanced]
bungee-plugin-message-channel=false
''','utf-8')
    log_path=root/'proxy-smoke.log'
    with log_path.open('wb') as output:
        process=subprocess.Popen([str(java),'-Dterminal.jline=false','-Dterminal.ansi=false','-jar',proxy_artifact['path']],
                                 cwd=stage,stdin=subprocess.PIPE,stdout=output,stderr=subprocess.STDOUT)
        try:
            deadline=time.monotonic()+20
            while process.poll() is None and time.monotonic()<deadline:
                text=log_path.read_text('utf-8',errors='replace')
                if 'Listening on' in text or 'Done (' in text:break
                time.sleep(.2)
            text=log_path.read_text('utf-8',errors='replace')
            assert 'world-selector' in text,text
            assert 'ambassador' in text.lower(),text
            process.communicate(b'shutdown\n',timeout=15)
        finally:
            if process.poll() is None:
                process.terminate();process.wait(timeout=10)
    text=log_path.read_text('utf-8',errors='replace')
    print(json.dumps({'proxy_started':True,'loopback_only':True,'public_port_used':False,
                      'minecraft_backends_started':0,'selector_loaded':'Loaded plugin world-selector' in text,
                      'ambassador_loaded':'Loaded plugin ambassador' in text,'log':str(log_path)}))
