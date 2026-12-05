"""Routes a message to exactly one persistent interaction input owner."""

from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject

from bot.services.interactions import InteractionConflict, finish_interaction, get_expected_input_session
from bot.adapters.telegram.extension_inputs import consume_extension_input
from bot.utils.interaction_inputs import (
    InteractionInputContext,
    dispatch_interaction_input,
)


logger = logging.getLogger(__name__)


class InteractionInputMiddleware(BaseMiddleware):
    """Claim non-command message input before FSM/domain handlers can see it."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if isinstance(event, CallbackQuery):
            # The common action resolver must consume its own Cancel reference.
            # Other navigation ends only a simple extension wait, never a Form.
            await _cancel_extension_input(event, data, cancel=not str(event.data or "").startswith("a:"))
            return await handler(event, data)
        if not isinstance(event, Message):
            return await handler(event, data)
        # A Telegram successful-payment update is a system message, not user
        # form input.  It must always reach the core financial finalizer even
        # when the payer has another persistent interaction open.
        if getattr(event, "successful_payment", None) is not None:
            return await handler(event, data)
        command_source = str(
            getattr(event, "text", None) or getattr(event, "caption", None) or ""
        )
        if command_source.startswith("/"):
            await _cancel_extension_input(event, data)
            return await handler(event, data)
        actor = getattr(event, "from_user", None)
        chat = getattr(event, "chat", None)
        if actor is None or chat is None or getattr(actor, "is_bot", False):
            return await handler(event, data)
        session = get_expected_input_session(
            actor_telegram_id=actor.id,
            chat_id=chat.id,
            thread_id=getattr(event, "message_thread_id", None) or 0,
        )
        if session is None:
            return await handler(event, data)
        if session["owner_type"] == "extension" and (session.get("expected_input") or {}).get("kind") == "extension_input":
            state = data.get("state")
            if state is not None:
                await state.clear()
        if (
            session["owner_type"] == "core"
            and session["owner_id"] in {"core.forms", "core.workflows"}
            and session.get("current_message_id") is None
        ):
            from bot.application.interaction_delivery import deliver_initial_prompt
            from database.requests import record_ignored_interaction_message

            record_ignored_interaction_message(str(session["session_id"]),
                expected_version=int(session["version"]), message_id=int(event.message_id))
            await deliver_initial_prompt(str(session["session_id"]))
            return None
        handled, result = await dispatch_interaction_input(
            InteractionInputContext(
                message=event,
                session=session,
                expected_input=session.get("expected_input") or {},
                actor_telegram_id=int(actor.id),
                execution=data.get("execution_context"),
            ),
            extension_adapter=consume_extension_input,
        )
        if handled:
            return result
        logger.warning(
            "Persistent interaction input owner is unavailable: owner=%s interaction=%s",
            session.get("owner_id"),
            session.get("interaction_key"),
        )
        from bot.utils.page_renderer import render_page

        await render_page(event, "action_unavailable", force_new=True)
        return None


async def _cancel_extension_input(event: Any, data: dict[str, Any], *, cancel: bool = True) -> None:
    message = event.message if isinstance(event, CallbackQuery) else event
    actor, chat = getattr(event, "from_user", None), getattr(message, "chat", None)
    if actor is None or chat is None or getattr(actor, "is_bot", False):
        return
    session = get_expected_input_session(
        actor_telegram_id=actor.id, chat_id=chat.id,
        thread_id=getattr(message, "message_thread_id", None) or 0,
    )
    if (
        session is None or session["owner_type"] != "extension"
        or (session.get("expected_input") or {}).get("kind") != "extension_input"
        or session["actor_telegram_id"] != actor.id
    ):
        return
    execution = data.get("execution_context")
    if execution is not None and session["data"].get("request_id") == execution.request_id:
        return
    if cancel:
        try:
            finish_interaction(str(session["session_id"]), expected_version=int(session["version"]), status="canceled")
        except InteractionConflict:
            return
    state = data.get("state")
    if state is not None:
        await state.clear()


__all__ = ["InteractionInputMiddleware"]
