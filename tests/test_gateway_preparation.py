"""Real component-to-instance contracts for every supported loader profile.

Only downloaded artifacts are replaced by local checksum-verified fixtures.
Planning, conversion, copied-runtime validation and preparation remain real.
"""
import copy
import hashlib
import json
from pathlib import Path
import unittest
from unittest import mock
import zipfile

import gateway_components as components
import gateway_instances as instances
import test_gateway_components as runtime_fixtures
from world_store import WorldStore


class GatewayPreparationTests(unittest.TestCase):
    def make_inputs(self, minecraft, loader, version):
        runtime = runtime_fixtures.RuntimeTests()
        runtime.setUp()
        self.addCleanup(runtime.doCleanups)
        client = runtime.install(minecraft, loader, version)
        entry = dict(runtime.entry, name='Temporary integration pack')
        source = runtime.server
        (source / 'run.bat').write_bytes(b'@echo Never execute this fixture\r\n')
        (source / 'server.properties').write_text(
            'online-mode=true\nwhite-list=true\nserver-port=25565\nlevel-name=world\n', 'utf-8')
        (source / 'eula.txt').write_text('eula=true\n', 'ascii')
        (source / 'whitelist.json').write_text('[]', 'ascii')
        (source / 'ops.json').write_text('[]', 'ascii')
        (source / 'world').mkdir()
        (source / 'world' / 'level.dat').write_bytes(b'original saved progress')
        (source / 'world' / 'playerdata').mkdir()
        (source / 'world' / 'playerdata' / 'example.dat').write_bytes(b'original player progress')
        (source / 'mods' / 'content.jar').write_bytes(b'original content not executed')
        # The launch inspector validates legacy JAR Main-Class metadata, unlike
        # the planner which needs only the installed fixed filename/version.
        if loader == 'forge' and minecraft != '1.20.1':
            jar = next(source.glob('forge-*.jar'))
            with zipfile.ZipFile(jar, 'w') as archive:
                archive.writestr('META-INF/MANIFEST.MF',
                    'Manifest-Version: 1.0\nMain-Class: net.minecraftforge.server.ServerMain\n\n')
        java_major = 25 if minecraft == '26.1.2' else 21 if minecraft == '1.21.1' else 17 if minecraft in {'1.20.1', '1.19.2'} else 8
        (runtime.java.parent.parent / 'release').write_text(
            'JAVA_VERSION="' + ('1.8.0_492' if java_major == 8 else str(java_major) + '.0.3') + '"\n', 'ascii')
        # Establish stable world numbers before taking the preservation snapshot.
        WorldStore(entry).snapshot()
        plan = components.plan_components(entry, client)
        self.assertEqual(plan['status'], 'candidate', plan.get('reasons'))
        artifact_root = runtime.root / 'verified-artifact-fixtures'
        artifact_root.mkdir()
        artifacts = []
        for item in plan['artifacts']:
            path = artifact_root / item['filename']
            with zipfile.ZipFile(path, 'w') as archive:
                archive.writestr('META-INF/MANIFEST.MF', 'Manifest-Version: 1.0\n')
                archive.writestr('fixture-role.txt', item['role'])
            artifacts.append(dict(item, path=str(path), sha256=hashlib.sha256(path.read_bytes()).hexdigest()))
        provisioned = dict(plan, status='provisioned', artifacts=artifacts)
        converted = components.instance_components(plan, provisioned, 'a' * 64)
        catalog = instances.read_source_catalog(entry)
        ports = {'lobby': 32000, 'worlds': {'1': 32001}, 'reserved': [25565, 25585]}
        return runtime, entry, plan, converted, catalog, ports

    @staticmethod
    def snapshot(root):
        return {path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                for path in root.rglob('*') if path.is_file()}

    def assert_profile_prepares(self, minecraft, loader, version):
        runtime, entry, plan, converted, catalog, ports = self.make_inputs(minecraft, loader, version)
        original = self.snapshot(runtime.server)
        target = runtime.root / 'gateways' / entry['id']
        with mock.patch.object(components.subprocess, 'Popen', side_effect=AssertionError('Java must not execute')) as spawn:
            manifest = instances.prepare_group(entry, catalog, target, converted, ports, guard=lambda: True)
        spawn.assert_not_called()
        self.assertEqual(manifest['status'], 'prepared')
        self.assertEqual(manifest['adapter_id'], plan['adapter_id'])
        self.assertEqual(manifest['forwarding'], plan['forwarding'])
        self.assertEqual(manifest['launch_plan']['args'], plan['launch_plan']['args'])
        self.assertEqual(self.snapshot(runtime.server), original)
        self.assertTrue(instances.source_matches(manifest, entry))
        self.assertEqual(instances.load_manifest(target), manifest)
        self.assertEqual(set(manifest['instances']), {'lobby', '1'})
        self.assertEqual((target / 'instances/world-1/world/level.dat').read_bytes(), b'original saved progress')
        for identifier, profile in manifest['instances'].items():
            cwd = Path(profile['cwd'])
            values = instances.property_values((cwd / 'server.properties').read_bytes())
            self.assertEqual(values['server-ip'], '127.0.0.1')
            self.assertEqual(values['online-mode'], 'false')
            self.assertEqual(values['white-list'], 'true')
            self.assertEqual(int(values['rcon.port']), profile['port'] + 20)
            self.assertEqual(profile['java'], plan['launch_plan']['java'])
            for artifact in converted['backend_mods']:
                self.assertEqual(hashlib.sha256((cwd / 'mods' / artifact['filename']).read_bytes()).hexdigest(), artifact['sha256'])
            for relative, value in converted['backend_files'].items():
                self.assertEqual((cwd / relative).read_bytes(), value.encode('utf-8') if isinstance(value, str) else value)

    def test_forge_1710_factory_to_prepared_instance(self):
        self.assert_profile_prepares('1.7.10', 'forge', '10.13.4.1448')

    def test_forge_1122_factory_to_prepared_instance(self):
        self.assert_profile_prepares('1.12.2', 'forge', '14.23.5.2860')

    def test_forge_1201_factory_to_prepared_instance(self):
        self.assert_profile_prepares('1.20.1', 'forge', '47.4.13')

    def test_neoforge_1211_factory_to_prepared_instance(self):
        self.assert_profile_prepares('1.21.1', 'neoforge', '21.1.264')

    def test_neoforge_2612_factory_to_prepared_instance(self):
        self.assert_profile_prepares('26.1.2', 'neoforge', '26.1.2.116')

    def test_fabric_1192_factory_to_prepared_instance(self):
        self.assert_profile_prepares('1.19.2', 'fabric', '0.16.9')

    def test_adapter_ids_reject_path_traversal_and_empty_dot_segments(self):
        runtime, entry, plan, converted, catalog, ports = self.make_inputs('1.21.1', 'neoforge', '21.1.264')
        original = self.snapshot(runtime.server)
        target = runtime.root / 'gateways' / entry['id']
        invalid = ('', '.', '..', '../outside', 'neoforge..modern', '.neoforge', 'neoforge.',
                   'a/../b', 'a\\..\\b', 'forge-modern-1.20.1/../../escape', 'a' * 101)
        for adapter in invalid:
            with self.subTest(adapter=adapter):
                changed = copy.deepcopy(converted)
                changed['adapter_id'] = adapter
                self.assertRaises(instances.InstanceError, instances.prepare_group,
                                  entry, catalog, target, changed, ports, guard=lambda: True)
                self.assertFalse(target.exists())
        self.assertEqual(self.snapshot(runtime.server), original)


if __name__ == '__main__':
    unittest.main()
