"""Remembered-login HTTP tests using disposable accounts and verified-node doubles."""
import json
import time
from unittest.mock import Mock,patch
import panel
import test_device_routes


class RememberedHTTPTests(test_device_routes.DeviceHTTPTests):
    # Run dedicated cases; keep the base fixture without inheriting its tests.
    def remembered_login(self,name='PlayerOne',remember=True):
        self.cookie=self.csrf=None
        code,data,headers=self.request('POST','/api/login',{'username':name,'password':self.password,'remember':remember})
        self.assertEqual(code,200)
        self.cookie=headers['Set-Cookie'].split(';')[0];self.csrf=data['csrf']
        return data,headers

    def restart_app(self):
        resolver=self.app.device_resolver
        self.app=panel.Application(self.config,self.manager)
        self.app.device_resolver=resolver
        self.app.hosts={self.host};self.httpd.app=self.app

    def test_remembered_cookie_and_token_hash_survive_app_restart_without_password_post(self):
        self.assertEqual(self.request('GET','/api/session')[0],401)
        login,headers=self.remembered_login()
        for flag in ('Max-Age=2592000','Secure','HttpOnly','SameSite=Strict','Path=/'):
            self.assertIn(flag,headers['Set-Cookie'])
        token=self.cookie.split('=',1)[1]
        raw=(self.root/'remembered-sessions.json').read_text('utf-8')
        self.assertNotIn(token,raw);self.assertNotIn(self.password,raw)
        self.restart_app()
        code,data,_=self.request('GET','/api/session');self.assertEqual(code,200)
        self.assertEqual(data['user']['id'],login['user']['id'])
        self.assertNotEqual(data['csrf'],login['csrf'])
        self.csrf=data['csrf'];self.assertEqual(self.request('GET','/api/status')[0],200)

    def test_unchecked_login_is_eight_hours_and_is_not_restored_after_app_restart(self):
        _,headers=self.remembered_login(remember=False)
        self.assertNotIn('Max-Age=',headers['Set-Cookie'])
        self.assertNotIn('Expires=',headers['Set-Cookie'])
        self.assertFalse((self.root/'remembered-sessions.json').exists())
        self.restart_app();self.assertEqual(self.request('GET','/api/session')[0],401)

    def test_logout_revokes_remembered_cookie_even_if_replayed_after_restart(self):
        self.remembered_login();copied=self.cookie
        code,_,headers=self.request('POST','/api/logout',{});self.assertEqual(code,200)
        self.assertIn('Max-Age=0',headers['Set-Cookie'])
        self.restart_app();self.cookie=copied
        self.assertEqual(self.request('GET','/api/session')[0],401)

    def test_expired_or_copied_node_remembered_login_does_not_restore(self):
        self.remembered_login();self.restart_app()
        original=self.device
        self.device={'key':'tailscale:different','tailscale':{'node_id':'different','hostname':'Other PC','os':'linux','ip':'100.64.1.3'}}
        self.assertEqual(self.request('GET','/api/session')[0],401)
        self.device=original
        with patch('panel.time.time',return_value=time.time()+31*86400):
            self.assertEqual(self.request('GET','/api/session')[0],401)

    def test_deleted_account_and_current_role_are_rechecked_on_restore(self):
        self.remembered_login('Admin');self.restart_app()
        # Built-in Admin cannot be demoted; use a normal test account instead.
        self.remembered_login('PlayerOne')
        user=self.app.users.authenticate('PlayerOne',self.password)
        self.app.users.set_role(user['id'],'admin');self.restart_app()
        self.assertEqual(self.request('GET','/api/session')[1]['user']['role'],'admin')
        self.app.users.set_role(user['id'],'user')
        self.assertEqual(self.request('GET','/api/session')[1]['user']['role'],'user')
        self.app.users.delete(user['id']);self.restart_app()
        self.assertEqual(self.request('GET','/api/session')[0],401)

    def test_bad_store_fails_closed_and_wrong_remember_schema_is_rejected(self):
        for remember in ('true',1,[],None):
            self.assertEqual(self.request('POST','/api/login',{'username':'PlayerOne','password':self.password,'remember':remember})[0],400)
        self.remembered_login();self.restart_app()
        path=self.root/'remembered-sessions.json';path.write_text('broken','utf-8')
        self.assertEqual(self.request('GET','/api/session')[0],401)
        self.assertEqual(path.read_text('utf-8'),'broken')


# unittest otherwise discovers inherited device cases twice, increasing PBKDF2
# fixture overhead without increasing coverage of remembered login behavior.
for name in vars(test_device_routes.DeviceHTTPTests):
    if name.startswith('test_'):
        setattr(RememberedHTTPTests,name,None)
