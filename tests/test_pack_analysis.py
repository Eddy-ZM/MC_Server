import io
import json
from pathlib import Path
import stat
import tempfile
import unittest
import zipfile

from pack_analysis import PackError, ExtractionLimits, analyze_pack, inspect_mods, safe_extract


def jar_bytes(files):
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        for name, value in files.items():
            archive.writestr(name, value if isinstance(value, bytes) else value.encode('utf-8'))
    return output.getvalue()


class PackTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def archive(self, files):
        path = self.root / 'upload.zip'
        with zipfile.ZipFile(path, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
            for name, value in files:
                archive.writestr(name, value)
        return path

    def file(self, name, data):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(data, dict): data = json.dumps(data)
        path.write_bytes(data if isinstance(data, bytes) else data.encode('utf-8'))
        return path

    def test_safe_extract_streams_ordinary_files_and_does_not_recurse(self):
        nested = jar_bytes({'inner.txt': 'nested'})
        upload = self.archive([('wrapper/mods/a.jar', nested), ('wrapper/config/a.cfg', 'ok')])
        destination = self.root / 'stage'
        result = safe_extract(upload, destination)
        self.assertEqual(result['files'], 2)
        self.assertEqual((destination / 'wrapper/mods/a.jar').read_bytes(), nested)
        self.assertFalse((destination / 'wrapper/mods/inner.txt').exists())

    def test_invalid_windows_paths_are_rejected_before_any_extraction(self):
        for index,name in enumerate(('../escape.txt', '/absolute.txt', 'C:/escape.txt', '\\\\server\\share\\x',
                     'mods\\evil.jar', 'mods/file.jar:stream', 'mods/CON.cfg', 'NUL', 'LPT1.txt',
                     'folder./file', 'folder /file', 'a//b', './file', 'file?', 'file\x00hidden')):
            with self.subTest(name=name):
                upload = self.archive([('good.txt', 'good'), (name, 'bad')])
                destination = self.root / f'stage-{index}'
                # zipfile truncates a NUL filename while writing; its resulting
                # archive member is simply named "file", so test the validator
                # directly for that filename representation.
                if '\x00' in name or '\\' in name:
                    from pack_analysis import _archive_path
                    with self.assertRaises(PackError): _archive_path(name)
                    continue
                with self.assertRaises(PackError): safe_extract(upload, destination)
                self.assertFalse(destination.exists())

    def test_case_and_file_directory_collisions_are_rejected(self):
        for files in ([('mods/Foo.jar', b'a'), ('mods/foo.jar', b'b')], [('mods', b'a'), ('mods/file.jar', b'b')],
                      [('Mods/a.jar',b'a'),('mods/b.jar',b'b')]):
            with self.subTest(files=files):
                with self.assertRaises(PackError): safe_extract(self.archive(files), self.root/'stage')

    def test_symlink_zip_member_is_rejected(self):
        upload = self.root/'link.zip'
        with zipfile.ZipFile(upload, 'w') as archive:
            link = zipfile.ZipInfo('link')
            link.create_system = 3
            link.external_attr = (stat.S_IFLNK | 0o777) << 16
            archive.writestr(link, '../elsewhere')
        with self.assertRaises(PackError): safe_extract(upload, self.root/'stage')

    def test_limits_for_count_size_total_and_compression_ratio(self):
        cases = [([('a', b'a'), ('b', b'b')], {'max_entries': 1}),
                 ([('a', b'123456')], {'max_file_bytes': 5}),
                 ([('a', b'1234'), ('b', b'5678')], {'max_total_bytes': 7}),
                 ([('a', b'x'*100000)], {'max_ratio': 5})]
        for files, limits in cases:
            with self.subTest(limits=limits):
                with self.assertRaises(PackError): safe_extract(self.archive(files), self.root/'stage', limits)

    def test_nonempty_destination_is_never_overwritten(self):
        destination = self.root/'stage'
        destination.mkdir()
        (destination/'existing.txt').write_text('original')
        with self.assertRaises(PackError): safe_extract(self.archive([('existing.txt', 'new')]), destination)
        self.assertEqual((destination/'existing.txt').read_text(), 'original')

    def test_invalid_or_empty_zip_is_rejected(self):
        self.file('not.zip', 'not a zip')
        with self.assertRaises(PackError): safe_extract(self.root/'not.zip', self.root/'stage')
        with self.assertRaises(PackError): safe_extract(self.archive([]), self.root/'stage')

    def test_curseforge_nested_wrapper_metadata_and_overrides(self):
        self.file('outer/inner/manifest.json', {'manifestType':'minecraftModpack','manifestVersion':1,
            'name':'My Pack','version':'2.0','minecraft':{'version':'1.20.1','modLoaders':[{'id':'forge-47.3.12','primary':True}]},
            'overrides':'overrides','files':[{'projectID':1,'fileID':2,'required':True}]})
        self.file('outer/inner/overrides/config/sample.cfg', 'x=true')
        result = analyze_pack(self.root, 'upload.zip')
        self.assertTrue(result['can_prepare'])
        self.assertEqual(result['root_relative'], 'outer/inner')
        self.assertEqual(result['content_relative'], 'outer/inner/overrides')
        self.assertEqual(result['minecraft'], '1.20.1')
        self.assertEqual(result['loader'], {'kind':'forge','version':'47.3.12'})
        self.assertEqual(result['java_major'],17)
        self.assertEqual(result['references'], [{'project_id':1,'file_id':2,'required':True}])
        json.dumps(result)

    def test_curseforge_override_cannot_escape(self):
        self.file('manifest.json', {'manifestType':'minecraftModpack','minecraft':{'version':'1.20.1'},'overrides':'../outside'})
        with self.assertRaises(PackError): analyze_pack(self.root, 'client.zip')

    def test_modrinth_metadata_hashes_and_server_environment(self):
        self.file('modrinth.index.json', {'formatVersion':1,'game':'minecraft','name':'MR Pack','versionId':'1.2',
            'dependencies':{'minecraft':'1.21.1','fabric-loader':'0.16.10'},
            'files':[{'path':'mods/a.jar','hashes':{'sha512':'a'*128},'downloads':['https://cdn.modrinth.com/a.jar'],
                      'fileSize':10,'env':{'client':'required','server':'unsupported'}}]})
        result = analyze_pack(self.root,'client.mrpack')
        self.assertTrue(result['can_prepare'])
        self.assertEqual(result['java_major'],21)
        self.assertEqual(result['downloads'][0]['server'],'unsupported')

    def test_modrinth_invalid_download_and_missing_hash_fail_closed(self):
        for item in ({'path':'mods/a.jar','downloads':['http://example.com/a'],'hashes':{'sha1':'a'*40}},
                     {'path':'mods/a.jar','downloads':['https://example.com/a'],'hashes':{}},
                     {'path':'../outside','downloads':['https://example.com/a'],'hashes':{'sha1':'a'*40}}):
            with self.subTest(item=item):
                self.file('modrinth.index.json', {'formatVersion':1,'game':'minecraft','dependencies':{'minecraft':'1.20.1'},'files':[item]})
                with self.assertRaises(PackError): analyze_pack(self.root,'client.mrpack')

    def test_installed_forge_argfile_is_detected_without_running_bat(self):
        self.file('libraries/net/minecraftforge/forge/1.20.1-47.3.12/win_args.txt','-Dexample=value')
        self.file('run.bat', '@echo MALICIOUS_NEVER_EXECUTED\r\n')
        result=analyze_pack(self.root,'Server.zip','server')
        self.assertTrue(result['can_prepare'])
        self.assertEqual(result['source_kind'],'server')
        self.assertEqual(result['launch_candidates'][0]['kind'],'argfile')
        self.assertEqual(result['loader_version'],'47.3.12')

    def test_neoforge_versions_and_java25_are_detected(self):
        self.file('libraries/net/neoforged/neoforge/26.1.2.116/win_args.txt','args')
        result=analyze_pack(self.root,'NeoServer.zip')
        # NeoForge four-component releases use the complete MC version prefix.
        self.assertEqual(result['loader_kind'],'neoforge')
        self.assertTrue(result['can_prepare'])
        self.assertEqual(result['minecraft'],'26.1.2')
        self.assertEqual(result['java_major'],25)

    def test_server_variables_are_metadata_not_executed_script(self):
        self.file('variables.txt', 'MINECRAFT_VERSION=1.21.1\nMODLOADER=NeoForge\nMODLOADER_VERSION=21.1.200\n')
        result=analyze_pack(self.root,'Server.zip')
        self.assertTrue(result['can_prepare'])
        self.assertEqual(result['loader_kind'],'neoforge')
        self.assertEqual(result['java_major'],21)

    def test_vanilla_jar_metadata(self):
        self.file('server.jar', jar_bytes({'version.json':json.dumps({'id':'1.21.1'}),
             'META-INF/MANIFEST.MF':'Manifest-Version: 1.0\nMain-Class: net.minecraft.bundler.Main\n'}))
        result=analyze_pack(self.root,'vanilla.zip')
        self.assertTrue(result['can_prepare'])
        self.assertEqual(result['loader_kind'],'vanilla')
        self.assertEqual(result['source_kind'],'server')

    def test_legacy_forge_jar_filename_and_java8(self):
        self.file('forge-1.7.10-10.13.4.1448-universal.jar',jar_bytes({'META-INF/MANIFEST.MF':'Manifest-Version: 1.0\n'}))
        result=analyze_pack(self.root,'Legacy.zip')
        self.assertTrue(result['can_prepare'])
        self.assertEqual(result['minecraft'],'1.7.10')
        self.assertEqual(result['java_major'],8)

    def test_official_fabric_launcher_filename_is_version_evidence(self):
        self.file('fabric-server-mc.1.21.1-loader.0.16.10-launcher.1.0.1.jar',jar_bytes({'META-INF/MANIFEST.MF':'Manifest-Version: 1.0\n'}))
        result=analyze_pack(self.root,'FabricServer.zip')
        self.assertTrue(result['can_prepare'])
        self.assertEqual(result['minecraft'],'1.21.1')
        self.assertEqual(result['loader'],{'kind':'fabric','version':'0.16.10'})

    def test_client_only_fabric_mod_and_required_dependant_are_excluded(self):
        self.file('mods/client.jar',jar_bytes({'fabric.mod.json':json.dumps({'id':'clientlib','version':'1','environment':'client'})}))
        self.file('mods/dependant.jar',jar_bytes({'fabric.mod.json':json.dumps({'id':'feature','version':'1','depends':{'clientlib':'*'}})}))
        self.file('mods/server.jar',jar_bytes({'fabric.mod.json':json.dumps({'id':'serverfeature','version':'1','environment':'server'})}))
        result=inspect_mods(self.root)
        self.assertEqual(result['client_only'],['mods/client.jar'])
        self.assertEqual(result['server_excluded'],['mods/client.jar','mods/dependant.jar'])
        self.assertTrue((self.root/'mods/client.jar').exists())

    def test_forge_dependency_side_client_does_not_make_entire_mod_client_only(self):
        toml='''modLoader="javafml"
loaderVersion="[47,)"
[[mods]]
modId="contentmod"
version="1.0"
[[dependencies.contentmod]]
modId="minecraft"
mandatory=true
versionRange="[1.20.1]"
side="CLIENT"
'''
        self.file('mods/content.jar',jar_bytes({'META-INF/mods.toml':toml}))
        result=inspect_mods(self.root)
        self.assertEqual(result['server_excluded'],[])
        self.assertEqual(result['mods'][0]['minecraft_versions'],['1.20.1'])

    def test_unknown_and_broken_mods_are_preserved_for_boot_test(self):
        self.file('mods/unknown.jar',jar_bytes({'opaque.dat':b'opaque'}))
        self.file('mods/broken.jar',b'not a jar')
        result=inspect_mods(self.root)
        self.assertEqual(len(result['mods']),2)
        self.assertEqual(result['server_excluded'],[])
        self.assertTrue(result['warnings'])

    def test_plain_mods_cannot_invent_loader_version(self):
        self.file('mods/content.jar',jar_bytes({'fabric.mod.json':json.dumps({'id':'content','version':'1','depends':{'minecraft':'1.20.1','fabricloader':'>=0.15'}})}))
        result=analyze_pack(self.root,'Mods.zip')
        self.assertFalse(result['can_prepare'])
        self.assertEqual(result['minecraft'],'1.20.1')
        self.assertIn('无法可靠确认加载器版本',result['issues'])

    def test_broad_minecraft_range_is_not_guessed(self):
        self.file('mods/content.jar',jar_bytes({'fabric.mod.json':json.dumps({'id':'content','version':'1','depends':{'minecraft':'>=1.20'}})}))
        result=analyze_pack(self.root,'Mods.zip')
        self.assertIsNone(result['minecraft'])
        self.assertTrue(result['needs_info'])

    def test_two_projects_are_not_silently_selected(self):
        self.file('first/mods/a.jar',jar_bytes({'opaque':'x'}))
        self.file('second/mods/b.jar',jar_bytes({'opaque':'x'}))
        result=analyze_pack(self.root,'collection.zip')
        self.assertFalse(result['can_prepare'])

    def test_oversized_manifest_is_rejected(self):
        self.file('manifest.json',b' '* (2*1024*1024+1))
        with self.assertRaises(PackError):analyze_pack(self.root,'big.zip')


if __name__=='__main__':unittest.main()
