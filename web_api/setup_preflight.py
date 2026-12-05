"""Read-only checks for ownership, DNS, ports and shipped interface artifacts."""
from __future__ import annotations

from dataclasses import asdict, replace
import ipaddress
import json
from pathlib import Path
import re
import subprocess
import uuid

from .settings import WebSettings, load_settings
from .setup_options import SetupError, owned_paths
from .setup_system import system_path, verify_owned_file
from web_tools import compiler_rootfs, toolchain
from web_tools.distribution import check_installation_inputs, verify_release
from web_tools.editor_files import read_regular
from web_tools.package import digest
from web_tools.paths import atomic_write, canonical, local_path
from web_tools.project import ProjectStore

SETTINGS_PATH = 'private/settings.json'


class SettingsStore:
    def __init__(self, root):
        self.root = Path(root)

    def snapshot(self):
        path = local_path(self.root / 'web_runtime', SETTINGS_PATH)
        return asdict(load_settings(self.root)) if path.exists() else None

    def restore(self, value):
        path = local_path(self.root / 'web_runtime', SETTINGS_PATH)
        if value is None:
            path.unlink(missing_ok=True)
        else:
            value = dict(value, trusted_proxies=tuple(value['trusted_proxies']))
            atomic_write(path, canonical(asdict(WebSettings(**value))))

    def configure(self, options, instance, *, ready=False):
        self.restore(asdict(WebSettings(enabled=True, ready=ready, origin=options.public_url,
            bind=options.backend_bind, port=options.backend_port, trusted_proxies=options.trusted_proxies,
            installation_id=instance, proxy_mode=options.proxy)))


def publication(root):
    check_installation_inputs(root)
    store = ProjectStore(root)
    state = store.state()
    signed = store.candidate(state['published'])[1] if state['published'] else None
    return {'published': state['published'], 'manifest': signed, 'release': verify_release(root)}


def verify_endpoint(system, origin, expected, instance, root, *, nginx_configuration=None):
    from .static import localized_html, published_html
    kwargs = {'nginx_configuration': nginx_configuration} if nginx_configuration else {}
    try:
        health = json.loads(system.fetch(origin + '/api/v1/health', **kwargs))
        if (health.get('application') != 'gimnast' or type(health.get('api_version')) is not int
                or health['api_version'] != 1 or health.get('installation_id') != instance
                or health.get('published') != expected['published']):
            raise ValueError('wrong installation or publication')
        modules = json.loads(system.fetch(origin + '/api/v1/modules', **kwargs))
        if modules.get('contract_version') != 1 or not isinstance(modules.get('modules'), list):
            raise ValueError('wrong business API')
        content = system.fetch(origin + '/__gimnast__/', **kwargs)
        source = read_regular(root / 'web/prebuilt', 'index.html')
        if digest(source) != expected['release']['files']['index.html']['sha256'] or content != localized_html(source):
            raise ValueError('wrong service interface')
        # The empty state is expected. No product is created to satisfy a probe.
        if expected['published']:
            _, _, files, _ = ProjectStore(root).candidate(expected['published'])
            if system.fetch(origin + '/', **kwargs) != localized_html(published_html(files['index.html'], expected['published'])):
                raise ValueError('wrong published UI')
    except (ValueError, KeyError, TypeError):
        raise SetupError('installation_mismatch', 'HTTPS не подтвердил эту установку, интерфейс и API.', stage='https', exit_code=4) from None


def listeners(system):
    result = []
    for line in system.run(['ss', '-H', '-ltnp']).stdout.splitlines():
        columns = line.split()
        if len(columns) < 5:
            raise SetupError('listeners_unknown', 'Не удалось разобрать список TCP listeners.')
        host, port = columns[3].rsplit(':', 1)
        host = host.strip('[]').split('%', 1)[0]
        result.append({'host': '0.0.0.0' if host == '*' else host, 'port': int(port), 'process': ' '.join(columns[5:])})
    if system.which('docker'):
        rows = system.run(['docker', 'ps', '--format', '{{.Ports}}']).stdout
        for host, port in re.findall(r'(\[[^\]]+\]|[0-9.]+):(\d+)->\d+/tcp', rows):
            result.append({'host': host.strip('[]'), 'port': int(port), 'process': 'docker published port'})
    return result


def overlaps(first, second):
    first, second = ipaddress.ip_address(first), ipaddress.ip_address(second)
    return first == second or first.is_unspecified or second.is_unspecified


def nginx_preflight(system, options, paths, instance):
    for name in ('nginx', 'renew_service', 'renew_timer'):
        verify_owned_file(system, paths[name], instance)
    for name in ('certbot', 'acme'):
        target = system_path(system, paths[name])
        if target.exists():
            owner = target / '.gimnast-owner'
            if owner.is_symlink() or not owner.is_file() or owner.read_text().strip() != instance:
                raise SetupError('directory_collision', 'Системный каталог не принадлежит этой установке.')
    if not system.which('nginx'):
        return
    dump = system.run(['nginx', '-T'], check=False)
    if dump.returncode:
        raise SetupError('nginx_invalid', 'Существующая конфигурация Nginx не проходит проверку.')
    text = re.sub(r'#[^\n]*', '', dump.stdout)
    if re.search(r'\bstream\s*\{', text):
        raise SetupError('nginx_complex_configuration', 'Для конфигурации Nginx stream используйте внешний прокси.')
    context, directive, includes = [], [], []
    for token in re.findall(r'"[^"\n]*"|\'[^\'\n]*\'|[^\s{};#]+|[{};]|#[^\n]*', dump.stdout):
        if token.startswith('#'):
            continue
        if token == '{':
            context.append(directive[0] if directive else ''); directive = []
        elif token == '}':
            if context:
                context.pop()
            directive = []
        elif token == ';':
            if directive[:1] == ['include'] and context == ['http']:
                includes.extend(item.strip('"\'') for item in directive[1:])
            directive = []
        else:
            directive.append(token)
    if '/etc/nginx/conf.d/*.conf' not in includes:
        raise SetupError('nginx_include_missing', 'Нужен include /etc/nginx/conf.d/*.conf внутри http; основной конфиг не изменён.')
    chunks = re.split(r'^# configuration file (.+):\s*$', dump.stdout, flags=re.M)
    for index in range(1, len(chunks), 2):
        if chunks[index] == paths['nginx']:
            continue
        for names in re.findall(r'\bserver_name\s+([^;]+);', re.sub(r'#[^\n]*', '', chunks[index + 1])):
            for name in names.split():
                name = name.strip('"\'').lower()
                if (name == options.domain or name.startswith('~') or name.startswith('*.') and options.domain.endswith(name[1:])
                        or name.startswith('.') and (options.domain == name[1:] or options.domain.endswith(name))
                        or name.endswith('.*') and options.domain.startswith(name[:-1])):
                    raise SetupError('server_name_conflict', 'Домен пересекается с чужим virtual host; конфигурация не изменена.')


def certificate_name(domain):
    return 'web-' + digest(domain.encode('ascii'))


def usable_certificate(system, paths, domain, *, min_days=30):
    from cryptography import x509
    from datetime import datetime, timedelta, timezone
    base = system_path(system, paths['certbot'])
    lineage = base / 'config/live' / certificate_name(domain)
    cert, key = lineage / 'fullchain.pem', lineage / 'privkey.pem'
    try:
        if not cert.resolve().is_relative_to(base.resolve()) or not key.resolve().is_relative_to(base.resolve()) or not key.is_file():
            return False
        value = x509.load_pem_x509_certificate(cert.read_bytes())
        names = value.extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(x509.DNSName)
        return set(names) == {domain} and value.not_valid_after_utc > datetime.now(timezone.utc) + timedelta(days=min_days)
    except (OSError, ValueError, x509.ExtensionNotFound):
        return False


def external_contract(options):
    host = '[' + options.backend_bind + ']' if ':' in options.backend_bind else options.backend_bind
    return {'upstream': f'http://{host}:{options.backend_port}', 'route': 'all paths unchanged, including /api/v1/ and extension webhooks',
            'headers': {'Host': options.public_url[8:], 'X-Forwarded-Host': options.public_url[8:], 'X-Forwarded-Proto': 'https',
                        'X-Forwarded-For': 'overwrite with the actual client IP; do not trust incoming values'},
            'max_body_bytes': 5 * 10 * 1024 * 1024 + 65536, 'proxy_read_timeout_seconds': 90,
            'cache': 'disabled for API, authenticated responses, HTML and previews',
            'upstream_access': 'restrict by firewall to the explicitly trusted private proxies',
            'telegram_login_origin': options.public_url, 'telegram_login_callback': options.public_url + '/api/v1/auth/telegram/callback'}


def preflight(root, options, system, store):
    expected, saved = publication(root), store.snapshot()
    if saved and saved['proxy_mode'] == 'managed-nginx' and options.proxy == 'external':
        raise SetupError('managed_proxy_retirement_required', 'Сначала выведите управляемый virtual host из эксплуатации; внешний прокси здесь не изменяется.')
    instance = saved['installation_id'] if saved and saved.get('installation_id') else uuid.uuid4().hex
    paths = owned_paths(instance)
    for command in ('ip', 'ss', 'systemctl'):
        if not system.which(command):
            raise SetupError('command_missing', 'Не найдена команда: ' + command)
    addresses = system.addresses()
    if options.backend_bind not in addresses:
        raise SetupError('backend_address_missing', 'Закрытый адрес отсутствует на сервере.')
    resolved = system.resolve(options.domain)
    if not resolved:
        raise SetupError('dns_unavailable', 'DNS не возвращает A/AAAA домена.')
    if options.proxy == 'managed-nginx' and any(address not in addresses for address in resolved):
        raise SetupError('dns_address_mismatch', 'Все A/AAAA должны указывать на адреса этого сервера.', details={'dns': resolved, 'server': addresses})
    if options.listen_address and not ipaddress.ip_address(options.listen_address).is_unspecified and options.listen_address not in addresses:
        raise SetupError('listen_address_missing', 'Публичный listen address отсутствует на сервере.')
    from bot.extensions.http import extension_http_configuration
    extension_enabled, extension_host, extension_port = extension_http_configuration()
    selected = options.backend_port or (saved['port'] if saved and saved['enabled'] else extension_port if extension_enabled else None)
    if extension_enabled and (options.backend_bind != extension_host or selected != extension_port):
        raise SetupError('extension_listener_conflict', 'Веб и extension webhooks должны использовать существующий общий listener.')
    occupied = listeners(system)
    pid = system.run(['systemctl', 'show', 'gimnast', '--property=MainPID', '--value'], check=False).stdout.strip()
    for port in [selected] if selected else range(18764, 18785):
        busy = [item for item in occupied if item['port'] == port and overlaps(item['host'], options.backend_bind)]
        own = bool(busy and pid.isdecimal() and int(pid) > 0 and all(re.search(r'\bpid=' + pid + r'[,)]', item['process']) for item in busy))
        if own or not busy and system.can_bind(options.backend_bind, port):
            options = replace(options, backend_port=port)
            break
    else:
        raise SetupError('backend_port_conflict', 'Внутренний порт занят; явно выбранный порт не изменён.')
    if options.proxy == 'managed-nginx':
        for command in ('systemd-analyze',) + (('apt-get',) if not system.which('nginx') or not system.which('certbot') else ()):
            if not system.which(command):
                raise SetupError('command_missing', 'Не найдена команда: ' + command)
        hosts = [options.listen_address] if options.listen_address else ['0.0.0.0', '::']
        if options.backend_port in {80, options.https_port} and any(overlaps(options.backend_bind, host) for host in hosts):
            raise SetupError('backend_port_conflict', 'Внутренний порт пересекается с публичным listener.')
        for item in occupied:
            if item['port'] in {80, options.https_port} and any(overlaps(item['host'], host) for host in hosts):
                if 'nginx' not in item['process'] or 'docker' in item['process']:
                    raise SetupError('public_port_conflict', 'Публичный TCP-порт занят другим сервисом.', details={'port': item['port'], 'address': item['host']})
        nginx_preflight(system, options, paths, instance)
        if not usable_certificate(system, paths, options.domain, min_days=-36500) and (not options.email or not options.agree_tos):
            raise SetupError('acme_arguments_required', 'Для выдачи сертификата нужны --email и явное --agree-tos.', stage='arguments', exit_code=2)
    try:
        compiler_rootfs.prerequisites()
    except (OSError, ValueError, subprocess.SubprocessError):
        raise SetupError(
            'compiler_host_unavailable',
            'Для сборки Кастомизатору нужны systemd 255+, cgroup v2 и системные средства изоляции.',
            stage='toolchain',
        ) from None
    tools = toolchain.describe(root)
    if tools['code'] == 'unavailable':
        raise SetupError('toolchain_unavailable',
            'Проверьте архитектуру Linux и файлы инструментов сборки в установленной версии.', stage='toolchain')
    facts = {'dns': resolved, 'server_addresses': addresses, 'routing': external_contract(options), 'toolchain': tools,
             'tls_renewal': 'managed' if options.proxy == 'managed-nginx' else 'external_owner',
             'project_exists': bool(expected['published']), 'installation_id': instance}
    return options, expected, instance, saved, paths, facts
