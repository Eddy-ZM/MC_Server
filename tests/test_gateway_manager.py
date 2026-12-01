"""Gateway control/lifecycle integration on temporary packs and fake processes."""
import copy
import hashlib
import json
from pathlib import Path
import secrets
import threading
import sys
from types import SimpleNamespace
import unittest
from unittest import mock

import gateway_manager as module
from gateway_manager import GatewayManager
from gateway_security import GatewayError, signature
import gateway_instances
import gateway_components
import test_gateway_instances as pack_fixture

PLAYER='12345678-1234-4234-8234-123456789abc'
OTHER='87654321-4321-4321-8321-cba987654321'


class FakeManager:
    def __init__(self,entry,root):
        self.lock=threading.RLock();self.servers={entry['id']:entry}
        self.config={'server_root':str(root),'servers':[entry],'bind_addresses':['127.0.0.1','100.100.100.100'],'port':8765}
        self.discovery=SimpleNamespace(failed=False,scan=lambda **kwargs:{})
        self.state='stopped'

    def status(self,entry):
        return {'id':entry['id'],'name':entry['name'],'port':entry['port'],'state':self.state,
                'label':self.state,'can_start':self.state in {'stopped','ended'},'can_stop':False}

    original_status=status


class GatewayManagerTests(unittest.TestCase):
    def setUp(self):
        # The temporary packs have no Java children. Never let unrelated host
        # processes (or their access permissions) influence lifecycle checks.
        processes=mock.patch.object(module.psutil,'process_iter',return_value=[])
        processes.start();self.addCleanup(processes.stop)
        self.fixture=pack_fixture.GatewayInstanceTests()
        self.fixture.setUp();self.addCleanup(self.fixture.doCleanups)
        self.root=self.fixture.root;self.entry=self.fixture.entry
        (self.fixture.source/'whitelist.json').write_text(json.dumps([{'uuid':PLAYER,'name':'ExamplePlayer'}]),'utf-8')
        self.manifest=self.fixture.prepare()
        self.manager=FakeManager(self.entry,self.root)
        self.shutdowns=SimpleNamespace(plans={},snapshot=lambda key:None)
        self.base=self.root/'panel';self.base.mkdir();(self.base/'certificate.pem').write_bytes(b'fixture certificate not used for networking')
        self.component=mock.Mock()
        self.component.plan_components.return_value={'status':'candidate','facts':dict(self.fixture.components['facts']),
            'adapter_id':'neoforge-modern','forwarding':'modern','artifacts':[],
            'warnings':[],'reasons':[],'requirements':[]}
        self.clock=1000
        self.gateway=GatewayManager(self.manager,self.shutdowns,threading.RLock(),self.base,
            runtime_root=self.root/'gateways',state_root=self.root/'state',components=self.component,
            clock=lambda:self.clock,port_check=lambda port:False)
        self.group={'id':'first','root':str(self.fixture.target),'enabled':False,'status':'prepared',
            'manifest_sha256':self.sha(self.fixture.target/'gateway-group.json'),'processes':{},
            'forwarding_secret':'a'*64,'control_secret':'c'*64,'allocated_ports':[32000,32001,32002],
            'plan':self.component.plan_components.return_value,'used':False}
        self.gateway.groups['first']=self.group;self.gateway._save()
        artifacts=[]
        for role in ('proxy','selector'):
            artifact=self.root/(role+'.jar');artifact.write_bytes(('fixture '+role).encode())
            artifacts.append({'role':role,'path':str(artifact),'filename':artifact.name,'sha256':self.sha(artifact)})
        with mock.patch.object(self.gateway,'_proxy_java',return_value=str(self.fixture.java)):
            self.gateway._configure_proxy('first',self.manifest,{'artifacts':artifacts},'a'*64,'c'*64)
        self.gateway._save()

    @staticmethod
    def sha(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()

    def enable(self):
        self.group['enabled']=True;self.group['status']='enabled';self.gateway._save()

    def request(self,action,payload,*,address='127.0.0.1',nonce=None,headers=None):
        path='/api/gateway-control/first/'+action
        raw=json.dumps(payload,separators=(',',':')).encode()
        stamp=str(self.clock);nonce=nonce or secrets.token_hex(16)
        fields={'X-MC-Gateway-Time':stamp,'X-MC-Gateway-Nonce':nonce,
                'X-MC-Gateway-Signature':signature('c'*64,path,stamp,nonce,raw)}
        fields.update(headers or {})
        return self.gateway.control('first',action,payload,fields,raw,address,path)

    def process_record(self,identifier='1',pid=1234):
        instance=self.manifest['instances'][identifier]
        return {'pid':pid,'created':42.0,'cwd':instance['cwd'],'java':instance['java'],'at':self.clock,'kind':'backend'}

    def test_public_snapshot_never_exposes_private_paths_or_secrets(self):
        self.group['proxy']['extra_private']='never show'
        value=self.gateway.snapshot('first',is_admin=True)
        serialized=json.dumps(value)
        for private in (str(self.root),'a'*64,'c'*64,'old-private-password','never show',
                        self.manifest['instances']['1']['rcon_password']):
            self.assertNotIn(private,serialized)
        self.assertTrue(value['can_enable']);self.assertFalse(value['enabled'])
        player=self.gateway.snapshot('first',is_admin=False)
        self.assertFalse(player['can_enable']);self.assertFalse(player['can_prepare']);self.assertFalse(player['can_remove'])

    def test_blocked_plan_with_no_detectable_facts_remains_readable_in_public_snapshot(self):
        # plan_components deliberately starts blocked with facts=None when a
        # project's game/loader version cannot yet be identified.
        self.group.update(status='blocked',plan={'schema':1,'status':'blocked','facts':None,
            'forwarding':None,'artifacts':[],'warnings':[],
            'reasons':['无法确认 Minecraft 版本'],'requirements':[]})
        value=self.gateway.snapshot('first',is_admin=True)
        self.assertEqual(value['status'],'blocked')
        self.assertIsNone(value['plan']['minecraft'])
        self.assertIsNone(value['plan']['loader'])
        self.assertIsNone(value['plan']['forwarding_mode'])
        self.assertEqual(value['plan']['components'],[])
        self.assertEqual(value['plan']['warnings'],['无法确认 Minecraft 版本'])
        self.assertFalse(value['can_enable'])
        self.assertNotIn(str(self.root),json.dumps(value))

    def test_running_and_unknown_source_cannot_prepare_or_enable(self):
        for state in ('running','starting','unknown','cooldown','blocked'):
            self.manager.state=state
            self.assertEqual(self.gateway.action('first','prepare')[0],409)
            self.assertEqual(self.gateway.action('first','enable')[0],409)
            self.assertFalse(self.group['enabled'])
        self.assertEqual((self.fixture.source/'world/level.dat').read_bytes(),b'saved world')

    def test_first_enable_rejects_new_original_progress(self):
        world=self.fixture.source/'world/level.dat';world.write_bytes(b'progress made after preparation')
        code,data=self.gateway.action('first','enable')
        self.assertEqual(code,409);self.assertFalse(self.group['enabled'])
        self.assertIn('原服',data['error'])
        self.assertEqual((self.fixture.target/'instances/world-1/world/level.dat').read_bytes(),b'saved world')

    def test_enable_preserves_original_and_does_not_copy_a_played_gateway_again(self):
        original=self.fixture.snapshot_files(self.fixture.source)
        self.assertEqual(self.gateway.action('first','enable')[0],200)
        self.assertEqual(self.fixture.snapshot_files(self.fixture.source),original)
        self.assertEqual(self.gateway.action('first','disable')[0],200)
        copy_world=self.fixture.target/'instances/world-1/world/level.dat';copy_world.write_bytes(b'played copied world')
        self.group['used']=True
        (self.fixture.source/'world/level.dat').write_bytes(b'played original independently')
        self.assertEqual(self.gateway.action('first','enable')[0],200)
        self.assertEqual(copy_world.read_bytes(),b'played copied world')

    def test_two_gateways_cannot_claim_the_same_public_port(self):
        sibling=dict(self.entry,id='second');self.manager.servers['second']=sibling
        self.gateway.groups['second']={'id':'second','enabled':True,'processes':{}}
        self.assertEqual(self.gateway.action('first','enable')[0],409)
        self.assertFalse(self.group['enabled'])

    def test_preparing_again_refuses_to_overwrite_an_existing_copy(self):
        before=(self.fixture.target/'instances/world-1/world/level.dat').read_bytes()
        self.assertEqual(self.gateway.action('first','prepare')[0],409)
        self.assertEqual((self.fixture.target/'instances/world-1/world/level.dat').read_bytes(),before)

    def test_manifest_sha_mismatch_prevents_enable(self):
        path=self.fixture.target/'gateway-group.json';path.write_bytes(path.read_bytes()+b' ')
        self.assertRaises(GatewayError,self.gateway.action,'first','enable')
        self.assertFalse(self.group['enabled'])

    def test_check_is_serialized_and_cannot_create_duplicate_background_jobs(self):
        self.gateway.groups.clear();self.gateway._save();entered=threading.Event();release=threading.Event()
        def blocked_plan(*args,**kwargs):
            entered.set();release.wait(3)
            return {'status':'blocked','facts':{},'reasons':['fixture unsupported version']}
        self.component.plan_components.side_effect=blocked_plan
        try:
            self.assertEqual(self.gateway.action('first','check')[0],202)
            self.assertTrue(entered.wait(1))
            self.assertEqual(self.gateway.action('first','check')[0],409)
        finally:
            release.set()
            self.gateway.jobs['first'].join(3)
        self.assertEqual(self.component.plan_components.call_count,1)
        self.assertEqual(self.gateway.groups['first']['status'],'blocked')

    def test_restart_downgrades_interrupted_preparation_without_touching_worlds(self):
        self.group['status']='preparing';self.gateway._save()
        restored=GatewayManager(self.manager,self.shutdowns,threading.RLock(),self.base,
            runtime_root=self.root/'gateways',state_root=self.root/'state',components=self.component,
            clock=lambda:self.clock,port_check=lambda port:False)
        self.assertIsNone(restored.error);self.assertEqual(restored.groups['first']['status'],'failed')
        self.assertEqual((self.fixture.target/'instances/world-1/world/level.dat').read_bytes(),b'saved world')

    def test_managed_source_blocks_before_component_download_or_copy(self):
        self.entry['managed']=True;self.gateway.groups.clear()
        self.gateway.groups['first']={'id':'first','root':str(self.fixture.target),'enabled':False,
                                      'status':'preparing','processes':{}}
        self.gateway._save()
        self.gateway.components=gateway_components
        original=self.fixture.snapshot_files(self.fixture.source)
        with mock.patch.object(gateway_components,'provision') as download,mock.patch.object(gateway_instances,'prepare_group') as prepare:
            self.gateway._prepare_job(self.entry,'prepare')
            download.assert_not_called();prepare.assert_not_called()
        group=self.gateway.groups.get('first')
        self.assertEqual(group['status'],'blocked')
        self.assertFalse(group['enabled'])
        self.assertEqual(self.fixture.snapshot_files(self.fixture.source),original)

    def test_preparation_reports_safe_domain_failure_in_snapshot(self):
        self.component.provision.side_effect=gateway_components.ComponentError('组件完整性校验失败')
        self.gateway._prepare_job(self.entry,'prepare')
        self.assertEqual(self.group['status'],'failed')
        self.assertEqual(self.gateway.snapshot('first',is_admin=True)['reason'],'准备失败：组件完整性校验失败')

    def test_preparation_never_publishes_raw_paths_or_secrets(self):
        for error in (OSError(str(self.root/'private-file')),gateway_components.ComponentError('private '+str(self.root)),
                      gateway_components.ComponentError('secret='+self.group['control_secret'])):
            text=self.gateway._preparation_error('first','prepare',error)
            self.assertTrue(text.startswith('准备失败：'))
            self.assertNotIn(str(self.root),text);self.assertNotIn(self.group['control_secret'],text)

    def test_check_has_explicit_pass_message_and_preserves_prepared_state(self):
        self.gateway._prepare_job(self.entry,'check')
        self.assertEqual(self.group['status'],'prepared')
        self.assertEqual(self.group['reason'],'适配检查通过，已准备的入口副本已保留。')

    def test_pid_reuse_and_unverifiable_process_identity_are_not_live(self):
        record=self.process_record()
        process=mock.MagicMock()
        process.create_time.return_value=43.0
        with mock.patch.object(module.psutil,'Process',return_value=process):
            self.assertIs(module.process_state(record),False)
            process.create_time.return_value=record['created']
            process.cwd.return_value=str(self.root/'foreign')
            self.assertIsNone(module.process_state(record))
            process.cwd.return_value=record['cwd'];process.exe.return_value=str(self.root/'foreign-java')
            self.assertIsNone(module.process_state(record))
            process.exe.return_value=record['java'];process.is_running.return_value=True
            process.status.return_value=module.psutil.STATUS_RUNNING
            self.assertIs(module.process_state(record),True)

    def test_control_rejects_remote_address_bad_signature_and_replayed_nonce(self):
        self.enable();payload={'uuid':PLAYER,'name':'ExamplePlayer'}
        self.assertEqual(self.request('catalog',payload,address='100.100.100.101')[0],403)
        self.assertEqual(self.request('catalog',payload,headers={'X-MC-Gateway-Signature':'0'*64})[0],403)
        nonce=secrets.token_hex(16)
        self.assertEqual(self.request('catalog',payload,nonce=nonce)[0],200)
        self.assertEqual(self.request('catalog',payload,nonce=nonce)[0],403)

    def test_catalog_and_authorize_use_actual_world_whitelist(self):
        self.enable()
        profile=Path(self.manifest['instances']['2']['cwd'])/'whitelist.json'
        profile.write_text(json.dumps([{'uuid':OTHER,'name':'OtherPlayer'}]),'utf-8')
        code,data=self.request('catalog',{'uuid':PLAYER,'name':'ExamplePlayer'})
        self.assertEqual(code,200);self.assertEqual([item['id'] for item in data['worlds']],['1'])
        self.assertEqual(self.request('authorize',{'uuid':PLAYER,'name':'ExamplePlayer','server_name':'world-2'})[0],403)
        self.assertEqual(self.request('authorize',{'uuid':OTHER,'name':'OtherPlayer','server_name':'world-2'})[0],200)
        self.assertEqual(self.request('authorize',{'uuid':OTHER,'name':'OtherPlayer','server_name':'world-999'})[0],404)

    def test_unlisted_player_cannot_request_backend_start(self):
        self.enable()
        with mock.patch.object(self.gateway,'_spawn_backend') as start:
            self.assertEqual(self.request('ensure',{'uuid':OTHER,'name':'OtherPlayer','world_id':'1'})[0],403)
            self.assertEqual(self.request('ensure',{'uuid':PLAYER,'name':'ExamplePlayer','world_id':'999'})[0],404)
            start.assert_not_called()

    def test_ensure_reports_starting_then_connects_only_when_backend_verified(self):
        self.enable()
        payload={'uuid':PLAYER,'name':'ExamplePlayer','world_id':'1'}
        with mock.patch.object(self.gateway,'_spawn_backend') as start,mock.patch.object(self.gateway,'_backend_online',side_effect=[GatewayError('not ready'),0]):
            self.assertEqual(self.request('ensure',payload)[0],202)
            code,value=self.request('ensure',payload)
            self.assertEqual(code,200);self.assertTrue(value['ready']);self.assertEqual(value['server_name'],'world-1')
            self.assertEqual(start.call_count,2)

    def test_live_or_unverifiable_existing_backend_never_spawns_duplicate(self):
        self.enable();record=self.process_record();self.group['processes']['1']=record
        with mock.patch.object(gateway_instances,'launch_instance') as start:
            for state in (True,None):
                with mock.patch.object(module,'process_state',side_effect=lambda value:state if value else False):
                    self.gateway._spawn_backend('first','1',self.manifest)
            start.assert_not_called()

    def test_low_memory_and_occupied_internal_port_refuse_spawn(self):
        self.enable()
        with mock.patch.object(gateway_instances,'launch_instance') as start:
            with mock.patch.object(self.gateway,'_memory_available',return_value=False):
                self.assertRaises(GatewayError,self.gateway._spawn_backend,'first','1',self.manifest)
            with mock.patch.object(self.gateway,'_memory_available',return_value=True),mock.patch.object(self.gateway,'_busy_port',return_value=True):
                self.assertRaises(GatewayError,self.gateway._spawn_backend,'first','1',self.manifest)
            start.assert_not_called()

    def test_signed_ensure_real_memory_guard_is_typed_safe_and_emits_one_retryable_banner(self):
        self.enable();self.group['status']='running';self.group['launch_id']='a'*32
        payload={'uuid':PLAYER,'name':'ExamplePlayer','world_id':'1'}
        required=self.manifest['instances']['1']['memory_mb']*1024**2+1024**3
        memory=SimpleNamespace(total=64*1024**3,available=required-1)
        with mock.patch.object(module.psutil,'virtual_memory',return_value=memory), \
             mock.patch.object(gateway_instances,'launch_instance') as start, \
             mock.patch.object(gateway_instances.subprocess,'Popen') as popen:
            code,data=self.request('ensure',payload)
            self.assertEqual((code,data['code'],data['ready']),(503,'insufficient_memory',False))
            self.assertIn('内存不足',data['error']);self.assertIn('请联系管理员',data['error'])
            first=copy.deepcopy(data['failure'])
            for _ in range(3):
                self.assertEqual(self.request('ensure',payload)[1]['failure'],first)
            start.assert_not_called();popen.assert_not_called()
        snapshot=self.gateway.snapshot('first',is_admin=True)
        self.assertEqual(snapshot['failure']['id'],first['id'])
        self.assertEqual(snapshot['failure']['kind'],'backend')
        self.assertEqual(self.group['status'],'running')
        self.assertNotIn('1',self.group.get('failed_worlds',{}))
        self.assertNotIn('1',self.group.get('processes',{}))

    def test_memory_refusal_can_retry_after_resources_free_and_accepted_spawn_clears_event(self):
        self.enable();payload={'uuid':PLAYER,'name':'ExamplePlayer','world_id':'1'}
        required=self.manifest['instances']['1']['memory_mb']*1024**2+1024**3
        low=SimpleNamespace(total=64*1024**3,available=required-1)
        high=SimpleNamespace(total=64*1024**3,available=required+1)
        with mock.patch.object(module.psutil,'virtual_memory',return_value=low):
            first=self.request('ensure',payload)[1]['failure']['id']
        def record(key,instance,process,kind):
            self.group.setdefault('processes',{})['1']=self.process_record(pid=process.pid)
        with mock.patch.object(module.psutil,'virtual_memory',return_value=high), \
             mock.patch.object(gateway_instances,'launch_instance',return_value=SimpleNamespace(pid=2468)) as start, \
             mock.patch.object(self.gateway,'_record_process',side_effect=record), \
             mock.patch.object(self.gateway,'_backend_online',return_value=0):
            code,data=self.request('ensure',payload)
        self.assertEqual((code,data['ready']),(200,True));start.assert_called_once()
        self.assertNotIn('1',self.group.get('backend_start_blocks',{}))
        self.assertNotIn('1',self.group.get('failed_worlds',{}))
        self.assertNotIn('failure',self.group)
        with mock.patch.object(module,'process_state',return_value=False),mock.patch.object(module.psutil,'virtual_memory',return_value=low):
            self.assertNotEqual(self.request('ensure',payload)[1]['failure']['id'],first)

    def test_signed_ensure_port_conflict_is_typed_deduplicated_and_does_not_spawn(self):
        self.enable();payload={'uuid':PLAYER,'name':'ExamplePlayer','world_id':'1'}
        with mock.patch.object(self.gateway,'_memory_available',return_value=True), \
             mock.patch.object(self.gateway,'_busy_port',return_value=True), \
             mock.patch.object(gateway_instances,'launch_instance') as start:
            code,data=self.request('ensure',payload)
            self.assertEqual((code,data['code']),(503,'backend_port_busy'))
            self.assertIn('请联系管理员',data['error'])
            self.assertEqual(self.request('ensure',payload)[1]['failure']['id'],data['failure']['id'])
            start.assert_not_called()
        self.assertNotIn('1',self.group.get('failed_worlds',{}))

    def test_prespawn_launch_failures_return_fixed_code_and_keep_private_details_in_owner_log(self):
        self.enable();payload={'uuid':PLAYER,'name':'ExamplePlayer','world_id':'1'}
        for error in (ValueError('C:\\private\\runtime password=DO_NOT_RENDER'),OSError('C:\\private\\missing.jar')):
            with self.subTest(error=type(error).__name__), \
                 mock.patch.object(self.gateway,'_memory_available',return_value=True), \
                 mock.patch.object(gateway_instances,'launch_instance',side_effect=error), \
                 self.assertLogs(module.LOG,level='ERROR') as logs:
                code,data=self.request('ensure',payload)
            self.assertEqual((code,data['code'],data['ready']),(503,'backend_start_failed',False))
            self.assertIn('请联系管理员',data['error'])
            self.assertNotIn('private',json.dumps(data));self.assertNotIn('DO_NOT_RENDER',json.dumps(data))
            self.assertTrue(any('Gateway backend start failed' in value for value in logs.output))
            self.assertNotIn('1',self.group.get('processes',{}))

    def test_new_gateway_attempt_gets_one_fresh_refusal_event_without_resetting_world_state(self):
        self.enable();payload={'uuid':PLAYER,'name':'ExamplePlayer','world_id':'1'}
        with mock.patch.object(self.gateway,'_memory_available',return_value=False):
            self.group['launch_id']='a'*32
            first=self.request('ensure',payload)[1]['failure']['id']
            self.assertEqual(self.request('ensure',payload)[1]['failure']['id'],first)
            self.group['launch_id']='b'*32
            second=self.request('ensure',payload)[1]['failure']['id']
            self.assertNotEqual(first,second)
            self.assertEqual(self.request('ensure',payload)[1]['failure']['id'],second)
        self.assertNotIn('1',self.group.get('failed_worlds',{}))

    def test_signed_denials_have_machine_codes_without_changing_untrusted_request_errors(self):
        self.enable()
        missing={'uuid':OTHER,'name':'OtherPlayer'}
        for action,payload in [('catalog',missing),('ensure',dict(missing,world_id='1')),('authorize',dict(missing,server_name='world-1'))]:
            code,data=self.request(action,payload)
            self.assertEqual((code,data['code']),(403,'not_whitelisted'))
        for action,extra in [('ensure',{'world_id':'999'}),('authorize',{'server_name':'world-999'})]:
            code,data=self.request(action,{'uuid':PLAYER,'name':'ExamplePlayer',**extra})
            self.assertEqual((code,data['code']),(404,'world_not_found'))
        self.group['shutdown']={'status':'stopping'}
        for action,extra in [('catalog',{}),('ensure',{'world_id':'1'}),('authorize',{'server_name':'world-1'})]:
            code,data=self.request(action,{'uuid':PLAYER,'name':'ExamplePlayer',**extra})
            self.assertEqual((code,data['code']),(403,'gateway_stopping'))
        code,data=self.request('catalog',{'uuid':PLAYER,'name':'ExamplePlayer'},address='100.100.100.100')
        self.assertEqual(code,403);self.assertNotIn('code',data)

    def test_backend_rcon_is_loopback_and_bound_to_expected_pid(self):
        record=self.process_record();self.group['processes']['1']=record
        instance=self.manifest['instances']['1']
        def listener(port,ip='127.0.0.1',pid=1234):return SimpleNamespace(status=module.psutil.CONN_LISTEN,laddr=SimpleNamespace(port=port,ip=ip),pid=pid)
        with mock.patch.object(module,'process_state',return_value=True),mock.patch.object(module.psutil,'net_connections',return_value=[listener(instance['port']),listener(instance['rcon_port'])]):
            target=self.gateway._rcon_target('first','1')
            self.assertEqual(target['host'],'127.0.0.1');self.assertTrue(target['guard']())
            self.group['processes']['1']=self.process_record(pid=9999)
            self.assertFalse(target['guard']())
        self.group['processes']['1']=record
        for ip,pid in [('0.0.0.0',1234),('127.0.0.1',9999)]:
            with mock.patch.object(module,'process_state',return_value=True),mock.patch.object(module.psutil,'net_connections',return_value=[listener(instance['port'],ip,pid),listener(instance['rcon_port'],ip,pid)]):
                self.assertIsNone(self.gateway._rcon_target('first','1'))

    def test_proxy_refuses_offline_authentication_even_if_config_hash_matches(self):
        self.enable();info=self.group['proxy'];path=Path(info['cwd'])/'velocity.toml'
        path.write_bytes(path.read_bytes().replace(b'online-mode = true',b'online-mode = false'))
        info['config_sha256']=self.sha(path)
        with mock.patch.object(module.subprocess,'Popen') as start:
            self.assertRaises(GatewayError,self.gateway._spawn_proxy,'first')
            start.assert_not_called()

    def test_players_online_prevent_shutdown_without_rcon_stop(self):
        self.enable()
        with mock.patch.object(self.gateway,'_all_stopped',return_value=False),mock.patch.object(self.gateway,'_online_total',return_value=1),mock.patch.object(module,'send_rcon') as send:
            code,result=self.gateway.request_shutdown('first')
            self.assertEqual(code,409);self.assertEqual(result['title'],'服务器安全策略中心')
            send.assert_not_called()
        self.assertNotIn('shutdown',self.group)

    def test_stale_heartbeat_refuses_assuming_empty_proxy(self):
        self.enable();self.hearts={'at':self.clock-20,'players':[]};self.gateway.hearts['first']=self.hearts
        with mock.patch.object(self.gateway,'_proxy_alive',return_value=True):
            self.assertRaises(GatewayError,self.gateway._online_total,'first')

    def test_one_minute_shutdown_rechecks_players_at_deadline(self):
        self.enable()
        with mock.patch.object(self.gateway,'_all_stopped',return_value=False),mock.patch.object(self.gateway,'_online_total',return_value=0):
            code,value=self.gateway.request_shutdown('first')
        self.assertEqual(code,202);self.assertEqual(value['deadline'],self.clock+60)
        self.clock+=60
        with mock.patch.object(self.gateway,'_online_total',return_value=1),mock.patch.object(module,'send_rcon') as send:
            self.gateway._tick_group('first')
            send.assert_not_called()
        self.assertEqual(self.group['shutdown']['status'],'cancelled')
        self.assertEqual(self.group['shutdown']['code'],'players_online')

    def test_empty_shutdown_saves_before_stop_and_never_force_kills(self):
        self.enable();self.group['processes']['1']=self.process_record()
        self.group['shutdown']={'status':'scheduled','deadline':self.clock,'notified':[]}
        target={'host':'127.0.0.1','port':32021,'password':'fixture','guard':lambda:True}
        with mock.patch.object(module,'process_state',return_value=True),mock.patch.object(self.gateway,'_online_total',return_value=0),mock.patch.object(self.gateway,'_rcon_target',return_value=target),mock.patch.object(module,'send_rcon',return_value=['There are 0 of a max of 20 players online:']) as send:
            self.gateway._tick_group('first')
            self.assertEqual([row.args[1] for row in send.call_args_list],[['list'],['save-all','stop']])
        self.assertEqual(self.group['shutdown']['status'],'stopping')
        self.clock+=181
        with mock.patch.object(self.gateway,'_all_stopped',return_value=False),mock.patch.object(module.psutil,'Process') as process:
            self.gateway._tick_group('first')
            process.assert_not_called()
        self.assertEqual(self.group['shutdown']['status'],'failed')

    def test_signed_heartbeat_validates_player_identity_and_stopping_flag(self):
        self.enable();self.group['shutdown']={'status':'stopping'}
        code,value=self.request('heartbeat',{'players':[]})
        self.assertEqual(code,200);self.assertTrue(value['stop_proxy'])
        player={'uuid':PLAYER,'name':'ExamplePlayer','server_name':'world-1'}
        code,value=self.request('heartbeat',{'players':[player]})
        self.assertEqual(code,200);self.assertFalse(value['stop_proxy'])
        self.assertEqual(self.request('heartbeat',{'players':[player,player]})[0],400)

    def test_lobby_whitelist_union_is_refreshed_from_worlds_only(self):
        world=Path(self.manifest['instances']['2']['cwd'])/'whitelist.json'
        world.write_text(json.dumps([{'uuid':OTHER,'name':'OtherPlayer'}]),'utf-8')
        lobby=Path(self.manifest['instances']['lobby']['cwd'])/'whitelist.json'
        lobby.write_text(json.dumps([{'uuid':'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa','name':'StaleLobbyOnly'}]),'utf-8')
        self.gateway._sync_lobby_whitelist('first',self.manifest,reload_live=False)
        allowed={item['uuid'] for item in json.loads(lobby.read_text())}
        self.assertEqual(allowed,{PLAYER,OTHER})
        self.assertTrue(self.gateway._allowed_uuid('first','lobby',OTHER))
        self.assertFalse(self.gateway._allowed_uuid('first','lobby','aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'))

    def test_live_lobby_whitelist_reload_is_fixed_and_guarded(self):
        self.group['processes']['lobby']=self.process_record('lobby')
        target={'host':'127.0.0.1','port':32020,'password':'fixture','guard':lambda:True}
        with mock.patch.object(module,'process_state',return_value=True),mock.patch.object(self.gateway,'_rcon_target',return_value=target),mock.patch.object(module,'send_rcon',return_value=['reloaded']) as send:
            self.gateway._sync_lobby_whitelist('first',self.manifest)
        send.assert_called_once_with(target,['whitelist reload'])


    def test_default_entry_prepares_candidate_once_and_throttles(self):
        self.group.update(status='unprepared');self.group.pop('manifest_sha256')
        with mock.patch.object(self.gateway,'action',return_value=(202,{})) as action:
            self.gateway._apply_default_entry('first');self.gateway._apply_default_entry('first')
        action.assert_called_once_with('first','prepare')
        self.assertTrue(self.group['entry_requested'])

    def test_default_entry_respects_explicit_disable_and_busy_source(self):
        self.group['entry_requested']=False
        with mock.patch.object(self.gateway,'action') as action:
            self.gateway._apply_default_entry('first');action.assert_not_called()
        self.group.pop('entry_requested');self.group.update(status='unprepared');self.manager.state='running'
        with mock.patch.object(self.gateway,'action') as action:
            self.gateway._apply_default_entry('first');action.assert_not_called()

    def test_default_entry_enables_prepared_copy(self):
        self.gateway._apply_default_entry('first')
        self.assertTrue(self.group['enabled']);self.assertTrue(self.group['entry_requested'])
        self.assertEqual((self.fixture.source/'world/level.dat').read_bytes(),b'saved world')

    def test_same_port_entry_modes_can_be_enabled_but_active_peer_blocks(self):
        self.manager.config['gateway_default_enabled']=True
        self.manager.servers['peer']=dict(self.entry,id='peer')
        peer={'id':'peer','enabled':True,'processes':{}}
        self.gateway.groups['peer']=peer
        self.assertEqual(self.gateway.action('first','enable')[0],200)
        self.group.update(enabled=False,status='prepared')
        with mock.patch.object(self.gateway,'_all_stopped',side_effect=lambda group:group is not peer):
            self.assertEqual(self.gateway.action('first','enable')[0],409)

    def test_prejoin_launch_starts_proxy_without_lobby_or_world(self):
        self.enable()
        with mock.patch.object(self.gateway,'_prejoin_available',return_value=True), \
             mock.patch.object(self.gateway,'_upgrade_legacy_dependencies'), \
             mock.patch.object(self.gateway,'_sync',return_value=self.manifest), \
             mock.patch.object(self.gateway,'_spawn_proxy') as proxy, \
             mock.patch.object(self.gateway,'_spawn_backend') as backend:
            code,value=self.gateway.launch('first')
        self.assertEqual(code,202);proxy.assert_called_once_with('first');backend.assert_not_called()
        self.assertFalse(self.group['launch_requested'])
        self.assertTrue(self.group['prejoin_selection'])

    def test_prejoin_rejects_lobby_and_pending_selector_counts_as_online(self):
        self.enable();self.group['prejoin_selection']=True
        code,_=self.request('authorize',{'uuid':PLAYER,'name':'ExamplePlayer','server_name':'lobby'})
        self.assertEqual(code,403)
        code,_=self.request('heartbeat',{'players':[{'uuid':PLAYER,'name':'ExamplePlayer','server_name':'pending-selection'}]})
        self.assertEqual(code,200)
        with mock.patch.object(self.gateway,'_proxy_alive',return_value=True):self.assertEqual(self.gateway._online_total('first'),1)

    def test_peer_launch_is_blocked_even_before_its_socket_listens(self):
        self.enable();self.manager.servers['peer']=dict(self.entry,id='peer')
        peer={'id':'peer','enabled':True,'processes':{'proxy':{'pid':4321}}}
        self.gateway.groups['peer']=peer
        with mock.patch.object(self.gateway,'_all_stopped',side_effect=lambda value:value is not peer), \
             mock.patch.object(self.gateway,'_spawn_proxy') as proxy:
            self.assertEqual(self.gateway.launch('first')[0],409)
        proxy.assert_not_called();self.assertNotIn('launch_id',self.group)

    def test_pending_isolated_launch_is_durable_and_blocks_removal(self):
        self.group['backend_pending']={'1':{'generation':'a'*32,'at':self.clock}}
        self.gateway._save()
        restored=GatewayManager(self.manager,self.shutdowns,threading.RLock(),self.base,
            runtime_root=self.root/'gateways',state_root=self.root/'state',components=self.component,
            clock=lambda:self.clock,port_check=lambda port:False)
        self.assertFalse(restored._all_stopped(restored.groups['first']))
        self.assertEqual(restored.groups['first']['backend_pending'],self.group['backend_pending'])
        self.assertEqual(restored.action('first','remove')[0],409)

    def test_isolated_launch_does_not_block_controller_or_duplicate_launch(self):
        started=threading.Event();finish=threading.Event()
        class Pending(Exception):pass
        def launch(*args,**kwargs):
            started.set();finish.wait(5)
            return SimpleNamespace(pid=4321)
        fake=SimpleNamespace(launch=mock.Mock(side_effect=launch),GatewayStartupPending=Pending,recover=mock.Mock())
        with mock.patch.dict(sys.modules,{'gateway_isolation':fake}),mock.patch.object(self.gateway,'_record_process') as record, \
             mock.patch.object(self.gateway,'track_backend_startup'):
            self.gateway._start_isolated_backend('first','1',self.manifest)
            self.assertTrue(started.wait(2));self.assertFalse(self.gateway._all_stopped(self.group))
            self.gateway._recover_isolated_backends('first');fake.recover.assert_not_called()
            self.gateway._spawn_backend('first','1',self.manifest)
            self.assertEqual(fake.launch.call_count,1)
            finish.set();self.gateway.backend_threads[('first','1')].join(3)
            record.assert_called_once();self.assertFalse(self.group['backend_pending'])

    def test_isolated_unknown_supervisor_remains_reserved_until_verified_stopped(self):
        self.group['backend_pending']={'1':{'generation':'a'*32,'at':self.clock}}
        fake=SimpleNamespace(recover=mock.Mock(return_value={'state':'pending','record':None}))
        with mock.patch.dict(sys.modules,{'gateway_isolation':fake}):
            self.gateway._recover_isolated_backends('first')
        self.assertIn('1',self.group['backend_pending']);self.assertFalse(self.gateway._all_stopped(self.group))

    def test_isolated_adoption_failure_keeps_pending_for_retry(self):
        self.group['backend_pending']={'1':{'generation':'a'*32,'at':self.clock}}
        fake=SimpleNamespace(recover=mock.Mock(return_value=SimpleNamespace(pid=4321)))
        with mock.patch.dict(sys.modules,{'gateway_isolation':fake}), \
             mock.patch.object(self.gateway,'_record_process',side_effect=[GatewayError('identity unavailable'),None]), \
             mock.patch.object(self.gateway,'track_backend_startup'):
            with self.assertRaises(GatewayError):self.gateway._recover_isolated_backends('first')
            self.assertIn('1',self.group['backend_pending'])
            self.gateway._recover_isolated_backends('first')
        self.assertFalse(self.group['backend_pending'])

    def test_pending_backend_blocks_shutdown_and_proxy_stop(self):
        self.enable();self.group['backend_pending']={'1':{'generation':'a'*32,'at':self.clock}}
        self.assertEqual(self.gateway.request_shutdown('first')[0],409)
        self.group['shutdown']={'status':'stopping'}
        code,value=self.request('heartbeat',{'players':[]})
        self.assertEqual(code,200);self.assertFalse(value['stop_proxy'])
        self.group['shutdown']={'status':'scheduled','deadline':self.clock-1}
        fake=SimpleNamespace(recover=mock.Mock(return_value={'state':'pending'}))
        with mock.patch.dict(sys.modules,{'gateway_isolation':fake}):self.gateway._tick_group('first')
        self.assertEqual(self.group['shutdown']['status'],'cancelled')

    def test_managed_source_cannot_use_an_unmanaged_manifest(self):
        self.manager.servers['first']['managed']=True
        with self.assertRaisesRegex(GatewayError,'隔离登记'):
            self.gateway._manifest('first')


if __name__=='__main__':unittest.main()
