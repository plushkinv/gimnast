"""Pure phone-provider configuration validation shared with atomic persistence."""
from __future__ import annotations

import hashlib
import json
import re

from .authentication_errors import AuthenticationError

PREFIX = 'web_verification_'
METHOD_FIELDS = {
    'ucaller': ('ucaller_service_id', 'ucaller_secret_key'),
    'smsaero_mobile': ('smsaero_email', 'smsaero_api_key', 'smsaero_mobile_sign'),
    'smsaero_sms': ('smsaero_email', 'smsaero_api_key', 'smsaero_sms_sign'),
}
FIELDS = frozenset(field for fields in METHOD_FIELDS.values() for field in fields)


def validate_field(name: str, value: str) -> str:
    if name not in FIELDS or not isinstance(value, str):
        raise AuthenticationError('invalid_request')
    value = value.strip()
    if not value:
        return ''
    valid = len(value) <= 512 and not any(ord(char) < 32 or ord(char) == 127 for char in value)
    if name == 'ucaller_service_id':
        valid = valid and len(value) <= 20 and value.isascii() and value.isdecimal() and int(value) > 0
    elif name == 'smsaero_email':
        valid = valid and len(value) <= 254 and re.fullmatch(r'[^:\s@]+@[^:\s@]+\.[^:\s@]+', value) is not None
    elif name.endswith('_sign'):
        valid = valid and len(value) <= 64
    else:
        valid = valid and value.isascii() and not any(char.isspace() for char in value)
    if not valid:
        raise AuthenticationError('invalid_request')
    return value


def provider_configuration(method: str, settings: dict) -> dict:
    fields = METHOD_FIELDS.get(method, ())
    values = {name: settings.get(PREFIX + name, '') or '' for name in fields}
    try:
        configured = bool(fields) and all(validate_field(name, value) for name, value in values.items())
    except AuthenticationError:
        configured = False
    fingerprint = hashlib.sha256(json.dumps([method, values], sort_keys=True).encode()).hexdigest()
    return {'values': values, 'configured': configured, 'fingerprint': fingerprint}


def verification_settings(settings: dict) -> dict:
    method = settings.get(PREFIX + 'method', 'ucaller')
    enabled = settings.get(PREFIX + 'enabled', '0') == '1'
    configured = provider_configuration(method, settings)['configured']
    return {'enabled': enabled, 'method': method if method in METHOD_FIELDS else None,
            'configured': configured, 'available': enabled and configured}

