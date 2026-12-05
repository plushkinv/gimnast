"""Deliver one recipient's form completion through the existing event receipt."""

from __future__ import annotations

from typing import Any

from bot.services.domain_events import EventConsumerResult, EventDeliveryError, form_notification_recipient


async def consume_form_notification_event(context: Any) -> EventConsumerResult:
    resolved = form_notification_recipient(context)
    if resolved is None:
        return EventConsumerResult("skipped")
    domain, recipient = resolved
    session_id = context.envelope.payload["form_session_id"]
    if recipient.get("telegram_id") is None:
        return EventConsumerResult("skipped")
    if context.bot is None:
        raise EventDeliveryError("form_notice_bot_missing", "Telegram delivery is unavailable.", retryable=True)

    from bot.utils.background_page_delivery import send_background_page

    message = await send_background_page(
        context.bot, telegram_id=int(recipient["telegram_id"]), request_id=context.delivery_id,
        page_key="admin_form_received",
        context={"data": {"form_key": domain["form_key"], "session_id": session_id,
                          "account_id": int(domain["actor_user_id"])}},
    )
    if message is None or getattr(message, "message_id", None) is None:
        raise EventDeliveryError("form_notice_unconfirmed", "Form notice was not confirmed.", retryable=True)
    return EventConsumerResult()
