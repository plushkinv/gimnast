"""Permission-checked phone verification settings with secret-free projections."""
from .domain_base import gate
from .phone_configuration import FIELDS, METHOD_FIELDS, PREFIX, validate_field
from .phone_configuration import provider_configuration as configuration_for
from .phone_configuration import verification_settings as settings_for
from database import requests as db


def provider_configuration(method: str) -> dict:
    return configuration_for(method, db.get_phone_verification_configuration())


def verification_settings() -> dict:
    return settings_for(db.get_phone_verification_configuration())


def public_auth_settings() -> dict:
    settings = verification_settings()
    return {'phone_format': 'E.164', 'verification_available': settings['available'],
            'verification_required': settings['available'], 'verification_method': settings['method'],
            'password_recovery_available': settings['available'],
            'unverified_phone_warning_required': not settings['available']}


def admin_verification_settings(execution) -> dict:
    gate(execution, 'core.system.manage')
    values = db.get_phone_verification_configuration()
    return {**settings_for(values), 'fields': {name: bool(values.get(PREFIX + name)) for name in sorted(FIELDS)}}


def configure_verification(execution, *, enabled: bool, method: str, fields: dict[str, str]) -> dict:
    from .authentication_errors import AuthenticationError
    gate(execution, 'core.system.manage', mutation=True)
    if type(enabled) is not bool or method not in METHOD_FIELDS or not isinstance(fields, dict):
        raise AuthenticationError('invalid_request')
    values = {PREFIX + key: validate_field(key, value) for key, value in fields.items()}
    values.update({PREFIX + 'enabled': '1' if enabled else '0', PREFIX + 'method': method})
    db.save_phone_verification_configuration(values)
    return admin_verification_settings(execution)

