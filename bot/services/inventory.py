"""Shared authorization and bounded configuration for optional Offer stock."""

from bot.application.context import ExecutionContext
from bot.application.authorization import require_account_action
from bot.services.authorization import require_permission
from database.requests import get_setting, get_stock_record, update_stock_record, list_stock_movements_record
from database.db_inventory import DEFAULT_RESERVATION_SECONDS, MIN_RESERVATION_SECONDS, MAX_RESERVATION_SECONDS


def reservation_seconds() -> int:
    value = int(get_setting("stock_reservation_seconds") or DEFAULT_RESERVATION_SECONDS)
    if not MIN_RESERVATION_SECONDS <= value <= MAX_RESERVATION_SECONDS:
        raise ValueError("invalid stock reservation duration")
    return value


def get_offer_stock(offer_id: int, *, execution: ExecutionContext):
    require_permission(execution.require_actor(), "core.catalog.view")
    return get_stock_record(offer_id)


def update_offer_stock(offer_id: int, *, execution: ExecutionContext, enabled: bool, on_hand: int,
                       expected_version: int, reason: str, idempotency_key: str):
    require_account_action(execution)
    require_permission(execution.require_actor(), "core.catalog.manage")
    return update_stock_record(offer_id=offer_id, enabled=enabled, on_hand=on_hand,
        expected_version=expected_version, actor_id=execution.actor_id, reason=reason,
        idempotency_key=idempotency_key)


def stock_history(offer_id: int, *, execution: ExecutionContext, offset=0, limit=25):
    get_offer_stock(offer_id, execution=execution)
    return list_stock_movements_record(offer_id, offset=offset, limit=limit)


def allocate_paid_order_stock(public_order_id: str, *, execution: ExecutionContext, expected_version: int):
    import json
    from bot.services.orders import _event, hydrate_order
    from database.requests import get_order_record, allocate_paid_order_stock_record

    require_account_action(execution)
    require_permission(execution.require_actor(), "core.orders.manage")
    require_permission(execution.actor_id, "core.catalog.manage")
    order = get_order_record(public_order_id=public_order_id)
    if order is None:
        raise KeyError("Order not found")
    def event_factory(current):
        return _event("order.stock_allocated",
            execution=ExecutionContext.from_record(json.loads(current["execution_json"])),
            user_id=current["user_id"], public_order_id=public_order_id,
            correlation_id=current["correlation_id"], idempotency_key=f"order.stock_allocated:{public_order_id}",
            status="stock_allocated", payload={"order_id": current["id"], "public_order_id": public_order_id,
                "item_count": len(current["items"])}).to_record()
    return hydrate_order(allocate_paid_order_stock_record(order["id"], expected_version=expected_version,
        actor_id=execution.actor_id, event_factory=event_factory))


def get_stock_policy(*, execution: ExecutionContext) -> int:
    require_permission(execution.require_actor(), "core.catalog.view")
    return reservation_seconds()


def update_stock_policy(*, execution: ExecutionContext, reservation_seconds: int, expected_seconds: int) -> int:
    from database.requests import set_settings
    from database.db_inventory import StockError
    require_account_action(execution)
    require_permission(execution.require_actor(), "core.catalog.manage")
    if type(reservation_seconds) is not int or not MIN_RESERVATION_SECONDS <= reservation_seconds <= MAX_RESERVATION_SECONDS:
        raise StockError("stock_invalid_duration")
    if type(expected_seconds) is not int:
        raise StockError("stock_version_conflict")
    try:
        set_settings({"stock_reservation_seconds": str(reservation_seconds)},
            expected={"stock_reservation_seconds": str(expected_seconds)})
    except ValueError:
        raise StockError("stock_version_conflict") from None
    return reservation_seconds
