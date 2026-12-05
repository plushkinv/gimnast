"""Administrator flow for platform users and basic access state."""

from __future__ import annotations

import math

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.adapters.telegram.context import build_telegram_execution_context
from bot.adapters.telegram.page_delivery import answer_page
from bot.utils.page_renderer import render_page
from bot.states.admin_states import AdminStates
from bot.services.authorization import (
    effective_permissions,
    role_catalog,
    set_role,
    set_account_banned,
    user_role_snapshot,
)
from bot.services.telegram_resources import resource_list
from bot.services.money import format_minor
from bot.utils.admin import (
    can_assign_owner,
    can_manage_roles,
    can_manage_users,
    can_view_resources,
    can_view_roles,
    can_view_users as is_admin,
    can_view_orders,
    can_view_payments,
)
from bot.utils.datetime_format import format_datetime_for_display
from bot.utils.text import get_message_text_for_storage
from database.requests import (
    get_all_users_paginated,
    get_user_by_id,
    get_user_by_telegram_id,
    get_user_by_username,
    get_users_stats,
)

router = Router()
PAGE_SIZE = 20
USER_FILTER_KEYS = frozenset({"all", "available", "banned", "bot_blocked"})


def _user_data(user: dict, *, timezone_name: str | None = None) -> dict:
    name = " ".join(str(part) for part in (user.get("first_name"), user.get("last_name")) if part)
    return {
        "user_id": int(user["id"]),
        "telegram_id": user.get("telegram_id"),
        "username": str(user.get("username") or ""),
        "short_username": str(user.get("username") or "")[:55],
        "name": name, "short_name": name[:55],
        "is_banned": bool(user.get("is_banned")),
        "is_bot_blocked": bool(user.get("is_bot_blocked")),
        "has_roles": "roles" in user,
        "roles": [{"name": str(role.get("display_name") or role["role_key"])} for role in user.get("roles", [])],
        "has_resources": "managed_resource_count" in user,
        "managed_resource_count": int(user.get("managed_resource_count") or 0),
        "has_orders": "order_count" in user,
        "order_count": int(user.get("order_count") or 0),
        "has_balances": "balances" in user,
        "balances": [{"amount": format_minor(int(row["balance_minor"]), row["currency"])} for row in user.get("balances", [])],
        "created_at": format_datetime_for_display(user.get("created_at"), fallback="", timezone_name=timezone_name),
    }


async def _show_user(target: Message | CallbackQuery, account_id: int) -> bool:
    user = get_user_by_id(account_id)
    if not user:
        if isinstance(target, CallbackQuery):
            await answer_page(target, "admin_user_not_found", show_alert=True)
        else:
            await render_page(target, "admin_user_not_found", force_new=True, execution=build_telegram_execution_context(target))
        return False
    actor_id = int(target.from_user.id)
    execution = build_telegram_execution_context(target)
    actor_can_view_roles = can_view_roles(actor_id)
    actor_can_view_resources = can_view_resources(actor_id)
    if actor_can_view_roles:
        user["roles"] = user_role_snapshot(account_id)
    managed_resource_count = 0
    if actor_can_view_resources:
        _, managed_resource_count = resource_list(
            status="active",
            owner_user_id=int(user["id"]),
        )
        user["managed_resource_count"] = managed_resource_count
    if can_view_orders(actor_id):
        from database.requests import list_order_records

        _orders, user["order_count"] = list_order_records(
            user_id=int(user["id"]), limit=1
        )
    if can_view_payments(actor_id):
        from database.requests import get_user_balances_record

        user["balances"] = get_user_balances_record(int(user["id"]))
    await render_page(
        target, "admin_user", context={"data": {
            **_user_data(user, timezone_name=execution.timezone),
        }},
        force_new=not isinstance(target, CallbackQuery),
        execution=execution,
    )
    if isinstance(target, CallbackQuery):
        await target.answer()
    return True


@router.callback_query(F.data == "admin_users")
async def show_users_menu(callback: CallbackQuery, state: FSMContext) -> None:
    if not is_admin(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return
    await state.set_state(AdminStates.users_menu)
    stats = get_users_stats()
    await render_page(callback, "admin_users", context={"data": {"stats": stats}}, execution=build_telegram_execution_context(callback))
    await callback.answer()


@router.callback_query(F.data.startswith("admin_users_filter:"))
async def show_users_list(callback: CallbackQuery, state: FSMContext) -> None:
    if not is_admin(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return
    try:
        _, filter_key, raw_page = callback.data.split(":", 2)
        page = max(int(raw_page), 1)
    except (AttributeError, TypeError, ValueError):
        await answer_page(callback, "system_invalid_request", show_alert=True)
        return
    if filter_key not in USER_FILTER_KEYS:
        await answer_page(callback, "admin_users_filter_invalid", show_alert=True)
        return
    users, total = get_all_users_paginated(
        offset=(page - 1) * PAGE_SIZE,
        limit=PAGE_SIZE,
        filter_type=filter_key,
    )
    total_pages = max(math.ceil(total / PAGE_SIZE), 1)
    if page > total_pages:
        page = total_pages
        users, total = get_all_users_paginated(
            offset=(page - 1) * PAGE_SIZE, limit=PAGE_SIZE, filter_type=filter_key,
        )
    await state.set_state(AdminStates.users_list)
    await render_page(callback, "admin_users_list", context={"data": {
        "users": [_user_data(user) for user in users],
        "total": total, "page": page, "total_pages": total_pages,
        "filter_key": filter_key, **{f"filter_{key}": filter_key == key for key in USER_FILTER_KEYS},
        "previous_page": page - 1 if page > 1 else None,
        "next_page": page + 1 if page < total_pages else None,
    }}, execution=build_telegram_execution_context(callback))
    await callback.answer()


@router.callback_query(F.data == "admin_user_search")
async def start_user_search(callback: CallbackQuery, state: FSMContext) -> None:
    if not is_admin(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return
    await state.set_state(AdminStates.waiting_user_id)
    await render_page(callback, "admin_user_search", execution=build_telegram_execution_context(callback))
    await callback.answer()


@router.message(AdminStates.waiting_user_id, ~F.text.startswith("/"))
async def process_user_search(message: Message, state: FSMContext) -> None:
    if not message.from_user or not is_admin(message.from_user.id):
        return
    query = get_message_text_for_storage(message, "plain").strip()
    account_key = query.partition(":")[2] if query.startswith("id:") else ""
    user = (
        get_user_by_id(int(account_key)) if account_key.isdigit()
        else get_user_by_telegram_id(int(query)) if query.isdigit()
        else get_user_by_username(query)
    )
    if not user:
        await render_page(message, "admin_user_search_empty", force_new=True, execution=build_telegram_execution_context(message))
        return
    await state.set_state(AdminStates.user_view)
    await _show_user(message, int(user["id"]))


@router.callback_query(F.data.startswith("admin_account_view:"))
async def show_user_card(callback: CallbackQuery, state: FSMContext) -> None:
    if not is_admin(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return
    try:
        account_id = int(callback.data.split(":", 1)[1])
    except (AttributeError, TypeError, ValueError):
        await answer_page(callback, "admin_user_invalid", show_alert=True)
        return
    await state.set_state(AdminStates.user_view)
    await _show_user(callback, account_id)


@router.callback_query(F.data.startswith("admin_account_ban_confirm:"))
async def confirm_user_ban(callback: CallbackQuery) -> None:
    if not can_manage_users(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return
    try:
        account_id = int(callback.data.split(":", 1)[1])
    except (AttributeError, TypeError, ValueError):
        await answer_page(callback, "admin_user_invalid", show_alert=True)
        return
    user = get_user_by_id(account_id)
    if not user:
        await answer_page(callback, "admin_user_not_found", show_alert=True)
        return
    await render_page(callback, "admin_user_ban_confirm", context={"data": {
        "user_id": account_id, "is_banned": bool(user.get("is_banned")),
        "next_banned": int(not user.get("is_banned")),
    }}, execution=build_telegram_execution_context(callback))
    await callback.answer()


@router.callback_query(F.data.startswith("admin_account_ban_apply:"))
async def apply_user_ban(callback: CallbackQuery) -> None:
    if not can_manage_users(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return
    try:
        parts = callback.data.split(":")
        if len(parts) != 3 or parts[2] not in {"0", "1"}:
            raise ValueError("invalid ban state")
        account_id = int(parts[1])
        banned = parts[2] == "1"
    except (AttributeError, TypeError, ValueError):
        await answer_page(callback, "admin_user_invalid", show_alert=True)
        return
    if set_account_banned(
        actor_id=build_telegram_execution_context(callback).actor_id,
        target_actor_id=account_id, banned=banned,
    ) is None:
        await answer_page(callback, "admin_user_not_found", show_alert=True)
        return
    await _show_user(callback, account_id)


async def _show_user_roles(
    callback: CallbackQuery,
    account_id: int,
    *,
    answer: bool = True,
) -> None:
    if not can_view_roles(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return
    user = get_user_by_id(account_id)
    if not user:
        await answer_page(callback, "admin_user_not_found", show_alert=True)
        return
    assigned = user_role_snapshot(account_id)
    assigned_keys = {str(item["role_key"]) for item in assigned}
    can_manage = can_manage_roles(callback.from_user.id)
    can_assign = can_assign_owner(callback.from_user.id)
    roles = [{
        "role_key": str(role["role_key"]), "name": str(role["display_name"]),
        "assigned": str(role["role_key"]) in assigned_keys,
        "next_assigned": int(str(role["role_key"]) not in assigned_keys),
        "can_change": can_manage and role["role_key"] != "user" and (
            can_assign or (
                role["role_key"] != "owner"
                and "core.roles.assign_owner" not in role.get("permission_keys", ())
            )
        ),
    } for role in role_catalog()]
    await render_page(callback, "admin_user_roles", context={"data": {
        "user_id": account_id, "roles": roles,
        "assigned_roles": [{"name": str(role.get("display_name") or role["role_key"])} for role in assigned],
        "permissions": [{"key": key} for key in effective_permissions(account_id)],
    }}, execution=build_telegram_execution_context(callback))
    if answer:
        await callback.answer()


@router.callback_query(F.data.startswith("admin_account_roles:"))
async def show_user_roles(callback: CallbackQuery) -> None:
    try:
        account_id = int(callback.data.split(":", 1)[1])
    except (AttributeError, TypeError, ValueError):
        await answer_page(callback, "admin_user_invalid", show_alert=True)
        return
    await _show_user_roles(callback, account_id)


@router.callback_query(F.data.startswith("admin_account_role_toggle:"))
async def toggle_user_role(callback: CallbackQuery) -> None:
    try:
        _, account_raw, role_key, assigned_raw = callback.data.split(":", 3)
        account_id = int(account_raw)
        if assigned_raw not in {"0", "1"}:
            raise ValueError("invalid role assignment selector")
        assigned = assigned_raw == "1"
        set_role(
            execution=build_telegram_execution_context(callback),
            target_actor_id=account_id,
            role_key=role_key,
            assigned=assigned,
        )
    except PermissionError:
        await answer_page(callback, "system_access_denied", show_alert=True)
        return
    except (AttributeError, TypeError, ValueError) as exc:
        pages = {
            "unknown built-in role or user": "admin_role_unknown",
            "unknown role": "admin_role_unknown",
            "unknown account": "admin_role_unknown",
            "unknown custom role": "admin_role_unknown",
            "the ordinary user role cannot be revoked": "admin_role_user_required",
            "an owner cannot revoke their own owner role": "admin_role_owner_self",
            "the installation must retain at least one owner": "admin_role_owner_required",
        }
        await answer_page(callback, pages.get(str(exc), "system_invalid_request"), show_alert=True)
        return
    await _show_user_roles(callback, account_id)
