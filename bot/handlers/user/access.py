"""Owner-scoped Telegram screens for access grants and usage quotas."""

from __future__ import annotations

from bot.adapters.telegram.context import build_telegram_execution_context
from bot.adapters.telegram.commerce_views import present_access, present_quota

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message

from bot.services.access import (
    get_user_access,
    get_user_quota,
    list_user_accesses,
    list_user_quotas,
)
from bot.utils.user_pages import pagination_data
from bot.utils.page_renderer import render_page


router = Router()
PAGE_SIZE = 8


async def show_accesses(
    target: CallbackQuery | Message,
    *,
    page: int = 0,
    force_new: bool = False,
) -> None:
    safe_page = max(int(page), 0)
    execution = build_telegram_execution_context(target)
    rows, total = list_user_accesses(
        execution,
        offset=safe_page * PAGE_SIZE,
        limit=PAGE_SIZE,
    )
    await render_page(
        target,
        "accesses_list" if rows else "accesses_empty",
        context={"data": {"accesses": [present_access(row, timezone_name=execution.timezone) for row in rows], **pagination_data(safe_page, total, PAGE_SIZE)}},
        force_new=force_new,
    )


async def show_quotas(
    target: CallbackQuery | Message,
    *,
    page: int = 0,
    force_new: bool = False,
) -> None:
    safe_page = max(int(page), 0)
    execution = build_telegram_execution_context(target)
    rows, total = list_user_quotas(
        execution,
        offset=safe_page * PAGE_SIZE,
        limit=PAGE_SIZE,
    )
    await render_page(
        target,
        "quotas_list" if rows else "quotas_empty",
        context={"data": {"quotas": [present_quota(row, timezone_name=execution.timezone) for row in rows], **pagination_data(safe_page, total, PAGE_SIZE)}},
        force_new=force_new,
    )


@router.message(Command("accesses"))
async def accesses_command(message: Message) -> None:
    await show_accesses(message, force_new=True)


@router.callback_query(F.data == "accesses")
async def accesses_callback(callback: CallbackQuery) -> None:
    await show_accesses(callback)
    await callback.answer()


@router.callback_query(F.data.startswith("accesses_page:"))
async def accesses_page(callback: CallbackQuery) -> None:
    raw = str(callback.data or "").partition(":")[2]
    await show_accesses(callback, page=int(raw) if raw.isdigit() else 0)
    await callback.answer()


@router.callback_query(F.data.startswith("access_detail:"))
async def access_detail(callback: CallbackQuery) -> None:
    grant_id = str(callback.data or "").partition(":")[2]
    execution = build_telegram_execution_context(callback)
    access = get_user_access(execution, grant_id)
    view = present_access(access, timezone_name=execution.timezone) or {}
    await render_page(
        callback,
        "access_detail" if access is not None else "access_unavailable",
        context={"access": view, "data": {"access": view}},
    )
    await callback.answer()


@router.message(Command("quotas"))
async def quotas_command(message: Message) -> None:
    await show_quotas(message, force_new=True)


@router.callback_query(F.data == "quotas")
async def quotas_callback(callback: CallbackQuery) -> None:
    await show_quotas(callback)
    await callback.answer()


@router.callback_query(F.data.startswith("quotas_page:"))
async def quotas_page(callback: CallbackQuery) -> None:
    raw = str(callback.data or "").partition(":")[2]
    await show_quotas(callback, page=int(raw) if raw.isdigit() else 0)
    await callback.answer()


@router.callback_query(F.data.startswith("quota_detail:"))
async def quota_detail(callback: CallbackQuery) -> None:
    quota_id = str(callback.data or "").partition(":")[2]
    execution = build_telegram_execution_context(callback)
    quota = get_user_quota(execution, quota_id)
    view = present_quota(quota, timezone_name=execution.timezone) or {}
    await render_page(
        callback,
        "quota_detail" if quota is not None else "quota_unavailable",
        context={"quota": view, "data": {"quota": view}},
    )
    await callback.answer()


__all__ = ["router", "show_accesses", "show_quotas"]
