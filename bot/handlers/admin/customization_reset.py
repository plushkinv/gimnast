"""Hidden administrator flow for resetting the customization layer."""

from __future__ import annotations

import asyncio
from pathlib import Path

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.adapters.telegram.context import build_telegram_execution_context
from bot.adapters.telegram.page_delivery import answer_page
from bot.services.customization_reset import (
    custom_reset_confirmation_phrase,
    CustomizationResetReport, run_customization_reset_for_bot,
)
from bot.states.admin_states import AdminStates
from bot.utils.admin import can_customize as is_admin
from bot.utils.page_renderer import render_page
from bot.utils.text import get_message_text_for_storage

router = Router()
_CUSTOM_RESET_LOCK = asyncio.Lock()


def _report_data(report: CustomizationResetReport) -> dict:
    data = {
        "dry_run": report.dry_run,
        "has_backups": bool(report.backup_paths),
        "backups": [{"value": Path(path).as_posix()} for path in report.backup_paths],
    }
    for key, values in (("database", report.db_actions), ("files", report.file_actions), ("runtime", report.runtime_actions)):
        data[f"has_{key}"] = bool(values)
        data[key] = [{"value": value} for value in values[:18]]
        data[f"{key}_more"] = max(len(values) - 18, 0)
    return data


async def _deny(target: Message | CallbackQuery) -> None:
    if isinstance(target, CallbackQuery):
        await answer_page(target, "system_access_denied", show_alert=True)
    else:
        await render_page(target, "system_access_denied", force_new=True, execution=build_telegram_execution_context(target))


@router.message(Command("custom_reset"))
async def show_custom_reset_preview(message: Message, state: FSMContext) -> None:
    if not message.from_user or not is_admin(message.from_user.id):
        await _deny(message)
        return
    await state.clear()
    execution = build_telegram_execution_context(message)
    try:
        report = await run_customization_reset_for_bot(dry_run=True)
    except Exception as exc:
        await render_page(message, "admin_custom_reset_unavailable", context={"data": {"detail": str(exc)}}, force_new=True, execution=execution)
        return
    await render_page(message, "admin_custom_reset_report", context={"data": _report_data(report)}, force_new=True, execution=execution)


@router.callback_query(F.data == "admin_custom_reset_confirm")
async def ask_custom_reset_phrase(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not is_admin(callback.from_user.id):
        await _deny(callback)
        return
    execution = build_telegram_execution_context(callback)
    phrase = custom_reset_confirmation_phrase(execution.locale)
    await state.update_data(reset_confirmation_phrase=phrase)
    await state.set_state(AdminStates.custom_reset_confirm_phrase)
    await render_page(callback, "admin_custom_reset_confirm", context={"data": {
        "phrase": phrase,
    }}, execution=build_telegram_execution_context(callback))
    await callback.answer()


@router.callback_query(F.data == "admin_custom_reset_cancel")
async def cancel_custom_reset(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not is_admin(callback.from_user.id):
        await _deny(callback)
        return
    await state.clear()
    await render_page(callback, "admin_custom_reset_cancelled", execution=build_telegram_execution_context(callback))
    await callback.answer()


@router.message(AdminStates.custom_reset_confirm_phrase, F.text)
async def apply_custom_reset(message: Message, state: FSMContext) -> None:
    if not message.from_user or not is_admin(message.from_user.id):
        await state.clear()
        await _deny(message)
        return
    execution = build_telegram_execution_context(message)
    phrase = get_message_text_for_storage(message, "plain")
    expected = (await state.get_data()).get("reset_confirmation_phrase")
    if expected is None:
        expected = custom_reset_confirmation_phrase(execution.locale)
    if phrase != expected:
        await render_page(message, "admin_custom_reset_phrase_invalid", context={"data": {
            "phrase": expected,
        }}, force_new=True, execution=execution)
        return
    if _CUSTOM_RESET_LOCK.locked():
        await render_page(message, "admin_custom_reset_busy", force_new=True, execution=execution)
        return
    progress = await render_page(message, "admin_custom_reset_progress", force_new=True, execution=execution)
    async with _CUSTOM_RESET_LOCK:
        try:
            report = await run_customization_reset_for_bot(dry_run=False, admin_id=message.from_user.id)
        except Exception as exc:
            await state.clear()
            await render_page(progress or message, "admin_custom_reset_failed", context={"data": {"detail": str(exc)}}, execution=execution)
            return
    await state.clear()
    await render_page(progress or message, "admin_custom_reset_scheduled", context={"data": {"request_id": report.request_id}}, execution=execution)
