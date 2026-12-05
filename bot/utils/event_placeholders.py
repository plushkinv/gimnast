"""Canonical placeholders for stage-1 broadcasts."""

from __future__ import annotations

import re
from collections.abc import Mapping
from html import unescape
from typing import Any, Literal
from urllib.parse import quote

from bot.utils.text_contract import escape_html


EventPlaceholderMode = Literal["html", "plain", "url"]
EVENT_TYPES = frozenset({"broadcast"})
CANONICAL_EVENT_PLACEHOLDERS = frozenset(
    {
        "%event_type%",
        "%telegram_id%",
        "%user_name%",
        "%user_username%",
        "%user_registered_at%",
    }
)
_PLACEHOLDER_RE = re.compile(r"%[^%\s]+%")


def _plain(value: Any) -> str:
    # Event context values are plain database fields, not trusted HTML.  Parsing
    # them as markup would silently erase legitimate names such as ``<Alice>``.
    return " ".join(unescape(str(value or "")).split())


def _display_name(user: Mapping[str, Any]) -> str:
    full_name = " ".join(
        part
        for part in (
            str(user.get("first_name") or "").strip(),
            str(user.get("last_name") or "").strip(),
        )
        if part
    )
    if full_name:
        return full_name
    username = str(user.get("username") or "").strip().lstrip("@")
    return f"@{username}" if username else f"ID {user.get('telegram_id')}"


def build_user_event_context(telegram_id: int | None) -> dict[str, Any]:
    if isinstance(telegram_id, bool) or not isinstance(telegram_id, int):
        return {}
    from bot.utils.datetime_format import format_date_for_display
    from database.requests import get_user_by_telegram_id

    user = get_user_by_telegram_id(telegram_id)
    if not user:
        return {"telegram_id": telegram_id}
    username = str(user.get("username") or "").strip().lstrip("@")
    return {
        "telegram_id": telegram_id,
        "user_name": _display_name(user),
        "user_username": f"@{username}" if username else "",
        "user_registered_at": format_date_for_display(user.get("created_at")),
    }


def render_event_placeholders(
    text: str | None,
    event_type: str,
    context: Mapping[str, Any] | None = None,
    *,
    mode: EventPlaceholderMode = "html",
) -> str:
    if event_type not in EVENT_TYPES:
        raise ValueError(f"unknown event_type: {event_type}")
    if mode not in {"html", "plain", "url"}:
        raise ValueError(f"unknown placeholder mode: {mode}")
    runtime = dict(context or {})
    runtime.setdefault("event_type", event_type)

    def replace(match: re.Match[str]) -> str:
        name = match.group(0)[1:-1].casefold()
        if f"%{name}%" not in CANONICAL_EVENT_PLACEHOLDERS:
            return match.group(0)
        value = runtime.get(name, "")
        if mode == "html":
            return escape_html(str(value or ""))
        plain = _plain(value)
        return quote(plain, safe="") if mode == "url" else plain

    return _PLACEHOLDER_RE.sub(replace, str(text or ""))


__all__ = [
    "CANONICAL_EVENT_PLACEHOLDERS",
    "EVENT_TYPES",
    "build_user_event_context",
    "render_event_placeholders",
]
