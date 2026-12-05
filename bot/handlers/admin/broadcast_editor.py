"""Trusted local controls for the contextual broadcast editor."""
from __future__ import annotations

import asyncio
import logging
from typing import Any
from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.adapters.telegram.context import build_telegram_execution_context
from bot.adapters.telegram.page_delivery import answer_page
from bot.adapters.telegram.broadcast import preview_poll
from bot.services.broadcast_content import BROADCAST_KIND_POLL
from bot.services.broadcast_editor import (
    BroadcastEditorError, broadcast_stage_is_dirty, create_broadcast_confirmation,
    discard_broadcast_editor_stage, ensure_broadcast_editor_stage,
    get_broadcast_editor_state, save_broadcast_editor_stage,
)
from bot.services.yadreno_admin import YADRENO_ADMIN_BROADCAST_TOPIC_ID, YadrenoAdminError, start_new_chat
from bot.states.admin_states import AdminStates
from bot.utils.admin import can_broadcast as is_admin
from bot.utils.event_placeholders import build_user_event_context, render_event_placeholders
from bot.utils.page_renderer import render_page
from database.requests import get_yadreno_admin_api_key
from bot.services.broadcast import is_broadcast_in_progress
from .broadcast import broadcast_audience_data, render_broadcast_menu

logger = logging.getLogger(__name__)
router = Router()


def _state_error_data(state: dict[str, Any], *, exiting: bool = False) -> dict[str, bool]:
    return {"conflict": state.get("status") in {"conflict", "stage_conflict", "config_conflict"}, "exiting": exiting}


async def _send_content_preview(bot: Bot, message: Message, content: dict[str, Any]) -> None:
    """Send authored staged or saved material as a real Telegram preview."""
    if content.get("kind") == BROADCAST_KIND_POLL:
        await preview_poll(bot, content, chat_id=message.chat.id)
        return
    rendered = render_event_placeholders(
        str(content.get("text") or ""), "broadcast", build_user_event_context(message.chat.id), mode="html")
    if content.get("photo_file_id"):
        from bot.adapters.telegram.media_assets import media_input
        await bot.send_photo(chat_id=message.chat.id, photo=media_input(content["photo_file_id"]), caption=rendered, parse_mode="HTML")
    else:
        await bot.send_message(chat_id=message.chat.id, text=rendered, parse_mode="HTML")


async def _close_hub_editor_lane(telegram_id: int) -> None:
    api_key = get_yadreno_admin_api_key()
    if not api_key:
        return
    try:
        await start_new_chat(telegram_id, api_key, topic_id=YADRENO_ADMIN_BROADCAST_TOPIC_ID)
    except YadrenoAdminError as error:
        logger.warning("Could not close broadcast editor hub lane: %s", type(error).__name__)


async def _finish_exit(callback: CallbackQuery, state: FSMContext) -> None:
    await _close_hub_editor_lane(callback.from_user.id)
    execution = build_telegram_execution_context(callback)
    await asyncio.to_thread(discard_broadcast_editor_stage, execution)
    await state.set_state(AdminStates.broadcast_menu)
    await render_broadcast_menu(callback.message, execution=execution)
    await answer_page(callback, "broadcast_editor_closed")


@router.callback_query(F.data == "broadcast_editor_preview")
async def broadcast_editor_preview(callback: CallbackQuery, bot: Bot) -> None:
    if not is_admin(callback.from_user.id):
        await answer_page(callback, "admin_business_denied", show_alert=True)
        return
    execution = build_telegram_execution_context(callback)
    stage, _snapshot = await asyncio.to_thread(ensure_broadcast_editor_stage, execution)
    content = stage.get("content")
    state_payload = await asyncio.to_thread(get_broadcast_editor_state, execution)
    if not content or state_payload.get("validation_error"):
        await answer_page(callback, "broadcast_content_invalid", show_alert=True)
        return
    try:
        await _send_content_preview(bot, callback.message, content)
    except (TelegramAPIError, ValueError, TypeError) as error:
        logger.warning("Broadcast editor preview failed: %s", type(error).__name__)
        await answer_page(callback, "broadcast_preview_failed", show_alert=True)
        return
    await answer_page(callback, "broadcast_preview_sent")


@router.callback_query(F.data == "broadcast_editor_save")
async def broadcast_editor_save(callback: CallbackQuery) -> None:
    if not is_admin(callback.from_user.id):
        await answer_page(callback, "admin_business_denied", show_alert=True)
        return
    result = await asyncio.to_thread(save_broadcast_editor_stage, build_telegram_execution_context(callback))
    if result.get("status") != "saved":
        await render_page(callback, "broadcast_editor_error", context={"data": _state_error_data(result)})
        await answer_page(callback, "broadcast_editor_not_saved", show_alert=True)
        return
    await render_page(callback, "broadcast_editor_saved")
    await answer_page(callback, "broadcast_editor_saved_notice")


@router.callback_query(F.data == "broadcast_editor_launch")
async def broadcast_editor_launch(callback: CallbackQuery, bot: Bot) -> None:
    if not is_admin(callback.from_user.id):
        await answer_page(callback, "admin_business_denied", show_alert=True)
        return
    if is_broadcast_in_progress():
        await answer_page(callback, "broadcast_in_progress", show_alert=True)
        return
    execution = build_telegram_execution_context(callback)
    saved = await asyncio.to_thread(save_broadcast_editor_stage, execution)
    if saved.get("status") != "saved":
        await render_page(callback, "broadcast_editor_error", context={"data": _state_error_data(saved)})
        await answer_page(callback, "broadcast_launch_not_ready", show_alert=True)
        return
    stage, _snapshot = await asyncio.to_thread(ensure_broadcast_editor_stage, execution)
    try:
        await _send_content_preview(bot, callback.message, stage["content"])
        confirmation = await asyncio.to_thread(create_broadcast_confirmation, execution, expected_stage=stage)
    except (BroadcastEditorError, TelegramAPIError, ValueError, TypeError) as error:
        logger.warning("Broadcast editor launch preparation failed: %s", type(error).__name__)
        await render_page(callback, "broadcast_editor_launch_failed")
        await answer_page(callback, "broadcast_launch_not_ready", show_alert=True)
        return
    await render_page(callback, "broadcast_editor_confirm", context={"data": {
        "filters": broadcast_audience_data(stage["audience"]), "user_count": int(confirmation["recipient_count"]), "token": str(confirmation["token"])}})
    await answer_page(callback, "broadcast_confirmation_pending")


@router.callback_query(F.data == "broadcast_editor_exit")
async def broadcast_editor_exit(callback: CallbackQuery, state: FSMContext) -> None:
    if not is_admin(callback.from_user.id):
        await answer_page(callback, "admin_business_denied", show_alert=True)
        return
    dirty = await asyncio.to_thread(broadcast_stage_is_dirty, build_telegram_execution_context(callback))
    if not dirty:
        await _finish_exit(callback, state)
        return
    await render_page(callback, "broadcast_editor_dirty_exit_controls")
    await callback.answer()


@router.callback_query(F.data == "broadcast_editor_exit_save")
async def broadcast_editor_exit_save(callback: CallbackQuery, state: FSMContext) -> None:
    if not is_admin(callback.from_user.id):
        await answer_page(callback, "admin_business_denied", show_alert=True)
        return
    result = await asyncio.to_thread(save_broadcast_editor_stage, build_telegram_execution_context(callback))
    if result.get("status") != "saved":
        await render_page(callback, "broadcast_editor_error", context={"data": _state_error_data(result, exiting=True)})
        await answer_page(callback, "broadcast_editor_not_saved", show_alert=True)
        return
    await _finish_exit(callback, state)


@router.callback_query(F.data == "broadcast_editor_exit_discard")
async def broadcast_editor_exit_discard(callback: CallbackQuery, state: FSMContext) -> None:
    if not is_admin(callback.from_user.id):
        await answer_page(callback, "admin_business_denied", show_alert=True)
        return
    await _finish_exit(callback, state)


@router.callback_query(F.data == "broadcast_editor_exit_continue")
async def broadcast_editor_exit_continue(callback: CallbackQuery) -> None:
    if not is_admin(callback.from_user.id):
        await answer_page(callback, "admin_business_denied", show_alert=True)
        return
    await render_page(callback, "broadcast_editor_continue")
    await callback.answer()
