"""Remembered-session persistence tests use disposable generated bearer tokens."""
import copy
import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

import remembered_sessions as remembered


class RememberedSessionsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mc-remember-test-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.path = self.root/'private'/'sessions.json'
        self.store = remembered.RememberedSessions(self.path)
        self.token = secrets.token_urlsafe(32)
        self.second_token = secrets.token_urlsafe(32)
        self.session = {'user_id':'a'*32,'device_key':'tailscale:stable-node-one','expires':1000+30*24*60*60}
        self.clock = patch.object(remembered.time,'time',return_value=1000)
        self.now = self.clock.start()
        self.addCleanup(self.clock.stop)

    def payload(self):
        return json.loads(self.path.read_text('utf-8'))

    def test_save_only_token_digest_and_restore_after_store_restart(self):
        self.assertIsNone(self.store.save(self.token,self.session))
        raw = self.path.read_text('utf-8')
        self.assertNotIn(self.token,raw)
        key = hashlib.sha256(self.token.encode()).hexdigest()
        self.assertEqual(self.payload(),{'version':1,'sessions':{key:self.session}})
        reopened = remembered.RememberedSessions(self.path)
        self.assertEqual(reopened.get(self.token),self.session)
        self.assertNotIn('password',raw.lower())

    def test_returned_session_is_detached_from_persisted_state(self):
        self.store.save(self.token,self.session)
        restored = self.store.get(self.token)
        restored['user_id'] = 'f'*32
        self.assertEqual(self.store.get(self.token),self.session)

    def test_credential_version_round_trips_without_storing_a_password(self):
        record=dict(self.session,auth_version=hashlib.sha256(b'fixture credential version').hexdigest())
        self.store.save(self.token,record)
        self.assertEqual(remembered.RememberedSessions(self.path).get(self.token),record)
        for invalid in (None,123,'bad'):
            with self.assertRaises(ValueError):self.store.save(self.second_token,dict(self.session,auth_version=invalid))

    def test_unknown_or_expired_get_never_writes(self):
        self.assertIsNone(self.store.get(self.token))
        self.assertFalse(self.path.exists())
        self.store.save(self.token,self.session)
        before = self.path.read_bytes()
        with patch.object(self.store,'_write') as writing:
            self.assertIsNone(self.store.get(self.second_token))
            self.now.return_value = self.session['expires']
            self.assertIsNone(self.store.get(self.token))
        writing.assert_not_called()
        self.assertEqual(self.path.read_bytes(),before)

    def test_logout_delete_is_persistent_and_keeps_other_tokens(self):
        self.store.save(self.token,self.session)
        second = dict(self.session,device_key='tailscale:stable-node-two')
        self.store.save(self.second_token,second)
        self.assertIsNone(self.store.delete(self.token))
        reopened = remembered.RememberedSessions(self.path)
        self.assertIsNone(reopened.get(self.token))
        self.assertEqual(reopened.get(self.second_token),second)
        before = self.path.read_bytes()
        self.store.delete(self.token)
        self.assertEqual(self.path.read_bytes(),before)

    def test_delete_user_revokes_all_matching_tokens_and_preserves_other_user(self):
        self.store.save(self.token,self.session)
        self.store.save(self.second_token,dict(self.session,device_key='tailscale:stable-node-two'))
        third = secrets.token_urlsafe(32)
        other = dict(self.session,user_id='b'*32)
        self.store.save(third,other)
        self.assertIsNone(self.store.delete_user(self.session['user_id']))
        self.assertIsNone(self.store.get(self.token))
        self.assertIsNone(self.store.get(self.second_token))
        self.assertEqual(self.store.get(third),other)
        before = self.path.read_bytes()
        self.store.delete_user('f'*32)
        self.assertEqual(self.path.read_bytes(),before)

    def test_save_and_delete_prune_expired_records(self):
        self.store.save(self.token,dict(self.session,expires=1100))
        self.now.return_value = 1200
        self.store.save(self.second_token,dict(self.session,expires=1300))
        self.assertEqual(len(self.payload()['sessions']),1)
        self.now.return_value = 1400
        self.store.delete(secrets.token_urlsafe(32))
        self.assertEqual(self.payload()['sessions'],{})

    def test_delete_user_prunes_expired_tokens_even_without_matching_user(self):
        self.store.save(self.token,dict(self.session,expires=1100))
        self.now.return_value = 1200
        self.store.delete_user('f'*32)
        self.assertEqual(self.payload()['sessions'],{})

    def test_invalid_token_is_rejected_before_io(self):
        for token in ('x'*31,'x'*129,'x'*32+'+',None,42,'x'*32+'\n'):
            with self.subTest(token_type=type(token).__name__):
                for method,args in ((self.store.save,(token,self.session)),(self.store.get,(token,)),(self.store.delete,(token,))):
                    with self.assertRaises(ValueError):method(*args)
        self.assertFalse(self.path.exists())

    def test_session_whitelist_types_device_key_and_expiry_bounds(self):
        invalid = [dict(self.session,password='not permitted'),dict(self.session,user_id='wrong'),
                   dict(self.session,device_key='100.64.0.1'),dict(self.session,device_key='tailscale:100.64.0.1'),
                   dict(self.session,expires=1000),dict(self.session,expires=1000+remembered.MAX_LIFETIME+1),
                   dict(self.session,expires=float('nan')),dict(self.session,expires=float('inf')),
                   dict(self.session,expires=True),dict(self.session,expires=10**1000),None]
        for session in invalid:
            with self.subTest(session_type=type(session).__name__),self.assertRaises(ValueError):
                self.store.save(self.token,session)
        self.assertFalse(self.path.exists())
        self.store.save(self.token,dict(self.session,expires=1000+remembered.MAX_LIFETIME))

    def test_unchanged_save_or_missing_delete_does_not_rewrite(self):
        self.store.save(self.token,self.session)
        with patch.object(self.store,'_write') as writing:
            self.store.save(self.token,dict(self.session))
            self.store.delete(self.second_token)
            self.store.delete_user('f'*32)
        writing.assert_not_called()

    def test_atomic_failed_save_delete_and_delete_user_preserve_original(self):
        self.store.save(self.token,self.session)
        before = self.path.read_bytes()
        with patch.object(remembered.os,'replace',side_effect=OSError('synthetic write failure')):
            for method,args in ((self.store.save,(self.second_token,self.session)),(self.store.delete,(self.token,)),
                                (self.store.delete_user,(self.session['user_id'],))):
                with self.assertRaisesRegex(ValueError,remembered.STORAGE_ERROR):method(*args)
                self.assertEqual(self.path.read_bytes(),before)
        self.assertEqual(list(self.path.parent.glob('*.tmp')),[])
        self.assertEqual(self.store.get(self.token),self.session)

    def test_malformed_or_oversized_storage_is_not_overwritten(self):
        self.path.parent.mkdir()
        samples = [b'{bad',b'{"version":1,"version":1,"sessions":{}}',b'{"version":2,"sessions":{}}',
                   b'{"version":1,"sessions":{"bad":{}}}',b'x'*(remembered.MAX_FILE_BYTES+1)]
        for raw in samples:
            self.path.write_bytes(raw)
            for method,args in ((self.store.save,(self.token,self.session)),(self.store.get,(self.token,)),
                                (self.store.delete,(self.token,)),(self.store.delete_user,(self.session['user_id'],))):
                with self.assertRaisesRegex(ValueError,remembered.STORAGE_ERROR):method(*args)
                self.assertEqual(self.path.read_bytes(),raw)

    def test_malformed_expired_record_still_fails_closed(self):
        self.store.save(self.token,self.session)
        payload = self.payload()
        record = next(iter(payload['sessions'].values()))
        record['expires'] = 1
        record['user_id'] = 'invalid'
        self.path.write_text(json.dumps(payload))
        with self.assertRaisesRegex(ValueError,remembered.STORAGE_ERROR):self.store.get(self.token)

    def test_full_store_allows_update_and_pruning_but_rejects_extra_token(self):
        self.store.save(self.token,dict(self.session,expires=1100))
        self.store.save(self.second_token,self.session)
        third = secrets.token_urlsafe(32)
        with patch.object(remembered,'MAX_SESSIONS',2):
            before = self.path.read_bytes()
            with self.assertRaisesRegex(ValueError,remembered.STORAGE_ERROR):self.store.save(third,self.session)
            self.assertEqual(self.path.read_bytes(),before)
            self.store.save(self.second_token,dict(self.session,device_key='tailscale:changed-device'))
            self.now.return_value = 1200
            self.store.save(third,self.session)
            self.assertEqual(len(self.payload()['sessions']),2)

    def test_same_path_multiple_instances_do_not_lose_concurrent_saves(self):
        barrier = threading.Barrier(2)
        errors = []
        def save(token):
            try:
                store = remembered.RememberedSessions(self.path)
                barrier.wait(timeout=5)
                store.save(token,self.session)
            except BaseException as error:errors.append(error)
        threads = [threading.Thread(target=save,args=(token,)) for token in (self.token,self.second_token)]
        for thread in threads:thread.start()
        for thread in threads:thread.join(timeout=10)
        self.assertEqual(errors,[])
        self.assertEqual(len(self.payload()['sessions']),2)

    def test_hardlinked_storage_is_rejected(self):
        self.store.save(self.token,self.session)
        os.link(self.path,self.root/'another-link.json')
        before = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError,remembered.STORAGE_ERROR):self.store.get(self.token)
        with self.assertRaisesRegex(ValueError,remembered.STORAGE_ERROR):self.store.delete(self.token)
        self.assertEqual(self.path.read_bytes(),before)

    def test_parent_junction_does_not_read_or_write_external_store(self):
        external = self.root/'external'
        external.mkdir()
        link = self.root/'redirect'
        if os.name=='nt':
            result = subprocess.run(['cmd.exe','/d','/c','mklink','/J',str(link),str(external)],capture_output=True)
            if result.returncode:self.skipTest('Junction fixture unavailable')
        else:link.symlink_to(external,target_is_directory=True)
        store = remembered.RememberedSessions(link/'sessions.json')
        with self.assertRaisesRegex(ValueError,remembered.STORAGE_ERROR):store.save(self.token,self.session)
        self.assertEqual(list(external.iterdir()),[])


if __name__=='__main__':
    unittest.main()
