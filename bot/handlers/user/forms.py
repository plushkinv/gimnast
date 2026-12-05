"""User-facing list, launch, resume, and cancellation of standalone forms."""

from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import BufferedInputFile, CallbackQuery, Message
from aiogram.exceptions import TelegramAPIError

from bot.adapters.telegram.context import build_telegram_execution_context

from bot.services.form_definitions import (
    get_form_definition_by_key,
    list_available_forms,
)
from bot.adapters.telegram.forms import (
    cancel_form_session,
    find_open_form_session,
    render_form_session,
    start_form_session,
)
from bot.adapters.telegram.locale import resolve_telegram_locale_context as resolve_locale_context
from bot.utils import form_runtime_handlers as _form_runtime_handlers  # noqa: F401
from bot.utils.page_renderer import render_page
from bot.adapters.telegram.page_delivery import answer_page
from bot.utils.user_pages import pagination_data
from database.requests import interaction_replacement_fingerprint, is_user_banned


router = Router()


@router.message(Command('form_continue'))
async def form_continue_command(message: Message, command: CommandObject):
    from bot.adapters.telegram.forms import continue_form_session
    from bot.application.errors import BusinessError
    try:
        result = await continue_form_session(str(command.args or '').strip(),
            execution=build_telegram_execution_context(message), target=message)
        if result.outcome == 'conflict':
            await render_page(message, 'form_conflict')
    except (BusinessError, PermissionError, ValueError, RuntimeError):
        await render_page(message, 'form_unavailable')
FORM_LIST_PAGE_SIZE = 8


@router.callback_query(F.data.startswith("form_file:"))
async def form_attachment(callback: CallbackQuery) -> None:
    from bot.application.api import BusinessAPI, BusinessError

    try:
        attachment = BusinessAPI(build_telegram_execution_context(callback)).read_file(str(callback.data).partition(":")[2])
        await callback.bot.send_document(
            chat_id=callback.from_user.id,
            document=BufferedInputFile(attachment.content, filename=attachment.metadata.file_name),
        )
    except (BusinessError, TelegramAPIError):
        await answer_page(callback, "form_unavailable", show_alert=True)
        return
    await callback.answer()


def _message_target(target: CallbackQuery | Message) -> Message:
    return target.message if isinstance(target, CallbackQuery) else target


def _runtime_coordinates(target: CallbackQuery | Message) -> tuple[int, int, int]:
    message = _message_target(target)
    return (
        int(target.from_user.id),
        int(message.chat.id),
        int(getattr(message, "message_thread_id", None) or 0),
    )


def _locale(target: CallbackQuery | Message) -> str:
    actor_id, chat_id, thread_id = _runtime_coordinates(target)
    return resolve_locale_context(
        actor_telegram_id=actor_id,
        chat_id=chat_id,
        thread_id=thread_id,
        telegram_locale=getattr(target.from_user, "language_code", None),
    ).locale


async def show_forms(
    target: CallbackQuery | Message,
    *,
    page: int = 0,
    force_new: bool = False,
) -> None:
    safe_page = max(int(page), 0)
    items, total = list_available_forms(
        audience="user",
        locale=_locale(target),
        offset=safe_page * FORM_LIST_PAGE_SIZE,
        limit=FORM_LIST_PAGE_SIZE,
    )
    actor_id, chat_id, thread_id = _runtime_coordinates(target)
    open_form = find_open_form_session(
        actor_telegram_id=actor_id,
        chat_id=chat_id,
        thread_id=thread_id,
    )
    await render_page(
        target,
        "forms_list" if items else "forms_empty",
        context={"data": {
            "forms": [{**item, "title_short": str(item["title"])[:52]} for item in items],
            "has_open_form": open_form is not None,
            **pagination_data(safe_page, total, FORM_LIST_PAGE_SIZE),
        }},
        force_new=force_new,
    )


async def _show_start_conflict(target: CallbackQuery | Message, form_id: int, conflicting: dict | None) -> None:
    actor_id, chat_id, thread_id = _runtime_coordinates(target)
    open_form = find_open_form_session(
        actor_telegram_id=actor_id,
        chat_id=chat_id,
        thread_id=thread_id,
    )
    await render_page(target, "form_conflict", context={"data": {
        "has_open_form": open_form is not None, "form_id": int(form_id),
        "can_replace": conflicting is not None,
        "replacement_state": interaction_replacement_fingerprint(conflicting) if conflicting else "",
    }})


async def _start_form(
    target: CallbackQuery | Message,
    form_id: int,
    *,
    expected_replacement: str | None = None,
) -> None:
    actor_id, chat_id, thread_id = _runtime_coordinates(target)
    result = start_form_session(
        int(form_id),
        actor_telegram_id=actor_id,
        chat_id=chat_id,
        thread_id=thread_id,
        started_by="user",
        conflict_policy="replace" if expected_replacement is not None else "reject",
        expected_replacement=expected_replacement,
        execution=build_telegram_execution_context(target),
    )
    if result.outcome == "conflict":
        await _show_start_conflict(target, int(form_id), result.interaction)
        return
    if not result.ready or result.interaction is None:
        await render_page(target, "form_unavailable")
        return
    await render_form_session(target, str(result.interaction["session_id"]), resume=True)


@router.message(Command("forms"))
async def forms_command(message: Message) -> None:
    if is_user_banned(message.from_user.id):
        return
    await show_forms(message, force_new=True)


@router.message(Command("form"))
async def form_command(message: Message, command: CommandObject) -> None:
    if is_user_banned(message.from_user.id):
        return
    form_key = str(command.args or "").strip().casefold()
    if not form_key:
        await show_forms(message, force_new=True)
        return
    try:
        definition = get_form_definition_by_key(form_key)
    except ValueError:
        definition = None
    if not definition:
        await render_page(message, "form_unavailable", force_new=True)
        return
    await _start_form(message, int(definition["id"]))


@router.message(Command("cancel"))
async def cancel_form_command(message: Message) -> None:
    actor_id, chat_id, thread_id = _runtime_coordinates(message)
    current = find_open_form_session(
        actor_telegram_id=actor_id,
        chat_id=chat_id,
        thread_id=thread_id,
    )
    if current is None or current[0].get("status") == "queued":
        await render_page(message, "form_unavailable", force_new=True)
        return
    await cancel_form_session(message, current[0])


@router.callback_query(F.data == "forms")
async def forms_callback(callback: CallbackQuery) -> None:
    await show_forms(callback)
    await callback.answer()


@router.callback_query(F.data.startswith("forms_page:"))
async def forms_page_callback(callback: CallbackQuery) -> None:
    raw = str(callback.data or "").partition(":")[2]
    page = int(raw) if raw.isdigit() else 0
    await show_forms(callback, page=page)
    await callback.answer()


@router.callback_query(F.data.startswith("form_start:"))
async def form_start_callback(callback: CallbackQuery) -> None:
    raw = str(callback.data or "").partition(":")[2]
    if not raw.isdigit():
        await answer_page(callback, "form_unavailable", show_alert=True)
        return
    await _start_form(callback, int(raw))
    await callback.answer()


@router.callback_query(F.data.startswith("form_r:"))
async def form_replace_callback(callback: CallbackQuery) -> None:
    parts = str(callback.data or "").split(":")
    if len(parts) != 3 or not parts[1].isdigit() or len(parts[2]) != 32 or any(char not in "0123456789abcdef" for char in parts[2]):
        await answer_page(callback, "form_unavailable", show_alert=True)
        return
    await _start_form(callback, int(parts[1]), expected_replacement=parts[2])
    await callback.answer()


@router.callback_query(F.data == "form_resume")
async def form_resume_callback(callback: CallbackQuery) -> None:
    actor_id, chat_id, thread_id = _runtime_coordinates(callback)
    current = find_open_form_session(
        actor_telegram_id=actor_id,
        chat_id=chat_id,
        thread_id=thread_id,
    )
    if current is None:
        await render_page(callback, "form_unavailable")
    else:
        await render_form_session(callback, str(current[0]["session_id"]), resume=True)
    await callback.answer()


__all__ = ["router", "show_forms"]
