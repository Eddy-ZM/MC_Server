"""Delayed shutdown safety tests. All RCON traffic and process identities are fake."""
import concurrent.futures
import copy
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock

import panel
import test_panel


class Clock:
    def __init__(self):
        self.value = 1000.0

    def __call__(self):
        return self.value


class FakeManager:
    def __init__(self):
        self.lock = threading.RLock()
        self.servers = {'first': {'id': 'first', 'name': 'First'},
                        'second': {'id': 'second', 'name': 'Second'}}
        self.identities = {'first': [[111, 12345.0]], 'second': None}
        self.calls = []

    def shutdown_target(self, key, expected=None):
        self.calls.append((key, copy.deepcopy(expected)))
        identity = self.identities.get(key)
        if identity is None or expected is not None and identity != expected:
            return None
        return {'identity': copy.deepcopy(identity), 'host': '127.0.0.1',
                'port': 25586, 'password': 'fixture-rcon-secret'}


class FakeTransport:
    def __init__(self):
        self.calls = []
        self.fail = False
        self.before_guard = None
        self.online = 0
        self.unknown_count = False

    def __call__(self, target, commands):
        if self.before_guard:
            callback, self.before_guard = self.before_guard, None
            callback()
        guard = target.get('guard')
        if callable(guard) and guard() is False:
            raise RuntimeError('Fixture target identity changed')
        if self.fail:
            raise RuntimeError('fixture-rcon-secret must never appear publicly')
        self.calls.append(tuple(commands))
        if commands == ['list']:
            return ['Unrecognized player status' if self.unknown_count else f'There are {self.online} of a max of 20 players online:']
        return []

    @property
    def stops(self):
        return [commands for commands in self.calls if 'stop' in commands]


class ShutdownTests(unittest.TestCase):
    def setUp(self):
        import rcon_shutdown
        self.module = rcon_shutdown
        self.temp = tempfile.TemporaryDirectory(prefix='mc-shutdown-fixture-')
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'shutdowns.json'
        self.clock = Clock()
        self.manager = FakeManager()
        self.transport = FakeTransport()
        self.scheduler = self.make_scheduler()

    def make_scheduler(self):
        return self.module.ShutdownScheduler(self.manager, self.path,
                                             clock=self.clock, transport=self.transport)

    def schedule(self):
        code, payload = self.scheduler.request('first')
        self.assertEqual(code, 202)
        state = self.scheduler.snapshot('first')
        self.assertEqual(state['status'], 'scheduled')
        self.assertEqual(state['deadline'], 1060.0)
        return payload

    def assert_no_secret(self):
        public = json.dumps(self.scheduler.snapshot('first'), ensure_ascii=False)
        self.assertNotIn('fixture-rcon-secret', public)
        self.assertNotIn('guard', public)
        self.assertNotIn('identity', public)
        if self.path.exists():
            self.assertNotIn('fixture-rcon-secret', self.path.read_text('utf-8'))

    def test_request_checks_online_players_and_waits_full_60_seconds(self):
        self.schedule()
        self.assertEqual(self.transport.calls, [('list',)])
        self.clock.value = 1059.999
        self.scheduler.tick()
        self.assertEqual(self.transport.stops, [])
        self.assertEqual(self.scheduler.snapshot('first')['status'], 'scheduled')

    def test_due_executes_save_then_stop_once(self):
        self.schedule()
        self.clock.value = 1060.0
        self.scheduler.tick()
        self.assertEqual(self.transport.stops, [('save-all', 'stop')])
        self.scheduler.tick()
        self.scheduler.tick()
        self.assertEqual(self.transport.stops, [('save-all', 'stop')])

    def test_new_request_does_not_extend_existing_deadline(self):
        self.schedule()
        self.clock.value = 1050.0
        code, _ = self.scheduler.request('first')
        self.assertEqual(code, 202)
        self.assertEqual(self.scheduler.snapshot('first')['deadline'], 1060.0)

    def test_concurrent_requests_create_one_timer(self):
        gate = threading.Barrier(8)
        def request(_):
            gate.wait(timeout=5)
            return self.scheduler.request('first')[0]
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            codes = list(pool.map(request, range(8)))
        self.assertTrue(all(code == 202 for code in codes))
        self.clock.value = 1060
        self.scheduler.tick()
        self.assertEqual(len(self.transport.stops), 1)

    def test_unknown_or_not_running_target_is_rejected(self):
        self.assertEqual(self.scheduler.request('unknown')[0], 404)
        self.assertEqual(self.scheduler.request('second')[0], 409)
        self.assertEqual(self.transport.calls, [])

    def test_cancelled_timer_never_sends_stop(self):
        self.schedule()
        code, _ = self.scheduler.cancel('first')
        self.assertEqual(code, 200)
        self.assertEqual(self.scheduler.snapshot('first')['status'], 'cancelled')
        self.clock.value = 5000
        self.scheduler.tick()
        self.assertEqual(self.transport.stops, [])

    def test_cannot_cancel_after_stop_has_started(self):
        self.schedule()
        self.clock.value = 1060
        self.scheduler.tick()
        self.assertEqual(self.scheduler.cancel('first')[0], 409)

    def test_restart_restores_deadline_without_extending(self):
        self.schedule()
        self.clock.value = 1030
        restored = self.make_scheduler()
        self.assertEqual(restored.snapshot('first')['deadline'], 1060.0)
        self.clock.value = 1060
        restored.tick()
        self.assertEqual(self.transport.stops, [('save-all', 'stop')])

    def test_exit_before_deadline_cancels_without_stop(self):
        self.schedule()
        self.manager.identities['first'] = None
        self.clock.value = 1060
        self.scheduler.tick()
        self.assertEqual(self.transport.stops, [])
        self.assertIn(self.scheduler.snapshot('first')['status'], ('cancelled', 'completed'))

    def test_restarted_same_server_is_not_stopped_by_old_timer(self):
        self.schedule()
        self.manager.identities['first'] = [[111, 99999.0]]
        self.clock.value = 1060
        self.scheduler.tick()
        self.assertEqual(self.transport.stops, [])
        self.assertIn(self.scheduler.snapshot('first')['status'], ('cancelled', 'failed'))

    def test_another_pack_on_same_rcon_port_is_never_stopped(self):
        self.schedule()
        self.manager.identities['first'] = None
        self.manager.identities['second'] = [[222, 12345.0]]
        self.clock.value = 1060
        self.scheduler.tick()
        self.assertEqual(self.transport.stops, [])

    def test_transport_guard_rechecks_identity_after_authentication(self):
        self.schedule()
        self.transport.before_guard = lambda: self.manager.identities.update(first=[[333, 55555.0]])
        self.clock.value = 1060
        self.scheduler.tick()
        self.assertEqual(self.transport.stops, [])
        self.assertIn(self.scheduler.snapshot('first')['status'], ('cancelled', 'failed'))

    def test_failed_rcon_auth_does_not_report_scheduled(self):
        self.transport.fail = True
        code, payload = self.scheduler.request('first')
        self.assertEqual(code, 503)
        self.assertNotIn('fixture-rcon-secret', json.dumps(payload))
        state = self.scheduler.snapshot('first')
        self.assertTrue(state is None or state['status'] != 'scheduled')
        self.assert_no_secret()

    def test_stop_failure_is_not_retried_and_does_not_leak_password(self):
        self.schedule()
        self.transport.fail = True
        self.clock.value = 1060
        self.scheduler.tick()
        self.assertEqual(self.scheduler.snapshot('first')['status'], 'failed')
        self.transport.fail = False
        self.clock.value = 1500
        self.scheduler.tick()
        self.assertEqual(self.transport.stops, [])
        self.assert_no_secret()

    def test_persisted_and_public_state_never_contains_rcon_password(self):
        self.schedule()
        self.assert_no_secret()
        self.clock.value = 1060
        self.scheduler.tick()
        self.assert_no_secret()

    def test_cancelled_timer_can_be_replaced_with_new_one_minute_plan(self):
        self.schedule()
        self.scheduler.cancel('first')
        self.clock.value = 1400
        self.assertEqual(self.scheduler.request('first')[0], 202)
        self.assertEqual(self.scheduler.snapshot('first')['deadline'], 1460)

    def test_online_players_block_request_with_exact_safety_dialog_payload(self):
        self.transport.online = 2
        code,payload=self.scheduler.request('first')
        self.assertEqual(code,409)
        self.assertEqual(payload,{'code':'players_online','title':'服务器安全策略中心','error':'服务器正在使用，请等待玩家全部退出后关闭。'})
        self.assertIsNone(self.scheduler.snapshot('first'))
        self.assertFalse(self.path.exists())
        self.assertEqual(self.transport.stops,[])

    def test_unknown_player_count_is_not_treated_as_empty(self):
        self.transport.unknown_count=True
        self.assertEqual(self.scheduler.request('first')[0],503)
        self.assertIsNone(self.scheduler.snapshot('first'))
        self.assertEqual(self.transport.stops,[])

    def test_player_rejoining_before_deadline_cancels_plan_and_never_stops(self):
        self.schedule()
        self.transport.online=1
        self.clock.value=1060
        self.scheduler.tick()
        plan=self.scheduler.snapshot('first')
        self.assertEqual(plan['status'],'cancelled')
        self.assertEqual(plan['code'],'players_online')
        self.assertEqual(plan['message'],'服务器正在使用，请等待玩家全部退出后关闭。')
        self.assertEqual(self.transport.stops,[])

    def test_unknown_player_count_at_deadline_fails_without_stop(self):
        self.schedule()
        self.transport.unknown_count=True
        self.clock.value=1060
        self.scheduler.tick()
        self.assertEqual(self.scheduler.snapshot('first')['status'],'failed')
        self.assertEqual(self.transport.stops,[])


class ShutdownHTTPTests(test_panel.Fixture):
    request = test_panel.HTTPTests.request
    login = test_panel.HTTPTests.login
    close_server = test_panel.HTTPTests.close_server

    def setUp(self):
        super().setUp()
        self.app = panel.Application(self.config, self.manager)
        self.httpd = panel.Server(('127.0.0.1', 0), self.app, context=None)
        self.port = self.httpd.server_address[1]
        self.host = f'127.0.0.1:{self.port}'
        self.app.hosts = {self.host}
        self.thread = threading.Thread(target=self.httpd.serve_forever,
                                       kwargs={'poll_interval': 0.01}, daemon=True)
        self.thread.start()
        self.addCleanup(self.close_server)
        self.cookie = self.csrf = None
        self.schedule = self.enterContext(mock.patch.object(self.app.shutdowns, 'request',
            return_value=(202, {'status': 'scheduled', 'deadline': 1060, 'message': 'fixture scheduled'})))
        self.cancel = self.enterContext(mock.patch.object(self.app.shutdowns, 'cancel',
            return_value=(200, {'status': 'cancelled', 'deadline': 1060, 'message': 'fixture cancelled'})))

    def test_anonymous_and_expired_sessions_cannot_schedule_or_cancel(self):
        for route in ('/api/shutdown', '/api/cancel-shutdown'):
            self.assertEqual(self.request('POST', route, {'id': 'first'})[0], 401)
        self.login()
        token = self.cookie.split('=', 1)[1]
        self.app.sessions[token]['expires'] = 0
        for route in ('/api/shutdown', '/api/cancel-shutdown'):
            self.assertEqual(self.request('POST', route, {'id': 'first'})[0], 401)
        self.schedule.assert_not_called()
        self.cancel.assert_not_called()

    def test_shutdown_and_cancel_require_csrf_origin_and_host(self):
        self.login()
        for route in ('/api/shutdown', '/api/cancel-shutdown'):
            for headers in ({'X-CSRF-Token': ''}, {'X-CSRF-Token': 'wrong'},
                            {'Origin': 'https://untrusted.invalid'}, {'Host': 'untrusted.invalid'}):
                with self.subTest(route=route, headers=headers):
                    self.assertEqual(self.request('POST', route, {'id': 'first'}, headers)[0], 403)
        self.schedule.assert_not_called()
        self.cancel.assert_not_called()

    def test_http_accepts_only_id_no_delay_or_command_parameters(self):
        self.login()
        payloads = ({}, {'id': 'first', 'delay': 0}, {'id': 'first', 'seconds': 1},
                    {'id': 'first', 'command': 'stop'}, {'id': '../first'},
                    {'id': 'first&stop'}, {'id': ['first']}, {'id': 1})
        for route in ('/api/shutdown', '/api/cancel-shutdown'):
            for body in payloads:
                with self.subTest(route=route, body=body):
                    self.assertEqual(self.request('POST', route, body)[0], 400)
        self.schedule.assert_not_called()
        self.cancel.assert_not_called()

    def test_valid_requests_dispatch_only_fixed_server_id(self):
        self.login()
        self.assertEqual(self.request('POST', '/api/shutdown', {'id': 'first'})[0], 202)
        self.schedule.assert_called_once_with('first')
        self.assertEqual(self.request('POST', '/api/cancel-shutdown', {'id': 'first'})[0], 200)
        self.cancel.assert_called_once_with('first')
        self.popen.assert_not_called()

    def test_get_never_schedules_and_pending_plan_blocks_start(self):
        self.login()
        for route in ('/api/shutdown', '/api/cancel-shutdown'):
            self.assertEqual(self.request('GET', route)[0], 404)
        with mock.patch.object(self.app.shutdowns, 'snapshot', return_value={'status': 'scheduled', 'deadline': 1060, 'message': 'fixture'}):
            self.assertEqual(self.request('POST', '/api/start', {'id': 'first'})[0], 409)
        self.schedule.assert_not_called()
        self.cancel.assert_not_called()
        self.popen.assert_not_called()


if __name__ == '__main__':
    unittest.main()
