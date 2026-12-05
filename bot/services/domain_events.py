"""Validated domain-event envelopes and durable at-least-once delivery."""

from __future__ import annotations

import inspect
import json
import logging
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Mapping

from bot.application.context import ExecutionContext
from bot.application.ports import DeliveryError, deliver_event
from bot.utils.claim_lease import ClaimLostError, await_with_claim_lease

from database.requests import (
    EVENT_CLAIM_LEASE_SECONDS,
    claim_event_delivery_record,
    claim_event_record,
    ensure_event_delivery_record,
    get_event_record,
    heartbeat_event_record,
    insert_inbox_event_record,
    insert_outbox_event_record,
    list_event_delivery_records,
    list_ready_event_refs,
    recover_event_claims,
    settle_event_delivery_record,
    settle_event_record,
)


logger = logging.getLogger(__name__)


def retry_domain_event(origin: str, event_ref: str, *, execution: ExecutionContext):
    """Requeue only failed deliveries; successful consumer receipts stay intact."""
    from bot.application.authorization import require_application_permission
    from bot.extensions.runtime_context import ensure_mutation_allowed
    from database.requests import retry_event_record

    require_application_permission(execution, 'core.events.manage')
    ensure_mutation_allowed('events.retry')
    if get_event_record(origin, event_ref) is None:
        raise KeyError('domain event not found')
    retry_event_record(origin, event_ref)
    return get_event_record(origin, event_ref)

MAX_EVENT_MAPPING_BYTES = 65_536
MAX_EVENT_PAYLOAD_BYTES = 131_072
MAX_DELIVERY_ATTEMPTS = 5

CORE_EVENT_TYPES = frozenset(
    {
        "user.created",
        'user.merged',
        'user.telegram_linked',
        "telegram.resource_bound",
        "form.completed",
        "form.configuration_changed",
        "workflow.configuration_changed",
        "order.created",
        "order.checkout_completed",
        "order.payment_confirmed",
        "order.stock_allocated",
        "payment.duplicate_received",
        "order.fulfillment_started",
        "order.fulfillment_awaiting_user",
        "order.fulfillment_awaiting_admin",
        "order.fulfillment_completed",
        "order.fulfillment_failed",
        "access.granted",
        "access.expiring",
        "access.expired",
        "access.revoked",
        "coupon.issued",
        "marketing.lapsed_access_due",
        "referral.rewarded",
        "support.thread_created",
        "support.message_recorded",
        "quota.consumed",
        "quota.exhausted",
        "job.completed",
        "job.failed",
        "schedule.triggered",
    }
)
EVENT_REACTION_TYPES = {
    "marketing.lapsed_access_due": frozenset({"marketing.lapsed_access_due"}),
    "order.fulfillment": frozenset({"order.checkout_completed", "order.payment_confirmed", "order.stock_allocated"}),
    **{f"{event_type}.notification": frozenset({event_type}) for event_type in (
        "access.expiring", "access.expired", "referral.rewarded", "form.completed",
        "form.configuration_changed", "workflow.configuration_changed", "payment.duplicate_received",
    )},
}
EVENT_SOURCE_TYPES = frozenset(
    {
        "telegram",
        "domain",
        "payment",
        "form",
        "workflow",
        "scheduler",
        "job",
        "webhook",
        "extension",
        "admin",
    }
)

_EVENT_TYPE_RE = re.compile(r"^[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+$")
_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}$")
_CORE_CONSUMER_RE = re.compile(r"^core\.[a-z][a-z0-9_.-]{0,122}$")
_EXTENSION_CONSUMER_RE = re.compile(
    r"^ext\.[a-z][a-z0-9_]{0,47}\.[a-z][a-z0-9_.-]{0,95}$"
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _identifier(value: object, field: str) -> str:
    normalized = str(value or "").strip()
    if not _IDENTIFIER_RE.fullmatch(normalized):
        raise ValueError(f"invalid {field}")
    return normalized


def normalize_event_type(value: object) -> str:
    normalized = str(value or "").strip().casefold()
    if len(normalized) > 128 or not _EVENT_TYPE_RE.fullmatch(normalized):
        raise ValueError("invalid event type")
    return normalized


def _mapping(value: object, field: str, *, max_bytes: int) -> dict[str, Any]:
    if value is None:
        value = {}
    if not isinstance(value, Mapping):
        raise TypeError(f"{field} must be an object")
    normalized = dict(value)
    try:
        encoded = json.dumps(
            normalized,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be JSON-compatible") from exc
    if len(encoded.encode("utf-8")) > max_bytes:
        raise ValueError(f"{field} exceeds its bounded size")
    decoded = json.loads(encoded)
    if not isinstance(decoded, dict):
        raise TypeError(f"{field} must be an object")
    return decoded


def _json(value: Mapping[str, Any], *, max_bytes: int, field: str) -> str:
    normalized = _mapping(value, field, max_bytes=max_bytes)
    return json.dumps(
        normalized,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _decode_mapping(value: object) -> dict[str, Any]:
    try:
        result = json.loads(str(value or "{}"))
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise ValueError("persisted event JSON is invalid") from exc
    if not isinstance(result, dict):
        raise ValueError("persisted event JSON is not an object")
    return result


@dataclass(frozen=True)
class DomainEventEnvelope:
    event_id: str
    event_type: str
    contract_version: int
    occurred_at: str
    source_type: str
    actor: Mapping[str, Any]
    chat: Mapping[str, Any]
    subject: Mapping[str, Any]
    correlation_id: str
    idempotency_key: str
    payload: Mapping[str, Any]

    def to_record(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "event_type": self.event_type,
            "contract_version": self.contract_version,
            "occurred_at": self.occurred_at,
            "source_type": self.source_type,
            "actor_json": _json(
                self.actor, max_bytes=MAX_EVENT_MAPPING_BYTES, field="event actor"
            ),
            "chat_json": _json(
                self.chat, max_bytes=MAX_EVENT_MAPPING_BYTES, field="event chat"
            ),
            "subject_json": _json(
                self.subject, max_bytes=MAX_EVENT_MAPPING_BYTES, field="event subject"
            ),
            "correlation_id": self.correlation_id,
            "idempotency_key": self.idempotency_key,
            "payload_json": _json(
                self.payload, max_bytes=MAX_EVENT_PAYLOAD_BYTES, field="event payload"
            ),
        }


def create_domain_event(
    event_type: object,
    *,
    source_type: str,
    actor: Mapping[str, Any] | None = None,
    chat: Mapping[str, Any] | None = None,
    subject: Mapping[str, Any] | None = None,
    payload: Mapping[str, Any] | None = None,
    correlation_id: object | None = None,
    idempotency_key: object,
    event_id: object | None = None,
    contract_version: int = 1,
    occurred_at: str | None = None,
) -> DomainEventEnvelope:
    """Build a bounded, secret-free envelope without accepting runtime objects."""
    normalized_type = normalize_event_type(event_type)
    normalized_source = str(source_type or "").strip().casefold()
    if normalized_source not in EVENT_SOURCE_TYPES:
        raise ValueError("unsupported event source")
    version = int(contract_version)
    if version < 1 or version > 1000:
        raise ValueError("event contract version is invalid")
    normalized_id = _identifier(event_id or uuid.uuid4().hex, "event id")
    normalized_correlation = _identifier(
        correlation_id or normalized_id, "correlation id"
    )
    normalized_idempotency = _identifier(idempotency_key, "event idempotency key")
    return DomainEventEnvelope(
        event_id=normalized_id,
        event_type=normalized_type,
        contract_version=version,
        occurred_at=str(occurred_at or _utc_now()),
        source_type=normalized_source,
        actor=_mapping(
            actor, "event actor", max_bytes=MAX_EVENT_MAPPING_BYTES
        ),
        chat=_mapping(chat, "event chat", max_bytes=MAX_EVENT_MAPPING_BYTES),
        subject=_mapping(
            subject, "event subject", max_bytes=MAX_EVENT_MAPPING_BYTES
        ),
        correlation_id=normalized_correlation,
        idempotency_key=normalized_idempotency,
        payload=_mapping(
            payload, "event payload", max_bytes=MAX_EVENT_PAYLOAD_BYTES
        ),
    )


def domain_event_from_record(record: Mapping[str, Any]) -> DomainEventEnvelope:
    return create_domain_event(
        record["event_type"],
        source_type=str(record["source_type"]),
        actor=_decode_mapping(record.get("actor_json")),
        chat=_decode_mapping(record.get("chat_json")),
        subject=_decode_mapping(record.get("subject_json")),
        payload=_decode_mapping(record.get("payload_json")),
        correlation_id=record["correlation_id"],
        idempotency_key=record["idempotency_key"],
        event_id=record["event_id"],
        contract_version=int(record["contract_version"]),
        occurred_at=str(record["occurred_at"]),
    )


def publish_domain_event(envelope: DomainEventEnvelope, *, _conn=None) -> tuple[dict[str, Any], bool]:
    """Persist an event for post-commit delivery."""
    if not isinstance(envelope, DomainEventEnvelope):
        raise TypeError("a DomainEventEnvelope is required")
    return insert_outbox_event_record(envelope.to_record(), conn=_conn)


def accept_inbound_domain_event(
    source_key: object,
    envelope: DomainEventEnvelope,
) -> tuple[dict[str, Any], bool]:
    """Persist an external/extension event before invoking any consumer."""
    normalized_source = _identifier(source_key, "inbox source key")
    if envelope.source_type not in {"webhook", "extension", "telegram", "payment"}:
        raise ValueError("this event source must use the local outbox")
    return insert_inbox_event_record(normalized_source, envelope.to_record())


class EventDeliveryError(RuntimeError):
    def __init__(self, code: str, detail: str, *, retryable: bool) -> None:
        super().__init__(detail)
        self.code = _identifier(code, "delivery error code")
        self.detail = str(detail)[:512]
        self.retryable = bool(retryable)


@dataclass(frozen=True)
class EventConsumerResult:
    status: str = "delivered"
    workflow_key: str | None = None


@dataclass(frozen=True)
class EventDeliveryContext:
    envelope: DomainEventEnvelope
    origin: str
    event_ref: str
    delivery_id: str
    consumer_key: str
    attempt: int

    @property
    def execution(self) -> ExecutionContext:
        """Restore the original channel separately from worker execution."""
        event = self.envelope
        actor_id = event.actor.get("user_id")
        if actor_id is not None:
            from database.requests import resolve_account_id
            actor_id = resolve_account_id(int(actor_id))
        return ExecutionContext(
            actor_id=int(actor_id) if actor_id is not None else None,
            source="worker",
            origin_source=str(event.chat.get("origin_source") or (
                "telegram" if event.source_type == "telegram" else "system"
            )),
            request_id=f"event:{event.event_id}",
            correlation_id=event.correlation_id,
            locale=str(event.chat.get("locale") or "ru"),
            timezone=str(event.chat.get("timezone") or "UTC"),
            resource_id=event.chat.get("managed_resource_id"),
            source_metadata=event.chat,
        )


EventConsumer = Callable[
    [EventDeliveryContext],
    EventConsumerResult | None | Awaitable[EventConsumerResult | None],
]


@dataclass(frozen=True)
class _ConsumerRegistration:
    consumer_key: str
    event_types: frozenset[str]
    handler: EventConsumer
    reaction_key: str | None = None


CORE_EVENT_CONSUMERS: dict[str, _ConsumerRegistration] = {}
_CORE_INITIALIZED = False


def register_core_event_consumer(
    consumer_key: str,
    event_types: set[str] | frozenset[str] | tuple[str, ...],
    handler: EventConsumer,
    *,
    replace: bool = False,
) -> str:
    """Register a code-owned consumer; this is not extension platform v2."""
    normalized_key = str(consumer_key or "").strip().casefold()
    if not _CORE_CONSUMER_RE.fullmatch(normalized_key):
        raise ValueError("invalid core event consumer key")
    normalized_types = frozenset(
        "*" if str(item).strip() == "*" else normalize_event_type(item)
        for item in event_types
    )
    if not normalized_types:
        raise ValueError("a core event consumer requires event types")
    if not callable(handler):
        raise TypeError("event consumer must be callable")
    if normalized_key in CORE_EVENT_CONSUMERS and not replace:
        raise ValueError(f"event consumer already registered: {normalized_key}")
    CORE_EVENT_CONSUMERS[normalized_key] = _ConsumerRegistration(
        normalized_key, normalized_types, handler
    )
    return normalized_key


def register_extension_event_consumer(
    extension_id: str,
    consumer_name: str,
    event_types: set[str] | frozenset[str] | tuple[str, ...],
    handler: EventConsumer,
    *,
    replace: bool = False,
    reaction_key: str | None = None,
) -> str:
    """Register one capability-validated extension event consumer."""
    from database.db_extensions import normalize_extension_id

    ext_id = normalize_extension_id(extension_id)
    local = str(consumer_name or "").strip().casefold()
    normalized_key = f"ext.{ext_id}.{local}"
    if not _EXTENSION_CONSUMER_RE.fullmatch(normalized_key):
        raise ValueError("invalid extension event consumer key")
    normalized_types = frozenset(
        "*" if str(item).strip() == "*" else normalize_event_type(item)
        for item in event_types
    )
    if not normalized_types:
        raise ValueError("an extension event consumer requires event types")
    if reaction_key is not None and EVENT_REACTION_TYPES.get(reaction_key) != normalized_types:
        raise ValueError("replacement must cover exactly one allowed core reaction")
    if not callable(handler):
        raise TypeError("event consumer must be callable")
    if normalized_key in CORE_EVENT_CONSUMERS and not replace:
        raise ValueError(f"event consumer already registered: {normalized_key}")
    CORE_EVENT_CONSUMERS[normalized_key] = _ConsumerRegistration(
        normalized_key, normalized_types, handler, reaction_key
    )
    return normalized_key


def remove_extension_event_consumers(extension_id: str) -> None:
    from database.db_extensions import normalize_extension_id

    prefix = f"ext.{normalize_extension_id(extension_id)}."
    for key in list(CORE_EVENT_CONSUMERS):
        if key.startswith(prefix):
            CORE_EVENT_CONSUMERS.pop(key, None)


def initialize_core_event_consumers() -> None:
    global _CORE_INITIALIZED
    if _CORE_INITIALIZED:
        return
    from bot.services.fulfillment import consume_order_fulfillment_event
    from bot.services.orders import consume_order_form_event
    from bot.services.workflow_runtime import consume_workflow_event
    from bot.services.marketing import consume_lapsed_access_event

    register_core_event_consumer(
        "core.order_checkout",
        {"form.completed"},
        consume_order_form_event,
        replace=True,
    )

    register_core_event_consumer(
        "core.order_fulfillment",
        {"order.checkout_completed", "order.payment_confirmed", "order.stock_allocated"},
        consume_order_fulfillment_event,
        replace=True,
    )

    register_core_event_consumer(
        "core.lapsed_access_campaign",
        {"marketing.lapsed_access_due"},
        consume_lapsed_access_event,
        replace=True,
    )

    register_core_event_consumer(
        "core.access_notifications",
        {"access.expiring", "access.expired"},
        consume_notification_event,
        replace=True,
    )

    register_core_event_consumer(
        "core.marketing_notifications",
        {"referral.rewarded"},
        consume_notification_event,
        replace=True,
    )

    register_core_event_consumer(
        "core.configuration_notifications",
        {"form.configuration_changed", "workflow.configuration_changed"},
        consume_notification_event,
        replace=True,
    )
    register_core_event_consumer(
        "core.payment_notifications", {"payment.duplicate_received"}, consume_notification_event, replace=True,
    )

    register_core_event_consumer(
        "core.workflow_runtime",
        {"*"},
        consume_workflow_event,
        replace=True,
    )
    _CORE_INITIALIZED = True


async def invoke_event_reaction(
    reaction_key: str, context: EventDeliveryContext, default: EventConsumer,
) -> EventConsumerResult:
    """Run the explicitly selected reaction under the existing core receipt."""
    from database.requests import get_setting

    if context.envelope.event_type not in EVENT_REACTION_TYPES.get(reaction_key, ()):
        raise ValueError("event does not belong to the allowed reaction")
    selected = str(get_setting(f"event_reaction.{reaction_key}") or "").strip()
    handler = default
    if selected:
        registration = CORE_EVENT_CONSUMERS.get(selected)
        if registration is None or registration.reaction_key != reaction_key:
            raise EventDeliveryError(
                "event_reaction_unavailable", "The selected reaction is unavailable.", retryable=True,
            )
        handler = registration.handler
    result = handler(context)
    if inspect.isawaitable(result):
        result = await result
    if result is None:
        return EventConsumerResult()
    if not isinstance(result, EventConsumerResult) or result.status not in {"delivered", "skipped"}:
        raise TypeError("invalid core reaction result")
    return result


def validate_event_reaction_selection(reaction_key: str, consumer_key: str) -> str:
    """Use the existing configuration editor to select one declared replacement."""
    if reaction_key not in EVENT_REACTION_TYPES:
        raise ValueError("unsupported core reaction")
    selected = str(consumer_key or "").strip()
    if selected:
        registration = CORE_EVENT_CONSUMERS.get(selected)
        if registration is None or registration.reaction_key != reaction_key:
            raise ValueError("select a registered implementation of this reaction, or an empty value for core")
    return selected


async def consume_notification_event(context: EventDeliveryContext) -> EventConsumerResult:
    if context.envelope.event_type == "form.completed":
        if form_notification_recipient(context) is None:
            return EventConsumerResult("skipped")
    if context.envelope.event_type == "payment.duplicate_received":
        from bot.services.payments import duplicate_payment_notification_recipient

        if duplicate_payment_notification_recipient(context.envelope) is None:
            return EventConsumerResult("skipped")
    return await invoke_event_reaction(
        f"{context.envelope.event_type}.notification", context, deliver_event,
    )


def form_notification_recipient(context: EventDeliveryContext) -> tuple[dict, dict] | None:
    """Keep completion ownership and recipient access outside replaceable code."""
    from bot.services.authorization import actor_has_permission
    from database.requests import get_form_session, get_user_by_id

    event = context.envelope
    session_id = event.payload.get("form_session_id")
    domain = get_form_session(session_id) if isinstance(session_id, str) else None
    if (
        event.event_type != "form.completed" or domain is None
        or domain["status"] != "completed" or domain["completion_event_id"] != event.event_id
        or event.subject.get("type") != "form_session" or event.subject.get("key") != session_id
        or context.execution.actor_id != domain["actor_user_id"]
    ):
        raise EventDeliveryError("form_notice_mismatch", "Notification does not match a completed form.", retryable=False)
    recipient_id = int(context.consumer_key.removeprefix("core.form_notifications."))
    recipient = get_user_by_id(recipient_id)
    if (
        not domain["notify_admins"] or recipient is None or recipient["is_banned"]
        or not actor_has_permission(recipient_id, "core.forms.view")
    ):
        return None
    return domain, recipient


def _matching_consumers(
    envelope: DomainEventEnvelope, *, origin: str, event_ref: str,
) -> tuple[_ConsumerRegistration, ...]:
    matches = [
        registration
        for _, registration in sorted(CORE_EVENT_CONSUMERS.items())
        if registration.reaction_key is None
        and ("*" in registration.event_types or envelope.event_type in registration.event_types)
    ]
    if envelope.event_type == "form.completed":
        from bot.services.authorization import permission_recipients
        from database.requests import get_form_session

        prefix = "core.form_notifications."
        domain = get_form_session(str(envelope.payload.get("form_session_id") or ""))
        keys = set()
        if domain and domain["notify_admins"] and domain["completion_event_id"] == envelope.event_id:
            keys.update(f"{prefix}{actor_id}" for actor_id in permission_recipients("core.forms.view"))
        # Retain failed recipients so revocation can settle their delivery as skipped.
        keys.update(
            row["consumer_key"] for row in list_event_delivery_records(origin, event_ref)
            if row["consumer_key"].startswith(prefix)
        )
        matches.extend(
            _ConsumerRegistration(key, frozenset({"form.completed"}), consume_notification_event)
            for key in sorted(keys)
        )
    if envelope.event_type == 'support.message_recorded':
        from bot.services.support import notification_recipients, consume_notification

        prefix = 'core.support_notifications.'
        keys = {f'{prefix}{actor_id}' for actor_id in notification_recipients(envelope)}
        keys.update(row['consumer_key'] for row in list_event_delivery_records(origin, event_ref)
                    if row['consumer_key'].startswith(prefix))
        matches.extend(_ConsumerRegistration(key, frozenset({'support.message_recorded'}), consume_notification)
                       for key in sorted(keys))
    return tuple(matches)


async def _deliver_one(
    registration: _ConsumerRegistration,
    *,
    envelope: DomainEventEnvelope,
    origin: str,
    event_ref: str,
    event_claim_token: str,
) -> dict[str, Any]:
    delivery = ensure_event_delivery_record(
        origin, event_ref, registration.consumer_key
    )
    if delivery["status"] in {"delivered", "skipped", "terminal_failed"}:
        return delivery
    token = uuid.uuid4().hex
    claimed = claim_event_delivery_record(
        str(delivery["delivery_id"]),
        expected_version=int(delivery["version"]),
        claim_token=token,
        event_claim_token=event_claim_token,
    )
    if claimed is None:
        return ensure_event_delivery_record(
            origin, event_ref, registration.consumer_key
        )
    status = "delivered"
    error_code = None
    error_detail = None
    retry_delay = 0
    try:
        context = EventDeliveryContext(
            envelope=envelope,
            origin=origin,
            event_ref=event_ref,
            delivery_id=str(claimed["delivery_id"]),
            consumer_key=registration.consumer_key,
            attempt=int(claimed["attempts"]),
        )
        result = registration.handler(context)
        if inspect.isawaitable(result):
            result = await result
        if result is not None:
            if not isinstance(result, EventConsumerResult):
                raise TypeError("event consumer returned an invalid result")
            if result.status not in {"delivered", "skipped"}:
                raise TypeError("event consumer returned an invalid status")
            status = result.status
    except (EventDeliveryError, DeliveryError) as exc:
        status = (
            "retryable_failed"
            if exc.retryable and int(claimed["attempts"]) < MAX_DELIVERY_ATTEMPTS
            else "terminal_failed"
        )
        error_code = exc.code
        error_detail = getattr(exc, "detail", exc.code)
        retry_delay = min(2 ** int(claimed["attempts"]), 300)
    except Exception as exc:
        status = (
            "retryable_failed"
            if int(claimed["attempts"]) < MAX_DELIVERY_ATTEMPTS
            else "terminal_failed"
        )
        error_code = "consumer_error"
        error_detail = type(exc).__name__
        retry_delay = min(2 ** int(claimed["attempts"]), 300)
        logger.warning(
            "Domain event consumer failed safely: event_id=%s type=%s consumer=%s attempt=%s error=%s",
            envelope.event_id,
            envelope.event_type,
            registration.consumer_key,
            claimed["attempts"],
            type(exc).__name__,
        )
    settled = settle_event_delivery_record(
        str(claimed["delivery_id"]),
        expected_version=int(claimed["version"]),
        claim_token=token,
        status=status,
        error_code=error_code,
        error_detail=error_detail,
        retry_delay_seconds=retry_delay,
    )
    if settled is None:
        raise RuntimeError("event delivery settlement lost its claim")
    return settled


async def process_domain_event(
    origin: str,
    event_ref: str,
) -> dict[str, Any] | None:
    """Claim and deliver one event through idempotent consumer ledgers."""
    initialize_core_event_consumers()
    current = get_event_record(origin, event_ref)
    if current is None:
        return None
    if current["status"] in {"delivered", "terminal_failed"}:
        return current
    token = uuid.uuid4().hex
    claimed = claim_event_record(
        origin,
        event_ref,
        expected_version=int(current["version"]),
        claim_token=token,
    )
    if claimed is None:
        return get_event_record(origin, event_ref)
    envelope = domain_event_from_record(claimed)

    async def deliver_consumers() -> None:
        for registration in _matching_consumers(envelope, origin=origin, event_ref=event_ref):
            if not heartbeat_event_record(origin, event_ref, claim_token=token):
                raise ClaimLostError("event owner was canceled, expired or replaced")
            await _deliver_one(
                registration, envelope=envelope, origin=origin, event_ref=event_ref,
                event_claim_token=token,
            )

    try:
        await await_with_claim_lease(
            deliver_consumers(),
            renew=lambda: heartbeat_event_record(origin, event_ref, claim_token=token),
            interval_seconds=EVENT_CLAIM_LEASE_SECONDS / 3,
        )
    except ClaimLostError:
        return get_event_record(origin, event_ref)
    deliveries = list_event_delivery_records(origin, event_ref)
    if any(row["status"] == "retryable_failed" for row in deliveries):
        status = "retryable_failed"
        code = "delivery_retryable"
        detail = "One or more consumers require retry."
        delay = min(2 ** int(claimed["attempts"]), 300)
    elif any(row["status"] == "terminal_failed" for row in deliveries):
        status = "terminal_failed"
        code = "delivery_terminal"
        detail = "One or more consumers failed terminally."
        delay = 0
    elif any(row["status"] in {"pending", "processing"} for row in deliveries):
        status = "retryable_failed"
        code = "delivery_incomplete"
        detail = "One or more consumers were not claimed."
        delay = 1
    else:
        status = "delivered"
        code = detail = None
        delay = 0
    settled = settle_event_record(
        origin,
        event_ref,
        expected_version=int(claimed["version"]),
        claim_token=token,
        status=status,
        error_code=code,
        error_detail=detail,
        retry_delay_seconds=delay,
    )
    if settled is None:
        raise RuntimeError("event settlement lost its claim")
    return settled


async def process_pending_domain_events(
    *,
    limit: int = 50,
) -> dict[str, int]:
    """Drain a bounded batch through the shared event and consumer claims."""
    initialize_core_event_consumers()
    counts = {"examined": 0, "delivered": 0, "retryable_failed": 0, "terminal_failed": 0}
    for item in list_ready_event_refs(limit=limit):
        counts["examined"] += 1
        result = await process_domain_event(
            str(item["event_origin"]),
            str(item["event_ref"]),
        )
        if result and result.get("status") in counts:
            counts[str(result["status"])] += 1
    return counts


async def recover_domain_event_runtime(
    *,
    limit: int = 100,
) -> dict[str, Any]:
    recovered = recover_event_claims(limit=limit)
    processed = await process_pending_domain_events(limit=limit)
    return {"recovered": recovered, "processed": processed}


__all__ = [
    "CORE_EVENT_CONSUMERS",
    "CORE_EVENT_TYPES",
    "DomainEventEnvelope",
    "EVENT_SOURCE_TYPES",
    "EventConsumerResult",
    "EventDeliveryContext",
    "EventDeliveryError",
    "accept_inbound_domain_event",
    "create_domain_event",
    "domain_event_from_record",
    "initialize_core_event_consumers",
    "normalize_event_type",
    "process_domain_event",
    "process_pending_domain_events",
    "publish_domain_event",
    "recover_domain_event_runtime",
    "register_core_event_consumer",
    "register_extension_event_consumer",
    "remove_extension_event_consumers",
]
