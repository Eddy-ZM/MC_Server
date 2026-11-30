"""Real temporary prepared groups; metadata-only upgrades and crash recovery."""
import copy
import hashlib
from pathlib import Path
import unittest
from unittest import mock

import gateway_instances as instances
import gateway_runtime_integrity as runtime
import test_gateway_instances as fixtures


class PowerLoss(BaseException):
    pass


class RuntimeLogNameTests(unittest.TestCase):
    def test_only_recognized_relative_log_names_match(self):
        for name in ('mods/ruins_log.txt','mods/RUINS_LOG.TXT','mods/run.LOG','logs/debug.log','mods\\run.log'):
            self.assertTrue(runtime.is_runtime_log(name),name)
        for name in ('mods/content.jar','mods/config.txt','mods/other_log.txt','mods/ruins_log.txt.bak','mods/a.log.gz',
                     '../private.log','mods/../private.log','/private.log','C:\\private.log',None,'mods/log\x00.log'):
            self.assertFalse(runtime.is_runtime_log(name),name)


class RuntimeIntegrityTests(unittest.TestCase):
    def setUp(self):
        self.fixture=fixtures.GatewayInstanceTests();self.fixture.setUp();self.addCleanup(self.fixture.doCleanups)
        (self.fixture.source/'mods/ruins_log.txt').write_bytes(b'original ruins log')
        (self.fixture.source/'mods/startup.LOG').write_bytes(b'original startup log')
        self.manifest=self.fixture.prepare();self.root=self.fixture.target;self.path=self.root/'gateway-group.json'
        # Model an old prepared manifest even after the new-preparation filter
        # is integrated by the caller in gateway_instances._make_instance.
        for instance in self.manifest['instances'].values():
            for name in ('mods/ruins_log.txt','mods/startup.LOG'):
                instance['launch_integrity'][name]=instances._digest(Path(instance['cwd'])/name)
        self.path.write_bytes(instances._json(self.manifest))
        self.old_raw=self.path.read_bytes();self.old_sha=hashlib.sha256(self.old_raw).hexdigest()
        for instance in self.manifest['instances'].values():(Path(instance['cwd'])/'mods/ruins_log.txt').write_bytes(b'first successful run wrote this log')
        self.preserved=self.runtime_files();self.original=self.fixture.snapshot_files(self.fixture.source)
        self.commits=[]

    def runtime_files(self):
        return {path.relative_to(self.root).as_posix():path.read_bytes() for path in self.root.rglob('*')
                if path.is_file() and path!=self.path and not any(part.startswith('.gateway-runtime-integrity-') for part in path.relative_to(self.root).parts)}

    def upgrade(self,commit=None,guard=lambda:True):
        return runtime.upgrade_runtime_integrity(self.manifest,guard=guard,commit=commit or self.commits.append)

    def crashed(self,commit=None):
        def interrupt(manifest):raise PowerLoss()
        with self.assertRaises(PowerLoss):self.upgrade(commit=commit or interrupt)
        self.assertTrue((self.root/runtime.JOURNAL).exists())

    def assert_files_preserved(self):
        self.assertEqual(self.runtime_files(),self.preserved)
        self.assertEqual(self.fixture.snapshot_files(self.fixture.source),self.original)

    def test_ruins_log_written_after_first_boot_does_not_block_next_boot_after_upgrade(self):
        with self.assertRaises(instances.InstanceError):instances.validate_prepared_group(self.manifest,verify_files=True)
        result=self.upgrade();instances.validate_prepared_group(result,verify_files=True)
        for identifier,instance in result['instances'].items():
            self.assertNotIn('mods/ruins_log.txt',instance['launch_integrity']);self.assertNotIn('mods/startup.LOG',instance['launch_integrity'])
            self.assertEqual(instance['args'],self.manifest['instances'][identifier]['args'])
        self.assertEqual(result['base_integrity'],self.manifest['base_integrity']);self.assertEqual(len(self.commits),1)
        self.assertFalse((self.root/runtime.JOURNAL).exists());self.assert_files_preserved()
        self.assertIn('mods/ruins_log.txt',self.manifest['instances']['lobby']['launch_integrity'])

    def test_mod_tampering_still_refuses_upgrade_before_metadata_changes(self):
        path=Path(self.manifest['instances']['lobby']['cwd'])/'mods/content.jar';path.write_bytes(b'changed mod')
        with self.assertRaises(runtime.RuntimeIntegrityError):self.upgrade()
        self.assertEqual(self.path.read_bytes(),self.old_raw);self.assertEqual(self.commits,[])
        self.assertFalse((self.root/runtime.JOURNAL).exists());self.assertEqual(path.read_bytes(),b'changed mod')

    def test_auth_paths_and_explicit_argfiles_remain_protected(self):
        self.manifest['backend_config_paths'].append('MODS/startup.LOG')
        self.manifest['instances']['lobby']['args'].append('@MODS/ruins_log.txt')
        # Keep this explicit argument file unchanged: the other instances' logs
        # still differ, demonstrating selective rather than global removal.
        lobby=Path(self.manifest['instances']['lobby']['cwd'])
        (lobby/'mods/ruins_log.txt').write_bytes(b'original ruins log')
        self.path.write_bytes(instances._json(self.manifest))
        result=self.upgrade()
        self.assertIn('mods/ruins_log.txt',result['instances']['lobby']['launch_integrity'])
        for instance in result['instances'].values():self.assertIn('mods/startup.LOG',instance['launch_integrity'])
        (lobby/'mods/startup.LOG').write_bytes(b'changed protected auth file')
        with self.assertRaises(instances.InstanceError):instances.validate_prepared_group(result,verify_files=True)

    def test_running_guard_prevents_all_upgrade_writes(self):
        with self.assertRaises(runtime.RuntimeIntegrityError):self.upgrade(guard=lambda:False)
        self.assertEqual(self.path.read_bytes(),self.old_raw);self.assertFalse((self.root/runtime.BACKUPS).exists())
        self.assertEqual(self.commits,[]);self.assert_files_preserved()

    def test_commit_failure_rolls_back_manifest_but_keeps_logs_and_worlds(self):
        def fail(_):raise OSError('durable registration failed')
        with self.assertRaises(OSError):self.upgrade(commit=fail)
        self.assertEqual(self.path.read_bytes(),self.old_raw);self.assertFalse((self.root/runtime.JOURNAL).exists())
        self.assert_files_preserved()

    def test_crash_after_new_manifest_before_commit_recovers_old_hash_and_can_retry(self):
        self.crashed()
        old=runtime.recover_runtime_integrity(self.root,self.old_sha,guard=lambda:True)
        self.assertEqual(old,self.manifest);self.assertEqual(self.path.read_bytes(),self.old_raw)
        result=self.upgrade();instances.validate_prepared_group(result,verify_files=True)
        self.assert_files_preserved()

    def test_crash_after_durable_new_hash_finishes_commit(self):
        registered={}
        def commit(value):registered['sha']=hashlib.sha256(instances._json(value)).hexdigest();raise PowerLoss()
        self.crashed(commit=commit)
        result=runtime.recover_runtime_integrity(self.root,registered['sha'],guard=lambda:True)
        self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(),registered['sha'])
        instances.validate_prepared_group(result,verify_files=True)
        self.assertFalse((self.root/runtime.JOURNAL).exists());self.assert_files_preserved()

    def test_crash_after_journal_before_manifest_write_recovers_without_runtime_changes(self):
        replace=instances._replace
        def interrupt(path,raw,expected):
            if Path(path)==self.path:raise PowerLoss()
            return replace(path,raw,expected)
        with mock.patch.object(instances,'_replace',side_effect=interrupt):self.crashed()
        self.assertEqual(self.path.read_bytes(),self.old_raw)
        runtime.recover_runtime_integrity(self.root,self.old_sha,guard=lambda:True)
        self.assertFalse((self.root/runtime.JOURNAL).exists());self.assert_files_preserved()

    def test_unknown_current_manifest_bytes_are_preserved_with_journal(self):
        self.crashed();unknown=self.path.read_bytes()+b'\n';self.path.write_bytes(unknown)
        with self.assertRaises(runtime.RuntimeIntegrityError):runtime.recover_runtime_integrity(self.root,self.old_sha,guard=lambda:True)
        self.assertEqual(self.path.read_bytes(),unknown);self.assertTrue((self.root/runtime.JOURNAL).exists());self.assert_files_preserved()

    def test_unknown_expected_hash_and_running_recovery_preserve_pending_state(self):
        self.crashed();current=self.path.read_bytes()
        for expected,guard in (('0'*64,lambda:True),(self.old_sha,lambda:False)):
            with self.assertRaises(runtime.RuntimeIntegrityError):runtime.recover_runtime_integrity(self.root,expected,guard=guard)
            self.assertEqual(self.path.read_bytes(),current);self.assertTrue((self.root/runtime.JOURNAL).exists())

    def test_cleanup_failure_retains_new_committed_hash_for_recovery(self):
        replace=instances._replace
        def fail_cleanup(path,raw,expected):
            if Path(path)==self.root/runtime.JOURNAL and raw is None:raise OSError('cleanup denied')
            return replace(path,raw,expected)
        with mock.patch.object(instances,'_replace',side_effect=fail_cleanup):
            with self.assertRaises(OSError):self.upgrade()
        self.assertEqual(len(self.commits),1);new_sha=hashlib.sha256(self.path.read_bytes()).hexdigest()
        result=runtime.recover_runtime_integrity(self.root,new_sha,guard=lambda:True)
        instances.validate_prepared_group(result,verify_files=True);self.assert_files_preserved()

    def test_tampered_backup_cannot_recover_or_overwrite_manifest(self):
        self.crashed();current=self.path.read_bytes()
        backup=self.root/runtime.BACKUPS/(self.old_sha+'.json');backup.write_bytes(backup.read_bytes()+b'changed')
        with self.assertRaises(runtime.RuntimeIntegrityError):runtime.recover_runtime_integrity(self.root,self.old_sha,guard=lambda:True)
        self.assertEqual(self.path.read_bytes(),current);self.assertTrue((self.root/runtime.JOURNAL).exists())


if __name__=='__main__':unittest.main()
