"""World orchestration never launches or stops a game process."""
import json
from pathlib import Path
import threading
from unittest import mock

import panel
import test_panel
import world_management
from rcon_shutdown import ShutdownScheduler
from world_management import WorldManagement


class WorldManagementTests(test_panel.Fixture):
    def setUp(self):
        super().setUp()
        self.cwd=Path(self.manager.servers['first']['cwd'])
        self.props=self.cwd/'server.properties'
        self.props.write_bytes(b'# retained comment\r\nlevel-name=world\r\nserver-port=25566\r\nonline-mode=true\r\n')
        self.world=self.cwd/'world';self.world.mkdir();(self.world/'level.dat').write_bytes(b'original world')
        (self.world/'playerdata').mkdir()
        self.uuid='12345678-1234-4234-8234-123456789abc'
        (self.world/'playerdata'/(self.uuid+'.dat')).write_bytes(b'player fixture')
        (self.cwd/'usercache.json').write_text(json.dumps([{'uuid':self.uuid,'name':'ExamplePlayer'}]),'utf-8')
        self.shutdowns=ShutdownScheduler(self.manager,self.root/'shutdowns.json')
        self.service=WorldManagement(self.manager,self.shutdowns,threading.RLock())

    def test_existing_world_players_create_and_switch_keep_old_world(self):
        code,snapshot=self.service.list('first')
        self.assertEqual(code,200);self.assertTrue(snapshot['can_manage'])
        current=next(item for item in snapshot['worlds'] if item['current'])
        self.assertEqual(current['number'],1)
        self.assertEqual(current['participants'][0]['name'],'ExamplePlayer')
        code,created=self.service.change('first','create',{'name':'Friends World','template_id':None})
        self.assertEqual(code,201)
        code,snapshot=self.service.list('first')
        new=next(item for item in snapshot['worlds'] if item['current'])
        self.assertNotEqual(new['id'],current['id']);self.assertEqual(new['number'],2)
        self.assertEqual(new['participants'],[]);self.assertFalse(new['generated'])
        self.assertEqual((self.world/'level.dat').read_bytes(),b'original world')
        self.assertIn(b'# retained comment\r\n',self.props.read_bytes())
        self.assertIn(b'online-mode=true\r\n',self.props.read_bytes())
        self.assertEqual(self.service.change('first','switch',{'world_id':current['id']})[0],200)
        self.assertIn(b'level-name=world',self.props.read_bytes())
        self.popen.assert_not_called()

    def test_running_unknown_and_shutdown_pending_allow_view_but_block_changes(self):
        original=self.props.read_bytes()
        for state in ('running','starting','unknown','blocked','cooldown'):
            with self.subTest(state=state),mock.patch.object(self.manager,'status',return_value={'state':state,'can_start':False}):
                code,data=self.service.list('first');self.assertEqual(code,200);self.assertFalse(data['can_manage'])
                self.assertEqual(self.service.change('first','create',{'name':'Blocked'})[0],409)
                self.assertEqual(self.service.change('first','switch',{'world_id':'1'})[0],409)
        self.shutdowns.plans['first']={'status':'scheduled','deadline':0,'message':'pending'}
        self.shutdowns._publish()
        self.assertFalse(self.service.list('first')[1]['can_manage'])
        self.assertEqual(self.service.change('first','create',{'name':''})[0],409)
        self.assertEqual(self.props.read_bytes(),original)

    def test_missing_server_never_constructs_a_store(self):
        with mock.patch.object(world_management,'WorldStore') as store:
            self.assertEqual(self.service.list('missing')[0],404)
            self.assertEqual(self.service.change('missing','create',{'name':''})[0],404)
            store.assert_not_called()

    def test_pending_recovery_is_never_applied_to_running_world(self):
        store=mock.Mock();store.pending_recovery.return_value=True
        with mock.patch.object(world_management,'WorldStore',return_value=store),mock.patch.object(self.service,'_stopped',return_value=False):
            data=self.service.list('first')[1]
            self.assertFalse(data['can_manage']);self.assertTrue(data['pending_recovery'])
            self.service.recover_all()
        store.recover.assert_not_called();store.snapshot.assert_not_called()

    def test_long_creation_receives_fresh_process_guard(self):
        store=mock.Mock();store.create.return_value={}
        with mock.patch.object(world_management,'WorldStore',return_value=store),mock.patch.object(self.service,'_stopped',side_effect=[True,False]):
            self.assertEqual(self.service.change('first','create',{'name':''})[0],201)
            guard=store.create.call_args.kwargs['guard']
            self.assertFalse(guard())

    def test_failed_recovery_blocks_launch_before_popen(self):
        with mock.patch.object(panel,'WorldStore') as store,mock.patch.object(panel,'LOG'):
            store.return_value.recover.side_effect=OSError('fixture recovery failed')
            code,data=self.manager.launch('first')
        self.assertEqual(code,503);self.popen.assert_not_called()
        self.assertNotIn('first',self.manager.started)
