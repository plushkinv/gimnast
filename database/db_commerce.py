"""Persistence and atomic financial transitions for Orders and payments."""

from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping

from .connection import get_db
from .db_events import insert_outbox_event_record
from .db_carts import cart_record, validate_cart_offer, commerce_fingerprint
from .db_inventory import (StockError, validate_stock_modes, reserve_order_stock, consume_order_stock,
    release_order_stock, require_payment_stock, release_failed_payment_stock, reservation_duration)


_ORDER_TERMINAL_CHECKOUT = frozenset({"canceled", "expired"})
_OPEN_INTENT_STATUSES = frozenset({"created", "pending", "provider_confirmed"})


def _utc_text(*, delay_seconds: int = 0) -> str:
    value = datetime.now(timezone.utc) + timedelta(seconds=max(int(delay_seconds), 0))
    return value.strftime("%Y-%m-%d %H:%M:%S")


def _bounded_page(offset: int, limit: int) -> tuple[int, int]:
    return max(int(offset), 0), min(max(int(limit), 1), 100)


def _decode_json(value: object, *, default: Any) -> Any:
    try:
        decoded = json.loads(str(value))
    except (TypeError, ValueError, json.JSONDecodeError):
        return default
    return decoded


def _order_row(conn: sqlite3.Connection, order_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT orders.*,
               (SELECT COUNT(*) FROM payment_intents AS attempt
                WHERE attempt.order_id = orders.id) AS payment_attempt_count,
               (SELECT COALESCE(MAX(attempt_number), 0) FROM payment_intents AS attempt
                WHERE attempt.order_id = orders.id) AS latest_payment_attempt,
               (SELECT COUNT(*) FROM form_sessions AS active_form
                WHERE active_form.order_id = orders.id
                  AND active_form.status IN ('active', 'queued'))
                   AS active_form_session_count,
               redemption.id AS promo_redemption_id,
               redemption.status AS promo_redemption_status,
               promo.code AS promo_code
        FROM orders
        JOIN users ON users.id = orders.user_id
        LEFT JOIN promo_redemptions AS redemption
          ON redemption.order_id = orders.id
         AND redemption.status IN ('reserved', 'applied')
        LEFT JOIN promo_codes AS promo ON promo.id = orders.promo_code_id
        WHERE orders.id = ?
        ORDER BY redemption.id DESC
        LIMIT 1
        """,
        (int(order_id),),
    ).fetchone()
    if row is None:
        return None
    return {**dict(row), "items": [dict(item) for item in conn.execute(
        "SELECT * FROM order_items WHERE order_id = ? ORDER BY position", (order_id,))]}


def _order_item_row(conn: sqlite3.Connection, order_item_id: int) -> dict[str, Any] | None:
    row = conn.execute("""SELECT item.*, orders.user_id, orders.public_order_id,
        orders.execution_json, orders.correlation_id, orders.currency,
        orders.checkout_status, orders.payment_status, orders.stock_status FROM order_items AS item
        JOIN orders ON orders.id = item.order_id WHERE item.id = ?""", (order_item_id,)).fetchone()
    return dict(row) if row else None


def get_order_item_record(order_item_id: int) -> dict[str, Any] | None:
    with get_db() as conn:
        return _order_item_row(conn, order_item_id)


def sync_order_fulfillment_aggregate(conn: sqlite3.Connection, order_id: int) -> None:
    rows = conn.execute("SELECT fulfillment_status, diagnostic_error_code FROM order_items WHERE order_id = ?", (order_id,)).fetchall()
    states = {row["fulfillment_status"] for row in rows}
    if not states:
        return
    if len(states) == 1:
        state = next(iter(states))
    else:
        state = next(value for value in ("failed", "awaiting_user", "awaiting_admin", "awaiting_external", "running", "queued", "not_started", "canceled", "completed") if value in states)
    error = next((row["diagnostic_error_code"] for row in rows if row["diagnostic_error_code"]), None)
    conn.execute("""UPDATE orders SET fulfillment_status = ?, diagnostic_error_code = ?,
        fulfillment_started_at = (SELECT MIN(fulfillment_started_at) FROM order_items WHERE order_id = ?),
        fulfillment_completed_at = CASE WHEN ? IN ('completed', 'failed', 'canceled')
            THEN CURRENT_TIMESTAMP ELSE NULL END, version = version + 1, updated_at = CURRENT_TIMESTAMP WHERE id = ?""",
        (state, error, order_id, state, order_id))


def _intent_row(conn: sqlite3.Connection, intent_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT intent.*,
               orders.public_order_id, orders.payment_status AS order_payment_status,
               orders.fulfillment_status AS order_fulfillment_status,
               provider.provider_order_id, provider.provider_payment_id,
               provider.payment_url, provider.status AS provider_status,
               provider.metadata_json AS provider_metadata_json,
               provider.amount_minor AS provider_amount_minor,
               provider.currency AS provider_currency
        FROM payment_intents AS intent
        JOIN users ON users.id = intent.user_id
        LEFT JOIN orders ON orders.id = intent.order_id
        LEFT JOIN payment_provider_orders AS provider
          ON provider.payment_intent_id = intent.id
        WHERE intent.id = ?
        """,
        (int(intent_id),),
    ).fetchone()
    return dict(row) if row else None


def get_order_record(
    *,
    order_id: int | None = None,
    public_order_id: str | None = None,
    user_id: int | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any] | None:
    semantic = user_id is not None and idempotency_key is not None
    if order_id is None and not str(public_order_id or "").strip() and not semantic:
        raise ValueError("order identity is required")
    conditions: list[str] = []
    params: list[Any] = []
    if semantic:
        conditions.append("orders.idempotency_key = ?")
        params.append(idempotency_key)
    elif order_id is not None:
        conditions.append("orders.id = ?")
        params.append(int(order_id))
    else:
        conditions.append("orders.public_order_id = ?")
        params.append(str(public_order_id))
    if user_id is not None:
        conditions.append("orders.user_id = ?")
        params.append(int(user_id))
    with get_db() as conn:
        row = conn.execute(
            """
            SELECT orders.id
            FROM orders
            WHERE """ + " AND ".join(conditions),
            params,
        ).fetchone()
        return _order_row(conn, int(row["id"])) if row else None


def list_order_records(
    *,
    user_id: int | None = None,
    payment_status: str | None = None,
    fulfillment_status: str | None = None,
    checkout_status: str | None = None,
    created_from: str | None = None,
    created_before: str | None = None,
    group_id: int | None = None,
    product_id: int | None = None,
    offer_id: int | None = None,
    free_only: bool | None = None,
    offset: int = 0,
    limit: int = 25,
) -> tuple[list[dict[str, Any]], int]:
    conditions: list[str] = []
    params: list[Any] = []
    for column, value in (
        ("orders.user_id", user_id),
    ):
        if value is not None:
            conditions.append(f"{column} = ?")
            params.append(int(value))
    catalog_conditions = []
    for column, value in (("group_id", group_id), ("product_id", product_id), ("offer_id", offer_id)):
        if value is not None:
            catalog_conditions.append(f"item.{column} = ?")
            params.append(int(value))
    if catalog_conditions:
        conditions.append("EXISTS (SELECT 1 FROM order_items AS item WHERE item.order_id = orders.id AND " + " AND ".join(catalog_conditions) + ")")
    if payment_status:
        conditions.append("orders.payment_status = ?")
        params.append(str(payment_status))
    if fulfillment_status:
        conditions.append("orders.fulfillment_status = ?")
        params.append(str(fulfillment_status))
    if checkout_status is not None:
        if checkout_status not in {"awaiting_form", "awaiting_confirmation", "completed", "canceled", "expired"}:
            raise ValueError("unsupported checkout status")
        conditions.append("orders.checkout_status = ?")
        params.append(checkout_status)
    for operator, value in ((">=", created_from), ("<", created_before)):
        if value is not None:
            if not isinstance(value, str) or datetime.strptime(value, "%Y-%m-%d %H:%M:%S").strftime("%Y-%m-%d %H:%M:%S") != value:
                raise ValueError("Order date bounds must be UTC timestamps")
            conditions.append(f"orders.created_at {operator} ?")
            params.append(value)
    if created_from is not None and created_before is not None and created_from >= created_before:
        raise ValueError("Order date range is empty")
    if free_only is True:
        conditions.append("orders.payable_amount_minor = 0")
    elif free_only is False:
        conditions.append("orders.payable_amount_minor > 0")
    where = " AND ".join(conditions) or "1 = 1"
    safe_offset, safe_limit = _bounded_page(offset, limit)
    with get_db() as conn:
        total = conn.execute(
            f"SELECT COUNT(*) AS count FROM orders WHERE {where}", params
        ).fetchone()
        ids = conn.execute(
            f"""
            SELECT orders.id FROM orders
            WHERE {where}
            ORDER BY orders.created_at DESC, orders.id DESC
            LIMIT ? OFFSET ?
            """,
            (*params, safe_limit, safe_offset),
        ).fetchall()
        rows = [_order_row(conn, int(item["id"])) for item in ids]
    return [row for row in rows if row is not None], int(total["count"])


def commerce_summary_record() -> dict[str, Any]:
    with get_db() as conn:
        row = conn.execute(
            """
            SELECT COUNT(*) AS total_orders,
                   SUM(CASE WHEN created_at >= datetime('now', '-1 day')
                       THEN 1 ELSE 0 END) AS orders_day,
                   SUM(CASE WHEN payment_status = 'confirmed'
                       THEN 1 ELSE 0 END) AS confirmed_payments,
                   SUM(CASE WHEN payment_status = 'pending'
                       AND checkout_status = 'completed' THEN 1 ELSE 0 END)
                       AS awaiting_payment,
                   SUM(CASE WHEN fulfillment_status IN (
                       'queued', 'running', 'awaiting_user', 'awaiting_admin',
                       'awaiting_external') THEN 1 ELSE 0 END) AS unfinished,
                   SUM(CASE WHEN fulfillment_status = 'failed'
                       THEN 1 ELSE 0 END) AS fulfillment_failed
            FROM orders
            """
        ).fetchone()
        revenue = conn.execute(
            """
            SELECT currency, SUM(payable_amount_minor) AS amount_minor,
                   COUNT(*) AS payment_count
            FROM orders
            WHERE payment_status = 'confirmed'
            GROUP BY currency ORDER BY currency
            """
        ).fetchall()
        intent_counts = conn.execute(
            "SELECT status, COUNT(*) AS count FROM payment_intents GROUP BY status"
        ).fetchall()
    return {
        **{key: int(row[key] or 0) for key in row.keys()},
        "revenue": [dict(item) for item in revenue],
        "payment_intents": {str(item["status"]): int(item["count"]) for item in intent_counts},
    }


def _promo_row_for_order(
    conn: sqlite3.Connection,
    *,
    code: str,
    user_id: int,
    items: list[Mapping[str, Any]],
) -> sqlite3.Row:
    from .commerce_errors import PromoUnavailable
    promo = conn.execute(
        """
        SELECT * FROM promo_codes
        WHERE code = ? COLLATE NOCASE
          AND is_active = 1 AND is_archived = 0
          AND (starts_at IS NULL OR starts_at <= CURRENT_TIMESTAMP)
          AND (expires_at IS NULL OR expires_at > CURRENT_TIMESTAMP)
        """,
        (str(code),),
    ).fetchone()
    if promo is None:
        raise PromoUnavailable("promo code is unavailable")
    from .db_marketing import validate_coupon_reservation

    validate_coupon_reservation(
        conn,
        promo_code_id=int(promo["id"]),
        user_id=int(user_id),
    )
    if not any(_promo_applies(promo, item) for item in items):
        raise PromoUnavailable("promo code does not apply to this Order")
    used = conn.execute(
        """
        SELECT 1 FROM promo_redemptions
        WHERE promo_code_id = ? AND user_id = ? AND status = 'applied'
        LIMIT 1
        """,
        (int(promo["id"]), int(user_id)),
    ).fetchone()
    if used:
        raise PromoUnavailable("promo code was already used by this user")
    active_for_user = conn.execute(
        """
        SELECT 1 FROM promo_redemptions
        WHERE promo_code_id = ? AND user_id = ? AND status = 'reserved'
        LIMIT 1
        """,
        (int(promo["id"]), int(user_id)),
    ).fetchone()
    if active_for_user:
        raise PromoUnavailable("promo code is already reserved by this user")
    if promo["global_limit"] is not None:
        count = conn.execute(
            """
            SELECT COUNT(*) AS count FROM promo_redemptions
            WHERE promo_code_id = ? AND status IN ('reserved', 'applied')
            """,
            (int(promo["id"]),),
        ).fetchone()
        if int(count["count"]) >= int(promo["global_limit"]):
            raise PromoUnavailable("promo code global limit is exhausted")
    return promo


def _promo_applies(promo: Mapping[str, Any], item: Mapping[str, Any]) -> bool:
    scope = promo["scope_type"]
    return bool(item["promo_allowed"]) and (scope == "global" or
        scope in {"group", "product", "offer"} and int(promo["scope_id"] or 0) == int(item[f"{scope}_id"]))


def _reserve_promo(
    conn: sqlite3.Connection,
    *,
    order_id: int,
    user_id: int,
    items: list[Mapping[str, Any]],
    code: str,
    original_amount_minor: int,
    currency: str,
) -> tuple[sqlite3.Row, int, int]:
    promo = _promo_row_for_order(
        conn,
        code=code,
        user_id=user_id,
        items=items,
    )
    discount = 0
    for item in items:
        line_discount = (int(item["original_amount_minor"]) * int(promo["discount_percent"])) // 100 if _promo_applies(promo, item) else 0
        discount += line_discount
        conn.execute("UPDATE order_items SET discount_amount_minor = ?, payable_amount_minor = original_amount_minor - ? WHERE id = ?",
                     (line_discount, line_discount, item["id"]))
    final = int(original_amount_minor) - discount
    conn.execute(
        """
        INSERT INTO promo_redemptions(
            promo_code_id, user_id, order_id, code_snapshot,
            discount_percent, original_amount_minor, discount_amount_minor,
            final_amount_minor, currency
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            int(promo["id"]),
            int(user_id),
            int(order_id),
            str(promo["code"]),
            int(promo["discount_percent"]),
            int(original_amount_minor),
            discount,
            final,
            str(currency),
        ),
    )
    from .db_marketing import mark_coupon_reserved

    mark_coupon_reserved(
        conn,
        promo_code_id=int(promo["id"]),
        order_id=int(order_id),
    )
    return promo, discount, final


def _validate_composition(conn: sqlite3.Connection, user_id: int, items: list[Mapping[str, Any]], *, exclude_order_id: int | None = None) -> None:
    if not 1 <= len(items) <= 100:
        raise ValueError("Order requires 1..100 items")
    quantities: dict[int, int] = {}
    for item in items:
        quantities[item["offer_id"]] = quantities.get(item["offer_id"], 0) + item["quantity"]
    for offer_id, quantity in quantities.items():
        offer = validate_cart_offer(conn, offer_id, quantity)
        if offer["purchase_limit"] is not None:
            count = conn.execute("""SELECT COALESCE(SUM(item.quantity), 0) FROM order_items AS item
                JOIN orders ON orders.id = item.order_id WHERE orders.user_id = ? AND item.offer_id = ?
                AND orders.checkout_status NOT IN ('canceled', 'expired') AND orders.payment_status != 'failed'
                AND (? IS NULL OR orders.id != ?)""", (user_id, offer_id, exclude_order_id, exclude_order_id)).fetchone()[0]
            if count + quantity > offer["purchase_limit"]:
                raise ValueError("Offer purchase limit is reached")


def _cart_checkout_receipt(conn, user_id, key, fingerprint, order):
    conn.execute("INSERT INTO cart_operations(user_id, idempotency_key, request_fingerprint, result_json) VALUES (?, ?, ?, ?)",
                 (user_id, "checkout:" + key, fingerprint, json.dumps({"order_id": order["id"]})))


def get_cart_order_record(*, user_id: int, cart_version: int) -> dict[str, Any] | None:
    with get_db() as conn:
        row = conn.execute("SELECT orders.id FROM orders JOIN carts ON carts.id = orders.cart_id WHERE carts.user_id = ? AND orders.cart_version = ?", (user_id, cart_version)).fetchone()
        return _order_row(conn, row["id"]) if row else None


def replay_cart_checkout_record(*, user_id: int, idempotency_key: str, request: Mapping[str, Any]) -> dict[str, Any] | None:
    fingerprint = commerce_fingerprint(request)
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        receipt = conn.execute("SELECT * FROM cart_operations WHERE user_id = ? AND idempotency_key = ?", (user_id, "checkout:" + idempotency_key)).fetchone()
        if receipt:
            if receipt["request_fingerprint"] != fingerprint:
                raise ValueError("Order idempotency key is bound to another checkout")
            return _order_row(conn, json.loads(receipt["result_json"])["order_id"])
        if conn.execute("SELECT 1 FROM orders WHERE user_id = ? AND idempotency_key = ?", (user_id, idempotency_key)).fetchone():
            raise ValueError("Order idempotency key is bound to another checkout")
        if request.get("restart"):
            return None
        existing = conn.execute("SELECT orders.id FROM orders JOIN carts ON carts.id = orders.cart_id WHERE carts.user_id = ? AND orders.cart_version = ?", (user_id, request["cart_version"])).fetchone()
        if existing:
            order = _order_row(conn, existing["id"])
            _cart_checkout_receipt(conn, user_id, idempotency_key, fingerprint, order)
            return order
        return None


def create_order_record(
    record: Mapping[str, Any],
    *,
    promo_code: str | None = None,
    promo_visit_id: str | None = None,
    created_event_record: Mapping[str, Any],
) -> tuple[dict[str, Any], bool]:
    """Pin the entire composition and reserve one eligible promotion atomically."""
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        receipt = conn.execute("SELECT * FROM cart_operations WHERE user_id = ? AND idempotency_key = ?", (record["user_id"], "checkout:" + record["idempotency_key"])).fetchone()
        if receipt:
            if not record.get("cart_request") or receipt["request_fingerprint"] != commerce_fingerprint(record["cart_request"]):
                raise ValueError("Order idempotency key is bound to another checkout")
            return _order_row(conn, json.loads(receipt["result_json"])["order_id"]), False
        existing = conn.execute("SELECT id FROM orders WHERE user_id = ? AND idempotency_key = ?",
                                (record["user_id"], record["idempotency_key"])).fetchone()
        if existing:
            current = _order_row(conn, existing["id"])
            if current["request_fingerprint"] != record["request_fingerprint"]:
                raise ValueError("Order idempotency key is bound to another checkout")
            return current, False
        accepted_cart_version = record.get("cart_version")
        if record.get("cart_id") is not None:
            restart = bool(record["cart_request"].get("restart"))
            existing = conn.execute("SELECT id FROM orders WHERE cart_id = ? AND cart_version = ?",
                                   (record["cart_id"], record["cart_version"])).fetchone()
            if restart:
                if existing is None or _order_row(conn, existing["id"])["checkout_status"] not in {"canceled", "expired"}:
                    raise ValueError("cart checkout restart requires a canceled checkout")
            elif existing:
                order = _order_row(conn, existing["id"])
                _cart_checkout_receipt(conn, record["user_id"], record["idempotency_key"], commerce_fingerprint(record["cart_request"]), order)
                return order, False
            cart = cart_record(conn, record["user_id"])
            if cart["id"] != record["cart_id"] or cart["version"] != record["cart_version"]:
                raise ValueError("cart version is stale")
            expected = [(item["id"], item["version"], item["offer_id"], item["quantity"]) for item in cart["items"]]
            received = [(item["source_cart_item_id"], item["source_cart_item_version"], item["offer_id"], item["quantity"]) for item in record["items"]]
            if expected != received:
                raise ValueError("cart composition changed")
            if restart:
                accepted_cart_version += 1
                conn.execute("UPDATE carts SET version = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                             (accepted_cart_version, cart["id"]))
        _validate_composition(conn, record["user_id"], record["items"])
        validate_stock_modes(conn, record["items"])
        columns = ("public_order_id", "user_id", "idempotency_key", "request_fingerprint", "composition_fingerprint",
                   "cart_id", "cart_version", "execution_json", "original_amount_minor", "payable_amount_minor",
                   "currency", "checkout_status", "correlation_id", "expires_at")
        values = {**record, "payable_amount_minor": record["original_amount_minor"], "cart_version": accepted_cart_version}
        cursor = conn.execute(f"INSERT INTO orders({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)})",
                              tuple(values.get(key) for key in columns))
        order_id = int(cursor.lastrowid)
        item_columns = ("order_id", "position", "group_id", "product_id", "offer_id", "quantity", "quantity_mode", "stock_required",
                        "catalog_snapshot_json", "catalog_snapshot_fingerprint", "group_name_snapshot", "product_name_snapshot",
                        "offer_name_snapshot", "description_snapshot", "unit_amount_minor", "original_amount_minor", "promo_allowed",
                        "payable_amount_minor", "pre_payment_form_revision_id", "fulfillment_workflow_revision_id",
                        "source_cart_item_id", "source_cart_item_version")
        for position, item in enumerate(record["items"]):
            values = {**item, "order_id": order_id, "position": position, "payable_amount_minor": item["original_amount_minor"]}
            conn.execute(f"INSERT INTO order_items({', '.join(item_columns)}) VALUES ({', '.join('?' for _ in item_columns)})",
                         tuple(values.get(key) for key in item_columns))
        if promo_code and any(item["promo_allowed"] for item in record["items"]):
            from .commerce_errors import PromoUnavailable

            try:
                promo, discount, final = _reserve_promo(
                    conn,
                    order_id=order_id,
                    user_id=int(record["user_id"]),
                    items=_order_row(conn, order_id)["items"],
                    code=str(promo_code),
                    original_amount_minor=int(record["original_amount_minor"]),
                    currency=str(record["currency"]),
                )
            except PromoUnavailable:
                if not promo_visit_id:
                    raise
                conn.execute("UPDATE orders SET auto_promo_unavailable=1 WHERE id=?", (order_id,))
            else:
                conn.execute(
                    """
                    UPDATE orders SET discount_percent = ?, discount_amount_minor = ?,
                        payable_amount_minor = ?, promotion_source = 'promo_code',
                        promo_code_id = ?, version = version + 1,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """,
                    (
                        int(promo["discount_percent"]),
                        discount,
                        final,
                        int(promo["id"]),
                        order_id,
                    ),
                )
                if promo_visit_id:
                    conn.execute(
                        """
                        UPDATE promo_link_visits
                        SET converted_order_id = ?, converted_at = CURRENT_TIMESTAMP
                        WHERE visit_id = ? AND user_id = ? AND converted_order_id IS NULL
                        """,
                        (order_id, str(promo_visit_id), int(record["user_id"])),
                    )
        insert_outbox_event_record(dict(created_event_record), conn=conn)
        result = _order_row(conn, order_id)
        if record.get("cart_request"):
            _cart_checkout_receipt(conn, record["user_id"], record["idempotency_key"], commerce_fingerprint(record["cart_request"]), result)
    if result is None:
        raise RuntimeError("created Order disappeared")
    return result, True


def apply_promo_to_order_record(
    order_id: int,
    *,
    user_id: int,
    code: str,
    expected_quote_version: int,
) -> dict[str, Any]:
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        order = _order_row(conn, int(order_id))
        if order is None or int(order["user_id"]) != int(user_id):
            raise KeyError("Order not found")
        if order["promo_code"] and str(order["promo_code"]).casefold() == code.casefold():
            return order
        if order["quote_version"] != expected_quote_version:
            raise ValueError("Order quote version is stale")
        if not any(item["promo_allowed"] for item in order["items"]):
            raise ValueError("order_promo_not_allowed")
        if order["checkout_status"] not in {"awaiting_form", "awaiting_confirmation"}:
            raise ValueError("Order payable snapshot is already final")
        intent = conn.execute(
            "SELECT 1 FROM payment_intents WHERE order_id = ? LIMIT 1",
            (int(order_id),),
        ).fetchone()
        if intent:
            raise ValueError("Order already has a payment attempt")
        conn.execute(
            """
            UPDATE promo_redemptions
            SET status = 'released', released_at = CURRENT_TIMESTAMP,
                release_reason = 'replaced'
            WHERE order_id = ? AND status = 'reserved'
            """,
            (int(order_id),),
        )
        from .db_marketing import mark_coupon_released

        mark_coupon_released(conn, order_id=int(order_id))
        promo, discount, final = _reserve_promo(
            conn,
            order_id=int(order_id),
            user_id=int(user_id),
            items=order["items"],
            code=str(code),
            original_amount_minor=int(order["original_amount_minor"]),
            currency=str(order["currency"]),
        )
        conn.execute(
            """
            UPDATE orders SET discount_percent = ?, discount_amount_minor = ?,
                payable_amount_minor = ?, promotion_source = 'promo_code',
                promo_code_id = ?, quote_version = quote_version + 1, version = version + 1,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (
                int(promo["discount_percent"]),
                discount,
                final,
                int(promo["id"]),
                int(order_id),
            ),
        )
        result = _order_row(conn, int(order_id))
    if result is None:
        raise RuntimeError("Order disappeared after promo reservation")
    return result


def complete_order_form_record(
    order_id: int,
    *,
    form_session_id: str,
) -> tuple[dict[str, Any], bool]:
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        order = _order_row(conn, int(order_id))
        if order is None:
            raise KeyError("Order not found")
        if order["checkout_status"] != "awaiting_form":
            return order, False
        form = conn.execute(
            """
            SELECT * FROM form_sessions
            WHERE form_session_id = ? AND order_id = ? AND status = 'completed'
            """,
            (str(form_session_id), int(order_id)),
        ).fetchone()
        if form is None:
            raise ValueError("completed Order form session is unavailable")
        item = conn.execute("SELECT * FROM order_items WHERE id = ? AND order_id = ?",
                            (form["order_item_id"], order_id)).fetchone()
        expected_form = conn.execute("SELECT form_id FROM form_revisions WHERE id = ?",
                                     (item["pre_payment_form_revision_id"],)).fetchone() if item else None
        if (form["actor_user_id"] != order["user_id"] or expected_form is None
                or form["form_id"] != expected_form["form_id"]):
            raise ValueError("Order form ownership or identity does not match")
        conn.execute("UPDATE order_items SET form_session_id = ?, version = version + 1 WHERE id = ?",
                     (form_session_id, item["id"]))
        missing = conn.execute("""SELECT 1 FROM order_items AS item
            WHERE item.order_id = ? AND item.pre_payment_form_revision_id IS NOT NULL AND NOT EXISTS (
                SELECT 1 FROM form_sessions AS session WHERE session.form_session_id = item.form_session_id
                AND session.status = 'completed')""", (order_id,)).fetchone()
        if not missing:
            conn.execute("UPDATE orders SET checkout_status = 'awaiting_confirmation', version = version + 1, updated_at = CURRENT_TIMESTAMP WHERE id = ?", (order_id,))
        result = _order_row(conn, int(order_id))
    if result is None:
        raise RuntimeError("Order disappeared after form completion")
    return result, True


def confirm_order_checkout_record(
    order_id: int,
    *,
    user_id: int,
    expected_quote_version: int,
    event_factory: Callable[[Mapping[str, Any]], Mapping[str, Any]],
) -> tuple[dict[str, Any], bool]:
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        order = _order_row(conn, int(order_id))
        if order is None or int(order["user_id"]) != int(user_id):
            raise KeyError("Order not found")
        if type(expected_quote_version) is not int or order["quote_version"] != expected_quote_version:
            raise ValueError("Order quote version is stale")
        if order["checkout_status"] == "completed":
            return order, False
        if order["checkout_status"] != "awaiting_confirmation":
            raise ValueError("Order is not ready for confirmation")
        _validate_composition(conn, user_id, order["items"], exclude_order_id=order_id)
        free = int(order["payable_amount_minor"]) == 0
        validate_stock_modes(conn, order["items"])
        reserve_order_stock(conn, order, ttl_seconds=reservation_duration(conn))
        if free and not consume_order_stock(conn, order, actor_id=user_id):
            raise StockError("stock_unavailable")
        if order["cart_id"] is not None:
            changed = 0
            for item in order["items"]:
                changed += conn.execute("DELETE FROM cart_items WHERE id = ? AND cart_id = ? AND version = ? AND quantity = ? AND offer_id = ?",
                    (item["source_cart_item_id"], order["cart_id"], item["source_cart_item_version"], item["quantity"], item["offer_id"])).rowcount
            if changed:
                conn.execute("UPDATE carts SET version = version + 1, updated_at = CURRENT_TIMESTAMP WHERE id = ?", (order["cart_id"],))
        if free:
            conn.execute("UPDATE order_items SET fulfillment_status = 'queued', version = version + 1 WHERE order_id = ?", (order_id,))
        conn.execute(
            """
            UPDATE orders SET checkout_status = 'completed',
                payment_status = CASE WHEN ? THEN 'not_required' ELSE 'pending' END,
                fulfillment_status = CASE WHEN ? THEN 'queued' ELSE 'not_started' END,
                checkout_completed_at = CURRENT_TIMESTAMP,
                version = version + 1, updated_at = CURRENT_TIMESTAMP
            WHERE id = ? AND checkout_status = 'awaiting_confirmation'
            """,
            (
                int(free),
                int(free),
                int(order_id),
            ),
        )
        if free:
            conn.execute(
                """
                UPDATE promo_redemptions
                SET status = 'applied', applied_at = CURRENT_TIMESTAMP
                WHERE order_id = ? AND status = 'reserved'
                """,
                (int(order_id),),
            )
            from .db_marketing import mark_coupon_redeemed

            mark_coupon_redeemed(conn, order_id=int(order_id))
        result = _order_row(conn, int(order_id))
        if result is None:
            raise RuntimeError("Order disappeared after checkout confirmation")
        insert_outbox_event_record(dict(event_factory(result)), conn=conn)
    return result, True


def cancel_order_record(
    order_id: int,
    *,
    user_id: int | None = None,
    reason: str = "user_canceled",
    conn: sqlite3.Connection | None = None,
) -> tuple[dict[str, Any], bool]:
    owns_transaction = conn is None
    with (get_db() if owns_transaction else nullcontext(conn)) as conn:
        if owns_transaction:
            conn.execute("BEGIN IMMEDIATE")
        order = _order_row(conn, int(order_id))
        if order is None or (user_id is not None and int(order["user_id"]) != int(user_id)):
            raise KeyError("Order not found")
        if order["checkout_status"] in _ORDER_TERMINAL_CHECKOUT:
            return order, False
        if order["payment_status"] in {"confirmed", "not_required"}:
            raise ValueError("financially completed Order cannot be canceled")
        confirmed = conn.execute(
            """
            SELECT 1 FROM payment_intents
            WHERE order_id = ? AND status IN ('provider_confirmed', 'confirmed')
            LIMIT 1
            """,
            (int(order_id),),
        ).fetchone()
        if confirmed:
            raise ValueError("Order has a provider-confirmed payment")
        attempted = conn.execute(
            "SELECT 1 FROM payment_intents WHERE order_id = ? LIMIT 1",
            (int(order_id),),
        ).fetchone()
        if attempted:
            raise ValueError("Order with a payment attempt cannot be canceled safely")
        active = conn.execute("SELECT interaction_session_id FROM form_sessions WHERE order_id = ? AND status IN ('active', 'queued')", (order_id,)).fetchall()
        release_order_stock(conn, order_id, reason=reason, actor_id=user_id)
        from .db_interactions import cancel_interaction_sessions_in_transaction
        conn.execute("UPDATE form_sessions SET status = 'canceled', version = version + 1, updated_at = CURRENT_TIMESTAMP WHERE order_id = ? AND status IN ('active', 'queued')", (order_id,))
        cancel_interaction_sessions_in_transaction(conn, [row["interaction_session_id"] for row in active])
        conn.execute("UPDATE order_items SET fulfillment_status = 'canceled', version = version + 1 WHERE order_id = ?", (order_id,))
        conn.execute(
            """
            UPDATE orders SET checkout_status = 'canceled',
                payment_status = 'canceled', fulfillment_status = 'canceled',
                diagnostic_error_code = ?, canceled_at = CURRENT_TIMESTAMP,
                version = version + 1, updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (str(reason)[:128], int(order_id)),
        )
        from .db_marketing import mark_coupon_released

        mark_coupon_released(conn, order_id=int(order_id))
        conn.execute(
            """
            UPDATE payment_intents SET status = 'canceled',
                canceled_at = CURRENT_TIMESTAMP, last_error_code = ?,
                version = version + 1, updated_at = CURRENT_TIMESTAMP
            WHERE order_id = ? AND status IN ('created', 'pending')
            """,
            (str(reason)[:128], int(order_id)),
        )
        conn.execute(
            """
            UPDATE payment_provider_orders SET status = 'canceled',
                version = version + 1, updated_at = CURRENT_TIMESTAMP
            WHERE payment_intent_id IN (
                SELECT id FROM payment_intents WHERE order_id = ?
            ) AND status IN ('creating', 'pending')
            """,
            (int(order_id),),
        )
        conn.execute(
            """
            UPDATE payment_auto_checks SET state = 'canceled',
                claim_token = NULL, claim_expires_at = NULL,
                version = version + 1, updated_at = CURRENT_TIMESTAMP
            WHERE payment_intent_id IN (
                SELECT id FROM payment_intents WHERE order_id = ?
            ) AND state IN ('active', 'provider_succeeded', 'completion_failed')
            """,
            (int(order_id),),
        )
        conn.execute(
            """
            UPDATE promo_redemptions SET status = 'released',
                released_at = CURRENT_TIMESTAMP, release_reason = ?
            WHERE order_id = ? AND status = 'reserved'
            """,
            (str(reason)[:128], int(order_id)),
        )
        result = _order_row(conn, int(order_id))
    if result is None:
        raise RuntimeError("Order disappeared after cancellation")
    return result, True


def cancel_order_for_terminal_form_in_transaction(
    conn: sqlite3.Connection, *, form_session_id: str,
) -> bool:
    """Reconcile only an owned, unpaid checkout whose form has terminated."""
    session = conn.execute(
        "SELECT * FROM form_sessions WHERE form_session_id = ?",
        (str(form_session_id),),
    ).fetchone()
    if session is None or session["order_id"] is None:
        return False
    if session["status"] not in {"canceled", "expired", "error"}:
        return False
    order = _order_row(conn, int(session["order_id"]))
    if order is None or int(order["user_id"]) != int(session["actor_user_id"]):
        raise RuntimeError("terminated form references an invalid Order owner")
    if order["checkout_status"] != "awaiting_form" or order["payment_status"] in {"confirmed", "not_required"}:
        return False
    if conn.execute(
        "SELECT 1 FROM payment_intents WHERE order_id = ?", (order["id"],),
    ).fetchone():
        return False
    reason = ("form_configuration_changed" if session["termination_reason"] == "configuration_changed"
              else f"pre_payment_form_{session['status']}")
    _, changed = cancel_order_record(
        int(order["id"]), user_id=int(session["actor_user_id"]), reason=reason, conn=conn,
    )
    return changed


def expire_stale_order_records(*, limit: int = 100) -> int:
    safe_limit = min(max(int(limit), 1), 500)
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        ids = [
            int(row["id"])
            for row in conn.execute(
                """
                SELECT id FROM orders
                WHERE expires_at IS NOT NULL AND expires_at <= CURRENT_TIMESTAMP
                  AND checkout_status IN ('awaiting_form', 'awaiting_confirmation')
                  AND NOT EXISTS (
                      SELECT 1 FROM form_sessions AS active_form
                      WHERE active_form.order_id = orders.id
                        AND active_form.status IN ('active', 'queued')
                  )
                ORDER BY expires_at, id LIMIT ?
                """,
                (safe_limit,),
            ).fetchall()
        ]
        for order_id in ids:
            conn.execute("UPDATE order_items SET fulfillment_status = 'canceled', version = version + 1 WHERE order_id = ?", (order_id,))
            conn.execute(
                """
                UPDATE orders SET checkout_status = 'expired',
                    payment_status = 'canceled', fulfillment_status = 'canceled',
                    diagnostic_error_code = 'checkout_expired',
                    canceled_at = CURRENT_TIMESTAMP, version = version + 1,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (order_id,),
            )
            from .db_marketing import mark_coupon_released

            mark_coupon_released(conn, order_id=order_id)
            conn.execute(
                """
                UPDATE promo_redemptions SET status = 'released',
                    released_at = CURRENT_TIMESTAMP,
                    release_reason = 'checkout_expired'
                WHERE order_id = ? AND status = 'reserved'
                """,
                (order_id,),
            )
    return len(ids)


def get_seller_intent_id(invoice: str, user_id: int) -> str | None:
    with get_db() as conn:
        row = conn.execute(
            "SELECT i.intent_id FROM payment_provider_orders p JOIN payment_intents i ON i.id=p.payment_intent_id "
            "WHERE i.provider_id='ya_seller' AND p.provider_payment_id=? AND i.user_id=?", (invoice, user_id)
        ).fetchone()
        return row[0] if row else None


def get_payment_intent_record(
    *,
    intent_id: int | None = None,
    public_intent_id: str | None = None,
    user_id: int | None = None,
    purpose: str | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any] | None:
    semantic = user_id is not None and purpose is not None and idempotency_key is not None
    if intent_id is None and not str(public_intent_id or "").strip() and not semantic:
        raise ValueError("payment intent identity is required")
    with get_db() as conn:
        if semantic:
            row = conn.execute('SELECT id,user_id FROM payment_intents WHERE user_id=? AND purpose=? AND idempotency_key=?',
                (user_id, purpose, idempotency_key)).fetchone()
        elif intent_id is not None:
            row = conn.execute(
                "SELECT id, user_id FROM payment_intents WHERE id = ?",
                (int(intent_id),),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT id, user_id FROM payment_intents WHERE intent_id = ?",
                (str(public_intent_id),),
            ).fetchone()
        if row is None or (user_id is not None and int(row["user_id"]) != int(user_id)):
            return None
        return _intent_row(conn, int(row["id"]))


def list_payment_intent_records(
    *,
    order_id: int | None = None,
    user_id: int | None = None,
    status: str | None = None,
    provider_id: str | None = None,
    open_only: bool = False,
    offset: int = 0,
    limit: int = 25,
) -> tuple[list[dict[str, Any]], int]:
    conditions: list[str] = []
    params: list[Any] = []
    if provider_id is not None:
        conditions.append("provider_id = ?")
        params.append(provider_id)
    if open_only:
        conditions.append("(status IN ('created', 'pending', 'provider_confirmed') OR EXISTS ("
                          "SELECT 1 FROM payment_provider_orders ppo WHERE ppo.payment_intent_id=payment_intents.id "
                          "AND ppo.status IN ('creating', 'ambiguous', 'pending')))")
    if order_id is not None:
        conditions.append("order_id = ?")
        params.append(int(order_id))
    if user_id is not None:
        conditions.append("user_id = ?")
        params.append(int(user_id))
    if status:
        conditions.append("status = ?")
        params.append(str(status))
    where = " AND ".join(conditions) or "1 = 1"
    safe_offset, safe_limit = _bounded_page(offset, limit)
    with get_db() as conn:
        total = conn.execute(
            f"SELECT COUNT(*) AS count FROM payment_intents WHERE {where}", params
        ).fetchone()
        ids = conn.execute(
            f"""
            SELECT id FROM payment_intents WHERE {where}
            ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?
            """,
            (*params, safe_limit, safe_offset),
        ).fetchall()
        rows = [_intent_row(conn, int(item["id"])) for item in ids]
    return [row for row in rows if row is not None], int(total["count"])


def create_payment_intent_record(
    record: Mapping[str, Any], *, expected_attempt_number: int | None = None,
) -> tuple[dict[str, Any], bool]:
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute(
            """
            SELECT id FROM payment_intents
            WHERE user_id = ? AND purpose = ? AND idempotency_key = ?
            """,
            (int(record["user_id"]), str(record["purpose"]), str(record["idempotency_key"])),
        ).fetchone()
        if existing:
            current = _intent_row(conn, int(existing["id"]))
            if current is None:
                raise RuntimeError("idempotent payment intent disappeared")
            fingerprint = (
                current["provider_id"],
                int(current["amount_minor"]),
                str(current["currency"]),
                current.get("order_id"),
            )
            requested = (
                str(record["provider_id"]),
                int(record["amount_minor"]),
                str(record["currency"]),
                record.get("order_id"),
            )
            if fingerprint != requested:
                raise ValueError("payment idempotency key is bound to another request")
            return current, False
        order_id = record.get("order_id")
        attempt = 1
        if str(record["purpose"]) == "order_payment":
            order = _order_row(conn, int(order_id))
            if order is None or int(order["user_id"]) != int(record["user_id"]):
                raise KeyError("Order not found")
            if order["checkout_status"] != "completed" or order["payment_status"] != "pending":
                raise ValueError("Order is not awaiting payment")
            require_payment_stock(conn, order_id)
            if int(order["payable_amount_minor"]) <= 0:
                raise ValueError("free Order does not create a payment intent")
            if (
                int(order["payable_amount_minor"]) != int(record["amount_minor"])
                or str(order["currency"]) != str(record["currency"])
            ):
                raise ValueError("payment amount does not match the Order snapshot")
            provider_confirmed = conn.execute(
                """
                SELECT 1 FROM payment_intents
                WHERE order_id = ? AND status IN ('provider_confirmed', 'confirmed')
                LIMIT 1
                """,
                (int(order_id),),
            ).fetchone()
            if provider_confirmed:
                raise ValueError("Order already has a provider-confirmed payment")
            row = conn.execute(
                "SELECT COALESCE(MAX(attempt_number), 0) AS attempt FROM payment_intents WHERE order_id = ?",
                (int(order_id),),
            ).fetchone()
            if expected_attempt_number is not None and int(row["attempt"]) != expected_attempt_number:
                raise ValueError("payment method selection is stale")
            attempt = int(row["attempt"]) + 1
            conn.execute(
                """
                UPDATE payment_intents SET status = 'canceled',
                    canceled_at = CURRENT_TIMESTAMP,
                    last_error_code = 'payment_method_changed',
                    version = version + 1, updated_at = CURRENT_TIMESTAMP
                WHERE order_id = ? AND status IN ('created', 'pending')
                """,
                (int(order_id),),
            )
        cursor = conn.execute(
            """
            INSERT INTO payment_intents(
                intent_id, user_id, order_id, purpose, attempt_number,
                provider_id, provider_snapshot_json, amount_minor, currency,
                charge_amount_minor, charge_currency, rate_snapshot_json,
                idempotency_key
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(record["intent_id"]),
                int(record["user_id"]),
                int(order_id) if order_id is not None else None,
                str(record["purpose"]),
                attempt,
                str(record["provider_id"]),
                str(record["provider_snapshot_json"]),
                int(record["amount_minor"]),
                str(record["currency"]),
                int(record["charge_amount_minor"]),
                str(record["charge_currency"]),
                str(record["rate_snapshot_json"]),
                str(record["idempotency_key"]),
            ),
        )
        conn.execute(
            """
            INSERT INTO payment_auto_checks(payment_intent_id, provider_id, state, next_check_at)
            VALUES (?, ?, 'active', CURRENT_TIMESTAMP)
            """,
            (int(cursor.lastrowid), str(record["provider_id"])),
        )
        result = _intent_row(conn, int(cursor.lastrowid))
    if result is None:
        raise RuntimeError("created payment intent disappeared")
    return result, True


def prepare_provider_order_record(
    intent_id: int,
    *,
    provider_order_id: str,
    create_idempotency_key: str,
    creation_metadata: str = "{}",
) -> tuple[dict[str, Any], bool]:
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        intent = _intent_row(conn, int(intent_id))
        if intent is None:
            raise KeyError("payment intent not found")
        existing = conn.execute(
            "SELECT * FROM payment_provider_orders WHERE payment_intent_id = ?",
            (int(intent_id),),
        ).fetchone()
        if intent["purpose"] == "order_payment" and (existing is None or existing["status"] == "ambiguous"):
            require_payment_stock(conn, intent["order_id"])
        if existing:
            if intent["status"] not in {"created", "pending"}:
                return dict(existing), False
            if str(existing["status"]) == "ambiguous":
                claimed = conn.execute(
                    """
                    UPDATE payment_provider_orders
                    SET status = 'creating', version = version + 1,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = ? AND status = 'ambiguous'
                    """,
                    (int(existing["id"]),),
                )
                current = conn.execute(
                    "SELECT * FROM payment_provider_orders WHERE id = ?",
                    (int(existing["id"]),),
                ).fetchone()
                return dict(current), claimed.rowcount == 1
            return dict(existing), False
        if intent["status"] not in {"created", "pending"}:
            raise ValueError("payment intent cannot create a provider order")
        cursor = conn.execute(
            """
            INSERT INTO payment_provider_orders(
                provider_order_id, payment_intent_id, provider_id,
                amount_minor, currency, create_idempotency_key, metadata_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(provider_order_id),
                int(intent_id),
                str(intent["provider_id"]),
                int(intent["charge_amount_minor"]),
                str(intent["charge_currency"]),
                str(create_idempotency_key),
                creation_metadata,
            ),
        )
        conn.execute(
            """
            UPDATE payment_intents SET status = 'pending',
                version = version + 1, updated_at = CURRENT_TIMESTAMP
            WHERE id = ? AND status = 'created'
            """,
            (int(intent_id),),
        )
        row = conn.execute(
            "SELECT * FROM payment_provider_orders WHERE id = ?",
            (int(cursor.lastrowid),),
        ).fetchone()
    return dict(row), True


def _queue_payment_completion(
    conn: sqlite3.Connection, intent_id: int, *, claim_token: str | None = None,
) -> None:
    """Schedule local completion without taking a live claim from another worker."""
    conn.execute(
        """
        INSERT INTO payment_auto_checks(payment_intent_id, provider_id, state, next_check_at)
        SELECT id, provider_id, 'provider_succeeded', CURRENT_TIMESTAMP
        FROM payment_intents WHERE id = ? AND status = 'provider_confirmed'
        ON CONFLICT(payment_intent_id) DO UPDATE SET
            state = 'provider_succeeded', next_check_at = CURRENT_TIMESTAMP,
            claim_token = CASE WHEN payment_auto_checks.claim_token = ?
                THEN NULL ELSE payment_auto_checks.claim_token END,
            claim_expires_at = CASE WHEN payment_auto_checks.claim_token = ?
                THEN NULL ELSE payment_auto_checks.claim_expires_at END,
            version = payment_auto_checks.version + 1, updated_at = CURRENT_TIMESTAMP
        """,
        (int(intent_id), claim_token, claim_token),
    )


def settle_provider_order_creation_record(
    intent_id: int,
    *,
    provider_payment_id: str | None,
    payment_url: str | None,
    status: str,
    metadata_json: str,
    auto_check_seconds: int | None,
) -> dict[str, Any]:
    normalized = str(status)
    if normalized not in {"pending", "succeeded", "canceled", "failed", "ambiguous"}:
        raise ValueError("unsupported provider order status")
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        provider = conn.execute(
            "SELECT * FROM payment_provider_orders WHERE payment_intent_id = ?",
            (int(intent_id),),
        ).fetchone()
        if provider is None:
            raise KeyError("provider order not found")
        intent = _intent_row(conn, int(intent_id))
        if intent is None:
            raise RuntimeError("payment intent disappeared")
        if provider["status"] != "creating":
            return intent
        conn.execute(
            """
            UPDATE payment_provider_orders
            SET provider_payment_id = COALESCE(provider_payment_id, ?),
                payment_url = COALESCE(?, payment_url), status = ?,
                metadata_json = ?, confirmed_at = CASE WHEN ? = 'succeeded'
                    THEN CURRENT_TIMESTAMP ELSE confirmed_at END,
                version = version + 1, updated_at = CURRENT_TIMESTAMP
            WHERE payment_intent_id = ? AND status = 'creating'
            """,
            (
                provider_payment_id,
                payment_url,
                normalized,
                str(metadata_json),
                normalized,
                int(intent_id),
            ),
        )
        intent_status = {
            "pending": "pending",
            "succeeded": "provider_confirmed",
            "canceled": "canceled",
            "failed": "failed",
            "ambiguous": "pending",
        }[normalized]
        if normalized == "succeeded":
            conn.execute(
                """
                UPDATE payment_intents SET status = 'provider_confirmed',
                    provider_confirmed_at = CURRENT_TIMESTAMP,
                    canceled_at = NULL, last_error_code = NULL,
                    last_error_detail = NULL,
                    version = version + 1, updated_at = CURRENT_TIMESTAMP
                WHERE id = ? AND status IN (
                    'created', 'pending', 'canceled', 'failed',
                    'provider_confirmed'
                )
                """,
                (int(intent_id),),
            )
        else:
            conn.execute(
                """
                UPDATE payment_intents SET status = ?,
                    canceled_at = CASE WHEN ? = 'canceled'
                        THEN CURRENT_TIMESTAMP ELSE canceled_at END,
                    last_error_code = CASE
                        WHEN ? IN ('failed', 'ambiguous') THEN ?
                        WHEN ? = 'pending' THEN NULL ELSE last_error_code END,
                    last_error_detail = CASE WHEN ? = 'pending'
                        THEN NULL ELSE last_error_detail END,
                    version = version + 1, updated_at = CURRENT_TIMESTAMP
                WHERE id = ? AND status IN ('created', 'pending')
                """,
                (
                    intent_status,
                    intent_status,
                    normalized,
                    f"provider_{normalized}",
                    normalized,
                    normalized,
                    int(intent_id),
                ),
            )
        if normalized == "succeeded":
            _queue_payment_completion(conn, int(intent_id))
        elif normalized in {"pending", "ambiguous"} and auto_check_seconds is not None:
            state = "active"
            conn.execute(
                """
                INSERT INTO payment_auto_checks(
                    payment_intent_id, provider_id, state, next_check_at
                ) SELECT id, provider_id, ?, ? FROM payment_intents WHERE id = ?
                ON CONFLICT(payment_intent_id) DO UPDATE SET
                    state = excluded.state,
                    next_check_at = excluded.next_check_at,
                    claim_token = NULL, claim_expires_at = NULL,
                    version = payment_auto_checks.version + 1,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (
                    state,
                    _utc_text(delay_seconds=int(auto_check_seconds)),
                    int(intent_id),
                ),
            )
        elif normalized == "pending":
            conn.execute(
                """
                UPDATE payment_auto_checks SET state = 'canceled',
                    next_check_at = NULL, claim_token = NULL,
                    claim_expires_at = NULL,
                    version = version + 1, updated_at = CURRENT_TIMESTAMP
                WHERE payment_intent_id = ?
                """,
                (int(intent_id),),
            )
        elif normalized in {"canceled", "failed"}:
            conn.execute(
                """
                UPDATE payment_auto_checks SET state = ?, next_check_at = NULL,
                    claim_token = NULL, claim_expires_at = NULL,
                    version = version + 1, updated_at = CURRENT_TIMESTAMP
                WHERE payment_intent_id = ?
                """,
                ("canceled" if normalized == "canceled" else "exhausted", int(intent_id)),
            )
        if normalized in {"failed", "canceled"}:
            release_failed_payment_stock(conn, intent["order_id"])
        result = _intent_row(conn, int(intent_id))
    if result is None:
        raise RuntimeError("payment intent disappeared after provider creation")
    return result


def record_provider_check_result(
    intent_id: int,
    *,
    status: str,
    amount_minor: int | None,
    currency: str | None,
    provider_payment_id: str | None = None,
    metadata_json: str = "{}",
    claim_token: str | None = None,
    next_check_seconds: int = 120,
) -> dict[str, Any]:
    normalized = str(status)
    if normalized not in {"pending", "succeeded", "canceled", "failed"}:
        raise ValueError("unsupported provider check status")
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        intent = _intent_row(conn, int(intent_id))
        if intent is None:
            raise KeyError("payment intent not found")
        if intent["status"] == "confirmed":
            return intent
        if intent["status"] == "provider_confirmed" and normalized != "succeeded":
            _queue_payment_completion(conn, int(intent_id), claim_token=claim_token)
            current = _intent_row(conn, int(intent_id))
            if current is None:
                raise RuntimeError("provider-confirmed payment intent disappeared")
            return current
        if normalized == "succeeded":
            if amount_minor is None or currency is None:
                raise ValueError("successful provider result requires amount and currency")
            if (
                int(amount_minor) != int(intent["charge_amount_minor"])
                or str(currency).upper() != str(intent["charge_currency"])
            ):
                raise ValueError("provider confirmation amount or currency mismatch")
        if claim_token is not None:
            check = conn.execute(
                "SELECT * FROM payment_auto_checks WHERE payment_intent_id = ?",
                (int(intent_id),),
            ).fetchone()
            if check is None or str(check["claim_token"] or "") != str(claim_token):
                raise RuntimeError("payment auto-check claim was lost")
        provider = conn.execute(
            "SELECT * FROM payment_provider_orders WHERE payment_intent_id = ?",
            (int(intent_id),),
        ).fetchone()
        if provider is None:
            raise KeyError("provider order not found")
        if (
            provider["provider_payment_id"] is not None
            and provider_payment_id is not None
            and str(provider["provider_payment_id"]) != str(provider_payment_id)
        ):
            raise ValueError("provider payment identity mismatch")
        conn.execute(
            """
            UPDATE payment_provider_orders
            SET provider_payment_id = COALESCE(provider_payment_id, ?),
                status = ?, metadata_json = ?, last_checked_at = CURRENT_TIMESTAMP,
                confirmed_at = CASE WHEN ? = 'succeeded'
                    THEN CURRENT_TIMESTAMP ELSE confirmed_at END,
                version = version + 1, updated_at = CURRENT_TIMESTAMP
            WHERE payment_intent_id = ?
            """,
            (
                provider_payment_id,
                normalized,
                str(metadata_json),
                normalized,
                int(intent_id),
            ),
        )
        intent_status = {
            "pending": "pending",
            "succeeded": "provider_confirmed",
            "canceled": "canceled",
            "failed": "failed",
        }[normalized]
        if normalized == "succeeded":
            conn.execute(
                """
                UPDATE payment_intents SET status = 'provider_confirmed',
                    provider_confirmed_at = CURRENT_TIMESTAMP,
                    canceled_at = NULL, last_error_code = NULL,
                    last_error_detail = NULL,
                    version = version + 1, updated_at = CURRENT_TIMESTAMP
                WHERE id = ? AND status IN (
                    'created', 'pending', 'canceled', 'failed',
                    'provider_confirmed'
                )
                """,
                (int(intent_id),),
            )
        else:
            conn.execute(
                """
                UPDATE payment_intents SET status = ?,
                    canceled_at = CASE WHEN ? = 'canceled'
                        THEN CURRENT_TIMESTAMP ELSE canceled_at END,
                    last_error_code = CASE WHEN ? = 'failed'
                        THEN 'provider_failed'
                        WHEN ? = 'pending' THEN NULL ELSE last_error_code END,
                    last_error_detail = CASE WHEN ? = 'pending'
                        THEN NULL ELSE last_error_detail END,
                    version = version + 1, updated_at = CURRENT_TIMESTAMP
                WHERE id = ? AND status IN ('created', 'pending')
                """,
                (
                    intent_status,
                    intent_status,
                    intent_status,
                    intent_status,
                    intent_status,
                    int(intent_id),
                ),
            )
        check_state = {
            "pending": "active",
            "succeeded": "provider_succeeded",
            "canceled": "canceled",
            "failed": "exhausted",
        }[normalized]
        if normalized == "succeeded":
            _queue_payment_completion(conn, int(intent_id), claim_token=claim_token)
        conn.execute(
            """
            UPDATE payment_auto_checks
            SET state = ?, check_attempts = check_attempts + 1,
                last_check_at = CURRENT_TIMESTAMP,
                next_check_at = CASE WHEN ? = 'active' THEN ? ELSE NULL END,
                claim_token = NULL, claim_expires_at = NULL,
                last_error_code = NULL, last_error_detail = NULL,
                version = version + 1, updated_at = CURRENT_TIMESTAMP
            WHERE payment_intent_id = ?
              AND (claim_token IS NULL OR claim_token = ?)
            """,
            (
                check_state,
                check_state,
                _utc_text(delay_seconds=int(next_check_seconds)),
                int(intent_id),
                claim_token,
            ),
        )
        if normalized in {"failed", "canceled"}:
            release_failed_payment_stock(conn, intent["order_id"])
        result = _intent_row(conn, int(intent_id))
    if result is None:
        raise RuntimeError("payment intent disappeared after provider check")
    return result


def _current_balance(conn: sqlite3.Connection, user_id: int, currency: str) -> int:
    row = conn.execute(
        """
        SELECT COALESCE(SUM(delta_minor), 0) AS balance
        FROM balance_operations WHERE user_id = ? AND currency = ?
        """,
        (int(user_id), str(currency)),
    ).fetchone()
    return int(row["balance"] or 0)


def _append_balance_operation(
    conn: sqlite3.Connection,
    *,
    user_id: int,
    operation_type: str,
    currency: str,
    delta_minor: int,
    reference_id: str,
    idempotency_key: str,
) -> tuple[dict[str, Any], bool]:
    existing = conn.execute(
        """
        SELECT * FROM balance_operations
        WHERE user_id = ? AND currency = ? AND idempotency_key = ?
        """,
        (int(user_id), str(currency), str(idempotency_key)),
    ).fetchone()
    if existing:
        return dict(existing), False
    before = _current_balance(conn, int(user_id), str(currency))
    after = before + int(delta_minor)
    if after < 0:
        raise ValueError("insufficient balance")
    operation_id = f"bal_{uuid.uuid4().hex}"
    cursor = conn.execute(
        """
        INSERT INTO balance_operations(
            operation_id, user_id, operation_type, currency, delta_minor,
            balance_after_minor, reference_type, reference_id, idempotency_key
        ) VALUES (?, ?, ?, ?, ?, ?, 'payment_intent', ?, ?)
        """,
        (
            operation_id,
            int(user_id),
            str(operation_type),
            str(currency),
            int(delta_minor),
            after,
            str(reference_id),
            str(idempotency_key),
        ),
    )
    row = conn.execute(
        "SELECT * FROM balance_operations WHERE id = ?", (int(cursor.lastrowid),)
    ).fetchone()
    return dict(row), True


def finalize_payment_intent_record(
    intent_id: int,
    *,
    confirmed_event_record: Mapping[str, Any] | None,
    duplicate_event_records=(),
) -> tuple[dict[str, Any], bool, str]:
    """Apply all core financial effects and the Order event in one transaction."""
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        intent = _intent_row(conn, int(intent_id))
        if intent is None:
            raise KeyError("payment intent not found")
        if intent["status"] == "confirmed":
            return intent, False, "already_confirmed"
        if intent["status"] != "provider_confirmed":
            raise ValueError("provider has not confirmed this payment intent")
        if intent.get("provider_status") != "succeeded":
            raise ValueError("provider order is not succeeded")
        if (
            int(intent.get("provider_amount_minor") or 0)
            != int(intent["charge_amount_minor"])
            or str(intent.get("provider_currency") or "")
            != str(intent["charge_currency"])
        ):
            raise ValueError("provider order snapshot does not match payment intent")
        order: dict[str, Any] | None = None
        if intent["purpose"] == "order_payment":
            order = _order_row(conn, int(intent["order_id"]))
            if order is None:
                raise RuntimeError("payment Order disappeared")
            if int(order["user_id"]) != int(intent["user_id"]):
                raise ValueError("payment intent owner does not match Order owner")
            if (
                int(order["payable_amount_minor"]) != int(intent["amount_minor"])
                or str(order["currency"]) != str(intent["currency"])
            ):
                raise ValueError("payment intent amount does not match Order snapshot")
            if order["payment_status"] == "confirmed":
                winner = conn.execute(
                    "SELECT id FROM payment_intents WHERE order_id = ? AND status = 'confirmed'",
                    (int(order["id"]),),
                ).fetchone()
                if winner and int(winner["id"]) != int(intent_id):
                    conn.execute(
                        """
                        UPDATE payment_intents SET status = 'failed',
                            last_error_code = 'duplicate_external_confirmation',
                            last_error_detail = 'Another intent already completed this Order.',
                            version = version + 1, updated_at = CURRENT_TIMESTAMP
                        WHERE id = ? AND status = 'provider_confirmed'
                        """,
                        (int(intent_id),),
                    )
                    conn.execute(
                        """
                        UPDATE payment_auto_checks SET state = 'exhausted',
                            next_check_at = NULL, claim_token = NULL,
                            claim_expires_at = NULL,
                            last_error_code = 'duplicate_external_confirmation',
                            last_error_detail = 'Another intent already completed this Order.',
                            version = version + 1, updated_at = CURRENT_TIMESTAMP
                        WHERE payment_intent_id = ?
                        """,
                        (int(intent_id),),
                    )
                    result = _intent_row(conn, int(intent_id))
                    if result is None:
                        raise RuntimeError("duplicate payment intent disappeared")
                    for notice in duplicate_event_records:
                        insert_outbox_event_record(dict(notice), conn=conn)
                    return result, False, "confirmed_by_other_intent"
                return intent, False, "already_confirmed"
            if order["payment_status"] != "pending":
                raise ValueError("Order is not awaiting payment finalization")
            if str(intent["provider_id"]) == "balance":
                if _current_balance(
                    conn, int(intent["user_id"]), str(intent["currency"])
                ) < int(intent["amount_minor"]):
                    conn.execute(
                        """
                        UPDATE payment_provider_orders SET status = 'failed',
                            version = version + 1, updated_at = CURRENT_TIMESTAMP
                        WHERE payment_intent_id = ?
                        """,
                        (int(intent_id),),
                    )
                    conn.execute(
                        """
                        UPDATE payment_intents SET status = 'failed',
                            last_error_code = 'insufficient_balance',
                            last_error_detail = 'The available balance changed before completion.',
                            version = version + 1, updated_at = CURRENT_TIMESTAMP
                        WHERE id = ? AND status = 'provider_confirmed'
                        """,
                        (int(intent_id),),
                    )
                    conn.execute(
                        """
                        UPDATE payment_auto_checks SET state = 'exhausted',
                            next_check_at = NULL, claim_token = NULL,
                            claim_expires_at = NULL,
                            last_error_code = 'insufficient_balance',
                            version = version + 1, updated_at = CURRENT_TIMESTAMP
                        WHERE payment_intent_id = ?
                        """,
                        (int(intent_id),),
                    )
                    release_failed_payment_stock(conn, order["id"])
                    result = _intent_row(conn, int(intent_id))
                    if result is None:
                        raise RuntimeError("failed balance payment intent disappeared")
                    return result, False, "insufficient_balance"
                if not consume_order_stock(conn, order, actor_id=intent["user_id"]):
                    conn.execute("UPDATE payment_provider_orders SET status='failed', version=version+1 WHERE payment_intent_id=?", (intent_id,))
                    conn.execute("UPDATE payment_intents SET status='failed', last_error_code='stock_unavailable', version=version+1 WHERE id=?", (intent_id,))
                    conn.execute("UPDATE payment_auto_checks SET state='exhausted', claim_token=NULL, claim_expires_at=NULL, next_check_at=NULL, last_error_code='stock_unavailable', version=version+1 WHERE payment_intent_id=?", (intent_id,))
                    release_failed_payment_stock(conn, order["id"])
                    return _intent_row(conn, intent_id), False, "stock_unavailable"
                operation, created = _append_balance_operation(
                    conn,
                    user_id=int(intent["user_id"]),
                    operation_type="order_debit",
                    currency=str(intent["currency"]),
                    delta_minor=-int(intent["amount_minor"]),
                    reference_id=str(intent["intent_id"]),
                    idempotency_key=f"order-debit:{intent['intent_id']}",
                )
                conn.execute(
                    """
                    INSERT OR IGNORE INTO payment_effects(
                        payment_intent_id, effect_key, status, amount_minor,
                        currency, reference_type, reference_id
                    ) VALUES (?, 'balance_debit', ?, ?, ?, 'balance_operation', ?)
                    """,
                    (
                        int(intent_id),
                        "applied" if created else "skipped",
                        int(intent["amount_minor"]),
                        str(intent["currency"]),
                        str(operation["operation_id"]),
                    ),
                )
            promo = conn.execute(
                """
                SELECT * FROM promo_redemptions
                WHERE order_id = ? AND status IN ('reserved', 'applied')
                ORDER BY id DESC LIMIT 1
                """,
                (int(order["id"]),),
            ).fetchone()
            if promo:
                applied = str(promo["status"]) == "reserved"
                if applied:
                    conn.execute(
                        """
                        UPDATE promo_redemptions SET status = 'applied',
                            applied_at = CURRENT_TIMESTAMP
                        WHERE id = ? AND status = 'reserved'
                        """,
                        (int(promo["id"]),),
                    )
                    from .db_marketing import mark_coupon_redeemed

                    mark_coupon_redeemed(conn, order_id=int(order["id"]))
                conn.execute(
                    """
                    INSERT OR IGNORE INTO payment_effects(
                        payment_intent_id, effect_key, status, amount_minor,
                        currency, reference_type, reference_id
                    ) VALUES (?, 'promotion', ?, ?, ?, 'promo_redemption', ?)
                    """,
                    (
                        int(intent_id),
                        "applied" if applied else "skipped",
                        int(promo["discount_amount_minor"]),
                        str(promo["currency"]),
                        str(promo["id"]),
                    ),
                )
            else:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO payment_effects(
                        payment_intent_id, effect_key, status, metadata_json
                    ) VALUES (?, 'promotion', 'skipped', '{"reason":"not_applied"}')
                    """,
                    (int(intent_id),),
                )
            if confirmed_event_record is None:
                raise ValueError("Order payment finalization requires a durable event")
            stock_ready = intent["provider_id"] == "balance" or consume_order_stock(conn, order, actor_id=intent["user_id"])
            conn.execute(
                """
                UPDATE orders SET payment_status = 'confirmed',
                    fulfillment_status = CASE WHEN ? THEN 'queued' ELSE 'awaiting_external' END,
                    stock_status = CASE WHEN ? THEN stock_status ELSE 'shortage' END,
                    payment_confirmed_at = CURRENT_TIMESTAMP,
                    diagnostic_error_code = CASE WHEN ? THEN NULL ELSE 'stock_unavailable' END, diagnostic_error_detail = NULL,
                    version = version + 1, updated_at = CURRENT_TIMESTAMP
                WHERE id = ? AND payment_status = 'pending'
                """,
                (stock_ready, stock_ready, stock_ready, int(order["id"])),
            )
            conn.execute("UPDATE order_items SET fulfillment_status = ?, diagnostic_error_code = ?, version = version + 1 WHERE order_id = ? AND fulfillment_status = 'not_started'", ("queued" if stock_ready else "awaiting_external", None if stock_ready else "stock_unavailable", order["id"]))
            from .db_marketing import apply_paid_order_marketing_effects

            apply_paid_order_marketing_effects(
                conn,
                payment_intent_id=int(intent_id),
                order_id=int(order["id"]),
            )
            insert_outbox_event_record(dict(confirmed_event_record), conn=conn)
            conn.execute(
                """
                UPDATE payment_intents SET status = 'canceled',
                    canceled_at = CURRENT_TIMESTAMP,
                    last_error_code = 'another_intent_confirmed',
                    version = version + 1, updated_at = CURRENT_TIMESTAMP
                WHERE order_id = ? AND id != ? AND status IN ('created', 'pending')
                """,
                (int(order["id"]), int(intent_id)),
            )
        else:
            operation, created = _append_balance_operation(
                conn,
                user_id=int(intent["user_id"]),
                operation_type="payment_topup",
                currency=str(intent["currency"]),
                delta_minor=int(intent["amount_minor"]),
                reference_id=str(intent["intent_id"]),
                idempotency_key=f"payment-topup:{intent['intent_id']}",
            )
            conn.execute(
                """
                INSERT OR IGNORE INTO payment_effects(
                    payment_intent_id, effect_key, status, amount_minor,
                    currency, reference_type, reference_id
                ) VALUES (?, 'balance_topup', ?, ?, ?, 'balance_operation', ?)
                """,
                (
                    int(intent_id),
                    "applied" if created else "skipped",
                    int(intent["amount_minor"]),
                    str(intent["currency"]),
                    str(operation["operation_id"]),
                ),
            )
        conn.execute(
            """
            INSERT OR IGNORE INTO payment_effects(
                payment_intent_id, effect_key, status, amount_minor,
                currency, reference_type, reference_id
            ) VALUES (?, 'financial_completion', 'applied', ?, ?,
                      'payment_intent', ?)
            """,
            (
                int(intent_id),
                int(intent["amount_minor"]),
                str(intent["currency"]),
                str(intent["intent_id"]),
            ),
        )
        conn.execute(
            """
            UPDATE payment_intents SET status = 'confirmed',
                finalized_at = CURRENT_TIMESTAMP,
                last_error_code = NULL, last_error_detail = NULL,
                version = version + 1, updated_at = CURRENT_TIMESTAMP
            WHERE id = ? AND status = 'provider_confirmed'
            """,
            (int(intent_id),),
        )
        conn.execute(
            """
            UPDATE payment_auto_checks SET state = 'completed',
                completion_attempts = completion_attempts + 1,
                next_check_at = NULL, claim_token = NULL, claim_expires_at = NULL,
                last_error_code = NULL, last_error_detail = NULL,
                version = version + 1, updated_at = CURRENT_TIMESTAMP
            WHERE payment_intent_id = ?
            """,
            (int(intent_id),),
        )
        result = _intent_row(conn, int(intent_id))
    if result is None:
        raise RuntimeError("payment intent disappeared after financial completion")
    return result, True, "confirmed"


def get_user_balances_record(user_id: int) -> list[dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT currency, SUM(delta_minor) AS balance_minor,
                   COUNT(*) AS operation_count, MAX(created_at) AS updated_at
            FROM balance_operations WHERE user_id = ?
            GROUP BY currency ORDER BY currency
            """,
            (int(user_id),),
        ).fetchall()
    return [
        {
            "currency": str(row["currency"]),
            "balance_minor": int(row["balance_minor"] or 0),
            "operation_count": int(row["operation_count"] or 0),
            "updated_at": row["updated_at"],
        }
        for row in rows
    ]


def get_user_balance_record(user_id: int, currency: str) -> int:
    with get_db() as conn:
        return _current_balance(conn, int(user_id), str(currency))


def list_balance_operation_records(
    user_id: int,
    *,
    offset: int = 0,
    limit: int = 25,
) -> tuple[list[dict[str, Any]], int]:
    safe_offset, safe_limit = _bounded_page(offset, limit)
    with get_db() as conn:
        total = conn.execute(
            "SELECT COUNT(*) AS count FROM balance_operations WHERE user_id = ?",
            (int(user_id),),
        ).fetchone()
        rows = conn.execute(
            """
            SELECT * FROM balance_operations WHERE user_id = ?
            ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?
            """,
            (int(user_id), safe_limit, safe_offset),
        ).fetchall()
    return [dict(row) for row in rows], int(total["count"])


def create_promo_code_record(record: Mapping[str, Any]) -> dict[str, Any]:
    with get_db() as conn:
        cursor = conn.execute(
            """
            INSERT INTO promo_codes(
                code, discount_percent, scope_type, scope_id,
                starts_at, expires_at, global_limit, is_active,
                created_by_user_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(record["code"]),
                int(record["discount_percent"]),
                str(record["scope_type"]),
                record.get("scope_id"),
                record.get("starts_at"),
                record.get("expires_at"),
                record.get("global_limit"),
                int(bool(record.get("is_active", True))),
                record.get("created_by_user_id"),
            ),
        )
        row = conn.execute(
            "SELECT * FROM promo_codes WHERE id = ?", (int(cursor.lastrowid),)
        ).fetchone()
    return dict(row)


def update_promo_code_record(
    promo_id: int,
    updates: Mapping[str, Any],
    *,
    expected_version: int | None = None,
) -> dict[str, Any] | None:
    allowed = {
        "discount_percent",
        "scope_type",
        "scope_id",
        "starts_at",
        "expires_at",
        "global_limit",
        "is_active",
        "is_archived",
    }
    unknown = set(updates) - allowed
    if unknown:
        raise ValueError(f"unsupported promo fields: {sorted(unknown)}")
    if not updates:
        return get_promo_code_record(promo_id=promo_id)
    assignments = [f"{key} = ?" for key in updates]
    params: list[Any] = [updates[key] for key in updates]
    where = "id = ?"
    params.append(int(promo_id))
    if expected_version is not None:
        where += " AND version = ?"
        params.append(int(expected_version))
    with get_db() as conn:
        cursor = conn.execute(
            f"UPDATE promo_codes SET {', '.join(assignments)}, "
            "version = version + 1, updated_at = CURRENT_TIMESTAMP "
            f"WHERE {where}",
            params,
        )
        if cursor.rowcount == 0:
            return None
        row = conn.execute(
            "SELECT * FROM promo_codes WHERE id = ?", (int(promo_id),)
        ).fetchone()
    return dict(row)


def get_promo_code_record(
    *,
    promo_id: int | None = None,
    code: str | None = None,
) -> dict[str, Any] | None:
    if promo_id is None and not str(code or "").strip():
        raise ValueError("promo identity is required")
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM promo_codes WHERE "
            + ("id = ?" if promo_id is not None else "code = ? COLLATE NOCASE"),
            (int(promo_id) if promo_id is not None else str(code),),
        ).fetchone()
    return dict(row) if row else None


def list_promo_code_records(
    *,
    include_archived: bool = False,
    offset: int = 0,
    limit: int = 25,
) -> tuple[list[dict[str, Any]], int]:
    where = "1 = 1" if include_archived else "is_archived = 0"
    safe_offset, safe_limit = _bounded_page(offset, limit)
    with get_db() as conn:
        total = conn.execute(
            f"SELECT COUNT(*) AS count FROM promo_codes WHERE {where}"
        ).fetchone()
        rows = conn.execute(
            f"""
            SELECT promo.*,
                   (SELECT COUNT(*) FROM promo_redemptions
                    WHERE promo_code_id = promo.id AND status = 'applied')
                       AS applied_count,
                   (SELECT COUNT(*) FROM promo_redemptions
                    WHERE promo_code_id = promo.id AND status = 'reserved')
                       AS reserved_count
            FROM promo_codes AS promo WHERE {where}
            ORDER BY is_archived, created_at DESC, id DESC LIMIT ? OFFSET ?
            """,
            (safe_limit, safe_offset),
        ).fetchall()
    return [dict(row) for row in rows], int(total["count"])


def create_promo_link_visit_record(
    *,
    visit_id: str,
    promo_code_id: int,
    user_id: int,
    source: str,
    source_reference: str,
) -> dict[str, Any]:
    with get_db() as conn:
        conn.execute(
            """
            INSERT OR IGNORE INTO promo_link_visits(
                visit_id, promo_code_id, user_id, source, source_reference
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (
                str(visit_id),
                int(promo_code_id),
                int(user_id),
                str(source),
                str(source_reference),
            ),
        )
        row = conn.execute(
            "SELECT * FROM promo_link_visits WHERE visit_id = ?", (str(visit_id),)
        ).fetchone()
    return dict(row)


def get_promo_link_visit_record(visit_id: str, user_id: int) -> dict[str, Any] | None:
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM promo_link_visits WHERE visit_id=? AND user_id=?", (visit_id, user_id),
        ).fetchone()
    return dict(row) if row else None


def get_pending_promo_visit_record(user_id: int) -> dict[str, Any] | None:
    with get_db() as conn:
        row = conn.execute(
            """
            SELECT visit.*, promo.code, promo.discount_percent,
                   promo.scope_type, promo.scope_id
            FROM promo_link_visits AS visit
            JOIN promo_codes AS promo ON promo.id = visit.promo_code_id
            WHERE visit.user_id = ? AND visit.converted_order_id IS NULL
              AND promo.is_active = 1 AND promo.is_archived = 0
              AND (promo.starts_at IS NULL OR promo.starts_at <= CURRENT_TIMESTAMP)
              AND (promo.expires_at IS NULL OR promo.expires_at > CURRENT_TIMESTAMP)
            ORDER BY visit.created_at DESC, visit.id DESC LIMIT 1
            """,
            (int(user_id),),
        ).fetchone()
    return dict(row) if row else None


def list_payment_effect_records(intent_id: int) -> list[dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM payment_effects WHERE payment_intent_id = ? ORDER BY id",
            (int(intent_id),),
        ).fetchall()
    return [dict(row) for row in rows]


def list_due_payment_check_records(
    *, limit: int = 50, local_only: bool = False,
) -> list[dict[str, Any]]:
    safe_limit = min(max(int(limit), 1), 500)
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT check_row.payment_intent_id, check_row.version
            FROM payment_auto_checks AS check_row
            JOIN payment_intents AS intent ON intent.id = check_row.payment_intent_id
            WHERE check_row.state IN ('active', 'provider_succeeded', 'completion_failed')
              AND (? = 0 OR intent.status = 'provider_confirmed')
              AND (check_row.next_check_at IS NULL OR check_row.next_check_at <= CURRENT_TIMESTAMP)
              AND (check_row.claim_expires_at IS NULL OR check_row.claim_expires_at <= CURRENT_TIMESTAMP)
            ORDER BY COALESCE(check_row.next_check_at, check_row.created_at), check_row.payment_intent_id
            LIMIT ?
            """,
            (int(local_only), safe_limit),
        ).fetchall()
    return [dict(row) for row in rows]


def claim_payment_check_record(
    intent_id: int,
    *,
    expected_version: int,
    claim_token: str,
    lease_seconds: int = 120,
) -> dict[str, Any] | None:
    with get_db() as conn:
        cursor = conn.execute(
            """
            UPDATE payment_auto_checks SET claim_token = ?,
                claim_expires_at = ?, version = version + 1,
                updated_at = CURRENT_TIMESTAMP
            WHERE payment_intent_id = ? AND version = ?
              AND state IN ('active', 'provider_succeeded', 'completion_failed')
              AND (next_check_at IS NULL OR next_check_at <= CURRENT_TIMESTAMP)
              AND (claim_expires_at IS NULL OR claim_expires_at <= CURRENT_TIMESTAMP)
            """,
            (
                str(claim_token),
                _utc_text(delay_seconds=max(int(lease_seconds), 30)),
                int(intent_id),
                int(expected_version),
            ),
        )
        if cursor.rowcount == 0:
            return None
        row = conn.execute(
            """
            SELECT check_row.*, intent.status AS intent_status,
                   intent.provider_id, provider.provider_payment_id,
                   provider.metadata_json
            FROM payment_auto_checks AS check_row
            JOIN payment_intents AS intent ON intent.id = check_row.payment_intent_id
            LEFT JOIN payment_provider_orders AS provider
              ON provider.payment_intent_id = intent.id
            WHERE check_row.payment_intent_id = ?
            """,
            (int(intent_id),),
        ).fetchone()
    return dict(row) if row else None


def fail_payment_check_record(
    intent_id: int,
    *,
    claim_token: str,
    error_code: str,
    error_detail: str,
    retry_delay_seconds: int,
    terminal: bool = False,
) -> dict[str, Any] | None:
    with get_db() as conn:
        cursor = conn.execute(
            """
            UPDATE payment_auto_checks SET
                state = CASE WHEN ? THEN 'exhausted' ELSE 'active' END,
                check_attempts = check_attempts + 1,
                last_check_at = CURRENT_TIMESTAMP,
                next_check_at = CASE WHEN ? THEN NULL ELSE ? END,
                last_error_code = ?, last_error_detail = ?,
                claim_token = NULL, claim_expires_at = NULL,
                version = version + 1, updated_at = CURRENT_TIMESTAMP
            WHERE payment_intent_id = ? AND claim_token = ?
            """,
            (
                int(bool(terminal)),
                int(bool(terminal)),
                _utc_text(delay_seconds=int(retry_delay_seconds)),
                str(error_code)[:128],
                str(error_detail)[:512],
                int(intent_id),
                str(claim_token),
            ),
        )
        if cursor.rowcount == 0:
            return None
        row = conn.execute(
            "SELECT * FROM payment_auto_checks WHERE payment_intent_id = ?",
            (int(intent_id),),
        ).fetchone()
    return dict(row)


def fail_payment_completion_record(
    intent_id: int,
    *,
    claim_token: str | None,
    error_code: str,
    error_detail: str,
    retry_delay_seconds: int,
) -> dict[str, Any] | None:
    """Release a failed Core-finalization lease without losing provider finality."""
    with get_db() as conn:
        cursor = conn.execute(
            """
            UPDATE payment_auto_checks SET state = 'completion_failed',
                completion_attempts = completion_attempts + 1,
                next_check_at = ?, last_error_code = ?, last_error_detail = ?,
                claim_token = NULL, claim_expires_at = NULL,
                version = version + 1, updated_at = CURRENT_TIMESTAMP
            WHERE payment_intent_id = ?
              AND (claim_token IS NULL OR claim_token = ?)
              AND EXISTS (SELECT 1 FROM payment_intents
                          WHERE id = payment_intent_id AND status = 'provider_confirmed')
            """,
            (
                _utc_text(delay_seconds=int(retry_delay_seconds)),
                str(error_code)[:128],
                str(error_detail)[:512],
                int(intent_id),
                claim_token,
            ),
        )
        if cursor.rowcount == 0:
            return None
        row = conn.execute(
            "SELECT * FROM payment_auto_checks WHERE payment_intent_id = ?",
            (int(intent_id),),
        ).fetchone()
    return dict(row) if row else None


def recover_stale_provider_order_creations(*, stale_seconds: int = 120, limit: int = 100) -> int:
    """Turn abandoned provider-creation claims into bounded retry work."""
    safe_seconds = min(max(int(stale_seconds), 30), 3600)
    cutoff = f"-{safe_seconds} seconds"
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        intent_ids = [
            int(row["payment_intent_id"])
            for row in conn.execute(
                """
                SELECT provider.payment_intent_id
                FROM payment_provider_orders AS provider
                JOIN payment_intents AS intent
                  ON intent.id = provider.payment_intent_id
                WHERE provider.status = 'creating'
                  AND intent.status = 'pending'
                  AND provider.updated_at <= datetime('now', ?)
                ORDER BY provider.updated_at, provider.id LIMIT ?
                """,
                (cutoff, min(max(int(limit), 1), 500)),
            ).fetchall()
        ]
        for intent_id in intent_ids:
            conn.execute(
                """
                UPDATE payment_provider_orders
                SET status = 'ambiguous', version = version + 1,
                    updated_at = CURRENT_TIMESTAMP
                WHERE payment_intent_id = ? AND status = 'creating'
                """,
                (intent_id,),
            )
            conn.execute(
                """
                UPDATE payment_intents
                SET last_error_code = 'provider_creation_interrupted',
                    last_error_detail = 'Provider creation was interrupted and queued for recovery.',
                    version = version + 1, updated_at = CURRENT_TIMESTAMP
                WHERE id = ? AND status = 'pending'
                """,
                (intent_id,),
            )
            conn.execute(
                """
                INSERT INTO payment_auto_checks(
                    payment_intent_id, provider_id, state, next_check_at,
                    last_error_code, last_error_detail
                ) SELECT id, provider_id, 'active', CURRENT_TIMESTAMP,
                         'provider_creation_interrupted',
                         'Provider creation was interrupted and queued for recovery.'
                  FROM payment_intents WHERE id = ?
                ON CONFLICT(payment_intent_id) DO UPDATE SET
                    state = 'active', next_check_at = CURRENT_TIMESTAMP,
                    claim_token = NULL, claim_expires_at = NULL,
                    last_error_code = excluded.last_error_code,
                    last_error_detail = excluded.last_error_detail,
                    version = payment_auto_checks.version + 1,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (intent_id,),
            )
    return len(intent_ids)


def recover_payment_check_claims() -> int:
    with get_db() as conn:
        cursor = conn.execute(
            """
            UPDATE payment_auto_checks SET claim_token = NULL,
                claim_expires_at = NULL, version = version + 1,
                updated_at = CURRENT_TIMESTAMP
            WHERE claim_token IS NOT NULL AND claim_expires_at <= CURRENT_TIMESTAMP
              AND state IN ('active', 'provider_succeeded', 'completion_failed')
            """
        )
    return int(cursor.rowcount)


__all__ = [
    name
    for name in globals()
    if name.endswith("_record")
    or name.endswith("_records")
    or name.startswith(("get_", "list_", "create_", "update_", "apply_", "confirm_", "cancel_", "expire_", "prepare_", "settle_", "record_", "finalize_", "claim_", "fail_", "recover_", "commerce_"))
]
