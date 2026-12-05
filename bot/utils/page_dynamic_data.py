"""Data-only values for profile and support page templates."""

from __future__ import annotations

from typing import Any
from bot.utils.datetime_format import format_date_for_display


def _positive_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        result = int(value)
    except (TypeError, ValueError):
        return None
    return result if result > 0 else None


def build_support_context_values(*, thread_id: int | None = None) -> dict[str, Any]:
    current_thread = _positive_int(thread_id)
    return {"support_thread_id": current_thread,
            "data": {"support": {"has_thread": current_thread is not None, "thread_id": current_thread}}}


def build_user_profile_context_values(*, actor_id: int | None, timezone_name: str | None = None) -> dict[str, Any]:
    from database.requests import get_user_by_id

    account_id = _positive_int(actor_id)
    if account_id is None:
        return {}
    user = get_user_by_id(account_id)
    if not user:
        return {}
    username = str(user.get("username") or "").strip().lstrip("@")
    name = " ".join(str(user.get(key) or "").strip() for key in ("first_name", "last_name")).strip()
    display_name = name or (f"@{username}" if username else "")
    registered_at = format_date_for_display(user.get("created_at"), fallback="", timezone_name=timezone_name)
    profile = {"account_id": user.get("id"), "telegram_id": user.get("telegram_id"),
               "display_name": display_name, "username": username, "registered_at": registered_at}
    return {"user_telegram_id": profile["telegram_id"], "user_display_name": display_name,
            "user_name": display_name, "user_username": f"@{username}" if username else "",
            "user_registered_at": registered_at, "data": {"profile": profile}}


__all__ = ["build_support_context_values", "build_user_profile_context_values"]
