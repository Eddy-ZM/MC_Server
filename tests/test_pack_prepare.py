"""No-network/no-Java tests for preparation of untrusted uploaded modpacks."""
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
import os
import subprocess
import zipfile
from unittest.mock import Mock, patch
import urllib.request

from pack_analysis import PackError, analyze_pack
import pack_prepare as prepare


class Response(io.BytesIO):
    def __init__(self, data, url='https://cdn.modrinth.com/example.jar'):
        super().__init__(data)
        self.url=url

    def geturl(self):return self.url


class PrepareTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='mc-prepare-test-')
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.cache=self.root/'cache'
        self.cache.mkdir()
        self.notify=Mock()
        # Resource policy is tested explicitly below. Other download fixtures
        # must not depend on the host/CI runner's free disk space.
        self.enterContext(patch.object(prepare.shutil,'disk_usage',return_value=Mock(free=100*1024**3)))

    def file(self,name,value):
        path=self.root/name
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_bytes(value.encode() if isinstance(value,str) else value)
        return path

    def fetch_mock(self,data,url='https://cdn.modrinth.com/example.jar'):
        opener=Mock()
        opener.open.return_value=Response(data,url)
        return patch.object(prepare.urllib.request,'build_opener',return_value=opener),opener

    def analysis(self,**updates):
        result={'can_prepare':True,'minecraft':'1.20.1','loader_kind':'forge','loader_version':'47.3.12',
                'java_major':17,'root_relative':'.','content_relative':'.','source_kind':'server',
                'downloads':[],'references':[]}
        result.update(updates)
        return result

    def runtime(self):
        runtime=self.root/'runtime'
        runtime.mkdir()
        (runtime/'trusted-runtime.json').write_text('{}')
        (runtime/'installer.log').write_text('private install details')
        (runtime/'server.jar').write_bytes(b'official runtime fixture')
        return runtime,{'args':['-jar','server.jar']}

    def test_checked_url_only_allows_https_official_exact_hosts(self):
        self.assertEqual(prepare.checked_url('https://cdn.modrinth.com/data/a.jar'),'https://cdn.modrinth.com/data/a.jar')
        for url in ('http://cdn.modrinth.com/a','https://cdn.modrinth.com.evil.invalid/a',
                    'https://127.0.0.1/a','https://localhost/a','https://user:pass@cdn.modrinth.com/a',
                    'https://cdn.modrinth.com:444/a','https://cdn.modrinth.com:wrong/a',
                    'file:///D:/secret','https://cdn.modrinth.com/\r\nheader','https://cdn.modrinth.com\\@evil.invalid/a'):
            with self.subTest(url=url):
                with self.assertRaises(PackError):prepare.checked_url(url)

    def test_low_disk_space_stops_before_network_or_partial_download(self):
        path=self.cache/'dependency.jar'
        with patch.object(prepare.shutil,'disk_usage',return_value=Mock(free=1024)),patch.object(prepare.urllib.request,'build_opener') as network:
            with self.assertRaises(PackError):prepare.fetch('https://cdn.modrinth.com/example.jar',path)
        network.assert_not_called()
        self.assertFalse(path.exists())
        self.assertFalse(path.with_name(path.name+'.download').exists())

    def test_redirect_rejects_nonofficial_target(self):
        handler=prepare.OfficialRedirects()
        request=urllib.request.Request('https://cdn.modrinth.com/a')
        with self.assertRaises(PackError):handler.redirect_request(request,None,302,'Found',{},'http://127.0.0.1/secret')
        result=handler.redirect_request(request,None,302,'Found',{},'https://mediafilez.forgecdn.net/a.jar')
        self.assertEqual(result.full_url,'https://mediafilez.forgecdn.net/a.jar')

    def test_fetch_checks_hash_and_reuses_verified_cache_without_network(self):
        raw=b'verified dependency'
        hashes={'sha256':hashlib.sha256(raw).hexdigest()}
        path=self.cache/'artifact.jar'
        context,opener=self.fetch_mock(raw)
        with context:
            self.assertEqual(prepare.fetch('https://cdn.modrinth.com/example.jar',path,hashes),path)
            self.assertEqual(path.read_bytes(),raw)
        with patch.object(prepare.urllib.request,'build_opener') as network:
            self.assertEqual(prepare.fetch('https://cdn.modrinth.com/example.jar',path,hashes),path)
            network.assert_not_called()

    def test_fetch_rejects_hash_mismatch_and_removes_temporary(self):
        path=self.cache/'artifact.jar'
        context,_=self.fetch_mock(b'wrong')
        with context,self.assertRaises(PackError):prepare.fetch('https://cdn.modrinth.com/a.jar',path,{'sha1':'a'*40})
        self.assertFalse(path.exists())
        self.assertFalse(path.with_name('artifact.jar.download').exists())

    def test_fetch_rejects_unsupported_and_invalid_hashes_before_network(self):
        for hashes in ({'md5':'a'*32},{'sha256':'short'},{'sha1':'g'*40},['not-a-dictionary']):
            with self.subTest(hashes=hashes),patch.object(prepare.urllib.request,'build_opener') as network:
                with self.assertRaises(PackError):prepare.fetch('https://cdn.modrinth.com/a.jar',self.cache/'artifact.jar',hashes)
                network.assert_not_called()

    def test_fetch_limits_streaming_size(self):
        context,_=self.fetch_mock(b'123456')
        path=self.cache/'artifact.jar'
        with context,self.assertRaises(PackError):prepare.fetch('https://cdn.modrinth.com/a.jar',path,max_size=5)
        self.assertFalse(path.exists())
        self.assertFalse((self.cache/'artifact.jar.download').exists())

    def test_fetch_rejects_redirected_final_url_even_if_handler_is_bypassed(self):
        context,_=self.fetch_mock(b'payload','https://untrusted.invalid/file')
        with context,self.assertRaises(PackError):prepare.fetch('https://cdn.modrinth.com/a.jar',self.cache/'artifact.jar')

    def test_relative_paths_follow_windows_extraction_rules(self):
        self.assertEqual(prepare.safe_relative('mods/a.jar'),Path('mods/a.jar'))
        self.assertEqual(prepare.safe_relative('.',allow_root=True),Path('.'))
        for name in ('../outside','/absolute','C:/outside','mods\\evil.jar','mods/NUL.jar','mods/file:stream','mods/name.','mods/name '):
            with self.subTest(name=name),self.assertRaises(PackError):prepare.safe_relative(name)
        with self.assertRaises(PackError):prepare.safe_relative('.')

    def test_copy_content_excludes_private_files_scripts_and_uploaded_launchers(self):
        source=self.root/'source'
        self.file('source/mods/game.jar',b'jar')
        self.file('source/config/game.cfg','setting=true')
        self.file('source/config/session.json','secret')
        self.file('source/config/accounts.json','private')
        self.file('source/config/install.ps1','malicious')
        self.file('source/config/native.dll','native')
        self.file('source/config/cache/cache.json','cached')
        self.file('source/saves/world/level.dat','private world')
        self.file('source/server.properties','rcon.password=secret')
        self.file('source/run.bat','uploaded launch command')
        destination=self.root/'destination'
        destination.mkdir()
        prepare.copy_content(source,destination)
        self.assertEqual((destination/'mods/game.jar').read_bytes(),b'jar')
        self.assertEqual((destination/'config/game.cfg').read_text(),'setting=true')
        names={path.relative_to(destination).as_posix() for path in destination.rglob('*') if path.is_file()}
        self.assertEqual(names,{'mods/game.jar','config/game.cfg'})

    def make_directory_link(self,link,target):
        if os.name=='nt':
            result=subprocess.run(['cmd.exe','/d','/c','mklink','/J',str(link),str(target)],capture_output=True)
            if result.returncode:self.skipTest('Junction creation unavailable')
        else:link.symlink_to(target,target_is_directory=True)

    def test_source_junction_is_rejected_without_copying_outside_data(self):
        source=self.root/'source'
        source.mkdir()
        self.file('outside/private.txt','secret')
        self.make_directory_link(source/'config',self.root/'outside')
        destination=self.root/'destination'
        destination.mkdir()
        with self.assertRaises(PackError):prepare.copy_content(source,destination)
        self.assertFalse((destination/'config/private.txt').exists())

    def test_destination_junction_is_rejected_without_writing_outside_data(self):
        self.file('source/config/game.cfg','changed')
        self.file('outside/game.cfg','original')
        destination=self.root/'destination'
        destination.mkdir()
        self.make_directory_link(destination/'config',self.root/'outside')
        with self.assertRaises(PackError):prepare.copy_content(self.root/'source',destination)
        self.assertEqual((self.root/'outside/game.cfg').read_text(),'original')

    def test_modrinth_server_unsupported_entries_are_skipped_for_flat_analysis_schema(self):
        analysis=self.analysis(downloads=[{'path':'mods/client.jar','server':'unsupported','downloads':['https://cdn.modrinth.com/a.jar'],'hashes':{'sha1':'a'*40}}])
        with patch.object(prepare,'fetch') as fetch:
            prepare.materialize_manifest(analysis,self.root,self.root/'destination',self.cache,self.notify)
            fetch.assert_not_called()

    def test_modrinth_downloads_require_safe_content_paths_and_hashes(self):
        artifact=self.file('cache/dependency.jar',b'actual')
        analysis=self.analysis(downloads=[{'path':'mods/game.jar','server':'required','downloads':['https://cdn.modrinth.com/a.jar'],'hashes':{'sha1':'a'*40}}])
        destination=self.root/'destination'
        destination.mkdir()
        with patch.object(prepare,'fetch',return_value=artifact) as fetch:
            prepare.materialize_manifest(analysis,self.root,destination,self.cache,self.notify)
            self.assertEqual((destination/'mods/game.jar').read_bytes(),b'actual')
            self.assertEqual(fetch.call_args.args[2],{'sha1':'a'*40})
        analysis['downloads'][0]['path']='config/run.ps1'
        with patch.object(prepare,'fetch') as fetch:
            prepare.materialize_manifest(analysis,self.root,destination,self.cache,self.notify)
            fetch.assert_not_called()
        analysis['downloads'][0]['path']='mods/game.jar'
        analysis['downloads'][0]['hashes']={}
        with self.assertRaises(PackError):prepare.materialize_manifest(analysis,self.root,destination,self.cache,self.notify)

    def test_curseforge_references_match_analysis_snake_case_fields(self):
        meta={'data':{'fileName':'game.jar','hashes':[{'algo':1,'value':'a'*40}],
                      'downloadUrl':'https://mediafilez.forgecdn.net/files/game.jar'}}
        opener=Mock()
        opener.open.return_value=Response(json.dumps(meta).encode(),'https://api.curseforge.com/v1/mods/12/files/34')
        artifact=self.file('cache/game.jar',b'game fixture')
        destination=self.root/'destination'
        destination.mkdir()
        analysis=self.analysis(references=[{'project_id':12,'file_id':34,'required':True}])
        with patch.dict(prepare.os.environ,{'CURSEFORGE_API_KEY':'fixture-key'}),patch.object(prepare.urllib.request,'build_opener',return_value=opener),patch.object(prepare,'fetch',return_value=artifact):
            prepare.materialize_manifest(analysis,self.root,destination,self.cache,self.notify)
        self.assertEqual((destination/'mods/game.jar').read_bytes(),b'game fixture')
        request=opener.open.call_args.args[0]
        self.assertEqual(request.full_url,'https://api.curseforge.com/v1/mods/12/files/34')

    def test_curseforge_manifest_without_key_fails_with_actionable_message(self):
        with patch.dict(prepare.os.environ,{},clear=True),self.assertRaises(PackError) as error:
            prepare.materialize_manifest(self.analysis(references=[{'project_id':1,'file_id':2}]),self.root,self.root/'destination',self.cache,self.notify)
        self.assertIn('完整客户端',str(error.exception))

    def test_curseforge_bundled_mods_skip_api_even_when_a_key_is_configured(self):
        stream=io.BytesIO()
        with zipfile.ZipFile(stream,'w') as archive:archive.writestr('fabric.mod.json','{"id":"local","version":"1"}')
        artifact=self.file('destination/mods/local.jar',stream.getvalue())
        self.file('minecraftinstance.json',json.dumps({'installedAddons':[{'addonID':12,'fileNameOnDisk':'local.jar',
            'installedFile':{'id':34,'fileName':'local.jar','hashes':[{'algo':1,'value':hashlib.sha1(artifact.read_bytes()).hexdigest()}]}}]}))
        analysis=self.analysis(references=[{'project_id':12,'file_id':34}])
        for key in ('','fixture-key'):
            with self.subTest(key_present=bool(key)),patch.dict(prepare.os.environ,{'CURSEFORGE_API_KEY':key}),\
                    patch.object(prepare,'fetch') as fetch,patch.object(prepare.urllib.request,'build_opener') as opener:
                prepare.materialize_manifest(analysis,self.root,self.root/'destination',self.cache,self.notify)
                fetch.assert_not_called();opener.assert_not_called()

    def test_curseforge_partial_payload_downloads_only_the_missing_reference(self):
        stream=io.BytesIO()
        with zipfile.ZipFile(stream,'w') as archive:archive.writestr('fabric.mod.json','{"id":"local","version":"1"}')
        first=self.file('destination/mods/first.jar',stream.getvalue())
        other=io.BytesIO()
        with zipfile.ZipFile(other,'w') as archive:archive.writestr('fabric.mod.json','{"id":"second","version":"2"}')
        second=self.file('cache/second.jar',other.getvalue())
        digest=hashlib.sha1(first.read_bytes()).hexdigest()
        second_digest=hashlib.sha1(second.read_bytes()).hexdigest()
        self.file('minecraftinstance.json',json.dumps({'installedAddons':[
            {'addonID':12,'installedFile':{'id':34,'fileName':'first.jar','hashes':[{'algo':1,'value':digest}]}},
            {'addonID':56,'installedFile':{'id':78,'fileName':'second.jar','hashes':[{'algo':1,'value':second_digest}]}}]}))
        meta={'data':{'fileName':'second.jar','hashes':[{'algo':1,'value':second_digest}],
                      'downloadUrl':'https://mediafilez.forgecdn.net/files/second.jar'}}
        opener=Mock();opener.open.return_value=Response(json.dumps(meta).encode(),'https://api.curseforge.com/v1/mods/56/files/78')
        analysis=self.analysis(references=[{'project_id':12,'file_id':34},{'project_id':56,'file_id':78}])
        with patch.dict(prepare.os.environ,{'CURSEFORGE_API_KEY':'fixture'}),\
                patch.object(prepare.urllib.request,'build_opener',return_value=opener),patch.object(prepare,'fetch',return_value=second) as fetch:
            prepare.materialize_manifest(analysis,self.root,self.root/'destination',self.cache,self.notify)
            self.assertEqual(opener.open.call_count,1);self.assertEqual(fetch.call_count,1)
            self.assertTrue(opener.open.call_args.args[0].full_url.endswith('/mods/56/files/78'))
        self.assertEqual((self.root/'destination/mods/second.jar').read_bytes(),second.read_bytes())
        self.assertEqual(hashlib.sha1(first.read_bytes()).hexdigest(),digest)
        (self.root/'destination/mods/second.jar').unlink()
        with patch.dict(prepare.os.environ,{},clear=True),self.assertRaisesRegex(PackError,'仍有 1 项'):
            prepare.materialize_manifest(analysis,self.root,self.root/'destination',self.cache,self.notify)

    def test_prepare_curseforge_root_mods_and_overrides_are_combined_before_resolution(self):
        stream=io.BytesIO()
        with zipfile.ZipFile(stream,'w') as archive:archive.writestr('fabric.mod.json','{"id":"local","version":"1"}')
        self.file('extracted/wrapper/manifest.json','{}')
        self.file('extracted/wrapper/mods/local.jar',stream.getvalue())
        self.file('extracted/wrapper/config/shared.cfg','root')
        self.file('extracted/wrapper/overrides/config/shared.cfg','override')
        runtime,plan=self.runtime()
        analysis=self.analysis(root_relative='wrapper',content_relative='wrapper/overrides',references=[{'project_id':12,'file_id':34}])
        with patch.object(prepare,'select_java',return_value=Path('fixture-java.exe')),\
                patch.object(prepare,'install_official_runtime',return_value=(runtime,plan)),\
                patch.object(prepare,'inspect_mods',return_value={'server_excluded':[],'warnings':[]}),\
                patch.object(prepare,'fetch') as fetch:
            prepare.prepare_pack(analysis,self.root/'extracted',self.root/'prepared',self.cache,self.notify)
            fetch.assert_not_called()
        self.assertEqual((self.root/'prepared/mods/local.jar').read_bytes(),stream.getvalue())
        self.assertEqual((self.root/'prepared/config/shared.cfg').read_text(),'override')

    def test_api_metadata_also_reuses_an_existing_jar_instead_of_fetching_it_again(self):
        stream=io.BytesIO()
        with zipfile.ZipFile(stream,'w') as archive:archive.writestr('fabric.mod.json','{"id":"local","version":"1"}')
        local=self.file('destination/mods/local.jar',stream.getvalue())
        self.file('minecraftinstance.json',json.dumps({'installedAddons':[{'addonID':99,
            'installedFile':{'id':88,'fileName':'other.jar'}}]}))
        meta={'data':{'fileName':'local.jar','hashes':[{'algo':1,'value':hashlib.sha1(local.read_bytes()).hexdigest()}],
                      'downloadUrl':'https://mediafilez.forgecdn.net/files/local.jar'}}
        opener=Mock();opener.open.return_value=Response(json.dumps(meta).encode(),'https://api.curseforge.com/v1/mods/12/files/34')
        with patch.dict(prepare.os.environ,{'CURSEFORGE_API_KEY':'fixture'}),\
                patch.object(prepare.urllib.request,'build_opener',return_value=opener),patch.object(prepare,'fetch') as fetch:
            prepare.materialize_manifest(self.analysis(references=[{'project_id':12,'file_id':34}]),self.root,self.root/'destination',self.cache,self.notify)
            self.assertEqual(opener.open.call_count,1);fetch.assert_not_called()

    def test_existing_modrinth_file_with_matching_hash_is_reused(self):
        artifact=self.file('destination/mods/local.jar',b'local verified data')
        digest=hashlib.sha1(artifact.read_bytes()).hexdigest()
        analysis=self.analysis(downloads=[{'path':'mods/local.jar','downloads':['https://cdn.modrinth.com/a.jar'],'hashes':{'sha1':digest}}])
        with patch.object(prepare,'fetch') as fetch:
            prepare.materialize_manifest(analysis,self.root,self.root/'destination',self.cache,self.notify)
            fetch.assert_not_called()

    def test_prepare_root_content_and_trusted_runtime_ignore_uploaded_start_files(self):
        extracted=self.root/'extracted'
        self.file('extracted/mods/game.jar',b'mod')
        self.file('extracted/run.bat','uploaded command')
        runtime,plan=self.runtime()
        destination=self.root/'prepared'
        with patch.object(prepare,'select_java',return_value=Path('fixture-java.exe')),patch.object(prepare,'install_official_runtime',return_value=(runtime,plan)),patch.object(prepare,'inspect_mods',return_value={'server_excluded':[],'warnings':[]}):
            result=prepare.prepare_pack(self.analysis(),extracted,destination,self.cache,self.notify)
        self.assertEqual(result['arguments'],['-jar','server.jar'])
        self.assertEqual((destination/'mods/game.jar').read_bytes(),b'mod')
        self.assertFalse((destination/'run.bat').exists())
        self.assertFalse((destination/'trusted-runtime.json').exists())
        self.assertFalse((destination/'installer.log').exists())
        self.assertEqual((destination/'eula.txt').read_text(),'eula=true\n')

    def test_modrinth_client_source_kind_still_applies_server_overrides(self):
        extracted=self.root/'extracted'
        self.file('extracted/modrinth.index.json',json.dumps({'formatVersion':1,'game':'minecraft','name':'MR',
            'versionId':'1','dependencies':{'minecraft':'1.20.1','fabric-loader':'0.15.11'},'files':[]}))
        self.file('extracted/overrides/config/game.cfg','base')
        self.file('extracted/server-overrides/config/game.cfg','server-specific')
        analysis=analyze_pack(extracted,'pack.mrpack')
        self.assertEqual(analysis['source_kind'],'client')
        runtime,plan=self.runtime()
        destination=self.root/'prepared'
        with patch.object(prepare,'select_java',return_value=Path('fixture-java.exe')),patch.object(prepare,'install_official_runtime',return_value=(runtime,plan)),patch.object(prepare,'inspect_mods',return_value={'server_excluded':[],'warnings':[]}):
            prepare.prepare_pack(analysis,extracted,destination,self.cache,self.notify)
        self.assertEqual((destination/'config/game.cfg').read_text(),'server-specific')

    def test_prepare_removes_only_advised_mods_under_mods_directory(self):
        extracted=self.root/'extracted'
        self.file('extracted/mods/client.jar',b'client')
        self.file('extracted/mods/server.jar',b'server')
        runtime,plan=self.runtime()
        with patch.object(prepare,'select_java',return_value=Path('fixture-java.exe')),patch.object(prepare,'install_official_runtime',return_value=(runtime,plan)),patch.object(prepare,'inspect_mods',return_value={'server_excluded':['mods/client.jar'],'warnings':[]}):
            result=prepare.prepare_pack(self.analysis(),extracted,self.root/'prepared',self.cache,self.notify)
        self.assertEqual(result['removed_client_mods'],['mods/client.jar'])
        self.assertFalse((self.root/'prepared/mods/client.jar').exists())
        self.assertTrue((self.root/'prepared/mods/server.jar').exists())
        self.assertTrue((extracted/'mods/client.jar').exists())

    def test_unsupported_analysis_does_not_download_or_run_installer(self):
        with patch.object(prepare,'install_official_runtime') as install,self.assertRaises(PackError):
            prepare.prepare_pack(self.analysis(can_prepare=False,issues=['unknown loader']),self.root,self.root/'prepared',self.cache,self.notify)
        install.assert_not_called()

    def test_vanilla_official_runtime_uses_verified_mojang_jar_and_no_subprocess(self):
        artifact=self.file('official.jar',b'official')
        sha1=hashlib.sha1(b'official').hexdigest()
        metadata={'downloads':{'server':{'url':'https://piston-data.mojang.com/server.jar','sha1':sha1}}}
        with patch.object(prepare,'minecraft_metadata',return_value=metadata),patch.object(prepare,'fetch',return_value=artifact) as fetch,patch.object(prepare.subprocess,'Popen') as process:
            runtime,plan=prepare.install_official_runtime(self.analysis(loader_kind='vanilla',loader_version=None),self.cache,Path('fixture-java.exe'),self.notify)
        self.assertEqual(plan['args'],['-jar','server.jar'])
        self.assertEqual((runtime/'server.jar').read_bytes(),b'official')
        self.assertEqual(fetch.call_args.args[2],{'sha1':sha1})
        process.assert_not_called()

    def test_runtime_version_path_injection_rejected_before_download(self):
        with patch.object(prepare,'minecraft_metadata') as metadata,self.assertRaises(PackError):
            prepare.install_official_runtime(self.analysis(loader_version='../../evil'),self.cache,Path('fixture-java.exe'),self.notify)
        metadata.assert_not_called()


if __name__=='__main__':unittest.main()
