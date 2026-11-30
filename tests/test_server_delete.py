"""Temporary projects only: deletion, publication rollback and crash recovery."""
import copy
import hashlib
import json
from pathlib import Path
import tempfile
from unittest import mock

from downloads import DownloadCatalog
from rcon_shutdown import ShutdownScheduler
import panel
import server_delete
import test_panel


class DeletionTests(test_panel.Fixture):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(server_delete,'LOG'))
        self.outside = self.enterContext(tempfile.TemporaryDirectory(prefix='mc-backup-tests-'))
        self.backups = Path(self.outside).resolve()/'backups'
        self.config_path = self.root/'config.json'
        self.config_path.write_text(json.dumps(self.config),'utf-8')
        self.catalog = DownloadCatalog(Path(self.outside).resolve()/'clients')
        self.catalog.root.mkdir()
        self.client = self.catalog.root/'example.zip'
        self.client.write_bytes(b'client fixture contents')
        self.catalog_data = {'packages':{'first':{'filename':self.client.name,'name':'Example',
            'version':'1.0','size':self.client.stat().st_size,
            'sha256':hashlib.sha256(self.client.read_bytes()).hexdigest()}}}
        (self.catalog.root/'catalog.json').write_text(json.dumps(self.catalog_data),'utf-8')
        self.scheduler = ShutdownScheduler(self.manager,self.root/'shutdowns.json')
        self.service = server_delete.ServerDeletion(self.manager,self.scheduler,self.catalog,
                                                    self.config_path,self.backups)
        self.source = Path(self.manager.servers['first']['cwd'])
        (self.source/'world').mkdir()
        (self.source/'world'/'level.dat').write_bytes(b'original world fixture')
        (self.source/'server.properties').write_text('online-mode=true\nwhite-list=true','utf-8')
        self.original = self.config_path.read_bytes()

    def delete(self):
        return self.service.delete('first','test-admin-id')

    def recover(self):
        return server_delete.recover_pending(self.config_path,self.manager.state_path,
            self.scheduler.state_path,self.catalog.root/'catalog.json',self.backups)

    def assert_preserved(self):
        self.assertEqual(self.config_path.read_bytes(),self.original)
        self.assertTrue(self.source.is_dir())
        self.assertEqual((self.source/'world'/'level.dat').read_bytes(),b'original world fixture')
        self.assertIn('first',self.manager.servers)
        self.assertEqual(json.loads((self.catalog.root/'catalog.json').read_text()),self.catalog_data)
        self.assertFalse(self.service.journal.exists())

    def test_success_archives_full_project_and_client_then_unregisters(self):
        self.manager.started['first']={'at':0,'identity':111,'finished':True}
        self.manager.save_state()
        self.scheduler.plans['first']={'status':'completed','deadline':0,'identity':[[123,1]],'message':'done'}
        self.scheduler.save()
        code,data = self.delete()
        self.assertEqual(code,200,data)
        archive = self.backups/data['backup_name']
        self.assertEqual((archive/'server'/'world'/'level.dat').read_bytes(),b'original world fixture')
        self.assertEqual((archive/'attachments'/'client.zip').read_bytes(),self.client.read_bytes())
        metadata = json.loads((archive/'backup.json').read_text('utf-8'))
        self.assertEqual(metadata['metadata']['deleted_by'],'test-admin-id')
        self.assertEqual(metadata['metadata']['client_package'],self.catalog_data['packages']['first'])
        self.assertEqual(metadata['status'],'complete')
        self.assertNotIn('first',self.manager.servers)
        self.assertNotIn('first',self.manager.started)
        self.assertNotIn('first',self.scheduler.plans)
        self.assertFalse(self.source.exists())
        self.assertEqual(self.catalog.public_list(),[])
        self.assertFalse(self.service.journal.exists())
        config = json.loads(self.config_path.read_text())
        restarted = panel.Manager(config,self.manager.state_path)
        ShutdownScheduler(restarted,self.scheduler.state_path)
        self.assertEqual(list(restarted.servers),['second'])
        self.popen.assert_not_called()
        self.assertEqual(set(data),{'message','backup_name'})

    def test_running_unknown_busy_and_pending_shutdown_refuse_without_archiving(self):
        for state in ('starting','running','blocked','unknown','cooldown'):
            with self.subTest(state=state),mock.patch.object(self.manager,'status',return_value={'state':state,'can_start':False}):
                self.assertEqual(self.delete()[0],409)
        self.scheduler.plans['first']={'status':'scheduled','deadline':0,'message':'pending'}
        self.scheduler._publish()
        self.assertEqual(self.delete()[0],409)
        self.assert_preserved()
        self.assertFalse(self.backups.exists())

    def test_external_host_start_during_backup_restores_original(self):
        with mock.patch.object(self.service,'_stopped',side_effect=[True,False]):
            self.assertEqual(self.delete()[0],503)
        self.assert_preserved()

    def test_disk_config_drift_does_not_move_project(self):
        data=copy.deepcopy(self.config);data['servers'][0]['name']='manual change'
        self.config_path.write_text(json.dumps(data),'utf-8')
        self.assertEqual(self.delete()[0],409)
        self.assertTrue(self.source.is_dir());self.assertFalse(self.backups.exists())

    def test_catalog_failure_rolls_back_all_metadata_and_files(self):
        original_write=server_delete._write
        def fail_catalog(path,data,expected):
            if Path(path)==self.catalog.root/'catalog.json' and data!=expected:
                raise PermissionError('fixture catalog write failure')
            return original_write(path,data,expected)
        with mock.patch.object(server_delete,'_write',side_effect=fail_catalog):
            self.assertEqual(self.delete()[0],503)
        self.assert_preserved()
        self.assertFalse(self.manager.state_path.exists())
        self.assertFalse(self.scheduler.state_path.exists())

    def test_journal_cleanup_failure_after_commit_restores_original(self):
        original_write=server_delete._write
        failed=False
        def fail_cleanup(path,data,expected):
            nonlocal failed
            if Path(path)==self.service.journal and data is None and not failed:
                failed=True
                raise PermissionError('fixture journal cleanup failure')
            return original_write(path,data,expected)
        with mock.patch.object(server_delete,'_write',side_effect=fail_cleanup):
            self.assertEqual(self.delete()[0],503)
        self.assert_preserved()

    def test_concurrent_deletion_creates_only_one_backup(self):
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=2) as workers:
            results=list(workers.map(lambda _:self.delete()[0],range(2)))
        self.assertEqual(sorted(results),[200,404])
        self.assertEqual(len(list(self.backups.iterdir())),1)

    def test_unwritable_journal_after_commit_is_recovered_at_next_start(self):
        original_write=server_delete._write
        def fail_cleanup(path,data,expected):
            if Path(path)==self.service.journal and data is None:
                raise PermissionError('fixture persistent journal failure')
            return original_write(path,data,expected)
        with mock.patch.object(server_delete,'_write',side_effect=fail_cleanup):
            self.assertEqual(self.delete()[0],503)
        self.assertTrue(self.service.journal.exists())
        self.assertTrue(self.recover());self.assert_preserved()

    def test_unknown_id_and_backup_failure_do_not_change_server(self):
        self.assertEqual(self.service.delete('missing','admin')[0],404)
        with mock.patch.object(server_delete,'backup_server',side_effect=OSError('fixture disk full')):
            self.assertEqual(self.delete()[0],503)
        self.assert_preserved()

    def test_same_project_other_registered_server_is_never_moved(self):
        peer=self.manager.servers['second'];peer['cwd']=str(self.source)
        peer['script']=str(self.source/'run.bat')
        self.config_path.write_text(json.dumps(self.config),'utf-8');self.original=self.config_path.read_bytes()
        self.assertEqual(self.delete()[0],503)
        self.assert_preserved()

    def interrupt_after_config(self):
        original_write=server_delete._write
        def interrupt(path,data,expected):
            if Path(path)==self.manager.state_path:
                raise KeyboardInterrupt('simulated process interruption')
            return original_write(path,data,expected)
        with mock.patch.object(server_delete,'_write',side_effect=interrupt):
            self.assertRaises(KeyboardInterrupt,self.delete)
        self.assertFalse(self.source.exists());self.assertTrue(self.service.journal.exists())

    def test_crash_recovery_restores_config_world_and_download(self):
        self.interrupt_after_config()
        self.assertTrue(self.recover())
        self.assert_preserved()
        self.assertFalse(self.recover())

    def test_unrelated_damaged_backup_does_not_block_recovery(self):
        self.interrupt_after_config()
        junk=self.backups/'unrelated-corrupt';junk.mkdir();(junk/'backup.json').write_text('corrupt','utf-8')
        self.assertTrue(self.recover());self.assert_preserved()

    def test_recovery_never_overwrites_a_new_source_or_manual_configuration(self):
        self.interrupt_after_config()
        current=self.config_path.read_bytes()
        self.config_path.write_text('{}','utf-8')
        self.assertRaises(ValueError,self.recover)
        self.config_path.write_bytes(current)
        self.source.mkdir();(self.source/'keep.txt').write_text('manual content','utf-8')
        self.assertRaises(ValueError,self.recover)
        self.assertEqual((self.source/'keep.txt').read_text(),'manual content')
        self.assertTrue(self.service.journal.exists())

    def test_interruption_after_complete_marker_is_recoverable(self):
        original_write=server_delete._write
        def interrupt(path,data,expected):
            if Path(path)==self.service.journal and data is None:
                raise KeyboardInterrupt('simulated interruption after commit')
            return original_write(path,data,expected)
        with mock.patch.object(server_delete,'_write',side_effect=interrupt):
            self.assertRaises(KeyboardInterrupt,self.delete)
        self.assertTrue(self.recover())
        self.assertTrue(self.source.is_dir())
        self.assertEqual(self.config_path.read_bytes(),self.original)
