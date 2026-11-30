"""Import transaction tests using temporary trees and mocked contained Java only."""
import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace
import zipfile

import pack_imports as imports
from pack_analysis import PackError


class FakeManager:
    def __init__(self):
        self.servers = {}
        self.lock = threading.RLock()
        self.add_error = None
        self.added = []

    def add_server(self, entry, config_path):
        if self.add_error:
            raise self.add_error
        self.added.append(dict(entry))
        self.servers[entry['id']] = dict(entry)


class ImportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mc-import-test-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.server_root = self.root/'servers'
        self.server_root.mkdir()
        self.config = {'import_root': str(self.root/'imports'), 'server_root': str(self.server_root)}
        self.manager = FakeManager()
        self.service = imports.ImportService(self.config, self.manager, self.root/'config.json')
        # Do not depend on this machine's free disk space, installed Java or network.
        self.disk = patch.object(imports.shutil, 'disk_usage', return_value=Mock(free=1000*1024**3))
        self.disk.start()
        self.addCleanup(self.disk.stop)

    def create(self, size=4, **changes):
        payload = {'filename': 'Example.zip', 'size': size, 'kind': 'auto', 'name': '', 'accept_eula': True}
        payload.update(changes)
        status, body = self.service.create(payload)
        self.assertEqual(status, 201, body)
        return body['job']['id']

    def fixture_zip(self):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, 'w') as archive:
            archive.writestr('Wrapped/manifest.json', json.dumps({
                'manifestType': 'minecraftModpack', 'manifestVersion': 1,
                'name': 'Example Pack', 'version': '1.0',
                'minecraft': {'version': '1.20.1', 'modLoaders': [{'id': 'forge-47.3.12', 'primary': True}]},
                'overrides': 'overrides', 'files': []}))
            archive.writestr('Wrapped/overrides/config/game.toml', 'safe=true')
            archive.writestr('Wrapped/run.bat', 'DO NOT EXECUTE')
        return stream.getvalue()

    def queued(self):
        raw = self.fixture_zip()
        key = self.create(len(raw))
        status, body = self.service.upload(key, 0, len(raw), io.BytesIO(raw))
        self.assertEqual(status, 200, body)
        return key

    @staticmethod
    def fake_prepare(analysis, extracted, destination, cache, notify):
        destination = Path(destination)
        destination.mkdir()
        (destination/'server.jar').write_bytes(b'fixture official runtime')
        (destination/'config').mkdir()
        (destination/'config'/'game.toml').write_text('safe=true')
        (destination/'__import_test_world').mkdir()
        (destination/'__import_test_world'/'level.dat').write_bytes(b'test world')
        return {'java': 'unused-host-java', 'java_major': 17, 'arguments': ['-jar', 'server.jar'], 'removed_client_mods': ['mods/client-only.jar']}

    def worker(self, key, *, outcome=None, prepare_error=None, profile_error=None, firewall=True, port_allocator=None):
        outcome = outcome or {'passed': True, 'timed_out': False, 'log_tail': 'Done (0.2s)! Saved the game'}
        config = {'runtimes': {'java17': str(self.root/'trusted'/'java.exe')}, 'production_firewall_verified': firewall}
        prepare = Mock(side_effect=prepare_error or self.fake_prepare)
        with patch.object(imports, 'prepare_pack', prepare), \
             patch.object(imports.isolated_worker, '_read_config', return_value=config), \
             patch.object(imports.isolated_worker, 'run_isolated', return_value=outcome) as run, \
             patch.object(imports.isolated_worker, 'prepare_server_profile', side_effect=profile_error) as profile, \
             patch.object(imports, 'next_port', port_allocator or Mock(return_value=25569)):
            self.assertTrue(imports._PIPELINE.acquire(blocking=False))
            self.service._pipeline(key)
        return prepare, run, profile

    def test_create_persists_private_job_and_safe_public_shape(self):
        key = self.create()
        job = self.service.jobs[key]
        self.assertEqual(job['status'], 'uploading')
        self.assertEqual(json.loads((self.service._dir(key)/'job.json').read_text('utf-8'))['size'], 4)
        _, response = self.service.get(key)
        self.assertNotIn('accept_eula', response['job'])
        self.assertNotIn('kind', response['job'])
        self.assertEqual(len(key), 32)

    def test_create_requires_eula_and_rejects_unknown_fields(self):
        base = {'filename': 'a.zip', 'size': 4, 'kind': 'auto', 'name': '', 'accept_eula': True}
        for updates in ({'accept_eula': False}, {'unexpected': 1}, {'size': True}, {'kind': 'script'}, {'filename': '../a.zip'}, {'filename': 'a.exe'}, {'name': 'x'*81}):
            with self.subTest(updates=updates):
                self.assertEqual(self.service.create(dict(base, **updates))[0], 400)
        self.assertEqual(self.service.jobs, {})

    def test_account_required_rejects_missing_uuid_before_loading_or_allocating(self):
        self.config['users_required']=True
        payload={'filename':'a.zip','size':4,'kind':'auto','name':'','accept_eula':True}
        creator={'id':'site-owner','username':'owner','minecraft_name':'FixturePlayer'}
        with patch.object(self.service,'_load') as load:
            for identity in (None,creator,dict(creator,minecraft_uuid='bad')):
                status,body=self.service.create(payload,creator=identity)
                self.assertEqual(status,422,body)
            load.assert_not_called()
        self.assertEqual(self.service.jobs,{})

    def test_creator_is_separate_from_payload_and_private_job_stores_only_safe_fields(self):
        creator={'id':'site-owner','username':'owner','minecraft_name':'FixturePlayer','minecraft_uuid':'11111111-2222-4333-8444-555555555555','password':'private-account-password'}
        payload={'filename':'a.zip','size':4,'kind':'auto','name':'','accept_eula':True}
        self.assertEqual(self.service.create(dict(payload,creator=creator))[0],400)
        status,body=self.service.create(payload,creator=creator)
        self.assertEqual(status,201,body)
        job=self.service.jobs[body['job']['id']]
        self.assertNotIn('password',job['creator'])
        self.assertEqual(job['creator']['minecraft_uuid'],creator['minecraft_uuid'])
        self.assertNotIn('creator',body['job'])

    def test_promoted_server_has_verified_creator_whitelist_and_op_level_four(self):
        key=self.queued()
        self.service.jobs[key]['creator']={'id':'site-owner','username':'owner','minecraft_name':'FixturePlayer','minecraft_uuid':'11111111-2222-4333-8444-555555555555'}
        self.worker(key)
        job=self.service.jobs[key]
        self.assertEqual(job['status'],'ready',job.get('message'))
        entry=self.manager.added[0];directory=Path(entry['cwd'])
        self.assertEqual(entry['creator_id'],'site-owner')
        self.assertEqual(json.loads((directory/'whitelist.json').read_text()),[{'uuid':'11111111-2222-4333-8444-555555555555','name':'FixturePlayer'}])
        self.assertEqual(json.loads((directory/'ops.json').read_text())[0]['level'],4)
        self.assertTrue(json.loads((directory/'ops.json').read_text())[0]['bypassesPlayerLimit'])
        text=(directory/'server.properties').read_text()
        for line in ('white-list=true','enforce-whitelist=true','op-permission-level=4'):
            self.assertIn(line,text)

    def test_create_enforces_upload_size_free_space_and_storage(self):
        payload = {'filename': 'a.zip', 'size': imports.MAX_UPLOAD+1, 'kind': 'auto', 'name': '', 'accept_eula': True}
        self.assertEqual(self.service.create(payload)[0], 400)
        payload['size'] = 4
        with patch.object(imports.shutil, 'disk_usage', return_value=Mock(free=imports.MIN_FREE)):
            self.assertEqual(self.service.create(payload)[0], 507)
        with patch.object(imports, 'tree_bytes', return_value=imports.MAX_STORAGE):
            self.assertEqual(self.service.create(payload)[0], 507)

    def test_create_limits_outstanding_jobs(self):
        for _ in range(8):
            self.create()
        self.assertEqual(self.service.create({'filename':'a.zip', 'size':4, 'kind':'auto', 'name':'', 'accept_eula':True})[0], 409)

    def test_chunk_offsets_queue_only_after_exact_completion(self):
        key = self.create(6)
        self.assertEqual(self.service.upload(key, 0, 3, io.BytesIO(b'abc'))[0], 200)
        self.assertEqual(self.service.jobs[key]['status'], 'uploading')
        self.assertEqual(self.service.upload(key, 0, 3, io.BytesIO(b'bad'))[0], 409)
        self.assertEqual(self.service.upload(key, 3, 4, io.BytesIO(b'defg'))[0], 409)
        self.assertEqual(self.service.upload(key, 3, 3, io.BytesIO(b'def'))[0], 200)
        self.assertEqual(self.service.jobs[key]['status'], 'queued')
        self.assertEqual((self.service._dir(key)/'upload.zip').read_bytes(), b'abcdef')
        self.assertEqual(self.service.upload(key, 6, 1, io.BytesIO(b'g'))[0], 409)

    def test_incomplete_chunk_rolls_back_bytes_and_progress_then_retries(self):
        key = self.create(6)
        self.service.upload(key, 0, 3, io.BytesIO(b'abc'))
        self.assertEqual(self.service.upload(key, 3, 3, io.BytesIO(b'd'))[0], 400)
        self.assertEqual(self.service.jobs[key]['uploaded'], 3)
        self.assertEqual((self.service._dir(key)/'upload.zip').read_bytes(), b'abc')
        self.assertEqual(self.service.upload(key, 3, 3, io.BytesIO(b'def'))[0], 200)

    def test_invalid_chunk_parameters_and_unknown_job(self):
        key = self.create()
        for offset, size in ((True, 1), (-1, 1), (0, 0), (0, imports.CHUNK_SIZE+1), (0, True)):
            self.assertEqual(self.service.upload(key, offset, size, io.BytesIO(b'x'))[0], 400)
        self.assertEqual(self.service.upload('f'*32, 0, 1, io.BytesIO(b'x'))[0], 404)
        self.assertEqual(self.service.start(key)[0], 409)
        self.assertEqual(self.service.start('f'*32)[0], 404)

    def test_upload_concurrency_limits_leave_progress_unchanged(self):
        key = self.create()
        self.service.upload_slots.acquire()
        self.service.upload_slots.acquire()
        try:
            self.assertEqual(self.service.upload(key, 0, 1, io.BytesIO(b'x'))[0], 503)
        finally:
            self.service.upload_slots.release()
            self.service.upload_slots.release()
        self.assertEqual(self.service.jobs[key]['uploaded'], 0)

    def test_per_job_chunk_lock_rejects_concurrent_writer(self):
        key = self.create()
        lock = self.service.upload_locks.setdefault(key, threading.Lock())
        lock.acquire()
        try:
            self.assertEqual(self.service.upload(key, 0, 1, io.BytesIO(b'x'))[0], 409)
        finally:
            lock.release()
        self.assertEqual(self.service.jobs[key]['uploaded'], 0)

    def test_next_port_fills_the_first_gap_before_higher_registered_and_directory_ports(self):
        (self.server_root/'Existing_(25568)').mkdir()
        (self.server_root/'irrelevant_(60000).txt').write_text('not a directory')
        existing = [{'port':25565}, {'port':25567}]
        self.assertEqual(imports.next_port(existing, self.server_root, lambda p: True), 25566)
        self.assertEqual(existing, [{'port':25565}, {'port':25567}])
        (self.server_root/'Unregistered_(25566)').mkdir()
        self.assertEqual(imports.next_port(existing, self.server_root, lambda p: True), 25569)
        empty = self.root/'empty-server-root'
        empty.mkdir()
        self.assertEqual(imports.next_port([], empty, lambda p: True), 25565)

    def test_next_port_skips_game_and_rcon_collisions(self):
        checked = []
        def available(port):
            checked.append(port)
            return port not in {25566, 25587}
        self.assertEqual(imports.next_port([{'port':25565}], self.server_root, available), 25568)
        self.assertIn(25587, checked)
        # A lower hole may be reused even when another server uses a high port.
        self.assertEqual(imports.next_port([{'port':25565}, {'port':25584}], self.server_root, lambda p: True), 25566)
        # A game port cannot use another game's +20, nor make its own +20 hit a game.
        self.assertEqual(imports.next_port([{'port':25545}, {'port':25586}], self.server_root, lambda p: True), 25567)

    def test_next_port_exhaustion_reports_error(self):
        with self.assertRaises(PackError):
            imports.next_port([{'port':65515}], self.server_root, lambda p: False)

    def test_next_port_reuses_the_first_server_slot_after_it_is_deleted(self):
        remaining = [{'port':25566}, {'port':25569}]
        self.assertEqual(imports.next_port(remaining, self.server_root, lambda p: True),25565)
        # A retained backup outside the server root does not reserve its old slot.
        backup = self.root/'backups'/'Deleted_(25565)'
        backup.mkdir(parents=True)
        (backup/'server.properties').write_text('server-port=25565\nrcon.port=25585\n')
        self.assertEqual(imports.next_port(remaining, self.server_root, lambda p: True),25565)
        self.assertEqual(remaining,[{'port':25566},{'port':25569}])

    def test_next_port_reserves_explicit_rcon_and_pending_listener_ports(self):
        self.assertEqual(imports.next_port([{'port':25600,'rcon_port':25565}],
            self.server_root,lambda p:True),25566)
        self.assertEqual(imports.next_port([],self.server_root,lambda p:True,
            reserved_ports={25565,25586}),25567)

    def test_next_port_uses_the_last_legal_pair_when_lower_slots_are_busy(self):
        self.assertEqual(imports.next_port([],self.server_root,
            lambda port:port in {65515,65535}),65515)

    def test_real_import_publication_fills_a_gap_but_honors_active_and_queued_job_reservations(self):
        active = self.create()
        self.service.jobs[active].update(status='registering',processing=True,reserved_port=25565)
        queued = self.create()
        self.service.jobs[queued].update(status='queued',processing=True,result={'port':25566,'rcon_port':25586})
        remaining=self.root/'remaining-server';remaining.mkdir()
        (remaining/'server.properties').write_text('server-port=25569\nrcon.password=fixture-only\n')
        self.manager.servers['remaining']={'port':25569,'cwd':str(remaining)}
        key = self.queued()
        with patch.object(imports,'port_free',return_value=True):
            self.worker(key,port_allocator=imports.next_port)
        self.assertEqual(self.service.jobs[key]['status'],'ready')
        self.assertEqual(self.manager.added[0]['port'],25567)
        self.assertEqual(self.service.jobs[key]['reserved_port'],25567)
        self.assertEqual(self.service.jobs[active]['reserved_port'],25565)
        self.assertEqual(self.manager.servers['remaining']['port'],25569)

    def test_deleted_servers_are_not_reserved_by_successful_or_failed_task_history(self):
        for status in ('ready','failed','interrupted'):
            old = self.create()
            self.service.jobs[old].update(status=status,processing=False,reserved_port=25565,
                result={'port':25565,'rcon_port':25585})
        key = self.queued()
        with patch.object(imports,'port_free',return_value=True):
            self.worker(key,port_allocator=imports.next_port)
        self.assertEqual(self.service.jobs[key]['status'],'ready')
        self.assertEqual(self.manager.added[0]['port'],25565)
        self.assertEqual(self.service.jobs[key]['result']['rcon_port'],25585)

    def test_import_preserves_prepared_gateway_backend_reservations_until_group_is_removed(self):
        self.manager.gateway=SimpleNamespace(lock=threading.RLock(),groups={
            'prepared':{'status':'prepared','enabled':False,'allocated_ports':[25565,25546]}})
        key=self.queued()
        with patch.object(imports,'port_free',return_value=True):
            self.worker(key,port_allocator=imports.next_port)
        # 25565 is a prepared backend; 25566 is another backend's RCON listener.
        self.assertEqual(self.service.jobs[key]['status'],'ready')
        self.assertEqual(self.manager.added[0]['port'],25567)
        self.manager.gateway.groups.clear()
        self.manager.servers.clear()
        next_key=self.queued()
        with patch.object(imports,'port_free',return_value=True):
            self.worker(next_key,port_allocator=imports.next_port)
        self.assertEqual(self.manager.added[-1]['port'],25565)

    def test_public_logs_redact_host_paths_named_credentials_and_fleet_password(self):
        old = self.root/'old'
        old.mkdir()
        (old/'server.properties').write_text('rcon.password=fixture-fleet-password\n')
        self.manager.servers['old'] = {'cwd':str(old), 'port':25565}
        key = self.create()
        self.service.jobs[key]['analysis'] = {'name':'Pack', 'minecraft':'1.20.1', 'root_relative':'private/root', 'references':[{'token':'private-token'}]}
        # Distinct canaries cannot accidentally match a random hexadecimal job ID.
        self.service._note(key, 'password=fixture-sensitive-password-value token:fixture-sensitive-token-value api_key=fixture-sensitive-key-value D:\\Private\\secret.txt fixture-fleet-password')
        public = self.service.get(key)[1]['job']
        serialized = json.dumps(public, ensure_ascii=False)
        for private in ('fixture-sensitive-password-value', 'fixture-sensitive-token-value', 'fixture-sensitive-key-value', 'D:\\Private', 'fixture-fleet-password', 'private/root', 'private-token'):
            self.assertNotIn(private, serialized)
        self.assertIn('[已隐藏]', public['log_tail'])
        self.assertIn('[本机路径]', public['log_tail'])

    def test_worker_failure_never_promotes_or_registers(self):
        key = self.queued()
        _, run, profile = self.worker(key, outcome={'passed':False, 'timed_out':True, 'log_tail':'Missing required dependency'})
        self.assertEqual(self.service.jobs[key]['status'], 'failed')
        self.assertIn('测试超时', self.service.jobs[key]['message'])
        self.assertIn('Missing required dependency', self.service.get(key)[1]['job']['log_tail'])
        self.assertEqual(self.manager.added, [])
        self.assertEqual(list(self.server_root.iterdir()), [])
        run.assert_called_once()
        profile.assert_not_called()
        self.assertFalse(imports._PIPELINE.locked())

    def test_worker_startup_crash_reports_the_specific_mod_before_generic_timeout(self):
        key = self.queued()
        reason = '服务端启动异常：Caught exception from Tombstone (tombstone)；java.lang.NoClassDefFoundError: net/minecraft/client/multiplayer/WorldClient'
        _,run,profile = self.worker(key,outcome={'passed':False,'timed_out':True,
            'startup_failure':reason,'log_tail':'Fatal startup stack retained'})
        job = self.service.get(key)[1]['job']
        self.assertEqual(job['status'],'failed');self.assertIn('Tombstone',job['message'])
        self.assertIn('WorldClient',job['message']);self.assertNotIn('测试超时',job['message'])
        self.assertIn('Fatal startup stack retained',job['log_tail'])
        self.assertEqual(self.manager.added,[]);run.assert_called_once();profile.assert_not_called()
        self.assertFalse(imports._PIPELINE.locked())

    def test_worker_startup_failure_uses_existing_private_data_redaction(self):
        key = self.queued()
        reason = '服务端启动异常：Caught exception from Example；password=fixture-password-value D:\\Private\\mod.jar'
        self.worker(key,outcome={'passed':False,'timed_out':False,'startup_failure':reason,'log_tail':''})
        job = self.service.get(key)[1]['job']
        text = json.dumps(job,ensure_ascii=False)
        self.assertNotIn('fixture-password-value',text);self.assertNotIn('D:\\Private',text)
        self.assertIn('[已隐藏]',job['message']);self.assertIn('[本机路径]',job['message'])

    def test_prepare_failure_does_not_run_uploaded_code_or_register(self):
        key = self.queued()
        _, run, profile = self.worker(key, prepare_error=PackError('Cannot prepare fixture'))
        self.assertEqual(self.service.jobs[key]['status'], 'failed')
        self.assertIn('Cannot prepare fixture', self.service.jobs[key]['message'])
        run.assert_not_called()
        profile.assert_not_called()
        self.assertEqual(self.manager.added, [])

    def test_current_failure_diagnosis_is_persisted_and_public_without_retry_or_publish(self):
        key=self.queued()
        reason='服务端启动异常：Caught exception from Example (example)；java.lang.NoClassDefFoundError: net/minecraft/client/multiplayer/WorldClient'
        _,run,profile=self.worker(key,outcome={'passed':False,'startup_failure':reason,'log_tail':reason,'timed_out':False})
        job=self.service.get(key)[1]['job']
        self.assertEqual(job['status'],'failed');self.assertIn('diagnosis',job)
        self.assertIn('example',job['diagnosis']['mod'].lower())
        self.assertFalse(job['diagnosis']['automatic_repair'])
        self.assertTrue(job['diagnosis']['suggestions']);self.assertEqual(job['repair_attempts'],0)
        saved=json.loads((self.service._dir(key)/'job.json').read_text('utf-8'))
        self.assertEqual(saved['diagnosis'],self.service.jobs[key]['diagnosis'])
        run.assert_called_once();profile.assert_not_called();self.assertEqual(self.manager.added,[])

    def test_preparation_failure_also_has_bounded_actionable_diagnosis(self):
        key=self.queued()
        _,run,_=self.worker(key,prepare_error=PackError('CurseForge API 未配置，仍有缺失文件 password=fixture-key-value D:\\Private\\archive.zip'))
        job=self.service.get(key)[1]['job'];text=json.dumps(job['diagnosis'],ensure_ascii=False)
        self.assertEqual(job['status'],'failed');self.assertTrue(job['diagnosis']['suggestions'])
        self.assertNotIn('fixture-key-value',text);self.assertNotIn('D:\\Private',text)
        run.assert_not_called();self.assertEqual(self.manager.added,[])

    def test_known_repairs_run_one_verification_pass_and_never_retry_after_a_failed_boot(self):
        key=self.queued()
        def prepare(*args):
            plan=self.fake_prepare(*args);plan['compatibility_fixes']=['已应用经过验证的模组修复'];return plan
        prepared,run,profile=self.worker(key,prepare_error=prepare,outcome={'passed':False,'startup_failure':'服务端启动异常：another unknown failure','log_tail':'','timed_out':False})
        job=self.service.get(key)[1]['job']
        self.assertEqual(job['repair_attempts'],1)
        self.assertEqual(job['analysis']['compatibility_fixes'],['已应用经过验证的模组修复'])
        prepared.assert_called_once();run.assert_called_once();profile.assert_not_called()
        self.assertEqual(self.manager.added,[])

    def test_public_diagnosis_whitelists_fields_and_reapplies_privacy_filter_after_reload(self):
        key=self.create();old=self.root/'old';old.mkdir();(old/'server.properties').write_text('rcon.password=private-fleet-password\n')
        self.manager.servers['old']={'cwd':str(old),'port':25565}
        self.service.jobs[key]['diagnosis']={'code':'unknown','title':'Failure','summary':'private-fleet-password',
            'mod':'Example','details':'token=private-token-value /home/owner/private.jar','suggestions':['核实依赖'],'automatic_repair':False,
            'private_path':'D:\\Private\\config.json','credentials':{'password':'sensitive'}}
        self.service.jobs[key]['repair_attempts']=999
        self.service.jobs[key]['analysis']={'compatibility_fixes':['private-fleet-password D:\\Private\\cache.jar', {'secret':'not a string'}]}
        self.service._save(self.service.jobs[key]);self.service.loaded=False
        job=self.service.get(key)[1]['job'];text=json.dumps(job,ensure_ascii=False)
        for value in ('private-fleet-password','private-token-value','/home/owner','D:\\Private','credentials','sensitive'):
            self.assertNotIn(value,text)
        self.assertLessEqual(job['repair_attempts'],1)
        self.assertNotIn('private_path',job['diagnosis'])

    def test_path_traversal_zip_fails_before_prepare_or_boot(self):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, 'w') as archive:
            archive.writestr('../escaped.txt', 'never written')
        raw = stream.getvalue()
        key = self.create(len(raw))
        self.service.upload(key, 0, len(raw), io.BytesIO(raw))
        prepare, run, profile = self.worker(key)
        self.assertEqual(self.service.jobs[key]['status'], 'failed')
        prepare.assert_not_called()
        run.assert_not_called()
        profile.assert_not_called()
        self.assertFalse((self.service._dir(key)/'escaped.txt').exists())
        self.assertEqual(self.manager.added, [])

    def test_passing_boot_cannot_publish_without_verified_production_firewall(self):
        key = self.queued()
        _, run, profile = self.worker(key, firewall=False)
        run.assert_called_once()
        profile.assert_not_called()
        self.assertEqual(self.service.jobs[key]['status'], 'failed')
        self.assertIn('生产隔离网络尚未配置', self.service.jobs[key]['message'])
        self.assertEqual(list(self.server_root.iterdir()), [])
        self.assertEqual(self.manager.added, [])

    def test_success_real_zip_analysis_mock_boot_then_atomic_registration(self):
        key = self.queued()
        prepare, run, profile = self.worker(key)
        job = self.service.jobs[key]
        self.assertEqual(job['status'], 'ready')
        self.assertEqual(job['result']['port'], 25569)
        self.assertEqual(job['result']['rcon_port'], 25589)
        analysis = prepare.call_args.args[0]
        self.assertEqual(analysis['minecraft'], '1.20.1')
        self.assertEqual(analysis['loader_version'], '47.3.12')
        self.assertEqual(analysis['root_relative'], 'Wrapped')
        self.assertEqual(len(self.manager.added), 1)
        entry = self.manager.added[0]
        destination = Path(entry['cwd'])
        self.assertEqual(destination.parent, self.server_root)
        self.assertEqual(destination.name, 'Example Pack_(25569)')
        self.assertFalse((self.service._dir(key)/'sandbox').exists())
        self.assertFalse((destination/'__import_test_world').exists())
        marker = json.loads((destination/'.isolated-server.json').read_text('utf-8'))
        self.assertEqual(marker['import_id'], key)
        self.assertEqual(marker['arguments'], ['-jar', 'server.jar'])
        bat = (destination/'run.bat').read_text('utf-8')
        self.assertIn('managed_server.py', bat)
        self.assertNotIn('DO NOT EXECUTE', bat)
        self.assertTrue(bat.rstrip().endswith('exit /b %ERRORLEVEL%'))
        self.assertNotRegex(bat.lower(),r'(?m)^\s*(?:@?pause\b|choice\b)')
        properties = (destination/'server.properties').read_text('ascii')
        self.assertIn('server-port=25569\n', properties)
        self.assertIn('rcon.port=25589\n', properties)
        self.assertIn('online-mode=true\n', properties)
        self.assertIn('仅供 Tailscale', job['message'])
        self.assertIn('正版身份验证', job['message'])
        self.assertTrue(entry['managed'])
        profile.assert_called_once_with(destination, str(self.root/'trusted'/'java.exe'))
        self.assertTrue(run.call_args.kwargs['stop_when_ready'])
        self.assertEqual(run.call_args.kwargs['timeout'], 600)

    def test_registration_failure_rolls_promoted_tree_back(self):
        key = self.queued()
        self.manager.add_error = OSError('config write failed fixture')
        self.worker(key)
        self.assertEqual(self.service.jobs[key]['status'], 'failed')
        self.assertEqual(list(self.server_root.iterdir()), [])
        self.assertTrue((self.service._dir(key)/'sandbox'/'server.jar').exists())
        self.assertEqual(self.manager.servers, {})

    def test_profile_failure_rolls_promoted_tree_back(self):
        key = self.queued()
        self.worker(key, profile_error=imports.isolated_worker.SandboxUnavailable('fixture profile failure'))
        self.assertEqual(self.service.jobs[key]['status'], 'failed')
        self.assertEqual(list(self.server_root.iterdir()), [])
        self.assertTrue((self.service._dir(key)/'sandbox'/'server.jar').exists())
        self.assertEqual(self.manager.added, [])

    def test_restart_recovers_active_unregistered_job_as_interrupted(self):
        key = self.create()
        self.service.jobs[key].update(status='testing', stage='testing')
        self.service._save(self.service.jobs[key])
        restarted = imports.ImportService(self.config, self.manager, self.root/'config.json')
        public = restarted.get(key)[1]['job']
        self.assertEqual(public['status'], 'interrupted')
        self.assertIn('未发布的项目不会启动', public['message'])
        self.assertEqual(self.manager.added, [])

    def test_restart_recovers_registered_job_without_duplicate_registration(self):
        key = self.create()
        self.service.jobs[key].update(status='registering', stage='registering')
        self.service._save(self.service.jobs[key])
        self.manager.servers['already'] = {'id':'already', 'name':'Saved Pack', 'port':25577, 'import_id':key}
        restarted = imports.ImportService(self.config, self.manager, self.root/'config.json')
        public = restarted.get(key)[1]['job']
        self.assertEqual(public['status'], 'ready')
        self.assertEqual(public['result'], {'id':'already', 'name':'Saved Pack', 'port':25577, 'rcon_port':25597, 'client':None})
        self.assertEqual(self.manager.added, [])

    def test_restart_keeps_partial_upload_resumable_and_ignores_malformed_jobs(self):
        key = self.create(6)
        self.service.upload(key, 0, 3, io.BytesIO(b'abc'))
        bad = self.service.root/'jobs'/('f'*32)
        bad.mkdir()
        (bad/'job.json').write_text('{bad JSON')
        restarted = imports.ImportService(self.config, self.manager, self.root/'config.json')
        self.assertEqual(restarted.get(key)[1]['job']['uploaded'], 3)
        self.assertEqual(restarted.upload(key, 3, 3, io.BytesIO(b'def'))[0], 200)
        self.assertEqual(len(restarted.list()), 1)

    def test_test_properties_disable_remote_control_and_use_disposable_world(self):
        values = imports.properties('含中文测试', 25565, 'fixture', testing=True)
        self.assertIn('online-mode=false\n', values)
        self.assertIn('enable-rcon=false\n', values)
        self.assertIn('enable-query=false\n', values)
        self.assertIn('level-name=__import_test_world\n', values)
        self.assertIn('motd=\\u542b', values)
        self.assertTrue(values.isascii())

    def test_production_properties_require_official_player_authentication(self):
        values = imports.properties('正式服务器', 25565, 'fixture', testing=False)
        self.assertIn('online-mode=true\n', values)
        self.assertNotIn('online-mode=false\n', values)
        self.assertIn('enable-rcon=true\n', values)
        self.assertIn('server-port=25565\n', values)
        self.assertIn('rcon.port=25585\n', values)


if __name__ == '__main__':
    unittest.main()
