"""World storage tests use temporary folders, never a real game or server."""
import base64
from concurrent.futures import ThreadPoolExecutor
import gzip
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import zipfile

import world_store as worlds

FIRST='12345678-1234-4234-8234-123456789abc'
SECOND='22345678-1234-4234-8234-123456789abc'
THIRD='32345678-1234-4234-8234-123456789abc'


class WorldStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp=self.enterContext(tempfile.TemporaryDirectory(prefix='mc-world-tests-'))
        self.root=Path(self.temp).resolve()
        self.props=self.root/'server.properties'
        self.original=b'# unchanged comment\r\nlevel-name=world\r\nserver-port=25565\r\nrcon.password=private-fixture\r\n'
        self.props.write_bytes(self.original)
        self.world=self.root/'world';self.world.mkdir();(self.world/'level.dat').write_bytes(b'world fixture')
        self.store=worlds.WorldStore({'id':'fixture','cwd':str(self.root)})

    def other(self,name='First_world_backup'):
        path=self.root/name;path.mkdir(parents=True);(path/'level.dat').write_bytes(b'other world')
        return path

    def player(self,path,identity=FIRST,folder='playerdata',suffix='.dat'):
        root=path/folder;root.mkdir(parents=True,exist_ok=True);(root/(identity+suffix)).write_bytes(b'fixture player')

    def cache(self,mapping):
        (self.root/'usercache.json').write_text(json.dumps([{'uuid':key,'name':value} for key,value in mapping.items()]),'utf-8')

    def test_discovery_stable_numbers_for_current_backup_and_manual_worlds(self):
        self.other()
        snapshot=self.store.snapshot()
        self.assertEqual([(item['id'],item['name']) for item in snapshot['worlds']],[('1','默认世界'),('2','First_world_backup')])
        self.assertEqual(snapshot['current_id'],'1');self.assertEqual(self.props.read_bytes(),self.original)
        self.other('AAA New')
        reopened=worlds.WorldStore(self.store.entry).snapshot()
        self.assertEqual([(item['number'],item['name']) for item in reopened['worlds']],[(1,'默认世界'),(2,'First_world_backup'),(3,'AAA New')])

    def test_switch_only_changes_level_name_preserving_worlds_and_private_properties_backup(self):
        backup=self.other();self.store.snapshot()
        result=self.store.switch('2')
        self.assertEqual(result['current_id'],'2')
        self.assertEqual(self.props.read_bytes(),self.original.replace(b'level-name=world',b'level-name=First_world_backup'))
        self.assertEqual((self.world/'level.dat').read_bytes(),b'world fixture')
        self.assertEqual((backup/'level.dat').read_bytes(),b'other world')
        saved=list((self.root/'.panel-world-backups').glob('*.properties'))
        self.assertEqual(len(saved),1);self.assertEqual(saved[0].read_bytes(),self.original)
        self.assertFalse(self.store.pending_recovery())

    def test_create_selects_separate_empty_world_and_keeps_original(self):
        result=self.store.create('我的世界')
        new=result['worlds'][-1]
        self.assertEqual(new['number'],2);self.assertEqual(new['name'],'我的世界')
        self.assertTrue(new['current']);self.assertFalse(new['generated']);self.assertEqual(new['participants'],[])
        self.assertEqual((self.world/'level.dat').read_bytes(),b'world fixture')
        self.assertEqual(worlds._properties(self.props.read_bytes()).split('-')[:2],['panel','world'])
        self.assertNotIn(str(self.root),json.dumps(result))

    def test_properties_encoding_comments_and_duplicate_escaped_continuation_keys(self):
        self.other()
        for encoding in ('utf-8','utf-8-sig','gb18030','utf-16'):
            with self.subTest(encoding=encoding):
                text='# 中文注释\r\nlevel-name=world\r\nlevel-\\\r\n  na\\u006de : wo\\\r\n rld\r\nserver-port=25565\r\n'
                self.props.write_bytes(text.encode(encoding))
                self.store.switch('2')
                updated=self.props.read_bytes().decode(encoding)
                self.assertIn('# 中文注释\r\n',updated);self.assertIn('server-port=25565\r\n',updated)
                self.assertEqual(worlds._properties(self.props.read_bytes()),'First_world_backup')
                self.assertEqual(updated.count('level-name=First_world_backup'),2)

    def test_no_level_name_uses_world_then_appends_without_changing_other_bytes(self):
        self.other();self.props.write_bytes(b'#x\nserver-port=25565')
        self.store.switch('2')
        self.assertEqual(self.props.read_bytes(),b'#x\nserver-port=25565\nlevel-name=First_world_backup\n')

    def test_nested_and_unicode_world_name_can_be_discovered_and_selected(self):
        self.props.write_bytes(b'level-name=maps/\\u4e16\\u754c\n')
        nested=self.root/'maps'/'世界';nested.mkdir(parents=True);(nested/'level.dat').write_bytes(b'nested')
        initial=self.store.snapshot();self.assertEqual(initial['current_id'],'1')
        self.store.create();self.store.switch('1')
        self.assertEqual(worlds._properties(self.props.read_bytes()),'maps/世界')

    def test_uuid_players_resolved_and_cache_only_or_whitelist_users_are_not_participants(self):
        self.player(self.world);self.player(self.world,FIRST,'stats','.json')
        self.player(self.world,SECOND,'stats','.json')
        self.cache({FIRST:'PlayerOne',SECOND:'PlayerTwo',THIRD:'NotPlayed'})
        (self.root/'whitelist.json').write_text(json.dumps([{'uuid':THIRD,'name':'NotPlayed'}]),'utf-8')
        result=self.store.snapshot()['worlds'][0]
        self.assertEqual(result['participant_count'],2)
        self.assertEqual({item['name'] for item in result['participants']},{'PlayerOne','PlayerTwo'})

    def test_bmc6_nested_players_data_and_legacy_names(self):
        self.player(self.world,FIRST,'players/data')
        self.player(self.world,FIRST,'players/stats','.json')
        self.player(self.world,'OldPlayer','players')
        self.cache({FIRST:'ModernPlayer'})
        result=self.store.snapshot()['worlds'][0]
        self.assertEqual(result['participant_count'],2)
        self.assertEqual({item['name'] for item in result['participants']},{'ModernPlayer','OldPlayer'})

    def test_unknown_players_and_corrupt_changing_cache_do_not_prevent_inventory(self):
        self.player(self.world);(self.root/'usercache.json').write_text('{partial','utf-8')
        result=self.store.snapshot()['worlds'][0]
        self.assertEqual(result['participant_count'],1)
        self.assertEqual(result['participants'][0]['uuid'],FIRST)
        self.assertIn('未知玩家',result['participants'][0]['name'])

    def test_usernamecache_and_authenticator_logs_resolve_without_chat_spoofing(self):
        self.player(self.world);self.player(self.world,SECOND)
        (self.root/'usernamecache.json').write_text(json.dumps({FIRST:'CachedPlayer'}),'utf-8')
        logs=self.root/'logs';logs.mkdir()
        text=f'[01:02:03] [Server thread/INFO]: <Admin> UUID of player Fake is {SECOND}\n'
        text+=f'[01:02:04] [User Authenticator #1/INFO]: UUID of player RealPlayer is {SECOND}\n'
        with gzip.open(logs/'old.log.gz','wb') as stream:stream.write(text.encode())
        result=self.store.snapshot()['worlds'][0]
        self.assertEqual({item['name'] for item in result['participants']},{'CachedPlayer','RealPlayer'})

    def test_same_name_different_uuids_remain_distinct(self):
        self.player(self.world);self.player(self.world,SECOND)
        self.cache({FIRST:'SameName',SECOND:'SameName'})
        result=self.store.snapshot()['worlds'][0]
        self.assertEqual(result['participant_count'],2);self.assertEqual(len(result['participants']),2)

    def test_player_listing_bounded_and_truncated(self):
        for index in range(4):self.player(self.world,str(__import__('uuid').uuid4()))
        with mock.patch.object(worlds,'MAX_PLAYERS',2):result=self.store.snapshot()['worlds'][0]
        self.assertEqual(result['participant_count'],4);self.assertEqual(len(result['participants']),2);self.assertTrue(result['players_truncated'])

    def make_template(self):
        template=self.other('map-template')
        (template/'data').mkdir();(template/'data'/'scoreboard.dat').write_bytes(b'important scoreboard')
        (template/'entities').mkdir();(template/'entities'/'r.0.0.mca').write_bytes(b'important map entity')
        self.player(template)
        (template/'stats').mkdir();(template/'stats'/(FIRST+'.json')).write_text('{}','utf-8')
        (template/'session.lock').write_bytes(b'old lock')
        return template

    def test_map_template_default_new_world_keeps_map_but_clears_only_new_player_copy(self):
        template=self.make_template()
        before=self.store.snapshot()
        self.assertEqual(len(before['worlds']),1);self.assertEqual(len(before['templates']),1)
        result=self.store.create('Fresh map')
        selected=result['worlds'][-1];self.assertTrue(selected['generated']);self.assertEqual(selected['participants'],[])
        folder=self.root/worlds._properties(self.props.read_bytes())
        self.assertEqual((folder/'data'/'scoreboard.dat').read_bytes(),b'important scoreboard')
        self.assertEqual((folder/'entities'/'r.0.0.mca').read_bytes(),b'important map entity')
        self.assertTrue((template/'playerdata'/(FIRST+'.dat')).exists())
        self.assertFalse((folder/'playerdata').exists());self.assertFalse((folder/'session.lock').exists())

    def test_zip_template_default_priority_and_security(self):
        templates=self.root/'world-templates';templates.mkdir()
        for name in ('Another.zip','OneLuckyBlock.zip'):
            with zipfile.ZipFile(templates/name,'w') as archive:
                archive.writestr('level.dat',name.encode());archive.writestr('data/scoreboard.dat',b'map mechanics')
                archive.writestr('playerdata/'+FIRST+'.dat',b'author test player')
        before=self.store.snapshot();self.assertEqual(before['templates'][0]['name'],'OneLuckyBlock')
        result=self.store.create()
        folder=self.root/worlds._properties(self.props.read_bytes())
        self.assertEqual((folder/'level.dat').read_bytes(),b'OneLuckyBlock.zip')
        self.assertEqual(result['worlds'][-1]['participant_count'],0)
        self.assertNotIn('path',before['templates'][0])

    def test_malicious_zip_template_does_not_change_original_properties_or_world(self):
        templates=self.root/'world-templates';templates.mkdir()
        with zipfile.ZipFile(templates/'bad.zip','w') as archive:
            archive.writestr('level.dat',b'fixture');archive.writestr('../escaped.txt',b'escape')
        self.assertRaises(worlds.WorldError,self.store.create)
        self.assertEqual(self.props.read_bytes(),self.original);self.assertFalse((self.root.parent/'escaped.txt').exists())
        self.assertFalse(self.store.pending_recovery())

    def test_invalid_names_ids_and_template_ids_never_change_world(self):
        for name in ('x'*81,'bad\nname'):
            self.assertRaises(worlds.WorldError,self.store.create,name)
        for identity in ('../world','0','1.0',[],None,'missing'):
            self.assertRaises(worlds.WorldError,self.store.switch,identity)
        self.assertRaises(worlds.WorldError,self.store.create,'',template_id='../map-template')
        self.assertEqual(self.props.read_bytes(),self.original)

    def test_invalid_level_names_fail_closed(self):
        for name in ('../outside','/outside','C:/outside','//host/share','CON','world:stream','.panel-worlds.json','world/../outside'):
            with self.subTest(name=name):
                self.props.write_text('level-name='+name+'\n','ascii')
                self.assertRaises(worlds.WorldError,self.store.snapshot)

    def test_no_journal_recover_does_not_need_server_properties(self):
        self.props.unlink();self.assertFalse(self.store.recover());self.assertFalse(self.store.pending_recovery())

    def test_guard_detects_host_start_during_template_copy_then_rolls_back(self):
        self.make_template()
        self.assertRaises(worlds.WorldError,self.store.create,guard=mock.Mock(side_effect=[True,False]))
        self.assertEqual(self.props.read_bytes(),self.original)
        self.assertFalse(self.store.pending_recovery())
        self.assertTrue((self.world/'level.dat').exists())

    def test_switch_unknown_missing_registered_world_refuses_without_overwrite(self):
        backup=self.other();self.store.snapshot();(backup/'level.dat').unlink();backup.rmdir()
        self.assertRaises(worlds.WorldError,self.store.switch,'2')
        self.assertEqual(self.props.read_bytes(),self.original)

    def test_concurrent_create_across_instances_uses_unique_stable_numbers(self):
        other=worlds.WorldStore(self.store.entry)
        with ThreadPoolExecutor(max_workers=2) as workers:
            result=list(workers.map(lambda item:item.create(),[self.store,other]))
        snapshot=self.store.snapshot()
        self.assertEqual([item['number'] for item in snapshot['worlds']],[1,2,3])
        self.assertEqual(len(list(self.root.glob('panel-world-*'))),2)

    def test_metadata_failure_rolls_back_properties_and_preserves_new_copy_in_recovery_folder(self):
        self.store.snapshot();before=self.store.meta.read_bytes();original_write=worlds._write;failed=False
        def fail(path,value,expected):
            nonlocal failed
            if Path(path)==self.store.meta and value!=before and not failed:
                failed=True;raise OSError('fixture disk failure')
            return original_write(path,value,expected)
        with mock.patch.object(worlds,'_write',side_effect=fail):self.assertRaises(worlds.WorldError,self.store.create)
        self.assertEqual(self.props.read_bytes(),self.original);self.assertEqual(self.store.meta.read_bytes(),before)
        self.assertFalse(self.store.pending_recovery())
        self.assertEqual(len(list(self.root.glob('.panel-world-recovery-*'))),1)

    def interrupt(self):
        self.store.snapshot();original_write=worlds._write
        def interrupt(path,value,expected):
            if Path(path)==self.store.meta:raise KeyboardInterrupt('simulated process interruption')
            return original_write(path,value,expected)
        with mock.patch.object(worlds,'_write',side_effect=interrupt):self.assertRaises(KeyboardInterrupt,self.store.create)

    def test_interruption_is_not_recovered_by_snapshot_but_explicit_recover_restores(self):
        self.interrupt();self.assertTrue(self.store.pending_recovery())
        self.assertRaises(worlds.WorldError,self.store.snapshot)
        self.assertTrue(self.store.recover());self.assertEqual(self.props.read_bytes(),self.original)
        self.assertEqual(len(self.store.snapshot()['worlds']),1)

    def test_recovery_rejects_manual_property_edit_without_clobbering(self):
        self.interrupt();manual=b'level-name=manual\n';self.props.write_bytes(manual)
        self.assertRaises(worlds.WorldError,self.store.recover)
        self.assertEqual(self.props.read_bytes(),manual);self.assertTrue(self.store.pending_recovery())

    def test_metadata_invalid_duplicate_folder_or_number_rejected(self):
        self.store.snapshot();data=json.loads(self.store.meta.read_text('utf-8'))
        data['worlds'].append(dict(data['worlds'][0]))
        self.store.meta.write_text(json.dumps(data),'utf-8')
        self.assertRaises(worlds.WorldError,self.store.snapshot)

    def test_reparse_world_is_rejected(self):
        backup=self.other();self.store.snapshot()
        original=Path.lstat
        def reparse(path):
            info=original(path)
            if path==backup:
                class Reparse:
                    st_mode=info.st_mode;st_file_attributes=0x400
                return Reparse()
            return info
        with mock.patch.object(Path,'lstat',reparse):self.assertRaises(worlds.WorldError,self.store.switch,'2')
        self.assertEqual(self.props.read_bytes(),self.original)

    def test_real_symlink_world_or_metadata_rejected_when_platform_allows(self):
        outside=self.enterContext(tempfile.TemporaryDirectory(prefix='mc-world-outside-'))
        target=Path(outside).resolve();(target/'level.dat').write_bytes(b'outside')
        try:(self.root/'unsafe').symlink_to(target,target_is_directory=True)
        except OSError:self.skipTest('OS does not allow test symbolic links')
        self.assertRaises(worlds.WorldError,self.store.snapshot)
        self.assertEqual((target/'level.dat').read_bytes(),b'outside')

    def test_utf16_big_endian_and_little_endian_bom_preserved_even_at_first_property(self):
        self.other()
        for encoding,bom in (('utf-16-be',b'\xfe\xff'),('utf-16-le',b'\xff\xfe')):
            with self.subTest(encoding=encoding):
                self.props.write_bytes(bom+'level-name=world\r\nmotd=中文\r\n'.encode(encoding))
                self.store.switch('2')
                self.assertEqual(self.props.read_bytes(),bom+'level-name=First_world_backup\r\nmotd=中文\r\n'.encode(encoding))

    def test_java_comment_ending_backslash_does_not_continue_into_world_property(self):
        self.other()
        for comment in ('# comment \\','! comment \\'):
            self.props.write_text(comment+'\nlevel-name=First_world_backup\n','utf-8')
            self.assertEqual(worlds._properties(self.props.read_bytes()),'First_world_backup')
            self.store.snapshot();self.store.switch('2')
            self.assertTrue(self.props.read_text('utf-8').startswith(comment+'\n'))

    def test_empty_template_directories_survive_copy(self):
        template=self.make_template();(template/'empty-dimension'/'empty-child').mkdir(parents=True)
        self.store.create()
        copied=self.root/worlds._properties(self.props.read_bytes())
        self.assertTrue((copied/'empty-dimension'/'empty-child').is_dir())

    def test_partial_template_copy_failure_archives_owned_staging(self):
        self.make_template()
        def fail(template,target):
            target.mkdir();(target/'partial.dat').write_bytes(b'partial copy')
            raise OSError('fixture disk full during copy')
        with mock.patch.object(self.store,'_copy_template',side_effect=fail):self.assertRaises(worlds.WorldError,self.store.create)
        self.assertEqual(list(self.root.glob('.panel-world-staging-*')),[])
        recovered=list(self.root.glob('.panel-world-recovery-staging-*'))
        self.assertEqual(len(recovered),1);self.assertEqual((recovered[0]/'partial.dat').read_bytes(),b'partial copy')
        self.assertFalse(self.store.pending_recovery());self.assertEqual(self.props.read_bytes(),self.original)

    def test_keyboard_interrupt_during_copy_is_preserved_and_explicitly_recovered(self):
        self.make_template()
        def fail(template,target):
            target.mkdir();(target/'partial.dat').write_bytes(b'partial copy')
            raise KeyboardInterrupt('fixture interruption during copy')
        with mock.patch.object(self.store,'_copy_template',side_effect=fail):self.assertRaises(KeyboardInterrupt,self.store.create)
        self.assertTrue(self.store.pending_recovery());self.assertTrue(self.store.recover())
        self.assertEqual(list(self.root.glob('.panel-world-staging-*')),[])
        self.assertEqual(len(list(self.root.glob('.panel-world-recovery-staging-*'))),1)
        self.assertEqual(self.props.read_bytes(),self.original)

    def test_racing_foreign_target_is_not_moved_by_rollback(self):
        self.make_template();original_copy=self.store._copy_template
        def race(template,target):
            original_copy(template,target)
            journal=json.loads(self.store.journal.read_text('utf-8'))
            foreign=self.root/journal['created_folder'];foreign.mkdir();(foreign/'level.dat').write_bytes(b'foreign world')
        with mock.patch.object(self.store,'_copy_template',side_effect=race):self.assertRaises(worlds.WorldError,self.store.create)
        foreign=list(self.root.glob('panel-world-*'))
        self.assertEqual(len(foreign),1);self.assertEqual((foreign[0]/'level.dat').read_bytes(),b'foreign world')
        self.assertEqual(self.props.read_bytes(),self.original);self.assertFalse(self.store.pending_recovery())

    def test_world_folder_spaces_are_escaped_for_java_properties(self):
        self.other(' New World')
        result=self.store.snapshot();identity=next(item['id'] for item in result['worlds'] if not item['current'])
        self.store.switch(identity)
        self.assertEqual(worlds._properties(self.props.read_bytes()),' New World')
        self.assertIn(b'level-name=\\ New\\ World',self.props.read_bytes())

    def test_invalid_cache_reparse_is_ignored_without_reading_external_user_data(self):
        self.player(self.world)
        original=Path.lstat
        target=self.root/'usercache.json';target.write_text(json.dumps([{'uuid':FIRST,'name':'ShouldNotRead'}]),'utf-8')
        def reparse(path):
            info=original(path)
            if path==target:
                class Reparse:
                    st_mode=info.st_mode;st_file_attributes=0x400
                return Reparse()
            return info
        with mock.patch.object(Path,'lstat',reparse):result=self.store.snapshot()
        self.assertIn('未知玩家',result['worlds'][0]['participants'][0]['name'])

    def test_missing_current_placeholder_is_selectable_but_missing_historical_world_is_not(self):
        self.other();self.store.snapshot()
        self.props.write_text('level-name=not-generated\n','utf-8')
        result=self.store.snapshot();current=next(item for item in result['worlds'] if item['current'])
        self.assertFalse(current['available']);self.assertTrue(current['can_switch'])
        missing=self.root/'First_world_backup';(missing/'level.dat').unlink();missing.rmdir()
        result=self.store.snapshot();historical=next(item for item in result['worlds'] if item['name']=='First_world_backup')
        self.assertFalse(historical['available']);self.assertFalse(historical['can_switch'])


if __name__=='__main__':unittest.main()
