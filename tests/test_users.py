"""Account storage tests use generated disposable credentials and temporary files."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import secrets
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

import users


class UserStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mc-users-test-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.path = self.root/'private'/'users.json'
        self.store = users.UserStore(self.path)
        self.password = secrets.token_urlsafe(18)
        self.other_password = secrets.token_urlsafe(18)

    def seed(self):
        self.store.bootstrap([
            {'username':'Admin', 'password':self.password, 'minecraft_name':'OwnerGame', 'role':'admin'},
            {'username':'PlayerOne', 'password':self.other_password, 'minecraft_name':'PlayerOne', 'role':'user'}])

    def test_bootstrap_hashes_with_required_algorithm_iterations_and_random_salts(self):
        self.seed()
        raw = self.path.read_text('utf-8')
        self.assertNotIn(self.password,raw)
        self.assertNotIn(self.other_password,raw)
        records = json.loads(raw)['users']
        self.assertEqual(len(bytes.fromhex(records[0]['salt'])),32)
        self.assertNotEqual(records[0]['salt'],records[1]['salt'])
        self.assertEqual(records[0]['iterations'],600000)
        self.assertEqual(records[0]['algorithm'],'pbkdf2-sha256')
        expected = hashlib.pbkdf2_hmac('sha256',self.password.encode(),bytes.fromhex(records[0]['salt']),600000).hex()
        self.assertEqual(records[0]['password_hash'],expected)

    def test_authenticate_case_insensitive_username_and_case_sensitive_password(self):
        self.store.create('PlayerOne',self.password)
        user = self.store.authenticate('pLaYeRoNe',self.password)
        self.assertEqual(user['username'],'PlayerOne')
        self.assertEqual(user['role'],'user')
        self.assertIsNone(self.store.authenticate('PlayerOne',self.other_password))
        self.assertIsNone(self.store.authenticate('UnknownName',self.password))
        self.assertIsNone(self.store.authenticate('PlayerOne',None))
        self.assertIsNone(self.store.authenticate('../bad',self.password))
        self.assertEqual(set(user),{'id','username','minecraft_name','role'})

    def test_public_views_expose_only_allowed_fields(self):
        self.seed()
        normal = self.store.public_list()
        admin = self.store.public_list(admin=True)
        self.assertEqual(set(normal[0]),{'id','username'})
        self.assertEqual(set(admin[0]),{'id','username','role','minecraft_name'})
        self.assertEqual(admin[0]['minecraft_name'],'OwnerGame')
        self.assertNotIn('salt',json.dumps(admin))
        self.assertNotIn('password',json.dumps(normal))

    def test_create_persist_get_and_delete_keep_id_stable(self):
        made = self.store.create('NewPlayer',self.password)
        self.assertEqual(made['role'],'user')
        self.assertEqual(made['minecraft_name'],'NewPlayer')
        self.assertRegex(made['id'],r'^[a-f0-9]{32}$')
        reopened = users.UserStore(self.path)
        self.assertEqual(reopened.get(made['id']),made)
        self.assertEqual(reopened.authenticate('NEWPLAYER',self.password),made)
        made['username'] = 'MutatedCopy'
        self.assertEqual(self.store.get(made['id'])['username'],'NewPlayer')
        reopened.delete(made['id'])
        self.assertIsNone(self.store.get(made['id']))
        self.assertIsNone(self.store.authenticate('NewPlayer',self.password))
        self.assertEqual(self.store.public_list(),[])
        with self.assertRaisesRegex(ValueError,'不存在'):
            self.store.delete(made['id'])

    def test_admin_cannot_be_deleted(self):
        self.seed()
        admin = self.store.authenticate('ADMIN',self.password)
        before = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError,'管理员'):
            self.store.delete(admin['id'])
        self.assertEqual(self.path.read_bytes(),before)

    def test_bootstrap_never_resets_existing_accounts(self):
        created = self.store.create('Existing',self.password)
        before = self.path.read_bytes()
        self.store.bootstrap([{'username':'OtherOne','password':self.other_password,'role':'admin'}])
        self.assertEqual(self.path.read_bytes(),before)
        self.assertEqual(self.store.get(created['id']),created)

    def test_name_validation_password_bounds_and_duplicate_case(self):
        for name in ('ab','A'*17,'bad-name','含中文','a b','a/b',None):
            with self.subTest(name=name),self.assertRaises(ValueError):
                self.store.create(name,self.password)
        for password in ('a'*7,'a'*129,None,'中文密码123456','Password 123','Password\t123','Password\n123','Pässword123','Password😀123'):
            with self.subTest(password_length=len(password) if password else None),self.assertRaises(ValueError):
                self.store.create('ValidName',password)
        with self.assertRaisesRegex(ValueError,'Minecraft'):
            self.store.create('ValidName',self.password,'bad-game')
        self.assertFalse(self.path.exists())
        self.store.create('ValidName',self.password)
        before = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError,'已存在'):
            self.store.create('validname',self.other_password)
        self.assertEqual(self.path.read_bytes(),before)

    def test_bootstrap_validates_entire_seed_before_persisting(self):
        for seed in ([{'username':'SameOne','password':self.password},{'username':'sameone','password':self.other_password}],
                     [{'username':'OkayName','password':self.password},{'username':'OtherOne','password':self.password,'role':'root'}],
                     [{'username':'OkayName','password':self.password},None]):
            with self.assertRaises(ValueError):
                self.store.bootstrap(seed)
            self.assertFalse(self.path.exists())

    def test_user_count_limit_does_not_hash_or_write_extra_account(self):
        seed = [{'username':'Player'+str(index),'password':self.password} for index in range(64)]
        # Population capacity is independent of the password primitive tested above.
        with patch.object(users,'_hash',return_value='a'*64):
            self.store.bootstrap(seed)
        self.assertEqual(len(self.store.public_list()),64)
        before = self.path.read_bytes()
        with patch.object(users,'_hash') as hashing,self.assertRaisesRegex(ValueError,'64'):
            self.store.create('TooMany',self.password)
        hashing.assert_not_called()
        self.assertEqual(self.path.read_bytes(),before)

    def test_atomic_save_failure_rolls_back_create_and_delete(self):
        account = self.store.create('Existing',self.password)
        before = self.path.read_bytes()
        with patch.object(users.os,'replace',side_effect=OSError('temporary fixture failure')):
            with self.assertRaisesRegex(ValueError,'保存失败'):
                self.store.create('NewPlayer',self.other_password)
            with self.assertRaisesRegex(ValueError,'保存失败'):
                self.store.delete(account['id'])
        self.assertEqual(self.path.read_bytes(),before)
        self.assertEqual(self.store.get(account['id']),account)
        self.assertEqual(list(self.path.parent.glob('*.tmp')),[])

    def test_corrupt_oversized_and_invalid_algorithm_storage_are_rejected(self):
        self.path.parent.mkdir()
        for raw in (b'{bad json',b'{}',b'x'*(users.MAX_FILE_BYTES+1)):
            self.path.write_bytes(raw)
            with self.assertRaises(ValueError):
                self.store.public_list()
        self.path.unlink()
        self.store.create('Existing',self.password)
        payload = json.loads(self.path.read_text('utf-8'))
        payload['users'][0]['iterations'] = 1
        self.path.write_text(json.dumps(payload))
        with self.assertRaisesRegex(ValueError,'算法'):
            self.store.authenticate('Existing',self.password)

    def test_duplicate_user_records_on_disk_are_rejected(self):
        self.store.create('Existing',self.password)
        payload = json.loads(self.path.read_text('utf-8'))
        duplicate = dict(payload['users'][0],username='EXISTING',id='f'*32)
        payload['users'].append(duplicate)
        self.path.write_text(json.dumps(payload))
        with self.assertRaisesRegex(ValueError,'重复'):
            self.store.public_list()

    def test_no_password_or_login_attempt_is_printed(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output),contextlib.redirect_stderr(output):
            self.store.create('PlayerOne',self.password)
            self.store.authenticate('PlayerOne',self.password)
            self.store.authenticate('PlayerOne',self.other_password)
        self.assertEqual(output.getvalue(),'')

    def test_same_username_concurrent_creation_has_one_winner(self):
        results = []
        def create():
            try:
                results.append(self.store.create('RacePlayer',self.password))
            except ValueError:
                results.append(None)
        threads = [threading.Thread(target=create) for _ in range(2)]
        for thread in threads:thread.start()
        for thread in threads:thread.join(timeout=10)
        self.assertEqual(sum(result is not None for result in results),1)
        self.assertEqual(len(self.store.public_list()),1)

    def test_parent_junction_is_refused_without_reading_external_store(self):
        external = self.root/'external'
        external.mkdir()
        link = self.root/'redirect'
        if os.name=='nt':
            result = subprocess.run(['cmd.exe','/d','/c','mklink','/J',str(link),str(external)],capture_output=True)
            if result.returncode:self.skipTest('Junction fixture unavailable')
        else:
            link.symlink_to(external,target_is_directory=True)
        store = users.UserStore(link/'users.json')
        with self.assertRaisesRegex(ValueError,'链接|重解析'):
            store.bootstrap([])
        self.assertEqual(list(external.iterdir()),[])

    def test_hardlinked_store_is_refused(self):
        self.store.create('Existing',self.password)
        os.link(self.path,self.root/'linked-copy.json')
        with self.assertRaisesRegex(ValueError,'硬链接'):
            self.store.public_list()

    def test_set_role_promotes_and_demotes_without_changing_identity_or_password(self):
        self.seed()
        account = next(user for user in self.store.public_list(admin=True) if user['username']=='PlayerOne')
        before = next(record for record in json.loads(self.path.read_text('utf-8'))['users'] if record['id']==account['id'])
        with patch.object(users,'_hash') as hashing:
            promoted = self.store.set_role(account['id'],'admin')
            hashing.assert_not_called()
        self.assertEqual(promoted,dict(account,role='admin'))
        after = next(record for record in json.loads(self.path.read_text('utf-8'))['users'] if record['id']==account['id'])
        self.assertEqual({key:value for key,value in before.items() if key!='role'},
                         {key:value for key,value in after.items() if key!='role'})
        self.assertEqual(users.UserStore(self.path).get(account['id'])['role'],'admin')
        self.assertEqual(self.store.authenticate('PlayerOne',self.other_password)['id'],account['id'])
        self.assertEqual(self.store.set_role(account['id'],'user'),account)
        self.assertEqual(users.UserStore(self.path).authenticate('PlayerOne',self.other_password),account)

    def test_set_role_validates_role_and_account_without_writing(self):
        account = self.store.create('Existing',self.password)
        before = self.path.read_bytes()
        for role in ('owner','ADMIN','User','',None,1,True,[],{}):
            with self.subTest(role=role),self.assertRaisesRegex(ValueError,'权限'):
                self.store.set_role(account['id'],role)
        for account_id in ('f'*32,'missing',None,[],42):
            with self.subTest(account_id=account_id),self.assertRaisesRegex(ValueError,'不存在'):
                self.store.set_role(account_id,'admin')
        self.assertEqual(self.path.read_bytes(),before)

    def test_set_role_builtin_admin_is_case_insensitive_and_cannot_be_demoted(self):
        for name in ('Admin','ADMIN','aDmIn'):
            with self.subTest(name=name):
                path = self.root/(name+'-roles.json')
                store = users.UserStore(path)
                store.bootstrap([{'username':name,'password':self.password,'role':'admin'},
                                 {'username':'OtherAdmin','password':self.other_password,'role':'admin'}])
                admin = store.authenticate(name,self.password)
                before = path.read_bytes()
                with self.assertRaisesRegex(ValueError,'内置 Admin'):
                    store.set_role(admin['id'],'user')
                self.assertEqual(path.read_bytes(),before)
                self.assertEqual(store.set_role(admin['id'],'admin'),admin)

    def test_set_role_last_admin_protection_for_legacy_store_without_builtin_admin(self):
        self.store.bootstrap([{'username':'LegacyOwner','password':self.password,'role':'admin'}])
        owner = self.store.public_list(admin=True)[0]
        before = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError,'最后一个管理员'):
            self.store.set_role(owner['id'],'user')
        self.assertEqual(self.path.read_bytes(),before)
        another = self.store.create('OtherOwner',self.other_password)
        self.store.set_role(another['id'],'admin')
        self.assertEqual(self.store.set_role(owner['id'],'user')['role'],'user')

    def test_set_role_atomic_replace_failure_rolls_back_role_and_authentication(self):
        account = self.store.create('Existing',self.password)
        before = self.path.read_bytes()
        with patch.object(users.os,'replace',side_effect=OSError('synthetic write failure')):
            with self.assertRaisesRegex(ValueError,'保存失败'):
                self.store.set_role(account['id'],'admin')
        self.assertEqual(self.path.read_bytes(),before)
        self.assertEqual(self.store.get(account['id']),account)
        self.assertEqual(self.store.authenticate('Existing',self.password),account)
        self.assertEqual(list(self.path.parent.glob('*.tmp')),[])

    def test_set_role_unchanged_role_returns_safe_user_without_rewriting(self):
        account = self.store.create('Existing',self.password)
        with patch.object(self.store,'_write') as writing:
            result = self.store.set_role(account['id'],'user')
        writing.assert_not_called()
        self.assertEqual(result,account)
        self.assertEqual(set(result),{'id','username','role','minecraft_name'})

    def test_nonbuiltin_admin_must_be_demoted_before_deletion(self):
        self.seed()
        account = next(user for user in self.store.public_list(admin=True) if user['username']=='PlayerOne')
        self.store.set_role(account['id'],'admin')
        with self.assertRaisesRegex(ValueError,'管理员'):
            self.store.delete(account['id'])
        self.store.set_role(account['id'],'user')
        self.store.delete(account['id'])
        self.assertIsNone(self.store.get(account['id']))

    def test_change_password_rotates_salt_hash_and_tag_preserving_public_identity(self):
        account = self.store.create('PlayerOne',self.password,'ActualPlayer')
        before = json.loads(self.path.read_text('utf-8'))['users'][0]
        old_tag = self.store.credential_tag(account['id'])
        self.assertRegex(old_tag,r'^[a-f0-9]{64}$')
        changed = self.store.change_password(account['id'],self.password,self.other_password)
        after = json.loads(self.path.read_text('utf-8'))['users'][0]
        self.assertEqual(changed,account)
        self.assertNotEqual(after['salt'],before['salt'])
        self.assertNotEqual(after['password_hash'],before['password_hash'])
        self.assertEqual(len(bytes.fromhex(after['salt'])),32)
        self.assertEqual(after['iterations'],600000)
        self.assertEqual({key:value for key,value in before.items() if key not in ('salt','password_hash')},
                         {key:value for key,value in after.items() if key not in ('salt','password_hash')})
        self.assertNotEqual(self.store.credential_tag(account['id']),old_tag)
        self.assertIsNone(self.store.authenticate('PlayerOne',self.password))
        self.assertEqual(self.store.authenticate('PlayerOne',self.other_password),account)
        reopened = users.UserStore(self.path)
        self.assertEqual(reopened.credential_tag(account['id']),self.store.credential_tag(account['id']))
        self.assertEqual(reopened.authenticate('PlayerOne',self.other_password),account)

    def test_credential_tag_does_not_change_with_role_or_appear_in_public_fields(self):
        account = self.store.create('PlayerOne',self.password)
        before = self.store.credential_tag(account['id'])
        self.store.set_role(account['id'],'admin')
        self.assertEqual(self.store.credential_tag(account['id']),before)
        for record in (self.store.get(account['id']),self.store.authenticate('PlayerOne',self.password),self.store.public_list(admin=True)[0]):
            self.assertEqual(set(record),{'id','username','role','minecraft_name'})
            self.assertNotIn(before,json.dumps(record))

    def test_all_roles_including_named_admin_accounts_can_change_own_password(self):
        self.store.bootstrap([{'username':'Admin','password':self.password,'role':'admin'},
                              {'username':'EdwardMu','password':self.password,'role':'user'}])
        for account in self.store.public_list(admin=True):
            with self.subTest(username=account['username']):
                self.assertEqual(self.store.change_password(account['id'],self.password,self.other_password),account)
                self.assertEqual(self.store.authenticate(account['username'],self.other_password),account)

    def test_wrong_current_or_invalid_new_password_never_changes_credentials(self):
        account = self.store.create('PlayerOne',self.password)
        before = self.path.read_bytes()
        tag = self.store.credential_tag(account['id'])
        for current in (self.other_password,None,'x'*7,'x'*129):
            with self.subTest(current_type=type(current).__name__),self.assertRaisesRegex(ValueError,'当前密码'):
                self.store.change_password(account['id'],current,secrets.token_urlsafe(18))
        for new in (None,'x'*7,'x'*129,'\ud800'*8):
            with self.subTest(new_type=type(new).__name__),self.assertRaises(ValueError):
                self.store.change_password(account['id'],self.password,new)
        self.assertEqual(self.path.read_bytes(),before)
        self.assertEqual(self.store.credential_tag(account['id']),tag)

    def test_change_password_targets_only_immutable_id_and_rejects_unknown(self):
        first = self.store.create('FirstPlayer',self.password)
        second = self.store.create('SecondPlayer',self.other_password)
        before = self.path.read_bytes()
        for account_id in ('f'*32,'FirstPlayer',None,[],42):
            with self.subTest(account_id_type=type(account_id).__name__),self.assertRaisesRegex(ValueError,'不存在'):
                self.store.change_password(account_id,self.password,secrets.token_urlsafe(18))
        with self.assertRaisesRegex(ValueError,'当前密码'):
            self.store.change_password(second['id'],self.password,secrets.token_urlsafe(18))
        self.assertEqual(self.path.read_bytes(),before)
        self.assertIsNone(self.store.credential_tag('f'*32))
        self.assertIsNone(self.store.credential_tag(first['username']))

    def test_change_password_failed_atomic_write_retains_old_tag_and_password(self):
        account = self.store.create('PlayerOne',self.password)
        before = self.path.read_bytes()
        tag = self.store.credential_tag(account['id'])
        with patch.object(users.os,'replace',side_effect=OSError('synthetic credential write failure')):
            with self.assertRaisesRegex(ValueError,'保存失败'):
                self.store.change_password(account['id'],self.password,self.other_password)
        self.assertEqual(self.path.read_bytes(),before)
        self.assertEqual(self.store.credential_tag(account['id']),tag)
        self.assertEqual(self.store.authenticate('PlayerOne',self.password),account)
        self.assertIsNone(self.store.authenticate('PlayerOne',self.other_password))
        self.assertEqual(list(self.path.parent.glob('*.tmp')),[])

    def test_concurrent_old_password_changes_across_instances_have_one_winner(self):
        account = self.store.create('PlayerOne',self.password)
        barrier = threading.Barrier(2)
        results = []
        new_passwords = [secrets.token_urlsafe(18),secrets.token_urlsafe(18)]
        def change(new_password):
            store = users.UserStore(self.path)
            barrier.wait(timeout=5)
            try:
                store.change_password(account['id'],self.password,new_password)
                results.append(new_password)
            except ValueError:
                results.append(None)
        threads = [threading.Thread(target=change,args=(value,)) for value in new_passwords]
        for thread in threads:thread.start()
        for thread in threads:thread.join(timeout=10)
        self.assertEqual(len(results),2)
        winners = [value for value in results if value is not None]
        self.assertEqual(len(winners),1)
        self.assertEqual(self.store.authenticate('PlayerOne',winners[0]),account)
        self.assertIsNone(self.store.authenticate('PlayerOne',self.password))

    def test_change_password_methods_allow_nested_store_rlock(self):
        account = self.store.create('PlayerOne',self.password)
        with self.store.lock:
            tag = self.store.credential_tag(account['id'])
            self.store.change_password(account['id'],self.password,self.other_password)
            self.assertNotEqual(self.store.credential_tag(account['id']),tag)

    def test_historical_unicode_current_password_can_be_replaced_with_ascii(self):
        account=self.store.create('LegacyPlayer',self.password)
        payload=json.loads(self.path.read_text('utf-8'))
        record=payload['users'][0];legacy='旧密码示例123456'
        record['password_hash']=hashlib.pbkdf2_hmac('sha256',legacy.encode('utf-8'),bytes.fromhex(record['salt']),600000).hex()
        self.path.write_text(json.dumps(payload),encoding='utf-8')
        self.assertEqual(self.store.authenticate('LegacyPlayer',legacy),account)
        self.assertEqual(self.store.change_password(account['id'],legacy,self.other_password),account)
        self.assertIsNone(self.store.authenticate('LegacyPlayer',legacy))
        self.assertEqual(self.store.authenticate('LegacyPlayer',self.other_password),account)


if __name__=='__main__':
    unittest.main()
