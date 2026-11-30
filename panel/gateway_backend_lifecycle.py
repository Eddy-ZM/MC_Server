"""Watch selected worlds and repair confirmed dependencies without stopping a proxy.

This mixin deliberately never terminates a process or launches a whole gateway.
All mutation is serialized by GatewayManager's action/manager/state locks.
"""
from __future__ import annotations

import logging
import os
from pathlib import Path
import re
import threading
import uuid

from gateway_security import GatewayError, plain

LOG = logging.getLogger('mc-start')
START_TIMEOUT = 600
WORLD = re.compile(r'[1-9][0-9]{0,6}')
CONTACT = '请联系管理员检查。'


def _state(record):
    # Avoid an import cycle, and retain the manager's single process-identity
    # implementation (PID, creation time, working directory and executable).
    from gateway_manager import process_state
    return process_state(record)


class BackendLifecycle:
    def _all_backends_stopped(self, group):
        if group.get('backend_pending'):
            return False
        value = dict(group, root=str(Path(group['root']) / 'instances'),
                     processes={key: record for key, record in group.get('processes', {}).items()
                                if key != 'proxy'})
        return self._all_stopped(value)

    def track_backend_startup(self, key, identifier):
        if not isinstance(identifier, str) or not WORLD.fullmatch(identifier):
            return
        group = self.groups[key]
        record = group.get('processes', {}).get(identifier)
        if not record:
            raise GatewayError('无法记录存档启动进程身份')
        # _spawn_backend records the log offset BEFORE starting Java. Preserve
        # that value: replacing it here would lose a fast startup failure.
        group.setdefault('backend_startups', {})[identifier] = {
            'id': uuid.uuid4().hex, 'at': self.clock(),
            'pid': record.get('pid'), 'created': record.get('created'),
            'launch_id': group.get('launch_id'),
        }
        group.setdefault('failed_worlds', {}).pop(identifier, None)
        self._save()

    def can_ensure_backend(self, key, identifier):
        group = self.groups[key]
        if group.get('backend_repair'):
            return 202, {'ready': False, 'state': 'repairing',
                         'message': '正在检查并修复存档依赖，请稍候。'}
        if identifier in group.get('backend_pending', {}):
            return 202, {'ready': False, 'state': 'starting',
                         'message': '存档实例正在启动，请稍候。'}
        failure = group.get('failed_worlds', {}).get(identifier)
        if failure:
            public = self._public_failure({'failure': failure})
            message = public['message'] if public else '存档启动未完成，' + CONTACT
            return 503, {'ready': False, 'error': message, 'failure': public}
        return None

    def _backend_diagnosis(self, key, identifier):
        try:
            group = self.groups[key]
            record = group.get('startup_logs', {}).get(identifier)
            # Without an attempt boundary old crash messages cannot authorize
            # a new automatic dependency download.
            if not isinstance(record, dict):
                return None
            from gateway_instances import instance_log_path
            manifest = self._manifest(key)
            path = plain(instance_log_path(manifest, identifier), exists=True, directory=False)
            with path.open('rb') as stream:
                size = stream.seek(0, os.SEEK_END)
                offset = record.get('offset')
                if type(offset) is not int or not 0 <= offset <= size:
                    return None
                stream.seek(max(offset, size - 512 * 1024))
                text = stream.read(512 * 1024).decode('utf-8', 'replace')
            from gateway_diagnostics import diagnose_startup
            return diagnose_startup(text, minecraft=manifest.get('launch_plan', {}).get('minecraft'))
        except (ValueError, OSError, KeyError):
            return None

    def backend_failure(self, key, identifier, message):
        if not isinstance(identifier, str) or not WORLD.fullmatch(identifier):
            return None
        group = self.groups[key]
        existing = group.setdefault('failed_worlds', {}).get(identifier)
        if existing:
            return existing
        diagnosis = self._backend_diagnosis(key, identifier)
        # Only fixed messages and the bounded diagnostic parser reach the UI.
        text = '存档 #' + identifier + ' 启动未完成。'
        if '超时' in str(message):
            text = '存档 #' + identifier + ' 启动超时，600 秒内未能确认就绪；不会强制结束进程。'
        elif diagnosis and diagnosis.get('summary'):
            text += diagnosis['summary'][:250]
        text += CONTACT
        failure = {'id': uuid.uuid4().hex, 'kind': 'backend', 'message': text,
                   'occurred_at': self.clock()}
        if group.get('launch_id'):
            failure['launch_id'] = group['launch_id']
        group['failed_worlds'][identifier] = failure
        group['failure'] = failure
        group.setdefault('backend_startups', {}).pop(identifier, None)
        self._save()
        self._queue_backend_repair(key, identifier, diagnosis)
        return failure

    def tick_backends(self, key):
        group = self.groups[key]
        if group.get('shutdown', {}).get('status') in {'stopping', 'completed'}:
            return
        repair = group.get('backend_repair')
        if repair:
            identifier = repair.get('identifier')
            if (self._repair_current(key, repair) and repair.get('installed') is True
                    and (identifier in group.get('backend_pending', {})
                         or _state(group.get('processes', {}).get(identifier)) is True)):
                # Spawn itself has durable process/pending records. A crash
                # between that write and clearing the repair reservation must
                # resume observing that same child, not declare it failed or
                # attempt a second Java process.
                group.pop('backend_repair', None)
                group['progress'] = {}
                group.setdefault('failed_worlds', {}).pop(identifier, None)
                if (identifier not in group.get('backend_pending', {})
                        and identifier not in group.get('backend_startups', {})):
                    self.track_backend_startup(key, identifier)
                self._save()
                return
            threads = getattr(self, 'backend_repair_threads', {})
            thread = threads.get(key)
            if not thread or not thread.is_alive():
                # An interrupted website process leaves a durable reservation.
                # Re-run the same bounded repair, never add another history item.
                if self._repair_current(key, repair) and self._all_backends_stopped(group):
                    self._start_backend_repair_thread(key, repair)
                else:
                    self._finish_backend_repair_error(key, repair)
            return
        changed = False
        for identifier, attempt in list(group.get('backend_startups', {}).items()):
            record = group.get('processes', {}).get(identifier, {})
            if (attempt.get('launch_id') != group.get('launch_id') or
                    (attempt.get('pid'), attempt.get('created')) !=
                    (record.get('pid'), record.get('created'))):
                group['backend_startups'].pop(identifier, None)
                changed = True
                continue
            state = _state(record)
            if state is False:
                self.backend_failure(key, identifier, '存档进程意外退出')
            elif state is True:
                try:
                    self._backend_online(key, identifier)
                except (ValueError, OSError):
                    if self.clock() - attempt['at'] >= START_TIMEOUT:
                        self.backend_failure(key, identifier, '存档启动超时')
                else:
                    group['backend_startups'].pop(identifier, None)
                    changed = True
            elif self.clock() - attempt['at'] >= START_TIMEOUT:
                self.backend_failure(key, identifier, '存档进程身份无法确认，启动超时')
        if changed:
            self._save()

    def _queue_backend_repair(self, key, identifier, diagnosis):
        group = self.groups[key]
        if (not diagnosis or diagnosis.get('code') not in {'missing_mixin', 'missing_dependency'}
                or group.get('backend_repair') or not group.get('enabled')
                or group.get('shutdown', {}).get('status') in {'scheduled', 'stopping', 'completed'}
                or not self._all_backends_stopped(group)):
            return
        history = group.setdefault('backend_repair_history', {}).setdefault(identifier, [])
        identity = {name: diagnosis.get(name) for name in ('code', 'dependency', 'required_version')}
        if len(history) >= 3 or identity in history:
            return
        history.append(identity)
        repair = {'id': uuid.uuid4().hex, 'identifier': identifier,
                  'launch_id': group.get('launch_id'), 'diagnosis': identity}
        group['backend_repair'] = repair
        group['progress'] = {'stage': 'dependency_search', 'message': '正在匹配缺少的存档依赖，原存档保持不变',
                             'percent': None}
        self._save()
        self._start_backend_repair_thread(key, repair)

    def _repair_current(self, key, repair):
        group = self.groups.get(key, {})
        return (group.get('enabled') and group.get('backend_repair') == repair
                and group.get('launch_id') == repair.get('launch_id')
                and isinstance(repair.get('id'), str) and re.fullmatch('[a-f0-9]{32}', repair['id'])
                and isinstance(repair.get('identifier'), str) and WORLD.fullmatch(repair['identifier'])
                and repair.get('diagnosis', {}).get('code') in {'missing_mixin', 'missing_dependency'}
                and group.get('shutdown', {}).get('status') not in {'scheduled', 'stopping', 'completed'})

    def _start_backend_repair_thread(self, key, repair):
        if not hasattr(self, 'backend_repair_threads'):
            self.backend_repair_threads = {}
        thread = threading.Thread(target=self._backend_dependency_job, args=(key, repair), daemon=True)
        self.backend_repair_threads[key] = thread
        thread.start()

    def _backend_repair_manifest(self, key):
        from gateway_legacy_support import UPGRADE_JOURNAL, recover_prepared_upgrade
        group = self.groups[key]
        root = Path(group['root'])
        if (root / UPGRADE_JOURNAL).exists():
            recover_prepared_upgrade(root, group['manifest_sha256'],
                                     guard=lambda: self._all_backends_stopped(group))
        return self._manifest(key)

    def _backend_dependency_job(self, key, repair):
        try:
            with self.action_lock, self.manager.lock, self.lock:
                if not self._repair_current(key, repair):
                    return
                group = self.groups[key]
                if not self._all_backends_stopped(group):
                    raise GatewayError('存档进程仍在使用，暂不能修复依赖')
                manifest = self._backend_repair_manifest(key)
                launch = manifest.get('launch_plan', {})
                diagnosis = repair['diagnosis']
                if repair.get('installed') is True:
                    # The manifest SHA and this marker were persisted together
                    # at the transaction commit boundary. A website crash after
                    # installation must retry the world, not redownload a mod
                    # that the absence check now correctly finds installed.
                    self._retry_repaired_backend(key, repair, manifest)
                    return

            def progress(value):
                with self.lock:
                    if self._repair_current(key, repair):
                        self._progress_event(key, value)

            if diagnosis['code'] == 'missing_mixin':
                from gateway_legacy_support import MIXIN
                artifact = self._module().fetch_component(MIXIN[launch['minecraft']], self.cache, progress=progress)
            else:
                from gateway_dependency_resolver import resolve_dependency, ensure_dependency_absent
                ensure_dependency_absent(manifest, diagnosis.get('dependency'))
                artifact = resolve_dependency(diagnosis, minecraft=launch.get('minecraft'), loader=launch.get('kind'),
                                              cache=self.cache / 'dependencies', progress=progress)
            with self.action_lock, self.manager.lock, self.lock:
                if not self._repair_current(key, repair):
                    return
                group = self.groups[key]
                if not self._all_backends_stopped(group):
                    raise GatewayError('存档进程仍在使用，暂不能修复依赖')
                from gateway_legacy_support import upgrade_prepared_group, install_prepared_dependency
                install = upgrade_prepared_group if diagnosis['code'] == 'missing_mixin' else install_prepared_dependency
                self._progress(key, 'installing', '正在安装并校验已确认的存档依赖，原存档保持不变')

                def commit(result):
                    repair['installed'] = True
                    try:
                        self._commit_dependency_manifest(key, result)
                    except Exception:
                        repair.pop('installed', None)
                        raise

                updated = install(self._backend_repair_manifest(key), artifact,
                                  guard=lambda: self._all_backends_stopped(group),
                                  commit=commit)
                self._retry_repaired_backend(key, repair, updated)
        except Exception:
            LOG.exception('Selected world dependency repair incomplete id=%s world=%s', key, repair.get('identifier'))
            with self.lock:
                self._finish_backend_repair_error(key, repair)

    def _retry_repaired_backend(self, key, repair, manifest):
        group = self.groups[key]
        group.setdefault('failed_worlds', {}).pop(repair['identifier'], None)
        self._save()
        # The proxy and every other world retain their exact process. Only the
        # selected failed world is retried, with no full-group launch or stop.
        self._spawn_backend(key, repair['identifier'], manifest)
        group.pop('backend_repair', None)
        group['progress'] = {}
        self._save()

    def _finish_backend_repair_error(self, key, repair):
        group = self.groups.get(key, {})
        if group.get('backend_repair') != repair:
            return
        group.pop('backend_repair', None)
        group['progress'] = {}
        identifier = repair.get('identifier')
        # A repair failure is a separate completed operation, with one event ID
        # that remains stable on every subsequent poll or ensure request.
        failure = {'id': uuid.uuid4().hex, 'kind': 'backend',
                   'message': '存档 #' + str(identifier) + ' 自动依赖修复未完成；请检查兼容版本或文件占用。' + CONTACT,
                   'occurred_at': self.clock()}
        if group.get('launch_id'):
            failure['launch_id'] = group['launch_id']
        group.setdefault('failed_worlds', {})[identifier] = failure
        group['failure'] = failure
        self._save()
