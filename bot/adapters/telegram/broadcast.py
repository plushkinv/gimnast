"""Telegram broadcast media and native poll delivery."""

from __future__ import annotations
from localization.runtime import ui_text

import inspect
import asyncio
import logging
from dataclasses import dataclass
from typing import Any, Optional

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InputPollOption, Message, Poll

from bot.services.broadcast_content import (
    BROADCAST_KIND_POLL, POLL_MODE_CLEAN, POLL_MODE_PRESERVE, POLL_SOURCE_GENERATED,
    BroadcastContentError,
)
from bot.application.context import ExecutionContext
from bot.services import broadcast as broadcast_service
from bot.services.broadcast_validation import validate_generated_poll
from bot.utils.delivery import is_bot_blocked_error
from bot.utils.event_placeholders import build_user_event_context, render_event_placeholders
from bot.utils.page_renderer import render_page
from bot.adapters.telegram.page_delivery import answer_page
from database.requests import mark_user_bot_blocked

logger = logging.getLogger(__name__)

_SEND_POLL_SUPPORTS_CORRECT_OPTION_IDS = (
    "correct_option_ids" in inspect.signature(Bot.send_poll).parameters
)


async def send_broadcast_message(
    bot: Bot, *, chat_id: int, text_html: str, photo_file_id: str | None = None,
) -> None:
    """Deliver already rendered content without choosing recipients or launch state."""
    if photo_file_id:
        from bot.adapters.telegram.media_assets import media_input
        photo_file_id = media_input(photo_file_id)
        await bot.send_photo(
            chat_id=chat_id, photo=photo_file_id, caption=text_html, parse_mode="HTML",
        )
    else:
        await bot.send_message(chat_id=chat_id, text=text_html, parse_mode="HTML")


@dataclass(frozen=True)
class PollDeliveryReference:
    """Telegram message used as the common source for all poll forwards."""

    chat_id: int
    message_id: int
    can_close: bool


def _message_id(result: Any) -> int:
    value = getattr(result, "message_id", None)
    if value is None:
        raise BroadcastContentError(ui_text('runtime.3288343d5fa3'))
    return int(value)


def poll_metadata(poll: Poll) -> dict[str, Any]:
    """Returns the stable poll fields needed by the admin interface."""
    return {
        "question": poll.question,
        "poll_type": poll.type,
        "is_anonymous": bool(poll.is_anonymous),
        "allows_multiple_answers": bool(poll.allows_multiple_answers),
        "total_voter_count": int(poll.total_voter_count),
    }


def validate_poll_message(message: Message) -> Optional[str]:
    """Return a DB notice key for an unsupported imported poll."""
    poll = message.poll
    if poll is None:
        return "broadcast_content_unsupported"
    if message.has_protected_content:
        return "broadcast_poll_protected"
    if poll.is_closed:
        return "broadcast_poll_already_closed"
    return None

async def create_poll_draft(
    bot: Bot,
    *,
    execution: ExecutionContext,
    source_chat_id: int,
    source_message_id: int,
    target_chat_id: int,
    metadata: dict[str, Any],
    delivery_mode: str,
) -> dict[str, Any]:
    """Creates a stable bot-side poll draft and returns its persisted payload."""
    broadcast_service.require_broadcast_permission(execution)
    if delivery_mode == POLL_MODE_CLEAN:
        result = await bot.copy_message(
            chat_id=target_chat_id,
            from_chat_id=source_chat_id,
            message_id=source_message_id,
        )
    elif delivery_mode == POLL_MODE_PRESERVE:
        result = await bot.forward_message(
            chat_id=target_chat_id,
            from_chat_id=source_chat_id,
            message_id=source_message_id,
        )
    else:
        raise BroadcastContentError(ui_text('runtime.174502c2a4fe'))

    content = {
        "kind": BROADCAST_KIND_POLL,
        "delivery_mode": delivery_mode,
        "draft_chat_id": int(target_chat_id),
        "draft_message_id": _message_id(result),
        **metadata,
    }
    broadcast_service.save_content(execution, content)
    return content


async def preview_poll(bot: Bot, content: dict[str, Any], *, chat_id: int) -> int:
    """Forwards the stable draft as a live common poll preview."""
    if content.get("poll_source") == POLL_SOURCE_GENERATED:
        result = await bot.send_poll(chat_id=chat_id, **_generated_poll_kwargs(content))
        return _message_id(result)
    result = await bot.forward_message(
        chat_id=chat_id,
        from_chat_id=int(content["draft_chat_id"]),
        message_id=int(content["draft_message_id"]),
    )
    return _message_id(result)


async def prepare_poll_delivery(
    bot: Bot,
    content: dict[str, Any],
    *,
    master_chat_id: Optional[int] = None,
) -> PollDeliveryReference:
    """Creates a clean launch master or reuses the preserved common poll."""
    if content.get("poll_source") == POLL_SOURCE_GENERATED:
        if master_chat_id is None:
            raise BroadcastContentError(ui_text('runtime.92fcab5435ab'))
        result = await bot.send_poll(
            chat_id=int(master_chat_id),
            **_generated_poll_kwargs(content),
        )
        return PollDeliveryReference(
            chat_id=int(master_chat_id),
            message_id=_message_id(result),
            can_close=True,
        )

    chat_id = int(content["draft_chat_id"])
    message_id = int(content["draft_message_id"])

    if content.get("delivery_mode") == POLL_MODE_CLEAN:
        result = await bot.copy_message(
            chat_id=chat_id,
            from_chat_id=chat_id,
            message_id=message_id,
        )
        return PollDeliveryReference(
            chat_id=chat_id,
            message_id=_message_id(result),
            can_close=True,
        )

    result = await bot.forward_message(
        chat_id=chat_id,
        from_chat_id=chat_id,
        message_id=message_id,
    )
    return PollDeliveryReference(
        chat_id=chat_id,
        message_id=_message_id(result),
        can_close=False,
    )


async def send_poll_to_recipient(
    bot: Bot,
    reference: PollDeliveryReference,
    *,
    chat_id: int,
) -> None:
    """Forwards the same poll master so every recipient shares its results."""
    await bot.forward_message(
        chat_id=chat_id,
        from_chat_id=reference.chat_id,
        message_id=reference.message_id,
    )


def _generated_poll_kwargs(content: dict[str, Any]) -> dict[str, Any]:
    """Build aiogram send_poll kwargs from a validated generated payload."""
    normalized = validate_generated_poll(content)
    kwargs: dict[str, Any] = {
        "question": normalized["question"],
        "options": [InputPollOption(text=option) for option in normalized["options"]],
        "type": normalized["poll_type"],
        "is_anonymous": normalized["is_anonymous"],
        "allows_multiple_answers": normalized["allows_multiple_answers"],
    }
    if normalized["poll_type"] == "quiz":
        correct_option_id = normalized["correct_option_id"]
        if _SEND_POLL_SUPPORTS_CORRECT_OPTION_IDS:
            kwargs["correct_option_ids"] = [correct_option_id]
        else:
            kwargs["correct_option_id"] = correct_option_id
        if normalized.get("explanation"):
            kwargs["explanation"] = normalized["explanation"]
    return kwargs


def render_broadcast_message_text(text: str, telegram_id: int | None) -> str:
    """Render user placeholders only at the Telegram delivery boundary."""
    context = build_user_event_context(telegram_id)
    return render_event_placeholders(text, "broadcast", context, mode="html")


async def deliver_broadcast(
    bot: Bot, callback=None, *, execution: ExecutionContext, launch: broadcast_service.BroadcastLaunch,
) -> None:
    """Deliver an authorized launch with cooperative stop and cancellation cleanup."""
    msg_data = launch.content
    user_ids = launch.recipient_ids
    total = len(user_ids)
    sent = blocked = failed = 0
    stopped = cancelled = callback_answered = False
    unexpected_error = None
    run_id = launch.run_id
    is_poll = msg_data.get("kind") == BROADCAST_KIND_POLL
    poll_reference = None
    text = msg_data.get("text", "")
    photo_file_id = msg_data.get("photo_file_id")
    try:
        if is_poll:
            from database.requests import get_user_by_id
            master_chat_id = callback.message.chat.id if callback else get_user_by_id(execution.require_actor()).get('telegram_id')
            poll_reference = await prepare_poll_delivery(bot, msg_data, master_chat_id=master_chat_id)
        if callback is not None:
            await render_page(callback, "broadcast_progress", execution=execution, context={"data": {
                "started": True, "sent": 0, "total": total, "blocked": 0, "failed": 0}})
            await callback.answer()
            callback_answered = True
        for user_id in user_ids:
            if broadcast_service.is_broadcast_stop_requested():
                stopped = True
                break
            try:
                delivery_outcome = "sent"
                if is_poll:
                    await send_poll_to_recipient(bot, poll_reference, chat_id=int(user_id))
                else:
                    rendered_text = render_broadcast_message_text(text, int(user_id))
                    await send_broadcast_message(bot, chat_id=user_id, text_html=rendered_text, photo_file_id=photo_file_id)
                sent += 1
            except Exception as error:
                if is_bot_blocked_error(error):
                    mark_user_bot_blocked(user_id)
                    blocked += 1
                    delivery_outcome = "blocked"
                else:
                    logger.warning("Broadcast delivery failed: %s", type(error).__name__)
                    failed += 1
                    delivery_outcome = "failed"
            if run_id is not None:
                broadcast_service.record_delivery(execution, run_id, delivery_outcome)
            processed = sent + blocked + failed
            if callback is not None and (processed % 10 == 0 or processed == total):
                try:
                    await render_page(callback, "broadcast_progress", execution=execution, context={"data": {
                        "sent": sent, "total": total, "blocked": blocked, "failed": failed}})
                except TelegramBadRequest:
                    pass
            if processed < total and broadcast_service.is_broadcast_stop_requested():
                stopped = True
                break
            if processed < total:
                await asyncio.sleep(0.5)
    except asyncio.CancelledError:
        cancelled = True
        stopped = True
        raise
    except Exception as error:
        unexpected_error = error
        logger.exception("Broadcast interrupted")
    finally:
        processed = sent + blocked + failed
        final_status = "failed" if unexpected_error is not None else "stopped" if stopped else "completed"
        try:
            await broadcast_service.finish_broadcast(
                execution, run_id, status=final_status,
                report={"sent": sent, "blocked": blocked, "failed": failed, "processed": processed,
                        "total": total, "error_type": "CancelledError" if cancelled else type(unexpected_error).__name__ if unexpected_error else None})
        except Exception:
            logger.exception("Could not reset broadcast state")
            if not cancelled:
                raise
    if callback is None:
        return
    report_data = {
        "sent": sent, "blocked": blocked, "failed": failed, "processed": processed, "total": total,
        "remaining": max(total - processed, 0), "stopped": stopped and unexpected_error is None, "error": unexpected_error is not None,
        "completed": not stopped and unexpected_error is None,
        "can_close": bool(poll_reference and poll_reference.can_close),
        "poll_chat_id": poll_reference.chat_id if poll_reference else None,
        "poll_message_id": poll_reference.message_id if poll_reference else None,
        "preserved_poll": bool(is_poll and msg_data.get("delivery_mode") == POLL_MODE_PRESERVE
                               and not (poll_reference and poll_reference.can_close)),
    }
    if unexpected_error is not None:
        if not callback_answered:
            try:
                await answer_page(callback, "broadcast_interrupted", execution=execution, show_alert=True)
            except Exception:
                pass
        try:
            await render_page(callback, "broadcast_result", execution=execution, context={"data": report_data})
        except Exception as report_error:
            logger.error("Could not present broadcast report: %s", type(report_error).__name__)
        return
    await render_page(callback, "broadcast_result", execution=execution, context={"data": report_data})
