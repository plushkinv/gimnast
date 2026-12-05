"""Telegram callback adapter for persistent server-side action references."""

from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.types import CallbackQuery

from bot.services.interactions import ACTION_CALLBACK_PREFIX, resolve_action_reference
from bot.utils.interaction_actions import (
    InteractionActionContext,
    dispatch_interaction_action,
)
from bot.adapters.telegram.page_delivery import answer_page


logger = logging.getLogger(__name__)
router = Router()


@router.callback_query(F.data.startswith(ACTION_CALLBACK_PREFIX))
async def interaction_action_callback(callback: CallbackQuery) -> None:
    message = callback.message
    chat = getattr(message, "chat", None)
    actor = callback.from_user
    if message is None or chat is None or actor is None:
        await answer_page(callback, "interaction_stale")
        return
    resolution = resolve_action_reference(
        callback.data,
        actor_telegram_id=actor.id,
        chat_id=chat.id,
        thread_id=getattr(message, "message_thread_id", None) or 0,
        message_id=message.message_id,
    )
    if not resolution.ready:
        logger.info("Interaction callback rejected: status=%s", resolution.status)
        await answer_page(callback, "interaction_stale")
        return
    try:
        result = await dispatch_interaction_action(
            InteractionActionContext(
                callback=callback,
                session=resolution.session or {},
                action_key=resolution.action_key or "",
                params=resolution.params or {},
            )
        )
    except Exception as exc:
        logger.warning("Interaction action failed safely: %s", exc)
        await answer_page(callback, "action_unavailable")
        return
    if result.answer_text_key:
        page_key = {
            "interaction.stale_callback": "interaction_stale",
            "interaction.action_unavailable": "action_unavailable",
            "interaction.action_done": "interaction_done",
        }.get(result.answer_text_key, "action_unavailable")
        await answer_page(callback, page_key, show_alert=result.show_alert)
    else:
        await callback.answer()


__all__ = ["router"]
