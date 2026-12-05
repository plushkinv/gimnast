"""Telegram delivery of durable access lifecycle notifications."""

from typing import Any
from bot.adapters.telegram.commerce_views import present_access
from bot.services.access import hydrate_access_grant
from bot.adapters.telegram.locale import recipient_execution_context
from database.requests import get_access_grant_record, get_user_by_id

async def consume_access_notification_event(context: Any) -> Any:
    """Deliver the stock expiry notice from a durable access event."""
    from bot.services.domain_events import EventConsumerResult, EventDeliveryError

    event = context.envelope
    if event.event_type not in {"access.expiring", "access.expired"}:
        return EventConsumerResult("skipped")
    grant_id = event.payload.get("access_grant_id")
    account = get_user_by_id(int(context.execution.actor_id or 0))
    telegram_id = account.get("telegram_id") if account else None
    if telegram_id is None:
        return EventConsumerResult("skipped")
    if not grant_id or telegram_id is None:
        raise EventDeliveryError(
            "access_notice_target_missing",
            "Access lifecycle event has no recipient or grant reference.",
            retryable=False,
        )
    access = hydrate_access_grant(get_access_grant_record(grant_id=str(grant_id)))
    if access is None:
        raise EventDeliveryError(
            "access_notice_grant_missing",
            "Access lifecycle event references a missing grant.",
            retryable=False,
        )
    if context.bot is None:
        raise EventDeliveryError(
            "access_notice_bot_missing",
            "Access lifecycle notice requires the Telegram bot process.",
            retryable=True,
        )
    from bot.utils.page_renderer import PreparedPageRender, prepare_page_render
    from bot.utils.text import send_media_or_text

    execution = recipient_execution_context(context.execution, int(telegram_id))
    view = present_access(access, timezone_name=execution.timezone)
    page_key = "access_expiring" if event.event_type == "access.expiring" else "access_expired"
    prepared = await prepare_page_render(
        context.bot,
        page_key,
        context={
            "telegram_id": int(telegram_id),
            "access": view,
            "data": {"access": view},
        },
        execution=execution,
    )
    if not isinstance(prepared, PreparedPageRender) or prepared.page_key != page_key:
        raise EventDeliveryError(
            "access_notice_page_unavailable",
            "The stock access lifecycle page is unavailable.",
            retryable=False,
        )
    try:
        await send_media_or_text(
            context.bot,
            chat_id=int(telegram_id),
            text=prepared.text,
            media=prepared.media,
            media_type=prepared.media_type,
            reply_markup=prepared.reply_markup,
        )
    except Exception as exc:
        raise EventDeliveryError(
            "access_notice_delivery_failed",
            type(exc).__name__,
            retryable=True,
        ) from exc
    return EventConsumerResult()
