"""Account-based marketing use cases and core authorization boundaries."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Mapping, Sequence

from bot.application.context import ExecutionContext
from bot.application.authorization import require_account_action
from bot.services.authorization import require_permission
from bot.utils.numbers import normalize_integer
from database import db_marketing as records
from database.requests import get_user_by_id, set_settings

logger = logging.getLogger(__name__)


def _require_management(execution: ExecutionContext) -> None:
    require_permission(execution.require_actor(), "core.marketing.manage")


def ensure_referral_code(execution: ExecutionContext) -> str:
    return records.ensure_referral_code(execution.require_actor())


def bind_referral(execution: ExecutionContext, referral_code: str) -> tuple[dict[str, Any], bool]:
    actor_id = execution.require_actor()
    current = get_user_by_id(actor_id)
    if current is None or current.get("referred_by_user_id") is None:
        require_account_action(execution)
    return records.bind_referral(actor_id, referral_code)


def get_referral_overview(execution: ExecutionContext) -> dict[str, Any]:
    return records.get_referral_overview(execution.require_actor())


async def issue_coupon(*, execution: ExecutionContext, recipient_user_id: int | None = None,
                 **values: Any) -> tuple[dict[str, Any], bool]:
    _require_management(execution)
    coupon, created = records.issue_coupon(recipient_user_id=recipient_user_id, execution=execution, **values)
    if created:
        await notify_coupon(coupon, execution=execution)
    return coupon, created


async def issue_coupon_batch(recipient_user_ids: Sequence[int], *, execution: ExecutionContext,
                       **values: Any) -> list[dict[str, Any]]:
    _require_management(execution)
    coupons = records.issue_coupon_batch(recipient_user_ids, execution=execution, **values)
    for coupon in coupons:
        if coupon.pop("created"):
            await notify_coupon(coupon, execution=execution)
    return coupons


async def notify_coupon(coupon: Mapping[str, Any], *, execution: ExecutionContext) -> None:
    """Try delivery once after commit; coupon assignment does not depend on Telegram."""
    from bot.application.ports import deliver_coupon
    from bot.services.locale import recipient_execution_context

    if coupon.get("recipient_user_id") is None:
        return
    try:
        recipient = recipient_execution_context(execution, int(coupon["recipient_user_id"]))
        await deliver_coupon(coupon, execution=recipient)
    except Exception as exc:
        logger.warning("Coupon notice not delivered: delivery=%s error=%s", coupon["delivery_id"], type(exc).__name__)


async def consume_lapsed_access_event(context: Any) -> Any:
    from bot.services.domain_events import EventConsumerResult, invoke_event_reaction

    async def stock_scenario(delivery: Any) -> EventConsumerResult:
        payload = delivery.envelope.payload
        result = records.issue_lapsed_access_coupon(
            int(payload["access_id"]), payload["campaign"], execution=delivery.execution,
        )
        if result is None:
            return EventConsumerResult("skipped")
        coupon, created = result
        if created:
            await notify_coupon(coupon, execution=delivery.execution)
        return EventConsumerResult()

    return await invoke_event_reaction("marketing.lapsed_access_due", context, stock_scenario)


def configure_referral_program(*, execution: ExecutionContext, enabled: bool,
                               levels: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    _require_management(execution)
    return records.configure_referral_program(enabled=enabled, levels=levels)


def configure_automatic_coupons(values: Mapping[str, Any], *, execution: ExecutionContext) -> None:
    _require_management(execution)
    if set(values) != {"enabled", "discount_percent", "lifetime_seconds"}:
        raise ValueError("automatic coupon fields are invalid")
    if type(values["enabled"]) is not bool:
        raise TypeError("enabled must be boolean")
    discount = normalize_integer(values["discount_percent"], field="discount_percent")
    lifetime = normalize_integer(values["lifetime_seconds"], field="lifetime_seconds")
    if not 0 <= discount <= 100 or not 60 <= lifetime <= 10 * 365 * 86400:
        raise ValueError("automatic coupon values are outside supported ranges")
    set_settings({
        "auto_coupon_discount_percent": str(discount),
        "auto_coupon_lifetime_seconds": str(lifetime),
        "auto_coupon_enabled": "1" if values["enabled"] else "0",
    })


def set_lapsed_access_campaign(value: Any, *, execution: ExecutionContext) -> dict[str, Any]:
    _require_management(execution)
    return records.set_lapsed_access_campaign(value)


def process_lapsed_access_campaign(*, execution: ExecutionContext, limit: int = 100) -> dict[str, int]:
    if execution.source not in {"worker", "system"}:
        _require_management(execution)
    return records.process_lapsed_access_campaign(limit=limit)


async def process_pending_referral_rewards(*, execution: ExecutionContext, limit: int = 100) -> dict[str, int]:
    if execution.source not in {"worker", "system"}:
        _require_management(execution)
    from bot.services.marketing_extensions import REFERRAL_REWARD_POLICIES, execute_referral_reward_policy
    from bot.utils.external_effects import unknown_operation_result
    from database.requests import (
        begin_extension_core_operation, get_extension_core_operation,
        mark_extension_core_operation_started, settle_extension_core_operation,
    )

    rows = records.list_pending_referral_rewards(limit=limit)
    counts = {"examined": len(rows), "applied": 0, "failed": 0}
    for row in rows:
        continuation = records.referral_reward_execution(row, execution=execution)
        operation_id = json.loads(row["metadata_json"]).get("extension_operation_id")
        operation = get_extension_core_operation(operation_id) if operation_id else None
        # A confirmed invocation may have committed just before a process died.
        # Its stored result completes the referral without invoking the extension.
        if operation is None or operation["status"] in {"pending", "retryable_failed"}:
            policy_key = str(row.get("reference_id") or "")
            registration = REFERRAL_REWARD_POLICIES.get(policy_key)
            if registration is None:
                counts["failed"] += int(records.settle_referral_reward(
                    int(row["id"]), {"reason": "policy_unavailable"}, execution=continuation, status="terminal_failed"))
                continue
            envelope = {
                "contract_version": 1, "reward_id": int(row["id"]),
                "source_order_id": int(row["source_order_id"]),
                "beneficiary_user_id": int(row["beneficiary_user_id"]), "level": int(row["level"]),
                "source_amount_minor": int(row["source_amount_minor"]), "currency": str(row["currency"]),
                "idempotency_key": f"referral:{row['source_order_id']}:{row['beneficiary_user_id']}:{row['level']}",
            }
            operation, claimed = begin_extension_core_operation(
                registration.extension_id, capability="marketing.referrals", operation_type="referral.reward",
                idempotency_key=envelope["idempotency_key"], correlation_id=continuation.correlation_id,
                request={"policy_key": policy_key, "reward": envelope}, retry_policy="manual",
            )
            records.record_referral_operation(int(row["id"]), operation["operation_id"])
            if claimed:
                operation_id, token = operation["operation_id"], str(operation["claim_token"])
                mark_extension_core_operation_started(operation_id, claim_token=token)
                try:
                    response = await execute_referral_reward_policy(policy_key, envelope, execution=continuation)
                except asyncio.CancelledError:
                    settle_extension_core_operation(operation_id, claim_token=token, status="unknown",
                                                    result=unknown_operation_result(operation_id), error_code="outcome_unknown")
                    raise
                except Exception:
                    # Arbitrary extension code may already have caused an effect.
                    response = unknown_operation_result(operation_id)
                status = ("succeeded" if response["ok"] else
                          "unknown" if response.get("reason") == "outcome_unknown" else "terminal_failed")
                operation = settle_extension_core_operation(
                    operation_id, claim_token=token, status=status, result=response,
                    error_code=None if response["ok"] else response.get("reason"),
                )
        status = operation["status"]
        if status in {"succeeded", "terminal_failed", "unknown"}:
            changed = records.settle_referral_reward(int(row["id"]), operation["result"],
                                                    execution=continuation, status=status)
            if status in {"succeeded", "terminal_failed"}:
                counts["applied" if status == "succeeded" else "failed"] += int(changed)
    return counts
