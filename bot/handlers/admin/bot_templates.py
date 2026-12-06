"""Explicit initial setup and later application of shipped bot configurations."""
from __future__ import annotations

import logging
import uuid

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.adapters.telegram.context import build_telegram_execution_context
from bot.services.authorization import require_permission
from bot.services.bot_templates import (
    list_templates, load_template, missing_template_extensions,
    schedule_template_application, setup_completed, template_installation_status, template_status_page,
)
from bot.utils.page_renderer import render_page


logger = logging.getLogger(__name__)
router = Router()


@router.callback_query(F.data == 'admin_bot_setup_telegram')
async def telegram_only_setup(callback: CallbackQuery, state: FSMContext):
    from bot.services.bot_templates import complete_telegram_setup
    execution = build_telegram_execution_context(callback)
    try:
        complete_telegram_setup(execution=execution)
    except ValueError:
        await show_bot_templates(callback, execution=execution)
    except PermissionError:
        await render_page(callback, 'system_access_denied', execution=execution)
    else:
        await state.clear()
        await render_page(callback, 'admin_home', execution=execution)
    await callback.answer()


@router.message(Command("export_bot_bundle"))
async def export_bot_bundle(message: Message):
    """Hidden administrative command; no menu entry or public command registration."""
    from bot.services.bot_bundles import schedule_bundle_export

    execution = build_telegram_execution_context(message)
    try:
        result = schedule_bundle_export(execution=execution)
    except PermissionError:
        await render_page(message, "system_access_denied", execution=execution)
    except Exception as exc:
        logger.warning("Bot bundle export was not scheduled: %s", type(exc).__name__)
        from bot.services.bot_bundles import bundle_error_code, bundle_error_context

        await render_page(message, "admin_bot_bundle_error", execution=execution,
                          context={"data": bundle_error_context(bundle_error_code(exc))})
    else:
        await render_page(message, "admin_bot_bundle_scheduled", execution=execution,
                          context={"data": {"request_id": result["request_id"]}})


@router.message(Command("import_bot_bundle"))
async def import_bot_bundle(message: Message, command: CommandObject, state: FSMContext):
    """Review an attached/replied ZIP or an explicitly staged local artifact."""
    from bot.services.bot_bundles import (
        bundle_error_code, bundle_error_context, receive_bundle_document, review_bundle_import,
    )

    execution = build_telegram_execution_context(message)
    try:
        require_permission(execution.require_actor(), "core.system.manage")
        require_permission(execution.require_actor(), "core.extensions.manage")
        if message.chat.id != message.from_user.id:
            raise ValueError("bundle_private_chat_required")
        await state.clear()
        artifact_path = (command.args or "").strip()
        document = message.document or (message.reply_to_message.document if message.reply_to_message else None)
        if not artifact_path and document is None:
            await render_page(message, "admin_bot_bundle_import_help", execution=execution)
            return
        if not artifact_path:
            artifact_path = await receive_bundle_document(message.bot, document, execution=execution)
        review = await review_bundle_import(execution=execution, artifact_path=artifact_path)
        nonce = uuid.uuid4().hex
        await state.update_data(bot_bundle_import={"artifact_path": artifact_path,
                                                  "fingerprint": review["fingerprint"], "nonce": nonce})
    except PermissionError:
        await render_page(message, "system_access_denied", execution=execution)
    except Exception as exc:
        logger.warning("Bot bundle review failed: %s", type(exc).__name__)
        await render_page(message, "admin_bot_bundle_error", execution=execution,
                          context={"data": bundle_error_context(bundle_error_code(exc))})
    else:
        await render_page(message, "admin_bot_bundle_import_review", execution=execution,
                          context={"data": {**review, "nonce": nonce}})


@router.callback_query(F.data.startswith("admin_bundle_import:"))
async def confirm_bundle_import(callback: CallbackQuery, state: FSMContext):
    from bot.services.bot_bundles import bundle_error_code, bundle_error_context, schedule_bundle_import

    execution = build_telegram_execution_context(callback)
    pending = (await state.get_data()).get("bot_bundle_import")
    if not pending or pending.get("nonce") != callback.data.split(":", 1)[1]:
        await render_page(callback, "system_action_unavailable", execution=execution)
        await callback.answer()
        return
    try:
        result = schedule_bundle_import(execution=execution, artifact_path=pending["artifact_path"],
                                        fingerprint=pending["fingerprint"])
    except PermissionError:
        await render_page(callback, "system_access_denied", execution=execution)
    except Exception as exc:
        logger.warning("Bot bundle import was not scheduled: %s", type(exc).__name__)
        await render_page(callback, "admin_bot_bundle_error", execution=execution,
                          context={"data": bundle_error_context(bundle_error_code(exc))})
    else:
        await state.clear()
        await render_page(callback, "admin_bot_bundle_import_scheduled", execution=execution,
                          context={"data": {"request_id": result["request_id"]}})
    await callback.answer()


@router.callback_query(F.data == "admin_bundle_cancel")
async def cancel_bundle_import(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await render_page(callback, "admin_bot_bundle_import_help", execution=build_telegram_execution_context(callback))
    await callback.answer()


async def show_bot_templates(target, *, execution, force_new: bool = False, offset: int = 0):
    require_permission(execution.require_actor(), "core.admin.access")
    progress = template_installation_status()
    if progress and progress["state"] == "pending":
        page, data = template_status_page(progress)
        return await render_page(target, page, execution=execution, force_new=force_new, context={"data": data})
    items = list_templates()
    offset = max(0, min(offset, max(0, len(items) - 1)))
    return await render_page(target, "admin_bot_templates", execution=execution, force_new=force_new,
                             context={"data": {
                                 "initial": not setup_completed(), "items": [
                                     {key: item[key] for key in ("id", "title", "version")}
                                     for item in items[offset:offset + 10]
                                 ],
                                 "has_previous": offset > 0, "previous": max(0, offset - 10),
                                 "has_next": offset + 10 < len(items), "next": offset + 10,
                             }})


@router.callback_query(F.data.startswith("admin_bot_templates"))
async def template_list(callback: CallbackQuery, state: FSMContext):
    execution = build_telegram_execution_context(callback)
    try:
        await state.clear()
        offset = int(callback.data.split(":", 1)[1]) if ":" in callback.data else 0
        await show_bot_templates(callback, execution=execution, offset=offset)
    except (PermissionError, ValueError):
        await render_page(callback, "system_action_unavailable", execution=execution)
    await callback.answer()


async def _show_pending(callback, execution):
    progress = template_installation_status()
    if not progress or progress["state"] != "pending":
        return False
    page, data = template_status_page(progress)
    await render_page(callback, page, execution=execution, context={"data": data})
    await callback.answer()
    return True


@router.callback_query(F.data.startswith("admin_bot_template:"))
async def template_review(callback: CallbackQuery, state: FSMContext):
    execution = build_telegram_execution_context(callback)
    try:
        require_permission(execution.require_actor(), "core.admin.access")
        if await _show_pending(callback, execution):
            return
        package = load_template(callback.data.split(":", 1)[1])
        nonce = uuid.uuid4().hex
        missing = missing_template_extensions(package)
        await state.update_data(bot_template_request={
            "template_id": package["id"], "fingerprint": package["fingerprint"], "request_id": nonce,
        })
        await render_page(callback, "admin_bot_template_review", execution=execution, context={"data": {
            "title": package["title"], "version": package["version"], "description": package["description"],
            "changes": [{"text": item} for item in package["changes"]], "nonce": nonce,
            "ready": not missing, "missing": [{"id": item} for item in missing],
        }})
    except (PermissionError, ValueError, OSError):
        await render_page(callback, "system_action_unavailable", execution=execution)
    await callback.answer()


@router.callback_query(F.data.startswith("admin_bot_template_apply:"))
async def template_apply(callback: CallbackQuery, state: FSMContext):
    execution = build_telegram_execution_context(callback)
    if await _show_pending(callback, execution):
        return
    pending = (await state.get_data()).get("bot_template_request")
    if not pending or pending.get("request_id") != callback.data.split(":", 1)[1]:
        await render_page(callback, "system_action_unavailable", execution=execution)
        await callback.answer()
        return
    try:
        result = schedule_template_application(**pending, execution=execution)
    except Exception as exc:
        logger.warning("Bot template application was not scheduled: %s", type(exc).__name__)
        await render_page(callback, "admin_bot_template_unavailable", execution=execution)
    else:
        await state.clear()
        page, data = template_status_page({"template_id": pending["template_id"],
                                           "state": "pending" if result.get("scheduled") else "ready"})
        await render_page(callback, page, execution=execution, context={"data": data})
    await callback.answer()
