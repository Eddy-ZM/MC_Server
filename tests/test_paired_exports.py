import io,json,subprocess,tarfile,tempfile,unittest,zipfile,hashlib
from pathlib import Path
from unittest.mock import patch
from archive_extract import safe_unpack
from pack_analysis import analyze_pack,PackError
from pack_exports import build_client_export,build_server_export
from downloads import DownloadCatalog


class PairedExportTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);self.source=self.root/'source';self.source.mkdir()
        self.analysis={'name':'Example Pack','version':'1.2','minecraft':'1.20.1','loader_kind':'fabric','loader_version':'0.16.10',
            'java_major':17,'source_kind':'client','root_relative':'.','content_relative':'.','references':[],'downloads':[]}

    def file(self,name,data):
        path=self.source/name;path.parent.mkdir(parents=True,exist_ok=True)
        path.write_bytes(data if isinstance(data,bytes) else data.encode());return path

    def jar(self,name,environment='*'):
        target=io.BytesIO()
        with zipfile.ZipFile(target,'w') as z:z.writestr('fabric.mod.json',json.dumps({'id':Path(name).stem.replace('-','_'),'version':'1','environment':environment}))
        return self.file(name,target.getvalue())

    def client(self):
        return build_client_export(self.analysis,self.source,self.root/'client.zip',self.root/'cache',lambda x:None)

    def test_client_preserves_client_only_mod_and_filters_private_launcher_data(self):
        self.jar('mods/client-only.jar','client');self.file('config/game.toml','safe=true')
        for name in ('accounts.json','options.txt','logs/latest.log','saves/world/level.dat','config/account-token.json','config/script.bat','mods/debug.log','servers.dat'):
            self.file(name,'private-value')
        result=self.client()
        with zipfile.ZipFile(result['path']) as z:
            names=z.namelist();manifest=json.loads(z.read('manifest.json'))
            self.assertIn('overrides/mods/client-only.jar',names)
            self.assertEqual(manifest['minecraft']['modLoaders'][0]['id'],'fabric-0.16.10')
            self.assertTrue(all('private-value' not in z.read(n).decode('utf-8',errors='ignore') for n in names if not n.endswith('.jar')))
        self.assertFalse(result['validation']['client_launched'])

    def test_modrinth_client_override_wins_and_server_override_is_ignored(self):
        self.file('modrinth.index.json','{}');self.file('config/shared.cfg','shared')
        self.file('client-overrides/config/shared.cfg','client')
        self.file('server-overrides/config/server.cfg','server-secret')
        with zipfile.ZipFile(self.client()['path']) as z:
            self.assertEqual(z.read('overrides/config/shared.cfg'),b'client')
            self.assertNotIn('overrides/config/server.cfg',z.namelist())

    def test_modrinth_server_only_download_is_not_downloaded_for_client(self):
        self.analysis['downloads']=[{'path':'mods/server.jar','client':'unsupported','downloads':['https://invalid.example/no'],'hashes':{'sha1':'0'*40}}]
        with patch('pack_exports.fetch') as fetch:self.client()
        fetch.assert_not_called()

    def test_curseforge_reference_ids_are_preserved_for_launcher_resolution(self):
        self.analysis['references']=[{'project_id':1,'file_id':2,'required':True}]
        with zipfile.ZipFile(self.client()['path']) as z:
            self.assertEqual(json.loads(z.read('manifest.json'))['files'],[{'projectID':1,'fileID':2,'required':True}])

    def test_bundled_curseforge_file_is_not_listed_for_duplicate_launcher_download(self):
        jar=self.jar('mods/client.jar','client')
        digest=hashlib.sha1(jar.read_bytes()).hexdigest()
        self.analysis['references']=[{'project_id':1,'file_id':2},{'project_id':3,'file_id':4}]
        self.file('minecraftinstance.json',json.dumps({'installedAddons':[
            {'addonID':1,'installedFile':{'id':2,'fileName':'client.jar','hashes':[{'algo':1,'value':digest}]}},
            {'addonID':3,'installedFile':{'id':4,'fileName':'missing.jar','hashes':[{'algo':1,'value':'a'*40}]}}],
            'installPath':'private-launcher-path'}))
        with zipfile.ZipFile(self.client()['path']) as z:
            self.assertEqual(z.read('overrides/mods/client.jar'),jar.read_bytes())
            self.assertEqual(json.loads(z.read('manifest.json'))['files'],[{'projectID':3,'fileID':4,'required':True}])
            self.assertNotIn('overrides/minecraftinstance.json',z.namelist())

    def test_opaque_manifest_prefers_bundled_mods_without_claiming_complete_id_coverage(self):
        self.jar('mods/local.jar');self.analysis['references']=[{'project_id':1,'file_id':2}]
        with patch('pack_exports.fetch') as fetch:result=self.client()
        fetch.assert_not_called()
        with zipfile.ZipFile(result['path']) as z:
            self.assertEqual(json.loads(z.read('manifest.json'))['files'],[])
            self.assertIn('overrides/mods/local.jar',z.namelist())
        self.assertIn('无法逐项核对',''.join(result['warnings']))

    def test_curseforge_export_merges_root_and_overrides_with_override_precedence(self):
        self.file('manifest.json','{}');self.jar('mods/root.jar');self.jar('overrides/mods/extra.jar','client')
        self.file('config/shared.cfg','root');self.file('overrides/config/shared.cfg','override')
        self.analysis['content_relative']='overrides'
        with zipfile.ZipFile(self.client()['path']) as z:
            self.assertIn('overrides/mods/root.jar',z.namelist());self.assertIn('overrides/mods/extra.jar',z.namelist())
            self.assertEqual(z.read('overrides/config/shared.cfg'),b'override')

    def test_modrinth_client_reuses_local_file_after_hash_verification(self):
        jar=self.jar('mods/local.jar')
        self.analysis['downloads']=[{'path':'mods/local.jar','downloads':['https://cdn.modrinth.com/local.jar'],
                                     'hashes':{'sha1':hashlib.sha1(jar.read_bytes()).hexdigest()}}]
        with patch('pack_exports.fetch') as fetch:self.client()
        fetch.assert_not_called()

    def test_server_export_is_portable_has_no_rcon_secret_world_or_pause(self):
        self.jar('mods/common.jar');self.file('server.jar',b'official-placeholder')
        self.file('server.properties','rcon.password=host-private\nonline-mode=false')
        self.file('world/level.dat','player-data');self.file('__import_test_world/level.dat','test-world')
        self.file('logs/latest.log','host-private');self.file('run.bat','pause')
        result=build_server_export(self.analysis,self.source,{'arguments':['-jar','server.jar'],'java_major':17},self.root/'server.zip',lambda x:None)
        with zipfile.ZipFile(result['path']) as z:
            self.assertIn(b'online-mode=true',z.read('server.properties'))
            self.assertNotIn(b'pause',z.read('run.bat').lower())
            self.assertTrue(z.read('run.bat').rstrip().endswith(b'exit /b %ERRORLEVEL%'))
            self.assertTrue(all('world/' not in n and not n.startswith('logs/') for n in z.namelist()))
            self.assertNotIn(b'host-private',b'\n'.join(z.read(n) for n in z.namelist() if not n.endswith('.jar')))

    def test_download_catalog_publish_duplicate_and_rollback(self):
        result=self.client();catalog=DownloadCatalog(self.root/'downloads')
        public=catalog.publish('sample',result)
        self.assertEqual(public['download_url'],'/api/downloads/sample')
        with self.assertRaises(ValueError):catalog.publish('sample',result)
        self.assertEqual(len(catalog.public_list()),1)
        catalog.unpublish('sample');self.assertEqual(catalog.public_list(),[])

    def test_launcher_prism_and_version_isolated_instances(self):
        self.file('mmc-pack.json',json.dumps({'components':[{'uid':'net.minecraft','version':'1.20.1'},{'uid':'net.fabricmc.fabric-loader','version':'0.16.10'}]}))
        self.file('instance.cfg','[General]\nname=Prism Pack\n');self.file('.minecraft/mods/sample.jar',b'x')
        result=analyze_pack(self.source,'client.zip')
        self.assertEqual((result['minecraft'],result['loader_version'],result['content_relative']),('1.20.1','0.16.10','.minecraft'))
        self.assertEqual(result['source_format'],'prism')

    def test_hmcl_pcl_version_json_and_curseforge_instance(self):
        self.file('versions/Pack/Pack.json',json.dumps({'id':'Pack','inheritsFrom':'1.20.1','libraries':[{'name':'net.minecraftforge:forge:1.20.1-47.3.12'}]}))
        self.file('versions/Pack/mods/mod.jar',b'x')
        result=analyze_pack(self.source,'client.zip')
        self.assertEqual((result['loader_kind'],result['loader_version'],result['content_relative']),('forge','47.3.12','versions/Pack'))

    def test_zip_tar_and_real_7z_formats(self):
        for suffix in ('.zip','.tar','.tar.gz','.7z'):
            path=self.root/('fixture'+suffix);out=self.root/('out'+suffix.replace('.','-'))
            if suffix=='.zip':
                with zipfile.ZipFile(path,'w') as z:z.writestr('config/test.txt','ok')
            elif suffix=='.7z':
                if not Path(r'C:\Program Files\7-Zip\7z.exe').is_file():continue
                self.file('config/test.txt','ok')
                subprocess.run([r'C:\Program Files\7-Zip\7z.exe','a','-t7z',str(path),'config'],cwd=self.source,capture_output=True,check=True)
            else:
                with tarfile.open(path,'w:gz' if suffix.endswith('gz') else 'w') as t:
                    item=tarfile.TarInfo('config/test.txt');item.size=2;t.addfile(item,io.BytesIO(b'ok'))
            safe_unpack(path,out,path.name)
            self.assertEqual((out/'config/test.txt').read_text(),'ok')

    def test_tar_link_and_traversal_are_rejected_before_extraction(self):
        for link in (False,True):
            path=self.root/('evil'+str(link)+'.tar')
            with tarfile.open(path,'w') as t:
                item=tarfile.TarInfo('link' if link else '../outside')
                if link:item.type=tarfile.SYMTYPE;item.linkname='C:/private'
                t.addfile(item)
            with self.assertRaises(PackError):safe_unpack(path,self.root/('out'+str(link)),path.name)


if __name__=='__main__':unittest.main()
