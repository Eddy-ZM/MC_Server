"""Gateway archive transactions: temporary copies, never production worlds."""
import copy
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest import mock

import gateway_archive as archive
from gateway_security import GatewayError, encode


class GatewayArchiveTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='gateway-archive-tests-');self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name).resolve();self.runtime=self.root/'runtime';self.runtime.mkdir()
        self.source=self.runtime/'first';self.source.mkdir();(self.source/'run.bat').write_bytes(b'fixture only')
        (self.source/'world').mkdir();(self.source/'world'/'level.dat').write_bytes(b'world progress')
        (self.source/'world'/'playerdata').mkdir();(self.source/'world'/'playerdata'/'fixture.dat').write_bytes(b'player progress')
        (self.source/'empty').mkdir()
        self.second=self.runtime/'second';self.second.mkdir();(self.second/'run.bat').write_bytes(b'keep second')
        self.backup=self.root/'backups';private=self.root/'private';private.mkdir()
        self.state=private/'gateways.json';self.journal=private/'gateway-removal.json'
        self.entry={'id':'first','name':'世界入口','cwd':str(self.source),'script':str(self.source/'run.bat'),'port':25565}
        self.peer={'id':'second','name':'Other','cwd':str(self.second),'script':str(self.second/'run.bat'),'port':25566}
        self.data={'schema':1,'groups':{'first':{'id':'first','root':str(self.source),'enabled':False,'private_fixture':'do not publish'},
                                       'second':{'id':'second','root':str(self.second),'enabled':False}}}
        self.old=encode(self.data);new=copy.deepcopy(self.data);new['groups'].pop('first');self.new=encode(new)
        self.state.write_bytes(self.old)

    def remove(self,**kwargs):
        return archive.remove_gateway('first',self.runtime,self.backup,self.state,self.old,self.new,self.entry,[self.entry,self.peer],**kwargs)

    def recover(self):return archive.recover_gateway_removal(self.runtime,self.backup,self.state)

    def preserved(self):
        self.assertEqual(self.state.read_bytes(),self.old)
        self.assertEqual((self.source/'world'/'level.dat').read_bytes(),b'world progress')
        self.assertEqual((self.source/'world'/'playerdata'/'fixture.dat').read_bytes(),b'player progress')
        self.assertEqual((self.second/'run.bat').read_bytes(),b'keep second')

    def interrupt(self,*,after_commit=False):
        if after_commit:
            original=archive._clear
            def stop(path,expected):raise KeyboardInterrupt('fixture termination after complete marker')
            context=mock.patch.object(archive,'_clear',side_effect=stop)
        else:
            original=archive.replace
            def stop(path,raw,expected):
                if Path(path)==self.state:raise KeyboardInterrupt('fixture termination after move')
                return original(path,raw,expected)
            context=mock.patch.object(archive,'replace',side_effect=stop)
        with context:self.assertRaises(KeyboardInterrupt,self.remove)
        self.assertTrue(self.journal.exists());self.assertFalse(self.source.exists())

    def test_success_archives_complete_group_and_only_removes_its_record(self):
        result=self.remove()
        saved=self.backup/result['backup_name']
        self.assertEqual((saved/'server'/'world'/'level.dat').read_bytes(),b'world progress')
        self.assertEqual((saved/'server'/'world'/'playerdata'/'fixture.dat').read_bytes(),b'player progress')
        self.assertTrue((saved/'server'/'empty').is_dir())
        manifest=json.loads((saved/'backup.json').read_text('utf-8'))
        self.assertEqual(manifest['status'],'complete');self.assertEqual(manifest['metadata']['kind'],'gateway-removal')
        self.assertEqual(manifest['metadata']['group'],self.data['groups']['first'])
        self.assertEqual(self.state.read_bytes(),self.new);self.assertEqual(result['new_state_bytes'],self.new)
        self.assertEqual(set(result),{'backup_name','new_state_bytes'})
        self.assertFalse(self.source.exists());self.assertFalse(self.journal.exists())
        self.assertEqual((self.second/'run.bat').read_bytes(),b'keep second')
        self.assertFalse(self.recover())

    def test_current_state_drift_refuses_before_moving_source(self):
        self.state.write_bytes(b'manual')
        self.assertRaises(GatewayError,self.remove)
        self.assertTrue(self.source.is_dir());self.assertFalse(self.journal.exists());self.assertFalse(self.backup.exists())

    def test_state_change_may_remove_only_target_group(self):
        changed=json.loads(self.new);changed['groups']['second']['enabled']=True
        self.assertRaises(GatewayError,archive.remove_gateway,'first',self.runtime,self.backup,self.state,
                          self.old,encode(changed),self.entry,[self.entry,self.peer])
        self.preserved();self.assertFalse(self.journal.exists())

    def test_wrong_entry_source_id_or_overlapping_backup_is_rejected(self):
        for entry in (dict(self.entry,id='second'),dict(self.entry,cwd=str(self.second))):
            with self.subTest(entry=entry):
                self.assertRaises(GatewayError,archive.remove_gateway,'first',self.runtime,self.backup,self.state,self.old,self.new,entry)
        self.assertRaises(GatewayError,archive.remove_gateway,'first',self.runtime,self.source/'backups',self.state,self.old,self.new,self.entry)
        self.preserved()

    def test_private_state_inside_moved_group_is_rejected(self):
        path=self.source/'gateways.json';path.write_bytes(self.old)
        self.assertRaises(GatewayError,archive.remove_gateway,'first',self.runtime,self.backup,path,self.old,self.new,self.entry)
        self.preserved()

    def test_initial_or_late_running_guard_preserves_group(self):
        self.assertRaises(GatewayError,self.remove,guard=lambda:False)
        self.assertFalse(self.journal.exists())
        values=iter([True,True,False])
        self.assertRaises(GatewayError,self.remove,guard=lambda:next(values))
        self.preserved();self.assertFalse(self.journal.exists())

    def test_backup_failure_before_move_restores_journal_state(self):
        with mock.patch.object(archive,'backup_server',side_effect=OSError('fixture disk full')):
            self.assertRaises(GatewayError,self.remove)
        self.preserved();self.assertFalse(self.journal.exists())

    def test_private_state_write_failure_restores_archive_and_group_record(self):
        original=archive.replace
        def fail(path,raw,expected):
            if Path(path)==self.state and raw==self.new:raise PermissionError('fixture state write denied')
            return original(path,raw,expected)
        with mock.patch.object(archive,'replace',side_effect=fail):self.assertRaises(GatewayError,self.remove)
        self.preserved();self.assertFalse(self.journal.exists())
        manifests=list(self.backup.glob('*/backup.json'));self.assertEqual(len(manifests),1)
        self.assertEqual(json.loads(manifests[0].read_text('utf-8'))['status'],'rolled_back')

    def test_crash_after_move_restores_world_and_old_private_state(self):
        self.interrupt();self.assertTrue(self.recover());self.preserved()
        self.assertFalse(self.journal.exists());self.assertFalse(self.recover())

    def test_crash_after_complete_marker_still_rolls_back_with_matching_journal(self):
        self.interrupt(after_commit=True);self.assertEqual(self.state.read_bytes(),self.new)
        self.assertTrue(self.recover());self.preserved();self.assertFalse(self.journal.exists())

    def test_cleanup_failure_after_commit_restores_source_and_state(self):
        original=archive._clear;failed=False
        def fail(path,expected):
            nonlocal failed
            if not failed:failed=True;raise PermissionError('fixture journal cleanup failure')
            return original(path,expected)
        with mock.patch.object(archive,'_clear',side_effect=fail):self.assertRaises(GatewayError,self.remove)
        self.preserved();self.assertFalse(self.journal.exists())

    def test_persistent_cleanup_failure_keeps_journal_for_next_startup(self):
        with mock.patch.object(archive,'_clear',side_effect=PermissionError('fixture journal locked')):
            self.assertRaises(GatewayError,self.remove)
        self.assertTrue(self.journal.exists());self.assertTrue(self.recover());self.preserved()

    def test_recovery_never_overwrites_a_manual_source_or_state_edit(self):
        self.interrupt();current=self.state.read_bytes();self.state.write_bytes(b'manual config')
        self.assertRaises(GatewayError,self.recover);self.assertFalse(self.source.exists())
        self.state.write_bytes(current);self.source.mkdir();(self.source/'foreign').write_bytes(b'keep foreign')
        self.assertRaises(GatewayError,self.recover)
        self.assertEqual((self.source/'foreign').read_bytes(),b'keep foreign');self.assertTrue(self.journal.exists())

    def test_ambiguous_matching_backups_refuse_to_restore(self):
        self.interrupt();saved=next(self.backup.iterdir());duplicate=self.backup/(saved.name+'-duplicate')
        shutil.copytree(saved,duplicate)
        self.assertRaises(GatewayError,self.recover);self.assertFalse(self.source.exists());self.assertTrue(self.journal.exists())

    def test_unrelated_corrupt_backups_do_not_block_valid_recovery(self):
        self.interrupt()
        broken=self.backup/'first_25565_unrelated';broken.mkdir();(broken/'backup.json').write_bytes(b'not-json')
        other=self.backup/'unrelated';other.mkdir();(other/'backup.json').write_bytes(b'also-invalid')
        self.assertTrue(self.recover());self.preserved()

    def test_recovery_rejects_journal_path_and_token_tampering(self):
        self.interrupt();raw=self.journal.read_bytes();record=json.loads(raw)
        record['state_path']=str(self.root/'other.json');self.journal.write_bytes(encode(record))
        self.assertRaises(GatewayError,self.recover)
        self.journal.write_bytes(raw);record=json.loads(raw);record['operation_id']='f'*32
        self.journal.write_bytes(encode(record));self.assertRaises(GatewayError,self.recover)
        self.assertFalse(self.source.exists());self.assertTrue(self.journal.exists())

    def test_recovery_rejects_changed_archived_directory_identity(self):
        self.interrupt();saved=next(self.backup.iterdir())/'server';renamed=saved.with_name('original-server')
        saved.rename(renamed);saved.mkdir();(saved/'foreign').write_bytes(b'foreign')
        self.assertRaises(GatewayError,self.recover)
        self.assertTrue((renamed/'world'/'level.dat').exists());self.assertEqual((saved/'foreign').read_bytes(),b'foreign')

    def test_guard_directory_replacement_is_detected_without_moving_foreign_source(self):
        counter=0;original=self.runtime/'manually-moved-original'
        def guard():
            nonlocal counter
            counter+=1
            if counter==2:
                self.source.rename(original);self.source.mkdir();(self.source/'foreign').write_bytes(b'foreign')
            return True
        self.assertRaises(GatewayError,self.remove,guard=guard)
        self.assertEqual((self.source/'foreign').read_bytes(),b'foreign')
        self.assertEqual((original/'world'/'level.dat').read_bytes(),b'world progress')
        self.assertTrue(self.journal.exists())

    def test_recovery_requires_same_fixed_runtime_and_backup_roots(self):
        self.interrupt()
        self.assertRaises(GatewayError,archive.recover_gateway_removal,self.runtime,self.root/'other-backups',self.state)
        self.assertTrue(self.journal.exists());self.assertTrue(self.recover());self.preserved()

    def test_other_registered_nested_gateway_is_never_archived_with_target(self):
        nested=self.source/'other-server';nested.mkdir();(nested/'run.bat').write_bytes(b'other launch')
        peer={'id':'nested','cwd':str(nested),'script':str(nested/'run.bat'),'port':25570}
        self.assertRaises(GatewayError,archive.remove_gateway,'first',self.runtime,self.backup,self.state,
                          self.old,self.new,self.entry,[self.entry,peer])
        self.preserved();self.assertTrue(nested.is_dir());self.assertFalse(self.journal.exists())

    def test_invalid_backup_file_or_oversized_journal_does_not_begin_transaction(self):
        self.backup.write_bytes(b'not a directory')
        self.assertRaises(GatewayError,self.remove);self.assertFalse(self.journal.exists())
        self.backup.unlink()
        with mock.patch.object(archive,'MAX_JOURNAL',12):self.assertRaises(GatewayError,self.remove)
        self.preserved();self.assertFalse(self.journal.exists())

    def test_symlink_backup_root_is_rejected_before_following_it(self):
        target=self.root/'outside';target.mkdir()
        try:self.backup.symlink_to(target,target_is_directory=True)
        except (OSError,NotImplementedError) as error:self.skipTest('Test links unavailable: '+type(error).__name__)
        self.assertRaises(GatewayError,self.remove);self.preserved();self.assertFalse(self.journal.exists())
        self.assertEqual(list(target.iterdir()),[])

    def test_link_injected_after_move_is_rejected_and_recoverable_after_removing_link(self):
        outside=self.root/'outside.txt';outside.write_bytes(b'do not touch')
        probe=self.root/'link-probe'
        try:probe.symlink_to(outside);probe.unlink()
        except (OSError,NotImplementedError) as error:self.skipTest('Test links unavailable: '+type(error).__name__)
        counter=0;injected=None
        def guard():
            nonlocal counter,injected
            counter+=1
            if counter==3:
                saved=next(self.backup.iterdir())/'server';injected=saved/'external-link';injected.symlink_to(outside)
            return True
        self.assertRaises(GatewayError,self.remove,guard=guard)
        self.assertEqual(outside.read_bytes(),b'do not touch');self.assertTrue(self.journal.exists())
        self.assertFalse(self.source.exists());injected.unlink()
        self.assertTrue(self.recover());self.preserved();self.assertFalse(self.journal.exists())


if __name__=='__main__':unittest.main()
