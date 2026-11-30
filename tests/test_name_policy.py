"""Naming structure and API boundary checks, with temporary job storage only."""
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from name_policy import normalize_project_name, valid_project_name, PROJECT_NAME_ERROR
import pack_imports as imports
from pack_analysis import PackError


class NamePolicyTests(unittest.TestCase):
    def test_blank_names_preserve_automatic_naming(self):
        for name in ('', ' ', '\t\r\n', ' '*100):
            with self.subTest(name=repr(name)):
                self.assertTrue(valid_project_name(name))

    def test_supported_names_include_unicode_compact_separators_and_prereleases(self):
        names = ('Pack1.2.3Forge47.4.0', 'Pack 1 Forge 47.4', '包名 v2-beta Fabric v0.16.9',
                 'Better_MC_6.1_NeoForge_21.1.200', 'Pack-1.2.3-alpha.2-Forge-47.4.0-beta.1',
                 'Pack+v1+Quilt+0.25.1', 'Pack1Vanilla1.21.1', '整合包2原版1.20.1',
                 'Pack:v2/Fabric:0.16.9', 'Pack1.2fabric0.16.9', '__Pack1Forge47.4',
                 '  Pack 1.0 Forge 47.4.0  ')
        for name in names:
            with self.subTest(name=name):
                self.assertTrue(valid_project_name(name))

    def test_incomplete_or_separator_only_names_are_rejected(self):
        names = ('Example Pack', 'Pack Forge47.4', 'Pack1Forge47', 'Pack1.0Forge',
                 'Pack1.2Fabric.16.9', 'Pack1.2Something47.4',
                 '_1Forge47.4', ' + 1 Forge47.4', 'Forge47.4.0', 'Pack', '1.2.3',
                 'Pack1.2Forge47.4 extra', '1.2 Forge47.3.12', '1231Forge47.4')
        for name in names:
            with self.subTest(name=name):
                self.assertFalse(valid_project_name(name))

    def test_name_length_and_input_type(self):
        suffix = '1Forge47.4'
        self.assertTrue(valid_project_name('P'*(80-len(suffix))+suffix))
        self.assertFalse(valid_project_name('P'*(81-len(suffix))+suffix))
        for value in (None, 1, True, [], {}):
            self.assertFalse(valid_project_name(value))

    def test_folder_characters_are_substituted_before_structure_validation(self):
        self.assertEqual(normalize_project_name(' .Pack:1/Forge*47.4.0. '), 'Pack_1_Forge_47.4.0')
        self.assertTrue(valid_project_name('Pack:1/Forge*47.4.0'))
        self.assertEqual(normalize_project_name('Pack%1&Forge!47.4'), 'Pack_1_Forge_47.4')


class NameApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mc-name-test-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.server_root = self.root/'servers'
        self.server_root.mkdir()
        manager = Mock(servers={}, lock=threading.RLock())
        self.service = imports.ImportService({'server_root':str(self.server_root), 'import_root':str(self.root/'jobs-work')}, manager, self.root/'config.json')

    @staticmethod
    def payload(name):
        return {'filename':'Pack.zip', 'size':4, 'kind':'auto', 'name':name, 'accept_eula':True}

    def test_invalid_name_rejected_before_load_or_any_job_directory(self):
        for name in ('Custom Pack', 'Pack1Forge47', 'X'*81, None):
            with self.subTest(name=name), patch.object(self.service, '_load') as load:
                code, response = self.service.create(self.payload(name))
                self.assertEqual(code, 400)
                self.assertEqual(response, {'code':'invalid_project_name', 'error':PROJECT_NAME_ERROR})
                load.assert_not_called()
        self.assertFalse(self.service.root.exists())
        self.assertEqual(self.service.jobs, {})

    def create(self, name):
        with patch.object(imports.shutil, 'disk_usage', return_value=Mock(free=1000*1024**3)):
            code, response = self.service.create(self.payload(name))
        self.assertEqual(code, 201, response)
        return response['job']['id'], response

    def test_requested_name_is_recorded_privately_and_sanitized_structure_accepted(self):
        name = '  Pack:1/Forge:47.4.0  '
        key, response = self.create(name)
        stored = json.loads((self.service._dir(key)/'job.json').read_text('utf-8'))
        self.assertEqual(stored['requested_name'], name.strip())
        self.assertNotIn('requested_name', response['job'])

    def test_blank_requested_name_is_stored_empty_for_automatic_metadata_name(self):
        key, _ = self.create(' \t ')
        self.assertEqual(self.service.jobs[key]['requested_name'], '')
        self.service.jobs[key]['name'] = 'Automatic metadata name without version'
        with patch.object(imports.isolated_worker, '_read_config', side_effect=RuntimeError('passed naming check')):
            with self.assertRaisesRegex(RuntimeError, 'passed naming check'):
                self.service._promote(key, {'name':'Automatic metadata name without version'}, {}, None, self.root/'unused')

    def test_promotion_revalidates_original_custom_request_before_filesystem_actions(self):
        key, _ = self.create('Pack1Forge47.4')
        self.service.jobs[key]['requested_name'] = 'invalid tampered custom name'
        with patch.object(imports.isolated_worker, '_read_config') as config:
            with self.assertRaisesRegex(PackError, '请按'):
                self.service._promote(key, {'name':'Pack1Forge47.4'}, {}, None, self.root/'unused')
            config.assert_not_called()
        self.assertEqual(list(self.server_root.iterdir()), [])

    def test_valid_requested_name_does_not_need_to_equal_pack_metadata(self):
        key, _ = self.create('PlayerChosen1Fabric0.16.9')
        with patch.object(imports.isolated_worker, '_read_config', side_effect=RuntimeError('passed naming check')):
            with self.assertRaisesRegex(RuntimeError, 'passed naming check'):
                self.service._promote(key, {'name':'Different Metadata Pack'}, {}, None, self.root/'unused')

    def test_legacy_automatic_jobs_without_requested_name_remain_eligible(self):
        key, _ = self.create('')
        del self.service.jobs[key]['requested_name']
        with patch.object(imports.isolated_worker, '_read_config', side_effect=RuntimeError('passed naming check')):
            with self.assertRaisesRegex(RuntimeError, 'passed naming check'):
                self.service._promote(key, {'name':'Legacy automatically named pack'}, {}, None, self.root/'unused')


if __name__ == '__main__':
    unittest.main()
