"""Telegram administration for broadcast messages and native polls."""
from __future__ import annotations

import json
import logging
from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.application.context import ExecutionContext
from bot.adapters.telegram.context import build_telegram_execution_context
from bot.adapters.telegram.page_delivery import answer_page
from bot.adapters.telegram.broadcast import (
    create_poll_draft, poll_metadata, preview_poll, validate_poll_message,
    deliver_broadcast, render_broadcast_message_text,
)
from bot.services import broadcast as broadcast_service
from bot.services.broadcast import BROADCAST_STOP_REQUESTED, BROADCAST_STALE_RESET, is_broadcast_in_progress
from bot.services.broadcast_content import (
    BROADCAST_KIND_POLL, POLL_MODE_CLEAN, POLL_MODE_PRESERVE, is_broadcast_content_ready, load_broadcast_content,
)
from bot.services.broadcast_editor import BroadcastEditorError, create_broadcast_confirmation, load_broadcast_style_profile
from bot.services.broadcast_validation import BroadcastValidationError
from bot.states.admin_states import AdminStates
from bot.utils.admin import can_broadcast as is_admin
from bot.utils.page_renderer import render_page
from bot.utils.text import get_message_text_for_storage, safe_edit_or_send
from database.requests import count_users_for_broadcast, get_broadcast_audience_contract

logger = logging.getLogger(__name__)
router = Router()


def get_broadcast_message() -> dict | None:
    return load_broadcast_content()


def broadcast_audience_data(audience: dict | None = None) -> list[dict]:
    """Expose filter kinds without turning their labels into runtime UI."""
    contract = get_broadcast_audience_contract() if audience is None else audience
    return [{"filter_types": {item["type"]: True}} for item in contract["filters"]]


def _content_data(content: dict | None) -> dict:
    value = content or {}
    is_poll = value.get("kind") == BROADCAST_KIND_POLL
    return {
        "has_content": bool(content), "is_poll": is_poll, "has_photo": bool(value.get("photo_file_id")),
        "is_quiz": is_poll and value.get("poll_type") == "quiz",
        "is_multiple": is_poll and value.get("poll_type") != "quiz" and bool(value.get("allows_multiple_answers")),
        "is_regular": is_poll and value.get("poll_type") != "quiz" and not value.get("allows_multiple_answers"),
        "question": value.get("question"), "clean_poll": value.get("delivery_mode") == POLL_MODE_CLEAN,
        "preserved_poll": is_poll and value.get("delivery_mode") == POLL_MODE_PRESERVE,
        "public_votes": is_poll and not value.get("is_anonymous", True),
    }


async def render_broadcast_menu(message: Message, force_new: bool = False, *, execution: ExecutionContext) -> None:
    msg_data = get_broadcast_message()
    in_progress = is_broadcast_in_progress()
    user_count = count_users_for_broadcast(execution=execution)
    style = load_broadcast_style_profile()
    await render_page(message, "admin_broadcast", execution=execution, context={"data": {
        **_content_data(msg_data), "has_message": is_broadcast_content_ready(msg_data),
        "in_progress": in_progress, "user_count": user_count,
        "can_start": not in_progress and user_count > 0, "empty_audience": not in_progress and not user_count,
        "filters": broadcast_audience_data(),
        "style_tone": {style["tone"]: True}, "style_emoji": {style["emoji_level"]: True}, "style_length": {style["length"]: True},
    }}, force_new=force_new)


@router.callback_query(F.data == "admin_broadcast")
async def show_broadcast_menu(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await answer_page(callback, "admin_business_denied", show_alert=True)
        return
    await state.update_data(broadcast_pending_poll=None)
    await state.set_state(AdminStates.broadcast_menu)
    await render_broadcast_menu(callback.message, execution=build_telegram_execution_context(callback))
    await callback.answer()


@router.callback_query(F.data == "noop")
async def noop_callback(callback: CallbackQuery):
    await callback.answer()


@router.callback_query(F.data == "broadcast_edit_audience")
async def broadcast_edit_audience(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await answer_page(callback, "admin_business_denied", show_alert=True)
        return
    if is_broadcast_in_progress():
        await answer_page(callback, "broadcast_audience_locked", show_alert=True)
        return
    await state.set_state(AdminStates.broadcast_audience_json)
    await render_page(callback, "broadcast_edit_audience", context={"data": {
        "configuration": json.dumps(get_broadcast_audience_contract(), ensure_ascii=False, indent=2)}})
    await callback.answer()


@router.message(AdminStates.broadcast_audience_json)
async def broadcast_save_audience(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    try:
        raw = get_message_text_for_storage(message, "plain")
        result = broadcast_service.save_audience(build_telegram_execution_context(message), json.loads(raw))
    except (TypeError, ValueError, json.JSONDecodeError):
        await render_page(message, "broadcast_audience_save_failed", force_new=True)
        return
    await state.set_state(AdminStates.broadcast_menu)
    await render_page(message, "broadcast_audience_saved", context={"data": {"revision": result["config_revision"]}}, force_new=True)
    await render_broadcast_menu(message, force_new=True, execution=build_telegram_execution_context(message))


@router.callback_query(F.data == "broadcast_edit_message")
async def broadcast_edit_message(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await answer_page(callback, "admin_business_denied", show_alert=True)
        return
    await state.update_data(broadcast_pending_poll=None)
    await state.set_state(AdminStates.broadcast_waiting_message)
    await render_page(callback, "broadcast_edit_message")
    await callback.answer()


@router.message(AdminStates.broadcast_waiting_message)
async def broadcast_save_message(message: Message, state: FSMContext, bot: Bot):
    if not is_admin(message.from_user.id):
        return
    await state.update_data(broadcast_pending_poll=None)
    text = None
    photo_file_id = None
    if message.poll:
        validation_error = validate_poll_message(message)
        if validation_error:
            await render_page(message, validation_error, force_new=True)
            return
        metadata = poll_metadata(message.poll)
        if metadata["total_voter_count"] > 0:
            await state.update_data(broadcast_pending_poll={
                "source_chat_id": message.chat.id, "source_message_id": message.message_id, "metadata": metadata})
            await render_page(message, "broadcast_poll_mode", context={"data": {
                "question": metadata["question"], "voter_count": metadata["total_voter_count"]}}, force_new=True)
            return
        try:
            await create_poll_draft(
                bot, execution=build_telegram_execution_context(message), source_chat_id=message.chat.id,
                source_message_id=message.message_id, target_chat_id=message.chat.id,
                metadata=metadata, delivery_mode=POLL_MODE_CLEAN)
        except TelegramAPIError as error:
            logger.warning("Could not create poll draft: %s", type(error).__name__)
            await render_page(message, "broadcast_poll_copy_failed", force_new=True)
            return
        try:
            await message.delete()
        except Exception:
            pass
        await state.set_state(AdminStates.broadcast_menu)
        await render_broadcast_menu(message, force_new=True, execution=build_telegram_execution_context(message))
        return
    if message.photo:
        from bot.adapters.telegram.files import store_message_file
        try:
            stored = await store_message_file(message, build_telegram_execution_context(message), 'photo', message.photo[-1])
            photo_file_id = 'app-file:' + stored['file_id']
        except (ValueError, TelegramAPIError) as error:
            logger.warning('Broadcast upload failed: %s', type(error).__name__)
            await render_page(message, 'broadcast_content_save_failed', force_new=True)
            return
        text = get_message_text_for_storage(message, "html")
    elif message.text:
        text = get_message_text_for_storage(message, "html")
    else:
        await render_page(message, "broadcast_content_unsupported", force_new=True)
        return
    try:
        broadcast_service.save_message(build_telegram_execution_context(message), text, photo_file_id)
    except BroadcastValidationError:
        await render_page(message, "broadcast_content_save_failed", force_new=True)
        return
    await render_page(message, "broadcast_content_saved", force_new=True)
    await state.set_state(AdminStates.broadcast_menu)
    await render_broadcast_menu(message, force_new=True, execution=build_telegram_execution_context(message))


@router.callback_query(F.data.startswith("broadcast_poll_mode:"))
async def broadcast_choose_poll_mode(callback: CallbackQuery, state: FSMContext, bot: Bot):
    if not is_admin(callback.from_user.id):
        await answer_page(callback, "admin_business_denied", show_alert=True)
        return
    delivery_mode = callback.data.split(":", 1)[1]
    if delivery_mode not in {POLL_MODE_CLEAN, POLL_MODE_PRESERVE}:
        await answer_page(callback, "broadcast_poll_mode_invalid", show_alert=True)
        return
    pending = (await state.get_data()).get("broadcast_pending_poll")
    if not isinstance(pending, dict):
        await answer_page(callback, "broadcast_poll_draft_expired", show_alert=True)
        return
    try:
        await create_poll_draft(
            bot, execution=build_telegram_execution_context(callback),
            source_chat_id=int(pending["source_chat_id"]), source_message_id=int(pending["source_message_id"]),
            target_chat_id=callback.message.chat.id, metadata=dict(pending["metadata"]), delivery_mode=delivery_mode)
    except (KeyError, TypeError, ValueError, TelegramAPIError) as error:
        logger.warning("Could not save imported poll: %s", type(error).__name__)
        await answer_page(callback, "broadcast_poll_prepare_failed", show_alert=True)
        return
    try:
        await bot.delete_message(chat_id=int(pending["source_chat_id"]), message_id=int(pending["source_message_id"]))
    except Exception:
        pass
    await state.update_data(broadcast_pending_poll=None)
    await state.set_state(AdminStates.broadcast_menu)
    await render_broadcast_menu(callback.message, execution=build_telegram_execution_context(callback))
    await answer_page(callback, "broadcast_poll_saved")


@router.callback_query(F.data == "broadcast_preview")
async def broadcast_preview(callback: CallbackQuery, bot: Bot):
    if not is_admin(callback.from_user.id):
        await answer_page(callback, "admin_business_denied", show_alert=True)
        return
    msg_data = get_broadcast_message()
    if not is_broadcast_content_ready(msg_data):
        await answer_page(callback, "broadcast_content_missing", show_alert=True)
        return
    if msg_data.get("kind") == BROADCAST_KIND_POLL:
        try:
            await preview_poll(bot=bot, content=msg_data, chat_id=callback.message.chat.id)
        except TelegramAPIError as error:
            logger.warning("Could not preview poll: %s", type(error).__name__)
            await answer_page(callback, "broadcast_poll_unavailable", show_alert=True)
            return
        await answer_page(callback, "broadcast_preview_sent")
        return
    await answer_page(callback, "broadcast_preview_sending")
    preview_text = render_broadcast_message_text(msg_data.get("text", ""), callback.from_user.id)
    await safe_edit_or_send(callback.message, photo=msg_data.get("photo_file_id"), text=preview_text, force_new=True)


@router.callback_query(F.data == "broadcast_empty_audience")
async def broadcast_empty_audience(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await answer_page(callback, "admin_business_denied", show_alert=True)
        return
    await answer_page(callback, "broadcast_empty_audience", show_alert=True)


@router.callback_query(F.data == "broadcast_start")
async def broadcast_start(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await answer_page(callback, "admin_business_denied", show_alert=True)
        return
    if is_broadcast_in_progress():
        await answer_page(callback, "broadcast_in_progress", show_alert=True)
        return
    msg_data = get_broadcast_message()
    if not is_broadcast_content_ready(msg_data):
        await answer_page(callback, "broadcast_content_missing", show_alert=True)
        return
    execution = build_telegram_execution_context(callback)
    if not count_users_for_broadcast(execution=execution):
        await answer_page(callback, "broadcast_empty_audience", show_alert=True)
        return
    try:
        confirmation = create_broadcast_confirmation(execution)
    except BroadcastEditorError:
        await answer_page(callback, "broadcast_confirmation_failed", show_alert=True)
        return
    await render_page(callback, "broadcast_confirm", execution=execution, context={"data": {
        **_content_data(msg_data), "filters": broadcast_audience_data(),
        "user_count": int(confirmation["recipient_count"]), "token": str(confirmation["token"])}})
    await callback.answer()


@router.callback_query(F.data == "broadcast_in_progress")
async def broadcast_in_progress_callback(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await answer_page(callback, "admin_business_denied", show_alert=True)
        return
    await answer_page(callback, "broadcast_in_progress", show_alert=True)


@router.callback_query(F.data == "broadcast_stop")
async def broadcast_stop(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await answer_page(callback, "admin_business_denied", show_alert=True)
        return
    result = await broadcast_service.request_broadcast_stop_or_reset(build_telegram_execution_context(callback))
    if result == BROADCAST_STOP_REQUESTED:
        await render_page(callback, "broadcast_stopping")
        await answer_page(callback, "broadcast_stop_requested")
        return
    await render_broadcast_menu(callback.message, execution=build_telegram_execution_context(callback))
    await answer_page(callback, "broadcast_stale_reset" if result == BROADCAST_STALE_RESET else "broadcast_not_running", show_alert=True)


@router.callback_query(F.data.startswith("broadcast_confirm"))
async def broadcast_confirm(callback: CallbackQuery, bot: Bot):
    if not is_admin(callback.from_user.id):
        await answer_page(callback, "admin_business_denied", show_alert=True)
        return
    execution = build_telegram_execution_context(callback)
    _, separator, token = str(callback.data or "").partition(":")
    try:
        launch = await broadcast_service.start_broadcast(execution, token if separator else "")
    except broadcast_service.BroadcastAlreadyRunning:
        await answer_page(callback, "broadcast_in_progress", show_alert=True)
        return
    except broadcast_service.BroadcastConfirmationExpired:
        try:
            fresh = create_broadcast_confirmation(execution)
        except BroadcastEditorError:
            await render_broadcast_menu(callback.message, execution=execution)
            await answer_page(callback, "broadcast_confirmation_failed", show_alert=True)
            return
        await render_page(callback, "broadcast_confirm_expired", context={"data": {
            "user_count": int(fresh["recipient_count"]), "token": str(fresh["token"])}})
        await answer_page(callback, "broadcast_confirmation_refreshed", show_alert=True)
        return
    await deliver_broadcast(bot, callback, execution=execution, launch=launch)


@router.callback_query(F.data.startswith("broadcast_poll_close:"))
async def broadcast_close_poll(callback: CallbackQuery, bot: Bot):
    if not is_admin(callback.from_user.id):
        await answer_page(callback, "admin_business_denied", show_alert=True)
        return
    broadcast_service.require_broadcast_permission(build_telegram_execution_context(callback))
    try:
        _, chat_id_raw, message_id_raw = callback.data.split(":", 2)
        chat_id, message_id = int(chat_id_raw), int(message_id_raw)
    except (TypeError, ValueError):
        await answer_page(callback, "broadcast_poll_reference_invalid", show_alert=True)
        return
    already_closed = False
    try:
        await bot.stop_poll(chat_id=chat_id, message_id=message_id)
    except TelegramBadRequest as error:
        error_text = str(error).lower()
        if "already closed" in error_text or "poll has already been closed" in error_text:
            already_closed = True
        else:
            logger.warning("Could not close poll: %s", type(error).__name__)
            await answer_page(callback, "broadcast_poll_close_failed", show_alert=True)
            return
    except TelegramAPIError as error:
        logger.warning("Telegram poll close failed: %s", type(error).__name__)
        await answer_page(callback, "broadcast_poll_close_retry", show_alert=True)
        return
    await render_page(callback, "broadcast_poll_closed", context={"data": {"already_closed": already_closed}}, force_new=True)
    await answer_page(callback, "broadcast_poll_closed_notice", context={"data": {"already_closed": already_closed}})
