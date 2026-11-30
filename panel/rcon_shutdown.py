"""Fixed one-minute graceful shutdowns, bound to one observed server process."""
import json
import math
import re
from pathlib import Path
import socket
import struct
import threading
import time

SHUTDOWN_DELAY_SECONDS = 60
# Older Minecraft RCON implementations decode command bytes using the host's
# default charset. Keep the wire command ASCII and let Minecraft's JSON parser
# reconstruct the Chinese text; this works with both GBK and UTF-8 JVMs.
WARN_ONE = 'tellraw @a '+json.dumps({'text':'[Server] 服务器将在 1 分钟后保存并关闭。'},ensure_ascii=True,separators=(',',':'))
WARN_TEN = 'tellraw @a '+json.dumps({'text':'[Server] 服务器将在 10 秒后保存并关闭。'},ensure_ascii=True,separators=(',',':'))
# The gateway synchronizes only its owned lobby's validated UUID whitelist.
ALLOWED_COMMANDS = {WARN_ONE, WARN_TEN, 'list', 'save-all', 'stop', 'whitelist reload'}
SAFETY_TITLE = '服务器安全策略中心'
SAFETY_MESSAGE = '服务器正在使用，请等待玩家全部退出后关闭。'


class PlayersOnlineError(OSError):
    def __init__(self, count):
        self.count=count
        super().__init__(SAFETY_MESSAGE)


def parse_player_count(text):
    text=re.sub(r'\u00a7.', '', text)
    for pattern in (
        r'(?i)There are\s+(\d+)\s*(?:of a max of\s*|/|out of\s*)\d+\s+players? online',
        r'(?:当前|目前)?\s*有\s*(\d+)\s*(?:个|名|位)?\s*玩家在线',
    ):
        match=re.search(pattern,text)
        if match:
            return int(match[1])
    return None  # Unknown output must never be interpreted as an empty server.


def _exact(source, count):
    data = b''
    while len(data) < count:
        chunk = source.recv(count - len(data))
        if not chunk:
            raise EOFError('RCON connection closed')
        data += chunk
    return data


def _receive(source):
    length = struct.unpack('<i', _exact(source, 4))[0]
    if not 10 <= length <= 1024 * 1024:
        raise OSError('Invalid RCON response')
    packet = _exact(source, length)
    identifier,kind=struct.unpack('<ii', packet[:8])
    return identifier,kind,packet[8:-2].decode('utf-8',errors='replace')


def send_rcon(target, commands):
    """Authenticate once, then validate process identity before every fixed command."""
    if any(command not in ALLOWED_COMMANDS for command in commands):
        raise ValueError('Unsupported RCON operation')
    guard = target['guard']
    if not guard():
        raise OSError('Server process changed')
    with socket.create_connection((target['host'], target['port']), timeout=4) as source:
        def send(identifier, kind, value):
            payload = value.encode('utf-8')
            source.sendall(struct.pack('<iii', len(payload) + 10, identifier, kind) + payload + b'\0\0')
        auth_id = 831001
        send(auth_id, 3, target['password'])
        authenticated = False
        for _ in range(4):
            identifier, kind, _ = _receive(source)
            if kind == 2:
                authenticated = identifier == auth_id
                break
        if not authenticated:
            raise OSError('RCON authentication failed')
        if not guard():
            raise OSError('Server process changed')
        responses=[]
        for index, command in enumerate(commands, 1):
            if not guard():
                raise OSError('Server process changed')
            if command=='stop':
                # Saving a large world may take time. Check again on this same
                # authenticated socket, so a player who joined during save-all
                # prevents shutdown too.
                probe=auth_id+500
                send(probe,2,'list')
                count=None
                for _ in range(4):
                    response_id,_,text=_receive(source)
                    if response_id==probe:
                        count=parse_player_count(text)
                        break
                if count is None:
                    raise OSError('Unable to confirm online player count')
                if count>0:
                    raise PlayersOnlineError(count)
                if not guard():
                    raise OSError('Server process changed')
            identifier = auth_id + index
            source.settimeout(30 if command in {'save-all','stop'} else 4)
            send(identifier, 2, command)
            try:
                for _ in range(4):
                    response_id, _, text = _receive(source)
                    if response_id == identifier:
                        responses.append(text)
                        break
                else:
                    raise OSError('RCON command was not acknowledged')
            except (EOFError, ConnectionResetError):
                if command != 'stop':
                    raise
        return responses


class ShutdownScheduler:
    def __init__(self, manager, state_path, clock=time.time, transport=send_rcon):
        self.manager, self.state_path = manager, Path(state_path)
        self.clock, self.transport = clock, transport
        self.lock = threading.RLock()
        self.plans = {}
        if self.state_path.exists():
            if self.state_path.stat().st_size > 65536:
                raise ValueError('Invalid shutdown state')
            loaded = json.loads(self.state_path.read_text('utf-8'))
            if not isinstance(loaded, dict):
                raise ValueError('Invalid shutdown state')
            for key, plan in loaded.items():
                if key not in manager.servers or not isinstance(plan, dict):
                    raise ValueError('Invalid shutdown target')
                if plan.get('status') not in {'scheduled','stopping','completed','cancelled','failed'}:
                    raise ValueError('Invalid shutdown status')
                if not isinstance(plan.get('deadline'), (int,float)) or not isinstance(plan.get('identity'), list) or not plan['identity']:
                    raise ValueError('Invalid shutdown plan')
                if not math.isfinite(plan['deadline']) or not isinstance(plan.get('message'),str) or len(plan['message'])>200:
                    raise ValueError('Invalid shutdown metadata')
                for item in plan['identity']:
                    if not isinstance(item,list) or len(item)!=2 or not isinstance(item[0],int) or item[0]<=0 or not isinstance(item[1],(int,float)):
                        raise ValueError('Invalid shutdown identity')
                if not isinstance(plan.get('notified',[]),list) or any(value not in ('five','one','ten') for value in plan.get('notified',[])):
                    raise ValueError('Invalid shutdown notifications')
                # Re-executing after an interrupted gateway shutdown is safe only
                # after the original PID and creation time have been revalidated.
                if plan['status']=='stopping':
                    plan['status']='scheduled'
                self.plans[key]=plan
        self._publish()

    def _publish(self):
        self.public={key:{k:plan[k] for k in ('status','deadline','message')} for key,plan in self.plans.items()}
        for key,plan in self.plans.items():
            if plan.get('code')=='players_online':
                self.public[key]['code']='players_online'

    def save(self):
        temporary=self.state_path.with_suffix('.tmp')
        temporary.write_text(json.dumps(self.plans,ensure_ascii=False),encoding='utf-8')
        temporary.replace(self.state_path)
        self._publish()

    def snapshot(self, key):
        # Saving a large world can take seconds; status polling must stay responsive
        # while the RCON worker waits. The published dictionary is replaced atomically.
        plan=self.public.get(key)
        return None if plan is None else dict(plan)

    def _target(self, key, identity=None):
        target=self.manager.shutdown_target(key,expected=identity)
        if target is None:
            return None
        original=[list(item) for item in target['identity']]
        target=dict(target)
        target['guard']=lambda: self.manager.shutdown_target(key,expected=original) is not None
        return target

    def _online(self,target):
        values=self.transport(target,['list'])
        count=parse_player_count('\n'.join(values or []))
        if count is None:
            raise OSError('Unable to confirm online player count')
        return count

    def request(self, key):
        with self.lock:
            if key not in self.manager.servers:
                return 404, {'error':'服务器不存在'}
            current=self.plans.get(key)
            if current and current['status'] in {'scheduled','stopping'}:
                return 202, self.snapshot(key)
            try:
                target=self._target(key)
                if target is None:
                    return 409, {'error':'服务器尚未就绪，或 RCON 暂不可用'}
                count=self._online(target)
                if count>0:
                    return 409,{'code':'players_online','title':SAFETY_TITLE,'error':SAFETY_MESSAGE}
                self.plans[key]={'status':'scheduled','deadline':self.clock()+SHUTDOWN_DELAY_SECONDS,
                                 'identity':[list(item) for item in target['identity']], 'notified':[],
                                 'message':'已安排 1 分钟后保存并关闭服务器'}
                try:
                    self.save()
                except Exception:
                    if current is None:
                        self.plans.pop(key,None)
                    else:
                        self.plans[key]=current
                    raise
                return 202,self.snapshot(key)
            except Exception:
                return 503,{'error':'无法确认在线人数，请稍后重试或检查 RCON'}

    def cancel(self, key):
        with self.lock:
            if key not in self.manager.servers:
                return 404,{'error':'服务器不存在'}
            plan=self.plans.get(key)
            if not plan or plan['status']!='scheduled':
                return 409,{'error':'当前没有可取消的关服倒计时'}
            previous=dict(plan)
            plan.update(status='cancelled',message='已取消定时关服')
            try:
                self.save()
            except Exception:
                self.plans[key]=previous
                return 503,{'error':'取消关服未能保存，请稍后重试'}
            return 200,self.snapshot(key)

    def tick(self):
        with self.lock:
            for key,plan in list(self.plans.items()):
                if plan['status']=='stopping':
                    alive=getattr(self.manager,'shutdown_alive',lambda identity: self.manager.shutdown_target(key,expected=identity) is not None)(plan['identity'])
                    if alive is False:
                        plan.update(status='completed',message='服务器已保存并关闭')
                        self.save()
                    elif self.clock()-plan.get('sent_at',self.clock())>60:
                        plan.update(status='failed',message='关服仍未完成，请在主机检查控制台')
                        self.save()
                    continue
                if plan['status']!='scheduled':
                    continue
                target=self._target(key,plan['identity'])
                if target is None:
                    plan.update(status='cancelled',message='服务器已退出或更换进程，原关服计划已取消')
                    self.save()
                    continue
                remaining=plan['deadline']-self.clock()
                try:
                    if remaining<=0:
                        count=self._online(target)
                        if count>0:
                            raise PlayersOnlineError(count)
                        plan.update(status='stopping',message='正在保存并关闭服务器',sent_at=self.clock())
                        self.save()
                        self.transport(target,['save-all','stop'])
                    else:
                        notice = ('ten',WARN_TEN) if remaining<=10 else ('one',WARN_ONE)
                        if notice[0] not in plan.get('notified',[]):
                            plan.setdefault('notified',[]).append(notice[0])
                            self.save()
                            self.transport(target,[notice[1]])
                except PlayersOnlineError:
                    plan.update(status='cancelled',code='players_online',message=SAFETY_MESSAGE)
                    self.save()
                except Exception:
                    if remaining<=0:
                        plan.update(status='failed',message='关服连接失败，请在主机检查；不会强制结束进程')
                    else:
                        plan['message']='关服倒计时继续，广播提醒暂时不可用'
                    self.save()

    def run(self, stop_event):
        while not stop_event.wait(1):
            try:
                self.tick()
            except Exception:
                # A failed observation never authorizes a different target.
                import logging
                logging.getLogger('mc-start').exception('Shutdown schedule check failed')
