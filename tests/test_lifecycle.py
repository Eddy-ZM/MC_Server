import os
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import lifecycle
import panel


class DescendantTests(unittest.TestCase):
    def tearDown(self):
        lifecycle._cache_at = -float('inf')
        lifecycle._cache_rows = None

    def test_tree_includes_nested_java_and_excludes_unrelated(self):
        rows = [(10, 1, 'cmd.exe'), (20, 10, 'powershell.exe'),
                (30, 20, 'java.exe'), (40, 1, 'java.exe')]
        with patch('lifecycle._snapshot', return_value=rows) as snapshot:
            self.assertEqual(set(lifecycle.descendants(10)), {(20, 'powershell.exe'), (30, 'java.exe')})
            self.assertEqual(lifecycle.descendants(20), [(30, 'java.exe')])
            snapshot.assert_called_once()

    def test_unknown_snapshot_root_and_invalid_pid_are_unknown(self):
        with patch('lifecycle._snapshot', return_value=None):
            self.assertIsNone(lifecycle.descendants(10))
        lifecycle._cache_at = -float('inf')
        with patch('lifecycle._snapshot', return_value=[(20, 1, 'cmd.exe')]):
            self.assertIsNone(lifecycle.descendants(10))
        for pid in (-1, 0, None, '12', True):
            self.assertIsNone(lifecycle.descendants(pid))

    def test_snapshot_cache_refreshes_after_one_second(self):
        with patch('lifecycle.time.monotonic', side_effect=[5, 5.5, 6.1]), patch(
                'lifecycle._snapshot', return_value=[(10, 1, 'cmd.exe')]) as snapshot:
            self.assertEqual(lifecycle.descendants(10), [])
            self.assertEqual(lifecycle.descendants(10), [])
            self.assertEqual(lifecycle.descendants(10), [])
            self.assertEqual(snapshot.call_count, 2)

    def test_malformed_parent_cycle_does_not_loop(self):
        with patch('lifecycle._snapshot', return_value=[(10, 20, 'cmd.exe'), (20, 10, 'cmd.exe')]):
            self.assertEqual(lifecycle.descendants(10), [(20, 'cmd.exe')])

    @unittest.skipUnless(os.name == 'nt', 'Windows-only read-only process API')
    def test_real_windows_snapshot_contains_current_process(self):
        # No child process is started; inspect the current interpreter only.
        rows = lifecycle._snapshot()
        self.assertIsNotNone(rows)
        self.assertTrue(any(pid == os.getpid() for pid, _, _ in rows))
        self.assertIsInstance(lifecycle.descendants(os.getpid()), list)


class FinishedTests(unittest.TestCase):
    def setUp(self):
        self.record = {'pid': 10, 'identity': 123, 'at': 0}

    def observe(self, at, children=None, busy=False, alive=True):
        return lifecycle.infer_finished(self.record, alive, busy, [] if children is None else children, at)

    def test_java_then_empty_tree_requires_full_five_seconds(self):
        self.assertFalse(self.observe(0, [(20, 'java.exe')]))
        self.assertTrue(self.record['game_seen'])
        self.assertFalse(self.observe(1))
        self.assertFalse(self.observe(5.99))
        self.assertTrue(self.observe(6))

    def test_listening_port_is_game_evidence_and_blocks_finish(self):
        self.assertFalse(self.observe(0, busy=True))
        self.assertFalse(self.observe(1))
        self.assertFalse(self.observe(20, busy=True))
        self.assertNotIn('idle_since', self.record)
        self.assertFalse(self.observe(21))
        self.assertTrue(self.observe(26))

    def test_prepare_process_or_reappearing_java_resets_idle_timer(self):
        self.observe(0, [(20, 'java.exe')])
        self.observe(1)
        self.assertFalse(self.observe(8, [(22, 'powershell.exe')]))
        self.assertNotIn('idle_since', self.record)
        self.assertFalse(self.observe(9))
        self.assertFalse(self.observe(12, [(23, 'JavaW.exe')]))
        self.assertFalse(self.observe(13))
        self.assertTrue(self.observe(18))

    def test_pending_unknown_identity_and_failed_query_never_finish(self):
        for addition in ({'pending': True}, {'identity': None}):
            self.record = {'pid': 10, 'identity': 123, 'game_seen': True, 'idle_since': 0, **addition}
            self.assertFalse(self.observe(100))
            self.assertNotIn('idle_since', self.record)
        self.record = {'pid': 10, 'identity': 123, 'game_seen': True, 'idle_since': 0}
        self.assertFalse(lifecycle.infer_finished(self.record, True, False, None, 100))
        self.assertNotIn('idle_since', self.record)

    def test_never_seen_game_is_not_released_for_idle_wrapper(self):
        self.assertFalse(self.observe(0))
        self.assertFalse(self.observe(100000))
        self.assertNotIn('idle_since', self.record)

    def test_console_hosts_are_ignored_but_other_children_are_work(self):
        self.record['game_seen'] = True
        self.assertFalse(self.observe(0, [(22, 'conhost.exe'), (23, 'OpenConsole.exe')]))
        self.assertTrue(self.observe(5, [(22, 'conhost.exe')]))
        self.assertFalse(self.observe(10, [(24, 'unknown.exe')]))

    def test_dead_wrapper_is_handled_by_callers_existing_identity_check(self):
        self.record.update(game_seen=True, idle_since=0)
        self.assertFalse(self.observe(100, alive=False))

    def test_backwards_clock_cannot_shorten_idle_grace(self):
        self.record.update(game_seen=True, idle_since=100)
        self.assertFalse(self.observe(10))
        self.assertEqual(self.record['idle_since'], 10)
        self.assertFalse(self.observe(14))
        self.assertTrue(self.observe(15))


class ManagerIntegrationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='mc-lifecycle-test-')
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        java = root / 'java.exe'
        java.write_bytes(b'mocked-only-not-executable')
        servers = []
        for key in ('first', 'second'):
            cwd = root / key
            cwd.mkdir()
            script = cwd / 'run.bat'
            script.write_text('@echo off\nexit /b 0\n', 'ascii')
            servers.append({'id': key, 'name': key, 'cwd': str(cwd), 'script': str(script),
                            'port': 25566, 'java': str(java), 'args': ['nogui']})
        self.config = {'server_root': str(root), 'servers': servers}
        self.manager = panel.Manager(self.config, root / 'state.json')
        self.manager.started['first'] = {'pid': 10, 'identity': 111, 'at': 0}
        self.wrapper = Mock(pid=10)
        self.wrapper.poll.return_value = None
        self.manager.children['first'] = self.wrapper
        self.identity = self.enterContext(patch.object(panel, 'process_identity', return_value=111))
        self.children = self.enterContext(patch.object(panel, 'descendants', return_value=[]))
        self.busy = self.enterContext(patch.object(panel, 'port_busy', return_value=False))
        self.clock = self.enterContext(patch.object(panel.time, 'time', return_value=100))
        self.spawn = self.enterContext(patch.object(panel.subprocess, 'Popen'))
        self.spawn.return_value = Mock(pid=500)
        self.spawn.return_value.poll.return_value = None

    def current(self):
        return self.manager.status(self.config['servers'][0])

    def observe_game_then_pause(self):
        self.children.return_value = [(20, 'java.exe')]
        self.assertEqual(self.current()['state'], 'starting')
        self.assertTrue(self.manager.started['first']['game_seen'])
        self.children.return_value = []
        self.clock.return_value = 101
        self.assertFalse(self.current()['can_start'])
        self.clock.return_value = 106
        current = self.current()
        self.assertEqual(current['state'], 'ended')
        self.assertTrue(current['can_start'])

    def test_java_exit_and_pause_release_same_port_after_five_seconds(self):
        self.observe_game_then_pause()
        self.assertTrue(self.manager.started['first']['finished'])
        self.assertIsNone(self.wrapper.poll())  # The wrapper was never killed.
        self.assertEqual(self.manager.launch('second')[0], 202)
        self.spawn.assert_called_once()

    def test_finished_is_persisted_and_allows_start_after_gateway_restart(self):
        self.observe_game_then_pause()
        disk = json.loads(self.manager.state_path.read_text('utf-8'))
        self.assertTrue(disk['first']['finished'])
        restarted = panel.Manager(self.config, self.manager.state_path)
        self.assertFalse(restarted.alive('first'))
        self.assertTrue(restarted.status(self.config['servers'][0])['can_start'])
        self.assertEqual(restarted.launch('first')[0], 202)
        self.spawn.assert_called_once()

    def test_java_or_preparation_children_never_release_even_without_listener(self):
        for process_name in ('java.exe', 'powershell.exe', 'cmd.exe'):
            self.manager.started['first'].update(game_seen=True, idle_since=0)
            self.children.return_value = [(20, process_name)]
            self.clock.return_value = 10000
            self.assertFalse(self.current()['can_start'])
            self.assertEqual(self.manager.launch('second')[0], 409)
        self.spawn.assert_not_called()

    def test_query_failure_or_unseen_game_never_release_wrapper(self):
        self.manager.started['first'].update(game_seen=True, idle_since=0)
        self.children.return_value = None
        self.clock.return_value = 10000
        self.assertFalse(self.current()['can_start'])
        self.assertEqual(self.manager.launch('second')[0], 409)
        self.manager.started['first'].pop('game_seen')
        self.children.return_value = []
        self.assertFalse(self.current()['can_start'])
        self.clock.return_value = 100000
        self.assertFalse(self.current()['can_start'])
        self.assertEqual(self.manager.launch('second')[0], 409)
        self.spawn.assert_not_called()

    def test_dead_wrapper_updates_to_ended_without_waiting_for_pause_heuristic(self):
        self.wrapper.poll.return_value = 0
        self.assertEqual(self.current()['state'], 'ended')
        self.assertTrue(self.current()['can_start'])
        self.children.assert_not_called()


if __name__ == '__main__':
    unittest.main()
