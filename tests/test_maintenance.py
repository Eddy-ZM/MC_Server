"""Temporary maintenance state only; never toggles the deployed website."""
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock

import maintenance
from maintenance import MaintenanceError, MaintenanceStore


class MaintenanceTests(unittest.TestCase):
    def setUp(self):
        temporary = self.enterContext(tempfile.TemporaryDirectory(prefix='maintenance-tests-'))
        self.root = Path(temporary).resolve()
        self.path = self.root / 'state' / 'maintenance.json'

    def write(self, value):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_bytes(value)

    def test_missing_is_disabled_without_creating_state(self):
        value = MaintenanceStore(self.path).snapshot()
        self.assertEqual(value, {'enabled': False, 'retry_after': 300, 'message': maintenance.MESSAGE})
        self.assertFalse(self.path.exists())

    def test_toggle_persists_across_restart_and_writes_only_public_state_fields(self):
        store = MaintenanceStore(self.path)
        self.assertTrue(store.set_enabled(True)['enabled'])
        self.assertEqual(json.loads(self.path.read_bytes()), {'schema': 1, 'enabled': True})
        restarted = MaintenanceStore(self.path)
        self.assertTrue(restarted.snapshot()['enabled'])
        self.assertFalse(restarted.set_enabled(False)['enabled'])
        self.assertFalse(MaintenanceStore(self.path).snapshot()['enabled'])

    def test_repeated_toggles_are_idempotent(self):
        store = MaintenanceStore(self.path)
        with mock.patch.object(maintenance, 'replace', wraps=maintenance.replace) as replace:
            store.set_enabled(False)
            replace.assert_not_called()
            store.set_enabled(True)
            first = self.path.read_bytes()
            store.set_enabled(True)
            self.assertEqual(replace.call_count, 1)
            self.assertEqual(self.path.read_bytes(), first)

    def test_set_requires_actual_boolean(self):
        store = MaintenanceStore(self.path)
        for value in (0, 1, 'true', 'false', None, [], {}):
            with self.subTest(value=value):
                self.assertRaises(MaintenanceError, store.set_enabled, value)
        self.assertFalse(store.snapshot()['enabled'])
        self.assertFalse(self.path.exists())

    def test_corruption_and_wrong_boolean_fail_closed_without_overwrite(self):
        cases = (b'{', b'[]', b'null', b'{"schema":true,"enabled":false}',
                 b'{"schema":1,"enabled":0}', b'{"schema":1,"enabled":"false"}',
                 b'{"schema":2,"enabled":false}', b'{"schema":1,"enabled":false,"actor":"secret"}',
                 b'{"schema":1,"enabled":false,"enabled":true}', b'\xff', b'x' * 4097)
        for raw in cases:
            with self.subTest(raw=raw[:80]):
                self.write(raw)
                store = MaintenanceStore(self.path)
                self.assertTrue(store.snapshot()['enabled'])
                self.assertIsNotNone(store.error)
                self.assertRaises(MaintenanceError, store.set_enabled, False)
                self.assertEqual(self.path.read_bytes(), raw)

    def test_external_corruption_after_valid_read_is_preserved(self):
        store = MaintenanceStore(self.path)
        self.write(b'broken external state')
        self.assertRaises(MaintenanceError, store.set_enabled, True)
        self.assertTrue(store.snapshot()['enabled'])
        self.assertEqual(self.path.read_bytes(), b'broken external state')

    def test_atomic_rename_failure_preserves_old_state_and_cleans_temporary(self):
        store = MaintenanceStore(self.path)
        store.set_enabled(True)
        before = self.path.read_bytes()
        with mock.patch.object(Path, 'replace', side_effect=PermissionError('fixture rename denied')):
            self.assertRaises(MaintenanceError, store.set_enabled, False)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertTrue(store.snapshot()['enabled'])
        self.assertEqual(list(self.path.parent.glob('*.tmp')), [])

    def test_unreadable_state_fails_closed_and_cannot_write(self):
        with mock.patch.object(maintenance, 'read', side_effect=PermissionError('fixture denied')):
            store = MaintenanceStore(self.path)
            self.assertTrue(store.snapshot()['enabled'])
            self.assertRaises(MaintenanceError, store.set_enabled, False)
        self.assertFalse(self.path.exists())

    def test_symlink_file_and_parent_are_rejected(self):
        target = self.root / 'real.json'
        target.write_bytes(b'{"schema":1,"enabled":false}')
        self.path.parent.mkdir()
        try:
            self.path.symlink_to(target)
        except OSError:
            self.skipTest('Symlinks unavailable')
        store = MaintenanceStore(self.path)
        self.assertTrue(store.snapshot()['enabled'])
        self.assertRaises(MaintenanceError, store.set_enabled, False)
        self.assertEqual(target.read_bytes(), b'{"schema":1,"enabled":false}')
        linked = self.root / 'linked-state'
        linked.symlink_to(self.path.parent, target_is_directory=True)
        parent_store = MaintenanceStore(linked / 'another.json')
        self.assertTrue(parent_store.snapshot()['enabled'])
        self.assertRaises(MaintenanceError, parent_store.set_enabled, True)

    def test_snapshot_refreshes_external_change_and_stale_cas_never_overwrites(self):
        first, second = MaintenanceStore(self.path), MaintenanceStore(self.path)
        first.set_enabled(True)
        before = self.path.read_bytes()
        self.assertRaises(MaintenanceError, second.set_enabled, False)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertTrue(second.snapshot()['enabled'])
        self.assertFalse(second.set_enabled(False)['enabled'])
        self.assertFalse(first.snapshot()['enabled'])

    def test_concurrent_instances_have_only_one_successful_stale_write(self):
        stores = [MaintenanceStore(self.path), MaintenanceStore(self.path)]
        barrier = threading.Barrier(2)
        results = []
        def change(store):
            barrier.wait(timeout=3)
            try:
                store.set_enabled(True)
            except MaintenanceError:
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
        self.assertTrue(MaintenanceStore(self.path).snapshot()['enabled'])

    def test_page_is_utf8_with_local_recovery_script_retry_and_admin_entry(self):
        page = maintenance.maintenance_page()
        self.assertIsInstance(page, bytes)
        text = page.decode('utf-8')
        for value in ('503 Service Unavailable', maintenance.MESSAGE, 'href="/"', 'href="/admin?login=1"', 'width=device-width', '<style>'):
            self.assertIn(value, text)
        self.assertIn('<script defer src="/maintenance.js"></script>', text)
        self.assertIn('data-maintenance-page="true"', text)
        self.assertNotIn('https://', text)
        self.assertNotIn('http://', text)


if __name__ == '__main__':
    unittest.main()
