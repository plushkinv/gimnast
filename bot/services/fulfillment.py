"""Bind financially complete Orders to durable runs of their configured workflow."""

from __future__ import annotations

import json
import uuid
from dataclasses import replace
from collections.abc import Mapping
from typing import Any

from bot.application.context import ExecutionContext
from bot.services.domain_events import (
    EventConsumerResult,
    EventDeliveryContext,
    create_domain_event,
    invoke_event_reaction,
)
from database.requests import (
    fail_unconfigured_order_item_fulfillment_record,
    get_order_item_by_workflow_run_record,
    get_order_record,
    get_order_item_record,
    get_workflow,
    get_workflow_by_key,
    get_workflow_revision,
    link_order_item_fulfillment_run_record,
    list_unsynced_order_workflow_runs,
    sync_order_item_fulfillment_record,
    select_order_item_fulfillment_workflow_record,
)


_RUN_TO_FULFILLMENT = {
    "queued": "running",
    "running": "running",
    "awaiting_user": "awaiting_user",
    "awaiting_admin": "awaiting_admin",
    "awaiting_external": "awaiting_external",
    "completed": "completed",
    "failed": "failed",
    "canceled": "canceled",
}

_FULFILLMENT_EVENTS = {
    "awaiting_user": "order.fulfillment_awaiting_user",
    "awaiting_admin": "order.fulfillment_awaiting_admin",
    "completed": "order.fulfillment_completed",
    "failed": "order.fulfillment_failed",
    "canceled": "order.fulfillment_failed",
}


def _event(
    event_type: str,
    *,
    order: Mapping[str, Any],
    workflow_run_id: str | None,
    workflow_status: str,
    workflow_revision_id: int | None = None,
    current_step_key: str | None = None,
    run_version: int | None = None,
    error_code: str | None = None,
) -> Mapping[str, Any]:
    suffix = (
        f"{workflow_run_id}:{run_version}:{workflow_status}"
        if workflow_run_id
        else f"missing:{order['id']}"
    )
    return create_domain_event(
        event_type,
        source_type="workflow" if workflow_run_id else "domain",
        chat=ExecutionContext.from_record(json.loads(str(order["execution_json"]))).event_metadata(),
        actor={
            "kind": "user",
            "user_id": int(order["user_id"]),
        },
        subject={
            "type": "order_item",
            "key": f"order-item:{order['id']}",
            "order_id": int(order["order_id"]),
            "order_item_id": int(order["id"]),
            "quantity": int(order["quantity"]),
            "user_id": int(order["user_id"]),
            "status": workflow_status,
        },
        payload={
            "order_id": int(order["order_id"]),
            "order_item_id": int(order["id"]),
            "quantity": int(order["quantity"]),
            "public_order_id": str(order["public_order_id"]),
            "workflow_run_id": workflow_run_id,
            "workflow_revision_id": workflow_revision_id or order.get("fulfillment_workflow_revision_id"),
            "workflow_status": workflow_status,
            "current_step_key": current_step_key,
            "error_code": error_code,
        },
        correlation_id=str(order["correlation_id"]),
        idempotency_key=f"{event_type}:{suffix}",
        event_id=uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"gimnast:{event_type}:{order['public_order_id']}:{suffix}",
        ).hex,
    ).to_record()


async def consume_order_fulfillment_event(
    context: EventDeliveryContext,
) -> EventConsumerResult:
    """Start the current configuration once; continue only the existing owned run."""
    event = context.envelope
    if event.event_type not in {
        "order.checkout_completed",
        "order.payment_confirmed",
        "order.stock_allocated",
    }:
        return EventConsumerResult("skipped")
    order_id = event.payload.get("order_id")
    if order_id is None:
        raise ValueError("Order fulfillment event has no order_id")
    order = get_order_record(order_id=int(order_id))
    if order is None:
        raise RuntimeError("Order fulfillment event references a missing Order")
    if context.execution.actor_id != int(order["user_id"]):
        raise ValueError("Order fulfillment event owner mismatch")
    if order["checkout_status"] != "completed" or order["payment_status"] not in {"confirmed", "not_required"}:
        return EventConsumerResult("skipped")
    if order["stock_status"] not in {"not_required", "consumed"}:
        return EventConsumerResult("skipped")
    if order["fulfillment_status"] in {"completed", "canceled"}:
        return EventConsumerResult()

    failure = None
    for item in order["items"]:
        current = get_order_item_record(item["id"])
        if current["fulfillment_status"] in {"completed", "canceled", "failed"}:
            continue
        envelope = replace(event, payload={**dict(event.payload), "order_item_id": item["id"], "quantity": item["quantity"]})
        try:
            await _fulfill_item(replace(context, envelope=envelope), current)
        except Exception as exc:
            failure = exc
    if failure is not None:
        raise failure
    return EventConsumerResult()


def _shop_manual_items(order: Mapping[str, Any]) -> list[dict[str, Any]]:
    from bot.services.fulfillment_templates import shop_manual_workflow
    if (order["checkout_status"] != "completed" or order["payment_status"] not in {"confirmed", "not_required"}
            or order["stock_status"] not in {"not_required", "consumed"}):
        return []
    workflow = shop_manual_workflow()
    if not workflow:
        return []
    items = []
    for item in order["items"]:
        selected = item.get("fulfillment_selected_workflow_id")
        if selected is None and item.get("fulfillment_workflow_revision_id"):
            revision = get_workflow_revision(item["fulfillment_workflow_revision_id"])
            selected = revision["workflow_id"] if revision else None
        if selected == workflow["id"]:
            items.append(item)
    return items


def can_finish_manual_order(order: Mapping[str, Any]) -> bool:
    pending = [item for item in _shop_manual_items(order) if item["fulfillment_status"] != "completed"]
    return bool(pending) and all(item["fulfillment_status"] == "awaiting_admin" for item in pending)


async def finish_manual_order(public_order_id: str, *, execution) -> dict[str, Any]:
    """Resolve this order's linked manual deliveries, preserving financial finality."""
    from bot.services.authorization import require_permission
    from bot.services.workflow_runtime import _resume_admin_step, get_runtime_workflow_run
    from bot.services.orders import hydrate_order

    require_permission(execution.require_actor(), "core.orders.manage")
    order = get_order_record(public_order_id=public_order_id)
    if order is None:
        raise KeyError("order not found")
    items = _shop_manual_items(order)
    if not items or any(item["fulfillment_status"] not in {"completed", "awaiting_admin"} for item in items):
        raise ValueError("manual order is not ready")
    for item in items:
        if item["fulfillment_status"] == "completed":
            continue
        run = get_runtime_workflow_run(item["workflow_run_id"])
        if (not run or run["subject_type"] != "order_item" or run["subject"].get("order_item_id") != item["id"]
                or run["workflow_id"] != item["fulfillment_selected_workflow_id"]):
            raise ValueError("manual order workflow mismatch")
        if run["status"] == "completed":
            sync_order_fulfillment_from_workflow(run)
            continue
        if run["current_step_key"] != "review":
            raise ValueError("manual delivery is not awaiting seller review")
        try:
            await _resume_admin_step(run["run_id"], expected_run_version=run["version"], execution=execution)
        except (ValueError, RuntimeError):
            current = get_runtime_workflow_run(run["run_id"])
            if not current or current["status"] != "completed":
                raise
            sync_order_fulfillment_from_workflow(current)
    return hydrate_order(get_order_record(public_order_id=public_order_id))


async def _fulfill_item(context: EventDeliveryContext, order: Mapping[str, Any]) -> EventConsumerResult:
    event = context.envelope
    from bot.services.workflow_runtime import execute_workflow_run, start_workflow_run

    if order.get("workflow_run_id"):
        await execute_workflow_run(str(order["workflow_run_id"]))
        return EventConsumerResult()

    selected_id = order.get("fulfillment_selected_workflow_id")
    if selected_id is None:
        def stock_scenario(_context: EventDeliveryContext) -> EventConsumerResult:
            revision_id = order.get("fulfillment_workflow_revision_id")
            if revision_id is None:
                return EventConsumerResult()
            revision = get_workflow_revision(int(revision_id))
            workflow = get_workflow(int(revision["workflow_id"])) if revision else None
            if workflow is None:
                raise RuntimeError("purchased fulfillment workflow is missing")
            return EventConsumerResult(workflow_key=workflow["workflow_key"])

        selected = await invoke_event_reaction("order.fulfillment", context, stock_scenario)
        if selected.workflow_key is not None:
            workflow = get_workflow_by_key(selected.workflow_key)
            if workflow is None or workflow.get("active_revision_id") is None:
                raise ValueError("selected fulfillment workflow has no published configuration")
            order = select_order_item_fulfillment_workflow_record(int(order["id"]), int(workflow["id"]))
            selected_id = order["fulfillment_selected_workflow_id"]
    if selected_id is None:
        failed_event = _event(
            "order.fulfillment_failed",
            order=order,
            workflow_run_id=None,
            workflow_status="failed",
            error_code="fulfillment_workflow_missing",
        )
        fail_unconfigured_order_item_fulfillment_record(
            int(order["id"]), event_record=failed_event
        )
        return EventConsumerResult()

    workflow = get_workflow(int(selected_id))
    if workflow is None:
        raise RuntimeError("selected fulfillment workflow definition is missing")

    current_revision_id = workflow.get("active_revision_id")
    if current_revision_id is None:
        raise ValueError("fulfillment workflow has no current published configuration")

    persisted = json.loads(str(order["execution_json"]))
    execution = ExecutionContext(
        actor_id=int(order["user_id"]), source="worker",
        origin_source=str(persisted.get("origin_source") or persisted["source"]),
        request_id=event.event_id, correlation_id=str(order["correlation_id"]),
        locale=str(persisted.get("locale") or "ru"),
        timezone=str(persisted.get("timezone") or "UTC"),
        resource_id=persisted.get("resource_id"),
        source_metadata=persisted.get("source_metadata") or {},
    )
    started = start_workflow_run(
        workflow,
        workflow_revision_id=int(current_revision_id),
        trigger_type="payment_confirmation",
        execution=execution,
        subject={
            "type": "order_item",
            "key": f"order-item:{order['id']}",
            "order_id": int(order["order_id"]),
            "order_item_id": int(order["id"]),
            "quantity": int(order["quantity"]),
            "user_id": int(order["user_id"]),
            "status": "fulfillment",
        },
        context={
            "trigger_event": {
                "event_id": event.event_id,
                "event_type": event.event_type,
                "order_id": int(order["order_id"]),
            "order_item_id": int(order["id"]),
            "quantity": int(order["quantity"]),
            }
        },
        idempotency_key=f"order-item:{order['id']}:fulfillment",
        trigger_event_id=event.event_id,
        allow_inactive=True,
    )
    started_event = _event(
        "order.fulfillment_started",
        order=order,
        workflow_run_id=str(started.run["run_id"]),
        workflow_status="running",
        current_step_key=started.run.get("current_step_key"),
        run_version=int(started.run["version"]),
        workflow_revision_id=int(started.run["workflow_revision_id"]),
    )
    link_order_item_fulfillment_run_record(
        int(order["id"]),
        str(started.run["run_id"]),
        started_event_record=started_event,
        cancellation_event_factory=build_order_fulfillment_terminal_event,
    )
    await execute_workflow_run(
        str(started.run["run_id"])
    )
    return EventConsumerResult()


def build_order_fulfillment_terminal_event(
    order: Mapping[str, Any], run: Mapping[str, Any],
) -> Mapping[str, Any]:
    """Build the existing terminal envelope for an atomic publication transition."""
    return _event(
        "order.fulfillment_failed", order=order,
        workflow_run_id=str(run["run_id"]), workflow_status=str(run["status"]),
        workflow_revision_id=int(run["workflow_revision_id"]),
        current_step_key=run.get("current_step_key"), run_version=int(run["version"]),
        error_code=str(run.get("last_error_code") or "").strip() or None,
    )


def sync_order_fulfillment_from_workflow(
    run: Mapping[str, Any],
) -> Mapping[str, Any] | None:
    """Mirror one linked workflow snapshot into its Order state."""
    workflow_status = str(run.get("status") or "")
    fulfillment_status = _RUN_TO_FULFILLMENT.get(workflow_status)
    if fulfillment_status is None:
        return None
    order = get_order_item_by_workflow_run_record(str(run["run_id"]))
    if order is None:
        return None
    event_type = _FULFILLMENT_EVENTS.get(fulfillment_status)
    error_code = str(run.get("last_error_code") or "").strip() or None
    error_detail = str(run.get("last_error_detail") or "").strip()[:1000] or None
    result = {
        "workflow_run_id": str(run["run_id"]),
        "workflow_status": workflow_status,
        "current_step_key": run.get("current_step_key"),
        "version": int(run.get("version") or 0),
        "error_code": error_code,
    }
    event_record = (
        _event(
            event_type,
            order=order,
            workflow_run_id=str(run["run_id"]),
            workflow_status=workflow_status,
            current_step_key=run.get("current_step_key"),
            run_version=int(run.get("version") or 0),
            workflow_revision_id=int(run["workflow_revision_id"]),
            error_code=error_code,
        )
        if event_type
        else None
    )
    synced, _changed = sync_order_item_fulfillment_record(
        str(run["run_id"]),
        expected_run_version=int(run["version"]),
        fulfillment_status=fulfillment_status,
        result_json=json.dumps(
            result,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ),
        error_code=error_code if fulfillment_status == "failed" else None,
        error_detail=error_detail if fulfillment_status == "failed" else None,
        event_record=event_record,
    )
    return synced


def reconcile_order_fulfillment(*, limit: int = 100) -> int:
    """Recover interrupted mirrors from persisted runs without replaying actions."""
    runs = list_unsynced_order_workflow_runs(limit=limit)
    for run in runs:
        sync_order_fulfillment_from_workflow(run)
    return len(runs)


__all__ = [
    "build_order_fulfillment_terminal_event",
    "consume_order_fulfillment_event",
    "reconcile_order_fulfillment",
    "sync_order_fulfillment_from_workflow",
]
