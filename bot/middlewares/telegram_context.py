"""Middleware that publishes one bounded Telegram runtime snapshot per update."""

from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import TelegramObject

from bot.adapters.telegram.runtime_context import build_runtime_snapshot
from bot.adapters.telegram.context import build_telegram_execution_context
from bot.application.ports import presentation_scope


logger = logging.getLogger(__name__)


class TelegramContextMiddleware(BaseMiddleware):
    """Persist conversation identity and avoid passing raw objects as new context APIs."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        update = data.get("event_update")
        snapshot = build_runtime_snapshot(
            event,
            event_from_user=data.get("event_from_user"),
            update_id=getattr(update, "update_id", None),
        )
        data["telegram_context"] = snapshot
        data["runtime_snapshot"] = snapshot.to_dict()
        data["actor"] = snapshot.actor
        data["chat_context"] = snapshot.chat
        data["execution_context"] = build_telegram_execution_context(
            event, runtime_snapshot=snapshot
        )
        from bot.adapters.telegram.workflows import TelegramPresentation
        from bot.extensions.runtime_context import extension_execution_context

        bot = data.get("bot") or getattr(event, "bot", None)
        with presentation_scope(TelegramPresentation(bot, event)):
            with extension_execution_context(
                data["execution_context"], bot=bot, surface="telegram"
            ):
                result = await handler(event, data)
            with extension_execution_context(None):
                try:
                    from bot.services.domain_events import process_pending_domain_events
                    from bot.services.workflow_runtime import process_ready_workflow_runs

                    await process_pending_domain_events(limit=20)
                    await process_ready_workflow_runs(limit=20)
                    from bot.application.interaction_delivery import drain_initial_prompts

                    await drain_initial_prompts(limit=20)
                except Exception as exc:
                    logger.warning(
                        "Deferred workflow/event drain failed safely: error=%s",
                        type(exc).__name__,
                    )
        return result


__all__ = ["TelegramContextMiddleware"]
