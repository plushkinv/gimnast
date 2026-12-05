"""Recipient-specific duplicate-payment notices using existing outbox delivery."""

from bot.services.domain_events import EventConsumerResult, EventDeliveryError
from bot.services.money import format_minor
from bot.utils.background_page_delivery import send_background_page
from bot.services.payments import duplicate_payment_notification_recipient


async def consume_payment_notification_event(context):
    event = context.envelope
    if event.event_type != "payment.duplicate_received":
        return EventConsumerResult("skipped")
    payload = event.payload
    resolved = duplicate_payment_notification_recipient(event)
    if resolved is None:
        return EventConsumerResult("skipped")
    intent, account = resolved
    if not account.get("telegram_id") or account.get("is_bot_blocked"):
        return EventConsumerResult("skipped")
    page = "admin_payment_duplicate_received" if payload["admin_notice"] else "payment_duplicate_received"
    message = await send_background_page(
        context.bot, telegram_id=int(account["telegram_id"]), request_id=event.event_id,
        page_key=page, context={"data": {
            **dict(payload), "amount": format_minor(int(intent["charge_amount_minor"]), intent["charge_currency"]),
        }},
    )
    if message is None:
        raise EventDeliveryError("duplicate_payment_delivery_failed", "Duplicate payment notice was not delivered", retryable=True)
    return EventConsumerResult()
