"""Config normalization must never bless a changed network or auth setting."""
import hashlib
import unittest

from gateway_proxy_config import recognized_velocity_rewrite


OLD = b'''config-version = "2.7"
bind = "100.100.100.100:25565"
motd = "Minecraft World Selector"
online-mode = true
force-key-authentication = true
player-info-forwarding-mode = "legacy"
forwarding-secret-file = "forwarding.secret"
announce-forge = true
[servers]
lobby = "127.0.0.1:32000"
world-1 = "127.0.0.1:32001"
try = ["lobby"]
[forced-hosts]
"100.100.100.100" = ["lobby"]
[advanced]
login-ratelimit = 0
bungee-plugin-message-channel = true
show-ping-requests = false
[query]
enabled = false
'''
MIGRATED = OLD.replace(b'"2.7"', b'"2.8"') + b'''\n[packet-limiter]
interval = 7
packets-per-second = -1
bytes-per-second = -1
decompressed-bytes-per-second = 5242880
'''


class ProxyConfigTests(unittest.TestCase):
    def setUp(self):
        self.expected = hashlib.sha256(OLD).hexdigest()

    def test_exact_known_bytes_and_safe_28_migration_are_recognized(self):
        self.assertTrue(recognized_velocity_rewrite(OLD, self.expected))
        self.assertTrue(recognized_velocity_rewrite(MIGRATED, self.expected))

    def test_migration_formatting_and_comments_do_not_change_semantics(self):
        rewritten = MIGRATED.replace(b' = ', b'=').replace(b'\n[', b'\n\n[') + b'# Velocity generated this comment\n'
        self.assertTrue(recognized_velocity_rewrite(rewritten, self.expected))

    def test_each_auth_and_network_change_is_rejected(self):
        for before, after in ((b'online-mode = true', b'online-mode = false'),
                              (b'force-key-authentication = true', b'force-key-authentication = false'),
                              (b'player-info-forwarding-mode = "legacy"', b'player-info-forwarding-mode = "modern"'),
                              (b'100.100.100.100:25565', b'0.0.0.0:25565'),
                              (b'127.0.0.1:32001', b'127.0.0.1:32002'),
                              (b'127.0.0.1:32001', b'192.168.1.5:32001'),
                              (b'forwarding.secret', b'other.secret'),
                              (b'try = ["lobby"]', b'try = ["world-1"]'),
                              (b'show-ping-requests = false', b'show-ping-requests = true'),
                              (b'enabled = false', b'enabled = true')):
            with self.subTest(before=before):
                self.assertFalse(recognized_velocity_rewrite(MIGRATED.replace(before, after), self.expected))

    def test_limiter_must_match_exact_pinned_defaults(self):
        for before, after in ((b'interval = 7', b'interval = 8'),
                              (b'packets-per-second = -1', b'packets-per-second = 100'),
                              (b'decompressed-bytes-per-second = 5242880', b'decompressed-bytes-per-second = -1')):
            self.assertFalse(recognized_velocity_rewrite(MIGRATED.replace(before, after), self.expected))

    def test_unknown_fields_and_toml_duplicates_are_rejected(self):
        for raw in (MIGRATED + b'new-unreviewed-option = true\n',
                    MIGRATED.replace(b'[query]', b'[query]\nport = 25565'),
                    MIGRATED.replace(b'online-mode = true', b'online-mode = true\nonline-mode = false')):
            self.assertFalse(recognized_velocity_rewrite(raw, self.expected))

    def test_untrusted_saved_hash_does_not_approve_an_otherwise_valid_migration(self):
        self.assertFalse(recognized_velocity_rewrite(MIGRATED, '0' * 64))
        self.assertFalse(recognized_velocity_rewrite(MIGRATED, None))

    def test_malformed_or_excessive_content_fails_closed(self):
        for raw in (None, b'not TOML', b'\xff', b'x' * (1024 * 1024 + 1)):
            self.assertFalse(recognized_velocity_rewrite(raw, self.expected))

    def test_server_key_order_does_not_let_unknown_mappings_match_old_hash(self):
        extra = MIGRATED.replace(b'try = ["lobby"]', b'world-2 = "127.0.0.1:32002"\ntry = ["lobby"]')
        self.assertFalse(recognized_velocity_rewrite(extra, self.expected))


if __name__ == '__main__':
    unittest.main()
