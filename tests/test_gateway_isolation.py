"""Owner-registration and supervisor lifecycle tests. No JVM/profile is started."""
import copy
import hashlib
import json
import os
from pathlib import Path
import tempfile
import subprocess
import unittest
from unittest.mock import Mock,patch

import gateway_isolation as isolation
import gateway_instances as instances
import isolated_worker as worker
from gateway_security import encode
from world_store import WorldStore


class GatewayIsolationTests(unittest.TestCase):
    def setUp(self):
        self.temp=self.enterContext(tempfile.TemporaryDirectory(prefix='mc-gateway-isolation-'))
        self.root=Path(self.temp).resolve();self.panel=self.root/'panel';self.panel.mkdir()
        self.servers=self.root/'servers';self.servers.mkdir();self.imports=self.root/'imports'
        self.java=self.imports/'runtimes'/'java21'/'bin'/'java.exe';self.java.parent.mkdir(parents=True);self.java.write_bytes(b'trusted-java-fixture')
        self.source=self.servers/'Original';self.source.mkdir()
        for name,value in {'run.bat':'never execute','server.properties':'online-mode=true\nserver-port=25565\nlevel-name=world\nwhite-list=true\n','eula.txt':'eula=true'}.items():(self.source/name).write_text(value)
        (self.source/'world').mkdir();(self.source/'world'/'level.dat').write_bytes(b'original-world')
        libs=self.source/'libraries/net/neoforged/neoforge/21.1.200';libs.mkdir(parents=True)
        (libs/'win_args.txt').write_text('net.neoforged.fml.startup.Server\n--fml.neoForgeVersion 21.1.200\n--fml.mcVersion 1.21.1\n')
        (libs/'runtime.jar').write_bytes(b'runtime-fixture')
        (self.source/'mods').mkdir();(self.source/'mods'/'original.jar').write_bytes(b'original-mod')
        self.entry={'id':'sample','name':'Sample','port':25565,'cwd':str(self.source),'script':str(self.source/'run.bat'),'java':str(self.java),'args':[]}
        bridge=self.root/'bridge.jar';bridge.write_bytes(b'owned-bridge-fixture')
        components={'adapter_id':'neoforge-modern','forwarding':'modern','forwarding_secret':'a'*64,
                    'backend_mods':[{'path':str(bridge),'filename':'bridge.jar','sha256':hashlib.sha256(bridge.read_bytes()).hexdigest()}],
                    'backend_files':{'forwarding.secret':'a'*64+'\n'},'disabled_mods':[],
                    'facts':{'minecraft':'1.21.1','loader':'neoforge','loader_version':'21.1.200','java_major':21}}
        self.group=self.servers/'.panel-gateways'/'sample'
        self.manifest=instances.prepare_group(self.entry,WorldStore(self.entry).snapshot(),self.group,components,{'lobby':32000,'worlds':{'1':32001},'reserved':[25565,25585]},guard=lambda:True)
        self.entry['managed']=True;self.manifest['source_managed']=True
        (self.source/'.isolated-server.json').write_text(json.dumps({'backend':isolation.BACKEND}))
        self.worker_config={'backend':isolation.BACKEND,'active_process_limit':1,'runtimes':{'java21':str(self.java)},'production_firewall_verified':True,'gateway_backend_support':isolation.SUPPORT}
        self.enterContext(patch.object(worker,'SERVER_ROOT',self.servers));self.enterContext(patch.object(worker,'IMPORT_ROOT',self.imports))
        self.enterContext(patch.object(worker,'_read_config',return_value=self.worker_config));self.enterContext(patch.object(isolation,'PANEL_BASE',self.panel))
        self.generation='b'*32;self.write_config();self.register_manifest()
        self.private=isolation._private(self.manifest['instances']['1']['cwd'])

    def write_config(self):
        (self.panel/'config.json').write_bytes(encode({'servers':[self.entry]}))

    def register_manifest(self):
        raw=instances._json(self.manifest);(self.group/'gateway-group.json').write_bytes(raw)
        state=self.panel/'gateway-state';state.mkdir(exist_ok=True)
        (state/'gateways.json').write_bytes(encode({'schema':1,'groups':{'sample':{'id':'sample','root':str(self.group),'manifest_sha256':hashlib.sha256(raw).hexdigest(),'enabled':True,'backend_pending':{'1':{'generation':self.generation,'at':1}}}}}))

    def intent(self,**changes):
        record={'schema':1,'state':'launching','generation':self.generation,'manifest_sha256':hashlib.sha256(instances._json(self.manifest)).hexdigest(),'group_id':'sample','instance_id':'1','at':1}
        record.update(changes);(self.private/'intent.json').write_bytes(encode(record));return record

    def owner(self,**changes):
        record={**self.intent(),'kind':'gateway-supervisor','state':'starting','pid':111,'created':12.5,'cwd':str(self.panel),'java':str(Path(isolation.sys.executable).resolve())}
        record['args']=[record['java'],str(Path(isolation.__file__).resolve()),'--group','sample','--instance','1','--generation',self.generation]
        record.update(changes);(self.private/'supervisor.json').write_bytes(encode(record));return record

    def java_record(self,**changes):
        instance=self.manifest['instances']['1'];record={**self.intent(),'kind':'backend','state':'running','pid':222,'created':13.5,'cwd':instance['cwd'],'java':instance['java'],'args':isolation._java_command(instance)}
        record.update(changes);(self.private/'instance.json').write_bytes(encode(record));return record

    def test_private_registration_and_exact_request(self):
        self.assertEqual(isolation.validate_source(self.entry),self.entry)
        instance=self.manifest['instances']['1']
        result=isolation.validate_gateway_request(self.java,instance['args'],instance['cwd'])
        self.assertEqual(result['instance']['id'],'1')
        self.assertEqual(worker.validate_request(self.java,instance['args'],instance['cwd'],'gateway')[2],Path(instance['cwd']))
        self.assertLessEqual(len(worker.profile_name(instance['cwd'],'gateway')),64)
        self.assertNotEqual(worker.profile_name(instance['cwd'],'gateway'),worker.profile_name(self.source,'server'))

    def test_flag_never_authorizes_an_unregistered_source(self):
        self.entry['managed']=False;self.write_config()
        with self.assertRaises(isolation.GatewayIsolationError):isolation.validate_source({**self.entry,'managed':True})
        with self.assertRaises(isolation.GatewayIsolationError):isolation.recover(self.manifest,'1')

    def test_worker_upgrade_flag_and_production_firewall_are_required(self):
        for key,value in (('gateway_backend_support',None),('production_firewall_verified',False)):
            original=self.worker_config[key];self.worker_config[key]=value
            with self.subTest(key=key),self.assertRaises(isolation.GatewayIsolationError):isolation.validate_source(self.entry)
            self.worker_config[key]=original

    def test_source_marker_and_java_must_remain_registered(self):
        (self.source/'.isolated-server.json').write_text('{}')
        with self.assertRaises(isolation.GatewayIsolationError):isolation.validate_source(self.entry)
        (self.source/'.isolated-server.json').write_text(json.dumps({'backend':isolation.BACKEND}))
        self.worker_config['runtimes']={}
        with self.assertRaises(isolation.GatewayIsolationError):isolation.validate_source(self.entry)

    def test_manifest_hash_and_exact_argument_cwd_are_enforced(self):
        instance=self.manifest['instances']['1']
        for cwd,args in ((self.group,instance['args']),(instance['cwd'],instance['args']+['--arbitrary'])):
            with self.subTest(cwd=str(cwd)),self.assertRaises(isolation.GatewayIsolationError):isolation.validate_gateway_request(self.java,args,cwd)
        (self.group/'gateway-group.json').write_bytes(instances._json(self.manifest)+b' ')
        with self.assertRaises(isolation.GatewayIsolationError):isolation.recover(self.manifest,'1')

    def test_modified_runtime_file_prevents_execution(self):
        instance=self.manifest['instances']['1'];(Path(instance['cwd'])/'mods'/'original.jar').write_bytes(b'tampered')
        with self.assertRaises(ValueError),patch.object(isolation.subprocess,'Popen') as spawn:isolation.launch(self.manifest,'1')
        spawn.assert_not_called()

    def test_logs_are_owner_private_and_forged_manifest_cannot_redirect(self):
        path=isolation.log_path(self.manifest,'1');self.assertEqual(path,self.private/'console.log')
        self.assertFalse(path.is_relative_to(self.group))
        forged=copy.deepcopy(self.manifest);forged['instances']['1']['cwd']=str(self.root/'outside')
        with self.assertRaises(ValueError):isolation.log_path(forged,'1')

    def test_no_intent_is_explicitly_stopped(self):self.assertIsNone(isolation.recover(self.manifest,'1'))

    def test_crash_before_supervisor_record_is_pending_and_never_relaunched(self):
        self.intent()
        with patch.object(isolation.subprocess,'Popen') as spawn,self.assertRaises(isolation.GatewayStartupPending):isolation.launch(self.manifest,'1',timeout=.01)
        spawn.assert_not_called();self.assertEqual(isolation.recover(self.manifest,'1')['state'],'pending')

    def test_live_supervisor_is_pending_including_its_finally_cleanup(self):
        for state in ('starting','running','ended','failed'):
            record=self.owner(state=state)
            with self.subTest(state=state),patch.object(isolation,'_identity',return_value=record):self.assertEqual(isolation.recover(self.manifest,'1')['state'],'pending')

    def test_dead_or_pid_reused_supervisor_is_stopped(self):
        record=self.owner()
        for observed in (None,{**record,'created':99}):
            with self.subTest(observed=observed is None),patch.object(isolation,'_identity',return_value=observed):self.assertIsNone(isolation.recover(self.manifest,'1'))

    def test_same_birth_but_changed_identity_is_unknown_not_stopped(self):
        record=self.owner()
        for field in ('java','cwd','args'):
            changed={**record,field:'unexpected' if field!='args' else ['unexpected']}
            with self.subTest(field=field),patch.object(isolation,'_identity',return_value=changed),self.assertRaises(isolation.GatewayIsolationError):isolation.recover(self.manifest,'1')
        self.assertTrue((self.private/'intent.json').exists())

    def test_java_adoption_returns_actual_pid_and_close_never_owns_job(self):
        self.owner();record=self.java_record()
        with patch.object(isolation,'_identity',side_effect=lambda pid:record if pid==222 else None):
            process=isolation.recover(self.manifest,'1');self.assertEqual(process.pid,222);self.assertIsNone(process.poll())
            process.close();self.assertIsNone(process.poll())
        with patch.object(isolation,'_identity',return_value=None):self.assertEqual(process.poll(),0)

    def test_changed_actual_java_command_cannot_be_adopted(self):
        self.owner();record=self.java_record()
        with patch.object(isolation,'_identity',return_value={**record,'args':[str(self.java),'-version']}),self.assertRaises(isolation.GatewayIsolationError):isolation.recover(self.manifest,'1')

    def test_different_generation_or_hash_is_retained_not_overwritten(self):
        self.owner(generation='c'*32)
        with self.assertRaises(isolation.GatewayIsolationError):isolation.recover(self.manifest,'1')
        self.assertTrue((self.private/'supervisor.json').exists())

    def test_stopped_old_manifest_generation_can_be_archived_for_upgrade(self):
        self.owner(state='ended');self.java_record(state='ended')
        self.manifest['upgrade_note']='new trusted owner version';self.register_manifest()
        with patch.object(isolation,'_identity',return_value=None):self.assertIsNone(isolation.recover(self.manifest,'1'))
        with patch.object(isolation,'_identity',return_value=None),patch.object(isolation.subprocess,'Popen',side_effect=OSError()),self.assertRaises(isolation.GatewayIsolationError):isolation.launch(self.manifest,'1')
        self.assertTrue(list(self.private.glob('instance.json.*.previous')))
        self.assertEqual(json.loads((self.private/'intent.json').read_bytes())['manifest_sha256'],hashlib.sha256(instances._json(self.manifest)).hexdigest())

    def test_live_or_unknown_old_manifest_generation_is_never_overwritten(self):
        owner=self.owner();java=self.java_record()
        self.manifest['upgrade_note']='new trusted owner version';self.register_manifest()
        for observed in ({111:owner},{222:java}):
            with self.subTest(pids=list(observed)),patch.object(isolation,'_identity',side_effect=lambda pid:observed.get(pid)),self.assertRaises(isolation.GatewayIsolationError):isolation.recover(self.manifest,'1')
        (self.private/'supervisor.json').unlink();(self.private/'instance.json').unlink()
        with self.assertRaises(isolation.GatewayIsolationError):isolation.recover(self.manifest,'1')

    def test_supervisor_popen_failure_records_no_future_child(self):
        with patch.object(isolation.subprocess,'Popen',side_effect=OSError('private path hidden')) as spawn,self.assertRaisesRegex(isolation.GatewayIsolationError,'监督程序无法启动'):isolation.launch(self.manifest,'1')
        self.assertIsNone(isolation.recover(self.manifest,'1'));self.assertEqual(spawn.call_count,1)
        command=spawn.call_args.args[0];self.assertTrue(Path(command[0]).name.lower().startswith('python'))
        self.assertEqual(command[1],str(Path(isolation.__file__).resolve()));self.assertNotIn(str(self.java),command)

    def test_launcher_registration_never_overwrites_supervisor_newer_state(self):
        record=None
        def spawned(command,**kwargs):
            nonlocal record
            self.generation=command[-1];record=self.owner(state='failed')
            return Mock(pid=111)
        def identity(pid):return record if pid==111 else None
        with patch.object(isolation.subprocess,'Popen',side_effect=spawned),patch.object(isolation,'_identity',side_effect=identity),self.assertRaises(isolation.GatewayStartupPending):isolation.launch(self.manifest,'1',timeout=.01)
        self.assertEqual(json.loads((self.private/'supervisor.json').read_bytes())['state'],'failed')
        self.assertEqual(json.loads((self.private/'launcher.json').read_bytes())['state'],'starting')

    def test_worker_profile_preparation_validates_before_windows_api(self):
        instance=self.manifest['instances']['1']
        with patch.object(worker,'_Api') as api:
            with self.assertRaises(ValueError):worker.prepare_gateway_profile(instance['cwd'],self.java,['-version'])
            api.assert_not_called()

    def test_cancelled_or_different_reservation_prevents_any_supervisor_spawn(self):
        state=self.panel/'gateway-state'/'gateways.json'
        for key,value in (('enabled',False),('backend_pending',{}),('backend_pending',{'1':{'generation':'c'*32}})):
            self.register_manifest();data=json.loads(state.read_bytes());data['groups']['sample'][key]=value;state.write_bytes(encode(data))
            with self.subTest(key=key,value=value),patch.object(isolation.subprocess,'Popen') as spawn,self.assertRaises(isolation.GatewayIsolationError):isolation.launch(self.manifest,'1',generation=self.generation)
            spawn.assert_not_called()

    def test_gateway_job_policy_matches_single_process_production(self):
        import inspect
        source=inspect.getsource(worker.spawn_isolated)
        self.assertIn("active=1 if mode in {'server','gateway'}",source)
        self.assertIn('0x2000',source)  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE.
        self.assertIn("'S-1-15-3-2','S-1-15-3-3'",source)
        self.assertNotIn('subprocess.Popen',source)
        self.assertLess(source.index('AssignProcessToJobObject'),source.index('ResumeThread'))

    def test_supervisor_rechecks_reservation_after_self_registration(self):
        self.intent();state_path=self.panel/'gateway-state'/'gateways.json'
        state=json.loads(state_path.read_bytes());state['groups']['sample']['backend_pending']={};state_path.write_bytes(encode(state))
        with patch.object(isolation,'_identity',return_value={'pid':os.getpid(),'created':1,'cwd':str(self.panel),'java':isolation.sys.executable,'args':[]}),patch.object(worker,'prepare_gateway_profile') as profile,patch.object(worker,'spawn_isolated') as spawn:
            self.assertEqual(isolation.supervise('sample','1',self.generation),2)
        profile.assert_not_called();spawn.assert_not_called()
        self.assertEqual(json.loads((self.private/'supervisor.json').read_bytes())['state'],'failed')

    def test_supervisor_owns_job_and_records_actual_java_until_exit(self):
        self.intent();real=self.java_record();(self.private/'instance.json').unlink()
        process=Mock(pid=222);process.poll.side_effect=[None,0,0]
        def identity(pid):return real if pid==222 else {'pid':pid,'created':1,'cwd':str(self.panel),'java':isolation.sys.executable,'args':[]}
        with patch.object(isolation,'_identity',side_effect=identity),patch.object(worker,'prepare_gateway_profile') as profile,patch.object(worker,'spawn_isolated',return_value=process) as spawn,patch.object(isolation.time,'sleep'):
            self.assertEqual(isolation.supervise('sample','1',self.generation),0)
        profile.assert_called_once();self.assertEqual(spawn.call_args.kwargs['mode'],'gateway');process.close.assert_called_once()
        saved=json.loads((self.private/'instance.json').read_bytes());self.assertEqual(saved['pid'],222);self.assertEqual(saved['state'],'ended')
        self.assertNotEqual(saved['pid'],json.loads((self.private/'supervisor.json').read_bytes())['pid'])

    @unittest.skipUnless(os.name=='nt','Windows read-only broker policy check')
    def test_broker_admits_only_live_exact_registered_gateway_and_never_outbound(self):
        # Source functions are loaded without their service loop. The only
        # native action is deriving an SID; no profile/firewall/JVM is created.
        work=Path(__file__).resolve().parent.parent
        candidates=(work/'import-network-broker.ps1',work/'scripts'/'import-network-broker.ps1')
        broker=next((path for path in candidates if path.is_file()),candidates[0])
        source=broker.read_text('utf-8');source=source[:source.rindex('\ntry {')]
        quote=lambda value:"'"+str(value).replace("'","''")+"'"
        source=source.replace("$panelConfig='D:\\MinecraftStartPanel\\config.json'",'$panelConfig='+quote(self.panel/'config.json'))
        source=source.replace("$serverRoot='D:\\MinecraftServer'",'$serverRoot='+quote(self.servers))
        source=source.replace("$importRoot='D:\\MinecraftImportWork'",'$importRoot='+quote(self.imports))
        (self.imports/'worker-config.json').write_bytes(encode(self.worker_config))
        record=self.java_record();record['created']=1000;(self.private/'instance.json').write_bytes(encode(record))
        command=subprocess.list2cmdline(record['args'])
        script=self.root/'broker-fixture.ps1'
        script.write_text(source+'\n'+"""
function Get-Process {param($Id,$ErrorAction) [pscustomobject]@{StartTime=([DateTime]'1970-01-01T00:16:40Z').ToLocalTime()}}
function Get-CimInstance {param($ClassName,$Filter,$ErrorAction) [pscustomobject]@{ExecutablePath=JAVA_VALUE;CommandLine=COMMAND_VALUE}}
function Count-Gateways {$registered=Get-RegisteredProfiles;return @($registered.Values | Where-Object {$_ -like '*.gateway.*'}).Count}
$results=@(Count-Gateways)
$recordPath=RECORD_PATH
$record=Get-Content -LiteralPath $recordPath -Raw | ConvertFrom-Json
$record.created=1001;$record | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $recordPath -Encoding UTF8
$results+=Count-Gateways
$record.created=1000;$record.generation='cccccccccccccccccccccccccccccccc';$record | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $recordPath -Encoding UTF8
$results+=Count-Gateways
$record.generation='bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb';$record.state='ended';$record | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $recordPath -Encoding UTF8
$results+=Count-Gateways
$record.state='running';$record | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $recordPath -Encoding UTF8
function Get-CimInstance {param($ClassName,$Filter,$ErrorAction) [pscustomobject]@{ExecutablePath=JAVA_VALUE;CommandLine='java.exe -version'}}
$results+=Count-Gateways
function Get-CimInstance {param($ClassName,$Filter,$ErrorAction) [pscustomobject]@{ExecutablePath=JAVA_VALUE;CommandLine=COMMAND_VALUE}}
$workerPath=WORKER_PATH
$worker=Get-Content -LiteralPath $workerPath -Raw | ConvertFrom-Json
$worker.gateway_backend_support='disabled';$worker | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $workerPath -Encoding UTF8
$results+=Count-Gateways
$results | ConvertTo-Json -Compress
""".replace('JAVA_VALUE',quote(self.java)).replace('COMMAND_VALUE',quote(command)).replace('RECORD_PATH',quote(self.private/'instance.json')).replace('WORKER_PATH',quote(self.imports/'worker-config.json')),'utf-8-sig')
        powershell=Path(os.environ['SystemRoot'])/'System32/WindowsPowerShell/v1.0/powershell.exe'
        result=subprocess.run([str(powershell),'-NoProfile','-ExecutionPolicy','Bypass','-File',str(script),'-Once'],capture_output=True,timeout=30)
        self.assertEqual(result.returncode,0,result.stderr.decode(errors='replace'))
        self.assertEqual(json.loads(result.stdout),[1,0,0,0,0,0])
        complete=broker.read_text('utf-8')
        self.assertIn('FwpmEngineOpen0',complete);self.assertIn('FwpmTransactionBegin0',complete)
        self.assertIn('New-Object MinecraftInboundLease',complete)
        self.assertNotIn('ProcessStartInfo',complete)
        self.assertNotIn('NetworkIsolationSetAppContainerConfig',complete)
        self.assertNotIn('LoopbackExempt -a',complete)


if __name__=='__main__':unittest.main()
