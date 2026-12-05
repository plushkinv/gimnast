"""Administrator flow for verified managed Telegram resources."""

from __future__ import annotations

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.adapters.telegram.context import build_telegram_execution_context
from bot.adapters.telegram.page_delivery import answer_page
from bot.integrations.telegram_reads import ControlledTelegramReads
from bot.services.authorization import AuthorizationDenied
from bot.services.telegram_resources import (
    archive_resource, bind_resource, parse_resource_reference, resource_list, verify_resource,
)
from bot.states.admin_states import AdminStates
from bot.utils.admin import can_manage_resources, can_view_resources, can_view_users
from bot.utils.page_renderer import render_page
from bot.utils.text import get_message_text_for_storage
from database.requests import get_managed_resource, get_user_by_id

router = Router()

_RESOURCE_ERRORS = {
    "resource reference is required": "admin_resource_reference_required",
    "invalid Telegram username": "admin_resource_reference_invalid",
    "use chat_id, @username, or chat_id:thread_id": "admin_resource_reference_invalid",
    "thread id must be a positive integer": "admin_resource_thread_invalid",
    "only groups, supergroups, channels, and topics can be managed": "admin_resource_kind_invalid",
    "topics are supported only inside supergroups": "admin_resource_topic_invalid",
    "the actor must be a Telegram administrator of the resource": "admin_resource_actor_not_admin",
    "the bot must be a member of the resource": "admin_resource_bot_not_member",
    "the resource already belongs to another installation owner": "admin_resource_owner_conflict",
    "managed resource does not exist": "admin_resource_not_found",
    "managed resource is archived; bind it again to reactivate": "admin_resource_archived",
}


def _resource_data(resource: dict) -> dict:
    return {
        "resource_id": int(resource["id"]),
        "title": str(resource.get("title") or resource.get("username") or resource["chat_id"]),
        "short_title": str(resource.get("title") or resource.get("username") or resource["chat_id"])[:60],
        "username": str(resource.get("username") or ""),
        "chat_id": int(resource["chat_id"]),
        "thread_id": int(resource.get("thread_id") or 0),
        "resource_type": str(resource["resource_type"]),
        "is_topic": resource["resource_type"] == "topic",
        "status": str(resource["status"]),
        "owner_user_id": int(resource["owner_user_id"]),
        "resource_key": str(resource["resource_key"]),
    }


def _resource_error(error: Exception) -> tuple[str, dict]:
    if isinstance(error, AuthorizationDenied):
        return "system_access_denied", {}
    message = str(error)
    return _RESOURCE_ERRORS.get(message, "admin_resource_error"), {"detail": message[:180]}


async def _show_resource(callback: CallbackQuery, resource_id: int, *, answer: bool = True) -> None:
    resource = get_managed_resource(resource_id)
    if not resource:
        await answer_page(callback, "admin_resource_not_found", show_alert=True)
        return
    if not can_view_resources(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return
    await render_page(callback, "admin_resource", context={"data": _resource_data(resource)},
                      execution=build_telegram_execution_context(callback))
    if answer:
        await callback.answer()


@router.callback_query(F.data == "admin_resources")
async def show_resources(callback: CallbackQuery, state: FSMContext) -> None:
    if not can_view_resources(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return
    resources, total = resource_list(status="active")
    await state.set_state(AdminStates.admin_menu)
    await render_page(callback, "admin_resources", context={"data": {
        "resources": [_resource_data(resource) for resource in resources],
        "total": total,
    }}, execution=build_telegram_execution_context(callback))
    await callback.answer()


@router.callback_query(F.data.startswith("admin_account_resources:"))
async def show_user_resources(callback: CallbackQuery) -> None:
    if not can_view_users(callback.from_user.id) or not can_view_resources(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return
    try:
        owner_user_id = int(callback.data.split(":", 1)[1])
    except (AttributeError, TypeError, ValueError):
        await answer_page(callback, "admin_user_invalid", show_alert=True)
        return
    owner = get_user_by_id(owner_user_id)
    if not owner:
        await answer_page(callback, "admin_user_not_found", show_alert=True)
        return
    resources, total = resource_list(status="active", owner_user_id=int(owner["id"]))
    await render_page(callback, "admin_user_resources", context={"data": {
        "owner_user_id": owner_user_id, "total": total,
        "resources": [_resource_data(resource) for resource in resources],
    }}, execution=build_telegram_execution_context(callback))
    await callback.answer()


@router.callback_query(F.data == "admin_resource_add")
async def start_resource_binding(callback: CallbackQuery, state: FSMContext) -> None:
    if not can_manage_resources(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return
    await state.set_state(AdminStates.resource_waiting_reference)
    await render_page(callback, "admin_resource_bind", execution=build_telegram_execution_context(callback))
    await callback.answer()


@router.message(AdminStates.resource_waiting_reference, ~F.text.startswith("/"))
async def process_resource_binding(message: Message, state: FSMContext) -> None:
    if not message.from_user or not can_manage_resources(message.from_user.id):
        return
    execution = build_telegram_execution_context(message)
    try:
        reference = parse_resource_reference(get_message_text_for_storage(message, "plain"))
        resource = await bind_resource(
            ControlledTelegramReads(message.bot), actor_id=execution.actor_id, reference=reference,
        )
    except (AuthorizationDenied, ValueError) as exc:
        page_key, data = _resource_error(exc)
        await render_page(message, page_key, context={"data": data}, force_new=True, execution=execution)
        return
    await state.set_state(AdminStates.admin_menu)
    await render_page(message, "admin_resource", context={"data": {
        **_resource_data(resource), "just_bound": True,
    }}, force_new=True, execution=execution)


@router.callback_query(F.data.startswith("admin_resource_view:"))
async def show_resource(callback: CallbackQuery) -> None:
    try:
        resource_id = int(callback.data.split(":", 1)[1])
    except (AttributeError, TypeError, ValueError):
        await answer_page(callback, "admin_resource_invalid", show_alert=True)
        return
    await _show_resource(callback, resource_id)


@router.callback_query(F.data.startswith("admin_resource_verify:"))
async def refresh_resource(callback: CallbackQuery) -> None:
    try:
        resource_id = int(callback.data.split(":", 1)[1])
        result = await verify_resource(
            ControlledTelegramReads(callback.bot),
            actor_id=build_telegram_execution_context(callback).actor_id,
            resource_id=resource_id,
        )
    except (AttributeError, TypeError, ValueError, AuthorizationDenied) as exc:
        page_key, data = _resource_error(exc)
        await answer_page(callback, page_key, context={"data": data}, show_alert=True)
        return
    if not result.get("ok"):
        await answer_page(callback, "admin_resource_unverified", show_alert=True)
        await _show_resource(callback, resource_id, answer=False)
        return
    await _show_resource(callback, resource_id)


@router.callback_query(F.data.startswith("admin_resource_archive:"))
async def archive_resource_handler(callback: CallbackQuery) -> None:
    try:
        resource_id = int(callback.data.split(":", 1)[1])
        changed = archive_resource(
            actor_id=build_telegram_execution_context(callback).actor_id, resource_id=resource_id,
        )
    except (AttributeError, TypeError, ValueError, AuthorizationDenied) as exc:
        page_key, data = _resource_error(exc)
        await answer_page(callback, page_key, context={"data": data}, show_alert=True)
        return
    if not changed:
        await answer_page(callback, "admin_resource_not_found", show_alert=True)
        return
    await answer_page(callback, "admin_resource_archived_notice")
    resources, total = resource_list(status="active")
    await render_page(callback, "admin_resources", context={"data": {
        "resources": [_resource_data(resource) for resource in resources],
        "total": total,
    }}, execution=build_telegram_execution_context(callback))


__all__ = ["router"]
