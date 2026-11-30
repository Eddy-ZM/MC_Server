"""Synthetic JAR metadata only; no real servers, downloads or production files."""
from pathlib import Path
import hashlib
import json
import tempfile
import unittest
from unittest import mock
import zipfile

import gateway_legacy_support as support
from gateway_legacy_support import MIXIN, TWEAKER, LegacySupportError, missing_mixin_artifact, supplement_launch


class LegacySupportTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='gateway-legacy-support-'))).resolve()
        (self.root / 'mods').mkdir()
        self.jar(self.root / 'forge.jar', {'META-INF/MANIFEST.MF': b'Manifest-Version: 1.0\r\n\r\n'})
        self.entry = {'cwd': str(self.root)}
        self.facts = {'loader': 'forge', 'minecraft': '1.7.10', 'args': ['-jar', 'forge.jar']}

    def jar(self, path, files):
        path.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(path, 'w') as archive:
            for name, raw in files.items():
                archive.writestr(name, raw)

    def test_missing_bungeeforge_dependency_is_pinned_to_correct_version(self):
        for minecraft in ('1.7.10', '1.12.2'):
            facts = dict(self.facts, minecraft=minecraft)
            value = missing_mixin_artifact(self.entry, facts)
            self.assertEqual(value, MIXIN[minecraft])
            value['sha256'] = 'modified caller'
            self.assertNotEqual(value, MIXIN[minecraft])

    def test_bridge_declaring_tweaker_without_its_class_does_not_suppress_support(self):
        self.jar(self.root / 'mods/bungeeforge.jar', {'META-INF/MANIFEST.MF':
            b'Manifest-Version: 1.0\nTweakClass: org.spongepowered.asm.launch.MixinTweaker\n\n'})
        self.assertIsNotNone(missing_mixin_artifact(self.entry, self.facts))

    def test_existing_coremod_or_tweaker_bootstrap_is_preserved_without_old_dependency(self):
        for header in ('FMLCorePlugin: example.Bootstrap', 'TweakClass: org.spongepowered.asm.launch.MixinTweaker'):
            with self.subTest(header=header):
                self.jar(self.root / 'mods/already-installed.jar', {TWEAKER: b'fixture',
                    'META-INF/MANIFEST.MF': ('Manifest-Version: 1.0\r\n' + header + '\r\n\r\n').encode()})
                self.assertIsNone(missing_mixin_artifact(self.entry, self.facts))

    def test_version_specific_mod_folder_can_provide_bootstrap(self):
        self.jar(self.root / 'mods/1.7.10/mixin.jar', {TWEAKER: b'fixture',
            'META-INF/MANIFEST.MF': b'Manifest-Version: 1.0\nFMLCorePlugin: example.Bootstrap\n\n'})
        self.assertIsNone(missing_mixin_artifact(self.entry, self.facts))

    def test_unloaded_plain_library_in_mods_is_not_mistaken_for_bootstrap(self):
        self.jar(self.root / 'mods/plain-library.jar', {TWEAKER: b'fixture',
            'META-INF/MANIFEST.MF': b'Manifest-Version: 1.0\n\n'})
        self.assertIsNotNone(missing_mixin_artifact(self.entry, self.facts))

    def test_manifest_classpath_dependency_is_recognized_with_folded_headers(self):
        self.jar(self.root / 'libraries/mixin.jar', {TWEAKER: b'fixture'})
        self.jar(self.root / 'forge.jar', {'META-INF/MANIFEST.MF':
            b'Manifest-Version: 1.0\r\nClass-Path: libraries/mi\r\n xin.jar\r\n\r\n'})
        self.assertIsNone(missing_mixin_artifact(self.entry, self.facts))

    def test_manifest_cannot_read_external_libraries(self):
        self.jar(self.root / 'forge.jar', {'META-INF/MANIFEST.MF':
            b'Manifest-Version: 1.0\nClass-Path: ../private.jar\n\n'})
        with self.assertRaises(LegacySupportError):
            missing_mixin_artifact(self.entry, self.facts)

    def test_unrelated_modern_runtime_is_untouched(self):
        for change in ({'minecraft': '1.20.1'}, {'loader': 'fabric'}):
            self.assertIsNone(missing_mixin_artifact(self.entry, dict(self.facts, **change)))

    def test_launch_adds_relative_classpath_preserving_correct_legacy_main(self):
        for minecraft, main in (('1.7.10', 'cpw.mods.fml.relauncher.ServerLaunchWrapper'),
                                ('1.12.2', 'net.minecraftforge.fml.relauncher.ServerLaunchWrapper')):
            launch = {'kind': 'forge', 'minecraft': minecraft, 'args': ['-jar', 'forge.jar'], 'java': 'unchanged'}
            result = supplement_launch(launch, [MIXIN[minecraft]])
            self.assertEqual(result['args'], ['-cp', 'mods/' + MIXIN[minecraft]['filename'] + ';forge.jar', main])
            self.assertEqual(launch['args'], ['-jar', 'forge.jar'])
            self.assertEqual(result['java'], 'unchanged')

    def test_launch_needs_exact_verified_dependency(self):
        launch = {'kind': 'forge', 'minecraft': '1.7.10', 'args': ['-jar', 'forge.jar']}
        self.assertEqual(supplement_launch(launch, [])['args'], launch['args'])
        self.assertEqual(supplement_launch(launch, [dict(MIXIN['1.7.10'], sha256='0' * 64)])['args'], launch['args'])

    def test_launch_refuses_ambiguous_or_external_target(self):
        for args in (['-jar', 'x.jar', '--extra'], ['-jar', '../forge.jar'], ['-jar', 'a;b.jar']):
            with self.assertRaises(LegacySupportError):
                supplement_launch({'kind': 'forge', 'minecraft': '1.7.10', 'args': args}, [MIXIN['1.7.10']])


class PowerLoss(BaseException):
    pass


class PreparedUpgradeTests(unittest.TestCase):
    def setUp(self):
        import gateway_instances as instances
        from test_gateway_instances import GatewayInstanceTests
        self.instances = instances
        self.fixture = GatewayInstanceTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.root, self.target = self.fixture.root, self.fixture.target
        self.fixture.components.update(adapter_id='forge-legacy-1.7.10', forwarding='legacy', backend_files={},
            facts={'minecraft': '1.7.10', 'loader': 'forge', 'loader_version': '10.13.4.1614'})
        jar = self.fixture.source / 'forge-1.7.10-10.13.4.1614.jar'
        with zipfile.ZipFile(jar, 'w') as archive:
            archive.writestr('META-INF/MANIFEST.MF', 'Manifest-Version: 1.0\nMain-Class: cpw.mods.fml.relauncher.ServerLaunchWrapper\n\n')
        self.manifest = self.fixture.prepare()
        self.old_raw = instances._json(self.manifest)
        self.old_sha = hashlib.sha256(self.old_raw).hexdigest()
        self.source = self.root / 'mixin-fixture.jar'
        with zipfile.ZipFile(self.source, 'w') as archive:
            archive.writestr('META-INF/MANIFEST.MF', 'Manifest-Version: 1.0\n\n')
            archive.writestr(TWEAKER, b'not executed fixture')
        checksum = hashlib.sha256(self.source.read_bytes()).hexdigest()
        patch = mock.patch.dict(MIXIN['1.7.10'], sha256=checksum)
        patch.start()
        self.addCleanup(patch.stop)
        self.artifact = dict(MIXIN['1.7.10'], path=str(self.source))
        self.relative_jar = 'mods/' + self.artifact['filename']
        self.destinations = [self.target / 'base-runtime' / self.relative_jar,
            *(Path(value['cwd']) / self.relative_jar for value in self.manifest['instances'].values())]
        self.protected = {path: path.read_bytes() for path in self.target.rglob('*') if path.is_file() and
            (path.suffix == '.properties' or path.name in {'level.dat', 'ops.json', 'whitelist.json'} or 'playerdata' in path.parts)}
        self.original = self.fixture.snapshot_files(self.fixture.source)

    def upgrade(self, **options):
        return support.upgrade_prepared_group(self.manifest, self.artifact,
            guard=options.get('guard', lambda: True), commit=options.get('commit', lambda new: None))

    def assert_preserved(self):
        self.assertEqual(self.fixture.snapshot_files(self.fixture.source), self.original)
        self.assertEqual({path: path.read_bytes() for path in self.protected}, self.protected)

    def interrupt_after_manifest(self):
        replace = self.instances._replace
        def interrupted(path, value, expected):
            result = replace(path, value, expected)
            if Path(path) == self.target / 'gateway-group.json':
                raise PowerLoss()
            return result
        with mock.patch.object(self.instances, '_replace', side_effect=interrupted), self.assertRaises(PowerLoss):
            self.upgrade()

    def test_upgrade_preserves_all_worlds_configs_and_jvm_arguments(self):
        committed = []
        new = self.upgrade(commit=lambda value: committed.append(value))
        self.assertEqual(committed, [new])
        self.instances.validate_prepared_group(new, verify_files=True)
        self.instances._verify_base(new)
        for old, updated in zip(self.manifest['instances'].values(), new['instances'].values()):
            self.assertEqual(updated['args'][:4], old['args'][:4])
            self.assertEqual(updated['args'][-4:], [*new['launch_plan']['args'], 'nogui'])
            self.assertEqual(updated['launch_integrity'][self.relative_jar], self.artifact['sha256'])
            for key in ('port', 'rcon_port', 'rcon_password', 'java', 'source_world_id'):
                self.assertEqual(updated[key], old[key])
        self.assertTrue(all(path.read_bytes() == self.source.read_bytes() for path in self.destinations))
        self.assertFalse((self.target / support.UPGRADE_JOURNAL).exists())
        backup = self.target / support.UPGRADE_BACKUPS / (self.old_sha + '.json')
        self.assertEqual(backup.read_bytes(), self.old_raw)
        self.assert_preserved()

    def test_upgrade_refuses_running_group_before_any_file_write(self):
        before = self.fixture.snapshot_files(self.target)
        with self.assertRaises(LegacySupportError):
            self.upgrade(guard=lambda: False)
        self.assertEqual(self.fixture.snapshot_files(self.target), before)

    def test_wrong_download_hash_does_not_add_or_change_files(self):
        before = self.fixture.snapshot_files(self.target)
        self.source.write_bytes(b'changed after verified fetch')
        with self.assertRaises(LegacySupportError):
            self.upgrade()
        self.assertEqual(self.fixture.snapshot_files(self.target), before)

    def test_conflicting_mod_is_never_overwritten_and_no_partial_transaction_begins(self):
        conflict = self.destinations[-1]
        conflict.write_bytes(b'owner-installed different dependency')
        before = self.fixture.snapshot_files(self.target)
        with self.assertRaises(LegacySupportError):
            self.upgrade()
        self.assertEqual(self.fixture.snapshot_files(self.target), before)

    def test_callback_failure_restores_old_manifest_and_only_new_files(self):
        preexisting = self.destinations[-1]
        preexisting.write_bytes(self.source.read_bytes())
        def failed_commit(value):
            raise OSError('fixture state persistence failure')
        with self.assertRaises(OSError):
            self.upgrade(commit=failed_commit)
        self.assertEqual((self.target / 'gateway-group.json').read_bytes(), self.old_raw)
        self.assertTrue(preexisting.exists())
        self.assertTrue(all(not path.exists() for path in self.destinations[:-1]))
        self.assertFalse((self.target / support.UPGRADE_JOURNAL).exists())
        self.assert_preserved()

    def test_upgrade_is_idempotent_after_success(self):
        new = self.upgrade()
        commit = mock.Mock()
        before = self.fixture.snapshot_files(self.target)
        again = support.upgrade_prepared_group(new, self.artifact, guard=lambda: True, commit=commit)
        self.assertEqual(again, new)
        self.assertEqual(self.fixture.snapshot_files(self.target), before)
        commit.assert_not_called()

    def test_crash_before_manager_commit_rolls_back_from_durable_old_hash(self):
        self.interrupt_after_manifest()
        self.assertTrue((self.target / support.UPGRADE_JOURNAL).exists())
        self.assertNotEqual((self.target / 'gateway-group.json').read_bytes(), self.old_raw)
        restored = support.recover_prepared_upgrade(self.target, self.old_sha, guard=lambda: True)
        self.assertEqual(restored, self.manifest)
        self.assertEqual((self.target / 'gateway-group.json').read_bytes(), self.old_raw)
        self.assertTrue(all(not path.exists() for path in self.destinations))
        self.assert_preserved()

    def test_crash_after_manager_commit_finishes_from_durable_new_hash(self):
        state = {}
        def interrupted_commit(new):
            state['sha'] = hashlib.sha256(self.instances._json(new)).hexdigest()
            raise PowerLoss()
        with self.assertRaises(PowerLoss):
            self.upgrade(commit=interrupted_commit)
        new_raw = (self.target / 'gateway-group.json').read_bytes()
        restored = support.recover_prepared_upgrade(self.target, state['sha'], guard=lambda: True)
        self.assertEqual(self.instances._json(restored), new_raw)
        self.assertTrue(all(path.exists() for path in self.destinations))
        self.assertFalse((self.target / support.UPGRADE_JOURNAL).exists())
        self.assert_preserved()

    def test_recovery_refuses_changed_added_jar_without_deleting_anything(self):
        self.interrupt_after_manifest()
        self.destinations[-1].write_bytes(b'manual modification')
        before = self.fixture.snapshot_files(self.target)
        with self.assertRaises(LegacySupportError):
            support.recover_prepared_upgrade(self.target, self.old_sha, guard=lambda: True)
        self.assertEqual(self.fixture.snapshot_files(self.target), before)

    def test_recovery_refuses_changed_manifest_and_unknown_manager_hash(self):
        self.interrupt_after_manifest()
        before = self.fixture.snapshot_files(self.target)
        with self.assertRaises(LegacySupportError):
            support.recover_prepared_upgrade(self.target, '0' * 64, guard=lambda: True)
        self.assertEqual(self.fixture.snapshot_files(self.target), before)
        (self.target / 'gateway-group.json').write_bytes(b'owner changed metadata')
        before = self.fixture.snapshot_files(self.target)
        with self.assertRaises(LegacySupportError):
            support.recover_prepared_upgrade(self.target, self.old_sha, guard=lambda: True)
        self.assertEqual(self.fixture.snapshot_files(self.target), before)

    def test_recovery_waits_when_group_is_running(self):
        self.interrupt_after_manifest()
        before = self.fixture.snapshot_files(self.target)
        with self.assertRaises(LegacySupportError):
            support.recover_prepared_upgrade(self.target, self.old_sha, guard=lambda: False)
        self.assertEqual(self.fixture.snapshot_files(self.target), before)

    def test_existing_runtime_integrity_failure_refuses_repair_before_writes(self):
        (self.target / 'base-runtime/mods/content.jar').write_bytes(b'manual runtime modification')
        before = self.fixture.snapshot_files(self.target)
        with self.assertRaises(self.instances.InstanceError):
            self.upgrade()
        self.assertEqual(self.fixture.snapshot_files(self.target), before)

    def generic_artifact(self):
        return {'filename': 'verified-dependency.jar', 'path': str(self.source),
                'sha256': hashlib.sha256(self.source.read_bytes()).hexdigest()}

    def test_generic_dependency_keeps_modern_launch_args_and_authentication_unchanged(self):
        from test_gateway_instances import GatewayInstanceTests
        fixture = GatewayInstanceTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        old = fixture.prepare()
        committed = []
        new = support.install_prepared_dependency(old, self.generic_artifact(), guard=lambda: True,
            commit=lambda value: committed.append(value))
        self.assertEqual(committed, [new])
        self.assertEqual(new['launch_plan'], old['launch_plan'])
        for identifier, instance in old['instances'].items():
            self.assertEqual(new['instances'][identifier]['args'], instance['args'])
            self.assertEqual(new['instances'][identifier]['rcon_password'], instance['rcon_password'])
            self.assertEqual((Path(instance['cwd']) / 'mods/verified-dependency.jar').read_bytes(), self.source.read_bytes())
        self.instances.validate_prepared_group(new, verify_files=True)
        self.instances._verify_base(new)
        self.assertEqual(fixture.snapshot_files(fixture.source), fixture.original)

    def test_generic_dependency_refuses_unverified_hash_and_external_filename(self):
        before = self.fixture.snapshot_files(self.target)
        for change in ({'sha256': '0' * 64}, {'filename': '../outside.jar'}, {'filename': '.hidden.jar'}):
            with self.assertRaises(LegacySupportError):
                support.install_prepared_dependency(self.manifest, dict(self.generic_artifact(), **change),
                    guard=lambda: True, commit=lambda new: None)
            self.assertEqual(self.fixture.snapshot_files(self.target), before)

    def test_generic_dependency_callback_failure_rolls_back_without_changing_args_or_worlds(self):
        artifact = self.generic_artifact()
        with self.assertRaises(OSError):
            support.install_prepared_dependency(self.manifest, artifact, guard=lambda: True,
                commit=lambda new: (_ for _ in ()).throw(OSError('fixture commit failure')))
        self.assertEqual((self.target / 'gateway-group.json').read_bytes(), self.old_raw)
        self.assertFalse((self.target / 'base-runtime/mods/verified-dependency.jar').exists())
        self.assertTrue(all(not (Path(value['cwd']) / 'mods/verified-dependency.jar').exists()
            for value in self.manifest['instances'].values()))
        self.assert_preserved()

    def test_generic_dependency_recovery_after_commit_preserves_launch_plan(self):
        state = {}
        def interrupted_commit(new):
            state['sha'] = hashlib.sha256(self.instances._json(new)).hexdigest()
            raise PowerLoss()
        with self.assertRaises(PowerLoss):
            support.install_prepared_dependency(self.manifest, self.generic_artifact(), guard=lambda: True,
                commit=interrupted_commit)
        new = support.recover_prepared_upgrade(self.target, state['sha'], guard=lambda: True)
        self.assertEqual(new['launch_plan'], self.manifest['launch_plan'])
        for identifier, instance in self.manifest['instances'].items():
            self.assertEqual(new['instances'][identifier]['args'], instance['args'])
        self.assert_preserved()

    def test_generic_dependency_recovery_before_commit_removes_only_new_jar(self):
        replace = self.instances._replace
        def interrupted(path, raw, expected):
            result = replace(path, raw, expected)
            if Path(path) == self.target / 'gateway-group.json':
                raise PowerLoss()
            return result
        with mock.patch.object(self.instances, '_replace', side_effect=interrupted), self.assertRaises(PowerLoss):
            support.install_prepared_dependency(self.manifest, self.generic_artifact(), guard=lambda: True,
                commit=lambda new: None)
        restored = support.recover_prepared_upgrade(self.target, self.old_sha, guard=lambda: True)
        self.assertEqual(restored, self.manifest)
        self.assertFalse((self.target / 'base-runtime/mods/verified-dependency.jar').exists())
        self.assert_preserved()

    def test_generic_dependency_idempotence_does_not_recommit(self):
        artifact = self.generic_artifact()
        new = support.install_prepared_dependency(self.manifest, artifact, guard=lambda: True, commit=lambda value: None)
        before = self.fixture.snapshot_files(self.target)
        commit = mock.Mock()
        self.assertEqual(support.install_prepared_dependency(new, artifact, guard=lambda: True, commit=commit), new)
        commit.assert_not_called()
        self.assertEqual(self.fixture.snapshot_files(self.target), before)

    def test_generic_dependency_requires_all_instances_stopped(self):
        before = self.fixture.snapshot_files(self.target)
        with self.assertRaises(LegacySupportError):
            support.install_prepared_dependency(self.manifest, self.generic_artifact(), guard=lambda: False,
                commit=lambda new: None)
        self.assertEqual(self.fixture.snapshot_files(self.target), before)


if __name__ == '__main__':
    unittest.main()
