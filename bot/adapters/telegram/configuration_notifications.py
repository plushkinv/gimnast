"""Deliver configuration cancellation notices from committed domain events."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from bot.services.domain_events import EventConsumerResult, EventDeliveryError
from database.requests import get_form_session, get_user_by_id, get_workflow_run, get_order_record, get_order_item_by_workflow_run_record


async def consume_configuration_notification_event(context: Any) -> EventConsumerResult:
    event = context.envelope
    if event.event_type == "form.configuration_changed":
        entity_key, definition_key, revision_key = "form_session_id", "form_id", "form_revision_id"
        subject_type, page_key = "form_session", "form_configuration_changed"
        reason_key = "termination_reason"
        get_entity = get_form_session
    elif event.event_type == "workflow.configuration_changed":
        entity_key, definition_key, revision_key = "workflow_run_id", "workflow_id", "workflow_revision_id"
        subject_type, page_key = "workflow_run", "workflow_configuration_changed"
        reason_key = "last_error_code"
        get_entity = get_workflow_run
    else:
        return EventConsumerResult("skipped")

    payload = event.payload
    entity_id = payload.get(entity_key)
    if (
        payload.get("reason") != "configuration_changed"
        or not isinstance(entity_id, str)
        or not entity_id
        or event.subject.get("type") != subject_type
        or event.subject.get("key") != entity_id
    ):
        raise EventDeliveryError(
            "configuration_notice_invalid",
            "Configuration notice does not identify its canceled entity.",
            retryable=False,
        )

    execution = context.execution
    entity = get_entity(entity_id)
    if (
        entity is None
        or entity.get("status") != "canceled"
        or entity.get(reason_key) != "configuration_changed"
        or entity.get("actor_user_id") != execution.actor_id
        or entity.get(definition_key) != payload.get(definition_key)
        or entity.get(revision_key) != payload.get("previous_revision_id")
    ):
        raise EventDeliveryError(
            "configuration_notice_entity_mismatch",
            "Configuration notice does not match the persisted canceled entity.",
            retryable=False,
        )
    account = get_user_by_id(execution.actor_id) if execution.actor_id is not None else None
    telegram_id = account.get("telegram_id") if account else None
    if telegram_id is None:
        return EventConsumerResult("skipped")
    if context.bot is None:
        raise EventDeliveryError(
            "configuration_notice_bot_missing",
            "Configuration notice requires the Telegram bot process.",
            retryable=True,
        )

    from bot.utils.page_renderer import PreparedPageRender, prepare_page_render
    from bot.utils.text import send_media_or_text

    metadata = dict(execution.source_metadata)
    chat_id = metadata.get("chat_id")
    thread_id = int(metadata.get("thread_id") or 0) if chat_id is not None else 0
    chat_id = int(chat_id) if chat_id is not None else int(telegram_id)
    metadata.pop("message_id", None)
    execution = replace(execution, source_metadata={
        **metadata, "telegram_id": int(telegram_id), "chat_id": chat_id, "thread_id": thread_id,
    })
    order_data = {}
    order = None
    if subject_type == "workflow_run" or entity.get("workflow_run_id"):
        order = get_order_item_by_workflow_run_record(entity_id if subject_type == "workflow_run" else entity["workflow_run_id"])
    elif entity.get("order_id"):
        order = get_order_record(order_id=int(entity["order_id"]))
    if order is not None and int(order["user_id"]) == execution.actor_id:
        from bot.services.orders import order_requires_admin_resolution

        order_data = {
            "has_order": True,
            "needs_admin_resolution": order_requires_admin_resolution(order),
            "public_order_id": str(order["public_order_id"]),
        }
    prepared = await prepare_page_render(
        context.bot,
        page_key,
        context={"data": {
            **order_data,
            entity_key: entity_id,
            definition_key: payload[definition_key],
            "previous_revision_id": payload["previous_revision_id"],
            "current_revision_id": payload.get("current_revision_id"),
            "reason": "configuration_changed",
        }},
        execution=execution,
    )
    if not isinstance(prepared, PreparedPageRender) or prepared.page_key != page_key:
        raise EventDeliveryError(
            "configuration_notice_page_unavailable",
            "The configuration cancellation page is unavailable.",
            retryable=False,
        )
    try:
        await send_media_or_text(
            context.bot,
            chat_id=chat_id,
            message_thread_id=thread_id or None,
            text=prepared.text,
            media=prepared.media,
            media_type=prepared.media_type,
            reply_markup=prepared.reply_markup,
        )
    except Exception as exc:
        raise EventDeliveryError(
            "configuration_notice_delivery_failed",
            type(exc).__name__,
            retryable=True,
        ) from exc
    return EventConsumerResult()


__all__ = ["consume_configuration_notification_event"]
