"""Runtime dispatcher for the retained semantic action boundary."""

from __future__ import annotations

import inspect
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

from aiogram.types import CallbackQuery, Message

from bot.application.context import ExecutionContext
from bot.adapters.telegram.context import build_telegram_execution_context
from bot.utils.page_templates import expand_page_buttons, render_data_template

from bot.utils.action_policy import (
    ACTION_POLICIES,
    normalize_core_action,
    normalize_core_action_params,
    run_action_policies,
)


logger = logging.getLogger(__name__)
MAX_ACTION_REDIRECT_DEPTH = 8


@dataclass(frozen=True)
class CoreActionRequest:
    target: CallbackQuery | Message
    action: str
    params: dict[str, Any]
    telegram_id: int
    source: str
    state: Any = None


CoreActionExecutor = Callable[[CoreActionRequest], Any | Awaitable[Any]]
CORE_ACTION_EXECUTORS: dict[str, CoreActionExecutor] = {}


def register_core_action_executor(
    action: str,
    executor: CoreActionExecutor,
    *,
    replace: bool = False,
) -> None:
    action_name = normalize_core_action(action)
    if not callable(executor):
        raise ValueError("core action executor must be callable")
    if action_name in CORE_ACTION_EXECUTORS and not replace:
        raise ValueError(f"core action executor {action_name!r} is already registered")
    CORE_ACTION_EXECUTORS[action_name] = executor


async def dispatch_core_action(
    target: CallbackQuery | Message,
    action: str,
    params: Mapping[str, Any] | None = None,
    *,
    source: str,
    state: Any = None,
    _visited: tuple[str, ...] = (),
) -> bool:
    try:
        action_name = normalize_core_action(action)
        normalized_params = normalize_core_action_params(action_name, params)
        telegram_id = _target_telegram_id(target)
        if telegram_id is None:
            raise ValueError("target has no Telegram user")
        execution = build_telegram_execution_context(target)
    except Exception as exc:
        logger.warning("Rejected semantic action %r: %s", action, exc)
        await _deny_action(target, None, True)
        return False
    if action_name in _visited or len(_visited) >= MAX_ACTION_REDIRECT_DEPTH:
        await _deny_action(target, None, True, page_key='action_failed')
        return False
    decision = await run_action_policies(
        action_name,
        normalized_params,
        execution=execution,
        source=source,
        phase="execute",
        bot=getattr(target, "bot", None),
    )
    if decision["decision"] == "deny":
        await _deny_action(
            target,
            decision.get("message"),
            bool(decision.get("show_alert", True)),
        )
        return False
    if decision["decision"] == "redirect":
        kind = decision["target"]
        if kind == "core_action":
            return await dispatch_core_action(
                target,
                decision["action"],
                decision.get("params"),
                source=source,
                state=state,
                _visited=(*_visited, action_name),
            )
        if kind == "extension_action":
            return await _redirect_to_extension_action(target, decision)
        if kind == "page":
            return await _redirect_to_page(target, decision)
        if kind == "route":
            return await _redirect_to_route(target, decision)
    executor = CORE_ACTION_EXECUTORS.get(action_name)
    if executor is None:
        await _deny_action(target, None, True, page_key='action_temporarily_unavailable')
        return False
    try:
        result = executor(
            CoreActionRequest(
                target=target,
                action=action_name,
                params=normalized_params,
                telegram_id=telegram_id,
                source=source,
                state=state,
            )
        )
        if inspect.isawaitable(result):
            await result
        return True
    except Exception as exc:
        logger.exception("Core action %s failed: %s", action_name, exc)
        await _deny_action(target, None, True, page_key='action_failed')
        return False


async def apply_action_policy_previews(
    buttons: list[dict[str, Any]],
    target: CallbackQuery | Message,
    *,
    page_key: str,
    context: Mapping[str, Any],
    execution: ExecutionContext | None,
) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    result: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for raw, item_context in expand_page_buttons(buttons, context):
        button = dict(raw)
        resolved = _semantic_action_for_button(button, item_context)
        if resolved is None or not ACTION_POLICIES:
            result.append((button, item_context))
            continue
        try:
            decision = await run_action_policies(
                resolved,
                {},
                execution=execution,
                source="button",
                phase="preview",
                context={**item_context, "page_key": page_key},
                bot=getattr(target, "bot", None),
            )
        except ValueError:
            continue
        if decision.get("label") is not None:
            button["label"] = decision["label"]
        if decision["decision"] == "deny":
            continue
        result.append((button, item_context))
    return result


def _semantic_action_for_button(button: Mapping[str, Any], context: Mapping[str, Any]) -> str | None:
    if button.get("action_type") != "semantic":
        return None
    try:
        value = button.get("action_value")
        if not isinstance(value, str):
            return None
        return normalize_core_action(render_data_template(value, context, mode="plain"))
    except ValueError:
        return None


async def _redirect_to_extension_action(target: Any, decision: Mapping[str, Any]) -> bool:
    from bot.utils.extension_callbacks import dispatch_extension_callback
    from bot.adapters.telegram.context import build_telegram_execution_context

    owner = str(decision.get("_extension_id") or "")
    action = str(decision.get("action") or "")
    action_key = action if "." in action else f"{owner}.{action}"
    result = await dispatch_extension_callback(
        {
            "extension_id": owner,
            "action_name": action.rsplit(".", 1)[-1],
            "action_key": action_key,
            "telegram_id": _target_telegram_id(target),
            "payload": "",
            "callback_data": "",
            **dict(decision.get("context") or {}),
        },
        execution=build_telegram_execution_context(target),
        bot=getattr(target, "bot", None),
    )
    return await _apply_extension_result(target, result)


async def _apply_extension_result(target: Any, result: Mapping[str, Any]) -> bool:
    if result.get("notice_page_key"):
        from bot.adapters.telegram.page_delivery import answer_page
        from bot.utils.page_renderer import render_page

        page_key = str(result["notice_page_key"])
        if isinstance(target, CallbackQuery):
            await answer_page(target, page_key, show_alert=bool(result.get("show_alert", False)))
        else:
            await render_page(target, page_key, force_new=True)
        return True
    if result.get("page_key"):
        return await _redirect_to_page(target, result)
    if result.get("route_key"):
        return await _redirect_to_route(target, result)
    if isinstance(target, CallbackQuery):
        await target.answer(
            result.get("answer_text"),
            show_alert=bool(result.get("show_alert", False)),
        )
    return True


async def _redirect_to_page(target: Any, decision: Mapping[str, Any]) -> bool:
    from bot.utils.page_renderer import render_page

    rendered = await render_page(
        target,
        str(decision["page_key"]),
        context=dict(decision.get("context") or {}),
    )
    if isinstance(target, CallbackQuery):
        await target.answer()
    return rendered is not None


async def _redirect_to_route(target: Any, decision: Mapping[str, Any]) -> bool:
    from database.requests import get_page_route
    from bot.utils.page_renderer import render_page

    route_key = str(decision["route_key"])
    route = get_page_route(route_key)
    if not route or not route.get("is_enabled"):
        await _deny_action(target, None, True, page_key='screen_unavailable')
        return False
    rendered = await render_page(
        target,
        str(route["page_key"]),
        route_key=route_key,
        context=dict(decision.get("context") or {}),
    )
    if isinstance(target, CallbackQuery):
        await target.answer()
    return rendered is not None


async def _deny_action(
    target: Any, message: str | None, show_alert: bool, *,
    page_key: str = 'action_unavailable',
) -> None:
    if isinstance(target, CallbackQuery):
        if message:
            # Extension-authored explanations remain content owned by the policy.
            await target.answer(message, show_alert=show_alert)
        else:
            from bot.adapters.telegram.page_delivery import answer_page

            await answer_page(target, page_key, show_alert=show_alert)
        return
    from bot.utils.page_renderer import render_page

    await render_page(target, page_key, force_new=True)


def _target_telegram_id(target: Any) -> int | None:
    user = getattr(target, "from_user", None)
    value = getattr(user, "id", None)
    return int(value) if isinstance(value, int) and not isinstance(value, bool) else None


__all__ = [
    "CORE_ACTION_EXECUTORS",
    "CoreActionRequest",
    "apply_action_policy_previews",
    "dispatch_core_action",
    "register_core_action_executor",
]
