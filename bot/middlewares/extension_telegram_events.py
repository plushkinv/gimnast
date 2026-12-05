"""Dispatch normalized Telegram updates to manifest-declared extensions."""

from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import TelegramObject

from bot.extensions.registry import dispatch_telegram_event


logger = logging.getLogger(__name__)


class ExtensionTelegramEventsMiddleware(BaseMiddleware):
    """Mirror one observer to extensions without exposing aiogram objects."""

    def __init__(self, event_type: str) -> None:
        self.event_type = str(event_type).strip().casefold()

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        context = _normalized_event(self.event_type, event, data)
        try:
            await dispatch_telegram_event(
                self.event_type,
                context,
                bot=data.get("bot"),
                execution=data["execution_context"],
            )
        except Exception as exc:
            logger.warning(
                "Extension Telegram dispatch failed safely: event=%s error=%s",
                self.event_type,
                type(exc).__name__,
            )
        return await handler(event, data)


def _normalized_event(
    event_type: str,
    event: TelegramObject,
    data: dict[str, Any],
) -> dict[str, Any]:
    snapshot = data.get("runtime_snapshot")
    result: dict[str, Any] = {
        "event_type": event_type,
        "runtime_snapshot": dict(snapshot) if isinstance(snapshot, dict) else {},
    }
    update = data.get("event_update")
    update_id = getattr(update, "update_id", None)
    if isinstance(update_id, int):
        result["update_id"] = update_id
    user = getattr(event, "from_user", None)
    if user is not None:
        result["actor"] = {
            "telegram_id": _int(getattr(user, "id", None)),
            "username": _text(getattr(user, "username", None), 64),
            "first_name": _text(getattr(user, "first_name", None), 128),
            "last_name": _text(getattr(user, "last_name", None), 128),
            "language_code": _text(getattr(user, "language_code", None), 32),
            "is_bot": bool(getattr(user, "is_bot", False)),
        }
    chat = getattr(event, "chat", None)
    message = event
    if event_type == "callback_query":
        message = getattr(event, "message", None)
        chat = getattr(message, "chat", None)
        result["callback"] = {
            "id": _text(getattr(event, "id", None), 128),
            "data": _text(getattr(event, "data", None), 64),
            "inline_message_id": _text(
                getattr(event, "inline_message_id", None), 128
            ),
        }
    if chat is not None:
        raw_type = getattr(chat, "type", None)
        result["chat"] = {
            "id": _int(getattr(chat, "id", None)),
            "type": str(getattr(raw_type, "value", raw_type) or "unknown")[:32],
            "title": _text(getattr(chat, "title", None), 255),
            "username": _text(getattr(chat, "username", None), 64),
        }
    if message is not None and getattr(message, "message_id", None) is not None:
        result["message"] = {
            "message_id": _int(getattr(message, "message_id", None)),
            "thread_id": _int(getattr(message, "message_thread_id", None)) or 0,
            "date": _iso(getattr(message, "date", None)),
            "edit_date": _iso(getattr(message, "edit_date", None)),
            "text": _text(getattr(message, "text", None), 4096),
            "caption": _text(getattr(message, "caption", None), 1024),
            "content_type": str(getattr(message, "content_type", "unknown"))[:32],
            "media": _media(message),
        }
    if event_type in {"my_chat_member", "chat_member"}:
        old_member = getattr(event, "old_chat_member", None)
        new_member = getattr(event, "new_chat_member", None)
        result["membership"] = {
            "old_status": _status(old_member),
            "new_status": _status(new_member),
            "subject_telegram_id": _int(
                getattr(getattr(new_member, "user", None), "id", None)
            ),
            "date": _iso(getattr(event, "date", None)),
        }
    return result


def _media(message: Any) -> dict[str, Any] | None:
    for kind in (
        "photo",
        "video",
        "animation",
        "audio",
        "voice",
        "document",
        "sticker",
    ):
        value = getattr(message, kind, None)
        if not value:
            continue
        if isinstance(value, list):
            value = value[-1]
        return {
            "type": kind,
            "file_id": _text(getattr(value, "file_id", None), 1024),
            "file_unique_id": _text(
                getattr(value, "file_unique_id", None), 128
            ),
            "file_size": _int(getattr(value, "file_size", None)),
        }
    return None


def _status(member: Any) -> str:
    raw = getattr(member, "status", "")
    return str(getattr(raw, "value", raw) or "")[:32].casefold()


def _text(value: Any, limit: int) -> str | None:
    text = str(value or "")
    return text[:limit] if text else None


def _int(value: Any) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _iso(value: Any) -> str | None:
    method = getattr(value, "isoformat", None)
    if callable(method):
        return str(method())[:64]
    return _text(value, 64)


__all__ = ["ExtensionTelegramEventsMiddleware"]
