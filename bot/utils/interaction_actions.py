"""Closed core registry for server-side interaction action handlers."""

from __future__ import annotations

import inspect
import re
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Mapping

from aiogram.types import CallbackQuery

from bot.services.interactions import finish_interaction, go_back


_ACTION_RE = re.compile(r"^[a-z][a-z0-9_.-]{0,127}$")


@dataclass(frozen=True)
class InteractionActionContext:
    callback: CallbackQuery
    session: Mapping[str, Any]
    action_key: str
    params: Mapping[str, Any]


@dataclass(frozen=True)
class InteractionActionResult:
    status: str = "handled"
    answer_text_key: str | None = "interaction.action_done"
    show_alert: bool = False
    session: Mapping[str, Any] | None = None


InteractionActionHandler = Callable[
    [InteractionActionContext],
    InteractionActionResult | Awaitable[InteractionActionResult | None] | None,
]

INTERACTION_ACTION_HANDLERS: dict[str, InteractionActionHandler] = {}


def register_interaction_action(
    action_key: str,
    handler: InteractionActionHandler,
    *,
    replace: bool = False,
) -> str:
    normalized = str(action_key or "").strip().casefold()
    if not _ACTION_RE.fullmatch(normalized):
        raise ValueError("invalid interaction action key")
    if not callable(handler):
        raise TypeError("interaction action handler must be callable")
    if normalized in INTERACTION_ACTION_HANDLERS and not replace:
        raise ValueError(f"interaction action is already registered: {normalized}")
    INTERACTION_ACTION_HANDLERS[normalized] = handler
    return normalized


async def dispatch_interaction_action(
    context: InteractionActionContext,
) -> InteractionActionResult:
    handler = INTERACTION_ACTION_HANDLERS.get(context.action_key)
    if handler is None:
        return InteractionActionResult(
            status="unavailable",
            answer_text_key="interaction.action_unavailable",
        )
    result = handler(context)
    if inspect.isawaitable(result):
        result = await result
    if result is None:
        return InteractionActionResult(answer_text_key=None)
    if not isinstance(result, InteractionActionResult):
        raise TypeError("interaction action handlers must return InteractionActionResult or None")
    return result


def _cancel(context: InteractionActionContext) -> InteractionActionResult:
    session = finish_interaction(
        str(context.session["session_id"]),
        expected_version=int(context.session["version"]),
        status="canceled",
    )
    return InteractionActionResult(session=session)


def _back(context: InteractionActionContext) -> InteractionActionResult:
    session = go_back(
        str(context.session["session_id"]),
        expected_version=int(context.session["version"]),
    )
    return InteractionActionResult(session=session)


register_interaction_action("interaction.cancel", _cancel)
register_interaction_action("interaction.back", _back)


__all__ = [
    "INTERACTION_ACTION_HANDLERS",
    "InteractionActionContext",
    "InteractionActionHandler",
    "InteractionActionResult",
    "dispatch_interaction_action",
    "register_interaction_action",
]
