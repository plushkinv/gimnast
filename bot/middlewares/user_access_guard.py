"""Middleware for global user access guards."""
from __future__ import annotations

from typing import Any, Awaitable, Callable, Dict

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message, TelegramObject
from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.adapters.telegram.context import build_telegram_execution_context
from bot.adapters.telegram.page_delivery import answer_page
from bot.utils.page_renderer import render_page
from bot.utils.admin import is_admin
from bot.utils.user_access import UserAccessGuardResult, has_user_access_guards, run_user_access_guards


class UserAccessGuardMiddleware(BaseMiddleware):
    """Runs registered user access guards before user-router handlers."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: Dict[str, Any],
    ) -> Any:
        if not has_user_access_guards():
            return await handler(event, data)

        user = data.get('event_from_user')
        if user is None or getattr(user, 'is_bot', False):
            return await handler(event, data)
        if is_admin(user.id):
            return await handler(event, data)
        # Telegram delivers a completed invoice as a Message.  Access guards
        # may restrict ordinary UI access, but must never prevent the core from
        # recording money that Telegram has already accepted.
        if (
            isinstance(event, Message)
            and getattr(event, "successful_payment", None) is not None
        ):
            return await handler(event, data)
        if _is_bypassed_extension_callback(event):
            return await handler(event, data)

        result = await run_user_access_guards(event, _build_guard_context(event, data))
        if result.allowed:
            return await handler(event, data)

        await _handle_denied(event, result)
        return None


def _is_bypassed_extension_callback(event: TelegramObject) -> bool:
    if not isinstance(event, CallbackQuery):
        return False
    from bot.utils.extension_callbacks import is_extension_access_check_callback

    return is_extension_access_check_callback(event.data)


def _build_guard_context(event: TelegramObject, data: Dict[str, Any]) -> dict[str, Any]:
    user = data.get('event_from_user')
    bot = data.get('bot')
    context: dict[str, Any] = {
        'telegram_id': getattr(user, 'id', None),
        'is_admin': is_admin(user.id) if user else False,
        'event_type': 'callback' if isinstance(event, CallbackQuery) else 'message',
    }
    if isinstance(event, CallbackQuery):
        context['callback_data'] = event.data or ''
        context['message_text'] = ''
    elif isinstance(event, Message):
        context['callback_data'] = ''
        context['message_text'] = event.text or event.caption or ''

    bot_username = getattr(bot, 'my_username', None) or getattr(bot, 'username', None) or ''
    if bot_username:
        context['bot_username'] = bot_username
    return context


async def _handle_denied(event: TelegramObject, result: UserAccessGuardResult) -> None:
    execution = build_telegram_execution_context(event)
    if result.page_key:
        await render_page(
            event,
            page_key=result.page_key,
            context=result.context,
            force_new=isinstance(event, Message),
            execution=execution,
        )
        if isinstance(event, CallbackQuery):
            await event.answer(result.message or None, show_alert=bool(result.message and result.show_alert))
        return

    if not result.message:
        await render_page(
            event,
            page_key='action_unavailable',
            force_new=isinstance(event, Message),
            execution=execution,
        )
        if isinstance(event, CallbackQuery):
            await event.answer()
        return

    context = {"data": {"message": result.message}}
    reply_markup = _build_reply_markup(result)
    if isinstance(event, CallbackQuery):
        if reply_markup and event.message:
            await render_page(event, "extension_access_denied", context=context,
                              append_buttons=reply_markup.inline_keyboard, execution=execution)
            await event.answer()
        else:
            await answer_page(event, "extension_access_denied", context=context,
                              show_alert=result.show_alert, execution=execution)
        return

    if isinstance(event, Message):
        await render_page(event, "extension_access_denied", context=context,
                          append_buttons=reply_markup.inline_keyboard if reply_markup else None,
                          force_new=True, execution=execution)


def _build_reply_markup(result: UserAccessGuardResult):
    if not result.buttons:
        return None
    builder = InlineKeyboardBuilder()
    for row in result.buttons:
        buttons = []
        for button in row:
            if button.get('url'):
                buttons.append(InlineKeyboardButton(text=button['label'], url=button['url']))
            else:
                buttons.append(InlineKeyboardButton(text=button['label'], callback_data=button['callback_data']))
        if buttons:
            builder.row(*buttons)
    return builder.as_markup()


__all__ = ['UserAccessGuardMiddleware']
