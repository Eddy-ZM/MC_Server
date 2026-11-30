import struct
import json
import unittest
from unittest.mock import Mock, patch

from rcon_shutdown import send_rcon, PlayersOnlineError, parse_player_count, WARN_ONE, WARN_TEN


class FakeSocket:
    def __init__(self, bad_auth=False, close_after=None, online=0):
        self.received=[]
        self.buffer=b''
        self.bad_auth=bad_auth
        self.close_after=close_after
        self.online=online

    def __enter__(self):return self
    def __exit__(self,*args):return None
    def settimeout(self,value):self.timeout=value

    def sendall(self,raw):
        length,identifier,kind=struct.unpack('<iii',raw[:12])
        assert length==len(raw)-4
        payload=raw[12:-2].decode('utf-8')
        self.received.append((kind,payload))
        if payload==self.close_after:
            return
        response_id=-1 if kind==3 and self.bad_auth else identifier
        response_kind=2 if kind==3 else 0
        body=(f'There are {self.online} of a max of 20 players online:'.encode('utf-8') if payload=='list' else b'')
        self.buffer+=struct.pack('<iii',len(body)+10,response_id,response_kind)+body+b'\0\0'

    def recv(self,count):
        # Deliberately fragment packets to exercise exact-length reads.
        count=min(count,3)
        value,self.buffer=self.buffer[:count],self.buffer[count:]
        return value


class RconTransportTests(unittest.TestCase):
    def setUp(self):
        self.guard=Mock(return_value=True)
        self.target={'host':'127.0.0.1','port':25591,'password':'fixture-password','guard':self.guard}

    def test_auth_only_sends_no_commands(self):
        source=FakeSocket()
        with patch('rcon_shutdown.socket.create_connection',return_value=source):send_rcon(self.target,[])
        self.assertEqual(source.received,[(3,'fixture-password')])
        self.assertEqual(self.guard.call_count,2)

    def test_save_and_stop_on_same_connection_in_order(self):
        source=FakeSocket()
        with patch('rcon_shutdown.socket.create_connection',return_value=source) as connect:
            send_rcon(self.target,['save-all','stop'])
        connect.assert_called_once()
        self.assertEqual(source.received,[(3,'fixture-password'),(2,'save-all'),(2,'list'),(2,'stop')])
        self.assertEqual(self.guard.call_count,5)
        self.assertEqual(source.timeout,30)

    def test_failed_auth_sends_no_commands(self):
        source=FakeSocket(bad_auth=True)
        with patch('rcon_shutdown.socket.create_connection',return_value=source),self.assertRaises(OSError):
            send_rcon(self.target,['stop'])
        self.assertEqual(len(source.received),1)

    def test_identity_change_after_auth_prevents_commands(self):
        source=FakeSocket()
        self.guard.side_effect=[True,False]
        with patch('rcon_shutdown.socket.create_connection',return_value=source),self.assertRaises(OSError):send_rcon(self.target,['stop'])
        self.assertEqual(len(source.received),1)

    def test_identity_change_after_save_prevents_stop(self):
        source=FakeSocket()
        self.guard.side_effect=[True,True,True,False]
        with patch('rcon_shutdown.socket.create_connection',return_value=source),self.assertRaises(OSError):send_rcon(self.target,['save-all','stop'])
        self.assertEqual(source.received,[(3,'fixture-password'),(2,'save-all')])

    def test_close_after_stop_is_normal_but_close_after_save_is_failure(self):
        source=FakeSocket(close_after='stop')
        with patch('rcon_shutdown.socket.create_connection',return_value=source):send_rcon(self.target,['save-all','stop'])
        source=FakeSocket(close_after='save-all')
        with patch('rcon_shutdown.socket.create_connection',return_value=source),self.assertRaises(EOFError):send_rcon(self.target,['save-all','stop'])

    def test_custom_commands_are_never_allowed(self):
        with patch('rcon_shutdown.socket.create_connection') as connect,self.assertRaises(ValueError):send_rcon(self.target,['op someone'])
        connect.assert_not_called()

    def test_online_players_seen_after_world_save_prevent_stop(self):
        source=FakeSocket(online=1)
        with patch('rcon_shutdown.socket.create_connection',return_value=source),self.assertRaises(PlayersOnlineError):
            send_rcon(self.target,['save-all','stop'])
        self.assertEqual(source.received,[(3,'fixture-password'),(2,'save-all'),(2,'list')])

    def test_player_count_parser_modern_legacy_and_chinese(self):
        for message,count in [('There are 0 of a max of 20 players online:',0),
                              ('There are 2/20 players online: A, B',2),
                              ('当前有 1 名玩家在线，最多有20名玩家。',1)]:
            self.assertEqual(parse_player_count(message),count)
        self.assertIsNone(parse_player_count('Unknown command'))

    def test_chinese_announcements_survive_legacy_gbk_and_modern_utf8_rcon_decoding(self):
        expected=('[Server] 服务器将在 1 分钟后保存并关闭。','[Server] 服务器将在 10 秒后保存并关闭。')
        for command,message in zip((WARN_ONE,WARN_TEN),expected):
            self.assertTrue(command.isascii())
            self.assertTrue(command.startswith('tellraw @a '))
            for charset in ('gbk','utf-8','cp1252'):
                decoded=command.encode('utf-8').decode(charset)
                self.assertEqual(json.loads(decoded[len('tellraw @a '):])['text'],message)
            source=FakeSocket()
            with patch('rcon_shutdown.socket.create_connection',return_value=source):
                send_rcon(self.target,[command])
            self.assertEqual(source.received[-1],(2,command))


if __name__=='__main__':unittest.main()
