"""Collect locally built, marker-verified version-specific client selectors."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import zipfile

PROFILES=('forge-1.7.10','forge-1.12.2','forge-1.20.1','neoforge-1.21.1','neoforge-26.1.2','fabric-1.19.2')


def build(destination):
    here=Path(__file__).resolve().parent
    destination=Path(destination).resolve();destination.mkdir(parents=True,exist_ok=True)
    records=[]
    for profile in PROFILES:
        root=here/profile
        path=root/'artifact-manifest.json'
        if not path.exists():path=root/'build/artifact.json'
        if path.exists():
            data=json.loads(path.read_text('utf-8'))
            artifact=root/data['artifact'] if 'artifact' in data else root/'build'/data['name']
        else:
            candidates=[item for item in (root/'build/libs').glob('*.jar') if not item.name.endswith(('-sources.jar','-dev.jar'))]
            assert len(candidates)==1,profile+' needs one locally built release JAR'
            artifact=candidates[0]
            with zipfile.ZipFile(artifact) as archive:data=json.loads(archive.read('META-INF/mc-server-selector.json'))
            data.update(sha256=hashlib.sha256(artifact.read_bytes()).hexdigest(),
                        java_major={'forge-1.7.10':8,'forge-1.12.2':8,'forge-1.20.1':17,'fabric-1.19.2':17,'neoforge-1.21.1':21,'neoforge-26.1.2':25}[profile])
        checksum=hashlib.sha256(artifact.read_bytes()).hexdigest()
        assert checksum==data['sha256'],profile+' checksum mismatch'
        with zipfile.ZipFile(artifact) as archive:
            marker=json.loads(archive.read('META-INF/mc-server-selector.json'))
            assert marker['component']=='mc-world-selector-client' and marker['protocol']==1
            assert profile==marker['loader']+'-'+marker['minecraft']
            for key in ('minecraft','loader','version'):assert marker[key]==data[key]
            assert not any(name.startswith(('net/minecraft/','net/minecraftforge/','io/netty/')) for name in archive.namelist()),'compile-only stubs must not be packaged'
        shutil.copyfile(artifact,destination/artifact.name)
        records.append({key:data[key] for key in ('minecraft','loader','version')}|
                       {'filename':artifact.name,'sha256':checksum,'java_major':data['java_major'],
                        'actual_client_login_verified':False})
    (destination/'catalog.json').write_text(json.dumps({'schema':1,'components':records},indent=2)+'\n','utf-8')
    print(json.dumps({'profiles':len(records),'destination':str(destination)}))


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('destination');args=parser.parse_args()
    build(args.destination)
