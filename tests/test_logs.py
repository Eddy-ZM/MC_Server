"""Read-only log security tests using temporary files and mocked process creation."""
import json
import os
from pathlib import Path
import threading
import unittest
from unittest import mock

import panel
import test_panel as fixtures


class LogFixture(fixtures.Fixture):
    def setUp(self):
        super().setUp()
        self.first = self.config['servers'][0]
        self.cwd = Path(self.first['cwd'])
        self.logs = self.cwd / 'logs'
        self.logs.mkdir()
        self.log = self.logs / 'latest.log'
        self.properties = self.cwd / 'server.properties'
        self.rcon_secret = 'fixture-rcon-secret+[0]'
        for server in self.config['servers']:
            (Path(server['cwd']) / 'server.properties').write_text(
                'rcon.password=' + self.rcon_secret + '\nserver-port=25566\n', encoding='utf-8')

    def read_log(self):
        code, payload = self.manager.read_logs('first')
        self.assertEqual(code, 200)
        self.popen.assert_not_called()
        return payload


class LogManagerTests(LogFixture):
    def test_chinese_legacy_gbk_and_utf16_logs_decode_before_redaction(self):
        line='[INFO] 中文玩家进入服务器 password=secret-value\n'
        for encoding in ('utf-8','gb18030','utf-16'):
            with self.subTest(encoding=encoding):
                self.log.write_bytes(line.encode(encoding))
                text=self.read_log()['text']
                self.assertIn('中文玩家进入服务器',text)
                self.assertNotIn('secret-value',text)
                self.assertNotIn('\ufffd',text)

    def test_unknown_ids_never_read_files_or_launch(self):
        for key in ('missing', '../server.properties', 'first/latest.log', 'first?file=secret', 'first&calc'):
            with self.subTest(key=key):
                code, _ = self.manager.read_logs(key)
                self.assertEqual(code, 404)
        self.popen.assert_not_called()

    def test_missing_latest_log_is_a_normal_empty_result(self):
        payload = self.read_log()
        self.assertEqual(payload['id'], 'first')
        self.assertEqual(payload['name'], 'first')
        self.assertFalse(payload['exists'])
        self.assertEqual(payload['text'], '')
        self.assertIsNone(payload['updated_at'])
        self.assertFalse(payload['truncated'])
        self.assertNotIn(str(self.root), json.dumps(payload))

    def test_utf8_log_and_invalid_bytes_are_returned_as_plain_text(self):
        self.log.write_bytes('玩家加入，服务器就绪\n<script>alert(1)</script>\n'.encode('utf-8') + b'bad-byte=\xff\n')
        payload = self.read_log()
        self.assertTrue(payload['exists'])
        self.assertIn('玩家加入，服务器就绪', payload['text'])
        self.assertIn('<script>alert(1)</script>', payload['text'])
        self.assertIn('\ufffd', payload['text'])
        self.assertIsInstance(payload['updated_at'], (int, float))
        self.assertFalse(payload['truncated'])

    def test_at_most_last_200_lines_are_returned(self):
        self.log.write_text(''.join(f'line-{number:04d}\n' for number in range(501)), encoding='utf-8')
        payload = self.read_log()
        lines = payload['text'].splitlines()
        self.assertLessEqual(len(lines), 200)
        self.assertEqual(lines[-1], 'line-0500')
        self.assertNotIn('line-0000', payload['text'])
        self.assertTrue(payload['truncated'])

    def test_large_log_reads_only_a_bounded_tail(self):
        self.log.write_bytes(b'earlier-line\n' * 200000 + b'LAST-MARKER\n')
        original_open = Path.open
        amounts = []

        class TrackedFile:
            def __init__(self, real):
                self.real = real

            def __getattr__(self, name):
                return getattr(self.real, name)

            def __enter__(self):
                self.real.__enter__()
                return self

            def __exit__(self, *args):
                return self.real.__exit__(*args)

            def read(self, *args, **kwargs):
                result = self.real.read(*args, **kwargs)
                amounts.append(len(result))
                return result

        def tracking_open(path, *args, **kwargs):
            real = original_open(path, *args, **kwargs)
            return TrackedFile(real) if path == self.log else real

        with mock.patch.object(Path, 'open', new=tracking_open):
            payload = self.read_log()
        self.assertTrue(amounts, 'The log file should be opened through the bounded reader')
        self.assertLessEqual(sum(amounts), 65536)
        self.assertIn('LAST-MARKER', payload['text'])
        self.assertLessEqual(len(payload['text'].splitlines()), 200)
        self.assertTrue(payload['truncated'])

    def test_partial_first_line_is_dropped_before_secret_redaction(self):
        # The allowed tail begins inside a secret value; none of that partial line may be shown.
        self.log.write_bytes(b'password=' + b'x' * 70000 + b'\npublic-line\n')
        payload = self.read_log()
        self.assertEqual(payload['text'].strip(), 'public-line')
        self.assertTrue(payload['truncated'])

    def test_giant_single_line_does_not_leak_secret_suffix(self):
        self.log.write_bytes(b'password=' + b'x' * 70000)
        payload = self.read_log()
        self.assertNotIn('x' * 20, payload['text'])
        self.assertTrue(payload['truncated'])

    def test_rcon_literal_and_common_secret_fields_are_redacted(self):
        secrets = [self.rcon_secret, 'fixture-token-value', 'fixture-password-value', 'fixture-api-key-value']
        self.log.write_text('embedded ' + self.rcon_secret + ' anywhere\n'
                            'token=fixture-token-value\npassword: fixture-password-value\n'
                            'api_key=fixture-api-key-value\nordinary=hello\n', encoding='utf-8')
        payload = self.read_log()
        for secret in secrets:
            with self.subTest(secret=secret):
                self.assertNotIn(secret, payload['text'])
        self.assertIn('ordinary=hello', payload['text'])

    def test_rotation_reopens_current_fixed_latest_log(self):
        self.log.write_text('old file\n', encoding='utf-8')
        self.assertIn('old file', self.read_log()['text'])
        self.log.rename(self.logs / 'rotated.log')
        self.log.write_text('new file\n', encoding='utf-8')
        self.assertEqual(self.read_log()['text'].strip(), 'new file')
        self.log.unlink()
        self.assertFalse(self.read_log()['exists'])

    def test_java_properties_escapes_and_continuation_are_redacted(self):
        self.properties.write_text('rcon.password=first\\u0031\\\n  second\\:part\\\\tail\n', encoding='utf-8')
        secret = 'first1second:part\\tail'
        self.log.write_text('arbitrary message ' + secret + '\n', encoding='utf-8')
        payload = self.read_log()
        self.assertNotIn(secret, payload['text'])
        self.assertIn('arbitrary message', payload['text'])

    def test_login_commands_json_keys_and_authorization_tokens_are_redacted(self):
        secrets = ('login-password', 'register-password', 'json-secret with spaces', 'bearer-token')
        self.log.write_text('player issued /login login-password\n'
                            'player issued /register register-password register-password\n'
                            '{"secret":"json-secret with spaces"}\n'
                            'Authorization: Bearer bearer-token\n', encoding='utf-8')
        payload = self.read_log()
        for secret in secrets:
            with self.subTest(secret=secret):
                self.assertNotIn(secret, payload['text'])

    def test_read_failure_is_generic_and_does_not_reveal_paths(self):
        self.log.write_text('public text\n', encoding='utf-8')
        original_open = Path.open

        def blocked_open(path, *args, **kwargs):
            if path == self.log:
                raise OSError('PRIVATE PATH ' + str(self.log))
            return original_open(path, *args, **kwargs)

        with mock.patch.object(Path, 'open', new=blocked_open):
            code, payload = self.manager.read_logs('first')
        self.assertEqual(code, 503)
        self.assertNotIn(str(self.root), json.dumps(payload))
        self.assertNotIn('PRIVATE PATH', json.dumps(payload))

    def test_unsafe_properties_read_fails_closed_instead_of_unredacted_log(self):
        self.log.write_text(self.rcon_secret + '\n', encoding='utf-8')
        original_open = Path.open

        def blocked_properties(path, *args, **kwargs):
            if path == self.properties:
                raise PermissionError('PRIVATE PROPERTIES PATH ' + str(self.properties))
            return original_open(path, *args, **kwargs)

        with mock.patch.object(Path, 'open', new=blocked_properties):
            code, payload = self.manager.read_logs('first')
        self.assertIn(code, (403, 503))
        self.assertNotIn(self.rcon_secret, json.dumps(payload))
        self.assertNotIn(str(self.root), json.dumps(payload))

    def test_oversized_properties_fails_closed(self):
        self.properties.write_bytes(b'# padding\n' * 10000 + b'rcon.password=fixture-late-secret\n')
        self.log.write_text('fixture-late-secret\n', encoding='utf-8')
        code, payload = self.manager.read_logs('first')
        self.assertIn(code, (403, 503))
        self.assertNotIn('fixture-late-secret', json.dumps(payload))

    def test_missing_properties_fails_closed(self):
        self.log.write_text(self.rcon_secret + '\n', encoding='utf-8')
        self.properties.unlink()
        code, payload = self.manager.read_logs('first')
        self.assertEqual(code, 503)
        self.assertNotIn(self.rcon_secret, json.dumps(payload))

    def test_configured_secret_equal_to_field_name_does_not_disable_key_redaction(self):
        self.properties.write_text('rcon.password=token\n', encoding='utf-8')
        self.log.write_text('token=otherSecret\npassword=moreSecret\nraw token\n', encoding='utf-8')
        payload = self.read_log()
        self.assertNotIn('otherSecret', payload['text'])
        self.assertNotIn('moreSecret', payload['text'])
        self.assertNotIn('raw token', payload['text'])

    def test_logs_directory_junction_or_symlink_cannot_escape(self):
        outside = self.root / 'private-directory'
        outside.mkdir()
        (outside / 'latest.log').write_text('PRIVATE OTHER FILE\n', encoding='utf-8')
        self.logs.rmdir()
        if os.name == 'nt':
            import _winapi
            _winapi.CreateJunction(str(outside), str(self.logs))
        else:
            self.logs.symlink_to(outside, target_is_directory=True)
        code, payload = self.manager.read_logs('first')
        self.assertEqual(code, 403)
        self.assertNotIn('PRIVATE OTHER FILE', json.dumps(payload))
        self.assertNotIn(str(self.root), json.dumps(payload))


class LogHTTPTests(LogFixture):
    request = fixtures.HTTPTests.request
    login = fixtures.HTTPTests.login
    close_server = fixtures.HTTPTests.close_server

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
        self.cookie = None
        self.csrf = None

    def test_logs_require_authentication(self):
        self.log.write_text('authenticated readers only\n', encoding='utf-8')
        code, payload, _ = self.request('GET', '/api/logs/first')
        self.assertEqual(code, 401)
        self.assertNotIn('authenticated readers only', json.dumps(payload))
        self.popen.assert_not_called()

    def test_authenticated_read_only_log_payload(self):
        self.log.write_text('public read only log\n', encoding='utf-8')
        self.login()
        code, payload, headers = self.request('GET', '/api/logs/first')
        self.assertEqual(code, 200)
        self.assertEqual(set(payload), {'id', 'name', 'text', 'updated_at', 'exists', 'truncated'})
        self.assertEqual(payload['text'].strip(), 'public read only log')
        self.assertIn('no-store', headers['Cache-Control'])
        self.popen.assert_not_called()

    def test_no_path_or_query_can_choose_an_arbitrary_file(self):
        self.login()
        for path in ('/api/logs/missing', '/api/logs/../server.properties', '/api/logs/%2e%2e',
                     '/api/logs/first/latest.log', '/api/logs/first?file=server.properties',
                     '/api/logs/first%2f..', '/api/logs/FIRST', '/api/logs/first/',
                     '/api/logs/first?command=stop'):
            with self.subTest(path=path):
                code, payload, _ = self.request('GET', path)
                self.assertEqual(code, 404)
                self.assertNotIn(self.rcon_secret, json.dumps(payload))
        self.popen.assert_not_called()

    def test_no_post_log_console_command_stop_or_restart_endpoint_exists(self):
        self.login()
        for path in ('/api/logs/first', '/api/console', '/api/command', '/api/stop', '/api/restart'):
            with self.subTest(path=path):
                self.assertEqual(self.request('POST', path, {'id': 'first', 'command': 'stop'})[0], 404)
        self.popen.assert_not_called()

    def test_expired_session_cannot_keep_reading_logs(self):
        self.login()
        token = self.cookie.split('=', 1)[1]
        self.app.sessions[token]['expires'] = 0
        self.assertEqual(self.request('GET', '/api/logs/first')[0], 401)
        self.popen.assert_not_called()


if __name__ == '__main__':
    unittest.main(verbosity=2)
