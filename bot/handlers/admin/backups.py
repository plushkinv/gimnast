"""Manual platform backup and owner-confirmed offline restore."""
import asyncio
import os
from pathlib import Path
import tempfile
import uuid

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, FSInputFile
from bot.adapters.telegram.context import build_telegram_execution_context
from bot.adapters.telegram.page_delivery import answer_page
from bot.services.customization_maintenance import schedule_customization_maintenance
from bot.services.operations_backup import PROJECT_ROOT, _sha256, create_operations_backup
from bot.services.operations_restore import backup_preview, issued_backup, require_restore_owner
from bot.utils.page_renderer import render_page

router = Router()


def _private(callback):
    message = callback.message
    return message and message.chat.type == "private" and message.chat.id == callback.from_user.id


def _owner(callback):
    try:
        require_restore_owner(build_telegram_execution_context(callback))
    except PermissionError:
        return False
    return True


@router.callback_query(F.data == "admin_backups")
async def open_backups(callback: CallbackQuery, state: FSMContext):
    if not _owner(callback):
        return await answer_page(callback, "system_access_denied", show_alert=True)
    await state.clear()
    await render_page(callback, "admin_backups")
    await callback.answer()


@router.callback_query(F.data == "admin_backup_create")
async def create_backup(callback: CallbackQuery):
    if not _private(callback) or not _owner(callback):
        return await answer_page(callback, "system_access_denied", show_alert=True)
    await callback.answer()
    try:
        path = await asyncio.to_thread(create_operations_backup)
        await render_page(callback, "system_backup_document", force_new=True, media_policy="runtime",
                          runtime_media=FSInputFile(path), runtime_media_type="document")
    except Exception as exc:
        await render_page(callback, "system_backup_failed", context={"data": {"error_kind": type(exc).__name__}}, force_new=True)


@router.callback_query(F.data == "admin_backup_preview")
async def preview_restore(callback: CallbackQuery, state: FSMContext):
    execution = build_telegram_execution_context(callback)
    message = callback.message
    if not _private(callback) or not message.from_user or message.from_user.id != callback.bot.id or not message.document:
        return await answer_page(callback, "system_access_denied", show_alert=True)
    try:
        require_restore_owner(execution)
    except PermissionError:
        return await answer_page(callback, "system_access_denied", show_alert=True)
    await callback.answer()
    try:
        path, digest = issued_backup(PROJECT_ROOT, message.document.file_name)
        if not path.exists():
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as pending:
                temp = Path(pending.name)
            try:
                await callback.bot.download(message.document, destination=temp)
                if await asyncio.to_thread(_sha256, temp) != digest:
                    raise ValueError("archive does not match local receipt")
                os.replace(temp, path)
            finally:
                temp.unlink(missing_ok=True)
        data = await asyncio.to_thread(backup_preview, PROJECT_ROOT, path.name)
        nonce = uuid.uuid4().hex
        await state.update_data(backup_restore={"name": path.name, "nonce": nonce, "execution": execution.to_record()})
        await render_page(callback, "admin_backup_preview", context={"data": {**data, "nonce": nonce}},
                          execution=execution, force_new=True)
    except Exception:
        await render_page(callback, "admin_backup_error", execution=execution, force_new=True)


@router.callback_query(F.data.startswith("admin_backup_confirm:"))
async def confirm_restore(callback: CallbackQuery, state: FSMContext):
    execution = build_telegram_execution_context(callback)
    if not _private(callback):
        return await answer_page(callback, "system_access_denied", show_alert=True)
    try:
        require_restore_owner(execution)
    except PermissionError:
        return await answer_page(callback, "system_access_denied", show_alert=True)
    pending = (await state.get_data()).get("backup_restore")
    if not pending or pending["nonce"] != callback.data.split(":", 1)[1]:
        return await answer_page(callback, "system_action_unavailable", show_alert=True)
    await callback.answer()
    try:
        await asyncio.to_thread(schedule_customization_maintenance, "backup_restore",
            {"execution_record": pending["execution"], "name": pending["name"], "operation_id": pending["nonce"]},
            admin_id=callback.from_user.id)
    except Exception:
        await render_page(callback, "admin_backup_error", execution=execution)
        return
    await state.clear()
    await render_page(callback, "admin_backup_scheduled", execution=execution)
