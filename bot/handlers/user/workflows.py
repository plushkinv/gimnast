"""User-facing workflow discovery, launch, and status surfaces."""

from __future__ import annotations
from bot.adapters.telegram.context import build_telegram_execution_context

import uuid

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, Message

from bot.services.interactions import get_session
from bot.adapters.telegram.locale import resolve_telegram_locale_context as resolve_locale_context
from bot.services.workflow_definitions import (
    get_workflow_definition_by_key,
    list_available_workflows,
)
from bot.services.workflow_runtime import (
    execute_workflow_run,
    get_runtime_workflow_run,
    start_workflow_run,
)
from bot.utils.page_renderer import render_page
from bot.adapters.telegram.page_delivery import answer_page
from bot.utils.user_pages import pagination_data
from bot.utils.workflow_runtime_handlers import register_workflow_runtime_handlers
from database.requests import get_workflow, get_workflow_revision, is_user_banned


router = Router()
WORKFLOW_LIST_PAGE_SIZE = 8
register_workflow_runtime_handlers()


def _message(target: CallbackQuery | Message) -> Message:
    return target.message if isinstance(target, CallbackQuery) else target


def _coordinates(target: CallbackQuery | Message) -> tuple[int, int, int]:
    message = _message(target)
    return (
        int(target.from_user.id),
        int(message.chat.id),
        int(getattr(message, "message_thread_id", None) or 0),
    )


def _locale(target: CallbackQuery | Message) -> str:
    actor_id, chat_id, thread_id = _coordinates(target)
    return resolve_locale_context(
        actor_telegram_id=actor_id,
        chat_id=chat_id,
        thread_id=thread_id,
        telegram_locale=getattr(target.from_user, "language_code", None),
    ).locale


def _start_key(target: CallbackQuery | Message, workflow_id: int) -> str:
    message = _message(target)
    source = (
        f"callback:{target.id}"
        if isinstance(target, CallbackQuery)
        else f"message:{message.chat.id}:{message.message_id}"
    )
    return f"telegram:{uuid.uuid5(uuid.NAMESPACE_URL, f'{source}:workflow:{workflow_id}').hex}"


async def show_workflows(
    target: CallbackQuery | Message,
    *,
    page: int = 0,
    force_new: bool = False,
) -> None:
    if is_user_banned(target.from_user.id):
        return
    safe_page = max(int(page), 0)
    items, total = list_available_workflows(
        audience="user",
        locale=_locale(target),
        offset=safe_page * WORKFLOW_LIST_PAGE_SIZE,
        limit=WORKFLOW_LIST_PAGE_SIZE,
    )
    await render_page(
        target,
        "workflows_list" if items else "workflows_empty",
        context={"data": {"workflows": [{**item, "title_short": str(item["title"])[:52]} for item in items],
                          **pagination_data(safe_page, total, WORKFLOW_LIST_PAGE_SIZE)}},
        force_new=force_new,
    )


async def _render_run_status(
    target: CallbackQuery | Message,
    run: dict,
    *,
    force_new: bool = False,
) -> None:
    error = str(run.get("last_error_detail") or "")
    await render_page(
        target,
        "workflow_status",
        context={
            "workflow_title": str(run.get("workflow_key") or "workflow"),
            "workflow_run_id": str(run["run_id"]),
            "workflow_status": str(run["status"]),
            "workflow_error": error,
            "data": {"can_continue": run.get('status') == 'awaiting_user'},
        },
        force_new=force_new,
    )


async def _start_workflow(
    target: CallbackQuery | Message,
    workflow_id: int,
) -> None:
    if is_user_banned(target.from_user.id):
        return
    workflow = get_workflow(int(workflow_id))
    if workflow is None or workflow.get("status") != "active":
        await render_page(target, "workflow_unavailable")
        return
    revision = get_workflow_revision(int(workflow["active_revision_id"]))
    if (
        revision is None
        or revision.get("audience") not in {"user", "both"}
        or revision.get("trigger_type") not in {"manual", "telegram_action"}
    ):
        await render_page(target, "workflow_unavailable")
        return
    actor_id, chat_id, thread_id = _coordinates(target)
    locale = _locale(target)
    execution = build_telegram_execution_context(target, correlation_id=_start_key(target, int(workflow_id)))
    started = start_workflow_run(
        workflow, execution=execution,
        trigger_type="telegram_action" if isinstance(target, CallbackQuery) else "manual",
        subject={"type": "user", "key": str(execution.actor_id), "user_id": execution.actor_id},
        context={}, idempotency_key=_start_key(target, int(workflow_id)),
    )
    run = await execute_workflow_run(str(started.run["run_id"]))
    if run.get("status") == "awaiting_user" and run.get("interaction_session_id"):
        interaction = get_session(str(run["interaction_session_id"]))
        if interaction and interaction.get("status") == "queued":
            await render_page(target, "workflow_conflict")
        return
    if not bool((run.get("context") or {}).get("ui_delivered")):
        await _render_run_status(target, run)


@router.message(Command("workflows"))
async def workflows_command(message: Message) -> None:
    if not is_user_banned(message.from_user.id):
        await show_workflows(message, force_new=True)


@router.message(Command("workflow"))
async def workflow_command(message: Message, command: CommandObject) -> None:
    if is_user_banned(message.from_user.id):
        return
    key = str(command.args or "").strip().casefold()
    if not key:
        await show_workflows(message, force_new=True)
        return
    try:
        definition = get_workflow_definition_by_key(key)
    except ValueError:
        definition = None
    if definition is None:
        await render_page(message, "workflow_unavailable", force_new=True)
        return
    await _start_workflow(message, int(definition["id"]))


@router.message(Command("workflow_status"))
async def workflow_status_command(message: Message, command: CommandObject) -> None:
    if is_user_banned(message.from_user.id):
        return
    run_id = str(command.args or "").strip()
    run = get_runtime_workflow_run(run_id) if run_id else None
    if run is None or run.get("actor_user_id") != build_telegram_execution_context(message).actor_id:
        await render_page(message, "workflow_unavailable", force_new=True)
        return
    await _render_run_status(message, run, force_new=True)


@router.callback_query(F.data == "workflows")
async def workflows_callback(callback: CallbackQuery) -> None:
    await show_workflows(callback)
    await callback.answer()


async def _continue(target, run_id):
    from bot.adapters.telegram.workflows import continue_workflow_input
    from bot.application.errors import BusinessError
    try:
        result = await continue_workflow_input(run_id, execution=build_telegram_execution_context(target),
                                               bot=target.bot, target=target)
        if getattr(result, 'error_code', None) == 'interaction_conflict' or getattr(result, 'outcome', None) == 'conflict':
            await render_page(target, 'workflow_conflict')
    except (BusinessError, PermissionError, ValueError, RuntimeError):
        await render_page(target, 'workflow_unavailable')


@router.message(Command('workflow_continue'))
async def workflow_continue_command(message: Message, command: CommandObject):
    await _continue(message, str(command.args or '').strip())


@router.callback_query(F.data.startswith('workflow_continue:'))
async def workflow_continue_callback(callback: CallbackQuery):
    await _continue(callback, str(callback.data).partition(':')[2])
    await callback.answer()


@router.callback_query(F.data.startswith("workflows_page:"))
async def workflows_page_callback(callback: CallbackQuery) -> None:
    raw = str(callback.data or "").partition(":")[2]
    await show_workflows(callback, page=int(raw) if raw.isdigit() else 0)
    await callback.answer()


@router.callback_query(F.data.startswith("workflow_start:"))
async def workflow_start_callback(callback: CallbackQuery) -> None:
    raw = str(callback.data or "").partition(":")[2]
    if not raw.isdigit():
        await answer_page(callback, "workflow_unavailable", show_alert=True)
        return
    await _start_workflow(callback, int(raw))
    await callback.answer()


__all__ = ["router", "show_workflows"]
