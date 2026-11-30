"""Maintenance HTTP policy, using temporary real accounts and loopback HTTP."""
import copy
import json
import secrets
import unittest
from unittest import mock

import panel
import test_panel
import test_user_routes
import test_gateway_routes


class MaintenanceHTTPTests(unittest.TestCase):
    request=test_panel.HTTPTests.request
    login_user=test_user_routes.UserHTTPTests.login_user
    control_request=test_gateway_routes.GatewayHTTPTests.control_request
    control_setup=test_gateway_routes.GatewayHTTPTests.control_setup

    def setUp(self):
        # Compose the existing HTTP fixture without collecting its unrelated
        # inherited tests a second time.
        fixture=test_user_routes.UserHTTPTests()
        self.addCleanup(fixture.doCleanups);fixture.setUp()
        for name in ('root','config','manager','store','app','httpd','port','host',
                     'admin_password','player_password','popen'):
            setattr(self,name,getattr(fixture,name))
        self.cookie=self.csrf=None

    def switch(self,enabled):
        previous=self.cookie,self.csrf
        try:
            self.login_user()
            code,data,_=self.request('POST','/api/admin/maintenance',{'enabled':enabled})
            self.assertEqual(code,200)
            self.assertIs(data['enabled'],enabled)
            return data
        finally:self.cookie,self.csrf=previous

    def assert_maintenance(self,result,*,head=False,html=False):
        code,data,headers=result
        self.assertEqual(code,503);self.assertEqual(headers.get('Retry-After'),'300')
        if head:
            self.assertEqual(data,b'')
        elif html:
            self.assertTrue(headers['Content-Type'].startswith('text/html'))
            self.assertIsInstance(data,bytes)
            self.assertTrue(data.strip())
            self.assertIn('维护',data.decode('utf-8'))
        else:
            self.assertEqual(data['code'],'maintenance')
            self.assertTrue(data.get('error') or data.get('message'))

    def test_default_is_off_and_public_status_contains_no_private_state(self):
        code,data,headers=self.request('GET','/api/maintenance')
        self.assertEqual(code,200);self.assertIs(data['enabled'],False)
        self.assertIn('message',data)
        self.assertNotIn(str(self.root),json.dumps(data))
        self.assertNotIn('Retry-After',headers)
        self.assertEqual(self.request('GET','/')[0],200)

    def test_admin_login_rechecks_role_if_changed_during_password_authentication(self):
        player=self.login_user('PlayerOne');self.store.set_role(player['id'],'admin')
        self.cookie=self.csrf=None
        original=self.app.users.authenticate
        def downgraded(username,password):
            self.store.set_role(player['id'],'user')
            return original(username,password)
        with mock.patch.object(self.app.users,'authenticate',side_effect=downgraded):
            code,_,headers=self.request('POST','/api/admin/login',{'username':'PlayerOne','password':self.player_password})
        self.assertEqual(code,403);self.assertNotIn('Set-Cookie',headers)

    def test_private_maintenance_api_requires_admin_login_csrf_and_exact_boolean(self):
        path='/api/admin/maintenance'
        self.assertEqual(self.request('GET',path)[0],401)
        self.assertEqual(self.request('POST',path,{'enabled':True})[0],401)
        self.login_user('PlayerOne')
        self.assertEqual(self.request('GET',path)[0],403)
        self.assertEqual(self.request('POST',path,{'enabled':True})[0],403)
        self.login_user()
        self.assertEqual(self.request('GET',path)[0],200)
        self.assertEqual(self.request('POST',path,{'enabled':True},{'X-CSRF-Token':'bad'})[0],403)
        self.assertEqual(self.request('POST',path,{'enabled':True},{'Origin':'https://other.invalid'})[0],403)
        for payload in ({},{'enabled':1},{'enabled':'true'},{'enabled':None},
                        {'enabled':True,'message':'untrusted'},{'enabled':True,'path':'elsewhere'}):
            self.assertEqual(self.request('POST',path,payload)[0],400)
        self.assertIs(self.request('GET','/api/maintenance')[1]['enabled'],False)

    def test_maintenance_blocks_anonymous_business_get_post_head_and_html(self):
        self.switch(True)
        paths=('/api/status','/api/session','/api/users','/api/imports',
               '/api/servers/first/worlds','/api/servers/first/gateway',
               '/api/logs/first','/api/downloads/first','/api/not-a-route')
        for path in paths:
            self.assert_maintenance(self.request('GET',path))
            self.assert_maintenance(self.request('HEAD',path),head=True)
        for path,payload in (('/api/start',{'id':'first'}),('/api/shutdown',{'id':'first'}),
                             ('/api/imports',{}),('/api/not-a-route',{})):
            self.assert_maintenance(self.request('POST',path,payload))
        for path in ('/','/unknown-page'):
            self.assert_maintenance(self.request('GET',path),html=True)
            self.assert_maintenance(self.request('HEAD',path),head=True)
        self.popen.assert_not_called()

    def test_existing_standard_session_is_blocked_before_business_handlers(self):
        self.login_user('PlayerOne');self.switch(True)
        with mock.patch.object(self.manager,'launch') as launch,mock.patch.object(self.app.downloads,'serve') as download,mock.patch.object(self.app.worlds,'list') as worlds:
            self.assert_maintenance(self.request('GET','/api/status'))
            self.assert_maintenance(self.request('GET','/api/downloads/first'))
            self.assert_maintenance(self.request('GET','/api/servers/first/worlds'))
            self.assert_maintenance(self.request('POST','/api/start',{'id':'first'}))
            launch.assert_not_called();download.assert_not_called();worlds.assert_not_called()

    def test_upload_is_rejected_before_archive_body_or_import_service(self):
        self.login_user('PlayerOne');self.switch(True)
        service=mock.Mock();self.app._imports=service
        path='/api/imports/'+'a'*32+'/upload'
        # This body is deliberately not an archive: the maintenance gate must
        # decide before entering the upload parser or invoking the service.
        self.assert_maintenance(self.request('POST',path,{'not':'archive'},
            {'Content-Type':'application/octet-stream','X-Upload-Offset':'0'}))
        service.upload.assert_not_called()

    def test_admin_shell_and_static_assets_remain_available_without_authority(self):
        self.switch(True)
        code,html,headers=self.request('GET','/admin')
        self.assertEqual(code,200);self.assertTrue(headers['Content-Type'].startswith('text/html'))
        self.assertIsInstance(html,bytes)
        for path in ('/app.js','/style.css','/loading.js','/notifications.js'):
            self.assertEqual(self.request('GET',path)[0],200)
        self.assert_maintenance(self.request('GET','/api/admin/maintenance'))
        self.assert_maintenance(self.request('GET','/api/users/devices'))
        self.assert_maintenance(self.request('POST','/api/admin/maintenance',{'enabled':False}))
        self.assertIs(self.request('GET','/api/maintenance')[1]['enabled'],True)

    def test_standard_login_valid_invalid_and_unknown_cannot_create_side_effects(self):
        self.switch(True);before=copy.deepcopy(self.app.sessions)
        devices=mock.Mock();resolver=mock.Mock()
        with mock.patch.object(self.app,'devices',devices),mock.patch.object(self.app,'device_resolver',resolver),mock.patch.object(self.app.remembered,'save') as remember:
            for username,password in (('PlayerOne',self.player_password),('PlayerOne','invalid-password'),
                                      ('MissingUser','invalid-password')):
                result=self.request('POST','/api/login',{'username':username,'password':password,'remember':True})
                self.assert_maintenance(result)
                self.assertNotIn('Set-Cookie',result[2])
            resolver.resolve.assert_not_called();devices.bind.assert_not_called();remember.assert_not_called()
        self.assertEqual(self.app.sessions,before)
        self.assertIsNone(self.cookie)

    def test_admin_existing_session_can_use_business_routes_and_disable(self):
        self.login_user();self.assertEqual(self.request('POST','/api/admin/maintenance',{'enabled':True})[0],200)
        self.assertEqual(self.request('GET','/api/status')[0],200)
        with mock.patch.object(self.manager,'launch',return_value=(202,{'message':'fixture start'})) as launch:
            self.assertEqual(self.request('POST','/api/start',{'id':'first'})[0],202)
            launch.assert_called_once_with('first')
        self.assertEqual(self.request('POST','/api/admin/maintenance',{'enabled':False})[0],200)
        self.cookie=self.csrf=None
        self.assertEqual(self.request('GET','/')[0],200)
        self.assertEqual(self.request('GET','/api/status')[0],401)

    def test_admin_can_login_during_maintenance_and_demoted_session_is_blocked(self):
        player=self.login_user('PlayerOne');self.store.set_role(player['id'],'admin')
        self.assertEqual(self.request('POST','/api/admin/maintenance',{'enabled':True})[0],200)
        self.assertEqual(self.request('GET','/api/status')[0],200)
        self.store.set_role(player['id'],'user')
        self.assert_maintenance(self.request('GET','/api/status'))
        self.assert_maintenance(self.request('POST','/api/admin/maintenance',{'enabled':False}))
        self.login_user()
        self.assertEqual(self.request('GET','/api/admin/maintenance')[0],200)
        self.assertEqual(self.request('POST','/api/admin/maintenance',{'enabled':False})[0],200)

    def test_recovery_account_chooser_only_lists_current_admins_and_public_fields(self):
        for enabled in (False,True):
            self.switch(enabled)
            code,data,_=self.request('GET','/api/admin/accounts')
            self.assertEqual(code,200)
            self.assertEqual([value['username'] for value in data['users']],['Admin'])
            self.assertTrue(all(set(value)=={'id','username'} for value in data['users']))
        player=next(value for value in self.store.public_list(admin=True) if value['username']=='PlayerOne')
        self.store.set_role(player['id'],'admin')
        names={value['username'] for value in self.request('GET','/api/admin/accounts')[1]['users']}
        self.assertEqual(names,{'Admin','PlayerOne'})
        self.store.set_role(player['id'],'user')
        self.assertEqual([value['username'] for value in self.request('GET','/api/admin/accounts')[1]['users']],['Admin'])

    def test_recovery_session_rejects_standard_users_and_rechecks_role(self):
        self.assertEqual(self.request('GET','/api/admin/session')[0],401)
        player=self.login_user('PlayerOne')
        self.assertEqual(self.request('GET','/api/admin/session')[0],401)
        self.switch(True)
        self.assertEqual(self.request('GET','/api/admin/session')[0],401)
        self.store.set_role(player['id'],'admin')
        code,data,_=self.request('GET','/api/admin/session')
        self.assertEqual(code,200);self.assertEqual(data['user']['role'],'admin')
        self.assertEqual(data['csrf'],self.csrf)
        self.store.set_role(player['id'],'user')
        self.assertEqual(self.request('GET','/api/admin/session')[0],401)

    def test_recovery_login_is_admin_only_and_standard_cookie_can_logout(self):
        path='/api/admin/login'
        payload={'username':'PlayerOne','password':self.player_password}
        before=copy.deepcopy(self.app.sessions)
        self.assertEqual(self.request('POST',path,payload)[0],403)
        self.assertEqual(self.app.sessions,before)
        self.login_user('PlayerOne');self.switch(True)
        self.assert_maintenance(self.request('POST',path,payload))
        self.assertEqual(self.request('POST','/api/logout',{})[0],200)
        self.cookie=self.csrf=None
        code,data,headers=self.request('POST',path,{'username':'Admin','password':self.admin_password})
        self.assertEqual(code,200);self.assertEqual(data['user']['role'],'admin')
        self.cookie=headers['Set-Cookie'].split(';')[0];self.csrf=data['csrf']
        self.assertEqual(self.request('GET','/api/admin/session')[0],200)
        self.assertEqual(self.request('POST','/api/admin/maintenance',{'enabled':False})[0],200)

    def test_maintenance_choice_survives_application_restart(self):
        self.switch(True)
        restored=panel.Application(self.config,self.manager)
        restored.hosts={self.host}
        self.httpd.app=restored
        self.assertIs(self.request('GET','/api/maintenance')[1]['enabled'],True)
        self.assert_maintenance(self.request('GET','/api/status'))
        self.app=restored;self.switch(False)
        restored_again=panel.Application(self.config,self.manager);restored_again.hosts={self.host}
        self.httpd.app=restored_again
        self.assertIs(self.request('GET','/api/maintenance')[1]['enabled'],False)

    def test_game_control_remains_signed_loopback_and_replay_protected(self):
        self.switch(True);self.control_setup();nonce=secrets.token_hex(16)
        self.assertEqual(self.control_request(nonce=nonce)[0],200)
        self.assertEqual(self.control_request(nonce=nonce)[0],403)
        self.assertEqual(self.control_request(headers={'X-MC-Gateway-Signature':'0'*64})[0],403)
        original=self.httpd.finish_request
        def as_lan(request,address):return original(request,('192.168.50.2',address[1]))
        with mock.patch.object(self.httpd,'finish_request',side_effect=as_lan):
            self.assertEqual(self.control_request()[0],403)

    def test_maintenance_does_not_bypass_origin_host_or_subnet_guards(self):
        self.switch(True)
        self.assertEqual(self.request('POST','/api/start',{'id':'first'},{'Origin':'https://attacker.invalid'})[0],403)
        self.assertEqual(self.request('GET','/api/maintenance',headers={'Host':'attacker.invalid'})[0],403)
        original=self.httpd.finish_request
        def remote(request,address):return original(request,('203.0.113.9',address[1]))
        with mock.patch.object(self.httpd,'finish_request',side_effect=remote):
            self.assertEqual(self.request('GET','/api/maintenance')[0],403)
            self.assertEqual(self.request('GET','/admin')[0],403)


if __name__=='__main__':unittest.main()
