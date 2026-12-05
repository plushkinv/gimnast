"""Atomic per-Offer stock, immutable movements and item reservations."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

from .connection import get_db
from .db_carts import commerce_fingerprint

MAX_STOCK = 1_000_000_000
DEFAULT_RESERVATION_SECONDS = 1800
MIN_RESERVATION_SECONDS = 300
MAX_RESERVATION_SECONDS = 86400


STOCK_ERROR_CODES = frozenset({
    "stock_invalid_quantity", "stock_version_conflict", "stock_reason_required", "stock_invalid_key",
    "stock_idempotency_conflict", "stock_below_reserved", "stock_mode_in_use", "stock_mode_changed",
    "stock_unavailable", "stock_invalid_duration", "stock_order_not_paid_shortage", "stock_reservation_expired",
})


class StockError(ValueError):
    """A safe inventory rejection code shared by all adapters."""


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def stock_record(conn: sqlite3.Connection, offer_id: int) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM offer_stock WHERE offer_id = ?", (offer_id,)).fetchone()
    result = dict(row) if row else {"offer_id": offer_id, "enabled": 0, "on_hand": 0, "reserved": 0, "version": 0}
    result["enabled"] = bool(result["enabled"])
    result["available"] = result["on_hand"] - result["reserved"] if result["enabled"] else None
    return result


def get_stock_record(offer_id: int) -> dict[str, Any]:
    with get_db() as conn:
        if conn.execute("SELECT 1 FROM offers WHERE id = ?", (offer_id,)).fetchone() is None:
            raise KeyError("offer is unavailable")
        return stock_record(conn, offer_id)


def _movement(conn, *, offer_id, key, kind, delta_on_hand=0, delta_reserved=0,
              actor_id=None, reason, reservation_id=None, request_fingerprint=None):
    state = stock_record(conn, offer_id)
    conn.execute("""INSERT INTO stock_movements(offer_id, operation_key, kind,
        delta_on_hand, delta_reserved, actor_id, reason, reservation_id,
        request_fingerprint, result_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (offer_id, key, kind, delta_on_hand, delta_reserved, actor_id, reason,
         reservation_id, request_fingerprint, json.dumps(state, sort_keys=True)))
    return state


def _open_obligation(conn, offer_id):
    return conn.execute("""SELECT 1 FROM order_items AS item JOIN orders ON orders.id = item.order_id
        WHERE item.offer_id = ? AND orders.checkout_status NOT IN ('canceled', 'expired')
          AND (orders.payment_status NOT IN ('confirmed', 'not_required')
               OR orders.stock_status = 'shortage'
               OR item.fulfillment_status NOT IN ('completed', 'canceled')) LIMIT 1""", (offer_id,)).fetchone()


def update_stock_record(*, offer_id: int, enabled: bool, on_hand: int, expected_version: int,
                        actor_id: int, reason: str, idempotency_key: str) -> dict[str, Any]:
    if type(enabled) is not bool or type(on_hand) is not int or not 0 <= on_hand <= MAX_STOCK:
        raise StockError("stock_invalid_quantity")
    if type(expected_version) is not int or expected_version < 0:
        raise StockError("stock_version_conflict")
    if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 500:
        raise StockError("stock_reason_required")
    if not isinstance(idempotency_key, str) or not 1 <= len(idempotency_key.strip()) <= 255:
        raise StockError("stock_invalid_key")
    fingerprint = commerce_fingerprint({"offer_id": offer_id, "enabled": enabled, "on_hand": on_hand,
        "expected_version": expected_version, "reason": reason})
    key = f"admin:{actor_id}:{idempotency_key}"
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        replay = conn.execute("SELECT * FROM stock_movements WHERE operation_key = ?", (key,)).fetchone()
        if replay:
            if replay["request_fingerprint"] != fingerprint:
                raise StockError("stock_idempotency_conflict")
            return json.loads(replay["result_json"])
        if conn.execute("SELECT 1 FROM offers WHERE id = ?", (offer_id,)).fetchone() is None:
            raise KeyError("offer is unavailable")
        current = stock_record(conn, offer_id)
        if current["version"] != expected_version:
            raise StockError("stock_version_conflict")
        if on_hand < current["reserved"]:
            raise StockError("stock_below_reserved")
        if enabled != current["enabled"] and (current["reserved"] or _open_obligation(conn, offer_id)):
            raise StockError("stock_mode_in_use")
        conn.execute("""INSERT INTO offer_stock(offer_id, enabled, on_hand, version)
            VALUES (?, ?, ?, 1) ON CONFLICT(offer_id) DO UPDATE SET enabled=excluded.enabled,
            on_hand=excluded.on_hand, version=offer_stock.version+1, updated_at=CURRENT_TIMESTAMP""",
            (offer_id, int(enabled), on_hand))
        return _movement(conn, offer_id=offer_id, key=key, kind="adjustment",
            delta_on_hand=on_hand-current["on_hand"], actor_id=actor_id, reason=reason.strip(),
            request_fingerprint=fingerprint)


def list_stock_movements_record(offer_id: int, *, offset=0, limit=25):
    with get_db() as conn:
        count = conn.execute("SELECT COUNT(*) FROM stock_movements WHERE offer_id=?", (offer_id,)).fetchone()[0]
        rows = conn.execute("""SELECT * FROM stock_movements WHERE offer_id=?
            ORDER BY id DESC LIMIT ? OFFSET ?""", (offer_id, min(max(limit, 1), 50), max(offset, 0))).fetchall()
        return [dict(row) for row in rows], count


def validate_stock_modes(conn, items):
    for item in items:
        if bool(item["stock_required"]) != stock_record(conn, item["offer_id"])["enabled"]:
            raise StockError("stock_mode_changed")


def _transition(conn, reservation, state, *, reason, actor_id=None):
    if reservation["status"] != "active":
        return
    quantity, offer_id = reservation["quantity"], reservation["offer_id"]
    consumed = state == "consumed"
    changed = conn.execute("""UPDATE stock_reservations SET status=?, settled_at=CURRENT_TIMESTAMP,
        settlement_reason=? WHERE reservation_id=? AND status='active'""",
        (state, reason, reservation["reservation_id"])).rowcount
    if not changed:
        return
    conn.execute("""UPDATE offer_stock SET reserved=reserved-?, on_hand=on_hand-?,
        version=version+1, updated_at=CURRENT_TIMESTAMP WHERE offer_id=?""",
        (quantity, quantity if consumed else 0, offer_id))
    _movement(conn, offer_id=offer_id, key=f"{state}:{reservation['reservation_id']}", kind=state,
        delta_on_hand=-quantity if consumed else 0, delta_reserved=-quantity,
        actor_id=actor_id, reason=reason, reservation_id=reservation["reservation_id"])


def release_order_stock(conn, order_id: int, *, reason: str, actor_id=None) -> int:
    rows = conn.execute("SELECT * FROM stock_reservations WHERE order_id=? AND status='active'", (order_id,)).fetchall()
    for row in rows:
        _transition(conn, row, "released", reason=reason, actor_id=actor_id)
    if rows:
        conn.execute("""UPDATE orders SET stock_status='released', version=version+1,
            updated_at=CURRENT_TIMESTAMP WHERE id=?""", (order_id,))
    return len(rows)


def _release_due(conn, *, limit=100):
    rows = conn.execute("""SELECT DISTINCT order_id FROM stock_reservations
        WHERE status='active' AND expires_at <= ? ORDER BY order_id LIMIT ?""", (_now(), limit)).fetchall()
    for row in rows:
        release_order_stock(conn, row["order_id"], reason="reservation_expired")
        # No invoice ever existed: the whole checkout can safely release its promo.
        if not conn.execute("SELECT 1 FROM payment_intents WHERE order_id=? LIMIT 1", (row["order_id"],)).fetchone():
            from .db_commerce import cancel_order_record
            cancel_order_record(row["order_id"], reason="stock_reservation_expired", conn=conn)
    return len(rows)


def expire_stock_reservations_record(*, limit=100):
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        return _release_due(conn, limit=min(max(limit, 1), 100))


def _reserve(conn, item, *, phase, expires_at, actor_id):
    reservation_id = f"stock:{item['id']}:{phase}"
    conn.execute("""INSERT INTO stock_reservations(reservation_id, order_id, order_item_id,
        offer_id, quantity, phase, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (reservation_id, item["order_id"], item["id"], item["offer_id"], item["quantity"], phase, expires_at))
    conn.execute("""UPDATE offer_stock SET reserved=reserved+?, version=version+1,
        updated_at=CURRENT_TIMESTAMP WHERE offer_id=?""", (item["quantity"], item["offer_id"]))
    _movement(conn, offer_id=item["offer_id"], key=f"reserved:{reservation_id}", kind="reserved",
        delta_reserved=item["quantity"], actor_id=actor_id, reason=phase, reservation_id=reservation_id)
    return conn.execute("SELECT * FROM stock_reservations WHERE reservation_id=?", (reservation_id,)).fetchone()


def reserve_order_stock(conn, order, *, ttl_seconds):
    items = [item for item in order["items"] if item["stock_required"]]
    if not items:
        return
    _release_due(conn)
    validate_stock_modes(conn, order["items"])
    required = {}
    for item in items:
        required[item["offer_id"]] = required.get(item["offer_id"], 0) + item["quantity"]
    if any(stock_record(conn, offer_id)["available"] < quantity for offer_id, quantity in required.items()):
        raise StockError("stock_unavailable")
    deadline = (datetime.now(timezone.utc) + timedelta(seconds=ttl_seconds)).strftime("%Y-%m-%d %H:%M:%S")
    for item in items:
        _reserve(conn, item, phase="checkout", expires_at=deadline, actor_id=order["user_id"])
    conn.execute("UPDATE orders SET stock_status='reserved', stock_expires_at=? WHERE id=?", (deadline, order["id"]))


def reservation_duration(conn):
    row = conn.execute("SELECT value FROM settings WHERE key='stock_reservation_seconds'").fetchone()
    value = int(row[0]) if row else DEFAULT_RESERVATION_SECONDS
    if not MIN_RESERVATION_SECONDS <= value <= MAX_RESERVATION_SECONDS:
        raise StockError("stock_invalid_duration")
    return value


def allocate_paid_order_stock_record(order_id, *, expected_version, actor_id, event_factory):
    from .db_commerce import _order_row
    from .db_events import insert_outbox_event_record
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        order = _order_row(conn, order_id)
        if order is None:
            raise KeyError("Order not found")
        if order["stock_status"] == "consumed":
            return order
        if order["stock_status"] != "shortage" or order["payment_status"] != "confirmed":
            raise StockError("stock_order_not_paid_shortage")
        if order["version"] != expected_version:
            raise StockError("stock_version_conflict")
        if not consume_order_stock(conn, order, actor_id=actor_id):
            raise StockError("stock_unavailable")
        conn.execute("""UPDATE order_items SET fulfillment_status='queued', diagnostic_error_code=NULL,
            version=version+1, updated_at=CURRENT_TIMESTAMP WHERE order_id=? AND diagnostic_error_code='stock_unavailable'""", (order_id,))
        conn.execute("""UPDATE orders SET fulfillment_status='queued', diagnostic_error_code=NULL,
            diagnostic_error_detail=NULL, version=version+1, updated_at=CURRENT_TIMESTAMP WHERE id=?""", (order_id,))
        result = _order_row(conn, order_id)
        insert_outbox_event_record(event_factory(result), conn=conn)
        return result


def require_payment_stock(conn, order_id):
    order = conn.execute("SELECT stock_status, stock_expires_at FROM orders WHERE id=?", (order_id,)).fetchone()
    if order["stock_status"] == "not_required":
        return
    if order["stock_status"] != "reserved" or order["stock_expires_at"] <= _now():
        raise StockError("stock_reservation_expired")


def require_payment_stock_record(order_id):
    with get_db() as conn:
        require_payment_stock(conn, order_id)


def release_failed_payment_stock(conn, order_id):
    if order_id is None:
        return
    # A failed method does not settle another method's ambiguous external effect.
    uncertain = conn.execute("""SELECT 1 FROM payment_intents AS intent
        LEFT JOIN payment_provider_orders AS provider ON provider.payment_intent_id=intent.id
        WHERE intent.order_id=? AND (intent.status IN ('created', 'pending', 'provider_confirmed', 'confirmed')
        OR provider.status IN ('creating', 'pending', 'ambiguous', 'succeeded')) LIMIT 1""", (order_id,)).fetchone()
    if not uncertain:
        release_order_stock(conn, order_id, reason="payment_failed")


def consume_order_stock(conn, order, *, actor_id=None):
    """Return False on shortage, preserving a real payment independently of stock."""
    items = [item for item in order["items"] if item["stock_required"]]
    if not items or order["stock_status"] == "consumed":
        return True
    active = {row["order_item_id"]: row for row in conn.execute(
        "SELECT * FROM stock_reservations WHERE order_id=? AND status='active'", (order["id"],))}
    if active and any(row["expires_at"] <= _now() for row in active.values()):
        release_order_stock(conn, order["id"], reason="reservation_expired", actor_id=actor_id)
        active = {}
    required = {}
    for item in items:
        if item["id"] not in active:
            required[item["offer_id"]] = required.get(item["offer_id"], 0) + item["quantity"]
    for offer_id, quantity in required.items():
        stock = stock_record(conn, offer_id)
        if not stock["enabled"] or stock["available"] < quantity:
            return False
    for item in items:
        row = active.get(item["id"]) or _reserve(conn, item, phase="late_payment", expires_at=_now(), actor_id=actor_id)
        _transition(conn, row, "consumed", reason="order_paid" if order["payable_amount_minor"] else "free_checkout", actor_id=actor_id)
    conn.execute("UPDATE orders SET stock_status='consumed', version=version+1 WHERE id=?", (order["id"],))
    return True


def validate_stock_integrity(conn):
    """Check stock counters against immutable history and reservation ownership."""
    if conn.execute("""SELECT 1 FROM offer_stock AS stock WHERE
        reserved <> COALESCE((SELECT SUM(quantity) FROM stock_reservations WHERE offer_id=stock.offer_id AND status='active'), 0)
        OR on_hand <> COALESCE((SELECT SUM(delta_on_hand) FROM stock_movements WHERE offer_id=stock.offer_id), 0)
        OR reserved <> COALESCE((SELECT SUM(delta_reserved) FROM stock_movements WHERE offer_id=stock.offer_id), 0)
        LIMIT 1""").fetchone():
        raise ValueError("stock counters do not match their history")
    if conn.execute("""SELECT 1 FROM stock_reservations AS reserve
        JOIN order_items AS item ON item.id=reserve.order_item_id
        JOIN orders ON orders.id=item.order_id
        WHERE reserve.order_id<>item.order_id OR reserve.offer_id<>item.offer_id
        OR reserve.quantity<>item.quantity OR item.stock_required<>1
        OR (reserve.status='active' AND orders.stock_status<>'reserved')
        OR (reserve.status='consumed' AND orders.stock_status<>'consumed') LIMIT 1""").fetchone():
        raise ValueError("stock reservation does not match its Order")
    if conn.execute("""SELECT 1 FROM order_items AS item JOIN orders ON orders.id=item.order_id
        WHERE item.stock_required=1 AND orders.stock_status='consumed'
        AND NOT EXISTS (SELECT 1 FROM stock_reservations WHERE order_item_id=item.id AND status='consumed') LIMIT 1""").fetchone():
        raise ValueError("consumed Order stock is missing")


__all__ = ["get_stock_record", "update_stock_record", "list_stock_movements_record", "expire_stock_reservations_record", "require_payment_stock_record", "allocate_paid_order_stock_record"]
