"""Order, payment, provider, and promotion actions with stored page presentation."""
from __future__ import annotations

import json
import uuid
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Mapping
from zoneinfo import ZoneInfo

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.adapters.telegram.context import build_telegram_execution_context
from bot.adapters.telegram.page_delivery import answer_page
from bot.services.money import format_minor
from bot.services.orders import cancel_order_admin, commerce_summary, get_order_admin, list_orders_admin, list_order_history_admin, order_requires_admin_resolution
from bot.services.payment_providers import STOCK_PAYMENT_PROVIDER_IDS, ProviderConfigurationReviewRequired, configure_stock_payment_provider, provider_diagnostics
from bot.services.payments import get_payment_intent_admin, list_payment_intents_admin, payment_summary, recover_payment_runtime
from bot.services.promotions import create_promo_code, get_promo_code_admin, list_promo_codes, update_promo_code
from bot.states.admin_states import AdminStates
from bot.utils.admin import (
    can_manage_orders, can_manage_payments, can_manage_promotions,
    can_view_orders, can_view_payments,
)
from bot.utils.page_renderer import render_page
from bot.utils.admin_navigation import (
    history_back_callback, history_list_data, parse_history_list, remember_history_list,
)
from bot.utils.text import get_message_text_for_storage
from bot.utils.user_pages import detail_pages
from database.requests import list_payment_effect_records, get_user_by_id


router = Router()
PAGE_SIZE = 10
_ORDER_FILTER_CHOICES = {
    "payment_status": (None, "pending", "confirmed", "not_required", "canceled", "failed"),
    "fulfillment_status": (None, "not_started", "queued", "running", "awaiting_user", "awaiting_admin", "awaiting_external", "completed", "failed", "canceled"),
    "checkout_status": (None, "awaiting_form", "awaiting_confirmation", "completed", "canceled", "expired"),
    "free_only": (None, True, False),
}
_ORDER_FILTER_INPUTS = frozenset({"user_id", "group_id", "product_id", "offer_id", "created_from", "created_before"})


def _order_filter_query(filters: Mapping[str, Any], timezone_name: str) -> dict[str, Any]:
    selected = {key: value for key, value in filters.items() if key in _ORDER_FILTER_CHOICES or key in _ORDER_FILTER_INPUTS}
    for key in ("created_from", "created_before"):
        if selected.get(key):
            day = date.fromisoformat(selected[key])
            if key == "created_before":
                day += timedelta(days=1)
            selected[key] = datetime.combine(day, time.min, ZoneInfo(timezone_name)).astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    return selected


def _order_filter_data(filters: Mapping[str, Any]) -> dict:
    data = {key: filters.get(key) for key in _ORDER_FILTER_INPUTS}
    for key in _ORDER_FILTER_CHOICES:
        value = filters.get(key)
        label = ("free" if value is True else "paid") if key == "free_only" and value is not None else (value or "all")
        data[key] = {label: True}
    data["filtered"] = bool(filters)
    return data


async def _show_order_filters(target, state: FSMContext, *, force_new: bool = False) -> None:
    await state.set_state(AdminStates.admin_menu)
    filters = (await state.get_data()).get("admin_order_filters", {})
    await render_page(target, "admin_order_filters", context={"data": _order_filter_data(filters)},
                      execution=build_telegram_execution_context(target), force_new=force_new)


@router.callback_query(F.data == "admin_order_filters")
async def admin_order_filters(callback: CallbackQuery, state: FSMContext) -> None:
    if not can_view_orders(callback.from_user.id):
        await _deny(callback)
        return
    await _show_order_filters(callback, state)
    await callback.answer()


@router.callback_query(F.data.startswith("admin_order_filter:"))
async def admin_order_filter(callback: CallbackQuery, state: FSMContext) -> None:
    if not can_view_orders(callback.from_user.id):
        await _deny(callback)
        return
    key = str(callback.data or "").partition(":")[2]
    filters = dict((await state.get_data()).get("admin_order_filters", {}))
    if key == "clear":
        filters.clear()
    elif key in _ORDER_FILTER_CHOICES:
        choices = _ORDER_FILTER_CHOICES[key]
        value = choices[(choices.index(filters.get(key)) + 1) % len(choices)]
        if value is None:
            filters.pop(key, None)
        else:
            filters[key] = value
    elif key in _ORDER_FILTER_INPUTS:
        await state.set_state(AdminStates.order_filter_value)
        await state.update_data(admin_order_filter_key=key)
        await render_page(callback, "admin_order_filter_prompt", context={"data": {"date": key.startswith("created_"), "field": {key: True}}},
                          execution=build_telegram_execution_context(callback))
        await callback.answer()
        return
    else:
        await _deny(callback)
        return
    await state.update_data(admin_order_filters=filters)
    await _show_order_filters(callback, state)
    await callback.answer()


@router.message(AdminStates.order_filter_value)
async def admin_order_filter_value(message: Message, state: FSMContext) -> None:
    if message.from_user is None or not can_view_orders(message.from_user.id):
        return
    state_data = await state.get_data()
    key = state_data.get("admin_order_filter_key")
    if key not in _ORDER_FILTER_INPUTS:
        return
    filters = dict(state_data.get("admin_order_filters", {}))
    text = get_message_text_for_storage(message, "plain").strip()
    try:
        if text == "-":
            filters.pop(key, None)
        elif key.startswith("created_"):
            filters[key] = date.fromisoformat(text).isoformat()
        else:
            if not text.isdigit() or not 1 <= int(text) <= 2**63 - 1:
                raise ValueError("invalid identifier")
            filters[key] = int(text)
        if filters.get("created_from") and filters.get("created_before") and filters["created_from"] > filters["created_before"]:
            raise ValueError("reversed date range")
        _order_filter_query(filters, build_telegram_execution_context(message).timezone)
    except (ValueError, OverflowError):
        await render_page(message, "admin_order_filter_invalid", execution=build_telegram_execution_context(message), force_new=True)
        return
    await state.update_data(admin_order_filters=filters)
    await _show_order_filters(message, state, force_new=True)


async def _deny(callback: CallbackQuery) -> None:
    await answer_page(callback, "admin_business_denied", show_alert=True)


def _pagination(page: int, total: int) -> dict:
    return {"total": total, "has_previous": page > 0, "has_next": (page + 1) * PAGE_SIZE < total,
            "previous_page": max(page - 1, 0), "next_page": page + 1}


def _revenue_data(summary: Mapping[str, Any]) -> list[dict]:
    return [{"amount": format_minor(int(row["amount_minor"]), str(row["currency"]))}
            for row in summary.get("revenue") or []]


def _order_data(order: Mapping[str, Any]) -> dict:
    return {key: order.get(key) for key in ("id", "public_order_id", "user_id", "checkout_status", "version", "stock_expires_at")} | {
        "stock": {order["stock_status"]: True},
        "item_count": len(order["items"]),
        "items": [{"id": item["id"], "name": item["offer_name_snapshot"], "quantity": item["quantity"], "fulfillment": {item["fulfillment_status"]: True}, "workflow_run_id": item["workflow_run_id"]} for item in order["items"]],
        "amount": format_minor(int(order["payable_amount_minor"]), str(order["currency"])),
        "payment": {str(order["payment_status"]): True},
        "fulfillment": {str(order["fulfillment_status"]): True},
        "needs_admin_resolution": order_requires_admin_resolution(order),
        "diagnostic_code": str(order.get("diagnostic_error_code") or ""),

    }


def _payment_data(payment: Mapping[str, Any]) -> dict:
    return {key: payment.get(key) for key in ("id", "intent_id", "purpose", "provider", "provider_status", "order_id", "attempt_number")} | {
        "amount": format_minor(int(payment["amount_minor"]), str(payment["currency"])),
        "state": {str(payment["status"]): True},
    }


def _promo_data(promo: Mapping[str, Any]) -> dict:
    return {key: promo.get(key) for key in ("id", "code", "discount_percent", "scope_type", "scope_id", "global_limit")} | {
        "active": bool(promo["is_active"]), "archived": bool(promo["is_archived"]),
        "has_limit": promo.get("global_limit") is not None,
        "archive_value": 0 if promo["is_archived"] else 1,
    }


@router.callback_query(F.data.startswith("admin_orders"))
async def admin_orders(callback: CallbackQuery, state: FSMContext) -> None:
    if not can_view_orders(callback.from_user.id):
        await _deny(callback)
        return
    try:
        page, selected_user = parse_history_list(callback.data)
    except ValueError:
        await answer_page(callback, "system_invalid_request", show_alert=True)
        return
    execution = build_telegram_execution_context(callback)
    await state.set_state(AdminStates.admin_menu)
    filters = (await state.get_data()).get("admin_order_filters", {})
    if selected_user is not None and filters.get("user_id") != selected_user:
        filters = {"user_id": selected_user}
        await state.update_data(admin_order_filters=filters)
    rows, total = list_orders_admin(execution=execution, offset=page * PAGE_SIZE, limit=PAGE_SIZE,
                                   **_order_filter_query(filters, execution.timezone))
    summary = commerce_summary(execution=execution)
    data = {key: int(summary[key]) for key in ("total_orders", "awaiting_payment", "confirmed_payments", "unfinished")}
    data.update(_pagination(page, total))
    data.update(items=[_order_data(row) for row in rows], revenue=_revenue_data(summary), filtered=bool(filters))
    data.update(history_list_data(filters.get("user_id"), "admin_panel"))
    await remember_history_list(state, "orders", filters.get("user_id"), f"admin_orders:{page}{data['user_suffix']}")
    await render_page(callback, "admin_orders", context={"data": data}, execution=execution)
    await callback.answer()


@router.callback_query(F.data.startswith("admin_order:"))
async def admin_order_detail(callback: CallbackQuery, state: FSMContext | None = None) -> None:
    if not can_view_orders(callback.from_user.id):
        await _deny(callback)
        return
    raw = str(callback.data or "").partition(":")[2]
    execution = build_telegram_execution_context(callback)
    order = get_order_admin(execution=execution, order_id=int(raw)) if raw.isdigit() else None
    if order is None:
        await answer_page(callback, "admin_order_missing", show_alert=True)
        return
    account = get_user_by_id(int(order["user_id"]))
    support_telegram_id = account.get("telegram_id") if account else None
    intents, payment_total = [], 0
    can_read_payments = can_view_payments(callback.from_user.id)
    if can_read_payments:
        intents, payment_total = list_payment_intents_admin(execution=execution, order_id=int(order["id"]), limit=5)
    data = _order_data(order)
    data["back_callback"] = await history_back_callback(state, "orders", int(order["user_id"]), "admin_orders")
    from bot.services.authorization import actor_has_permission

    data["can_allocate_stock"] = order["stock_status"] == "shortage" and all(actor_has_permission(execution.actor_id, permission) for permission in ("core.orders.manage", "core.catalog.manage"))
    data["can_view_workflow"] = actor_has_permission(execution.actor_id, "core.workflows.view")
    for item in data["items"]:
        item["can_view_workflow"] = data["can_view_workflow"] and bool(item["workflow_run_id"])
    for section, permission in (("forms", "core.forms.view"), ("jobs", "core.jobs.view"), ("access", "core.access.view"), ("events", "core.events.view")):
        data[f"can_view_{section}"] = actor_has_permission(execution.actor_id, permission)
    data.update(
        payments=[_payment_data(item) for item in intents], payment_count=payment_total,
        can_view_payments=can_read_payments,
        can_cancel=(order["payment_status"] not in {"confirmed", "not_required"}
                    and order["checkout_status"] not in {"canceled", "expired"} and not order.get("payment_attempt_count")
                    and int(order.get("active_form_session_count") or 0) == 0),
        can_support=support_telegram_id is not None,
    )
    await render_page(callback, "admin_order", context={"data": data}, execution=execution)
    await callback.answer()


@router.callback_query(F.data.startswith("admin_order_history:"))
async def admin_order_history(callback: CallbackQuery) -> None:
    parts = str(callback.data or "").split(":")
    if not can_view_orders(callback.from_user.id) or len(parts) != 4 or not parts[1].isdigit() or not parts[3].isdigit():
        await _deny(callback)
        return
    execution = build_telegram_execution_context(callback)
    order_id, section, page = int(parts[1]), parts[2], int(parts[3])
    order = get_order_admin(execution=execution, order_id=order_id)
    if order is None:
        await answer_page(callback, "admin_order_missing", show_alert=True)
        return
    if section == "snapshot":
        snapshot = {"items": [{key: item[key] for key in ("id", "quantity", "quantity_mode", "catalog_snapshot", "unit_amount_minor", "original_amount_minor", "discount_amount_minor", "payable_amount_minor", "promo_allowed", "form_session_id", "fulfillment_status", "workflow_run_id")} for item in order["items"]], "terms": {key: order.get(key) for key in (
            "original_amount_minor", "discount_percent", "discount_amount_minor", "payable_amount_minor",
            "currency", "promotion_source", "quote_version",
        )}}
        data = detail_pages([{"label": "", "value": json.dumps(snapshot, ensure_ascii=False, indent=2)}], page=page)
        data["order_id"] = order_id
        await render_page(callback, "admin_order_snapshot", context={"data": data}, execution=execution)
        await callback.answer()
        return
    try:
        rows, total = list_order_history_admin(execution=execution, order_id=order_id, section=section,
                                             offset=page * PAGE_SIZE, limit=PAGE_SIZE)
    except (KeyError, ValueError, PermissionError):
        await _deny(callback)
        return
    items = []
    for row in rows:
        if section == "payments":
            label, callback_data = f"{row['provider_id']} · {format_minor(row['amount_minor'], row['currency'])} · #{row['attempt_number']}", f"admin_payment:{row['id']}"
        elif section == "forms":
            label, callback_data = f"{row['form_key']} · r{row['revision_number']}", f"admin_form_submission:{row['form_session_id']}:0"
        elif section == "jobs":
            label, callback_data = str(row["job_type"]), f"admin_job:{row['job_id']}"
        elif section == "access":
            label, callback_data = str(row["scope_key"]), f"admin_access_grant:{row['id']}"
        else:
            label, callback_data = str(row["event_type"]), f"admin_event:{row['event_origin']}:{row['event_ref']}"
        items.append({"label": label[:64], "callback": callback_data})
    await render_page(callback, "admin_order_history", context={"data": {
        "order_id": order_id, "section": section, "kind": {section: True}, "items": items, **_pagination(page, total),
    }}, execution=execution)
    await callback.answer()


@router.callback_query(F.data.startswith("admin_order_cancel:"))
async def admin_order_cancel(callback: CallbackQuery) -> None:
    if not can_manage_orders(callback.from_user.id):
        await _deny(callback)
        return
    execution = build_telegram_execution_context(callback)
    raw = str(callback.data or "").partition(":")[2]
    try:
        order = cancel_order_admin(int(raw), execution=execution, reason="admin_canceled")
    except (KeyError, ValueError):
        await answer_page(callback, "admin_order_cancel_denied", show_alert=True)
        return
    await render_page(callback, "admin_order_canceled", context={"data": {"id": int(order["id"])}}, execution=execution)
    await callback.answer()


@router.callback_query(F.data == "admin_payments")
async def admin_payments(callback: CallbackQuery) -> None:
    if not can_view_payments(callback.from_user.id):
        await _deny(callback)
        return
    execution = build_telegram_execution_context(callback)
    summary = payment_summary(execution=execution)
    data = {
        "statuses": [{"status": key, "count": int(value)} for key, value in sorted((summary.get("payment_intents") or {}).items())],
        "revenue": _revenue_data(summary),
    }
    await render_page(callback, "admin_payments", context={"data": data}, execution=execution)
    await callback.answer()


@router.callback_query(F.data.startswith("admin_payment_list:"))
async def admin_payment_list(callback: CallbackQuery, state: FSMContext | None = None) -> None:
    if not can_view_payments(callback.from_user.id):
        await _deny(callback)
        return
    try:
        page, user_id = parse_history_list(callback.data)
    except ValueError:
        await answer_page(callback, "system_invalid_request", show_alert=True)
        return
    execution = build_telegram_execution_context(callback)
    rows, total = list_payment_intents_admin(execution=execution, user_id=user_id, offset=page * PAGE_SIZE, limit=PAGE_SIZE)
    data = {**_pagination(page, total), **history_list_data(user_id, "admin_payments"), "items": [_payment_data(item) for item in rows]}
    await remember_history_list(state, "payments", user_id, f"admin_payment_list:{page}{data['user_suffix']}")
    await render_page(callback, "admin_payment_list", context={"data": data}, execution=execution)
    await callback.answer()


@router.callback_query(F.data.startswith("admin_payment:"))
async def admin_payment_detail(callback: CallbackQuery, state: FSMContext | None = None) -> None:
    if not can_view_payments(callback.from_user.id):
        await _deny(callback)
        return
    raw = str(callback.data or "").partition(":")[2]
    execution = build_telegram_execution_context(callback)
    payment = get_payment_intent_admin(execution=execution, intent_id=int(raw)) if raw.isdigit() else None
    if payment is None:
        await answer_page(callback, "admin_payment_missing", show_alert=True)
        return
    data = _payment_data(payment)
    data["back_callback"] = await history_back_callback(state, "payments", int(payment["user_id"]), "admin_payment_list:0")
    data["effects"] = [{key: item[key] for key in ("effect_key", "status")} for item in list_payment_effect_records(int(payment["id"]))]
    await render_page(callback, "admin_payment", context={"data": data}, execution=execution)
    await callback.answer()


@router.callback_query(F.data == "admin_payment_providers")
async def admin_payment_providers(callback: CallbackQuery) -> None:
    if not can_view_payments(callback.from_user.id):
        await _deny(callback)
        return
    items = [
        {"provider_id": item["provider_id"], "title": item["title"], "configured": bool(item["configured"]),
         "callback": f"admin_payment_provider:{item['provider_id']}" if item["source"] == "core" else "admin_placeholder"}
        for item in provider_diagnostics()
    ]
    await render_page(callback, "admin_payment_providers", context={"data": {"items": items}}, execution=build_telegram_execution_context(callback))
    await callback.answer()


@router.callback_query(F.data.startswith("admin_payment_provider:"))
async def admin_payment_provider(callback: CallbackQuery, state: FSMContext) -> None:
    if not can_view_payments(callback.from_user.id):
        await _deny(callback)
        return
    provider_id = str(callback.data or "").partition(":")[2]
    row = next((item for item in provider_diagnostics() if item["provider_id"] == provider_id), None)
    if row is None or provider_id not in STOCK_PAYMENT_PROVIDER_IDS:
        await answer_page(callback, "admin_payment_provider_missing", show_alert=True)
        return
    await state.clear()
    data = {
        "provider_id": provider_id, "title": row["title"], "configured": bool(row["configured"]),
        "purposes": ", ".join(row["purposes"]), "fields_json": json.dumps(row["configuration"]["fields"], ensure_ascii=False, indent=2),
    }
    await render_page(callback, "admin_payment_provider", context={"data": data}, execution=build_telegram_execution_context(callback))
    await callback.answer()


@router.callback_query(F.data.startswith("admin_payment_provider_edit:"))
async def admin_payment_provider_edit(callback: CallbackQuery, state: FSMContext) -> None:
    if not can_manage_payments(callback.from_user.id):
        await _deny(callback)
        return
    provider_id = str(callback.data or "").partition(":")[2]
    if provider_id not in STOCK_PAYMENT_PROVIDER_IDS:
        await answer_page(callback, "admin_payment_provider_missing", show_alert=True)
        return
    await state.set_state(AdminStates.payment_provider_json)
    await state.update_data(payment_provider_id=provider_id)
    await render_page(callback, "admin_payment_provider_edit", execution=build_telegram_execution_context(callback))
    await callback.answer()


@router.message(AdminStates.payment_provider_json)
async def admin_payment_provider_json(message: Message, state: FSMContext) -> None:
    if not can_manage_payments(message.from_user.id):
        return
    data = await state.get_data()
    provider_id = str(data.get("payment_provider_id") or "")
    raw_payload = get_message_text_for_storage(message, "plain")
    execution = build_telegram_execution_context(message)
    try:
        await message.delete()
    except Exception:
        pass
    try:
        patch = json.loads(raw_payload)
        result = configure_stock_payment_provider(provider_id, patch, execution=execution)
    except ProviderConfigurationReviewRequired as review:
        await _show_provider_change_review(message, state, provider_id, patch, review.review, execution=execution, force_new=True)
        return
    except (TypeError, ValueError, json.JSONDecodeError):
        await render_page(message, "admin_payment_invalid_configuration", execution=execution, force_new=True)
        return
    await state.clear()
    await render_page(message, "admin_payment_provider_saved", context={"data": {"provider_id": provider_id, "configured": bool(result["configured"])}}, execution=execution, force_new=True)


async def _show_provider_change_review(target, state, provider_id, patch, review, *, execution, force_new=False):
    nonce = uuid.uuid4().hex
    await state.update_data(provider_change={
        "provider_id": provider_id, "patch": patch, "confirmation": review["confirmation"], "nonce": nonce,
    })
    items = [{**item, "amount": format_minor(item["charge_amount_minor"], item["charge_currency"])} for item in review["items"]]
    visible = {key: value for key, value in review.items() if key != "confirmation"}
    await render_page(target, "admin_payment_provider_change_review", context={"data": {**visible, "items": items, "nonce": nonce}}, execution=execution, force_new=force_new)


@router.callback_query(F.data.startswith("admin_pay_cfg_apply:"))
async def confirm_provider_change(callback: CallbackQuery, state: FSMContext) -> None:
    if not can_manage_payments(callback.from_user.id):
        await _deny(callback)
        return
    change = (await state.get_data()).get("provider_change")
    if not change or change["nonce"] != str(callback.data).partition(":")[2]:
        await answer_page(callback, "admin_payment_invalid_configuration", show_alert=True)
        return
    execution = build_telegram_execution_context(callback)
    try:
        result = configure_stock_payment_provider(
            change["provider_id"], change["patch"], execution=execution, confirmation=change["confirmation"],
        )
    except ProviderConfigurationReviewRequired as review:
        await _show_provider_change_review(callback, state, change["provider_id"], change["patch"], review.review, execution=execution)
        await callback.answer()
        return
    except (ValueError, TypeError):
        await render_page(callback, "admin_payment_invalid_configuration", execution=execution)
        await callback.answer()
        return
    await state.clear()
    await render_page(callback, "admin_payment_provider_saved", context={"data": {"provider_id": change["provider_id"], "configured": bool(result["configured"])}}, execution=execution)
    await callback.answer()


@router.callback_query(F.data == "admin_payment_recovery")
async def admin_payment_recovery(callback: CallbackQuery) -> None:
    if not can_manage_payments(callback.from_user.id):
        await _deny(callback)
        return
    execution = build_telegram_execution_context(callback)
    await answer_page(callback, "admin_payment_recovery_started", execution=execution)
    result = await recover_payment_runtime(execution=execution)
    data = {key: int(getattr(result, key)) for key in ("finalized", "checked", "failed", "recovered_creations", "expired_orders")}
    await render_page(callback, "admin_payment_recovery", context={"data": data}, execution=execution)


@router.callback_query(F.data.startswith("admin_promos"))
async def admin_promos(callback: CallbackQuery) -> None:
    if not (can_view_payments(callback.from_user.id) or can_manage_promotions(callback.from_user.id)):
        await _deny(callback)
        return
    parts = str(callback.data or "").split(":")
    page = int(parts[1]) if len(parts) == 2 and parts[1].isdigit() else 0
    execution = build_telegram_execution_context(callback)
    rows, total = list_promo_codes(execution=execution, include_archived=True, offset=page * PAGE_SIZE, limit=PAGE_SIZE)
    data = {**_pagination(page, total), "items": [_promo_data(item) for item in rows]}
    await render_page(callback, "admin_promos", context={"data": data}, execution=execution)
    await callback.answer()


@router.callback_query(F.data.startswith("admin_promo:"))
async def admin_promo(callback: CallbackQuery) -> None:
    if not (can_view_payments(callback.from_user.id) or can_manage_promotions(callback.from_user.id)):
        await _deny(callback)
        return
    raw = str(callback.data or "").partition(":")[2]
    execution = build_telegram_execution_context(callback)
    promo = get_promo_code_admin(int(raw), execution=execution) if raw.isdigit() else None
    if promo is None:
        await answer_page(callback, "admin_promo_missing", show_alert=True)
        return
    data = _promo_data(promo)
    await render_page(callback, "admin_promo", context={"data": data}, execution=build_telegram_execution_context(callback))
    await callback.answer()


@router.callback_query(F.data == "admin_promo_create")
async def admin_promo_create(callback: CallbackQuery, state: FSMContext) -> None:
    if not can_manage_promotions(callback.from_user.id):
        await _deny(callback)
        return
    await state.set_state(AdminStates.promo_json)
    await state.update_data(promo_mode="create", promo_id=None)
    await render_page(callback, "admin_promo_create", execution=build_telegram_execution_context(callback))
    await callback.answer()


@router.callback_query(F.data.startswith("admin_promo_edit:"))
async def admin_promo_edit(callback: CallbackQuery, state: FSMContext) -> None:
    if not can_manage_promotions(callback.from_user.id):
        await _deny(callback)
        return
    raw = str(callback.data or "").partition(":")[2]
    if not raw.isdigit() or get_promo_code_admin(int(raw), execution=build_telegram_execution_context(callback)) is None:
        await answer_page(callback, "admin_promo_missing", show_alert=True)
        return
    await state.set_state(AdminStates.promo_json)
    await state.update_data(promo_mode="edit", promo_id=int(raw))
    await render_page(callback, "admin_promo_edit", execution=build_telegram_execution_context(callback))
    await callback.answer()


@router.message(AdminStates.promo_json)
async def admin_promo_json(message: Message, state: FSMContext) -> None:
    if not can_manage_promotions(message.from_user.id):
        return
    data = await state.get_data()
    execution = build_telegram_execution_context(message)
    try:
        payload = json.loads(get_message_text_for_storage(message, "plain"))
        if data.get("promo_mode") == "create":
            promo = create_promo_code(payload, execution=execution)
        else:
            promo = update_promo_code(int(data["promo_id"]), payload, execution=execution)
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
        await render_page(message, "admin_business_invalid_json", execution=execution, force_new=True)
        return
    await state.clear()
    await render_page(message, "admin_promo_saved", context={"data": {"id": int(promo["id"])}}, execution=execution, force_new=True)


@router.callback_query(F.data.startswith("admin_promo_archive:"))
async def admin_promo_archive(callback: CallbackQuery) -> None:
    if not can_manage_promotions(callback.from_user.id):
        await _deny(callback)
        return
    parts = str(callback.data or "").split(":")
    if len(parts) != 3 or not parts[1].isdigit() or parts[2] not in {"0", "1"}:
        await answer_page(callback, "admin_business_invalid_request", show_alert=True)
        return
    promo = get_promo_code_admin(int(parts[1]), execution=build_telegram_execution_context(callback))
    if promo is None:
        await answer_page(callback, "admin_promo_missing", show_alert=True)
        return
    archived = parts[2] == "1"
    execution = build_telegram_execution_context(callback)
    update_promo_code(int(promo["id"]), {"is_archived": archived, "is_active": not archived}, execution=execution, expected_version=int(promo["version"]))
    await render_page(callback, "admin_promo_archived", context={"data": {"id": int(promo["id"]), "archived": archived}}, execution=execution)
    await callback.answer()


__all__ = ["router"]
