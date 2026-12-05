"""Telegram administrator entry points for account-owned support threads."""

import logging

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.adapters.telegram.context import build_telegram_execution_context
from bot.adapters.telegram.page_delivery import answer_page
from database.requests import get_order_record, get_user_by_id, mark_user_bot_blocked
from bot.adapters.telegram.support import (
    cleanup_claimed_admin_notifications, extract_support_payload,
    support_page_data,
)
from bot.services.support import (
    SupportContent, claim_support_thread, create_support_thread, get_support_thread,
    record_support_message, release_support_thread_assignment,
    get_support_thread_claim_status,
)
from bot.states.admin_states import AdminStates
from bot.utils.admin import can_manage_support as is_admin
from bot.utils.delivery import is_bot_blocked_error
from bot.utils.page_renderer import render_page

logger = logging.getLogger(__name__)
router = Router()


def _navigation(data: dict) -> dict:
    order_id = data.get("support_order_id")
    user_id = data.get("support_user_id")
    return {"order_id": order_id, "user_id": user_id,
            "back_to_order": data.get("support_mode") == "new" and order_id is not None,
            "back_to_account": data.get("support_mode") == "new" and order_id is None and user_id is not None}


@router.callback_query(F.data.startswith("admin_support_account:"))
async def admin_support_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await answer_page(callback, "admin_support_denied", show_alert=True)
        return
    try:
        parts = str(callback.data or "").split(":")
        user_id = int(parts[1])
        order_id = int(parts[2]) if len(parts) == 3 else None
    except (TypeError, ValueError, IndexError):
        await answer_page(callback, "admin_support_invalid_user", show_alert=True)
        return
    user = get_user_by_id(user_id)
    if not user:
        await answer_page(callback, "admin_support_user_missing", show_alert=True)
        return
    order = get_order_record(order_id=order_id) if order_id is not None else None
    if order_id is not None and (order is None or int(order["user_id"]) != int(user["id"])):
        await answer_page(callback, "admin_support_order_mismatch", show_alert=True)
        return
    state_data = {"support_mode": "new", "support_user_id": int(user["id"]), "support_order_id": order_id}
    await state.set_state(AdminStates.support_waiting_message)
    await state.update_data(**state_data)
    await render_page(callback, "admin_support_compose", context={"data": {
        **support_page_data(user), **_navigation(state_data),
        "order_public_id": order.get("public_order_id") if order else None,
    }})
    await callback.answer()


@router.callback_query(F.data.startswith("admin_support_reply:"))
async def admin_support_reply(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await answer_page(callback, "admin_support_denied", show_alert=True)
        return
    try:
        thread_id = int(callback.data.split(":", 1)[1])
    except (TypeError, ValueError, IndexError):
        await answer_page(callback, "admin_support_invalid_thread", show_alert=True)
        return
    execution = build_telegram_execution_context(callback)
    thread = get_support_thread(execution, thread_id)
    if not thread:
        await answer_page(callback, "admin_support_thread_missing", show_alert=True)
        return
    if get_support_thread_claim_status(execution, thread_id) == "assigned_other":
        await answer_page(callback, "admin_support_claimed", show_alert=True)
        return
    user = get_user_by_id(int(thread["user_id"]))
    if not user:
        await answer_page(callback, "admin_support_user_missing", show_alert=True)
        return
    state_data = {"support_mode": "reply", "support_thread_id": thread_id,
                  "support_user_id": int(thread["user_id"]), "support_order_id": None}
    await state.set_state(AdminStates.support_waiting_message)
    await state.update_data(**state_data)
    await render_page(callback, "admin_support_compose", context={"data": {
        **support_page_data(user, thread=thread), **_navigation(state_data), "is_reply": True,
    }})
    await callback.answer()


@router.message(AdminStates.support_waiting_message, ~F.text.startswith("/"))
async def process_admin_support_message(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    execution = build_telegram_execution_context(message)
    admin_id = execution.actor_id
    payload = await extract_support_payload(message, execution)
    data = await state.get_data()
    if not payload:
        await render_page(message, "admin_support_unsupported", context={"data": _navigation(data)}, force_new=True)
        return
    mode = data.get("support_mode")
    newly_claimed = False
    thread = None
    if mode == "new":
        user_id = data.get("support_user_id")
        user = get_user_by_id(int(user_id or 0))
        if not user:
            await render_page(message, "admin_support_user_missing", force_new=True)
            await state.clear()
            return
        thread = create_support_thread(execution, user_id=int(user_id),
                                       order_id=(int(data["support_order_id"]) if data.get("support_order_id") else None),
                                       content=SupportContent(**payload))
        if not thread:
            await render_page(message, "admin_support_create_failed", force_new=True)
            await state.clear()
            return
    elif mode == "reply":
        thread_id = int(data.get("support_thread_id") or 0)
        thread = get_support_thread(execution, thread_id)
        if not thread:
            await render_page(message, "admin_support_thread_missing", force_new=True)
            await state.clear()
            return
        claim_status = claim_support_thread(execution, thread_id)
        if claim_status == "claimed":
            newly_claimed = True
        elif claim_status in {"assigned_other", "not_found"}:
            await render_page(message, "admin_support_claimed" if claim_status == "assigned_other" else "admin_support_thread_missing", force_new=True)
            await state.clear()
            return
        thread = get_support_thread(execution, thread_id)
    else:
        await render_page(message, "admin_support_state_invalid", force_new=True)
        await state.clear()
        return
    if mode == 'reply':
        record_support_message(execution, int(thread['id']), SupportContent(**payload), as_admin=True)
    if newly_claimed:
        await cleanup_claimed_admin_notifications(message.bot, thread_id=int(thread["id"]), claimed_admin_id=admin_id)
    await state.clear()
    await render_page(message, "admin_support_sent", force_new=True)
