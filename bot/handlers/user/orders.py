"""User Order checkout, payment attempts, promotions, and balance screens."""

from __future__ import annotations

from database.db_inventory import StockError

import hashlib
import logging
import re
from typing import Any, Mapping

from bot.adapters.telegram.context import build_telegram_execution_context
from bot.adapters.telegram.commerce_views import present_order, present_payment, commerce_page_context

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, Message, PreCheckoutQuery

from bot.adapters.telegram.forms import render_form_session, start_order_form_session
from bot.services.money import format_minor, normalize_currency, parse_money
from bot.services.orders import (
    apply_order_promo,
    cancel_order,
    confirm_order_checkout,
    get_order_by_id_for_user,
    get_order_for_user,
    list_user_orders,
    start_order_checkout,
)
from bot.services.payment_providers import PaymentProviderDefinition, PaymentProviderError
from bot.adapters.telegram.payments import (
    confirm_telegram_payment, validate_telegram_pre_checkout, payment_return_url_template,
    prepare_pre_checkout_error,
)
from bot.services.payments import (
    check_payment_intent,
    confirm_demo_payment,
    get_payment_intent_for_user,
    list_available_order_payment_methods,
    list_available_topup_methods,
    start_balance_topup,
    start_order_payment,
    user_balance_summary,
)
from bot.services.promotions import normalize_promo_code, record_promo_visit
from bot.adapters.telegram.page_delivery import answer_page
from bot.utils.user_pages import pagination_data
from bot.utils.page_renderer import render_page
from database.requests import get_or_create_user


logger = logging.getLogger(__name__)
router = Router()
ORDER_PAGE_SIZE = 8


def _message(target: CallbackQuery | Message) -> Message:
    return target.message if isinstance(target, CallbackQuery) else target


def _coordinates(target: CallbackQuery | Message) -> tuple[int, int, int]:
    message = _message(target)
    return (
        int(target.from_user.id),
        int(message.chat.id),
        int(getattr(message, "message_thread_id", None) or 0),
    )


def _bot_username(target: CallbackQuery | Message) -> str:
    return str(getattr(target.bot, "my_username", "") or "").strip().lstrip("@")


def _provider_token(provider_id: str) -> str:
    return hashlib.sha256(str(provider_id).encode("utf-8")).hexdigest()[:12]


def _resolve_provider(
    providers: list[PaymentProviderDefinition], token: object
) -> PaymentProviderDefinition | None:
    normalized = str(token or "").strip().casefold()
    matches = [item for item in providers if _provider_token(item.provider_id) == normalized]
    return matches[0] if len(matches) == 1 else None


def _payment_method_items(
    providers: list[PaymentProviderDefinition],
) -> list[dict[str, Any]]:
    return [
        {
            "token": _provider_token(provider.provider_id),
            "name": provider.label if provider.source == "extension" else "",
            "is_extension": provider.source == "extension",
            "stock": {provider.provider_id: True} if provider.source == "core" else {},
        }
        for provider in providers
    ]


async def show_order_checkout(
    target: CallbackQuery | Message,
    order: Mapping[str, Any],
    *,
    force_new: bool = False,
) -> None:
    await render_page(
        target,
        "order_checkout",
        context=commerce_page_context(execution=build_telegram_execution_context(target), order=order),
        force_new=force_new,
    )


async def _show_order_form(
    target: CallbackQuery | Message, order: Mapping[str, Any]
) -> None:
    from database.requests import get_form_session
    item = next((item for item in order["items"] if item["pre_payment_form_revision_id"] is not None
                 and (not item["form_session_id"] or (get_form_session(item["form_session_id"]) or {}).get("status") != "completed")), None)
    if item is None:
        await show_order_checkout(target, order)
        return
    revision_id = item["pre_payment_form_revision_id"]
    actor_id, chat_id, thread_id = _coordinates(target)
    result = start_order_form_session(
        int(revision_id),
        actor_telegram_id=actor_id,
        chat_id=chat_id,
        thread_id=thread_id,
        order_item_id=int(item["id"]),
        conflict_policy="reject",
        execution=build_telegram_execution_context(target),
    )
    if result.ready and result.interaction is not None:
        await render_form_session(target, str(result.interaction["session_id"]), resume=True)
        return
    if result.outcome == "conflict":
        await render_page(
            target,
            "form_conflict",
            context={"data": {"has_open_form": True}},
        )
        return
    await render_page(target, "form_unavailable")


async def show_order_detail(
    target: CallbackQuery | Message,
    public_order_id: object,
    *,
    force_new: bool = False,
) -> bool:
    order = get_order_for_user(
        public_order_id, execution=build_telegram_execution_context(target)
    )
    if order is None:
        await render_page(target, "order_unavailable", force_new=force_new)
        return False
    await render_page(
        target,
        "order_detail",
        context=commerce_page_context(execution=build_telegram_execution_context(target), order=order),
        force_new=force_new,
    )
    return True


async def show_orders(
    target: CallbackQuery | Message,
    *,
    page: int = 0,
    force_new: bool = False,
) -> None:
    safe_page = max(int(page), 0)
    execution = build_telegram_execution_context(target)
    orders, total = list_user_orders(
        execution,
        offset=safe_page * ORDER_PAGE_SIZE,
        limit=ORDER_PAGE_SIZE,
    )
    await render_page(
        target,
        "orders_list" if orders else "orders_empty",
        context={"data": {"orders": [present_order(order, timezone_name=execution.timezone) for order in orders],
                          **pagination_data(safe_page, total, ORDER_PAGE_SIZE)}},
        force_new=force_new,
    )


async def show_payment_methods(
    target: CallbackQuery | Message,
    order: Mapping[str, Any],
) -> None:
    providers = list_available_order_payment_methods(
        order["public_order_id"], execution=build_telegram_execution_context(target)
    )
    if not providers:
        await render_page(
            target,
            "payment_failed",
            context={**commerce_page_context(execution=build_telegram_execution_context(target), order=order, error={"no_methods": True}),
                     "payment_switch_available": False},
        )
        return
    items = _payment_method_items(providers)
    await render_page(
        target,
        "payment_methods",
        context=commerce_page_context(execution=build_telegram_execution_context(target), order=order, methods=items),
    )


async def show_payment(
    target: CallbackQuery | Message,
    payment: Mapping[str, Any],
    *,
    force_new: bool = False,
) -> None:
    hydrated = present_payment(payment)
    order = None
    if hydrated.get("public_order_id"):
        order = get_order_for_user(
            hydrated["public_order_id"],
            execution=build_telegram_execution_context(target),
        )
        if order is None:
            await render_page(target, "order_unavailable", force_new=force_new)
            return
    if hydrated["purpose"] == "balance_topup":
        page_key = {
            "confirmed": "topup_confirmed",
            "failed": "topup_failed",
            "canceled": "topup_failed",
        }.get(str(hydrated["status"]), "topup_pending")
    else:
        page_key = {
            "confirmed": "payment_confirmed",
            "failed": "payment_failed",
            "canceled": "payment_failed",
        }.get(str(hydrated["status"]), "payment_pending")
    await render_page(
        target,
        page_key,
        context=commerce_page_context(execution=build_telegram_execution_context(target), order=order, payment=payment, error={
            "duplicate": hydrated.get("last_error_code") == "duplicate_external_confirmation",
            "incomplete": hydrated.get("last_error_code") != "duplicate_external_confirmation",
        }),
        force_new=force_new,
    )


async def _continue_order(
    target: CallbackQuery | Message, public_order_id: object
) -> None:
    order = get_order_for_user(
        public_order_id, execution=build_telegram_execution_context(target)
    )
    if order is None:
        await render_page(target, "order_unavailable")
        return
    if order["checkout_status"] == "awaiting_form":
        await _show_order_form(target, order)
    elif order["checkout_status"] == "awaiting_confirmation":
        await show_order_checkout(target, order)
    elif order["checkout_status"] == "completed" and order["payment_status"] == "pending":
        await show_payment_methods(target, order)
    else:
        await show_order_detail(target, order["public_order_id"])


@router.callback_query(F.data.startswith("order_buy:"))
async def buy_offer(callback: CallbackQuery) -> None:
    parts = str(callback.data or "").split(":")
    if len(parts) != 3 or not parts[1].isdigit() or not re.fullmatch(r"[0-9a-f]{32}", parts[2]) or callback.message is None:
        await render_page(callback, "catalog_unavailable")
        await callback.answer()
        return
    get_or_create_user(
        callback.from_user.id,
        callback.from_user.username,
        first_name=callback.from_user.first_name,
        last_name=callback.from_user.last_name,
    )
    try:
        result = start_order_checkout(
            execution=build_telegram_execution_context(callback),
            items=[{"offer_id": int(parts[1]), "quantity": 1}],
            allow_hidden=True,
            idempotency_key=f"catalog:{parts[2]}",
            correlation_id=f"telegram:{callback.id}",
        )
    except (KeyError, ValueError, PermissionError):
        await render_page(callback, "catalog_unavailable")
        await callback.answer()
        return
    if result.requires_form:
        await _show_order_form(callback, result.order)
    else:
        await show_order_checkout(callback, result.order)
    await callback.answer()


@router.callback_query(F.data.startswith("order_confirm:"))
async def confirm_order(callback: CallbackQuery) -> None:
    parts = str(callback.data or "").split(":")
    if len(parts) != 3 or not parts[2].isdigit():
        await answer_page(callback, "system_invalid_request", show_alert=True)
        return
    public_id = parts[1]
    try:
        result = confirm_order_checkout(
            public_id,
            execution=build_telegram_execution_context(callback),
            quote_version=int(parts[2]),
        )
    except StockError:
        await render_page(callback, "order_stock_unavailable")
        await callback.answer()
        return
    except (KeyError, ValueError, PermissionError):
        await render_page(callback, "order_unavailable")
        await callback.answer()
        return
    if result.payment_required:
        await show_payment_methods(callback, result.order)
    else:
        await render_page(
            callback, "order_queued", context=commerce_page_context(execution=build_telegram_execution_context(callback), order=result.order)
        )
    await callback.answer()


@router.callback_query(F.data.startswith("order_continue:"))
async def continue_order(callback: CallbackQuery) -> None:
    await _continue_order(callback, str(callback.data or "").partition(":")[2])
    await callback.answer()


@router.callback_query(F.data.startswith("order_detail:"))
async def order_detail(callback: CallbackQuery) -> None:
    await show_order_detail(callback, str(callback.data or "").partition(":")[2])
    await callback.answer()


@router.callback_query(F.data.startswith("order_cancel:"))
async def order_cancel(callback: CallbackQuery) -> None:
    public_id = str(callback.data or "").partition(":")[2]
    try:
        order = cancel_order(public_id, execution=build_telegram_execution_context(callback))
    except StockError:
        await render_page(callback, "order_stock_unavailable")
        await callback.answer()
        return
    except (KeyError, ValueError, PermissionError):
        await render_page(callback, "order_unavailable")
        await callback.answer()
        return
    await render_page(callback, "order_detail", context=commerce_page_context(execution=build_telegram_execution_context(callback), order=order))
    await callback.answer()


@router.callback_query(F.data.startswith("order_promo_help:"))
async def order_promo_help(callback: CallbackQuery) -> None:
    await answer_page(callback, "order_promo_help", show_alert=True)


@router.callback_query(F.data.startswith("payment_switch:"))
async def payment_switch(callback: CallbackQuery) -> None:
    public_id = str(callback.data or "").partition(":")[2]
    order = get_order_for_user(public_id, execution=build_telegram_execution_context(callback))
    if order is None:
        await render_page(callback, "order_unavailable")
    else:
        await show_payment_methods(callback, order)
    await callback.answer()


@router.callback_query(F.data.startswith("payment_method:"))
async def choose_payment_method(callback: CallbackQuery) -> None:
    parts = str(callback.data or "").split(":")
    if len(parts) != 4 or not parts[1].isdigit() or not parts[3].isdigit() or callback.message is None:
        await answer_page(callback, "payment_method_unavailable")
        return
    order = get_order_by_id_for_user(
        int(parts[1]), execution=build_telegram_execution_context(callback)
    )
    if order is None:
        await render_page(callback, "order_unavailable")
        await callback.answer()
        return
    providers = list_available_order_payment_methods(
        order["public_order_id"], execution=build_telegram_execution_context(callback)
    )
    provider = _resolve_provider(providers, parts[2])
    if provider is None:
        await answer_page(callback, "payment_method_unavailable")
        return
    try:
        result = await start_order_payment(
            order["public_order_id"],
            execution=build_telegram_execution_context(callback),
            provider_id=provider.provider_id,
            idempotency_key=(
                f"method:{int(order['id'])}:{provider.provider_id}:"
                f"{parts[3]}"
            ),
            expected_attempt_number=int(parts[3]),
            return_url_template=payment_return_url_template(_bot_username(callback)),
        )
    except (KeyError, ValueError, PermissionError, PaymentProviderError) as exc:
        logger.warning("Payment method start failed safely: %s", type(exc).__name__)
        await answer_page(callback, "payment_method_unavailable")
        return
    await show_payment(callback, result.intent)
    await callback.answer()


@router.callback_query(F.data.startswith("payment_check:"))
async def payment_check(callback: CallbackQuery) -> None:
    public_id = str(callback.data or "").partition(":")[2]
    try:
        payment = await check_payment_intent(
            public_id,
            execution=build_telegram_execution_context(callback),
        )
    except (KeyError, ValueError, PermissionError, PaymentProviderError) as exc:
        logger.warning("Payment check failed safely: %s", type(exc).__name__)
        await answer_page(callback, "payment_check_failed")
        return
    await show_payment(callback, payment)
    await callback.answer()


@router.callback_query(F.data.startswith("payment_demo:"))
async def demo_payment(callback: CallbackQuery) -> None:
    public_id = str(callback.data or "").partition(":")[2]
    try:
        payment = await confirm_demo_payment(
            public_id, execution=build_telegram_execution_context(callback)
        )
    except (KeyError, ValueError, PermissionError) as exc:
        logger.warning("Demo payment failed safely: %s", type(exc).__name__)
        await answer_page(callback, "payment_method_unavailable")
        return
    await show_payment(callback, payment)
    await callback.answer()


@router.message(Command("orders"))
async def orders_command(message: Message) -> None:
    await show_orders(message, force_new=True)


@router.callback_query(F.data == "orders")
async def orders_callback(callback: CallbackQuery) -> None:
    await show_orders(callback)
    await callback.answer()


@router.callback_query(F.data.startswith("orders_page:"))
async def orders_page(callback: CallbackQuery) -> None:
    raw = str(callback.data or "").partition(":")[2]
    await show_orders(callback, page=int(raw) if raw.isdigit() else 0)
    await callback.answer()


async def show_balance(
    target: CallbackQuery | Message, *, force_new: bool = False
) -> None:
    await render_page(
        target,
        "balance",
        context={"data": {"balances": [
            {"currency": row["currency"], "amount": format_minor(int(row["balance_minor"]), str(row["currency"]))}
            for row in user_balance_summary(build_telegram_execution_context(target))
        ]}},
        force_new=force_new,
    )


@router.message(Command("balance"))
async def balance_command(message: Message) -> None:
    await show_balance(message, force_new=True)


@router.callback_query(F.data == "balance")
async def balance_callback(callback: CallbackQuery) -> None:
    await show_balance(callback)
    await callback.answer()


async def _show_topup_methods(
    target: CallbackQuery | Message, amount_minor: int, currency: str
) -> None:
    providers = list_available_topup_methods(
        execution=build_telegram_execution_context(target),
        amount_minor=amount_minor,
        currency=currency,
    )
    if not providers:
        await render_page(
            target,
            "topup_failed",
            context=commerce_page_context(execution=build_telegram_execution_context(target), error={"no_methods": True}),
            force_new=isinstance(target, Message),
        )
        return
    items = _payment_method_items(providers)
    await render_page(
        target,
        "topup_methods",
        context=commerce_page_context(execution=build_telegram_execution_context(target), payment={"amount": format_minor(amount_minor, currency)},
                                      methods=items, amount_minor=int(amount_minor), currency=currency),
        force_new=isinstance(target, Message),
    )


@router.message(Command("topup"))
async def topup_command(message: Message, command: CommandObject) -> None:
    get_or_create_user(
        message.from_user.id,
        message.from_user.username,
        first_name=message.from_user.first_name,
        last_name=message.from_user.last_name,
    )
    parts = str(command.args or "").split()
    if not parts:
        await show_balance(message, force_new=True)
        return
    try:
        currency = normalize_currency(parts[1] if len(parts) > 1 else "RUB")
        amount_minor = parse_money(parts[0], currency)
    except ValueError:
        await render_page(
            message,
            "topup_failed",
            context=commerce_page_context(execution=build_telegram_execution_context(message), error={"invalid_amount": True}),
            force_new=True,
        )
        return
    if len(parts) < 3:
        await _show_topup_methods(message, amount_minor, currency)
        return
    providers = list_available_topup_methods(
        execution=build_telegram_execution_context(message),
        amount_minor=amount_minor,
        currency=currency,
    )
    provider = next(
        (item for item in providers if item.provider_id == parts[2].casefold()), None
    )
    if provider is None:
        await render_page(
            message,
            "topup_failed",
            context=commerce_page_context(execution=build_telegram_execution_context(message), error={"provider_unavailable": True}),
            force_new=True,
        )
        return
    try:
        result = await start_balance_topup(
            execution=build_telegram_execution_context(message),
            amount_minor=amount_minor,
            currency=currency,
            provider_id=provider.provider_id,
            idempotency_key=(
                f"topup:{int(message.chat.id)}:{int(message.message_id)}:"
                f"{amount_minor}:{currency}:{provider.provider_id}"
            ),
            return_url_template=payment_return_url_template(_bot_username(message)),
        )
    except (KeyError, ValueError, PermissionError, PaymentProviderError) as exc:
        logger.warning("Balance topup failed safely: %s", type(exc).__name__)
        await render_page(
            message,
            "topup_failed",
            context=commerce_page_context(execution=build_telegram_execution_context(message), error={"create_failed": True}),
            force_new=True,
        )
        return
    await show_payment(message, result.intent, force_new=True)


@router.callback_query(F.data.startswith("topup_method:"))
async def choose_topup_method(callback: CallbackQuery) -> None:
    parts = str(callback.data or "").split(":")
    if len(parts) != 4 or not parts[1].isdigit() or callback.message is None:
        await answer_page(callback, "payment_method_unavailable")
        return
    try:
        amount_minor = int(parts[1])
        currency = normalize_currency(parts[2])
        providers = list_available_topup_methods(
            execution=build_telegram_execution_context(callback),
            amount_minor=amount_minor,
            currency=currency,
        )
        provider = _resolve_provider(providers, parts[3])
        if provider is None:
            raise ValueError("provider unavailable")
        result = await start_balance_topup(
            execution=build_telegram_execution_context(callback),
            amount_minor=amount_minor,
            currency=currency,
            provider_id=provider.provider_id,
            idempotency_key=(
                f"topup:{int(callback.message.chat.id)}:"
                f"{int(callback.message.message_id)}:{amount_minor}:"
                f"{currency}:{provider.provider_id}"
            ),
            return_url_template=payment_return_url_template(_bot_username(callback)),
        )
    except (KeyError, ValueError, PermissionError, PaymentProviderError) as exc:
        logger.warning("Balance topup method failed safely: %s", type(exc).__name__)
        await answer_page(callback, "payment_method_unavailable")
        return
    await show_payment(callback, result.intent)
    await callback.answer()


@router.message(Command("promo"))
async def promo_command(message: Message, command: CommandObject) -> None:
    parts = str(command.args or "").split()
    if not parts:
        await render_page(message, "promo_invalid", force_new=True)
        return
    public_id = parts[1] if len(parts) > 1 else None
    if public_id is not None:
        order = get_order_for_user(
            public_id, execution=build_telegram_execution_context(message)
        )
    else:
        orders, _ = list_user_orders(build_telegram_execution_context(message), offset=0, limit=100)
        order = next(
            (
                item
                for item in orders
                if item["checkout_status"]
                in {"awaiting_form", "awaiting_confirmation"}
            ),
            None,
        )
    if order is None:
        await render_page(message, "order_unavailable", force_new=True)
        return
    try:
        updated = apply_order_promo(
            order["public_order_id"],
            execution=build_telegram_execution_context(message),
            promo_code=parts[0],
            quote_version=order["quote_version"],
        )
    except (KeyError, ValueError, PermissionError):
        await render_page(message, "promo_invalid", force_new=True)
        return
    if updated["checkout_status"] == "awaiting_form":
        await _show_order_form(message, updated)
    else:
        await show_order_checkout(message, updated, force_new=True)


async def show_promo_deep_link(
    target: Message, payload: object, *, force_new: bool = False
) -> bool:
    raw = str(payload or "").strip()
    if not raw.startswith("promo_"):
        return False
    code_raw = raw.removeprefix("promo_")
    try:
        code = normalize_promo_code(code_raw)
        promo, _visit = record_promo_visit(
            execution=build_telegram_execution_context(target),
            code=code,
            source_reference=raw,
            idempotency_key=f"{int(target.chat.id)}:{int(target.message_id)}:{raw}",
        )
    except (KeyError, ValueError, PermissionError):
        await render_page(target, "promo_invalid", force_new=force_new)
        return True
    await render_page(
        target,
        "promo_landing",
        context={
            "promo": {
                **promo,
                "discount": f"{int(promo['discount_percent'])}%",
            }
        },
        force_new=force_new,
    )
    return True


async def show_payment_deep_link(
    target: Message, payload: object, *, force_new: bool = False
) -> bool:
    """Resume one owned Payment Intent after an external-provider return."""
    raw = str(payload or "").strip()
    if not raw.startswith("payment_"):
        return False
    public_intent_id = raw.removeprefix("payment_")
    try:
        payment = await check_payment_intent(
            public_intent_id,
            execution=build_telegram_execution_context(target),
        )
    except (KeyError, ValueError, PermissionError, PaymentProviderError) as exc:
        logger.warning("Payment deep-link recovery failed safely: %s", type(exc).__name__)
        payment = get_payment_intent_for_user(
            public_intent_id,
            execution=build_telegram_execution_context(target),
        )
        if payment is None:
            await render_page(
                target,
                "payment_failed",
                context={
                    "order": {},
                    "data": {"error": {"not_found": True}},
                    "payment_switch_available": False,
                },
                force_new=force_new,
            )
            return True
    await show_payment(target, payment, force_new=force_new)
    return True


@router.pre_checkout_query()
async def telegram_pre_checkout(query: PreCheckoutQuery) -> None:
    execution = build_telegram_execution_context(query, request_id=f"pre-checkout:{query.id}")
    valid, reason = validate_telegram_pre_checkout(
        execution=execution,
        payload=query.invoice_payload,
        total_amount=query.total_amount,
        currency=query.currency,
    )
    error = None if valid else await prepare_pre_checkout_error(query.bot, execution=execution, reason=reason)
    await query.answer(ok=valid, error_message=error)


@router.message(F.successful_payment)
async def telegram_successful_payment(message: Message) -> None:
    payment = message.successful_payment
    try:
        intent = await confirm_telegram_payment(
            execution=build_telegram_execution_context(message),
            payload=payment.invoice_payload,
            total_amount=payment.total_amount,
            currency=payment.currency,
            provider_payment_id=payment.telegram_payment_charge_id,
        )
    except (KeyError, ValueError, PermissionError) as exc:
        logger.error("Telegram payment finalization needs recovery: %s", type(exc).__name__)
        await render_page(
            message,
            "payment_failed",
            context={
                "order": {},
                "data": {"error": {"recovery_pending": True}},
            },
            force_new=True,
        )
        return
    await show_payment(message, intent, force_new=True)


__all__ = [
    "router",
    "show_balance",
    "show_order_checkout",
    "show_order_detail",
    "show_orders",
    "show_payment",
    "show_payment_deep_link",
    "show_promo_deep_link",
]
