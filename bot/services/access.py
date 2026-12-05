"""Core-owned access grants, quota entitlements, and lifecycle recovery."""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Sequence

from bot.services.domain_events import create_domain_event
from bot.application.context import ExecutionContext
from bot.services.authorization import require_permission
from bot.utils.quota_periods import next_quota_reset
from database.requests import (
    compensate_quota_operation_record,
    consume_usage_quota_record,
    create_access_bundle_record,
    create_usage_quota_record,
    expire_due_standalone_quota_records,
    reset_due_usage_quota_records,
    get_access_grant_record,
    get_effective_access_grant_record,
    get_effective_usage_quota_record,
    get_order_record,
    get_order_item_record,
    get_quota_operation_by_idempotency_record,
    get_setting,
    get_usage_quota_record,
    get_user_by_id,
    list_access_grant_records,
    list_quota_operation_records,
    list_due_access_lifecycle_records,
    list_usage_quota_records,
    revoke_access_grant_record,
    transition_access_grant_record,
)


MAX_ACCESS_CONFIG_BYTES = 65_536
MAX_ACCESS_CONFIG_GRANTS = 20
MAX_ACCESS_CONFIG_QUOTAS = 20
MAX_ENTITLEMENT_SECONDS = 10 * 366 * 24 * 60 * 60
MAX_QUOTA_LIMIT = 1_000_000_000

_TECHNICAL_KEY_RE = re.compile(r"^[a-z][a-z0-9_.:-]{0,127}$")
_CONFIG_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_IDEMPOTENCY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}$")

class QuotaUnavailableError(ValueError):
    """No active entitlement exists for the requested feature."""


class QuotaExceededError(ValueError):
    """The effective quota cannot satisfy the requested atomic consumption."""


@dataclass(frozen=True)
class AccessGrantResult:
    access: Mapping[str, Any]
    quotas: tuple[Mapping[str, Any], ...]
    created: bool


@dataclass(frozen=True)
class QuotaConsumeResult:
    quota: Mapping[str, Any]
    operation: Mapping[str, Any]
    changed: bool


@dataclass(frozen=True)
class AccessLifecycleResult:
    examined: int = 0
    activated: int = 0
    expiring: int = 0
    expired: int = 0
    standalone_quotas_expired: int = 0
    quotas_reset: int = 0
    failures: int = 0


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _utc_text(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _decode_json(value: object, default: Any) -> Any:
    try:
        decoded = json.loads(str(value)) if isinstance(value, str) else value
    except (TypeError, ValueError, json.JSONDecodeError):
        return default
    return decoded


def _canonical(value: Mapping[str, Any]) -> str:
    encoded = json.dumps(
        dict(value),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    if len(encoded.encode("utf-8")) > MAX_ACCESS_CONFIG_BYTES:
        raise ValueError("access configuration exceeds its bounded size")
    return encoded


def _fingerprint(value: Mapping[str, Any]) -> str:
    # Ownership is checked separately by every ledger lookup and SQL unique key.
    # Business terms must retain their identity after a verified account merge.
    terms = {key: item for key, item in value.items() if key != 'user_id'}
    return hashlib.sha256(_canonical(terms).encode("utf-8")).hexdigest()


def _technical_key(value: object, field: str) -> str:
    normalized = str(value or "").strip().casefold()
    if not _TECHNICAL_KEY_RE.fullmatch(normalized):
        raise ValueError(f"invalid {field}")
    return normalized


def _config_key(value: object, field: str) -> str:
    normalized = str(value or "").strip().casefold()
    if not _CONFIG_KEY_RE.fullmatch(normalized):
        raise ValueError(f"invalid {field}")
    return normalized


def _resource_scope(resource_type: object, resource_key: object) -> tuple[str, str]:
    normalized_type = str(resource_type or "user").strip().casefold()
    if normalized_type not in {"user", "telegram_resource", "bounded"}:
        raise ValueError("unsupported quota resource_type")
    normalized_key = str(resource_key or "").strip()
    if len(normalized_key) > 256:
        raise ValueError("quota resource_key is too long")
    if normalized_type == "user":
        if normalized_key:
            raise ValueError("user quota must not declare resource_key")
    elif not normalized_key:
        raise ValueError("resource-scoped quota requires resource_key")
    return normalized_type, normalized_key


def _idempotency(value: object, *, maximum: int = 256) -> str:
    normalized = str(value or "").strip()
    if not _IDEMPOTENCY_RE.fullmatch(normalized) or len(normalized) > maximum:
        raise ValueError("invalid access/quota idempotency key")
    return normalized


def _positive_int(
    value: object,
    field: str,
    *,
    maximum: int,
    optional: bool = False,
) -> int | None:
    if value is None and optional:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{field} must be an integer")
    if not 1 <= value <= maximum:
        raise ValueError(f"{field} is outside its bounded range")
    return int(value)


def _duration(value: object, field: str, *, optional: bool = True) -> int | None:
    return _positive_int(
        value,
        field,
        maximum=MAX_ENTITLEMENT_SECONDS,
        optional=optional,
    )


def _unknown(source: Mapping[str, Any], allowed: set[str], field: str) -> None:
    unknown = set(source) - allowed
    if unknown:
        raise ValueError(f"unknown {field} fields: {sorted(unknown)}")


def normalize_offer_access_config(value: object) -> dict[str, Any]:
    """Validate the bounded Offer access/quota contract used by future Orders."""
    if value is None or value == {}:
        return {}
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError as exc:
            raise ValueError("Offer access configuration must be valid JSON") from exc
    if not isinstance(value, Mapping):
        raise TypeError("Offer access configuration must be an object")
    raw = dict(value)
    _unknown(raw, {"grants", "quotas"}, "Offer access configuration")
    raw_grants = raw.get("grants") or []
    raw_quotas = raw.get("quotas") or []
    if (
        isinstance(raw_grants, (str, bytes))
        or not isinstance(raw_grants, Sequence)
        or not 0 <= len(raw_grants) <= MAX_ACCESS_CONFIG_GRANTS
    ):
        raise ValueError("Offer access grants must be a bounded list")
    if (
        isinstance(raw_quotas, (str, bytes))
        or not isinstance(raw_quotas, Sequence)
        or not 0 <= len(raw_quotas) <= MAX_ACCESS_CONFIG_QUOTAS
    ):
        raise ValueError("Offer quotas must be a bounded list")

    grants: list[dict[str, Any]] = []
    grant_keys: set[str] = set()
    for item in raw_grants:
        if not isinstance(item, Mapping):
            raise TypeError("each Offer access grant must be an object")
        grant = dict(item)
        _unknown(
            grant,
            {
                "key",
                "scope_key",
                "duration_seconds",
                "remaining_uses",
                "starts_in_seconds",
                "reference",
            },
            "Offer access grant",
        )
        key = _config_key(grant.get("key"), "access config key")
        if key in grant_keys:
            raise ValueError("Offer access config keys must be unique")
        grant_keys.add(key)
        starts_in = grant.get("starts_in_seconds", 0)
        if (
            isinstance(starts_in, bool)
            or not isinstance(starts_in, int)
            or not 0 <= starts_in <= MAX_ENTITLEMENT_SECONDS
        ):
            raise ValueError("access starts_in_seconds is outside its bounded range")
        reference = str(grant.get("reference") or "").strip()[:256] or None
        grants.append(
            {
                "key": key,
                "scope_key": _technical_key(
                    grant.get("scope_key"), "access scope key"
                ),
                "duration_seconds": _duration(
                    grant.get("duration_seconds"),
                    "access duration_seconds",
                ),
                "remaining_uses": _positive_int(
                    grant.get("remaining_uses"),
                    "access remaining_uses",
                    maximum=MAX_QUOTA_LIMIT,
                    optional=True,
                ),
                "starts_in_seconds": int(starts_in),
                "reference": reference,
            }
        )

    quotas: list[dict[str, Any]] = []
    quota_keys: set[str] = set()
    for item in raw_quotas:
        if not isinstance(item, Mapping):
            raise TypeError("each Offer quota must be an object")
        quota = dict(item)
        _unknown(
            quota,
            {
                "key",
                "access_key",
                "feature_key",
                "limit",
                "period",
                "resource_type",
                "resource_key",
            },
            "Offer quota",
        )
        key = _config_key(quota.get("key"), "quota config key")
        if key in quota_keys:
            raise ValueError("Offer quota config keys must be unique")
        quota_keys.add(key)
        access_key = _config_key(quota.get("access_key"), "quota access_key")
        if access_key not in grant_keys:
            raise ValueError("Offer quota access_key must name one configured grant")
        period = str(quota.get("period") or "term").strip().casefold()
        if period not in {"lifetime", "day", "month", "term"}:
            raise ValueError("unsupported quota period")
        resource_type, resource_key = _resource_scope(
            quota.get("resource_type"), quota.get("resource_key")
        )
        quotas.append(
            {
                "key": key,
                "access_key": access_key,
                "feature_key": _technical_key(
                    quota.get("feature_key"), "quota feature key"
                ),
                "limit": _positive_int(
                    quota.get("limit"),
                    "quota limit",
                    maximum=MAX_QUOTA_LIMIT,
                ),
                "period": period,
                "resource_type": resource_type,
                "resource_key": resource_key,
            }
        )
    result: dict[str, Any] = {}
    if grants:
        result["grants"] = grants
    if quotas:
        result["quotas"] = quotas
    _canonical(result)
    return result


def hydrate_access_grant(record: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if record is None:
        return None
    result = dict(record)
    result["configuration"] = _decode_json(
        result.get("configuration_json"), {}
    )
    result["is_effective"] = (
        str(result.get("state")) == "active"
        and (result.get("remaining_uses") is None or int(result["remaining_uses"]) > 0)
        and (
            result.get("expires_at") is None
            or str(result["expires_at"]) > _utc_text(_utc_now())
        )
    )
    return result


def hydrate_usage_quota(record: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if record is None:
        return None
    result = dict(record)
    result["configuration"] = _decode_json(
        result.get("configuration_json"), {}
    )
    result["remaining"] = max(
        int(result["quota_limit"]) - int(result["used"]), 0
    )
    return result


def _next_reset(now: datetime, period: str) -> str | None:
    boundary = next_quota_reset(now, period)
    return _utc_text(boundary) if boundary is not None else None


def _access_event(
    event_type: str,
    *,
    grant_id: str,
    user_id: int,
    scope_key: str,
    correlation_id: str,
    idempotency_key: str,
    source_type: str,
    execution: ExecutionContext | None = None,
    source_workflow_run_id: str | None = None,
    starts_at: str | None = None,
    expires_at: str | None = None,
    source_order_id: int | None = None,
) -> Mapping[str, Any]:
    if execution is None and source_order_id is not None:
        order = get_order_record(order_id=source_order_id)
        if order is not None:
            execution = ExecutionContext.from_record(json.loads(order["execution_json"]))
    if execution is None and source_workflow_run_id is not None:
        from bot.services.workflow_runtime import get_runtime_workflow_run, workflow_execution

        run = get_runtime_workflow_run(source_workflow_run_id)
        if run is not None:
            execution = workflow_execution(run)
    if execution is not None:
        from bot.services.locale import recipient_execution_context

        execution = recipient_execution_context(execution, int(user_id))
    return create_domain_event(
        event_type,
        source_type=source_type,
        chat=execution.event_metadata() if execution is not None else {},
        actor={
            "kind": "user",
            "user_id": int(user_id),
        },
        subject={
            "type": "access_grant",
            "key": str(grant_id),
            "access_grant_id": str(grant_id),
            "user_id": int(user_id),
            "status": event_type.partition(".")[2],
        },
        payload={
            "access_grant_id": str(grant_id),
            "user_id": int(user_id),
            "scope_key": str(scope_key),
            "starts_at": starts_at,
            "expires_at": expires_at,
            "source_order_id": source_order_id,
        },
        correlation_id=correlation_id,
        idempotency_key=idempotency_key,
        event_id=uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"gimnast:{event_type}:{grant_id}:{idempotency_key}",
        ).hex,
    ).to_record()


def _quota_event(
    event_type: str,
    *,
    quota: Mapping[str, Any],
    amount: int,
    used_after: int,
    correlation_id: str,
    idempotency_key: str,
    execution: ExecutionContext,
) -> Mapping[str, Any]:
    return create_domain_event(
        event_type,
        chat=execution.event_metadata(),
        source_type=(
            "workflow"
            if idempotency_key.startswith("workflow:")
            else "extension"
            if idempotency_key.startswith("ext.")
            else "domain"
        ),
        actor={
            "kind": "user",
            "user_id": int(quota["user_id"]),
        },
        subject={
            "type": "user",
            "key": str(quota["user_id"]),
            "user_id": int(quota["user_id"]),
            "status": event_type.partition(".")[2],
        },
        payload={
            "quota_id": str(quota["quota_id"]),
            "user_id": int(quota["user_id"]),
            "feature_key": str(quota["feature_key"]),
            "resource_type": str(quota["resource_type"]),
            "resource_key": str(quota["resource_key"]),
            "amount": int(amount),
            "used": int(used_after),
            "limit": int(quota["quota_limit"]),
            "remaining": max(int(quota["quota_limit"]) - int(used_after), 0),
        },
        correlation_id=correlation_id,
        idempotency_key=f"{event_type}:{idempotency_key}",
        event_id=uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"gimnast:{event_type}:{quota['quota_id']}:{idempotency_key}",
        ).hex,
    ).to_record()


def _require_management(execution: ExecutionContext) -> None:
    if execution.source not in {"worker", "system"}:
        require_permission(execution.require_actor(), "core.access.manage")


def get_access_admin(*, execution: ExecutionContext, access_id: int | None = None,
                     grant_id: str | None = None) -> dict[str, Any] | None:
    require_permission(execution.require_actor(), "core.access.view")
    return hydrate_access_grant(get_access_grant_record(access_id=access_id, grant_id=grant_id))


def list_accesses_admin(*, execution: ExecutionContext, **filters: Any) -> tuple[list[dict[str, Any]], int]:
    require_permission(execution.require_actor(), "core.access.view")
    rows, total = list_access_grant_records(**filters)
    return [hydrate_access_grant(row) for row in rows], total


def get_quota_admin(*, execution: ExecutionContext, quota_record_id: int | None = None,
                    quota_id: str | None = None) -> dict[str, Any] | None:
    require_permission(execution.require_actor(), "core.access.view")
    return hydrate_usage_quota(get_usage_quota_record(quota_record_id=quota_record_id, quota_id=quota_id))


def list_quotas_admin(*, execution: ExecutionContext, **filters: Any) -> tuple[list[dict[str, Any]], int]:
    require_permission(execution.require_actor(), "core.access.view")
    rows, total = list_usage_quota_records(**filters)
    return [hydrate_usage_quota(row) for row in rows], total


def list_quota_operations_admin(quota_record_id: int, *, execution: ExecutionContext,
                                offset: int = 0, limit: int = 50) -> tuple[list[dict[str, Any]], int]:
    require_permission(execution.require_actor(), "core.access.view")
    return list_quota_operation_records(quota_record_id=quota_record_id, offset=offset, limit=limit)


def _recipient(execution: ExecutionContext, recipient_id: int | None) -> dict[str, Any]:
    _require_management(execution)
    user_id = recipient_id if recipient_id is not None else execution.require_actor()
    if type(user_id) is not int or user_id <= 0:
        raise ValueError("recipient must be an internal account identifier")
    user = get_user_by_id(user_id)
    if user is None:
        raise KeyError("access recipient not found")
    return user


def grant_access(
    *,
    execution: ExecutionContext,
    recipient_id: int | None = None,
    scope_key: object,
    idempotency_key: object,
    duration_seconds: int | None = None,
    remaining_uses: int | None = None,
    starts_in_seconds: int = 0,
    reference: object | None = None,
    source_order_id: int | None = None,
    source_order_item_id: int | None = None,
    source_workflow_run_id: str | None = None,
    source_workflow_step_key: str | None = None,
    quota_specs: Sequence[Mapping[str, Any]] = (),
    configuration: Mapping[str, Any] | None = None,
    correlation_id: str | None = None,
) -> AccessGrantResult:
    """Authorize and persist one idempotent access entitlement and attached quotas."""
    user = _recipient(execution, recipient_id)
    order = None
    if source_order_item_id is not None and source_order_id is None:
        raise ValueError("source Order item requires its Order")
    if source_order_id is not None:
        order = get_order_record(order_id=int(source_order_id))
        if order is None or int(order["user_id"]) != int(user["id"]):
            raise ValueError("source Order does not belong to the access recipient")
        if order["payment_status"] not in {"confirmed", "not_required"}:
            raise ValueError("source Order is not financially complete")
        if order["stock_status"] not in {"not_required", "consumed"}:
            raise ValueError("Order stock is not allocated")
        source_item = get_order_item_record(source_order_item_id) if source_order_item_id is not None else None
        if source_order_item_id is not None and (source_item is None or source_item["order_id"] != source_order_id):
            raise ValueError("source Order item does not match the Order")
        if source_workflow_run_id and (source_item is None or source_item["workflow_run_id"] != source_workflow_run_id):
            raise ValueError("access workflow does not match the source Order")
    grant, quota_records, event = _prepare_access_bundle(
        execution=execution, user_id=int(user["id"]), scope_key=scope_key,
        idempotency_key=idempotency_key, duration_seconds=duration_seconds,
        remaining_uses=remaining_uses, starts_in_seconds=starts_in_seconds,
        reference=reference, source_order_id=source_order_id, source_order_item_id=source_order_item_id,
        source_workflow_run_id=source_workflow_run_id,
        source_workflow_step_key=source_workflow_step_key,
        quota_specs=quota_specs, configuration=configuration,
        correlation_id=correlation_id or (str(order["correlation_id"]) if order else None),
    )
    row, quotas, created = create_access_bundle_record(
        grant, quota_records, granted_event_record=event,
    )
    return AccessGrantResult(
        hydrate_access_grant(row) or row,
        tuple(hydrate_usage_quota(item) or item for item in quotas),
        created,
    )


def _prepare_access_bundle(
    *,
    execution: ExecutionContext,
    user_id: int,
    scope_key: object,
    idempotency_key: object,
    duration_seconds: int | None = None,
    remaining_uses: int | None = None,
    starts_in_seconds: int = 0,
    reference: object | None = None,
    source_order_id: int | None = None,
    source_order_item_id: int | None = None,
    source_workflow_run_id: str | None = None,
    source_workflow_step_key: str | None = None,
    quota_specs: Sequence[Mapping[str, Any]] = (),
    configuration: Mapping[str, Any] | None = None,
    correlation_id: str | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], Mapping[str, Any] | None]:
    """Build shared grant, implicit-use quota and event records for core callers."""
    normalized_scope = _technical_key(scope_key, "access scope key")
    semantic_key = _idempotency(idempotency_key, maximum=180)
    duration = _duration(duration_seconds, "access duration_seconds")
    uses = _positive_int(
        remaining_uses,
        "access remaining_uses",
        maximum=MAX_QUOTA_LIMIT,
        optional=True,
    )
    if (
        isinstance(starts_in_seconds, bool)
        or not isinstance(starts_in_seconds, int)
        or not 0 <= starts_in_seconds <= MAX_ENTITLEMENT_SECONDS
    ):
        raise ValueError("access starts_in_seconds is outside its bounded range")
    now = _utc_now()
    starts = now + timedelta(seconds=int(starts_in_seconds))
    expires = starts + timedelta(seconds=duration) if duration is not None else None
    normalized_config = dict(configuration or {})
    normalized_reference = str(reference or "").strip()[:256] or None
    request = {
        "user_id": int(user_id),
        "scope_key": normalized_scope,
        "source_order_id": int(source_order_id) if source_order_id is not None else None,
        "source_order_item_id": source_order_item_id,
        "source_workflow_run_id": source_workflow_run_id,
        "source_workflow_step_key": source_workflow_step_key,
        "duration_seconds": duration,
        "starts_in_seconds": int(starts_in_seconds),
        "remaining_uses": uses,
        "reference": normalized_reference,
        "configuration": normalized_config,
        "quotas": [dict(item) for item in quota_specs],
    }
    request_fingerprint = _fingerprint(request)
    grant_id = uuid.uuid5(
        uuid.NAMESPACE_URL,
        f"gimnast:access:{user_id}:{semantic_key}",
    ).hex
    state = "scheduled" if starts > now else "active"

    normalized_quotas: list[dict[str, Any]] = []
    for index, raw_spec in enumerate(quota_specs):
        if not isinstance(raw_spec, Mapping):
            raise TypeError("quota specification must be an object")
        spec = dict(raw_spec)
        _unknown(
            spec,
            {
                "feature_key",
                "limit",
                "period",
                "resource_type",
                "resource_key",
                "configuration",
            },
            "quota specification",
        )
        feature_key = _technical_key(spec.get("feature_key"), "quota feature key")
        quota_limit = _positive_int(
            spec.get("limit"), "quota limit", maximum=MAX_QUOTA_LIMIT
        )
        period = str(spec.get("period") or "term").strip().casefold()
        if period not in {"lifetime", "day", "month", "term"}:
            raise ValueError("unsupported quota period")
        resource_type, resource_key = _resource_scope(
            spec.get("resource_type"), spec.get("resource_key")
        )
        quota_config = dict(spec.get("configuration") or {})
        quota_semantic = f"{semantic_key}:quota:{index}:{feature_key}"
        quota_request = {
            "feature_key": feature_key,
            "limit": quota_limit,
            "period": period,
            "resource_type": resource_type,
            "resource_key": resource_key,
            "access_grant_id": grant_id,
            "expires_at": _utc_text(expires) if expires else None,
            "configuration": quota_config,
        }
        normalized_quotas.append(
            {
                "quota_id": uuid.uuid5(
                    uuid.NAMESPACE_URL,
                    f"gimnast:quota:{user_id}:{quota_semantic}",
                ).hex,
                "feature_key": feature_key,
                "quota_limit": quota_limit,
                "period": period,
                "period_anchor_at": _utc_text(starts),
                "reset_at": _next_reset(starts, period),
                "expires_at": _utc_text(expires) if expires else None,
                "resource_type": resource_type,
                "resource_key": resource_key,
                "configuration_json": _canonical(quota_config),
                "request_fingerprint": _fingerprint(quota_request),
                "idempotency_key": quota_semantic,
            }
        )
    if uses is not None:
        access_use_feature = "core.access_use." + hashlib.sha256(
            normalized_scope.encode("utf-8")
        ).hexdigest()[:24]
        quota_semantic = f"{semantic_key}:access-uses"
        implicit_config = {
            "access_use": True,
            "scope_key": normalized_scope,
        }
        quota_request = {
            "feature_key": access_use_feature,
            "limit": uses,
            "period": "term",
            "resource_type": "user",
            "resource_key": "",
            "access_grant_id": grant_id,
            "expires_at": _utc_text(expires) if expires else None,
            "configuration": implicit_config,
        }
        normalized_quotas.append(
            {
                "quota_id": uuid.uuid5(
                    uuid.NAMESPACE_URL,
                    f"gimnast:quota:{user_id}:{quota_semantic}",
                ).hex,
                "feature_key": access_use_feature,
                "quota_limit": uses,
                "period": "term",
                "period_anchor_at": _utc_text(starts),
                "reset_at": None,
                "expires_at": _utc_text(expires) if expires else None,
                "resource_type": "user",
                "resource_key": "",
                "configuration_json": _canonical(implicit_config),
                "request_fingerprint": _fingerprint(quota_request),
                "idempotency_key": quota_semantic,
            }
        )

    correlation = _idempotency(
        correlation_id or grant_id
    )
    event = None
    if state == "active":
        event = _access_event(
            "access.granted",
            execution=execution,
            grant_id=grant_id,
            user_id=int(user_id),
            scope_key=normalized_scope,
            correlation_id=correlation,
            idempotency_key=f"access.granted:{grant_id}",
            source_type="workflow" if source_workflow_run_id else "domain",
            starts_at=_utc_text(starts),
            expires_at=_utc_text(expires) if expires else None,
            source_order_id=source_order_id,
        )
    grant = {
        "grant_id": grant_id,
        "user_id": int(user_id),
        "scope_key": normalized_scope,
        "source_order_id": source_order_id,
        "source_order_item_id": source_order_item_id,
        "source_workflow_run_id": source_workflow_run_id,
        "source_workflow_step_key": source_workflow_step_key,
        "starts_at": _utc_text(starts),
        "expires_at": _utc_text(expires) if expires else None,
        "remaining_uses": uses,
        "state": state,
        "reference": normalized_reference,
        "configuration_json": _canonical(normalized_config),
        "request_fingerprint": request_fingerprint,
        "idempotency_key": semantic_key,
    }
    return grant, normalized_quotas, event


def grant_access_from_order_item_config(
    *,
    execution: ExecutionContext,
    recipient_id: int | None = None,
    order_item_id: int,
    config_key: object,
    workflow_run_id: str,
    workflow_step_key: str,
    idempotency_key: object,
    correlation_id: str,
) -> AccessGrantResult:
    order = get_order_item_record(int(order_item_id))
    if order is None:
        raise KeyError("source Order not found")
    snapshot = _decode_json(order.get("catalog_snapshot_json"), {})
    offer = snapshot.get("offer") if isinstance(snapshot, Mapping) else None
    raw_access = offer.get("access_config") if isinstance(offer, Mapping) else None
    config = normalize_offer_access_config(raw_access)
    key = _config_key(config_key, "access config key")
    grant_spec = next(
        (item for item in config.get("grants", []) if item["key"] == key),
        None,
    )
    if grant_spec is None:
        raise ValueError("pinned Order access configuration is unavailable")
    quotas = [
        {
            "feature_key": item["feature_key"],
            "limit": item["limit"],
            "period": item["period"],
            "resource_type": item["resource_type"],
            "resource_key": item["resource_key"],
            "configuration": {"offer_quota_key": item["key"]},
        }
        for item in config.get("quotas", [])
        if item["access_key"] == key
    ]
    return grant_access(
        execution=execution,
        recipient_id=recipient_id,
        scope_key=grant_spec["scope_key"],
        duration_seconds=grant_spec.get("duration_seconds"),
        remaining_uses=grant_spec.get("remaining_uses"),
        starts_in_seconds=int(grant_spec.get("starts_in_seconds") or 0),
        reference=grant_spec.get("reference"),
        source_order_id=order["order_id"],
        source_order_item_id=order_item_id,
        source_workflow_run_id=str(workflow_run_id),
        source_workflow_step_key=str(workflow_step_key),
        quota_specs=quotas,
        configuration={"offer_access_key": key},
        idempotency_key=idempotency_key,
        correlation_id=correlation_id,
    )


def normalize_quota_terms(
    *, feature_key: object, limit: int, period: str = "lifetime",
    duration_seconds: int | None = None,
) -> dict[str, Any]:
    normalized_period = str(period or "lifetime").strip().casefold()
    if normalized_period not in {"lifetime", "day", "month", "term"}:
        raise ValueError("unsupported quota period")
    return {
        "feature_key": _technical_key(feature_key, "quota feature key"),
        "limit": _positive_int(limit, "quota limit", maximum=MAX_QUOTA_LIMIT),
        "period": normalized_period,
        "duration_seconds": _duration(duration_seconds, "quota duration_seconds"),
    }


def provision_usage_quota(
    *,
    execution: ExecutionContext,
    recipient_id: int | None = None,
    feature_key: object,
    limit: int,
    period: str = "lifetime",
    idempotency_key: object,
    resource_type: str = "user",
    resource_key: str = "",
    duration_seconds: int | None = None,
    source_order_id: int | None = None,
    source_order_item_id: int | None = None,
    source_workflow_run_id: str | None = None,
    source_workflow_step_key: str | None = None,
) -> tuple[dict[str, Any], bool]:
    user = _recipient(execution, recipient_id)
    terms = normalize_quota_terms(feature_key=feature_key, limit=limit, period=period, duration_seconds=duration_seconds)
    normalized_feature, normalized_limit, normalized_period = terms["feature_key"], terms["limit"], terms["period"]
    normalized_resource, normalized_resource_key = _resource_scope(
        resource_type, resource_key
    )
    semantic_key = _idempotency(idempotency_key, maximum=180)
    duration = terms["duration_seconds"]
    if source_order_item_id is not None and source_order_id is None:
        raise ValueError("source Order item requires its Order")
    if source_order_id is not None:
        order = get_order_record(order_id=int(source_order_id))
        if order is None or int(order["user_id"]) != int(user["id"]):
            raise ValueError("source Order does not belong to the quota recipient")
        if order["payment_status"] not in {"confirmed", "not_required"}:
            raise ValueError("source Order is not financially complete")
        if order["stock_status"] not in {"not_required", "consumed"}:
            raise ValueError("Order stock is not allocated")
        source_item = get_order_item_record(source_order_item_id) if source_order_item_id is not None else None
        if source_order_item_id is not None and (source_item is None or source_item["order_id"] != source_order_id):
            raise ValueError("source Order item does not match the Order")
        if source_workflow_run_id and (source_item is None or source_item["workflow_run_id"] != source_workflow_run_id):
            raise ValueError("quota workflow does not match the source Order")
    now = _utc_now()
    expires = now + timedelta(seconds=duration) if duration is not None else None
    request = {
        "user_id": int(user["id"]),
        "feature_key": normalized_feature,
        "limit": normalized_limit,
        "period": normalized_period,
        "resource_type": normalized_resource,
        "resource_key": normalized_resource_key,
        "duration_seconds": duration,
        "source_order_id": source_order_id,
        "source_order_item_id": source_order_item_id,
    }
    row, created = create_usage_quota_record(
        {
            "quota_id": uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"gimnast:quota:{user['id']}:{semantic_key}",
            ).hex,
            "user_id": int(user["id"]),
            "resource_type": normalized_resource,
            "resource_key": normalized_resource_key,
            "feature_key": normalized_feature,
            "quota_limit": normalized_limit,
            "period": normalized_period,
            "period_anchor_at": _utc_text(now),
            "reset_at": _next_reset(now, normalized_period),
            "expires_at": _utc_text(expires) if expires else None,
            "source_order_id": source_order_id,
            "source_order_item_id": source_order_item_id,
            "configuration_json": "{}",
            "request_fingerprint": _fingerprint(request),
            "idempotency_key": semantic_key,
        },
        source_workflow_run_id=source_workflow_run_id,
        source_workflow_step_key=source_workflow_step_key,
    )
    return hydrate_usage_quota(row) or row, created


def has_access(execution: ExecutionContext, scope_key: object) -> bool:
    user = get_user_by_id(execution.require_actor())
    if user is None:
        return False
    return get_effective_access_grant_record(
        int(user["id"]), _technical_key(scope_key, "access scope key")
    ) is not None


def get_access_status(
    execution: ExecutionContext, scope_key: object
) -> dict[str, Any] | None:
    user = get_user_by_id(execution.require_actor())
    if user is None:
        return None
    return hydrate_access_grant(
        get_effective_access_grant_record(
            int(user["id"]), _technical_key(scope_key, "access scope key")
        )
    )


def get_quota_status(
    execution: ExecutionContext,
    feature_key: object,
    *,
    resource_type: str = "user",
    resource_key: str = "",
    required_amount: int = 1,
) -> dict[str, Any] | None:
    user = get_user_by_id(execution.require_actor())
    if user is None:
        return None
    normalized_resource, normalized_resource_key = _resource_scope(
        resource_type, resource_key
    )
    normalized_amount = _positive_int(
        required_amount, "quota amount", maximum=MAX_QUOTA_LIMIT
    )
    return hydrate_usage_quota(
        get_effective_usage_quota_record(
            int(user["id"]),
            _technical_key(feature_key, "quota feature key"),
            resource_type=normalized_resource,
            resource_key=normalized_resource_key,
            required_amount=int(normalized_amount),
        )
    )


def consume_quota(
    *,
    execution: ExecutionContext,
    feature_key: object,
    amount: int = 1,
    idempotency_key: object,
    resource_type: str = "user",
    resource_key: str = "",
    correlation_id: str | None = None,
    source_workflow_run_id: str | None = None,
    source_workflow_step_key: str | None = None,
) -> QuotaConsumeResult:
    user = get_user_by_id(execution.require_actor())
    if user is None:
        raise QuotaUnavailableError("quota recipient is unavailable")
    normalized_feature = _technical_key(feature_key, "quota feature key")
    normalized_resource, normalized_resource_key = _resource_scope(
        resource_type, resource_key
    )
    normalized_amount = _positive_int(
        amount, "quota amount", maximum=MAX_QUOTA_LIMIT
    )
    semantic_key = _idempotency(idempotency_key, maximum=180)
    request = {
        "user_id": int(user["id"]),
        "feature_key": normalized_feature,
        "amount": normalized_amount,
        "resource_type": normalized_resource,
        "resource_key": normalized_resource_key,
    }
    if source_workflow_run_id is not None or source_workflow_step_key is not None:
        request.update({
            "source_workflow_run_id": source_workflow_run_id,
            "source_workflow_step_key": source_workflow_step_key,
        })
    request_fingerprint = _fingerprint(request)
    replay = get_quota_operation_by_idempotency_record(
        int(user["id"]), semantic_key
    )
    if replay is not None:
        metadata = _decode_json(replay.get("metadata_json"), {})
        if (
            str(replay.get("operation_type")) != "consume"
            or int(replay.get("amount") or 0) != int(normalized_amount)
            or str(metadata.get("request_fingerprint") or "")
            != request_fingerprint
        ):
            raise ValueError("quota idempotency key is bound to another request")
        replay_quota = hydrate_usage_quota(
            get_usage_quota_record(
                quota_record_id=int(replay["quota_id"]),
                user_id=int(user["id"]),
            )
        )
        if replay_quota is None:
            raise RuntimeError("quota replay target disappeared")
        return QuotaConsumeResult(replay_quota, dict(replay), False)

    from bot.application.authorization import require_account_action

    require_account_action(execution, workflow_run_id=source_workflow_run_id)
    quota = get_effective_usage_quota_record(
        int(user["id"]),
        normalized_feature,
        resource_type=normalized_resource,
        resource_key=normalized_resource_key,
        required_amount=int(normalized_amount),
    )
    correlation = _idempotency(correlation_id or semantic_key)

    def event_factory(
        event_type: str, current: Mapping[str, Any], operation: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        return _quota_event(
            event_type,
            execution=execution,
            quota=current,
            amount=int(operation["amount"]),
            used_after=int(operation["used_after"]),
            correlation_id=correlation,
            idempotency_key=semantic_key,
        )
    try:
        current, operation, changed = consume_usage_quota_record(
            int(quota["id"]) if quota is not None else None,
            user_id=int(user["id"]),
            amount=int(normalized_amount),
            idempotency_key=semantic_key,
            request_fingerprint=request_fingerprint,
            actor_user_id=execution.require_actor(),
            event_factory=event_factory,
            source_workflow_run_id=source_workflow_run_id,
            source_workflow_step_key=source_workflow_step_key,
        )
    except ValueError as exc:
        if "exhausted" in str(exc):
            raise QuotaExceededError("quota is exhausted") from exc
        if "unavailable" in str(exc):
            raise QuotaUnavailableError("quota is unavailable") from exc
        raise
    return QuotaConsumeResult(
        hydrate_usage_quota(current) or current,
        dict(operation),
        changed,
    )


def consume_access_use(
    *,
    execution: ExecutionContext,
    scope_key: object,
    amount: int = 1,
    idempotency_key: object,
    correlation_id: str | None = None,
) -> QuotaConsumeResult:
    normalized_scope = _technical_key(scope_key, "access scope key")
    feature = "core.access_use." + hashlib.sha256(
        normalized_scope.encode("utf-8")
    ).hexdigest()[:24]
    return consume_quota(
        execution=execution,
        feature_key=feature,
        amount=amount,
        idempotency_key=idempotency_key,
        correlation_id=correlation_id,
    )


def compensate_quota(
    operation_id: object,
    *,
    idempotency_key: object,
    execution: ExecutionContext,
) -> QuotaConsumeResult:
    _require_management(execution)
    current, operation, changed = compensate_quota_operation_record(
        str(operation_id),
        idempotency_key=_idempotency(idempotency_key, maximum=180),
        actor_user_id=execution.actor_id,
    )
    return QuotaConsumeResult(
        hydrate_usage_quota(current) or current,
        dict(operation),
        changed,
    )


def revoke_access(
    *,
    execution: ExecutionContext,
    recipient_id: int | None = None,
    idempotency_key: object,
    grant_id: object | None = None,
    scope_key: object | None = None,
    source_order_id: int | None = None,
    source_order_item_id: int | None = None,
    correlation_id: str | None = None,
    source_workflow_run_id: str | None = None,
    source_workflow_step_key: str | None = None,
) -> tuple[dict[str, Any], bool]:
    user = _recipient(execution, recipient_id)
    if (grant_id is None) == (scope_key is None):
        raise ValueError("exactly one of grant_id or scope_key is required")
    normalized_grant = _idempotency(grant_id) if grant_id is not None else None
    normalized_scope = (
        _technical_key(scope_key, "access scope key") if scope_key is not None else None
    )
    if source_order_id is not None:
        source_order_id = _positive_int(
            source_order_id, "source order id", maximum=9_223_372_036_854_775_807
        )
    if source_order_item_id is not None:
        source_item = get_order_item_record(source_order_item_id)
        if source_item is None or source_item["order_id"] != source_order_id:
            raise ValueError("access source item must belong to its Order")
    semantic_key = _idempotency(idempotency_key, maximum=180)
    correlation = _idempotency(correlation_id or semantic_key)
    request_fingerprint = _fingerprint({
        "user_id": int(user["id"]), "grant_id": normalized_grant,
        "scope_key": normalized_scope, "source_order_id": source_order_id,
        "source_order_item_id": source_order_item_id,
        "source_workflow_run_id": source_workflow_run_id,
        "source_workflow_step_key": source_workflow_step_key,
    })

    def event_factory(access: Mapping[str, Any]) -> Mapping[str, Any]:
        return _access_event(
            "access.revoked", execution=execution,
            grant_id=str(access["grant_id"]), user_id=int(access["user_id"]),
            scope_key=str(access["scope_key"]), correlation_id=correlation,
            idempotency_key=f"access.revoked:{access['grant_id']}:{semantic_key}",
            source_type="workflow" if semantic_key.startswith("workflow:") else "domain",
            starts_at=str(access["starts_at"]), expires_at=access.get("expires_at"),
            source_order_id=access.get("source_order_id"),
        )

    row, changed = revoke_access_grant_record(
        user_id=int(user["id"]),
        idempotency_key=semantic_key,
        request_fingerprint=request_fingerprint,
        event_factory=event_factory,
        grant_id=normalized_grant,
        scope_key=normalized_scope,
        source_order_id=source_order_id,
        source_order_item_id=source_order_item_id,
        source_workflow_run_id=source_workflow_run_id,
        source_workflow_step_key=source_workflow_step_key,
    )
    return hydrate_access_grant(row) or row, changed


def list_user_accesses(
    execution: ExecutionContext, *, offset: int = 0, limit: int = 50
) -> tuple[list[dict[str, Any]], int]:
    user = get_user_by_id(execution.require_actor())
    if user is None:
        return [], 0
    rows, total = list_access_grant_records(
        user_id=int(user["id"]), offset=offset, limit=limit
    )
    return [hydrate_access_grant(row) or row for row in rows], total


def get_user_access(
    execution: ExecutionContext, grant_id: object
) -> dict[str, Any] | None:
    user = get_user_by_id(execution.require_actor())
    if user is None:
        return None
    return hydrate_access_grant(
        get_access_grant_record(
            grant_id=str(grant_id), user_id=int(user["id"])
        )
    )


def list_user_quotas(
    execution: ExecutionContext, *, offset: int = 0, limit: int = 50
) -> tuple[list[dict[str, Any]], int]:
    user = get_user_by_id(execution.require_actor())
    if user is None:
        return [], 0
    rows, total = list_usage_quota_records(
        user_id=int(user["id"]), offset=offset, limit=limit
    )
    return [hydrate_usage_quota(row) or row for row in rows], total


def get_user_quota(
    execution: ExecutionContext, quota_id: object
) -> dict[str, Any] | None:
    user = get_user_by_id(execution.require_actor())
    if user is None:
        return None
    return hydrate_usage_quota(
        get_usage_quota_record(
            quota_id=str(quota_id), user_id=int(user["id"])
        )
    )


def _setting_int(key: str, default: int, minimum: int, maximum: int) -> int:
    try:
        value = int(get_setting(key, str(default)) or default)
    except (TypeError, ValueError):
        return default
    return min(max(value, minimum), maximum)


def process_access_lifecycle(
    *, reminder_seconds: int | None = None, limit: int | None = None
) -> AccessLifecycleResult:
    """Emit reminder/expiry events and make time transitions restart-safe."""
    reminder = (
        _setting_int(
            "access_expiry_reminder_seconds", 86_400, 0, 31_536_000
        )
        if reminder_seconds is None
        else min(max(int(reminder_seconds), 0), 31_536_000)
    )
    batch = (
        _setting_int("access_lifecycle_batch_size", 100, 1, 500)
        if limit is None
        else min(max(int(limit), 1), 500)
    )
    rows = list_due_access_lifecycle_records(
        reminder_seconds=reminder, limit=batch
    )
    counts = {
        "examined": len(rows),
        "activated": 0,
        "expiring": 0,
        "expired": 0,
        "failures": 0,
    }
    for raw in rows:
        try:
            action = str(raw["lifecycle_action"])
            event_type = {
                "activate": "access.granted",
                "expiring": "access.expiring",
                "expire": "access.expired",
            }[action]
            event = _access_event(
                event_type,
                source_workflow_run_id=raw.get("source_workflow_run_id"),
                grant_id=str(raw["grant_id"]),
                user_id=int(raw["user_id"]),
                scope_key=str(raw["scope_key"]),
                correlation_id=str(raw["grant_id"]),
                idempotency_key=f"{event_type}:{raw['grant_id']}",
                source_type="domain",
                starts_at=str(raw["starts_at"]),
                expires_at=raw.get("expires_at"),
                source_order_id=raw.get("source_order_id"),
            )
            _row, changed = transition_access_grant_record(
                int(raw["id"]), action=action, event_record=event
            )
            if changed:
                counts[{
                    "activate": "activated",
                    "expiring": "expiring",
                    "expire": "expired",
                }[action]] += 1
        except (KeyError, TypeError, ValueError, RuntimeError):
            counts["failures"] += 1
    standalone = expire_due_standalone_quota_records(limit=batch)
    resets = reset_due_usage_quota_records(limit=batch)
    return AccessLifecycleResult(
        **counts,
        standalone_quotas_expired=standalone,
        quotas_reset=resets,
    )



def access_condition_state(
    execution: ExecutionContext,
    *,
    access_keys: Sequence[str],
    quota_keys: Sequence[str],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Resolve only condition-declared entitlements at execution time."""
    if execution.actor_id is None:
        return {}, {}
    access: dict[str, Any] = {}
    quota: dict[str, Any] = {}
    for scope_key in sorted(set(access_keys))[:50]:
        record = get_access_status(execution, scope_key)
        access[scope_key] = record or {
            "scope_key": scope_key,
            "status": "unavailable",
            "state": "unavailable",
        }
        if record is not None:
            access[scope_key]["status"] = record["state"]
            access[scope_key]["kind"] = record["scope_key"]
    for feature_key in sorted(set(quota_keys))[:50]:
        record = get_quota_status(execution, feature_key)
        quota[feature_key] = record or {
            "feature_key": feature_key,
            "status": "unavailable",
            "state": "unavailable",
            "limit": 0,
            "used": 0,
            "remaining": 0,
        }
        if record is not None:
            quota[feature_key]["status"] = record["state"]
            quota[feature_key]["limit"] = record["quota_limit"]
    return access, quota


__all__ = [
    "AccessGrantResult",
    "AccessLifecycleResult",
    "QuotaConsumeResult",
    "QuotaExceededError",
    "QuotaUnavailableError",
    "access_condition_state",
    "compensate_quota",
    "consume_access_use",
    "consume_quota",
    "get_access_status",
    "get_access_admin",
    "get_quota_admin",
    "get_user_access",
    "get_user_quota",
    "get_quota_status",
    "grant_access",
    "grant_access_from_order_item_config",
    "has_access",
    "hydrate_access_grant",
    "hydrate_usage_quota",
    "list_user_accesses",
    "list_accesses_admin",
    "list_quotas_admin",
    "list_quota_operations_admin",
    "list_user_quotas",
    "normalize_offer_access_config",
    "process_access_lifecycle",
    "provision_usage_quota",
    "revoke_access",
]
