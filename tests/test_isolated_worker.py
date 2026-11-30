"""Policy and lifecycle tests; never create profiles or execute uploaded programs."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import isolated_worker as worker


class WorkerPolicyTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.import_root=self.root/'imports';self.server_root=self.root/'servers'
        self.java=self.import_root/'runtimes'/'java17'/'bin'/'java.exe'
        self.java.parent.mkdir(parents=True);self.java.write_bytes(b'trusted-java-placeholder')
        self.cwd=self.import_root/'jobs'/('a'*32)/'sandbox';self.cwd.mkdir(parents=True)
        self.config={'backend':'windows-appcontainer-v1','active_process_limit':1,
                     'runtimes':{'java17':str(self.java)},'production_firewall_verified':False}
        self.enterContext(patch.object(worker,'IMPORT_ROOT',self.import_root))
        self.enterContext(patch.object(worker,'SERVER_ROOT',self.server_root))
        self.enterContext(patch.object(worker,'_read_config',return_value=self.config))

    def test_accepts_only_registered_java_and_exact_job_directory(self):
        _,java,cwd,args=worker.validate_request(self.java,['-version'],self.cwd)
        self.assertEqual(java,self.java);self.assertEqual(cwd,self.cwd);self.assertEqual(args,['-version'])

    def test_unknown_executable_and_uploaded_java_are_rejected(self):
        for executable in (self.cwd/'java.exe',Path(r'C:\Windows\System32\cmd.exe')):
            with self.subTest(path=str(executable)),self.assertRaises(worker.SandboxUnavailable):
                worker.validate_request(executable,[],self.cwd)

    def test_cwd_cannot_escape_or_use_non_job_folder(self):
        for directory in (self.root,self.import_root/'jobs',self.cwd.parent,self.cwd/'nested'):
            directory.mkdir(exist_ok=True)
            with self.subTest(path=str(directory)),self.assertRaises(worker.SandboxUnavailable):
                worker.validate_request(self.java,[],directory)

    def test_invalid_arguments_are_rejected_without_spawn(self):
        for args in ('-version',['bad\x00arg'],[1],['x'*32769],['x']*129):
            with self.subTest(args=type(args).__name__),self.assertRaises(worker.SandboxUnavailable):
                worker.validate_request(self.java,args,self.cwd)

    def test_production_requires_marker_and_verified_network_policy(self):
        server=self.server_root/'Imported_(25572)';server.mkdir(parents=True)
        with self.assertRaises(worker.SandboxUnavailable):worker.validate_request(self.java,[],server,'server')
        (server/'.isolated-server.json').write_text(json.dumps({'backend':'windows-appcontainer-v1'}))
        with self.assertRaises(worker.SandboxUnavailable):worker.validate_request(self.java,[],server,'server')
        self.config['production_firewall_verified']=True
        self.assertEqual(worker.validate_request(self.java,[],server,'server')[2],server)

    def test_profile_names_are_unique_per_instance_and_mode(self):
        first=worker.profile_name(self.cwd,'test')
        self.assertNotEqual(first,worker.profile_name(self.cwd,'server'))
        self.assertNotEqual(first,worker.profile_name(self.cwd.parent/'other','test'))
        self.assertLessEqual(len(first),64)
        self.assertRegex(first,r'^[A-Za-z0-9.]+$')

    def test_logs_stay_in_private_owner_directory(self):
        self.assertEqual(worker._safe_log_path(self.cwd,'test',None),self.cwd.parent/'console.log')
        self.assertEqual(worker._safe_log_path(self.cwd,'test',self.cwd.parent/'boot.log'),self.cwd.parent/'boot.log')
        with self.assertRaises(worker.SandboxUnavailable):
            worker._safe_log_path(self.cwd,'test',self.cwd/'console.log')
        server=self.server_root/'Imported_(25572)';server.mkdir(parents=True)
        private=self.import_root/'managed'/'instance-id';private.mkdir(parents=True)
        self.assertEqual(worker._safe_log_path(server,'server',private/'console.log'),private/'console.log')
        with self.assertRaises(worker.SandboxUnavailable):
            worker._safe_log_path(server,'server',self.root/'console.log')


class WorkerRunTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(worker.shutil,'disk_usage',return_value=Mock(free=1024**4)))
    def fake(self,output='Done (1.0s)! For help, type help',exit_code=0):
        process=Mock()
        process.__enter__=Mock(return_value=process)
        process.__exit__=Mock(return_value=False)
        process.tail.return_value=output
        process.poll.return_value=exit_code
        process.wait.return_value=exit_code
        return process

    def test_ready_game_is_stopped_only_through_its_own_stdin(self):
        process=self.fake()
        with patch.object(worker,'spawn_isolated',return_value=process):
            result=worker.run_isolated('java',[],Path('unused'),stop_when_ready=True)
        self.assertTrue(result['passed'])
        process.write_stdin.assert_called_once_with('stop\n')
        process.__exit__.assert_called_once()

    def test_installer_exit_zero_is_required(self):
        process=self.fake(output='installer output',exit_code=1)
        with patch.object(worker,'spawn_isolated',return_value=process):
            result=worker.run_isolated('java',[],Path('unused'))
        self.assertFalse(result['passed'])
        process.write_stdin.assert_not_called()

    def test_failed_containment_never_falls_back_to_subprocess(self):
        with patch.object(worker,'spawn_isolated',side_effect=worker.SandboxUnavailable('cannot contain')),patch.object(worker.subprocess,'Popen') as spawn:
            result=worker.run_isolated('java',[],Path('unused'))
        self.assertFalse(result['passed']);self.assertEqual(result['status'],'sandbox_unavailable')
        spawn.assert_not_called()

    def test_invalid_timeout_is_rejected(self):
        for timeout in (0,1201):
            with self.assertRaises(ValueError):worker.run_isolated('java',[],Path('unused'),timeout=timeout)

    def test_printed_done_without_owned_listener_is_rejected(self):
        process=self.fake()
        with patch.object(worker,'spawn_isolated',return_value=process),patch.object(worker,'_owns_listener',return_value=False) as listener:
            result=worker.run_isolated('java',[],Path('unused'),stop_when_ready=True,expected_port=40572)
        self.assertFalse(result['passed']);self.assertFalse(result['ready_detected'])
        listener.assert_called_once_with(process.pid,40572)
        process.write_stdin.assert_not_called()

    def test_done_and_owned_listener_must_both_be_present(self):
        process=self.fake()
        with patch.object(worker,'spawn_isolated',return_value=process),patch.object(worker,'_owns_listener',return_value=True):
            result=worker.run_isolated('java',[],Path('unused'),stop_when_ready=True,expected_port=40572)
        self.assertTrue(result['passed']);self.assertTrue(result['ready_detected'])
        process.write_stdin.assert_called_once_with('stop\n')

    def test_ready_with_failed_shutdown_is_rejected(self):
        process=self.fake(exit_code=1)
        with patch.object(worker,'spawn_isolated',return_value=process):
            result=worker.run_isolated('java',[],Path('unused'),stop_when_ready=True)
        self.assertFalse(result['passed'])

    def test_listener_requires_exact_process_and_port(self):
        import psutil
        foreign=Mock(pid=999,status=psutil.CONN_LISTEN,laddr=Mock(port=40572))
        own_wrong=Mock(pid=123,status=psutil.CONN_LISTEN,laddr=Mock(port=40573))
        own=Mock(pid=123,status=psutil.CONN_LISTEN,laddr=Mock(port=40572))
        with patch.object(psutil,'net_connections',return_value=[foreign,own_wrong]):
            self.assertFalse(worker._owns_listener(123,40572))
        with patch.object(psutil,'net_connections',return_value=[own]):
            self.assertTrue(worker._owns_listener(123,40572))

    def test_low_disk_space_terminates_contained_job(self):
        process=self.fake()
        with patch.object(worker.shutil,'disk_usage',return_value=Mock(free=10*1024**3)),patch.object(worker,'spawn_isolated',return_value=process):
            result=worker.run_isolated('java',[],Path('unused'))
        self.assertFalse(result['passed']);self.assertIn('disk',result['resource_failure'])
        process.__exit__.assert_called_once()

    def test_fatal_server_crash_ends_hanging_background_threads_without_timeout(self):
        text = ('[09:14:23] [Server thread/INFO] [STDERR]: Caused by: old recoverable error\n'
                '[09:14:25] [Server thread/ERROR] [minecraft/MinecraftServer]: Encountered an unexpected exception\n'
                'net.minecraftforge.fml.common.LoaderExceptionModCrash: Caught exception from Tombstone (tombstone)\n'
                'Caused by: java.lang.NoClassDefFoundError: net/minecraft/client/multiplayer/WorldClient\n'
                'Caught exception from Applied Energistics 2 (appliedenergistics2)\n'
                'Caused by: java.lang.NullPointerException\n')
        process = self.fake(output=text,exit_code=None)
        with patch.object(worker,'spawn_isolated',return_value=process),patch.object(worker.time,'sleep') as sleep:
            result = worker.run_isolated('java',[],Path('unused'),stop_when_ready=True)
        self.assertFalse(result['passed']);self.assertFalse(result['timed_out'])
        self.assertIn('Tombstone (tombstone)',result['startup_failure'])
        self.assertIn('NoClassDefFoundError',result['startup_failure'])
        self.assertIn('WorldClient',result['startup_failure'])
        self.assertNotIn('Applied Energistics',result['startup_failure'])
        self.assertNotIn('old recoverable',result['startup_failure'])
        process.__exit__.assert_called_once();process.wait.assert_not_called()
        process.write_stdin.assert_not_called();sleep.assert_called_once_with(.1)
        self.assertEqual(result['log_tail'],text)

    def test_fatal_server_detail_arriving_after_its_marker_is_collected(self):
        marker = '[09:14:25] [Server thread/ERROR] [MinecraftServer]: Encountered an unexpected exception\n'
        detail = marker + 'Caught exception from Example (example)\nCaused by: java.lang.IllegalStateException: invalid state\n'
        process = self.fake(exit_code=None)
        process.tail.side_effect = [marker,detail,detail]
        with patch.object(worker,'spawn_isolated',return_value=process),patch.object(worker.time,'sleep'):
            result = worker.run_isolated('java',[],Path('unused'),stop_when_ready=True)
        self.assertIn('Example (example)',result['startup_failure'])
        self.assertIn('invalid state',result['startup_failure'])
        self.assertFalse(result['timed_out'])

    def test_general_mod_errors_and_client_class_warnings_do_not_abort_a_ready_server(self):
        output = ('[09:14:23] [Server thread/ERROR] [example/OptionalIntegration]: optional API unavailable\n'
                  'Caused by: java.lang.NoClassDefFoundError: net/minecraft/client/example\n'
                  '[09:14:24] [Server thread/WARN] [minecraft/MinecraftServer]: Encountered an unexpected exception\n'
                  '[09:14:24] [Server thread/ERROR] [example/OptionalIntegration]: Encountered an unexpected exception\n'
                  'Done (1.0s)! For help, type help\n')
        process = self.fake(output=output)
        with patch.object(worker,'spawn_isolated',return_value=process):
            result = worker.run_isolated('java',[],Path('unused'),stop_when_ready=True)
        self.assertTrue(result['passed']);self.assertIsNone(result['startup_failure'])
        process.write_stdin.assert_called_once_with('stop\n')

    def test_live_crash_takes_precedence_over_an_earlier_done_line_and_zero_exit(self):
        process = self.fake(output='Done (1.0s)!\n[09:14:25] [Server thread/ERROR] [minecraft/MinecraftServer]: Encountered an unexpected exception\n')
        with patch.object(worker,'spawn_isolated',return_value=process),patch.object(worker.time,'sleep'):
            result = worker.run_isolated('java',[],Path('unused'),stop_when_ready=True)
        self.assertFalse(result['passed']);self.assertFalse(result['ready_detected'])
        self.assertTrue(result['startup_failure']);process.write_stdin.assert_not_called()

    def test_installer_output_is_not_treated_as_a_server_startup_failure(self):
        process = self.fake(output='[09:14:25] [Server thread/ERROR] [MinecraftServer]: Encountered an unexpected exception\n')
        with patch.object(worker,'spawn_isolated',return_value=process):
            result = worker.run_isolated('java',[],Path('unused'),stop_when_ready=False)
        self.assertTrue(result['passed']);self.assertIsNone(result['startup_failure'])

    def test_old_uploaded_crash_report_does_not_abort_a_current_healthy_process(self):
        with tempfile.TemporaryDirectory() as folder:
            cwd = Path(folder);reports = cwd/'crash-reports';reports.mkdir()
            (reports/'crash-old-server.txt').write_text('Description: Exception in server tick loop\nCaught exception from Old mod\n')
            process = self.fake()
            with patch.object(worker,'spawn_isolated',return_value=process):
                result = worker.run_isolated('java',[],cwd,stop_when_ready=True)
            self.assertTrue(result['passed']);self.assertIsNone(result['startup_failure'])

    def test_modern_server_main_failure_has_an_actionable_generic_reason(self):
        process = self.fake(output='[09:14:25] [ServerMain/ERROR]: Failed to start the minecraft server\n',exit_code=None)
        with patch.object(worker,'spawn_isolated',return_value=process),patch.object(worker.time,'sleep'):
            result = worker.run_isolated('java',[],Path('unused'),stop_when_ready=True)
        self.assertFalse(result['passed']);self.assertFalse(result['timed_out'])
        self.assertIn('服务端启动异常',result['startup_failure'])

    def test_fatal_details_are_bounded_and_do_not_include_control_characters(self):
        text = '[09:14:25] [Server thread/FATAL] [MinecraftServer]: Exception in server tick loop\nCaught exception from '+('x'*1000)+'\x00\nCaused by: exception\x01\n'
        reason = worker.startup_failure(text)
        self.assertLess(len(reason),700);self.assertNotIn('\x00',reason);self.assertNotIn('\x01',reason)


if __name__=='__main__':unittest.main()
