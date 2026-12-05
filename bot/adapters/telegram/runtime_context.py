"""Immutable, bounded Telegram snapshots normalized at the adapter boundary."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Literal

from aiogram.types import CallbackQuery, Message

from bot.services.authorization import effective_permissions
from database.requests import (
    find_managed_resource,
    get_or_create_user,
    upsert_conversation_context,
)


EventKind = Literal["message", "callback", "other"]
ActorKind = Literal["user", "system"]


@dataclass(frozen=True)
class Actor:
    kind: ActorKind
    user_id: int | None
    telegram_id: int | None
    username: str | None
    first_name: str | None
    last_name: str | None
    language_code: str | None


@dataclass(frozen=True)
class OwnerBinding:
    resource_id: int
    owner_user_id: int
    bound_by_user_id: int
    owner_telegram_id: int | None
    bound_by_telegram_id: int | None
    last_verified_at: str | None


@dataclass(frozen=True)
class TelegramResource:
    id: int
    resource_key: str
    chat_id: int
    thread_id: int
    resource_type: str
    title: str | None
    username: str | None
    status: str


@dataclass(frozen=True)
class ChatContext:
    chat_id: int | None
    chat_type: str
    thread_id: int
    locale: str | None
    timezone: str
    managed_resource_id: int | None
    managed_resource: TelegramResource | None


@dataclass(frozen=True)
class MessageRef:
    chat_id: int
    message_id: int
    thread_id: int


@dataclass(frozen=True)
class SafeMessageProperties:
    content_type: str
    has_text: bool
    has_caption: bool
    has_media: bool
    text_length: int
    caption_length: int


@dataclass(frozen=True)
class TelegramRuntimeSnapshot:
    actor: Actor
    chat: ChatContext
    message: MessageRef | None
    message_properties: SafeMessageProperties | None
    permissions: tuple[str, ...]
    event_type: EventKind
    correlation_id: str
    idempotency_key: str

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-compatible snapshot without Telegram framework objects."""
        payload = asdict(self)
        payload["permissions"] = list(self.permissions)
        return payload


def build_runtime_snapshot(
    event: Any,
    *,
    event_from_user: Any = None,
    update_id: int | None = None,
    timezone: str | None = None,
) -> TelegramRuntimeSnapshot:
    """Normalize an aiogram event and persist its bounded conversation context."""
    message, event_type = _event_message(event)
    telegram_user = event_from_user or getattr(event, "from_user", None)
    if telegram_user is None and message is not None:
        telegram_user = getattr(message, "from_user", None)
    actor = _build_actor(telegram_user)

    chat = getattr(message, "chat", None) if message is not None else None
    chat_id = _optional_int(getattr(chat, "id", None))
    raw_chat_type = getattr(chat, "type", None)
    chat_type = str(getattr(raw_chat_type, "value", raw_chat_type) or "unknown").casefold()
    if chat_type not in {"private", "group", "supergroup", "channel"}:
        chat_type = "unknown"
    thread_id = max(_optional_int(getattr(message, "message_thread_id", None)) or 0, 0)
    message_id = _optional_int(getattr(message, "message_id", None))
    locale = actor.language_code

    resource = (
        find_managed_resource(chat_id, thread_id, include_parent=True)
        if chat_id is not None
        else None
    )
    resource_id = int(resource["id"]) if resource and resource.get("status") == "active" else None
    resource_snapshot = telegram_resource_from_record(resource) if resource_id is not None else None

    if actor.telegram_id is not None:
        user, _ = get_or_create_user(
            actor.telegram_id,
            actor.username,
            first_name=actor.first_name,
            last_name=actor.last_name,
        )
        actor = Actor(
            kind="user",
            user_id=int(user["id"]),
            telegram_id=actor.telegram_id,
            username=actor.username,
            first_name=actor.first_name,
            last_name=actor.last_name,
            language_code=actor.language_code,
        )
    from bot.services.locale import normalize_iana_timezone
    from bot.adapters.telegram.locale import resolve_telegram_locale_context

    resolved_preferences = resolve_telegram_locale_context(
        actor_telegram_id=actor.telegram_id,
        chat_id=chat_id,
        thread_id=thread_id,
        telegram_locale=locale,
    )
    locale = resolved_preferences.locale
    runtime_timezone = (
        normalize_iana_timezone(timezone) if timezone is not None else None
    )
    normalized_timezone = runtime_timezone or resolved_preferences.timezone

    if actor.telegram_id is not None:
        if chat_id is not None:
            upsert_conversation_context(
                actor_telegram_id=actor.telegram_id,
                chat_id=chat_id,
                thread_id=thread_id,
                chat_type=chat_type,
                locale=locale,
                timezone=normalized_timezone,
                last_message_id=message_id,
                last_event_type=event_type,
                locale_source=resolved_preferences.locale_source,
                timezone_source=(
                    "runtime_override"
                    if runtime_timezone is not None
                    else resolved_preferences.timezone_source
                ),
            )

    permissions = (
        effective_permissions(actor.user_id, resource_id=resource_id)
        if actor.user_id is not None
        else ()
    )
    reference = (
        MessageRef(chat_id=chat_id, message_id=message_id, thread_id=thread_id)
        if chat_id is not None and message_id is not None
        else None
    )
    event_key = _event_key(event, reference, update_id)
    return TelegramRuntimeSnapshot(
        actor=actor,
        chat=ChatContext(
            chat_id=chat_id,
            chat_type=chat_type,
            thread_id=thread_id,
            locale=locale,
            timezone=normalized_timezone,
            managed_resource_id=resource_id,
            managed_resource=resource_snapshot,
        ),
        message=reference,
        message_properties=_message_properties(message),
        permissions=permissions,
        event_type=event_type,
        correlation_id=event_key,
        idempotency_key=f"telegram:{event_key}",
    )


def _build_actor(user: Any) -> Actor:
    telegram_id = _optional_int(getattr(user, "id", None)) if user is not None else None
    if telegram_id is None or bool(getattr(user, "is_bot", False)):
        return Actor("system", None, None, None, None, None, None)
    return Actor(
        kind="user",
        user_id=None,
        telegram_id=telegram_id,
        username=_optional_text(getattr(user, "username", None), 64),
        first_name=_optional_text(getattr(user, "first_name", None), 128),
        last_name=_optional_text(getattr(user, "last_name", None), 128),
        language_code=_optional_text(getattr(user, "language_code", None), 32),
    )


def _event_message(event: Any) -> tuple[Any | None, EventKind]:
    if isinstance(event, CallbackQuery):
        return getattr(event, "message", None), "callback"
    if isinstance(event, Message):
        return event, "message"
    callback_message = getattr(event, "message", None)
    if callback_message is not None and getattr(event, "data", None) is not None:
        return callback_message, "callback"
    if getattr(event, "chat", None) is not None:
        return event, "message"
    return None, "other"


def _message_properties(message: Any) -> SafeMessageProperties | None:
    if message is None:
        return None
    text = str(getattr(message, "text", None) or "")
    caption = str(getattr(message, "caption", None) or "")
    raw_content_type = getattr(message, "content_type", None)
    content_type = str(
        getattr(raw_content_type, "value", raw_content_type) or "unknown"
    ).casefold()[:32]
    media_fields = ("photo", "video", "audio", "voice", "document", "animation", "sticker")
    return SafeMessageProperties(
        content_type=content_type,
        has_text=bool(text),
        has_caption=bool(caption),
        has_media=any(bool(getattr(message, field, None)) for field in media_fields),
        text_length=min(len(text), 1_000_000),
        caption_length=min(len(caption), 1_000_000),
    )


def _event_key(
    event: Any,
    reference: MessageRef | None,
    update_id: int | None,
) -> str:
    if update_id is not None:
        return f"update:{int(update_id)}"
    callback_id = _optional_text(getattr(event, "id", None), 128)
    if callback_id:
        return f"callback:{callback_id}"
    if reference is not None:
        return f"message:{reference.chat_id}:{reference.message_id}"
    return "event:unknown"


def _optional_int(value: Any) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _optional_text(value: Any, limit: int) -> str | None:
    text = str(value or "").strip()
    return text[:limit] or None


def telegram_resource_from_record(record: Any) -> TelegramResource:
    """Normalize one persistence record into the bounded resource contract."""
    if not isinstance(record, dict):
        record = dict(record)
    return TelegramResource(
        id=int(record["id"]),
        resource_key=str(record["resource_key"]),
        chat_id=int(record["chat_id"]),
        thread_id=max(int(record.get("thread_id") or 0), 0),
        resource_type=str(record["resource_type"]),
        title=_optional_text(record.get("title"), 255),
        username=_optional_text(record.get("username"), 64),
        status=str(record["status"]),
    )


def owner_binding_from_record(record: Any) -> OwnerBinding:
    """Normalize a verified core resource record into an ownership contract."""
    if not isinstance(record, dict):
        record = dict(record)
    return OwnerBinding(
        resource_id=int(record["id"]),
        owner_user_id=int(record["owner_user_id"]),
        bound_by_user_id=int(record["bound_by_user_id"]),
        owner_telegram_id=_optional_int(record.get("owner_telegram_id")),
        bound_by_telegram_id=_optional_int(record.get("bound_by_telegram_id")),
        last_verified_at=_optional_text(record.get("last_verified_at"), 64),
    )


__all__ = [
    "Actor",
    "ChatContext",
    "MessageRef",
    "OwnerBinding",
    "SafeMessageProperties",
    "TelegramResource",
    "TelegramRuntimeSnapshot",
    "build_runtime_snapshot",
    "owner_binding_from_record",
    "telegram_resource_from_record",
]
