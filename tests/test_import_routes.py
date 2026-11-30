"""Import HTTP and registration tests use disposable files and mocked processes."""
import copy
import http.client
import json
import os
from pathlib import Path
import threading
import unittest
from unittest import mock

import panel
import test_panel


class ImportHTTPTests(test_panel.Fixture):
    request = test_panel.HTTPTests.request
    login = test_panel.HTTPTests.login
    close_server = test_panel.HTTPTests.close_server

    def setUp(self):
        super().setUp()
        self.app = panel.Application(self.config, self.manager)
        self.service = mock.Mock()
        self.app._imports = self.service
        self.job_id = 'a' * 32
        self.job = {'id': self.job_id, 'status': 'uploading'}
        self.service.create.return_value = (201, {'job': self.job, 'chunk_size': panel.IMPORT_CHUNK_BYTES})
        self.service.list.return_value = [self.job]
        self.service.get.return_value = (200, {'job': self.job})
        self.service.start.return_value = (202, {'job': self.job})
        self.httpd = panel.Server(('127.0.0.1', 0), self.app, context=None)
        self.port = self.httpd.server_address[1]
        self.host = f'127.0.0.1:{self.port}'
        self.app.hosts = {self.host}
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={'poll_interval': .01}, daemon=True)
        self.thread.start()
        self.addCleanup(self.close_server)
        self.cookie = self.csrf = None

    def binary(self, headers=None, body=b'zip', authenticated=True, send=True, path=None):
        connection = http.client.HTTPConnection('127.0.0.1', self.port, timeout=3)
        fields = [('Host', self.host), ('Origin', 'https://' + self.host),
                  ('Content-Type', 'application/octet-stream'), ('Content-Length', str(len(body))),
                  ('X-Upload-Offset', '0')]
        if authenticated and self.cookie:
            fields.extend([('Cookie', self.cookie), ('X-CSRF-Token', self.csrf)])
        for name, value in (headers or []):
            fields = [item for item in fields if item[0].lower() != name.lower()]
            if isinstance(value, list):
                fields.extend((name, part) for part in value)
            elif value is not None:
                fields.append((name, value))
        try:
            connection.putrequest('POST', path or f'/api/imports/{self.job_id}/upload', skip_host=True)
            for name, value in fields:
                connection.putheader(name, value)
            connection.endheaders(body if send else None)
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def test_import_reads_require_login_and_routes_are_exact(self):
        for path in ('/api/imports', f'/api/imports/{self.job_id}'):
            self.assertEqual(self.request('GET', path)[0], 401)
        self.service.list.assert_not_called()
        self.login()
        self.assertEqual(self.request('GET', '/api/imports')[1], {'jobs': [self.job]})
        self.assertEqual(self.request('GET', f'/api/imports/{self.job_id}')[1], {'job': self.job})
        for path in ('/api/imports?all=true', '/api/imports/../../config.json', '/api/imports/' + 'A' * 32):
            self.assertEqual(self.request('GET', path)[0], 404)

    def test_unauthenticated_and_bad_csrf_uploads_reject_without_body(self):
        self.assertEqual(self.binary(send=False)[0], 401)
        self.login()
        self.assertEqual(self.binary(headers=[('X-CSRF-Token', 'wrong')], send=False)[0], 403)
        self.service.upload.assert_not_called()

    def test_chunk_stream_offset_and_size_forwarded_once(self):
        self.login()
        def upload(job_id, offset, size, stream):
            self.assertEqual((job_id, offset, size), (self.job_id, 4194304, 3))
            self.assertEqual(stream.read(size), b'zip')
            return 200, {'job': self.job, 'uploaded': offset + size}
        self.service.upload.side_effect = upload
        code, data = self.binary(headers=[('X-Upload-Offset', '4194304')])
        self.assertEqual((code, data['uploaded']), (200, 4194307))
        self.service.upload.assert_called_once()

    def test_malformed_chunk_headers_reject_without_body_or_dispatch(self):
        self.login()
        cases = [ [('Content-Length', None)], [('Content-Length', ['3', '3'])],
                  [('Content-Length', str(panel.IMPORT_CHUNK_BYTES + 1))], [('Content-Length', '-1')],
                  [('Content-Length', '0')], [('Content-Length', '+3')],
                  [('X-Upload-Offset', '-1')], [('X-Upload-Offset', ['0', '0'])],
                  [('X-Upload-Offset', '1.5')], [('X-Upload-Offset', None)],
                  [('Content-Type', 'application/json')], [('Transfer-Encoding', 'chunked')] ]
        for headers in cases:
            with self.subTest(headers=headers):
                self.assertEqual(self.binary(headers=headers, send=False)[0], 400)
        self.service.upload.assert_not_called()

    def test_create_and_start_validate_shape_and_csrf(self):
        payload = {'filename': '整合包.zip', 'size': 3, 'kind': 'auto', 'name': '', 'accept_eula': True}
        self.login()
        self.assertEqual(self.request('POST', '/api/imports', payload)[0], 201)
        self.service.create.assert_called_once_with(payload)
        self.assertEqual(self.request('POST', f'/api/imports/{self.job_id}/start', {})[0], 202)
        self.service.start.assert_called_once_with(self.job_id)
        self.assertEqual(self.request('POST', '/api/imports', dict(payload, command='bad'))[0], 400)
        self.assertEqual(self.request('POST', f'/api/imports/{self.job_id}/start', {'command': 'bad'})[0], 400)
        self.assertEqual(self.request('POST', '/api/imports', payload, {'X-CSRF-Token': 'wrong'})[0], 403)
        self.assertEqual(self.service.start.call_count, 1)
        self.assertEqual(self.service.create.call_count, 1)

    def test_internal_import_errors_do_not_expose_paths(self):
        self.login()
        sensitive = str(self.root / 'secret')
        for operation, method, path, payload in (
                ('list', 'GET', '/api/imports', None),
                ('get', 'GET', f'/api/imports/{self.job_id}', None),
                ('start', 'POST', f'/api/imports/{self.job_id}/start', {})):
            getattr(self.service, operation).side_effect = RuntimeError(sensitive)
            code, data, _ = self.request(method, path, payload)
            self.assertEqual(code, 500)
            self.assertNotIn(sensitive, json.dumps(data))
        self.service.upload.side_effect = RuntimeError(sensitive)
        code, data = self.binary()
        self.assertEqual(code, 500)
        self.assertNotIn(sensitive, json.dumps(data))

    def test_import_assets_public_but_not_python_source(self):
        for asset in ('/imports.js', '/imports.css'):
            self.assertEqual(self.request('GET', asset)[0], 200)
        self.assertEqual(self.request('GET', '/pack_imports.py')[0], 404)

    def test_server_archives_are_not_downloadable_before_or_after_login(self):
        for endpoint in ('/api/server-downloads/first','/server.zip','/api/server-downloads/first.zip'):
            self.assertEqual(self.request('GET',endpoint)[0],404)
        self.login()
        for endpoint in ('/api/server-downloads/first','/server.zip','/api/server-downloads/first.zip'):
            self.assertEqual(self.request('GET',endpoint)[0],404)
            self.assertEqual(self.request('HEAD',endpoint)[0],404)


class RegistrationTests(test_panel.Fixture):
    def setUp(self):
        super().setUp()
        rows = mock.patch('external.process_rows', return_value=[])
        rows.start()
        self.addCleanup(rows.stop)
        self.config_path = self.root / 'config.json'
        self.config_path.write_text(json.dumps(self.config), 'utf-8')
        cwd = self.root / 'Imported_(25572)'
        cwd.mkdir()
        (cwd / 'run.bat').write_text('@echo off\n', 'ascii')
        self.entry = {'id': 'imported', 'name': 'Imported', 'cwd': str(cwd),
                      'script': str(cwd / 'run.bat'), 'java': str(self.java),
                      'port': 25572, 'args': [], 'managed': True}

    def test_registration_persists_and_updates_discovery_without_launch(self):
        self.manager.add_server(self.entry, self.config_path)
        saved = json.loads(self.config_path.read_text('utf-8'))
        self.assertEqual(saved['servers'][-1], self.entry)
        self.assertEqual(saved['password_hash'], self.config['password_hash'])
        self.assertEqual(self.manager.servers['imported'], self.entry)
        self.manager.add_server(self.entry, self.config_path)
        self.assertEqual(len(json.loads(self.config_path.read_text('utf-8'))['servers']), 3)
        self.popen.assert_not_called()

    def test_colliding_ports_ids_and_directories_are_rejected(self):
        for change in ({'port': 25566}, {'port': 25586}, {'port': 25546},
                       {'id': 'first'}, {'managed': 'true'},
                       {'cwd': self.config['servers'][0]['cwd'], 'script': self.config['servers'][0]['script']}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.manager.add_server(dict(self.entry, **change), self.config_path)
        self.assertNotIn('imported', self.manager.servers)

    def test_failed_atomic_publish_keeps_memory_and_disk_unchanged(self):
        original = self.config_path.read_bytes()
        with mock.patch.object(Path, 'replace', side_effect=OSError('mock disk failure')):
            with self.assertRaises(OSError):
                self.manager.add_server(self.entry, self.config_path)
        self.assertEqual(self.config_path.read_bytes(), original)
        self.assertNotIn('imported', self.manager.servers)
        self.assertFalse(self.config_path.with_name('config.json.import.tmp').exists())

    def test_managed_launch_uses_fixed_supervisor_and_sanitized_environment(self):
        self.manager.add_server(self.entry, self.config_path)
        (self.root / 'managed_server.py').write_text('# test fixture only', 'ascii')
        polluted = {name: '-javaagent:evil.jar' for name in
                    ('JAVA_TOOL_OPTIONS', '_JAVA_OPTIONS', 'JDK_JAVA_OPTIONS', 'CLASSPATH')}
        with mock.patch.object(panel, 'BASE', self.root), mock.patch.dict(os.environ, polluted):
            self.assertEqual(self.manager.launch('imported')[0], 202)
        command = self.popen.call_args.args[0]
        self.assertIsInstance(command, list)
        self.assertEqual(command[1:], [str(self.root / 'managed_server.py'), '--id', 'imported',
                                      '--config', str(self.config_path)])
        self.assertEqual(Path(command[0]).name, 'python.exe')
        self.assertEqual(self.popen.call_args.kwargs['creationflags'], panel.subprocess.CREATE_NO_WINDOW)
        for name in polluted:
            self.assertNotIn(name, self.popen.call_args.kwargs['env'])


if __name__ == '__main__':
    unittest.main()
