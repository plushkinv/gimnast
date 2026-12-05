"""Owned HTTPS configuration with write-ahead recovery and no product activation."""
from __future__ import annotations

import base64
from dataclasses import asdict
import json
from pathlib import Path
import shutil
import time

from .setup_options import SetupError, marker, owned_paths, result
from .setup_preflight import (SettingsStore, certificate_name, nginx_preflight, usable_certificate, verify_endpoint)
from .setup_system import NGINX_CONFIG_HEADER, System, setup_lock, system_path, verify_owned_file
from web_tools import toolchain
from web_tools.package import digest
from web_tools.paths import PROJECT_ROOT, atomic_write, canonical, local_path

JOURNAL = 'private/setup-transaction.json'
STATE = 'private/setup.json'
FILES = ('nginx', 'renew_service', 'renew_timer')


def _path(root, name):
    return local_path(Path(root) / 'web_runtime', name)


def _file(path):
    if not path.exists():
        return None
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 2 * 1024 * 1024:
        raise ValueError('unsafe setup file')
    return {'data': base64.b64encode(path.read_bytes()).decode(), 'mode': path.stat().st_mode & 0o777}


def _restore_file(path, value):
    if value is None:
        path.unlink(missing_ok=True)
    else:
        atomic_write(path, base64.b64decode(value['data'], validate=True), mode=value['mode'])


def _tree(path):
    """Certbot symlinks are allowed only within its own certificate directory."""
    if not path.exists():
        return None
    values, total = {}, 0
    for item in sorted(path.rglob('*')):
        name = item.relative_to(path).as_posix()
        if item.is_symlink():
            link = item.readlink()
            if link.is_absolute() or not item.resolve().is_relative_to(path.resolve()):
                raise ValueError('certificate link escapes its directory')
            values[name] = {'link': str(link)}
        elif item.is_file():
            values[name] = _file(item)
            total += item.stat().st_size
        elif not item.is_dir():
            raise ValueError('unexpected certificate file type')
        if len(values) > 5000 or total > 32 * 1024 * 1024:
            raise ValueError('certificate backup exceeds limits')
    return values


def _owned_directory(system, absolute, instance, *, mode):
    path = system_path(system, absolute)
    owner = path / '.gimnast-owner'
    if path.exists() and (owner.is_symlink() or not owner.is_file() or owner.read_text() != instance):
        raise SetupError('directory_collision', 'Каталог не принадлежит этой установке.')
    path.mkdir(parents=True, exist_ok=True, mode=mode)
    atomic_write(owner, instance.encode())
    return path


def _restore_tree(system, absolute, values, instance):
    path = system_path(system, absolute)
    if path.exists():
        _owned_directory(system, absolute, instance, mode=0o700)
        # The absolute destination was derived from the validated installation ID.
        shutil.rmtree(path)
    if values is not None:
        path.mkdir(parents=True, mode=0o700)
        for name, value in values.items():
            target = local_path(path, name, hidden=True)
            if 'link' in value:
                link = Path(value['link'])
                if link.is_absolute() or not (target.parent / link).resolve().is_relative_to(path.resolve()):
                    raise ValueError('invalid certificate recovery link')
                target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                target.symlink_to(link)
            else:
                _restore_file(target, value)


def _save(root, journal):
    atomic_write(_path(root, JOURNAL), canonical(journal))


def _snapshot(root, options, instance, saved, paths, system, metadata):
    managed = options.proxy == 'managed-nginx'
    services = {'gimnast': {'active': system.active('gimnast'), 'enabled': system.enabled('gimnast')},
                'gimnast-worker': {'active': system.active('gimnast-worker'), 'enabled': system.enabled('gimnast-worker')}}
    if managed:
        for service in ('nginx', paths['name'] + '-renew.timer'):
            services[service] = {'active': system.active(service), 'enabled': system.enabled(service)}
    files = {name: _file(verify_owned_file(system, paths[name], instance)) for name in FILES} if managed else {}
    value = {'format_version': 1, 'instance_id': instance, 'phase': 'applying', 'settings': saved,
             'files': files, 'allowed_files': {name: [item] for name, item in files.items()},
             'setup': _file(_path(root, STATE)), 'services': services, 'target': metadata,
             'certificates': _tree(system_path(system, paths['certbot'])) if managed else None,
             'acme_existed': system_path(system, paths['acme']).exists() if managed else False}
    _save(root, value)
    return value


def _write_owned(root, journal, system, paths, name, text):
    path = verify_owned_file(system, paths[name], journal['instance_id'])
    content = marker(journal['instance_id']) + text
    value = {'data': base64.b64encode(content.encode()).decode(), 'mode': 0o644}
    journal['allowed_files'][name].append(value)
    _save(root, journal)
    _restore_file(path, value)


def _restore(root, journal, system, store, *, startup=False):
    instance = journal['instance_id']
    paths = owned_paths(instance)
    if canonical(store.snapshot()) not in {canonical(journal['settings']), canonical(journal['target']['settings'])}:
        raise SetupError('recovery_conflict', 'Настройки приложения изменены после сбоя; восстановление остановлено.', stage='recovery', exit_code=4)
    # Validate every collision before changing anything. A newer administrator
    # edit keeps the journal pending for explicit repair instead of being lost.
    for name in journal['files']:
        if _file(verify_owned_file(system, paths[name], instance)) not in journal['allowed_files'][name]:
            raise SetupError('recovery_conflict', 'Файл изменён после сбоя; автоматическое восстановление остановлено.', stage='recovery', exit_code=4)
    for name, value in journal['files'].items():
        _restore_file(verify_owned_file(system, paths[name], instance), value)
    if journal['files']:
        _restore_tree(system, paths['certbot'], journal['certificates'], instance)
        if not journal['acme_existed'] and system_path(system, paths['acme']).exists():
            _restore_tree(system, paths['acme'], None, instance)
    store.restore(journal['settings'])
    _restore_file(_path(root, STATE), journal['setup'])
    system.run(['systemctl', 'daemon-reload'])
    for service, before in journal['services'].items():
        if startup and service in {'gimnast', 'gimnast-worker'}:
            continue
        system.run(['systemctl', 'enable' if before['enabled'] else 'disable', service], check=before['enabled'])
        if service == 'nginx' and before['active']:
            system.run(['nginx', '-t'])
            system.run(['systemctl', 'reload-or-restart', service])
        else:
            system.run(['systemctl', 'restart' if before['active'] else 'stop', service], check=before['active'], timeout=90)
    _path(root, JOURNAL).unlink()


def _finish(root, journal, store):
    target = journal['target']
    # Readiness and publication/enablement are different owners. No UI mutation.
    configured = dict(target['settings'], ready=True)
    store.restore(configured)
    atomic_write(_path(root, STATE), canonical(target))
    _path(root, JOURNAL).unlink()


def recover_interrupted_setup(root=PROJECT_ROOT, *, system=None, store=None, startup=False, locked=False):
    if not _path(root, JOURNAL).exists():
        return False
    if not locked:
        with setup_lock(root, optional=startup) as acquired:
            return recover_interrupted_setup(root, system=system, store=store, startup=startup, locked=True) if acquired else False
    system, store = system or System(), store or SettingsStore(root)
    path = _path(root, JOURNAL)
    if path.stat().st_size > 48 * 1024 * 1024:
        raise SetupError('invalid_journal', 'Журнал настройки повреждён.', stage='recovery', exit_code=4)
    journal = json.loads(path.read_bytes())
    paths = owned_paths(journal['instance_id'])
    if (journal.get('format_version') != 1 or journal.get('phase') not in {'verified', 'applying'}
            or journal['target']['owned'] != paths or set(journal['files']) not in (set(), set(FILES))
            or not set(journal['services']) <= {'gimnast', 'gimnast-worker', 'nginx', paths['name'] + '-renew.timer'}):
        raise SetupError('invalid_journal', 'Журнал настройки повреждён.', stage='recovery', exit_code=4)
    if journal['phase'] == 'verified':
        _finish(root, journal, store)
    else:
        _restore(root, journal, system, store, startup=startup)
    return True


def _listen(options, facts, port, suffix=''):
    hosts = [options.listen_address] if options.listen_address else ['0.0.0.0'] + (['::'] if any(':' in address for address in facts['server_addresses']) else [])
    return '\n'.join('    listen ' + ('[' + host + ']' if ':' in host else host) + ':' + str(port) + suffix + ';' for host in hosts)


def _http(options, paths, facts, *, redirect=False):
    return ('server {\n' + _listen(options, facts, 80) + '\n    server_name ' + options.domain + ';\n'
            '    location ^~ /.well-known/acme-challenge/ { root ' + paths['acme'] + '; default_type text/plain; }\n'
            + ('    location / { return 308 ' + options.public_url + '$request_uri; }\n' if redirect else '    location / { return 404; }\n') + '}\n')


def nginx_configuration(options, paths, facts, instance):
    cert = paths['certbot'] + '/config/live/' + certificate_name(options.domain)
    value = _http(options, paths, facts, redirect=True) + ('server {\n' + _listen(options, facts, options.https_port, ' ssl') + '\n'
        '    server_name ' + options.domain + ';\n    ssl_certificate ' + cert + '/fullchain.pem;\n'
        '    ssl_certificate_key ' + cert + '/privkey.pem;\n    ssl_protocols TLSv1.2 TLSv1.3;\n'
        '    client_max_body_size 51264k;\n    client_body_timeout 60s;\n'
        '    location / {\n        proxy_pass ' + facts['routing']['upstream'] + ';\n'
        '        proxy_http_version 1.1;\n        proxy_set_header Host ' + options.public_url[8:] + ';\n'
        '        proxy_set_header X-Forwarded-Host ' + options.public_url[8:] + ';\n'
        '        proxy_set_header X-Forwarded-Proto https;\n        proxy_set_header X-Forwarded-For $remote_addr;\n'
        '        proxy_set_header Connection "";\n        proxy_buffering off;\n        proxy_request_buffering off;\n'
        '        proxy_cache off;\n        proxy_read_timeout 90s;\n'
        '        proxy_hide_header ' + NGINX_CONFIG_HEADER + ';\n@PROOF@    }\n}\n')
    fingerprint = digest((marker(instance) + value.replace('@PROOF@', '')).encode())
    return value.replace('@PROOF@', '        add_header ' + NGINX_CONFIG_HEADER + ' "' + fingerprint + '" always;\n'), fingerprint


def _reload(system):
    system.run(['nginx', '-t'])
    system.run(['systemctl', 'reload' if system.active('nginx') else 'start', 'nginx'])


def _certbot(paths):
    return ['--config-dir', paths['certbot'] + '/config', '--work-dir', paths['certbot'] + '/work',
            '--logs-dir', paths['certbot'] + '/logs', '--non-interactive']


def _managed(root, options, paths, facts, system, journal, configuration):
    missing = [name for name in ('nginx', 'certbot') if not system.which(name)]
    if missing:
        system.run(['apt-get', 'update', '-qq'], timeout=600)
        system.run(['apt-get', 'install', '-y', '-o', 'Dpkg::Options::=--force-confold', *missing], timeout=600)
    nginx_preflight(system, options, paths, journal['instance_id'])
    _owned_directory(system, paths['certbot'], journal['instance_id'], mode=0o700)
    shared = system_path(system, '/var/lib/gimnast')
    shared.mkdir(mode=0o755, parents=True, exist_ok=True)
    if not shared.stat().st_mode & 0o001:
        raise SetupError('acme_parent_private', 'Nginx не может пройти через /var/lib/gimnast; чужие права доступа не изменены.')
    acme = _owned_directory(system, paths['acme'], journal['instance_id'], mode=0o755)
    # Nginx's unprivileged worker must traverse the dedicated challenge path.
    for folder in (acme, acme.parent):
        folder.chmod(0o755)
    if not usable_certificate(system, paths, options.domain):
        previous = journal['files']['nginx']
        old = base64.b64decode(previous['data']).decode() if previous else ''
        import re
        already_served = any(options.domain in names.split() for names in re.findall(r'\bserver_name\s+([^;]+);', old))
        if not already_served:
            _write_owned(root, journal, system, paths, 'nginx', old + '\n' + _http(options, paths, facts))
            _reload(system)
        if usable_certificate(system, paths, options.domain, min_days=-36500):
            system.run(['certbot', 'renew', *_certbot(paths), '--cert-name', certificate_name(options.domain),
                '--no-random-sleep-on-renew'], timeout=300)
        else:
            system.run(['certbot', 'certonly', *_certbot(paths), '--webroot', '--webroot-path', paths['acme'],
                '--cert-name', certificate_name(options.domain), '--domain', options.domain, '--email', options.email,
                '--agree-tos', '--keep-until-expiring'], timeout=300)
        if not usable_certificate(system, paths, options.domain, min_days=0):
            raise SetupError('certificate_unusable', 'Сертификат не соответствует домену или сроку.', stage='certificate', exit_code=4)
    _write_owned(root, journal, system, paths, 'nginx', configuration)
    _reload(system)
    hook = system.which('nginx') + ' -t && ' + system.which('systemctl') + ' reload nginx'
    command = [system.which('certbot'), 'renew', *_certbot(paths), '--cert-name', certificate_name(options.domain),
               '--no-random-sleep-on-renew', '--deploy-hook', hook]
    rendered = ' '.join('"' + value.replace('\\', '\\\\').replace('"', '\\"').replace('%', '%%') + '"' for value in command)
    service = '[Unit]\nDescription=Gimnast certificate renewal\n[Service]\nType=oneshot\nUMask=0077\nExecStart=' + rendered + '\n'
    timer = '[Unit]\nDescription=Gimnast certificate renewal timer\n[Timer]\nOnCalendar=daily\nRandomizedDelaySec=12h\nPersistent=true\n[Install]\nWantedBy=timers.target\n'
    _write_owned(root, journal, system, paths, 'renew_service', service)
    _write_owned(root, journal, system, paths, 'renew_timer', timer)
    system.run(['systemd-analyze', 'verify', paths['renew_service'], paths['renew_timer']])
    system.run(['systemctl', 'daemon-reload'])
    system.run(['systemctl', 'enable', '--now', paths['name'] + '-renew.timer'])
    system.run(['certbot', 'renew', *_certbot(paths), '--cert-name', certificate_name(options.domain), '--dry-run',
                '--no-random-sleep-on-renew', '--run-deploy-hooks', '--deploy-hook', hook], timeout=300)
    if not system.active(paths['name'] + '-renew.timer') or not system.enabled(paths['name'] + '-renew.timer'):
        raise SetupError('renewal_not_ready', 'Автоматическое продление не включено.', stage='renewal', exit_code=4)


def _verify_ready(system, options, expected, instance, root, fingerprint):
    deadline = time.monotonic() + 45
    while True:
        try:
            verify_endpoint(system, options.public_url, expected, instance, root, nginx_configuration=fingerprint)
            return
        except SetupError as error:
            if error.code not in {'https_unavailable', 'nginx_configuration_not_applied'} or time.monotonic() >= deadline:
                raise
            time.sleep(1)


def apply(root, checked, system, store):
    options, expected, instance, saved, paths, facts = checked
    # Prepare the editor before touching HTTPS, including when a site is already live.
    try:
        tools = toolchain.prepare(root)
        if not tools['ready']:
            raise ValueError('compiler preparation did not produce a ready toolchain')
    except toolchain.PREPARATION_ERRORS:
        raise SetupError(
            'toolchain_preparation_failed',
            'Не удалось подготовить инструменты сборки Кастомизатора. '
            'Проверьте доступ к nodejs.org и registry.npmjs.org и повторите web-setup.',
            stage='toolchain', exit_code=4,
        ) from None
    facts['toolchain'] = tools
    configuration, fingerprint = nginx_configuration(options, paths, facts, instance) if options.proxy == 'managed-nginx' else (None, None)
    from .settings import WebSettings
    settings = asdict(WebSettings(enabled=True, origin=options.public_url, bind=options.backend_bind, port=options.backend_port,
        trusted_proxies=options.trusted_proxies, installation_id=instance, proxy_mode=options.proxy))
    metadata = {'format_version': 1, 'instance_id': instance, 'owned': paths, 'settings': settings, 'options': asdict(options)}
    same = saved is not None and canonical(dict(saved, ready=False)) == canonical(settings)
    if same and saved['ready'] and system.active('gimnast'):
        managed_ready = (options.proxy == 'external' or usable_certificate(system, paths, options.domain)
            and system.active('nginx') and system.active(paths['name'] + '-renew.timer') and system.enabled(paths['name'] + '-renew.timer')
            and verify_owned_file(system, paths['nginx'], instance).read_text() == marker(instance) + configuration)
        if managed_ready:
            _verify_ready(system, options, expected, instance, root, fingerprint)
            return result(options, ok=True, code='ready', stage='complete', changed=tools['changed'], **facts)
    journal = _snapshot(root, options, instance, saved, paths, system, metadata)
    try:
        if options.proxy == 'managed-nginx':
            _managed(root, options, paths, facts, system, journal, configuration)
        store.configure(options, instance)
        system.run(['systemctl', 'restart', 'gimnast'], timeout=90)
        _verify_ready(system, options, expected, instance, root, fingerprint)
        journal['phase'] = 'verified'
        _save(root, journal)
        _finish(root, journal, store)
        return result(options, ok=True, code='ready', stage='complete', changed=True, **facts)
    except BaseException:
        if journal['phase'] == 'applying':
            _restore(root, journal, system, store)
        raise
