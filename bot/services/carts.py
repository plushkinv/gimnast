"""Account cart operations shared by every transport."""

from bot.application.authorization import require_account_action
from bot.application.context import ExecutionContext
from database.requests import get_cart_record, mutate_cart_record


def read_cart(*, execution: ExecutionContext):
    return get_cart_record(execution.require_actor())


def mutate_cart(*, execution: ExecutionContext, operation: str, expected_version: int,
                idempotency_key: str, offer_id=None, item_id=None, quantity=None):
    require_account_action(execution)
    return mutate_cart_record(user_id=execution.require_actor(), operation=operation,
        expected_version=expected_version, idempotency_key=idempotency_key,
        offer_id=offer_id, item_id=item_id, quantity=quantity)


def checkout_cart(*, execution: ExecutionContext, expected_version: int, idempotency_key: str,
                  promo_code: str | None = None, restart: bool = False):
    from bot.services.orders import OrderStartResult, hydrate_order, start_order_checkout
    from database.db_commerce import replay_cart_checkout_record

    request = {"cart_version": expected_version, "promo_code": promo_code, "restart": restart}
    existing = replay_cart_checkout_record(user_id=execution.require_actor(), idempotency_key=idempotency_key, request=request)
    if existing:
        return OrderStartResult(hydrate_order(existing), False, existing["checkout_status"] == "awaiting_form")
    require_account_action(execution)
    cart = get_cart_record(execution.actor_id)
    if cart["version"] != expected_version:
        raise ValueError("cart version is stale")
    if restart:
        from database.requests import get_cart_order_record
        previous = get_cart_order_record(user_id=execution.actor_id, cart_version=expected_version)
        if previous is None or previous["checkout_status"] not in {"canceled", "expired"}:
            raise ValueError("cart checkout restart requires a canceled checkout")
    return start_order_checkout(execution=execution, items=[{"offer_id": item["offer_id"], "quantity": item["quantity"]} for item in cart["items"]],
        idempotency_key=idempotency_key, promo_code=promo_code, allow_hidden=True, cart_snapshot=cart, cart_request=request)
