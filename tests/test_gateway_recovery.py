"""Crash recovery and late-player safety on temporary packs; no Java is run."""
import hashlib
import json
from pathlib import Path
import threading
import unittest
from unittest import mock

import gateway_instances as instances
import gateway_manager as manager_module
import test_gateway_manager as fixtures
from gateway_manager import GatewayManager
from world_store import WorldStore


class PowerLoss(BaseException):
    """Bypass ordinary exception rollback, like a process disappearing."""


class GatewayRecoveryTests(unittest.TestCase):
    def test_legacy_1710_lobby_uses_supported_adventure_mode(self):
        case=self.case
        launch=dict(case.manifest['launch_plan'],minecraft='1.7.10')
        destination=case.root/'legacy-lobby'
        instances._make_instance(case.fixture.target/'base-runtime',destination,destination,'lobby',32400,
                                 launch,b'server-port=25565\n',1024)
        values=instances.property_values((destination/'server.properties').read_bytes())
        self.assertEqual(values['gamemode'],'2')
        self.assertEqual(values['force-gamemode'],'true')
        self.assertEqual(values['level-type'],'FLAT')
        self.assertFalse((destination/'world').exists())

    def setUp(self):
        self.case = fixtures.GatewayManagerTests()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.gateway = self.case.gateway
        self.group = self.case.group
        self.root = self.case.fixture.target
        self.manifest_path = self.root / 'gateway-group.json'
        self.proxy_path = self.root / 'proxy' / 'velocity.toml'
        self.original = self.case.fixture.snapshot_files(self.case.fixture.source)
        self.old_manifest = self.manifest_path.read_bytes()
        self.old_proxy = self.proxy_path.read_bytes()
        self.store = WorldStore(self.case.manifest['catalog_entry'])
        self.store.create('Third copied world')

    def restart(self):
        return GatewayManager(
            self.case.manager, self.case.shutdowns, threading.RLock(), self.case.base,
            runtime_root=self.case.root / 'gateways', state_root=self.case.root / 'state',
            components=self.case.component, clock=lambda: self.case.clock,
            port_check=lambda port: False)

    def assert_source_preserved(self):
        self.assertEqual(self.case.fixture.snapshot_files(self.case.fixture.source), self.original)
        self.assertEqual((self.root / 'instances/world-1/world/level.dat').read_bytes(), b'saved world')

    def assert_recovered(self, restored):
        self.assertIsNone(restored.error)
        group = restored.groups['first']
        self.assertFalse(group.get('sync_pending'))
        saved = json.loads(restored.path.read_bytes())['groups']['first']
        self.assertFalse(saved.get('sync_pending'))
        self.assertNotIn('sync_expected_sha256', saved)
        self.assertNotIn('sync_proxy_sha256', saved)
        self.assertEqual(group['manifest_sha256'], hashlib.sha256(self.manifest_path.read_bytes()).hexdigest())
        self.assertEqual(group['proxy']['config_sha256'], hashlib.sha256(self.proxy_path.read_bytes()).hexdigest())
        self.assertFalse((self.root / '.gateway-sync-pending.json').exists())
        self.assertEqual([world['id'] for world in self.store.snapshot()['worlds']], ['1', '2', '3'])
        self.assert_source_preserved()

    def interrupt_after_helper_commit(self):
        with mock.patch.object(self.gateway, '_refresh_proxy_servers', side_effect=PowerLoss):
            self.assertRaises(PowerLoss, self.gateway._sync, 'first')
        self.assertNotEqual(self.manifest_path.read_bytes(), self.old_manifest)
        self.assertEqual(self.proxy_path.read_bytes(), self.old_proxy)

    def test_restart_before_helper_journal_preserves_new_world(self):
        with mock.patch.object(instances, 'sync_group', side_effect=PowerLoss):
            self.assertRaises(PowerLoss, self.gateway._sync, 'first')
        self.assertEqual(self.manifest_path.read_bytes(), self.old_manifest)
        self.assert_recovered(self.restart())

    def test_restart_partial_helper_commit_restores_catalog_and_old_manifest(self):
        replace = instances._replace
        def interrupt(path, value, expected):
            if Path(path) == self.store.meta:
                raise PowerLoss()
            return replace(path, value, expected)
        with mock.patch.object(instances, '_replace', side_effect=interrupt):
            self.assertRaises(PowerLoss, self.gateway._sync, 'first')
        self.assertTrue((self.root / '.gateway-sync-pending.json').exists())
        self.assert_recovered(self.restart())
        self.assertEqual(self.manifest_path.read_bytes(), self.old_manifest)

    def test_restart_after_new_manifest_before_journal_removal_rolls_back_safely(self):
        replace = instances._replace
        journal = self.root / '.gateway-sync-pending.json'
        def interrupt(path, value, expected):
            if Path(path) == journal and value is None:
                raise PowerLoss()
            return replace(path, value, expected)
        with mock.patch.object(instances, '_replace', side_effect=interrupt):
            self.assertRaises(PowerLoss, self.gateway._sync, 'first')
        self.assertNotEqual(self.manifest_path.read_bytes(), self.old_manifest)
        self.assertTrue(journal.exists())
        self.assert_recovered(self.restart())
        self.assertEqual(self.manifest_path.read_bytes(), self.old_manifest)

    def test_restart_before_expected_hash_is_persisted_uses_helper_journal(self):
        save = self.gateway._save
        def interrupt():
            if self.group.get('sync_expected_sha256'):
                raise PowerLoss()
            return save()
        with mock.patch.object(self.gateway, '_save', side_effect=interrupt):
            self.assertRaises(PowerLoss, self.gateway._sync, 'first')
        self.assertNotEqual(self.manifest_path.read_bytes(), self.old_manifest)
        self.assertTrue((self.root / '.gateway-sync-pending.json').exists())
        self.assert_recovered(self.restart())
        self.assertEqual(self.manifest_path.read_bytes(), self.old_manifest)

    def test_restart_after_helper_commit_accepts_expected_manifest_and_updates_routes(self):
        self.interrupt_after_helper_commit()
        restored = self.restart()
        self.assert_recovered(restored)
        self.assertIn('3', restored._manifest('first')['instances'])
        self.assertIn(b'world-3 = "127.0.0.1:', self.proxy_path.read_bytes())

    def test_restart_after_proxy_write_accepts_expected_proxy_hash(self):
        replace = manager_module.replace
        def interrupt(path, value, expected):
            result = replace(path, value, expected)
            if Path(path) == self.proxy_path:
                raise PowerLoss()
            return result
        with mock.patch.object(manager_module, 'replace', side_effect=interrupt):
            self.assertRaises(PowerLoss, self.gateway._sync, 'first')
        self.assertNotEqual(self.proxy_path.read_bytes(), self.old_proxy)
        restored = self.restart()
        self.assert_recovered(restored)
        self.assertIn(b'world-3 = "127.0.0.1:', self.proxy_path.read_bytes())

    def test_restart_refuses_unexpected_manifest_without_overwriting_it(self):
        self.interrupt_after_helper_commit()
        changed = self.manifest_path.read_bytes() + b'\n '
        self.manifest_path.write_bytes(changed)
        restored = self.restart()
        self.assertIsNotNone(restored.error)
        self.assertEqual(self.manifest_path.read_bytes(), changed)
        self.assertEqual(self.proxy_path.read_bytes(), self.old_proxy)
        self.assert_source_preserved()

    def test_restart_refuses_unexpected_proxy_without_overwriting_it(self):
        self.interrupt_after_helper_commit()
        changed = self.proxy_path.read_bytes() + b'\n# unexpected manual modification\n'
        self.proxy_path.write_bytes(changed)
        restored = self.restart()
        self.assertIsNotNone(restored.error)
        self.assertEqual(self.proxy_path.read_bytes(), changed)
        self.assert_source_preserved()

    def test_pending_helper_journal_refuses_changed_metadata_and_preserves_all_files(self):
        replace = instances._replace
        def interrupt(path, value, expected):
            if Path(path) == self.store.meta:
                raise PowerLoss()
            return replace(path, value, expected)
        with mock.patch.object(instances, '_replace', side_effect=interrupt):
            self.assertRaises(PowerLoss, self.gateway._sync, 'first')
        self.store.meta.write_bytes(self.store.meta.read_bytes() + b'\n ')
        before = self.case.fixture.snapshot_files(self.root)
        restored = self.restart()
        self.assertIsNotNone(restored.error)
        self.assertEqual(self.case.fixture.snapshot_files(self.root), before)
        self.assert_source_preserved()

    def test_running_gateway_defers_pending_sync_without_touching_files(self):
        self.interrupt_after_helper_commit()
        before = self.case.fixture.snapshot_files(self.root)
        with mock.patch.object(GatewayManager, '_all_stopped', return_value=False), \
                mock.patch.object(instances, 'recover_group_sync') as recover:
            restored = self.restart()
            recover.assert_not_called()
        self.assertTrue(restored.groups['first'].get('sync_pending'))
        self.assertIsNone(restored.error)
        self.assertEqual(self.case.fixture.snapshot_files(self.root), before)
        self.assert_source_preserved()

    def test_each_backend_rechecks_players_and_cancels_without_stop(self):
        self.case.enable()
        self.group['processes']['1'] = self.case.process_record()
        self.group['shutdown'] = {'status': 'scheduled', 'deadline': self.case.clock, 'notified': []}
        target = {'host': '127.0.0.1', 'port': 32021, 'password': 'fixture', 'guard': lambda: True}
        with mock.patch.object(manager_module, 'process_state', return_value=True), \
                mock.patch.object(self.gateway, '_online_total', return_value=0), \
                mock.patch.object(self.gateway, '_rcon_target', return_value=target), \
                mock.patch.object(manager_module, 'send_rcon', return_value=['There are 1 of a max of 20 players online']) as send:
            self.gateway._tick_group('first')
        self.assertEqual(self.group['shutdown']['status'], 'cancelled')
        self.assertEqual(self.group['shutdown']['code'], 'players_online')
        self.assertTrue(send.called)
        self.assertTrue(all(call.args[1] == ['list'] for call in send.call_args_list))
        self.assert_source_preserved()

    def test_check_prepared_gateway_preserves_prepared_state_and_can_enable(self):
        code, _ = self.gateway.action('first', 'check')
        self.assertEqual(code, 202)
        worker = self.gateway.jobs['first']
        worker.join(timeout=3)
        self.assertFalse(worker.is_alive())
        self.assertEqual(self.group['status'], 'prepared')
        saved = json.loads(self.gateway.path.read_bytes())['groups']['first']
        self.assertEqual(saved['status'], 'prepared')
        self.assertEqual(self.manifest_path.read_bytes(), self.old_manifest)
        self.assertEqual(self.proxy_path.read_bytes(), self.old_proxy)
        self.case.component.provision.assert_not_called()
        self.assertEqual(self.gateway.action('first', 'enable')[0], 200)
        self.assertTrue(self.group['enabled'])
        self.assert_source_preserved()

    def test_failed_partial_copy_without_manifest_or_script_is_fully_archived(self):
        self.gateway.backup_root = self.case.root / 'partial-backups'
        key = 'partial'
        partial = self.gateway.runtime_root / key
        partial.mkdir()
        (partial / 'mods').mkdir()
        (partial / 'mods' / 'half-copied.jar').write_bytes(b'incomplete download retained')
        (partial / 'world').mkdir()
        (partial / 'world' / 'level.dat').write_bytes(b'copied progress retained')
        (partial / 'empty').mkdir()
        expected = self.case.fixture.snapshot_files(partial)
        self.assertFalse((partial / 'gateway-group.json').exists())
        self.assertFalse((partial / 'run.bat').exists())
        self.case.manager.servers[key] = dict(self.case.entry, id=key, name='Partial pack', port=25566)
        self.gateway.groups[key] = {'id': key, 'root': str(partial), 'enabled': False,
                                    'status': 'failed', 'processes': {}}
        self.gateway._save()
        first_before = self.case.fixture.snapshot_files(self.root)
        code, result = self.gateway.action(key, 'remove')
        self.assertEqual(code, 200)
        archived = self.gateway.backup_root / result['backup_name']
        backup = archived / 'server'
        for relative, checksum in expected.items():
            self.assertEqual(hashlib.sha256((backup / relative).read_bytes()).hexdigest(), checksum)
        self.assertTrue((backup / 'empty').is_dir())
        self.assertFalse((backup / 'gateway-group.json').exists())
        self.assertFalse((backup / 'run.bat').exists())
        self.assertEqual(json.loads((archived / 'backup.json').read_bytes())['status'], 'complete')
        self.assertFalse(partial.exists())
        self.assertNotIn(key, self.gateway.groups)
        self.assertNotIn(key, json.loads(self.gateway.path.read_bytes())['groups'])
        self.assertEqual(self.case.fixture.snapshot_files(self.root), first_before)
        self.assert_source_preserved()

    def test_uninspectable_java_only_predating_owned_root_is_unrelated(self):
        process = mock.Mock()
        process.info = {'name': 'java.exe'}
        process.cwd.side_effect = manager_module.psutil.AccessDenied(pid=9001)
        group = dict(self.group, root_created_after=1000)
        with mock.patch.object(manager_module.psutil, 'process_iter', return_value=[process]):
            process.create_time.return_value = 999
            self.assertTrue(self.gateway._all_stopped(group))
            process.create_time.return_value = 1000
            self.assertFalse(self.gateway._all_stopped(group))
            process.create_time.return_value = 1001
            self.assertFalse(self.gateway._all_stopped(group))
            process.create_time.side_effect = manager_module.psutil.AccessDenied(pid=9001)
            self.assertFalse(self.gateway._all_stopped(group))
            process.create_time.side_effect = None
            process.create_time.return_value = 999
            group.pop('root_created_after')
            self.assertFalse(self.gateway._all_stopped(group))

    def denied_java(self, image=None, *, created=2000):
        process=mock.Mock()
        process.info={'name':'java.exe'}
        process.cwd.side_effect=manager_module.psutil.AccessDenied(pid=9001)
        process.create_time.return_value=created
        process.is_running.return_value=True
        if image is None:process.exe.side_effect=manager_module.psutil.AccessDenied(pid=9001)
        else:process.exe.return_value=str(image)
        return process

    def test_rebooted_unrelated_service_image_does_not_block_owned_tree(self):
        # The service restarted after boot and after this older tree. Its cwd
        # is denied, but limited-query image identity proves a different JRE.
        service=self.denied_java(self.case.root/'Bruker/Keycloak/jre/bin/java.exe')
        group=dict(self.group,root_created_after=1000)
        before=json.dumps(group,sort_keys=True)
        with mock.patch.object(manager_module.psutil,'process_iter',return_value=[service]):
            self.assertTrue(self.gateway._all_stopped(group))
        self.assertEqual(json.dumps(group,sort_keys=True),before)
        service.exe.assert_called_once_with()

    def test_denied_cwd_with_known_or_unreadable_image_still_blocks(self):
        for image in (None,self.case.manifest['instances']['1']['java']):
            with self.subTest(image=image):
                process=self.denied_java(image)
                with mock.patch.object(manager_module.psutil,'process_iter',return_value=[process]):
                    self.assertFalse(self.gateway._all_stopped(self.group))

    def test_different_image_inside_owned_cwd_is_unregistered_and_blocks(self):
        process=self.denied_java(self.case.root/'other-jdk/bin/java.exe')
        process.cwd.side_effect=None
        process.cwd.return_value=str(self.root/'instances/world-1')
        with mock.patch.object(manager_module.psutil,'process_iter',return_value=[process]):
            self.assertFalse(self.gateway._all_stopped(self.group))
        process.exe.assert_not_called()

    def test_unregistered_image_inside_owned_tree_blocks_even_with_denied_cwd(self):
        process=self.denied_java(self.root/'unregistered-jre/bin/java.exe')
        with mock.patch.object(manager_module.psutil,'process_iter',return_value=[process]):
            self.assertFalse(self.gateway._all_stopped(self.group))

    def test_changed_manifest_cannot_exclude_denied_host_java(self):
        process=self.denied_java(self.case.root/'Bruker/Keycloak/jre/bin/java.exe')
        self.manifest_path.write_bytes(self.old_manifest+b'\n ')
        with mock.patch.object(manager_module.psutil,'process_iter',return_value=[process]):
            self.assertFalse(self.gateway._all_stopped(self.group))

    def test_backend_only_guard_keeps_same_verified_image_classification(self):
        process=self.denied_java(self.case.root/'Bruker/Keycloak/jre/bin/java.exe')
        group=dict(self.group,root=str(self.root/'instances'))
        with mock.patch.object(manager_module.psutil,'process_iter',return_value=[process]):
            self.assertTrue(self.gateway._all_stopped(group))
            process.exe.return_value=self.case.manifest['instances']['1']['java']
            self.assertFalse(self.gateway._all_stopped(group))

    def test_reused_preboot_pid_is_not_the_recorded_process(self):
        record=dict(self.case.process_record(),created=1000)
        process=mock.MagicMock()
        process.create_time.return_value=2000
        process.cwd.side_effect=manager_module.psutil.AccessDenied(pid=record['pid'])
        with mock.patch.object(manager_module.psutil,'Process',return_value=process):
            self.assertIs(manager_module.process_state(record),False)
        process.cwd.assert_not_called()
        self.assertEqual(record['created'],1000)

    def test_pending_launch_blocks_before_unrelated_service_classification(self):
        group=dict(self.group,backend_pending={'1':{'generation':'fixture'}})
        with mock.patch.object(manager_module.psutil,'process_iter') as processes:
            self.assertFalse(self.gateway._all_stopped(group))
            processes.assert_not_called()

    def test_tracked_unknown_process_blocks_even_if_root_missing_or_predates_marker(self):
        group = dict(self.group, root=str(self.case.root / 'not-created'),
                     root_created_after=1000, processes={'1': self.case.process_record()})
        with mock.patch.object(manager_module, 'process_state', return_value=None):
            self.assertFalse(self.gateway._all_stopped(group))

    def test_missing_owned_root_does_not_scan_unrelated_host_processes(self):
        group = dict(self.group, root=str(self.case.root / 'not-created'), processes={})
        with mock.patch.object(manager_module.psutil, 'process_iter') as processes:
            self.assertTrue(self.gateway._all_stopped(group))
            processes.assert_not_called()


if __name__ == '__main__':
    unittest.main()
