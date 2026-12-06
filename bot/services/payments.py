"""Generic Payment Intent lifecycle with Core-owned financial finality."""

from __future__ import annotations
from localization.runtime import ui_text

import asyncio
import hashlib
import time
import json
import uuid
from dataclasses import dataclass
from typing import Any, Mapping

from bot.services.domain_events import create_domain_event
from bot.services.money import normalize_currency, validate_minor
from bot.services.orders import get_order_for_user
from bot.services.payment_providers import (
    PaymentProviderDefinition,
    PaymentProviderError,
    available_payment_providers,
    check_provider_payment,
    create_provider_payment,
    get_payment_provider,
    normalize_provider_id,
    payment_quote,
    provider_is_available,
    provider_snapshot,
)
from bot.application.context import ExecutionContext
from bot.application.authorization import require_account_action
from bot.services.authorization import require_permission
from database.requests import (
    claim_payment_check_record,
    commerce_summary_record,
    create_payment_intent_record,
    expire_stale_order_records,
    fail_payment_check_record,
    fail_payment_completion_record,
    finalize_payment_intent_record,
    get_order_record,
    get_payment_intent_record,
    get_user_balances_record,
    get_user_by_id,
    list_balance_operation_records,
    list_due_payment_check_records,
    list_payment_intent_records,
    prepare_provider_order_record,
    record_provider_check_result,
    recover_payment_check_claims,
    recover_stale_provider_order_creations,
    settle_provider_order_creation_record,
)


MAX_PAYMENT_CHECK_ATTEMPTS = 20


@dataclass(frozen=True)
class PaymentStartResult:
    intent: Mapping[str, Any]
    created: bool
    finalized: bool


@dataclass(frozen=True)
class PaymentRecoveryResult:
    released_claims: int
    recovered_creations: int
    finalized: int
    checked: int
    failed: int
    expired_orders: int


def _json(value: Mapping[str, Any]) -> str:
    return json.dumps(
        dict(value), ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )


def _semantic_key(value: object, field: str) -> str:
    normalized = str(value or "").strip()
    if not normalized or len(normalized) > 255:
        raise ValueError(f"{field} is required and bounded")
    return normalized


def _safe_error_detail(exc: Exception) -> str:
    """Return bounded diagnostics without persisting arbitrary provider text."""
    if isinstance(exc, PaymentProviderError):
        return f"Payment provider failure ({exc.code})."
    return f"Payment recovery failure ({type(exc).__name__})."


def _public_intent_id(user_id: int, purpose: str, idempotency_key: str) -> str:
    value = uuid.uuid5(
        uuid.NAMESPACE_URL,
        f"gimnast:payment:{int(user_id)}:{purpose}:{idempotency_key}",
    )
    return "pay_" + value.hex[:24]


def hydrate_payment_intent(row: Mapping[str, Any]) -> dict[str, Any]:
    result = dict(row)
    for target, source in (
        ("provider_snapshot", "provider_snapshot_json"),
        ("rate_snapshot", "rate_snapshot_json"),
        ("provider_metadata", "provider_metadata_json"),
    ):
        try:
            decoded = json.loads(str(result.get(source) or "{}"))
        except (TypeError, ValueError, json.JSONDecodeError):
            decoded = {}
        result[target] = decoded if isinstance(decoded, dict) else {}
    result["payment_url"] = str(result.get("payment_url") or "")
    result["provider"] = str(
        result["provider_snapshot"].get("title") or result.get("provider_id") or ""
    )
    result["error"] = str(result.get("last_error_detail") or "")
    return result


def get_payment_intent_for_user(
    public_intent_id: object,
    *,
    execution: ExecutionContext,
) -> dict[str, Any] | None:
    user = get_user_by_id(execution.require_actor())
    if user is None:
        return None
    row = get_payment_intent_record(
        public_intent_id=str(public_intent_id), user_id=int(user["id"])
    )
    return hydrate_payment_intent(row) if row else None


def get_payment_intent_admin(
    *, execution: ExecutionContext, intent_id: int | None = None, public_intent_id: str | None = None
) -> dict[str, Any] | None:
    require_permission(execution.require_actor(), "core.payments.view")
    row = get_payment_intent_record(
        intent_id=intent_id, public_intent_id=public_intent_id
    )
    return hydrate_payment_intent(row) if row else None


def list_payment_intents_admin(*, execution: ExecutionContext, **filters: Any) -> tuple[list[dict[str, Any]], int]:
    require_permission(execution.require_actor(), "core.payments.view")
    rows, total = list_payment_intent_records(**filters)
    return [hydrate_payment_intent(row) for row in rows], total


def payment_summary(*, execution: ExecutionContext) -> dict[str, Any]:
    require_permission(execution.require_actor(), "core.payments.view")
    summary = commerce_summary_record()
    return {key: summary[key] for key in ("revenue", "payment_intents")}


def list_available_order_payment_methods(
    public_order_id: object,
    *,
    execution: ExecutionContext,
) -> list[PaymentProviderDefinition]:
    order = get_order_for_user(
        public_order_id, execution=execution
    )
    if order is None:
        raise KeyError("Order not found")
    if order["checkout_status"] != "completed" or order["payment_status"] != "pending":
        return []
    from database.requests import require_payment_stock_record
    from database.db_inventory import StockError
    try:
        require_payment_stock_record(order["id"])
    except StockError:
        return []
    return available_payment_providers(
        purpose="order_payment",
        currency=str(order["currency"]),
        user_id=int(order["user_id"]),
        amount_minor=int(order["payable_amount_minor"]),
    )


def list_available_topup_methods(
    *,
    execution: ExecutionContext,
    amount_minor: int,
    currency: object,
) -> list[PaymentProviderDefinition]:
    user = get_user_by_id(execution.require_actor())
    if user is None:
        raise KeyError("user not found")
    amount = validate_minor(amount_minor, allow_zero=False)
    normalized_currency = normalize_currency(currency)
    return available_payment_providers(
        purpose="balance_topup",
        currency=normalized_currency,
        user_id=int(user["id"]),
        amount_minor=amount,
    )


def _payment_record(
    *,
    execution: ExecutionContext,
    user_id: int,
    order_id: int | None,
    purpose: str,
    provider: PaymentProviderDefinition,
    amount_minor: int,
    currency: str,
    idempotency_key: str,
    return_url_template: str = "",
) -> dict[str, Any]:
    intent_id = _public_intent_id(user_id, purpose, idempotency_key)
    charge, target, rate = payment_quote(provider, amount_minor, currency)
    snapshot = provider_snapshot(provider)
    snapshot["execution"] = execution.to_record()
    normalized_return_url = str(return_url_template or "").strip()
    if normalized_return_url:
        snapshot["return_url_template"] = normalized_return_url
    return {
        "intent_id": intent_id,
        "user_id": int(user_id),
        "order_id": int(order_id) if order_id is not None else None,
        "purpose": purpose,
        "provider_id": provider.provider_id,
        "provider_snapshot_json": _json(snapshot),
        "amount_minor": int(amount_minor),
        "currency": currency,
        "charge_amount_minor": charge,
        "charge_currency": target,
        "rate_snapshot_json": _json(rate),
        "idempotency_key": idempotency_key,
    }


def _payment_execution(
    intent: Mapping[str, Any], execution: ExecutionContext | None = None
) -> ExecutionContext:
    if execution is not None:
        if execution.require_actor() != int(intent["user_id"]):
            raise PermissionError("payment execution does not own the intent")
        return execution
    saved = ExecutionContext.from_record(hydrate_payment_intent(intent)["provider_snapshot"]["execution"])
    if saved.require_actor() != int(intent["user_id"]):
        raise PermissionError("persisted payment execution does not own the intent")
    return saved


def _provider_context(intent: Mapping[str, Any], *, return_url_template: str = "") -> dict[str, Any]:
    title = (
        str(intent.get("public_order_id") or ui_text('runtime.3af26a307b9d'))
        if intent["purpose"] == "balance_topup"
        else ui_text('runtime.a6ad79c23f4d', p0=f"{intent.get('public_order_id') or ''}").strip()
    )
    hydrated = hydrate_payment_intent(intent)
    persisted_return_url = str(
        hydrated["provider_snapshot"].get("return_url_template") or ""
    ).strip()
    return {
        "contract_version": 1,
        "purpose": str(intent["purpose"]),
        "intent_id": str(intent["intent_id"]),
        "public_order_id": intent.get("public_order_id"),
        "user_id": int(intent["user_id"]),
        "amount_minor": int(intent["amount_minor"]),
        "currency": str(intent["currency"]),
        "charge_amount_minor": int(intent["charge_amount_minor"]),
        "charge_currency": str(intent["charge_currency"]),
        "title": title,
        "description": title,
        "return_url": str(return_url_template or persisted_return_url).replace("{intent_id}", str(intent["intent_id"])),
        "provider_payment_id": intent.get("provider_payment_id"),
        "provider_metadata": hydrated["provider_metadata"],
        **({"receipt": hydrated["provider_snapshot"]["receipt"]} if "receipt" in hydrated["provider_snapshot"] else {}),
    }


def _confirmed_event(intent: Mapping[str, Any]) -> Mapping[str, Any] | None:
    if intent["purpose"] != "order_payment":
        return None
    order = get_order_record(order_id=int(intent["order_id"]))
    if order is None:
        raise RuntimeError("payment Order disappeared")
    envelope = create_domain_event(
        "order.payment_confirmed",
        source_type="payment",
        chat=ExecutionContext.from_record(json.loads(str(order["execution_json"]))).event_metadata(),
        actor={
            "kind": "user",
            "user_id": int(intent["user_id"]),
        },
        subject={
            "type": "order",
            "key": str(order["public_order_id"]),
            "public_order_id": str(order["public_order_id"]),
            "status": "payment_confirmed",
        },
        correlation_id=str(order["correlation_id"]),
        idempotency_key=f"order.payment_confirmed:{order['public_order_id']}",
        payload={
            "order_id": int(order["id"]),
            "public_order_id": str(order["public_order_id"]),
            "payment_intent_id": str(intent["intent_id"]),
            "provider_id": str(intent["provider_id"]),
            "attempt_number": int(intent["attempt_number"]),
            "amount_minor": int(intent["amount_minor"]),
            "currency": str(intent["currency"]),
            "item_count": len(order["items"]),
        },
    )
    return envelope.to_record()


def _duplicate_payment_notices(intent: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    if intent["purpose"] != "order_payment":
        return []
    from database.requests import list_users_with_permission

    order = get_order_record(order_id=int(intent["order_id"]))
    if order is None:
        raise RuntimeError("payment Order disappeared")
    buyer = int(intent["user_id"])
    recipients = {user_id: True for user_id in list_users_with_permission("core.payments.manage")}
    recipients[buyer] = False
    return [create_domain_event(
        "payment.duplicate_received", source_type="payment",
        actor={"kind": "user", "user_id": recipient},
        subject={"type": "payment_intent", "key": str(intent["intent_id"])},
        correlation_id=str(order["correlation_id"]),
        idempotency_key=f"payment.duplicate:{intent['intent_id']}:{recipient}",
        payload={
            "payment_intent_id": int(intent["id"]), "public_intent_id": intent["intent_id"],
            "order_id": int(order["id"]), "public_order_id": order["public_order_id"],
            "buyer_id": buyer, "admin_notice": admin,
            "amount_minor": int(intent["charge_amount_minor"]), "currency": intent["charge_currency"],
        },
    ).to_record() for recipient, admin in recipients.items()]


def duplicate_payment_notification_recipient(event: Any) -> tuple[dict, dict] | None:
    """Validate the financial fact and current recipient before any notification."""
    from bot.services.domain_events import EventDeliveryError
    from database.requests import has_permission

    payload = event.payload
    intent = get_payment_intent_record(intent_id=int(payload["payment_intent_id"]))
    from database.requests import resolve_account_id
    recipient = resolve_account_id(int(event.actor["user_id"]))
    if intent is None or intent.get("last_error_code") != "duplicate_external_confirmation" or intent.get("provider_status") != "succeeded":
        raise EventDeliveryError("duplicate_payment_mismatch", "Duplicate payment notice does not match financial history", retryable=False)
    if payload["admin_notice"]:
        if not has_permission(recipient, "core.payments.manage"):
            return None
    elif recipient != int(intent["user_id"]):
        raise EventDeliveryError("duplicate_payment_owner_mismatch", "Payment notification owner mismatch", retryable=False)
    account = get_user_by_id(recipient)
    return (intent, account) if account else None


async def finalize_payment_intent(intent_id: int) -> tuple[dict[str, Any], bool, str]:
    intent = get_payment_intent_record(intent_id=int(intent_id))
    if intent is None:
        raise KeyError("payment intent not found")
    row, changed, outcome = finalize_payment_intent_record(
        int(intent_id), confirmed_event_record=_confirmed_event(intent),
        duplicate_event_records=_duplicate_payment_notices(intent),
    )
    if changed and outcome == "confirmed" and row.get("order_id") is not None:
        from bot.services.marketing import notify_coupon
        from database.db_marketing import list_payment_coupon_notices

        for coupon in list_payment_coupon_notices(int(row["order_id"])):
            await notify_coupon(coupon, execution=_payment_execution(row, None))
    return hydrate_payment_intent(row), changed, outcome


async def _create_provider_order(
    intent: Mapping[str, Any],
    provider: PaymentProviderDefinition,
    *,
    execution: ExecutionContext | None = None,
    return_url_template: str = "",
) -> dict[str, Any]:
    public_id = str(intent["intent_id"])
    from bot.services.payment_gateways.specs import INTERNATIONAL_PROVIDERS
    from bot.services.payment_providers import hosted_settings
    terms = {}
    if provider.provider_id in INTERNATIONAL_PROVIDERS:
        settings = hosted_settings(provider.provider_id)
        window = {"stripe": 23 * 3600, "paypal": 5 * 3600}.get(provider.provider_id, 0)
        if provider.provider_id == "myfatoorah" and settings["region"] in {"KW", "SA"}:
            window = 240 * 60
        terms = {"account": hashlib.sha256(_json(settings).encode()).hexdigest(),
                 "deadline": time.time() + window, "return_url": _provider_context(intent, return_url_template=return_url_template)["return_url"]}
    binding, creation_claimed = prepare_provider_order_record(
        int(intent["id"]), provider_order_id="ppo_" + uuid.uuid5(uuid.NAMESPACE_URL, public_id).hex[:24],
        create_idempotency_key=f"provider-create:{public_id}", creation_metadata=_json(terms),
    )
    if not creation_claimed:
        current = get_payment_intent_record(intent_id=int(intent["id"]))
        if current is None:
            raise RuntimeError("payment intent disappeared during provider creation")
        return hydrate_payment_intent(current)
    context = _provider_context(intent, return_url_template=return_url_template)
    original = json.loads(binding["metadata_json"])
    if terms:
        context["return_url"] = original.get("return_url", "")
    try:
        if terms and int(binding["version"]) > 1 and (original.get("account") != terms["account"]
                or time.time() >= original.get("deadline", 0)):
            raise PaymentProviderError("provider_creation_requires_reconciliation", retryable=True)
        result = await create_provider_payment(
            provider, context, execution=_payment_execution(intent, execution)
        )
    except PaymentProviderError as exc:
        settle_provider_order_creation_record(
            int(intent["id"]),
            provider_payment_id=None,
            payment_url=None,
            status="ambiguous" if exc.retryable else "failed",
            metadata_json=_json({**original, "error_code": exc.code}),
            auto_check_seconds=(provider.auto_check_seconds or 60) if exc.retryable else None,
        )
        raise
    if result.status == "succeeded" and (
        result.amount_minor != int(intent["charge_amount_minor"])
        or result.currency != str(intent["charge_currency"])
    ):
        settle_provider_order_creation_record(
            int(intent["id"]),
            provider_payment_id=result.provider_payment_id,
            payment_url=result.payment_url,
            status="failed",
            metadata_json=_json({"error_code": "provider_confirmation_mismatch"}),
            auto_check_seconds=None,
        )
        raise PaymentProviderError("provider_confirmation_mismatch", retryable=False)
    settled = settle_provider_order_creation_record(
        int(intent["id"]),
        provider_payment_id=result.provider_payment_id,
        payment_url=result.payment_url,
        status=result.status,
        metadata_json=_json(dict(result.metadata or {})),
        auto_check_seconds=(
            provider.auto_check_seconds or 60
            if result.status == "ambiguous"
            else provider.auto_check_seconds
        ),
    )
    if settled["status"] == "provider_confirmed":
        finalized, _, _ = await finalize_payment_intent(int(settled["id"]))
        return finalized
    return hydrate_payment_intent(settled)


def _assert_replayed_request(
    intent: Mapping[str, Any],
    *,
    purpose: str,
    provider_id: str,
    order_id: int | None,
    amount_minor: int,
    currency: str,
) -> None:
    fingerprint = (
        str(intent["purpose"]),
        str(intent["provider_id"]),
        int(intent["order_id"]) if intent.get("order_id") is not None else None,
        int(intent["amount_minor"]),
        str(intent["currency"]),
    )
    requested = (
        str(purpose),
        str(provider_id),
        int(order_id) if order_id is not None else None,
        int(amount_minor),
        str(currency),
    )
    if fingerprint != requested:
        raise ValueError("payment idempotency key is bound to another request")


async def _replay_payment_start(
    intent: Mapping[str, Any],
    *,
    execution: ExecutionContext,
    return_url_template: str = "",
) -> PaymentStartResult:
    hydrated = hydrate_payment_intent(intent)
    if hydrated["status"] in {"created", "pending"} and hydrated.get(
        "provider_status"
    ) in {None, "creating", "ambiguous"}:
        require_account_action(execution)
        provider = get_payment_provider(str(intent["provider_id"]))
        if provider is not None:
            hydrated = await _create_provider_order(
                intent, provider, execution=execution, return_url_template=return_url_template
            )
    return PaymentStartResult(
        hydrated,
        False,
        hydrated["status"] == "confirmed",
    )


async def start_order_payment(
    public_order_id: object,
    *,
    execution: ExecutionContext,
    provider_id: object,
    idempotency_key: object,
    return_url_template: str = "",
    expected_attempt_number: int | None = None,
) -> PaymentStartResult:
    if expected_attempt_number is not None and (
        isinstance(expected_attempt_number, bool) or not isinstance(expected_attempt_number, int)
        or expected_attempt_number < 0
    ):
        raise ValueError("expected payment attempt must be a nonnegative integer")
    order = get_order_for_user(
        public_order_id, execution=execution
    )
    if order is None:
        raise KeyError("Order not found")
    semantic = _semantic_key(idempotency_key, "payment idempotency key")
    normalized_provider_id = normalize_provider_id(provider_id)
    public_intent_id = _public_intent_id(
        int(order["user_id"]), "order_payment", semantic
    )
    existing = get_payment_intent_record(
        user_id=int(order["user_id"]), purpose="order_payment", idempotency_key=semantic
    )
    if existing is not None:
        _assert_replayed_request(
            existing,
            purpose="order_payment",
            provider_id=normalized_provider_id,
            order_id=int(order["id"]),
            amount_minor=int(order["payable_amount_minor"]),
            currency=str(order["currency"]),
        )
        return await _replay_payment_start(
            existing, execution=execution, return_url_template=return_url_template
        )
    if order["checkout_status"] != "completed" or order["payment_status"] != "pending":
        raise ValueError("Order is not awaiting payment")
    require_account_action(execution)
    provider = get_payment_provider(normalized_provider_id)
    if provider is None or not provider_is_available(
        provider,
        purpose="order_payment",
        currency=str(order["currency"]),
        user_id=int(order["user_id"]),
        amount_minor=int(order["payable_amount_minor"]),
    ):
        raise ValueError("payment provider is unavailable")
    row, created = create_payment_intent_record(
        _payment_record(
            execution=execution,
            user_id=int(order["user_id"]),
            order_id=int(order["id"]),
            purpose="order_payment",
            provider=provider,
            amount_minor=int(order["payable_amount_minor"]),
            currency=str(order["currency"]),
            idempotency_key=semantic,
            return_url_template=return_url_template,
        ),
        expected_attempt_number=expected_attempt_number,
    )
    hydrated = hydrate_payment_intent(row)
    if hydrated["status"] in {"created", "pending"} and hydrated.get(
        "provider_status"
    ) in {None, "creating", "ambiguous"}:
        hydrated = await _create_provider_order(
            row, provider, execution=execution, return_url_template=return_url_template
        )
    return PaymentStartResult(
        hydrated, created, hydrated["status"] == "confirmed"
    )


async def start_balance_topup(
    *,
    execution: ExecutionContext,
    amount_minor: int,
    currency: object,
    provider_id: object,
    idempotency_key: object,
    return_url_template: str = "",
) -> PaymentStartResult:
    user = get_user_by_id(execution.require_actor())
    if user is None:
        raise KeyError("user not found")
    amount = validate_minor(amount_minor, allow_zero=False)
    normalized_currency = normalize_currency(currency)
    semantic = _semantic_key(idempotency_key, "payment idempotency key")
    normalized_provider_id = normalize_provider_id(provider_id)
    public_intent_id = _public_intent_id(
        int(user["id"]), "balance_topup", semantic
    )
    existing = get_payment_intent_record(
        user_id=int(user["id"]), purpose="balance_topup", idempotency_key=semantic
    )
    if existing is not None:
        _assert_replayed_request(
            existing,
            purpose="balance_topup",
            provider_id=normalized_provider_id,
            order_id=None,
            amount_minor=amount,
            currency=normalized_currency,
        )
        return await _replay_payment_start(
            existing, execution=execution, return_url_template=return_url_template
        )
    require_account_action(execution)
    provider = get_payment_provider(normalized_provider_id)
    if provider is None or not provider_is_available(
        provider,
        purpose="balance_topup",
        currency=normalized_currency,
        user_id=int(user["id"]),
        amount_minor=amount,
    ):
        raise ValueError("payment provider is unavailable")
    row, created = create_payment_intent_record(
        _payment_record(
            execution=execution,
            user_id=int(user["id"]),
            order_id=None,
            purpose="balance_topup",
            provider=provider,
            amount_minor=amount,
            currency=normalized_currency,
            idempotency_key=semantic,
            return_url_template=return_url_template,
        )
    )
    hydrated = hydrate_payment_intent(row)
    if hydrated["status"] in {"created", "pending"} and hydrated.get(
        "provider_status"
    ) in {None, "creating", "ambiguous"}:
        hydrated = await _create_provider_order(
            row, provider, execution=execution, return_url_template=return_url_template
        )
    return PaymentStartResult(
        hydrated, created, hydrated["status"] == "confirmed"
    )


async def check_payment_intent(
    public_intent_id: object,
    *,
    execution: ExecutionContext,
) -> dict[str, Any]:
    recover_stale_provider_order_creations()
    intent = get_payment_intent_for_user(
        public_intent_id, execution=execution
    )
    if intent is None:
        raise KeyError("payment intent not found")
    return await _check_intent_record(intent, execution=execution)


async def _check_intent_record(
    intent: Mapping[str, Any],
    *,
    execution: ExecutionContext | None = None,
    claim_token: str | None = None,
) -> dict[str, Any]:
    if intent["status"] == "confirmed":
        return hydrate_payment_intent(intent)
    if intent["status"] == "provider_confirmed":
        finalized, _, _ = await finalize_payment_intent(int(intent["id"]))
        return finalized
    if intent["status"] in {"canceled", "failed"}:
        superseded = (
            intent["status"] == "canceled"
            and intent.get("last_error_code")
            in {"payment_method_changed", "another_intent_confirmed"}
        )
        if not superseded or intent.get("provider_status") not in {
            "pending",
            "ambiguous",
        }:
            if claim_token is not None:
                fail_payment_check_record(
                    int(intent["id"]),
                    claim_token=claim_token,
                    error_code="payment_intent_terminal",
                    error_detail="The payment intent is already terminal.",
                    retry_delay_seconds=0,
                    terminal=True,
                )
            return hydrate_payment_intent(intent)
        if intent.get("provider_status") == "ambiguous":
            raise PaymentProviderError(
                "superseded_provider_creation_ambiguous", retryable=False
            )
    provider = get_payment_provider(intent["provider_id"])
    if provider is None:
        raise PaymentProviderError("provider_unavailable", retryable=True)
    if intent.get("provider_status") == "creating":
        return hydrate_payment_intent(intent)
    if intent.get("provider_status") is None:
        require_account_action(_payment_execution(intent, execution))
        return await _create_provider_order(intent, provider, execution=execution)
    if intent.get("provider_status") == "ambiguous":
        return await _create_provider_order(intent, provider, execution=execution)
    result = await check_provider_payment(
        provider, _provider_context(intent), execution=_payment_execution(intent, execution)
    )
    row = record_provider_check_result(
        int(intent["id"]),
        status=result.status,
        amount_minor=result.amount_minor,
        currency=result.currency,
        provider_payment_id=result.provider_payment_id,
        metadata_json=_json(dict(result.metadata or {})),
        claim_token=claim_token,
        next_check_seconds=provider.auto_check_seconds or 120,
    )
    if row["status"] == "provider_confirmed":
        finalized, _, _ = await finalize_payment_intent(int(row["id"]))
        return finalized
    return hydrate_payment_intent(row)


def validate_provider_confirmation(
    *,
    execution: ExecutionContext,
    provider_id: str,
    payload: object,
    total_amount: int,
    currency: object,
    require_available_stock: bool = False,
) -> tuple[bool, str]:
    intent = get_payment_intent_for_user(payload, execution=execution)
    if intent is None:
        return False, "payment_not_found"
    expected_provider = normalize_provider_id(provider_id)
    if intent["provider_id"] != expected_provider:
        return False, "payment_provider_mismatch"
    if intent["status"] not in {"created", "pending"}:
        return False, "payment_already_terminal"
    if (
        int(total_amount) != int(intent["charge_amount_minor"])
        or normalize_currency(currency) != str(intent["charge_currency"])
    ):
        return False, "payment_amount_mismatch"
    if intent["purpose"] == "order_payment" and intent.get("order_payment_status") != "pending":
        return False, "order_not_pending_payment"
    if require_available_stock and intent["purpose"] == "order_payment":
        from database.requests import require_payment_stock_record
        from database.db_inventory import StockError
        try:
            require_payment_stock_record(intent["order_id"])
        except StockError:
            return False, "stock_reservation_expired"
    return True, ""


async def confirm_provider_payment(
    *,
    execution: ExecutionContext,
    provider_id: str,
    payload: object,
    total_amount: int,
    currency: object,
    provider_payment_id: object,
) -> dict[str, Any]:
    """Apply an authoritative provider acknowledgement supplied by a trusted adapter."""
    intent = get_payment_intent_for_user(payload, execution=execution)
    valid, error = validate_provider_confirmation(
        execution=execution,
        provider_id=provider_id,
        payload=payload,
        total_amount=total_amount,
        currency=currency,
    )
    if intent is not None and (
        intent["status"] in {"provider_confirmed", "confirmed"}
        or (
            intent["status"] == "failed"
            and intent.get("last_error_code") == "duplicate_external_confirmation"
            and intent.get("provider_status") == "succeeded"
        )
    ):
        replay_id = _semantic_key(
            provider_payment_id, "provider payment id"
        )
        if (
            normalize_provider_id(provider_id) != str(intent["provider_id"])
            or int(total_amount) != int(intent["charge_amount_minor"])
            or normalize_currency(currency) != str(intent["charge_currency"])
            or str(intent.get("provider_payment_id") or "") != replay_id
        ):
            raise ValueError("Payment replay does not match the recorded payment")
        if intent["status"] == "provider_confirmed":
            finalized, _, _ = await finalize_payment_intent(int(intent["id"]))
            return finalized
        return intent
    expected_provider = normalize_provider_id(provider_id)
    exact_contract = bool(
        intent is not None
        and intent["provider_id"] == expected_provider
        and int(total_amount) == int(intent["charge_amount_minor"])
        and normalize_currency(currency) == str(intent["charge_currency"])
    )
    late_superseded = bool(
        intent is not None
        and intent["status"] == "canceled"
        and intent.get("last_error_code")
        in {"payment_method_changed", "another_intent_confirmed"}
    )
    if intent is None or not exact_contract or (not valid and not late_superseded):
        raise ValueError(error or "Payment validation failed")
    row = record_provider_check_result(
        int(intent["id"]),
        status="succeeded",
        amount_minor=int(total_amount),
        currency=normalize_currency(currency),
        provider_payment_id=_semantic_key(
            provider_payment_id, "provider payment id"
        ),
        metadata_json=_json(intent["provider_metadata"]),
    )
    finalized, _, _ = await finalize_payment_intent(int(row["id"]))
    return finalized


async def confirm_demo_payment(
    public_intent_id: object,
    *,
    execution: ExecutionContext,
) -> dict[str, Any]:
    intent = get_payment_intent_for_user(
        public_intent_id, execution=execution
    )
    if intent is None:
        raise KeyError("payment intent not found")
    if intent["provider_id"] != "demo":
        raise ValueError("payment intent is not a demo payment")
    if intent["status"] == "confirmed":
        return intent
    require_account_action(execution)
    row = record_provider_check_result(
        int(intent["id"]),
        status="succeeded",
        amount_minor=int(intent["charge_amount_minor"]),
        currency=str(intent["charge_currency"]),
        provider_payment_id=str(intent["intent_id"]),
        metadata_json=_json({"mode": "demo"}),
    )
    finalized, _, _ = await finalize_payment_intent(int(row["id"]))
    return finalized


def user_balance_summary(execution: ExecutionContext) -> list[dict[str, Any]]:
    user = get_user_by_id(execution.require_actor())
    if user is None:
        return []
    return get_user_balances_record(int(user["id"]))


def list_user_balance_operations(
    execution: ExecutionContext, *, offset: int = 0, limit: int = 25
) -> tuple[list[dict[str, Any]], int]:
    user = get_user_by_id(execution.require_actor())
    if user is None:
        return [], 0
    rows, total = list_balance_operation_records(
        int(user["id"]), offset=offset, limit=limit
    )
    return rows, total


async def process_due_payment_checks(
    *, limit: int = 10, concurrency: int = 5, check_providers: bool = True,
) -> dict[str, int]:
    recovered_creations = recover_stale_provider_order_creations(limit=limit)
    semaphore = asyncio.Semaphore(min(max(int(concurrency), 1), 20))

    async def process_candidate(candidate: Mapping[str, Any]) -> tuple[int, int, int]:
        token = uuid.uuid4().hex
        async with semaphore:
            claim = claim_payment_check_record(
                int(candidate["payment_intent_id"]),
                expected_version=int(candidate["version"]),
                claim_token=token,
            )
            if claim is None:
                return 0, 0, 0
            intent = get_payment_intent_record(
                intent_id=int(claim["payment_intent_id"])
            )
            if intent is None:
                return 0, 1, 0
            try:
                result = await _check_intent_record(
                    intent, claim_token=token
                )
                return 1, 0, int(result["status"] == "confirmed")
            except Exception as exc:
                retryable = (
                    not isinstance(exc, PaymentProviderError) or exc.retryable
                )
                attempts = int(claim.get("check_attempts") or 0) + 1
                current = (
                    get_payment_intent_record(intent_id=int(intent["id"])) or intent
                )
                if current["status"] == "provider_confirmed":
                    completion_attempts = int(claim.get("completion_attempts") or 0) + 1
                    fail_payment_completion_record(
                        int(current["id"]),
                        claim_token=token,
                        error_code=type(exc).__name__,
                        error_detail=_safe_error_detail(exc),
                        retry_delay_seconds=min(
                            60 * (2 ** min(completion_attempts, 6)), 3600
                        ),
                    )
                else:
                    fail_payment_check_record(
                        int(intent["id"]),
                        claim_token=token,
                        error_code=(
                            exc.code
                            if isinstance(exc, PaymentProviderError)
                            else type(exc).__name__
                        ),
                        error_detail=_safe_error_detail(exc),
                        retry_delay_seconds=min(
                            60 * (2 ** min(attempts, 6)), 3600
                        ),
                        terminal=(
                            not retryable
                            or attempts >= MAX_PAYMENT_CHECK_ATTEMPTS
                        ),
                    )
                return 0, 1, 0

    candidates = list_due_payment_check_records(limit=limit, local_only=not check_providers)
    results = await asyncio.gather(
        *(process_candidate(candidate) for candidate in candidates)
    )
    checked = sum(item[0] for item in results)
    failed = sum(item[1] for item in results)
    finalized = sum(item[2] for item in results)
    return {
        "checked": checked,
        "failed": failed,
        "finalized": finalized,
        "recovered_creations": recovered_creations,
    }


async def recover_payment_runtime(
    *,
    execution: ExecutionContext,
    limit: int = 10,
    check_providers: bool = True,
) -> PaymentRecoveryResult:
    if execution.source not in {"worker", "system"}:
        require_permission(execution.require_actor(), "core.payments.manage")
    released = recover_payment_check_claims()
    checks = await process_due_payment_checks(limit=limit, check_providers=check_providers)
    expired = expire_stale_order_records(limit=limit)
    return PaymentRecoveryResult(
        released_claims=released,
        recovered_creations=checks["recovered_creations"],
        finalized=checks["finalized"],
        checked=checks["checked"],
        failed=checks["failed"],
        expired_orders=expired,
    )


__all__ = [
    "MAX_PAYMENT_CHECK_ATTEMPTS",
    "PaymentRecoveryResult",
    "PaymentStartResult",
    "check_payment_intent",
    "confirm_demo_payment",
    "confirm_provider_payment",
    "finalize_payment_intent",
    "get_payment_intent_admin",
    "get_payment_intent_for_user",
    "hydrate_payment_intent",
    "list_available_order_payment_methods",
    "list_available_topup_methods",
    "list_payment_intents_admin",
    "payment_summary",
    "list_user_balance_operations",
    "process_due_payment_checks",
    "recover_payment_runtime",
    "start_balance_topup",
    "start_order_payment",
    "user_balance_summary",
    "validate_provider_confirmation",
]
