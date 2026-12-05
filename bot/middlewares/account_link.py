"""Intercept linking before Telegram context creation can create an account."""
import re
import uuid

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message

from bot.application.account_links import telegram_action
from bot.application.authentication_errors import AuthenticationError
from bot.application.context import ExecutionContext
from bot.utils.page_renderer import render_page


class AccountLinkMiddleware(BaseMiddleware):
    async def __call__(self, handler, event, data):
        action, token = None, None
        if isinstance(event, Message):
            matched = re.fullmatch(r'/start(?:@[A-Za-z0-9_]+)? link_([A-Za-z0-9_-]{32})', event.text or '')
            if matched:
                action, token = 'inspect', matched[1]
            message = event
        elif isinstance(event, CallbackQuery):
            matched = re.fullmatch(r'account_link:(confirm|cancel):([A-Za-z0-9_-]{32})', event.data or '')
            if matched:
                action, token = matched[1], matched[2]
            message = event.message
        else:
            return await handler(event, data)
        if action is None:
            return await handler(event, data)
        if not message or message.chat.type != 'private' or not event.from_user or message.chat.id != event.from_user.id:
            if isinstance(event, CallbackQuery):
                await event.answer()
            return None
        page, values = 'account_link_invalid', {}
        bot = data['bot']
        try:
            values = telegram_action(token, event.from_user.model_dump(), bot_id=bot.id, action=action)
            page = {'inspect': 'account_link_confirm', 'confirm': 'account_link_confirmed', 'cancel': 'account_link_cancelled'}[action]
        except AuthenticationError:
            pass
        if isinstance(event, CallbackQuery):
            await event.answer()
        identity = 'link:' + uuid.uuid4().hex
        # No internal actor exists yet. An explicit actorless public page avoids
        # get_or_create_user, referral attribution and welcome business effects.
        execution = ExecutionContext(None, 'telegram', identity, identity,
            source_metadata={'chat_id': message.chat.id, 'telegram_id': event.from_user.id})
        return await render_page(event, page_key=page, context={'data': {**values, 'token': token}}, execution=execution)
