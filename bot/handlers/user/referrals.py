"""User referral overview and one-time deep-link binding."""

from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message

from bot.utils.page_renderer import render_page
from bot.services.money import format_minor


from bot.adapters.telegram.context import build_telegram_execution_context
from bot.services.marketing import (
    bind_referral,
    ensure_referral_code,
    get_referral_overview,
)


from database.requests import get_setting


router = Router()


async def show_referral_overview(
    target: CallbackQuery | Message,
    *,
    force_new: bool = False,
) -> None:
    execution = build_telegram_execution_context(target)
    ensure_referral_code(execution)
    overview = get_referral_overview(execution)
    enabled = get_setting("referral_program_enabled", "0") == "1"
    await render_page(
        target,
        "referral",
        context={
            "referral_code": overview["referral_code"],
            "referral_direct_count": int(overview["direct_referrals"]),
            "data": {"enabled": enabled, "rewards": [
                {"status": row.get("status"), "count": int(row.get("count") or 0),
                 "amount": format_minor(int(row.get("amount_minor") or 0), row["currency"]).rsplit(" ", 1)[0],
                 "currency": str(row["currency"]),
                 "states": {key: row.get("status") == key for key in ("pending", "applied", "skipped", "failed")}}
                for row in overview.get("rewards") or []]},
        },
        force_new=force_new,
        execution=execution,
    )


async def bind_referral_deep_link(message: Message, start_param: str) -> bool:
    value = str(start_param or "")
    if not value.startswith("ref_"):
        return False
    if get_setting("referral_program_enabled", "0") != "1":
        await render_page(message, "referral_disabled", force_new=True)
        return True
    try:
        _, created = bind_referral(build_telegram_execution_context(message), value[4:])
    except (KeyError, TypeError, ValueError):
        await render_page(message, "referral_link_unavailable", force_new=True)
        return True
    if created:
        await render_page(message, "referral_bound", force_new=True)
    return True


@router.message(Command("referral"))
async def referral_command(message: Message) -> None:
    await show_referral_overview(message, force_new=True)


@router.callback_query(F.data == "referral")
async def referral_callback(callback: CallbackQuery) -> None:
    await show_referral_overview(callback)
    await callback.answer()


__all__ = ["bind_referral_deep_link", "router", "show_referral_overview"]
