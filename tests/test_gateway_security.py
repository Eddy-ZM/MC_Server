"""Independent local-control signing and private-file boundary tests.

All secrets are fixtures and every filesystem mutation stays in a temporary
directory. No gateway, game process, network connection or real key is used.
"""
import concurrent.futures
import hashlib
import hmac
import http.client
import json
from pathlib import Path
import secrets
import stat
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest import mock

import gateway_security as security


class ControlVerificationTests(unittest.TestCase):
    def setUp(self):
        self.now=1700000000
        self.secret='test-fixture-only-'+secrets.token_hex(24)
        self.path='/api/gateway-control/first/catalog'
        self.body='{"uuid":"12345678-1234-4234-8234-123456789abc","name":"ExamplePlayer"}'.encode('utf-8')
        self.verifier=security.ControlVerifier(clock=lambda:self.now)

    def headers(self,*,path=None,body=None,stamp=None,nonce=None,secret=None,http_headers=False):
        path=self.path if path is None else path
        body=self.body if body is None else body
        stamp=str(self.now) if stamp is None else stamp
        nonce=secrets.token_hex(16) if nonce is None else nonce
        secret=self.secret if secret is None else secret
        raw='POST\n'+path+'\n'+stamp+'\n'+nonce+'\n'+hashlib.sha256(body).hexdigest()
        signature=hmac.new(secret.encode('utf-8'),raw.encode('utf-8'),hashlib.sha256).hexdigest()
        fields={'X-MC-Gateway-Time':stamp,'X-MC-Gateway-Nonce':nonce,'X-MC-Gateway-Signature':signature}
        if not http_headers:return fields
        result=http.client.HTTPMessage()
        for name,value in fields.items():result.add_header(name,value)
        return result

    def verify(self,headers=None,*,path=None,body=None,address='127.0.0.1',secret=None):
        return self.verifier.verify(self.secret if secret is None else secret,
            self.path if path is None else path,self.headers() if headers is None else headers,
            self.body if body is None else body,address)

    def test_signature_matches_independently_constructed_protocol_message(self):
        fields=self.headers(nonce='0123456789abcdef0123456789abcdef')
        self.assertEqual(security.signature(self.secret,self.path,fields['X-MC-Gateway-Time'],
            fields['X-MC-Gateway-Nonce'],self.body),fields['X-MC-Gateway-Signature'])
        self.assertTrue(self.verify(fields))

    def test_loopback_ipv4_and_ipv6_are_allowed_with_valid_authentication(self):
        self.assertTrue(self.verify(address='127.0.0.1'))
        self.assertTrue(self.verify(address='::1'))

    def test_remote_addresses_cannot_spoof_loopback_through_forwarding_headers(self):
        for address in ('100.100.100.100','192.168.1.5','203.0.113.5','0.0.0.0','localhost','invalid'):
            fields=self.headers();fields['X-Forwarded-For']='127.0.0.1';fields['X-Real-IP']='127.0.0.1'
            with self.subTest(address=address):self.assertFalse(self.verify(fields,address=address))
        self.assertEqual(self.verifier.seen,{})

    def test_valid_local_signature_uses_socket_address_not_untrusted_forwarding_fields(self):
        fields=self.headers();fields['X-Forwarded-For']='203.0.113.5'
        self.assertTrue(self.verify(fields))

    def test_raw_body_changes_even_equivalent_json_invalidate_the_signature(self):
        fields=self.headers()
        self.assertFalse(self.verify(fields,body=self.body+b' '))
        changed=self.body.replace(b'ExamplePlayer',b'AnotherPlayer')
        self.assertFalse(self.verify(fields,body=changed))
        self.assertTrue(self.verify(fields))

    def test_path_group_and_action_are_cryptographically_bound(self):
        fields=self.headers()
        for path in ('/api/gateway-control/second/catalog','/api/gateway-control/first/ensure',
                     '/api/gateway-control/first/authorize','/api/gateway-control/first/heartbeat'):
            with self.subTest(path=path):self.assertFalse(self.verify(fields,path=path))
        self.assertTrue(self.verify(fields))

    def test_only_exact_canonical_control_routes_accept_even_valid_signatures(self):
        for path in ('/api/elsewhere/first/catalog','/api/gateway-control/first/remove',
                     '/api/gateway-control/first/catalog?x=1','/api/gateway-control/first/catalog/',
                     '/api/gateway-control/../catalog','/api/gateway-control/FIRST/catalog',
                     '/api/gateway-control/first%2Fother/catalog','/api/gateway-control//catalog',
                     '/api/gateway-control/first/catalog\n','/api/gateway-control/'+'x'*41+'/catalog'):
            with self.subTest(path=path):self.assertFalse(self.verify(self.headers(path=path),path=path))

    def test_each_supported_action_can_be_signed_independently(self):
        for action in ('catalog','ensure','authorize','heartbeat'):
            path='/api/gateway-control/first/'+action
            self.assertTrue(self.verify(self.headers(path=path),path=path))

    def test_timestamp_and_nonce_tampering_fail_without_consuming_nonce(self):
        original=self.headers()
        for key,value in (('X-MC-Gateway-Time',str(self.now+1)),('X-MC-Gateway-Nonce','a'*32)):
            fields=dict(original);fields[key]=value
            self.assertFalse(self.verify(fields))
        self.assertTrue(self.verify(original))

    def test_timestamp_skew_accepts_thirty_seconds_but_rejects_beyond(self):
        for delta in (-30,30):self.assertTrue(self.verify(self.headers(stamp=str(self.now+delta))))
        for delta in (-31,31):self.assertFalse(self.verify(self.headers(stamp=str(self.now+delta))))

    def test_timestamp_format_and_header_types_are_strict(self):
        for stamp in ('','+1700000000','1700000000.0',' 1700000000','1700000000 ',
                      '17000000000000','NaN','1700000000\n'):
            with self.subTest(stamp=stamp):self.assertFalse(self.verify(self.headers(stamp=stamp)))
        for value in (None,1700000000,True):
            fields=self.headers();fields['X-MC-Gateway-Time']=value
            self.assertFalse(self.verify(fields))

    def test_nonce_and_signature_require_lowercase_fixed_length_hex(self):
        for key,values in (('X-MC-Gateway-Nonce',('', 'a'*31,'a'*33,'A'*32,'g'*32)),
                           ('X-MC-Gateway-Signature',('', 'a'*63,'a'*65,'A'*64,'g'*64))):
            for value in values:
                fields=self.headers();fields[key]=value
                with self.subTest(key=key,value=value):self.assertFalse(self.verify(fields))

    def test_duplicate_http_authentication_headers_are_rejected(self):
        for key in ('X-MC-Gateway-Time','X-MC-Gateway-Nonce','X-MC-Gateway-Signature'):
            fields=self.headers(http_headers=True);fields.add_header(key,fields.get(key))
            with self.subTest(key=key):self.assertFalse(self.verify(fields))

    def test_http_authentication_header_names_are_case_insensitive(self):
        fields=http.client.HTTPMessage()
        for key,value in self.headers().items():fields.add_header(key.lower(),value)
        self.assertTrue(self.verify(fields))

    def test_missing_headers_and_invalid_secret_fail_closed(self):
        for key in ('X-MC-Gateway-Time','X-MC-Gateway-Nonce','X-MC-Gateway-Signature'):
            fields=self.headers();fields.pop(key);self.assertFalse(self.verify(fields))
        for value in (None,42,False,'short'):
            self.assertFalse(self.verifier.verify(value,self.path,self.headers(),self.body,'127.0.0.1'))
        self.assertFalse(self.verify(self.headers(),secret='wrong-test-secret-'+secrets.token_hex(24)))

    def test_body_limit_is_enforced_before_accepting_authenticated_control(self):
        body=b'x'*65536
        self.assertTrue(self.verify(self.headers(body=body),body=body))
        body+=b'x'
        self.assertFalse(self.verify(self.headers(body=body),body=body))

    def test_authenticated_nonce_cannot_be_replayed_across_actions_in_a_group(self):
        nonce=secrets.token_hex(16)
        self.assertTrue(self.verify(self.headers(nonce=nonce)))
        self.assertFalse(self.verify(self.headers(nonce=nonce)))
        path='/api/gateway-control/first/ensure'
        self.assertFalse(self.verify(self.headers(path=path,nonce=nonce),path=path))

    def test_nonce_cache_is_group_scoped_and_each_group_still_needs_its_signature(self):
        nonce=secrets.token_hex(16)
        self.assertTrue(self.verify(self.headers(nonce=nonce)))
        path='/api/gateway-control/second/catalog'
        self.assertTrue(self.verify(self.headers(path=path,nonce=nonce),path=path))

    def test_concurrent_replays_allow_exactly_one_request(self):
        fields=self.headers();gate=threading.Barrier(12)
        def request(_):gate.wait(timeout=5);return self.verify(fields)
        with concurrent.futures.ThreadPoolExecutor(max_workers=12) as workers:
            results=list(workers.map(request,range(12)))
        self.assertEqual(results.count(True),1);self.assertEqual(len(self.verifier.seen),1)

    def test_capacity_is_bounded_and_expired_entries_release_space(self):
        self.verifier.seen={('first',format(value,'032x')):self.now for value in range(4096)}
        self.assertFalse(self.verify(self.headers(nonce='f'*32)))
        self.assertEqual(len(self.verifier.seen),4096)
        self.now+=61
        self.assertTrue(self.verify(self.headers(nonce='f'*32)))
        self.assertEqual(len(self.verifier.seen),1)

    def test_expired_capture_does_not_become_usable_when_nonce_storage_expires(self):
        fields=self.headers();self.assertTrue(self.verify(fields));self.now+=61
        self.assertFalse(self.verify(fields));self.assertTrue(self.verify())


class GatewayPrivateFilesTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='gateway-security-tests-')
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name).resolve()
        self.path=self.root/'state.json';self.path.write_bytes(b'original')

    def link(self,path,target,*,directory=False):
        try:path.symlink_to(target,target_is_directory=directory)
        except (OSError,NotImplementedError) as error:self.skipTest('This environment cannot create test links: '+type(error).__name__)

    def test_ordinary_files_directories_and_new_locations_are_supported(self):
        self.assertEqual(security.plain(self.root,exists=True,directory=True),self.root)
        self.assertEqual(security.plain(self.path,exists=True,directory=False),self.path)
        missing=self.root/'not-yet-created.json'
        self.assertEqual(security.plain(missing),missing);self.assertIsNone(security.read(missing))

    def test_relative_parent_traversal_wrong_types_and_file_parents_are_rejected(self):
        for path in (Path('relative.json'),self.root/'unused'/'..'/'state.json',self.path/'child'):
            with self.subTest(path=str(path)):self.assertRaises(security.GatewayError,security.plain,path)
        self.assertRaises(security.GatewayError,security.plain,self.path,exists=True,directory=True)
        self.assertRaises(security.GatewayError,security.plain,self.root,exists=True,directory=False)

    def test_document_read_and_encode_have_bounded_sizes_and_utf8_roundtrip(self):
        self.assertRaises(security.GatewayError,security.read,self.path,limit=3)
        value={'name':'朋友们的入口','enabled':False}
        self.assertEqual(json.loads(security.encode(value)),value)
        with mock.patch.object(security,'MAX_DOCUMENT',16):
            self.assertRaises(security.GatewayError,security.encode,{'long':'x'*30})

    def test_replace_create_then_update_and_digest_preserve_exact_bytes(self):
        target=self.root/'new.json';security.replace(target,b'first',None)
        security.replace(target,b'second',b'first')
        self.assertEqual(security.read(target),b'second')
        self.assertEqual(security.digest(target),hashlib.sha256(b'second').hexdigest())
        self.assertEqual(list(self.root.glob('*.tmp')),[])

    def test_cas_conflict_preserves_current_file_without_temp_leaks(self):
        self.assertRaises(security.GatewayError,security.replace,self.path,b'new',b'incorrect-version')
        self.assertEqual(self.path.read_bytes(),b'original');self.assertEqual(list(self.root.glob('*.tmp')),[])

    def test_concurrent_manual_edit_during_fsync_is_never_overwritten(self):
        def manual_edit(_):self.path.write_bytes(b'manual edit')
        with mock.patch.object(security.os,'fsync',side_effect=manual_edit):
            self.assertRaises(security.GatewayError,security.replace,self.path,b'new',b'original')
        self.assertEqual(self.path.read_bytes(),b'manual edit');self.assertEqual(list(self.root.glob('*.tmp')),[])

    def test_fsync_failure_keeps_original_file_and_cleans_owned_temporary(self):
        with mock.patch.object(security.os,'fsync',side_effect=OSError('fixture disk failure')):
            self.assertRaises(OSError,security.replace,self.path,b'new',b'original')
        self.assertEqual(self.path.read_bytes(),b'original');self.assertEqual(list(self.root.glob('*.tmp')),[])

    def test_file_symlink_and_dangling_symlink_are_rejected_without_touching_target(self):
        outside=self.root/'outside.txt';outside.write_bytes(b'outside contents')
        linked=self.root/'linked.json';self.link(linked,outside)
        for operation in (lambda:security.read(linked),lambda:security.replace(linked,b'changed',b'outside contents'),lambda:security.digest(linked)):
            self.assertRaises(security.GatewayError,operation)
        dangling=self.root/'dangling';self.link(dangling,self.root/'missing-target')
        self.assertRaises(security.GatewayError,security.plain,dangling)
        self.assertEqual(outside.read_bytes(),b'outside contents')

    def test_parent_directory_link_is_rejected_before_reading_or_writing(self):
        outside=self.root/'outside';outside.mkdir();(outside/'state.json').write_bytes(b'outside')
        linked=self.root/'alias';self.link(linked,outside,directory=True)
        self.assertRaises(security.GatewayError,security.read,linked/'state.json')
        self.assertRaises(security.GatewayError,security.replace,linked/'new.json',b'new',None)
        self.assertFalse((outside/'new.json').exists());self.assertEqual((outside/'state.json').read_bytes(),b'outside')

    def test_windows_reparse_attribute_on_parent_is_rejected(self):
        parent=self.root/'private';parent.mkdir();target=parent/'state.json';target.write_bytes(b'state')
        original=Path.lstat
        def reparse(path,*args,**kwargs):
            info=original(path,*args,**kwargs)
            return SimpleNamespace(st_mode=info.st_mode,st_file_attributes=0x400) if path==parent else info
        with mock.patch.object(Path,'lstat',reparse):
            self.assertRaises(security.GatewayError,security.read,target)
            self.assertRaises(security.GatewayError,security.replace,target,b'changed',b'state')
        self.assertEqual(target.read_bytes(),b'state')


if __name__=='__main__':unittest.main()
