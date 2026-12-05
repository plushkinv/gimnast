"""Atomic ownership transfer after both identities have explicitly confirmed."""
from __future__ import annotations

import sqlite3
import json

from bot.application.authentication_errors import AuthenticationError
from bot.services.money import MAX_MONEY_MINOR
from .connection import get_db
from .db_carts import MAX_CART_ITEMS, MAX_ITEM_QUANTITY

from .account_ownership import OWNED_COLUMNS


def resolve_account_id(user_id: int) -> int:
    """Resolve only a durable, verified identity redirect; never create an account."""
    with get_db() as conn:
        return resolve_account_with_conn(conn, user_id)


def resolve_account_with_conn(conn, user_id: int) -> int:
    seen = set()
    while user_id not in seen:
        seen.add(user_id)
        row = conn.execute('SELECT merged_into_user_id FROM users WHERE id=?', (user_id,)).fetchone()
        if not row or row[0] is None:
            return user_id
        user_id = int(row[0])
    raise RuntimeError('account identity cycle')


def _merge_referrals(conn, source, target, accounts):
    # Prefer the destination's ancestry, then the source's. Never turn a
    # descendant into its own ancestor, and never recalculate settled rewards.
    chosen = None
    bound_at = None
    for account in reversed(accounts):
        candidate = account['referred_by_user_id']
        cursor, seen = candidate, {source, target}
        while cursor is not None and cursor not in seen:
            seen.add(cursor)
            row = conn.execute('SELECT referred_by_user_id FROM users WHERE id=?', (cursor,)).fetchone()
            cursor = row[0] if row else None
        if candidate is not None and cursor is None:
            chosen, bound_at = candidate, account['referral_bound_at']
            break
    conn.execute('UPDATE users SET referred_by_user_id=?,referral_bound_at=? WHERE id=?', (chosen, bound_at, target))
    conn.execute('UPDATE users SET referred_by_user_id=? WHERE referred_by_user_id=? AND id NOT IN (?,?)',
                 (target, source, source, target))


def _check_balances(conn, source, target):
    balances = {}
    # Python accumulation also detects totals beyond SQLite's integer SUM range.
    for row in conn.execute('SELECT currency,delta_minor FROM balance_operations WHERE user_id IN (?,?)', (source, target)):
        balances[row['currency']] = balances.get(row['currency'], 0) + row['delta_minor']
    if any(not 0 <= amount <= MAX_MONEY_MINOR for amount in balances.values()):
        raise AuthenticationError('link_data_conflict')


def _merge_editor_draft(conn, source, target):
    from .db_broadcast_editor import _stage_key, _confirm_key
    left = conn.execute('SELECT value FROM settings WHERE key=?', (_stage_key(source),)).fetchone()
    right = conn.execute('SELECT value FROM settings WHERE key=?', (_stage_key(target),)).fetchone()
    if left and right and left[0] != right[0]:
        raise AuthenticationError('link_data_conflict')
    if left and not right:
        conn.execute('UPDATE settings SET key=? WHERE key=?', (_stage_key(target), _stage_key(source)))
    elif left:
        conn.execute('DELETE FROM settings WHERE key=?', (_stage_key(source),))
    # An identity change never transfers permission to launch a reviewed mailing.
    conn.execute('DELETE FROM settings WHERE key IN (?,?)', (_confirm_key(source), _confirm_key(target)))


def _merge_carts(conn, source, target):
    left = conn.execute('SELECT * FROM carts WHERE user_id=? AND archived=0', (source,)).fetchone()
    right = conn.execute('SELECT * FROM carts WHERE user_id=? AND archived=0', (target,)).fetchone()
    if not left:
        return
    if not right:
        conn.execute('UPDATE carts SET user_id=?,version=version+1 WHERE id=?', (target, left['id']))
        return
    # Accepted cart snapshots must detach exactly their own rows. The customer
    # first completes/cancels that checkout instead of silently moving its rows.
    if conn.execute("SELECT 1 FROM orders WHERE cart_id IN (?,?) AND checkout_status NOT IN ('completed','canceled','expired') LIMIT 1",
                    (left['id'], right['id'])).fetchone():
        raise AuthenticationError('link_checkout_pending')
    left_rows = conn.execute('SELECT * FROM cart_items WHERE cart_id=?', (left['id'],)).fetchall()
    right_rows = {r['offer_id']: r for r in conn.execute('SELECT * FROM cart_items WHERE cart_id=?', (right['id'],))}
    if len(set(right_rows) | {r['offer_id'] for r in left_rows}) > MAX_CART_ITEMS:
        raise AuthenticationError('link_cart_conflict')
    for row in left_rows:
        other = right_rows.get(row['offer_id'])
        if other:
            quantity = row['quantity'] + other['quantity']
            offer = conn.execute('SELECT quantity_mode FROM offers WHERE id=?', (row['offer_id'],)).fetchone()
            if quantity > MAX_ITEM_QUANTITY or offer['quantity_mode'] == 'single':
                raise AuthenticationError('link_cart_conflict')
            conn.execute('UPDATE cart_items SET quantity=?,version=version+1 WHERE id=?', (quantity, other['id']))
            conn.execute('DELETE FROM cart_items WHERE id=?', (row['id'],))
        else:
            conn.execute('UPDATE cart_items SET cart_id=?,version=version+1 WHERE id=?', (right['id'], row['id']))
    conn.execute('UPDATE carts SET archived=1,user_id=?,version=version+1 WHERE id=?', (target, left['id']))
    conn.execute('UPDATE carts SET version=version+1 WHERE id=?', (right['id'],))


def merge_account_with_conn(conn, source: int, target: int, *, token_hash: str, now: int):
    """Caller owns BEGIN IMMEDIATE and verified, still-current two-party proofs."""
    accounts = [conn.execute('SELECT * FROM users WHERE id=?', (value,)).fetchone() for value in (source, target)]
    if source == target or any(not row or row['is_banned'] or row['merged_into_user_id'] for row in accounts):
        raise AuthenticationError('link_conflict')
    # In-flight workers have already materialized authority. Let their current
    # claim settle before the identity transaction; queued contexts are resolved
    # at the trusted recovery boundary, retaining the original payload/receipt.
    busy = conn.execute("SELECT 1 FROM background_jobs WHERE state IN ('claimed','running') "
        "AND json_extract(execution_json,'$.actor_id') IN (?,?) LIMIT 1", (source, target)).fetchone()
    busy_run = conn.execute('SELECT 1 FROM workflow_runs WHERE actor_user_id IN (?,?) '
        'AND claim_token IS NOT NULL LIMIT 1', (source, target)).fetchone()
    busy_event = any(conn.execute(f'SELECT 1 FROM {table} WHERE status=\'processing\' '
        "AND json_extract(actor_json,'$.user_id') IN (?,?) LIMIT 1", (source, target)).fetchone()
        for table in ('domain_event_outbox', 'domain_event_inbox'))
    if busy or busy_run or busy_event:
        raise AuthenticationError('link_operation_pending', retryable=True)
    conn.execute('SAVEPOINT account_merge')
    conn.create_function('gimnast_account_merge', 2, lambda old, new: int(old == source and new == target))
    try:
        conn.execute('PRAGMA defer_foreign_keys=ON')
        _check_balances(conn, source, target)
        _merge_carts(conn, source, target)
        _merge_referrals(conn, source, target, accounts)
        _merge_editor_draft(conn, source, target)
        # Role grants are a set; retain each distinct grant without replacing the
        # destination's existing attribution. Both owners have approved the union.
        conn.execute('INSERT INTO user_roles(user_id,role_id,assigned_by_user_id,created_at) '
            'SELECT ?,role_id,assigned_by_user_id,created_at FROM user_roles WHERE user_id=? '
            'AND role_id NOT IN (SELECT role_id FROM user_roles WHERE user_id=?)', (target, source, target))
        conn.execute('DELETE FROM user_roles WHERE user_id=?', (source,))
        for table, columns in OWNED_COLUMNS.items():
            for column in columns:
                conn.execute(f'UPDATE "{table}" SET "{column}"=? WHERE "{column}"=?', (target, source))
        # Only schema-declared ownership is transferable. Arbitrary extension
        # JSON/keys and global data are not guessed to contain account identities.
        for row in conn.execute('SELECT table_name,owner_field FROM extension_account_owners').fetchall():
            table, column = row['table_name'], row['owner_field']
            if not table.replace('_', '').isalnum() or not column.replace('_', '').isalnum():
                raise AuthenticationError('link_data_conflict')
            conn.execute(f'UPDATE "{table}" SET "{column}"=? WHERE "{column}"=?', (target, source))
        # Keep the historical row and its referrer/receipts for audit. Resolving a
        # verified alias is distinct from copying or deleting financial effects.
        conn.execute('UPDATE users SET merged_into_user_id=?,is_banned=1,updated_at=CURRENT_TIMESTAMP WHERE id=?', (target, source))
        ancestry = json.dumps({str(row['id']): {'referrer': row['referred_by_user_id'], 'bound_at': row['referral_bound_at']} for row in accounts})
        conn.execute('INSERT INTO account_merges VALUES (?,?,?,?,?)', (source, target, token_hash, now, ancestry))
        if conn.execute('PRAGMA foreign_key_check').fetchone():
            raise AuthenticationError('link_data_conflict')
        conn.execute('RELEASE account_merge')
    except sqlite3.IntegrityError:
        conn.execute('ROLLBACK TO account_merge')
        conn.execute('RELEASE account_merge')
        raise AuthenticationError('link_data_conflict') from None
    finally:
        conn.create_function('gimnast_account_merge', 2, lambda old, new: 0)


__all__ = ['resolve_account_id']
