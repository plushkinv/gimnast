"""Persistence for Telegram conversation context and managed resources."""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .connection import get_db
from .db_events import insert_outbox_event_record


_CHAT_TYPES = frozenset({"private", "group", "supergroup", "channel", "unknown"})
_RESOURCE_TYPES = frozenset({"group", "supergroup", "channel", "topic"})
_LOCALE_RE = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8}){0,2}$")


def build_resource_key(chat_id: int, thread_id: int = 0) -> str:
    chat = int(chat_id)
    thread = max(int(thread_id), 0)
    return f"telegram:{chat}:topic:{thread}" if thread else f"telegram:{chat}"


def get_managed_resource(resource_id: int) -> dict[str, Any] | None:
    with get_db() as conn:
        row = conn.execute(
            """
            SELECT resource.*, owner.telegram_id AS owner_telegram_id,
                   binder.telegram_id AS bound_by_telegram_id
            FROM managed_telegram_resources AS resource
            JOIN users AS owner ON owner.id = resource.owner_user_id
            JOIN users AS binder ON binder.id = resource.bound_by_user_id
            WHERE resource.id = ?
            """,
            (int(resource_id),),
        ).fetchone()
    return dict(row) if row else None


def find_managed_resource(
    chat_id: int,
    thread_id: int = 0,
    *,
    include_parent: bool = False,
) -> dict[str, Any] | None:
    chat = int(chat_id)
    thread = max(int(thread_id), 0)
    with get_db() as conn:
        if include_parent and thread:
            row = conn.execute(
                """
                SELECT * FROM managed_telegram_resources
                WHERE chat_id = ? AND thread_id IN (?, 0)
                ORDER BY CASE WHEN thread_id = ? THEN 0 ELSE 1 END
                LIMIT 1
                """,
                (chat, thread, thread),
            ).fetchone()
        else:
            row = conn.execute(
                """
                SELECT * FROM managed_telegram_resources
                WHERE chat_id = ? AND thread_id = ?
                """,
                (chat, thread),
            ).fetchone()
    return dict(row) if row else None


def list_managed_resources(
    *,
    status: str = "active",
    owner_user_id: int | None = None,
    offset: int = 0,
    limit: int = 50,
    resource_types: tuple[str, ...] = (),
    search: str = "",
    resource_id: int | None = None,
    visible_to_actor_id: int | None = None,
    additional_permission: str | None = None,
) -> tuple[list[dict[str, Any]], int]:
    normalized_status = str(status or "active").strip().casefold()
    if normalized_status not in {"active", "archived", "unavailable", "all"}:
        raise ValueError("unsupported resource status")
    conditions: list[str] = []
    params: list[Any] = []
    if normalized_status != "all":
        conditions.append("resource.status = ?")
        params.append(normalized_status)
    if owner_user_id is not None:
        conditions.append("resource.owner_user_id = ?")
        params.append(int(owner_user_id))
    if resource_types:
        if set(resource_types) - _RESOURCE_TYPES:
            raise ValueError("unsupported resource type")
        conditions.append("resource.resource_type IN (" + ",".join("?" for _ in resource_types) + ")")
        params.extend(resource_types)
    if search:
        conditions.append("(instr(lower(COALESCE(resource.title,'')),lower(?)) > 0 OR "
                          "instr(lower(COALESCE(resource.username,'')),lower(?)) > 0 OR CAST(resource.id AS TEXT)=?)")
        params.extend((search, search.lstrip("@"), search))
    if resource_id is not None:
        conditions.append("resource.id=?")
        params.append(int(resource_id))
    where = " AND ".join(conditions) or "1 = 1"
    safe_offset = max(int(offset), 0)
    safe_limit = min(max(int(limit), 1), 100)
    with get_db() as conn:
        if visible_to_actor_id is not None:
            from .db_authorization import has_permission

            # Share the existing owner/global/scoped permission evaluator. Apply
            # visibility before pagination so inaccessible resources leak no counts.
            candidates = conn.execute(
                f"SELECT resource.* FROM managed_telegram_resources AS resource WHERE {where} "
                "ORDER BY resource.updated_at DESC, resource.id DESC", params,
            )
            visible = [dict(row) for row in candidates if any(
                has_permission(visible_to_actor_id, permission, resource_id=row["id"], conn=conn)
                for permission in ("core.resources.view", "core.resources.manage", additional_permission) if permission
            )]
            return visible[safe_offset:safe_offset + safe_limit], len(visible)
        total = conn.execute(
            f"""
            SELECT COUNT(*) AS count
            FROM managed_telegram_resources AS resource
            JOIN users AS owner ON owner.id = resource.owner_user_id
            WHERE {where}
            """,
            params,
        ).fetchone()
        rows = conn.execute(
            f"""
            SELECT resource.*, owner.telegram_id AS owner_telegram_id
            FROM managed_telegram_resources AS resource
            JOIN users AS owner ON owner.id = resource.owner_user_id
            WHERE {where}
            ORDER BY resource.updated_at DESC, resource.id DESC
            LIMIT ? OFFSET ?
            """,
            (*params, safe_limit, safe_offset),
        ).fetchall()
    return [dict(row) for row in rows], int(total["count"])


def bind_managed_resource(
    *,
    chat_id: int,
    thread_id: int,
    resource_type: str,
    title: str | None,
    username: str | None,
    owner_user_id: int,
    bound_by_user_id: int,
    allow_owner_transfer: bool = False,
) -> dict[str, Any]:
    chat = int(chat_id)
    thread = max(int(thread_id), 0)
    normalized_type = str(resource_type).strip().casefold()
    if normalized_type not in _RESOURCE_TYPES:
        raise ValueError("unsupported managed resource type")
    if normalized_type == "topic" and thread == 0:
        raise ValueError("topic resources require a positive thread id")
    if normalized_type != "topic" and thread != 0:
        raise ValueError("non-topic resources cannot carry a thread id")

    normalized_title = str(title or "").strip()[:255] or None
    normalized_username = str(username or "").strip().lstrip("@").casefold()[:64] or None
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        prior = conn.execute(
            "SELECT id, status, owner_user_id FROM managed_telegram_resources WHERE chat_id = ? AND thread_id = ?",
            (chat, thread),
        ).fetchone()
        owner = conn.execute(
            "SELECT id FROM users WHERE id = ?",
            (int(owner_user_id),),
        ).fetchone()
        binder = conn.execute(
            "SELECT id, is_banned FROM users WHERE id = ?",
            (int(bound_by_user_id),),
        ).fetchone()
        if not owner or not binder:
            raise ValueError("resource owner and binder must be known users")
        if binder["is_banned"]:
            raise PermissionError("resource binding requires an active account")
        if prior and int(prior["owner_user_id"]) != int(owner_user_id) and not allow_owner_transfer:
            raise ValueError("the resource already belongs to another installation owner")
        conn.execute(
            """
            INSERT INTO managed_telegram_resources(
                resource_key, chat_id, thread_id, resource_type, title, username,
                status, owner_user_id, bound_by_user_id, last_verified_at
            ) VALUES (?, ?, ?, ?, ?, ?, 'active', ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(chat_id, thread_id) DO UPDATE SET
                resource_key = excluded.resource_key,
                resource_type = excluded.resource_type,
                title = excluded.title,
                username = excluded.username,
                status = 'active',
                owner_user_id = excluded.owner_user_id,
                bound_by_user_id = excluded.bound_by_user_id,
                last_verified_at = CURRENT_TIMESTAMP,
                updated_at = CURRENT_TIMESTAMP
            """,
            (
                build_resource_key(chat, thread),
                chat,
                thread,
                normalized_type,
                normalized_title,
                normalized_username,
                int(owner["id"]),
                int(binder["id"]),
            ),
        )
        row = conn.execute(
            "SELECT id FROM managed_telegram_resources WHERE chat_id = ? AND thread_id = ?",
            (chat, thread),
        ).fetchone()
        if prior is None or str(prior["status"]) != "active":
            event_id = uuid.uuid4().hex
            occurred_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
            resource_id = int(row["id"])
            insert_outbox_event_record(
                {
                    "event_id": event_id,
                    "event_type": "telegram.resource_bound",
                    "contract_version": 1,
                    "occurred_at": occurred_at,
                    "source_type": "telegram",
                    "actor_json": json.dumps(
                        {"kind": "user", "user_id": int(bound_by_user_id)},
                        sort_keys=True,
                        separators=(",", ":"),
                    ),
                    "chat_json": json.dumps(
                        {"chat_id": chat, "thread_id": thread, "resource_id": resource_id},
                        sort_keys=True,
                        separators=(",", ":"),
                    ),
                    "subject_json": json.dumps(
                        {
                            "type": "resource",
                            "key": build_resource_key(chat, thread),
                            "resource_id": resource_id,
                            "chat_id": chat,
                            "status": "active",
                        },
                        sort_keys=True,
                        separators=(",", ":"),
                    ),
                    "correlation_id": event_id,
                    "idempotency_key": (
                        f"telegram.resource_bound:{resource_id}:"
                        f"{int(owner['id'])}:{event_id}"
                    ),
                    "payload_json": json.dumps(
                        {
                            "resource_id": resource_id,
                            "resource_type": normalized_type,
                            "chat_id": chat,
                            "thread_id": thread,
                        },
                        sort_keys=True,
                        separators=(",", ":"),
                    ),
                },
                conn=conn,
            )
    return get_managed_resource(int(row["id"]))


def set_managed_resource_status(resource_id: int, status: str) -> bool:
    normalized = str(status).strip().casefold()
    if normalized not in {"active", "archived", "unavailable"}:
        raise ValueError("unsupported resource status")
    with get_db() as conn:
        cursor = conn.execute(
            """
            UPDATE managed_telegram_resources
            SET status = ?, updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (normalized, int(resource_id)),
        )
    return cursor.rowcount > 0


def refresh_managed_resource(
    resource_id: int,
    *,
    actor_id: int,
    expected_resource: dict[str, Any],
    title: str | None,
    username: str | None,
    status: str = "active",
) -> bool:
    normalized_status = str(status).strip().casefold()
    if normalized_status not in {"active", "unavailable"}:
        raise ValueError("verification can only mark a resource active or unavailable")
    with get_db() as conn:
        from .db_authorization import has_permission

        conn.execute("BEGIN IMMEDIATE")
        current = conn.execute(
            "SELECT * FROM managed_telegram_resources WHERE id = ?", (int(resource_id),),
        ).fetchone()
        if (
            current is None or current["status"] == "archived"
            or any(current[key] != expected_resource.get(key) for key in current.keys())
            or not has_permission(actor_id, "core.resources.manage", resource_id=resource_id, conn=conn)
        ):
            return False
        cursor = conn.execute(
            """
            UPDATE managed_telegram_resources
            SET title = ?, username = ?, status = ?,
                last_verified_at = CURRENT_TIMESTAMP,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (
                str(title or "").strip()[:255] or None,
                str(username or "").strip().lstrip("@").casefold()[:64] or None,
                normalized_status,
                int(resource_id),
            ),
        )
    return cursor.rowcount > 0


def upsert_conversation_context(
    *,
    actor_telegram_id: int,
    chat_id: int,
    thread_id: int,
    chat_type: str,
    locale: str | None,
    timezone: str,
    last_message_id: int | None,
    last_event_type: str,
    locale_source: str = "unknown",
    timezone_source: str = "unknown",
) -> dict[str, Any]:
    normalized_chat_type = str(chat_type or "unknown").strip().casefold()
    if normalized_chat_type not in _CHAT_TYPES:
        normalized_chat_type = "unknown"
    normalized_event = str(last_event_type or "other").strip().casefold()
    if normalized_event not in {"message", "callback", "other"}:
        normalized_event = "other"
    normalized_locale = str(locale or "").strip().replace("_", "-") or None
    if normalized_locale is not None and (
        len(normalized_locale) > 32 or not _LOCALE_RE.fullmatch(normalized_locale)
    ):
        raise ValueError("invalid conversation locale")
    normalized_timezone = str(timezone or "UTC").strip()
    if len(normalized_timezone) > 64:
        raise ValueError("invalid conversation timezone")
    try:
        ZoneInfo(normalized_timezone)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError("invalid conversation timezone") from exc
    normalized_locale_source = str(locale_source or "unknown").strip().casefold()
    normalized_timezone_source = str(timezone_source or "unknown").strip().casefold()
    allowed_sources = {
        "resource",
        "user",
        "telegram_user",
        "installation",
        "runtime_override",
        "stock",
        "unknown",
    }
    if normalized_locale_source not in allowed_sources:
        normalized_locale_source = "unknown"
    if normalized_timezone_source not in allowed_sources:
        normalized_timezone_source = "unknown"
    chat = int(chat_id)
    thread = max(int(thread_id), 0)

    with get_db() as conn:
        actor = conn.execute(
            "SELECT id FROM users WHERE telegram_id = ?",
            (int(actor_telegram_id),),
        ).fetchone()
        if not actor:
            raise ValueError("conversation actor must be a known user")
        resource = conn.execute(
            """
            SELECT id
            FROM managed_telegram_resources
            WHERE chat_id = ? AND thread_id IN (?, 0) AND status = 'active'
            ORDER BY CASE WHEN thread_id = ? THEN 0 ELSE 1 END
            LIMIT 1
            """,
            (chat, thread, thread),
        ).fetchone()
        conn.execute(
            """
            INSERT INTO conversation_contexts(
                actor_user_id, chat_id, thread_id, chat_type, managed_resource_id,
                locale, timezone, last_message_id, last_event_type
                , locale_source, timezone_source
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(actor_user_id, chat_id, thread_id) DO UPDATE SET
                chat_type = excluded.chat_type,
                managed_resource_id = excluded.managed_resource_id,
                locale = excluded.locale,
                timezone = excluded.timezone,
                last_message_id = excluded.last_message_id,
                last_event_type = excluded.last_event_type,
                locale_source = excluded.locale_source,
                timezone_source = excluded.timezone_source,
                updated_at = CURRENT_TIMESTAMP
            """,
            (
                int(actor["id"]),
                chat,
                thread,
                normalized_chat_type,
                int(resource["id"]) if resource else None,
                normalized_locale,
                normalized_timezone,
                int(last_message_id) if last_message_id is not None else None,
                normalized_event,
                normalized_locale_source,
                normalized_timezone_source,
            ),
        )
        row = conn.execute(
            """
            SELECT context.*, users.telegram_id AS actor_telegram_id
            FROM conversation_contexts AS context
            JOIN users ON users.id = context.actor_user_id
            WHERE context.actor_user_id = ? AND context.chat_id = ? AND context.thread_id = ?
            """,
            (int(actor["id"]), chat, thread),
        ).fetchone()
    return dict(row)


def get_conversation_context(
    actor_telegram_id: int,
    chat_id: int,
    thread_id: int = 0,
) -> dict[str, Any] | None:
    with get_db() as conn:
        row = conn.execute(
            """
            SELECT context.*, users.telegram_id AS actor_telegram_id
            FROM conversation_contexts AS context
            JOIN users ON users.id = context.actor_user_id
            WHERE users.telegram_id = ? AND context.chat_id = ? AND context.thread_id = ?
            """,
            (int(actor_telegram_id), int(chat_id), max(int(thread_id), 0)),
        ).fetchone()
    return dict(row) if row else None


__all__ = [
    "bind_managed_resource",
    "build_resource_key",
    "find_managed_resource",
    "get_conversation_context",
    "get_managed_resource",
    "list_managed_resources",
    "refresh_managed_resource",
    "set_managed_resource_status",
    "upsert_conversation_context",
]
