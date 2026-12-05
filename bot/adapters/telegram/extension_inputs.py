"""One-value extension prompts using the existing persistent input owner."""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import logging
from collections.abc import Callable, Mapping
from typing import Any

from bot.application.authorization import require_account_action, require_application_permission
from bot.application.ports import DeliveryError
from bot.extensions.registry import require_capability
from bot.extensions.runtime_context import extension_execution_context
from bot.services.interactions import (
    InteractionConflict, bind_interaction_render, build_interaction_render_context,
    complete_interaction_input, get_session, start_interaction,
)
from bot.utils.extension_callbacks import normalize_extension_action_name
from bot.utils.interaction_inputs import (
    INTERACTION_INPUT_HANDLERS, InteractionInputContext,
)
from database.requests import get_page, get_user_by_id, record_ignored_interaction_message

from .context import build_telegram_execution_context


logger = logging.getLogger(__name__)
INPUT_KIND = "extension_input"


def _authorize(session: Mapping[str, Any], execution: Any) -> None:
    require_capability("telegram.input", extension_id=str(session["owner_id"]))
    require_account_action(execution)
    account = get_user_by_id(execution.require_actor())
    metadata = execution.source_metadata
    if (
        account is None or execution.source != "telegram"
        or execution.actor_id != session["actor_user_id"]
        or account.get("telegram_id") != session["actor_telegram_id"]
        or metadata.get("chat_id") != session["chat_id"]
        or int(metadata.get("thread_id") or 0) != int(session.get("thread_id") or 0)
    ):
        raise PermissionError("input owner does not match the current Telegram participant")
    permission = session["data"].get("permission")
    if permission is not None:
        require_application_permission(execution, permission)


async def request_extension_input(
    extension_id: str, name: str, *, page_key: str, execution: Any, bot: Any,
    input_type: str = "text", payload: Mapping[str, Any] | None = None,
    context: Mapping[str, Any] | None = None, permission: str | None = None,
) -> dict[str, Any]:
    local = normalize_extension_action_name(name)
    if ("extension", extension_id, local) not in INTERACTION_INPUT_HANDLERS:
        raise ValueError("input handler is not registered by this extension")
    if input_type not in {"text", "number"}:
        raise ValueError("input_type must be text or number")
    if not isinstance(page_key, str) or not get_page(page_key):
        raise ValueError("input prompt requires an existing stored page")
    if permission is not None and (not isinstance(permission, str) or not permission):
        raise ValueError("input permission must be a permission key")
    for value in (payload, context):
        if value is not None and not isinstance(value, Mapping):
            raise TypeError("input payload and page context must be objects")
    metadata = execution.source_metadata
    telegram_id, chat_id = metadata.get("telegram_id"), metadata.get("chat_id")
    if metadata.get("event_type") not in {"message", "callback"}:
        raise PermissionError("input requires an interactive Telegram message or callback")
    if type(telegram_id) is not int or telegram_id <= 0 or type(chat_id) is not int or chat_id == 0:
        raise PermissionError("input requires a current Telegram chat and participant")
    data = {
        "page_key": page_key, "payload": dict(payload or {}),
        "context": dict(context or {}), "permission": permission,
        "request_id": execution.request_id,
    }
    _authorize({
        "owner_id": extension_id, "actor_user_id": execution.actor_id,
        "actor_telegram_id": telegram_id, "chat_id": chat_id,
        "thread_id": int(metadata.get("thread_id") or 0), "data": data,
    }, execution)
    # Replaying the same initiating update continues its own prompt. A different
    # request must not silently inherit the first request's payload or field type.
    continuation = "input." + hashlib.sha256(execution.request_id.encode()).hexdigest()
    started = start_interaction(
        actor_telegram_id=telegram_id, chat_id=chat_id,
        thread_id=int(metadata.get("thread_id") or 0), owner_type="extension",
        owner_id=extension_id, interaction_key=local, step="input", data=data,
        expected_input={"kind": INPUT_KIND, "input_type": input_type},
        allowed_actions=("interaction.cancel",), continuation_key=continuation,
    )
    if started.outcome == "conflict":
        return {"status": "conflict"}
    session = started.session
    if session is None:
        raise RuntimeError("input session was not created")
    if session.get("current_message_id") is None:
        await render_input_prompt(session, execution=execution, bot=bot)
    return {"status": "waiting", "session_id": session["session_id"]}


async def render_input_prompt(
    session: Mapping[str, Any], *, execution: Any, bot: Any, error: str = "",
) -> None:
    from bot.utils.page_renderer import PreparedPageRender, prepare_page_render
    from bot.utils.text import send_media_or_text

    _authorize(session, execution)
    page_key = str(session["data"]["page_key"])
    prepared = await prepare_page_render(
        bot, page_key, execution=execution, context={
            **session["data"]["context"], **build_interaction_render_context(session),
            "input_error": error, "input_type": session["expected_input"]["input_type"],
        },
    )
    if (
        not isinstance(prepared, PreparedPageRender) or prepared.page_key != page_key
        or prepared.interaction_session_id != session["session_id"]
        or prepared.interaction_session_version != session["version"]
    ):
        raise DeliveryError("input_prompt_unavailable", retryable=False)
    message = await send_media_or_text(
        bot, chat_id=int(session["chat_id"]),
        message_thread_id=int(session.get("thread_id") or 0) or None,
        text=prepared.text, media=prepared.media, media_type=prepared.media_type,
        reply_markup=prepared.reply_markup,
    )
    if getattr(message, "message_id", None) is None:
        raise DeliveryError("input_prompt_unconfirmed", retryable=True)
    if not bind_interaction_render(
        session_id=str(session["session_id"]), session_version=int(session["version"]),
        message_id=int(message.message_id), tokens=prepared.action_ref_tokens,
    ):
        raise InteractionConflict("input changed while its prompt was sent")


async def consume_extension_input(context: InteractionInputContext, handler: Callable[..., Any]) -> None:
    from bot.application.forms import FormValidationError, validate_form_answer
    from bot.utils.extension_commands import normalize_extension_command_result
    from bot.utils.extension_rendering import render_extension_message_result
    from bot.utils.page_renderer import render_page
    from bot.utils.text import get_message_text_for_storage

    message = context.message
    execution = context.execution or build_telegram_execution_context(message)
    session = get_session(str(context.session["session_id"]))
    if session is None or session["status"] != "waiting" or session["version"] != context.session["version"]:
        return
    if session["data"]["request_id"] == execution.request_id:
        return
    try:
        _authorize(session, execution)
        if message.message_id <= int(session["data"].get("last_input_message_id", 0)):
            return
        if session.get("current_message_id") is None:
            record_ignored_interaction_message(str(session["session_id"]), expected_version=int(session["version"]), message_id=int(message.message_id))
            await render_input_prompt(session, execution=execution, bot=message.bot)
            return
        if message.message_id <= int(session["current_message_id"]):
            return
        if message.text is None:
            await render_input_prompt(session, execution=execution, bot=message.bot, error="text_required")
            return
        text = get_message_text_for_storage(message, "plain")
        input_type = session["expected_input"]["input_type"]
        try:
            answer = validate_form_answer(
                {"field_type": input_type, "is_required": True}, text,
                locale=execution.locale, timezone_name=execution.timezone,
            )
        except FormValidationError as exc:
            await render_input_prompt(session, execution=execution, bot=message.bot, error=exc.code)
            return
        # Claim this version once before invoking user code. Failed callbacks are
        # not retried automatically and must not consume a second message.
        complete_interaction_input(
            str(session["session_id"]), expected_version=int(session["version"]),
            expected_message_id=int(session["current_message_id"]), input_message_id=int(message.message_id),
        )
        with extension_execution_context(execution, bot=message.bot, surface="telegram"):
            result = handler({
                "extension_id": session["owner_id"], "handler": session["interaction_key"],
                "session_id": session["session_id"], "user_id": execution.actor_id,
                "telegram_id": context.actor_telegram_id, "text": text,
                "value": answer.value, "input_type": input_type,
                "payload": dict(session["data"]["payload"]),
            })
            if inspect.isawaitable(result):
                result = await asyncio.wait_for(result, timeout=30.0)
        await render_extension_message_result(message, normalize_extension_command_result(result))
    except InteractionConflict:
        return
    except Exception as exc:
        logger.warning(
            "Extension input failed: extension=%s handler=%s correlation=%s error=%s",
            session["owner_id"], session["interaction_key"], execution.correlation_id, type(exc).__name__,
        )
        await render_page(message, "extension_callback_failed", force_new=True, execution=execution)
