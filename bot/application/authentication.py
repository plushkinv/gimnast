"""Phone credentials over the same internal accounts and revocable Web sessions."""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import secrets
import time

import phonenumbers

from .authentication_errors import AuthenticationError
from .passwords import hash_password, verify_password
from .phone_settings import verification_settings
from bot.extensions.runtime_context import ensure_mutation_allowed
from database import requests as db

SESSION_SECONDS = 8 * 3600


def secret_hash(secret: str) -> str:
    return hashlib.sha256(secret.encode('utf-8')).hexdigest()


def normalize_phone(value: str) -> str:
    try:
        if not isinstance(value, str) or len(value) > 64 or not value.strip().startswith('+'):
            raise ValueError()
        number = phonenumbers.parse(value.strip(), None)
        if number.extension or not phonenumbers.is_valid_number(number):
            raise ValueError()
        return phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.E164)
    except (ValueError, phonenumbers.NumberParseException):
        raise AuthenticationError('phone_invalid') from None


def _limit(kind: str, ip: str, phone: str | None = None, *, now: int | None = None):
    ensure_mutation_allowed('authentication')
    now = int(time.time()) if now is None else now
    buckets = [(kind + ':ip:' + secret_hash(ip), 30, 60), (kind + ':global', 300, 60)]
    if phone:
        buckets.append((kind + ':phone:' + secret_hash(phone), 10, 300))
    if not db.consume_auth_limits(buckets, now):
        raise AuthenticationError('rate_limited', retryable=True)


@dataclass(frozen=True)
class IssuedSession:
    """Internal result: only the HTTP adapter may place its token in a cookie."""
    token: str = field(repr=False)
    csrf_token: str = field(repr=False)
    account_id: int
    auth_kind: str


def issue_session(user_id: int, version: int, *, previous_token_hash: str | None = None,
                  auth_kind: str = 'password') -> IssuedSession:
    ensure_mutation_allowed('authentication')
    account = db.get_user_by_id(user_id)
    if not account or account['is_banned']:
        raise AuthenticationError('authentication_failed')
    token, csrf, proof = (secrets.token_urlsafe(32) for _ in range(3))
    now = int(time.time())
    try:
        db.create_web_session(token_hash=secret_hash(token), user_id=user_id,
            telegram_id=account['telegram_id'], auth_kind=auth_kind, csrf_token=csrf,
            proof_hash=secret_hash(proof), now=now, expires_at=now + SESSION_SECONDS,
            proof_expires_at=now + SESSION_SECONDS, previous_token_hash=previous_token_hash,
            expected_credential_version=version)
    except PermissionError:
        raise AuthenticationError('credentials_changed') from None
    return IssuedSession(token, csrf, user_id, auth_kind)


async def register(*, phone: str, password: str, ip: str, proof: str | None = None,
                   previous_token_hash: str | None = None) -> IssuedSession:
    phone = normalize_phone(phone)
    _limit('register', ip, phone)
    if verification_settings()['available'] and not proof:
        raise AuthenticationError('verification_proof_required')
    encoded = await hash_password(password)
    account = db.create_account_credentials(phone=phone, password_hash=encoded, now=int(time.time()),
        proof_hash=secret_hash(proof) if proof else None)
    return issue_session(account['id'], 1, previous_token_hash=previous_token_hash)


async def login(*, phone: str, password: str, ip: str,
                previous_token_hash: str | None = None) -> IssuedSession:
    phone = normalize_phone(phone)
    _limit('login', ip, phone)
    credentials = db.get_phone_credentials(phone)
    valid = await verify_password(credentials['password_hash'] if credentials else None, password)
    if not valid or not credentials or credentials['is_banned']:
        raise AuthenticationError('authentication_failed')
    return issue_session(credentials['user_id'], credentials['version'], previous_token_hash=previous_token_hash)


async def set_credentials(*, session: dict, phone: str, password: str, ip: str,
                          current_password: str | None = None, proof: str | None = None) -> IssuedSession:
    phone = normalize_phone(phone)
    _limit('credentials', ip, phone)
    old = db.get_account_credentials(session['user_id'])
    if (old is None or phone != old['phone']) and verification_settings()['available'] and not proof:
        raise AuthenticationError('verification_proof_required')
    if old is not None and not await verify_password(old['password_hash'], current_password):
        raise AuthenticationError('authentication_failed')
    encoded = await hash_password(password)
    now = int(time.time())
    issued = IssuedSession(secrets.token_urlsafe(32), secrets.token_urlsafe(32), session['user_id'], session['auth_kind'])
    rotation = {'replacement_token_hash': secret_hash(issued.token), 'csrf_token': issued.csrf_token}
    if old is None:
        db.create_account_credentials(phone=phone, password_hash=encoded, now=now,
            proof_hash=secret_hash(proof) if proof else None,
            user_id=session['user_id'], session_hash=session['token_hash'], **rotation)
    else:
        db.change_account_credentials(user_id=old['user_id'], expected_version=old['version'],
            phone=phone, password_hash=encoded, now=now,
            proof_hash=secret_hash(proof) if proof else None, session_hash=session['token_hash'], **rotation)
    # A credential operation never elevates an ordinary browser to Mini App.
    return issued


async def reset_password(*, phone: str, password: str, proof: str, ip: str) -> None:
    phone = normalize_phone(phone)
    _limit('reset', ip, phone)
    if not verification_settings()['available']:
        raise AuthenticationError('verification_unavailable')
    encoded = await hash_password(password)
    db.reset_account_password(phone=phone, password_hash=encoded,
                              proof_hash=secret_hash(proof), now=int(time.time()))

