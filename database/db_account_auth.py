"""Atomic credentials, single-use phone proofs and durable authentication budgets."""
from __future__ import annotations

import sqlite3

from bot.application.authentication_errors import AuthenticationError
from bot.application.phone_configuration import FIELDS, PREFIX, provider_configuration, verification_settings
from .connection import get_db
from .db_users import _insert_account
from .db_web_auth import _session_with_conn

__all__ = ['get_account_credentials', 'get_phone_credentials', 'create_account_credentials',
           'change_account_credentials', 'reset_account_password', 'consume_auth_limits',
           'get_phone_verification_configuration', 'save_phone_verification_configuration']


def _settings(conn):
    return {row['key']: row['value'] for row in conn.execute(
        'SELECT key,value FROM settings WHERE key LIKE ?', (PREFIX + '%',))}


def get_phone_verification_configuration() -> dict:
    with get_db() as conn:
        return _settings(conn)


def save_phone_verification_configuration(values: dict) -> None:
    with get_db() as conn:
        conn.execute('BEGIN IMMEDIATE')
        conn.executemany('INSERT INTO settings(key,value) VALUES (?,?) '
                         'ON CONFLICT(key) DO UPDATE SET value=excluded.value', values.items())


def get_account_credentials(user_id: int) -> dict | None:
    with get_db() as conn:
        row = conn.execute('SELECT * FROM account_credentials WHERE user_id=?', (user_id,)).fetchone()
        return dict(row) if row else None


def get_phone_credentials(phone: str) -> dict | None:
    with get_db() as conn:
        row = conn.execute('SELECT c.*,u.is_banned,u.telegram_id FROM account_credentials c '
                           'JOIN users u ON u.id=c.user_id WHERE phone=?', (phone,)).fetchone()
        return dict(row) if row else None


def _consume_proof(conn, *, proof_hash, phone, purpose, session_hash, now):
    if not proof_hash:
        raise AuthenticationError('verification_proof_required')
    row = conn.execute('SELECT * FROM auth_challenges WHERE proof_hash=?', (proof_hash,)).fetchone()
    settings = _settings(conn)
    if row is None or not verification_settings(settings)['available']:
        raise AuthenticationError('verification_proof_invalid')
    configuration = provider_configuration(row['method'], settings)
    if not configuration['configured'] or configuration['fingerprint'] != row['provider_config_hash']:
        raise AuthenticationError('verification_expired')
    changed = conn.execute("UPDATE auth_challenges SET state='used',used_at=? WHERE id=? "
        "AND phone=? AND purpose=? AND session_hash IS ? AND state='verified' AND expires_at>?",
        (now, row['id'], phone, purpose, session_hash, now)).rowcount
    if changed != 1:
        raise AuthenticationError('verification_proof_invalid')


def _revoke(conn, user_id, *, previous_phone=None):
    conn.execute('DELETE FROM web_sessions WHERE user_id=?', (user_id,))
    conn.execute("UPDATE auth_challenges SET state='failed',proof_hash=NULL WHERE "
                 "(user_id=? OR phone IN (SELECT phone FROM account_credentials WHERE user_id=?) OR phone=?) "
                 "AND state!='used'", (user_id, user_id, previous_phone))


def _active_session(conn, session_hash, user_id, now):
    session = _session_with_conn(conn, session_hash, now)
    account = conn.execute('SELECT is_banned FROM users WHERE id=?', (user_id,)).fetchone()
    if not session or session['user_id'] != user_id or not account or account['is_banned']:
        raise AuthenticationError('authentication_required')
    return session


def _rotate_session(conn, session, *, token_hash, csrf_token, version):
    if token_hash is None:
        return
    # Keep the original Telegram proof and lifetime. A Mini App reload must
    # recognize exactly that proof after credential revocation rotated its cookie.
    conn.execute('INSERT INTO web_sessions VALUES (?,?,?,?,?,?,?,?,?)',
        (token_hash, session['user_id'], session['telegram_id'], session['auth_kind'], csrf_token,
         session['proof_hash'], session['created_at'], session['expires_at'], version))


def create_account_credentials(*, phone: str, password_hash: str, now: int,
                               proof_hash: str | None = None, user_id: int | None = None,
                               session_hash: str | None = None,
                               replacement_token_hash: str | None = None, csrf_token: str | None = None) -> dict:
    try:
        with get_db() as conn:
            conn.execute('BEGIN IMMEDIATE')
            if conn.execute('SELECT 1 FROM account_credentials WHERE phone=?', (phone,)).fetchone():
                raise AuthenticationError('phone_in_use')
            if user_id is not None:
                session = _active_session(conn, session_hash, user_id, now)
                if session['auth_kind'] not in {'mini_app', 'oidc'} or not session['telegram_id']:
                    raise AuthenticationError('authentication_required')
                if session['created_at'] < now - 300:
                    raise AuthenticationError('reauthentication_required')
                if conn.execute('SELECT 1 FROM account_credentials WHERE user_id=?', (user_id,)).fetchone():
                    raise AuthenticationError('credentials_already_exist')
            if proof_hash or verification_settings(_settings(conn))['available']:
                _consume_proof(conn, proof_hash=proof_hash, phone=phone,
                    purpose='credentials' if user_id is not None else 'register', session_hash=session_hash, now=now)
            if user_id is None:
                user_id = _insert_account(conn)['id']
            conn.execute('INSERT INTO account_credentials(user_id,phone,password_hash,phone_verified,updated_at) '
                         'VALUES (?,?,?,?,?)', (user_id, phone, password_hash, int(bool(proof_hash)), now))
            _revoke(conn, user_id)
            if replacement_token_hash is not None:
                _rotate_session(conn, session, token_hash=replacement_token_hash, csrf_token=csrf_token, version=1)
            return dict(conn.execute('SELECT * FROM users WHERE id=?', (user_id,)).fetchone())
    except sqlite3.IntegrityError as exc:
        if 'account_credentials.phone' in str(exc):
            raise AuthenticationError('phone_in_use') from None
        raise


def change_account_credentials(*, user_id: int, expected_version: int, phone: str, password_hash: str,
                               now: int, session_hash: str, proof_hash: str | None = None,
                               replacement_token_hash: str | None = None, csrf_token: str | None = None) -> int:
    try:
        with get_db() as conn:
            conn.execute('BEGIN IMMEDIATE')
            session = _active_session(conn, session_hash, user_id, now)
            old = conn.execute('SELECT * FROM account_credentials WHERE user_id=?', (user_id,)).fetchone()
            if old is None or old['version'] != expected_version:
                raise AuthenticationError('credentials_changed')
            verified = old['phone_verified']
            if phone != old['phone']:
                if proof_hash or verification_settings(_settings(conn))['available']:
                    _consume_proof(conn, proof_hash=proof_hash, phone=phone, purpose='credentials',
                                   session_hash=session_hash, now=now)
                verified = int(bool(proof_hash))
            conn.execute('UPDATE account_credentials SET phone=?,password_hash=?,phone_verified=?, '
                         'version=version+1,updated_at=? WHERE user_id=?',
                         (phone, password_hash, verified, now, user_id))
            _revoke(conn, user_id, previous_phone=old['phone'])
            _rotate_session(conn, session, token_hash=replacement_token_hash, csrf_token=csrf_token, version=expected_version + 1)
            return expected_version + 1
    except sqlite3.IntegrityError as exc:
        if 'account_credentials.phone' in str(exc):
            raise AuthenticationError('phone_in_use') from None
        raise


def reset_account_password(*, phone: str, password_hash: str, proof_hash: str, now: int) -> None:
    with get_db() as conn:
        conn.execute('BEGIN IMMEDIATE')
        _consume_proof(conn, proof_hash=proof_hash, phone=phone, purpose='reset', session_hash=None, now=now)
        row = conn.execute('SELECT c.user_id,u.is_banned FROM account_credentials c JOIN users u ON u.id=c.user_id '
                           'WHERE phone=?', (phone,)).fetchone()
        if row is None or row['is_banned']:
            raise AuthenticationError('verification_proof_invalid')
        conn.execute('UPDATE account_credentials SET password_hash=?,phone_verified=1, '
                     'version=version+1,updated_at=? WHERE user_id=?', (password_hash, now, row['user_id']))
        _revoke(conn, row['user_id'])


def consume_auth_limits(buckets: list[tuple[str, int, int]], now: int) -> bool:
    """Consume all budgets together; keys contain digests instead of raw PII."""
    with get_db() as conn:
        conn.execute('BEGIN IMMEDIATE')
        states = []
        for key, limit, seconds in buckets:
            row = conn.execute('SELECT * FROM auth_rate_limits WHERE bucket=?', (key,)).fetchone()
            start, count = (row['window_start'], row['count']) if row else (now, 0)
            if now - start >= seconds:
                start, count = now, 0
            if count >= limit:
                return False
            states.append((key, start, count + 1))
        conn.executemany('INSERT INTO auth_rate_limits(bucket,window_start,count) VALUES (?,?,?) '
                         'ON CONFLICT(bucket) DO UPDATE SET window_start=excluded.window_start,count=excluded.count', states)
        conn.execute('DELETE FROM auth_rate_limits WHERE window_start < ?', (now - 86400,))
        return True
