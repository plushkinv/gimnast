"""Read and edit the selected stored variant without inventing a translation."""

from __future__ import annotations

import logging

from aiogram.types import Message

from database.requests import apply_page_custom_patch, get_page_variant


logger = logging.getLogger(__name__)
MEDIA_TYPES = frozenset({"photo", "video", "animation", "document"})


def get_message_data(key: str, *, locale: str | None = None, variant_key: str = 'default') -> dict:
    """Return authored content together with the actual editable locale and variant."""
    row = get_page_variant(key, locale=locale, variant_key=variant_key, include_disabled=True)
    if row is None:
        raise KeyError(f"Page variant is unavailable: {key}")
    text = row["text_custom"] if row["text_custom"] is not None else row["text_default"]
    if row["image_custom"] is not None:
        image = row["image_custom"] or None
        media_type = row["media_type_custom"]
    else:
        image = row["image_default"]
        media_type = row["media_type_default"]
    return {
        "locale": row['locale'],
        "variant_key": row['variant_key'],
        "text": text,
        "media_file_id": image,
        "media_type": (media_type if media_type in MEDIA_TYPES else "photo") if image else None,
    }


def save_message_data(key: str, message: Message, *, locale: str | None = None, variant_key: str = 'default') -> dict:
    """Store HTML text/caption and media without resetting omitted media fields."""
    from bot.utils.text import get_message_text_for_storage

    current = get_message_data(key, locale=locale, variant_key=variant_key)
    media_type = detect_message_type(message)
    if media_type == "text" and not getattr(message, "text", None):
        return current
    text = get_message_text_for_storage(message, "html")
    patch: dict = {"text_custom": text}
    if media_type in MEDIA_TYPES:
        media = message.photo[-1] if media_type == "photo" else getattr(message, media_type)
        patch.update(image_custom=media.file_id, media_type_custom=media_type)
        current.update(media_file_id=media.file_id, media_type=media_type)
    apply_page_custom_patch(key, patch, locale=current['locale'], variant_key=current['variant_key'])
    current["text"] = text
    logger.info("Page editor content saved: page=%s", key)
    return current


def delete_message_media(key: str, *, locale: str | None = None, variant_key: str = 'default') -> dict:
    """Disable variant media explicitly, preserving its text and button layout."""
    data = get_message_data(key, locale=locale, variant_key=variant_key)
    apply_page_custom_patch(key, {"image_custom": "", "media_type_custom": None},
                            locale=data['locale'], variant_key=data['variant_key'])
    data.update(media_file_id=None, media_type=None)
    logger.info("Page editor media removed: page=%s", key)
    return data


def detect_message_type(message: Message) -> str:
    """Select the same Telegram media precedence used by the editor handler."""
    for media_type in ("animation", "document", "video", "photo"):
        if getattr(message, media_type, None):
            return media_type
    return "text"
