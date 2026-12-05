"""Order ownership, immutable checkout snapshots, and pre-payment transitions."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping

from bot.services.catalog import build_offer_snapshot, normalize_catalog_key
from bot.services.domain_events import (
    DomainEventEnvelope,
    EventConsumerResult,
    EventDeliveryContext,
    create_domain_event,
)
from bot.services.promotions import normalize_promo_code, pending_promo_for_offer
from bot.application.context import ExecutionContext
from bot.application.authorization import require_account_action
from bot.extensions.business import evaluate_business_policies
from bot.extensions.pricing import calculate_order_price
from bot.services.authorization import require_permission
from database.requests import (
    apply_promo_to_order_record,
    cancel_order_record,
    commerce_summary_record,
    complete_order_form_record,
    confirm_order_checkout_record,
    create_order_record,
    expire_stale_order_records,
    get_order_record,
    commerce_fingerprint,
    get_user_by_id,
    list_order_records,
)


ORDER_CHECKOUT_TTL_SECONDS = 24 * 60 * 60
@dataclass(frozen=True)
class OrderStartResult:
    order: Mapping[str, Any]
    created: bool
    requires_form: bool


@dataclass(frozen=True)
class CheckoutResult:
    order: Mapping[str, Any]
    changed: bool
    payment_required: bool
    fulfillment_queued: bool


def _utc_text(value: datetime | None = None) -> str:
    current = value or datetime.now(timezone.utc)
    return current.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _event(
    event_type: str,
    *,
    user_id: int,
    public_order_id: str,
    correlation_id: str,
    idempotency_key: str,
    payload: Mapping[str, Any],
    status: str,
    execution: ExecutionContext,
) -> DomainEventEnvelope:
    return create_domain_event(
        event_type,
        source_type="domain",
        chat=execution.event_metadata(),
        actor={
            "kind": "user",
            "user_id": int(user_id),
        },
        subject={
            "type": "order",
            "key": str(public_order_id),
            "public_order_id": str(public_order_id),
            "status": str(status),
        },
        correlation_id=str(correlation_id),
        idempotency_key=str(idempotency_key),
        payload=dict(payload),
    )


def hydrate_order(row: Mapping[str, Any]) -> dict[str, Any]:
    result = dict(row)
    result["items"] = [{**item, "catalog_snapshot": json.loads(item["catalog_snapshot_json"]),
                        "fulfillment_result": json.loads(item.get("fulfillment_result_json") or "{}")} for item in result["items"]]
    result["fulfilled_item_count"] = sum(item["fulfillment_status"] == "completed" for item in result["items"])
    result["partially_fulfilled"] = 0 < result["fulfilled_item_count"] < len(result["items"])
    return result


def order_requires_admin_resolution(order: Mapping[str, Any]) -> bool:
    """Completed financial obligations are recovered through existing admin tools."""
    return (
        order.get("checkout_status") == "completed"
        and order.get("payment_status") in {"confirmed", "not_required"}
        and (order.get("fulfillment_status") in {"failed", "canceled"} or order.get("stock_status") == "shortage")
    )


def start_order_checkout(
    *, execution: ExecutionContext, items: list[Mapping[str, Any]],
    locale: str | None = None, allow_hidden: bool = False, idempotency_key: object,
    correlation_id: object | None = None, promo_code: object | None = None,
    cart_snapshot: Mapping[str, Any] | None = None,
    cart_request: Mapping[str, Any] | None = None,
) -> OrderStartResult:
    from bot.services.commerce_quantity import quantity_terms
    from bot.services.money import validate_minor

    user = get_user_by_id(execution.require_actor())
    if user is None:
        raise KeyError("user not found")
    semantic_key = str(idempotency_key or "").strip()
    if not semantic_key or len(semantic_key) > 255:
        raise ValueError("Order idempotency key is required and bounded")
    if not isinstance(items, (list, tuple)) or not 1 <= len(items) <= 100:
        raise ValueError("Order requires 1..100 items")
    selectors = []
    for item in items:
        if not isinstance(item, Mapping) or set(item) - {"offer_id", "offer_key", "quantity"}:
            raise ValueError("invalid Order item")
        if (item.get("offer_id") is None) == (item.get("offer_key") is None):
            raise ValueError("Order item requires one Offer identity")
        quantity = item.get("quantity", 1)
        if type(quantity) is not int or not 1 <= quantity <= 1_000_000:
            raise ValueError("quantity must be an integer between 1 and 1000000")
        if item.get("offer_id") is not None and (type(item["offer_id"]) is not int or item["offer_id"] <= 0):
            raise ValueError("offer_id must be a positive integer")
        selectors.append({"offer_id": item.get("offer_id"),
                          "offer_key": normalize_catalog_key(item["offer_key"], field="offer_key") if item.get("offer_key") is not None else None,
                          "quantity": quantity})
    request_fingerprint = commerce_fingerprint({"items": selectors, "promo_code": normalize_promo_code(promo_code) if promo_code else None,
        "cart_id": cart_snapshot["id"] if cart_snapshot else None, "cart_version": cart_snapshot["version"] if cart_snapshot else None})
    public_order_id = "ord_" + uuid.uuid5(uuid.NAMESPACE_URL, f"gimnast:order:{user['id']}:{semantic_key}").hex[:24]
    existing = get_order_record(user_id=user["id"], idempotency_key=semantic_key)
    if existing is not None:
        if existing["request_fingerprint"] != request_fingerprint:
            raise ValueError("Order idempotency key is bound to another checkout")
        return OrderStartResult(hydrate_order(existing), False, existing["checkout_status"] == "awaiting_form")
    require_account_action(execution)
    prepared = []
    for item in selectors:
        snapshot = build_offer_snapshot(offer_id=item["offer_id"], offer_key=item["offer_key"],
                                        locale=locale or execution.locale, allow_hidden=allow_hidden)
        snapshot = quantity_terms(snapshot, item["quantity"])
        snapshot.pop("fingerprint", None)
        snapshot["fingerprint"] = commerce_fingerprint(snapshot)
        prepared.append({"snapshot": snapshot, "quantity": item["quantity"]})
    if len({item["snapshot"]["offer"]["id"] for item in prepared}) != len(prepared):
        raise ValueError("Order Offer identities must be unique")
    currencies = {item["snapshot"]["offer"]["currency"] for item in prepared}
    if len(currencies) != 1:
        raise ValueError("Order items must use one currency")
    currency = next(iter(currencies))
    quotes = calculate_order_price(prepared, execution=execution)
    records = []
    for position, (item, quote) in enumerate(zip(prepared, quotes)):
        snapshot = item["snapshot"]
        offer, product, group = (snapshot[kind] for kind in ("offer", "product", "group"))
        original = validate_minor(quote.unit_amount_minor * item["quantity"])
        record = {"group_id": group["id"], "product_id": product["id"], "offer_id": offer["id"],
            "quantity": item["quantity"], "quantity_mode": offer["quantity_mode"], "stock_required": int(offer["stock_enabled"]),
            "catalog_snapshot_json": json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
            "catalog_snapshot_fingerprint": snapshot["fingerprint"], "group_name_snapshot": group["name"]["display"],
            "product_name_snapshot": product["name"]["display"], "offer_name_snapshot": offer["name"]["display"],
            "description_snapshot": offer["description"]["display"], "unit_amount_minor": quote.unit_amount_minor,
            "original_amount_minor": original, "promo_allowed": quote.promo_allowed,
            "pre_payment_form_revision_id": offer.get("pre_payment_form_revision_id"),
            "fulfillment_workflow_revision_id": offer.get("fulfillment_workflow_revision_id")}
        if cart_snapshot:
            source = cart_snapshot["items"][position]
            record.update(source_cart_item_id=source["id"], source_cart_item_version=source["version"])
        records.append(record)
    original = validate_minor(sum(item["original_amount_minor"] for item in records))
    selected_promo, visit_id = None, None
    if any(item.promo_allowed for item in quotes):
        if promo_code is not None and str(promo_code).strip():
            selected_promo = normalize_promo_code(promo_code)
        else:
            for item, quote in zip(prepared, quotes):
                if quote.promo_allowed:
                    selected_promo, visit_id = pending_promo_for_offer(user_id=user["id"], offer_snapshot=item["snapshot"])
                    if selected_promo:
                        break
    policy_items = [{key: item[key] for key in ("offer_id", "product_id", "group_id", "quantity", "unit_amount_minor", "original_amount_minor", "promo_allowed")} for item in records]
    decision = evaluate_business_policies("order.start", {"items": policy_items, "amount_minor": original, "currency": currency}, execution=execution)
    if not decision.allowed:
        raise PermissionError(decision.reason or "business_policy_denied")
    correlation = str(correlation_id or execution.correlation_id)
    requires_form = any(item["pre_payment_form_revision_id"] is not None for item in records)
    event = _event("order.created", execution=execution, user_id=user["id"], public_order_id=public_order_id,
        correlation_id=correlation, idempotency_key=f"order.created:{public_order_id}", status="created",
        payload={"public_order_id": public_order_id, "user_id": user["id"], "item_count": len(records),
                 "amount_minor": original, "currency": currency})
    row, created = create_order_record({"public_order_id": public_order_id, "user_id": user["id"],
        "idempotency_key": semantic_key, "request_fingerprint": request_fingerprint,
        "composition_fingerprint": commerce_fingerprint(records), "items": records, "cart_request": cart_request,
        "original_amount_minor": original, "currency": currency,
        "checkout_status": "awaiting_form" if requires_form else "awaiting_confirmation",
        "correlation_id": correlation, "expires_at": _utc_text(datetime.now(timezone.utc) + timedelta(seconds=ORDER_CHECKOUT_TTL_SECONDS)),
        "execution_json": json.dumps(execution.to_record(), ensure_ascii=False),
        "cart_id": cart_snapshot["id"] if cart_snapshot else None, "cart_version": cart_snapshot["version"] if cart_snapshot else None},
        promo_code=selected_promo, promo_visit_id=visit_id, created_event_record=event.to_record())
    return OrderStartResult(hydrate_order(row), created, row["checkout_status"] == "awaiting_form")


def get_order_for_user(
    public_order_id: object,
    *,
    execution: ExecutionContext,
) -> dict[str, Any] | None:
    user = get_user_by_id(execution.require_actor())
    if user is None:
        return None
    row = get_order_record(
        public_order_id=str(public_order_id), user_id=int(user["id"])
    )
    return hydrate_order(row) if row else None


def get_order_by_id_for_user(
    order_id: int,
    *,
    execution: ExecutionContext,
) -> dict[str, Any] | None:
    user = get_user_by_id(execution.require_actor())
    if user is None:
        return None
    row = get_order_record(order_id=int(order_id), user_id=int(user["id"]))
    return hydrate_order(row) if row else None


def get_order_admin(
    *, execution: ExecutionContext, order_id: int | None = None, public_order_id: str | None = None
) -> dict[str, Any] | None:
    require_permission(execution.require_actor(), "core.orders.view")
    row = get_order_record(order_id=order_id, public_order_id=public_order_id)
    return hydrate_order(row) if row else None


def list_user_orders(
    execution: ExecutionContext,
    *,
    offset: int = 0,
    limit: int = 25,
) -> tuple[list[dict[str, Any]], int]:
    user = get_user_by_id(execution.require_actor())
    if user is None:
        return [], 0
    rows, total = list_order_records(
        user_id=int(user["id"]), offset=offset, limit=limit
    )
    return [hydrate_order(row) for row in rows], total


def list_orders_admin(*, execution: ExecutionContext, **filters: Any) -> tuple[list[dict[str, Any]], int]:
    require_permission(execution.require_actor(), "core.orders.view")
    rows, total = list_order_records(**filters)
    return [hydrate_order(row) for row in rows], total


def list_order_history_admin(
    *, execution: ExecutionContext, order_id: int, section: str, offset: int = 0, limit: int = 10,
) -> tuple[list[dict[str, Any]], int]:
    """Read exact Order links under the target domain's current permission."""
    permissions = {"payments": "core.payments.view", "forms": "core.forms.view",
                   "jobs": "core.jobs.view", "access": "core.access.view", "events": "core.events.view"}
    if section not in permissions:
        raise ValueError("unknown Order history section")
    order = get_order_admin(execution=execution, order_id=order_id)
    if order is None:
        raise KeyError("Order not found")
    require_permission(execution.require_actor(), permissions[section])
    from database.requests import (
        list_access_grant_records, list_background_jobs, list_domain_event_records,
        list_form_sessions, list_payment_intent_records,
    )

    paging = {"offset": offset, "limit": limit}
    if section == "payments":
        return list_payment_intent_records(order_id=order_id, **paging)
    if section == "forms":
        return list_form_sessions(order_id=order_id, **paging)
    if section == "access":
        return list_access_grant_records(source_order_id=order_id, **paging)
    if section == "events":
        return list_domain_event_records(order_id=order_id, **paging)
    return list_background_jobs(order_id=order_id, **paging)


def apply_order_promo(
    public_order_id: object,
    *,
    execution: ExecutionContext,
    promo_code: object,
    quote_version: int,
) -> dict[str, Any]:
    order = get_order_for_user(public_order_id, execution=execution)
    if order is None:
        raise KeyError("Order not found")
    require_account_action(execution)
    row = apply_promo_to_order_record(
        int(order["id"]),
        user_id=int(order["user_id"]),
        code=normalize_promo_code(promo_code),
        expected_quote_version=quote_version,
    )
    return hydrate_order(row)


def confirm_order_checkout(
    public_order_id: object,
    *,
    execution: ExecutionContext,
    quote_version: int,
) -> CheckoutResult:
    order = get_order_for_user(public_order_id, execution=execution)
    if order is None:
        raise KeyError("Order not found")
    if order["checkout_status"] != "completed":
        require_account_action(execution)
    def event_factory(current: Mapping[str, Any]) -> Mapping[str, Any]:
        return _event(
            "order.checkout_completed",
            execution=ExecutionContext.from_record(json.loads(str(current["execution_json"]))),
            user_id=int(current["user_id"]),
            public_order_id=str(current["public_order_id"]),
            correlation_id=str(current["correlation_id"]),
            idempotency_key=f"order.checkout_completed:{current['public_order_id']}",
            payload={
                "order_id": int(current["id"]),
                "public_order_id": str(current["public_order_id"]),
                "user_id": int(current["user_id"]),
                "amount_minor": int(current["payable_amount_minor"]),
                "currency": str(current["currency"]),
                "payment_required": int(current["payable_amount_minor"]) > 0,
                "item_count": len(current["items"]),
            },
            status="checkout_completed",
        ).to_record()

    row, changed = confirm_order_checkout_record(
        int(order["id"]),
        user_id=int(order["user_id"]),
        event_factory=event_factory,
        expected_quote_version=quote_version,
    )
    hydrated = hydrate_order(row)
    payment_required = int(hydrated["payable_amount_minor"]) > 0
    return CheckoutResult(
        order=hydrated,
        changed=changed,
        payment_required=payment_required,
        fulfillment_queued=str(hydrated["fulfillment_status"]) == "queued",
    )


def cancel_order(
    public_order_id: object,
    *,
    execution: ExecutionContext,
) -> dict[str, Any]:
    order = get_order_for_user(public_order_id, execution=execution)
    if order is None:
        raise KeyError("Order not found")
    row, _ = cancel_order_record(
        int(order["id"]), user_id=int(order["user_id"]), reason="user_canceled"
    )
    return hydrate_order(row)


def cancel_order_admin(order_id: int, *, execution: ExecutionContext, reason: str = "admin_canceled") -> dict[str, Any]:
    require_permission(execution.require_actor(), "core.orders.manage")
    row, _ = cancel_order_record(int(order_id), reason=str(reason))
    return hydrate_order(row)


def expire_stale_orders(*, limit: int = 100) -> int:
    return expire_stale_order_records(limit=limit)


def commerce_summary(*, execution: ExecutionContext) -> dict[str, Any]:
    require_permission(execution.require_actor(), "core.orders.view")
    return commerce_summary_record()


async def consume_order_form_event(
    context: EventDeliveryContext,
) -> EventConsumerResult:
    envelope = context.envelope
    if envelope.event_type != "form.completed":
        return EventConsumerResult("skipped")
    order_id = envelope.payload.get("order_id")
    form_session_id = envelope.payload.get("form_session_id")
    if order_id is None:
        return EventConsumerResult("skipped")
    if not form_session_id:
        raise ValueError("Order-linked form event has no form_session_id")
    complete_order_form_record(int(order_id), form_session_id=str(form_session_id))
    return EventConsumerResult("delivered")


__all__ = [
    "CheckoutResult",
    "ORDER_CHECKOUT_TTL_SECONDS",
    "OrderStartResult",
    "apply_order_promo",
    "cancel_order",
    "cancel_order_admin",
    "commerce_summary",
    "confirm_order_checkout",
    "consume_order_form_event",
    "expire_stale_orders",
    "get_order_admin",
    "get_order_by_id_for_user",
    "get_order_for_user",
    "hydrate_order",
    "list_orders_admin",
    "list_order_history_admin",
    "list_user_orders",
    "start_order_checkout",
]
