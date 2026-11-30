"""Device binding tests use synthetic identities and isolated temporary storage."""
import hashlib
import copy
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

import device_binding as binding


class DeviceBindingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mc-device-test-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.path = self.root/'private'/'devices.json'
        self.store = binding.DeviceBindings(self.path)
        self.user = {'id':'a'*32,'username':'FirstPlayer'}
        self.other = {'id':'b'*32,'username':'OtherPlayer'}
        self.device = {'key':'tailscale:stable-device-one',
                       'tailscale':{'node_id':'stable-device-one','hostname':'test-machine','os':'windows','ip':'100.64.0.1'},
                       'browser':{'ua':'Synthetic browser','platform':'Win32','language':'zh-CN','timezone':'Europe/London',
                                  'screen_width':1920,'screen_height':1080,'color_depth':24,'hardware_concurrency':8,
                                  'device_memory':8,'max_touch_points':0}}

    def records(self):
        return json.loads(self.path.read_text('utf-8'))['bindings']

    def another_device(self,number):
        device = copy.deepcopy(self.device)
        device['key'] = 'tailscale:stable-device-'+str(number)
        device['tailscale']['node_id'] = 'stable-device-'+str(number)
        return device

    def make_legacy(self):
        legacy = {}
        for record in self.records().values():
            record = copy.deepcopy(record)
            device_id = record.pop('device_id')
            legacy[device_id] = record
        self.path.write_text(json.dumps({'version':1,'bindings':legacy}),encoding='utf-8')
        return self.path.read_bytes()

    def test_first_bind_uses_stable_key_hash_and_private_whitelist_metadata(self):
        self.device['browser']['arbitrary_private_field'] = 'not saved'
        self.device['tailscale']['unexpected'] = 'not saved'
        self.device['unknown'] = 'not saved'
        with patch.object(binding.time,'time',return_value=100):
            self.assertIsNone(self.store.bind(self.user,self.device))
        device_id = hashlib.sha256(self.device['key'].encode()).hexdigest()
        key = hashlib.sha256((device_id+':'+self.user['id']).encode()).hexdigest()
        self.assertEqual(list(self.records()),[key])
        record = self.records()[key]
        self.assertEqual(record['device_id'],device_id)
        self.assertEqual(json.loads(self.path.read_text('utf-8'))['version'],2)
        self.assertEqual(record['user_id'],self.user['id'])
        self.assertEqual(record['username'],'FirstPlayer')
        self.assertEqual(record['first_seen'],100)
        self.assertEqual(record['last_seen'],100)
        self.assertNotIn('not saved',self.path.read_text('utf-8'))
        self.assertNotIn('key',record['first_device'])

    def test_same_account_updates_latest_and_retains_first_information(self):
        with patch.object(binding.time,'time',return_value=100):self.store.bind(self.user,self.device)
        first = next(iter(self.records().values()))
        self.device['browser']['ua'] = 'New synthetic browser'
        self.device['tailscale']['ip'] = '100.64.0.2'
        with patch.object(binding.time,'time',return_value=200):self.store.bind(self.user,self.device)
        after = next(iter(self.records().values()))
        self.assertEqual(after['first_device'],first['first_device'])
        self.assertEqual(after['first_seen'],100)
        self.assertEqual(after['last_seen'],200)
        self.assertEqual(after['last_device']['tailscale']['ip'],'100.64.0.2')
        self.assertEqual(after['last_device']['browser']['ua'],'New synthetic browser')

    def test_other_account_conflict_has_exact_generic_message_and_no_mutation(self):
        self.store.bind(self.user,self.device)
        before = self.path.read_bytes()
        with self.assertRaises(binding.DeviceBoundError) as caught:
            self.store.bind(self.other,self.device)
        self.assertEqual(str(caught.exception),binding.CONFLICT_MESSAGE)
        self.assertNotIn(self.user['username'],str(caught.exception))
        self.assertEqual(self.path.read_bytes(),before)

    def test_deleted_and_recreated_same_username_cannot_reclaim_device(self):
        self.store.bind(self.user,self.device)
        recreated = dict(self.user,id='c'*32)
        with self.assertRaises(binding.DeviceBoundError):
            binding.DeviceBindings(self.path).bind(recreated,self.device)

    def test_same_user_id_survives_case_or_display_name_change(self):
        self.store.bind(self.user,self.device)
        renamed = dict(self.user,username='RenamedPlayer')
        self.store.bind(renamed,self.device)
        self.assertEqual(next(iter(self.records().values()))['username'],'FirstPlayer')

    def test_exempt_names_record_shared_devices_without_overwriting_normal_owner(self):
        self.store.bind(self.user,self.device)
        original = next(iter(self.records().values()))
        for name,account_id in (('aDmIn','d'*32),('eDwArDmU','e'*32)):
            self.store.bind({'id':account_id,'username':name},self.device)
        self.assertEqual(len(self.records()),3)
        preserved = next(record for record in self.records().values() if record['user_id']==self.user['id'])
        self.assertEqual(preserved,original)
        with self.assertRaises(binding.DeviceBoundError):self.store.bind(self.other,self.device)

    def test_all_accounts_including_exempt_fail_closed_for_broken_store(self):
        self.path.parent.mkdir()
        self.path.write_bytes(b'{bad private storage')
        before = self.path.read_bytes()
        for user in (self.user,{'id':'d'*32,'username':'Admin'},{'id':'e'*32,'username':'EdwardMu'}):
            with self.assertRaisesRegex(ValueError,binding.STORAGE_MESSAGE):self.store.bind(user,self.device)
        self.assertEqual(self.path.read_bytes(),before)

    def test_ip_change_uses_same_key_and_same_ip_other_stable_device_is_distinct(self):
        self.store.bind(self.user,self.device)
        self.device['tailscale']['ip'] = '100.64.0.9'
        with self.assertRaises(binding.DeviceBoundError):self.store.bind(self.other,self.device)
        self.device['key'] = 'tailscale:stable-device-two'
        self.device['tailscale']['node_id'] = 'stable-device-two'
        self.store.bind(self.other,self.device)
        self.assertEqual(len(self.records()),2)

    def test_raw_ip_or_ambiguous_device_keys_are_rejected(self):
        for key in ('100.64.0.1','tailscale:100.64.0.1','tailscale:fd7a:115c:a1e0::1','browser:abc','tailscale:','tailscale:a/b','tailscale:'+'a'*161):
            with self.subTest(key=key),self.assertRaises(ValueError):
                self.store.bind(self.user,dict(self.device,key=key))
        self.assertFalse(self.path.exists())

    def test_metadata_bounds_types_and_ip_validation(self):
        variants = [dict(self.device,browser={'ua':'x'*2049}),dict(self.device,browser={'screen_width':True}),
                    dict(self.device,browser={'device_memory':float('nan')}),dict(self.device,browser={'max_touch_points':1025}),
                    dict(self.device,browser={'hardware_concurrency':10**1000}),
                    dict(self.device,browser={'timezone':'bad\nvalue'}),dict(self.device,tailscale={'node_id':'valid','ip':'not-an-ip'}),
                    dict(self.device,tailscale={'node_id':False}),dict(self.device,tailscale=[])]
        for device in variants:
            with self.subTest(device_fields=list(device)),self.assertRaises(ValueError):self.store.bind(self.user,device)
        self.assertFalse(self.path.exists())

    def test_numeric_node_id_and_fractional_device_memory_are_allowed(self):
        self.device['tailscale']['node_id'] = 123456
        self.device['browser']['device_memory'] = 0.5
        self.store.bind(self.user,self.device)
        record = next(iter(self.records().values()))
        self.assertEqual(record['first_device']['tailscale']['node_id'],'123456')
        self.assertEqual(record['first_device']['browser']['device_memory'],0.5)

    def test_root_ui_schema_boundary_values_and_absent_browser_are_accepted(self):
        self.device['browser'] = dict(binding._BROWSER_NUMBERS)
        self.device['browser'].update(platform='p'*80,language='l'*40,timezone='t'*80,ua='u'*512)
        self.store.bind(self.user,self.device)
        del self.device['browser']
        self.store.bind(self.user,self.device)
        self.assertEqual(next(iter(self.records().values()))['last_device']['browser'],{})

    def test_atomic_replace_failure_preserves_first_and_latest_data(self):
        self.store.bind(self.user,self.device)
        before = self.path.read_bytes()
        self.device['browser']['ua'] = 'Unsaved change'
        with patch.object(binding.os,'replace',side_effect=OSError('fixture error')):
            with self.assertRaisesRegex(ValueError,binding.STORAGE_MESSAGE):self.store.bind(self.user,self.device)
        self.assertEqual(self.path.read_bytes(),before)
        self.assertEqual(list(self.path.parent.glob('*.tmp')),[])
        self.store.bind(self.user,self.device)
        self.assertEqual(next(iter(self.records().values()))['last_device']['browser']['ua'],'Unsaved change')

    def test_clock_rollback_cannot_move_last_seen_backwards(self):
        with patch.object(binding.time,'time',return_value=200):self.store.bind(self.user,self.device)
        with patch.object(binding.time,'time',return_value=100):self.store.bind(self.user,self.device)
        record = next(iter(self.records().values()))
        self.assertEqual((record['first_seen'],record['last_seen']),(200,200))

    def test_record_and_storage_size_limits_fail_closed(self):
        self.store.bind(self.user,self.device)
        before = self.path.read_bytes()
        other_device = dict(self.device,key='tailscale:other-device')
        with patch.object(binding,'MAX_BINDINGS',1):
            with self.assertRaises(ValueError):self.store.bind(self.user,other_device)
            self.store.bind(self.user,self.device)
        self.path.write_bytes(before)
        with patch.object(binding,'MAX_FILE_BYTES',len(before)-1):
            with self.assertRaises(ValueError):self.store.bind(self.user,self.device)
        self.assertEqual(self.path.read_bytes(),before)

    def test_duplicate_json_keys_or_invalid_records_are_not_overwritten(self):
        self.path.parent.mkdir()
        for raw in (b'{"version":1,"version":1,"bindings":{}}',b'{"version":1,"bindings":{"bad":{}}}',b'{"version":3,"bindings":{}}'):
            self.path.write_bytes(raw)
            with self.assertRaisesRegex(ValueError,binding.STORAGE_MESSAGE):self.store.bind(self.user,self.device)
            self.assertEqual(self.path.read_bytes(),raw)

    def test_two_store_instances_race_for_one_device_have_exactly_one_winner(self):
        barrier = threading.Barrier(2)
        results = []
        def attempt(user):
            store = binding.DeviceBindings(self.path)
            barrier.wait(timeout=5)
            try:
                store.bind(user,self.device)
                results.append(user['id'])
            except binding.DeviceBoundError:
                results.append(None)
        threads = [threading.Thread(target=attempt,args=(user,)) for user in (self.user,self.other)]
        for thread in threads:thread.start()
        for thread in threads:thread.join(timeout=10)
        self.assertEqual(len(results),2)
        self.assertEqual(sum(value is not None for value in results),1)
        self.assertIn(next(iter(self.records().values()))['user_id'],results)

    def test_hardlinked_store_cannot_be_read_or_overwritten(self):
        self.store.bind(self.user,self.device)
        os.link(self.path,self.root/'another-link.json')
        before = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError,binding.STORAGE_MESSAGE):self.store.bind(self.user,self.device)
        self.assertEqual(self.path.read_bytes(),before)

    def test_parent_junction_cannot_redirect_store(self):
        external = self.root/'external'
        external.mkdir()
        link = self.root/'redirected'
        if os.name=='nt':
            result = subprocess.run(['cmd.exe','/d','/c','mklink','/J',str(link),str(external)],capture_output=True)
            if result.returncode:self.skipTest('Junction fixture unavailable')
        else:link.symlink_to(external,target_is_directory=True)
        with self.assertRaisesRegex(ValueError,binding.STORAGE_MESSAGE):
            binding.DeviceBindings(link/'devices.json').bind(self.user,self.device)
        self.assertEqual(list(external.iterdir()),[])

    def test_every_account_including_exempt_is_limited_to_two_stable_nodes(self):
        for name in ('FirstPlayer','ADMIN','EdwardMu'):
            with self.subTest(name=name):
                store = binding.DeviceBindings(self.root/(name+'-two.json'))
                user = dict(self.user,username=name)
                store.bind(user,self.device)
                store.bind(user,self.another_device(2))
                before = store.path.read_bytes()
                with self.assertRaises(binding.DeviceLimitError) as error:
                    store.bind(user,self.another_device(3))
                self.assertEqual(str(error.exception),'此账号已绑定两个设备，无法在新设备登录。')
                self.assertEqual(store.path.read_bytes(),before)
                store.bind(user,self.device)
                self.assertEqual(len(store.public_list(user['id'])),2)

    def test_other_admin_roles_are_not_exempt_from_ordinary_device_ownership(self):
        self.store.bind(self.user,self.device)
        with self.assertRaises(binding.DeviceBoundError):
            self.store.bind(dict(self.other,role='admin'),self.device)

    def test_exempt_first_does_not_reserve_node_against_first_ordinary_owner(self):
        admin = {'id':'d'*32,'username':'Admin'}
        self.store.bind(admin,self.device)
        self.store.bind(self.user,self.device)
        self.assertEqual(len(self.records()),2)
        with self.assertRaises(binding.DeviceBoundError):self.store.bind(self.other,self.device)

    def test_browser_and_ip_changes_on_same_node_do_not_use_an_extra_slot(self):
        self.store.bind(self.user,self.device)
        self.store.bind(self.user,self.another_device(2))
        self.device['browser']['ua'] = 'A changed browser'
        self.device['tailscale']['ip'] = '100.64.0.99'
        self.store.bind(self.user,self.device)
        self.assertEqual(len(self.records()),2)

    def test_racing_two_new_nodes_for_last_slot_has_one_atomic_winner(self):
        self.store.bind(self.user,self.device)
        barrier = threading.Barrier(2)
        outcomes = []
        def attempt(number):
            store = binding.DeviceBindings(self.path)
            barrier.wait(timeout=5)
            try:
                store.bind(self.user,self.another_device(number))
                outcomes.append('bound')
            except binding.DeviceLimitError:
                outcomes.append('limited')
        threads = [threading.Thread(target=attempt,args=(number,)) for number in (2,3)]
        for thread in threads:thread.start()
        for thread in threads:thread.join(timeout=10)
        self.assertCountEqual(outcomes,['bound','limited'])
        self.assertEqual(len(self.records()),2)

    def test_public_list_filters_copies_metadata_and_hides_internal_device_hash(self):
        self.store.bind(self.user,self.device)
        self.store.bind({'id':'d'*32,'username':'Admin'},self.device)
        all_records = self.store.public_list()
        self.assertEqual(len(all_records),2)
        own = self.store.public_list(self.user['id'])
        self.assertEqual(len(own),1)
        self.assertEqual(set(own[0]),{'id','user_id','username','first_seen','last_seen','first_device','last_device'})
        self.assertNotIn('device_id',own[0])
        own[0]['first_device']['tailscale']['hostname'] = 'Mutated returned copy'
        self.assertEqual(self.store.public_list(self.user['id'])[0]['first_device']['tailscale']['hostname'],'test-machine')
        self.assertEqual(self.store.public_list('missing-account'),[])

    def test_v1_migration_is_read_only_until_successful_bind_and_preserves_history(self):
        with patch.object(binding.time,'time',return_value=100):self.store.bind(self.user,self.device)
        with patch.object(binding.time,'time',return_value=150):self.store.bind(self.user,self.device)
        original = next(iter(self.records().values()))
        old_bytes = self.make_legacy()
        listed = binding.DeviceBindings(self.path).public_list()
        self.assertEqual(self.path.read_bytes(),old_bytes)
        self.assertEqual(listed[0]['first_seen'],100)
        self.assertEqual(listed[0]['last_seen'],150)
        self.store.bind({'id':'d'*32,'username':'Admin'},self.device)
        payload = json.loads(self.path.read_text('utf-8'))
        self.assertEqual(payload['version'],2)
        migrated = next(record for record in payload['bindings'].values() if record['user_id']==self.user['id'])
        self.assertEqual(migrated,original)

    def test_v1_conflict_or_write_failure_never_replaces_old_schema(self):
        self.store.bind(self.user,self.device)
        original = self.make_legacy()
        with self.assertRaises(binding.DeviceBoundError):self.store.bind(self.other,self.device)
        self.assertEqual(self.path.read_bytes(),original)
        with patch.object(binding.os,'replace',side_effect=OSError('fixture migration failure')):
            with self.assertRaises(ValueError):self.store.bind(self.user,self.device)
        self.assertEqual(self.path.read_bytes(),original)
        self.assertEqual(list(self.path.parent.glob('*.tmp')),[])

    def test_v1_two_nodes_are_counted_before_allowing_new_node(self):
        self.store.bind(self.user,self.device)
        self.store.bind(self.user,self.another_device(2))
        original = self.make_legacy()
        with self.assertRaises(binding.DeviceLimitError):self.store.bind(self.user,self.another_device(3))
        self.assertEqual(self.path.read_bytes(),original)

    def test_v2_record_id_integrity_is_checked_before_binding(self):
        self.store.bind(self.user,self.device)
        payload = json.loads(self.path.read_text('utf-8'))
        record = next(iter(payload['bindings'].values()))
        payload['bindings'] = {'f'*64:record}
        self.path.write_text(json.dumps(payload),encoding='utf-8')
        original = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError,binding.STORAGE_MESSAGE):self.store.bind(self.user,self.device)
        self.assertEqual(self.path.read_bytes(),original)


if __name__=='__main__':
    unittest.main()
