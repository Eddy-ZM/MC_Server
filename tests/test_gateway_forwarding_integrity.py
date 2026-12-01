"""PCF first-boot rewrite regression; temporary files, never starts Java."""
import copy
import hashlib
from pathlib import Path
import unittest
from unittest import mock

import gateway_components as components
import gateway_instances as instances
import gateway_runtime_integrity as runtime
import test_gateway_instances as fixtures


class ForwardingIntegrityTests(unittest.TestCase):
    def setUp(self):
        self.fixture=fixtures.GatewayInstanceTests();self.fixture.setUp();self.addCleanup(self.fixture.doCleanups)
        self.jar=copy.deepcopy(components.PCF);artifact=self.fixture.components['backend_mods'][0]
        artifact['filename']=self.jar['filename'];self.jar['sha256']=artifact['sha256']
        self.enterContext(mock.patch.object(components,'PCF',self.jar))
        self.minimal=('[forwarding]\nenabled=true\nmode="MODERN"\nsecret="'+'a'*64+'"\napprovedProxyHosts=["127.0.0.1"]\n[crossStitch]\nenabled=true\n')
        self.fixture.components['backend_files']={runtime.PCF_CONFIG:self.minimal}
        (self.fixture.source/'mods/ruins_log.txt').write_bytes(b'initial log')
        self.manifest=self.fixture.prepare();self.instance=self.manifest['instances']['1']
        self.root=Path(self.manifest['group_root']);self.path=Path(self.instance['cwd'])/runtime.PCF_CONFIG
        self.expected=self.instance['launch_integrity'][runtime.PCF_CONFIG]
        self.original_manifest=(self.root/'gateway-group.json').read_bytes()
        self.generated=('version = 2.0\n\n# PCF automatically added its standard defaults.\n'
            '[debug]\nenabled = false\ndisabledMixins = []\n'
            '[advanced]\nmodernForwardingVersion = "NO_OVERRIDE"\n'+self.minimal+
            'forceWrapVanillaArguments = false\nforceWrappedArguments = []\n')
        self.path.write_text(self.generated,'utf-8')

    def matches(self):return runtime.runtime_file_matches(self.manifest,self.instance,runtime.PCF_CONFIG,self.expected)

    def test_first_boot_defaults_and_comments_pass_without_hash_or_runtime_rewrite(self):
        before=self.path.read_bytes();base=(self.root/'base-runtime'/runtime.PCF_CONFIG).read_bytes()
        self.assertNotEqual(hashlib.sha256(before).hexdigest(),self.expected)
        self.assertTrue(self.matches());instances.validate_prepared_group(self.manifest,verify_files=True)
        self.assertEqual(self.path.read_bytes(),before);self.assertEqual((self.root/'base-runtime'/runtime.PCF_CONFIG).read_bytes(),base)
        self.assertEqual((self.root/'gateway-group.json').read_bytes(),self.original_manifest)
        self.assertEqual(self.instance['launch_integrity'][runtime.PCF_CONFIG],self.expected)

    def test_whitespace_reordering_and_bom_do_not_change_forwarding_semantics(self):
        self.path.write_bytes(b'\xef\xbb\xbf'+self.generated.replace('enabled=true','enabled = true').encode())
        self.assertTrue(self.matches())

    def test_every_critical_auth_or_nondefault_addition_remains_rejected(self):
        changes=(('enabled=true','enabled=false'),('mode="MODERN"','mode="LEGACY"'),('a'*64,'b'*64),
            ('["127.0.0.1"]','[]'),('["127.0.0.1"]','["127.0.0.1","192.168.0.1"]'),
            ('[crossStitch]\nenabled=true','[crossStitch]\nenabled=false'),
            ('[debug]\nenabled = false','[debug]\nenabled = true'),('disabledMixins = []','disabledMixins = ["auth"]'),
            ('"NO_OVERRIDE"','"MODERN_DEFAULT"'),('version = 2.0','version = 3.0'),('version = 2.0','version = 2'),
            ('forceWrapVanillaArguments = false','forceWrapVanillaArguments = true'),('forceWrappedArguments = []','forceWrappedArguments = ["command"]'))
        for before,after in changes:
            with self.subTest(change=before):
                self.path.write_text(self.generated.replace(before,after,1),'utf-8')
                self.assertFalse(self.matches())
                with self.assertRaises(instances.InstanceError):instances.validate_prepared_group(self.manifest,verify_files=True)

    def test_unknown_keys_sections_wrong_types_and_duplicate_toml_are_rejected(self):
        samples=(self.generated+'unexpected=false\n',self.generated+'[unknown]\nx=false\n',
            self.generated.replace('disabledMixins = []','disabledMixins = []\nunknown = false'),
            self.generated.replace('enabled=true','enabled=1',1),self.generated.replace('enabled=true','enabled=true\nenabled=true',1),
            self.generated.replace('disabledMixins = []','disabledMixins = false'))
        for value in samples:
            with self.subTest(value=value[-60:]):self.path.write_text(value,'utf-8');self.assertFalse(self.matches())

    def test_malformed_utf8_and_oversized_toml_fail_closed(self):
        for value in (b'\xff',self.generated.encode()+b'#'*65537,b'[forwarding\n'):
            with self.subTest(size=len(value)):self.path.write_bytes(value);self.assertFalse(self.matches())

    def test_actual_fixed_bridge_jar_is_required(self):
        path=Path(self.instance['cwd'])/'mods'/self.jar['filename'];path.write_bytes(b'tampered bridge')
        self.assertFalse(self.matches())
        with self.assertRaises(instances.InstanceError):instances.validate_prepared_group(self.manifest,verify_files=True)

    def test_unknown_bridge_version_or_missing_manifest_pin_is_rejected(self):
        for mode in ('record','version'):
            with self.subTest(mode=mode):
                if mode=='record':self.instance['launch_integrity'].pop('mods/'+self.jar['filename'])
                else:
                    self.instance['launch_integrity']['mods/'+self.jar['filename']]=self.jar['sha256']
                    self.jar['filename']='proxy-compatible-forge-unknown.jar'
                self.assertFalse(self.matches())

    def test_modified_missing_or_unregistered_base_config_is_not_a_baseline(self):
        path=self.root/'base-runtime'/runtime.PCF_CONFIG;raw=path.read_bytes()
        path.write_bytes(raw+b'# changed baseline\n');self.assertFalse(self.matches())
        path.unlink();self.assertFalse(self.matches());path.write_bytes(raw)
        self.manifest['base_integrity'].pop(runtime.PCF_CONFIG);self.assertFalse(self.matches())

    def test_even_safe_semantics_with_different_secret_than_pinned_base_are_rejected(self):
        self.path.write_text(self.generated.replace('a'*64,'b'*64),'utf-8');self.assertFalse(self.matches())

    def test_explicit_argument_file_and_nonowned_config_never_get_semantic_exemption(self):
        self.instance['args'].append('@CONFIG/proxy-compatible-forge.toml');self.assertFalse(self.matches())
        self.instance['args'].pop();self.manifest['backend_config_paths']=[];self.assertFalse(self.matches())

    def test_other_config_paths_and_jars_retain_exact_byte_hashes(self):
        path=Path(self.instance['cwd'])/'config/other.toml';path.write_bytes(b'x=true\n');checksum=instances._digest(path)
        path.write_bytes(b'x = true\n')
        self.assertFalse(runtime.runtime_file_matches(self.manifest,self.instance,'config/other.toml',checksum))

    def test_runtime_log_migration_accepts_safe_config_but_keeps_its_original_hash(self):
        name='mods/ruins_log.txt'
        for instance in self.manifest['instances'].values():
            path=Path(instance['cwd'])/name;instance['launch_integrity'][name]=instances._digest(path);path.write_bytes(b'mutable log after successful boot')
        (self.root/'gateway-group.json').write_bytes(instances._json(self.manifest));committed=[]
        updated=runtime.upgrade_runtime_integrity(self.manifest,guard=lambda:True,commit=committed.append)
        self.assertEqual(updated['instances']['1']['launch_integrity'][runtime.PCF_CONFIG],self.expected)
        self.assertNotIn(name,updated['instances']['1']['launch_integrity']);self.assertEqual(len(committed),1)
        instances.validate_prepared_group(updated,verify_files=True)


if __name__=='__main__':unittest.main()
