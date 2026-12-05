"""Versioned account carts and durable mutation receipts."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from typing import Any, Mapping

from .connection import get_db

MAX_CART_ITEMS = 100
MAX_ITEM_QUANTITY = 1_000_000


def commerce_fingerprint(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


def cart_record(conn: sqlite3.Connection, user_id: int) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM carts WHERE user_id = ? AND archived = 0", (user_id,)).fetchone()
    if row is None:
        return {"id": None, "user_id": user_id, "version": 0, "items": []}
    return {**dict(row), "items": [dict(item) for item in conn.execute(
        "SELECT * FROM cart_items WHERE cart_id = ? ORDER BY id", (row["id"],)
    )]}


def get_cart_record(user_id: int) -> dict[str, Any]:
    """Read an empty cart without inserting a cart or operation receipt."""
    with get_db() as conn:
        return cart_record(conn, int(user_id))


def mutate_cart_record(*, user_id: int, operation: str, expected_version: int,
                       idempotency_key: str, offer_id: int | None = None,
                       item_id: int | None = None, quantity: int | None = None) -> dict[str, Any]:
    if operation not in {"add", "set", "remove", "clear"}:
        raise ValueError("unsupported cart operation")
    if type(expected_version) is not int or expected_version < 0:
        raise ValueError("cart version must be a non-negative integer")
    if not isinstance(idempotency_key, str) or not idempotency_key.strip() or len(idempotency_key) > 255:
        raise ValueError("cart idempotency key is required and bounded")
    if operation in {"add", "set"} and (type(quantity) is not int or not 1 <= quantity <= MAX_ITEM_QUANTITY):
        raise ValueError("quantity must be an integer between 1 and 1000000")
    fingerprint = commerce_fingerprint({"operation": operation, "version": expected_version,
        "offer_id": offer_id, "item_id": item_id, "quantity": quantity})
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        receipt = conn.execute("SELECT * FROM cart_operations WHERE user_id = ? AND idempotency_key = ?",
                               (user_id, idempotency_key)).fetchone()
        if receipt is not None:
            if receipt["request_fingerprint"] != fingerprint:
                raise ValueError("cart idempotency key is bound to another operation")
            return json.loads(receipt["result_json"])
        cart = cart_record(conn, user_id)
        if cart["version"] != expected_version:
            raise ValueError("cart version is stale")
        if cart["id"] is None:
            cart["id"] = conn.execute("INSERT INTO carts(user_id) VALUES (?)", (user_id,)).lastrowid
        current = next((row for row in cart["items"] if row["id"] == item_id), None)
        if operation in {"set", "remove"} and current is None:
            raise KeyError("cart item not found")
        if operation == "add":
            current = next((row for row in cart["items"] if row["offer_id"] == offer_id), None)
            if current is None and len(cart["items"]) >= MAX_CART_ITEMS:
                raise ValueError("cart item limit is reached")
            quantity = quantity + current["quantity"] if current else quantity
        if operation in {"add", "set"}:
            selected_offer = offer_id if operation == "add" else current["offer_id"]
            validate_cart_offer(conn, selected_offer, quantity)
            if current:
                conn.execute("UPDATE cart_items SET quantity = ?, version = version + 1 WHERE id = ?",
                             (quantity, current["id"]))
            else:
                conn.execute("INSERT INTO cart_items(cart_id, offer_id, quantity) VALUES (?, ?, ?)",
                             (cart["id"], selected_offer, quantity))
        elif operation == "remove":
            conn.execute("DELETE FROM cart_items WHERE id = ? AND cart_id = ?", (item_id, cart["id"]))
        elif operation == "clear":
            conn.execute("DELETE FROM cart_items WHERE cart_id = ?", (cart["id"],))
        conn.execute("UPDATE carts SET version = version + 1, updated_at = CURRENT_TIMESTAMP WHERE id = ?", (cart["id"],))
        result = cart_record(conn, user_id)
        conn.execute("INSERT INTO cart_operations(user_id, idempotency_key, request_fingerprint, result_json) VALUES (?, ?, ?, ?)",
                     (user_id, idempotency_key, fingerprint, json.dumps(result, ensure_ascii=False)))
        return result


def validate_cart_offer(conn: sqlite3.Connection, offer_id: int, quantity: int) -> Mapping[str, Any]:
    row = conn.execute("""SELECT offer.* FROM offers AS offer
        JOIN products AS product ON product.id = offer.product_id
        JOIN product_groups AS catalog_group ON catalog_group.id = product.group_id
        WHERE offer.id = ? AND offer.is_active = 1 AND offer.is_archived = 0
          AND product.is_active = 1 AND product.is_archived = 0
          AND catalog_group.is_active = 1 AND catalog_group.is_archived = 0""", (offer_id,)).fetchone()
    if row is None:
        raise ValueError("Offer is unavailable")
    if type(quantity) is not int or not 1 <= quantity <= MAX_ITEM_QUANTITY:
        raise ValueError("quantity must be an integer between 1 and 1000000")
    if row["quantity_mode"] == "single" and quantity != 1:
        raise ValueError("Offer does not support quantity")
    return row


__all__ = ["get_cart_record", "mutate_cart_record", "commerce_fingerprint"]
