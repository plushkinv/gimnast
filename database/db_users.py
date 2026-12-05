"""Accounts with a stable internal identity and an optional Telegram binding."""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

from .connection import get_db
from .db_events import insert_outbox_event_record


def _positive_id(value: int, label: str) -> int:
    if type(value) is not int or value <= 0:
        raise ValueError(f"{label} must be a positive integer")
    return value


def _insert_account(
    conn: sqlite3.Connection,
    *,
    username: str | None = None,
    first_name: str | None = None,
    last_name: str | None = None,
    telegram_id: int | None = None,
) -> dict[str, Any]:
    cursor = conn.execute(
        """
        INSERT INTO users (telegram_id, username, first_name, last_name, referral_code)
        VALUES (?, ?, ?, ?, ?)
        """,
        (telegram_id, username, first_name, last_name, uuid.uuid4().hex[:16]),
    )
    user_id = int(cursor.lastrowid)
    event_id = uuid.uuid4().hex
    insert_outbox_event_record(
        {
            "event_id": event_id,
            "event_type": "user.created",
            "contract_version": 1,
            "occurred_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
            "source_type": "domain",
            "actor_json": json.dumps({"kind": "user", "user_id": user_id}),
            "chat_json": "{}",
            "subject_json": json.dumps(
                {"type": "user", "key": str(user_id), "user_id": user_id, "status": "active"}
            ),
            "correlation_id": event_id,
            "idempotency_key": f"user.created:{user_id}",
            "payload_json": json.dumps({"user_id": user_id}),
        },
        conn=conn,
    )
    return dict(conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone())


def create_account(
    *,
    username: str | None = None,
    first_name: str | None = None,
    last_name: str | None = None,
) -> dict[str, Any]:
    """Create an account without requiring any external identity provider."""
    with get_db() as conn:
        return _insert_account(
            conn, username=username, first_name=first_name, last_name=last_name
        )


def bind_telegram_identity(user_id: int, telegram_id: int) -> dict[str, Any]:
    """Bind one verified Telegram identity; never reassign an existing binding."""
    user_id = _positive_id(user_id, "account id")
    telegram_id = _positive_id(telegram_id, "Telegram id")
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        account = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if account is None:
            raise KeyError("unknown account")
        if account["telegram_id"] == telegram_id:
            return dict(account)
        if account["telegram_id"] is not None:
            raise ValueError("account already has a Telegram identity")
        bound = conn.execute(
            "SELECT id FROM users WHERE telegram_id = ?", (telegram_id,)
        ).fetchone()
        if bound is not None:
            raise ValueError("Telegram identity belongs to another account")
        conn.execute(
            "UPDATE users SET telegram_id = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (telegram_id, user_id),
        )
        return dict(conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone())


def get_or_create_user(
    telegram_id: int,
    username: Optional[str] = None,
    first_name: Optional[str] = None,
    last_name: Optional[str] = None,
) -> tuple[dict[str, Any], bool]:
    """Resolve a trusted Telegram identity before entering account-owned business."""
    telegram_id = _positive_id(telegram_id, "Telegram id")
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT * FROM users WHERE telegram_id = ?", (telegram_id,)
        ).fetchone()
        if row:
            user = dict(row)
            values = {
                "username": username,
                "first_name": first_name,
                "last_name": last_name,
            }
            if not user.get("referral_code"):
                values["referral_code"] = uuid.uuid4().hex[:16]
            updates = {
                key: value
                for key, value in values.items()
                if value is not None and value != user.get(key)
            }
            if updates:
                clause = ", ".join(f"{key} = ?" for key in updates)
                conn.execute(
                    f"UPDATE users SET {clause}, updated_at = CURRENT_TIMESTAMP "
                    "WHERE telegram_id = ?",
                    (*updates.values(), telegram_id),
                )
                user.update(updates)
            return user, False

        return _insert_account(
            conn,
            telegram_id=telegram_id,
            username=username,
            first_name=first_name,
            last_name=last_name,
        ), True


def get_user_by_id(user_id: int) -> Optional[dict[str, Any]]:
    with get_db() as conn:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (int(user_id),)).fetchone()
    return dict(row) if row else None


def get_user_by_telegram_id(telegram_id: int) -> Optional[dict[str, Any]]:
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM users WHERE telegram_id = ?", (int(telegram_id),)
        ).fetchone()
    return dict(row) if row else None


def get_account_snapshot(user_id: int) -> Optional[dict[str, Any]]:
    """Return only the account's safe profile fields, independent of transport."""
    user = get_user_by_id(user_id)
    if user is None:
        return None
    return {
        name: user.get(name)
        for name in ("id", "username", "first_name", "last_name", "locale", "timezone", "is_banned")
    }


def is_account_banned(user_id: int) -> bool:
    user = get_user_by_id(user_id)
    return bool(user and user["is_banned"])


def get_user_by_username(username: str) -> Optional[dict[str, Any]]:
    normalized = str(username).strip().lstrip("@")
    if not normalized:
        return None
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM users WHERE username = ? COLLATE NOCASE", (normalized,)
        ).fetchone()
    return dict(row) if row else None


def get_user_internal_id(telegram_id: int) -> Optional[int]:
    user = get_user_by_telegram_id(telegram_id)
    return int(user["id"]) if user else None


def is_user_banned(telegram_id: int) -> bool:
    user = get_user_by_telegram_id(telegram_id)
    return bool(user and user["is_banned"])


def set_user_banned(telegram_id: int, *, banned: bool) -> Optional[bool]:
    """Apply the confirmed state without reversing it on callback replay."""
    with get_db() as conn:
        cursor = conn.execute(
            "UPDATE users SET is_banned = ?, updated_at = CURRENT_TIMESTAMP "
            "WHERE telegram_id = ?",
            (int(banned), int(telegram_id)),
        )
    return bool(banned) if cursor.rowcount else None


def set_account_banned(user_id: int, *, banned: bool) -> Optional[bool]:
    """Apply a confirmed access state using the account's stable internal identity."""
    with get_db() as conn:
        conn.execute('BEGIN IMMEDIATE')
        target = conn.execute('SELECT merged_into_user_id FROM users WHERE id=?', (user_id,)).fetchone()
        if target and target['merged_into_user_id'] is not None:
            raise ValueError('merged account is a historical identity')
        cursor = conn.execute(
            "UPDATE users SET is_banned=?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
            (int(banned), _positive_id(user_id, "account id")),
        )
    return bool(banned) if cursor.rowcount else None


def toggle_user_ban(telegram_id: int) -> Optional[bool]:
    user = get_user_by_telegram_id(telegram_id)
    if not user:
        return None
    next_value = 0 if user["is_banned"] else 1
    with get_db() as conn:
        conn.execute(
            "UPDATE users SET is_banned = ?, updated_at = CURRENT_TIMESTAMP "
            "WHERE telegram_id = ?",
            (next_value, int(telegram_id)),
        )
    return bool(next_value)


def mark_user_bot_blocked(telegram_id: int) -> bool:
    with get_db() as conn:
        cursor = conn.execute(
            "UPDATE users SET is_bot_blocked = 1, updated_at = CURRENT_TIMESTAMP "
            "WHERE telegram_id = ?",
            (int(telegram_id),),
        )
    return cursor.rowcount > 0


def mark_user_bot_unblocked(telegram_id: int) -> bool:
    with get_db() as conn:
        cursor = conn.execute(
            "UPDATE users SET is_bot_blocked = 0, updated_at = CURRENT_TIMESTAMP "
            "WHERE telegram_id = ? AND is_bot_blocked = 1",
            (int(telegram_id),),
        )
    return cursor.rowcount > 0


def get_all_users_count() -> int:
    with get_db() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS count FROM users WHERE is_banned = 0"
        ).fetchone()
    return int(row["count"])


def get_new_users_count_today() -> int:
    with get_db() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS count FROM users "
            "WHERE created_at >= datetime('now', '-1 day')"
        ).fetchone()
    return int(row["count"])


def get_users_stats() -> dict[str, int]:
    with get_db() as conn:
        row = conn.execute(
            """
            SELECT
                COUNT(*) AS total,
                SUM(CASE WHEN is_banned = 1 THEN 1 ELSE 0 END) AS banned,
                SUM(CASE WHEN is_bot_blocked = 1 THEN 1 ELSE 0 END) AS bot_blocked,
                SUM(CASE WHEN is_banned = 0 AND is_bot_blocked = 0
                    THEN 1 ELSE 0 END) AS available
            FROM users
            """
        ).fetchone()
    total = int(row["total"] or 0)
    banned = int(row["banned"] or 0)
    blocked = int(row["bot_blocked"] or 0)
    return {
        "total": total,
        "available": int(row["available"] or 0),
        "banned": banned,
        "bot_blocked": blocked,
    }


def get_all_users_paginated(
    offset: int = 0,
    limit: int = 20,
    filter_type: str = "all",
    *, search: str = "", user_id: int | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """List users using only basic access-state filters."""
    filters = {
        "all": ("1 = 1", ()),
        "available": ("is_banned = 0 AND is_bot_blocked = 0", ()),
        "banned": ("is_banned = 1", ()),
        "bot_blocked": ("is_bot_blocked = 1", ()),
    }
    if filter_type not in filters:
        return [], 0
    where, params = filters[filter_type]
    if search:
        where += " AND (instr(lower(COALESCE(username,'')),lower(?)) > 0 OR CAST(id AS TEXT)=? OR CAST(telegram_id AS TEXT)=?)"
        params = (*params, search.lstrip("@"), search, search)
    if user_id is not None:
        where += " AND id=?"
        params = (*params, int(user_id))
    safe_limit = min(max(int(limit), 1), 100)
    safe_offset = max(int(offset), 0)
    with get_db() as conn:
        total_row = conn.execute(
            f"SELECT COUNT(*) AS count FROM users WHERE {where}", params
        ).fetchone()
        rows = conn.execute(
            f"SELECT * FROM users WHERE {where} ORDER BY id DESC LIMIT ? OFFSET ?",
            (*params, safe_limit, safe_offset),
        ).fetchall()
    return [dict(row) for row in rows], int(total_row["count"])


__all__ = [name for name in globals() if name.startswith("get_") or name.startswith("is_") or name.startswith("mark_") or name.startswith("toggle_") or name in {"set_user_banned", "set_account_banned", "create_account", "bind_telegram_identity"}]
