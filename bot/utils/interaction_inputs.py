"""Closed registry for the single persistent owner of Telegram message input."""

from __future__ import annotations

import inspect
import re
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Mapping

from bot.application.context import ExecutionContext


_OWNER_RE = re.compile(r"^[a-z][a-z0-9_.-]{0,127}$")


@dataclass(frozen=True)
class InteractionInputContext:
    message: Any
    session: Mapping[str, Any]
    expected_input: Mapping[str, Any]
    actor_telegram_id: int
    execution: ExecutionContext | None = None


InteractionInputHandler = Callable[
    [InteractionInputContext], Any | Awaitable[Any]
]

INTERACTION_INPUT_HANDLERS: dict[
    tuple[str, str, str], InteractionInputHandler
] = {}


def interaction_input_owner_key(session: Mapping[str, Any]) -> tuple[str, str, str]:
    return (
        str(session.get("owner_type") or "").casefold(),
        str(session.get("owner_id") or "").casefold(),
        str(session.get("interaction_key") or "").casefold(),
    )


def register_interaction_input_handler(
    *,
    owner_type: str,
    owner_id: str,
    interaction_key: str,
    handler: InteractionInputHandler,
    replace: bool = False,
) -> tuple[str, str, str]:
    normalized_owner_type = str(owner_type or "").strip().casefold()
    if normalized_owner_type not in {"core", "extension"}:
        raise ValueError("unsupported interaction input owner type")
    normalized_owner = str(owner_id or "").strip().casefold()
    normalized_interaction = str(interaction_key or "").strip().casefold()
    if not _OWNER_RE.fullmatch(normalized_owner) or not _OWNER_RE.fullmatch(
        normalized_interaction
    ):
        raise ValueError("invalid interaction input owner")
    if not callable(handler):
        raise TypeError("interaction input handler must be callable")
    key = (normalized_owner_type, normalized_owner, normalized_interaction)
    if key in INTERACTION_INPUT_HANDLERS and not replace:
        raise ValueError(f"interaction input handler is already registered: {key}")
    INTERACTION_INPUT_HANDLERS[key] = handler
    return key


async def dispatch_interaction_input(
    context: InteractionInputContext, *,
    extension_adapter: Callable[[InteractionInputContext, InteractionInputHandler], Any] | None = None,
) -> tuple[bool, Any]:
    handler = INTERACTION_INPUT_HANDLERS.get(
        interaction_input_owner_key(context.session)
    )
    if handler is None:
        return False, None
    if context.session.get("owner_type") == "extension" and context.expected_input.get("kind") == "extension_input":
        if extension_adapter is None:
            return False, None
        result = extension_adapter(context, handler)
    else:
        result = handler(context)
    if inspect.isawaitable(result):
        result = await result
    return True, result


__all__ = [
    "INTERACTION_INPUT_HANDLERS",
    "InteractionInputContext",
    "InteractionInputHandler",
    "dispatch_interaction_input",
    "interaction_input_owner_key",
    "register_interaction_input_handler",
]
