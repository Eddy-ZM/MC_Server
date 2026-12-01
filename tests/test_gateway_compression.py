import hashlib
import json
import json
from pathlib import Path
import tempfile
import unittest
import zipfile
from unittest import mock
import gateway_client_components as components

from gateway_compression import KRYPTON_CONFIG, MAX_CONFIG_BYTES, has_krypton, normalize_krypton_config
from pack_analysis import PackError
from pack_exports import build_client_export, build_server_export


class CompressionTests(unittest.TestCase):
    def test_changes_only_algorithm_preserving_bom_crlf_comments_and_other_options(self):
        raw = ('\ufeff# 压缩配置\r\n[compression] # native\r\n\talgorithm = "ZSTD" # retain\r\n'
               'zstd_level = 7\r\nlight_opt = false\r\n[memory]\r\nlimit = 6144\r\n'
               '[other]\r\nalgorithm = "ZSTD"\r\n').encode('utf-8')
        self.assertEqual(normalize_krypton_config(raw), raw.replace(b'"ZSTD" # retain', b'"ZLIB" # retain'))

    def test_zlib_is_byte_identical_and_idempotent(self):
        raw = b"[compression]\nalgorithm='ZLIB' # configured\nzstd_level=4\n"
        self.assertIs(normalize_krypton_config(raw), raw)
        changed = normalize_krypton_config(raw.replace(b'ZLIB', b'ZSTD'))
        self.assertEqual(normalize_krypton_config(changed), changed)

    def test_quoted_dotted_and_escaped_keys_keep_unrelated_zstd(self):
        for raw in (b"['compression']\n'algorithm' = 'ZSTD'\n", b'compression.algorithm="ZSTD"\n',
                    b'[compression]\n"algorithm"="Z\\u0053TD"\n'):
            with self.subTest(raw=raw):
                self.assertIn(b'ZLIB', normalize_krypton_config(raw))

    def test_multiline_lookalike_and_other_section_are_not_rewritten(self):
        raw = (b'description="""\n[compression]\nalgorithm="ZSTD"\n"""\n'
               b'[other]\nalgorithm="ZSTD"\n[compression]\nalgorithm="ZSTD" # actual\n')
        self.assertEqual(normalize_krypton_config(raw), raw.replace(b'"ZSTD" # actual', b'"ZLIB" # actual'))

    def test_unrelated_nan_remains_untouched(self):
        raw = b'value=nan\n[compression]\nalgorithm="ZSTD"\n'
        self.assertEqual(normalize_krypton_config(raw), raw.replace(b'ZSTD', b'ZLIB'))

    def test_malformed_unknown_missing_duplicate_and_invalid_utf8_are_rejected(self):
        invalid = [b'', b'[compression]\nalgorithm="OTHER"', b'[compression]\nzstd_level=4',
                   b'[compression]\nalgorithm="ZSTD"\nalgorithm="ZLIB"', b'[compression]\nalgorithm=1',
                   b'[compression]\nalgorithm="ZSTD', b'[compression]\nalgorithm="ZSTD"\n\xff',
                   b'[compression]\nalgorithm="ZSTD"\n[compression]\nlight_opt=false']
        for raw in invalid:
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                normalize_krypton_config(raw)

    def test_input_size_is_strictly_bounded(self):
        prefix = b'[compression]\nalgorithm="ZSTD"\n#'
        raw = prefix + b'x' * (MAX_CONFIG_BYTES - len(prefix))
        self.assertEqual(len(normalize_krypton_config(raw)), MAX_CONFIG_BYTES)
        with self.assertRaises(ValueError):
            normalize_krypton_config(raw + b'x')


class CompressionExportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.source = self.root / 'source'
        self.source.mkdir()
        self.analysis = {'name':'Krypton Fixture', 'version':'1', 'minecraft':'1.20.1', 'loader_kind':'forge',
                         'loader_version':'47.4.13', 'java_major':17, 'source_kind':'client',
                         'root_relative':'.', 'content_relative':'.', 'references':[], 'downloads':[]}
        # Exercise the real selector registry without depending on locally
        # deployed JARs, which are deliberately absent from the public repo.
        registry = self.root / 'client-selectors'
        registry.mkdir()
        selector = registry / 'mc-world-selector-client-forge-1.20.1-fixture.jar'
        with zipfile.ZipFile(selector, 'w') as archive:
            archive.writestr(components.MARKER, json.dumps({
                'component':components.COMPONENT, 'protocol':1,
                'minecraft':'1.20.1', 'loader':'forge', 'version':'fixture'}))
        (registry/'catalog.json').write_text(json.dumps({'schema':1, 'components':[{
            'minecraft':'1.20.1', 'loader':'forge', 'filename':selector.name,
            'sha256':hashlib.sha256(selector.read_bytes()).hexdigest()}]}), 'utf-8')
        self.enterContext(mock.patch.object(components, 'ROOT', registry))

    def file(self, name, data):
        path = self.source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def mod(self, name='optimization.jar', metadata=b'[[mods]]\nmodId="krypton_fnp"\nversion="0.2.30"\n'):
        path = self.source / 'mods' / name
        path.parent.mkdir(exist_ok=True)
        with zipfile.ZipFile(path, 'w') as archive:
            archive.writestr('META-INF/mods.toml', metadata)
            archive.writestr('example.class', b'unchanged bytecode')
        return path

    def export(self):
        return build_client_export(self.analysis, self.source, self.root/'client.zip', self.root/'cache', lambda _: None)

    def test_real_client_zip_contains_one_normalized_override_and_preserves_originals(self):
        raw = b'\xef\xbb\xbf[compression]\r\nalgorithm="ZSTD" # chosen\r\nzstd_level=5\r\nlight_opt=true\r\n'
        config = self.file(KRYPTON_CONFIG, raw)
        mod = self.mod()
        memory = self.file('config/memory.toml', b'heap=6144\n')
        before = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in (config, mod, memory)}
        result = self.export()
        with zipfile.ZipFile(result['path']) as archive:
            key = 'overrides/' + KRYPTON_CONFIG
            self.assertEqual(archive.namelist().count(key), 1)
            self.assertEqual(archive.read(key), raw.replace(b'ZSTD', b'ZLIB'))
            self.assertEqual(archive.read('overrides/mods/optimization.jar'), mod.read_bytes())
            self.assertEqual(archive.read('overrides/config/memory.toml'), memory.read_bytes())
            self.assertTrue(any('mc-world-selector-client' in name for name in archive.namelist()))
            self.assertIn('ZLIB', archive.read('overrides/README_导入说明.txt').decode())
        self.assertIn('Krypton', ''.join(result['warnings']))
        self.assertEqual(before, {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in before})

    def test_verified_mod_without_config_gets_generated_minimal_zlib_config_only(self):
        mod = self.mod('not-named-krypton.jar')
        self.assertTrue(has_krypton({'mods/not-named-krypton.jar':mod}))
        result = self.export()
        with zipfile.ZipFile(result['path']) as archive:
            self.assertEqual(archive.read('overrides/'+KRYPTON_CONFIG), b'[compression]\nalgorithm = "ZLIB"\n')
        self.assertFalse((self.source/KRYPTON_CONFIG).exists())

    def test_names_invalid_metadata_and_nonmod_archives_never_trigger_generation(self):
        for index, metadata in enumerate((b'[[mods]]\nmodId="other"', b'not TOML', b'x="' + b'a'*MAX_CONFIG_BYTES + b'"')):
            mod = self.mod(f'Krypton-{index}.jar', metadata)
            self.assertFalse(has_krypton({'mods/'+mod.name:mod}))
        bad = self.file('mods/Krypton-broken.jar', b'not a zip')
        self.assertFalse(has_krypton({'mods/'+bad.name:bad}))
        verified = self.mod('outside.jar')
        self.assertFalse(has_krypton({'config/outside.jar':verified}))
        verified.unlink()
        result = self.export()
        with zipfile.ZipFile(result['path']) as archive:
            self.assertNotIn('overrides/'+KRYPTON_CONFIG, archive.namelist())

    def test_unsupported_profile_keeps_config_and_does_not_create_selector(self):
        raw = b'[compression]\nalgorithm="ZSTD"\n'
        self.file(KRYPTON_CONFIG, raw)
        self.analysis.update(minecraft='1.16.5', loader_version='36.2.42')
        result = self.export()
        with zipfile.ZipFile(result['path']) as archive:
            self.assertEqual(archive.read('overrides/'+KRYPTON_CONFIG), raw)
            self.assertFalse(any('mc-world-selector-client' in name for name in archive.namelist()))
        self.assertNotIn('Krypton', ''.join(result['warnings']))

    def test_unsafe_existing_config_fails_without_creating_output_or_touching_source(self):
        path = self.file(KRYPTON_CONFIG, b'[compression]\nalgorithm="UNSUPPORTED"\n')
        before = path.read_bytes()
        with self.assertRaises(PackError):
            self.export()
        self.assertEqual(path.read_bytes(), before)
        self.assertFalse((self.root/'client.zip').exists())

    def test_server_export_does_not_normalize_compression(self):
        raw = b'[compression]\nalgorithm="ZSTD"\nlight_opt=false\n'
        self.file(KRYPTON_CONFIG, raw)
        self.file('server.jar', b'fixture')
        result = build_server_export(self.analysis, self.source, {'arguments':['-jar','server.jar']}, self.root/'server.zip', lambda _: None)
        with zipfile.ZipFile(result['path']) as archive:
            self.assertEqual(archive.read(KRYPTON_CONFIG), raw)


if __name__ == '__main__':
    unittest.main()
