"""Manual host launch observations; every process and launch is a harmless fixture."""
import copy
import time
import unittest
from unittest import mock

import external
import panel
from test_panel import Fixture


class DiscoveryTests(Fixture):
    def row(self, pid=100, key='first', name='java.exe', parent=10, created=1, args=None, cwd=None):
        server = next(s for s in self.config['servers'] if s['id'] == key)
        return {'pid': pid, 'ppid': parent, 'name': name, 'created': created,
                'cwd': cwd if cwd is not None else server['cwd'], 'args': args or []}

    def discovery(self):
        return external.ExternalDiscovery(self.config['servers'])

    def test_cwd_matches_exact_pack_not_prefix_sibling_or_unrelated_java(self):
        discovery = self.discovery()
        rows = [self.row(), self.row(pid=101,cwd=self.config['servers'][0]['cwd']+'-backup'),
                self.row(pid=102,cwd=str(self.root)), self.row(pid=103,name='python.exe')]
        found = discovery.classify(rows,100)
        self.assertEqual(set(found),{'first'})
        self.assertTrue(found['first']['java'])
        self.assertEqual(found['first']['pids'],[100])

    def test_windows_cwd_case_and_trailing_separator_are_normalized(self):
        discovery = self.discovery()
        found = discovery.classify([self.row(cwd=self.config['servers'][0]['cwd'].upper()+'\\')],100)
        self.assertEqual(set(found),{'first'})

    def test_unknown_or_denied_cwd_and_creation_time_do_not_guess_shared_pack(self):
        discovery = self.discovery()
        rows = [self.row(cwd=''),self.row(pid=101,created=None),{'pid':102,'ppid':10,'name':'java.exe'}]
        self.assertEqual(discovery.classify(rows,100),{})

    def test_only_actual_shared_port_pack_is_running_and_other_is_blocked(self):
        self.port_busy.return_value = True
        with mock.patch.object(external,'process_rows',return_value=[self.row()]), mock.patch.object(external.time,'monotonic',return_value=100):
            statuses = {s['id']:s for s in self.manager.snapshot()}
        self.assertEqual(statuses['first']['state'],'running')
        self.assertFalse(statuses['first']['can_start'])
        self.assertEqual(statuses['second']['state'],'blocked')
        self.assertFalse(statuses['second']['can_start'])

    def test_old_finished_web_record_cannot_hide_new_manual_java(self):
        self.manager.started['first']={'pid':555,'identity':111,'at':1,'finished':True}
        self.port_busy.return_value = True
        with mock.patch.object(external,'process_rows',return_value=[self.row()]), mock.patch.object(external.time,'monotonic',return_value=100):
            status = self.manager.status(self.config['servers'][0])
        self.assertEqual(status['state'],'running')
        self.assertFalse(status['can_start'])
        self.assertEqual(self.manager.started['first']['pid'],555)
        self.assertTrue(self.manager.started['first']['finished'])

    def test_manual_java_detected_before_listening_and_exit_clears_it(self):
        discovery = self.manager.discovery
        with mock.patch.object(external,'process_rows',return_value=[self.row()]), mock.patch.object(external.time,'monotonic',return_value=100):
            first = self.manager.status(self.config['servers'][0])
            self.assertEqual(first['state'],'starting')
            self.assertFalse(first['can_start'])
        with mock.patch.object(external,'process_rows',return_value=[]), mock.patch.object(external.time,'monotonic',return_value=102):
            after = self.manager.status(self.config['servers'][0])
        self.assertEqual(after['state'],'stopped')
        self.assertTrue(after['can_start'])
        self.assertEqual(discovery.cached,{})

    def test_launcher_uses_exact_script_token_not_suffix_or_idle_cwd(self):
        discovery = self.discovery()
        script = self.config['servers'][0]['script']
        for args in ([script],['cmd.exe','/c','call "'+script+'"'],['powershell.exe','-File',script]):
            with self.subTest(args=args):
                self.assertEqual(discovery.launcher_id(args),'first')
        for args in ([],['cmd.exe'],[script+'.bak'],['PREFIX'+script],[script+'x'],[str(self.root/'run.bat')]):
            with self.subTest(args=args):
                self.assertIsNone(discovery.launcher_id(args))
        self.assertEqual(discovery.classify([self.row(name='cmd.exe',args=['cmd.exe'])],100),{})

    def test_script_preparation_blocks_before_java_appears(self):
        discovery = self.discovery()
        script = self.config['servers'][0]['script']
        launcher = self.row(pid=10,parent=1,name='cmd.exe',args=['cmd.exe','/c',script])
        found = discovery.classify([launcher],100)
        self.assertEqual(found['first'],{'java':False,'pids':[10]})

    def test_seen_java_then_idle_launcher_has_full_fifteen_second_grace(self):
        discovery = self.discovery()
        launcher = self.row(pid=10,parent=1,name='cmd.exe',args=[self.config['servers'][0]['script']])
        game = self.row(pid=100,parent=10)
        self.assertTrue(discovery.classify([launcher,game],100)['first']['java'])
        self.assertIn('first',discovery.classify([launcher],101))
        self.assertIn('first',discovery.classify([launcher],115.9))
        self.assertNotIn('first',discovery.classify([launcher],116))

    def test_restart_within_idle_grace_resets_it_and_nested_java_is_seen(self):
        discovery = self.discovery()
        launcher = self.row(pid=10,parent=1,name='cmd.exe',args=[self.config['servers'][0]['script']])
        bridge = {'pid':20,'ppid':10,'name':'powershell.exe'}
        game = self.row(pid=100,parent=20)
        self.assertTrue(discovery.classify([launcher,bridge,game],100)['first']['java'])
        self.assertIn('first',discovery.classify([launcher],101))
        self.assertTrue(discovery.classify([launcher,bridge,game],111)['first']['java'])
        self.assertIn('first',discovery.classify([launcher],112))
        self.assertIn('first',discovery.classify([launcher],126))
        self.assertNotIn('first',discovery.classify([launcher],127))

    def test_pid_reuse_does_not_inherit_old_idle_history(self):
        discovery = self.discovery()
        launcher = self.row(pid=10,parent=1,name='cmd.exe',args=[self.config['servers'][0]['script']])
        game = self.row(pid=100,parent=10)
        discovery.classify([launcher,game],100)
        discovery.classify([launcher],101)
        replacement = dict(launcher,created=2)
        self.assertIn('first',discovery.classify([replacement],200))

    def test_snapshot_failure_preserves_last_known_active_instead_of_unlocking(self):
        discovery = self.discovery()
        with mock.patch.object(external,'process_rows',return_value=[self.row()]), mock.patch.object(external.time,'monotonic',return_value=100):
            self.assertIn('first',discovery.scan())
        with mock.patch.object(external,'process_rows',return_value=None), mock.patch.object(external.time,'monotonic',return_value=102):
            self.assertIn('first',discovery.scan(force=True))

    def test_launch_forces_new_scan_after_cached_empty_and_never_spawns_duplicate(self):
        with mock.patch.object(external,'process_rows',return_value=[]), mock.patch.object(external.time,'monotonic',return_value=100):
            self.assertEqual(self.manager.discovery.scan(),{})
        with mock.patch.object(external,'process_rows',return_value=[self.row()]) as query, mock.patch.object(external.time,'monotonic',return_value=100.1):
            self.assertEqual(self.manager.launch('second')[0],409)
            query.assert_called_once()
        self.popen.assert_not_called()

    def test_shared_busy_port_with_no_readable_identity_stays_blocked(self):
        self.port_busy.return_value = True
        with mock.patch.object(external,'process_rows',return_value=[{'pid':100,'ppid':1,'name':'java.exe'}]), mock.patch.object(external.time,'monotonic',return_value=100):
            statuses = self.manager.snapshot()
        self.assertTrue(all(s['state']=='blocked' and not s['can_start'] for s in statuses))
        self.popen.assert_not_called()

    def test_unique_busy_port_cannot_claim_running_when_cwd_is_denied(self):
        self.manager.servers['first']['port']=25565
        self.port_busy.return_value = True
        with mock.patch.object(external,'process_rows',return_value=[{'pid':100,'ppid':1,'name':'java.exe'}]), mock.patch.object(external.time,'monotonic',return_value=100):
            status = self.manager.status(self.config['servers'][0])
        self.assertEqual(status['state'],'blocked')
        self.assertFalse(status['can_start'])

    def test_failed_fresh_query_after_empty_cache_prevents_launch(self):
        with mock.patch.object(external,'process_rows',return_value=[]), mock.patch.object(external.time,'monotonic',return_value=100):
            self.assertEqual(self.manager.discovery.scan(),{})
        with mock.patch.object(external,'process_rows',return_value=None), mock.patch.object(external.time,'monotonic',return_value=100.1):
            code, _ = self.manager.launch('first')
            self.assertEqual(code,409)
            status = self.manager.status(self.config['servers'][0])
            self.assertEqual(status['state'],'unknown')
            self.assertFalse(status['can_start'])
        self.popen.assert_not_called()


if __name__=='__main__':
    unittest.main()
