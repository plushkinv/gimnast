"""Atomic settings storage for the all-users broadcast editor."""

from __future__ import annotations

import json
from typing import Any, Optional

from .connection import get_db

BROADCAST_CONTENT_SETTING = "broadcast_message"
BROADCAST_STYLE_SETTING = "broadcast_style_profile"
BROADCAST_AUDIENCE_SETTING = "broadcast_audience_json"
BROADCAST_CONFIG_REVISION_SETTING = "broadcast_config_revision"
BROADCAST_STAGE_PREFIX = "broadcast_editor_stage"
BROADCAST_CONFIRM_PREFIX = "broadcast_confirm"


def _stage_key(actor_id: int) -> str:
    return f"{BROADCAST_STAGE_PREFIX}:account:{int(actor_id)}"


def _confirm_key(actor_id: int) -> str:
    return f"{BROADCAST_CONFIRM_PREFIX}:account:{int(actor_id)}"


def _read_setting(conn: Any, key: str) -> Optional[str]:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return str(row["value"]) if row and row["value"] is not None else None


def _write_setting(conn: Any, key: str, value: str) -> None:
    if key == BROADCAST_CONTENT_SETTING or key.startswith(BROADCAST_STAGE_PREFIX + ':'):
        material = json.loads(value)
        if key != BROADCAST_CONTENT_SETTING:
            material = material.get('content') or {}
        reference = str(material.get('photo_file_id') or '')
        if reference.startswith('app-file:') and not conn.execute(
                "SELECT 1 FROM application_files WHERE file_id=? AND media_type='photo'",
                (reference.removeprefix('app-file:'),)).fetchone():
            raise ValueError('broadcast photo is unavailable')
    conn.execute(
        """
        INSERT INTO settings (key, value) VALUES (?, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        (key, value),
    )


def _safe_revision(raw: Optional[str]) -> int:
    try:
        return max(0, int(raw or 0))
    except (TypeError, ValueError):
        return 0


def _invalidate_confirmations(conn: Any) -> None:
    conn.execute("DELETE FROM settings WHERE key LIKE ?", (f"{BROADCAST_CONFIRM_PREFIX}:%",))


def _editor_snapshot(conn: Any, actor_id: int) -> dict[str, Optional[str]]:
    keys = (
        BROADCAST_CONTENT_SETTING,
        BROADCAST_STYLE_SETTING,
        BROADCAST_AUDIENCE_SETTING,
        BROADCAST_CONFIG_REVISION_SETTING,
        _stage_key(actor_id),
    )
    rows = conn.execute(
        f"SELECT key, value FROM settings WHERE key IN ({','.join('?' for _ in keys)})",
        keys,
    ).fetchall()
    values = {str(row["key"]): row["value"] for row in rows}
    return {
        "content": values.get(BROADCAST_CONTENT_SETTING),
        "style": values.get(BROADCAST_STYLE_SETTING),
        "audience": values.get(BROADCAST_AUDIENCE_SETTING),
        "config_revision": values.get(BROADCAST_CONFIG_REVISION_SETTING),
        "stage": values.get(_stage_key(actor_id)),
    }


def get_broadcast_editor_snapshot(actor_id: int) -> dict[str, Optional[str]]:
    """Read the stage and working configuration in one SQLite snapshot."""
    with get_db() as conn:
        return _editor_snapshot(conn, actor_id)


def compare_and_swap_broadcast_stage(
    actor_id: int,
    expected_snapshot: dict[str, Optional[str]],
    raw_stage: str,
    *, image_receipt=None,
) -> tuple[bool, Optional[str]]:
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        current = _editor_snapshot(conn, actor_id)
        if current != expected_snapshot:
            return False, current["stage"]
        _write_setting(conn, _stage_key(actor_id), raw_stage)
        if image_receipt is not None:
            from .db_yadreno_images import store_stage_image_result
            store_stage_image_result(conn, *image_receipt)
        return True, raw_stage


def delete_broadcast_editor_stage(actor_id: int, *, expected_raw_stage: str | None = None) -> bool:
    with get_db() as conn:
        conn.execute('BEGIN IMMEDIATE')
        if expected_raw_stage is not None and _read_setting(conn, _stage_key(actor_id)) != expected_raw_stage:
            return False
        cursor = conn.execute("DELETE FROM settings WHERE key = ?", (_stage_key(actor_id),))
        conn.execute('DELETE FROM settings WHERE key = ?', (_confirm_key(actor_id),))
    return cursor.rowcount > 0


def _set_working_value_with_revision(key: str, value: str) -> int:
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        revision = _safe_revision(_read_setting(conn, BROADCAST_CONFIG_REVISION_SETTING)) + 1
        _write_setting(conn, key, value)
        _write_setting(conn, BROADCAST_CONFIG_REVISION_SETTING, str(revision))
        _invalidate_confirmations(conn)
    return revision


def set_broadcast_content_with_revision(raw_content: str) -> int:
    return _set_working_value_with_revision(BROADCAST_CONTENT_SETTING, raw_content)


def apply_broadcast_editor_stage(
    actor_id: int,
    *,
    expected_raw_stage: str,
    expected_config_revision: int,
    raw_content: str,
    raw_style: Optional[str],
    raw_audience: Optional[str] = None,
    raw_saved_stage: str,
) -> dict[str, Any]:
    """Atomically apply content/style changes with two revision checks."""
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        current_stage = _read_setting(conn, _stage_key(actor_id))
        current_config = _safe_revision(_read_setting(conn, BROADCAST_CONFIG_REVISION_SETTING))
        if current_stage != expected_raw_stage:
            return {"status": "stage_conflict", "stage": current_stage, "config_revision": current_config}
        if current_config != int(expected_config_revision):
            return {"status": "config_conflict", "stage": current_stage, "config_revision": current_config}
        next_revision = current_config + 1
        _write_setting(conn, BROADCAST_CONTENT_SETTING, raw_content)
        if raw_style is not None:
            _write_setting(conn, BROADCAST_STYLE_SETTING, raw_style)
        if raw_audience is not None:
            _write_setting(conn, BROADCAST_AUDIENCE_SETTING, raw_audience)
        _write_setting(conn, BROADCAST_CONFIG_REVISION_SETTING, str(next_revision))
        _write_setting(conn, _stage_key(actor_id), raw_saved_stage)
        _invalidate_confirmations(conn)
        return {"status": "ok", "stage": raw_saved_stage, "config_revision": next_revision}


def set_broadcast_confirmation_raw(actor_id: int, raw_confirmation: str) -> None:
    with get_db() as conn:
        _write_setting(conn, _confirm_key(actor_id), raw_confirmation)


def get_broadcast_confirmation_raw(actor_id: int) -> Optional[str]:
    with get_db() as conn:
        return _read_setting(conn, _confirm_key(actor_id))


def pop_broadcast_confirmation_raw(actor_id: int, token: str) -> Optional[str]:
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        raw = _read_setting(conn, _confirm_key(actor_id))
        if not raw:
            return None
        try:
            payload = json.loads(raw)
        except (TypeError, json.JSONDecodeError):
            payload = None
        if not isinstance(payload, dict) or payload.get("token") != token:
            return None
        conn.execute("DELETE FROM settings WHERE key = ?", (_confirm_key(actor_id),))
        return raw


def delete_broadcast_confirmation(actor_id: int) -> bool:
    with get_db() as conn:
        cursor = conn.execute("DELETE FROM settings WHERE key = ?", (_confirm_key(actor_id),))
    return cursor.rowcount > 0


__all__ = [
    "apply_broadcast_editor_stage",
    "compare_and_swap_broadcast_stage",
    "delete_broadcast_confirmation",
    "delete_broadcast_editor_stage",
    "get_broadcast_confirmation_raw",
    "get_broadcast_editor_snapshot",
    "pop_broadcast_confirmation_raw",
    "set_broadcast_confirmation_raw",
    "set_broadcast_content_with_revision",
]
