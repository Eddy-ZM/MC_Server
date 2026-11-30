"""Build a modern adapter with a caller-provided trusted Java and Gradle."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import zipfile

parser=argparse.ArgumentParser()
parser.add_argument('profile',choices=('forge-1.20.1','fabric-1.19.2','neoforge-1.21.1','neoforge-26.1.2'))
parser.add_argument('--java-home',type=Path,required=True)
parser.add_argument('--gradle',type=Path,required=True)
parser.add_argument('--offline',action='store_true')
args=parser.parse_args()
root=Path(__file__).resolve().parent/args.profile
major={'forge-1.20.1':17,'fabric-1.19.2':17,'neoforge-1.21.1':21,'neoforge-26.1.2':25}[args.profile]
release=(args.java_home/'release').read_text('utf-8')
assert re.search(r'JAVA_VERSION="'+str(major)+r'[."]',release),'Use the profile Java major version'
environment=dict(os.environ,JAVA_HOME=str(args.java_home))
subprocess.run([str(args.gradle),'--no-daemon','--max-workers','1',*(['--offline'] if args.offline else []),'protocolTest','build'],cwd=root,env=environment,check=True)
candidates=[path for path in (root/'build/libs').glob('*.jar') if not path.name.endswith(('-sources.jar','-dev.jar'))]
assert len(candidates)==1,'Expected exactly one release JAR'
artifact=candidates[0]
with zipfile.ZipFile(artifact) as archive:
    marker=json.loads(archive.read('META-INF/mc-server-selector.json'))
    assert args.profile==marker['loader']+'-'+marker['minecraft'] and marker['protocol']==1
data=dict(marker,schema=1,artifact=artifact.relative_to(root).as_posix(),filename=artifact.name,
          sha256=hashlib.sha256(artifact.read_bytes()).hexdigest(),size=artifact.stat().st_size,
          java_major=major,actual_client_login_verified=False)
(root/'artifact-manifest.json').write_text(json.dumps(data,indent=2)+'\n','utf-8')
print(json.dumps(data))
