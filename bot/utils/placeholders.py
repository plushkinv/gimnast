"""Safe canonical placeholder rendering for database-backed pages."""

from __future__ import annotations

import re
from collections.abc import Mapping
from html import unescape
from html.parser import HTMLParser
from typing import Any, Literal
from urllib.parse import quote

from bot.utils.text import escape_html
from bot.utils.page_templates import render_data_template


PagePlaceholderMode = Literal["html", "button_label", "url"]

_PLACEHOLDER_RE = re.compile(r"%[^%\s]+%")
_UNRESOLVED_RE = re.compile(r"%[^%\s]*[A-Za-zА-Яа-я_][^%\s]*%")
_URL_ESCAPE_RE = re.compile(r"%[0-9A-Fa-f]{2}")

CANONICAL_PAGE_PLACEHOLDERS = frozenset(
    {
        "%telegram_id%",
        "%bot_username%",
        "%page_key%",
        "%user_name%",
        "%user_display_name%",
        "%user_username%",
        "%user_registered_at%",
        "%user_telegram_id%",
        "%referral_code%",
        "%referral_direct_count%",
        "%referral_rewards%",
        "%form_title%",
        "%form_field_label%",
        "%form_required%",
        "%form_field_help%",
        "%form_progress%",
        "%form_error%",
        "%form_answers%",
        "%form_completion%",
        "%workflow_title%",
        "%workflow_run_id%",
        "%workflow_status%",
        "%workflow_error%",
        "%product_group%",
        "%product%",
        "%product(field=key)%",
        "%product(field=name)%",
        "%product(field=short_description)%",
        "%product(field=full_description)%",
        "%offer%",
        "%offer(field=key)%",
        "%offer(field=name)%",
        "%offer(field=description)%",
        "%offer(field=price)%",
        "%offer(field=price_minor)%",
        "%offer(field=currency)%",
        "%offer(field=purchase_limit)%",
        "%offer(field=available_quantity)%",
        "%offer(field=stock_enabled)%",
        "%order(field=public_id)%",
        "%order(field=product_name)%",
        "%order(field=offer_name)%",
        "%order(field=original_amount)%",
        "%order(field=discount)%",
        "%order(field=payable_amount)%",
        "%order(field=payment_status)%",
        "%order(field=fulfillment_status)%",
        "%order(field=created_at)%",
        "%order(field=error)%",
        "%payment(field=provider)%",
        "%payment(field=amount)%",
        "%access(field=scope)%",
        "%access(field=status)%",
        "%access(field=starts_at)%",
        "%access(field=expires_at)%",
        "%access(field=remaining_uses)%",
        "%quota(field=feature)%",
        "%quota(field=status)%",
        "%quota(field=limit)%",
        "%quota(field=used)%",
        "%quota(field=remaining)%",
        "%quota(field=reset_at)%",
        "%promo(field=code)%",
        "%promo(field=discount)%",
        "%balance_summary%",
        "%payment_error%",
    }
)

_CONTEXT_FIELDS: dict[str, tuple[tuple[str, ...], bool, bool]] = {
    "telegram_id": (("telegram_id",), False, False),
    "bot_username": (("bot_username",), False, False),
    "page_key": (("page_key",), False, False),
    "user_name": (("user_display_name", "user_name"), False, False),
    "user_display_name": (("user_display_name", "user_name"), False, False),
    "user_username": (("user_username", "username"), False, False),
    "user_registered_at": (("user_registered_at",), False, False),
    "user_telegram_id": (("user_telegram_id", "telegram_id"), False, False),
    "referral_code": (("referral_code",), False, False),
    "referral_direct_count": (("referral_direct_count",), False, False),
    "referral_rewards": (("referral_rewards_html", "referral_rewards"), True, False),
    "form_title": (("form_title",), False, False),
    "form_field_label": (("form_field_label",), False, False),
    "form_required": (("form_required",), False, False),
    "form_field_help": (("form_field_help",), False, False),
    "form_progress": (("form_progress",), False, False),
    "form_error": (("form_error",), False, False),
    "form_answers": (("form_answers_html", "form_answers"), True, False),
    "form_completion": (("form_completion",), False, False),
    "workflow_title": (("workflow_title",), False, False),
    "workflow_run_id": (("workflow_run_id",), False, False),
    "workflow_status": (("workflow_status",), False, False),
    "workflow_error": (("workflow_error",), False, False),
    "product_group": (("product_group", "group_name"), False, False),
    "balance_summary": (("balance_summary_html", "balance_summary"), True, False),
    "payment_error": (("payment_error",), False, False),
}

_ENTITY_FIELDS: dict[str, dict[str, tuple[str, ...]]] = {
    "product": {
        "key": ("product_key", "key"),
        "name": ("name", "product_name"),
        "short_description": ("short_description",),
        "full_description": ("full_description", "short_description"),
    },
    "offer": {
        "key": ("offer_key", "key"),
        "name": ("name", "offer_name"),
        "description": ("description",),
        "price": ("price",),
        "price_minor": ("price_minor",),
        "currency": ("currency",),
        "purchase_limit": ("purchase_limit",),
        "available_quantity": ("available_quantity",),
        "stock_enabled": ("stock_enabled",),
    },
    "order": {
        "public_id": ("public_order_id",),
        "item_count": ("item_count",),
        "quote_version": ("quote_version",),
        "original_amount": ("original_amount",),
        "discount": ("discount",),
        "payable_amount": ("payable_amount",),
        "payment_status": ("payment_status_label", "payment_status"),
        "fulfillment_status": ("fulfillment_status_label", "fulfillment_status"),
        "created_at": ("created_at_display", "created_at"),
        "error": ("error",),
    },
    "payment": {
        "provider": ("provider", "provider_id"),
        "amount": ("amount",),
    },
    "access": {
        "scope": ("scope_key",),
        "status": ("status_label", "state", "status"),
        "starts_at": ("starts_at_display", "starts_at"),
        "expires_at": ("expires_at_display", "expires_at"),
        "remaining_uses": ("remaining_uses_display", "remaining_uses"),
    },
    "quota": {
        "feature": ("feature_key",),
        "status": ("status_label", "state", "status"),
        "limit": ("quota_limit", "limit"),
        "used": ("used",),
        "remaining": ("remaining",),
        "reset_at": ("reset_at_display", "reset_at"),
    },
    "promo": {
        "code": ("code",),
        "discount": ("discount", "discount_percent"),
    },
}
_ENTITY_PLACEHOLDER_RE = re.compile(
    r"^(product|offer|order|payment|promo|access|quota)(?:\(field=([a-z_]+)\))?$"
)


class _VisibleTextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def _plain(value: Any) -> str:
    parser = _VisibleTextParser()
    parser.feed(str(value or ""))
    parser.close()
    return " ".join(unescape("".join(parser.parts)).split())


def apply_placeholder_replacements(
    text: str | None,
    replacements: Mapping[str, Any] | None,
) -> str:
    """Apply explicit replacements once using Unicode-aware case folding."""
    source = "" if text is None else str(text)
    if not replacements:
        return source
    normalized = {
        str(key).casefold(): "" if value is None else str(value)
        for key, value in replacements.items()
    }
    return _PLACEHOLDER_RE.sub(
        lambda match: normalized.get(match.group(0).casefold(), match.group(0)),
        source,
    )


def contains_placeholder(text: str | None) -> bool:
    if not text:
        return False
    return bool(_UNRESOLVED_RE.search(_URL_ESCAPE_RE.sub("", str(text))))


def _context_value(context: Mapping[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        if key in context and context[key] is not None:
            return context[key]
    return ""


def _format_value(
    value: Any,
    mode: PagePlaceholderMode,
    *,
    html_ready: bool,
    url_encode: bool,
) -> str:
    raw = "" if value is None else str(value)
    if mode == "html":
        return raw if html_ready else escape_html(raw)
    if mode == "button_label":
        return _plain(raw) if html_ready else " ".join(raw.split())
    plain = _plain(raw) if html_ready else raw
    return quote(plain, safe="") if url_encode else plain


def apply_page_placeholders(
    text: str | None,
    replacements: Mapping[str, Any] | None = None,
    context: Mapping[str, Any] | None = None,
    *,
    mode: PagePlaceholderMode = "html",
) -> str:
    """Render allowlisted page placeholders and leave unknown names visible."""
    if mode not in {"html", "button_label", "url"}:
        raise ValueError("unsupported placeholder mode")
    source = "" if text is None else str(text)
    runtime = dict(context or {})

    def replace(match: re.Match[str]) -> str:
        name = match.group(0)[1:-1].casefold()
        entity_match = _ENTITY_PLACEHOLDER_RE.fullmatch(name)
        if entity_match is not None:
            entity_name, requested_field = entity_match.groups()
            field_name = requested_field or "name"
            keys = _ENTITY_FIELDS[entity_name].get(field_name)
            if keys is None:
                return match.group(0)
            entity = runtime.get(entity_name)
            if not isinstance(entity, Mapping):
                return ""
            value = _context_value(entity, keys)
            if entity_name == "order" and field_name == "created_at" and not entity.get("created_at_display"):
                from bot.utils.datetime_format import format_datetime_for_display

                value = format_datetime_for_display(value, fallback="", timezone_name=runtime.get("timezone"))
            return _format_value(
                value,
                mode,
                html_ready=False,
                url_encode=(mode == "url"),
            )
        specification = _CONTEXT_FIELDS.get(name)
        if specification is None:
            return match.group(0)
        keys, html_ready, url_encode = specification
        return _format_value(
            _context_value(runtime, keys),
            mode,
            html_ready=html_ready,
            url_encode=url_encode,
        )

    return render_data_template(
        source,
        runtime,
        mode=mode,
        literal_renderer=lambda literal: _PLACEHOLDER_RE.sub(
            replace, apply_placeholder_replacements(literal, replacements)
        ),
    )


__all__ = [
    "CANONICAL_PAGE_PLACEHOLDERS",
    "PagePlaceholderMode",
    "apply_page_placeholders",
    "apply_placeholder_replacements",
    "contains_placeholder",
]
