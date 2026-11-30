"""Exercise actual HTTP role enforcement with temporary accounts and processes."""
import json
import secrets
import threading
from unittest import mock
import panel
import test_panel
from users import UserStore


class UserHTTPTests(test_panel.Fixture):
    request = test_panel.HTTPTests.request
    close_server = test_panel.HTTPTests.close_server

    def setUp(self):
        super().setUp()
        self.admin_password = secrets.token_urlsafe(16)
        self.player_password = secrets.token_urlsafe(16)
        self.config.update(users_required=True, users_path=str(self.root/'users.json'))
        self.store = UserStore(self.config['users_path'])
        self.store.bootstrap([
            {'username':'Admin','password':self.admin_password,'minecraft_name':'ExampleAdmin','role':'admin'},
            {'username':'PlayerOne','password':self.player_password,'minecraft_name':'PlayerOne','role':'user'}])
        self.app = panel.Application(self.config,self.manager)
        self.httpd=panel.Server(('127.0.0.1',0),self.app,context=None)
        self.port=self.httpd.server_address[1]; self.host=f'127.0.0.1:{self.port}';self.app.hosts={self.host}
        self.thread=threading.Thread(target=self.httpd.serve_forever,kwargs={'poll_interval':.01},daemon=True)
        self.thread.start();self.addCleanup(self.close_server)
        self.cookie=self.csrf=None

    def login_user(self, username='Admin', password=None):
        self.cookie=self.csrf=None
        password=password or (self.admin_password if username=='Admin' else self.player_password)
        code,data,headers=self.request('POST','/api/login',{'username':username,'password':password})
        self.assertEqual(code,200)
        self.cookie=headers['Set-Cookie'].split(';')[0];self.csrf=data['csrf']
        return data['user']

    def test_chooser_is_minimal_and_login_requires_selected_account(self):
        code,data,_=self.request('GET','/api/users');self.assertEqual(code,200)
        self.assertEqual([u['username'] for u in data['users']],['Admin','PlayerOne'])
        self.assertTrue(all(set(user)=={'id','username'} for user in data['users']))
        self.assertEqual(self.request('POST','/api/login',{'password':self.player_password})[0],400)
        self.assertEqual(self.request('POST','/api/login',{'username':'Admin','password':self.player_password})[0],401)
        self.login_user('PlayerOne')
        code,data,_=self.request('GET','/api/status');self.assertEqual(code,200)
        self.assertEqual(data['user']['username'],'PlayerOne');self.assertEqual(data['user']['role'],'user')

    def test_world_routes_require_session_and_csrf_for_changes(self):
        self.assertEqual(self.request('GET','/api/servers/first/worlds')[0],401)
        self.assertEqual(self.request('POST','/api/servers/first/worlds/create',{'name':''})[0],401)
        self.login_user('PlayerOne')
        with (mock.patch.object(self.app.worlds,'list',return_value=(200,{'worlds':[],'can_manage':False})) as listing,
              mock.patch.object(self.app.worlds,'change',return_value=(201,{'message':'done'})) as change):
            self.assertEqual(self.request('GET','/api/servers/first/worlds')[0],200)
            listing.assert_called_once_with('first',is_admin=False)
            self.assertEqual(self.request('POST','/api/servers/first/worlds/create',{'name':''},{'X-CSRF-Token':'bad'})[0],403)
            self.assertEqual(self.request('POST','/api/servers/first/worlds/create',{'name':''},{'Origin':'https://other.invalid'})[0],403)
            change.assert_not_called()
            self.assertEqual(self.request('POST','/api/servers/first/worlds/create',{'name':'','template_id':None})[0],201)
            change.assert_called_once_with('first','create',{'name':'','template_id':None})

    def test_world_post_schemas_reject_paths_and_extra_fields(self):
        self.login_user()
        with mock.patch.object(self.app.worlds,'change',return_value=(200,{'message':'done'})) as change:
            for action,payload in [('create',{}),('create',{'name':[]}),('create',{'name':'a'*81}),
                    ('create',{'name':'ok','path':'../world'}),('create',{'name':'','template_id':'../world'}),
                    ('switch',{'world_id':1}),('switch',{'world_id':'../world'}),
                    ('switch',{'world_id':'0'}),('switch',{'world_id':'1','command':'stop'})]:
                self.assertEqual(self.request('POST','/api/servers/first/worlds/'+action,payload)[0],400)
            change.assert_not_called()
            self.assertEqual(self.request('POST','/api/servers/first/worlds/switch',{'world_id':'1'})[0],200)
            change.assert_called_once_with('first','switch',{'world_id':'1'})

    def test_world_endpoint_errors_never_expose_private_paths(self):
        self.login_user('PlayerOne')
        with mock.patch.object(panel,'LOG'),mock.patch.object(self.app.worlds,'list',side_effect=OSError('private-path-secret')):
            code,data,_=self.request('GET','/api/servers/first/worlds')
        self.assertEqual(code,503);self.assertNotIn('private-path-secret',json.dumps(data))

    def test_world_rename_available_to_standard_user_with_exact_body_and_csrf(self):
        self.login_user('PlayerOne')
        path='/api/servers/first/worlds/rename'
        valid={'world_id':'1','name':'New world name'}
        with mock.patch.object(self.app.worlds,'change',return_value=(200,{'message':'renamed'})) as change:
            self.assertEqual(self.request('POST',path,valid,{'X-CSRF-Token':'bad'})[0],403)
            for bad in ({'world_id':'1','name':''},{'world_id':'1','name':'  '},
                        {'world_id':'1','name':'x'*81},{'world_id':'1','name':'line\nbreak'},
                        {'world_id':'../world','name':'bad'},dict(valid,folder='other')):
                self.assertEqual(self.request('POST',path,bad)[0],400)
            change.assert_not_called()
            self.assertEqual(self.request('POST',path,valid)[0],200)
            change.assert_called_once_with('first','rename',valid)

    def test_world_delete_requires_current_admin_role_and_trusted_actor(self):
        path='/api/servers/first/worlds/delete';payload={'world_id':'2'}
        self.assertEqual(self.request('POST',path,payload)[0],401)
        player=self.login_user('PlayerOne')
        with mock.patch.object(self.app.worlds,'change',return_value=(200,{'message':'archived'})) as change:
            self.assertEqual(self.request('POST',path,payload)[0],403)
            change.assert_not_called()
            self.store.set_role(player['id'],'admin')
            self.assertEqual(self.request('POST',path,payload)[0],200)
            change.assert_called_once_with('first','delete',payload,actor_id=player['id'])
            self.store.set_role(player['id'],'user');change.reset_mock()
            self.assertEqual(self.request('POST',path,payload)[0],403)
            change.assert_not_called()

    def test_world_delete_csrf_and_payload_cannot_change_backup_location(self):
        self.login_user();path='/api/servers/first/worlds/delete'
        with mock.patch.object(self.app.worlds,'change') as change:
            self.assertEqual(self.request('POST',path,{'world_id':'2'},{'X-CSRF-Token':'bad'})[0],403)
            for bad in ({'world_id':2},{'world_id':'../world'},{'world_id':'2','backup_root':'elsewhere'},
                        {'world_id':'2','actor_id':'admin'}):
                self.assertEqual(self.request('POST',path,bad)[0],400)
            change.assert_not_called()

    def test_world_get_exposes_delete_capability_only_to_admin(self):
        self.login_user('PlayerOne')
        with mock.patch.object(self.app.worlds,'list',return_value=(200,{})) as listing:
            self.request('GET','/api/servers/first/worlds')
            listing.assert_called_once_with('first',is_admin=False)
        self.login_user()
        with mock.patch.object(self.app.worlds,'list',return_value=(200,{})) as listing:
            self.request('GET','/api/servers/first/worlds')
            listing.assert_called_once_with('first',is_admin=True)

    def test_server_deletion_requires_login_current_admin_and_csrf(self):
        with mock.patch.object(self.app,'delete_server') as delete:
            self.assertEqual(self.request('POST','/api/servers/delete',{'id':'first'})[0],401)
            self.login_user('PlayerOne')
            self.assertEqual(self.request('POST','/api/servers/delete',{'id':'first'})[0],403)
            self.login_user()
            self.assertEqual(self.request('POST','/api/servers/delete',{'id':'first'},{'X-CSRF-Token':'wrong'})[0],403)
            self.assertEqual(self.request('POST','/api/servers/delete',{'id':'first'},{'Origin':'https://attacker.invalid'})[0],403)
            delete.assert_not_called()

    def test_admin_server_deletion_exact_schema_and_trusted_actor(self):
        actor=self.login_user()
        with mock.patch.object(self.app,'delete_server',return_value=(200,{'message':'done','backup_name':'example'})) as delete:
            for payload in ({},{'id':['first']},{'id':'../first'},{'id':'first','role':'admin'},
                            {'id':'first','backup_root':'D:\\elsewhere'}):
                self.assertEqual(self.request('POST','/api/servers/delete',payload)[0],400)
            delete.assert_not_called()
            self.assertEqual(self.request('POST','/api/servers/delete',{'id':'first'})[0],200)
            delete.assert_called_once_with('first',actor['id'])

    def test_demoted_admin_cannot_use_existing_session_to_delete_server(self):
        player=self.login_user('PlayerOne')
        self.store.set_role(player['id'],'admin')
        with mock.patch.object(self.app,'delete_server',return_value=(409,{'error':'running'})) as delete:
            self.assertEqual(self.request('POST','/api/servers/delete',{'id':'first'})[0],409)
            self.store.set_role(player['id'],'user');delete.reset_mock()
            self.assertEqual(self.request('POST','/api/servers/delete',{'id':'first'})[0],403)
            delete.assert_not_called()

    def test_server_delete_unexpected_failure_does_not_expose_paths(self):
        self.login_user()
        with mock.patch.object(self.app,'delete_server',side_effect=OSError('private-path-secret')),mock.patch.object(panel,'LOG'):
            code,data,_=self.request('POST','/api/servers/delete',{'id':'first'})
        self.assertEqual(code,503);self.assertNotIn('private-path-secret',json.dumps(data))

    def test_only_admin_can_create_delete_or_see_private_profile_fields(self):
        player=self.login_user('PlayerOne')
        self.assertTrue(all(set(u)=={'id','username'} for u in self.request('GET','/api/users')[1]['users']))
        payload={'username':'NewPlayer','password':secrets.token_urlsafe(16),'minecraft_name':'NewPlayer'}
        self.assertEqual(self.request('POST','/api/users',payload)[0],403)
        self.assertEqual(self.request('POST','/api/users/delete',{'id':player['id']})[0],403)
        admin=self.login_user()
        self.assertTrue(all('minecraft_name' in u for u in self.request('GET','/api/users')[1]['users']))
        self.assertEqual(self.request('POST','/api/users',payload,{'X-CSRF-Token':'wrong'})[0],403)
        self.assertEqual(self.request('POST','/api/users',dict(payload,role='admin'))[0],400)
        code,data,_=self.request('POST','/api/users',payload);self.assertEqual(code,201)
        self.assertEqual(data['user']['role'],'user')
        self.assertEqual(self.request('POST','/api/users/delete',{'id':admin['id']})[0],400)
        self.assertEqual(self.request('POST','/api/users/delete',{'id':data['user']['id']})[0],200)
        self.assertIsNone(self.store.get(data['user']['id']))

    def test_deleted_user_session_is_immediately_revoked(self):
        player=self.login_user('PlayerOne');cookie=self.cookie
        self.store.delete(player['id'])
        self.assertEqual(self.request('GET','/api/status')[0],401)
        self.assertEqual(self.request('POST','/api/start',{'id':'first'})[0],401)

    def test_import_creator_is_trusted_session_profile_and_never_payload(self):
        player=self.login_user('PlayerOne');service=mock.Mock();service.create.return_value=(201,{'job':{}});self.app._imports=service
        payload={'filename':'pack.zip','size':10,'kind':'auto','name':'','accept_eula':True}
        creator=dict(player,minecraft_uuid='12345678-1234-4234-8234-123456789abc')
        with mock.patch.object(panel,'creator_from_logs',return_value=creator) as resolve:
            self.assertEqual(self.request('POST','/api/imports',dict(payload,creator=creator))[0],400)
            self.assertEqual(self.request('POST','/api/imports',payload)[0],201)
        resolve.assert_called_once();self.assertEqual(resolve.call_args.args[0]['id'],player['id'])
        service.create.assert_called_once_with(payload,creator=creator)
        with mock.patch.object(panel,'creator_from_logs',side_effect=ValueError('未找到 UUID')):
            self.assertEqual(self.request('POST','/api/imports',payload)[0],422)

    def test_production_accounts_never_fall_back_to_old_shared_password(self):
        self.assertEqual(self.request('POST','/api/login',{'username':'Admin','password':self.password})[0],401)
        self.assertEqual(self.request('GET','/users.json')[0],404)

    def test_role_changes_require_admin_csrf_and_exact_schema(self):
        player=self.login_user('PlayerOne')
        payload={'id':player['id'],'role':'admin'}
        self.assertEqual(self.request('POST','/api/users/role',payload)[0],403)
        admin=self.login_user()
        self.assertEqual(self.request('POST','/api/users/role',payload,{'X-CSRF-Token':'wrong'})[0],403)
        for bad in ({'id':player['id'],'role':'owner'},dict(payload,password='bad'),{'id':[],'role':'admin'}, {'id':player['id']}):
            self.assertEqual(self.request('POST','/api/users/role',bad)[0],400)
        self.assertEqual(self.request('POST','/api/users/role',{'id':admin['id'],'role':'user'})[0],400)
        code,data,_=self.request('POST','/api/users/role',payload)
        self.assertEqual(code,200);self.assertEqual(data['user']['role'],'admin')
        self.assertNotIn('password',json.dumps(data))

    def test_promote_and_demote_update_existing_session_authority_immediately(self):
        player=self.login_user('PlayerOne');player_cookie,player_csrf=self.cookie,self.csrf
        self.login_user();admin_cookie,admin_csrf=self.cookie,self.csrf
        self.assertEqual(self.request('POST','/api/users/role',{'id':player['id'],'role':'admin'})[0],200)
        self.cookie,self.csrf=player_cookie,player_csrf
        self.assertEqual(self.request('GET','/api/status')[1]['user']['role'],'admin')
        user=self.request('POST','/api/users',{'username':'RoleProbe','password':secrets.token_urlsafe(16)})[1]['user']
        self.assertEqual(self.request('POST','/api/users/role',{'id':player['id'],'role':'user'})[0],200)
        self.assertEqual(self.request('GET','/api/status')[1]['user']['role'],'user')
        self.assertEqual(self.request('POST','/api/users/role',{'id':player['id'],'role':'admin'})[0],403)
        self.assertEqual(self.request('POST','/api/users/delete',{'id':user['id']})[0],403)
        self.assertEqual(self.request('POST','/api/users',{'username':'Denied','password':secrets.token_urlsafe(16)})[0],403)
        self.assertTrue(all(set(u)=={'id','username'} for u in self.request('GET','/api/users')[1]['users']))
        self.cookie,self.csrf=admin_cookie,admin_csrf
        self.assertEqual(self.request('POST','/api/users/delete',{'id':user['id']})[0],200)
