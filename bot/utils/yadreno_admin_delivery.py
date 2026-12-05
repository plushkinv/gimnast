"""Specialized Rich delivery after common database page preparation."""
from __future__ import annotations

import logging
import re
from dataclasses import replace
from typing import Any

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InputRichMessage, Message

from bot.adapters.telegram.page_delivery import PagePreparationDenied
from bot.application.context import ExecutionContext
from bot.utils.page_renderer import (
    PreparedPageRender, deliver_page_prepare_outcome, prepare_page_render,
)
from bot.utils.text import html_to_plain_text, safe_edit_or_send, send_media_or_text
from bot.utils.yadreno_admin_pages import yadreno_page_data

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
        prepared = await prepare_page_render(bot, 'yaa_originals_unconfirmed',
            context={'data': {'count': errors}}, execution=author)
        if isinstance(prepared, PreparedPageRender) and prepared.page_key == 'yaa_originals_unconfirmed':
            await send_media_or_text(bot, chat_id=destination[0], message_thread_id=destination[1],
                text=prepared.text, media=prepared.media, media_type=prepared.media_type, reply_markup=prepared.reply_markup)


def _bind_background_message(prepared: PreparedPageRender, message: Any) -> None:
    if prepared.interaction_session_id and prepared.interaction_session_version and getattr(message, "message_id", None) is not None:
        from bot.services.interactions import bind_interaction_render

        bind_interaction_render(
            session_id=prepared.interaction_session_id,
            session_version=prepared.interaction_session_version,
            message_id=int(message.message_id), tokens=prepared.action_ref_tokens,
        )


def _rich_literal(text: str) -> str:
    """Escape a prepared plain footer as literal Rich Markdown text."""
    return re.sub(r"([\\\x60*{}\[\]()<>#+.!_|~=\-])", r"\\\1", text)


async def _prepare_final(
    target: Any, final: Any, topic_id: int, execution: ExecutionContext,
    footer_page: str | None,
) -> tuple[PreparedPageRender, str | None, PreparedPageRender | None]:
    footer = None
    if footer_page:
        footer = await prepare_page_render(target, footer_page, execution=execution)
        if not isinstance(footer, PreparedPageRender) or footer.page_key != footer_page:
            raise PagePreparationDenied(f"Yadreno Admin footer unavailable: {footer_page}")
    separate_footer = bool(footer and (
        footer.media or (footer.reply_markup and any(footer.reply_markup.inline_keyboard))
    ))
    footer_html = footer.text if footer and not separate_footer else ""
    from bot.services.yadreno_admin import YADRENO_ADMIN_BROADCAST_TOPIC_ID

    data = yadreno_page_data(
        topic_id, controls="broadcast" if topic_id == YADRENO_ADMIN_BROADCAST_TOPIC_ID else "agent",
        active_request=False, body=final.content, footer=footer_html,
        viewer_url=final.viewer_url if topic_id != YADRENO_ADMIN_BROADCAST_TOPIC_ID else None,
    )
    prepared = await prepare_page_render(target, "yaa_final", context={"data": data}, execution=execution)
    if not isinstance(prepared, PreparedPageRender) or prepared.page_key != "yaa_final":
        raise PagePreparationDenied("Yadreno Admin final unavailable")
    rich = None
    if final.rich_markdown and not prepared.media and prepared.text == final.content + footer_html:
        rich = final.rich_markdown
        if footer_html:
            whitespace = footer_html[:len(footer_html) - len(footer_html.lstrip())]
            rich += whitespace + _rich_literal(html_to_plain_text(footer_html))
    return prepared, rich, footer if separate_footer else None


async def edit_or_send_yadreno_admin_final(
    message: Message, *, final: Any, topic_id: int, execution: ExecutionContext,
    footer_page: str | None = None,
) -> Message:
    """Keep Rich only when the prepared wrapper preserves the authored body."""
    prepared, rich, footer = await _prepare_final(message, final, topic_id, execution, footer_page)

    async def sender(target, text, *, reply_markup=None, media=None, media_type=None, force_new=False):
        if rich:
            try:
                result = await target.edit_text(
                    text=None, parse_mode=None, rich_message=InputRichMessage(markdown=rich),
                    reply_markup=reply_markup,
                )
                return result if isinstance(result, Message) else target
            except (TelegramBadRequest, AttributeError, TypeError):
                logger.info("Yadreno Admin Rich edit rejected; delivering prepared HTML")
        return await safe_edit_or_send(
            target, text, reply_markup=reply_markup, media=media,
            media_type=media_type, force_new=force_new,
        )

    delivered = await deliver_page_prepare_outcome(message, prepared, execution=execution, send_func=sender)
    if footer:
        await deliver_page_prepare_outcome(message, footer, execution=execution, force_new=True)
    if getattr(final, 'image_request', None):
        await _deliver_documents(message.bot, final, execution)
    return delivered.message


async def send_yadreno_admin_final(
    bot: Any, *, chat_id: int, final: Any, topic_id: int, execution: ExecutionContext,
    footer_page: str | None = None,
) -> Message:
    """Deliver a recovered final with the same guards, hooks and wrapper policy."""
    prepared, rich, footer = await _prepare_final(bot, final, topic_id, execution, footer_page)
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
            bot, chat_id=chat_id, text=prepared.text, media=prepared.media,
            media_type=prepared.media_type, reply_markup=prepared.reply_markup,
            **thread_args,
        )
    _bind_background_message(prepared, result)
    if footer:
        footer_message = await send_media_or_text(
            bot, chat_id=chat_id, text=footer.text, media=footer.media,
            media_type=footer.media_type, reply_markup=footer.reply_markup,
            **thread_args,
        )
        _bind_background_message(footer, footer_message)
    await _deliver_documents(bot, final, execution)
    return result
