"""World operations serialized with launch, shutdown, imports and deletion."""
import logging
from world_store import WorldStore, WorldError

LOG = logging.getLogger('mc-start')
WAIT_MESSAGE = '请先关闭服务器并等待完全退出，再新建或切换存档'


class WorldManagement:
    def __init__(self, manager, shutdowns, action_lock):
        self.manager, self.shutdowns, self.action_lock = manager, shutdowns, action_lock

    def _stopped(self, entry):
        self.manager.discovery.scan(force=True)
        status = self.manager.status(entry)
        plan = self.shutdowns.snapshot(entry['id'])
        return (not self.manager.discovery.failed and status['can_start'] and
                status['state'] in {'stopped','ended'} and
                not (plan and plan['status'] in {'scheduled','stopping'}))

    def list(self, key):
        with self.action_lock, self.shutdowns.lock, self.manager.lock:
            entry = self.manager.servers.get(key)
            if entry is None:
                return 404, {'error':'服务器不存在'}
            store = WorldStore(entry)
            stopped = self._stopped(entry)
            if store.pending_recovery():
                if not stopped:
                    return 200, {'current_id':None,'worlds':[],'templates':[],
                                 'can_manage':False,'pending_recovery':True,
                                 'reason':'上次存档操作尚未完成，请关闭服务器后重新打开存档窗口'}
                store.recover()
            snapshot = store.snapshot()
            return 200, dict(snapshot, can_manage=stopped,
                             reason='' if stopped else WAIT_MESSAGE)

    def change(self, key, action, payload):
        with self.action_lock, self.shutdowns.lock, self.manager.lock:
            entry = self.manager.servers.get(key)
            if entry is None:
                return 404, {'error':'服务器不存在'}
            if not self._stopped(entry):
                return 409, {'error':WAIT_MESSAGE}
            self.manager.validate_server(entry)
            store = WorldStore(entry)
            store.recover()
            guard = lambda: self._stopped(entry)
            if action == 'create':
                snapshot = store.create(payload['name'], payload.get('template_id'), guard=guard)
                code, message = 201, '存档已创建并选中，下次开服时使用。'
            else:
                snapshot = store.switch(payload['world_id'], guard=guard)
                code, message = 200, '存档已切换，下次开服时使用。'
            return code, {'message':message, 'snapshot':snapshot}

    def recover_all(self):
        """Only unfinished world operations need attention on gateway startup."""
        for key in list(self.manager.servers):
            try:
                with self.action_lock, self.shutdowns.lock, self.manager.lock:
                    entry = self.manager.servers.get(key)
                    if entry is None:
                        continue
                    store = WorldStore(entry)
                    if store.pending_recovery():
                        if self._stopped(entry):
                            store.recover()
                        else:
                            LOG.warning('World recovery deferred until server is stopped id=%s',key)
            except Exception:
                LOG.exception('World recovery requires owner inspection id=%s',key)
