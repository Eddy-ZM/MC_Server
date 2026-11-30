"""Temporary files and fake Popen only; never starts a Minecraft process."""
import copy
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
import zipfile
from unittest import mock

import gateway_instances as instances
from world_store import WorldStore


class GatewayInstanceTests(unittest.TestCase):
    def setUp(self):
        self.temp=self.enterContext(tempfile.TemporaryDirectory(prefix='mc-gateway-instances-'))
        self.root=Path(self.temp).resolve();self.source=self.root/'Original Pack';self.source.mkdir()
        self.target=self.root/'gateways'/'first'
        self.java=self.root/'jdk'/'bin'/'java.exe';self.java.parent.mkdir(parents=True);self.java.write_bytes(b'fake-java')
        self.entry={'id':'first','name':'Example Pack','port':25565,'cwd':str(self.source),
                    'script':str(self.source/'run.bat'),'java':str(self.java),'args':[]}
        (self.source/'run.bat').write_text('never execute this fixture','utf-8')
        (self.source/'server.properties').write_text('# original\nonline-mode=true\nserver-port=25565\nlevel-name=world\nwhite-list=true\nrcon.password=old-private-password\n','utf-8')
        (self.source/'eula.txt').write_text('eula=true','ascii')
        (self.source/'mods').mkdir();(self.source/'mods'/'content.jar').write_bytes(b'original-mod')
        (self.source/'config').mkdir();(self.source/'config'/'pack.toml').write_text('important=true','utf-8')
        lib=self.source/'libraries/net/neoforged/neoforge/21.1.264';lib.mkdir(parents=True)
        (lib/'win_args.txt').write_text('net.neoforged.fml.startup.Server\n--fml.neoForgeVersion 21.1.264\n--fml.mcVersion 1.21.1\n','utf-8')
        (lib/'runtime.jar').write_bytes(b'fake-runtime')
        for name in ('world','First_world_backup'):
            world=self.source/name;world.mkdir();(world/'level.dat').write_bytes(('saved '+name).encode())
            (world/'empty-dimension').mkdir()
            (world/'playerdata').mkdir();(world/'playerdata'/'12345678-1234-4234-8234-123456789abc.dat').write_bytes(b'player-state')
        (self.source/'usercache.json').write_text(json.dumps([{'uuid':'12345678-1234-4234-8234-123456789abc','name':'ExamplePlayer'}]),'utf-8')
        self.snapshot=WorldStore(self.entry).snapshot()
        bridge=self.root/'bridge.jar';bridge.write_bytes(b'approved-component-fixture')
        self.components={'adapter_id':'neoforge-modern','forwarding':'modern','forwarding_secret':'a'*64,
            'backend_mods':[{'path':str(bridge),'filename':'bridge.jar','sha256':hashlib.sha256(bridge.read_bytes()).hexdigest()}],
            'backend_files':{'forwarding.secret':'a'*64+'\n'},'disabled_mods':[],
            'facts':{'minecraft':'1.21.1','loader':'neoforge','loader_version':'21.1.264','java_major':21}}
        self.ports={'lobby':32000,'worlds':{'1':32001,'2':32002},'reserved':[25565,25585]}
        self.original=self.snapshot_files(self.source)

    def snapshot_files(self,root):
        return {path.relative_to(root).as_posix():hashlib.sha256(path.read_bytes()).hexdigest()
                for path in root.rglob('*') if path.is_file()}

    def prepare(self,**kwargs):
        return instances.prepare_group(self.entry,self.snapshot,self.target,self.components,self.ports,guard=kwargs.get('guard',lambda:True))

    def test_copy_worlds_preserves_original_and_authentication(self):
        manifest=self.prepare()
        self.assertEqual(self.snapshot_files(self.source),self.original)
        self.assertEqual(set(manifest['instances']),{'lobby','1','2'})
        self.assertEqual((self.target/'instances/world-1/world/level.dat').read_bytes(),b'saved world')
        self.assertEqual((self.target/'instances/world-2/world/level.dat').read_bytes(),b'saved First_world_backup')
        self.assertTrue((self.target/'instances/world-1/world/empty-dimension').is_dir())
        self.assertFalse((self.target/'instances/lobby/world/level.dat').exists())
        self.assertFalse((self.target/'base-runtime/world').exists())
        for instance in manifest['instances'].values():
            props=instances.property_values((Path(instance['cwd'])/'server.properties').read_bytes())
            self.assertEqual(props['server-ip'],'127.0.0.1');self.assertEqual(props['online-mode'],'false')
            self.assertEqual(int(props['rcon.port']),instance['port']+20)
            self.assertNotEqual(props['rcon.password'],'old-private-password')
            self.assertEqual((Path(instance['cwd'])/'forwarding.secret').read_text(),'a'*64+'\n')
        self.assertEqual(instances.property_values((self.source/'server.properties').read_bytes())['online-mode'],'true')
        lobby=instances.property_values((self.target/'instances/lobby/server.properties').read_bytes())
        self.assertEqual(lobby['gamemode'],'spectator');self.assertEqual(lobby['difficulty'],'peaceful')
        self.assertEqual(lobby['view-distance'],'2');self.assertEqual(lobby['allow-flight'],'true')
        catalog=WorldStore(manifest['catalog_entry']).snapshot()
        self.assertEqual([world['id'] for world in catalog['worlds']],['1','2'])
        self.assertEqual(catalog['worlds'][0]['participants'][0]['name'],'ExamplePlayer')

    def test_idempotent_prepare_never_replaces_existing_world_progress(self):
        first=self.prepare();world=self.target/'instances/world-1/world/level.dat';world.write_bytes(b'new-player-progress')
        second=self.prepare()
        self.assertEqual(first,second);self.assertEqual(world.read_bytes(),b'new-player-progress')

    def test_changed_original_refuses_prepare_over_existing_copy(self):
        self.prepare();(self.source/'world/level.dat').write_bytes(b'later-original-progress')
        self.assertRaises(instances.InstanceError,self.prepare)
        self.assertEqual((self.target/'instances/world-1/world/level.dat').read_bytes(),b'saved world')

    def test_source_matches_detects_new_original_world_and_config_progress(self):
        manifest=self.prepare()
        self.assertTrue(instances.source_matches(manifest,self.entry))
        (self.source/'world/level.dat').write_bytes(b'new original progress')
        self.assertFalse(instances.source_matches(manifest,self.entry))

    def test_source_content_change_is_detected_even_with_preserved_timestamp(self):
        manifest=self.prepare();world=self.source/'world/level.dat';info=world.stat()
        original=world.read_bytes();world.write_bytes(b'X'*len(original))
        os.utime(world,ns=(info.st_atime_ns,info.st_mtime_ns))
        self.assertFalse(instances.source_matches(manifest,self.entry))
        (self.source/'world/level.dat').write_bytes(b'saved world')
        # Rewriting a world still constitutes a changed original snapshot.
        self.assertFalse(instances.source_matches(manifest,self.entry))

    def test_no_hardlink_sharing(self):
        self.prepare();copy=self.target/'instances/world-1/mods/content.jar'
        copy.write_bytes(b'instance-change')
        self.assertEqual((self.source/'mods/content.jar').read_bytes(),b'original-mod')
        self.assertEqual((self.target/'base-runtime/mods/content.jar').read_bytes(),b'original-mod')
        self.assertEqual((self.target/'instances/world-2/mods/content.jar').read_bytes(),b'original-mod')

    def test_port_collisions_include_rcon_and_reserved_ports(self):
        for bad in (32020,25565,65516,True):
            self.ports['worlds']['1']=bad
            self.assertRaises(instances.InstanceError,self.prepare)
        self.assertFalse(self.target.exists())

    def test_managed_import_never_falls_back_to_host_java(self):
        self.entry['managed']=True
        self.assertRaises(instances.InstanceError,self.prepare)
        self.assertFalse(self.target.exists())

    def test_pending_or_changed_snapshot_refuses(self):
        self.snapshot['worlds'][0]['name']='untrusted stale name'
        self.assertRaises(instances.InstanceError,self.prepare)
        self.assertFalse(self.target.exists())

    def test_forwarding_requires_secret_and_verified_bridge(self):
        self.components['backend_files']={}
        self.assertRaises(instances.InstanceError,self.prepare)
        self.components['backend_files']={'forwarding.secret':'a'*64}
        self.components['backend_mods'][0]['sha256']='0'*64
        self.assertRaises(instances.InstanceError,self.prepare)

    def test_component_file_escape_and_source_destination_overlap_refuse(self):
        self.components['backend_files']={'../escape':'a'*64}
        self.assertRaises(instances.InstanceError,self.prepare)
        self.components['backend_files']={'forwarding.secret':'a'*64}
        self.target=self.source/'nested-group'
        self.assertRaises(instances.InstanceError,self.prepare)

    def test_guard_prevents_prepare_and_publication(self):
        self.assertRaises(instances.InstanceError,self.prepare,guard=lambda:False)
        with mock.patch.object(self,'target',self.root/'late-gateway'):
            guard=mock.Mock(side_effect=[True,False])
            self.assertRaises(instances.InstanceError,self.prepare,guard=guard)
            self.assertFalse(self.target.exists())
        self.assertEqual(self.snapshot_files(self.source),self.original)

    def test_space_failure_leaves_original_intact(self):
        with mock.patch.object(instances.shutil,'disk_usage',return_value=mock.Mock(free=0)):
            self.assertRaises(instances.InstanceError,self.prepare)
        self.assertEqual(self.snapshot_files(self.source),self.original)

    def test_disabled_component_only_changes_copies(self):
        self.components['disabled_mods']=['content.jar']
        self.prepare()
        self.assertTrue((self.source/'mods/content.jar').exists())
        self.assertFalse((self.target/'instances/world-1/mods/content.jar').exists())

    def test_pack_specific_runtime_data_is_preserved_without_backup_folders(self):
        for folder in ('showdown','pixelmon','tacz','imcScripts','mod_data'):
            (self.source/folder).mkdir();(self.source/folder/'important.txt').write_text(folder,'utf-8')
        (self.source/'config-backups').mkdir();(self.source/'config-backups'/'old.txt').write_text('not runtime','utf-8')
        self.prepare()
        for folder in ('showdown','pixelmon','tacz','imcScripts','mod_data'):
            self.assertEqual((self.target/'instances/world-1'/folder/'important.txt').read_text(),folder)
        self.assertFalse((self.target/'instances/world-1/config-backups').exists())

    def test_symlink_or_reparse_source_is_never_followed(self):
        outside=self.root/'outside';outside.write_text('private','utf-8');link=self.source/'mods'/'link.jar'
        try:link.symlink_to(outside)
        except OSError:self.skipTest('symlink privilege unavailable')
        self.assertRaises(instances.InstanceError,self.prepare)
        self.assertEqual(outside.read_text(),'private')

    def test_runtime_entry_world_override_refuses(self):
        args=self.source/'libraries/net/neoforged/neoforge/21.1.264/win_args.txt'
        args.write_text('--world ../../original\n','utf-8')
        self.assertRaises(instances.InstanceError,self.prepare)

    def test_owner_configured_java_alias_is_frozen_to_canonical_runtime(self):
        alias=self.root/'jdk-alias'
        try:alias.symlink_to(self.root/'jdk',target_is_directory=True)
        except OSError:self.skipTest('symlink privilege unavailable')
        self.entry['java']=str(alias/'bin/java.exe')
        plan=instances.detect_launch_plan(self.entry,self.components['facts'])
        self.assertEqual(plan['java'],str(self.java))

    def test_large_signed_forge_manifest_uses_only_main_section(self):
        jar=self.source/'forge-1.12.2-14.23.5.2860.jar'
        text='Manifest-Version: 1.0\r\nMain-Class: net.minecraftforge.fml.relauncher.ServerLaunchWrapper\r\n\r\n'
        text+=('Name: net/example/LongClass.class\r\nSHA-256-Digest: '+('X'*44)+'\r\n\r\n')*3000
        with zipfile.ZipFile(jar,'w') as archive:archive.writestr('META-INF/MANIFEST.MF',text)
        facts={'minecraft':'1.12.2','loader':'forge','loader_version':'14.23.5.2860'}
        self.assertEqual(instances.detect_launch_plan(self.entry,facts)['args'],['-jar',jar.name])

    def test_old_forge_mc_suffix_is_explicitly_recognized(self):
        jar=self.source/'forge-1.7.10-10.13.4.1448-1.7.10-universal.jar'
        with zipfile.ZipFile(jar,'w') as archive:
            archive.writestr('META-INF/MANIFEST.MF','Manifest-Version: 1.0\nMain-Class: cpw.mods.fml.ServerLaunchWrapper\n\n')
        facts={'minecraft':'1.7.10','loader':'forge','loader_version':'10.13.4.1448'}
        self.assertEqual(instances.detect_launch_plan(self.entry,facts)['args'],['-jar',jar.name])

    def test_launch_uses_only_fixed_java_and_no_shell_or_source_bat(self):
        manifest=self.prepare();spawn=mock.Mock();spawn.return_value=mock.Mock(pid=1234)
        with mock.patch.dict(os.environ,{'JAVA_TOOL_OPTIONS':'injected','CLASSPATH':'injected'}):
            child=instances.launch_instance(manifest,'1',popen=spawn)
        self.assertEqual(child.pid,1234)
        command=spawn.call_args.args[0]
        self.assertEqual(command[0],str(self.java));self.assertNotIn(str(self.source/'run.bat'),command)
        self.assertNotIn('shell',spawn.call_args.kwargs)
        self.assertNotIn('JAVA_TOOL_OPTIONS',spawn.call_args.kwargs['env'])
        self.assertEqual(spawn.call_args.kwargs['stdin'],instances.subprocess.PIPE)

    def test_mutated_auth_or_runtime_blocks_start(self):
        manifest=self.prepare();props=self.target/'instances/world-1/server.properties'
        original=props.read_bytes();props.write_bytes(original.replace(b'127.0.0.1',b'0.0.0.0'))
        self.assertRaises(instances.InstanceError,instances.launch_instance,manifest,'1',popen=mock.Mock())
        props.write_bytes(original)
        (self.target/'instances/world-1/mods/bridge.jar').write_bytes(b'tampered')
        self.assertRaises(instances.InstanceError,instances.launch_instance,manifest,'1',popen=mock.Mock())

    def test_new_world_sync_preserves_ids_and_uses_immutable_runtime(self):
        manifest=self.prepare();store=WorldStore(manifest['catalog_entry']);store.create('Third World')
        (self.source/'mods/content.jar').write_bytes(b'changed original after prepare')
        synced=instances.sync_group(manifest,guard=lambda:True,ports={'worlds':{'3':32100}})
        self.assertIn('3',synced['instances'])
        self.assertEqual((self.target/'instances/world-3/mods/content.jar').read_bytes(),b'original-mod')
        snapshot=store.snapshot();self.assertEqual(snapshot['current_id'],'3')
        self.assertEqual([world['id'] for world in snapshot['worlds']],['1','2','3'])
        self.assertEqual((self.target/'instances/world-1/world/level.dat').read_bytes(),b'saved world')
        self.assertEqual(len(list((self.target/'gateway-imported-worlds').iterdir())),1)

    def test_deleted_catalog_id_is_not_launchable_after_sync(self):
        manifest=self.prepare();store=WorldStore(manifest['catalog_entry'])
        backup=self.root/'world-backups';store.delete('2',backup_root=backup,server_root=self.root/'gateways',guard=lambda:True)
        synced=instances.sync_group(manifest,guard=lambda:True)
        self.assertNotIn('2',synced['instances'])
        self.assertRaises(instances.InstanceError,instances.launch_instance,synced,'2',popen=mock.Mock())

    def test_new_world_sync_guard_and_missing_ports_never_drop_world(self):
        manifest=self.prepare();store=WorldStore(manifest['catalog_entry']);store.create('Third')
        self.assertRaises(instances.InstanceError,instances.sync_group,manifest,guard=lambda:False,ports={'3':32100})
        self.assertRaises(instances.InstanceError,instances.sync_group,manifest,guard=lambda:True)
        self.assertEqual(len(store.snapshot()['worlds']),3)

    def test_new_world_sync_rolls_back_metadata_failure_without_losing_original(self):
        manifest=self.prepare();store=WorldStore(manifest['catalog_entry']);store.create('Third')
        before=store.meta.read_bytes();properties=store.properties.read_bytes();original_replace=instances._replace;failed=False
        def fail_once(path,raw,expected):
            nonlocal failed
            if Path(path)==store.meta and not failed:
                failed=True;raise PermissionError('fixture metadata failure')
            return original_replace(path,raw,expected)
        with mock.patch.object(instances,'_replace',side_effect=fail_once):
            self.assertRaises(PermissionError,instances.sync_group,manifest,guard=lambda:True,ports={'3':32100})
        self.assertEqual(store.meta.read_bytes(),before);self.assertEqual(store.properties.read_bytes(),properties)
        self.assertEqual(len(store.snapshot()['worlds']),3)
        self.assertFalse((self.target/'.gateway-sync-pending.json').exists())
        self.assertEqual(instances.load_manifest(self.target)['instances'].keys(),manifest['instances'].keys())

    def test_interrupted_sync_requires_stopped_recovery_and_preserves_new_world(self):
        manifest=self.prepare();store=WorldStore(manifest['catalog_entry']);store.create('Third')
        before=store.meta.read_bytes();original_replace=instances._replace
        def interrupt(path,raw,expected):
            if Path(path)==store.meta:raise KeyboardInterrupt('fixture interrupted synchronization')
            return original_replace(path,raw,expected)
        with mock.patch.object(instances,'_replace',side_effect=interrupt):
            self.assertRaises(KeyboardInterrupt,instances.sync_group,manifest,guard=lambda:True,ports={'3':32100})
        self.assertTrue((self.target/'.gateway-sync-pending.json').exists())
        self.assertRaises(instances.InstanceError,instances.load_manifest,self.target)
        self.assertRaises(instances.InstanceError,instances.recover_group_sync,self.target,lambda:False)
        self.assertTrue(instances.recover_group_sync(self.target,lambda:True))
        self.assertEqual(store.meta.read_bytes(),before);self.assertEqual(len(store.snapshot()['worlds']),3)
        self.assertFalse((self.target/'.gateway-sync-pending.json').exists())

    def test_changed_base_runtime_cannot_be_used_for_new_world(self):
        manifest=self.prepare();store=WorldStore(manifest['catalog_entry']);store.create('Third')
        (self.target/'base-runtime/mods/content.jar').write_bytes(b'changed base')
        self.assertRaises(instances.InstanceError,instances.sync_group,manifest,guard=lambda:True,ports={'3':32100})
        self.assertEqual(len(store.snapshot()['worlds']),3)

    def test_source_worldstore_marker_is_copied_safely(self):
        store=WorldStore(self.entry);self.snapshot=store.create('New original world')
        self.ports['worlds']['3']=32100
        manifest=self.prepare()
        self.assertTrue((self.target/'instances/world-3/world/.panel-world-origin').is_file())
        self.assertEqual(len(WorldStore(manifest['catalog_entry']).snapshot()['worlds']),3)

    def test_original_bat_is_not_copied_into_instances(self):
        manifest=self.prepare()
        self.assertFalse((self.target/'instances/world-1/run.bat').exists())
        self.assertTrue((self.target/'run.bat').is_file())
        self.assertIn(b'exit /b 1',(self.target/'run.bat').read_bytes())

    def test_graceful_stop_requires_zero_and_verifiable_count(self):
        manifest=self.prepare();instance=manifest['instances']['1'];transport=mock.Mock(return_value=['There are 1 of a max of 20 players online'])
        from rcon_shutdown import PlayersOnlineError
        self.assertRaises(PlayersOnlineError,instances.graceful_stop,instance,lambda:True,transport=transport)
        self.assertEqual(transport.call_count,1)
        transport.reset_mock();transport.return_value=['unknown output']
        self.assertRaises(instances.InstanceError,instances.graceful_stop,instance,lambda:True,transport=transport)
        transport.side_effect=[['There are 0 of a max of 20 players online'],['Saved']]
        self.assertEqual(instances.graceful_stop(instance,lambda:True,transport=transport),['Saved'])
        self.assertEqual(transport.call_args.args[1],['save-all','stop'])

    def test_stop_guard_failure_sends_no_commands(self):
        manifest=self.prepare();transport=mock.Mock()
        self.assertRaises(instances.InstanceError,instances.graceful_stop,manifest['instances']['1'],lambda:False,transport=transport)
        transport.assert_not_called()


if __name__=='__main__':unittest.main()
