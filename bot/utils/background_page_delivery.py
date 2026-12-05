"""Shared transport adapter for database-backed background user pages."""
from __future__ import annotations

import logging
from dataclasses import replace
from typing import Any, Mapping

from aiogram.types import Message

logger = logging.getLogger(__name__)


async def send_background_page(
    bot: Any,
    *,
    telegram_id: int,
    request_id: str,
    page_key: str,
    context: Mapping[str, Any],
) -> Message | None:
    """Prepare and send one stored page without rerunning its guards or hooks."""
    from bot.utils.delivery import is_bot_blocked_error
    from bot.adapters.telegram.context import build_telegram_execution_context
    from bot.utils.page_renderer import PreparedPageRender, prepare_page_render
    from bot.utils.text import send_media_or_text
    from database.requests import mark_user_bot_blocked

    render_context = dict(context)
    render_context["telegram_id"] = int(telegram_id)
    try:
        execution = build_telegram_execution_context(
            telegram_id=int(telegram_id), request_id=request_id,
        )
        execution = replace(execution, source_metadata={
            **dict(execution.source_metadata), "chat_id": int(telegram_id), "thread_id": 0,
        })
        prepared = await prepare_page_render(
            bot, page_key, context=render_context, execution=execution,
        )
        if not isinstance(prepared, PreparedPageRender) or prepared.page_key != page_key:
            logger.info(
                "Background page skipped by page flow page=%s order=%s",
                page_key,
                render_context.get("order_id"),
            )
            return None
        message = await send_media_or_text(
            bot,
            chat_id=int(telegram_id),
            text=prepared.text,
            media=prepared.media,
            media_type=prepared.media_type,
            reply_markup=prepared.reply_markup,
        )
        if (
            prepared.interaction_session_id
            and prepared.interaction_session_version
            and getattr(message, "message_id", None) is not None
        ):
            from bot.services.interactions import bind_interaction_render

            bind_interaction_render(
                session_id=prepared.interaction_session_id,
                session_version=prepared.interaction_session_version,
                message_id=int(message.message_id),
                tokens=prepared.action_ref_tokens,
            )
        return message
    except Exception as error:
        if is_bot_blocked_error(error):
            mark_user_bot_blocked(int(telegram_id))
        logger.warning(
            "Failed to deliver background page=%s order=%s: %s",
            page_key,
            render_context.get("order_id"),
            type(error).__name__,
        )
        return None


__all__ = ["send_background_page"]
