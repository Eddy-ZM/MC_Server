"""Pinned Mixin dependencies for legacy Forge forwarding, without replacing mods.

BungeeForge publishes its own classes separately from its declared Mixin
dependency. The original pack is inspected read-only; a missing bootstrap is
provided only inside the private gateway copies.
"""
from pathlib import Path
import copy
import hashlib
import json
import re
import zipfile

from gateway_security import plain


class LegacySupportError(ValueError):
    pass


MIXIN = {
    '1.7.10': {
        'role': 'backend_support',
        'filename': 'mixin-0.7.11-20180703.121122-1.jar',
        'url': 'https://repo.spongepowered.org/repository/maven-public/org/spongepowered/mixin/0.7.11-SNAPSHOT/mixin-0.7.11-20180703.121122-1.jar',
        'sha256': 'da3d6e47b9c12b5a312d89b67bc27e2429d823c09cde8a90299e9fdcc4eefc20',
    },
    '1.12.2': {
        'role': 'backend_support',
        'filename': 'mixin-0.8.5.jar',
        'url': 'https://repo.spongepowered.org/repository/maven-public/org/spongepowered/mixin/0.8.5/mixin-0.8.5.jar',
        'sha256': 'ca15a907e4d1f6b38cefed51d7df96a83347dcfb0bc8ced53111519e991d887d',
    },
}
MAIN = {'1.7.10': 'cpw.mods.fml.relauncher.ServerLaunchWrapper',
        '1.12.2': 'net.minecraftforge.fml.relauncher.ServerLaunchWrapper'}
TWEAKER = 'org/spongepowered/asm/launch/MixinTweaker.class'


def _headers(raw):
    lines = raw.decode('utf-8', errors='replace').replace('\r\n', '\n').replace('\r', '\n').split('\n')
    unfolded = []
    for line in lines:
        if not line:
            break
        if line.startswith(' ') and unfolded:
            unfolded[-1] += line[1:]
        else:
            unfolded.append(line)
    return {key.casefold(): value.strip() for line in unfolded if ': ' in line
            for key, value in [line.split(': ', 1)]}


def _supplies_bootstrap(path, *, classpath=False):
    """A random library in mods is insufficient before Forge's tweaker phase."""
    path = plain(path, exists=True, directory=False)
    try:
        with zipfile.ZipFile(path) as archive:
            if len(archive.infolist()) > 100000:
                raise LegacySupportError('旧版组件内容超过安全分析上限')
            if TWEAKER not in archive.namelist():
                return False
            if classpath:
                return True
            try:
                info = archive.getinfo('META-INF/MANIFEST.MF')
            except KeyError:
                return False
            if info.file_size > 256 * 1024:
                raise LegacySupportError('旧版组件清单超过安全分析上限')
            headers = _headers(archive.read(info))
            return (headers.get('tweakclass') == 'org.spongepowered.asm.launch.MixinTweaker' or
                    bool(headers.get('fmlcoreplugin')))
    except zipfile.BadZipFile:
        # Pack validity is checked elsewhere; malformed jars never count as a
        # working bootstrap and never suppress a verified dependency.
        return False


def has_mixin_bootstrap(root, minecraft, launch_args=()):
    root = plain(Path(root), exists=True, directory=True)
    mods = plain(root / 'mods', exists=True, directory=True)
    count = 0
    for folder in (mods, mods / minecraft):
        if not folder.exists():
            continue
        plain(folder, exists=True, directory=True)
        for path in folder.iterdir():
            count += 1
            if count > 20000:
                raise LegacySupportError('旧版模组条目超过安全分析上限')
            if path.suffix.casefold() == '.jar' and path.is_file() and _supplies_bootstrap(path):
                return True
    # A dependency already listed by the owner-installed launch JAR is loaded
    # by Java before Forge processes BungeeForge's TweakClass.
    if len(launch_args) == 2 and launch_args[0] == '-jar':
        target = Path(launch_args[1])
        if target.is_absolute() or any(part in {'.', '..'} for part in target.parts):
            raise LegacySupportError('旧版启动路径无效')
        jar = plain(root / target, exists=True, directory=False)
        try:
            with zipfile.ZipFile(jar) as archive:
                info = archive.getinfo('META-INF/MANIFEST.MF')
                if info.file_size > 256 * 1024:
                    raise LegacySupportError('旧版启动清单超过安全分析上限')
                references = _headers(archive.read(info)).get('class-path', '').split()
            for item in references:
                relative = Path(item)
                if relative.is_absolute() or any(part in {'.', '..'} for part in relative.parts) or ':' in item or '\\' in item:
                    raise LegacySupportError('旧版启动依赖路径无效')
                dependency = jar.parent / relative
                if dependency.is_file() and _supplies_bootstrap(dependency, classpath=True):
                    return True
        except (zipfile.BadZipFile, KeyError):
            pass
    return False


def missing_mixin_artifact(entry, facts):
    minecraft = facts.get('minecraft')
    if facts.get('loader', facts.get('kind')) != 'forge' or minecraft not in MIXIN:
        return None
    if has_mixin_bootstrap(entry['cwd'], minecraft, facts.get('args', ())):
        return None
    return dict(MIXIN[minecraft])


def supplement_launch(launch, artifacts):
    """Use the normal Forge main with a hash-verified dependency on classpath."""
    result = dict(launch)
    result['args'] = list(launch['args'])
    minecraft = launch.get('minecraft')
    if launch.get('kind', launch.get('loader')) != 'forge' or minecraft not in MIXIN:
        return result
    pinned = MIXIN[minecraft]
    present = any(item.get('filename') == pinned['filename'] and item.get('sha256') == pinned['sha256']
                  for item in artifacts)
    if not present:
        return result
    if (len(result['args']) == 3 and result['args'][0] == '-cp' and
            result['args'][2] == MAIN[minecraft] and
            result['args'][1].startswith('mods/' + pinned['filename'] + ';')):
        target = result['args'][1].split(';', 1)[1]
    elif len(result['args']) == 2 and result['args'][0] == '-jar':
        target = result['args'][1]
    else:
        raise LegacySupportError('旧版启动方式无法安全补齐依赖，请检查入口运行文件')
    if (not isinstance(target, str) or Path(target).name != target or not target.endswith('.jar') or
            any(character in target for character in ';:\\')):
        raise LegacySupportError('旧版启动文件名无效')
    # These gateways run on Windows. A relative classpath keeps prepared and
    # newly synchronized copies independent from the staging directory name.
    result['args'] = ['-cp', 'mods/' + pinned['filename'] + ';' + target, MAIN[minecraft]]
    return result


UPGRADE_JOURNAL = '.gateway-legacy-support-upgrade.json'
UPGRADE_BACKUPS = '.gateway-legacy-support-backups'


def _stopped(guard):
    if not callable(guard) or not guard():
        raise LegacySupportError('请先完全停止入口和全部存档实例，再补齐旧版启动依赖')


def _dependency_pin(artifact):
    if not isinstance(artifact, dict):
        raise LegacySupportError('入口依赖修复记录无效')
    filename, checksum = artifact.get('filename'), artifact.get('sha256')
    if (not isinstance(filename, str) or
            not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._+~-]{0,170}[.]jar', filename) or
            not isinstance(checksum, str) or not re.fullmatch('[a-f0-9]{64}', checksum)):
        raise LegacySupportError('入口依赖文件名或校验记录无效')
    return {'filename': filename, 'sha256': checksum}


def _upgrade_description(manifest, *, mode='mixin', artifact=None):
    """Build the only manifest changes this compatibility transaction permits."""
    from gateway_instances import _relative
    old = manifest['launch_plan']
    updated = copy.deepcopy(manifest)
    if mode == 'mixin':
        minecraft = old.get('minecraft')
        if old.get('kind', old.get('loader')) != 'forge' or minecraft not in MIXIN:
            raise LegacySupportError('此入口不需要旧版启动依赖修复')
        pin = MIXIN[minecraft]
        updated['launch_plan'] = supplement_launch(old, [pin])
    elif mode == 'dependency':
        pin = _dependency_pin(artifact)
    else:
        raise LegacySupportError('入口依赖修复类型无效')
    relative_jar = 'mods/' + pin['filename']
    updated['base_integrity'][relative_jar] = pin['sha256']
    root = plain(Path(manifest['group_root']), exists=True, directory=True)
    targets = ['base-runtime/' + relative_jar]
    old_suffix = [*old['args'], 'nogui']
    new_suffix = [*updated['launch_plan']['args'], 'nogui']
    for instance in updated['instances'].values():
        relative = _relative(instance['relative_cwd'])
        cwd = plain(root / relative, exists=True, directory=True)
        if not cwd.is_relative_to(root / 'instances') or str(cwd) != instance['cwd']:
            raise LegacySupportError('旧版入口实例路径无效，未修改运行文件')
        if mode == 'mixin':
            args = instance['args']
            if len(args) < len(old_suffix) or args[-len(old_suffix):] != old_suffix:
                raise LegacySupportError('旧版入口启动参数已改变，未覆盖现有配置')
            instance['args'] = [*args[:-len(old_suffix)], *new_suffix]
        instance['launch_integrity'][relative_jar] = pin['sha256']
        targets.append((relative / relative_jar).as_posix())
    if len(targets) != len(set(targets)):
        raise LegacySupportError('旧版入口实例位置重复，未修改运行文件')
    return updated, pin, targets


def _upgrade_record(root):
    from gateway_instances import _bytes, _json
    journal = root / UPGRADE_JOURNAL
    raw = _bytes(journal) if journal.exists() else None
    if raw is None:
        return None
    try:
        record = json.loads(raw)
        fields = {'schema', 'kind', 'group_id', 'mode', 'old_sha256', 'new_sha256', 'artifact_filename', 'artifact_sha256', 'added_paths'}
        if set(record) != fields or record['schema'] != 1 or record['kind'] != 'legacy-support-upgrade':
            raise ValueError()
        if not all(isinstance(record[name], str) and re.fullmatch('[a-f0-9]{64}', record[name])
                   for name in ('old_sha256', 'new_sha256', 'artifact_sha256')):
            raise ValueError()
        old_raw = _bytes(root / UPGRADE_BACKUPS / (record['old_sha256'] + '.json'))
        new_raw = _bytes(root / UPGRADE_BACKUPS / (record['new_sha256'] + '.json'))
        if hashlib.sha256(old_raw).hexdigest() != record['old_sha256'] or hashlib.sha256(new_raw).hexdigest() != record['new_sha256']:
            raise ValueError()
        old, new = json.loads(old_raw), json.loads(new_raw)
        if old.get('group_root') != str(root) or old.get('group_id') != record['group_id']:
            raise ValueError()
        expected, pin, targets = _upgrade_description(old, mode=record['mode'],
            artifact={'filename': record['artifact_filename'], 'sha256': record['artifact_sha256']})
        if (new_raw != _json(expected) or old_raw != _json(old) or
                record['artifact_sha256'] != pin['sha256'] or record['artifact_filename'] != pin['filename']):
            raise ValueError()
        added = record['added_paths']
        if not isinstance(added, list) or len(added) != len(set(added)) or not set(added) <= set(targets):
            raise ValueError()
        return raw, record, old_raw, new_raw, old, new, pin
    except (OSError, KeyError, TypeError, ValueError, UnicodeError) as error:
        raise LegacySupportError('旧版依赖修复记录无效，全部文件已保留供管理员检查') from error


def recover_prepared_upgrade(group_root, expected_sha256, *, guard):
    """Recover against the manifest hash durably recorded by GatewayManager.

    An old recorded hash rolls back; a new recorded hash finishes the committed
    transaction. Call before the manager's ordinary manifest-hash comparison.
    """
    from gateway_instances import _bytes, _digest, _replace, _verify_base, validate_prepared_group
    root = plain(Path(group_root), exists=True, directory=True)
    loaded = _upgrade_record(root)
    if loaded is None:
        return None
    _stopped(guard)
    raw, record, old_raw, new_raw, old, new, pin = loaded
    path = root / 'gateway-group.json'
    current = _bytes(path)
    if expected_sha256 == record['new_sha256']:
        if current != new_raw:
            raise LegacySupportError('已提交的旧版依赖配置被修改，全部文件已保留')
        validate_prepared_group(new, verify_files=True)
        _verify_base(new)
        result = new
    elif expected_sha256 == record['old_sha256']:
        if current not in (old_raw, new_raw):
            raise LegacySupportError('旧版依赖修复遇到手动配置改动，全部文件已保留')
        # Verify every owned deletion before touching even the first file.
        additions = []
        for relative in record['added_paths']:
            target = plain(root / relative)
            if target.exists():
                if _digest(target) != pin['sha256']:
                    raise LegacySupportError('旧版依赖文件在恢复前被修改，全部文件已保留')
                additions.append(target)
        _stopped(guard)
        if current != old_raw:
            _replace(path, old_raw, current)
        for target in additions:
            before = _bytes(target)
            if hashlib.sha256(before).hexdigest() != pin['sha256']:
                raise LegacySupportError('旧版依赖文件在恢复时被修改，剩余文件已保留')
            _replace(target, None, before)
        validate_prepared_group(old, verify_files=True)
        _verify_base(old)
        result = old
    else:
        raise LegacySupportError('旧版依赖修复与入口登记冲突，全部文件已保留')
    _stopped(guard)
    _replace(root / UPGRADE_JOURNAL, None, raw)
    return result


def _install_prepared_artifact(manifest, artifact, *, guard, commit, mode):
    """Narrow, recoverable dependency retrofit; never replace a world or config.

    ``commit(new_manifest)`` must atomically persist the manager's new manifest
    hash, restoring its in-memory old record if persistence raises. A process
    crash leaves a journal; recover using the manager's durable expected hash.
    """
    from gateway_instances import _bytes, _digest, _json, _replace, _verify_base, validate_prepared_group
    _stopped(guard)
    if not callable(commit):
        raise LegacySupportError('入口依赖修复缺少可恢复的登记步骤')
    validate_prepared_group(manifest, verify_files=True)
    base = _verify_base(manifest)
    root = plain(Path(manifest['group_root']), exists=True, directory=True)
    if (root / UPGRADE_JOURNAL).exists():
        raise LegacySupportError('入口依赖修复尚待恢复，请先检查入口登记')
    if mode == 'mixin':
        launch = manifest['launch_plan']
        if has_mixin_bootstrap(base, launch['minecraft'], launch['args']):
            return manifest
    updated, pin, targets = _upgrade_description(manifest, mode=mode, artifact=artifact)
    if any(artifact.get(name) != pin[name] for name in ('filename', 'sha256')):
        raise LegacySupportError('入口依赖不是已核对的版本')
    source = plain(Path(artifact['path']), exists=True, directory=False)
    if _digest(source) != pin['sha256']:
        raise LegacySupportError('入口依赖校验失败，原入口保持不变')
    old_raw, new_raw = _json(manifest), _json(updated)
    if old_raw == new_raw:
        return manifest
    additions = []
    for relative in targets:
        target = plain(root / relative)
        if target.exists():
            if _digest(target) != pin['sha256']:
                raise LegacySupportError('已有同名依赖不同，未覆盖任何运行文件')
        else:
            additions.append(relative)
    old_sha, new_sha = hashlib.sha256(old_raw).hexdigest(), hashlib.sha256(new_raw).hexdigest()
    backups = plain(root / UPGRADE_BACKUPS)
    backups.mkdir(exist_ok=True)
    for checksum, value in ((old_sha, old_raw), (new_sha, new_raw)):
        backup = backups / (checksum + '.json')
        before = _bytes(backup) if backup.exists() else None
        if before is None:
            _replace(backup, value, None)
        elif before != value:
            raise LegacySupportError('旧版依赖备份存在冲突，原入口保持不变')
    record = {'schema': 1, 'kind': 'legacy-support-upgrade', 'group_id': manifest['group_id'], 'mode': mode,
              'old_sha256': old_sha, 'new_sha256': new_sha, 'artifact_filename': pin['filename'],
              'artifact_sha256': pin['sha256'], 'added_paths': additions}
    journal = _json(record)
    _stopped(guard)
    _replace(root / UPGRADE_JOURNAL, journal, None)
    try:
        payload = _bytes(source)
        if hashlib.sha256(payload).hexdigest() != pin['sha256']:
            raise LegacySupportError('入口依赖在复制前被修改')
        for relative in additions:
            _stopped(guard)
            _replace(root / relative, payload, None)
        _stopped(guard)
        _replace(root / 'gateway-group.json', new_raw, old_raw)
        validate_prepared_group(updated, verify_files=True)
        _verify_base(updated)
        _stopped(guard)
        commit(updated)
    except Exception:
        recover_prepared_upgrade(root, old_sha, guard=guard)
        raise
    # Cleanup failure is recoverable with the now-durable new hash. Do not
    # roll back a manifest after its manager registration has been committed.
    _replace(root / UPGRADE_JOURNAL, None, journal)
    return updated


def upgrade_prepared_group(manifest, artifact, *, guard, commit):
    return _install_prepared_artifact(manifest, artifact, guard=guard, commit=commit, mode='mixin')


def install_prepared_dependency(manifest, artifact, *, guard, commit):
    """Install one resolver-verified dependency without changing launch arguments.

    Identity, game/loader compatibility and trusted download-source selection
    belong to the caller's fixed resolver. This layer rechecks content SHA and
    provides the same manifest CAS, backups, stop guard and crash recovery.
    """
    return _install_prepared_artifact(manifest, artifact, guard=guard, commit=commit, mode='dependency')
