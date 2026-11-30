"""Exercise self-service password change and token revocation over real HTTP."""
import json,secrets
from unittest.mock import patch
import panel
import test_device_routes


class PasswordHTTPTests(test_device_routes.DeviceHTTPTests):
    def setUp(self):
        super().setUp();self.new_password=secrets.token_urlsafe(24)

    def login_remembered(self,name='PlayerOne',remember=True,password=None):
        self.cookie=self.csrf=None
        code,data,headers=self.request('POST','/api/login',{'username':name,'password':password or self.password,'remember':remember})
        self.assertEqual(code,200)
        self.cookie=headers['Set-Cookie'].split(';')[0];self.csrf=data['csrf']
        return data

    def change(self,**updates):
        body={'current_password':self.password,'new_password':self.new_password,'confirm_password':self.new_password}
        body.update(updates);return self.request('POST','/api/account/password',body)

    def restart_app(self):
        resolver=self.app.device_resolver;self.app=panel.Application(self.config,self.manager)
        self.app.device_resolver=resolver;self.app.hosts={self.host};self.httpd.app=self.app

    def test_login_csrf_schema_current_password_and_confirmation_are_required(self):
        self.assertEqual(self.change()[0],401)
        self.login_remembered()
        self.assertEqual(self.request('POST','/api/account/password',{'current_password':self.password,'new_password':self.new_password,'confirm_password':self.new_password},{'X-CSRF-Token':'wrong'})[0],403)
        for changes in ({'id':'b'*32},{'current_password':'not-the-password'},{'confirm_password':'mismatch'},{'new_password':'short','confirm_password':'short'},{'new_password':[],'confirm_password':[]}):
            with self.subTest(changes=changes):self.assertEqual(self.change(**changes)[0],400)
        self.assertEqual(self.request('GET','/api/session')[0],200)
        self.assertIsNotNone(self.app.users.authenticate('PlayerOne',self.password))

    def test_own_password_changes_without_changing_role_identity_or_device_bindings(self):
        login=self.login_remembered();user=login['user']
        original=(self.root/'device-bindings.json').read_bytes()
        code,data,headers=self.change();self.assertEqual(code,200)
        self.assertIn('Max-Age=0',headers['Set-Cookie'])
        self.assertEqual(data,{'message':'密码已修改，请重新登录'})
        self.assertNotIn(self.new_password,json.dumps(data))
        self.assertEqual(self.app.users.get(user['id']),user)
        self.assertEqual((self.root/'device-bindings.json').read_bytes(),original)
        self.assertEqual(self.request('GET','/api/session')[0],401)
        self.assertEqual(self.request('POST','/api/login',{'username':'PlayerOne','password':self.password})[0],401)
        self.assertEqual(self.login_remembered(password=self.new_password)['user'],user)

    def test_all_other_live_and_remembered_sessions_are_revoked_across_restart(self):
        self.login_remembered();first_cookie,first_csrf=self.cookie,self.csrf
        self.login_remembered(remember=False);second_cookie=self.cookie
        self.cookie,self.csrf=first_cookie,first_csrf
        self.assertEqual(self.change()[0],200)
        for cookie in (first_cookie,second_cookie):
            self.cookie=cookie;self.assertEqual(self.request('GET','/api/session')[0],401)
        self.restart_app();self.cookie=first_cookie
        self.assertEqual(self.request('GET','/api/session')[0],401)
        self.assertEqual(json.loads((self.root/'remembered-sessions.json').read_text('utf-8'))['sessions'],{})

    def test_credential_version_rejects_old_token_even_if_token_cleanup_fails(self):
        self.login_remembered();old=self.cookie
        with patch.object(self.app.remembered,'delete_user',side_effect=ValueError('simulated unavailable storage')):
            self.assertEqual(self.change()[0],200)
        self.assertTrue(json.loads((self.root/'remembered-sessions.json').read_text('utf-8'))['sessions'])
        self.restart_app();self.cookie=old
        self.assertEqual(self.request('GET','/api/session')[0],401)
        self.login_remembered(password=self.new_password)

    def test_changing_one_account_does_not_revoke_another_accounts_session(self):
        self.login_remembered('Admin');admin_cookie=self.cookie
        self.login_remembered();self.assertEqual(self.change()[0],200)
        self.cookie=admin_cookie
        self.assertEqual(self.request('GET','/api/session')[1]['user']['username'],'Admin')
        self.assertIsNotNone(self.app.users.authenticate('Admin',self.password))

    def test_pre_version_remembered_tokens_cannot_be_used_after_upgrade(self):
        self.login_remembered();token=self.cookie.split('=',1)[1]
        record=self.app.remembered.get(token);record.pop('auth_version')
        self.app.remembered.save(token,record);self.restart_app()
        self.assertEqual(self.request('GET','/api/session')[0],401)

    def test_non_ascii_and_whitespace_new_passwords_are_rejected_without_changing_old(self):
        self.login_remembered()
        for password in ('密'*128,'Password 123','Password\t123','Pässword123','Password😀123'):
            with self.subTest(password_kind=type(password).__name__):
                self.assertEqual(self.change(new_password=password,confirm_password=password)[0],400)
        self.assertIsNotNone(self.app.users.authenticate('PlayerOne',self.password))
        password='New_Password@123!'
        self.assertEqual(self.change(new_password=password,confirm_password=password)[0],200)
        self.login_remembered(password=password)


for name in vars(test_device_routes.DeviceHTTPTests):
    if name.startswith('test_'):setattr(PasswordHTTPTests,name,None)
