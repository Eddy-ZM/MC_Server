"""Startup registration integration: policies, persistence and failure rollback."""
import json
from pathlib import Path
from unittest import mock
import unittest
import test_panel
import startup_inventory as inventory


class StartupInventoryTests(test_panel.Fixture):
    def setUp(self):
        super().setUp()
        self.path=self.root/'config.json'
        self.path.write_text(json.dumps(self.config),'utf-8')
        for existing in self.config['servers']:
            (Path(existing['cwd'])/'server.properties').write_bytes(b'rcon.password=fixture-private-value\r\n')
        self.cwd=self.root/'Manual_(25572)';self.cwd.mkdir()
        (self.cwd/'start.bat').write_text('@echo off\n','ascii')
        self.properties=self.cwd/'server.properties'
        self.raw=b'# keep me\r\nserver-port=25572\r\nonline-mode=false\r\nenable-rcon=false\r\nrcon.port=1\r\nmotd=unchanged\r\n'
        self.properties.write_bytes(self.raw)
        self.entry=dict(id='manual-fixture',name='Manual',port=25572,cwd=str(self.cwd),script=str(self.cwd/'start.bat'),java=str(self.java),args=[])
        self.report=self.root/'inventory-report.json'
        self.enterContext(mock.patch.object(inventory,'discover_servers',return_value={'servers':[self.entry],'skipped':[]}))

    def run_scan(self):
        return inventory.synchronize_inventory(self.manager,self.path,self.report)

    def test_registers_and_persists_without_launching_or_exposing_password(self):
        result=self.run_scan()
        self.assertIn('manual-fixture',self.manager.servers)
        self.assertEqual(json.loads(self.path.read_text())['servers'][-1],self.entry)
        text=self.properties.read_text()
        self.assertIn('online-mode=true',text);self.assertIn('enable-rcon=true',text)
        self.assertIn('rcon.port=25592',text);self.assertIn('motd=unchanged',text)
        self.assertIn('rcon.password=fixture-private-value',text)
        self.assertIn('white-list=true',text);self.assertIn('enforce-whitelist=true',text)
        self.assertIn('op-permission-level=4',text)
        self.assertNotIn('fixture-private-value',json.dumps(result))
        self.assertNotIn('fixture-private-value',self.report.read_text())
        self.popen.assert_not_called()
        backups=list((self.root/'backups').rglob('server.properties'))
        self.assertEqual(len(backups),1);self.assertEqual(backups[0].read_bytes(),self.raw)

    def test_registration_error_restores_original_properties_and_config(self):
        original=self.path.read_bytes()
        with mock.patch.object(self.manager,'add_server',side_effect=OSError('fixture failure')):
            result=self.run_scan()
        self.assertFalse(result['added']);self.assertEqual(len(result['skipped']),1)
        self.assertEqual(self.properties.read_bytes(),self.raw)
        self.assertEqual(self.path.read_bytes(),original)
        self.assertNotIn('manual-fixture',self.manager.servers)

    def test_missing_fleet_password_fails_before_editing(self):
        for existing in self.config['servers']:
            (Path(existing['cwd'])/'server.properties').write_text('online-mode=true\n')
        self.assertFalse(self.run_scan()['added'])
        self.assertEqual(self.properties.read_bytes(),self.raw)

    def test_shared_game_port_is_registered_and_launcher_still_interlocks(self):
        self.entry['port']=25566
        self.run_scan()
        self.assertIn('manual-fixture',self.manager.servers)
        with mock.patch('external.process_rows',return_value=[]):
            self.assertEqual(self.manager.launch('first')[0],202)
            self.assertEqual(self.manager.launch('manual-fixture')[0],409)
        self.popen.assert_called_once()

    def test_game_rcon_cross_collision_does_not_edit_properties(self):
        self.entry['port']=25586
        result=self.run_scan()
        self.assertFalse(result['added']);self.assertEqual(self.properties.read_bytes(),self.raw)

    def test_repeated_policy_write_is_idempotent_and_collapses_duplicate_keys(self):
        values={'online-mode':b'true','rcon.port':b'25592'}
        source=b'online-mode=false\r\nonline-mode=false\r\nmotd=unchanged\r\n'
        changed=inventory.set_properties(source,values)
        self.assertEqual(changed.count(b'online-mode='),1)
        self.assertEqual(inventory.set_properties(changed,values),changed)

    def test_existing_inventory_repeated_scan_does_not_duplicate(self):
        self.run_scan()
        with mock.patch.object(inventory,'discover_servers',return_value={'servers':[],'skipped':[]}):
            result=self.run_scan()
        self.assertFalse(result['added'])
        self.assertEqual(len(json.loads(self.path.read_text())['servers']),3)
        self.popen.assert_not_called()


if __name__=='__main__':unittest.main()
