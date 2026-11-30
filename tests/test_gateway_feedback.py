"""Measured progress and durable startup-failure feedback; no real Java."""
import copy
import json
import hashlib
from pathlib import Path
import unittest
from unittest import mock
import zipfile

import gateway_manager as module
from gateway_security import GatewayError
import test_gateway_manager as fixtures


class GatewayFeedbackTests(unittest.TestCase):
    def setUp(self):
        self.case=fixtures.GatewayManagerTests();self.case.setUp();self.addCleanup(self.case.doCleanups)
        self.gateway=self.case.gateway;self.group=self.case.group
        self.case.enable()

    def starting(self):
        self.group.update(launch_requested=True,launch_monitoring=True,launch_id='d'*32,
                          launch_started_at=self.case.clock,status='enabled')
        self.group['processes']['lobby']=self.case.process_record('lobby')

    def test_dead_lobby_emits_one_stable_public_event_and_can_retry(self):
        self.starting()
        with mock.patch.object(module,'process_state',return_value=False):
            self.gateway._tick_group('first')
            event=copy.deepcopy(self.group['failure'])
            self.gateway._tick_group('first')
            self.assertEqual(self.group['failure'],event)
            card=self.gateway.public_status('first')
            detail=self.gateway.snapshot('first',is_admin=True)
        self.assertEqual(card['state'],'failed');self.assertTrue(card['can_start'])
        self.assertEqual(card['gateway_failure'],detail['failure'])
        self.assertEqual(event['kind'],'lobby');self.assertEqual(event['launch_id'],'d'*32)
        self.assertEqual(json.loads(self.gateway.path.read_bytes())['groups']['first']['failure'],event)
        self.assertFalse(self.group['launch_requested'])

    def test_proxy_spawn_failure_marks_failure_without_killing_live_lobby(self):
        self.starting()
        with mock.patch.object(module,'process_state',return_value=True), \
             mock.patch.object(self.gateway,'_backend_online',return_value=0), \
             mock.patch.object(self.gateway,'_spawn_proxy',side_effect=OSError('PRIVATE')), \
             mock.patch.object(module.LOG,'exception'), \
             mock.patch.object(module.psutil,'Process') as process:
            self.gateway._tick_group('first')
            detail=self.gateway.snapshot('first',is_admin=True)
            card=self.gateway.public_status('first')
            process.assert_not_called()
        self.assertEqual(detail['status'],'failed')
        self.assertEqual(card['gateway_failure']['kind'],'proxy')
        self.assertFalse(card['can_start']);self.assertTrue(card['can_stop'])
        self.assertNotIn('PRIVATE',json.dumps(detail))

    def test_not_ready_lobby_has_deadline_and_never_force_terminates(self):
        self.starting()
        with mock.patch.object(module,'process_state',return_value=True), \
             mock.patch.object(self.gateway,'_backend_online',side_effect=GatewayError('waiting')), \
             mock.patch.object(module.psutil,'Process') as process:
            self.case.clock+=module.START_TIMEOUT-1;self.gateway._tick_group('first')
            self.assertNotIn('failure',self.group)
            self.case.clock+=1;self.gateway._tick_group('first')
            process.assert_not_called()
        self.assertEqual(self.group['failure']['kind'],'lobby')
        self.assertIn('超时',self.group['failure']['message'])

    def test_successful_launch_clears_old_failure_and_allocates_new_attempt(self):
        self.group.update(status='failed',failure={'id':'e'*32,'kind':'lobby','message':'old','occurred_at':1})
        with mock.patch.object(self.gateway,'_sync',return_value=self.case.manifest), \
             mock.patch.object(self.gateway,'_spawn_backend'):
            code,data=self.gateway.launch('first')
        self.assertEqual(code,202);self.assertNotIn('failure',self.group)
        self.assertEqual(data['launch_id'],self.group['launch_id'])
        self.assertTrue(self.group['launch_monitoring'])

    def test_synchronous_launch_exception_publishes_sanitized_event(self):
        with mock.patch.object(self.gateway,'_sync',side_effect=GatewayError('private failure')):
            with self.assertRaises(GatewayError):self.gateway.launch('first')
        self.assertEqual(self.group['failure']['kind'],'lobby')
        self.assertNotIn('private',self.group['failure']['message'])

    def test_known_safe_start_failure_explains_the_specific_cause(self):
        with mock.patch.object(self.gateway,'_sync',side_effect=GatewayError('内存不足，暂未启动新的存档实例')):
            with self.assertRaises(GatewayError):self.gateway.launch('first')
        self.assertIn('内存不足',self.group['failure']['message'])
        self.assertIn('请联系管理员',self.group['failure']['message'])

    def test_runtime_proxy_exit_warns_once_but_intended_shutdown_does_not(self):
        self.starting();self.group.update(launch_requested=False,status='running')
        self.group['processes']['proxy']=dict(self.case.process_record(),kind='proxy')
        with mock.patch.object(module,'process_state',side_effect=lambda record:record.get('kind')!='proxy'):
            self.gateway._tick_group('first')
        self.assertEqual(self.group['failure']['kind'],'proxy')
        self.group.pop('failure');self.group.update(status='running',launch_monitoring=True)
        self.group['shutdown']={'status':'completed'}
        with mock.patch.object(module,'process_state',return_value=False):self.gateway._tick_group('first')
        self.assertNotIn('failure',self.group)

    def test_invalid_or_private_failure_data_is_never_public(self):
        good={'id':'e'*32,'kind':'lobby','message':'大厅启动失败','occurred_at':123}
        for change in ({'id':'invalid'},{'kind':'other'},{'message':'C:\\private\\test'},
                       {'message':'a'*64},{'message':'token=private'},{'occurred_at':float('nan')}):
            self.group['failure']=dict(good,**change)
            self.assertIsNone(self.gateway._public_failure(self.group))

    def test_measured_progress_round_trips_exact_counts_and_drops_private_fields(self):
        value={'stage':'copying','message':'正在复制存档副本','percent':12.5,
               'completed':128,'total':1024,'unit':'bytes','private_path':'C:\\private'}
        self.gateway._progress_event('first',value)
        progress=self.gateway.snapshot('first')['progress']
        self.assertEqual(progress,{k:value[k] for k in ('stage','message','percent','completed','total','unit')})
        self.assertEqual(json.loads(self.gateway.path.read_bytes())['groups']['first']['progress'],progress)

    def test_bad_counters_and_unknown_percent_stay_indeterminate(self):
        for change in ({'percent':True},{'percent':float('inf')},{'percent':-1},{'percent':101}):
            self.gateway._progress_event('first',dict(stage='copying',message='正在复制',**change))
            self.assertIsNone(self.group['progress']['percent'])
        self.gateway._progress_event('first',dict(stage='copying',message='正在复制',completed=True,total=3,unit='bytes'))
        self.assertNotIn('completed',self.group['progress'])
        previous=copy.deepcopy(self.group['progress'])
        self.gateway._progress_event('first',dict(stage='copying',message='C:\\private'))
        self.assertEqual(self.group['progress'],previous)

    def test_diagnosis_ignores_errors_from_an_earlier_start_attempt(self):
        path=Path(self.case.manifest['instances']['lobby']['cwd'])/'logs/gateway-console.log'
        path.parent.mkdir(exist_ok=True)
        path.write_text('ClassNotFoundException: org.spongepowered.asm.launch.MixinTweaker\n','utf-8')
        self.group['launch_id']='d'*32
        self.gateway._remember_log_offset('first','lobby',path)
        with path.open('a',encoding='utf-8') as stream:stream.write('ClassNotFoundException: com.example.NewDependency\n')
        diagnosis=self.gateway._startup_diagnosis('first','lobby')
        self.assertEqual(diagnosis['code'],'missing_class')
        self.assertEqual(diagnosis['missing_class'],'com.example.NewDependency')

    def test_automatic_repair_never_guesses_unknown_classes_or_loops_on_same_dependency(self):
        diagnosis={'code':'missing_dependency','dependency':'example','required_version':'1.0'}
        with mock.patch.object(module.threading,'Thread') as thread:
            self.gateway._start_dependency_repair('first',{'code':'missing_class','missing_class':'x.Y'})
            thread.assert_not_called()
            self.gateway._start_dependency_repair('first',diagnosis)
            self.assertEqual(thread.call_count,1)
            self.assertEqual(self.group['status'],'preparing')
            self.assertFalse(self.gateway.public_status('first')['can_start'])
            self.assertEqual(self.gateway.launch('first')[0],409)
            self.assertEqual(self.gateway.action('first','disable')[0],409)
            self.gateway._start_dependency_repair('first',diagnosis)
            self.assertEqual(thread.call_count,1)
            for number in range(5):
                self.gateway._start_dependency_repair('first',dict(diagnosis,dependency='example'+str(number)))
            self.assertEqual(thread.call_count,3)

    def test_verified_dependency_is_installed_transactionally_then_retried(self):
        artifact=self.case.root/'new-dependency.jar'
        with zipfile.ZipFile(artifact,'w') as jar:
            jar.writestr('META-INF/MANIFEST.MF','Manifest-Version: 1.0\n')
            jar.writestr('fabric.mod.json',json.dumps({'id':'example','version':'1.0'}))
        item={'filename':artifact.name,'path':str(artifact),'sha256':hashlib.sha256(artifact.read_bytes()).hexdigest(),'mod_id':'example'}
        self.group.update(status='preparing',launch_id='d'*32,repair_history=[{'dependency':'example'}])
        originals=self.case.fixture.snapshot_files(self.case.fixture.source)
        from gateway_dependency_resolver import resolve_dependency, ensure_dependency_absent
        with mock.patch('gateway_dependency_resolver.resolve_dependency',return_value=item) as resolve, \
             mock.patch('gateway_dependency_resolver.ensure_dependency_absent') as absent, \
             mock.patch.object(self.gateway,'launch',return_value=(202,{})) as retry:
            self.gateway._dependency_repair_job('first',{'code':'missing_dependency','dependency':'example','required_version':'1.0'},'d'*32)
        resolve.assert_called_once();absent.assert_called_once()
        self.assertEqual(resolve.call_args.kwargs['minecraft'],self.case.manifest['launch_plan']['minecraft'])
        retry.assert_called_once_with('first',_repair_retry=True)
        manifest=self.gateway._manifest('first')
        for profile in manifest['instances'].values():
            self.assertEqual((Path(profile['cwd'])/'mods'/artifact.name).read_bytes(),artifact.read_bytes())
        self.assertEqual(self.case.fixture.snapshot_files(self.case.fixture.source),originals)
        self.assertEqual(self.group['manifest_sha256'],self.case.sha(self.case.fixture.target/'gateway-group.json'))

    def test_unresolved_dependency_publishes_actionable_warning_without_retry(self):
        from gateway_dependency_resolver import DependencyResolutionError
        self.group.update(status='preparing',launch_id='d'*32)
        with mock.patch('gateway_dependency_resolver.ensure_dependency_absent'), \
             mock.patch('gateway_dependency_resolver.resolve_dependency',side_effect=DependencyResolutionError('无法唯一匹配兼容依赖')), \
             mock.patch.object(module.LOG,'exception'),mock.patch.object(self.gateway,'launch') as retry:
            self.gateway._dependency_repair_job('first',{'code':'missing_dependency','dependency':'example','required_version':'1.0'},'d'*32)
            retry.assert_not_called()
        self.assertEqual(self.group['status'],'failed')
        self.assertIn('无法唯一匹配',self.group['failure']['message'])
        self.assertIn('请联系管理员',self.group['failure']['message'])
        self.assertEqual(self.group['progress'],{})

    def test_failed_manifest_commit_restores_in_memory_registration(self):
        before=self.group['manifest_sha256'];self.group['manifest_sha256']='0'*64
        with mock.patch.object(self.gateway,'_save',side_effect=OSError('conflict')):
            with self.assertRaises(OSError):self.gateway._commit_dependency_manifest('first',self.case.manifest)
        self.assertEqual(self.group['manifest_sha256'],'0'*64)
        self.group['manifest_sha256']=before


if __name__=='__main__':unittest.main()
