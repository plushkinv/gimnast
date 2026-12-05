"""Administration for coupons, lapsed access, and referral campaigns."""
from __future__ import annotations

import json
from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.adapters.telegram.context import build_telegram_execution_context
from bot.adapters.telegram.page_delivery import answer_page
from bot.services.marketing import (
    configure_automatic_coupons, configure_referral_program, issue_coupon,
    issue_coupon_batch, process_lapsed_access_campaign, set_lapsed_access_campaign,
)
from bot.states.admin_states import AdminStates
from bot.utils.admin import can_manage_marketing
from bot.utils.admin_navigation import (
    history_back_callback, history_list_data, parse_history_list, remember_history_list,
)
from bot.utils.datetime_format import format_datetime_for_display
from bot.services.money import format_minor
from bot.utils.page_renderer import render_page
from bot.utils.text import get_message_text_for_storage
from bot.utils.numbers import normalize_integer
from bot.utils.user_pages import detail_pages, pagination_data
from database.requests import (
    get_lapsed_access_campaign, get_lapsed_campaign_stats, get_setting, get_user_by_telegram_id,
    get_coupon_delivery, list_coupon_deliveries, list_referral_levels, list_referral_rewards,
)

router = Router()


async def _deny(target: CallbackQuery | Message) -> None:
    if isinstance(target, CallbackQuery):
        await answer_page(target, "admin_business_denied", show_alert=True)
    else:
        await render_page(target, "admin_business_denied", force_new=True)


@router.callback_query(F.data == "admin_coupons")
@router.callback_query(F.data.startswith("admin_coupons:"))
async def admin_coupons(callback: CallbackQuery, state: FSMContext | None = None) -> None:
    if not can_manage_marketing(callback.from_user.id):
        await _deny(callback)
        return
    try:
        page, user_id = parse_history_list(callback.data)
    except ValueError:
        await answer_page(callback, "system_invalid_request", show_alert=True)
        return
    rows, total = list_coupon_deliveries(recipient_user_id=user_id, offset=page * 10, limit=10)
    counts = {}
    for status in ("issued", "reserved", "redeemed", "expired", "canceled"):
        _, counts[status] = list_coupon_deliveries(recipient_user_id=user_id, status=status, limit=1)
    navigation = history_list_data(user_id, "admin_marketing")
    await remember_history_list(state, "coupons", user_id, f"admin_coupons:{page}{navigation['user_suffix']}")
    await render_page(callback, "admin_coupons", context={"data": {
        **navigation,
        "total": total, "counts": counts, "auto_enabled": get_setting("auto_coupon_enabled", "0") == "1",
        **pagination_data(page, total, 10),
        "items": [{key: row[key] for key in ("delivery_id", "code", "status")} for row in rows]}})
    await callback.answer()


@router.callback_query(F.data.startswith("admin_coupon:"))
async def admin_coupon_detail(callback: CallbackQuery, state: FSMContext | None = None) -> None:
    if not can_manage_marketing(callback.from_user.id):
        await _deny(callback)
        return
    delivery_id, _, raw_page = str(callback.data).partition(":")[2].partition(":")
    delivery = get_coupon_delivery(delivery_id)
    if delivery is None:
        await answer_page(callback, "action_unavailable", show_alert=True)
        return
    fields = ("code", "status", "recipient_user_id", "source_type", "source_key", "source_order_id",
              "issued_at", "expires_at", "reserved_order_id", "reserved_at", "redeemed_order_id", "redeemed_at")
    data = detail_pages([
        {"label": key, "field": {key: True}, "value": delivery[key]} for key in fields if delivery.get(key) is not None
    ], int(raw_page) if raw_page.isdigit() else 0)
    await render_page(callback, "admin_coupon", context={"data": {
        **data, "delivery_id": delivery_id,
        "back_callback": await history_back_callback(state, "coupons", delivery.get("recipient_user_id"), "admin_coupons"),
        "orders": [{"id": order_id} for order_id in dict.fromkeys(
            delivery.get(key) for key in ("source_order_id", "reserved_order_id", "redeemed_order_id")
        ) if order_id is not None],
    }})
    await callback.answer()


@router.callback_query(F.data == "admin_coupon_issue")
async def admin_coupon_issue(callback: CallbackQuery, state: FSMContext) -> None:
    if not can_manage_marketing(callback.from_user.id):
        await _deny(callback)
        return
    await state.set_state(AdminStates.coupon_json)
    await state.update_data(coupon_mode="issue")
    await render_page(callback, "admin_coupon_issue")
    await callback.answer()


@router.callback_query(F.data == "admin_coupon_auto")
async def admin_coupon_auto(callback: CallbackQuery, state: FSMContext) -> None:
    if not can_manage_marketing(callback.from_user.id):
        await _deny(callback)
        return
    await state.set_state(AdminStates.coupon_json)
    await state.update_data(coupon_mode="automatic")
    current = {
        "enabled": get_setting("auto_coupon_enabled", "0") == "1",
        "discount_percent": int(get_setting("auto_coupon_discount_percent", "10") or 10),
        "lifetime_seconds": int(get_setting("auto_coupon_lifetime_seconds", "2592000") or 2592000),
    }
    await render_page(callback, "admin_coupon_auto", context={"data": {"configuration": json.dumps(current, ensure_ascii=False, indent=2)}})
    await callback.answer()


@router.message(AdminStates.coupon_json)
async def admin_coupon_json(message: Message, state: FSMContext) -> None:
    if not can_manage_marketing(message.from_user.id):
        await _deny(message)
        return
    try:
        payload = json.loads(get_message_text_for_storage(message, "plain"))
        if not isinstance(payload, dict):
            raise TypeError("JSON must be an object")
        data = await state.get_data()
        if data.get("coupon_mode") == "automatic":
            configure_automatic_coupons(payload, execution=build_telegram_execution_context(message))
            result_data = {"automatic": True}
        else:
            allowed = {"recipient_telegram_ids", "batch_key", "discount_percent", "lifetime_seconds", "scope_type", "scope_id", "source_key", "code"}
            if set(payload) - allowed:
                raise ValueError("coupon issue fields are invalid")
            recipients = payload.get("recipient_telegram_ids")
            if not isinstance(recipients, list) or not recipients:
                raise TypeError("recipient_telegram_ids must be a non-empty list")
            normalized = list(dict.fromkeys(normalize_integer(value, field="recipient_telegram_id") for value in recipients))
            if any(not 0 < value < 2**53 for value in normalized):
                raise ValueError("recipient Telegram identity is outside limits")
            recipients = [get_user_by_telegram_id(value) for value in normalized]
            if any(recipient is None for recipient in recipients):
                raise KeyError("coupon recipient not found")
            recipient_ids = [int(recipient["id"]) for recipient in recipients]
            common = {
                "discount_percent": payload["discount_percent"], "lifetime_seconds": payload.get("lifetime_seconds"),
                "scope_type": str(payload.get("scope_type") or "global"), "scope_id": payload.get("scope_id"),
            }
            if len(normalized) == 1:
                delivery, created = await issue_coupon(
                    execution=build_telegram_execution_context(message), recipient_user_id=recipient_ids[0],
                    source_type="manual", source_key=payload.get("source_key"), code=payload.get("code"), **common)
                result_data = {"single": True, "code": delivery["code"], "created": created}
            else:
                deliveries = await issue_coupon_batch(recipient_ids, execution=build_telegram_execution_context(message),
                                                 batch_key=str(payload.get("batch_key") or ""), **common)
                result_data = {"batch": True, "count": len(deliveries)}
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
        await render_page(message, "admin_coupon_save_failed", force_new=True)
        return
    await state.set_state(AdminStates.admin_menu)
    await render_page(message, "admin_coupon_saved", context={"data": result_data}, force_new=True)


@router.callback_query(F.data == "admin_lapsed_access")
async def admin_lapsed_access(callback: CallbackQuery) -> None:
    if not can_manage_marketing(callback.from_user.id):
        await _deny(callback)
        return
    stats = get_lapsed_campaign_stats()
    completed = sum(row["count"] for row in stats["occurrences"] if row["status"] in {"delivered", "skipped"})
    campaign = stats["campaign"]
    await render_page(callback, "admin_lapsed_access", context={"data": {
        "enabled": bool(campaign["enabled"]), "pending": stats["pending"], "scope_key": campaign["scope_key"],
        "completed_occurrences": completed, "total_occurrences": sum(row["count"] for row in stats["occurrences"]),
        "configuration": json.dumps(campaign, ensure_ascii=False, indent=2)}})
    await callback.answer()


@router.callback_query(F.data == "admin_lapsed_edit")
async def admin_lapsed_edit(callback: CallbackQuery, state: FSMContext) -> None:
    if not can_manage_marketing(callback.from_user.id):
        await _deny(callback)
        return
    await state.set_state(AdminStates.lapsed_campaign_json)
    await render_page(callback, "admin_lapsed_edit", context={"data": {
        "configuration": json.dumps(get_lapsed_access_campaign(), ensure_ascii=False, indent=2)}})
    await callback.answer()


@router.message(AdminStates.lapsed_campaign_json)
async def admin_lapsed_json(message: Message, state: FSMContext) -> None:
    if not can_manage_marketing(message.from_user.id):
        await _deny(message)
        return
    try:
        campaign = set_lapsed_access_campaign(json.loads(get_message_text_for_storage(message, "plain")),
                                               execution=build_telegram_execution_context(message))
    except (TypeError, ValueError, json.JSONDecodeError):
        await render_page(message, "admin_lapsed_save_failed", force_new=True)
        return
    await state.set_state(AdminStates.admin_menu)
    await render_page(message, "admin_lapsed_saved", context={"data": {"enabled": bool(campaign["enabled"])}}, force_new=True)


@router.callback_query(F.data == "admin_lapsed_run")
async def admin_lapsed_run(callback: CallbackQuery) -> None:
    if not can_manage_marketing(callback.from_user.id):
        await _deny(callback)
        return
    result = process_lapsed_access_campaign(limit=100, execution=build_telegram_execution_context(callback))
    await answer_page(callback, "admin_lapsed_result", context={"data": {
        key: result[key] for key in ("examined", "queued", "pending")}}, show_alert=True)


@router.callback_query(F.data.startswith("admin_referral_rewards:"))
async def admin_referral_rewards(callback: CallbackQuery, state: FSMContext | None = None) -> None:
    if not can_manage_marketing(callback.from_user.id):
        await _deny(callback)
        return
    try:
        page, user_id = parse_history_list(callback.data)
    except ValueError:
        await answer_page(callback, "system_invalid_request", show_alert=True)
        return
    rows, total = list_referral_rewards(beneficiary_user_id=user_id, offset=page * 5, limit=5)
    execution = build_telegram_execution_context(callback)
    items = [{
        **row, "amount": (format_minor(int(row["reward_amount_minor"]), row["currency"])
                          if row["reward_amount_minor"] is not None else ""),
        "created_at": format_datetime_for_display(row["created_at"], timezone_name=execution.timezone),
    } for row in rows]
    await render_page(callback, "admin_referral_rewards", execution=execution, context={"data": {
        **history_list_data(user_id, "admin_referrals"), **pagination_data(page, total, 5),
        "items": items, "total": total,
    }})
    await callback.answer()


@router.callback_query(F.data == "admin_referrals")
async def admin_referrals(callback: CallbackQuery) -> None:
    if not can_manage_marketing(callback.from_user.id):
        await _deny(callback)
        return
    await render_page(callback, "admin_referrals", context={"data": {
        "enabled": get_setting("referral_program_enabled", "0") == "1",
        "levels": [{"level": row["level"], "enabled": bool(row["is_enabled"]), "reward_type": row["reward_type"]}
                   for row in list_referral_levels()]}})
    await callback.answer()


@router.callback_query(F.data == "admin_referrals_edit")
async def admin_referrals_edit(callback: CallbackQuery, state: FSMContext) -> None:
    if not can_manage_marketing(callback.from_user.id):
        await _deny(callback)
        return
    levels = []
    for row in list_referral_levels():
        levels.append({
            "level": int(row["level"]), "is_enabled": bool(row["is_enabled"]), "reward_type": row["reward_type"],
            "coefficient_bps": int(row["coefficient_bps"]), "fixed_amount_minor": row["fixed_amount_minor"],
            "coupon_discount_percent": row["coupon_discount_percent"], "coupon_lifetime_seconds": row["coupon_lifetime_seconds"],
            "access_scope_key": row["access_scope_key"], "access_duration_seconds": row["access_duration_seconds"],
            "access_uses": row["access_uses"], "extension_policy_key": row["extension_policy_key"],
            "notify_recipient": bool(row["notify_recipient"]), "configuration": json.loads(row["configuration_json"]),
        })
    payload = {"program_enabled": get_setting("referral_program_enabled", "0") == "1", "levels": levels}
    await state.set_state(AdminStates.referral_program_json)
    await render_page(callback, "admin_referrals_edit", context={"data": {"configuration": json.dumps(payload, ensure_ascii=False, indent=2)}})
    await callback.answer()


@router.message(AdminStates.referral_program_json)
async def admin_referral_json(message: Message, state: FSMContext) -> None:
    if not can_manage_marketing(message.from_user.id):
        await _deny(message)
        return
    try:
        payload = json.loads(get_message_text_for_storage(message, "plain"))
        if not isinstance(payload, dict) or set(payload) != {"program_enabled", "levels"}:
            raise ValueError("referral program fields are invalid")
        configure_referral_program(execution=build_telegram_execution_context(message),
                                    enabled=payload["program_enabled"], levels=payload["levels"])
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
        await render_page(message, "admin_referrals_save_failed", force_new=True)
        return
    await state.set_state(AdminStates.admin_menu)
    await render_page(message, "admin_referrals_saved", force_new=True)


__all__ = ["router"]
