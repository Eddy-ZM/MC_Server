"""Build a Java 8 client-only coremod and audit against installed official JARs."""
import argparse,hashlib,json,lzma,os,subprocess,zipfile
from pathlib import Path

root=Path(__file__).resolve().parent
mc='1.12.2' if root.name.endswith('1.12.2') else '1.7.10'
parser=argparse.ArgumentParser()
parser.add_argument('--minecraft-home',type=Path,default=Path.home()/'curseforge/minecraft/Install')
parser.add_argument('--forge-jar',type=Path,required=True)
parser.add_argument('--java-home',type=Path,default=Path(os.environ.get('JAVA_HOME',r'C:\Program Files\Java\jdk-21.0.10')))
args=parser.parse_args()
home=args.minecraft_home;build=root/'build';classes=build/'classes';stubs=build/'stub-classes';tests=build/'test-classes'
for path in (classes,stubs,tests):path.mkdir(parents=True,exist_ok=True)
metadata=json.loads((home/'versions'/mc/(mc+'.json')).read_text('utf-8'))
client=home/'versions'/mc/(mc+'.jar')
expected=(metadata.get('downloads') or {}).get('client',{}).get('sha1')
if not expected or hashlib.sha1(client.read_bytes()).hexdigest()!=expected:raise SystemExit('Installed official Minecraft client checksum mismatch')
with zipfile.ZipFile(args.forge_jar) as forge:
    mapping=lzma.decompress(forge.read('deobfuscation_data-'+mc+'.lzma'))
(build/'joined.srg').write_bytes(mapping)
libraries=[]
for item in metadata['libraries']:
    fields=item['name'].split(':');relative=(item.get('downloads') or {}).get('artifact',{}).get('path')
    if relative is None and len(fields)==3:relative=fields[0].replace('.','/')+'/'+fields[1]+'/'+fields[2]+'/'+fields[1]+'-'+fields[2]+'.jar'
    if relative:
        path=home/'libraries'/relative
        if path.is_file():libraries.append(path)
asm='org/ow2/asm/asm-all/5.0.3/asm-all-5.0.3.jar' if mc=='1.7.10' else 'org/ow2/asm/asm-debug-all/5.2/asm-debug-all-5.2.jar'
launch='net/minecraft/launchwrapper/1.11/launchwrapper-1.11.jar' if mc=='1.7.10' else 'net/minecraft/launchwrapper/1.12/launchwrapper-1.12.jar'
for relative in (asm,launch):
    path=home/'libraries'/relative
    if not path.is_file():raise SystemExit('Required official client library missing: '+relative)
    libraries.append(path)
libraries=[args.forge_jar,*libraries]
cp=os.pathsep.join(str(path) for path in libraries)
javac=args.java_home/'bin/javac.exe';java=args.java_home/'bin/java.exe'
def compile_to(destination,sources,classpath):
    subprocess.run([str(javac),'--release','8','-proc:none','-encoding','UTF-8','-classpath',classpath,'-d',str(destination),*[str(path) for path in sources]],check=True)
compile_to(stubs,(root/'compile-stubs').rglob('*.java'),cp)
compile_to(classes,(root/'src/main/java').rglob('*.java'),str(stubs)+os.pathsep+cp)
compile_to(tests,(root/'src/test/java').rglob('*.java'),str(classes)+os.pathsep+str(stubs)+os.pathsep+cp)
runtime=os.pathsep.join((str(tests),str(classes),str(stubs),str(client),cp))
subprocess.run([str(java),'-Xmx512M','-cp',runtime,'dev.ziwen.mcws.test.BuildAudit',str(client),str(build/'joined.srg'),str(stubs),mc,str(build/'NetworkManager-audit.class')],check=True)
subprocess.run([str(java),'-Xmx256M','-cp',runtime,'dev.ziwen.mcws.test.ProtocolStateTest'],check=True)
output=build/('mc-world-selector-client-forge-'+mc+'-1.1.0.jar')
with zipfile.ZipFile(output,'w',zipfile.ZIP_DEFLATED) as jar:
    for source in sorted(classes.rglob('*.class')):
        relative=source.relative_to(classes)
        if relative.parts[0]!='dev':raise SystemExit('A compile-only class entered production output')
        jar.write(source,relative.as_posix())
    for source in sorted((root/'src/main/resources').rglob('*')):
        if source.is_file():jar.write(source,source.relative_to(root/'src/main/resources').as_posix())
with zipfile.ZipFile(output) as jar:
    if any(name.startswith(('net/','cpw/','org/','io/','com/')) for name in jar.namelist()):raise SystemExit('Unexpected dependency or compile stub packaged')
    for name in jar.namelist():
        if name.endswith('.class') and int.from_bytes(jar.read(name)[6:8],'big')!=52:raise SystemExit('Wrong Java 8 class version')
    if json.loads(jar.read('META-INF/mc-server-selector.json'))!={'component':'mc-world-selector-client','protocol':1,'minecraft':mc,'loader':'forge','version':'1.1.0'}:raise SystemExit('Wrong managed-client marker')
record={'component':'mc-world-selector-client','protocol':1,'minecraft':mc,'loader':'forge','version':'1.1.0','name':output.name,'sha256':hashlib.sha256(output.read_bytes()).hexdigest(),'bytes':output.stat().st_size,'java_major':8,'official_client_sha1':expected}
(build/'artifact.json').write_text(json.dumps(record,ensure_ascii=False,indent=2)+'\n','utf-8')
print(json.dumps(record))
