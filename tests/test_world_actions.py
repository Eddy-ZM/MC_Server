"""World labels and administrator archive transactions, temporary files only."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import world_store as worlds


class WorldActionsTests(unittest.TestCase):
    def setUp(self):
        self.temporary=self.enterContext(tempfile.TemporaryDirectory(prefix='mc-world-actions-'))
        self.base=Path(self.temporary).resolve();self.server_root=self.base/'servers'
        self.root=self.server_root/'Example';self.root.mkdir(parents=True)
        self.props=self.root/'server.properties'
        self.props.write_bytes(b'# retained\r\nlevel-name=world\r\nserver-port=25565\r\n')
        self.original_properties=self.props.read_bytes()
        (self.root/'run.bat').write_bytes(b'fixture only; never executed')
        self.current=self.root/'world';self.current.mkdir();(self.current/'level.dat').write_bytes(b'current world')
        self.old=self.root/'Previous';self.old.mkdir();(self.old/'level.dat').write_bytes(b'previous world')
        (self.old/'empty-dimension').mkdir()
        (self.old/'data').mkdir();(self.old/'data'/'scoreboard.dat').write_bytes(b'previous scoreboard')
        self.entry={'id':'example','name':'Example','cwd':str(self.root),'script':str(self.root/'run.bat'),'port':25565}
        self.store=worlds.WorldStore(self.entry);snapshot=self.store.snapshot()
        self.old_id=next(item['id'] for item in snapshot['worlds'] if not item['current'])
        self.initial_meta=self.store.meta.read_bytes();self.backups=self.base/'backups'/'worlds'

    def delete(self,**kwargs):
        return self.store.delete(self.old_id,backup_root=self.backups,server_root=self.server_root,
                                 actor_id='fixture-admin',**kwargs)

    def preserved(self):
        self.assertEqual(self.props.read_bytes(),self.original_properties)
        self.assertEqual(self.store.meta.read_bytes(),self.initial_meta)
        self.assertEqual((self.old/'level.dat').read_bytes(),b'previous world')
        self.assertEqual((self.current/'level.dat').read_bytes(),b'current world')
        self.assertFalse(self.store.pending_recovery())

    def test_rename_only_updates_label_and_retains_number_paths_and_properties(self):
        before={path.relative_to(self.root):path.read_bytes() for path in (self.props,self.old/'level.dat',self.current/'level.dat')}
        renamed=self.store.rename(self.old_id,'  朋友的世界  ')
        item=next(item for item in renamed['worlds'] if item['id']==self.old_id)
        self.assertEqual(item['name'],'朋友的世界');self.assertEqual(item['number'],int(self.old_id))
        fresh=worlds.WorldStore(self.entry).snapshot()
        self.assertEqual(next(item for item in fresh['worlds'] if item['id']==self.old_id)['name'],'朋友的世界')
        self.assertEqual({path:self.root.joinpath(path).read_bytes() for path in before},before)
        self.assertTrue(self.old.is_dir());self.assertFalse(self.store.pending_recovery())

    def test_current_label_can_be_renamed_without_properties_change(self):
        item=next(item for item in self.store.rename('1','在线显示名称')['worlds'] if item['current'])
        self.assertEqual(item['name'],'在线显示名称');self.assertEqual(self.props.read_bytes(),self.original_properties)

    def test_rename_bounds_and_unknown_id_leave_metadata_untouched(self):
        for name in ('','   ','a'*81,'bad\nname','bad\x00name',[],None):
            with self.subTest(name=name):self.assertRaises(worlds.WorldError,self.store.rename,self.old_id,name)
        self.assertRaises(worlds.WorldError,self.store.rename,'999','Valid')
        self.assertEqual(self.store.meta.read_bytes(),self.initial_meta)
        self.assertEqual(next(item for item in self.store.rename(self.old_id,'中'*80)['worlds'] if not item['current'])['name'],'中'*80)

    def test_rename_write_failure_preserves_original_label(self):
        original=worlds._write
        def fail(path,value,expected):
            if path==self.store.meta:raise PermissionError('fixture write failure')
            return original(path,value,expected)
        with mock.patch.object(worlds,'_write',side_effect=fail):self.assertRaises(OSError,self.store.rename,self.old_id,'New')
        self.preserved()

    def test_delete_archives_complete_world_and_preserves_other_world(self):
        result=self.delete();path=self.backups/result['backup_name']
        self.assertEqual(set(result),{'snapshot','backup_name'})
        self.assertFalse(self.old.exists())
        self.assertEqual((path/'world'/'level.dat').read_bytes(),b'previous world')
        self.assertEqual((path/'world'/'data'/'scoreboard.dat').read_bytes(),b'previous scoreboard')
        self.assertTrue((path/'world'/'empty-dimension').is_dir())
        manifest=json.loads((path/'backup.json').read_text('utf-8'))
        self.assertEqual(manifest['status'],'complete');self.assertEqual(manifest['world']['number'],int(self.old_id))
        self.assertEqual(manifest['deleted_by'],'fixture-admin')
        self.assertEqual(manifest['source'],str(self.old));self.assertEqual(manifest['server'],self.entry)
        self.assertEqual(self.props.read_bytes(),self.original_properties)
        self.assertEqual(len(self.store.snapshot()['worlds']),1)
        self.assertEqual((self.current/'level.dat').read_bytes(),b'current world')
        self.assertFalse(self.store.pending_recovery())

    def test_deleted_number_is_not_reused_on_create_or_rediscovery(self):
        self.delete();created=self.store.create('Next')
        self.assertEqual(created['current_id'],'3')
        self.assertNotIn(self.old_id,[item['id'] for item in self.store.snapshot()['worlds']])

    def test_current_world_cannot_be_deleted(self):
        self.assertRaises(worlds.WorldError,self.store.delete,'1',backup_root=self.backups,server_root=self.server_root)
        self.preserved();self.assertFalse(self.backups.exists())

    def test_missing_or_unknown_world_cannot_be_deleted(self):
        self.assertRaises(worlds.WorldError,self.store.delete,'999',backup_root=self.backups,server_root=self.server_root)
        (self.old/'level.dat').unlink();(self.old/'data'/'scoreboard.dat').unlink();(self.old/'data').rmdir()
        (self.old/'empty-dimension').rmdir();self.old.rmdir()
        self.assertRaises(OSError,self.delete);self.assertEqual(self.store.meta.read_bytes(),self.initial_meta)

    def test_nested_world_and_template_and_server_file_sources_are_rejected(self):
        nested=self.old/'child';nested.mkdir();(nested/'level.dat').write_bytes(b'child world')
        data=json.loads(self.initial_meta);data['worlds'].append({'number':3,'name':'Child','folder':'Previous/child'});data['next_number']=4
        self.store.meta.write_text(json.dumps(data),'utf-8')
        self.assertRaises(worlds.WorldError,self.delete)
        data['worlds'].pop();self.store.meta.write_text(json.dumps(data),'utf-8')
        (self.old/'server.properties').write_bytes(b'server fixture')
        self.assertRaises(worlds.WorldError,self.delete)
        template=self.root/'map-template';template.mkdir();(template/'level.dat').write_bytes(b'pristine')
        data['worlds'].append({'number':3,'name':'Template','folder':'map-template'});data['next_number']=4
        self.store.meta.write_text(json.dumps(data),'utf-8')
        self.assertRaises(worlds.WorldError,self.store.delete,'3',backup_root=self.backups,server_root=self.server_root)
        self.assertEqual((template/'level.dat').read_bytes(),b'pristine')

    def test_backup_must_stay_outside_server_root(self):
        for path in (self.root/'archive',self.server_root/'archive',self.base):
            with self.subTest(path=path):
                self.assertRaises(worlds.WorldError,self.store.delete,self.old_id,backup_root=path,server_root=self.server_root)
        self.preserved()

    def test_links_and_reparse_are_not_archived(self):
        real=self.old/'data'/'scoreboard.dat';original=Path.lstat
        def reparse(path):
            info=original(path)
            if path==real:
                class Info:st_mode=info.st_mode;st_file_attributes=0x400
                return Info()
            return info
        with mock.patch.object(Path,'lstat',reparse):self.assertRaises(worlds.WorldError,self.delete)
        self.preserved()

    def test_process_guard_refuses_before_move_and_rolls_back_later_race(self):
        for values in ([False],[True,False],[True,True,False]):
            with self.subTest(values=values):
                self.assertRaises(worlds.WorldError,self.delete,guard=mock.Mock(side_effect=values))
                self.preserved()

    def test_other_registered_server_directory_is_never_archived(self):
        peer_dir=self.old/'NestedServer';peer_dir.mkdir()
        script=peer_dir/'launch.bat';script.write_bytes(b'not executable fixture')
        peer={'id':'other','cwd':str(peer_dir),'script':str(script)}
        self.assertRaises(worlds.WorldError,self.delete,peers=[self.entry,peer])
        self.assertTrue(script.is_file());self.preserved()

    def test_source_replacement_during_guard_is_not_moved(self):
        original=self.root/'manual-preserved-original';calls=0
        def guard():
            nonlocal calls
            calls+=1
            if calls==2:
                self.old.rename(original);self.old.mkdir();(self.old/'level.dat').write_bytes(b'foreign world')
            return True
        self.assertRaises(worlds.WorldError,self.delete,guard=guard)
        self.assertEqual((self.old/'level.dat').read_bytes(),b'foreign world')
        self.assertEqual((original/'level.dat').read_bytes(),b'previous world')
        self.assertTrue(self.store.pending_recovery())
        self.assertFalse(any((path/'world').exists() for path in self.backups.iterdir()))

    def test_late_reparse_injection_is_detected_before_directory_move(self):
        marker=self.old/'late-file';marker.write_bytes(b'ordinary marker')
        original=Path.lstat;injected=False;calls=0
        def guard():
            nonlocal injected,calls
            calls+=1
            if calls==2:injected=True
            return True
        def reparse(path):
            info=original(path)
            if injected and path==marker:
                class Info:st_mode=info.st_mode;st_file_attributes=0x400
                return Info()
            return info
        with mock.patch.object(Path,'lstat',reparse):self.assertRaises(worlds.WorldError,self.delete,guard=guard)
        self.assertTrue(self.old.is_dir());self.assertTrue(self.store.pending_recovery())
        self.assertFalse(any((path/'world').exists() for path in self.backups.iterdir()))
        self.assertTrue(self.store.recover());self.preserved()

    def test_link_added_by_guard_never_becomes_a_successful_backup(self):
        external=self.base/'external-file';external.write_bytes(b'external untouched')
        probe=self.root/'link-probe'
        try:probe.symlink_to(external);probe.unlink()
        except (OSError,NotImplementedError):self.skipTest('Host does not permit test symlinks')
        calls=0
        def guard():
            nonlocal calls
            calls+=1
            if calls==2:(self.old/'external-link').symlink_to(external)
            return True
        self.assertRaises(worlds.WorldError,self.delete,guard=guard)
        self.assertTrue(self.old.is_dir());self.assertEqual(external.read_bytes(),b'external untouched')
        self.assertTrue(self.store.pending_recovery())
        (self.old/'external-link').unlink();self.assertTrue(self.store.recover());self.preserved()

    def test_disk_and_journal_failures_do_not_move_original(self):
        with mock.patch.object(worlds.shutil,'disk_usage',return_value=mock.Mock(free=0)):
            self.assertRaises(worlds.WorldError,self.delete)
        self.preserved()
        original=worlds._write
        def fail(path,value,expected):
            if path==self.store.journal:raise PermissionError('fixture journal write failure')
            return original(path,value,expected)
        with mock.patch.object(worlds,'_write',side_effect=fail):self.assertRaises(OSError,self.delete)
        self.preserved()

    def test_guard_start_during_move_restores_world(self):
        guard=mock.Mock(side_effect=[True,True,False])
        self.assertRaises(worlds.WorldError,self.delete,guard=guard)
        self.preserved()

    def test_metadata_failure_rolls_back_directory_and_number(self):
        original=worlds._write
        def fail(path,value,expected):
            if path==self.store.meta and value!=self.initial_meta:raise PermissionError('fixture metadata failure')
            return original(path,value,expected)
        with mock.patch.object(worlds,'_write',side_effect=fail):self.assertRaises(worlds.WorldError,self.delete)
        self.preserved()

    def test_directory_move_failure_preserves_original(self):
        original=Path.rename
        def fail(path,target):
            if path==self.old:raise PermissionError('fixture directory busy')
            return original(path,target)
        with mock.patch.object(Path,'rename',fail):self.assertRaises(worlds.WorldError,self.delete)
        self.preserved()

    def test_post_commit_cleanup_failure_rolls_back_complete_backup(self):
        original=worlds._write;failed=False
        def fail(path,value,expected):
            nonlocal failed
            if path==self.store.journal and value is None and not failed:
                failed=True;raise PermissionError('fixture cleanup failure')
            return original(path,value,expected)
        with mock.patch.object(worlds,'_write',side_effect=fail):self.assertRaises(worlds.WorldError,self.delete)
        self.preserved()

    def interrupt(self,where='metadata'):
        original=worlds._write
        def stop(path,value,expected):
            if where=='metadata' and path==self.store.meta:raise KeyboardInterrupt('fixture interrupted')
            if where=='complete' and path==self.store.journal and value is None:raise KeyboardInterrupt('fixture interrupted after complete')
            return original(path,value,expected)
        with mock.patch.object(worlds,'_write',side_effect=stop):self.assertRaises(KeyboardInterrupt,self.delete)
        self.assertTrue(self.store.pending_recovery());self.assertFalse(self.old.exists())

    def test_interrupted_delete_recovers_from_another_store_instance(self):
        self.interrupt();self.assertTrue(worlds.WorldStore(self.entry).recover());self.preserved()

    def test_complete_marker_with_remaining_journal_is_recoverable(self):
        self.interrupt('complete');self.assertTrue(worlds.WorldStore(self.entry).recover());self.preserved()

    def test_recovery_never_overwrites_new_world_at_original_path(self):
        self.interrupt();self.old.mkdir();(self.old/'level.dat').write_bytes(b'new occupant')
        self.assertRaises(worlds.WorldError,self.store.recover)
        self.assertEqual((self.old/'level.dat').read_bytes(),b'new occupant');self.assertTrue(self.store.pending_recovery())

    def test_recovery_rejects_manual_metadata_changes_and_tampered_manifest(self):
        self.interrupt();self.store.meta.write_bytes(b'{}')
        self.assertRaises(worlds.WorldError,self.store.recover)
        self.store.meta.write_bytes(self.initial_meta)
        backup=next(self.backups.iterdir())/'backup.json';data=json.loads(backup.read_text('utf-8'))
        data['operation_id']='0'*32;backup.write_text(json.dumps(data),'utf-8')
        self.assertRaises(worlds.WorldError,self.store.recover);self.assertTrue(self.store.pending_recovery())

    def test_old_create_recovery_format_remains_compatible(self):
        original=worlds._write
        def stop(path,value,expected):
            if path==self.store.meta:raise KeyboardInterrupt('fixture create interrupted')
            return original(path,value,expected)
        with mock.patch.object(worlds,'_write',side_effect=stop):self.assertRaises(KeyboardInterrupt,self.store.create,'New')
        self.assertTrue(self.store.recover());self.preserved()


if __name__=='__main__':unittest.main()
