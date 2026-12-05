"""Generic settings and Yadreno Admin runtime state."""

from __future__ import annotations

import datetime as dt
import hashlib
import uuid
import json
from collections.abc import Mapping
from typing import Any, Optional

from bot.services.yadreno_admin_hub_contract import YADRENO_ADMIN_CUSTOMIZATION_TOPIC_ID
from .connection import get_db


UPDATE_NOTIFICATIONS_ENABLED_SETTING = "update_notifications_enabled"

YADRENO_ADMIN_API_KEY_SETTING = "yadreno_admin_api_key"
YADRENO_ADMIN_SERVER_IP_SETTING = "yadreno_admin_server_ip"
YADRENO_ADMIN_CORE_CHANGES_ENABLED_SETTING = "yadreno_admin_core_changes_enabled"
YADRENO_ADMIN_REQUEST_SETTING_PREFIX = "yadreno_admin_request"
YADRENO_ADMIN_TOOL_CALL_SETTING_PREFIX = "yadreno_admin_tool_call"
YADRENO_ADMIN_TOOL_RUNTIME_SETTING_PREFIX = "yadreno_admin_tool_runtime"


def get_setting(key: str, default: Optional[str] = None) -> Optional[str]:
    with get_db() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (str(key),)).fetchone()
    return row["value"] if row else default


def set_setting(key: str, value: str) -> None:
    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO settings(key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (str(key), str(value)),
        )


def set_settings(values: Mapping[str, object], *, expected: Mapping[str, str | None] | None = None) -> None:
    """Persist a bounded group of settings in one transaction."""
    normalized = [(str(key), str(value)) for key, value in values.items()]
    if not normalized:
        return
    with get_db() as conn:
        if expected is not None:
            conn.execute("BEGIN IMMEDIATE")
            for key, value in expected.items():
                row = conn.execute("SELECT value FROM settings WHERE key=?", (str(key),)).fetchone()
                if (row["value"] if row else None) != value:
                    raise ValueError("settings changed since the configuration was reviewed")
        conn.executemany(
            """
            INSERT INTO settings(key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            normalized,
        )


def delete_setting(key: str) -> bool:
    with get_db() as conn:
        cursor = conn.execute("DELETE FROM settings WHERE key = ?", (str(key),))
    return cursor.rowcount > 0


def is_update_notifications_enabled() -> bool:
    return get_setting(UPDATE_NOTIFICATIONS_ENABLED_SETTING, "1") == "1"


def get_yadreno_admin_api_key() -> Optional[str]:
    return get_setting(YADRENO_ADMIN_API_KEY_SETTING)


def set_yadreno_admin_api_key(api_key: str) -> None:
    set_setting(YADRENO_ADMIN_API_KEY_SETTING, api_key.strip())


def delete_yadreno_admin_api_key() -> bool:
    return delete_setting(YADRENO_ADMIN_API_KEY_SETTING)


def get_yadreno_admin_server_ip() -> str:
    return get_setting(YADRENO_ADMIN_SERVER_IP_SETTING, "") or ""


def set_yadreno_admin_server_ip(server_ip: str) -> None:
    set_setting(YADRENO_ADMIN_SERVER_IP_SETTING, server_ip.strip())


def delete_yadreno_admin_server_ip() -> bool:
    return delete_setting(YADRENO_ADMIN_SERVER_IP_SETTING)


def is_yadreno_admin_core_changes_enabled() -> bool:
    return get_setting(YADRENO_ADMIN_CORE_CHANGES_ENABLED_SETTING, "0") == "1"


def set_yadreno_admin_core_changes_enabled(enabled: bool) -> None:
    """Allow or deny only future Yadreno Admin core modifications."""
    set_setting(YADRENO_ADMIN_CORE_CHANGES_ENABLED_SETTING, "1" if enabled else "0")


def get_yadreno_admin_installation_key_id() -> str:
    """Non-secret identity of the configured Hub installation credential."""
    return hashlib.sha256((get_yadreno_admin_api_key() or "").encode()).hexdigest()


def _request_binding_prefix(installation_key_id: str | None = None) -> str:
    identity = installation_key_id or get_yadreno_admin_installation_key_id()
    return f"{YADRENO_ADMIN_REQUEST_SETTING_PREFIX}:binding:{identity}:"


def get_yadreno_admin_application_id() -> str:
    """Keep the installation identity stable across key rotation and concurrent first use."""
    key = "yadreno_admin_application_id"
    with get_db() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        if row is None:
            conn.execute("INSERT INTO settings(key,value) VALUES (?,?) ON CONFLICT(key) DO NOTHING",
                         (key, str(uuid.uuid4())))
            row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        value = row[0]
    parsed = uuid.UUID(value)
    if parsed.version != 4 or str(parsed) != value:
        raise ValueError("Invalid satellite application identity")
    return value


def bind_yadreno_admin_request(topic_id: int, submission: dict, request_id: int, *, installation_key_id: str) -> None:
    """Record the accepted request, its original author, grants and target together."""
    context = submission.get('context')
    if len(json.dumps(context, ensure_ascii=False).encode()) > 65536:
        raise ValueError('request context exceeds 64 KiB')
    with get_db() as conn:
        conn.execute('BEGIN IMMEDIATE')
        credential = conn.execute('SELECT value FROM settings WHERE key=?', (YADRENO_ADMIN_API_KEY_SETTING,)).fetchone()
        current_key = hashlib.sha256((credential[0] if credential else '').encode()).hexdigest()
        if current_key != installation_key_id:
            raise ValueError('installation key changed during admission')
        prefix = _request_binding_prefix(installation_key_id)
        records = dict(_request_bindings(conn, prefix))
        key = f'{prefix}{int(request_id)}'
        identity = {'request_id': int(request_id), 'telegram_id': submission['telegram_id'],
                    'topic_id': int(topic_id), 'context': context,
                    'capabilities': submission['capabilities'], 'skill_id': submission['skill_id']}
        if 'transfer' in submission:
            identity['transfer'] = submission['transfer']
        existing = records.get(key)
        if existing and any(existing.get(name) != value for name, value in identity.items()):
            raise ValueError('accepted request identity cannot change')
        for previous_key, previous in records.items():
            if previous['topic_id'] == int(topic_id) and previous_key != key:
                previous.pop('last', None)
                if previous.get('active') or previous.get('image_delivery_pending'):
                    conn.execute('UPDATE settings SET value=? WHERE key=?', (json.dumps(previous), previous_key))
                else:
                    conn.execute('DELETE FROM settings WHERE key=?', (previous_key,))
        conn.execute('INSERT OR REPLACE INTO settings(key,value) VALUES (?,?)',
                     (key, json.dumps({**(existing or {}), **identity, 'active': True, 'last': True})))


def _request_bindings(conn: Any, prefix: str | None = None) -> list[tuple[str, dict[str, Any]]]:
    prefix = prefix or _request_binding_prefix()
    return [(row["key"], json.loads(row["value"])) for row in conn.execute(
        "SELECT key,value FROM settings WHERE key LIKE ?", (f"{prefix}%",)).fetchall()]


def _request_id(kind: str, telegram_id: int, topic_id: int) -> Optional[int]:
    with get_db() as conn:
        records = _request_bindings(conn)
    return max((int(record["request_id"]) for _, record in records
                if record["topic_id"] == int(topic_id) and record.get(kind)), default=None)


def _set_request_id(kind: str, telegram_id: int, topic_id: int, request_id: int) -> None:
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        records = dict(_request_bindings(conn))
        key = f"{_request_binding_prefix()}{int(request_id)}"
        record = records.get(key) or {"request_id": int(request_id),
                                     "telegram_id": int(telegram_id), "topic_id": int(topic_id)}
        if record["topic_id"] != int(topic_id):
            raise ValueError("Hub request topic cannot change")
        if kind == "last":
            for previous_key, previous in records.items():
                if previous["topic_id"] == int(topic_id) and previous_key != key:
                    previous.pop("last", None)
                    if previous.get("active") or previous.get("image_delivery_pending"):
                        conn.execute("UPDATE settings SET value=? WHERE key=?", (json.dumps(previous), previous_key))
                    else:
                        conn.execute("DELETE FROM settings WHERE key=?", (previous_key,))
        record[kind] = True
        conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES (?,?)", (key, json.dumps(record)))


def _clear_request_id(kind: str, topic_id: int, request_id: Optional[int] = None) -> bool:
    changed = False
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        for key, record in _request_bindings(conn):
            if record["topic_id"] != int(topic_id) or (request_id is not None and record["request_id"] != request_id):
                continue
            changed = bool(record.pop(kind, False)) or changed
            if record.get("active") or record.get("last") or record.get("image_delivery_pending"):
                conn.execute("UPDATE settings SET value=? WHERE key=?", (json.dumps(record), key))
            else:
                conn.execute("DELETE FROM settings WHERE key=?", (key,))
    return changed


def get_yadreno_admin_request_author(request_id: int) -> Optional[int]:
    with get_db() as conn:
        for _, record in _request_bindings(conn):
            if record["request_id"] == int(request_id):
                return int(record["telegram_id"])
    return None


def get_yadreno_admin_active_request_id(telegram_id: int, topic_id: int) -> Optional[int]:
    return _request_id("active", telegram_id, topic_id)


def set_yadreno_admin_request_context(request_id: int, context: dict[str, Any]) -> None:
    if len(json.dumps(context, ensure_ascii=False).encode()) > 65536:
        raise ValueError("request context exceeds 64 KiB")
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        for key, record in _request_bindings(conn):
            if record["request_id"] == int(request_id):
                if "context" in record and record["context"] != context:
                    raise ValueError("accepted request context cannot change")
                record["context"] = context
                conn.execute("UPDATE settings SET value=? WHERE key=?", (json.dumps(record), key))
                return
    raise ValueError("request is not bound")


def get_yadreno_admin_request_context(request_id: int) -> dict[str, Any] | None:
    with get_db() as conn:
        for _, record in _request_bindings(conn):
            if record["request_id"] == int(request_id):
                return record.get("context")
    return None


def set_yadreno_admin_active_request_id(telegram_id: int, topic_id: int, request_id: int) -> None:
    _set_request_id("active", telegram_id, topic_id, request_id)


def clear_yadreno_admin_active_request_id(telegram_id: int, topic_id: int, request_id: Optional[int] = None) -> bool:
    return _clear_request_id("active", topic_id, request_id)


def list_yadreno_admin_active_requests() -> list[dict[str, int]]:
    with get_db() as conn:
        return [{name: int(record[name]) for name in ("telegram_id", "topic_id", "request_id")}
                for _, record in _request_bindings(conn) if record.get("active")]


def get_yadreno_admin_last_request_id(telegram_id: int, topic_id: int) -> Optional[int]:
    return _request_id("last", telegram_id, topic_id)


def set_yadreno_admin_last_request_id(telegram_id: int, topic_id: int, request_id: int) -> None:
    _set_request_id("last", telegram_id, topic_id, request_id)


def clear_yadreno_admin_last_request_id(telegram_id: int, topic_id: int, request_id: Optional[int] = None) -> bool:
    return _clear_request_id("last", topic_id, request_id)


def _tool_call_key(request_id: int, tool_call_id: str) -> str:
    return f"{YADRENO_ADMIN_TOOL_CALL_SETTING_PREFIX}:{int(request_id)}:{tool_call_id}"


def mark_yadreno_admin_tool_call_started(request_id: int, tool_call_id: str) -> bool:
    with get_db() as conn:
        cursor = conn.execute(
            "INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)",
            (
                _tool_call_key(request_id, tool_call_id),
                dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            ),
        )
    return cursor.rowcount > 0


def clear_yadreno_admin_tool_call_started(request_id: int, tool_call_id: str) -> bool:
    return delete_setting(_tool_call_key(request_id, tool_call_id))


def _tool_runtime_key(request_id: int, tool_call_id: str) -> str:
    return f"{YADRENO_ADMIN_TOOL_RUNTIME_SETTING_PREFIX}:{int(request_id)}:{tool_call_id}"


def set_yadreno_admin_tool_runtime(
    request_id: int,
    tool_call_id: str,
    tool: str,
    *,
    topic_id: int = YADRENO_ADMIN_CUSTOMIZATION_TOPIC_ID,
    pid: Optional[int] = None,
    started_at: Optional[str] = None,
) -> None:
    payload = {
        "request_id": int(request_id),
        "tool_call_id": str(tool_call_id),
        "tool": str(tool),
        "topic_id": int(topic_id),
        "pid": int(pid) if pid is not None else None,
        "started_at": started_at
        or dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
    }
    set_setting(
        _tool_runtime_key(request_id, tool_call_id),
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
    )


def clear_yadreno_admin_tool_runtime(request_id: int, tool_call_id: str) -> bool:
    return delete_setting(_tool_runtime_key(request_id, tool_call_id))


def list_yadreno_admin_tool_runtime(
    request_id: Optional[int] = None,
    topic_id: Optional[int] = None,
) -> list[dict[str, Any]]:
    prefix = f"{YADRENO_ADMIN_TOOL_RUNTIME_SETTING_PREFIX}:"
    with get_db() as conn:
        rows = conn.execute(
            "SELECT value FROM settings WHERE key LIKE ?", (f"{prefix}%",)
        ).fetchall()
    result: list[dict[str, Any]] = []
    for row in rows:
        try:
            payload = json.loads(row["value"])
            current_request_id = int(payload.get("request_id") or 0)
            current_topic_id = int(payload.get("topic_id"))
        except (AttributeError, TypeError, ValueError, json.JSONDecodeError):
            continue
        if request_id is not None and current_request_id != int(request_id):
            continue
        if topic_id is not None and current_topic_id != int(topic_id):
            continue
        payload["request_id"] = current_request_id
        payload["topic_id"] = current_topic_id
        result.append(payload)
    return result


__all__ = [name for name in globals() if name.startswith(("get_", "set_", "delete_", "is_", "list_", "mark_", "clear_", "normalize_"))]
__all__.append("bind_yadreno_admin_request")
