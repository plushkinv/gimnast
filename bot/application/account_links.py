"""Explicit two-party linking; ordinary browser identity never grants the editor."""
import re
import secrets
import time

from .authentication import secret_hash, issue_session
from .authentication_errors import AuthenticationError
from bot.extensions.runtime_context import ensure_mutation_allowed
from database import requests as db

_TOKEN = re.compile(r'[A-Za-z0-9_-]{32}\Z')


def token_hash(token):
    if not isinstance(token, str) or not _TOKEN.fullmatch(token):
        raise AuthenticationError('link_invalid')
    return secret_hash(token)


def start_link(session: dict, *, bot_id: int, bot_username: str):
    ensure_mutation_allowed('account_link')
    if not re.fullmatch(r'[A-Za-z0-9_]{5,32}', bot_username):
        raise AuthenticationError('link_unavailable')
    now = int(time.time())
    if not db.consume_auth_limits([(f"link:{session['user_id']}", 10, 600)], now):
        raise AuthenticationError('rate_limited', retryable=True)
    token = secrets.token_urlsafe(24)
    db.create_account_link(token_hash=token_hash(token), session_hash=session['token_hash'], user_id=session['user_id'], bot_id=bot_id, now=now)
    return {'token': token, 'telegram_url': f'https://t.me/{bot_username}?start=link_{token}', 'expires_at': now + 600}


def telegram_action(token: str, actor: dict, *, bot_id: int, action: str):
    if type(actor.get('id')) is not int or actor['id'] <= 0 or actor.get('is_bot'):
        raise AuthenticationError('link_invalid')
    args = {'token_hash': token_hash(token), 'bot_id': bot_id, 'now': int(time.time())}
    if action == 'inspect':
        return db.inspect_account_link(**args, telegram_id=actor['id'])
    ensure_mutation_allowed('account_link')
    if action == 'confirm':
        return db.confirm_account_link_telegram(**args, actor=actor)
    if action == 'cancel':
        db.cancel_account_link(**args, telegram_id=actor['id'])
        return {'state': 'cancelled'}
    raise AuthenticationError('link_invalid')


def link_status(session: dict, token: str, *, bot_id: int):
    return db.get_account_link_status(token_hash=token_hash(token), session_hash=session['token_hash'], bot_id=bot_id, now=int(time.time()))


def finish_link(session: dict, token: str, *, bot_id: int, telegram_id: int, target_account_id: int):
    ensure_mutation_allowed('account_link')
    result = db.finish_account_link(token_hash=token_hash(token), session_hash=session['token_hash'], bot_id=bot_id,
        telegram_id=telegram_id, target_account_id=target_account_id, now=int(time.time()))
    return issue_session(result['account_id'], result['credential_version'])
