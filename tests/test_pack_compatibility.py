"""Pinned Tombstone compatibility regressions; no network or Java execution."""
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


class PackCompatibilityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mc-compatibility-test-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.source = self.root/'upload'
        self.source.mkdir()
        self.cache = self.root/'cache'
        self.notify = Mock()
        self.analysis = {'name':'Example Pack', 'version':'1.0', 'minecraft':'1.12.2',
                         'loader_kind':'forge', 'loader_version':'14.23.5.2854',
                         'source_kind':'client', 'root_relative':'.', 'content_relative':'.',
                         'downloads':[], 'references':[]}
        self.bad = self.jar(self.source/'mods/tombstone-4.0.0-2.jar', '4.0.0-2')
        self.fixed = self.jar(self.cache/'verified/tombstone-4.0.1-3.jar', '4.0.1-3')
        self.bad_bytes = self.bad.read_bytes()
        self.fixed_bytes = self.fixed.read_bytes()
        self.old_hash = hashlib.sha256(self.bad_bytes).hexdigest()
        self.fixed_hash = hashlib.sha256(self.fixed_bytes).hexdigest()
        self.fixed_sha1 = hashlib.sha1(self.fixed_bytes).hexdigest()
        self.enterContext(patch.multiple(compatibility, TOMBSTONE_OLD_SHA256=self.old_hash,
                                        TOMBSTONE_FIXED_SHA256=self.fixed_hash,
                                        TOMBSTONE_FIXED_SHA1=self.fixed_sha1))
        self.fetch = self.enterContext(patch('pack_prepare.fetch', return_value=self.fixed))

    @staticmethod
    def jar(path, version):
        path.parent.mkdir(parents=True, exist_ok=True)
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, 'w') as archive:
            archive.writestr('mcmod.info', json.dumps([{'modid':'tombstone', 'version':version,
                                                       'mcversion':'1.12.2'}]))
        path.write_bytes(stream.getvalue())
        return path

    def mapping(self):
        return {'mods/'+self.bad.name:self.bad}

    def test_exact_known_old_artifact_resolves_to_pinned_official_filename_and_hashes(self):
        result, warnings = compatibility.compatible_files(self.analysis, self.mapping(), self.cache, self.notify)
        target = 'mods/'+compatibility.TOMBSTONE_FIXED_NAME
        self.assertEqual(result, {target:self.fixed})
        self.assertEqual(warnings, [compatibility.FIX_MESSAGE])
        self.fetch.assert_called_once_with(compatibility.TOMBSTONE_URL,
            self.cache/'compatibility'/compatibility.TOMBSTONE_FIXED_NAME,
            {'sha256':self.fixed_hash, 'sha1':self.fixed_sha1})
        self.notify.assert_called_once_with(compatibility.FIX_MESSAGE)

    def test_unrelated_mod_names_wrong_old_bytes_and_other_runtimes_are_untouched(self):
        unrecognized = self.jar(self.root/'other/tombstone-4.0.0-2.jar', 'different-bytes')
        cases = [
            (self.analysis, {'mods/another-mod.jar':self.bad}),
            (self.analysis, {'mods/tombstone-4.0.0-2.jar':unrecognized}),
            ({**self.analysis, 'minecraft':'1.20.1'}, self.mapping()),
            ({**self.analysis, 'loader_kind':'fabric'}, self.mapping()),
            (self.analysis, {'resources/tombstone-4.0.0-2.jar':self.bad}),
        ]
        for analysis, files in cases:
            with self.subTest(analysis=analysis['minecraft']+'/'+analysis['loader_kind'], names=list(files)):
                result, warnings = compatibility.compatible_files(analysis, files, self.cache, self.notify)
                self.assertEqual(result, files)
                self.assertIsNot(result, files)
                self.assertEqual(warnings, [])
        self.fetch.assert_not_called()
        self.notify.assert_not_called()

    def test_server_fix_changes_only_prepared_sandbox_and_preserves_uploaded_original(self):
        sandbox = self.root/'sandbox'
        shutil.copytree(self.source, sandbox)
        unrelated = self.jar(sandbox/'mods/unrelated.jar', 'unchanged')
        unrelated_before = unrelated.read_bytes()
        result = compatibility.apply_server_fixes(self.analysis, sandbox, self.cache, self.notify)
        self.assertEqual(result, [compatibility.FIX_MESSAGE])
        self.assertFalse((sandbox/'mods'/self.bad.name).exists())
        self.assertEqual((sandbox/'mods'/compatibility.TOMBSTONE_FIXED_NAME).read_bytes(), self.fixed_bytes)
        self.assertEqual(self.bad.read_bytes(), self.bad_bytes)
        self.assertEqual(unrelated.read_bytes(), unrelated_before)

    def test_client_mapping_is_a_copy_and_never_modifies_the_upload_or_input_mapping(self):
        original = self.mapping()
        before = dict(original)
        result, _ = compatibility.compatible_files(self.analysis, original, self.cache, self.notify)
        self.assertEqual(original, before)
        self.assertIsNot(result, original)
        self.assertNotIn('mods/'+self.bad.name, result)
        self.assertEqual(result['mods/'+compatibility.TOMBSTONE_FIXED_NAME], self.fixed)
        self.assertEqual(self.bad.read_bytes(), self.bad_bytes)
        self.assertFalse((self.source/'mods'/compatibility.TOMBSTONE_FIXED_NAME).exists())

    def test_downloaded_replacement_with_wrong_hash_is_rejected_before_any_server_file_changes(self):
        corrupt = self.jar(self.root/'corrupt/tombstone-4.0.1-3.jar', 'corrupted')
        self.fetch.return_value = corrupt
        sandbox = self.root/'sandbox'
        shutil.copytree(self.source, sandbox)
        with self.assertRaisesRegex(PackError, '校验失败'):
            compatibility.apply_server_fixes(self.analysis, sandbox, self.cache, self.notify)
        self.assertEqual((sandbox/'mods'/self.bad.name).read_bytes(), self.bad_bytes)
        self.assertFalse((sandbox/'mods'/compatibility.TOMBSTONE_FIXED_NAME).exists())
        self.assertEqual(self.bad.read_bytes(), self.bad_bytes)
        self.notify.assert_not_called()

    def test_conflicting_existing_target_with_different_bytes_is_not_overwritten(self):
        target = self.jar(self.source/'mods'/compatibility.TOMBSTONE_FIXED_NAME, 'unrelated-existing')
        target_before = target.read_bytes()
        files = {**self.mapping(), 'mods/'+compatibility.TOMBSTONE_FIXED_NAME:target}
        with self.assertRaisesRegex(PackError, '冲突'):
            compatibility.compatible_files(self.analysis, files, self.cache, self.notify)
        self.assertEqual(target.read_bytes(), target_before)
        self.assertEqual(self.bad.read_bytes(), self.bad_bytes)
        self.assertEqual(files['mods/'+self.bad.name], self.bad)
        self.notify.assert_not_called()

    def test_reapplying_to_fixed_server_is_idempotent_and_does_not_download_again(self):
        sandbox = self.root/'sandbox'
        shutil.copytree(self.source, sandbox)
        compatibility.apply_server_fixes(self.analysis, sandbox, self.cache, self.notify)
        self.fetch.reset_mock()
        self.notify.reset_mock()
        result = compatibility.apply_server_fixes(self.analysis, sandbox, self.cache, self.notify)
        self.assertEqual(result, [])
        self.fetch.assert_not_called()
        self.notify.assert_not_called()
        self.assertEqual((sandbox/'mods'/compatibility.TOMBSTONE_FIXED_NAME).read_bytes(), self.fixed_bytes)

    def test_reapplying_to_fixed_client_mapping_is_idempotent(self):
        first, _ = compatibility.compatible_files(self.analysis, self.mapping(), self.cache, self.notify)
        self.fetch.reset_mock()
        second, warnings = compatibility.compatible_files(self.analysis, first, self.cache, self.notify)
        self.assertEqual(second, first)
        self.assertIsNot(second, first)
        self.assertEqual(warnings, [])
        self.fetch.assert_not_called()

    def test_client_export_and_server_use_same_fixed_bytes_without_old_download_reference(self):
        self.analysis['references'] = [{'project_id':123, 'file_id':456, 'required':True}]
        (self.source/'minecraftinstance.json').write_text(json.dumps({'installedAddons':[
            {'addonID':123, 'installedFile':{'id':456, 'fileName':self.bad.name,
                'fileLength':len(self.bad_bytes), 'hashes':[{'type':1, 'value':hashlib.sha1(self.bad_bytes).hexdigest()}]}}]}), 'utf-8')
        sandbox = self.root/'sandbox'
        shutil.copytree(self.source, sandbox)
        compatibility.apply_server_fixes(self.analysis, sandbox, self.cache, self.notify)
        artifact = build_client_export(self.analysis, self.source, self.root/'client.zip', self.cache, self.notify)
        with zipfile.ZipFile(artifact['path']) as archive:
            manifest = json.loads(archive.read('manifest.json'))
            self.assertEqual(manifest['files'], [])
            self.assertNotIn('overrides/mods/'+self.bad.name, archive.namelist())
            self.assertNotIn('overrides/minecraftinstance.json', archive.namelist())
            client_fixed = archive.read('overrides/mods/'+compatibility.TOMBSTONE_FIXED_NAME)
        server_fixed = (sandbox/'mods'/compatibility.TOMBSTONE_FIXED_NAME).read_bytes()
        self.assertEqual(hashlib.sha256(client_fixed).hexdigest(), self.fixed_hash)
        self.assertEqual(client_fixed, server_fixed)
        self.assertEqual(self.bad.read_bytes(), self.bad_bytes)
        self.assertIn(compatibility.FIX_MESSAGE, artifact['warnings'])


if __name__ == '__main__':
    unittest.main()
