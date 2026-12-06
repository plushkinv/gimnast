"""Basic user entry points for the clean platform foundation."""

from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.filters import Command, CommandObject, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from database.requests import get_or_create_user, get_setting, is_user_banned
from bot.adapters.telegram.context import build_telegram_execution_context
from bot.utils.admin_navigation import can_open_admin_landing
from bot.utils.page_renderer import render_page
from bot.utils.user_pages import render_access_blocked_page


logger = logging.getLogger(__name__)
router = Router()


async def _render_main_page(target, *, force_new: bool = False) -> bool:
    user_id = int(target.from_user.id)
    execution = build_telegram_execution_context(target)
    from bot.services.authorization import actor_has_permission
    from bot.services.bot_templates import setup_completed, template_installation_status, template_status_page

    if actor_has_permission(execution.actor_id, "core.admin.access"):
        completed = setup_completed()
        progress = template_installation_status()
        if progress and (progress["state"] == "pending" or (not completed and progress["state"] == "failed")):
            page, data = template_status_page(progress)
            return await render_page(target, page, context={"data": data}, execution=execution, force_new=force_new) is not None
        if not completed:
            from bot.handlers.admin.bot_templates import show_bot_templates
            return await show_bot_templates(target, execution=execution, force_new=force_new) is not None
    from bot.adapters.telegram.forms import find_open_form_session

    message = target.message if isinstance(target, CallbackQuery) else target
    chat = getattr(message, "chat", None)
    open_form = (
        find_open_form_session(
            actor_telegram_id=user_id,
            chat_id=int(chat.id),
            thread_id=int(getattr(message, "message_thread_id", None) or 0),
        )
        if chat is not None and getattr(chat, "id", None) is not None
        else None
    )
    rendered = await render_page(
        target,
        "main",
        visibility={"catalog": get_setting("catalog_enabled", "1") == "1"},
        context={"telegram_id": user_id, "data": {
            "has_open_form": open_form is not None,
            "can_admin": can_open_admin_landing(execution=execution),
            "can_customize": actor_has_permission(execution.actor_id, "core.admin.access")
                            and actor_has_permission(execution.actor_id, "core.customization.manage"),
        }},
        force_new=force_new,
        execution=execution,
    )
    return rendered is not None


@router.message(Command("start"), StateFilter("*"))
async def cmd_start(message: Message, state: FSMContext, command: CommandObject) -> None:
    user, _ = get_or_create_user(
        message.from_user.id,
        message.from_user.username,
        first_name=message.from_user.first_name,
        last_name=message.from_user.last_name,
    )
    if user.get("is_banned"):
        await render_access_blocked_page(message, force_new=True)
        return
    await state.clear()
    if command.args:
        if command.args == "shop_providers":
            from bot.handlers.admin.payment_setup import show_provider_list
            await show_provider_list(message, force_new=True)
            return
        if command.args.startswith("bill1-"):
            from bot.handlers.user.orders import show_payment_deep_link
            from bot.services.seller_payment import confirm_seller_return
            execution = build_telegram_execution_context(message)
            try:
                intent = await confirm_seller_return(command.args, execution=execution)
            except (ValueError, PermissionError):
                await render_page(message, "system_invalid_request", execution=execution, force_new=True)
                return
            await show_payment_deep_link(message, "payment_" + intent, force_new=True)
            return
        from bot.handlers.user.referrals import bind_referral_deep_link

        if await bind_referral_deep_link(message, command.args):
            await _render_main_page(message, force_new=True)
            return
        from bot.handlers.user.orders import (
            show_payment_deep_link,
            show_promo_deep_link,
        )

        if await show_payment_deep_link(message, command.args, force_new=True):
            return

        if await show_promo_deep_link(message, command.args, force_new=True):
            return
        from bot.handlers.user.catalog import show_catalog_deep_link

        if await show_catalog_deep_link(message, command.args, force_new=True):
            return
    await _render_main_page(message, force_new=True)


@router.callback_query(F.data == "start")
async def callback_start(callback: CallbackQuery, state: FSMContext) -> None:
    if is_user_banned(callback.from_user.id):
        await render_access_blocked_page(callback)
        await callback.answer()
        return
    await state.clear()
    await _render_main_page(callback)
    await callback.answer()


async def _render_help_page(target, *, force_new: bool = False) -> None:
    await render_page(target, "help", force_new=force_new)


@router.message(Command("help"))
async def cmd_help(message: Message, state: FSMContext) -> None:
    if is_user_banned(message.from_user.id):
        await render_access_blocked_page(message, force_new=True)
        return
    await state.clear()
    await _render_help_page(message, force_new=True)


@router.callback_query(F.data == "help")
async def help_handler(callback: CallbackQuery) -> None:
    await _render_help_page(callback)
    await callback.answer()


async def _render_show_id_page(target, *, force_new: bool = False) -> None:
    await render_page(
        target,
        "show_id",
        context={"telegram_id": int(target.from_user.id)},
        force_new=force_new,
    )


@router.message(Command("id"))
async def cmd_id(message: Message) -> None:
    await _render_show_id_page(message, force_new=True)


@router.callback_query(F.data == "show_id")
async def show_id_handler(callback: CallbackQuery) -> None:
    await _render_show_id_page(callback)
    await callback.answer()


@router.callback_query(F.data.in_({"noop", "dismiss_msg"}))
async def harmless_callback(callback: CallbackQuery) -> None:
    if callback.data == "dismiss_msg":
        try:
            await callback.message.delete()
        except Exception:
            logger.debug("Dismissed message was already unavailable", exc_info=True)
    await callback.answer()


__all__ = ["router"]
