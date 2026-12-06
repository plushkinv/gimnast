"""Telegram invoice creation and authoritative payment-update adaptation."""

import json
from typing import Any, Mapping

from aiogram.types import LabeledPrice

from bot.application.context import ExecutionContext
from bot.services.money import normalize_currency
from bot.services.payment_providers import (
    PaymentProviderError,
    register_stock_provider_create_adapter,
)
from bot.services.payments import (
    confirm_provider_payment,
    validate_provider_confirmation,
)
from bot.utils.telegram_links import build_telegram_link
from bot.utils.text import html_to_plain_text
from database.requests import get_setting


def payment_return_url_template(bot_username: str) -> str:
    return build_telegram_link(bot_username, "payment_REFERENCE").replace(
        "REFERENCE", "{intent_id}"
    )


def configure_telegram_payment_transport(bot: Any) -> None:
    """Bind the bot at process composition; application calls never receive it."""
    for provider_id in ("telegram_stars", "telegram_payments"):
        async def create(context: Mapping[str, Any], *, execution: ExecutionContext, selected: str = provider_id) -> Mapping[str, Any]:
            token = (
                "" if selected == "telegram_stars"
                else str(get_setting("payment_provider.telegram_payments.provider_token", "") or "")
            )
            presentation = {"data": {"is_topup": context["purpose"] == "balance_topup",
                                     "order_id": context.get("public_order_id"),
                                     "intent_id": context["intent_id"]}}
            title = await _invoice_text(bot, "telegram_invoice_title", execution, presentation, limit=32)
            description = await _invoice_text(bot, "telegram_invoice_description", execution, presentation, limit=255)
            label = await _invoice_text(bot, "telegram_invoice_price", execution, presentation, limit=32)
            invoice_options = {}
            if selected == "telegram_payments" and context["charge_currency"] == "RUB" and context["receipt"]:
                from bot.services.money import currency_exponent
                from decimal import Decimal
                total = Decimal(context["charge_amount_minor"]).scaleb(-currency_exponent(context["charge_currency"]))
                invoice_options = {"need_email": True, "send_email_to_provider": True,
                                   "provider_data": json.dumps({"receipt": {"items": [{"description": label, "quantity": "1.00",
                                       "amount": {"value": format(total, "f"), "currency": context["charge_currency"]}, "vat_code": 1}]}})}
            try:
                link = await bot.create_invoice_link(
                    **invoice_options,
                    title=title,
                    description=description,
                    payload=str(context["intent_id"]),
                    provider_token=token,
                    currency=str(context["charge_currency"]),
                    prices=[LabeledPrice(
                        label=label,
                        amount=int(context["charge_amount_minor"]),
                    )],
                )
            except Exception as exc:
                raise PaymentProviderError(
                    "telegram_invoice_error", retryable=True, detail=type(exc).__name__
                ) from exc
            return {"status": "pending", "payment_url": str(link)}

        register_stock_provider_create_adapter(provider_id, create)


async def _invoice_text(bot: Any, page_key: str, execution: ExecutionContext, context: dict, *, limit: int) -> str:
    from bot.utils.page_renderer import PreparedPageRender, prepare_page_render

    prepared = await prepare_page_render(bot, page_key, context=context, execution=execution)
    if not isinstance(prepared, PreparedPageRender) or prepared.page_key != page_key:
        raise PaymentProviderError("invoice_page_unavailable", retryable=False)
    text = html_to_plain_text(prepared.text).strip()[:limit]
    if not text:
        raise PaymentProviderError("invoice_page_empty", retryable=False)
    return text


async def prepare_pre_checkout_error(bot: Any, *, execution: ExecutionContext, reason: str) -> str:
    return await _invoice_text(bot, "telegram_pre_checkout_error", execution,
                               {"data": {"errors": {reason: True}}}, limit=200)


def _provider(currency: object) -> str:
    return "telegram_stars" if normalize_currency(currency) == "XTR" else "telegram_payments"


def validate_telegram_pre_checkout(
    *, execution: ExecutionContext, payload: object, total_amount: int, currency: object
) -> tuple[bool, str]:
    from bot.application.authorization import require_account_action

    try:
        require_account_action(execution)
    except PermissionError:
        return False, "account_action_forbidden"
    valid, reason = validate_provider_confirmation(
        execution=execution, provider_id=_provider(currency), payload=payload,
        total_amount=total_amount, currency=currency, require_available_stock=True,
    )
    return valid, reason


async def confirm_telegram_payment(
    *, execution: ExecutionContext, payload: object, total_amount: int,
    currency: object, provider_payment_id: object
) -> dict[str, Any]:
    return await confirm_provider_payment(
        execution=execution, provider_id=_provider(currency), payload=payload,
        total_amount=total_amount, currency=currency,
        provider_payment_id=provider_payment_id,
    )
