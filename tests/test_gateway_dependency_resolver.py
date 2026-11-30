"""Official API/CDN are fully intercepted; all files are temporary fixtures."""
import copy
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import urllib.error
import urllib.parse
import zipfile

import gateway_dependency_resolver as resolver


def jar(mod_id='example_lib',version='1.5.0',loader='forge',*,client=False,manifest_version=None,minecraft=None):
    output=io.BytesIO()
    with zipfile.ZipFile(output,'w') as archive:
        archive.writestr('META-INF/MANIFEST.MF','Manifest-Version: 1.0\n'+('Implementation-Version: '+manifest_version+'\n' if manifest_version else ''))
        if loader=='fabric':archive.writestr('fabric.mod.json',json.dumps({'id':mod_id,'version':version,'environment':'client' if client else '*',**({'depends':{'minecraft':minecraft}} if minecraft is not None else {})}))
        elif loader=='legacy':archive.writestr('mcmod.info',json.dumps([{'modid':mod_id,'version':version,'clientSideOnly':client,**({'mcversion':minecraft} if minecraft is not None else {})}]))
        elif loader in {'forge','neoforge'}:
            archive.writestr('META-INF/'+('neoforge.mods.toml' if loader=='neoforge' else 'mods.toml'),
                'modLoader="javafml"\n'+('clientSideOnly=true\n' if client else '')+'[[mods]]\nmodId="'+mod_id+'"\nversion="'+version+'"\n'+
                ('[[dependencies.'+mod_id+']]\nmodId="minecraft"\nversionRange="'+minecraft+'"\nmandatory=true\n' if minecraft is not None else ''))
        archive.writestr('example/NotExecuted.class',b'not executed')
    return output.getvalue()


class VersionRangeTests(unittest.TestCase):
    def test_understood_maven_exact_and_numeric_comparators(self):
        cases=[('[1.0,2.0)',('1.0','1.9.9'),('0.9','2.0')),('(,1.5]',('0.1','1.5'),('1.6',)),
               ('[1.5,)',('1.5','2.0'),('1.4',)),('[1.5]',('1.5.0',),('1.5.1',)),
               ('>=1.2 <2.0',('1.2','1.3.0+build.4'),('1.1','2.0')),('1.5.0',('1.5',),('1.6',)),
               ('1.5 or above',('1.5','2'),('1.4',))]
        for spec,accepted,rejected in cases:
            with self.subTest(spec=spec):
                predicate=resolver.version_predicate(spec)
                for value in accepted:self.assertTrue(predicate(value),value)
                for value in rejected:self.assertFalse(predicate(value),value)

    def test_unfamiliar_ranges_and_unstable_declared_versions_fail_closed(self):
        for spec in ('latest','*','^1.0','~1.0','1.*','[1,2),[3,4)','>=1.0 || <=2.0',None,'X'*129):
            with self.subTest(spec=spec):self.assertRaises(resolver.DependencyResolutionError,resolver.version_predicate,spec)
        self.assertFalse(resolver.version_predicate('[1,2)')('1.5-beta'))


class DependencyResolverTests(unittest.TestCase):
    def setUp(self):
        self.temp=self.enterContext(tempfile.TemporaryDirectory(prefix='gateway-resolver-'))
        self.root=Path(self.temp).resolve();self.cache=self.root/'cache';self.calls=[];self.events=[]
        self.diagnosis={'code':'missing_dependency','dependency':'example_lib','required_version':'[1.0,2.0)'}
        self.projects={};self.versions={};self.downloads={};self.exact='ProjectA';self.hits=['ProjectA'];self.total=1
        self.add_project('ProjectA',slug='example_lib')
        self.add_version('ProjectA','Version1',jar(),declared='1.5.0')
        self.enterContext(mock.patch.object(resolver,'_open',side_effect=self.open))

    def add_project(self,identifier,*,slug='different-slug',loader='forge',minecraft='1.20.1'):
        self.projects[identifier]={'id':identifier,'slug':slug,'project_type':'mod','status':'approved',
                                   'server_side':'required','game_versions':[minecraft],'loaders':[loader]}
        self.versions[identifier]=[]

    def add_version(self,project,identifier,data,*,declared='1.5.0',loader='forge',minecraft='1.20.1',date='2026-01-01T00:00:00Z'):
        url='https://cdn.modrinth.com/data/'+project+'/versions/'+identifier+'/library.jar'
        self.downloads[url]=data
        file={'url':url,'filename':identifier+'-library.jar','primary':True,'size':len(data),
              'hashes':{'sha512':hashlib.sha512(data).hexdigest(),'sha1':hashlib.sha1(data).hexdigest()}}
        self.versions[project].append({'id':identifier,'project_id':project,'version_number':declared,'version_type':'release','status':'listed',
                                       'game_versions':[minecraft],'loaders':[loader],'date_published':date,'files':[file]})
        return self.versions[project][-1]

    def open(self,url,host):
        self.calls.append((url,host));parsed=urllib.parse.urlsplit(url)
        if host=='cdn.modrinth.com':
            raw=self.downloads[url]
        elif parsed.path=='/v2/search':raw=json.dumps({'hits':[{'project_id':key,'slug':self.projects[key]['slug'],'title':'Title is never identity proof'} for key in self.hits],'total_hits':self.total}).encode()
        elif parsed.path.startswith('/v2/project/') and parsed.path.endswith('/version'):
            identifier=parsed.path.split('/')[-2];raw=json.dumps(self.versions[identifier]).encode()
        elif parsed.path.startswith('/v2/project/'):
            identifier=urllib.parse.unquote(parsed.path.split('/')[-1])
            if identifier=='example_lib':identifier=self.exact
            if identifier is None or identifier not in self.projects:raise urllib.error.HTTPError(url,404,'not found',{},None)
            raw=json.dumps(self.projects[identifier]).encode()
        else:raise AssertionError('unexpected URL '+url)
        response=io.BytesIO(raw);response.geturl=lambda:url;return response

    def resolve(self,**kwargs):
        return resolver.resolve_dependency(self.diagnosis,minecraft=kwargs.get('minecraft','1.20.1'),loader=kwargs.get('loader','forge'),cache=self.cache,progress=self.events.append)

    def binaries(self):return [url for url,host in self.calls if host=='cdn.modrinth.com']

    def test_canonical_project_checks_hash_and_actual_metadata_without_broad_search(self):
        result=self.resolve();path=Path(result['path'])
        self.assertEqual(path.read_bytes(),self.downloads[self.binaries()[0]])
        self.assertEqual(result['mod_id'],'example_lib');self.assertEqual(result['version'],'1.5.0')
        self.assertEqual(result['sha256'],hashlib.sha256(path.read_bytes()).hexdigest())
        self.assertEqual(result['role'],'backend_support');self.assertEqual(result['source'],'modrinth')
        self.assertFalse(any('/search?' in url for url,_ in self.calls))
        self.assertEqual(self.events[-1]['percent'],100)
        queries=[urllib.parse.parse_qs(urllib.parse.urlsplit(url).query) for url,_ in self.calls if '/version?' in url]
        self.assertEqual(json.loads(queries[0]['loaders'][0]),['forge']);self.assertEqual(json.loads(queries[0]['game_versions'][0]),['1.20.1'])
        self.assertNotIn(str(self.root),str(self.events))

    def test_search_fallback_requires_actual_mod_id_not_the_search_title(self):
        self.exact=None;result=self.resolve()
        self.assertEqual(result['project_id'],'ProjectA');self.assertTrue(any('/search?' in url for url,_ in self.calls))
        self.versions['ProjectA']=[];self.add_version('ProjectA','WrongID',jar('unrelated_mod'))
        self.assertRaises(resolver.DependencyResolutionError,self.resolve)

    def test_wrong_game_loader_or_server_environment_are_not_downloaded(self):
        original=copy.deepcopy(self.projects['ProjectA'])
        for change in ({'game_versions':['1.19.2']},{'loaders':['fabric']},{'server_side':'unsupported'},
                       {'environment':['client_only'],'server_side':'required'},{'game_versions':None},{'status':'draft'}):
            with self.subTest(change=change):
                self.projects['ProjectA']=dict(original,**change);self.calls.clear()
                self.assertRaises(resolver.DependencyResolutionError,self.resolve);self.assertEqual(self.binaries(),[])

    def test_version_must_independently_match_game_loader_stability_and_server(self):
        original=copy.deepcopy(self.versions['ProjectA'][0])
        for change in ({'game_versions':['1.19.2']},{'loaders':['fabric']},{'version_type':'beta'},
                       {'environment':'client_only'},{'status':'draft'},{'project_id':'OtherProject'}):
            with self.subTest(change=change):
                self.versions['ProjectA']=[dict(original,**change)];self.calls.clear()
                self.assertRaises(resolver.DependencyResolutionError,self.resolve);self.assertEqual(self.binaries(),[])

    def test_newest_stable_version_satisfying_jar_declared_range_is_selected(self):
        self.add_version('ProjectA','TooNew',jar(version='2.0.0'),declared='2.0.0',date='2026-03-01T00:00:00Z')
        self.add_version('ProjectA','NewestOK',jar(version='1.9.0'),declared='1.9.0',date='2026-02-01T00:00:00Z')
        result=self.resolve();self.assertEqual(result['version'],'1.9.0');self.assertEqual(result['version_id'],'NewestOK')

    def test_actual_jar_version_overrules_misleading_api_display_version(self):
        self.versions['ProjectA'][0]['version_number']='1.5.0'
        self.versions['ProjectA'][0]['files'][0]['hashes']={}
        self.assertRaises(resolver.DependencyResolutionError,self.resolve)
        self.versions['ProjectA']=[];self.add_version('ProjectA','WrongVersion',jar(version='9.0.0'),declared='1.5.0')
        self.assertRaises(resolver.DependencyResolutionError,self.resolve)

    def test_all_supported_metadata_formats_are_verified(self):
        for kind,loader in (('fabric','fabric'),('neoforge','neoforge'),('legacy','forge')):
            with self.subTest(kind=kind):
                self.projects['ProjectA']['loaders']=[loader];self.versions['ProjectA']=[]
                self.add_version('ProjectA',kind.title()+'Version',jar(loader=kind),loader=loader)
                self.assertEqual(self.resolve(loader=loader)['version'],'1.5.0')

    def test_manifest_jar_version_placeholder_requires_actual_manifest_value(self):
        self.versions['ProjectA']=[];self.add_version('ProjectA','Placeholder',jar(version='${file.jarVersion}',manifest_version='1.7.0'))
        self.assertEqual(self.resolve()['version'],'1.7.0')

    def test_jar_declared_minecraft_requirement_must_agree_with_official_listing(self):
        for kind,loader in (('forge','forge'),('neoforge','neoforge'),('fabric','fabric'),('legacy','forge')):
            with self.subTest(kind=kind):
                self.projects['ProjectA']['loaders']=[loader];self.versions['ProjectA']=[]
                self.add_version('ProjectA',kind.title()+'MCConflict',jar(loader=kind,minecraft='1.19.2'),loader=loader)
                self.assertRaises(resolver.DependencyResolutionError,self.resolve,loader=loader)
                self.versions['ProjectA']=[]
                self.add_version('ProjectA',kind.title()+'MCCompatible',jar(loader=kind,minecraft='[1.20.1,1.21)'),loader=loader)
                self.assertEqual(self.resolve(loader=loader)['version'],'1.5.0')

    def test_client_only_jar_and_missing_metadata_cannot_pass_api_claims(self):
        for identifier,data in (('ClientVersion',jar(client=True)),('NoMetadata',jar(loader='unknown'))):
            with self.subTest(identifier=identifier):
                self.versions['ProjectA']=[];self.add_version('ProjectA',identifier,data)
                self.assertRaises(resolver.DependencyResolutionError,self.resolve)

    def test_hash_mismatch_never_publishes_cache_or_reports_complete(self):
        url=next(iter(self.downloads));data=self.downloads[url];self.downloads[url]=b'X'+data[1:]
        self.assertRaises(resolver.DependencyResolutionError,self.resolve)
        self.assertFalse(any(path.suffix=='.jar' for path in self.cache.rglob('*')))
        self.assertFalse(any(path.suffix=='.tmp' for path in self.cache.rglob('*')))
        self.assertFalse(any(event['percent']==100 for event in self.events))

    def test_cache_reuse_and_corrupt_cache_do_not_overwrite_existing_file(self):
        result=self.resolve();self.calls.clear();again=self.resolve()
        self.assertEqual(result,again);self.assertEqual(self.binaries(),[])
        path=Path(result['path']);path.write_bytes(b'old damaged cache');self.calls.clear()
        self.assertRaises(resolver.DependencyResolutionError,self.resolve)
        self.assertEqual(path.read_bytes(),b'old damaged cache');self.assertEqual(self.binaries(),[])

    def test_two_matching_fuzzy_projects_fail_instead_of_guessing(self):
        self.exact=None;self.add_project('ProjectB');self.add_version('ProjectB','OtherVersion',jar())
        self.hits.append('ProjectB');self.total=2
        self.assertRaisesRegex(resolver.DependencyResolutionError,'多个项目',self.resolve)

    def test_ambiguous_uninspected_search_hits_stop_before_download(self):
        self.exact=None;self.total=resolver.MAX_PROJECTS+1;self.projects['ProjectA']['slug']='unrelated-project'
        self.assertRaisesRegex(resolver.DependencyResolutionError,'项目过多',self.resolve);self.assertEqual(self.binaries(),[])

    def test_common_api_suffix_alias_can_be_verified_among_bounded_search_results(self):
        self.exact=None;self.total=100;self.projects['ProjectA']['slug']='example-lib-api'
        result=self.resolve();self.assertEqual(result['mod_id'],'example_lib')
        self.add_project('ProjectB',slug='fork-example-lib');self.add_version('ProjectB','ForkVersion',jar())
        self.hits.append('ProjectB')
        self.assertRaisesRegex(resolver.DependencyResolutionError,'多个项目',self.resolve)

    def test_migrated_unknown_environment_uses_explicit_server_side_and_library_alias(self):
        self.exact=None;self.total=20;self.projects['ProjectA'].update(slug='example-lib-library',environment=['unknown'])
        self.versions['ProjectA'][0]['environment']='unknown'
        self.assertEqual(self.resolve()['mod_id'],'example_lib')
        self.projects['ProjectA']['server_side']='unknown'
        self.assertRaises(resolver.DependencyResolutionError,self.resolve)

    def test_unrelated_projects_stop_after_proving_a_different_mod_identity(self):
        self.exact=None;self.total=50;self.projects['ProjectA']['slug']='example-lib-api'
        for project in ('ProjectB','ProjectC'):
            self.add_project(project)
            for index in range(5):self.add_version(project,project+'V'+str(index),jar('unrelated_addon'),date='2026-01-0'+str(index+1)+'T00:00:00Z')
            self.hits.append(project)
        self.assertEqual(self.resolve()['mod_id'],'example_lib')
        self.assertEqual(len(self.binaries()),3)

    def test_unknown_class_builtins_and_unfamiliar_ranges_never_trigger_network(self):
        for diagnosis in ({'code':'missing_class','missing_class':'example.Unknown'},
                          {'code':'missing_dependency','dependency':'forge','required_version':'[1,)'} ,
                          {'code':'missing_dependency','dependency':'java','required_version':'17'},
                          {'code':'missing_dependency','dependency':'example_lib','required_version':'latest'}):
            with self.subTest(diagnosis=diagnosis):
                self.calls.clear();self.diagnosis=diagnosis
                self.assertRaises(resolver.DependencyResolutionError,self.resolve);self.assertEqual(self.calls,[])

    def test_download_source_filename_size_and_hash_metadata_are_strict(self):
        original=copy.deepcopy(self.versions['ProjectA'][0]['files'][0])
        for change in ({'url':'https://evil.invalid/file.jar'},{'url':'https://user:PRIVATE@cdn.modrinth.com/file.jar'},
                       {'filename':'../outside.jar'},{'filename':'forge-installer.jar'},{'size':resolver.MAX_ARTIFACT+1},
                       {'hashes':{}},{'hashes':{'sha512':'bad','sha1':original['hashes']['sha1']}}):
            with self.subTest(change=change):
                self.versions['ProjectA'][0]['files']=[dict(original,**change)];self.calls.clear()
                with self.assertRaises(resolver.DependencyResolutionError) as error:self.resolve()
                self.assertNotIn('PRIVATE',str(error.exception));self.assertEqual(self.binaries(),[])

    def test_official_redirect_handler_rejects_external_plaintext_and_credentials(self):
        handler=resolver._Redirects('cdn.modrinth.com')
        for url in ('http://cdn.modrinth.com/a.jar','https://cdn.modrinth.com.evil/a.jar','https://api.modrinth.com/a.jar','https://user:PRIVATE@cdn.modrinth.com/a.jar'):
            with self.subTest(url=url):self.assertRaises(resolver.DependencyResolutionError,handler.redirect_request,None,None,302,'Found',{},url)

    def test_network_error_is_curated_and_contains_no_private_url_or_local_path(self):
        with mock.patch.object(resolver,'_open',side_effect=urllib.error.URLError('C:\\PRIVATE\\cache token=PRIVATE')):
            with self.assertRaises(resolver.DependencyResolutionError) as error:self.resolve()
        self.assertNotIn('PRIVATE',str(error.exception));self.assertNotIn('token',str(error.exception))

    def test_only_five_newest_versions_are_considered(self):
        self.versions['ProjectA']=[]
        for index in range(6):self.add_version('ProjectA','Bound'+str(index),jar(version='1.5.0' if index==0 else '9.0.0'),date='2026-01-0'+str(index+1)+'T00:00:00Z')
        self.assertRaises(resolver.DependencyResolutionError,self.resolve)
        self.assertEqual(len(self.binaries()),resolver.MAX_VERSIONS)


class ExistingDependencyTests(unittest.TestCase):
    def setUp(self):
        temp=self.enterContext(tempfile.TemporaryDirectory(prefix='gateway-existing-deps-'))
        self.root=Path(temp).resolve();self.mods=self.root/'base-runtime'/'mods';self.mods.mkdir(parents=True)
        self.manifest={'group_root':str(self.root)}

    def test_same_mod_id_with_an_older_version_and_different_filename_blocks(self):
        path=self.mods/'completely-different-name.jar';original=jar(version='0.1.0');path.write_bytes(original)
        with self.assertRaises(resolver.DependencyResolutionError) as error:resolver.ensure_dependency_absent(self.manifest,'example_lib')
        self.assertIn('已安装',str(error.exception));self.assertNotIn(str(self.root),str(error.exception));self.assertEqual(path.read_bytes(),original)

    def test_versioned_mod_directory_and_unresolved_version_still_block_duplicate_id(self):
        versioned=self.mods/'1.7.10';versioned.mkdir();(versioned/'old.jar').write_bytes(jar(version='${file.jarVersion}'))
        self.assertRaises(resolver.DependencyResolutionError,resolver.ensure_dependency_absent,self.manifest,'example_lib')

    def test_unrelated_ids_do_not_block_but_missing_metadata_is_not_guessed(self):
        (self.mods/'unrelated.jar').write_bytes(jar('another_mod'))
        self.assertTrue(resolver.ensure_dependency_absent(self.manifest,'example_lib'))
        (self.mods/'no-metadata.jar').write_bytes(jar(loader='unknown'))
        self.assertRaises(resolver.DependencyResolutionError,resolver.ensure_dependency_absent,self.manifest,'example_lib')

    def test_hash_pinned_owned_support_without_mod_metadata_does_not_block(self):
        import gateway_components as components
        data=jar(loader='unknown');path=self.mods/'name-is-not-evidence.jar';path.write_bytes(data)
        digest=hashlib.sha256(data).hexdigest()
        for role in ('backend_support','backend_bridge'):
            with self.subTest(role=role),mock.patch.object(components,'_PINNED',{digest:{'sha256':digest,'role':role}}):
                self.assertTrue(resolver.ensure_dependency_absent(self.manifest,'example_lib'))
        with mock.patch.object(components,'_PINNED',{digest:{'sha256':digest,'role':'proxy'}}):
            self.assertRaises(resolver.DependencyResolutionError,resolver.ensure_dependency_absent,self.manifest,'example_lib')

    def test_modified_owned_library_cannot_pass_by_filename(self):
        import gateway_components as components
        data=jar(loader='unknown');path=self.mods/'mixin-pinned-name.jar';path.write_bytes(data+b'modified')
        digest=hashlib.sha256(data).hexdigest()
        with mock.patch.object(components,'_PINNED',{digest:{'sha256':digest,'role':'backend_support'}}):
            self.assertRaises(resolver.DependencyResolutionError,resolver.ensure_dependency_absent,self.manifest,'example_lib')

    def test_pinned_artifact_with_actual_mod_metadata_still_blocks_duplicate_id(self):
        import gateway_components as components
        data=jar(version='0.1.0');(self.mods/'owned-bridge.jar').write_bytes(data)
        digest=hashlib.sha256(data).hexdigest()
        with mock.patch.object(components,'_PINNED',{digest:{'sha256':digest,'role':'backend_bridge'}}):
            self.assertRaisesRegex(resolver.DependencyResolutionError,'已安装',resolver.ensure_dependency_absent,self.manifest,'example_lib')

    def test_pinned_artifact_with_present_but_invalid_metadata_is_not_ignored(self):
        import gateway_components as components
        for name,raw in (('fabric.mod.json','broken metadata'),('META-INF/mods.toml',''),('META-INF/neoforge.mods.toml','')):
            with self.subTest(name=name):
                output=io.BytesIO()
                with zipfile.ZipFile(output,'w') as archive:archive.writestr(name,raw)
                data=output.getvalue();(self.mods/'owned-support.jar').write_bytes(data)
                digest=hashlib.sha256(data).hexdigest()
                with mock.patch.object(components,'_PINNED',{digest:{'sha256':digest,'role':'backend_support'}}):
                    self.assertRaises(resolver.DependencyResolutionError,resolver.ensure_dependency_absent,self.manifest,'example_lib')


if __name__=='__main__':unittest.main()
