"""Selected-world lifecycle integration using real temporary prepared manifests."""
import copy
import hashlib
import json
from pathlib import Path
import unittest
from unittest import mock

import gateway_backend_lifecycle as lifecycle
import gateway_instances
import gateway_legacy_support
import gateway_manager
import test_gateway_manager
from gateway_security import GatewayError


class PowerLoss(BaseException):
    pass


class DeferredThread:
    def __init__(self, *, target, args, daemon):
        self.target, self.args = target, args
        self.active = False

    def start(self):
        self.active = True

    def is_alive(self):
        return self.active

    def run(self):
        try:
            self.target(*self.args)
        finally:
            self.active = False


class BackendLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_gateway_manager.GatewayManagerTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.gateway = self.fixture.gateway
        if not isinstance(self.gateway, lifecycle.BackendLifecycle):
            self.gateway.__class__ = type('LifecycleManager', (lifecycle.BackendLifecycle, type(self.gateway)), {})
        self.group = self.fixture.group
        self.group.update(enabled=True, status='running', prejoin_selection=True, launch_id='a' * 32)
        self.group['processes']['proxy'] = {'pid': 100, 'created': 1, 'state': True}
        record = self.fixture.process_record()
        record['state'] = False
        self.group['processes']['1'] = record
        self.proxy = copy.deepcopy(self.group['processes']['proxy'])
        patch = mock.patch.object(gateway_manager, 'process_state', side_effect=lambda item: item.get('state', False) if item else False)
        patch.start(); self.addCleanup(patch.stop)
        patch = mock.patch.object(lifecycle.threading, 'Thread', DeferredThread)
        patch.start(); self.addCleanup(patch.stop)
        self.manifest = self.fixture.manifest
        self.original = self.fixture.fixture.snapshot_files(self.fixture.fixture.source)
        self.worlds = {key: (Path(value['cwd']) / 'world' / 'level.dat').read_bytes()
                       for key, value in self.manifest['instances'].items()
                       if (Path(value['cwd']) / 'world' / 'level.dat').exists()}
        self.log = gateway_instances.instance_log_path(self.manifest, '1')
        self.log.parent.mkdir(parents=True, exist_ok=True)
        self.log.write_text('', 'utf-8')
        self.gateway._remember_log_offset('first', '1', self.log)
        self.gateway.track_backend_startup('first', '1')

    def assert_preserved(self):
        self.assertEqual(self.group['processes']['proxy'], self.proxy)
        self.assertEqual(self.group['status'], 'running')
        self.assertEqual(self.fixture.fixture.snapshot_files(self.fixture.fixture.source), self.original)
        for key, content in self.worlds.items():
            self.assertEqual((Path(self.manifest['instances'][key]['cwd']) / 'world' / 'level.dat').read_bytes(), content)

    def missing(self, dependency='examplelib'):
        self.log.write_text("[ERROR] Missing or unsupported mandatory dependencies\n"
                            "Mod ID: '" + dependency + "', Expected range: '[1.0,)', Actual version: '[MISSING]'\n", 'utf-8')

    def artifact(self):
        source = self.fixture.root / 'verified-dependency.jar'
        source.write_bytes(b'verified dependency fixture')
        return {'filename': source.name, 'path': str(source), 'sha256': hashlib.sha256(source.read_bytes()).hexdigest()}

    def test_tracking_preserves_prelaunch_log_offset_and_process_identity(self):
        self.log.write_text('already written startup output', 'utf-8')
        self.gateway.track_backend_startup('first', '1')
        self.assertEqual(self.group['startup_logs']['1']['offset'], 0)
        self.assertEqual(self.group['backend_startups']['1']['pid'], self.group['processes']['1']['pid'])

    def test_failed_world_stable_banner_blocks_polling_relaunch_and_preserves_proxy(self):
        self.gateway.tick_backends('first')
        failure = copy.deepcopy(self.group['failure'])
        self.assertRegex(failure['id'], r'^[a-f0-9]{32}$')
        self.assertEqual(failure['kind'], 'backend')
        self.assertIn('联系管理员', failure['message'])
        self.gateway.tick_backends('first')
        self.gateway.backend_failure('first', '1', 'different raw private error C:\\secret')
        self.assertEqual(self.group['failure'], failure)
        code, data = self.gateway.can_ensure_backend('first', '1')
        self.assertEqual(code, 503)
        self.assertEqual(data['failure']['id'], failure['id'])
        self.assertNotIn('secret', json.dumps(data))
        self.assert_preserved()

    def test_reachable_rcon_completes_only_tracked_attempt(self):
        self.group['processes']['1']['state'] = True
        with mock.patch.object(self.gateway, '_backend_online', return_value=0) as ready:
            self.gateway.tick_backends('first')
        ready.assert_called_once_with('first', '1')
        self.assertNotIn('1', self.group['backend_startups'])
        self.assertNotIn('failure', self.group)
        self.assertIsNone(self.gateway.can_ensure_backend('first', '1'))

    def test_alive_unready_backend_times_out_at_600_without_terminating(self):
        self.group['processes']['1']['state'] = True
        with mock.patch.object(self.gateway, '_backend_online', side_effect=GatewayError('not ready')):
            self.fixture.clock += 599
            self.gateway.tick_backends('first')
            self.assertNotIn('failure', self.group)
            self.fixture.clock += 1
            self.gateway.tick_backends('first')
        self.assertIn('600', self.group['failure']['message'])
        self.assertIn('不会强制结束', self.group['failure']['message'])
        self.assertTrue(self.group['processes']['1']['state'])
        self.assertNotIn('backend_repair', self.group)
        self.assert_preserved()

    def test_unknown_identity_blocks_repair_even_after_timeout(self):
        self.missing()
        self.group['processes']['1']['state'] = None
        self.fixture.clock += 600
        self.gateway.tick_backends('first')
        self.assertEqual(self.gateway.can_ensure_backend('first', '1')[0], 503)
        self.assertNotIn('backend_repair', self.group)

    def test_old_or_truncated_logs_do_not_authorize_download(self):
        self.missing()
        self.gateway._remember_log_offset('first', '1', self.log)
        self.gateway.tick_backends('first')
        self.assertNotIn('backend_repair', self.group)
        self.assertNotIn('examplelib', self.group['failure']['message'])
        self.group['failed_worlds'].clear()
        self.gateway.track_backend_startup('first', '1')
        self.log.write_text('short', 'utf-8')
        self.gateway.tick_backends('first')
        self.assertNotIn('backend_repair', self.group)

    def test_pending_isolated_launch_and_other_live_world_block_install(self):
        self.missing()
        self.group['backend_pending'] = {'2': {'generation': 'b' * 32, 'at': self.fixture.clock}}
        self.assertFalse(self.gateway._all_backends_stopped(self.group))
        self.assertEqual(self.gateway.can_ensure_backend('first', '2')[0], 202)
        self.gateway.tick_backends('first')
        self.assertNotIn('backend_repair', self.group)
        self.group['backend_pending'].clear()
        self.group['processes']['2'] = {'pid': 200, 'created': 1, 'state': True}
        self.assertFalse(self.gateway._all_backends_stopped(self.group))
        self.assert_preserved()

    def test_all_backend_guard_scans_instances_tree_and_ignores_only_proxy_record(self):
        captured = []
        with mock.patch.object(self.gateway, '_all_stopped', side_effect=lambda value: captured.append(value) or True):
            self.assertTrue(self.gateway._all_backends_stopped(self.group))
        self.assertEqual(captured[0]['root'], str(Path(self.group['root']) / 'instances'))
        self.assertNotIn('proxy', captured[0]['processes'])
        self.assertIn('1', captured[0]['processes'])

    def test_repair_installs_verified_artifact_then_retries_only_failed_world(self):
        self.missing()
        self.gateway.tick_backends('first')
        self.assertEqual(self.gateway.can_ensure_backend('first', '1')[0], 202)
        self.assertEqual(self.gateway.can_ensure_backend('first', '2')[0], 202)
        artifact = self.artifact()
        with mock.patch('gateway_dependency_resolver.ensure_dependency_absent'), \
             mock.patch('gateway_dependency_resolver.resolve_dependency', return_value=artifact) as resolve, \
             mock.patch.object(self.gateway, '_spawn_backend') as spawn, \
             mock.patch.object(self.gateway, 'launch') as full_launch:
            self.gateway.backend_repair_threads['first'].run()
        resolve.assert_called_once()
        full_launch.assert_not_called()
        self.assertEqual(spawn.call_args.args[:2], ('first', '1'))
        updated = spawn.call_args.args[2]
        self.assertEqual(updated['launch_plan'], self.manifest['launch_plan'])
        self.assertEqual(updated['instances']['1']['args'], self.manifest['instances']['1']['args'])
        self.assertEqual(self.group['manifest_sha256'], self.fixture.sha(Path(self.group['root']) / 'gateway-group.json'))
        for value in updated['instances'].values():
            self.assertEqual((Path(value['cwd']) / 'mods' / artifact['filename']).read_bytes(), Path(artifact['path']).read_bytes())
        self.assertNotIn('backend_repair', self.group)
        self.assertNotIn('1', self.group['failed_worlds'])
        self.assert_preserved()

    def test_guard_rechecked_after_download_refuses_new_backend_without_modifying_manifest(self):
        self.missing(); self.gateway.tick_backends('first')
        old = self.group['manifest_sha256']
        def resolve(*args, **kwargs):
            self.group['processes']['2'] = {'pid': 200, 'created': 1, 'state': True}
            return self.artifact()
        with mock.patch('gateway_dependency_resolver.ensure_dependency_absent'), \
             mock.patch('gateway_dependency_resolver.resolve_dependency', side_effect=resolve), \
             mock.patch.object(self.gateway, '_spawn_backend') as spawn:
            self.gateway.backend_repair_threads['first'].run()
        spawn.assert_not_called()
        self.assertEqual(self.group['manifest_sha256'], old)
        self.assertEqual(self.gateway.can_ensure_backend('first', '1')[0], 503)
        self.assert_preserved()

    def test_retry_spawn_exception_stays_failed_and_does_not_relaunch_on_tick(self):
        self.missing(); self.gateway.tick_backends('first')
        with mock.patch('gateway_dependency_resolver.ensure_dependency_absent'), \
             mock.patch('gateway_dependency_resolver.resolve_dependency', return_value=self.artifact()), \
             mock.patch.object(self.gateway, '_spawn_backend', side_effect=OSError('fixture spawn error')):
            self.gateway.backend_repair_threads['first'].run()
        failure = copy.deepcopy(self.group['failure'])
        self.gateway.tick_backends('first')
        self.assertEqual(self.group['failure'], failure)
        self.assertEqual(self.gateway.can_ensure_backend('first', '1')[0], 503)
        self.assertNotIn('backend_repair', self.group)
        self.assert_preserved()

    def test_repeated_dependency_and_three_distinct_repairs_are_bounded(self):
        self.group['backend_repair_history'] = {'1': [{'code': 'missing_dependency', 'dependency': 'examplelib', 'required_version': '[1.0,)'}]}
        self.missing(); self.gateway.tick_backends('first')
        self.assertNotIn('backend_repair', self.group)
        self.group['failed_worlds'].clear()
        self.gateway.track_backend_startup('first', '1')
        self.group['backend_repair_history']['1'] = [{'code': 'missing_dependency', 'dependency': 'old' + str(index)} for index in range(3)]
        self.gateway.tick_backends('first')
        self.assertNotIn('backend_repair', self.group)
        self.assertEqual(len(self.group['backend_repair_history']['1']), 3)

    def test_late_download_cannot_apply_after_new_gateway_generation(self):
        self.missing(); self.gateway.tick_backends('first')
        old = self.group['manifest_sha256']
        def resolve(*args, **kwargs):
            self.group['launch_id'] = 'b' * 32
            self.group.pop('backend_repair', None)
            return self.artifact()
        with mock.patch('gateway_dependency_resolver.ensure_dependency_absent'), \
             mock.patch('gateway_dependency_resolver.resolve_dependency', side_effect=resolve), \
             mock.patch.object(self.gateway, '_spawn_backend') as spawn:
            self.gateway.backend_repair_threads['first'].run()
        spawn.assert_not_called()
        self.assertEqual(self.group['manifest_sha256'], old)
        self.assert_preserved()

    def test_interrupted_repair_resumes_same_bounded_history_without_proxy_restart(self):
        self.missing(); self.gateway.tick_backends('first')
        repair = copy.deepcopy(self.group['backend_repair'])
        self.gateway.backend_repair_threads.clear()
        self.gateway.tick_backends('first')
        self.assertEqual(self.group['backend_repair'], repair)
        self.assertEqual(len(self.group['backend_repair_history']['1']), 1)
        self.assertTrue(self.gateway.backend_repair_threads['first'].is_alive())
        self.assert_preserved()

    def test_crash_after_committed_install_resumes_retry_without_redownload(self):
        self.missing(); self.gateway.tick_backends('first')
        with mock.patch('gateway_dependency_resolver.ensure_dependency_absent'), \
             mock.patch('gateway_dependency_resolver.resolve_dependency', return_value=self.artifact()), \
             mock.patch.object(self.gateway, '_spawn_backend', side_effect=PowerLoss):
            with self.assertRaises(PowerLoss):
                self.gateway.backend_repair_threads['first'].run()
        persisted = json.loads(self.gateway.path.read_text('utf-8'))['groups']['first']
        self.assertTrue(persisted['backend_repair']['installed'])
        self.assertEqual(persisted['manifest_sha256'], self.fixture.sha(Path(self.group['root']) / 'gateway-group.json'))
        self.gateway.backend_repair_threads.clear()
        self.gateway.tick_backends('first')
        with mock.patch('gateway_dependency_resolver.resolve_dependency') as resolve, \
             mock.patch.object(self.gateway, '_spawn_backend') as spawn:
            self.gateway.backend_repair_threads['first'].run()
        resolve.assert_not_called()
        self.assertEqual(spawn.call_args.args[:2], ('first', '1'))
        self.assertNotIn('backend_repair', self.group)
        self.assert_preserved()

    def test_failed_state_commit_rolls_back_install_and_keeps_failure_gated(self):
        self.missing(); self.gateway.tick_backends('first')
        old = self.group['manifest_sha256']
        with mock.patch('gateway_dependency_resolver.ensure_dependency_absent'), \
             mock.patch('gateway_dependency_resolver.resolve_dependency', return_value=self.artifact()), \
             mock.patch.object(self.gateway, '_commit_dependency_manifest', side_effect=OSError('fixture state commit failure')), \
             mock.patch.object(self.gateway, '_spawn_backend') as spawn:
            self.gateway.backend_repair_threads['first'].run()
        spawn.assert_not_called()
        self.assertEqual(self.group['manifest_sha256'], old)
        self.assertEqual(self.fixture.sha(Path(self.group['root']) / 'gateway-group.json'), old)
        self.assertFalse((Path(self.group['root']) / 'base-runtime' / 'mods' / 'verified-dependency.jar').exists())
        self.assertEqual(self.gateway.can_ensure_backend('first', '1')[0], 503)
        self.assert_preserved()

    def test_crash_after_spawn_record_observes_same_child_without_duplicate_retry(self):
        self.missing(); self.gateway.tick_backends('first')
        self.group['backend_repair']['installed'] = True
        self.group['processes']['1']['state'] = True
        self.group['backend_startups'].clear()
        with mock.patch.object(self.gateway, '_spawn_backend') as spawn:
            self.gateway.tick_backends('first')
        spawn.assert_not_called()
        self.assertNotIn('backend_repair', self.group)
        self.assertIn('1', self.group['backend_startups'])
        self.assertNotIn('1', self.group['failed_worlds'])
        self.assert_preserved()

    def test_crash_after_isolated_reservation_retains_pending_without_false_failure(self):
        self.missing(); self.gateway.tick_backends('first')
        self.group['backend_repair']['installed'] = True
        self.group['backend_pending'] = {'1': {'generation': 'b' * 32, 'at': self.fixture.clock}}
        with mock.patch.object(self.gateway, '_spawn_backend') as spawn:
            self.gateway.tick_backends('first')
        spawn.assert_not_called()
        self.assertNotIn('backend_repair', self.group)
        self.assertIn('1', self.group['backend_pending'])
        self.assertNotIn('1', self.group['failed_worlds'])
        self.assertEqual(self.gateway.can_ensure_backend('first', '1')[0], 202)
        self.assert_preserved()

    def test_intentional_shutdown_and_replaced_process_do_not_report_old_failure(self):
        self.group['shutdown'] = {'status': 'stopping'}
        self.gateway.tick_backends('first')
        self.assertNotIn('failure', self.group)
        self.group.pop('shutdown')
        self.group['processes']['1']['created'] = 999
        self.gateway.tick_backends('first')
        self.assertNotIn('1', self.group['backend_startups'])
        self.assertNotIn('failure', self.group)


if __name__ == '__main__':
    unittest.main()
