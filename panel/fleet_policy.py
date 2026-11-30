"""Persist the owner's required whitelist policy without changing memberships."""
from datetime import datetime, timezone
import logging
from pathlib import Path

from startup_inventory import plain_properties, set_properties, atomic_bytes


def enforce_fleet_whitelists(manager, backup_root):
    backup = Path(backup_root) / ('whitelist-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ'))
    report = {'updated': [], 'failed': []}
    for server in manager.servers.values():
        try:
            path = plain_properties(server['cwd'])
            raw = path.read_bytes()
            replacement = set_properties(raw, {'white-list': b'true', 'enforce-whitelist': b'true', 'op-permission-level': b'4'})
            if raw != replacement:
                target = backup / server['id'] / 'server.properties'
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(raw)
                if path.read_bytes() != raw:
                    raise ValueError('Server configuration changed')
                atomic_bytes(path, replacement)
                report['updated'].append(server['id'])
        except (OSError, ValueError):
            report['failed'].append(server['id'])
            logging.getLogger('mc-start').warning('Whitelist policy could not be applied id=%s', server['id'])
    return report
