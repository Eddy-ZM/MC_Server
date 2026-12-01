"""Real HTTP reads remain bounded while original mutation locks are busy."""
import concurrent.futures
import threading
import time
import unittest
from unittest import mock

from read_snapshots import BoundedReadSnapshots
import test_panel
import test_user_routes


class StatusSnapshotHTTPTests(unittest.TestCase):
    request = test_panel.HTTPTests.request
    login_user = test_user_routes.UserHTTPTests.login_user

    def setUp(self):
        fixture = test_user_routes.UserHTTPTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        for name in ('root', 'config', 'manager', 'app', 'httpd', 'port', 'host',
                     'admin_password', 'player_password', 'store'):
            setattr(self, name, getattr(fixture, name))
        self.cookie = self.csrf = None
        self.now = 0.
        self.app.read_snapshots.close()
        self.app.read_snapshots = BoundedReadSnapshots(clock=lambda: self.now)
        self.addCleanup(self.app.read_snapshots.close)

    def test_cold_status_is_pending_bounded_and_single_flight(self):
        self.login_user()
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        def blocked():
            entered.set()
            release.wait(5)
            return [{'id': 'first', 'state': 'running', 'can_start': False}]
        with mock.patch.object(self.manager, 'snapshot', side_effect=blocked) as producer:
            begin = time.monotonic()
            with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
                results = list(pool.map(lambda _: self.request('GET', '/api/status'), range(4)))
            self.assertLess(time.monotonic()-begin, 2.)
            self.assertTrue(entered.is_set())
            self.assertEqual(producer.call_count, 1)
            for code, body, _ in results:
                self.assertEqual(code, 202)
                self.assertTrue(body['pending'])
                self.assertEqual(body['user']['username'], 'Admin')
            release.set()
            self.assertTrue(self.app.read_snapshots._entries[('status',)].ready.wait(2))
            code, body, _ = self.request('GET', '/api/status')
            self.assertEqual(code, 200)
            self.assertEqual(body['servers'][0]['state'], 'running')

    def test_warm_status_survives_manager_lock_and_refreshes_after_release(self):
        self.login_user()
        rows = [{'id': 'first', 'state': 'stopped', 'can_start': True, 'can_stop': False}]
        def snapshot():
            with self.manager.lock:
                return [dict(row) for row in rows]
        with mock.patch.object(self.manager, 'snapshot', side_effect=snapshot):
            self.assertEqual(self.request('GET', '/api/status')[0], 200)
            self.now = 10.
            self.manager.lock.acquire()
            try:
                begin = time.monotonic()
                code, body, _ = self.request('GET', '/api/status')
                self.assertLess(time.monotonic()-begin, 1.5)
                self.assertEqual(code, 200)
                self.assertTrue(body['refreshing'])
                self.assertEqual(body['servers'][0]['state'], 'stopped')
                self.assertFalse(body['servers'][0]['can_start'])
                rows[0].update(state='running', can_stop=True)
            finally:
                self.manager.lock.release()
            self.assertTrue(self.app.read_snapshots._entries[('status',)].ready.wait(2))
            code, body, _ = self.request('GET', '/api/status')
            self.assertEqual(code, 200)
            self.assertFalse(body['refreshing'])
            self.assertEqual(body['servers'][0]['state'], 'running')
            self.assertTrue(body['servers'][0]['can_stop'])

    def test_warm_data_does_not_cache_session_role_csrf_or_deleted_users(self):
        player = self.login_user('PlayerOne')
        with mock.patch.object(self.manager, 'snapshot', return_value=[]):
            self.assertEqual(self.request('GET', '/api/status')[0], 200)
            cookie = self.cookie
            self.cookie = None
            self.assertEqual(self.request('GET', '/api/status')[0], 401)
            self.cookie = cookie
            self.store.set_role(player['id'], 'admin')
            code, body, _ = self.request('GET', '/api/status')
            self.assertEqual(code, 200)
            self.assertEqual(body['user']['role'], 'admin')
            self.assertEqual(body['csrf'], self.csrf)
            self.store.set_role(player['id'], 'user')
            self.store.delete(player['id'])
            self.assertEqual(self.request('GET', '/api/status')[0], 401)

    def test_gateway_role_caches_are_separate_and_post_expires_status(self):
        self.login_user('PlayerOne')
        player_cookie, player_csrf = self.cookie, self.csrf
        self.login_user()
        admin_cookie, admin_csrf = self.cookie, self.csrf
        def snapshot(key, *, is_admin):
            return {'id': key, 'can_remove': is_admin, 'admin_only': is_admin}
        with mock.patch.object(self.app.gateways, 'snapshot', side_effect=snapshot):
            self.cookie, self.csrf = player_cookie, player_csrf
            code, body, _ = self.request('GET', '/api/servers/first/gateway')
            self.assertEqual(code, 200)
            self.assertFalse(body['admin_only'])
            self.cookie, self.csrf = admin_cookie, admin_csrf
            code, body, _ = self.request('GET', '/api/servers/first/gateway')
            self.assertEqual(code, 200)
            self.assertTrue(body['admin_only'])
            self.cookie, self.csrf = player_cookie, player_csrf
            self.assertFalse(self.request('GET', '/api/servers/first/gateway')[1]['admin_only'])
            self.cookie, self.csrf = admin_cookie, admin_csrf
        rows = [{'id': 'first', 'state': 'stopped', 'can_start': True}]
        with mock.patch.object(self.manager, 'snapshot', side_effect=lambda: [dict(v) for v in rows]), \
             mock.patch.object(self.app.gateways, 'action', return_value=(200, {'message': 'enabled'})):
            self.assertEqual(self.request('GET', '/api/status')[1]['servers'][0]['state'], 'stopped')
            rows[0]['state'] = 'running'
            self.assertEqual(self.request('POST', '/api/servers/first/gateway/enable', {})[0], 200)
            self.assertEqual(self.request('GET', '/api/status')[1]['servers'][0]['state'], 'running')


if __name__ == '__main__':
    unittest.main()
