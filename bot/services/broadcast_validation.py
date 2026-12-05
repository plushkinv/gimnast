"""Local validation for agent-authored Telegram broadcast content."""

from __future__ import annotations
from localization.runtime import ui_text

import html.entities
import re
from html import unescape
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlparse

from bot.utils.event_placeholders import render_event_placeholders
from bot.utils.text_contract import TELEGRAM_CAPTION_LIMIT, TELEGRAM_TEXT_LIMIT


class BroadcastValidationError(ValueError):
    """Raised when staged broadcast content is not safe for Telegram."""


_ALLOWED_TAGS = frozenset({
    "a",
    "b",
    "blockquote",
    "code",
    "del",
    "em",
    "i",
    "ins",
    "pre",
    "s",
    "span",
    "strike",
    "strong",
    "tg-emoji",
    "tg-spoiler",
    "u",
})
_ALLOWED_LINK_SCHEMES = frozenset({"http", "https", "tg"})
_PLACEHOLDER_RE = re.compile(r"%[^%\s]+%")
_LANGUAGE_CLASS_RE = re.compile(r"language-[A-Za-z0-9_+.-]{1,64}\Z")


class _TelegramHtmlParser(HTMLParser):
    """Validate supported tags/attributes while collecting visible text."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.stack: list[str] = []
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag not in _ALLOWED_TAGS:
            raise BroadcastValidationError(ui_text('runtime.11de35f7a2b3', p0=f'{tag}'))
        self._validate_attrs(tag, attrs)
        self.stack.append(tag)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        raise BroadcastValidationError(ui_text('runtime.b0057b573fa5', p0=f'{tag}'))

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if not self.stack or self.stack[-1] != tag:
            raise BroadcastValidationError(ui_text('runtime.5ca064126a68', p0=f'{tag}'))
        self.stack.pop()

    def handle_data(self, data: str) -> None:
        if any(char in data for char in "<>&"):
            raise BroadcastValidationError(
                ui_text('runtime.b11398c7419b')
            )
        self.parts.append(data)

    def handle_comment(self, data: str) -> None:
        raise BroadcastValidationError(ui_text('runtime.5e1bef3e2f07'))

    def handle_decl(self, decl: str) -> None:
        raise BroadcastValidationError(ui_text('runtime.074d5da80c67'))

    def handle_pi(self, data: str) -> None:
        raise BroadcastValidationError(ui_text('runtime.24fe1caa004c'))

    def unknown_decl(self, data: str) -> None:
        raise BroadcastValidationError(ui_text('runtime.2289b3ff68b5'))

    def handle_entityref(self, name: str) -> None:
        if name not in html.entities.html5 and f"{name};" not in html.entities.html5:
            raise BroadcastValidationError(ui_text('runtime.8a9f25b67e24', p0=f'{name}'))
        self.parts.append(f"&{name};")

    def handle_charref(self, name: str) -> None:
        try:
            value = int(name[1:], 16) if name.lower().startswith("x") else int(name)
        except ValueError as error:
            raise BroadcastValidationError(ui_text('runtime.baf61e66fa16')) from error
        if not 0 <= value <= 0x10FFFF:
            raise BroadcastValidationError(ui_text('runtime.9d13f8200f2a'))
        self.parts.append(f"&#{name};")

    def close_and_validate(self) -> str:
        self.close()
        if self.stack:
            raise BroadcastValidationError(
                ui_text('runtime.33ed70fc3c4b', p0=f'{self.stack[-1]}')
            )
        return unescape("".join(self.parts))

    @staticmethod
    def _validate_attrs(tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {str(key).lower(): value for key, value in attrs}
        if len(attr_map) != len(attrs):
            raise BroadcastValidationError(ui_text('runtime.84a7f8aa75e6'))
        if tag == "a":
            if set(attr_map) != {"href"} or not attr_map.get("href"):
                raise BroadcastValidationError(ui_text('runtime.c6e36edd07a7'))
            parsed = urlparse(str(attr_map["href"]))
            if parsed.scheme.lower() not in _ALLOWED_LINK_SCHEMES:
                raise BroadcastValidationError(ui_text('runtime.d651375cc805'))
            return
        if tag == "span":
            if attr_map != {"class": "tg-spoiler"}:
                raise BroadcastValidationError(ui_text('runtime.7324b88202ce'))
            return
        if tag == "tg-emoji":
            emoji_id = attr_map.get("emoji-id")
            if set(attr_map) != {"emoji-id"} or not str(emoji_id or "").isdigit():
                raise BroadcastValidationError(ui_text('runtime.1feedd98b875'))
            return
        if tag == "code" and attr_map:
            class_name = str(attr_map.get("class") or "")
            if set(attr_map) != {"class"} or not _LANGUAGE_CLASS_RE.fullmatch(class_name):
                raise BroadcastValidationError(ui_text('runtime.4b63bb328a6e'))
            return
        if tag == "blockquote" and attr_map == {"expandable": None}:
            return
        if attr_map:
            raise BroadcastValidationError(ui_text('runtime.9cad4075356c', p0=f'{tag}'))


def _placeholder_test_context() -> dict[str, Any]:
    sample = "Я" * 64
    return {
        "telegram_id": 99999999999999999999,
        "user_display_name": sample,
        "user_username": "@" + "u" * 32,
        "user_registered_at": "31.12.2099",
    }


def validate_broadcast_message(text: Any, *, has_photo: bool = False) -> str:
    """Validate Telegram HTML/placeholders and return normalized message text."""
    if not isinstance(text, str) or not text.strip():
        raise BroadcastValidationError(ui_text('runtime.d96ac500b0d9'))
    normalized = text.strip()
    rendered = render_event_placeholders(
        normalized,
        "broadcast",
        _placeholder_test_context(),
        mode="html",
    )
    unknown = sorted(set(_PLACEHOLDER_RE.findall(rendered)))
    if unknown:
        raise BroadcastValidationError(
            ui_text('runtime.f15e3478fb02') + ", ".join(unknown[:5])
        )

    parser = _TelegramHtmlParser()
    try:
        parser.feed(rendered)
        visible_text = parser.close_and_validate()
    except BroadcastValidationError:
        raise
    except (ValueError, TypeError) as error:
        raise BroadcastValidationError(ui_text('runtime.dbe45b2b9197', p0=f'{error}')) from error

    limit = TELEGRAM_CAPTION_LIMIT if has_photo else TELEGRAM_TEXT_LIMIT
    if len(visible_text) > limit:
        kind = ui_text('runtime.ba2ed9636feb') if has_photo else ui_text('runtime.e61740b9f7c9')
        raise BroadcastValidationError(
            ui_text('runtime.e464e1f425dd', p0=f'{kind}', p1=f'{len(visible_text)}', p2=f'{limit}')
        )
    return normalized


def validate_generated_poll(data: Any) -> dict[str, Any]:
    """Validate and normalize a newly generated Telegram poll or quiz."""
    if not isinstance(data, dict):
        raise BroadcastValidationError(ui_text('runtime.8a1b6612d66e'))
    question = str(data.get("question") or "").strip()
    if not 1 <= len(question) <= 300:
        raise BroadcastValidationError(ui_text('runtime.2a62434ecd04'))

    raw_options = data.get("options")
    if not isinstance(raw_options, list) or not 2 <= len(raw_options) <= 12:
        raise BroadcastValidationError(ui_text('runtime.31df73217dd0'))
    options = [str(option).strip() for option in raw_options]
    if any(not 1 <= len(option) <= 100 for option in options):
        raise BroadcastValidationError(ui_text('runtime.e1498ae9355c'))
    if len({option.casefold() for option in options}) != len(options):
        raise BroadcastValidationError(ui_text('runtime.83d3cf02ada3'))

    poll_type = str(data.get("type") or data.get("poll_type") or "regular").lower()
    if poll_type not in {"regular", "quiz"}:
        raise BroadcastValidationError(ui_text('runtime.7024353f5927'))
    is_anonymous = bool(data.get("is_anonymous", True))
    allows_multiple = bool(data.get("allows_multiple_answers", False))
    normalized: dict[str, Any] = {
        "kind": "poll",
        "poll_source": "generated",
        "delivery_mode": "clean",
        "question": question,
        "options": options,
        "poll_type": poll_type,
        "is_anonymous": is_anonymous,
        "allows_multiple_answers": allows_multiple if poll_type == "regular" else False,
    }
    if poll_type == "quiz":
        try:
            correct_option_id = int(data.get("correct_option_id"))
        except (TypeError, ValueError) as error:
            raise BroadcastValidationError(ui_text('runtime.c09d9c8a5dce')) from error
        if not 0 <= correct_option_id < len(options):
            raise BroadcastValidationError(ui_text('runtime.90016c3455a6'))
        explanation = str(data.get("explanation") or "").strip()
        if len(explanation) > 200:
            raise BroadcastValidationError(ui_text('runtime.a683e06db406'))
        normalized["correct_option_id"] = correct_option_id
        if explanation:
            normalized["explanation"] = explanation
    return normalized
