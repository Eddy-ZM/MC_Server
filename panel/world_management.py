"""World operations serialized with launch, shutdown, imports and deletion."""
import logging
from pathlib import Path
from world_store import WorldStore, WorldError

LOG = logging.getLogger('mc-start')
WAIT_MESSAGE = '请先关闭服务器并等待完全退出，再新建、切换或删除存档'
WORLD_BACKUP_ROOT = Path(r'D:\MinecraftServer_Backup\worlds')


class WorldManagement:
    def __init__(self, manager, shutdowns, action_lock, *, backup_root=WORLD_BACKUP_ROOT):
        self.manager, self.shutdowns, self.action_lock = manager, shutdowns, action_lock
        self.backup_root = Path(backup_root)
        self.gateways = None

    def _store_entry(self,entry):
        return (self.gateways.world_entry(entry['id']) if self.gateways else None) or entry

    def _stopped(self, entry):
        self.manager.discovery.scan(force=True)
        status = self.manager.status(entry)
        plan = self.shutdowns.snapshot(entry['id'])
        return (not self.manager.discovery.failed and status['can_start'] and
                status['state'] in {'stopped','ended'} and
                not (plan and plan['status'] in {'scheduled','stopping'}))

    def list(self, key, *, is_admin=False):
        with self.action_lock, self.shutdowns.lock, self.manager.lock:
            entry = self.manager.servers.get(key)
            if entry is None:
                return 404, {'error':'服务器不存在'}
            store = WorldStore(self._store_entry(entry))
            stopped = self._stopped(entry)
            if store.pending_recovery():
                if not stopped:
                    return 200, {'current_id':None,'worlds':[],'templates':[],
                                 'can_manage':False,'pending_recovery':True,
                                 'can_rename':False,'can_delete':False,
                                 'reason':'上次存档操作尚未完成，请关闭服务器后重新打开存档窗口'}
                store.recover()
            snapshot = store.snapshot()
            return 200, dict(snapshot, can_manage=stopped, can_rename=True,
                             can_delete=bool(is_admin and stopped),
                             reason='' if stopped else WAIT_MESSAGE)

    def change(self, key, action, payload, *, actor_id=None):
        with self.action_lock, self.shutdowns.lock, self.manager.lock:
            entry = self.manager.servers.get(key)
            if entry is None:
                return 404, {'error':'服务器不存在'}
            if action == 'delete' and not actor_id:
                return 403, {'error':'只有管理员可以删除存档'}
            store_entry=self._store_entry(entry)
            store = WorldStore(store_entry)
            if action == 'rename':
                if store.pending_recovery():
                    if not self._stopped(entry):
                        return 409, {'error':'上次存档操作尚待恢复，请完全关服后重试'}
                    store.recover()
                return 200, {'message':'存档名称已修改。',
                             'snapshot':store.rename(payload['world_id'],payload['name'])}
            if not self._stopped(entry):
                return 409, {'error':WAIT_MESSAGE}
            self.manager.validate_server(store_entry)
            store.recover()
            guard = lambda: self._stopped(entry)
            if action == 'create':
                snapshot = store.create(payload['name'], payload.get('template_id'), guard=guard)
                code, message = 201, '存档已创建并选中，下次开服时使用。'
            elif action == 'switch':
                snapshot = store.switch(payload['world_id'], guard=guard)
                code, message = 200, '存档已切换，下次开服时使用。'
            elif action == 'delete':
                result = store.delete(payload['world_id'],backup_root=self.backup_root,
                                      server_root=Path(self.manager.config['server_root']),
                                      peers=list(self.manager.servers.values()),
                                      guard=guard,actor_id=actor_id)
                return 200, dict(result,message='存档已删除并保留完整备份。')
            else:
                return 400, {'error':'存档操作无效'}
            return code, {'message':message, 'snapshot':snapshot}

    def recover_all(self):
        """Only unfinished world operations need attention on gateway startup."""
        for key in list(self.manager.servers):
            try:
                with self.action_lock, self.shutdowns.lock, self.manager.lock:
                    entry = self.manager.servers.get(key)
                    if entry is None:
                        continue
                    store = WorldStore(self._store_entry(entry))
                    if store.pending_recovery():
                        if self._stopped(entry):
                            store.recover()
                        else:
                            LOG.warning('World recovery deferred until server is stopped id=%s',key)
            except Exception:
                LOG.exception('World recovery requires owner inspection id=%s',key)
