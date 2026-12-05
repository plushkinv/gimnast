"""Durable outbox, inbox, and consumer-delivery persistence."""

from __future__ import annotations

import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

from .connection import get_db


EVENT_ORIGINS = frozenset({"outbox", "inbox"})
EVENT_CLAIM_LEASE_SECONDS = 120
EVENT_ACTIVE_STATUSES = frozenset({"pending", "processing", "retryable_failed"})
EVENT_TERMINAL_STATUSES = frozenset({"delivered", "terminal_failed"})
DELIVERY_TERMINAL_STATUSES = frozenset(
    {"delivered", "skipped", "terminal_failed"}
)


def _utc_text(*, delay_seconds: int = 0) -> str:
    value = datetime.now(timezone.utc) + timedelta(seconds=max(int(delay_seconds), 0))
    return value.strftime("%Y-%m-%d %H:%M:%S")


def _event_table(origin: str) -> tuple[str, str]:
    normalized = str(origin).strip().casefold()
    if normalized == "outbox":
        return "domain_event_outbox", "event_id"
    if normalized == "inbox":
        return "domain_event_inbox", "inbox_id"
    raise ValueError("unsupported event origin")


def _bounded_error(value: Any) -> str | None:
    if value is None:
        return None
    return str(value).strip()[:512] or None


def _insert_outbox(conn: sqlite3.Connection, record: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    try:
        cursor = conn.execute(
            """
            INSERT INTO domain_event_outbox(
                event_id, event_type, contract_version, occurred_at, source_type,
                actor_json, chat_json, subject_json, correlation_id,
                idempotency_key, payload_json, available_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                record["event_id"],
                record["event_type"],
                int(record["contract_version"]),
                record["occurred_at"],
                record["source_type"],
                record["actor_json"],
                record["chat_json"],
                record["subject_json"],
                record["correlation_id"],
                record["idempotency_key"],
                record["payload_json"],
                record.get("available_at") or _utc_text(),
            ),
        )
        created = cursor.rowcount == 1
    except sqlite3.IntegrityError:
        created = False
    row = conn.execute(
        """
        SELECT * FROM domain_event_outbox
        WHERE event_id = ? OR (event_type = ? AND idempotency_key = ?)
        ORDER BY CASE WHEN event_id = ? THEN 0 ELSE 1 END
        LIMIT 1
        """,
        (
            record["event_id"],
            record["event_type"],
            record["idempotency_key"],
            record["event_id"],
        ),
    ).fetchone()
    if row is None:
        raise RuntimeError("domain event insert failed without an idempotent record")
    if (
        str(row["event_type"]) != str(record["event_type"])
        or str(row["idempotency_key"]) != str(record["idempotency_key"])
    ):
        raise ValueError("event identity is already bound to another request")
    return dict(row), created


def insert_outbox_event_record(
    record: dict[str, Any],
    *,
    conn: sqlite3.Connection | None = None,
) -> tuple[dict[str, Any], bool]:
    """Insert one event, returning the existing row on an idempotent retry."""
    if conn is not None:
        return _insert_outbox(conn, record)
    with get_db() as owned:
        return _insert_outbox(owned, record)


def insert_inbox_event_record(
    source_key: str,
    record: dict[str, Any],
) -> tuple[dict[str, Any], bool]:
    """Accept one inbound envelope without accepting the same source event twice."""
    inbox_id = str(record.get("inbox_id") or uuid.uuid4().hex)
    with get_db() as conn:
        try:
            cursor = conn.execute(
                """
                INSERT INTO domain_event_inbox(
                    inbox_id, source_key, event_id, event_type, contract_version,
                    occurred_at, source_type, actor_json, chat_json, subject_json,
                    correlation_id, idempotency_key, payload_json, available_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    inbox_id,
                    str(source_key),
                    record["event_id"],
                    record["event_type"],
                    int(record["contract_version"]),
                    record["occurred_at"],
                    record["source_type"],
                    record["actor_json"],
                    record["chat_json"],
                    record["subject_json"],
                    record["correlation_id"],
                    record["idempotency_key"],
                    record["payload_json"],
                    record.get("available_at") or _utc_text(),
                ),
            )
            created = cursor.rowcount == 1
        except sqlite3.IntegrityError:
            created = False
        row = conn.execute(
            """
            SELECT * FROM domain_event_inbox
            WHERE source_key = ? AND (
                event_id = ? OR (event_type = ? AND idempotency_key = ?)
            )
            ORDER BY CASE WHEN event_id = ? THEN 0 ELSE 1 END
            LIMIT 1
            """,
            (
                str(source_key),
                record["event_id"],
                record["event_type"],
                record["idempotency_key"],
                record["event_id"],
            ),
        ).fetchone()
        if row is None:
            raise RuntimeError("inbound event insert failed without an idempotent record")
        if (
            str(row["event_type"]) != str(record["event_type"])
            or str(row["idempotency_key"]) != str(record["idempotency_key"])
        ):
            raise ValueError("inbound event identity is already bound to another request")
    return dict(row), created


def get_event_record(origin: str, event_ref: str) -> dict[str, Any] | None:
    table, key = _event_table(origin)
    with get_db() as conn:
        row = conn.execute(
            f"SELECT * FROM {table} WHERE {key} = ?",
            (str(event_ref),),
        ).fetchone()
    return dict(row) if row else None


def list_ready_event_refs(*, limit: int = 50) -> list[dict[str, Any]]:
    safe_limit = min(max(int(limit), 1), 500)
    now = _utc_text()
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT 'outbox' AS event_origin, event_id AS event_ref,
                   occurred_at, created_at
            FROM domain_event_outbox
            WHERE status IN ('pending', 'retryable_failed') AND available_at <= ?
            UNION ALL
            SELECT 'inbox' AS event_origin, inbox_id AS event_ref,
                   occurred_at, created_at
            FROM domain_event_inbox
            WHERE status IN ('pending', 'retryable_failed') AND available_at <= ?
            ORDER BY occurred_at, created_at, event_ref
            LIMIT ?
            """,
            (now, now, safe_limit),
        ).fetchall()
    return [dict(row) for row in rows]


def claim_event_record(
    origin: str,
    event_ref: str,
    *,
    expected_version: int,
    claim_token: str,
) -> dict[str, Any] | None:
    table, key = _event_table(origin)
    with get_db() as conn:
        cursor = conn.execute(
            f"""
            UPDATE {table}
            SET status = 'processing', version = version + 1,
                attempts = attempts + 1, claim_token = ?,
                claimed_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP,
                last_error_code = NULL, last_error_detail = NULL
            WHERE {key} = ? AND version = ?
              AND status IN ('pending', 'retryable_failed')
              AND available_at <= CURRENT_TIMESTAMP
            """,
            (str(claim_token), str(event_ref), int(expected_version)),
        )
        if cursor.rowcount == 0:
            return None
        row = conn.execute(
            f"SELECT * FROM {table} WHERE {key} = ?",
            (str(event_ref),),
        ).fetchone()
    return dict(row) if row else None


def heartbeat_event_record(origin: str, event_ref: str, *, claim_token: str) -> bool:
    """Renew the event owner; its in-flight consumers share that ownership."""
    table, key = _event_table(origin)
    with get_db() as conn:
        cursor = conn.execute(
            f"""UPDATE {table} SET claimed_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP
                WHERE {key} = ? AND status = 'processing' AND claim_token = ?
                  AND claimed_at > datetime('now', ?)""",
            (str(event_ref), str(claim_token), f"-{EVENT_CLAIM_LEASE_SECONDS} seconds"),
        )
    return cursor.rowcount == 1


def settle_event_record(
    origin: str,
    event_ref: str,
    *,
    expected_version: int,
    claim_token: str,
    status: str,
    error_code: str | None = None,
    error_detail: str | None = None,
    retry_delay_seconds: int = 0,
) -> dict[str, Any] | None:
    if status not in {"delivered", "retryable_failed", "terminal_failed"}:
        raise ValueError("unsupported event settlement status")
    table, key = _event_table(origin)
    delivered = _utc_text() if status == "delivered" else None
    with get_db() as conn:
        cursor = conn.execute(
            f"""
            UPDATE {table}
            SET status = ?, version = version + 1,
                available_at = ?, claim_token = NULL, claimed_at = NULL,
                last_error_code = ?, last_error_detail = ?,
                delivered_at = COALESCE(?, delivered_at),
                updated_at = CURRENT_TIMESTAMP
            WHERE {key} = ? AND version = ? AND status = 'processing'
              AND claim_token = ?
            """,
            (
                status,
                _utc_text(delay_seconds=retry_delay_seconds),
                _bounded_error(error_code),
                _bounded_error(error_detail),
                delivered,
                str(event_ref),
                int(expected_version),
                str(claim_token),
            ),
        )
        if cursor.rowcount == 0:
            return None
        row = conn.execute(
            f"SELECT * FROM {table} WHERE {key} = ?",
            (str(event_ref),),
        ).fetchone()
    return dict(row) if row else None


def ensure_event_delivery_record(
    origin: str,
    event_ref: str,
    consumer_key: str,
) -> dict[str, Any]:
    _event_table(origin)
    delivery_id = uuid.uuid5(
        uuid.NAMESPACE_URL,
        f"gimnast:event-delivery:{origin}:{event_ref}:{consumer_key}",
    ).hex
    with get_db() as conn:
        conn.execute(
            """
            INSERT OR IGNORE INTO domain_event_deliveries(
                delivery_id, event_origin, event_id, consumer_key
            ) VALUES (?, ?, ?, ?)
            """,
            (delivery_id, origin, str(event_ref), str(consumer_key)),
        )
        row = conn.execute(
            """
            SELECT * FROM domain_event_deliveries
            WHERE event_origin = ? AND event_id = ? AND consumer_key = ?
            """,
            (origin, str(event_ref), str(consumer_key)),
        ).fetchone()
    if row is None:
        raise RuntimeError("event delivery ledger row disappeared")
    return dict(row)


def list_event_delivery_records(origin: str, event_ref: str) -> list[dict[str, Any]]:
    _event_table(origin)
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT * FROM domain_event_deliveries
            WHERE event_origin = ? AND event_id = ?
            ORDER BY consumer_key
            """,
            (origin, str(event_ref)),
        ).fetchall()
    return [dict(row) for row in rows]


def claim_event_delivery_record(
    delivery_id: str,
    *,
    expected_version: int,
    claim_token: str,
    event_claim_token: str,
) -> dict[str, Any] | None:
    with get_db() as conn:
        cursor = conn.execute(
            """
            UPDATE domain_event_deliveries
            SET status = 'processing', version = version + 1,
                attempts = attempts + 1, claim_token = ?,
                claimed_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP,
                last_error_code = NULL, last_error_detail = NULL
            WHERE delivery_id = ? AND version = ?
              AND status IN ('pending', 'retryable_failed')
              AND available_at <= CURRENT_TIMESTAMP
              AND (
                  EXISTS (SELECT 1 FROM domain_event_outbox AS event
                      WHERE domain_event_deliveries.event_origin = 'outbox'
                        AND event.event_id = domain_event_deliveries.event_id
                        AND event.status = 'processing' AND event.claim_token = ?
                        AND event.claimed_at > datetime('now', ?))
                  OR EXISTS (SELECT 1 FROM domain_event_inbox AS event
                      WHERE domain_event_deliveries.event_origin = 'inbox'
                        AND event.inbox_id = domain_event_deliveries.event_id
                        AND event.status = 'processing' AND event.claim_token = ?
                        AND event.claimed_at > datetime('now', ?))
              )
            """,
            (str(claim_token), str(delivery_id), int(expected_version),
             str(event_claim_token), f"-{EVENT_CLAIM_LEASE_SECONDS} seconds",
             str(event_claim_token), f"-{EVENT_CLAIM_LEASE_SECONDS} seconds"),
        )
        if cursor.rowcount == 0:
            return None
        row = conn.execute(
            "SELECT * FROM domain_event_deliveries WHERE delivery_id = ?",
            (str(delivery_id),),
        ).fetchone()
    return dict(row) if row else None


def settle_event_delivery_record(
    delivery_id: str,
    *,
    expected_version: int,
    claim_token: str,
    status: str,
    error_code: str | None = None,
    error_detail: str | None = None,
    retry_delay_seconds: int = 0,
) -> dict[str, Any] | None:
    if status not in DELIVERY_TERMINAL_STATUSES | {"retryable_failed"}:
        raise ValueError("unsupported delivery settlement status")
    delivered = _utc_text() if status in {"delivered", "skipped"} else None
    with get_db() as conn:
        cursor = conn.execute(
            """
            UPDATE domain_event_deliveries
            SET status = ?, version = version + 1,
                available_at = ?, claim_token = NULL, claimed_at = NULL,
                last_error_code = ?, last_error_detail = ?,
                delivered_at = COALESCE(?, delivered_at),
                updated_at = CURRENT_TIMESTAMP
            WHERE delivery_id = ? AND version = ? AND status = 'processing'
              AND claim_token = ?
            """,
            (
                status,
                _utc_text(delay_seconds=retry_delay_seconds),
                _bounded_error(error_code),
                _bounded_error(error_detail),
                delivered,
                str(delivery_id),
                int(expected_version),
                str(claim_token),
            ),
        )
        if cursor.rowcount == 0:
            return None
        row = conn.execute(
            "SELECT * FROM domain_event_deliveries WHERE delivery_id = ?",
            (str(delivery_id),),
        ).fetchone()
    return dict(row) if row else None


def recover_event_claims(*, limit: int = 100) -> dict[str, int]:
    """Release expired event owners and orphaned consumers, preserving live work."""
    counts = {"outbox": 0, "inbox": 0, "deliveries": 0}
    age = f"-{EVENT_CLAIM_LEASE_SECONDS} seconds"
    bounded_limit = min(max(int(limit), 1), 500)
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        for origin in ("outbox", "inbox"):
            table, key = _event_table(origin)
            counts[origin] = int(
                conn.execute(
                    f"""
                    UPDATE {table}
                    SET status = 'retryable_failed', version = version + 1,
                        claim_token = NULL, claimed_at = NULL,
                        available_at = CURRENT_TIMESTAMP,
                        last_error_code = 'process_restarted',
                        last_error_detail = 'Previous event claim was recovered.',
                        updated_at = CURRENT_TIMESTAMP
                    WHERE {key} IN (
                        SELECT {key} FROM {table} WHERE status = 'processing'
                          AND (claimed_at IS NULL OR claimed_at <= datetime('now', ?))
                        ORDER BY claimed_at, {key} LIMIT ?
                    )
                    """,
                    (age, bounded_limit),
                ).rowcount
            )
        counts["deliveries"] = int(
            conn.execute(
                """
                UPDATE domain_event_deliveries
                SET status = 'retryable_failed', version = version + 1,
                    claim_token = NULL, claimed_at = NULL,
                    available_at = CURRENT_TIMESTAMP,
                    last_error_code = 'process_restarted',
                    last_error_detail = 'Previous delivery claim was recovered.',
                    updated_at = CURRENT_TIMESTAMP
                WHERE delivery_id IN (
                    SELECT delivery.delivery_id FROM domain_event_deliveries AS delivery
                    WHERE delivery.status = 'processing'
                      AND (delivery.claimed_at IS NULL OR delivery.claimed_at <= datetime('now', ?))
                      AND NOT EXISTS (
                          SELECT 1 FROM domain_event_outbox AS event
                          WHERE delivery.event_origin = 'outbox' AND event.event_id = delivery.event_id
                            AND event.status = 'processing' AND event.claimed_at > datetime('now', ?)
                      )
                      AND NOT EXISTS (
                          SELECT 1 FROM domain_event_inbox AS event
                          WHERE delivery.event_origin = 'inbox' AND event.inbox_id = delivery.event_id
                            AND event.status = 'processing' AND event.claimed_at > datetime('now', ?)
                      )
                    ORDER BY delivery.claimed_at, delivery.delivery_id LIMIT ?
                )
                """,
                (age, age, age, bounded_limit),
            ).rowcount
        )
    return counts


def retry_event_record(origin: str, event_ref: str) -> bool:
    """Explicitly requeue failed event and delivery rows for administrator recovery."""
    table, key = _event_table(origin)
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        cursor = conn.execute(
            f"""
            UPDATE {table}
            SET status = 'pending', version = version + 1,
                available_at = CURRENT_TIMESTAMP, claim_token = NULL,
                claimed_at = NULL, last_error_code = NULL,
                last_error_detail = NULL, updated_at = CURRENT_TIMESTAMP
            WHERE {key} = ? AND status IN ('retryable_failed', 'terminal_failed')
            """,
            (str(event_ref),),
        )
        if cursor.rowcount:
            conn.execute(
                """
                UPDATE domain_event_deliveries
                SET status = 'pending', version = version + 1,
                    available_at = CURRENT_TIMESTAMP, claim_token = NULL,
                    claimed_at = NULL, last_error_code = NULL,
                    last_error_detail = NULL, updated_at = CURRENT_TIMESTAMP
                WHERE event_origin = ? AND event_id = ?
                  AND status IN ('retryable_failed', 'terminal_failed')
                """,
                (origin, str(event_ref)),
            )
    return cursor.rowcount > 0


def list_domain_event_records(
    *,
    statuses: Iterable[str] | None = None,
    event_type: str | None = None,
    order_id: int | None = None,
    offset: int = 0,
    limit: int = 50,
) -> tuple[list[dict[str, Any]], int]:
    normalized = tuple(dict.fromkeys(str(item).strip().casefold() for item in (statuses or ())))
    allowed = EVENT_ACTIVE_STATUSES | EVENT_TERMINAL_STATUSES
    if any(item not in allowed for item in normalized):
        raise ValueError("unsupported event status")
    conditions: list[str] = []
    params: list[Any] = []
    if normalized:
        placeholders = ",".join("?" for _ in normalized)
        conditions.append(f"status IN ({placeholders})")
        params.extend(normalized)
    if event_type:
        conditions.append("event_type = ?")
        params.append(str(event_type))
    if order_id is not None:
        conditions.append("""EXISTS (
            SELECT 1 FROM orders AS linked_order WHERE linked_order.id = ? AND (
                json_extract(subject_json, '$.order_id') = linked_order.id
                OR (json_extract(subject_json, '$.type') = 'order'
                    AND json_extract(subject_json, '$.key') = linked_order.public_order_id)
                OR json_extract(payload_json, '$.order_id') = linked_order.id
                OR json_extract(payload_json, '$.source_order_id') = linked_order.id
                OR EXISTS (
                    SELECT 1 FROM order_items AS linked_item
                    WHERE linked_item.order_id = linked_order.id AND (
                        json_extract(subject_json, '$.workflow_run_id') = linked_item.workflow_run_id
                        OR json_extract(payload_json, '$.workflow_run_id') = linked_item.workflow_run_id
                        OR json_extract(subject_json, '$.order_item_id') = linked_item.id
                    )
                )
            )
        )""")
        params.append(int(order_id))
    where = " AND ".join(conditions) or "1 = 1"
    safe_offset = max(int(offset), 0)
    safe_limit = min(max(int(limit), 1), 100)
    with get_db() as conn:
        total = conn.execute(
            f"""
            SELECT SUM(count) AS count FROM (
                SELECT COUNT(*) AS count FROM domain_event_outbox WHERE {where}
                UNION ALL
                SELECT COUNT(*) AS count FROM domain_event_inbox WHERE {where}
            )
            """,
            (*params, *params),
        ).fetchone()
        rows = conn.execute(
            f"""
            SELECT 'outbox' AS event_origin, event_id AS event_ref,
                   event_id, event_type, contract_version, occurred_at,
                   source_type, correlation_id, idempotency_key, status,
                   version, attempts, last_error_code, last_error_detail,
                   created_at, updated_at
            FROM domain_event_outbox WHERE {where}
            UNION ALL
            SELECT 'inbox' AS event_origin, inbox_id AS event_ref,
                   event_id, event_type, contract_version, occurred_at,
                   source_type, correlation_id, idempotency_key, status,
                   version, attempts, last_error_code, last_error_detail,
                   created_at, updated_at
            FROM domain_event_inbox WHERE {where}
            ORDER BY occurred_at DESC, created_at DESC, event_origin, event_ref
            LIMIT ? OFFSET ?
            """,
            (*params, *params, safe_limit, safe_offset),
        ).fetchall()
    return [dict(row) for row in rows], int(total["count"] or 0)


__all__ = [
    "EVENT_CLAIM_LEASE_SECONDS",
    "DELIVERY_TERMINAL_STATUSES",
    "EVENT_ACTIVE_STATUSES",
    "EVENT_ORIGINS",
    "EVENT_TERMINAL_STATUSES",
    "claim_event_delivery_record",
    "claim_event_record",
    "ensure_event_delivery_record",
    "get_event_record",
    "heartbeat_event_record",
    "insert_inbox_event_record",
    "insert_outbox_event_record",
    "list_domain_event_records",
    "list_event_delivery_records",
    "list_ready_event_refs",
    "recover_event_claims",
    "retry_event_record",
    "settle_event_delivery_record",
    "settle_event_record",
]
