"""Protected snapshots of this installation's managed proxy and certificates."""
from __future__ import annotations

import base64
from pathlib import Path

from web_api.settings import load_settings
from web_api.setup_apply import FILES, _file, _restore_file, _restore_tree, _tree
from web_api.setup_options import marker, owned_paths
from web_api.setup_system import System, system_path, verify_owned_file
from web_tools.paths import relative_name

ENTRY = 'web-system.json'


def validate(value):
    if value is None:
        return
    if not isinstance(value, dict) or set(value) != {'instance_id', 'files', 'certificates', 'timer_enabled', 'timer_active', 'nginx_active'}:
        raise ValueError('invalid managed HTTPS backup')
    paths = owned_paths(value['instance_id'])
    if set(value['files']) != set(FILES) or any(type(value[name]) is not bool for name in ('timer_enabled', 'timer_active', 'nginx_active')):
        raise ValueError('invalid managed HTTPS backup fields')
    for item in value['files'].values():
        if item is None or not base64.b64decode(item['data'], validate=True).startswith(marker(value['instance_id']).encode()):
            raise ValueError('foreign managed configuration backup')
    tree = value['certificates']
    if not isinstance(tree, dict) or len(tree) > 5000:
        raise ValueError('invalid managed certificate inventory')
    total = 0
    for name, item in [*value['files'].items(), *tree.items()]:
        relative_name(name, hidden=True)
        if set(item) == {'link'}:
            link = Path(item['link'])
            if link.is_absolute() or not (Path(paths['certbot']) / name).parent.joinpath(link).resolve().is_relative_to(Path(paths['certbot'])):
                raise ValueError('certificate link escapes owned tree')
        elif set(item) == {'data', 'mode'} and type(item['mode']) is int and 0 <= item['mode'] <= 0o777:
            total += len(base64.b64decode(item['data'], validate=True))
        else:
            raise ValueError('invalid managed backup file')
    if total > 32 * 1024 * 1024 or base64.b64decode(tree['.gimnast-owner']['data'], validate=True).decode() != value['instance_id']:
        raise ValueError('invalid managed backup size or owner')


def capture(root, *, system=None):
    settings = load_settings(Path(root))
    if not settings.enabled or settings.proxy_mode != 'managed-nginx':
        return None
    system = system or System()
    paths = owned_paths(settings.installation_id)
    timer = paths['name'] + '-renew.timer'
    result = {'instance_id': settings.installation_id,
        'files': {name: _file(verify_owned_file(system, paths[name], settings.installation_id)) for name in FILES},
        'certificates': _tree(system_path(system, paths['certbot'])),
        'timer_enabled': system.enabled(timer), 'timer_active': system.active(timer), 'nginx_active': system.active('nginx')}
    validate(result)
    return result


def checkpoint(instance, *, system=None):
    system = system or System()
    paths = owned_paths(instance)
    timer = paths['name'] + '-renew.timer'
    return {'instance_id': instance,
        'files': {name: _file(verify_owned_file(system, paths[name], instance)) for name in FILES},
        'certificates': _tree(system_path(system, paths['certbot'])),
        'acme_existed': system_path(system, paths['acme']).exists(),
        'timer_enabled': system.enabled(timer), 'timer_active': system.active(timer), 'nginx_active': system.active('nginx')}


def restore_checkpoint(value, *, system=None):
    system = system or System()
    instance, paths = value['instance_id'], owned_paths(value['instance_id'])
    _restore_tree(system, paths['certbot'], value['certificates'], instance)
    for name, item in value['files'].items():
        _restore_file(verify_owned_file(system, paths[name], instance), item)
    if not value['acme_existed']:
        _restore_tree(system, paths['acme'], None, instance)
    system.run(['systemctl', 'daemon-reload'])
    timer = paths['name'] + '-renew.timer'
    system.run(['systemctl', 'enable' if value['timer_enabled'] else 'disable', timer], check=value['timer_enabled'])
    system.run(['systemctl', 'start' if value['timer_active'] else 'stop', timer], check=value['timer_active'])
    if value['nginx_active']:
        system.run(['nginx', '-t'])
        system.run(['systemctl', 'reload-or-restart', 'nginx'])
    else:
        system.run(['systemctl', 'stop', 'nginx'])


def _apply(value, system):
    instance = value['instance_id']
    paths = owned_paths(instance)
    for name in FILES:
        verify_owned_file(system, paths[name], instance)
    certs = system_path(system, paths['certbot'])
    if certs.exists() and (certs / '.gimnast-owner').read_text() != instance:
        raise ValueError('foreign certificate directory')
    _restore_tree(system, paths['certbot'], value['certificates'], instance)
    # Certificates use the same absolute webroot after an installation restore.
    from web_api.setup_apply import _owned_directory
    shared = system_path(system, '/var/lib/gimnast')
    shared.mkdir(parents=True, exist_ok=True, mode=0o755)
    acme = _owned_directory(system, paths['acme'], instance, mode=0o755)
    acme.parent.chmod(0o755)
    for name, item in value['files'].items():
        _restore_file(verify_owned_file(system, paths[name], instance), item)
    system.run(['nginx', '-t'])
    system.run(['systemctl', 'daemon-reload'])
    timer = paths['name'] + '-renew.timer'
    system.run(['systemctl', 'enable' if value['timer_enabled'] else 'disable', timer])
    system.run(['systemctl', 'start' if value['timer_active'] else 'stop', timer])
    if value['nginx_active']:
        system.run(['systemctl', 'reload-or-restart', 'nginx'])


def restore(value, *, system=None):
    validate(value)
    if value is None:
        return None
    system = system or System()
    before = checkpoint(value['instance_id'], system=system)
    try:
        _apply(value, system)
    except BaseException:
        restore_checkpoint(before, system=system)
        raise
    return before
