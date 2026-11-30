"""Temporary owner-installed runtimes and mocked downloads; no game processes."""
import copy
import hashlib
import io
import json
from pathlib import Path
import tempfile
import tomllib
import unittest
from unittest import mock
import zipfile

import gateway_components as components


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.tmp=self.enterContext(tempfile.TemporaryDirectory(prefix='gateway-components-'))
        self.root=Path(self.tmp).resolve()
        self.server=self.root/'server';self.server.mkdir();(self.server/'mods').mkdir()
        self.java=self.root/'java/bin/java.exe';self.java.parent.mkdir(parents=True);self.java.write_bytes(b'fixture only')
        (self.java.parent.parent/'release').write_text('JAVA_VERSION="25.0.3"\n','utf-8')
        self.entry={'id':'example','cwd':str(self.server),'script':str(self.server/'run.bat'),'java':str(self.java),'port':25565}

    def install(self,mc='1.21.1',loader='neoforge',version='21.1.264'):
        if loader=='neoforge':
            folder=self.server/'libraries/net/neoforged/neoforge'/version;folder.mkdir(parents=True)
            (folder/'win_args.txt').write_text('--fml.mcVersion '+mc,'utf-8')
            with zipfile.ZipFile(self.server/'server.jar','w') as archive:archive.writestr('version.json',json.dumps({'id':mc}))
        elif loader=='forge' and mc=='1.20.1':
            folder=self.server/'libraries/net/minecraftforge/forge'/(mc+'-'+version);folder.mkdir(parents=True)
            (folder/'win_args.txt').write_text('--fml.mcVersion '+mc,'utf-8')
        elif loader=='forge':(self.server/('forge-'+mc+'-'+version+'.jar')).write_bytes(b'not executed')
        else:
            (self.server/'fabric-server-launch.jar').write_bytes(b'not executed')
            (self.server/'libraries/net/fabricmc/fabric-loader'/version).mkdir(parents=True)
            (self.server/'libraries/net/fabricmc/intermediary'/mc).mkdir(parents=True)
        return {'minecraft':{'version':mc,'modLoaders':[{'id':loader+'-'+version,'primary':True}]}}

    def test_neoforge_runtime_and_client_crosscheck(self):
        manifest=self.install();plan=components.plan_components(self.entry,manifest)
        self.assertEqual(plan['status'],'candidate');self.assertEqual(plan['forwarding'],'modern')
        self.assertEqual(plan['facts']['minecraft'],'1.21.1');self.assertTrue(plan['facts']['client_crosschecked'])
        self.assertEqual(plan['launch_plan']['args'],['@libraries/net/neoforged/neoforge/21.1.264/win_args.txt'])
        self.assertFalse(plan['runtime_client_tested'])

    def test_bmc26_profile_and_only_copy_disables_ping_checker(self):
        manifest=self.install('26.1.2','neoforge','26.1.2.116')
        mod=self.server/'mods/better-compatability-checker-neoforge-26.1.2.1.jar';mod.write_bytes(b'original')
        plan=components.plan_components(self.entry,manifest)
        self.assertEqual(plan['status'],'candidate');self.assertEqual(plan['disabled_mods'],[mod.name])
        self.assertEqual(mod.read_bytes(),b'original');self.assertEqual(plan['facts']['java_major'],25)

    def test_client_mismatch_fails_closed(self):
        manifest=self.install();manifest['minecraft']['version']='1.20.1'
        plan=components.plan_components(self.entry,manifest)
        self.assertEqual(plan['status'],'blocked');self.assertIn('不一致',plan['reasons'][0])

    def test_server_metadata_cannot_disguise_incompatible_neoforge(self):
        manifest=self.install('26.1.2','neoforge','21.1.264')
        plan=components.plan_components(self.entry,manifest)
        self.assertEqual(plan['status'],'blocked');self.assertIn('冲突',plan['reasons'][0])

    def test_installed_multiple_versions_are_not_guessed(self):
        manifest=self.install();self.install('1.21.1','neoforge','21.1.200')
        self.assertEqual(components.plan_components(self.entry,manifest)['status'],'blocked')

    def test_modern_forge_has_protocol_proxy_and_identity_bridges(self):
        manifest=self.install('1.20.1','forge','47.4.13')
        plan=components.plan_components(self.entry,manifest)
        self.assertEqual(plan['status'],'candidate')
        self.assertEqual({a['role'] for a in plan['artifacts']},{'proxy','backend_bridge','proxy_bridge'})

    def test_legacy_profiles_are_explicitly_distinct(self):
        manifest=self.install('1.12.2','forge','14.23.5.2860')
        plan=components.plan_components(self.entry,manifest)
        self.assertEqual(plan['forwarding'],'legacy');self.assertEqual(plan['backend_config'],'legacy-loopback')
        self.assertTrue(any('无MAC' in text for text in plan['requirements']))
        self.assertEqual(plan['launch_plan']['args'],['-jar','forge-1.12.2-14.23.5.2860.jar'])

    def test_fabric_requires_known_loader_metadata(self):
        manifest=self.install('1.19.2','fabric','0.16.9')
        plan=components.plan_components(self.entry,manifest)
        self.assertEqual(plan['status'],'candidate');self.assertEqual(len(plan['artifacts']),3)
        self.assertEqual(plan['launch_plan']['args'],['-jar','fabric-server-launch.jar'])

    def test_unknown_mc_is_not_auto_promised(self):
        manifest=self.install('1.21.10','neoforge','21.10.1')
        plan=components.plan_components(self.entry,manifest)
        self.assertEqual(plan['status'],'blocked');self.assertIn('尚无固定',plan['reasons'][0])

    def test_managed_imports_cannot_silently_drop_isolation(self):
        manifest=self.install();self.entry['managed']=True
        plan=components.plan_components(self.entry,manifest)
        self.assertEqual(plan['status'],'blocked');self.assertIn('AppContainer',plan['reasons'][0])

    def test_old_java_rejected_without_running_executable(self):
        manifest=self.install();(self.java.parent.parent/'release').write_text('JAVA_VERSION="17.0.9"','ascii')
        with mock.patch.object(components.subprocess,'run') as execute:
            self.assertEqual(components.plan_components(self.entry,manifest)['status'],'blocked')
        execute.assert_not_called()

    def test_java_owner_alias_resolved_but_data_link_is_rejected(self):
        manifest=self.install();alias=self.root/'jdk-alias'
        try:alias.symlink_to(self.java.parent.parent,target_is_directory=True)
        except OSError:self.skipTest('Directory symlink unavailable')
        self.entry['java']=str(alias/'bin/java.exe')
        self.assertEqual(components.plan_components(self.entry,manifest)['status'],'candidate')
        linked=self.root/'linked-server';linked.symlink_to(self.server,target_is_directory=True)
        self.entry['cwd']=str(linked)
        self.assertEqual(components.plan_components(self.entry,manifest)['status'],'blocked')

    def test_bat_content_is_never_a_free_command_plan(self):
        manifest=self.install();Path(self.entry['script']).write_text('calc.exe\r\njava -javaagent:evil.jar','ascii')
        plan=components.plan_components(self.entry,manifest)
        self.assertEqual(plan['status'],'candidate');self.assertNotIn('evil',str(plan['launch_plan']))

    def test_catalog_manifest_is_optional_only_via_fixed_reader(self):
        manifest=self.install()
        with mock.patch.object(components,'read_client_manifest',return_value=manifest) as read:
            self.assertEqual(components.plan_components(self.entry)['status'],'candidate')
        read.assert_called_once_with('example')

    def test_instance_converter_sets_separate_backend_secret_and_files(self):
        manifest=self.install();plan=components.plan_components(self.entry,manifest)
        provisioned=dict(plan,status='provisioned',artifacts=[dict(plan['artifacts'][1],path=str(self.root/'bridge.jar'))])
        result=components.instance_components(plan,provisioned,'a'*64)
        self.assertEqual(result['backend_files']['forwarding.secret'],'a'*64+'\n')
        self.assertEqual(result['forwarding'],'modern');self.assertEqual(len(result['backend_mods']),1)
        self.assertRaises(components.ComponentError,components.instance_components,plan,provisioned,'bad secret')

    def test_pcf_generated_toml_matches_pinned_author_configuration(self):
        manifest=self.install('1.20.1','forge','47.4.13');plan=components.plan_components(self.entry,manifest)
        prepared=dict(plan,status='provisioned',artifacts=[])
        files=components.instance_components(plan,prepared,'b'*64)['backend_files']
        self.assertEqual(set(files),{'config/proxy-compatible-forge.toml'})
        forwarding=tomllib.loads(files['config/proxy-compatible-forge.toml'])['forwarding']
        self.assertEqual(forwarding,{'enabled':True,'mode':'MODERN','secret':'b'*64,'approvedProxyHosts':['127.0.0.1']})

    def test_fabric_generated_toml_matches_tagged_author_config(self):
        manifest=self.install('1.19.2','fabric','0.16.9');plan=components.plan_components(self.entry,manifest)
        files=components.instance_components(plan,dict(plan,status='provisioned',artifacts=[]),'c'*64)['backend_files']
        value=tomllib.loads(files['config/FabricProxy-Lite.toml'])
        self.assertEqual(value,{'hackOnlineMode':True,'hackEarlySend':False,'hackMessageChain':True,'secret':'c'*64})


class DownloadTests(unittest.TestCase):
    def setUp(self):
        tmp=self.enterContext(tempfile.TemporaryDirectory(prefix='gateway-downloads-'));self.root=Path(tmp).resolve()
        data=io.BytesIO()
        with zipfile.ZipFile(data,'w') as archive:archive.writestr('META-INF/MANIFEST.MF','Manifest-Version: 1.0\n')
        self.data=data.getvalue();self.digest=hashlib.sha256(self.data).hexdigest()
        self.item={'role':'backend_bridge','filename':'fixture.jar','url':'https://cdn.modrinth.com/data/fixed/fixture.jar','sha256':self.digest}
        self.enterContext(mock.patch.object(components,'_PINNED',{self.digest:self.item}))

    def opener(self,data=None,url=None):
        response=io.BytesIO(self.data if data is None else data)
        response.geturl=lambda:url or self.item['url']
        opener=mock.Mock();opener.open.return_value=response
        return opener

    def test_pinned_download_verifies_and_reuses_cache(self):
        opener=self.opener()
        with mock.patch.object(components.urllib.request,'build_opener',return_value=opener):
            artifact=components.fetch_component(self.item,self.root)
            again=components.fetch_component(self.item,self.root)
        self.assertEqual(Path(artifact['path']).read_bytes(),self.data);self.assertEqual(artifact,again)
        opener.open.assert_called_once()
        request=opener.open.call_args.args[0]
        self.assertIsNone(request.get_header('X-api-key'));self.assertIn('MC_Server',request.get_header('User-agent'))

    def test_wrong_hash_never_replaces_cache_or_leaves_partial(self):
        cache=self.root/'fixture.jar';cache.write_bytes(b'damaged old cache')
        with mock.patch.object(components.urllib.request,'build_opener',return_value=self.opener(b'bad')):
            self.assertRaises(components.ComponentError,components.fetch_component,self.item,self.root)
        self.assertEqual(cache.read_bytes(),b'damaged old cache');self.assertEqual(list(self.root.glob('*.tmp')),[])

    def test_unknown_artifact_and_mutated_url_are_rejected(self):
        for change in ({'url':'https://evil.invalid/x'},{'filename':'../outside.jar'},{'sha256':'b'*64}):
            with self.subTest(change=change):
                self.assertRaises(components.ComponentError,components.fetch_component,dict(self.item,**change),self.root)

    def test_urls_reject_plaintext_credentials_ports_and_lookalikes(self):
        for value in ('http://cdn.modrinth.com/a','https://cdn.modrinth.com.evil/a','https://user:pass@cdn.modrinth.com/a',
                      'https://cdn.modrinth.com:444/a','https://cdn.modrinth.com:bad/a','https://cdn.modrinth.com/a\nb'):
            with self.subTest(value=value):self.assertRaises(components.ComponentError,components.checked_url,value)

    def test_redirect_to_outside_host_is_not_followed(self):
        handler=components._Redirects()
        self.assertRaises(components.ComponentError,handler.redirect_request,None,None,302,'Found',{},'https://evil.invalid/artifact')
        with mock.patch.object(components.urllib.request,'build_opener',return_value=self.opener(url='https://evil.invalid/file')):
            self.assertRaises(components.ComponentError,components.fetch_component,self.item,self.root)

    def test_dangling_cache_symlink_is_rejected(self):
        link=self.root/'fixture.jar'
        try:link.symlink_to(self.root/'outside-missing')
        except OSError:self.skipTest('File symlink unavailable')
        self.assertRaises(components.ComponentError,components.fetch_component,self.item,self.root)

    def test_component_matrix_is_pinned_and_contains_no_secrets(self):
        for item in (components.PROXY,components.PCF,components.AMBASSADOR,*components.NEO.values(),*components.LEGACY.values(),components.FABRIC,components.CROSSSTITCH):
            self.assertRegex(item['sha256'],r'^[a-f0-9]{64}$');components.checked_url(item['url'])
        self.assertEqual(components.PROXY['filename'],'velocity-3.5.1-615.jar')


if __name__=='__main__':unittest.main()
