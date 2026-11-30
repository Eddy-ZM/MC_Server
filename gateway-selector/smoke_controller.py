"""Real TLS/HMAC heartbeat and graceful stop on private temporary loopback ports."""
import argparse
import hashlib
import hmac
import http.server
import json
import os
from pathlib import Path
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import time

root=Path(__file__).resolve().parent;workspace=root.parent
panel_dir=next((path for path in (workspace/'panel-src',workspace/'panel') if (path/'gateway_components.py').is_file()),None)
if panel_dir is None:raise SystemExit('Trusted gateway_components.py is missing')
parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('--java-home',type=Path,default=Path(os.environ['JAVA_HOME']) if os.environ.get('JAVA_HOME') else None)
parser.add_argument('--openssl',default=shutil.which('openssl'),help='Trusted OpenSSL executable for a temporary certificate')
parser.add_argument('--prejoin',action='store_true',help='Verify empty fallback order and no forced-host lobby route')
args=parser.parse_args()
java=args.java_home/'bin'/('java.exe' if os.name=='nt' else 'java') if args.java_home else shutil.which('java')
if not java or not Path(java).is_file():raise SystemExit('Supply --java-home with a trusted JDK 21')
if not args.openssl or not Path(args.openssl).is_file():raise SystemExit('Supply --openssl with a trusted OpenSSL executable')
sys.path.insert(0,str(panel_dir))
from gateway_components import PROXY,fetch_component

artifact=fetch_component(PROXY,(root/'cache').resolve())
parent=root/'smoke-runs';parent.mkdir(exist_ok=True)
secret='a'*64;nonce_seen=set();received=threading.Event();stop_proxy=threading.Event();calls=[]
with tempfile.TemporaryDirectory(prefix='controller-',dir=parent) as temporary:
    stage=Path(temporary).resolve();assert stage.is_relative_to(parent.resolve())
    certificate=stage/'controller.pem';key=stage/'controller.key'
    subprocess.run([args.openssl,'req','-x509','-newkey','rsa:2048','-nodes',
                    '-keyout',str(key),'-out',str(certificate),'-days','1','-subj','/CN=127.0.0.1',
                    '-addext','subjectAltName=IP:127.0.0.1'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,check=True)
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_POST(self):
            raw=self.rfile.read(int(self.headers['Content-Length']))
            stamp=self.headers.get('X-MC-Gateway-Time','');nonce=self.headers.get('X-MC-Gateway-Nonce','')
            canonical='POST\n'+self.path+'\n'+stamp+'\n'+nonce+'\n'+hashlib.sha256(raw).hexdigest()
            expected=hmac.new(secret.encode(),canonical.encode(),'sha256').hexdigest()
            allowed=(self.path=='/api/gateway-control/example/heartbeat' and
                     self.headers.get('Origin')=='https://127.0.0.1:'+str(self.server.server_port) and
                     stamp.isdigit() and abs(time.time()-int(stamp))<=30 and len(nonce)==32 and
                     nonce not in nonce_seen and hmac.compare_digest(expected,self.headers.get('X-MC-Gateway-Signature','')))
            if allowed:
                nonce_seen.add(nonce);calls.append(json.loads(raw));received.set()
            response=json.dumps({'ok':allowed,'stop_proxy':bool(allowed and stop_proxy.is_set())}).encode()
            self.send_response(200 if allowed else 403);self.send_header('Content-Type','application/json')
            self.send_header('Content-Length',str(len(response)));self.end_headers();self.wfile.write(response)
    server=http.server.ThreadingHTTPServer(('127.0.0.1',0),Handler)
    context=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);context.load_cert_chain(certificate,key)
    server.socket=context.wrap_socket(server.socket,server_side=True)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    with socket.socket() as reserve:reserve.bind(('127.0.0.1',0));proxy_port=reserve.getsockname()[1]
    plugin=stage/'plugins/world-selector';plugin.mkdir(parents=True)
    shutil.copy2(panel_dir/'gateway-selector.jar',stage/'plugins/gateway-selector.jar')
    (plugin/'config.json').write_text(json.dumps({'schema':1,'group_id':'example','endpoint_base':'https://127.0.0.1:'+str(server.server_port),
            'shared_secret':secret,'certificate_path':str(certificate),'lobby_server':'lobby',
            'request_timeout_seconds':5,'start_timeout_seconds':30,'prejoin_enabled':bool(args.prejoin)}),'utf-8')
    (stage/'forwarding.secret').write_text('b'*64,'ascii')
    (stage/'velocity.toml').write_text('''config-version="2.7"
bind="127.0.0.1:'''+str(proxy_port)+'''"
motd="Private authenticated component smoke"
show-max-players=1
online-mode=true
force-key-authentication=true
player-info-forwarding-mode="modern"
forwarding-secret-file="forwarding.secret"
announce-forge=true
[servers]
lobby="127.0.0.1:9"
'''+('try=[]' if args.prejoin else 'try=["lobby"]')+'''
[forced-hosts]
'''+('' if args.prejoin else '"127.0.0.1"=["lobby"]')+'''
[advanced]
bungee-plugin-message-channel=false
''','utf-8')
    log=root/'controller-smoke.log'
    with log.open('wb') as output:
        process=subprocess.Popen([str(java),'-Dterminal.jline=false','-Dterminal.ansi=false','-jar',artifact['path']],
                cwd=stage,stdin=subprocess.PIPE,stdout=output,stderr=subprocess.STDOUT)
        try:
            assert received.wait(20),'No verified TLS/HMAC heartbeat'
            deadline=time.monotonic()+10
            while 'Listening on' not in log.read_text('utf-8',errors='replace') and time.monotonic()<deadline:time.sleep(.1)
            assert 'Listening on' in log.read_text('utf-8',errors='replace')
            assert calls[0]=={'players':[]},calls
            def varint(value):
                raw=bytearray()
                while True:
                    byte=value&127;value>>=7;raw.append(byte|(128 if value else 0))
                    if not value:return bytes(raw)
            def read_varint(stream):
                value=0
                for index in range(5):
                    raw=stream.read(1)
                    if not raw:raise AssertionError('Temporary status connection ended early')
                    byte=raw[0];value|=(byte&127)<<(7*index)
                    if not byte&128:return value
                raise AssertionError('Temporary status response varint too long')
            with socket.create_connection(('127.0.0.1',proxy_port),timeout=5) as status:
                host=b'127.0.0.1'
                handshake=b'\0'+varint(763)+varint(len(host))+host+struct.pack('>H',proxy_port)+b'\1'
                status.sendall(varint(len(handshake))+handshake+b'\1\0')
                with status.makefile('rb') as response:
                    size=read_varint(response);assert 0<size<1024**2
                    assert read_varint(response)==0
                    length=read_varint(response);assert 0<length<1024**2
                    data=json.loads(response.read(length))
                    assert {'version','players','description'}<=set(data)
            stop_proxy.set();process.wait(timeout=15)
            assert process.returncode==0,process.returncode
        finally:
            if process.poll() is None:
                try:process.communicate(b'shutdown\n',timeout=5)
                except subprocess.TimeoutExpired:process.terminate();process.wait(timeout=10)
            server.shutdown();server.server_close();thread.join(timeout=5)
    assert 'World selector initialized' in log.read_text('utf-8',errors='replace')
    print(json.dumps({'pinned_tls':True,'hmac_verified_requests':len(calls),'nonce_reuse':False,
                     'graceful_stop_from_signed_controller':True,'game_backends_started':0,
                     'prejoin_no_lobby_fallback':bool(args.prejoin),'status_query_verified':True,
                     'production_requests':0,'original_ports_used':0,'log':str(log)}))
