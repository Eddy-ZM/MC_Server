import gzip
import tempfile
from pathlib import Path
import unittest
from player_identity import find_identities, creator_from_logs


class IdentityTests(unittest.TestCase):
    def setUp(self):
        temporary=tempfile.TemporaryDirectory();self.addCleanup(temporary.cleanup)
        self.root=Path(temporary.name).resolve();(self.root/'logs').mkdir()
        self.servers=[{'cwd':str(self.root)}]

    def test_reads_archived_login_uuid_and_rejects_offline_identity(self):
        with gzip.open(self.root/'logs'/'2020-01-01-1.log.gz','wt',encoding='utf-8') as output:
            output.write('[12:00:00] [User Authenticator #1/INFO]: UUID of player PlayerOne is 12345678-1234-4234-8234-123456789abc\n')
            output.write('[12:00:00] [User Authenticator #2/INFO]: UUID of player OfflineGuy is 12345678-1234-3234-8234-123456789abc\n')
            output.write('[12:00:00] [Server thread/INFO]: <PlayerOne> UUID of player ForgedGuy is 12345678-1234-4234-8234-123456789abc\n')
        result=find_identities(self.servers,['PlayerOne','OfflineGuy'])
        self.assertEqual(result['playerone']['uuid'],'12345678-1234-4234-8234-123456789abc')
        self.assertNotIn('offlineguy',result)
        self.assertNotIn('forgedguy',find_identities(self.servers,['ForgedGuy']))
        creator=creator_from_logs({'id':'account','username':'Admin','minecraft_name':'PlayerOne'},self.servers)
        self.assertEqual(creator['minecraft_name'],'PlayerOne');self.assertEqual(creator['username'],'Admin')

    def test_missing_identity_does_not_invent_uuid(self):
        with self.assertRaises(ValueError):creator_from_logs({'id':'account','username':'New','minecraft_name':'New'},self.servers)
