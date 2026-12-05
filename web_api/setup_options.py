"""Validated installer inputs; infrastructure identity is independent of a UI."""
from __future__ import annotations

from dataclasses import dataclass
import ipaddress
import re
from urllib.parse import urlsplit

from .settings import WebSettings, public_origin


class SetupError(Exception):
    def __init__(self, code, message, *, stage='preflight', exit_code=3, details=None):
        super().__init__(message)
        self.code, self.stage, self.exit_code = code, stage, exit_code
        self.details = details or {}


def hostname(value):
    if not isinstance(value, str):
        raise ValueError('Укажите отдельный домен сайта.')
    value = value.rstrip('.').encode('idna').decode('ascii').lower()
    if len(value) > 253 or '.' not in value or not all(re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', part) for part in value.split('.')):
        raise ValueError('Нужен hostname без пути, порта и wildcard.')
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return value
    raise ValueError('Нужен домен, а не IP-адрес.')


@dataclass(frozen=True)
class SetupOptions:
    proxy: str
    domain: str
    public_url: str
    email: str | None
    agree_tos: bool
    backend_port: int | None
    backend_bind: str
    https_port: int
    listen_address: str | None
    trusted_proxies: tuple[str, ...]
    check_only: bool = False

    @classmethod
    def parse(cls, values):
        try:
            if values.proxy not in {'managed-nginx', 'external'}:
                raise ValueError('Выберите managed-nginx или external.')
            origin = public_origin(values.public_url) if values.public_url else None
            domain = hostname(values.domain or (urlsplit(origin).hostname if origin else None))
            port = values.https_port or (urlsplit(origin).port if origin else None) or 443
            if not 1 <= port <= 65535 or port == 80:
                raise ValueError('HTTPS-порт должен отличаться от HTTP-01 порта 80.')
            expected = 'https://' + domain + (f':{port}' if port != 443 else '')
            if origin and origin != expected:
                raise ValueError('Домен и URL должны обозначать один origin.')
            if values.proxy == 'external' and not origin:
                raise ValueError('Для внешнего прокси нужен --public-url https://domain.')
            proxies = tuple(values.trusted_proxy or WebSettings().trusted_proxies)
            bind = str(ipaddress.ip_address(values.backend_bind))
            # Use the runtime's exact network validation; no second trust policy.
            WebSettings(bind=bind, port=values.backend_port if values.backend_port is not None else 8080, trusted_proxies=proxies)
            if values.proxy == 'managed-nginx' and not ipaddress.ip_address(bind).is_loopback:
                raise ValueError('Управляемый Nginx использует loopback.')
            if not ipaddress.ip_address(bind).is_loopback and not values.trusted_proxy:
                raise ValueError('Для закрытого upstream явно задайте --trusted-proxy.')
            if values.email and not re.fullmatch(r'[^\s@\x00-\x1f]+@[^\s@\x00-\x1f]+\.[^\s@\x00-\x1f]+', values.email):
                raise ValueError('Некорректный email сертификата.')
            listen = str(ipaddress.ip_address(values.listen_address)) if values.listen_address else None
            return cls(values.proxy, domain, expected, values.email, values.agree_tos, values.backend_port,
                       bind, port, listen, proxies, values.check_only)
        except (ValueError, TypeError, UnicodeError) as error:
            raise SetupError('invalid_arguments', str(error), stage='arguments', exit_code=2) from None


def owned_paths(instance):
    if not re.fullmatch(r'[a-f0-9]{32}', instance):
        raise ValueError('invalid infrastructure identity')
    name = 'gimnast-web-' + instance
    return {'name': name, 'nginx': '/etc/nginx/conf.d/' + name + '.conf',
            'renew_service': '/etc/systemd/system/' + name + '-renew.service',
            'renew_timer': '/etc/systemd/system/' + name + '-renew.timer',
            'certbot': '/etc/gimnast/' + name, 'acme': '/var/lib/gimnast/' + name + '/acme'}


def marker(instance):
    owned_paths(instance)
    return '# Managed by gimnast web-setup; installation=' + instance + '\n'


def result(options=None, *, ok=False, code='not_ready', stage='preflight', changed=False, **extra):
    return {'ok': ok, 'code': code, 'stage': stage, 'changed': changed,
            'public_url': options.public_url if options else None,
            'listen': {'host': options.backend_bind, 'port': options.backend_port} if options else None,
            'mini_app_changed': False, **extra}
