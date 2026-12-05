"""Resolve Telegram language and conversation hints before account locale policy."""

from __future__ import annotations

from dataclasses import replace

from bot.application.context import ExecutionContext
from bot.services.locale import ResolvedLocaleContext, normalize_locale, resolve_locale_context
from database.requests import find_managed_resource, get_conversation_context, get_user_internal_id


def resolve_telegram_locale_context(
    *,
    actor_telegram_id: int | None,
    chat_id: int | None,
    thread_id: int = 0,
    telegram_locale: object | None = None,
) -> ResolvedLocaleContext:
    actor_id = get_user_internal_id(actor_telegram_id) if actor_telegram_id is not None else None
    resource = (
        find_managed_resource(chat_id, thread_id, include_parent=True)
        if chat_id is not None else None
    )
    resource_id = int(resource["id"]) if resource and resource["status"] == "active" else None
    source_locale = normalize_locale(telegram_locale)
    if source_locale is None and actor_telegram_id is not None and chat_id is not None:
        context = get_conversation_context(actor_telegram_id, chat_id, thread_id)
        if context and context.get("locale_source") == "telegram_user":
            source_locale = normalize_locale(context.get("locale"))
    return resolve_locale_context(
        actor_id=actor_id,
        resource_id=resource_id,
        source_locale=source_locale,
        source_locale_source="telegram_user",
    )


def recipient_execution_context(execution: ExecutionContext, telegram_id: int) -> ExecutionContext:
    """Resolve private delivery preferences without changing operation provenance."""
    actor_id = get_user_internal_id(telegram_id)
    if actor_id is None:
        raise ValueError("recipient has no Telegram account binding")
    preferences = resolve_telegram_locale_context(
        actor_telegram_id=telegram_id, chat_id=telegram_id,
    )
    return replace(
        execution, actor_id=actor_id, locale=preferences.locale, timezone=preferences.timezone,
        resource_id=None,
        source_metadata={"telegram_id": telegram_id, "chat_id": telegram_id, "thread_id": 0},
    )


__all__ = ["resolve_telegram_locale_context", "recipient_execution_context"]
