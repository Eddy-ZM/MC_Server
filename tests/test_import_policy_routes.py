"""Player import policy HTTP boundaries on disposable users and packs."""
import http.client
import json
import unittest
from unittest import mock

import panel
import test_panel
import test_user_routes
import test_import_routes


class ImportPolicyHTTPTests(unittest.TestCase):
    request=test_panel.HTTPTests.request
    login_user=test_user_routes.UserHTTPTests.login_user
    binary=test_import_routes.ImportHTTPTests.binary

    def setUp(self):
        fixture=test_user_routes.UserHTTPTests()
        self.addCleanup(fixture.doCleanups);fixture.setUp()
        for name in ('root','config','manager','store','app','httpd','port','host',
                     'admin_password','player_password','popen'):
            setattr(self,name,getattr(fixture,name))
        self.cookie=self.csrf=None
        self.job_id='a'*32;self.job={'id':self.job_id,'status':'uploading'}
        self.service=mock.Mock();self.app._imports=self.service
        self.service.create.return_value=(201,{'job':self.job})
        self.service.list.return_value=[self.job]
        self.service.get.return_value=(200,{'job':self.job})
        self.service.start.return_value=(202,{'job':self.job})
        self.service.upload.side_effect=lambda key,offset,size,stream:(stream.read(size) and (200,{'job':self.job}))
        self.payload={'filename':'pack.zip','size':3,'kind':'auto','name':'','accept_eula':True}

    def switch(self,enabled):
        previous=self.cookie,self.csrf
        try:
            self.login_user()
            code,data,_=self.request('POST','/api/admin/import-policy',{'enabled':enabled})
            self.assertEqual(code,200);self.assertIs(data['enabled'],enabled)
            return data
        finally:self.cookie,self.csrf=previous

    def login_caps(self,username='PlayerOne',path='/api/login'):
        self.cookie=self.csrf=None
        password=self.admin_password if username=='Admin' else self.player_password
        code,data,headers=self.request('POST',path,{'username':username,'password':password})
        self.assertEqual(code,200)
        self.cookie=headers['Set-Cookie'].split(';')[0];self.csrf=data['csrf']
        return data

    def no_body(self,path,*,content_type='application/json',authenticated=True):
        # Advertising bytes without transmitting them proves the server rejects
        # before a JSON/archive read. The ordinary parser would await this body.
        connection=http.client.HTTPConnection('127.0.0.1',self.port,timeout=5)
        headers={'Host':self.host,'Origin':'https://'+self.host,'Content-Type':content_type,
                 'Content-Length':'512','X-Upload-Offset':'0'}
        if authenticated and self.cookie:
            headers.update(Cookie=self.cookie,**{'X-CSRF-Token':self.csrf})
        try:
            connection.putrequest('POST',path,skip_host=True)
            for key,value in headers.items():connection.putheader(key,value)
            connection.endheaders()
            response=connection.getresponse()
            return response.status,json.loads(response.read())
        finally:connection.close()

    def assert_disabled(self,result):
        code,data=result[:2]
        self.assertEqual(code,503)
        self.assertEqual(data['code'],'import_disabled')
        self.assertEqual(data['error'],'Service Unavailable')

    def test_default_enabled_and_admin_state_is_private(self):
        self.assertTrue(hasattr(self.app,'import_policy'))
        self.assertEqual(self.app.import_policy.path,self.root/'import-policy.json')
        self.assertEqual(self.request('GET','/api/admin/import-policy')[0],401)
        self.login_user()
        code,data,_=self.request('GET','/api/admin/import-policy')
        self.assertEqual(code,200);self.assertIs(data['enabled'],True);self.assertIs(data['is_admin'],True)
        self.assertNotIn(str(self.root),json.dumps(data))

    def test_policy_requires_login_admin_csrf_origin_and_exact_boolean(self):
        path='/api/admin/import-policy'
        self.assertEqual(self.request('POST',path,{'enabled':False})[0],401)
        self.login_user('PlayerOne')
        self.assertEqual(self.request('GET',path)[0],403)
        self.assertEqual(self.request('POST',path,{'enabled':False})[0],403)
        self.login_user()
        self.assertEqual(self.request('POST',path,{'enabled':False},{'X-CSRF-Token':'bad'})[0],403)
        self.assertEqual(self.request('POST',path,{'enabled':False},{'Origin':'https://attacker.invalid'})[0],403)
        for payload in ({},{'enabled':0},{'enabled':'false'},{'enabled':None},
                        {'enabled':False,'user_id':'other'},{'enabled':False,'path':'elsewhere'}):
            self.assertEqual(self.request('POST',path,payload)[0],400)
        self.assertIs(self.request('GET',path)[1]['enabled'],True)

    def test_policy_authority_tracks_role_changes_in_existing_session(self):
        player=self.login_user('PlayerOne');path='/api/admin/import-policy'
        self.store.set_role(player['id'],'admin')
        self.assertEqual(self.request('POST',path,{'enabled':False})[0],200)
        self.store.set_role(player['id'],'user')
        self.assertEqual(self.request('GET',path)[0],403)
        self.assertEqual(self.request('POST',path,{'enabled':True})[0],403)
        self.assertIs(self.request('GET','/api/session')[1]['can_import'],False)

    def test_standard_login_session_and_status_report_live_capability(self):
        self.assertIs(self.login_caps()['can_import'],True)
        for path in ('/api/session','/api/status'):
            self.assertIs(self.request('GET',path)[1]['can_import'],True)
        cookie=self.cookie;self.switch(False)
        self.assertEqual(self.cookie,cookie)
        for path in ('/api/session','/api/status'):
            self.assertIs(self.request('GET',path)[1]['can_import'],False)
        self.assertIs(self.login_caps()['can_import'],False)
        self.switch(True)
        self.assertIs(self.request('GET','/api/session')[1]['can_import'],True)

    def test_administrator_capability_stays_true_in_both_login_flows_and_sessions(self):
        self.switch(False)
        for endpoint in ('/api/login','/api/admin/login'):
            self.assertIs(self.login_caps('Admin',endpoint)['can_import'],True)
            for path in ('/api/session','/api/admin/session','/api/status'):
                self.assertIs(self.request('GET',path)[1]['can_import'],True)

    def test_disabled_import_stages_reject_before_body_read_and_service_lookup(self):
        self.login_user('PlayerOne');self.switch(False)
        with mock.patch.object(panel,'creator_from_logs') as creator:
            for path,kind in (('/api/imports','application/json'),
                    ('/api/imports/'+self.job_id+'/upload','application/octet-stream'),
                    ('/api/imports/'+self.job_id+'/start','application/json')):
                self.assert_disabled(self.no_body(path,content_type=kind))
            creator.assert_not_called()
        self.assertEqual(self.service.mock_calls,[])

    def test_unauthenticated_import_stages_still_return_401(self):
        self.switch(False)
        self.assertEqual(self.request('POST','/api/imports',self.payload)[0],401)
        self.assertEqual(self.request('POST','/api/imports/'+self.job_id+'/start',{})[0],401)
        self.assertEqual(self.no_body('/api/imports/'+self.job_id+'/upload',
            content_type='application/octet-stream',authenticated=False)[0],401)
        self.assertEqual(self.service.mock_calls,[])

    def test_administrator_can_create_upload_and_submit_when_policy_disabled(self):
        self.switch(False);actor=self.login_user()
        creator=dict(actor,minecraft_uuid='12345678-1234-4234-8234-123456789abc')
        with mock.patch.object(panel,'creator_from_logs',return_value=creator):
            self.assertEqual(self.request('POST','/api/imports',self.payload)[0],201)
        self.service.create.assert_called_once_with(self.payload,creator=creator)
        self.assertEqual(self.binary()[0],200);self.service.upload.assert_called_once()
        self.assertEqual(self.request('POST','/api/imports/'+self.job_id+'/start',{})[0],202)
        self.service.start.assert_called_once_with(self.job_id)

    def test_existing_jobs_and_other_server_features_remain_available(self):
        self.login_user('PlayerOne');self.switch(False)
        self.assertEqual(self.request('GET','/api/imports')[1],{'jobs':[self.job]})
        self.assertEqual(self.request('GET','/api/imports/'+self.job_id)[1],{'job':self.job})
        self.service.list.assert_called_once();self.service.get.assert_called_once_with(self.job_id)
        self.assertEqual(self.request('GET','/api/status')[0],200)
        with mock.patch.object(self.manager,'launch',return_value=(202,{'message':'fixture only'})) as launch:
            self.assertEqual(self.request('POST','/api/start',{'id':'first'})[0],202)
            launch.assert_called_once_with('first')

    def test_reenable_restores_existing_standard_session_import_permission(self):
        actor=self.login_user('PlayerOne');cookie=self.cookie
        self.switch(False);self.assert_disabled(self.request('POST','/api/imports',self.payload))
        self.switch(True);self.assertEqual(self.cookie,cookie)
        creator=dict(actor,minecraft_uuid='12345678-1234-4234-8234-123456789abc')
        with mock.patch.object(panel,'creator_from_logs',return_value=creator):
            self.assertEqual(self.request('POST','/api/imports',self.payload)[0],201)
        self.service.create.assert_called_once_with(self.payload,creator=creator)

    def test_policy_survives_application_restart(self):
        self.switch(False)
        restored=panel.Application(self.config,self.manager);restored.hosts={self.host}
        self.httpd.app=restored;self.app=restored
        self.assertIs(self.login_caps()['can_import'],False)
        self.switch(True)
        again=panel.Application(self.config,self.manager);again.hosts={self.host}
        self.httpd.app=again;self.app=again
        self.assertIs(self.login_caps()['can_import'],True)

    def test_maintenance_is_prioritized_without_changing_import_policy(self):
        self.login_user('PlayerOne');player_cookie,player_csrf=self.cookie,self.csrf
        self.switch(False);self.login_user()
        self.assertEqual(self.request('POST','/api/admin/maintenance',{'enabled':True})[0],200)
        self.cookie,self.csrf=player_cookie,player_csrf
        for path,kind in (('/api/imports','application/json'),
                ('/api/imports/'+self.job_id+'/upload','application/octet-stream'),
                ('/api/imports/'+self.job_id+'/start','application/json')):
            code,data=self.no_body(path,content_type=kind)
            self.assertEqual(code,503);self.assertEqual(data['code'],'maintenance')
        self.assertEqual(self.service.mock_calls,[])
        self.login_user()
        self.assertIs(self.request('GET','/api/admin/import-policy')[1]['enabled'],False)
        self.assertIs(self.request('GET','/api/admin/maintenance')[1]['enabled'],True)


if __name__=='__main__':unittest.main()
