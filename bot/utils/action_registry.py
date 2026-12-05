"""Stable internal button actions for the stage-1 user interface."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Callable, Optional
from uuid import uuid4


ACTION_REGISTRY: dict[str, str] = {
    "cmd_start": "start",
    "cmd_help": "help",
    "cmd_support": "support_start",
    "cmd_referral": "referral",
    "cmd_catalog": "catalog",
    "cmd_show_id": "show_id",
    "cmd_forms": "forms",
    "cmd_workflows": "workflows",
    "cmd_orders": "orders",
    "cmd_cart": "cart",
    "cmd_balance": "balance",
    "cmd_accesses": "accesses",
    "cmd_quotas": "quotas",
}

SystemButtonResolver = Callable[[dict[str, Any]], Optional[dict[str, Any]]]


def _support_reply(context: dict[str, Any]) -> Optional[dict[str, Any]]:
    value = context.get("support_thread_id") or context.get("thread_id")
    if isinstance(value, bool):
        return None
    try:
        thread_id = int(value)
    except (TypeError, ValueError):
        return None
    if thread_id <= 0:
        return None
    return {"callback_data": f"support_reply:{thread_id}"}


def _entity(context: dict[str, Any], name: str) -> Mapping[str, Any]:
    value = context.get(name)
    return value if isinstance(value, Mapping) else {}


def _order_callback(action: str, context: dict[str, Any]) -> Optional[dict[str, Any]]:
    public_id = str(_entity(context, "order").get("public_order_id") or "").strip()
    return {"callback_data": f"{action}:{public_id}"} if public_id else None


def _catalog_buy(context: dict[str, Any]) -> Optional[dict[str, Any]]:
    offer = _entity(context, "offer")
    if offer.get("stock_enabled") and offer.get("available_quantity") == 0:
        return None
    offer_id = offer.get("id")
    if isinstance(offer_id, bool) or not isinstance(offer_id, int) or offer_id < 1:
        return None
    return {"callback_data": f"order_buy:{offer_id}:{uuid4().hex}"}


def _cart_add(context: dict[str, Any]) -> Optional[dict[str, Any]]:
    from bot.extensions.runtime_context import require_execution
    from database.requests import get_cart_record
    actor_id = require_execution().actor_id
    offer = _entity(context, "offer")
    if offer.get("stock_enabled") and offer.get("available_quantity") == 0:
        return None
    offer_id = offer.get("id")
    if actor_id is None or type(offer_id) is not int:
        return None
    version = get_cart_record(actor_id)["version"]
    return {"callback_data": f"cart_add:{offer_id}:{version}:{uuid4().hex[:16]}"}


def _order_confirm(context: dict[str, Any]) -> Optional[dict[str, Any]]:
    order = _entity(context, "order")
    if order.get("checkout_status") != "awaiting_confirmation":
        return None
    return {"callback_data": f"order_confirm:{order['public_order_id']}:{order['quote_version']}"}


def _order_promo(context: dict[str, Any]) -> Optional[dict[str, Any]]:
    order = _entity(context, "order")
    if not any(item.get("promo_allowed") for item in order.get("items", ())):
        return None
    if order.get("checkout_status") not in {"awaiting_form", "awaiting_confirmation"}:
        return None
    return _order_callback("order_promo_help", context)


def _order_cancel(context: dict[str, Any]) -> Optional[dict[str, Any]]:
    order = _entity(context, "order")
    try:
        payment_attempt_count = int(order.get("payment_attempt_count") or 0)
    except (TypeError, ValueError):
        payment_attempt_count = 0
    if order.get("checkout_status") in {"canceled", "expired"} or order.get(
        "payment_status"
    ) in {"confirmed", "not_required"} or payment_attempt_count > 0:
        return None
    return _order_callback("order_cancel", context)


def _order_detail(context: dict[str, Any]) -> Optional[dict[str, Any]]:
    return _order_callback("order_detail", context)


def _order_support(context: dict[str, Any]) -> Optional[dict[str, Any]]:
    return _order_callback("order_support", context)


def _order_continue(context: dict[str, Any]) -> Optional[dict[str, Any]]:
    order = _entity(context, "order")
    if order.get("checkout_status") in {"canceled", "expired"}:
        return None
    if order.get("payment_status") in {"confirmed", "not_required"}:
        return None
    return _order_callback("order_continue", context)


def _payment_open(context: dict[str, Any]) -> Optional[dict[str, Any]]:
    payment = _entity(context, "payment")
    if payment.get("provider_id") == "demo" and payment.get("status") == "pending":
        public_id = str(payment.get("intent_id") or "").strip()
        return {"callback_data": f"payment_demo:{public_id}"} if public_id else None
    url = str(payment.get("payment_url") or "").strip()
    return {"url": url} if url else None


def _payment_check(context: dict[str, Any]) -> Optional[dict[str, Any]]:
    payment = _entity(context, "payment")
    if payment.get("status") not in {"created", "pending", "provider_confirmed"}:
        return None
    public_id = str(payment.get("intent_id") or "").strip()
    return {"callback_data": f"payment_check:{public_id}"} if public_id else None


def _payment_switch(context: dict[str, Any]) -> Optional[dict[str, Any]]:
    if context.get("payment_switch_available") is False:
        return None
    return _order_callback("payment_switch", context)


SYSTEM_BUTTONS: dict[str, SystemButtonResolver] = {
    "btn_support_reply": _support_reply,
    "btn_catalog_buy": _catalog_buy,
    "btn_cart_add": _cart_add,
    "btn_order_confirm": _order_confirm,
    "btn_order_promo": _order_promo,
    "btn_order_cancel": _order_cancel,
    "btn_order_detail": _order_detail,
    "btn_order_support": _order_support,
    "btn_order_continue": _order_continue,
    "btn_payment_open": _payment_open,
    "btn_payment_check": _payment_check,
    "btn_payment_switch": _payment_switch,
}
SYSTEM_COLLECTIONS: dict[str, Callable[[dict[str, Any]], list[dict[str, Any]]]] = {}


def register_action_handler(
    action_value: str,
    callback_data: str,
    *,
    replace: bool = False,
) -> None:
    action = str(action_value).strip()
    callback = normalize_callback_data(callback_data)
    if not action:
        raise ValueError("action_value must be a non-empty string")
    if action in ACTION_REGISTRY and not replace:
        raise ValueError(f"action_value {action!r} is already registered")
    ACTION_REGISTRY[action] = callback


def normalize_callback_data(value: Any, field: str = "callback_data") -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{field} must be a non-empty string")
    if len(value.encode("utf-8")) > 64:
        raise ValueError(f"{field} exceeds Telegram's 64-byte limit")
    return value


def resolve_internal_button(
    action_value: Any,
    context: Mapping[str, Any] | None = None,
) -> Optional[dict[str, str]]:
    """Resolve a stored action to the renderer's bounded button contract."""
    del context
    if not isinstance(action_value, str):
        return None
    callback = ACTION_REGISTRY.get(action_value.strip())
    return {"callback_data": normalize_callback_data(callback)} if callback else None


def resolve_system_button(button_id: str, context: Mapping[str, Any] | None) -> Optional[dict[str, Any]]:
    resolver = SYSTEM_BUTTONS.get(str(button_id))
    if resolver is None:
        return None
    result = resolver(dict(context or {}))
    return _normalize_system_button_result(result)


def resolve_system_collection(button_id: str, context: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    resolver = SYSTEM_COLLECTIONS.get(str(button_id))
    if resolver is None:
        return []
    result = resolver(dict(context or {}))
    if not isinstance(result, list):
        raise ValueError("system collection must return a list")
    return [
        normalized
        for item in result
        if (normalized := _normalize_system_button_result(item)) is not None
    ]


def _normalize_system_button_result(value: Any) -> Optional[dict[str, Any]]:
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise ValueError("system button resolver must return a mapping or None")
    result = dict(value)
    allowed = {
        "callback_data",
        "url",
        "label",
        "hidden",
        "data",
        "action",
        "action_key",
        "params",
        "row",
        "col",
    }
    unknown = set(result) - allowed
    if unknown:
        raise ValueError(f"unknown system button fields: {sorted(unknown)}")
    if result.get("callback_data"):
        result["callback_data"] = normalize_callback_data(result["callback_data"])
    for key in ("action", "action_key"):
        if key in result and (
            not isinstance(result[key], str) or not result[key].strip()
        ):
            raise ValueError(f"{key} must be a non-empty string")
    if "params" in result and not isinstance(result["params"], Mapping):
        raise ValueError("params must be a mapping")
    for key in ("row", "col"):
        if key in result and (
            isinstance(result[key], bool) or not isinstance(result[key], int)
        ):
            raise ValueError(f"{key} must be an integer")
    return result


__all__ = [
    "ACTION_REGISTRY",
    "SYSTEM_BUTTONS",
    "SYSTEM_COLLECTIONS",
    "normalize_callback_data",
    "register_action_handler",
    "resolve_internal_button",
    "resolve_system_button",
    "resolve_system_collection",
]
