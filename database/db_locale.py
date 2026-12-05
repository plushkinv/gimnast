"""Persistence for installation, user, and Telegram resource locale preferences."""

from __future__ import annotations

from typing import Any

from .connection import get_db
from localization import DEFAULT_LANGUAGE, normalize_locale


def get_installation_locale(conn=None) -> str:
    """Read the installation preference using the caller transaction when provided."""
    if conn is None:
        from .db_installation_inspection import installation_inspection_database
        with installation_inspection_database(), get_db() as connection:
            return get_installation_locale(connection)
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='settings'").fetchone():
        return DEFAULT_LANGUAGE
    row = conn.execute("SELECT value FROM settings WHERE key='default_locale'").fetchone()
    return normalize_locale(row[0] if row else None, default=DEFAULT_LANGUAGE)


def get_locale_resolution_inputs(
    *,
    actor_id: int | None,
    resource_id: int | None = None,
) -> dict[str, Any]:
    """Return bounded preference inputs; policy resolution belongs to the service layer."""
    result: dict[str, Any] = {
        "user_locale": None,
        "user_timezone": None,
        "resource_locale": None,
        "resource_timezone": None,
    }
    with get_db() as conn:
        if actor_id is not None:
            user = conn.execute(
                "SELECT locale, timezone FROM users WHERE id = ?",
                (int(actor_id),),
            ).fetchone()
            if user:
                result["user_locale"] = user["locale"]
                result["user_timezone"] = user["timezone"]
        if resource_id is not None:
            resource = conn.execute(
                """
                SELECT locale, timezone
                FROM managed_telegram_resources
                WHERE id = ? AND status = 'active'
                """,
                (int(resource_id),),
            ).fetchone()
            if resource:
                result["resource_locale"] = resource["locale"]
                result["resource_timezone"] = resource["timezone"]
    return result


def get_language_inventory() -> dict[str, Any]:
    """Distinguish shipped capabilities from translations actually stored by an owner."""
    from localization import SUPPORTED_LANGUAGES
    from .db_installation_inspection import installation_inspection_database
    with installation_inspection_database(), get_db() as conn:
        rows = conn.execute('SELECT locale, COUNT(*) AS variants, SUM(is_enabled) AS enabled '
                            'FROM page_variants GROUP BY locale ORDER BY MIN(id)').fetchall() if conn.execute(
                                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='page_variants'").fetchone() else []
        return {'default_locale': get_installation_locale(conn), 'shipped_languages': list(SUPPORTED_LANGUAGES),
                'stored_languages': [dict(row) for row in rows], 'translation_required': False,
                'fallback': 'requested/base, installation/base, remaining stored enabled locales by creation'}


def set_user_locale_preferences(
    user_id: int,
    *,
    locale: str | None,
    timezone: str | None,
) -> bool:
    """Replace explicit user preferences; ``None`` clears one preference."""
    with get_db() as conn:
        cursor = conn.execute(
            """
            UPDATE users
            SET locale = ?, timezone = ?, updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (locale, timezone, int(user_id)),
        )
    return cursor.rowcount > 0


def set_managed_resource_locale_preferences(
    resource_id: int,
    *,
    locale: str | None,
    timezone: str | None,
) -> bool:
    """Replace explicit locale preferences for one managed chat or topic."""
    with get_db() as conn:
        cursor = conn.execute(
            """
            UPDATE managed_telegram_resources
            SET locale = ?, timezone = ?, updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (locale, timezone, int(resource_id)),
        )
    return cursor.rowcount > 0


__all__ = [
    "get_language_inventory",
    "get_installation_locale",
    "get_locale_resolution_inputs",
    "set_managed_resource_locale_preferences",
    "set_user_locale_preferences",
]
