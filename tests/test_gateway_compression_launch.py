"""Copied backends select the proxy codec without changing protected source data."""
from pathlib import Path
import unittest
import zipfile
from unittest import mock

import gateway_instances as instances
from gateway_compression import KRYPTON_CONFIG
import test_gateway_instances as fixtures


class GatewayCompressionLaunchTests(unittest.TestCase):
    def setUp(self):
        fixture=fixtures.GatewayInstanceTests();fixture.setUp();self.addCleanup(fixture.doCleanups)
        self.fixture=fixture
        with zipfile.ZipFile(fixture.source/'mods'/'arbitrary-network-name.jar','w') as archive:
            archive.writestr('META-INF/mods.toml','[[mods]]\nmodId="krypton_fnp"\nversion="0.2.30"\n')
        self.original=b'# keep\r\n[compression]\r\nalgorithm = "ZSTD" # codec\r\nzstd_level = 12\r\n[light_opt]\r\nenabled=true\r\n'

    def prepare(self, *, config=True):
        if config:(self.fixture.source/KRYPTON_CONFIG).write_bytes(self.original)
        return self.fixture.prepare()

    def test_launch_normalizes_only_copy_and_keeps_original_base_and_integrity(self):
        manifest=self.prepare();spawn=mock.Mock()
        instances.launch_instance(manifest,'1',popen=spawn)
        path=Path(manifest['instances']['1']['cwd'])/KRYPTON_CONFIG
        self.assertEqual(path.read_bytes(),self.original.replace(b'"ZSTD"',b'"ZLIB"'))
        self.assertEqual((self.fixture.source/KRYPTON_CONFIG).read_bytes(),self.original)
        self.assertEqual((self.fixture.target/'base-runtime'/KRYPTON_CONFIG).read_bytes(),self.original)
        instances.validate_prepared_group(manifest,verify_files=True)
        spawn.assert_called_once()

    def test_missing_config_is_created_only_for_metadata_confirmed_mod(self):
        manifest=self.prepare(config=False);spawn=mock.Mock()
        instances.launch_instance(manifest,'1',popen=spawn)
        path=Path(manifest['instances']['1']['cwd'])/KRYPTON_CONFIG
        self.assertEqual(path.read_bytes(),b'[compression]\nalgorithm="ZLIB"\n')
        self.assertFalse((self.fixture.source/KRYPTON_CONFIG).exists())
        self.assertFalse((self.fixture.target/'base-runtime'/KRYPTON_CONFIG).exists())
        instances.validate_prepared_group(manifest,verify_files=True)

    def test_protected_config_is_never_rebaselined_to_enable_launch(self):
        manifest=self.prepare();instance=manifest['instances']['1'];path=Path(instance['cwd'])/KRYPTON_CONFIG
        checksum=instances._digest(path);instance['launch_integrity'][KRYPTON_CONFIG]=checksum
        spawn=mock.Mock()
        with self.assertRaises(instances.InstanceError):instances.launch_instance(manifest,'1',popen=spawn)
        spawn.assert_not_called()
        self.assertEqual(path.read_bytes(),self.original)
        self.assertEqual(instance['launch_integrity'][KRYPTON_CONFIG],checksum)

    def test_failed_runtime_integrity_cannot_mutate_even_unpinned_config(self):
        manifest=self.prepare();instance=manifest['instances']['1'];path=Path(instance['cwd'])/KRYPTON_CONFIG
        (Path(instance['cwd'])/'mods'/'bridge.jar').write_bytes(b'tampered')
        with self.assertRaises(instances.InstanceError):instances.launch_instance(manifest,'1',popen=mock.Mock())
        self.assertEqual(path.read_bytes(),self.original)


if __name__=='__main__':unittest.main()
