"""Temporary policy files only; no production settings or import jobs change."""
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock

import import_policy
from import_policy import ImportPolicyError, ImportPolicyStore


class ImportPolicyTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory(prefix='import-policy-tests-'))
        self.root = Path(folder).resolve()
        self.path = self.root / 'state' / 'import-policy.json'

    def write(self, raw):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_bytes(raw)

    def test_missing_defaults_enabled_without_creating_a_file(self):
        store = ImportPolicyStore(self.path)
        self.assertEqual(store.snapshot(), {'enabled': True})
        self.assertIsNone(store.error)
        self.assertFalse(self.path.exists())

    def test_disabled_persists_across_restart_with_public_enabled_meaning(self):
        store = ImportPolicyStore(self.path)
        self.assertEqual(store.set_enabled(False), {'enabled': False})
        self.assertEqual(json.loads(self.path.read_bytes()), {'schema': 1, 'enabled': False})
        restarted = ImportPolicyStore(self.path)
        self.assertEqual(restarted.snapshot(), {'enabled': False})
        self.assertEqual(restarted.set_enabled(True), {'enabled': True})
        self.assertEqual(ImportPolicyStore(self.path).snapshot(), {'enabled': True})

    def test_idempotent_set_does_not_write_again(self):
        store = ImportPolicyStore(self.path)
        with mock.patch.object(import_policy, 'replace', wraps=import_policy.replace) as replace:
            store.set_enabled(True)
            replace.assert_not_called()
            store.set_enabled(False)
            before = self.path.read_bytes()
            store.set_enabled(False)
            self.assertEqual(replace.call_count, 1)
            self.assertEqual(self.path.read_bytes(), before)

    def test_set_requires_strict_boolean(self):
        store = ImportPolicyStore(self.path)
        for value in (0, 1, 'false', 'true', None, [], {}):
            with self.subTest(value=value):
                self.assertRaises(ImportPolicyError, store.set_enabled, value)
        self.assertEqual(store.snapshot(), {'enabled': True})
        self.assertFalse(self.path.exists())

    def test_corruption_boolean_schema_and_extra_fields_fail_closed_and_preserve_file(self):
        values = (b'{', b'null', b'[]', b'{"schema":1,"enabled":0}',
                  b'{"schema":1,"enabled":"true"}', b'{"schema":true,"enabled":true}',
                  b'{"schema":2,"enabled":true}', b'{"schema":1,"enabled":true,"password":"private"}',
                  b'{"schema":1,"enabled":true,"enabled":false}', b'\xff', b'x' * 4097)
        for raw in values:
            with self.subTest(raw=raw[:80]):
                self.write(raw)
                store = ImportPolicyStore(self.path)
                self.assertEqual(store.snapshot(), {'enabled': False})
                self.assertIsNotNone(store.error)
                self.assertNotIn('private', store.error)
                self.assertNotIn(str(self.root), store.error)
                self.assertRaises(ImportPolicyError, store.set_enabled, True)
                self.assertEqual(self.path.read_bytes(), raw)

    def test_external_corruption_after_read_is_not_overwritten(self):
        store = ImportPolicyStore(self.path)
        self.write(b'broken external edit')
        self.assertRaises(ImportPolicyError, store.set_enabled, False)
        self.assertEqual(store.snapshot(), {'enabled': False})
        self.assertEqual(self.path.read_bytes(), b'broken external edit')

    def test_atomic_failure_preserves_old_enabled_state_and_removes_temporary(self):
        store = ImportPolicyStore(self.path)
        store.set_enabled(False)
        before = self.path.read_bytes()
        with mock.patch.object(Path, 'replace', side_effect=PermissionError('fixture failed rename')):
            self.assertRaises(ImportPolicyError, store.set_enabled, True)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(store.snapshot(), {'enabled': False})
        self.assertEqual(list(self.path.parent.glob('*.tmp')), [])

    def test_unreadable_file_is_disabled_and_read_error_is_safe(self):
        with mock.patch.object(import_policy, 'read', side_effect=PermissionError('secret local path')):
            store = ImportPolicyStore(self.path)
            self.assertEqual(store.snapshot(), {'enabled': False})
            self.assertNotIn('secret local path', store.error)
            self.assertRaises(ImportPolicyError, store.set_enabled, True)
        self.assertFalse(self.path.exists())

    def test_file_and_parent_symlinks_reject_writes(self):
        original = self.root / 'owner-policy.json'
        original.write_bytes(b'{"schema":1,"enabled":true}')
        self.path.parent.mkdir()
        try:
            self.path.symlink_to(original)
        except OSError:
            self.skipTest('Symlinks unavailable')
        store = ImportPolicyStore(self.path)
        self.assertEqual(store.snapshot(), {'enabled': False})
        self.assertRaises(ImportPolicyError, store.set_enabled, False)
        self.assertEqual(original.read_bytes(), b'{"schema":1,"enabled":true}')
        linked = self.root / 'linked-state'
        linked.symlink_to(self.path.parent, target_is_directory=True)
        linked_store = ImportPolicyStore(linked / 'another.json')
        self.assertEqual(linked_store.snapshot(), {'enabled': False})
        self.assertRaises(ImportPolicyError, linked_store.set_enabled, True)

    def test_stale_instance_cas_refuses_until_snapshot_refreshed(self):
        first, second = ImportPolicyStore(self.path), ImportPolicyStore(self.path)
        first.set_enabled(False)
        before = self.path.read_bytes()
        self.assertRaises(ImportPolicyError, second.set_enabled, True)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(second.snapshot(), {'enabled': False})
        self.assertEqual(second.set_enabled(True), {'enabled': True})
        self.assertEqual(first.snapshot(), {'enabled': True})

    def test_two_concurrent_instances_cannot_silently_overwrite(self):
        stores = [ImportPolicyStore(self.path), ImportPolicyStore(self.path)]
        barrier = threading.Barrier(2)
        results = []
        def change(store):
            barrier.wait(timeout=3)
            try:
                store.set_enabled(False)
            except ImportPolicyError:
                results.append('conflict')
            else:
                results.append('saved')
        threads = [threading.Thread(target=change, args=(store,)) for store in stores]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=5)
            self.assertFalse(thread.is_alive())
        self.assertCountEqual(results, ['saved', 'conflict'])
        self.assertEqual(ImportPolicyStore(self.path).snapshot(), {'enabled': False})


if __name__ == '__main__':
    unittest.main()
