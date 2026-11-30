"""Security and launch tests; never execute a Minecraft or batch process."""
import concurrent.futures
import copy
import hashlib
import http.client
import ipaddress
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest import mock

import panel


class Fixture(unittest.TestCase):
    def setUp(self):
        # Fixture tests use fake launchers; real host enumeration can outlive
        # the HTTP test deadline. Discovery-specific tests supply their own rows.
        self.enterContext(mock.patch('external.process_rows',return_value=[]))
        self.temporary = tempfile.TemporaryDirectory(prefix='mc-start-tests-')
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.java = self.root / 'Java Runtime' / 'bin' / 'java.exe'
        self.java.parent.mkdir(parents=True)
        self.java.write_bytes(b'not executable; mocked Popen only')
        servers = []
        for key in ('first', 'second'):
            cwd = self.root / ('Pack [NeoForge] (' + key + ')')
            cwd.mkdir()
            script = cwd / 'run.bat'
            script.write_text('@echo off\r\nexit /b 0\r\n', encoding='ascii')
            servers.append({'id': key, 'name': key, 'cwd': str(cwd),
                            'script': str(script), 'java': str(self.java),
                            'port': 25566, 'args': ['nogui']})
        self.password = 'local-test-password'
        salt = b'test fixture salt'
        self.config = {'servers': servers, 'server_root': str(self.root),
                       'subnet': '192.168.50.0/24', 'port': 0,
                       'bind_addresses': ['127.0.0.1'], 'salt': salt.hex(),
                       'password_hash': hashlib.pbkdf2_hmac(
                           'sha256', self.password.encode(), salt, 600000).hex()}
        self.manager = panel.Manager(self.config, self.root / 'state.json')
        self.port_mock = mock.patch.object(panel, 'port_busy', return_value=False)
        self.port_busy = self.port_mock.start()
        self.addCleanup(self.port_mock.stop)
        self.popen_mock = mock.patch.object(panel.subprocess, 'Popen')
        self.popen = self.popen_mock.start()
        self.addCleanup(self.popen_mock.stop)
        self.child = mock.Mock(pid=123456)
        self.child.poll.return_value = None
        self.popen.return_value = self.child
        self.identity_mock = mock.patch.object(panel, 'process_identity', return_value=111)
        self.identity = self.identity_mock.start()
        self.addCleanup(self.identity_mock.stop)


class ManagerTests(Fixture):
    def test_default_entry_import_cannot_fall_back_to_direct_host_launch(self):
        self.manager.servers['first']['managed']=True
        self.manager.config['gateway_default_enabled']=True
        self.assertEqual(self.manager.launch('first')[0],409)
        self.assertFalse(self.manager.status(self.manager.servers['first'])['can_start'])
        self.popen.assert_not_called()

    def test_same_port_concurrent_launches_only_create_one_process(self):
        gate = threading.Barrier(12)

        def launch(number):
            gate.wait(timeout=5)
            return self.manager.launch('first' if number % 2 else 'second')[0]

        with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
            codes = list(pool.map(launch, range(12)))
        self.assertEqual(codes.count(202), 1)
        self.assertEqual(codes.count(409), 11)
        self.popen.assert_called_once()
        states = {item['state'] for item in self.manager.snapshot()}
        self.assertEqual(states, {'starting', 'blocked'})

    def test_occupied_port_blocks_launch(self):
        self.port_busy.return_value = True
        self.assertEqual(self.manager.launch('first')[0], 409)
        self.popen.assert_not_called()
        self.assertTrue(all(s['state'] == 'blocked' for s in self.manager.snapshot()))

    def test_early_exit_has_cooldown_then_can_retry(self):
        with mock.patch.object(panel.time, 'time', return_value=1000):
            self.assertEqual(self.manager.launch('first')[0], 202)
        self.child.poll.return_value = 1
        with mock.patch.object(panel.time, 'time', return_value=1020):
            self.assertEqual(self.manager.status(self.config['servers'][0])['state'], 'cooldown')
            self.assertEqual(self.manager.launch('first')[0], 409)
        with mock.patch.object(panel.time, 'time', return_value=1061):
            self.assertEqual(self.manager.status(self.config['servers'][0])['state'], 'ended')
            self.assertEqual(self.manager.launch('first')[0], 202)
        self.assertEqual(self.popen.call_count, 2)

    def test_persisted_pid_must_match_creation_identity(self):
        self.manager.started['first'] = {'pid': 123456, 'identity': 111, 'at': 0}
        self.assertTrue(self.manager.alive('first'))
        self.identity.return_value = 222
        self.assertFalse(self.manager.alive('first'))
        self.identity.return_value = None
        self.assertFalse(self.manager.alive('first'))
        self.manager.started['first']['identity'] = None
        # Missing saved identity means the launch may have been interrupted.
        # Keep the whole port group locked until the owner checks the host.
        self.assertTrue(self.manager.alive('first'))
        self.assertEqual(self.manager.launch('second')[0], 409)
        self.popen.assert_not_called()

    def test_crash_after_intent_saved_before_spawn_blocks_port_after_restart(self):
        save = self.manager.save_state

        def save_then_crash():
            save()
            raise SystemExit('simulated service crash before Popen')

        with mock.patch.object(self.manager, 'save_state', side_effect=save_then_crash):
            with self.assertRaises(SystemExit):
                self.manager.launch('first')
        self.popen.assert_not_called()
        on_disk = json.loads(self.manager.state_path.read_text('utf-8'))
        self.assertTrue(on_disk['first']['pending'])
        restarted = panel.Manager(self.config, self.manager.state_path)
        self.assertTrue(restarted.alive('first'))
        self.assertEqual(restarted.launch('first')[0], 409)
        self.assertEqual(restarted.launch('second')[0], 409)
        self.popen.assert_not_called()

    def test_crash_after_spawn_before_identity_saved_blocks_port_after_restart(self):
        def fake_spawn(*args, **kwargs):
            # The intent must already be durable when a process can be created.
            on_disk = json.loads(self.manager.state_path.read_text('utf-8'))
            self.assertTrue(on_disk['first']['pending'])
            return self.child

        self.popen.side_effect = fake_spawn
        self.identity.side_effect = SystemExit('simulated service crash after Popen')
        with self.assertRaises(SystemExit):
            self.manager.launch('first')
        self.popen.assert_called_once()
        on_disk = json.loads(self.manager.state_path.read_text('utf-8'))
        self.assertTrue(on_disk['first']['pending'])
        restarted = panel.Manager(self.config, self.manager.state_path)
        self.assertEqual(restarted.launch('first')[0], 409)
        self.assertEqual(restarted.launch('second')[0], 409)
        self.popen.assert_called_once()

    def test_invalid_state_fails_closed_instead_of_resetting_launch_locks(self):
        state = self.root / 'damaged-state.json'
        for damaged in ('{invalid json', '[]', '"not an object"'):
            state.write_text(damaged, encoding='utf-8')
            with self.subTest(damaged=damaged), self.assertRaises(ValueError):
                panel.Manager(self.config, state)
            self.assertEqual(state.read_text('utf-8'), damaged)
        self.popen.assert_not_called()

    def test_unknown_id_never_launches(self):
        for key in ('missing', '../run.bat', 'first & calc.exe', 'first\r\nwhoami'):
            with self.subTest(key=key):
                self.assertEqual(self.manager.launch(key)[0], 404)
        self.popen.assert_not_called()

    def test_fixed_script_and_arguments_and_java_environment(self):
        self.assertEqual(self.manager.launch('first')[0], 202)
        args, kwargs = self.popen.call_args
        command = args[0]
        fixed = self.config['servers'][0]
        self.assertIn(' /d /s /c ', command)
        self.assertIn('call "' + fixed['script'] + '" nogui', command)
        self.assertEqual(kwargs['cwd'], fixed['cwd'])
        self.assertFalse(kwargs.get('shell', False))
        self.assertEqual(kwargs['env']['JAVA_HOME'], str(self.java.parent.parent))
        self.assertTrue(kwargs['env']['PATH'].startswith(str(self.java.parent)))
        self.assertEqual(kwargs['env']['ATM9_RESTART'], 'false')
        self.assertNotIn('stdin', kwargs)  # Host console is intentionally interactive.

    def test_configuration_cannot_escape_root_or_inject_shell_args(self):
        mutations = [lambda s: s.update(args=['nogui', '&calc']),
                     lambda s: s.update(script=str(self.root.parent / 'run.bat')),
                     lambda s: s.update(java=str(self.root / 'missing.exe'))]
        for mutation in mutations:
            config = copy.deepcopy(self.config)
            mutation(config['servers'][0])
            with self.subTest(server=config['servers'][0]), self.assertRaises((ValueError, OSError)):
                panel.Manager(config, self.root / 'other.json')
        self.popen.assert_not_called()


class HTTPTests(Fixture):
    def setUp(self):
        super().setUp()
        self.app = panel.Application(self.config, self.manager)
        self.httpd = panel.Server(('127.0.0.1', 0), self.app, context=None)
        self.port = self.httpd.server_address[1]
        self.host = f'127.0.0.1:{self.port}'
        self.app.hosts = {self.host}
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
        self.thread.start()
        self.addCleanup(self.close_server)
        self.cookie = None
        self.csrf = None

    def close_server(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)

    def request(self, method, path, payload=None, headers=None):
        body = None if payload is None else json.dumps(payload).encode()
        fields = {'Host': self.host}
        if method == 'POST':
            fields.update({'Origin': 'https://' + self.host, 'Content-Type': 'application/json'})
        if self.cookie:
            fields['Cookie'] = self.cookie
        if self.csrf:
            fields['X-CSRF-Token'] = self.csrf
        fields.update(headers or {})
        # CI workers share CPU; real PBKDF2 fixtures must not rely on a five-
        # second scheduling deadline. Production request limits are unchanged.
        connection = http.client.HTTPConnection('127.0.0.1', self.port, timeout=20)
        try:
            connection.request(method, path, body=body, headers=fields)
            response = connection.getresponse()
            data = response.read()
            result = json.loads(data) if data and response.getheader('Content-Type', '').startswith('application/json') else data
            return response.status, result, dict(response.getheaders())
        finally:
            connection.close()

    def login(self):
        code, data, headers = self.request('POST', '/api/login', {'password': self.password})
        self.assertEqual(code, 200)
        self.cookie = headers['Set-Cookie'].split(';', 1)[0]
        self.csrf = data['csrf']
        return headers

    def test_anonymous_cannot_read_status_or_start(self):
        self.assertEqual(self.request('GET', '/api/status')[0], 401)
        self.assertEqual(self.request('POST', '/api/start', {'id': 'first'})[0], 401)
        self.popen.assert_not_called()

    def test_login_status_logout_and_expired_session(self):
        self.assertEqual(self.request('POST', '/api/login', {'password': 'wrong'})[0], 401)
        headers = self.login()
        cookie = headers['Set-Cookie']
        for flag in ('Secure', 'HttpOnly', 'SameSite=Strict', 'Path=/'):
            self.assertIn(flag, cookie)
        code, data, _ = self.request('GET', '/api/status')
        self.assertEqual(code, 200)
        self.assertEqual(len(data['servers']), 2)
        self.assertEqual(data['csrf'], self.csrf)
        self.assertNotIn('script', json.dumps(data))
        self.assertNotIn(str(self.root), json.dumps(data))
        self.assertEqual(self.request('POST', '/api/logout', {})[0], 200)
        self.assertEqual(self.request('GET', '/api/status')[0], 401)
        self.login()
        token = self.cookie.split('=', 1)[1]
        self.app.sessions[token]['expires'] = time.time() - 1
        self.assertEqual(self.request('GET', '/api/status')[0], 401)
        self.popen.assert_not_called()

    def test_host_origin_and_csrf_must_match(self):
        self.login()
        attempts = [({'Host': 'attacker.example'}, 403),
                    ({'Origin': 'https://attacker.example'}, 403),
                    ({'Origin': 'http://' + self.host}, 403),
                    ({'Origin': ''}, 403),
                    ({'X-CSRF-Token': ''}, 403),
                    ({'X-CSRF-Token': 'wrong'}, 403)]
        for headers, expected in attempts:
            with self.subTest(headers=headers):
                self.assertEqual(self.request('POST', '/api/start', {'id': 'first'}, headers)[0], expected)
        self.popen.assert_not_called()

    def test_path_traversal_and_file_endpoints_are_not_served(self):
        self.login()
        for path in ('/../panel.py', '/%2e%2e/config.json', '/config.json', '/state.json',
                     '/panel.py', '/api/files', '/api/console', '/api/status?file=config.json'):
            with self.subTest(path=path):
                self.assertEqual(self.request('GET', path)[0], 404)
        for path in ('/api/stop', '/api/restart', '/api/command', '/api/files'):
            with self.subTest(path=path):
                self.assertEqual(self.request('POST', path, {'id': 'first'})[0], 404)
        self.popen.assert_not_called()

    def test_start_body_is_strict_and_unknown_id_rejected(self):
        self.login()
        for payload in ({'id': 'first', 'command': 'calc.exe'}, {'id': '../run.bat'},
                        {'id': 'first&calc'}, {'id': ['first']}, {}, []):
            with self.subTest(payload=payload):
                self.assertEqual(self.request('POST', '/api/start', payload)[0], 400)
        self.assertEqual(self.request('POST', '/api/start', {'id': 'missing'})[0], 404)
        self.popen.assert_not_called()

    def test_authenticated_start_then_shared_port_is_blocked(self):
        self.login()
        self.assertEqual(self.request('POST', '/api/start', {'id': 'first'})[0], 202)
        self.assertEqual(self.request('POST', '/api/start', {'id': 'first'})[0], 409)
        self.assertEqual(self.request('POST', '/api/start', {'id': 'second'})[0], 409)
        self.popen.assert_called_once()

    def test_login_schema_and_no_attempt_limit(self):
        for payload in ({'password': self.password, 'admin': True}, {'password': 3}, {'password': 'x' * 129}):
            with self.subTest(payload=payload):
                self.assertEqual(self.request('POST', '/api/login', payload)[0], 400)
        for _ in range(12):
            self.assertEqual(self.request('POST', '/api/login', {'password': 'bad'})[0], 401)
        self.assertEqual(self.request('POST', '/api/login', {'password': self.password})[0], 200)
        for _ in range(6):
            self.assertEqual(self.request('POST', '/api/login', {'password': self.password})[0], 200)
        self.popen.assert_not_called()

    def test_local_subnet_filter_excludes_other_networks(self):
        self.assertTrue(self.app.allowed_client('127.0.0.1'))
        self.assertTrue(self.app.allowed_client('192.168.50.9'))
        self.assertFalse(self.app.allowed_client('192.168.51.9'))
        self.assertFalse(self.app.allowed_client('100.100.100.100'))
        self.assertFalse(self.app.allowed_client('8.8.8.8'))

    def test_tailscale_ipv4_filter_excludes_lan_and_outside_cgnat(self):
        self.app.network = ipaddress.ip_network('100.64.0.0/10')
        allowed = ('100.64.0.1', '100.100.100.100', '100.127.255.254', '127.0.0.1')
        denied = ('100.63.255.255', '100.128.0.0', '10.134.89.9',
                  '192.168.1.1', '8.8.8.8', 'fd7a:115c:a1e0::4939:332e')
        for address in allowed:
            with self.subTest(address=address):
                self.assertTrue(self.app.allowed_client(address))
        for address in denied:
            with self.subTest(address=address):
                self.assertFalse(self.app.allowed_client(address))
        self.popen.assert_not_called()


if __name__ == '__main__':
    unittest.main(verbosity=2)
