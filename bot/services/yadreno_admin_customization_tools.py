"""Bounded Yadreno Admin tools for retained customization surfaces."""

from __future__ import annotations

import json
import hashlib
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Callable

from bot.application.context import ExecutionContext
from bot.utils.numbers import normalize_integer
from bot.services.authorization import actor_has_permission, require_permission
from bot.services.domain_events import EVENT_REACTION_TYPES

from database.db_backup import create_bot_database_backup as _create_bot_database_backup
from database.requests import (
    apply_page_custom_patch,
    get_page,
    get_page_keys,
    get_page_variant,
    get_broadcast_audience_contract,
    get_lapsed_campaign_stats,
    list_coupon_deliveries,
    list_referral_levels,
    get_setting,
    set_setting,
)

CUSTOMIZATION_TOOL_NAMES = frozenset(
    {"satellite_customization_inspect", "satellite_customization_apply", "satellite_customization_replace"}
)
INSPECTION_SCOPES = frozenset(
    {
        "overview",
        "web.project",
        "web.file",
        "web.application",
        "page",
        "settings",
        "extensions",
        "forms",
        "workflows",
        "jobs",
        "product_groups",
        "products",
        "offers",
        "orders",
        "payments",
        "accesses",
        "quotas",
        "marketing",
        "roles",
        "permissions",
    }
)
CUSTOM_SETTING_KEYS = (
    "admin_landing_pages",
    "custom_extensions_enabled",
    "catalog_enabled",
    "catalog_manual_fulfillment",
    "commerce_price_calculator",
    "stock_reservation_seconds",
    "base_currency",
    "default_locale",
    "default_timezone",
    "access_expiry_reminder_seconds",
    "access_lifecycle_batch_size",
    "support_claim_cleanup_mode",
    "scheduler_batch_size",
    "telegram_link_domain",
    "tmp_retention_days",
    "update_notifications_enabled",
    "worker_claim_lease_seconds",
    "worker_concurrency",
    "worker_event_batch_size",
    "worker_heartbeat_seconds",
    "worker_poll_interval_seconds",
    "scheduler_catch_up_limit",
    "worker_shutdown_grace_seconds",
    "worker_workflow_batch_size",
    *(f"event_reaction.{key}" for key in sorted(EVENT_REACTION_TYPES)),
)
_CUSTOM_SETTING_KEY_SET = frozenset(CUSTOM_SETTING_KEYS)
_MAINTENANCE_BACKUP: ContextVar[str | None] = ContextVar("customization_maintenance_backup", default=None)


@contextmanager
def customization_maintenance_backup(path: str | None):
    """Reuse the stopped maintenance snapshot across one configuration package."""
    token = _MAINTENANCE_BACKUP.set(path)
    try:
        yield
    finally:
        _MAINTENANCE_BACKUP.reset(token)


def create_bot_database_backup() -> str:
    return _MAINTENANCE_BACKUP.get() or _create_bot_database_backup()


_MAX_PAGE_SIZE = 100

_INSPECTION_PERMISSIONS = {
    "web.project": "core.customization.manage",
    "web.file": "core.customization.manage",
    "web.application": "core.customization.manage",
    "product_groups": "core.catalog.view",
    "products": "core.catalog.view",
    "offers": "core.catalog.view",
    "orders": "core.orders.view",
    "payments": "core.payments.view",
    "accesses": "core.access.view",
    "quotas": "core.access.view",
    "forms": "core.forms.view",
    "workflows": "core.workflows.view",
    "jobs": "core.jobs.view",
    "marketing": "core.marketing.manage",
    "roles": "core.roles.view",
    "permissions": "core.roles.view",
}


def _require_administrator(execution: ExecutionContext) -> int:
    if not isinstance(execution, ExecutionContext):
        raise TypeError("a trusted execution context is required")
    actor_id = execution.require_actor()
    require_permission(actor_id, "core.admin.access")
    return actor_id


def _operation_permission(operation: str) -> str:
    if operation == "extensions.loader.set":
        return "core.extensions.manage"
    for prefix, permission in (
        ("catalog.", "core.catalog.manage"),
        ("form.", "core.forms.manage"),
        ("workflow.", "core.workflows.manage"),
        ("schedule.", "core.jobs.manage"),
        ("roles.", "core.roles.manage"),
    ):
        if operation.startswith(prefix):
            return permission
    return "core.customization.manage"


def _json_result(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _error(message: str) -> str:
    return _json_result({"ok": False, "error": str(message)})


def _normalize_pagination(args: dict[str, Any]) -> tuple[int, int]:
    try:
        cursor = max(0, int(args.get("cursor", 0)))
        limit = int(args.get("limit", 25))
    except (TypeError, ValueError) as exc:
        raise ValueError("cursor and limit must be integers") from exc
    return cursor, min(max(limit, 1), _MAX_PAGE_SIZE)


def _paginated(scope: str, rows: list[dict[str, Any]], cursor: int, limit: int) -> dict[str, Any]:
    selected = rows[cursor : cursor + limit]
    next_cursor = cursor + len(selected)
    return {
        "ok": True,
        "scope": scope,
        "items": selected,
        "cursor": cursor,
        "next_cursor": next_cursor if next_cursor < len(rows) else None,
        "total": len(rows),
    }


def _decode_json_or_raw(value: Any) -> Any:
    if value is None:
        return None
    try:
        return json.loads(str(value))
    except (TypeError, ValueError, json.JSONDecodeError):
        return value


def _inspect_roles(key: str | None, cursor: int, limit: int) -> dict[str, Any]:
    from bot.services.authorization import role_catalog

    rows = role_catalog()
    if key:
        item = next((row for row in rows if row["role_key"] == key), None)
        if item is None:
            raise KeyError("unknown role")
        return {"ok": True, "scope": "roles", "item": item}
    return _paginated("roles", rows, cursor, limit)


def _inspect_permissions(key: str | None, cursor: int, limit: int) -> dict[str, Any]:
    from database.requests import list_permissions

    rows = list_permissions()
    if key:
        item = next((row for row in rows if row["permission_key"] == key), None)
        if item is None:
            raise KeyError("unknown permission")
        return {"ok": True, "scope": "permissions", "item": item}
    return _paginated("permissions", rows, cursor, limit)


def _page_state(
    page_key: str,
    locale: str | None = None,
    variant_key: str = "default",
) -> dict[str, Any] | None:
    row = get_page_variant(
        page_key, locale=locale, variant_key=variant_key, include_disabled=True,
    )
    if not row:
        return None
    return {
        "page_key": page_key,
        "locale": row.get("locale"),
        "variant_key": row.get("variant_key"),
        "is_enabled": bool(row["is_enabled"]),
        "text_default": row.get("text_default"),
        "text_custom": row.get("text_custom"),
        "text_sha256": hashlib.sha256((row.get("text_custom") if row.get("text_custom") is not None else row.get("text_default") or "").encode()).hexdigest(),
        "image_default": row.get("image_default"),
        "image_custom": row.get("image_custom"),
        "media_type_default": row.get("media_type_default"),
        "media_type_custom": row.get("media_type_custom"),
        "buttons_default": _decode_json_or_raw(row.get("buttons_default")),
        "buttons_custom": _decode_json_or_raw(row.get("buttons_custom")),
        "guard_names": _decode_json_or_raw(row.get("guard_names")),
        "hook_names": _decode_json_or_raw(row.get("hook_names")),
        "access_policy": _decode_json_or_raw(row.get("access_policy")),
    }


def _inspect_page(
    key: str | None,
    cursor: int,
    limit: int,
    *,
    locale: str | None,
    variant_key: str,
) -> dict[str, Any]:
    if key:
        item = _page_state(key, locale, variant_key)
        if item is None:
            raise KeyError(f"unknown page: {key}")
        from database.requests import get_language_inventory, list_page_variants
        return {"ok": True, "scope": "page", "item": item, "localization": get_language_inventory(),
                "variants": [{key: row[key] for key in ('locale', 'variant_key', 'is_enabled')}
                             for row in list_page_variants(key)]}
    rows = [
        _page_state(page_key, locale, variant_key)
        for page_key in sorted(get_page_keys())
    ]
    return _paginated("page", [row for row in rows if row is not None], cursor, limit)


def _inspect_settings(key: str | None, cursor: int, limit: int) -> dict[str, Any]:
    if key and key not in _CUSTOM_SETTING_KEY_SET:
        raise KeyError(f"setting is not customizable: {key}")
    rows = [{"key": item, "value": get_setting(item)} for item in CUSTOM_SETTING_KEYS]
    if key:
        return {"ok": True, "scope": "settings", "item": next(row for row in rows if row["key"] == key)}
    return _paginated("settings", rows, cursor, limit)


def _inspect_marketing(key: str | None, cursor: int, limit: int) -> dict[str, Any]:
    coupon_counts: dict[str, int] = {}
    for status in ("issued", "reserved", "redeemed", "expired", "canceled"):
        _, total = list_coupon_deliveries(status=status, limit=1)
        coupon_counts[status] = total
    lapsed = get_lapsed_campaign_stats()
    items = [
        {
            "key": "audience",
            "contract": get_broadcast_audience_contract(),
        },
        {
            "key": "coupons",
            "automatic_enabled": get_setting("auto_coupon_enabled", "0") == "1",
            "automatic_discount_percent": int(
                get_setting("auto_coupon_discount_percent", "10") or 10
            ),
            "automatic_lifetime_seconds": int(
                get_setting("auto_coupon_lifetime_seconds", "2592000") or 2592000
            ),
            "counts": coupon_counts,
        },
        {
            "key": "lapsed_access",
            "campaign": lapsed["campaign"],
            "delivery_counts": lapsed["deliveries"],
            "occurrence_counts": lapsed["occurrences"],
            "pending": int(lapsed["pending"]),
        },
        {
            "key": "referrals",
            "program_enabled": get_setting("referral_program_enabled", "0") == "1",
            "levels": list_referral_levels(),
        },
    ]
    if key:
        item = next((item for item in items if item["key"] == key), None)
        return {"ok": item is not None, "scope": "marketing", "item": item}
    return _paginated("marketing", items, cursor, limit)


def _inspect_extensions(cursor: int, limit: int) -> dict[str, Any]:
    from bot.utils.custom_extensions import get_custom_extensions_diagnostics

    diagnostics = get_custom_extensions_diagnostics()
    rows = [
        {
            "file": item.get("file"),
            "status": item.get("status"),
            "extension_id": item.get("extension_id"),
        }
        for item in diagnostics.get("files", [])
    ]
    payload = _paginated("extensions", rows, cursor, limit)
    payload.update(
        {
            "enabled": bool(diagnostics.get("enabled")),
            "directory_status": diagnostics.get("directory_status"),
            "restart_required": bool(diagnostics.get("restart_required")),
            "registry_totals": diagnostics.get("registry_totals", {}),
        }
    )
    return payload


def _inspect_catalog(
    key: str | None,
    cursor: int,
    limit: int,
    *,
    kind: str,
    execution: ExecutionContext,
) -> dict[str, Any]:
    """Expose catalog definitions and bounded JSON without account history."""
    from bot.services.catalog import (
        catalog_summary,
        get_catalog_group,
        get_catalog_group_by_key,
        get_catalog_offer_admin,
        get_catalog_offer_admin_by_key,
        get_catalog_product,
        get_catalog_product_by_key,
        list_catalog_admin,
    )

    normalized_kind = str(kind or "groups").strip().casefold()
    if normalized_kind not in {"groups", "products", "offers"}:
        raise ValueError("catalog kind must be groups, products, or offers")
    scope = "product_groups" if normalized_kind == "groups" else normalized_kind
    if key:
        numeric = int(key) if key.isdigit() else None
        getters = {
            "groups": (
                get_catalog_group,
                get_catalog_group_by_key,
            ),
            "products": (
                get_catalog_product,
                get_catalog_product_by_key,
            ),
            "offers": (
                get_catalog_offer_admin,
                get_catalog_offer_admin_by_key,
            ),
        }
        by_id, by_key = getters[normalized_kind]
        if normalized_kind == "offers":
            item = by_id(numeric, execution=execution) if numeric is not None else by_key(key, execution=execution)
        else:
            item = by_id(numeric) if numeric is not None else by_key(key)
        if item is None:
            raise KeyError(f"unknown catalog {normalized_kind[:-1]}: {key}")
        if normalized_kind == "offers":
            from bot.application.api import BusinessAPI
            item["stock"] = BusinessAPI(execution).offer_stock(item["id"]).model_dump()
        return {
            "ok": True,
            "scope": scope,
            "kind": normalized_kind,
            "item": item,
        }
    rows, total = list_catalog_admin(
        normalized_kind,
        execution=execution,
        include_archived=True,
        offset=cursor,
        limit=limit,
    )
    next_cursor = cursor + len(rows)
    return {
        "ok": True,
        "scope": scope,
        "kind": normalized_kind,
        "items": rows,
        "cursor": cursor,
        "next_cursor": next_cursor if next_cursor < total else None,
        "total": total,
        "summary": catalog_summary(),
    }


def _order_inspection_state(row: dict[str, Any]) -> dict[str, Any]:
    result = {
        key: row.get(key)
        for key in (
            "id",
            "public_order_id",
            "user_id",
            "quote_version", "version", "stock_status", "stock_expires_at",
            "original_amount_minor",
            "discount_amount_minor",
            "payable_amount_minor",
            "currency",
            "checkout_status",
            "payment_status",
            "fulfillment_status",
            "promo_code",
            "created_at",
            "updated_at",
        )
    }
    result["items"] = [{key: item.get(key) for key in (
        "id", "position", "offer_id", "offer_name_snapshot", "product_name_snapshot",
        "quantity", "quantity_mode", "stock_required", "unit_amount_minor", "original_amount_minor",
        "discount_amount_minor", "payable_amount_minor", "fulfillment_status",
        "pre_payment_form_revision_id", "form_session_id",
    )} for item in row["items"]]
    return result


def _inspect_orders(key: str | None, cursor: int, limit: int, *, execution: ExecutionContext) -> dict[str, Any]:
    from bot.services.orders import commerce_summary, get_order_admin, list_orders_admin

    if key:
        item = (
            get_order_admin(order_id=int(key), execution=execution)
            if key.isdigit()
            else get_order_admin(public_order_id=key, execution=execution)
        )
        if item is None:
            raise KeyError(f"unknown Order: {key}")
        return {"ok": True, "scope": "orders", "item": _order_inspection_state(item)}
    rows, total = list_orders_admin(offset=cursor, limit=limit, execution=execution)
    next_cursor = cursor + len(rows)
    return {
        "ok": True,
        "scope": "orders",
        "items": [_order_inspection_state(row) for row in rows],
        "cursor": cursor,
        "next_cursor": next_cursor if next_cursor < total else None,
        "total": total,
        "summary": commerce_summary(execution=execution),
        "read_only": True,
    }


def _access_inspection_state(row: dict[str, Any]) -> dict[str, Any]:
    return {
        key: row.get(key)
        for key in (
            "id",
            "grant_id",
            "user_id",
            "scope_key",
            "public_order_id",
            "starts_at",
            "expires_at",
            "remaining_uses",
            "state",
            "reference",
            "created_at",
            "updated_at",
        )
    }


def _inspect_accesses(key: str | None, cursor: int, limit: int, *, execution: ExecutionContext) -> dict[str, Any]:
    from bot.services.access import get_access_admin, list_accesses_admin

    if key:
        item = (
            get_access_admin(access_id=int(key), execution=execution)
            if key.isdigit()
            else get_access_admin(grant_id=key, execution=execution)
        )
        if item is None:
            raise KeyError(f"unknown AccessGrant: {key}")
        return {
            "ok": True,
            "scope": "accesses",
            "item": _access_inspection_state(item),
            "read_only": True,
        }
    rows, total = list_accesses_admin(offset=cursor, limit=limit, execution=execution)
    next_cursor = cursor + len(rows)
    return {
        "ok": True,
        "scope": "accesses",
        "items": [_access_inspection_state(row) for row in rows],
        "cursor": cursor,
        "next_cursor": next_cursor if next_cursor < total else None,
        "total": total,
        "read_only": True,
    }


def _quota_inspection_state(row: dict[str, Any]) -> dict[str, Any]:
    return {
        key: row.get(key)
        for key in (
            "id",
            "quota_id",
            "user_id",
            "resource_type",
            "resource_key",
            "feature_key",
            "quota_limit",
            "used",
            "remaining",
            "period",
            "reset_at",
            "expires_at",
            "source_access_grant_public_id",
            "public_order_id",
            "state",
            "created_at",
            "updated_at",
        )
    }


def _inspect_quotas(key: str | None, cursor: int, limit: int, *, execution: ExecutionContext) -> dict[str, Any]:
    from bot.services.access import get_quota_admin, list_quotas_admin

    if key:
        item = (
            get_quota_admin(quota_record_id=int(key), execution=execution)
            if key.isdigit()
            else get_quota_admin(quota_id=key, execution=execution)
        )
        if item is None:
            raise KeyError(f"unknown Quota: {key}")
        return {
            "ok": True,
            "scope": "quotas",
            "item": _quota_inspection_state(item),
            "read_only": True,
        }
    rows, total = list_quotas_admin(offset=cursor, limit=limit, execution=execution)
    next_cursor = cursor + len(rows)
    return {
        "ok": True,
        "scope": "quotas",
        "items": [_quota_inspection_state(row) for row in rows],
        "cursor": cursor,
        "next_cursor": next_cursor if next_cursor < total else None,
        "total": total,
        "read_only": True,
    }


def _payment_inspection_state(row: dict[str, Any]) -> dict[str, Any]:
    return {
        key: row.get(key)
        for key in (
            "id",
            "intent_id",
            "user_id",
            "public_order_id",
            "purpose",
            "attempt_number",
            "provider_id",
            "amount_minor",
            "currency",
            "charge_amount_minor",
            "charge_currency",
            "status",
            "provider_status",
            "provider_payment_id",
            "last_error_code",
            "created_at",
            "updated_at",
            "provider_confirmed_at",
            "finalized_at",
        )
    }


def _inspect_payments(
    key: str | None, cursor: int, limit: int, *, kind: str, execution: ExecutionContext,
) -> dict[str, Any]:
    normalized_kind = str(kind or "intents").strip().casefold()
    if normalized_kind == "providers":
        from bot.services.payment_providers import provider_diagnostics

        rows = provider_diagnostics()
        payload = _paginated("payments", rows, cursor, limit)
        payload.update({"kind": "providers", "read_only": True})
        return payload
    if normalized_kind != "intents":
        raise ValueError("payments kind must be intents or providers")
    from bot.services.payments import get_payment_intent_admin, list_payment_intents_admin

    if key:
        item = (
            get_payment_intent_admin(intent_id=int(key), execution=execution)
            if key.isdigit()
            else get_payment_intent_admin(public_intent_id=key, execution=execution)
        )
        if item is None:
            raise KeyError(f"unknown Payment Intent: {key}")
        return {
            "ok": True,
            "scope": "payments",
            "kind": "intents",
            "item": _payment_inspection_state(item),
            "read_only": True,
        }
    rows, total = list_payment_intents_admin(offset=cursor, limit=limit, execution=execution)
    next_cursor = cursor + len(rows)
    return {
        "ok": True,
        "scope": "payments",
        "kind": "intents",
        "items": [_payment_inspection_state(row) for row in rows],
        "cursor": cursor,
        "next_cursor": next_cursor if next_cursor < total else None,
        "total": total,
        "read_only": True,
    }


def _inspect_forms(key: str | None, cursor: int, limit: int) -> dict[str, Any]:
    """Expose definitions and revisions, never sessions or raw answers."""
    from bot.services.form_definitions import (
        get_form_definition,
        get_form_definition_by_key,
    )
    from database.requests import list_forms

    if key:
        definition = (
            get_form_definition(int(key))
            if key.isdigit()
            else get_form_definition_by_key(key)
        )
        if definition is None:
            raise KeyError(f"unknown form: {key}")
        return {"ok": True, "scope": "forms", "item": definition}
    rows, _ = list_forms(status="all", offset=cursor, limit=limit)
    items = [
        definition
        for row in rows
        if (definition := get_form_definition(int(row["id"]))) is not None
    ]
    total = list_forms(status="all", offset=0, limit=1)[1]
    next_cursor = cursor + len(items)
    return {
        "ok": True,
        "scope": "forms",
        "items": items,
        "cursor": cursor,
        "next_cursor": next_cursor if next_cursor < total else None,
        "total": total,
    }


def _inspect_workflows(key: str | None, cursor: int, limit: int) -> dict[str, Any]:
    """Expose definitions/revisions/steps, never runs or event payloads."""
    from bot.services.workflow_definitions import (
        get_workflow_definition,
        get_workflow_definition_by_key,
    )
    from database.requests import list_workflows

    if key:
        definition = (
            get_workflow_definition(int(key))
            if key.isdigit()
            else get_workflow_definition_by_key(key)
        )
        if definition is None:
            raise KeyError(f"unknown workflow: {key}")
        return {"ok": True, "scope": "workflows", "item": definition}
    rows, total = list_workflows(status="all", offset=cursor, limit=limit)
    items = [
        definition
        for row in rows
        if (definition := get_workflow_definition(int(row["id"]))) is not None
    ]
    next_cursor = cursor + len(items)
    return {
        "ok": True,
        "scope": "workflows",
        "items": items,
        "cursor": cursor,
        "next_cursor": next_cursor if next_cursor < total else None,
        "total": total,
    }


def _schedule_state(schedule: dict[str, Any]) -> dict[str, Any]:
    target = schedule.get("target_config") or {}
    target_summary = {
        field: target.get(field)
        for field in (
            "workflow_key",
            "job_type",
            "priority",
            "timeout_seconds",
            "max_attempts",
            "event_type",
        )
        if target.get(field) is not None
    }
    return {
        "id": int(schedule["id"]),
        "schedule_key": schedule["schedule_key"],
        "owner_type": schedule["owner_type"],
        "owner_id": schedule["owner_id"],
        "is_system": bool(schedule["is_system"]),
        "status": schedule["status"],
        "schedule_type": schedule["schedule_type"],
        "schedule_config": schedule.get("schedule_config") or {},
        "timezone": schedule["timezone"],
        "misfire_policy": schedule["misfire_policy"],
        "target_type": schedule["target_type"],
        "target": target_summary,
        "next_run_at": schedule.get("next_run_at"),
        "generation": int(schedule["generation"]),
    }


def _inspect_jobs(key: str | None, cursor: int, limit: int) -> dict[str, Any]:
    """Expose reusable definitions and aggregate runtime state, never job payloads."""
    from bot.services.background_jobs import job_runtime_overview
    from bot.services.schedules import (
        hydrate_schedule_definition,
        list_schedule_records,
    )
    from database.requests import (
        get_schedule_definition,
        get_schedule_definition_by_key,
    )

    if key:
        raw = (
            get_schedule_definition(int(key))
            if key.isdigit()
            else get_schedule_definition_by_key(key)
        )
        schedule = hydrate_schedule_definition(raw)
        if schedule is None or bool(schedule.get("is_ephemeral")):
            raise KeyError(f"unknown customizable schedule: {key}")
        return {"ok": True, "scope": "jobs", "item": _schedule_state(schedule)}
    schedules, total = list_schedule_records(
        status="all",
        include_ephemeral=False,
        offset=cursor,
        limit=limit,
    )
    overview = job_runtime_overview()
    next_cursor = cursor + len(schedules)
    return {
        "ok": True,
        "scope": "jobs",
        "items": [_schedule_state(item) for item in schedules],
        "cursor": cursor,
        "next_cursor": next_cursor if next_cursor < total else None,
        "total": total,
        "job_counts": overview.get("counts") or {},
        "stuck_jobs": int(overview.get("stuck") or 0),
        "due_schedules": int(overview.get("due_schedules") or 0),
        "worker": overview.get("worker") or {},
        "registered_types": overview.get("registered_types") or [],
    }


def inspect_customization(args: dict[str, Any], *, execution: ExecutionContext, web_context=None) -> str:
    """Inspect only the explicitly retained customization contracts."""
    try:
        actor_id = _require_administrator(execution)
        if not isinstance(args, dict):
            raise TypeError("arguments must be an object")
        scope = str(args.get("scope") or "overview").strip().casefold()
        if scope not in INSPECTION_SCOPES:
            raise ValueError(f"unsupported scope: {scope}")
        if scope.startswith("web."):
            require_permission(actor_id, "core.customization.manage")
            from web_tools.customization import inspect
            content = json.dumps({"ok": True, "scope": scope, "state": inspect(args, web_context)}, ensure_ascii=False)
            if len(content.encode()) > 128 * 1024:
                raise ValueError('web inspection exceeds 128 KiB; inspect a smaller section')
            return content
        permission = _INSPECTION_PERMISSIONS.get(scope)
        if permission is not None:
            require_permission(actor_id, permission)
        key_value = args.get("key")
        key = str(key_value).strip() if key_value is not None else None
        locale = str(args['locale']).strip() if 'locale' in args else None
        variant_key = str(args.get("variant_key") or "default").strip()
        payment_kind = str(args.get("kind") or "intents").strip().casefold()
        cursor, limit = _normalize_pagination(args)

        def can_inspect(scope_name: str) -> bool:
            required = _INSPECTION_PERMISSIONS.get(scope_name)
            return required is None or actor_has_permission(actor_id, required)

        def inspect_overview() -> dict[str, Any]:
            counts = {
                "pages": ("page", lambda: len(get_page_keys())),
                "settings": ("settings", lambda: len(CUSTOM_SETTING_KEYS)),
                "forms": ("forms", lambda: _inspect_forms(None, 0, 1)["total"]),
                "workflows": ("workflows", lambda: _inspect_workflows(None, 0, 1)["total"]),
                "schedules": ("jobs", lambda: _inspect_jobs(None, 0, 1)["total"]),
                "catalog": ("product_groups", lambda: _inspect_catalog(None, 0, 1, kind="groups", execution=execution)["summary"]),
                "orders": ("orders", lambda: _inspect_orders(None, 0, 1, execution=execution)["total"]),
                "payments": ("payments", lambda: _inspect_payments(None, 0, 1, kind="intents", execution=execution)["total"]),
                "accesses": ("accesses", lambda: _inspect_accesses(None, 0, 1, execution=execution)["total"]),
                "quotas": ("quotas", lambda: _inspect_quotas(None, 0, 1, execution=execution)["total"]),
                "marketing": ("marketing", lambda: _inspect_marketing(None, 0, 1)["total"]),
                "roles": ("roles", lambda: _inspect_roles(None, 0, 1)["total"]),
                "permissions": ("permissions", lambda: _inspect_permissions(None, 0, 1)["total"]),
            }
            return {
                "ok": True,
                "scope": "overview",
                "counts": {
                    name: count()
                    for name, (required_scope, count) in counts.items()
                    if can_inspect(required_scope)
                },
                "available_scopes": sorted(name for name in INSPECTION_SCOPES if can_inspect(name)),
                "apply_operations": [
                    "web.project.create", "web.mini_app.set", "web.file.write", "web.file.delete",
                    "web.files.update", "web.asset.write", "web.backend.prepare", "web.build", "web.publish", "web.rollback",
                    "page.create",
                    "page.flow.update",
                    "route.upsert",
                    "page.update",
                    "setting.set",
                    "roles.custom.save",
                    "roles.assign",
                    "extensions.loader.set",
                    "catalog.group.create",
                    "catalog.group.update",
                    "catalog.group.archive",
                    "catalog.product.create_with_offer",
                    "catalog.product.update",
                    "catalog.product.archive",
                    "catalog.offer.create",
                    "catalog.offer.update",
                    "catalog.offer.archive",
                    "catalog.stock.update",
                    "catalog.stock.allocate",
                    "form.create",
                    "form.revision.create",
                    "form.revision.update",
                    "form.field.upsert",
                    "form.field.delete",
                    "form.publish",
                    "form.status",
                    "workflow.create",
                    "workflow.revision.create",
                    "workflow.revision.update",
                    "workflow.step.upsert",
                    "workflow.step.delete",
                    "workflow.publish",
                    "workflow.status",
                    "schedule.create",
                    "schedule.update",
                    "schedule.status",
                ],
            }

        handlers: dict[str, Callable[[], dict[str, Any]]] = {
            "page": lambda: _inspect_page(
                key,
                cursor,
                limit,
                locale=locale,
                variant_key=variant_key,
            ),
            "settings": lambda: _inspect_settings(key, cursor, limit),
            "extensions": lambda: _inspect_extensions(cursor, limit),
            "forms": lambda: _inspect_forms(key, cursor, limit),
            "workflows": lambda: _inspect_workflows(key, cursor, limit),
            "jobs": lambda: _inspect_jobs(key, cursor, limit),
            "product_groups": lambda: _inspect_catalog(key, cursor, limit, kind="groups", execution=execution),
            "products": lambda: _inspect_catalog(key, cursor, limit, kind="products", execution=execution),
            "offers": lambda: _inspect_catalog(key, cursor, limit, kind="offers", execution=execution),
            "orders": lambda: _inspect_orders(key, cursor, limit, execution=execution),
            "payments": lambda: _inspect_payments(
                key, cursor, limit, kind=payment_kind, execution=execution
            ),
            "accesses": lambda: _inspect_accesses(key, cursor, limit, execution=execution),
            "quotas": lambda: _inspect_quotas(key, cursor, limit, execution=execution),
            "marketing": lambda: _inspect_marketing(key, cursor, limit),
            "roles": lambda: _inspect_roles(key, cursor, limit),
            "permissions": lambda: _inspect_permissions(key, cursor, limit),
            "overview": inspect_overview,
        }
        return _json_result(handlers[scope]())
    except Exception as exc:
        return _error(str(exc))


def _changed(operation: str, backup_path: str, state: Any) -> str:
    return _json_result(
        {
            "ok": True,
            "changed": True,
            "operation": operation,
            "backup_path": backup_path,
            "state": state,
        }
    )


def _unchanged(operation: str, state: Any) -> str:
    return _json_result(
        {"ok": True, "changed": False, "operation": operation, "state": state}
    )


def _apply_page(args: dict[str, Any], *, execution: ExecutionContext) -> str:
    page_key = str(args.get("page_key") or "").strip()
    patch = args.get("patch")
    if not page_key or not isinstance(patch, dict):
        raise ValueError("page_key and patch are required")
    locale = str(args['locale']).strip() if 'locale' in args else None
    variant_key = str(args.get("variant_key") or "default").strip()
    before = _page_state(page_key, locale, variant_key)
    if before is None and get_page(page_key) is not None:
        before = {"page_key": page_key, "locale": locale, "variant_key": variant_key}
    if before is None:
        raise KeyError(f"unknown page: {page_key}")
    if locale is None:
        locale, variant_key = before['locale'], before['variant_key']
    backup_path = create_bot_database_backup()
    apply_page_custom_patch(
        page_key,
        patch,
        locale=locale,
        variant_key=variant_key,
    )
    return _changed(
        "page.update",
        backup_path,
        _page_state(page_key, locale, variant_key),
    )


def _apply_page_create(args: dict[str, Any], *, execution: ExecutionContext) -> str:
    from database.requests import create_custom_page

    page_key = args.get("page_key")
    spec = args.get("spec", {})
    allowed = {"text", "image", "media_type", "buttons", "access_policy", "locale", "variant_key"}
    if not isinstance(spec, dict) or set(spec) - allowed:
        raise ValueError("unsupported custom page specification")
    if not isinstance(page_key, str) or get_page(page_key) is not None:
        raise ValueError("page.create requires a new custom page key")
    backup_path = create_bot_database_backup()
    create_custom_page(page_key, **spec)
    return _changed("page.create", backup_path, _page_state(
        page_key, spec.get("locale"), spec.get("variant_key", "default"),
    ))


def _page_flow_patch(args: dict[str, Any]) -> dict[str, Any]:
    from database.db_page_flow import normalize_registry_names
    from database.page_access import normalize_access_policy

    patch = args.get("patch")
    if not isinstance(patch, dict) or not patch or set(patch) - {"guard_names", "hook_names", "access_policy"}:
        raise ValueError("page flow patch requires supported fields")
    result = {}
    for key, value in patch.items():
        if key == "access_policy":
            result[key] = normalize_access_policy(value)
        else:
            if not isinstance(value, list) or any(not isinstance(item, str) or not item.strip() for item in value):
                raise TypeError(f"{key} must contain registered names")
            result[key] = json.loads(normalize_registry_names(value))
    return result


def _apply_page_flow(args: dict[str, Any], *, execution: ExecutionContext) -> str:
    from database.requests import update_page_flow

    page_key = args.get("page_key")
    if not isinstance(page_key, str) or get_page(page_key) is None:
        raise KeyError("unknown page")
    patch = _page_flow_patch(args)
    backup_path = create_bot_database_backup()
    update_page_flow(page_key, **patch)
    return _changed("page.flow.update", backup_path, _page_state(page_key))


def _apply_route(args: dict[str, Any], *, execution: ExecutionContext) -> str:
    from bot.utils.page_routes import is_page_route_key
    from database.requests import get_page_route, upsert_page_route

    route_key, page_key = args.get("route_key"), args.get("page_key")
    if not is_page_route_key(route_key) or not isinstance(page_key, str) or get_page(page_key) is None:
        raise ValueError("an existing page and valid route key are required")
    enabled = args.get("is_enabled", True)
    if not isinstance(enabled, bool):
        raise TypeError("is_enabled must be bool")
    flow = _page_flow_patch({"patch": {
        "guard_names": args.get("guard_names", []), "hook_names": args.get("hook_names", []),
    }})
    backup_path = create_bot_database_backup()
    upsert_page_route(route_key, page_key, is_enabled=enabled, **flow)
    return _changed("route.upsert", backup_path, get_page_route(route_key))




def _normalize_setting_value(key: str, value: Any) -> str:
    if key == "admin_landing_pages":
        from bot.utils.admin_navigation import normalize_admin_landing_pages

        return json.dumps(normalize_admin_landing_pages(value), ensure_ascii=False, separators=(",", ":"))
    if key in {
        "custom_extensions_enabled",
        "catalog_enabled",
        "catalog_manual_fulfillment",
        "update_notifications_enabled",
    }:
        if not isinstance(value, bool):
            raise TypeError(f"{key} must be bool")
        return "1" if value else "0"
    normalized = str(value or "").strip()
    if key.startswith("event_reaction."):
        from bot.services.domain_events import validate_event_reaction_selection

        return validate_event_reaction_selection(key.removeprefix("event_reaction."), normalized)
    if key == "commerce_price_calculator":
        from bot.extensions.pricing import PRICE_CALCULATORS

        if normalized != "core" and (
            not normalized.startswith("extension:") or normalized.removeprefix("extension:") not in PRICE_CALCULATORS
        ):
            raise ValueError("select core or extension:<registered_extension_id>")
        return normalized
    if key == "base_currency":
        from bot.services.catalog import normalize_currency

        if not normalized:
            raise ValueError("base_currency must not be empty")
        return normalize_currency(normalized)
    if key == "default_locale":
        from bot.services.locale import normalize_locale

        locale = normalize_locale(normalized)
        if locale is None:
            raise ValueError("invalid default locale")
        return locale
    if key == "default_timezone":
        from bot.services.locale import normalize_iana_timezone

        timezone = normalize_iana_timezone(normalized)
        if timezone is None:
            raise ValueError("invalid default timezone")
        return timezone
    if key == "telegram_link_domain" and normalized not in {"t.me", "telegram.me"}:
        raise ValueError("telegram_link_domain must be t.me or telegram.me")
    if key == "support_claim_cleanup_mode" and normalized not in {"neutralize", "delete"}:
        raise ValueError("unsupported support cleanup mode")
    integer_ranges = {
        "stock_reservation_seconds": (300, 86400),
        "access_expiry_reminder_seconds": (0, 31_536_000),
        "access_lifecycle_batch_size": (1, 500),
        "scheduler_batch_size": (1, 500),
        "tmp_retention_days": (1, 365),
        "worker_claim_lease_seconds": (30, 3600),
        "worker_concurrency": (1, 32),
        "worker_event_batch_size": (1, 500),
        "worker_heartbeat_seconds": (1, 1800),
        "worker_poll_interval_seconds": (1, 60),
        "scheduler_catch_up_limit": (1, 100),
        "worker_shutdown_grace_seconds": (1, 300),
        "worker_workflow_batch_size": (1, 500),
    }
    if key in integer_ranges:
        number = normalize_integer(value, field=key)
        minimum, maximum = integer_ranges[key]
        if not minimum <= number <= maximum:
            raise ValueError(f"{key} must be between {minimum} and {maximum}")
        if key == "worker_heartbeat_seconds":
            lease = int(get_setting("worker_claim_lease_seconds", "120") or 120)
            if number > max(1, lease // 2):
                raise ValueError("worker heartbeat must not exceed half of the claim lease")
        if key == "worker_claim_lease_seconds":
            heartbeat = int(get_setting("worker_heartbeat_seconds", "10") or 10)
            if heartbeat > max(1, number // 2):
                raise ValueError("worker claim lease must be at least twice the heartbeat")
        return str(number)
    return normalized


def _apply_setting(args: dict[str, Any], *, execution: ExecutionContext) -> str:
    key = str(args.get("key") or "").strip()
    if key not in _CUSTOM_SETTING_KEY_SET or "value" not in args:
        raise ValueError("a supported setting key and value are required")
    if key == "stock_reservation_seconds":
        from bot.application.api import BusinessAPI
        backup_path = create_bot_database_backup()
        item = BusinessAPI(execution).update_stock_policy(reservation_seconds=args["value"], expected_seconds=args.get("expected_seconds"))
        return _changed("setting.set", backup_path, item.model_dump())
    normalized = _normalize_setting_value(key, args.get("value"))
    if key == "catalog_manual_fulfillment":
        from bot.services.authorization import require_permission
        require_permission(execution.require_actor(), "core.catalog.manage")
    before = get_setting(key)
    enable_manual = key == "catalog_manual_fulfillment" and normalized == "1"
    if before == normalized:
        if not enable_manual:
            return _unchanged("setting.set", {"key": key, "value": before})
        from bot.services.fulfillment_templates import shop_manual_workflow
        workflow = shop_manual_workflow(require_owned=True)
        if workflow and workflow["status"] == "active" and workflow["active_revision_id"]:
            return _unchanged("setting.set", {"key": key, "value": before})
    backup_path = create_bot_database_backup()
    if enable_manual:
        from bot.services.fulfillment_templates import ensure_shop_manual_workflow
        ensure_shop_manual_workflow(execution=execution)
    set_setting(key, normalized)
    return _changed("setting.set", backup_path, {"key": key, "value": get_setting(key)})


def _catalog_spec(args: dict[str, Any]) -> dict[str, Any]:
    spec = args.get("spec")
    if not isinstance(spec, dict):
        raise ValueError("spec must be an object")
    return dict(spec)


def _apply_catalog_group_create(args: dict[str, Any], *, execution: ExecutionContext) -> str:
    from bot.services.catalog import create_product_group

    backup_path = create_bot_database_backup()
    item = create_product_group(_catalog_spec(args), execution=execution)
    return _changed("catalog.group.create", backup_path, item)


def _apply_catalog_group_update(args: dict[str, Any], *, execution: ExecutionContext) -> str:
    from bot.services.catalog import update_product_group_definition

    group_id = normalize_integer(args.get("group_id"), field="group_id")
    backup_path = create_bot_database_backup()
    item = update_product_group_definition(
        group_id,
        _catalog_spec(args),
        expected_version=(
            normalize_integer(args["expected_version"], field="expected_version")
            if args.get("expected_version") is not None
            else None
        ),
        execution=execution,
    )
    return _changed("catalog.group.update", backup_path, item)


def _apply_catalog_group_archive(args: dict[str, Any], *, execution: ExecutionContext) -> str:
    from bot.services.catalog import set_product_group_archived

    if not isinstance(args.get("archived"), bool):
        raise TypeError("archived must be bool")
    backup_path = create_bot_database_backup()
    item = set_product_group_archived(
        normalize_integer(args.get("group_id"), field="group_id"),
        args["archived"],
        expected_version=(
            normalize_integer(args["expected_version"], field="expected_version")
            if args.get("expected_version") is not None
            else None
        ),
        execution=execution,
    )
    return _changed("catalog.group.archive", backup_path, item)


def _apply_catalog_product_create_with_offer(args: dict[str, Any], *, execution: ExecutionContext) -> str:
    from bot.services.catalog import create_product_with_default_offer

    spec = _catalog_spec(args)
    allowed = {
        "group_id",
        "name",
        "price_minor",
        "currency",
        "product_key",
        "offer_key",
        "offer_name",
        "short_description",
        "full_description",
    }
    unknown = sorted(set(spec) - allowed)
    if unknown:
        raise ValueError(f"unsupported quick-create fields: {unknown}")
    backup_path = create_bot_database_backup()
    product, offer = create_product_with_default_offer(execution=execution, **spec)
    return _changed(
        "catalog.product.create_with_offer",
        backup_path,
        {"product": product, "offer": offer},
    )


def _apply_catalog_product_update(args: dict[str, Any], *, execution: ExecutionContext) -> str:
    from bot.services.catalog import update_product_definition

    backup_path = create_bot_database_backup()
    item = update_product_definition(
        normalize_integer(args.get("product_id"), field="product_id"),
        _catalog_spec(args),
        expected_version=(
            normalize_integer(args["expected_version"], field="expected_version")
            if args.get("expected_version") is not None
            else None
        ),
        execution=execution,
    )
    return _changed("catalog.product.update", backup_path, item)


def _apply_catalog_product_archive(args: dict[str, Any], *, execution: ExecutionContext) -> str:
    from bot.services.catalog import set_product_archived

    if not isinstance(args.get("archived"), bool):
        raise TypeError("archived must be bool")
    backup_path = create_bot_database_backup()
    item = set_product_archived(
        normalize_integer(args.get("product_id"), field="product_id"),
        args["archived"],
        expected_version=(
            normalize_integer(args["expected_version"], field="expected_version")
            if args.get("expected_version") is not None
            else None
        ),
        execution=execution,
    )
    return _changed("catalog.product.archive", backup_path, item)


def _apply_catalog_offer_create(args: dict[str, Any], *, execution: ExecutionContext) -> str:
    from bot.services.catalog import create_offer

    backup_path = create_bot_database_backup()
    item = create_offer(_catalog_spec(args), execution=execution)
    return _changed("catalog.offer.create", backup_path, item)


def _apply_catalog_offer_update(args: dict[str, Any], *, execution: ExecutionContext) -> str:
    from bot.services.catalog import update_offer_definition

    backup_path = create_bot_database_backup()
    item = update_offer_definition(
        normalize_integer(args.get("offer_id"), field="offer_id"),
        _catalog_spec(args),
        expected_version=(
            normalize_integer(args["expected_version"], field="expected_version")
            if args.get("expected_version") is not None
            else None
        ),
        execution=execution,
    )
    return _changed("catalog.offer.update", backup_path, item)


def _apply_catalog_stock(args: dict[str, Any], *, execution: ExecutionContext) -> str:
    from bot.application.api import BusinessAPI
    operation = args["operation"]
    fields = {"operation", "offer_id", "enabled", "on_hand", "expected_version", "reason", "idempotency_key"} if operation == "catalog.stock.update" else {"operation", "public_order_id", "expected_version"}
    if set(args) != fields:
        raise ValueError("stock operation requires exactly its published fields")
    backup_path = create_bot_database_backup()
    api = BusinessAPI(execution)
    if operation == "catalog.stock.update":
        result = api.update_offer_stock(**{key: value for key, value in args.items() if key != "operation"})
    else:
        result = api.allocate_order_stock(args["public_order_id"], expected_version=args["expected_version"])
    return _changed(operation, backup_path, result.model_dump())


def _apply_catalog_offer_archive(args: dict[str, Any], *, execution: ExecutionContext) -> str:
    from bot.services.catalog import set_offer_archived

    if not isinstance(args.get("archived"), bool):
        raise TypeError("archived must be bool")
    backup_path = create_bot_database_backup()
    item = set_offer_archived(
        normalize_integer(args.get("offer_id"), field="offer_id"),
        args["archived"],
        expected_version=(
            normalize_integer(args["expected_version"], field="expected_version")
            if args.get("expected_version") is not None
            else None
        ),
        execution=execution,
    )
    return _changed("catalog.offer.archive", backup_path, item)


def _form_state(form_id: int) -> dict[str, Any]:
    from bot.services.form_definitions import get_form_definition

    state = get_form_definition(int(form_id))
    if state is None:
        raise KeyError("unknown form")
    return state


def _apply_form_create(args: dict[str, Any], *, execution: ExecutionContext) -> str:
    from bot.services.form_definitions import create_form

    backup_path = create_bot_database_backup()
    form, _revision = create_form(
        form_key=args.get("form_key"),
        title=args.get("title"),
        audience=args.get("audience", "user"),
        description=args.get("description"),
        completion_text=args.get("completion_text"),
        completion_page_key=args.get("completion_page_key"),
        notify_admins=args.get("notify_admins", False),
        owner_type="core",
        owner_id="core.forms",
        execution=execution,
    )
    return _changed("form.create", backup_path, _form_state(int(form["id"])))


def _apply_form_revision_create(args: dict[str, Any], *, execution: ExecutionContext) -> str:
    from bot.services.form_definitions import create_form_revision

    form_id = int(args.get("form_id"))
    backup_path = create_bot_database_backup()
    create_form_revision(
        form_id,
        source_revision_id=(
            int(args["source_revision_id"])
            if args.get("source_revision_id") is not None
            else None
        ),
        execution=execution,
    )
    return _changed("form.revision.create", backup_path, _form_state(form_id))


def _apply_form_revision_update(args: dict[str, Any], *, execution: ExecutionContext) -> str:
    from bot.services.form_definitions import update_form_revision
    from database.requests import get_form_revision

    revision_id = int(args.get("revision_id"))
    patch = args.get("patch")
    if not isinstance(patch, dict):
        raise ValueError("patch must be an object")
    revision = get_form_revision(revision_id)
    if revision is None:
        raise KeyError("unknown form revision")
    backup_path = create_bot_database_backup()
    update_form_revision(revision_id, patch, execution=execution)
    return _changed(
        "form.revision.update",
        backup_path,
        _form_state(int(revision["form_id"])),
    )


def _apply_form_field_upsert(args: dict[str, Any], *, execution: ExecutionContext) -> str:
    from bot.services.form_definitions import save_form_field
    from database.requests import get_form_revision

    revision_id = int(args.get("revision_id"))
    spec = args.get("field")
    if not isinstance(spec, dict):
        raise ValueError("field must be an object")
    revision = get_form_revision(revision_id)
    if revision is None:
        raise KeyError("unknown form revision")
    backup_path = create_bot_database_backup()
    save_form_field(
        revision_id,
        spec,
        field_id=(int(args["field_id"]) if args.get("field_id") is not None else None),
        execution=execution,
    )
    return _changed(
        "form.field.upsert",
        backup_path,
        _form_state(int(revision["form_id"])),
    )


def _apply_form_field_delete(args: dict[str, Any], *, execution: ExecutionContext) -> str:
    from bot.services.form_definitions import delete_form_field
    from database.requests import get_form_field

    field_id = int(args.get("field_id"))
    field = get_form_field(field_id)
    if field is None:
        raise KeyError("unknown form field")
    backup_path = create_bot_database_backup()
    delete_form_field(field_id, execution=execution)
    return _changed(
        "form.field.delete",
        backup_path,
        _form_state(int(field["form_id"])),
    )


def _apply_form_publish(args: dict[str, Any], *, execution: ExecutionContext) -> str:
    from bot.services.form_definitions import publish_form_revision
    from database.requests import get_form_revision

    revision_id = int(args.get("revision_id"))
    revision = get_form_revision(revision_id)
    if revision is None:
        raise KeyError("unknown form revision")
    backup_path = create_bot_database_backup()
    publish_form_revision(revision_id, execution=execution)
    return _changed(
        "form.publish", backup_path, _form_state(int(revision["form_id"]))
    )


def _apply_form_status(args: dict[str, Any], *, execution: ExecutionContext) -> str:
    from bot.services.form_definitions import change_form_status

    form_id = int(args.get("form_id"))
    status = str(args.get("status") or "").strip().casefold()
    backup_path = create_bot_database_backup()
    change_form_status(form_id, status, execution=execution)
    return _changed("form.status", backup_path, _form_state(form_id))


def _workflow_state(workflow_id: int) -> dict[str, Any]:
    from bot.services.workflow_definitions import get_workflow_definition

    state = get_workflow_definition(int(workflow_id))
    if state is None:
        raise KeyError("unknown workflow")
    return state


def _apply_workflow_create(args: dict[str, Any], *, execution: ExecutionContext) -> str:
    from bot.services.workflow_definitions import create_workflow

    backup_path = create_bot_database_backup()
    workflow, _ = create_workflow(
        workflow_key=args.get("workflow_key"),
        title=args.get("title"),
        audience=args.get("audience", "user"),
        description=args.get("description"),
        trigger_type=args.get("trigger_type", "manual"),
        trigger_config=args.get("trigger_config"),
        owner_type="core",
        owner_id="core.workflows",
        execution=execution,
    )
    return _changed(
        "workflow.create", backup_path, _workflow_state(int(workflow["id"]))
    )


def _apply_workflow_revision_create(args: dict[str, Any], *, execution: ExecutionContext) -> str:
    from bot.services.workflow_definitions import create_workflow_revision

    workflow_id = int(args.get("workflow_id"))
    backup_path = create_bot_database_backup()
    create_workflow_revision(
        workflow_id,
        source_revision_id=(
            int(args["source_revision_id"])
            if args.get("source_revision_id") is not None
            else None
        ),
        execution=execution,
    )
    return _changed(
        "workflow.revision.create", backup_path, _workflow_state(workflow_id)
    )


def _apply_workflow_revision_update(args: dict[str, Any], *, execution: ExecutionContext) -> str:
    from bot.services.workflow_definitions import update_workflow_revision
    from database.requests import get_workflow_revision

    revision_id = int(args.get("revision_id"))
    patch = args.get("patch")
    if not isinstance(patch, dict):
        raise ValueError("patch must be an object")
    revision = get_workflow_revision(revision_id)
    if revision is None:
        raise KeyError("unknown workflow revision")
    backup_path = create_bot_database_backup()
    update_workflow_revision(revision_id, patch, execution=execution)
    return _changed(
        "workflow.revision.update",
        backup_path,
        _workflow_state(int(revision["workflow_id"])),
    )


def _apply_workflow_step_upsert(args: dict[str, Any], *, execution: ExecutionContext) -> str:
    from bot.services.workflow_definitions import save_workflow_step
    from database.requests import get_workflow_revision

    revision_id = int(args.get("revision_id"))
    spec = args.get("step")
    if not isinstance(spec, dict):
        raise ValueError("step must be an object")
    revision = get_workflow_revision(revision_id)
    if revision is None:
        raise KeyError("unknown workflow revision")
    backup_path = create_bot_database_backup()
    save_workflow_step(
        revision_id,
        spec,
        step_id=(int(args["step_id"]) if args.get("step_id") is not None else None),
        execution=execution,
    )
    return _changed(
        "workflow.step.upsert",
        backup_path,
        _workflow_state(int(revision["workflow_id"])),
    )


def _apply_workflow_step_delete(args: dict[str, Any], *, execution: ExecutionContext) -> str:
    from bot.services.workflow_definitions import delete_workflow_step
    from database.requests import get_workflow_step

    step_id = int(args.get("step_id"))
    step = get_workflow_step(step_id)
    if step is None:
        raise KeyError("unknown workflow step")
    backup_path = create_bot_database_backup()
    delete_workflow_step(step_id, execution=execution)
    return _changed(
        "workflow.step.delete",
        backup_path,
        _workflow_state(int(step["workflow_id"])),
    )


def _apply_workflow_publish(args: dict[str, Any], *, execution: ExecutionContext) -> str:
    from bot.services.workflow_definitions import publish_workflow_revision
    from database.requests import get_workflow_revision

    revision_id = int(args.get("revision_id"))
    revision = get_workflow_revision(revision_id)
    if revision is None:
        raise KeyError("unknown workflow revision")
    backup_path = create_bot_database_backup()
    publish_workflow_revision(revision_id, execution=execution)
    return _changed(
        "workflow.publish",
        backup_path,
        _workflow_state(int(revision["workflow_id"])),
    )


def _apply_workflow_status(args: dict[str, Any], *, execution: ExecutionContext) -> str:
    from bot.services.workflow_definitions import change_workflow_status

    workflow_id = int(args.get("workflow_id"))
    status = str(args.get("status") or "").strip().casefold()
    backup_path = create_bot_database_backup()
    change_workflow_status(workflow_id, status, execution=execution)
    return _changed(
        "workflow.status", backup_path, _workflow_state(workflow_id)
    )


def _schedule_definition_state(schedule_id: int) -> dict[str, Any]:
    from bot.services.schedules import get_schedule_detail

    state = get_schedule_detail(int(schedule_id))
    if state is None or bool(state.get("is_ephemeral")):
        raise KeyError("unknown customizable schedule")
    return _schedule_state(state)


def _apply_schedule_create(args: dict[str, Any], *, execution: ExecutionContext) -> str:
    from bot.services.schedules import create_schedule_definition

    backup_path = create_bot_database_backup()
    schedule, _ = create_schedule_definition(
        schedule_key=args.get("schedule_key"),
        schedule_type=args.get("schedule_type"),
        schedule_config=args.get("schedule_config") or {},
        timezone_name=args.get("timezone", "UTC"),
        misfire_policy=args.get("misfire_policy", "coalesce"),
        target_type=args.get("target_type"),
        target_config=args.get("target_config") or {},
        owner_type="core",
        owner_id="core.scheduler",
        status=args.get("status", "active"),
        execution=execution,
    )
    return _changed(
        "schedule.create",
        backup_path,
        _schedule_definition_state(int(schedule["id"])),
    )


def _apply_schedule_update(args: dict[str, Any], *, execution: ExecutionContext) -> str:
    from bot.services.schedules import update_schedule_definition

    schedule_id = int(args.get("schedule_id"))
    current = _schedule_definition_state(schedule_id)
    if current["is_system"]:
        raise ValueError("system schedules are not editable through Customizer")
    patch = args.get("patch")
    if not isinstance(patch, dict):
        raise ValueError("patch must be an object")
    backup_path = create_bot_database_backup()
    update_schedule_definition(schedule_id, patch, execution=execution)
    return _changed(
        "schedule.update", backup_path, _schedule_definition_state(schedule_id)
    )


def _apply_schedule_status(args: dict[str, Any], *, execution: ExecutionContext) -> str:
    from bot.services.schedules import set_schedule_status

    schedule_id = int(args.get("schedule_id"))
    status = str(args.get("status") or "").strip().casefold()
    backup_path = create_bot_database_backup()
    set_schedule_status(schedule_id, status, execution=execution)
    return _changed(
        "schedule.status", backup_path, _schedule_definition_state(schedule_id)
    )


def _apply_custom_role(args: dict[str, Any], *, execution: ExecutionContext) -> str:
    from bot.services.authorization import save_custom_role
    from database.requests import get_role, get_role_permission_keys

    if set(args) - {"operation", "role_key", "display_name", "description", "permission_keys"}:
        raise ValueError("custom role arguments contain unknown fields")
    before = get_role(args.get("role_key"))
    if before is not None:
        before["permission_keys"] = get_role_permission_keys(before["role_key"])
    backup_path = create_bot_database_backup()
    role = save_custom_role(
        execution=execution, role_key=args.get("role_key"),
        display_name=args.get("display_name"), permission_keys=args.get("permission_keys"),
        description=args.get("description", ""),
    )
    if before is not None and all(
        before[key] == role[key] for key in ("role_key", "display_name", "description", "permission_keys")
    ):
        return _unchanged("roles.custom.save", role)
    return _changed("roles.custom.save", backup_path, role)


def _apply_role_assignment(args: dict[str, Any], *, execution: ExecutionContext) -> str:
    from bot.services.authorization import set_role

    if set(args) - {"operation", "target_actor_id", "role_key", "assigned"}:
        raise ValueError("role assignment arguments contain unknown fields")
    if type(args.get("assigned")) is not bool:
        raise ValueError("assigned must be bool")
    backup_path = create_bot_database_backup()
    result = set_role(
        execution=execution, target_actor_id=args.get("target_actor_id"),
        role_key=args.get("role_key"), assigned=args["assigned"],
    )
    state = {"target_actor_id": args["target_actor_id"], "role_key": result.role_key, "assigned": result.assigned}
    if not result.changed:
        return _unchanged("roles.assign", state)
    return _changed("roles.assign", backup_path, state)


def apply_customization(args: dict[str, Any], *, execution: ExecutionContext, web_context=None) -> str:
    """Apply one allowlisted customization operation with a database backup."""
    try:
        actor_id = _require_administrator(execution)
        if not isinstance(args, dict):
            raise TypeError("arguments must be an object")
        operation = str(args.get("operation") or "").strip()
        if operation.startswith("web."):
            require_permission(actor_id, "core.customization.manage")
            from web_tools.customization import apply
            return json.dumps({"ok": True, "operation": operation,
                               "state": apply(args, execution, web_context)}, ensure_ascii=False)
        handlers: dict[str, Callable[[], str]] = {
            "page.create": lambda: _apply_page_create(args, execution=execution),
            "page.flow.update": lambda: _apply_page_flow(args, execution=execution),
            "route.upsert": lambda: _apply_route(args, execution=execution),
            "page.update": lambda: _apply_page(args, execution=execution),
            "setting.set": lambda: _apply_setting(args, execution=execution),
            "roles.custom.save": lambda: _apply_custom_role(args, execution=execution),
            "roles.assign": lambda: _apply_role_assignment(args, execution=execution),
            "extensions.loader.set": lambda: _apply_setting(
                {"key": "custom_extensions_enabled", "value": args.get("enabled")}, execution=execution
            ),
            "catalog.group.create": lambda: _apply_catalog_group_create(args, execution=execution),
            "catalog.group.update": lambda: _apply_catalog_group_update(args, execution=execution),
            "catalog.group.archive": lambda: _apply_catalog_group_archive(args, execution=execution),
            "catalog.product.create_with_offer": lambda: _apply_catalog_product_create_with_offer(args, execution=execution),
            "catalog.product.update": lambda: _apply_catalog_product_update(args, execution=execution),
            "catalog.product.archive": lambda: _apply_catalog_product_archive(args, execution=execution),
            "catalog.offer.create": lambda: _apply_catalog_offer_create(args, execution=execution),
            "catalog.offer.update": lambda: _apply_catalog_offer_update(args, execution=execution),
            "catalog.stock.update": lambda: _apply_catalog_stock(args, execution=execution),
            "catalog.stock.allocate": lambda: _apply_catalog_stock(args, execution=execution),
            "catalog.offer.archive": lambda: _apply_catalog_offer_archive(args, execution=execution),
            "form.create": lambda: _apply_form_create(args, execution=execution),
            "form.revision.create": lambda: _apply_form_revision_create(args, execution=execution),
            "form.revision.update": lambda: _apply_form_revision_update(args, execution=execution),
            "form.field.upsert": lambda: _apply_form_field_upsert(args, execution=execution),
            "form.field.delete": lambda: _apply_form_field_delete(args, execution=execution),
            "form.publish": lambda: _apply_form_publish(args, execution=execution),
            "form.status": lambda: _apply_form_status(args, execution=execution),
            "workflow.create": lambda: _apply_workflow_create(args, execution=execution),
            "workflow.revision.create": lambda: _apply_workflow_revision_create(args, execution=execution),
            "workflow.revision.update": lambda: _apply_workflow_revision_update(args, execution=execution),
            "workflow.step.upsert": lambda: _apply_workflow_step_upsert(args, execution=execution),
            "workflow.step.delete": lambda: _apply_workflow_step_delete(args, execution=execution),
            "workflow.publish": lambda: _apply_workflow_publish(args, execution=execution),
            "workflow.status": lambda: _apply_workflow_status(args, execution=execution),
            "schedule.create": lambda: _apply_schedule_create(args, execution=execution),
            "schedule.update": lambda: _apply_schedule_update(args, execution=execution),
            "schedule.status": lambda: _apply_schedule_status(args, execution=execution),
        }
        if operation not in handlers:
            raise ValueError(f"unsupported operation: {operation}")
        permission = (
            "core.extensions.manage"
            if operation == "setting.set" and args.get("key") == "custom_extensions_enabled"
            else _operation_permission(operation)
        )
        require_permission(actor_id, permission)
        return handlers[operation]()
    except Exception as exc:
        return _error(str(exc))


def execute_customization_tool(
    tool: str, args: dict[str, Any], *, execution: ExecutionContext, web_context=None,
) -> str:
    if tool == "satellite_customization_inspect":
        return inspect_customization(args, execution=execution, web_context=web_context)
    if tool == "satellite_customization_apply":
        return apply_customization(args, execution=execution, web_context=web_context)
    if tool == "satellite_customization_replace":
        try:
            actor_id = _require_administrator(execution)
            require_permission(actor_id, "core.customization.manage")
            from web_tools.customization import replace
            if args.get('scope') == 'page':
                from bot.services.customization_replacement import replace_page_text
                result = replace_page_text(args, execution)
            else:
                result = replace(args, web_context)
            return json.dumps({"ok": True, "state": result}, ensure_ascii=False)
        except Exception as exc:
            return _error(str(exc))
    raise ValueError(f"unsupported customization tool: {tool}")


__all__ = [
    "CUSTOMIZATION_TOOL_NAMES",
    "CUSTOM_SETTING_KEYS",
    "INSPECTION_SCOPES",
    "apply_customization",
    "execute_customization_tool",
    "inspect_customization",
]
