"""Authenticated tiny client updates; temporary artifacts and loopback HTTP only."""
import hashlib
import json
import unittest
import zipfile
from unittest import mock

import gateway_client_components as components
import test_panel
import test_user_routes


class ClientComponentHTTPTests(unittest.TestCase):
    request = test_panel.HTTPTests.request
    login_user = test_user_routes.UserHTTPTests.login_user

    def setUp(self):
        fixture = test_user_routes.UserHTTPTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        for name in ('root', 'config', 'manager', 'app', 'httpd', 'port', 'host',
                     'admin_password', 'player_password'):
            setattr(self, name, getattr(fixture, name))
        self.cookie = self.csrf = None
        self.component_root = self.root / 'client-components'
        self.component_root.mkdir()
        self.filename = 'mc-world-selector-client-forge-1.20.1-1.1.0.jar'
        self.jar = self.component_root / self.filename
        with zipfile.ZipFile(self.jar, 'w') as archive:
            archive.writestr(components.MARKER, json.dumps({
                'component': components.COMPONENT, 'protocol': 1,
                'minecraft': '1.20.1', 'loader': 'forge', 'version': '1.1.0'}))
            archive.writestr('test-fixture.txt', 'No Minecraft code or live game actions')
        self.original = self.jar.read_bytes()
        self.checksum = hashlib.sha256(self.original).hexdigest()
        self.catalog = {'schema': 1, 'components': [{
            'minecraft': '1.20.1', 'loader': 'forge', 'version': '1.1.0',
            'filename': self.filename, 'sha256': self.checksum}]}
        (self.component_root / 'catalog.json').write_text(json.dumps(self.catalog), 'utf-8')
        self.enterContext(mock.patch.object(components, 'ROOT', self.component_root))
        self.group = {'id': 'first', 'enabled': True,
                      'plan': {'facts': {'minecraft': '1.20.1', 'loader': 'forge'}}}
        self.app.gateways.groups['first'] = self.group
        self.route = '/api/client-components/first'

    def test_unsigned_get_and_head_are_blocked(self):
        for method in ('GET', 'HEAD'):
            with self.subTest(method=method):
                code, data, _ = self.request(method, self.route)
                self.assertEqual(code, 401)
                if method == 'HEAD': self.assertEqual(data, b'')

    def test_player_and_admin_receive_verified_exact_jar_and_head_metadata(self):
        for user in ('PlayerOne', 'Admin'):
            with self.subTest(user=user):
                self.login_user(user)
                code, data, headers = self.request('GET', self.route)
                self.assertEqual(code, 200)
                self.assertEqual(data, self.original)
                self.assertEqual(headers['Content-Type'], 'application/java-archive')
                self.assertEqual(headers['X-Content-SHA256'], self.checksum)
                self.assertEqual(headers['Content-Length'], str(len(self.original)))
                self.assertEqual(headers['Content-Disposition'], 'attachment; filename="'+self.filename+'"')
                self.assertIn('no-store', headers['Cache-Control'])
                self.assertEqual(headers['X-Content-Type-Options'], 'nosniff')
                code, data, head = self.request('HEAD', self.route)
                self.assertEqual((code, data), (200, b''))
                self.assertEqual(head['Content-Length'], headers['Content-Length'])
                self.assertEqual(head['X-Content-SHA256'], self.checksum)

    def test_disabled_unsupported_unknown_and_gateway_failure_are_unavailable(self):
        self.login_user('PlayerOne')
        self.group['enabled'] = False
        self.assertEqual(self.request('GET', self.route)[0], 404)
        self.assertIsNone(self.app.public_client_selector('first'))
        self.group['enabled'] = True
        self.group['plan']['facts']['minecraft'] = 'unavailable-version'
        self.assertEqual(self.request('GET', self.route)[0], 404)
        self.assertEqual(self.request('GET', '/api/client-components/unknown')[0], 404)
        self.app.gateways.error = 'PRIVATE_CONFIG_PATH'
        code, data, _ = self.request('GET', self.route)
        self.assertEqual(code, 503)
        self.assertNotIn('PRIVATE_CONFIG_PATH', json.dumps(data))
        self.assertIsNone(self.app.public_client_selector('first'))

    def test_status_exposes_only_public_component_metadata_and_actual_enabled_flag(self):
        self.login_user('PlayerOne')
        statuses = [{'id': 'first', 'name': 'Fixture', 'state': 'stopped', 'can_start': True}]
        with mock.patch.object(self.manager, 'snapshot', return_value=statuses), \
             mock.patch.object(self.app.gateways, 'shutdown_snapshot', return_value=None):
            code, data, _ = self.request('GET', '/api/status')
            self.assertEqual(code, 200)
            server = data['servers'][0]
            self.assertIs(server['gateway_enabled'], True)
            self.assertEqual(server['client_selector'], {
                'available': True, 'download_url': self.route, 'filename': self.filename,
                'version': '1.1.0', 'size': len(self.original), 'sha256': self.checksum})
            self.assertNotIn(str(self.root), json.dumps(data))
            self.group['enabled'] = False
            self.app.read_snapshots.invalidate()
            code, data, _ = self.request('GET', '/api/status')
            self.assertIs(data['servers'][0]['gateway_enabled'], False)
            self.assertIsNone(data['servers'][0]['client_selector'])

    def test_modified_artifact_is_not_downloaded_or_advertised(self):
        self.login_user('PlayerOne')
        self.jar.write_bytes(b'tampered content')
        code, data, _ = self.request('GET', self.route)
        self.assertEqual(code, 503)
        self.assertIsInstance(data, dict)
        self.assertNotIn(str(self.root), json.dumps(data))
        self.assertIsNone(self.app.public_client_selector('first'))

    def test_replacement_after_registry_verification_is_caught_before_response(self):
        self.login_user('PlayerOne')
        select = components.select_component
        def replaced(*args, **kwargs):
            component = select(*args, **kwargs)
            self.jar.write_bytes(b'changed after the first checksum')
            return component
        with mock.patch.object(components, 'select_component', side_effect=replaced):
            code, data, _ = self.request('GET', self.route)
        self.assertEqual(code, 503)
        self.assertIsInstance(data, dict)

    def test_fixed_route_cannot_choose_paths_archives_or_query_filenames(self):
        self.login_user('PlayerOne')
        for path in ('/api/client-components/../config.json',
                     '/api/client-components/%2e%2e',
                     self.route+'?filename=config.json',
                     '/api/client-components/first/server.zip',
                     '/client-selectors/'+self.filename,
                     '/api/client-components/first.jar'):
            with self.subTest(path=path): self.assertEqual(self.request('GET', path)[0], 404)
        malicious = dict(self.catalog['components'][0], filename='../private.jar', path=str(self.jar))
        with mock.patch.object(self.app, 'client_selector', return_value=malicious):
            self.assertEqual(self.request('GET', self.route)[0], 503)

    def test_verified_registry_path_cannot_be_redirected_outside_fixed_root(self):
        self.login_user('PlayerOne')
        other = self.root / self.filename
        other.write_bytes(self.original)
        component = dict(self.catalog['components'][0], path=str(other))
        with mock.patch.object(self.app, 'client_selector', return_value=component):
            self.assertEqual(self.request('GET', self.route)[0], 503)

    def test_maintenance_blocks_player_but_allows_administrator(self):
        self.login_user('PlayerOne')
        self.app.maintenance.set_enabled(True)
        code, data, _ = self.request('GET', self.route)
        self.assertEqual(code, 503)
        self.assertEqual(data['code'], 'maintenance')
        self.login_user('Admin')
        self.assertEqual(self.request('GET', self.route)[:2], (200, self.original))

    def test_logged_out_or_expired_sessions_cannot_reuse_direct_download_link(self):
        self.login_user('PlayerOne')
        cookie = self.cookie
        self.assertEqual(self.request('POST', '/api/logout', {})[0], 200)
        self.cookie = cookie
        self.assertEqual(self.request('GET', self.route)[0], 401)
        self.login_user('PlayerOne')
        with self.app.lock:
            for value in self.app.sessions.values(): value['expires'] = 0
        self.assertEqual(self.request('GET', self.route)[0], 401)


if __name__ == '__main__': unittest.main()
