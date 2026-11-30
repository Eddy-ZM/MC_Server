"""Build/reobfuscate the Forge 1.20.1 adapter with its headless protocol checks."""
import argparse,hashlib,json,os,shutil,subprocess,zipfile
from pathlib import Path

root=Path(__file__).resolve().parent
parser=argparse.ArgumentParser()
parser.add_argument('--java-home',type=Path,default=Path(os.environ.get('JAVA_HOME',str(Path.home()/'.jabba/jdk/temurin@17.0.19'))))
parser.add_argument('--gradle',type=Path)
parser.add_argument('--offline',action='store_true')
args=parser.parse_args()
gradle=args.gradle or next(iter((Path.home()/'.gradle/wrapper/dists/gradle-8.8-bin').glob('*/gradle-8.8/bin/gradle.bat')),None)
if gradle is None:raise SystemExit('Install trusted Gradle 8.8 or pass --gradle')
environment=dict(os.environ,JAVA_HOME=str(args.java_home))
subprocess.run([str(gradle),'--no-daemon','--max-workers','1',*(['--offline'] if args.offline else []),'build'],cwd=root,env=environment,check=True)
name='mc-world-selector-client-forge-1.20.1-1.1.0.jar'
artifact=root/'build'/name
shutil.copy2(root/'build/libs'/name,artifact)
with zipfile.ZipFile(artifact) as jar:
    marker=json.loads(jar.read('META-INF/mc-server-selector.json'))
    if marker!={'component':'mc-world-selector-client','protocol':1,'minecraft':'1.20.1','loader':'forge','version':'1.1.0'}:raise SystemExit('Wrong managed-client marker')
    for name in jar.namelist():
        if name.endswith('.class'):
            if not name.startswith('dev/ziwen/mcws/'):raise SystemExit('Unexpected bundled library')
            if int.from_bytes(jar.read(name)[6:8],'big')!=61:raise SystemExit('Wrong Java class version')
record=dict(marker,name=artifact.name,sha256=hashlib.sha256(artifact.read_bytes()).hexdigest(),bytes=artifact.stat().st_size,java_major=17)
(root/'build/artifact.json').write_text(json.dumps(record,ensure_ascii=False,indent=2)+'\n','utf-8')
print(json.dumps(record))
