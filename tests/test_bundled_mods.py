"""No-network regression coverage for bundled CurseForge mod resolution."""
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from bundled_mods import content_sources, resolve_references
from pack_analysis import PackError


class BundledModsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mc-bundled-test-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.refs = [{'project_id': 12, 'file_id': 34, 'required': True},
                     {'project_id': 56, 'file_id': 78, 'required': True}]
        self.analysis = {'source_format': 'curseforge', 'root_relative': '.',
                         'content_relative': '.', 'references': list(self.refs)}
        self.files = {}

    def file(self, name, data):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data if isinstance(data, bytes) else data.encode('utf-8'))
        return path

    def jar(self, name, marker='fixture'):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, 'w') as archive:
            archive.writestr('fabric.mod.json', json.dumps({'id': marker, 'version': '1.0'}))
        path = self.file(name, stream.getvalue())
        self.files[name] = path
        return path

    def addon(self, ref, file, disk_name=None, hashes=None):
        return {'addonID': ref['project_id'], 'fileNameOnDisk': disk_name or file.name,
                'installedFile': {'id': ref['file_id'], 'fileName': file.name,
                                  'hashes': hashes if hashes is not None else [
                                      {'algo': 1, 'value': hashlib.sha1(file.read_bytes()).hexdigest()}]}}

    def metadata(self, records):
        return self.file('minecraftinstance.json', json.dumps({'installedAddons': records}))

    def resolve(self):
        with patch('urllib.request.build_opener', side_effect=AssertionError('Local mod discovery must not use the network')):
            return resolve_references(self.analysis, self.root, self.files)

    def test_complete_local_instance_satisfies_reference_ids_without_api(self):
        first = self.jar('mods/first.jar', 'first')
        second = self.jar('mods/client.jar', 'client')
        self.metadata([self.addon(self.refs[0], first), self.addon(self.refs[1], second)])
        with patch.dict(os.environ, {}, clear=True):
            result = self.resolve()
        self.assertEqual(result['missing'], [])
        self.assertEqual(result['bundled'], 2)

    def test_only_actual_missing_references_remain_for_download(self):
        first = self.jar('mods/first.jar')
        absent = self.jar('not-bundled/second.jar', 'different-absent-mod')
        self.metadata([self.addon(self.refs[0], first), self.addon(self.refs[1], absent)])
        result = self.resolve()
        self.assertEqual(result['missing'], [self.refs[1]])
        self.assertEqual(result['bundled'], 1)

    def test_same_project_with_different_installed_file_id_is_not_a_match(self):
        local = self.jar('mods/first.jar')
        record = self.addon(self.refs[0], local)
        record['installedFile']['id'] = 999
        self.metadata([record])
        self.assertEqual(self.resolve()['missing'], self.refs)

    def test_matching_name_with_wrong_hash_does_not_satisfy_reference(self):
        local = self.jar('mods/first.jar')
        self.metadata([self.addon(self.refs[0], local, hashes=[{'algo': 1, 'value': '0' * 40}])])
        self.assertEqual(self.resolve()['missing'], self.refs)

    def test_cf_md5_and_hash_dictionary_formats_match_local_bytes(self):
        local = self.jar('mods/first.jar')
        self.analysis['references'] = [self.refs[0]]
        candidates = [[{'algo': 2, 'value': hashlib.md5(local.read_bytes()).hexdigest()}]]
        candidates.extend({kind: hashlib.new(kind, local.read_bytes()).hexdigest()}
                          for kind in ('sha1', 'sha256', 'sha512'))
        for hashes in candidates:
            with self.subTest(hashes=hashes):
                self.metadata([self.addon(self.refs[0], local, hashes=hashes)])
                self.assertEqual(self.resolve()['missing'], [])

    def test_renamed_on_disk_file_can_match_installed_file_hash(self):
        local = self.jar('mods/renamed.jar')
        record = self.addon(self.refs[0], local)
        record['installedFile']['fileName'] = 'original.jar'
        self.metadata([record])
        self.assertEqual(self.resolve()['missing'], [self.refs[1]])

    def test_launcher_type_hash_fields_verify_both_sha1_and_md5(self):
        local = self.jar('mods/first.jar')
        self.analysis['references'] = [self.refs[0]]
        hashes = [{'type': 1, 'value': hashlib.sha1(local.read_bytes()).hexdigest()},
                  {'type': 2, 'value': hashlib.md5(local.read_bytes()).hexdigest()}]
        self.metadata([self.addon(self.refs[0], local, hashes=hashes)])
        self.assertEqual(self.resolve()['missing'], [])
        for index, length in ((0, 40), (1, 32)):
            with self.subTest(wrong_hash=hashes[index]['type']):
                changed = [dict(item) for item in hashes]
                changed[index]['value'] = '0' * length
                self.metadata([self.addon(self.refs[0], local, hashes=changed)])
                self.assertEqual(self.resolve()['missing'], self.analysis['references'])

    def test_arbitrarily_renamed_jar_is_reused_by_exact_sha1_or_md5(self):
        local = self.jar('mods/user-renamed-after-install.jar', 'renamed')
        self.jar('mods/unrelated.jar', 'different')
        self.analysis['references'] = [self.refs[0]]
        candidates = [[{'type': kind, 'value': hashlib.new(algorithm, local.read_bytes()).hexdigest()}]
                      for kind, algorithm in ((1, 'sha1'), (2, 'md5'))]
        for hashes in candidates + [candidates[0] + candidates[1]]:
            with self.subTest(hashes=hashes):
                record = self.addon(self.refs[0], local, disk_name='old-name.jar', hashes=hashes)
                record['installedFile']['fileName'] = 'old-name.jar'
                self.metadata([record])
                result = self.resolve()
                self.assertEqual(result['missing'], [])
                self.assertEqual(result['bundled'], 1)

    def test_resource_pack_only_install_records_do_not_disable_local_mod_fallback(self):
        self.jar('mods/actual-bundled.jar')
        self.metadata([{'addonID': 999, 'fileNameOnDisk': 'textures.zip',
                        'installedFile': {'id': 1000, 'fileName': 'textures.zip', 'hashes': []}}])
        result = self.resolve()
        self.assertEqual(result['missing'], [])
        self.assertEqual(result['bundled'], 1)
        self.assertTrue(result['warnings'], 'Resource pack records cannot prove a mod ID mapping')

    def test_unsupported_hash_list_cannot_silently_fall_back_to_name_matching(self):
        local = self.jar('mods/first.jar')
        for field in ('algo', 'type'):
            with self.subTest(field=field):
                hashes = [{field: 999, 'value': 'unsupported-checksum'}]
                self.metadata([self.addon(self.refs[0], local, hashes=hashes)])
                with self.assertRaises(PackError):
                    self.resolve()

    def test_unsupported_hash_dictionary_cannot_silently_skip_integrity_checks(self):
        local = self.jar('mods/first.jar')
        self.metadata([self.addon(self.refs[0], local, hashes={'crc32': '12345678'})])
        with self.assertRaises(PackError):
            self.resolve()

    def test_corrupt_jar_is_not_satisfied_even_when_metadata_hash_matches(self):
        corrupt = self.file('mods/first.jar', b'not a ZIP or Java archive')
        self.files['mods/first.jar'] = corrupt
        self.metadata([self.addon(self.refs[0], corrupt)])
        self.assertEqual(self.resolve()['missing'], self.refs)

    def test_id_only_manifest_uses_bundled_payload_without_claiming_exact_coverage(self):
        # Three ID-only references and one JAR deliberately rule out counting
        # files as evidence that all CurseForge reference IDs were verified.
        self.analysis['references'] = self.refs + [{'project_id': 90, 'file_id': 91}]
        self.jar('mods/actual-bundled.jar')
        result = self.resolve()
        self.assertEqual(result['missing'], [])
        self.assertTrue(result['warnings'], 'Opaque IDs need an explicit limitation in import logs')
        self.assertTrue(any('清单' in message or '逐项' in message or '对应' in message
                            for message in result['warnings']))

    def test_manifest_only_and_empty_mod_directory_require_actual_files(self):
        self.assertEqual(self.resolve()['missing'], self.refs)
        (self.root / 'mods').mkdir()
        self.assertEqual(self.resolve()['missing'], self.refs)

    def test_fake_jar_or_jar_outside_mods_cannot_trigger_local_payload_fallback(self):
        self.files['mods/fake.jar'] = self.file('mods/fake.jar', b'fake jar')
        self.assertEqual(self.resolve()['missing'], self.refs)
        self.jar('resources/ordinary.zip.jar')
        self.assertEqual(self.resolve()['missing'], self.refs)

    def test_metadata_file_paths_cannot_escape_the_mod_directory(self):
        local = self.jar('mods/first.jar')
        for name in ('../outside.jar', '/absolute.jar', 'C:/outside.jar', '..\\outside.jar'):
            with self.subTest(name=name):
                record = self.addon(self.refs[0], local, disk_name=name)
                self.metadata([record])
                with self.assertRaises(PackError):
                    self.resolve()

    def test_local_symlink_is_rejected_before_hashing_or_archive_inspection(self):
        target = self.jar('outside/first.jar')
        link = self.root / 'mods' / 'first.jar'
        link.parent.mkdir()
        try:
            link.symlink_to(target)
        except OSError:
            self.skipTest('Symlinks are unavailable for this Windows test user')
        self.files = {'mods/first.jar': link}
        self.metadata([self.addon(self.refs[0], target)])
        with self.assertRaises(PackError):
            self.resolve()

    def test_launcher_metadata_above_two_mib_still_matches_exact_local_mods(self):
        local = self.jar('mods/first.jar')
        self.analysis['references'] = [self.refs[0]]
        payload = json.dumps({'installedAddons': [self.addon(self.refs[0], local)],
                              'unrelatedLauncherData': 'x' * (2 * 1024**2 + 128)})
        metadata = self.file('minecraftinstance.json', payload)
        self.assertGreater(metadata.stat().st_size, 2 * 1024**2)
        self.assertLess(metadata.stat().st_size, 16 * 1024**2)
        result = self.resolve()
        self.assertEqual(result['missing'], [])
        self.assertEqual(result['bundled'], 1)

    def test_oversized_invalid_or_nonobject_launcher_metadata_is_rejected(self):
        self.jar('mods/first.jar')
        for label, payload in (
                ('oversized', b' ' * (16 * 1024**2 + 1)),
                ('malformed_json', b'{"installedAddons":['),
                ('nonobject_list', b'[]'),
                ('nonobject_null', b'null')):
            with self.subTest(payload=label):
                self.file('minecraftinstance.json', payload)
                with self.assertRaises(PackError):
                    self.resolve()

    def test_curseforge_content_combines_root_then_overrides_in_precedence_order(self):
        self.file('wrapper/manifest.json', '{}')
        self.file('wrapper/mods/root.jar', b'root')
        self.file('wrapper/overrides/mods/override.jar', b'override')
        self.analysis.update(root_relative='wrapper', content_relative='wrapper/overrides')
        self.assertEqual(content_sources(self.analysis, self.root),
                         [self.root / 'wrapper', self.root / 'wrapper' / 'overrides'])

    def test_root_and_content_same_directory_are_not_duplicated(self):
        self.file('manifest.json', '{}')
        self.assertEqual(content_sources(self.analysis, self.root), [self.root])

    def test_non_curseforge_content_does_not_merge_unrelated_root_mods(self):
        self.file('modrinth.index.json', '{}')
        self.file('mods/unrelated.jar', b'root')
        (self.root / 'overrides').mkdir()
        self.analysis.update(source_format='modrinth', references=[], content_relative='overrides')
        self.assertEqual(content_sources(self.analysis, self.root), [self.root / 'overrides'])

    def test_content_path_escape_is_rejected(self):
        self.analysis['content_relative'] = '../outside'
        with self.assertRaises(PackError):
            content_sources(self.analysis, self.root)


if __name__ == '__main__':
    unittest.main()
