"""Selector upgrades use temporary proxy copies, never production JARs or worlds."""
import copy
import ctypes
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import gateway_selector_upgrade as upgrade
from gateway_security import GatewayError, encode


class SelectorUpgradeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='selector-upgrade-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.proxy = self.root/'runtime'/'first'/'proxy'
        (self.proxy/'plugins').mkdir(parents=True)
        self.old, self.new = b'old trusted selector fixture', b'new trusted selector fixture'
        self.target = self.proxy/upgrade.TARGET
        self.target.write_bytes(self.old)
        self.artifact = self.root/'trusted-selector.jar'
        self.artifact.write_bytes(self.new)
        self.old_hash, self.new_hash = self.sha(self.old), self.sha(self.new)
        self.metadata = {'schema':1, 'protocol':1, 'java_major':21, 'sha256':self.new_hash}
        self.info = {'cwd':str(self.proxy), 'hashes':{upgrade.TARGET:self.old_hash, 'other.jar':'keep'}, 'extra':'retained'}
        self.saved = copy.deepcopy(self.info)
        self.commits = 0
        self.journal = self.proxy/upgrade.JOURNAL
        self.other = self.proxy/'plugins'/'other.jar'
        self.other.write_bytes(b'other plugin retained')
        self.backend = self.root/'runtime'/'first'/'instances'/'lobby'/'mods'/'fixture.jar'
        self.backend.parent.mkdir(parents=True)
        self.backend.write_bytes(b'backend mod retained')

    @staticmethod
    def sha(raw):
        return hashlib.sha256(raw).hexdigest()

    def commit(self, info):
        self.commits += 1
        self.saved = copy.deepcopy(info)

    def run_upgrade(self, **kwargs):
        return upgrade.upgrade_selector(self.info, self.artifact, self.metadata,
            guard=kwargs.get('guard',lambda:True), commit=kwargs.get('commit',self.commit))

    def preserved(self):
        self.assertEqual(self.other.read_bytes(),b'other plugin retained')
        self.assertEqual(self.backend.read_bytes(),b'backend mod retained')
        self.assertEqual(self.info['extra'],'retained')
        self.assertEqual(self.info['hashes']['other.jar'],'keep')

    def interrupt_after_target(self):
        replace = upgrade.replace
        def crash(path, raw, expected):
            result = replace(path,raw,expected)
            if Path(path)==self.target:
                raise KeyboardInterrupt('fixture interruption before state commit')
            return result
        with mock.patch.object(upgrade,'replace',side_effect=crash):
            self.assertRaises(KeyboardInterrupt,self.run_upgrade)
        self.assertTrue(self.journal.exists())

    def test_upgrade_changes_only_the_selector_and_commits_its_hash(self):
        self.assertTrue(self.run_upgrade())
        self.assertEqual(self.target.read_bytes(),self.new)
        self.assertEqual(self.info['hashes'][upgrade.TARGET],self.new_hash)
        self.assertEqual(self.saved,self.info)
        self.assertEqual(self.commits,1)
        self.assertEqual((self.proxy/upgrade.BACKUPS/('gateway-selector-'+self.old_hash+'.jar')).read_bytes(),self.old)
        self.assertFalse(self.journal.exists())
        self.preserved()

    def test_same_version_is_a_noop_without_replaying_commits_or_requiring_a_restart(self):
        self.run_upgrade()
        before = {path.relative_to(self.proxy):path.read_bytes() for path in self.proxy.rglob('*') if path.is_file()}
        self.assertFalse(self.run_upgrade(guard=lambda:False))
        self.assertEqual(self.commits,1)
        self.assertEqual({path.relative_to(self.proxy):path.read_bytes() for path in self.proxy.rglob('*') if path.is_file()},before)

    def test_invalid_metadata_and_source_hash_leave_the_old_target_untouched(self):
        original = dict(self.metadata)
        for updates in ({'schema':True},{'protocol':2},{'java_major':17},{'sha256':'INVALID'},{'sha256':'0'*64}):
            with self.subTest(updates=updates):
                self.metadata = dict(original,**updates)
                self.assertRaises(GatewayError,self.run_upgrade)
                self.assertEqual(self.target.read_bytes(),self.old)
                self.assertFalse(self.journal.exists())
                self.assertEqual(self.commits,0)
        self.metadata = original
        self.preserved()

    def test_an_unregistered_target_is_never_overwritten(self):
        self.target.write_bytes(b'manual third-party selector')
        self.assertRaises(GatewayError,self.run_upgrade)
        self.assertEqual(self.target.read_bytes(),b'manual third-party selector')
        self.assertFalse(self.journal.exists())
        self.preserved()

    def test_running_proxy_guard_blocks_mutation_before_backups_or_journal(self):
        self.assertRaises(GatewayError,self.run_upgrade,guard=lambda:False)
        self.assertEqual(self.target.read_bytes(),self.old)
        self.assertFalse((self.proxy/upgrade.BACKUPS).exists())
        self.assertFalse(self.journal.exists())

    def test_a_guard_change_before_replacement_preserves_the_old_file(self):
        self.assertRaises(GatewayError,self.run_upgrade,guard=mock.Mock(side_effect=[True,False]))
        self.assertEqual(self.target.read_bytes(),self.old)
        self.assertEqual(self.info,self.saved)
        self.assertTrue(self.journal.exists())
        self.assertTrue(self.run_upgrade())

    def test_commit_failure_restores_the_original_dictionary_and_known_old_file(self):
        before = copy.deepcopy(self.info)
        self.assertRaises(RuntimeError,self.run_upgrade,commit=mock.Mock(side_effect=RuntimeError('fixture save failure')))
        self.assertEqual(self.info,before)
        self.assertEqual(self.target.read_bytes(),self.old)
        self.assertTrue(self.journal.exists())
        self.assertTrue(self.run_upgrade())
        self.assertFalse(self.journal.exists())
        self.preserved()

    def test_interrupted_uncommitted_replacement_rolls_back_then_retries(self):
        self.interrupt_after_target()
        self.assertEqual(self.info['hashes'][upgrade.TARGET],self.old_hash)
        self.assertEqual(self.target.read_bytes(),self.new)
        writes=[]
        replace=upgrade.replace
        def observe(path,raw,expected):
            if Path(path)==self.target:writes.append(raw)
            return replace(path,raw,expected)
        with mock.patch.object(upgrade,'replace',side_effect=observe):
            self.assertTrue(self.run_upgrade())
        self.assertEqual(writes,[self.old,self.new])
        self.assertEqual(self.commits,1)
        self.preserved()

    def test_interrupted_committed_upgrade_finishes_without_commit_replay(self):
        with mock.patch.object(upgrade,'_clear',side_effect=KeyboardInterrupt('fixture after commit')):
            self.assertRaises(KeyboardInterrupt,self.run_upgrade)
        self.info=copy.deepcopy(self.saved)
        self.assertFalse(self.run_upgrade(commit=mock.Mock(side_effect=AssertionError('commit replay'))))
        self.assertEqual(self.target.read_bytes(),self.new)
        self.assertEqual(self.commits,1)
        self.assertFalse(self.journal.exists())

    def test_commit_that_persisted_before_raising_is_reconciled_from_persisted_identity(self):
        def uncertain(info):
            self.commit(info)
            raise OSError('fixture disk completion ambiguity')
        self.assertRaises(GatewayError,self.run_upgrade,commit=uncertain)
        self.assertEqual(self.target.read_bytes(),self.old)
        self.info=copy.deepcopy(self.saved)
        self.assertFalse(self.run_upgrade(commit=mock.Mock(side_effect=AssertionError('commit replay'))))
        self.assertEqual(self.target.read_bytes(),self.new)
        self.assertFalse(self.journal.exists())

    def test_cleanup_failure_keeps_a_committed_upgrade_and_retry_finishes(self):
        with mock.patch.object(upgrade,'_clear',side_effect=PermissionError('fixture journal locked')):
            self.assertRaises(GatewayError,self.run_upgrade)
        self.assertEqual(self.target.read_bytes(),self.new)
        self.assertEqual(self.info['hashes'][upgrade.TARGET],self.new_hash)
        self.assertTrue(self.journal.exists())
        self.assertFalse(self.run_upgrade())
        self.assertEqual(self.commits,1)
        self.assertFalse(self.journal.exists())

    def test_recovery_preserves_unknown_target_bytes_and_journal(self):
        self.interrupt_after_target()
        self.target.write_bytes(b'unknown manual bytes')
        journal=self.journal.read_bytes()
        self.assertRaises(GatewayError,self.run_upgrade)
        self.assertEqual(self.target.read_bytes(),b'unknown manual bytes')
        self.assertEqual(self.journal.read_bytes(),journal)
        self.preserved()

    def test_unknown_backup_and_journal_target_paths_are_never_overwritten(self):
        self.interrupt_after_target()
        backup=self.proxy/upgrade.BACKUPS/('gateway-selector-'+self.old_hash+'.jar')
        backup.write_bytes(b'unknown backup')
        self.assertRaises(GatewayError,self.run_upgrade)
        self.assertEqual(backup.read_bytes(),b'unknown backup')
        raw=json.loads(self.journal.read_bytes());raw['target']='../instances/lobby/mods/fixture.jar'
        self.journal.write_bytes(encode(raw))
        self.assertRaises(GatewayError,self.run_upgrade)
        self.assertEqual(self.target.read_bytes(),self.new)
        self.preserved()

    @unittest.skipUnless(os.name=='nt','Windows file sharing semantics')
    def test_an_existing_windows_file_handle_preserves_the_old_jar_until_released(self):
        from ctypes import wintypes
        kernel=ctypes.WinDLL('kernel32',use_last_error=True)
        kernel.CreateFileW.argtypes=[wintypes.LPCWSTR,wintypes.DWORD,wintypes.DWORD,ctypes.c_void_p,wintypes.DWORD,wintypes.DWORD,wintypes.HANDLE]
        kernel.CreateFileW.restype=wintypes.HANDLE
        kernel.CloseHandle.argtypes=[wintypes.HANDLE]
        handle=kernel.CreateFileW(str(self.target),0x80000000,1,None,3,0,None)
        self.assertNotEqual(handle,ctypes.c_void_p(-1).value)
        try:
            self.assertRaises(GatewayError,self.run_upgrade)
            self.assertEqual(self.target.read_bytes(),self.old)
            self.assertEqual(self.info['hashes'][upgrade.TARGET],self.old_hash)
            self.assertTrue(self.journal.exists())
        finally:
            kernel.CloseHandle(handle)
        self.assertTrue(self.run_upgrade())
        self.preserved()


if __name__=='__main__':
    unittest.main()
