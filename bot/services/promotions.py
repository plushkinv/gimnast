"""Reusable scoped promo-code policy without coupon or referral behavior."""

from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone
from typing import Any, Mapping

from bot.application.context import ExecutionContext
from bot.services.authorization import actor_has_permission, require_permission
from bot.utils.numbers import normalize_integer
from database.requests import (
    create_promo_code_record,
    create_promo_link_visit_record,
    get_pending_promo_visit_record,
    get_product_group_record,
    get_product_record,
    get_offer_record,
    get_promo_code_record,
    get_user_by_id,
    list_promo_code_records,
    update_promo_code_record,
)


_PROMO_CODE_RE = re.compile(r"^[A-Z0-9][A-Z0-9_-]{0,31}$")
PROMO_SCOPE_TYPES = frozenset({"global", "group", "product", "offer"})


def normalize_promo_code(value: object) -> str:
    code = str(value or "").strip().upper()
    if not _PROMO_CODE_RE.fullmatch(code):
        raise ValueError("promo code must contain 1..32 ASCII letters, digits, _ or -")
    return code


def _timestamp(value: object | None, field: str) -> str | None:
    if value in {None, ""}:
        return None
    raw = str(value).strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise ValueError(f"{field} must be an ISO-8601 timestamp") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _scope(scope_type: object, scope_id: object | None) -> tuple[str, int | None]:
    normalized = str(scope_type or "global").strip().casefold()
    if normalized not in PROMO_SCOPE_TYPES:
        raise ValueError("unsupported promo scope")
    if normalized == "global":
        if scope_id not in {None, ""}:
            raise ValueError("global promo scope must not have scope_id")
        return normalized, None
    try:
        resolved = normalize_integer(scope_id, field="scope_id")
    except (TypeError, ValueError) as exc:
        raise ValueError("promo scope_id must be a positive integer") from exc
    if resolved < 1:
        raise ValueError("promo scope_id must be a positive integer")
    getters = {
        "group": get_product_group_record,
        "product": get_product_record,
        "offer": get_offer_record,
    }
    if getters[normalized](resolved) is None:
        raise ValueError("promo scope target does not exist")
    return normalized, resolved


def _discount(value: object) -> int:
    try:
        percent = normalize_integer(value, field="discount_percent")
    except (TypeError, ValueError) as exc:
        raise ValueError("discount_percent must be an integer from 0 to 100") from exc
    if not 0 <= percent <= 100:
        raise ValueError("discount_percent must be an integer from 0 to 100")
    return percent


def _limit(value: object | None) -> int | None:
    if value in {None, ""}:
        return None
    try:
        result = normalize_integer(value, field="global_limit")
    except (TypeError, ValueError) as exc:
        raise ValueError("global_limit must be a positive integer") from exc
    if not 1 <= result <= 10_000_000:
        raise ValueError("global_limit must be between 1 and 10000000")
    return result


def create_promo_code(
    spec: Mapping[str, Any],
    *,
    execution: ExecutionContext,
) -> dict[str, Any]:
    require_permission(execution.require_actor(), "core.promotions.manage")
    if not isinstance(spec, Mapping):
        raise TypeError("promo specification must be an object")
    unknown = set(spec) - {
        "code",
        "discount_percent",
        "scope_type",
        "scope_id",
        "starts_at",
        "expires_at",
        "global_limit",
        "is_active",
    }
    if unknown:
        raise ValueError(f"unsupported promo fields: {sorted(unknown)}")
    scope_type, scope_id = _scope(spec.get("scope_type", "global"), spec.get("scope_id"))
    starts_at = _timestamp(spec.get("starts_at"), "starts_at")
    expires_at = _timestamp(spec.get("expires_at"), "expires_at")
    if starts_at and expires_at and starts_at >= expires_at:
        raise ValueError("promo expires_at must be later than starts_at")
    is_active = spec.get("is_active", True)
    if not isinstance(is_active, bool):
        raise ValueError("is_active must be bool")
    creator = get_user_by_id(execution.require_actor())
    return create_promo_code_record(
        {
            "code": normalize_promo_code(spec.get("code")),
            "discount_percent": _discount(spec.get("discount_percent", 0)),
            "scope_type": scope_type,
            "scope_id": scope_id,
            "starts_at": starts_at,
            "expires_at": expires_at,
            "global_limit": _limit(spec.get("global_limit")),
            "is_active": is_active,
            "created_by_user_id": int(creator["id"]) if creator else None,
        }
    )


def update_promo_code(
    promo_id: int,
    patch: Mapping[str, Any],
    *,
    execution: ExecutionContext,
    expected_version: int | None = None,
) -> dict[str, Any]:
    require_permission(execution.require_actor(), "core.promotions.manage")
    if not isinstance(patch, Mapping):
        raise TypeError("promo patch must be an object")
    current = get_promo_code_record(promo_id=int(promo_id))
    if current is None:
        raise KeyError("promo code not found")
    unknown = set(patch) - {
        "discount_percent",
        "scope_type",
        "scope_id",
        "starts_at",
        "expires_at",
        "global_limit",
        "is_active",
        "is_archived",
    }
    if unknown:
        raise ValueError(f"unsupported promo fields: {sorted(unknown)}")
    updates: dict[str, Any] = {}
    if "discount_percent" in patch:
        updates["discount_percent"] = _discount(patch["discount_percent"])
    if "scope_type" in patch or "scope_id" in patch:
        updates["scope_type"], updates["scope_id"] = _scope(
            patch.get("scope_type", current["scope_type"]),
            patch.get("scope_id", current["scope_id"]),
        )
    for field in ("starts_at", "expires_at"):
        if field in patch:
            updates[field] = _timestamp(patch[field], field)
    starts = updates.get("starts_at", current.get("starts_at"))
    expires = updates.get("expires_at", current.get("expires_at"))
    if starts and expires and str(starts) >= str(expires):
        raise ValueError("promo expires_at must be later than starts_at")
    if "global_limit" in patch:
        updates["global_limit"] = _limit(patch["global_limit"])
    for field in ("is_active", "is_archived"):
        if field in patch:
            if not isinstance(patch[field], bool):
                raise ValueError(f"{field} must be bool")
            updates[field] = int(patch[field])
    if updates.get("is_archived"):
        updates["is_active"] = 0
    result = update_promo_code_record(
        int(promo_id), updates, expected_version=expected_version
    )
    if result is None:
        raise RuntimeError("promo code changed concurrently")
    return result


def get_promo_code(code: object) -> dict[str, Any] | None:
    return get_promo_code_record(code=normalize_promo_code(code))


def list_promo_codes(
    *, execution: ExecutionContext, include_archived: bool = False, offset: int = 0, limit: int = 25
) -> tuple[list[dict[str, Any]], int]:
    _require_promo_read(execution)
    return list_promo_code_records(
        include_archived=include_archived, offset=offset, limit=limit
    )


def _require_promo_read(execution: ExecutionContext) -> None:
    actor_id = execution.require_actor()
    if not actor_has_permission(actor_id, "core.payments.view"):
        require_permission(actor_id, "core.promotions.manage")


def get_promo_code_admin(promo_id: int, *, execution: ExecutionContext) -> dict[str, Any] | None:
    _require_promo_read(execution)
    return get_promo_code_record(promo_id=int(promo_id))


def promo_matches_offer(promo: Mapping[str, Any], offer_snapshot: Mapping[str, Any]) -> bool:
    scope_type = str(promo.get("scope_type") or "")
    scope_id = promo.get("scope_id")
    identities = {
        "global": None,
        "group": (offer_snapshot.get("group") or {}).get("id"),
        "product": (offer_snapshot.get("product") or {}).get("id"),
        "offer": (offer_snapshot.get("offer") or {}).get("id"),
    }
    return scope_type == "global" or (
        scope_type in identities and int(scope_id or 0) == int(identities[scope_type] or 0)
    )


def record_promo_visit(
    *,
    execution: ExecutionContext,
    code: object,
    source_reference: object,
    idempotency_key: object,
) -> tuple[dict[str, Any], dict[str, Any]]:
    from bot.application.authorization import require_account_action
    from database.requests import get_promo_link_visit_record

    promo = get_promo_code(code)
    stable = str(idempotency_key or "").strip()
    if not stable or len(stable) > 255:
        raise ValueError("promo visit idempotency key is required and bounded")
    visit_id = "prv_" + uuid.uuid5(
        uuid.NAMESPACE_URL, f"gimnast:promo-visit:{execution.require_actor()}:{stable}",
    ).hex
    existing = get_promo_link_visit_record(visit_id, execution.require_actor())
    if existing is not None:
        if promo is None or int(existing["promo_code_id"]) != int(promo["id"]) or existing["source_reference"] != str(source_reference)[:255]:
            raise ValueError("promo visit idempotency belongs to another request")
        return promo, existing
    require_account_action(execution)
    if promo is None or not bool(promo["is_active"]) or bool(promo["is_archived"]):
        raise ValueError("promo code is unavailable")
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    if promo.get("starts_at") and str(promo["starts_at"]) > now:
        raise ValueError("promo code is not active yet")
    if promo.get("expires_at") and str(promo["expires_at"]) <= now:
        raise ValueError("promo code has expired")
    user = get_user_by_id(execution.require_actor())
    if user is None:
        raise KeyError("user not found")
    visit = create_promo_link_visit_record(
        visit_id=visit_id,
        promo_code_id=int(promo["id"]),
        user_id=int(user["id"]),
        source=execution.source,
        source_reference=str(source_reference)[:255],
    )
    return promo, visit


def pending_promo_for_offer(
    *, user_id: int, offer_snapshot: Mapping[str, Any]
) -> tuple[str | None, str | None]:
    visit = get_pending_promo_visit_record(int(user_id))
    if not visit or not promo_matches_offer(visit, offer_snapshot):
        return None, None
    return str(visit["code"]), str(visit["visit_id"])


__all__ = [
    "PROMO_SCOPE_TYPES",
    "create_promo_code",
    "get_promo_code",
    "get_promo_code_admin",
    "list_promo_codes",
    "normalize_promo_code",
    "pending_promo_for_offer",
    "promo_matches_offer",
    "record_promo_visit",
    "update_promo_code",
]
