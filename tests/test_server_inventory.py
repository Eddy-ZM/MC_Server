"""Read-only filesystem inventory tests; never execute Java or batch files."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import server_inventory as inventory
from pack_analysis import PackError


class InventoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mc-inventory-test-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)/'servers'
        self.root.mkdir()
        self.config = {'server_root':str(self.root), 'servers':[]}
        self.java = Path(self.temp.name)/'trusted-java.exe'
        self.java.write_bytes(b'not executed')
        self.java_patch = patch.object(inventory, 'select_java', return_value=self.java)
        self.select_java = self.java_patch.start()
        self.addCleanup(self.java_patch.stop)

    def server(self, name='Example_(25565)', port=25565, script='run.bat'):
        path = self.root/name
        path.mkdir(parents=True)
        (path/'server.properties').write_text(f'server-port={port}\nonline-mode=true\nenable-rcon=true\nrcon.port={port+20}\nrcon.password=fixture-secret-never-return\n')
        (path/script).write_text('@echo off\njava -jar server.jar nogui %*\n')
        with zipfile.ZipFile(path/'server.jar', 'w') as archive:
            archive.writestr('version.json', json.dumps({'id':'1.20.1'}))
            archive.writestr('META-INF/MANIFEST.MF', 'Main-Class: net.minecraft.server.Main\n')
        return path

    def discover(self):
        return inventory.discover_servers(self.config)

    def test_discovers_vanilla_without_executing_and_preserves_files(self):
        path = self.server()
        original = {p.relative_to(path):p.read_bytes() for p in path.rglob('*') if p.is_file()}
        result = self.discover()
        self.assertEqual(result['skipped'], [])
        entry = result['servers'][0]
        self.assertEqual(entry['name'], 'Example')
        self.assertEqual(entry['port'], 25565)
        self.assertEqual(entry['java_major'], 17)
        self.assertEqual(entry['args'], [])
        self.assertEqual(entry['script'], str(path/'run.bat'))
        self.assertRegex(entry['id'], r'^manual-[a-f0-9]{20}$')
        self.assertNotIn('fixture-secret', json.dumps(result))
        self.assertEqual({p.relative_to(path):p.read_bytes() for p in path.rglob('*') if p.is_file()}, original)

    def test_nested_wrapper_uses_top_level_name_and_candidate_cwd(self):
        path = self.server('Named_Pack_(25572)/wrapper/version/instance', 25572, 'start.bat')
        result = self.discover()
        self.assertEqual(len(result['servers']), 1)
        self.assertEqual(result['servers'][0]['cwd'], str(path))
        self.assertEqual(result['servers'][0]['name'], 'Named_Pack')

    def test_depth_five_project_not_discovered(self):
        self.server('One/Two/Three/Four/Five', 25572)
        self.assertEqual(self.discover()['servers'], [])

    def test_existing_cwd_is_case_insensitive_and_idempotent(self):
        path = self.server()
        first = self.discover()['servers'][0]
        self.assertEqual(self.discover()['servers'][0]['id'], first['id'])
        self.config['servers'] = [dict(first, cwd=str(path).upper())]
        self.assertEqual(self.discover(), {'servers':[], 'skipped':[]})

    def test_current_candidate_only_is_sent_to_analyzer(self):
        path = self.server('Pack/wrapper', 25565)
        original = inventory.analyze_pack
        with patch.object(inventory, 'analyze_pack', wraps=original) as analyze:
            self.discover()
            analyze.assert_called_once_with(path, path.name, 'server')

    def test_skips_backup_archive_diagnostics_and_upload_subtrees(self):
        for folder in ('diagnostics/test', 'backup-2026/test', 'archives/test', 'Pack/world/old', 'Pack/mods/old', 'jobs/abc', 'Pack/config/old'):
            self.server(folder)
        self.assertEqual(self.discover()['servers'], [])

    def test_custom_import_work_root_is_never_scanned(self):
        self.server('incoming/server')
        self.config['import_root'] = str(self.root/'incoming')
        result = self.discover()
        self.assertEqual(result['servers'], [])
        self.assertIn('上传工作目录', result['skipped'][0]['reason'])

    def test_unregistered_managed_import_is_not_run_as_owner(self):
        path = self.server()
        (path/'.isolated-server.json').write_text('{}')
        result = self.discover()
        self.assertEqual(result['servers'], [])
        self.assertIn('隔离导入', result['skipped'][0]['reason'])

    def test_bad_properties_missing_online_duplicate_port_and_size(self):
        path = self.server()
        for text in ('server-port=25565\n', 'server-port=25565\nonline-mode=maybe\n',
                     'server-port=25565\nserver-port=25566\nonline-mode=true\n',
                     'server-port=25565\nonline-mode=true\n'+'#'*(inventory.MAX_PROPERTIES+1)):
            with self.subTest(text_length=len(text)):
                (path/'server.properties').write_text(text)
                result = self.discover()
                self.assertEqual(result['servers'], [])
                self.assertEqual(len(result['skipped']), 1)

    def test_port_range_and_suffix_mismatch_are_rejected(self):
        path = self.server()
        for port in (0, 1023, 65516, 65535, 25566):
            (path/'server.properties').write_text(f'server-port={port}\nonline-mode=true\n')
            self.assertEqual(self.discover()['servers'], [])
        (path/'server.properties').write_text('server-port=25565\nonline-mode=true\n')
        self.assertEqual(len(self.discover()['servers']), 1)

    def test_shared_game_ports_are_all_discovered(self):
        self.server('First_(25566)', 25566)
        self.server('Second_(25566)', 25566)
        self.config['servers'] = [{'cwd':str(self.root/'known'), 'port':25566}]
        result = self.discover()
        self.assertEqual(len(result['servers']), 2)
        self.assertEqual(result['skipped'], [])

    def test_rcon_cross_collision_with_existing_or_new_game_port_is_rejected(self):
        self.server('Pack_(25585)', 25585)
        self.config['servers'] = [{'cwd':str(self.root/'known'), 'port':25565}]
        self.assertEqual(self.discover()['servers'], [])
        self.config['servers'] = []
        self.server('Other_(25565)', 25565)
        result = self.discover()
        self.assertEqual(result['servers'], [])
        self.assertEqual(len(result['skipped']), 2)

    def test_script_priority_and_case_insensitivity(self):
        path = self.server(script='Start.BAT')
        (path/'ServerStart.bat').write_text('java -jar server.jar nogui\n')
        (path/'run.bat').write_text('java -jar server.jar nogui\n')
        self.assertEqual(self.discover()['servers'][0]['script'], str(path/'run.bat'))
        (path/'run.bat').unlink()
        self.assertEqual(self.discover()['servers'][0]['script'], str(path/'ServerStart.bat'))

    def test_unique_chinese_bat_with_java_variable_is_discovered_read_only(self):
        path=self.server('刀剑异闻录/SST Server v2.2.3',25565,script='点击这里开服.bat')
        (path/'点击这里开服.bat').write_text('@echo off\nset "JAVA_EXE=C:\\trusted\\java.exe"\n"%JAVA_EXE%" @cs.txt @libraries/net/minecraftforge/forge/1.20.1-47.4.0/win_args.txt %*\nif not "%SST_NO_PAUSE%"=="1" pause\n','utf-8')
        (path/'server.jar').unlink();args=path/'libraries/net/minecraftforge/forge/1.20.1-47.4.0/win_args.txt';args.parent.mkdir(parents=True);args.write_text('net.minecraftforge.bootstrap.ForgeBootstrap\n')
        original={file.relative_to(path):file.read_bytes() for file in path.rglob('*') if file.is_file()}
        with patch.object(subprocess,'Popen',side_effect=AssertionError('Discovery must not launch processes')):
            result=self.discover()
        self.assertEqual(result['skipped'],[]);self.assertEqual(len(result['servers']),1)
        entry=result['servers'][0];self.assertEqual(entry['cwd'],str(path));self.assertEqual(entry['script'],str(path/'点击这里开服.bat'));self.assertEqual(entry['java_major'],17)
        self.assertEqual({file.relative_to(path):file.read_bytes() for file in path.rglob('*') if file.is_file()},original)
        self.config['servers']=[entry];self.assertEqual(self.discover()['servers'],[])

    def test_custom_launcher_ignores_helpers_but_refuses_ambiguous_java_entries(self):
        path=self.server(script='点击这里开服.bat')
        (path/'repair.bat').write_text('java -jar server.jar nogui\n')
        (path/'安装服务器.bat').write_text('java -jar server.jar --installServer\n')
        (path/'说明.bat').write_text('echo java -jar server.jar nogui\nrem java -jar server.jar nogui\n')
        self.assertEqual(self.discover()['servers'][0]['script'],str(path/'点击这里开服.bat'))
        (path/'另一个入口.bat').write_text('call java -jar server.jar nogui\n')
        result=self.discover();self.assertEqual(result['servers'],[]);self.assertIn('多个',result['skipped'][0]['reason'])
        (path/'run.bat').write_text('java -jar server.jar nogui\n')
        self.assertEqual(self.discover()['servers'][0]['script'],str(path/'run.bat'))

    def test_helper_or_echo_only_bats_are_not_selected_as_custom_launchers(self):
        path=self.server(script='repair.bat')
        (path/'echo-only.bat').write_text('@echo java -jar server.jar nogui\n')
        self.assertEqual(self.discover()['servers'],[])

    def test_nested_forge_neoforge_fabric_serverpack_metadata_selects_java(self):
        scenarios=(('Forge/serverpack',25565,'net/minecraftforge/forge/1.20.1-47.4.0',17),('Neo/wrapper/serverpack',25566,'net/neoforged/neoforge/21.1.200',21),('Fabric/serverpack',25567,None,17))
        for name,port,library,major in scenarios:
            path=self.server(name,port,script='开服.bat');(path/'server.jar').unlink()
            if library:
                args=path/'libraries'/library/'win_args.txt';args.parent.mkdir(parents=True);args.write_text('net.example.Main\n')
                (path/'开服.bat').write_text('java @libraries/'+library+'/win_args.txt nogui\n')
            else:
                (path/'fabric-server-mc.1.19.2-loader.0.16.9-launcher.1.0.1.jar').write_bytes(b'fixture-not-executed')
                (path/'开服.bat').write_text('java -jar fabric-server-mc.1.19.2-loader.0.16.9-launcher.1.0.1.jar nogui\n')
        result=self.discover();self.assertEqual(result['skipped'],[])
        self.assertEqual({entry['name']:entry['java_major'] for entry in result['servers']},{'Forge':17,'Neo':21,'Fabric':17})

    def test_no_script_or_unknown_metadata_is_skipped(self):
        path = self.server()
        (path/'run.bat').unlink()
        self.assertEqual(self.discover()['servers'], [])
        (path/'start.bat').write_text('echo No known runtime\n')
        (path/'server.jar').unlink()
        result = self.discover()
        self.assertEqual(result['servers'], [])
        self.assertTrue(result['skipped'])

    def test_missing_global_java_is_actionable_skip(self):
        self.server()
        self.select_java.side_effect = PackError('当前主机未安装此版本需要的 Java 17')
        result = self.discover()
        self.assertEqual(result['servers'], [])
        self.assertIn('Java 17', result['skipped'][0]['reason'])

    def test_bundled_java_release_preferred_over_global_runtime(self):
        path = self.server(script='start.bat')
        (path/'runtime'/'bin').mkdir(parents=True)
        java = path/'runtime'/'bin'/'java.exe'
        java.write_bytes(b'not executed')
        (path/'runtime'/'release').write_text('JAVA_VERSION="17.0.21"\n')
        (path/'start.bat').write_text('if not exist "runtime\\bin\\java.exe" exit /b 1\n"runtime\\bin\\java.exe" -jar server.jar nogui %*\n')
        result = self.discover()
        self.assertEqual(result['servers'][0]['java'], str(java))
        self.assertEqual(result['servers'][0]['java_major'], 17)
        self.select_java.assert_not_called()

    def test_older_script_java_is_rejected_without_silent_override(self):
        path = self.server()
        (path/'runtime'/'bin').mkdir(parents=True)
        (path/'runtime'/'bin'/'java.exe').write_bytes(b'not executed')
        (path/'runtime'/'release').write_text('JAVA_VERSION="1.8.0_513"\n')
        (path/'run.bat').write_text('"runtime\\bin\\java.exe" -jar server.jar nogui\n')
        result = self.discover()
        self.assertEqual(result['servers'], [])
        self.assertIn('低于', result['skipped'][0]['reason'])

    def test_explicit_minecraft_version_fallback_with_server_entry(self):
        path = self.server()
        (path/'server.jar').write_bytes(b'legacy fixture without version metadata')
        (path/'run.bat').write_text('set MINECRAFT_VERSION=1.12.2\njava -jar server.jar nogui\n')
        result = self.discover()
        self.assertEqual(result['servers'][0]['java_major'], 8)

    def junction(self, link, target):
        if os.name=='nt':
            result = subprocess.run(['cmd.exe', '/d', '/c', 'mklink', '/J', str(link), str(target)], capture_output=True)
            if result.returncode:
                self.skipTest('Directory junction fixture unavailable')
        else:
            link.symlink_to(target, target_is_directory=True)

    def test_junction_candidate_is_not_followed(self):
        external = Path(self.temp.name)/'external'
        external.mkdir()
        (external/'server.properties').write_text('server-port=25565\nonline-mode=true\n')
        self.junction(self.root/'Linked_(25565)', external)
        result = self.discover()
        self.assertEqual(result['servers'], [])
        self.assertIn('重解析', result['skipped'][0]['reason'])

    def test_metadata_junction_rejected_before_analyze_reads_external_mods(self):
        path = self.server()
        external = Path(self.temp.name)/'external'
        external.mkdir()
        self.junction(path/'mods', external)
        with patch.object(inventory, 'analyze_pack') as analyze:
            result = self.discover()
        analyze.assert_not_called()
        self.assertEqual(result['servers'], [])

    def test_missing_root_returns_safe_reason(self):
        result = inventory.discover_servers({'server_root':str(self.root/'missing')})
        self.assertEqual(result['servers'], [])
        self.assertTrue(result['skipped'])


if __name__=='__main__':
    unittest.main()
