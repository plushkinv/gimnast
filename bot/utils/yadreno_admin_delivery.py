"""Rich, HTML and file delivery for release-owned assistant screens."""
from __future__ import annotations

import logging
import re
from dataclasses import replace
from typing import Any

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InputRichMessage, Message

from bot.application.context import ExecutionContext
from bot.utils.text import html_to_plain_text, safe_edit_or_send, send_media_or_text
from bot.utils.yadreno_admin_pages import prepare_screen, yadreno_page_data

logger = logging.getLogger(__name__)


def delivery_destination(execution):
    metadata = execution.source_metadata
    if type(metadata.get('chat_id')) is int:
        return metadata['chat_id'], metadata.get('thread_id') or None
    return None


async def _deliver_documents(bot, final, execution):
    request = getattr(final, 'image_request', None)
    if request is None:
        return
    from bot.services.yadreno_admin_images import ImageError, deliver_documents
    from database.requests import get_yadreno_admin_api_key
    from bot.utils.admin import can_use_yadreno_admin
    if not can_use_yadreno_admin(request.author):
        return
    errors = final.attachment_errors + await deliver_documents(
        bot, request, get_yadreno_admin_api_key() or '', final.attachments)
    if errors:
        try:
            destination = request.binding()['transfer']['destination']
        except ImageError:
            return
        if not destination:
            return
        from bot.adapters.telegram.context import build_telegram_execution_context
        author = build_telegram_execution_context(telegram_id=request.author, request_id=execution.request_id)
        author = replace(author, source_metadata={**author.source_metadata, 'chat_id': destination[0],
                                                  'thread_id': destination[1] or 0})
        prepared = prepare_screen('yaa_originals_unconfirmed', context={'data': {'count': errors}}, execution=author)
        await send_media_or_text(bot, chat_id=destination[0], message_thread_id=destination[1],
                                 text=prepared.text, reply_markup=prepared.reply_markup)


def _rich_literal(text: str) -> str:
    """Escape a prepared plain footer as literal Rich Markdown text."""
    return re.sub(r"([\\\x60*{}\[\]()<>#+.!_|~=\-])", r"\\\1", text)


def _prepare_final(final, topic_id: int, execution: ExecutionContext, footer_page: str | None):
    from bot.services.authorization import require_permission
    require_permission(execution.require_actor(), "core.admin.access")
    footer_html = prepare_screen(footer_page, execution=execution).text if footer_page else ""
    from bot.services.yadreno_admin import YADRENO_ADMIN_BROADCAST_TOPIC_ID

    data = yadreno_page_data(
        topic_id, controls="broadcast" if topic_id == YADRENO_ADMIN_BROADCAST_TOPIC_ID else "agent",
        active_request=False, body=final.content, footer=footer_html,
        viewer_url=final.viewer_url if topic_id != YADRENO_ADMIN_BROADCAST_TOPIC_ID else None,
    )
    prepared = prepare_screen("yaa_final", context={"data": data}, execution=execution)
    rich = None
    if final.rich_markdown and prepared.text == final.content + footer_html:
        rich = final.rich_markdown
        if footer_html:
            whitespace = footer_html[:len(footer_html) - len(footer_html.lstrip())]
            rich += whitespace + _rich_literal(html_to_plain_text(footer_html))
    return prepared, rich


async def edit_or_send_yadreno_admin_final(
    message: Message, *, final: Any, topic_id: int, execution: ExecutionContext,
    footer_page: str | None = None,
) -> Message:
    """Keep Rich only when the prepared wrapper preserves the authored body."""
    prepared, rich = _prepare_final(final, topic_id, execution, footer_page)
    delivered = None
    if rich:
        try:
            result = await message.edit_text(text=None, parse_mode=None, rich_message=InputRichMessage(markdown=rich),
                                             reply_markup=prepared.reply_markup)
            delivered = result if isinstance(result, Message) else message
        except (TelegramBadRequest, AttributeError, TypeError):
            logger.info("Yadreno Admin Rich edit rejected; delivering HTML")
    if delivered is None:
        delivered = await safe_edit_or_send(message, prepared.text, reply_markup=prepared.reply_markup)
    if getattr(final, 'image_request', None):
        await _deliver_documents(message.bot, final, execution)
    return delivered


async def send_yadreno_admin_final(
    bot: Any, *, chat_id: int, final: Any, topic_id: int, execution: ExecutionContext,
    footer_page: str | None = None,
) -> Message:
    """Deliver a recovered final using the same release-owned interface."""
    prepared, rich = _prepare_final(final, topic_id, execution, footer_page)
    thread = execution.source_metadata.get('thread_id')
    thread_args = {'message_thread_id': thread} if thread else {}
    result = None
    if rich:
        try:
            result = await bot.send_rich_message(
                chat_id=chat_id, rich_message=InputRichMessage(markdown=rich),
                reply_markup=prepared.reply_markup,
                **thread_args,
            )
        except (TelegramBadRequest, AttributeError, TypeError):
            logger.info("Yadreno Admin Rich send rejected; delivering prepared HTML")
    if result is None:
        result = await send_media_or_text(
            bot, chat_id=chat_id, text=prepared.text,
            reply_markup=prepared.reply_markup,
            **thread_args,
        )
    await _deliver_documents(bot, final, execution)
    return result
