"""Registry extension and transaction regressions; no networking or uploaded code."""
import copy
import hashlib
import io
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import Mock, patch
import zipfile

import pack_compatibility as compatibility
from pack_analysis import PackError
from pack_exports import build_client_export


class CompatibilityRegistryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mc-repair-registry-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.source = self.root/'upload'
        self.cache = self.root/'cache'
        self.source.mkdir()
        self.analysis = {'name':'Fixture Pack', 'version':'1.0', 'minecraft':'1.12.2',
                         'loader_kind':'forge', 'loader_version':'14.23.5.2854',
                         'source_kind':'client', 'root_relative':'.', 'content_relative':'.',
                         'downloads':[], 'references':[]}
        self.first = self.jar(self.source/'mods/tombstone-old.jar', 'tombstone', 'broken')
        self.first_fixed = self.jar(self.cache/'verified/tombstone-fixed.jar', 'tombstone', 'fixed')
        self.second = self.jar(self.source/'mods/another-old.jar', 'another', 'broken')
        self.second_fixed = self.jar(self.cache/'verified/another-fixed.jar', 'another', 'fixed')
        self.notify = Mock()
        self.enterContext(patch.multiple(compatibility,
            TOMBSTONE_OLD_SHA256=self.digest(self.first),
            TOMBSTONE_FIXED_SHA256=self.digest(self.first_fixed),
            TOMBSTONE_FIXED_SHA1=self.digest(self.first_fixed, 'sha1')))
        self.second_rule = {'id':'fixture-another-server-fix', 'minecraft':('1.12.2',),
            'loaders':('forge',), 'filename_prefixes':('another',),
            'old_sha256':(self.digest(self.second),), 'target':'another-fixed.jar',
            'url':'https://mediafilez.forgecdn.net/files/1234/567/another-fixed.jar',
            'hashes':{'sha256':self.digest(self.second_fixed), 'sha1':self.digest(self.second_fixed,'sha1')},
            'message':'已应用另一个经过验证的服务端修复。'}
        self.extra = self.enterContext(patch.object(compatibility,'EXTRA_REPAIR_RULES',(self.second_rule,),create=True))
        self.fetch = self.enterContext(patch('pack_prepare.fetch', side_effect=self.download))

    @staticmethod
    def jar(path, identifier, version):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream,'w') as archive:
            archive.writestr('mcmod.info',json.dumps([{'modid':identifier,'version':version,'mcversion':'1.12.2'}]))
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_bytes(stream.getvalue())
        return path

    @staticmethod
    def digest(path, kind='sha256'):
        return hashlib.new(kind,path.read_bytes()).hexdigest()

    def download(self, url, destination, hashes):
        if url == compatibility.TOMBSTONE_URL:
            return self.first_fixed
        if url == self.second_rule['url']:
            return self.second_fixed
        raise AssertionError('Unexpected network request target')

    def files(self):
        return {'mods/'+file.name:file for file in (self.first,self.second)}

    def test_extra_rule_uses_the_same_engine_as_the_default_rule(self):
        rules = compatibility.compatibility_rules()
        self.assertIsInstance(rules,tuple)
        self.assertEqual(len(rules),2)
        self.assertEqual(rules[1]['id'],self.second_rule['id'])
        original = self.files()
        before = dict(original)
        before_bytes = {name:file.read_bytes() for name,file in original.items()}
        result,warnings = compatibility.compatible_files(self.analysis,original,self.cache,self.notify)
        self.assertEqual(result,{'mods/'+compatibility.TOMBSTONE_FIXED_NAME:self.first_fixed,
                                 'mods/another-fixed.jar':self.second_fixed})
        self.assertEqual(original,before)
        self.assertIsNot(result,original)
        self.assertEqual(warnings,[compatibility.FIX_MESSAGE,self.second_rule['message']])
        self.assertEqual(self.fetch.call_count,2)
        self.assertEqual({name:file.read_bytes() for name,file in original.items()},before_bytes)

    def test_two_registered_fixes_apply_to_server_and_client_with_identical_verified_bytes(self):
        sandbox = self.root/'sandbox'
        shutil.copytree(self.source,sandbox)
        upload_before = {file.name:file.read_bytes() for file in (self.first,self.second)}
        warnings = compatibility.apply_server_fixes(self.analysis,sandbox,self.cache,self.notify)
        artifact = build_client_export(self.analysis,self.source,self.root/'client.zip',self.cache,self.notify)
        self.assertEqual(len(warnings),2)
        with zipfile.ZipFile(artifact['path']) as archive:
            for name,fixed in ((compatibility.TOMBSTONE_FIXED_NAME,self.first_fixed),('another-fixed.jar',self.second_fixed)):
                self.assertEqual((sandbox/'mods'/name).read_bytes(),fixed.read_bytes())
                self.assertEqual(archive.read('overrides/mods/'+name),fixed.read_bytes())
            for old in (self.first,self.second):
                self.assertNotIn('overrides/mods/'+old.name,archive.namelist())
                self.assertFalse((sandbox/'mods'/old.name).exists())
        self.assertEqual({file.name:file.read_bytes() for file in (self.first,self.second)},upload_before)

    def test_second_failed_verification_leaves_all_original_server_files_unchanged(self):
        sandbox = self.root/'sandbox'
        shutil.copytree(self.source,sandbox)
        before = {file.relative_to(sandbox).as_posix():file.read_bytes() for file in sandbox.rglob('*') if file.is_file()}
        corrupt = self.jar(self.root/'corrupt/another-fixed.jar','another','wrong-bytes')
        def broken_download(url,destination,hashes):
            return corrupt if url == self.second_rule['url'] else self.download(url,destination,hashes)
        self.fetch.side_effect = broken_download
        with self.assertRaises(PackError):
            compatibility.apply_server_fixes(self.analysis,sandbox,self.cache,self.notify)
        after = {file.relative_to(sandbox).as_posix():file.read_bytes() for file in sandbox.rglob('*') if file.is_file()}
        self.assertEqual(before,after)
        self.assertEqual(self.fetch.call_count,2)
        self.notify.assert_not_called()

    def test_registry_rejects_duplicate_ids_conflicting_targets_missing_hashes_and_bad_paths_before_download(self):
        default = compatibility.compatibility_rules()[0]
        changes = ({'id':default['id']}, {'target':default['target']}, {'hashes':{}},
                   {'hashes':{'sha1':self.digest(self.second_fixed,'sha1')}},
                   {'hashes':{'sha256':'bad','sha1':self.digest(self.second_fixed,'sha1')}},
                   {'old_sha256':('not-a-hash',)}, {'old_sha256':()},
                   {'target':'../escape.jar'}, {'target':'mods/escape.jar'},
                   {'target':'C:/escape.jar'}, {'target':'escape.exe'},
                   {'url':'https://untrusted.invalid/fix.jar'},
                   {'url':'http://mediafilez.forgecdn.net/fix.jar'},
                   {'url':'https://example.invalid@mediafilez.forgecdn.net/fix.jar'})
        for change in changes:
            rule = copy.deepcopy(self.second_rule)
            rule.update(change)
            with self.subTest(change=change),patch.object(compatibility,'EXTRA_REPAIR_RULES',(rule,)):
                with self.assertRaises(PackError):
                    compatibility.compatible_files(self.analysis,self.files(),self.cache,self.notify)
                self.fetch.assert_not_called()

    def test_rule_schema_and_runtime_limits_are_validated_even_for_unmatched_versions(self):
        changes = ({'extra_instruction':'run arbitrary uploaded code'}, {'minecraft':()},
                   {'loaders':'forge'}, {'filename_prefixes':('',)},
                   {'message':''}, {'id':'unsafe/id'})
        for change in changes:
            rule = copy.deepcopy(self.second_rule)
            rule.update(change)
            with self.subTest(change=change),patch.object(compatibility,'EXTRA_REPAIR_RULES',(rule,)):
                with self.assertRaises(PackError):
                    compatibility.compatible_files({**self.analysis,'minecraft':'1.20.1'},self.files(),self.cache,self.notify)
                self.fetch.assert_not_called()
        missing = copy.deepcopy(self.second_rule)
        missing.pop('url')
        with patch.object(compatibility,'EXTRA_REPAIR_RULES',(missing,)):
            with self.assertRaises(PackError):
                compatibility.compatible_files(self.analysis,self.files(),self.cache,self.notify)
        self.fetch.assert_not_called()

    def test_rule_count_is_bounded_before_any_artifact_is_fetched(self):
        rules = tuple({**self.second_rule,'id':'fixture-'+str(index),'target':'fixed-'+str(index)+'.jar'} for index in range(100))
        with patch.object(compatibility,'EXTRA_REPAIR_RULES',rules):
            with self.assertRaises(PackError):
                compatibility.compatible_files(self.analysis,self.files(),self.cache,self.notify)
        self.fetch.assert_not_called()

    def test_unmatched_registry_rules_do_not_download_or_modify_files(self):
        cases = ({**self.analysis,'minecraft':'1.20.1'}, {**self.analysis,'loader_kind':'fabric'})
        for analysis in cases:
            with self.subTest(analysis=analysis):
                original = self.files()
                result,warnings = compatibility.compatible_files(analysis,original,self.cache,self.notify)
                self.assertEqual(result,original)
                self.assertIsNot(result,original)
                self.assertEqual(warnings,[])
        self.fetch.assert_not_called()
        self.notify.assert_not_called()

    def test_both_registered_repairs_are_idempotent(self):
        sandbox = self.root/'sandbox'
        shutil.copytree(self.source,sandbox)
        compatibility.apply_server_fixes(self.analysis,sandbox,self.cache,self.notify)
        before = {file.name:file.read_bytes() for file in (sandbox/'mods').glob('*.jar')}
        self.fetch.reset_mock()
        self.notify.reset_mock()
        self.assertEqual(compatibility.apply_server_fixes(self.analysis,sandbox,self.cache,self.notify),[])
        self.assertEqual(before,{file.name:file.read_bytes() for file in (sandbox/'mods').glob('*.jar')})
        self.fetch.assert_not_called()
        self.notify.assert_not_called()


if __name__ == '__main__':
    unittest.main()
