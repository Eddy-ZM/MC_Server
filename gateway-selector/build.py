"""Build trusted selector sources using the hash-pinned Velocity API JAR."""
import argparse
import hashlib
import hmac
import json
import os
from pathlib import Path
import subprocess
import sys
import zipfile

root=Path(__file__).resolve().parent
panel_dir=next((path for path in (root.parent/'panel-src',root.parent/'panel') if (path/'gateway_components.py').is_file()),None)
if panel_dir is None:raise SystemExit('Trusted gateway_components.py is missing')
sys.path.insert(0,str(panel_dir))
from gateway_components import PROXY, fetch_component

parser=argparse.ArgumentParser()
parser.add_argument('--java-home',type=Path,default=Path(r'C:\Program Files\Java\jdk-21.0.10'))
parser.add_argument('--output',type=Path,default=panel_dir/'gateway-selector.jar')
args=parser.parse_args()
java=args.java_home/'bin'/('java.exe' if os.name=='nt' else 'java')
javac=args.java_home/'bin'/('javac.exe' if os.name=='nt' else 'javac')
assert java.is_file() and javac.is_file(),'Trusted JDK 21 is required'
artifact=fetch_component(PROXY,(root/'cache').resolve())
classes=root/'build'/'classes';classes.mkdir(parents=True,exist_ok=True)
sources=sorted((root/'src/main/java').rglob('*.java'))
tests=sorted((root/'src/test/java').rglob('*.java'))
subprocess.run([str(javac),'-encoding','UTF-8','--release','21','-proc:none','-classpath',artifact['path'],'-d',str(classes),*[str(p) for p in sources+tests]],check=True)
body=b'{"uuid":"12345678-1234-4234-8234-123456789abc","name":"ExamplePlayer"}'
canonical='POST\n/api/gateway-control/example/catalog\n1800000000\n'+('b'*32)+'\n'+hashlib.sha256(body).hexdigest()
expected=hmac.new(('a'*64).encode(),canonical.encode(),'sha256').hexdigest()
subprocess.run([str(java),'-classpath',os.pathsep.join([str(classes),artifact['path']]),'dev.ziwenmu.worldselector.ProtocolSelfTest',expected],check=True)
subprocess.run([str(java),'-classpath',os.pathsep.join([str(classes),artifact['path']]),'dev.ziwenmu.worldselector.LoopbackRelaySelfTest'],check=True)
subprocess.run([str(java),'-classpath',os.pathsep.join([str(classes),artifact['path']]),'dev.ziwenmu.worldselector.PrejoinSelfTest'],check=True)
subprocess.run([str(java),'-classpath',os.pathsep.join([str(classes),artifact['path']]),'dev.ziwenmu.worldselector.PrejoinPacketSelfTest'],check=True)
subprocess.run([str(java),'-classpath',os.pathsep.join([str(classes),artifact['path']]),'dev.ziwenmu.worldselector.ControllerFailureSelfTest'],check=True)
features=['loopback_relay','prejoin_selection']
metadata={'id':'world-selector','name':'Minecraft World Selector','version':'1.1.1','authors':['Ziwen Mu'],
          'main':'dev.ziwenmu.worldselector.WorldSelector','description':'Authenticated same-pack world selection'}
args.output.parent.mkdir(parents=True,exist_ok=True)
with zipfile.ZipFile(args.output,'w',compression=zipfile.ZIP_DEFLATED) as archive:
    archive.writestr(zipfile.ZipInfo('velocity-plugin.json',(1980,1,1,0,0,0)),json.dumps(metadata).encode())
    for file in sorted(classes.rglob('*.class')):
        if 'SelfTest' in file.name:continue
        info=zipfile.ZipInfo(file.relative_to(classes).as_posix(),(1980,1,1,0,0,0));info.compress_type=zipfile.ZIP_DEFLATED
        archive.writestr(info,file.read_bytes())
digest=hashlib.sha256(args.output.read_bytes()).hexdigest()
args.output.with_suffix('.json').write_text(json.dumps({'schema':1,'protocol':1,'version':'1.1.1','sha256':digest,'java_major':21,
            'features':features,'prejoin_selection':True},indent=2),'utf-8')
print(json.dumps({'artifact':str(args.output),'sha256':digest,'java_major':21,'game_processes_started':0}))
