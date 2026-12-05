"""Direct coupon delivery and replaceable referral notifications."""

from __future__ import annotations

from typing import Any

from bot.adapters.telegram.locale import recipient_execution_context
from bot.services.money import format_minor
from bot.utils.datetime_format import format_datetime_for_display


def _notice_data(kind: str, payload: Any, *, timezone_name: str) -> dict[str, Any]:
    if kind == "coupon":
        expires = payload.get("expires_at")
        source_type = payload.get("source_type") or "manual"
        return {
            "coupon_code": payload.get("code") or "",
            "coupon_discount": int(payload.get("discount_percent") or 0),
            "has_expiry": bool(expires),
            "coupon_expires_at": format_datetime_for_display(expires, fallback="", timezone_name=timezone_name),
            "coupon_source_type": source_type,
            **{f"coupon_from_{source}": source_type == source
               for source in ("manual", "batch", "positive_payment", "lapsed_access", "referral")},
        }
    amount_minor = payload.get("amount_minor")
    currency = payload.get("currency") or ""
    return {
        "referral_level": int(payload.get("level") or 0),
        "reward_type": payload.get("reward_type") or "",
        "has_amount": amount_minor is not None,
        "reward_amount": format_minor(int(amount_minor), currency) if amount_minor is not None else "",
        "reward_currency": currency,
    }


async def consume_marketing_notification_event(context: Any) -> Any:
    from bot.services.domain_events import EventConsumerResult

    event = context.envelope
    if event.event_type != "referral.rewarded" or event.payload.get("notify_recipient") is not True:
        return EventConsumerResult("skipped")
    return await _send_notice(context.bot, context.execution, int(context.execution.actor_id or 0),
                              "referral", event.payload)


async def deliver_coupon(bot: Any, coupon: Any, *, execution: Any) -> Any:
    return await _send_notice(bot, execution, int(coupon.get("recipient_user_id") or 0), "coupon", coupon)


async def _send_notice(bot: Any, execution: Any, recipient_id: int, kind: str, payload: Any) -> Any:
    from bot.services.domain_events import EventConsumerResult, EventDeliveryError
    from database.requests import get_user_by_id

    account = get_user_by_id(recipient_id)
    telegram_id = account.get("telegram_id") if account else None
    if telegram_id is None:
        return EventConsumerResult("skipped")
    if bot is None:
        raise EventDeliveryError(
            "marketing_notice_bot_missing",
            "Marketing notification requires the Telegram bot process.",
            retryable=True,
        )
    from bot.utils.page_renderer import PreparedPageRender, prepare_page_render
    from bot.utils.text import send_media_or_text

    execution = recipient_execution_context(execution, int(telegram_id))
    page_key = "marketing_coupon_issued" if kind == "coupon" else "marketing_referral_rewarded"
    prepared = await prepare_page_render(
        bot, page_key,
        context={"telegram_id": int(telegram_id), "data": _notice_data(kind, payload, timezone_name=execution.timezone)},
        execution=execution,
    )
    if not isinstance(prepared, PreparedPageRender) or prepared.page_key != page_key:
        raise EventDeliveryError(
            "marketing_notice_page_unavailable",
            "The marketing notification page is unavailable.",
            retryable=False,
        )
    try:
        message = await send_media_or_text(
            bot,
            chat_id=int(telegram_id),
            text=prepared.text,
            media=prepared.media,
            media_type=prepared.media_type,
            reply_markup=prepared.reply_markup,
        )
        if (
            prepared.interaction_session_id
            and prepared.interaction_session_version
            and getattr(message, "message_id", None) is not None
        ):
            from bot.services.interactions import bind_interaction_render

            bind_interaction_render(
                session_id=prepared.interaction_session_id,
                session_version=prepared.interaction_session_version,
                message_id=int(message.message_id),
                tokens=prepared.action_ref_tokens,
            )
    except Exception as exc:
        from bot.utils.delivery import is_bot_blocked_error

        if is_bot_blocked_error(exc):
            from database.requests import mark_user_bot_blocked

            mark_user_bot_blocked(int(telegram_id))
            return EventConsumerResult("skipped")
        raise EventDeliveryError(
            "marketing_notice_delivery_failed",
            type(exc).__name__,
            retryable=True,
        ) from exc
    return EventConsumerResult()


__all__ = ["consume_marketing_notification_event", "deliver_coupon"]
