"""Trusted Telegram update-to-account execution-context mapping."""

from __future__ import annotations

from typing import Any

from bot.application.context import ExecutionContext
from bot.adapters.telegram.runtime_context import TelegramRuntimeSnapshot, build_runtime_snapshot
from database.requests import get_or_create_user, get_user_internal_id

from .locale import resolve_telegram_locale_context


def build_telegram_execution_context(
    event: Any | None = None,
    *,
    telegram_id: int | None = None,
    request_id: str | None = None,
    correlation_id: str | None = None,
    resource_id: int | None = None,
    runtime_snapshot: TelegramRuntimeSnapshot | None = None,
) -> ExecutionContext:
    """Map trusted adapter input; never interpret a client-supplied context object.

    An event supplies stable update/callback/message coordinates. A direct adapter
    call must provide its own stable request identity as well as Telegram identity.
    The caller may pass the middleware's frozen snapshot to avoid a second upsert.
    """
    if runtime_snapshot is not None and not isinstance(runtime_snapshot, TelegramRuntimeSnapshot):
        raise TypeError("runtime_snapshot must be a trusted TelegramRuntimeSnapshot")
    snapshot = runtime_snapshot
    if snapshot is None and event is not None:
        snapshot = build_runtime_snapshot(event)
    if snapshot is not None:
        bound_telegram_id = snapshot.actor.telegram_id
        if telegram_id is not None and telegram_id != bound_telegram_id:
            raise ValueError("Telegram identity does not match the runtime snapshot")
        event_user = getattr(event, "from_user", None) if event is not None else None
        event_telegram_id = (
            getattr(event_user, "id", None)
            if event_user is not None and not getattr(event_user, "is_bot", False)
            else None
        )
        if event_user is not None and event_telegram_id != bound_telegram_id:
            raise ValueError("Telegram event does not match the runtime snapshot")
        actor_id = (
            get_user_internal_id(bound_telegram_id) if bound_telegram_id is not None else None
        )
        if actor_id != snapshot.actor.user_id:
            raise ValueError("Telegram binding no longer matches the runtime snapshot")
        if request_id is None and snapshot.correlation_id == "event:unknown":
            raise ValueError("Telegram execution requires a stable request identity")
        request = request_id or snapshot.idempotency_key
        correlation = correlation_id or snapshot.correlation_id
        metadata: dict[str, Any] = {"event_type": snapshot.event_type}
        if bound_telegram_id is not None:
            metadata["telegram_id"] = bound_telegram_id
        if snapshot.chat.chat_id is not None:
            metadata["chat_id"] = snapshot.chat.chat_id
            metadata["thread_id"] = snapshot.chat.thread_id
        if snapshot.message is not None:
            metadata["message_id"] = snapshot.message.message_id
        return ExecutionContext(
            actor_id=actor_id,
            source="telegram",
            request_id=request,
            correlation_id=correlation,
            locale=snapshot.chat.locale or "ru",
            timezone=snapshot.chat.timezone,
            resource_id=resource_id if resource_id is not None else snapshot.chat.managed_resource_id,
            source_metadata=metadata,
        )
    if type(telegram_id) is not int or telegram_id <= 0:
        raise ValueError("a direct Telegram execution requires a positive Telegram identity")
    if not isinstance(request_id, str) or not request_id.strip():
        raise ValueError("a direct Telegram execution requires a stable request identity")
    account, _ = get_or_create_user(telegram_id)
    locale = resolve_telegram_locale_context(actor_telegram_id=telegram_id, chat_id=telegram_id)
    return ExecutionContext(
        actor_id=int(account["id"]),
        source="telegram",
        request_id=request_id,
        correlation_id=correlation_id or request_id,
        locale=locale.locale,
        timezone=locale.timezone,
        resource_id=resource_id,
        source_metadata={"telegram_id": telegram_id},
    )


__all__ = ["build_telegram_execution_context"]
