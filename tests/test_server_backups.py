import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import server_backups as backups


class ServerBackupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.servers = self.root/'servers'
        self.project = self.servers/'测试服务器'
        self.cwd = self.project/'nested'
        self.cwd.mkdir(parents=True)
        self.script = self.cwd/'start.bat'
        self.script.write_bytes(b'@echo off\r\njava -jar server.jar\r\n')
        (self.project/'world').mkdir()
        (self.project/'world'/'level.dat').write_bytes(bytes(range(256)))
        (self.project/'empty').mkdir()
        (self.project/'说明.txt').write_text('保留世界、模组与中文文件。', encoding='utf-8')
        self.destination = self.root/'backups'/'nested'
        self.entry = {'id':'server-one', 'name':'测试服务器', 'cwd':str(self.cwd),
                      'script':str(self.script), 'port':25565}
        self.original = self.snapshot(self.project)

    @staticmethod
    def snapshot(path):
        return {str(item.relative_to(path)):item.read_bytes() if item.is_file() else None
                for item in path.rglob('*')}

    def make_backup(self, **kwargs):
        return backups.backup_server(self.entry, [self.entry], self.servers,
                                     self.destination, **kwargs)

    def assert_original(self):
        self.assertEqual(self.snapshot(self.project), self.original)

    def test_complete_nested_project_and_manifest_then_commit(self):
        metadata = {'catalog':{'client':'client.zip'}}
        result = self.make_backup(metadata=metadata)
        self.assertFalse(self.project.exists())
        self.assertEqual(result.source, self.project)
        self.assertEqual(result.path.name, result.name)
        self.assertIn('25565', result.name)
        self.assertEqual(self.snapshot(result.server_path), self.original)
        manifest = json.loads((result.path/'backup.json').read_text(encoding='utf-8'))
        self.assertEqual(manifest['source'], str(self.project))
        self.assertEqual(manifest['server'], self.entry)
        self.assertEqual(manifest['metadata'], metadata)
        self.assertEqual(manifest['schema'], 1)
        self.assertEqual(manifest['status'], 'archived')
        metadata['catalog']['client'] = 'changed.zip'
        result.commit()
        result.commit()
        saved = json.loads((result.path/'backup.json').read_text(encoding='utf-8'))
        self.assertEqual(saved['status'], 'complete')
        self.assertEqual(saved['metadata']['catalog']['client'], 'client.zip')
        with self.assertRaises(backups.BackupError):
            result.rollback()
        self.assertEqual(self.snapshot(result.server_path), self.original)

    def test_rollback_restores_every_file_and_empty_directory(self):
        result = self.make_backup()
        result.rollback()
        result.rollback()
        self.assert_original()
        self.assertFalse(result.server_path.exists())
        self.assertEqual(json.loads((result.path/'backup.json').read_text(encoding='utf-8'))['status'], 'rolled_back')

    def test_rollback_collision_preserves_both_directories(self):
        result = self.make_backup()
        self.project.mkdir()
        replacement = self.project/'replacement.txt'
        replacement.write_bytes(b'must not overwrite')
        with self.assertRaisesRegex(backups.BackupError, '占用'):
            result.rollback()
        self.assertEqual(replacement.read_bytes(), b'must not overwrite')
        self.assertEqual(self.snapshot(result.server_path), self.original)

    def test_copies_and_verifies_attachments_without_moving_original(self):
        client = self.root/'client.zip'
        content = b'client zip fixture\x00\xff'
        client.write_bytes(content)
        result = self.make_backup(attachments={'client.zip':client})
        self.assertEqual(client.read_bytes(), content)
        self.assertEqual((result.path/'attachments'/'client.zip').read_bytes(), content)
        manifest = json.loads((result.path/'backup.json').read_text(encoding='utf-8'))
        self.assertEqual(manifest['attachments']['client.zip'],
                         {'size':len(content), 'sha256':hashlib.sha256(content).hexdigest()})
        result.rollback()
        self.assert_original()
        self.assertEqual(client.read_bytes(), content)

    def test_attachment_name_boundaries_fail_before_move(self):
        client = self.root/'client.zip'
        client.write_bytes(b'client')
        for name in ('../escape.zip', '/absolute.zip', 'a/b.zip', 'a\\b.zip',
                     'x:', 'CON', 'name.', 'folder/'):
            with self.subTest(name=name), self.assertRaises(backups.BackupError):
                self.make_backup(attachments={name:client})
            self.assert_original()
        with self.assertRaises(backups.BackupError):
            self.make_backup(attachments={'A.zip':client, 'a.zip':client})
        with self.assertRaises(backups.BackupError):
            self.make_backup(attachments={'start.bat':self.script})
        self.assert_original()

    def test_corrupt_copy_fails_before_server_move(self):
        client = self.root/'client.zip'
        client.write_bytes(b'original attachment')
        def corrupt(source, destination):
            Path(destination).write_bytes(b'bad copy')
        with patch.object(backups.shutil, 'copy2', side_effect=corrupt):
            with self.assertRaisesRegex(backups.BackupError, '校验失败'):
                self.make_backup(attachments={'client.zip':client})
        self.assert_original()
        self.assertEqual(client.read_bytes(), b'original attachment')

    def test_post_move_manifest_failure_restores_server(self):
        write = backups._write_manifest
        def fail_archive(path, value):
            if value.get('status') == 'archived':
                raise OSError('injected manifest failure')
            return write(path, value)
        with patch.object(backups, '_write_manifest', side_effect=fail_archive):
            with self.assertRaisesRegex(OSError, 'injected manifest'):
                self.make_backup()
        self.assert_original()
        self.assertFalse(any(self.destination.glob('*/server')))

    def test_pre_move_failure_preserves_original(self):
        with patch.object(backups, '_write_manifest', side_effect=OSError('write failure')):
            with self.assertRaisesRegex(OSError, 'write failure'):
                self.make_backup()
        self.assert_original()

    def test_rename_failure_preserves_original(self):
        rename = Path.rename
        def fail_rename(path, destination):
            if path == self.project:
                raise PermissionError('locked fixture')
            return rename(path, destination)
        with patch.object(Path, 'rename', fail_rename):
            with self.assertRaises(PermissionError):
                self.make_backup()
        self.assert_original()

    def test_root_or_external_cwd_and_script_are_rejected(self):
        outside = self.root/'outside'
        outside.mkdir()
        for update in ({'cwd':str(self.servers)}, {'cwd':str(outside)},
                       {'script':str(self.root/'outside.bat')}):
            (self.root/'outside.bat').write_bytes(b'outside')
            entry = dict(self.entry, **update)
            with self.subTest(update=update), self.assertRaises(backups.BackupError):
                backups.backup_server(entry, [entry], self.servers, self.destination)
            self.assert_original()

    def test_shared_top_level_project_is_rejected(self):
        for peer in (dict(self.entry,id='other',cwd=str(self.project/'other')),
                     dict(self.entry,id='other',cwd=str(self.root/'elsewhere'))):
            with self.subTest(peer=peer), self.assertRaisesRegex(backups.BackupError, '其他服务器'):
                backups.backup_server(self.entry, [self.entry, peer], self.servers, self.destination)
            self.assert_original()

    def test_unrelated_peer_does_not_block_backup(self):
        peer = dict(self.entry, id='other',cwd=str(self.servers/'another'),
                    script=str(self.servers/'another'/'start.bat'))
        result = backups.backup_server(self.entry,[self.entry,peer],self.servers,self.destination)
        result.rollback()
        self.assert_original()

    def test_backup_root_overlap_and_relative_paths_rejected(self):
        for destination in (self.servers, self.project/'backup', self.root,
                            Path('relative-backups')):
            with self.subTest(destination=destination), self.assertRaises(backups.BackupError):
                backups.backup_server(self.entry,[self.entry],self.servers,destination)
            self.assert_original()

    def test_bounds_and_disk_free_preserve_original(self):
        with patch.object(backups, 'MAX_TREE_ENTRIES', 1):
            with self.assertRaises(backups.BackupError):
                self.make_backup()
        with patch.object(backups, 'MAX_TREE_BYTES', 1):
            with self.assertRaises(backups.BackupError):
                self.make_backup()
        free = backups.shutil.disk_usage(self.root)
        with patch.object(backups.shutil, 'disk_usage', return_value=free._replace(free=0)):
            with self.assertRaisesRegex(backups.BackupError, '空间不足'):
                self.make_backup()
        self.assert_original()

    def test_unreadable_tree_walk_is_not_silently_skipped(self):
        def unreadable(*args, **kwargs):
            kwargs['onerror'](PermissionError('unreadable subtree'))
            return iter(())
        with patch.object(backups.os, 'walk', side_effect=unreadable):
            with self.assertRaises(PermissionError):
                self.make_backup()
        self.assert_original()

    def test_invalid_metadata_and_port_preserve_original(self):
        with self.assertRaises(backups.BackupError):
            self.make_backup(metadata={'invalid':object()})
        for port in (None, True, '25565', 0, 65536):
            with self.subTest(port=port), self.assertRaises(backups.BackupError):
                backups.backup_server(dict(self.entry,port=port),[self.entry],self.servers,self.destination)
        self.assert_original()

    def test_tree_symlink_and_parent_symlink_are_rejected(self):
        outside = self.root/'outside'
        outside.mkdir()
        link = self.project/'linked'
        try:
            link.symlink_to(outside, target_is_directory=True)
        except OSError:
            self.skipTest('Windows symlink privilege unavailable')
        with self.assertRaises(backups.BackupError):
            self.make_backup()
        link.unlink()
        root_link = self.root/'linked-backups'
        root_link.symlink_to(outside, target_is_directory=True)
        with self.assertRaises(backups.BackupError):
            backups.backup_server(self.entry,[self.entry],self.servers,root_link/'new')
        self.assert_original()

    def test_windows_reparse_attribute_is_rejected(self):
        lstat = Path.lstat
        class Reparse:
            st_mode = 0o040755
            st_file_attributes = 0x400
        def fake_lstat(path, *args, **kwargs):
            if path == self.project:
                return Reparse()
            return lstat(path, *args, **kwargs)
        with patch.object(Path, 'lstat', fake_lstat):
            with self.assertRaises(backups.BackupError):
                self.make_backup()
        self.assert_original()

    def test_recovery_reopens_only_matching_uncommitted_operation(self):
        result = self.make_backup(metadata={'operation_id':'operation-one'})
        self.assertFalse(backups.recover_backup(result.path, self.project, 'operation-two'))
        self.assertFalse(backups.recover_backup(result.path, self.root/'wrong-source', 'operation-one'))
        self.assertFalse(self.project.exists())
        self.assertTrue(backups.recover_backup(result.path, self.project, 'operation-one'))
        self.assert_original()
        self.assertFalse(backups.recover_backup(result.path, self.project, 'operation-one'))

    def test_recovery_handles_crash_after_move_before_manifest_update(self):
        result = self.make_backup(metadata={'operation_id':'operation-one'})
        manifest_path = result.path/'backup.json'
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
        manifest['status'] = 'prepared'
        manifest_path.write_text(json.dumps(manifest), encoding='utf-8')
        self.assertTrue(backups.recover_backup(result.path, self.project, 'operation-one'))
        self.assert_original()

    def test_recovery_does_not_restore_committed_backup(self):
        result = self.make_backup(metadata={'operation_id':'operation-one'})
        result.commit()
        self.assertFalse(backups.recover_backup(result.path, self.project, 'operation-one'))
        self.assertFalse(self.project.exists())
        self.assertEqual(self.snapshot(result.server_path), self.original)

    def test_matching_journal_can_explicitly_restore_committed_backup(self):
        result = self.make_backup(metadata={'operation_id':'operation-one'})
        result.commit()
        self.assertFalse(backups.recover_backup(result.path, self.project, 'wrong', allow_committed=True))
        self.assertTrue(backups.recover_backup(result.path, self.project, 'operation-one', allow_committed=True))
        self.assert_original()

    def test_caller_can_explicitly_rollback_committed_backup_after_journal_failure(self):
        result = self.make_backup()
        result.commit()
        result.rollback(allow_committed=True)
        self.assert_original()
        self.assertEqual(json.loads((result.path/'backup.json').read_text(encoding='utf-8'))['status'], 'rolled_back')

    def test_recovery_collision_preserves_original_and_backup(self):
        result = self.make_backup(metadata={'operation_id':'operation-one'})
        self.project.mkdir()
        (self.project/'new.txt').write_bytes(b'keep')
        with self.assertRaisesRegex(backups.BackupError, '占用'):
            backups.recover_backup(result.path, self.project, 'operation-one')
        self.assertEqual((self.project/'new.txt').read_bytes(), b'keep')
        self.assertEqual(self.snapshot(result.server_path), self.original)

    def test_recovery_missing_backup_or_corrupt_manifest_never_moves_server(self):
        self.assertFalse(backups.recover_backup(self.destination/'missing',self.project,'op'))
        result = self.make_backup(metadata={'operation_id':'op'})
        (result.path/'backup.json').write_text('{corrupt', encoding='utf-8')
        with self.assertRaises(backups.BackupError):
            backups.recover_backup(result.path, self.project, 'op')
        self.assertEqual(self.snapshot(result.server_path), self.original)

    def test_cross_volume_fails_before_move(self):
        self.destination.mkdir(parents=True)
        original_stat = Path.stat
        class DifferentVolume:
            st_dev = original_stat(self.project).st_dev + 1
            st_mode = original_stat(self.destination).st_mode
        def volume_stat(path, *args, **kwargs):
            if path == self.destination and not kwargs.get('follow_symlinks') is False:
                return DifferentVolume()
            return original_stat(path, *args, **kwargs)
        with patch.object(Path, 'stat', volume_stat):
            with self.assertRaisesRegex(backups.BackupError, '同一卷'):
                self.make_backup()
        self.assert_original()


if __name__ == '__main__':
    unittest.main()
