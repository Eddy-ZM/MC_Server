import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import access_policy as policy
from pack_analysis import PackError

OWNER={'id':'site-owner','username':'owner','minecraft_name':'FixturePlayer','minecraft_uuid':'11111111-2222-4333-8444-555555555555'}
OTHER={'uuid':'aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee','name':'ExistingPlayer'}


class AccessPolicyTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name).resolve()

    def test_trusted_creator_is_reduced_and_uuid_is_canonical(self):
        creator=dict(OWNER,minecraft_uuid=OWNER['minecraft_uuid'].replace('-','').upper(),password='do-not-store')
        self.assertEqual(policy.validate_creator(creator),OWNER)

    def test_invalid_identity_is_rejected_without_network_or_files(self):
        for changes in ({'minecraft_uuid':None},{'minecraft_uuid':'not-a-uuid'},{'minecraft_uuid':'0'*32},{'minecraft_name':'../player'},{'id':''}):
            with self.subTest(changes=changes),self.assertRaises(PackError):
                policy.validate_creator(dict(OWNER,**changes))
        self.assertEqual(list(self.root.iterdir()),[])

    def test_merge_preserves_existing_players_and_ops_and_is_idempotent(self):
        existing_op=dict(OTHER,level=2,bypassesPlayerLimit=False)
        (self.root/'whitelist.json').write_text(json.dumps([OTHER,dict(OTHER,uuid=OTHER['uuid'].upper())]))
        (self.root/'ops.json').write_text(json.dumps([existing_op]))
        result=policy.apply_creator_access(self.root,OWNER)
        before={path.name:path.read_bytes() for path in self.root.iterdir()}
        self.assertEqual(result['op_level'],4)
        whitelist=json.loads((self.root/'whitelist.json').read_text())
        ops=json.loads((self.root/'ops.json').read_text())
        self.assertEqual(len(whitelist),2)
        self.assertEqual(ops[0],existing_op)
        self.assertEqual(ops[1],{'uuid':OWNER['minecraft_uuid'],'name':OWNER['minecraft_name'],'level':4,'bypassesPlayerLimit':True})
        policy.apply_creator_access(self.root,OWNER)
        self.assertEqual(before,{path.name:path.read_bytes() for path in self.root.iterdir()})

    def test_creator_existing_op_is_upgraded_and_uuid_duplicates_collapse(self):
        lower={'uuid':OWNER['minecraft_uuid'].upper(),'name':'PreviousName','level':1,'bypassesPlayerLimit':False}
        (self.root/'ops.json').write_text(json.dumps([lower,dict(lower,level=3)]))
        policy.apply_creator_access(self.root,OWNER)
        self.assertEqual(json.loads((self.root/'ops.json').read_text()),[{'uuid':OWNER['minecraft_uuid'],'name':'FixturePlayer','level':4,'bypassesPlayerLimit':True}])

    def test_forge_builtin_fake_operator_is_preserved_without_blocking_creator(self):
        fake={'uuid':'41c82c87-7afb-4024-ba57-13d2c99cae77','name':'[Minecraft]','level':4,'bypassesPlayerLimit':False}
        (self.root/'ops.json').write_text(json.dumps([fake]))
        policy.apply_creator_access(self.root,OWNER)
        operators=policy.read_access_list(self.root/'ops.json',operators=True)
        self.assertEqual(operators[0],fake)
        self.assertEqual(operators[1]['name'],OWNER['minecraft_name']);self.assertEqual(operators[1]['level'],4)
        self.assertEqual(policy.read_access_list(self.root/'whitelist.json'),[{'uuid':OWNER['minecraft_uuid'],'name':OWNER['minecraft_name']}])

    def test_forge_fake_profile_exception_does_not_allow_arbitrary_names_or_whitelisting(self):
        fake={'uuid':'41c82c87-7afb-4024-ba57-13d2c99cae77','name':'[Minecraft]','level':4,'bypassesPlayerLimit':False}
        for entry in (dict(fake,uuid=OTHER['uuid']),dict(fake,name='[Other]'),dict(fake,level=99),dict(fake,bypassesPlayerLimit='false')):
            with self.subTest(entry=entry):
                (self.root/'ops.json').write_text(json.dumps([entry]))
                with self.assertRaises(PackError):policy.read_access_list(self.root/'ops.json',operators=True)
        (self.root/'whitelist.json').write_text(json.dumps([fake]))
        with self.assertRaises(PackError):policy.read_access_list(self.root/'whitelist.json')

    def test_malformed_or_large_list_never_overwrites_other_file(self):
        for bad in ('{}','[{}]','not-json'):
            (self.root/'ops.json').write_text(bad)
            with self.assertRaises(PackError):policy.apply_creator_access(self.root,OWNER)
            self.assertFalse((self.root/'whitelist.json').exists())
            self.assertEqual((self.root/'ops.json').read_text(),bad)
        (self.root/'ops.json').write_bytes(b' '* (policy.MAX_LIST_BYTES+1))
        with self.assertRaises(PackError):policy.apply_creator_access(self.root,OWNER)

    def test_reparse_file_is_rejected_and_original_is_untouched(self):
        path=self.root/'ops.json';path.write_text('[]')
        original=Path.lstat
        def attributes(item,*args,**kwargs):
            stat=original(item,*args,**kwargs)
            if item==path:
                class Reparse:
                    st_file_attributes=0x400
                    st_mode=stat.st_mode
                return Reparse()
            return stat
        with patch.object(Path,'lstat',attributes),self.assertRaises(PackError):
            policy.apply_creator_access(self.root,OWNER)
        self.assertEqual(path.read_text(),'[]')
        self.assertFalse((self.root/'whitelist.json').exists())

    def test_failed_atomic_replace_keeps_previous_file_and_removes_temporary(self):
        path=self.root/'whitelist.json';path.write_text('[]')
        with patch.object(policy.os,'replace',side_effect=OSError('fixture failure')),self.assertRaises(OSError):
            policy.atomic_access_json(path,[OTHER])
        self.assertEqual(path.read_text(),'[]')
        self.assertEqual([p.name for p in self.root.iterdir()],['whitelist.json'])


if __name__=='__main__':unittest.main()
