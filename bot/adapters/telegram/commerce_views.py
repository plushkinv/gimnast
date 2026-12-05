"""Data-only Telegram projections for neutral commerce results."""

from typing import Any, Mapping
from bot.application.context import ExecutionContext
from bot.services.money import format_minor
from bot.services.orders import order_requires_admin_resolution
from bot.utils.datetime_format import format_datetime_for_display


def _states(value: object, choices: tuple[str, ...]) -> dict[str, bool]:
    return {key: value == key for key in choices}


def present_order(record: Mapping[str, Any] | None, *, timezone_name: str | None = None) -> dict[str, Any] | None:
    if record is None:
        return None
    result = {key: record[key] for key in (
        "id", "public_order_id", "user_id", "currency", "quote_version", "original_amount_minor",
        "discount_percent", "discount_amount_minor", "payable_amount_minor", "promo_code",
        "checkout_status", "payment_status", "fulfillment_status", "payment_attempt_count",
        "latest_payment_attempt", "created_at", "updated_at", "expires_at", "checkout_completed_at",
        "auto_promo_unavailable", "partially_fulfilled", "fulfilled_item_count", "stock_status", "stock_expires_at",
    ) if key in record}
    result["items"] = [{key: item[key] for key in (
        "id", "position", "offer_id", "product_id", "group_id", "offer_name_snapshot",
        "product_name_snapshot", "group_name_snapshot", "description_snapshot", "quantity",
        "quantity_mode", "unit_amount_minor", "original_amount_minor", "discount_amount_minor",
        "payable_amount_minor", "promo_allowed", "form_session_id", "fulfillment_status",
    ) if key in item} for item in record["items"]]
    currency = str(result["currency"])
    for key in ("original_amount", "discount_amount", "payable_amount"):
        result[key] = format_minor(int(result[f"{key}_minor"]), currency)
    result["payment_states"] = _states(result["payment_status"], ("not_required", "pending", "confirmed", "canceled", "failed"))
    result["fulfillment_states"] = _states(result["fulfillment_status"], ("not_started", "queued", "running", "awaiting_user", "awaiting_admin", "awaiting_external", "completed", "failed", "canceled"))
    result["stock_states"] = _states(result.get("stock_status"), ("not_required", "reserved", "released", "consumed", "shortage"))
    result["stock_expires_at_display"] = format_datetime_for_display(result.get("stock_expires_at"), fallback="", timezone_name=timezone_name)
    result["has_discount"] = bool(result["discount_percent"])
    result["auto_promo_unavailable"] = bool(result.get("auto_promo_unavailable")) and not result["has_discount"]
    result["promo_allowed"] = any(item["promo_allowed"] for item in result["items"])
    result["needs_admin_resolution"] = order_requires_admin_resolution(record)
    result["item_count"] = len(result["items"])
    result["items"] = [{**item, "payable_amount": format_minor(item["payable_amount_minor"], currency),
                        "fulfillment_states": _states(item["fulfillment_status"], ("not_started", "queued", "running", "awaiting_user", "awaiting_admin", "awaiting_external", "completed", "failed", "canceled"))} for item in result["items"]]
    result["error"] = str(record.get("diagnostic_error_code") or "")
    result["created_at_display"] = format_datetime_for_display(result.get("created_at"), fallback="", timezone_name=timezone_name)
    return result


def present_payment(record: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if record is None:
        return None
    result = dict(record)
    result["amount"] = format_minor(int(result["amount_minor"]), str(result["currency"]))
    result["charge_amount"] = format_minor(int(result["charge_amount_minor"]), str(result["charge_currency"]))
    result["states"] = _states(result["status"], ("created", "pending", "provider_confirmed", "confirmed", "canceled", "failed"))
    return result


def present_access(record: Mapping[str, Any] | None, *, timezone_name: str | None = None) -> dict[str, Any] | None:
    if record is None:
        return None
    result = dict(record)
    result["states"] = _states(result.get("state"), ("scheduled", "active", "expired", "exhausted", "revoked"))
    result["starts_at_display"] = format_datetime_for_display(result.get("starts_at"), fallback="", timezone_name=timezone_name)
    result["expires_at_display"] = format_datetime_for_display(result.get("expires_at"), fallback="", timezone_name=timezone_name)
    result["has_expiry"] = bool(result.get("expires_at"))
    result["limited_uses"] = result.get("remaining_uses") is not None
    result["scope_short"] = str(result.get("scope_key") or "")[:34]
    return result


def present_quota(record: Mapping[str, Any] | None, *, timezone_name: str | None = None) -> dict[str, Any] | None:
    if record is None:
        return None
    result = dict(record)
    result["states"] = _states(result.get("state"), ("active", "exhausted", "expired", "revoked"))
    result["reset_at_display"] = format_datetime_for_display(result.get("reset_at"), fallback="", timezone_name=timezone_name)
    result["expires_at_display"] = format_datetime_for_display(result.get("expires_at"), fallback="", timezone_name=timezone_name)
    result["has_reset"] = bool(result.get("reset_at"))
    result["has_expiry"] = bool(result.get("expires_at"))
    result["feature_short"] = str(result.get("feature_key") or "")[:30]
    return result


def commerce_page_context(*, execution: ExecutionContext, order=None, payment=None, **data: Any) -> dict[str, Any]:
    """Expose typed values to stored templates and existing semantic actions."""
    order_view = present_order(order, timezone_name=execution.timezone) or {}
    payment_view = present_payment(payment) if payment and "amount_minor" in payment else dict(payment or {})
    return {"order": order_view, "payment": payment_view,
            "data": {"order": order_view, "payment": payment_view, **data}}
