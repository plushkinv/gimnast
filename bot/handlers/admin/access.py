"""Account access and quota actions with database-backed administration pages."""
from __future__ import annotations

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery

from bot.adapters.telegram.context import build_telegram_execution_context
from bot.adapters.telegram.page_delivery import answer_page
from bot.services.access import (
    compensate_quota, get_access_admin, get_quota_admin, list_accesses_admin,
    list_quota_operations_admin, list_quotas_admin, revoke_access,
)
from bot.utils.admin import can_manage_access, can_view_access
from bot.utils.admin_navigation import (
    history_back_callback, history_list_data, parse_history_list, remember_history_list,
)
from bot.utils.datetime_format import format_datetime_for_display
from bot.utils.page_renderer import render_page
from bot.utils.user_pages import pagination_data


router = Router()
PAGE_SIZE = 10


async def _deny(callback: CallbackQuery) -> None:
    await answer_page(callback, "admin_business_denied", show_alert=True)


def _pagination(page: int, total: int) -> dict:
    return {"total": total, "has_previous": page > 0, "has_next": (page + 1) * PAGE_SIZE < total,
            "previous_page": max(page - 1, 0), "next_page": page + 1}


def _access_data(record: dict, *, timezone_name: str) -> dict:
    return {key: record.get(key) for key in ("id", "grant_id", "user_id", "scope_key", "remaining_uses", "quota_count")} | {
        "state": {str(record["state"]): True},
        "starts_at": format_datetime_for_display(record.get("starts_at"), fallback="", timezone_name=timezone_name),
        "expires_at": format_datetime_for_display(record.get("expires_at"), fallback="", timezone_name=timezone_name),
        "has_expiry": record.get("expires_at") is not None,
        "has_use_limit": record.get("remaining_uses") is not None,
    }


def _quota_data(record: dict, *, timezone_name: str) -> dict:
    return {key: record.get(key) for key in ("id", "quota_id", "user_id", "feature_key", "remaining", "quota_limit", "used")} | {
        "state": {str(record["state"]): True},
        "reset_at": format_datetime_for_display(record.get("reset_at"), fallback="", timezone_name=timezone_name),
        "has_reset": record.get("reset_at") is not None,
    }


@router.callback_query(F.data == "admin_access")
async def admin_access(callback: CallbackQuery) -> None:
    if not can_view_access(callback.from_user.id):
        await _deny(callback)
        return
    execution = build_telegram_execution_context(callback)
    _, grant_total = list_accesses_admin(execution=execution, limit=1)
    _, quota_total = list_quotas_admin(execution=execution, limit=1)
    await render_page(callback, "admin_access", context={"data": {"grant_total": grant_total, "quota_total": quota_total}}, execution=execution)
    await callback.answer()


@router.callback_query(F.data.startswith("admin_access_grants:"))
async def admin_access_grants(callback: CallbackQuery, state: FSMContext | None = None) -> None:
    if not can_view_access(callback.from_user.id):
        await _deny(callback)
        return
    try:
        page, user_id = parse_history_list(callback.data)
    except ValueError:
        await answer_page(callback, "system_invalid_request", show_alert=True)
        return
    execution = build_telegram_execution_context(callback)
    rows, total = list_accesses_admin(execution=execution, user_id=user_id, offset=page * PAGE_SIZE, limit=PAGE_SIZE)
    data = {**_pagination(page, total), **history_list_data(user_id, "admin_access"), "items": [_access_data(row, timezone_name=execution.timezone) for row in rows]}
    await remember_history_list(state, "accesses", user_id, f"admin_access_grants:{page}{data['user_suffix']}")
    await render_page(callback, "admin_access_grants", context={"data": data}, execution=execution)
    await callback.answer()


@router.callback_query(F.data.startswith("admin_access_grant:"))
async def admin_access_grant(callback: CallbackQuery, state: FSMContext | None = None) -> None:
    if not can_view_access(callback.from_user.id):
        await _deny(callback)
        return
    raw = str(callback.data or "").partition(":")[2]
    execution = build_telegram_execution_context(callback)
    access = get_access_admin(execution=execution, access_id=int(raw)) if raw.isdigit() else None
    if access is None:
        await answer_page(callback, "admin_access_missing", show_alert=True)
        return
    data = _access_data(access, timezone_name=execution.timezone)
    data["back_callback"] = await history_back_callback(state, "accesses", int(access["user_id"]), "admin_access_grants:0")
    data["can_revoke"] = access["state"] in {"scheduled", "active"}
    await render_page(callback, "admin_access_grant", context={"data": data}, execution=execution)
    await callback.answer()


@router.callback_query(F.data.startswith("admin_access_revoke_confirm:"))
async def admin_access_revoke_confirm(callback: CallbackQuery) -> None:
    if not can_manage_access(callback.from_user.id):
        await _deny(callback)
        return
    raw = str(callback.data or "").rsplit(":", 1)[-1]
    execution = build_telegram_execution_context(callback)
    if not raw.isdigit() or get_access_admin(execution=execution, access_id=int(raw)) is None:
        await answer_page(callback, "admin_access_missing", show_alert=True)
        return
    await render_page(callback, "admin_access_revoke_confirm", context={"data": {"id": int(raw)}}, execution=execution)
    await callback.answer()


@router.callback_query(F.data.startswith("admin_access_revoke:"))
async def admin_access_revoke(callback: CallbackQuery) -> None:
    if not can_manage_access(callback.from_user.id):
        await _deny(callback)
        return
    raw = str(callback.data or "").rsplit(":", 1)[-1]
    execution = build_telegram_execution_context(callback)
    record = get_access_admin(execution=execution, access_id=int(raw)) if raw.isdigit() else None
    if record is None:
        await answer_page(callback, "admin_access_missing", show_alert=True)
        return
    try:
        access, _ = revoke_access(
            execution=execution, recipient_id=int(record["user_id"]), grant_id=str(record["grant_id"]),
            idempotency_key=f"admin:{int(callback.from_user.id)}:revoke:{record['grant_id']}",
            correlation_id=f"access:{record['grant_id']}",
        )
    except (KeyError, ValueError):
        await answer_page(callback, "admin_access_revoke_denied", show_alert=True)
        return
    await answer_page(callback, "admin_access_revoke_notice")
    await render_page(callback, "admin_access_revoked", context={"data": _access_data(access, timezone_name=execution.timezone)}, execution=execution)


@router.callback_query(F.data.startswith("admin_access_quotas:"))
async def admin_access_quotas(callback: CallbackQuery, state: FSMContext | None = None) -> None:
    if not can_view_access(callback.from_user.id):
        await _deny(callback)
        return
    try:
        page, user_id = parse_history_list(callback.data)
    except ValueError:
        await answer_page(callback, "system_invalid_request", show_alert=True)
        return
    execution = build_telegram_execution_context(callback)
    rows, total = list_quotas_admin(execution=execution, user_id=user_id, offset=page * PAGE_SIZE, limit=PAGE_SIZE)
    data = {**_pagination(page, total), **history_list_data(user_id, "admin_access"), "items": [_quota_data(row, timezone_name=execution.timezone) for row in rows]}
    await remember_history_list(state, "quotas", user_id, f"admin_access_quotas:{page}{data['user_suffix']}")
    await render_page(callback, "admin_access_quotas", context={"data": data}, execution=execution)
    await callback.answer()


@router.callback_query(F.data.startswith("admin_access_quota:"))
async def admin_access_quota(callback: CallbackQuery, state: FSMContext | None = None) -> None:
    if not can_view_access(callback.from_user.id):
        await _deny(callback)
        return
    raw, _, raw_page = str(callback.data or "").partition(":")[2].partition(":")
    page = int(raw_page) if raw_page.isdigit() else 0
    execution = build_telegram_execution_context(callback)
    quota = get_quota_admin(execution=execution, quota_record_id=int(raw)) if raw.isdigit() else None
    if quota is None:
        await answer_page(callback, "admin_quota_missing", show_alert=True)
        return
    operations, total = list_quota_operations_admin(
        execution=execution, quota_record_id=int(quota["id"]), offset=page * 5, limit=5)
    compensations = [
        {"operation_id": item["operation_id"], "amount": int(item["amount"]), "short_id": str(item["operation_id"])[:8]}
        for item in operations
        if item["operation_type"] == "consume" and not item.get("is_compensated")
    ]
    data = {**_quota_data(quota, timezone_name=execution.timezone), "total": total,
            "back_callback": await history_back_callback(state, "quotas", int(quota["user_id"]), "admin_access_quotas:0"),
            **pagination_data(page, total, 5), "compensations": compensations,
            "operations": [{key: item[key] for key in ("operation_id", "operation_type", "amount", "created_at")}
                           for item in operations]}
    await render_page(callback, "admin_access_quota", context={"data": data}, execution=execution)
    await callback.answer()


@router.callback_query(F.data.startswith("admin_quota_compensate_confirm:"))
async def admin_quota_compensate_confirm(callback: CallbackQuery) -> None:
    if not can_manage_access(callback.from_user.id):
        await _deny(callback)
        return
    operation_id = str(callback.data or "").rsplit(":", 1)[-1]
    await render_page(callback, "admin_quota_compensate_confirm", context={"data": {"operation_id": operation_id}}, execution=build_telegram_execution_context(callback))
    await callback.answer()


@router.callback_query(F.data.startswith("admin_quota_compensate:"))
async def admin_quota_compensate(callback: CallbackQuery) -> None:
    if not can_manage_access(callback.from_user.id):
        await _deny(callback)
        return
    operation_id = str(callback.data or "").rsplit(":", 1)[-1]
    execution = build_telegram_execution_context(callback)
    try:
        result = compensate_quota(operation_id, idempotency_key=f"admin:{int(callback.from_user.id)}:compensate:{operation_id}", execution=execution)
    except (KeyError, ValueError):
        await answer_page(callback, "admin_quota_compensation_denied", show_alert=True)
        return
    await answer_page(callback, "admin_quota_compensated_notice")
    await render_page(callback, "admin_quota_compensated", context={"data": _quota_data(result.quota, timezone_name=execution.timezone)}, execution=execution)


__all__ = ["router"]
