"""Broadcast content normalization and persistence without Telegram runtime types."""

from __future__ import annotations
from localization.runtime import ui_text

import json
from typing import Any, Optional

from bot.services.broadcast_validation import validate_broadcast_message, validate_generated_poll
from database.requests import get_setting, set_broadcast_content_with_revision

BROADCAST_CONTENT_SETTING = "broadcast_message"
BROADCAST_KIND_MESSAGE = "message"
BROADCAST_KIND_POLL = "poll"
POLL_MODE_CLEAN = "clean"
POLL_MODE_PRESERVE = "preserve"
POLL_SOURCE_GENERATED = "generated"


class BroadcastContentError(ValueError):
    """Raised when broadcast content cannot be prepared or delivered."""


def normalize_broadcast_content(data: Any) -> Optional[dict[str, Any]]:
    """Normalize saved content with an explicit canonical kind."""
    if not isinstance(data, dict):
        return None

    kind = data.get("kind")
    if kind == BROADCAST_KIND_MESSAGE:
        return dict(data)

    if kind != BROADCAST_KIND_POLL:
        return None

    if data.get("poll_source") == POLL_SOURCE_GENERATED:
        try:
            return validate_generated_poll(data)
        except ValueError:
            return None

    try:
        normalized = dict(data)
        normalized["draft_chat_id"] = int(data["draft_chat_id"])
        normalized["draft_message_id"] = int(data["draft_message_id"])
    except (KeyError, TypeError, ValueError):
        return None

    if normalized.get("delivery_mode") not in {POLL_MODE_CLEAN, POLL_MODE_PRESERVE}:
        return None
    return normalized


def load_broadcast_content() -> Optional[dict[str, Any]]:
    """Loads the current broadcast draft from settings."""
    raw = get_setting(BROADCAST_CONTENT_SETTING)
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return None
    return normalize_broadcast_content(data)


def save_broadcast_content(data: dict[str, Any]) -> None:
    """Persists normalized broadcast content in the existing setting."""
    normalized = normalize_broadcast_content(data)
    if normalized is None:
        raise BroadcastContentError(ui_text('runtime.fa49b8e4c832'))
    if normalized.get("kind") == BROADCAST_KIND_MESSAGE:
        normalized["text"] = validate_broadcast_message(
            normalized.get("text"),
            has_photo=bool(normalized.get("photo_file_id")),
        )
    set_broadcast_content_with_revision(
        json.dumps(normalized, ensure_ascii=False, separators=(",", ":")),
    )


def save_message_content(text: str, photo_file_id: Optional[str] = None) -> None:
    """Saves a text or photo broadcast draft."""
    save_broadcast_content({
        "kind": BROADCAST_KIND_MESSAGE,
        "text": text,
        "photo_file_id": photo_file_id,
    })


def is_broadcast_content_ready(content: Optional[dict[str, Any]]) -> bool:
    """Returns whether the stored draft has enough data for delivery."""
    if not content:
        return False
    if content.get("kind") == BROADCAST_KIND_POLL:
        if content.get("poll_source") == POLL_SOURCE_GENERATED:
            return bool(content.get("question") and content.get("options"))
        return bool(content.get("draft_chat_id") and content.get("draft_message_id"))
    return bool(content.get("text"))
