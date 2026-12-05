"""Session- and bot-bound two-party Telegram linking, with atomic finalization."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import uuid

from bot.application.authentication_errors import AuthenticationError
from .connection import get_db
from .db_account_auth import _active_session, _revoke


def _request(conn, token_hash, bot_id, now):
    row = conn.execute('SELECT * FROM account_link_requests WHERE token_hash=? AND bot_id=?', (token_hash, bot_id)).fetchone()
    if not row or row['expires_at'] <= now or row['state'] not in ('pending', 'confirmed'):
        raise AuthenticationError('link_invalid')
    session = _active_session(conn, row['session_hash'], row['user_id'], now)
    if session['telegram_id'] is not None:
        raise AuthenticationError('link_conflict')
    return row


def _target(conn, row, telegram_id):
    if row['telegram_id'] not in (None, telegram_id):
        raise AuthenticationError('link_conflict')
    target = conn.execute('SELECT u.*,COALESCE(c.version,0) AS credential_version,c.phone AS credential_phone '
        'FROM users u LEFT JOIN account_credentials c ON c.user_id=u.id WHERE u.telegram_id=?', (telegram_id,)).fetchone()
    if target and (target['is_banned'] or target['merged_into_user_id']):
        raise AuthenticationError('authentication_failed')
    return target


def _preview(conn, row, target):
    credentials = conn.execute('SELECT phone FROM account_credentials WHERE user_id=?', (row['user_id'],)).fetchone()
    return {'account_id': row['user_id'], 'target_account_id': target['id'] if target else row['user_id'],
            'phone': credentials['phone'] if credentials else None, 'merge': target is not None,
            'replaces_credentials': bool(target and target['credential_phone']),
            'expires_at': row['expires_at']}


def create_account_link(*, token_hash: str, session_hash: str, user_id: int, bot_id: int, now: int):
    with get_db() as conn:
        conn.execute('BEGIN IMMEDIATE')
        session = _active_session(conn, session_hash, user_id, now)
        if session['telegram_id'] is not None:
            raise AuthenticationError('telegram_already_linked')
        if not conn.execute('SELECT 1 FROM account_credentials WHERE user_id=?', (user_id,)).fetchone():
            raise AuthenticationError('credentials_required')
        conn.execute("UPDATE account_link_requests SET state='cancelled' WHERE session_hash=? AND state IN ('pending','confirmed')", (session_hash,))
        conn.execute('INSERT INTO account_link_requests(token_hash,session_hash,user_id,bot_id,created_at,expires_at) VALUES (?,?,?,?,?,?)',
                     (token_hash, session_hash, user_id, bot_id, now, now + 600))


def inspect_account_link(*, token_hash: str, bot_id: int, telegram_id: int, now: int):
    with get_db() as conn:
        row = _request(conn, token_hash, bot_id, now)
        return _preview(conn, row, _target(conn, row, telegram_id))


def confirm_account_link_telegram(*, token_hash: str, bot_id: int, actor: dict, now: int):
    with get_db() as conn:
        conn.execute('BEGIN IMMEDIATE')
        row = _request(conn, token_hash, bot_id, now)
        target = _target(conn, row, actor['id'])
        if row['state'] == 'confirmed':
            return {'state': 'confirmed'}
        conn.execute("UPDATE account_link_requests SET telegram_id=?,telegram_username=?,telegram_first_name=?,telegram_last_name=?,"
            "target_user_id=?,target_credential_version=?,telegram_confirmed_at=?,state='confirmed' WHERE token_hash=?",
            (actor['id'], actor.get('username'), actor.get('first_name'), actor.get('last_name'),
             target['id'] if target else None, target['credential_version'] if target else None, now, token_hash))
        return {'state': 'confirmed'}


def cancel_account_link(*, token_hash: str, bot_id: int, telegram_id: int, now: int):
    with get_db() as conn:
        conn.execute('BEGIN IMMEDIATE')
        row = _request(conn, token_hash, bot_id, now)
        _target(conn, row, telegram_id)
        conn.execute("UPDATE account_link_requests SET state='cancelled' WHERE token_hash=?", (token_hash,))


def get_account_link_status(*, token_hash: str, session_hash: str, bot_id: int, now: int):
    with get_db() as conn:
        row = _request(conn, token_hash, bot_id, now)
        if row['session_hash'] != session_hash:
            raise AuthenticationError('link_invalid')
        target = _target(conn, row, row['telegram_id']) if row['telegram_id'] else None
        return {**_preview(conn, row, target), 'state': row['state'], 'telegram_id': row['telegram_id'],
                'username': row['telegram_username'], 'first_name': row['telegram_first_name'], 'last_name': row['telegram_last_name']}


def finish_account_link(*, token_hash: str, session_hash: str, bot_id: int, telegram_id: int,
                        target_account_id: int, now: int):
    with get_db() as conn:
        conn.execute('BEGIN IMMEDIATE')
        row = _request(conn, token_hash, bot_id, now)
        if row['session_hash'] != session_hash:
            raise AuthenticationError('link_invalid')
        if row['state'] != 'confirmed' or row['telegram_id'] != telegram_id:
            raise AuthenticationError('link_confirmation_required')
        target = _target(conn, row, telegram_id)
        owner_id = target['id'] if target else row['user_id']
        if owner_id != target_account_id or (target['id'] if target else None) != row['target_user_id']:
            raise AuthenticationError('link_conflict')
        if target and target['credential_version'] != row['target_credential_version']:
            raise AuthenticationError('credentials_changed')
        credentials = conn.execute('SELECT * FROM account_credentials WHERE user_id=?', (row['user_id'],)).fetchone()
        if target:
            from .db_account_merge import merge_account_with_conn
            merge_account_with_conn(conn, row['user_id'], owner_id, token_hash=token_hash, now=now)
            _revoke(conn, owner_id)
            conn.execute('DELETE FROM account_credentials WHERE user_id=?', (owner_id,))
            conn.execute('UPDATE account_credentials SET user_id=?,version=?,updated_at=? WHERE user_id=?',
                         (owner_id, max(credentials['version'], target['credential_version']) + 1, now, row['user_id']))
            _revoke(conn, row['user_id'])
        else:
            conn.execute('UPDATE users SET telegram_id=?,username=?,first_name=?,last_name=?,updated_at=CURRENT_TIMESTAMP WHERE id=?',
                (telegram_id, row['telegram_username'], row['telegram_first_name'], row['telegram_last_name'], owner_id))
            conn.execute('UPDATE account_credentials SET version=version+1,updated_at=? WHERE user_id=?', (now, owner_id))
        _revoke(conn, owner_id)
        conn.execute("UPDATE account_link_requests SET state='completed',completed_at=?,result_user_id=? WHERE token_hash=?", (now, owner_id, token_hash))
        from .db_events import insert_outbox_event_record
        for event_type in (('user.merged', 'user.telegram_linked') if target else ('user.telegram_linked',)):
            event_id = uuid.uuid4().hex
            insert_outbox_event_record({
                'event_id': event_id, 'event_type': event_type, 'contract_version': 1,
                'occurred_at': datetime.fromtimestamp(now, timezone.utc).strftime('%Y-%m-%d %H:%M:%S'),
                'source_type': 'domain', 'actor_json': json.dumps({'kind': 'user', 'user_id': owner_id}),
                'chat_json': '{}', 'subject_json': json.dumps({'type': 'user', 'key': str(owner_id), 'user_id': owner_id, 'status': 'active'}),
                'correlation_id': event_id, 'idempotency_key': event_type + ':' + token_hash,
                'payload_json': json.dumps({'source_account_id': row['user_id'], 'target_account_id': owner_id}),
            }, conn=conn)
        return {'account_id': owner_id, 'credential_version': conn.execute('SELECT version FROM account_credentials WHERE user_id=?', (owner_id,)).fetchone()[0]}


__all__ = ['create_account_link', 'inspect_account_link', 'confirm_account_link_telegram', 'cancel_account_link',
           'get_account_link_status', 'finish_account_link']
