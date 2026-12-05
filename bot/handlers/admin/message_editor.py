"""Administrator editing of stored authored page text and technical media."""

import logging

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.application.context import ExecutionContext
from bot.adapters.telegram.context import build_telegram_execution_context
from bot.adapters.telegram.page_delivery import answer_page
from bot.states.admin_states import AdminStates
from bot.utils.admin import can_customize as is_admin
from bot.utils.message_editor import get_message_data, save_message_data, delete_message_media, detect_message_type
from bot.utils.page_renderer import render_page
from database.requests import resolve_page_variant

logger = logging.getLogger(__name__)
router = Router()


async def show_message_editor(
    target: Message | CallbackQuery, state: FSMContext, key: str,
    back_callback: str, allowed_types: list | None = None, *,
    execution: ExecutionContext,
    locale: str | None = None, variant_key: str = 'default',
) -> Message | None:
    """Preview authored content using a stored wrapper and controls."""
    allowed_types = allowed_types if allowed_types is not None else ["text", "photo", "video", "animation", "document"]
    if locale is None:
        selected = resolve_page_variant(key, locales=(execution.locale,), variant_key=variant_key)
        if selected:
            locale, variant_key = selected['locale'], selected['variant_key']
    message_data = get_message_data(key, locale=locale, variant_key=variant_key)
    can_delete_media = bool(message_data.get("media_file_id")) and message_data.get("media_type") in allowed_types
    result = await render_page(
        target, "message_editor_preview", context={"data": {
            "body": message_data.get("text") or "", "back_callback": back_callback,
            "can_delete_media": can_delete_media,
        }}, media_policy="runtime", runtime_media=message_data.get("media_file_id"),
        runtime_media_type=message_data.get("media_type"), execution=execution,
    )
    await state.set_state(AdminStates.waiting_for_message)
    await state.update_data(
        editing_key=key, editor_message=result, back_callback=back_callback,
        allowed_types=allowed_types,
        editing_locale=message_data['locale'], editing_variant=message_data['variant_key'],
    )
    return result


@router.callback_query(F.data == "msg_editor_show_help")
async def show_editor_help(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return
    data = await state.get_data()
    result = await render_page(callback, "message_editor_help", context={"data": {
        "key": str(data.get("editing_key") or ""), "example": "{{field}}",
    }}, execution=build_telegram_execution_context(callback))
    await state.update_data(editor_message=result)
    await callback.answer()


@router.callback_query(F.data == "msg_editor_delete_media")
async def delete_editor_media(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return
    data = await state.get_data()
    key = data.get("editing_key")
    allowed_types = data.get("allowed_types", ["text", "photo", "video", "animation", "document"])
    if not key:
        await answer_page(callback, "system_state_error", show_alert=True)
        return
    if not any(media_type in allowed_types for media_type in ["photo", "video", "animation", "document"]):
        await callback.answer()
        return
    delete_message_media(key, locale=data.get('editing_locale'), variant_key=data.get('editing_variant', 'default'))
    await show_message_editor(
        callback, state, key=key, back_callback=data["back_callback"],
        allowed_types=allowed_types, execution=build_telegram_execution_context(callback),
        locale=data.get('editing_locale'), variant_key=data.get('editing_variant', 'default'),
    )
    await callback.answer()


@router.callback_query(F.data == "msg_editor_back_to_preview")
async def back_to_preview(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return
    data = await state.get_data()
    if not data.get("editing_key"):
        await answer_page(callback, "system_state_error", show_alert=True)
        return
    await show_message_editor(
        callback, state, key=data["editing_key"], back_callback=data["back_callback"],
        allowed_types=data.get("allowed_types"), execution=build_telegram_execution_context(callback),
        locale=data.get('editing_locale'), variant_key=data.get('editing_variant', 'default'),
    )
    await callback.answer()


@router.message(AdminStates.waiting_for_message, ~F.text.startswith("/"))
async def handle_editor_input(message: Message, state: FSMContext):
    if not message.from_user or not is_admin(message.from_user.id):
        return
    data = await state.get_data()
    key = data.get("editing_key")
    allowed_types = data.get("allowed_types", ["text", "photo", "video", "animation", "document"])
    execution = build_telegram_execution_context(message)
    if not key:
        await state.clear()
        await render_page(message, "system_state_error", force_new=True, execution=execution)
        return
    if detect_message_type(message) not in allowed_types:
        try:
            await message.delete()
        except Exception:
            pass
        return
    save_message_data(key, message, locale=data.get('editing_locale'), variant_key=data.get('editing_variant', 'default'))
    try:
        await message.delete()
    except Exception:
        pass
    editor_message = data.get("editor_message")
    if editor_message:
        try:
            await show_message_editor(
                editor_message, state, key=key, back_callback=data["back_callback"],
                allowed_types=allowed_types, execution=execution,
                locale=data.get('editing_locale'), variant_key=data.get('editing_variant', 'default'),
            )
            return
        except Exception as exc:
            logger.warning("Cannot redraw page editor preview: %s", exc)
    await show_message_editor(
        message, state, key=key, back_callback=data["back_callback"],
        allowed_types=allowed_types, execution=execution,
        locale=data.get('editing_locale'), variant_key=data.get('editing_variant', 'default'),
    )
