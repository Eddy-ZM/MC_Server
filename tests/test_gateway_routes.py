"""Gateway HTTP contracts on loopback with temporary users and fake launchers."""
import http.client
import json
import secrets
import threading
import time
from unittest import mock

import panel
import test_panel
import test_user_routes
from gateway_security import GatewayError, signature
from users import UserStore


class GatewayHTTPTests(test_panel.Fixture):
    request=test_panel.HTTPTests.request
    close_server=test_panel.HTTPTests.close_server
    login_user=test_user_routes.UserHTTPTests.login_user

    def setUp(self):
        super().setUp()
        self.admin_password=secrets.token_urlsafe(16)
        self.player_password=secrets.token_urlsafe(16)
        self.config.update(users_required=True,users_path=str(self.root/'users.json'))
        self.store=UserStore(self.config['users_path'])
        self.store.bootstrap([
            {'username':'Admin','password':self.admin_password,'minecraft_name':'ExampleAdmin','role':'admin'},
            {'username':'PlayerOne','password':self.player_password,'minecraft_name':'PlayerOne','role':'user'}])
        self.app=panel.Application(self.config,self.manager)
        self.httpd=panel.Server(('127.0.0.1',0),self.app,context=None)
        self.port=self.httpd.server_address[1];self.host=f'127.0.0.1:{self.port}';self.app.hosts={self.host}
        self.thread=threading.Thread(target=self.httpd.serve_forever,kwargs={'poll_interval':.01},daemon=True)
        self.thread.start();self.addCleanup(self.close_server)
        self.cookie=self.csrf=None

    def control_setup(self):
        self.control_secret=secrets.token_hex(32)
        self.app.gateways.groups['first']={'id':'first','enabled':True,'control_secret':self.control_secret,'processes':{}}
        self.control_path='/api/gateway-control/first/heartbeat'

    def control_request(self,raw=b'{"players":[]}',*,signed_raw=None,nonce=None,headers=None,extra_headers=()):
        stamp=str(int(time.time()));nonce=nonce or secrets.token_hex(16)
        fields={'Host':self.host,'Origin':'https://'+self.host,'Content-Type':'application/json',
                'Content-Length':str(len(raw)),'X-MC-Gateway-Time':stamp,'X-MC-Gateway-Nonce':nonce,
                'X-MC-Gateway-Signature':signature(self.control_secret,self.control_path,stamp,nonce,raw if signed_raw is None else signed_raw)}
        fields.update(headers or {})
        connection=http.client.HTTPConnection('127.0.0.1',self.port,timeout=20)
        try:
            connection.putrequest('POST',self.control_path,skip_host=True)
            for key,value in fields.items():connection.putheader(key,value)
            for key,value in extra_headers:connection.putheader(key,value)
            connection.endheaders(raw)
            response=connection.getresponse();body=response.read()
            return response.status,json.loads(body)
        finally:connection.close()

    def test_gateway_get_requires_login_and_passes_current_role(self):
        path='/api/servers/first/gateway'
        with mock.patch.object(self.app.gateways,'snapshot',return_value={'id':'first'}) as snapshot:
            self.assertEqual(self.request('GET',path)[0],401);snapshot.assert_not_called()
            self.login_user('PlayerOne')
            self.assertEqual(self.request('GET',path)[0],200)
            snapshot.assert_called_once_with('first',is_admin=False);snapshot.reset_mock()
            self.login_user()
            self.assertEqual(self.request('GET',path)[0],200)
            snapshot.assert_called_once_with('first',is_admin=True)

    def test_gateway_get_sanitizes_missing_and_unexpected_failures(self):
        self.login_user();path='/api/servers/first/gateway'
        with mock.patch.object(self.app.gateways,'snapshot',side_effect=GatewayError('private missing path')):
            code,data,_=self.request('GET',path)
        self.assertEqual(code,404);self.assertNotIn('private missing path',json.dumps(data))
        self.app.read_snapshots.invalidate()
        with mock.patch.object(self.app.gateways,'snapshot',side_effect=OSError('private disk path')),mock.patch.object(panel,'LOG'):
            code,data,_=self.request('GET',path)
        self.assertEqual(code,503);self.assertNotIn('private disk path',json.dumps(data))

    def test_all_gateway_actions_require_login_and_admin(self):
        actions=('check','prepare','enable','disable','remove')
        with mock.patch.object(self.app.gateways,'action') as action:
            for operation in actions:
                self.assertEqual(self.request('POST','/api/servers/first/gateway/'+operation,{})[0],401)
            self.login_user('PlayerOne')
            for operation in actions:
                self.assertEqual(self.request('POST','/api/servers/first/gateway/'+operation,{})[0],403)
            action.assert_not_called()

    def test_gateway_admin_actions_require_csrf_origin_and_empty_body(self):
        self.login_user();path='/api/servers/first/gateway/prepare'
        with mock.patch.object(self.app.gateways,'action',return_value=(202,{'message':'preparing'})) as action:
            self.assertEqual(self.request('POST',path,{}, {'X-CSRF-Token':'bad'})[0],403)
            self.assertEqual(self.request('POST',path,{}, {'Origin':'https://attacker.invalid'})[0],403)
            for payload in ({'id':'first'},{'port':25565},{'root':'elsewhere'},{'actor_id':'admin'}):
                self.assertEqual(self.request('POST',path,payload)[0],400)
            action.assert_not_called()
            for operation in ('check','prepare','enable','disable','remove'):
                self.assertEqual(self.request('POST','/api/servers/first/gateway/'+operation,{})[0],202)
            self.assertEqual(action.call_args_list,[mock.call('first',operation) for operation in ('check','prepare','enable','disable','remove')])

    def test_existing_session_authority_is_rechecked_after_role_changes(self):
        player=self.login_user('PlayerOne');path='/api/servers/first/gateway/enable'
        with mock.patch.object(self.app.gateways,'action',return_value=(200,{'message':'enabled'})) as action:
            self.store.set_role(player['id'],'admin')
            self.assertEqual(self.request('POST',path,{})[0],200)
            self.store.set_role(player['id'],'user');action.reset_mock()
            self.assertEqual(self.request('POST',path,{})[0],403);action.assert_not_called()
            self.store.delete(player['id'])
            self.assertEqual(self.request('GET','/api/servers/first/gateway')[0],401)
            self.assertEqual(self.request('POST',path,{})[0],401)

    def test_gateway_action_errors_are_returned_without_unexpected_paths(self):
        self.login_user();path='/api/servers/first/gateway/enable'
        with mock.patch.object(self.app.gateways,'action',side_effect=GatewayError('source still running')):
            self.assertEqual(self.request('POST',path,{})[:2],(409,{'error':'source still running'}))
        with mock.patch.object(self.app.gateways,'action',side_effect=OSError('private disk path')),mock.patch.object(panel,'LOG'):
            code,data,_=self.request('POST',path,{})
        self.assertEqual(code,503);self.assertNotIn('private disk path',json.dumps(data))

    def test_signed_control_works_without_browser_login_and_rejects_replay(self):
        self.control_setup();nonce=secrets.token_hex(16)
        self.assertEqual(self.control_request(nonce=nonce)[0],200)
        self.assertEqual(self.control_request(nonce=nonce)[0],403)
        self.assertEqual(self.app.gateways.hearts['first']['players'],[])

    def test_control_verifies_actual_raw_body_without_reserializing(self):
        self.control_setup();raw=b'{ "players" : [ ] }\n'
        with mock.patch.object(self.app.gateways,'control',wraps=self.app.gateways.control) as control:
            self.assertEqual(self.control_request(raw)[0],200)
            self.assertEqual(control.call_args.args[4],raw)
            self.assertEqual(control.call_args.args[5],'127.0.0.1')
        self.assertEqual(self.control_request(raw,signed_raw=b'{"players":[]}')[0],403)

    def test_control_rejects_network_clients_even_on_allowed_lan(self):
        self.control_setup();original=self.httpd.finish_request
        def as_lan(request,address):return original(request,('192.168.50.2',address[1]))
        with mock.patch.object(self.httpd,'finish_request',side_effect=as_lan),mock.patch.object(self.app.gateways,'control') as control:
            self.assertEqual(self.control_request()[0],403);control.assert_not_called()

    def test_control_rejects_duplicate_signature_bad_framing_and_origin(self):
        self.control_setup()
        self.assertEqual(self.control_request(extra_headers=[('X-MC-Gateway-Signature','0'*64)])[0],403)
        for headers,expected in [({'Content-Length':'0'},413),({'Content-Length':'65537'},413),
                ({'Transfer-Encoding':'chunked'},400),({'Content-Length':'abc'},400),({'Origin':'https://attacker.invalid'},403)]:
            self.assertEqual(self.control_request(headers=headers)[0],expected)
        self.assertEqual(self.control_request(extra_headers=[('Content-Length','13')])[0],400)

    def test_invalid_control_json_does_not_reach_manager_or_expose_errors(self):
        self.control_setup()
        with mock.patch.object(self.app.gateways,'control') as control:
            self.assertEqual(self.control_request(b'not json')[0],400);control.assert_not_called()
        with mock.patch.object(self.app.gateways,'control',side_effect=OSError('private state path')),mock.patch.object(panel,'LOG'):
            code,data=self.control_request()
        self.assertEqual(code,503);self.assertNotIn('private state path',json.dumps(data))

    def test_start_uses_gateway_when_enabled_and_original_launcher_when_disabled(self):
        self.login_user('PlayerOne')
        with mock.patch.object(self.app.gateways,'enabled',return_value=True),mock.patch.object(self.app.gateways,'shutdown_snapshot',return_value=None),mock.patch.object(self.app.gateways,'launch',return_value=(202,{'message':'gateway start'})) as launch:
            self.assertEqual(self.request('POST','/api/start',{'id':'first'})[0],202)
            launch.assert_called_once_with('first');self.popen.assert_not_called()
        with mock.patch.object(self.app.gateways,'enabled',return_value=False),mock.patch.object(self.app.gateways,'busy',return_value=False),mock.patch.object(self.app.gateways,'launch') as launch,mock.patch.object(self.app.shutdowns,'snapshot',return_value=None):
            self.assertEqual(self.request('POST','/api/start',{'id':'first'})[0],202)
            launch.assert_not_called();self.popen.assert_called_once()

    def test_gateway_start_respects_its_own_shutdown_plan(self):
        self.login_user('PlayerOne')
        with mock.patch.object(self.app.gateways,'enabled',return_value=True),mock.patch.object(self.app.gateways,'shutdown_snapshot',return_value={'status':'scheduled'}),mock.patch.object(self.manager,'launch') as launch,mock.patch.object(self.app.shutdowns,'snapshot') as original:
            self.assertEqual(self.request('POST','/api/start',{'id':'first'})[0],409)
            launch.assert_not_called();original.assert_not_called()

    def test_shutdown_and_cancel_route_to_enabled_gateway_or_original_scheduler(self):
        self.login_user('PlayerOne')
        for enabled in (True,False):
            with mock.patch.object(self.app.gateways,'enabled',return_value=enabled),mock.patch.object(self.app.gateways,'request_shutdown',return_value=(202,{'status':'scheduled'})) as gateway_stop,mock.patch.object(self.app.gateways,'cancel_shutdown',return_value=(200,{'status':'cancelled'})) as gateway_cancel,mock.patch.object(self.app.shutdowns,'request',return_value=(202,{'status':'scheduled'})) as original_stop,mock.patch.object(self.app.shutdowns,'cancel',return_value=(200,{'status':'cancelled'})) as original_cancel:
                self.assertEqual(self.request('POST','/api/shutdown',{'id':'first'})[0],202)
                self.assertEqual(self.request('POST','/api/cancel-shutdown',{'id':'first'})[0],200)
                for selected in ((gateway_stop,gateway_cancel) if enabled else (original_stop,original_cancel)):
                    selected.assert_called_once_with('first')
                for unused in ((original_stop,original_cancel) if enabled else (gateway_stop,gateway_cancel)):
                    unused.assert_not_called()


if __name__=='__main__':
    import unittest
    unittest.main()
