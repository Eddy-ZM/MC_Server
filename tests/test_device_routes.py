"""Real HTTP tests: verified node identity, account lock, and exempt accounts."""
import json
import secrets
import threading
from unittest.mock import Mock,patch
import panel
import test_panel
from users import UserStore
from tailscale_devices import DeviceIdentityUnavailable


class DeviceHTTPTests(test_panel.Fixture):
    request=test_panel.HTTPTests.request
    close_server=test_panel.HTTPTests.close_server

    def setUp(self):
        super().setUp()
        self.password=secrets.token_urlsafe(16)
        self.config.update(users_required=True,users_path=str(self.root/'users.json'),
            device_binding_required=True,device_bindings_path=str(self.root/'device-bindings.json'))
        store=UserStore(self.config['users_path'])
        store.bootstrap([{'username':name,'password':self.password,'minecraft_name':name,'role':'admin' if name=='Admin' else 'user'}
            for name in ('Admin','EdwardMu','PlayerOne','PlayerTwo')])
        self.app=panel.Application(self.config,self.manager)
        self.device={'key':'tailscale:node-one','tailscale':{'node_id':'node-one','hostname':'Test PC','os':'windows','ip':'100.64.1.2'}}
        self.app.device_resolver=Mock();self.app.device_resolver.resolve.side_effect=lambda address:dict(self.device,tailscale=dict(self.device['tailscale']))
        self.httpd=panel.Server(('127.0.0.1',0),self.app,context=None)
        self.port=self.httpd.server_address[1];self.host=f'127.0.0.1:{self.port}';self.app.hosts={self.host}
        self.thread=threading.Thread(target=self.httpd.serve_forever,kwargs={'poll_interval':.01},daemon=True)
        self.thread.start();self.addCleanup(self.close_server)
        self.cookie=self.csrf=None

    def login_as(self,name,expected=200,device=None):
        self.cookie=self.csrf=None
        code,data,headers=self.request('POST','/api/login',{'username':name,'password':self.password,'device':device or {}})
        self.assertEqual(code,expected)
        if code==200:self.cookie=headers['Set-Cookie'].split(';')[0];self.csrf=data['csrf']
        return data

    def test_first_success_binds_same_node_across_browser_changes_and_exempt_login_preserves_binding(self):
        self.login_as('Admin')
        self.assertTrue((self.root/'device-bindings.json').exists())
        self.login_as('PlayerOne',device={'platform':'Win32','screen_width':1920})
        self.assertEqual(self.request('GET','/api/status')[0],200)
        self.login_as('PlayerTwo',403,{'platform':'MacIntel','screen_width':1440})
        for name in ('Admin','EdwardMu'):self.login_as(name)
        self.login_as('PlayerTwo',403)
        self.login_as('PlayerOne')
        records=json.loads((self.root/'device-bindings.json').read_text('utf-8'))['bindings']
        self.assertEqual(len(records),3)

    def test_invalid_password_never_claims_device_and_body_cannot_override_verified_node(self):
        self.assertEqual(self.request('POST','/api/login',{'username':'PlayerOne','password':'wrong-value'})[0],401)
        self.assertFalse((self.root/'device-bindings.json').exists())
        self.assertEqual(self.request('POST','/api/login',{'username':'PlayerOne','password':self.password,'device':{'key':'tailscale:forged'}})[0],400)
        self.login_as('PlayerOne')
        self.login_as('PlayerTwo',403,{'platform':'different-browser'})

    def test_different_device_can_use_different_account_but_copied_session_is_rejected(self):
        self.login_as('PlayerOne');copied=self.cookie
        self.device.update(key='tailscale:node-two',tailscale={'node_id':'node-two','hostname':'Second PC','os':'linux','ip':'100.64.1.3'})
        self.cookie=copied
        self.assertEqual(self.request('GET','/api/status')[0],401)
        self.login_as('PlayerTwo')
        self.assertEqual(self.request('GET','/api/status')[0],200)

    def test_resolution_failure_blocks_all_accounts_until_device_can_be_verified(self):
        self.app.device_resolver.resolve.side_effect=DeviceIdentityUnavailable('设备身份不可核实')
        self.login_as('PlayerOne',403)
        for name in ('Admin','EdwardMu'):
            self.login_as(name,403)

    def test_bad_binding_store_is_not_reset_and_never_bypassed_by_ordinary_login(self):
        path=self.root/'device-bindings.json';path.write_text('broken','utf-8')
        self.login_as('PlayerOne',503)
        self.assertEqual(path.read_text('utf-8'),'broken')
        self.login_as('Admin',503);self.login_as('EdwardMu',503)
        self.assertEqual(path.read_text('utf-8'),'broken')

    def test_all_accounts_are_limited_to_two_nodes_but_existing_nodes_keep_working(self):
        for username in ('Admin','EdwardMu','PlayerOne'):
            for index in (1,2):
                self.device={'key':f'tailscale:{username}-node-{index}','tailscale':{'node_id':f'{username}-node-{index}','hostname':f'PC{index}','os':'windows','ip':f'100.64.1.{index}'}}
                self.login_as(username)
            self.device={'key':f'tailscale:{username}-node-3','tailscale':{'node_id':f'{username}-node-3','hostname':'PC3','os':'windows','ip':'100.64.1.3'}}
            data=self.login_as(username,403);self.assertEqual(data['code'],'device_limit')
            self.device={'key':f'tailscale:{username}-node-1','tailscale':{'node_id':f'{username}-node-1','hostname':'PC1','os':'windows','ip':'100.64.1.1'}}
            self.login_as(username)

    def test_device_details_are_admin_only_and_record_every_successful_account(self):
        self.assertEqual(self.request('GET','/api/users/devices')[0],401)
        self.login_as('PlayerOne',device={'platform':'Win32','screen_width':1920})
        self.assertEqual(self.request('GET','/api/users/devices')[0],403)
        self.login_as('EdwardMu')
        self.assertEqual(self.request('GET','/api/users/devices')[0],403)
        self.login_as('Admin')
        code,data,_=self.request('GET','/api/users/devices');self.assertEqual(code,200)
        self.assertEqual(data['max_devices'],2)
        self.assertEqual({d['username'] for d in data['devices']},{'Admin','EdwardMu','PlayerOne'})
        self.assertNotIn('password',json.dumps(data));self.assertNotIn(str(self.root),json.dumps(data))
        player=next(d for d in data['devices'] if d['username']=='PlayerOne')
        self.assertEqual(player['first_device']['browser']['screen_width'],1920)
        self.assertEqual(player['last_device']['tailscale']['hostname'],'Test PC')
