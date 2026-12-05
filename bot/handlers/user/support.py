"""Database-backed user support flow."""
from __future__ import annotations

import logging

from bot.adapters.telegram.context import build_telegram_execution_context

from aiogram import F, Router
from aiogram.filters import Command, CommandObject, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.adapters.telegram.support import extract_support_payload
from bot.services.authorization import AuthorizationDenied
from bot.services.support import (
    SupportContent, create_support_thread, get_support_thread, record_support_message,
    require_user_support_access,
)
from bot.states.user_states import SupportUserStates
from bot.utils.page_dynamic_data import build_support_context_values
from bot.utils.page_renderer import render_page
from bot.utils.user_pages import render_access_blocked_page

logger = logging.getLogger(__name__)

router = Router()

SUPPORT_START_PAGE_KEY = "support_start"


async def _start_support_dialog(
    target: Message | CallbackQuery,
    state: FSMContext,
    *,
    thread_id: int | None = None,
    order_id: int | None = None,
) -> None:
    execution = build_telegram_execution_context(target)
    message = target.message if isinstance(target, CallbackQuery) else target

    try:
        require_user_support_access(execution)
    except AuthorizationDenied:
        await render_access_blocked_page(message, force_new=not isinstance(target, CallbackQuery))
        return

    await state.set_state(SupportUserStates.waiting_for_message)
    await state.update_data(support_thread_id=thread_id, support_order_id=order_id)
    await render_page(
        target,
        page_key="support_reply_start" if thread_id else SUPPORT_START_PAGE_KEY,
        context=build_support_context_values(thread_id=thread_id),
        force_new=not isinstance(target, CallbackQuery),
    )


@router.message(Command("support"), StateFilter("*"))
async def cmd_support(message: Message, state: FSMContext, command: CommandObject):
    """Open built-in support from a command."""
    order_id = None
    if command.args:
        from bot.services.orders import get_order_for_user

        order = get_order_for_user(command.args, execution=build_telegram_execution_context(message))
        if order is None:
            await render_page(message, page_key="order_unavailable", force_new=True)
            return
        order_id = int(order["id"])
    await _start_support_dialog(message, state, order_id=order_id)


@router.callback_query(F.data == "support_start")
async def support_start_callback(callback: CallbackQuery, state: FSMContext):
    """Open built-in support from a page button."""
    await _start_support_dialog(callback, state)
    await callback.answer()


@router.callback_query(F.data.startswith("order_support:"))
async def order_support_callback(callback: CallbackQuery, state: FSMContext):
    """Open a support conversation linked to an owned Order."""
    from bot.services.orders import get_order_for_user

    public_order_id = str(callback.data or "").partition(":")[2]
    order = get_order_for_user(
        public_order_id,
        execution=build_telegram_execution_context(callback),
    )
    if order is None:
        await render_page(callback, page_key="order_unavailable")
        await callback.answer()
        return
    await _start_support_dialog(callback, state, order_id=int(order["id"]))
    await callback.answer()


@router.callback_query(F.data.startswith("support_reply:"))
async def support_reply_callback(callback: CallbackQuery, state: FSMContext):
    """Continue an existing support thread owned by the user."""
    try:
        thread_id = int(callback.data.split(":", 1)[1])
    except (TypeError, ValueError, IndexError):
        logger.warning("Malformed support reply callback: %r", callback.data)
        await render_page(callback, page_key="support_thread_unavailable")
        await callback.answer()
        return

    execution = build_telegram_execution_context(callback)
    try:
        thread = get_support_thread(execution, thread_id)
    except AuthorizationDenied:
        thread = None
    if not thread or int(thread["user_id"]) != execution.actor_id:
        logger.warning(
            "Unavailable support thread %s requested by user %s",
            thread_id,
            callback.from_user.id,
        )
        await render_page(callback, page_key="support_thread_unavailable")
        await callback.answer()
        return

    await _start_support_dialog(callback, state, thread_id=thread_id)
    await callback.answer()


@router.message(SupportUserStates.waiting_for_message, ~F.text.startswith("/"))
async def process_support_message(message: Message, state: FSMContext):
    """Persist a user message and relay it to the assigned administrator(s)."""
    execution = build_telegram_execution_context(message)
    user_id = execution.actor_id
    try:
        require_user_support_access(execution)
    except AuthorizationDenied:
        await render_access_blocked_page(message, force_new=True)
        await state.clear()
        return

    payload = await extract_support_payload(message, execution)
    if not payload:
        await render_page(message, page_key="support_format_unsupported", force_new=True)
        return

    data = await state.get_data()
    thread_id = data.get("support_thread_id")
    if thread_id:
        try:
            thread = get_support_thread(execution, int(thread_id))
        except AuthorizationDenied:
            thread = None
        if not thread or int(thread["user_id"]) != user_id:
            logger.warning("Support FSM references unavailable thread %s", thread_id)
            await render_page(message, page_key="support_thread_unavailable", force_new=True)
            await state.clear()
            return
    else:
        thread = create_support_thread(
            execution,
            order_id=(int(data["support_order_id"]) if data.get("support_order_id") else None),
            content=SupportContent(**payload),
        )
        if not thread:
            logger.error("Failed to create support thread for user %s", user_id)
            await render_page(message, page_key="support_failed", force_new=True)
            await state.clear()
            return

    try:
        if thread_id:
            record_support_message(execution, int(thread['id']), SupportContent(**payload))
    except Exception:
        logger.exception("Failed to process support message for user %s", user_id)
        await state.clear()
        await render_page(message, page_key="support_failed", force_new=True)
        return

    await state.clear()
    page_key = "support_sent"
    await render_page(message, page_key=page_key, force_new=True)
