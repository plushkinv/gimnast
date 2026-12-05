"""Persistence for fulfillment linkage, access grants, and usage quotas."""

from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import nullcontext
from datetime import datetime, timezone
from typing import Any, Callable, Mapping

from bot.utils.quota_periods import next_quota_reset

from .db_workflows import require_live_workflow_step
from .connection import get_db
from .db_events import insert_outbox_event_record


# Fixed SQL aliases keep selection, mutation and audience projection aligned.
EFFECTIVE_ACCESS_GRANT_SQL = """
    grant.state = 'active' AND grant.starts_at <= CURRENT_TIMESTAMP
    AND (grant.expires_at IS NULL OR grant.expires_at > CURRENT_TIMESTAMP)
    AND (grant.remaining_uses IS NULL OR grant.remaining_uses > 0)
"""
QUOTA_SOURCE_AVAILABLE_SQL = f"""
    (quota.source_access_grant_id IS NULL OR EXISTS (
        SELECT 1 FROM access_grants AS grant
        WHERE grant.id = quota.source_access_grant_id AND {EFFECTIVE_ACCESS_GRANT_SQL}
    ))
"""
QUOTA_AVAILABLE_SQL = f"""
    quota.state IN ('active', 'exhausted')
    AND (quota.expires_at IS NULL OR quota.expires_at > CURRENT_TIMESTAMP)
    AND {QUOTA_SOURCE_AVAILABLE_SQL}
"""
QUOTA_PERIOD_DUE_SQL = f"""
    {QUOTA_AVAILABLE_SQL} AND quota.period IN ('day', 'month')
    AND quota.reset_at <= CURRENT_TIMESTAMP
"""
QUOTA_REMAINING_SQL = f"""
    CASE WHEN {QUOTA_PERIOD_DUE_SQL} THEN quota.quota_limit
         ELSE quota.quota_limit - quota.used END
"""
QUOTA_CURRENT_STATE_SQL = f"""
    CASE WHEN {QUOTA_PERIOD_DUE_SQL} THEN 'active' ELSE quota.state END
"""


def _bounded_page(offset: int, limit: int) -> tuple[int, int]:
    return max(int(offset), 0), min(max(int(limit), 1), 100)


def _access_row(conn: sqlite3.Connection, access_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT grant.*,
               orders.public_order_id,
               (SELECT COUNT(*) FROM usage_quotas AS quota
                WHERE quota.source_access_grant_id = grant.id) AS quota_count
        FROM access_grants AS grant
        JOIN users ON users.id = grant.user_id
        LEFT JOIN orders ON orders.id = grant.source_order_id
        WHERE grant.id = ?
        """,
        (int(access_id),),
    ).fetchone()
    return dict(row) if row else None


def _quota_row(conn: sqlite3.Connection, quota_id: int, *, effective: bool = False) -> dict[str, Any] | None:
    row = conn.execute(
        f"""
        SELECT quota.*,
               grant.grant_id AS source_access_grant_public_id,
               grant.scope_key AS source_access_scope_key,
               orders.public_order_id,
               quota.quota_limit - quota.used AS remaining,
               ({QUOTA_PERIOD_DUE_SQL}) AS period_due,
               CURRENT_TIMESTAMP AS read_at
        FROM usage_quotas AS quota
        JOIN users ON users.id = quota.user_id
        LEFT JOIN access_grants AS grant
          ON grant.id = quota.source_access_grant_id
        LEFT JOIN orders ON orders.id = quota.source_order_id
        WHERE quota.id = ?
        """,
        (int(quota_id),),
    ).fetchone()
    if row is None:
        return None
    result = dict(row)
    due, now = result.pop('period_due'), result.pop('read_at')
    if effective and due:
        result.update(used=0, remaining=int(result['quota_limit']), state='active')
        next_reset = next_quota_reset(
            datetime.fromisoformat(result['period_anchor_at']).replace(tzinfo=timezone.utc),
            result['period'], now=datetime.fromisoformat(now).replace(tzinfo=timezone.utc),
        )
        result['reset_at'] = next_reset.strftime('%Y-%m-%d %H:%M:%S')
    return result


def get_access_grant_record(
    *,
    access_id: int | None = None,
    grant_id: str | None = None,
    user_id: int | None = None,
) -> dict[str, Any] | None:
    if access_id is None and not str(grant_id or "").strip():
        raise ValueError("access grant identity is required")
    conditions: list[str] = []
    params: list[Any] = []
    if access_id is not None:
        conditions.append("id = ?")
        params.append(int(access_id))
    else:
        conditions.append("grant_id = ?")
        params.append(str(grant_id))
    if user_id is not None:
        conditions.append("user_id = ?")
        params.append(int(user_id))
    with get_db() as conn:
        row = conn.execute(
            "SELECT id FROM access_grants WHERE " + " AND ".join(conditions),
            params,
        ).fetchone()
        return _access_row(conn, int(row["id"])) if row else None


def list_access_grant_records(
    *,
    user_id: int | None = None,
    scope_key: str | None = None,
    states: tuple[str, ...] = (),
    source_order_id: int | None = None,
    offset: int = 0,
    limit: int = 50,
) -> tuple[list[dict[str, Any]], int]:
    safe_offset, safe_limit = _bounded_page(offset, limit)
    conditions: list[str] = []
    params: list[Any] = []
    if user_id is not None:
        conditions.append("grant.user_id = ?")
        params.append(int(user_id))
    if scope_key is not None:
        conditions.append("grant.scope_key = ?")
        params.append(str(scope_key))
    if states:
        placeholders = ",".join("?" for _ in states)
        conditions.append(f"grant.state IN ({placeholders})")
        params.extend(str(item) for item in states)
    if source_order_id is not None:
        conditions.append("grant.source_order_id = ?")
        params.append(int(source_order_id))
    where = " WHERE " + " AND ".join(conditions) if conditions else ""
    with get_db() as conn:
        total = int(
            conn.execute(
                "SELECT COUNT(*) AS count FROM access_grants AS grant" + where,
                params,
            ).fetchone()["count"]
        )
        rows = conn.execute(
            """
            SELECT grant.id FROM access_grants AS grant
            """
            + where
            + " ORDER BY grant.created_at DESC, grant.id DESC LIMIT ? OFFSET ?",
            (*params, safe_limit, safe_offset),
        ).fetchall()
        return [
            row
            for row in (_access_row(conn, int(item["id"])) for item in rows)
            if row is not None
        ], total


def get_effective_access_grant_record(
    user_id: int,
    scope_key: str,
) -> dict[str, Any] | None:
    with get_db() as conn:
        row = conn.execute(
            f"""
            SELECT id FROM access_grants AS grant
            WHERE user_id = ? AND scope_key = ? AND {EFFECTIVE_ACCESS_GRANT_SQL}
            ORDER BY (expires_at IS NULL) DESC, expires_at DESC, id DESC
            LIMIT 1
            """,
            (int(user_id), str(scope_key)),
        ).fetchone()
        return _access_row(conn, int(row["id"])) if row else None



def create_access_bundle_record(
    grant: Mapping[str, Any],
    quota_records: list[Mapping[str, Any]],
    *,
    granted_event_record: Mapping[str, Any] | None,
    conn: sqlite3.Connection | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], bool]:
    """Create one idempotent grant and its immutable quota entitlements."""
    caller_owns_transaction = conn is not None
    if caller_owns_transaction and not conn.in_transaction:
        raise ValueError("access bundle requires an active caller transaction")
    with (nullcontext(conn) if caller_owns_transaction else get_db()) as conn:
        if not caller_owns_transaction:
            conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute(
            "SELECT id, request_fingerprint FROM access_grants "
            "WHERE user_id = ? AND idempotency_key = ?",
            (int(grant["user_id"]), str(grant["idempotency_key"])),
        ).fetchone()
        if existing:
            if str(existing["request_fingerprint"]) != str(
                grant["request_fingerprint"]
            ):
                raise ValueError("access idempotency key is bound to another request")
            current = _access_row(conn, int(existing["id"]))
            if current is None:
                raise RuntimeError("idempotent access grant disappeared")
            quotas = [
                dict(row)
                for row in conn.execute(
                    "SELECT id FROM usage_quotas "
                    "WHERE source_access_grant_id = ? ORDER BY id",
                    (int(existing["id"]),),
                ).fetchall()
            ]
            hydrated_quotas = [
                row
                for row in (
                    _quota_row(conn, int(item["id"])) for item in quotas
                )
                if row is not None
            ]
            return current, hydrated_quotas, False

        require_live_workflow_step(
            conn, user_id=int(grant["user_id"]),
            run_id=grant.get("source_workflow_run_id"),
            step_key=grant.get("source_workflow_step_key"),
        )

        cursor = conn.execute(
            """
            INSERT INTO access_grants(
                grant_id, user_id, scope_key, source_order_id, source_order_item_id,
                source_workflow_run_id, source_workflow_step_key,
                starts_at, expires_at, remaining_uses, state, reference,
                configuration_json, request_fingerprint, idempotency_key
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(grant["grant_id"]),
                int(grant["user_id"]),
                str(grant["scope_key"]),
                grant.get("source_order_id"),
                grant.get("source_order_item_id"),
                grant.get("source_workflow_run_id"),
                grant.get("source_workflow_step_key"),
                str(grant["starts_at"]),
                grant.get("expires_at"),
                grant.get("remaining_uses"),
                str(grant["state"]),
                grant.get("reference"),
                str(grant["configuration_json"]),
                str(grant["request_fingerprint"]),
                str(grant["idempotency_key"]),
            ),
        )
        access_id = int(cursor.lastrowid)
        quota_ids: list[int] = []
        for quota in quota_records:
            quota_cursor = conn.execute(
                """
                INSERT INTO usage_quotas(
                    quota_id, user_id, resource_type, resource_key,
                    feature_key, quota_limit, used, period,
                    period_anchor_at, reset_at, expires_at,
                    source_access_grant_id, source_order_id, source_order_item_id, state,
                    configuration_json, request_fingerprint, idempotency_key
                ) VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, 'active',
                          ?, ?, ?)
                """,
                (
                    str(quota["quota_id"]),
                    int(grant["user_id"]),
                    str(quota.get("resource_type") or "user"),
                    str(quota.get("resource_key") or ""),
                    str(quota["feature_key"]),
                    int(quota["quota_limit"]),
                    str(quota["period"]),
                    str(quota["period_anchor_at"]),
                    quota.get("reset_at"),
                    quota.get("expires_at"),
                    access_id,
                    grant.get("source_order_id"),
                grant.get("source_order_item_id"),
                    str(quota["configuration_json"]),
                    str(quota["request_fingerprint"]),
                    str(quota["idempotency_key"]),
                ),
            )
            quota_ids.append(int(quota_cursor.lastrowid))
        if granted_event_record is not None:
            insert_outbox_event_record(dict(granted_event_record), conn=conn)
        current = _access_row(conn, access_id)
        quotas = [
            row
            for row in (_quota_row(conn, quota_id) for quota_id in quota_ids)
            if row is not None
        ]
    if current is None:
        raise RuntimeError("created access grant disappeared")
    return current, quotas, True


def create_usage_quota_record(
    record: Mapping[str, Any], *, source_workflow_run_id: str | None = None,
    source_workflow_step_key: str | None = None,
) -> tuple[dict[str, Any], bool]:
    """Create one standalone idempotent quota entitlement."""
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute(
            "SELECT id, request_fingerprint FROM usage_quotas "
            "WHERE user_id = ? AND idempotency_key = ?",
            (int(record["user_id"]), str(record["idempotency_key"])),
        ).fetchone()
        if existing:
            if str(existing["request_fingerprint"]) != str(
                record["request_fingerprint"]
            ):
                raise ValueError("quota idempotency key is bound to another request")
            current = _quota_row(conn, int(existing["id"]))
            if current is None:
                raise RuntimeError("idempotent quota disappeared")
            return current, False
        require_live_workflow_step(
            conn, user_id=int(record["user_id"]), run_id=source_workflow_run_id,
            step_key=source_workflow_step_key,
        )
        cursor = conn.execute(
            """
            INSERT INTO usage_quotas(
                quota_id, user_id, resource_type, resource_key,
                feature_key, quota_limit, used, period,
                period_anchor_at, reset_at, expires_at,
                source_access_grant_id, source_order_id, source_order_item_id, state,
                configuration_json, request_fingerprint, idempotency_key
            ) VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, NULL, ?, ?, 'active',
                      ?, ?, ?)
            """,
            (
                str(record["quota_id"]),
                int(record["user_id"]),
                str(record.get("resource_type") or "user"),
                str(record.get("resource_key") or ""),
                str(record["feature_key"]),
                int(record["quota_limit"]),
                str(record["period"]),
                str(record["period_anchor_at"]),
                record.get("reset_at"),
                record.get("expires_at"),
                record.get("source_order_id"),
                record.get("source_order_item_id"),
                str(record["configuration_json"]),
                str(record["request_fingerprint"]),
                str(record["idempotency_key"]),
            ),
        )
        current = _quota_row(conn, int(cursor.lastrowid))
    if current is None:
        raise RuntimeError("created quota disappeared")
    return current, True


def get_usage_quota_record(
    *,
    quota_record_id: int | None = None,
    quota_id: str | None = None,
    user_id: int | None = None,
) -> dict[str, Any] | None:
    if quota_record_id is None and not str(quota_id or "").strip():
        raise ValueError("quota identity is required")
    conditions: list[str] = []
    params: list[Any] = []
    if quota_record_id is not None:
        conditions.append("id = ?")
        params.append(int(quota_record_id))
    else:
        conditions.append("quota_id = ?")
        params.append(str(quota_id))
    if user_id is not None:
        conditions.append("user_id = ?")
        params.append(int(user_id))
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM usage_quotas WHERE " + " AND ".join(conditions),
            params,
        ).fetchone()
        if row is None:
            return None
        return _quota_row(conn, int(row["id"]), effective=True)


def list_usage_quota_records(
    *,
    user_id: int | None = None,
    feature_key: str | None = None,
    states: tuple[str, ...] = (),
    offset: int = 0,
    limit: int = 50,
) -> tuple[list[dict[str, Any]], int]:
    safe_offset, safe_limit = _bounded_page(offset, limit)
    conditions: list[str] = []
    params: list[Any] = []
    if user_id is not None:
        conditions.append("quota.user_id = ?")
        params.append(int(user_id))
    if feature_key is not None:
        conditions.append("quota.feature_key = ?")
        params.append(str(feature_key))
    if states:
        placeholders = ",".join("?" for _ in states)
        conditions.append(f"({QUOTA_CURRENT_STATE_SQL}) IN ({placeholders})")
        params.extend(str(item) for item in states)
    where = " WHERE " + " AND ".join(conditions) if conditions else ""
    with get_db() as conn:
        conn.execute("BEGIN")
        total = int(
            conn.execute(
                "SELECT COUNT(*) AS count FROM usage_quotas AS quota" + where,
                params,
            ).fetchone()["count"]
        )
        ids = conn.execute(
            "SELECT quota.* FROM usage_quotas AS quota"
            + where
            + " ORDER BY quota.created_at DESC, quota.id DESC LIMIT ? OFFSET ?",
            (*params, safe_limit, safe_offset),
        ).fetchall()
        return [
            row
            for row in (_quota_row(conn, int(item["id"]), effective=True) for item in ids)
            if row is not None
        ], total


def _quota_is_eligible(row: Mapping[str, Any]) -> bool:
    return (
        str(row["state"]) == "active"
        and (row.get("expires_at") is None or str(row["expires_at"]) > _utc_now())
        and int(row["used"]) < int(row["quota_limit"])
    )


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _reset_quota_if_due(
    conn: sqlite3.Connection, row: Mapping[str, Any]
) -> dict[str, Any]:
    due = conn.execute(
        f"SELECT CURRENT_TIMESTAMP AS now FROM usage_quotas AS quota "
        f"WHERE quota.id = ? AND {QUOTA_PERIOD_DUE_SQL}",
        (int(row["id"]),),
    ).fetchone()
    if due is None:
        return dict(row)
    reset_at = row["reset_at"]
    next_reset = next_quota_reset(
        datetime.fromisoformat(str(row["period_anchor_at"])).replace(tzinfo=timezone.utc),
        str(row["period"]),
        now=datetime.fromisoformat(str(due["now"])).replace(tzinfo=timezone.utc),
    )
    if next_reset is None:
        raise RuntimeError("recurring quota has no next period")
    before = int(row["used"])
    if before > 0:
        reset_key = f"quota-reset:{row['quota_id']}:{reset_at}"
        existing = conn.execute(
            "SELECT 1 FROM quota_operations WHERE user_id = ? AND idempotency_key = ?",
            (int(row["user_id"]), reset_key),
        ).fetchone()
        if existing is None:
            conn.execute(
                """
                INSERT INTO quota_operations(
                    operation_id, quota_id, user_id, operation_type, amount,
                    used_before, used_after, idempotency_key, metadata_json
                ) VALUES (?, ?, ?, 'reset', ?, ?, 0, ?, '{}')
                """,
                (
                    uuid.uuid5(
                        uuid.NAMESPACE_URL,
                        f"gimnast:{reset_key}",
                    ).hex,
                    int(row["id"]),
                    int(row["user_id"]),
                    before,
                    before,
                    reset_key,
                ),
            )
    changed = conn.execute(
        """
        UPDATE usage_quotas
        SET used = 0, state = 'active',
            reset_at = ?,
            version = version + 1, updated_at = CURRENT_TIMESTAMP
        WHERE id = ? AND version = ?
        """,
        (next_reset.strftime("%Y-%m-%d %H:%M:%S"), int(row["id"]), int(row["version"])),
    )
    if changed.rowcount != 1:
        raise RuntimeError("quota reset lost its compare-and-set")
    current = conn.execute(
        "SELECT * FROM usage_quotas WHERE id = ?", (int(row["id"]),)
    ).fetchone()
    return dict(current) if current else dict(row)


def get_effective_usage_quota_record(
    user_id: int,
    feature_key: str,
    *,
    resource_type: str = "user",
    resource_key: str = "",
    required_amount: int = 1,
) -> dict[str, Any] | None:
    safe_amount = max(int(required_amount), 1)
    with get_db() as conn:
        rows = conn.execute(
            f"""
            SELECT quota.* FROM usage_quotas AS quota
            WHERE quota.user_id = ? AND quota.feature_key = ?
              AND quota.resource_type = ? AND quota.resource_key = ?
              AND {QUOTA_AVAILABLE_SQL}
            ORDER BY ({QUOTA_REMAINING_SQL}) DESC,
                     (quota.expires_at IS NULL) DESC,
                     quota.expires_at DESC,
                     quota.id DESC
            """,
            (
                int(user_id),
                str(feature_key),
                str(resource_type),
                str(resource_key),
            ),
        ).fetchall()
        for raw in rows:
            row = _quota_row(conn, int(raw['id']), effective=True)
            if (
                _quota_is_eligible(row)
                and int(row["quota_limit"]) - int(row["used"]) >= safe_amount
            ):
                return row
        if rows:
            return _quota_row(conn, int(rows[0]["id"]), effective=True)
        return None


def reset_due_usage_quota_records(*, limit: int = 100) -> int:
    """Persist due periods in bounded worker maintenance, never in a read."""
    with get_db() as conn:
        conn.execute('BEGIN IMMEDIATE')
        rows = conn.execute(
            f'SELECT quota.* FROM usage_quotas AS quota WHERE {QUOTA_PERIOD_DUE_SQL} '
            'ORDER BY quota.reset_at, quota.id LIMIT ?', (min(max(int(limit), 1), 500),),
        ).fetchall()
        for row in rows:
            _reset_quota_if_due(conn, dict(row))
        return len(rows)


def get_quota_operation_by_idempotency_record(
    user_id: int, idempotency_key: str
) -> dict[str, Any] | None:
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM quota_operations "
            "WHERE user_id = ? AND idempotency_key = ?",
            (int(user_id), str(idempotency_key)),
        ).fetchone()
        return dict(row) if row else None


def consume_usage_quota_record(
    quota_record_id: int | None,
    *,
    user_id: int,
    amount: int,
    idempotency_key: str,
    request_fingerprint: str,
    actor_user_id: int | None,
    event_factory: Callable[[str, Mapping[str, Any], Mapping[str, Any]], Mapping[str, Any]],
    source_workflow_run_id: str | None = None,
    source_workflow_step_key: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any], bool]:
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        replay = conn.execute(
            """
            SELECT operation.*, quota.feature_key
            FROM quota_operations AS operation
            JOIN usage_quotas AS quota ON quota.id = operation.quota_id
            WHERE operation.user_id = ? AND operation.idempotency_key = ?
            """,
            (int(user_id), str(idempotency_key)),
        ).fetchone()
        if replay:
            metadata = json.loads(str(replay["metadata_json"] or "{}"))
            if (
                str(replay["operation_type"]) != "consume"
                or int(replay["amount"]) != int(amount)
                or str(metadata.get("request_fingerprint")) != request_fingerprint
            ):
                raise ValueError("quota idempotency key is bound to another request")
            current = _quota_row(conn, int(replay["quota_id"]))
            if current is None:
                raise RuntimeError("quota replay target disappeared")
            return current, dict(replay), False

        require_live_workflow_step(
            conn, user_id=user_id, run_id=source_workflow_run_id,
            step_key=source_workflow_step_key,
        )
        if quota_record_id is None:
            raise ValueError("quota is unavailable")
        raw = conn.execute(
            f"""
            SELECT quota.* FROM usage_quotas AS quota
            WHERE quota.id = ? AND quota.user_id = ?
              AND {QUOTA_AVAILABLE_SQL}
            """,
            (int(quota_record_id), int(user_id)),
        ).fetchone()
        if raw is None:
            raise ValueError("quota is unavailable")
        row = _reset_quota_if_due(conn, dict(raw))
        before = int(row["used"])
        after = before + int(amount)
        if after > int(row["quota_limit"]):
            raise ValueError("quota is exhausted")
        operation_id = uuid.uuid4().hex
        metadata_json = json.dumps(
            {"request_fingerprint": request_fingerprint},
            sort_keys=True,
            separators=(",", ":"),
        )
        cursor = conn.execute(
            """
            INSERT INTO quota_operations(
                operation_id, quota_id, user_id, operation_type, amount,
                used_before, used_after, idempotency_key,
                actor_user_id, metadata_json
            ) VALUES (?, ?, ?, 'consume', ?, ?, ?, ?, ?, ?)
            """,
            (
                operation_id,
                int(row["id"]),
                int(user_id),
                int(amount),
                before,
                after,
                str(idempotency_key),
                actor_user_id,
                metadata_json,
            ),
        )
        quota_update = conn.execute(
            """
            UPDATE usage_quotas
            SET used = ?, state = CASE WHEN ? = quota_limit
                    THEN 'exhausted' ELSE 'active' END,
                version = version + 1, updated_at = CURRENT_TIMESTAMP
            WHERE id = ? AND version = ?
            """,
            (after, after, int(row["id"]), int(row["version"])),
        )
        if quota_update.rowcount != 1:
            raise RuntimeError("quota consumption lost its compare-and-set")
        quota_configuration = json.loads(str(row.get("configuration_json") or "{}"))
        if (
            quota_configuration.get("access_use") is True
            and row.get("source_access_grant_id") is not None
        ):
            conn.execute(
                """
                UPDATE access_grants
                SET remaining_uses = ?,
                    state = CASE WHEN ? = 0 THEN 'exhausted' ELSE state END,
                    version = version + 1, updated_at = CURRENT_TIMESTAMP
                WHERE id = ? AND state = 'active'
                """,
                (
                    max(int(row["quota_limit"]) - after, 0),
                    max(int(row["quota_limit"]) - after, 0),
                    int(row["source_access_grant_id"]),
                ),
            )
        current = _quota_row(conn, int(row["id"]))
        operation = conn.execute(
            "SELECT * FROM quota_operations WHERE id = ?",
            (int(cursor.lastrowid),),
        ).fetchone()
        if current is None or operation is None:
            raise RuntimeError("quota consumption result disappeared")
        operation = dict(operation)
        insert_outbox_event_record(
            dict(event_factory("quota.consumed", current, operation)), conn=conn
        )
        if after == int(current["quota_limit"]):
            insert_outbox_event_record(
                dict(event_factory("quota.exhausted", current, operation)), conn=conn
            )
    return current, dict(operation), True


def compensate_quota_operation_record(
    operation_id: str,
    *,
    idempotency_key: str,
    actor_user_id: int | None = None,
) -> tuple[dict[str, Any], dict[str, Any], bool]:
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        source = conn.execute(
            "SELECT * FROM quota_operations WHERE operation_id = ?",
            (str(operation_id),),
        ).fetchone()
        if source is None or str(source["operation_type"]) != "consume":
            raise KeyError("quota consumption operation not found")
        replay = conn.execute(
            "SELECT * FROM quota_operations WHERE user_id = ? AND idempotency_key = ?",
            (int(source["user_id"]), str(idempotency_key)),
        ).fetchone()
        if replay:
            if (
                str(replay["operation_type"]) != "compensate"
                or int(replay["reference_operation_id"] or 0) != int(source["id"])
            ):
                raise ValueError("quota idempotency key is bound to another request")
            current = _quota_row(conn, int(source["quota_id"]))
            if current is None:
                raise RuntimeError("quota compensation target disappeared")
            return current, dict(replay), False
        duplicate = conn.execute(
            "SELECT 1 FROM quota_operations "
            "WHERE operation_type = 'compensate' AND reference_operation_id = ?",
            (int(source["id"]),),
        ).fetchone()
        if duplicate:
            raise ValueError("quota consumption is already compensated")
        quota = conn.execute(
            "SELECT * FROM usage_quotas WHERE id = ?",
            (int(source["quota_id"]),),
        ).fetchone()
        if quota is None:
            raise RuntimeError("quota compensation target disappeared")
        quota = _reset_quota_if_due(conn, dict(quota))
        amount = int(source["amount"])
        before = int(quota["used"])
        later_reset = conn.execute(
            "SELECT 1 FROM quota_operations WHERE quota_id = ? AND operation_type = 'reset' AND id > ? LIMIT 1",
            (int(quota['id']), int(source['id'])),
        ).fetchone()
        after = before if later_reset else max(before - amount, 0)
        cursor = conn.execute(
            """
            INSERT INTO quota_operations(
                operation_id, quota_id, user_id, operation_type, amount,
                used_before, used_after, reference_operation_id,
                idempotency_key, actor_user_id, metadata_json
            ) VALUES (?, ?, ?, 'compensate', ?, ?, ?, ?, ?, ?, '{}')
            """,
            (
                uuid.uuid4().hex,
                int(quota["id"]),
                int(quota["user_id"]),
                amount,
                before,
                after,
                int(source["id"]),
                str(idempotency_key),
                actor_user_id,
            ),
        )
        state = str(quota["state"])
        if state == "exhausted" and after < int(quota['quota_limit']):
            state = "active"
        conn.execute(
            "UPDATE usage_quotas SET used = ?, state = ?, "
            "version = version + 1, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (after, state, int(quota["id"])),
        )
        quota_configuration = json.loads(
            str(quota["configuration_json"] or "{}")
        )
        if (
            quota_configuration.get("access_use") is True
            and quota["source_access_grant_id"] is not None
        ):
            conn.execute(
                """
                UPDATE access_grants
                SET remaining_uses = ?,
                    state = CASE WHEN state = 'exhausted'
                                 THEN 'active' ELSE state END,
                    version = version + 1, updated_at = CURRENT_TIMESTAMP
                WHERE id = ? AND state IN ('active', 'exhausted')
                """,
                (
                    max(int(quota["quota_limit"]) - after, 0),
                    int(quota["source_access_grant_id"]),
                ),
            )
        current = _quota_row(conn, int(quota["id"]))
        operation = conn.execute(
            "SELECT * FROM quota_operations WHERE id = ?",
            (int(cursor.lastrowid),),
        ).fetchone()
    if current is None or operation is None:
        raise RuntimeError("quota compensation result disappeared")
    return current, dict(operation), True


def list_due_access_lifecycle_records(
    *, reminder_seconds: int, limit: int = 100
) -> list[dict[str, Any]]:
    safe_limit = min(max(int(limit), 1), 500)
    safe_reminder = min(max(int(reminder_seconds), 0), 31_536_000)
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT id,
                   CASE
                     WHEN expires_at <= CURRENT_TIMESTAMP
                       THEN 'expire'
                     WHEN state = 'scheduled' AND starts_at <= CURRENT_TIMESTAMP
                       THEN 'activate'
                     ELSE 'expiring'
                   END AS lifecycle_action
            FROM access_grants
            WHERE (state = 'scheduled' AND starts_at <= CURRENT_TIMESTAMP)
               OR (state IN ('active', 'exhausted') AND expires_at IS NOT NULL
                   AND expires_at <= CURRENT_TIMESTAMP)
               OR (state = 'active' AND expires_at IS NOT NULL
                   AND expires_at > CURRENT_TIMESTAMP
                   AND expires_at <= datetime(CURRENT_TIMESTAMP, ?)
                   AND expiring_event_at IS NULL)
            ORDER BY CASE
                       WHEN expires_at <= CURRENT_TIMESTAMP
                         THEN 0
                       WHEN state = 'scheduled' AND starts_at <= CURRENT_TIMESTAMP
                         THEN 1
                       ELSE 2 END,
                     COALESCE(expires_at, starts_at), id
            LIMIT ?
            """,
            (f"+{safe_reminder} seconds", safe_limit),
        ).fetchall()
        return [
            {**(_access_row(conn, int(row["id"])) or {}),
             "lifecycle_action": str(row["lifecycle_action"])}
            for row in rows
        ]


def transition_access_grant_record(
    access_id: int,
    *,
    action: str,
    event_record: Mapping[str, Any],
) -> tuple[dict[str, Any], bool]:
    normalized = str(action).strip().casefold()
    if normalized not in {"activate", "expiring", "expire"}:
        raise ValueError("unsupported access lifecycle transition")
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        current = _access_row(conn, int(access_id))
        if current is None:
            raise KeyError("access grant not found")
        if normalized == "activate":
            cursor = conn.execute(
                """
                UPDATE access_grants
                SET state = 'active', version = version + 1,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ? AND state = 'scheduled'
                  AND starts_at <= CURRENT_TIMESTAMP
                  AND (expires_at IS NULL OR expires_at > CURRENT_TIMESTAMP)
                """,
                (int(access_id),),
            )
        elif normalized == "expiring":
            cursor = conn.execute(
                """
                UPDATE access_grants
                SET expiring_event_at = CURRENT_TIMESTAMP,
                    version = version + 1, updated_at = CURRENT_TIMESTAMP
                WHERE id = ? AND state = 'active'
                  AND expires_at IS NOT NULL
                  AND expires_at > CURRENT_TIMESTAMP
                  AND expiring_event_at IS NULL
                """,
                (int(access_id),),
            )
        else:
            cursor = conn.execute(
                """
                UPDATE access_grants
                SET state = 'expired', expired_event_at = CURRENT_TIMESTAMP,
                    version = version + 1, updated_at = CURRENT_TIMESTAMP
                WHERE id = ? AND state IN ('scheduled', 'active', 'exhausted')
                  AND expires_at IS NOT NULL
                  AND expires_at <= CURRENT_TIMESTAMP
                """,
                (int(access_id),),
            )
            if cursor.rowcount:
                conn.execute(
                    """
                    UPDATE usage_quotas
                    SET state = 'expired', version = version + 1,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE source_access_grant_id = ?
                      AND state IN ('active', 'exhausted')
                    """,
                    (int(access_id),),
                )
        changed = bool(cursor.rowcount)
        if changed:
            insert_outbox_event_record(dict(event_record), conn=conn)
        result = _access_row(conn, int(access_id))
    if result is None:
        raise RuntimeError("access grant disappeared after lifecycle transition")
    return result, changed


def revoke_access_grant_record(
    *,
    user_id: int,
    idempotency_key: str,
    request_fingerprint: str,
    event_factory: Callable[[Mapping[str, Any]], Mapping[str, Any]],
    grant_id: str | None = None,
    scope_key: str | None = None,
    source_order_id: int | None = None,
    source_order_item_id: int | None = None,
    source_workflow_run_id: str | None = None,
    source_workflow_step_key: str | None = None,
) -> tuple[dict[str, Any], bool]:
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        replay = conn.execute(
            "SELECT id, revoke_request_fingerprint FROM access_grants "
            "WHERE user_id = ? AND revoke_idempotency_key = ?",
            (int(user_id), str(idempotency_key)),
        ).fetchone()
        if replay is not None:
            if str(replay["revoke_request_fingerprint"]) != request_fingerprint:
                raise ValueError("revoke idempotency key is bound to another request")
            original = _access_row(conn, int(replay["id"]))
            if original is None:
                raise RuntimeError("access revocation replay target disappeared")
            return original, False
        require_live_workflow_step(
            conn, user_id=user_id, run_id=source_workflow_run_id,
            step_key=source_workflow_step_key,
        )
        conditions = ["user_id = ?"]
        params: list[Any] = [int(user_id)]
        if grant_id is not None:
            conditions.append("grant_id = ?")
            params.append(str(grant_id))
        elif scope_key is not None:
            conditions.append("scope_key = ?")
            params.append(str(scope_key))
            if source_order_id is not None:
                conditions.append("source_order_id = ?")
                params.append(int(source_order_id))
            if source_order_item_id is not None:
                conditions.append("source_order_item_id = ?")
                params.append(int(source_order_item_id))
        else:
            raise ValueError("grant_id or scope_key is required")
        selected = conn.execute(
            "SELECT id FROM access_grants WHERE " + " AND ".join(conditions)
            + " ORDER BY id DESC LIMIT 1", params,
        ).fetchone()
        current = _access_row(conn, int(selected["id"])) if selected else None
        if current is None:
            raise KeyError("access grant not found")
        access_id = int(current["id"])
        if current["state"] in {"expired", "exhausted", "revoked"}:
            raise ValueError("access grant is already terminal")
        conn.execute(
            """
            UPDATE access_grants
            SET state = 'revoked', revoked_at = CURRENT_TIMESTAMP,
                revoke_idempotency_key = ?, revoke_request_fingerprint = ?,
                version = version + 1,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (str(idempotency_key), request_fingerprint, int(access_id)),
        )
        conn.execute(
            """
            UPDATE usage_quotas
            SET state = 'revoked', version = version + 1,
                updated_at = CURRENT_TIMESTAMP
            WHERE source_access_grant_id = ?
              AND state IN ('active', 'exhausted')
            """,
            (int(access_id),),
        )
        insert_outbox_event_record(dict(event_factory(current)), conn=conn)
        result = _access_row(conn, int(access_id))
    if result is None:
        raise RuntimeError("access grant disappeared after revocation")
    return result, True


def expire_due_standalone_quota_records(*, limit: int = 100) -> int:
    safe_limit = min(max(int(limit), 1), 500)
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        ids = [
            int(row["id"])
            for row in conn.execute(
                """
                SELECT id FROM usage_quotas
                WHERE source_access_grant_id IS NULL
                  AND state IN ('active', 'exhausted')
                  AND expires_at IS NOT NULL
                  AND expires_at <= CURRENT_TIMESTAMP
                ORDER BY expires_at, id LIMIT ?
                """,
                (safe_limit,),
            ).fetchall()
        ]
        if ids:
            placeholders = ",".join("?" for _ in ids)
            conn.execute(
                f"UPDATE usage_quotas SET state = 'expired', "
                f"version = version + 1, updated_at = CURRENT_TIMESTAMP "
                f"WHERE id IN ({placeholders})",
                ids,
            )
        return len(ids)


def list_quota_operation_records(
    *, quota_record_id: int, offset: int = 0, limit: int = 50
) -> tuple[list[dict[str, Any]], int]:
    safe_offset, safe_limit = _bounded_page(offset, limit)
    with get_db() as conn:
        total = int(
            conn.execute(
                "SELECT COUNT(*) AS count FROM quota_operations WHERE quota_id = ?",
                (int(quota_record_id),),
            ).fetchone()["count"]
        )
        rows = conn.execute(
            "SELECT operation.*, EXISTS("
            "SELECT 1 FROM quota_operations AS compensation "
            "WHERE compensation.operation_type = 'compensate' "
            "AND compensation.reference_operation_id = operation.id"
            ") AS is_compensated "
            "FROM quota_operations AS operation WHERE operation.quota_id = ? "
            "ORDER BY operation.created_at DESC, operation.id DESC LIMIT ? OFFSET ?",
            (int(quota_record_id), safe_limit, safe_offset),
        ).fetchall()
        return [dict(row) for row in rows], total


def select_order_item_fulfillment_workflow_record(order_id: int, workflow_id: int) -> dict[str, Any]:
    """Persist the first selected scenario before creating its idempotent run."""
    from .db_commerce import _order_item_row, sync_order_fulfillment_aggregate

    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        order = _order_item_row(conn, int(order_id))
        if order is None:
            raise KeyError("Order not found")
        if order.get("fulfillment_selected_workflow_id") is not None:
            return order
        if (order["checkout_status"] != "completed"
                or order["payment_status"] not in {"confirmed", "not_required"}
                or order["stock_status"] not in {"not_required", "consumed"}
                or order["fulfillment_status"] != "queued"):
            raise ValueError("Order is not ready for fulfillment selection")
        conn.execute(
            "UPDATE order_items SET fulfillment_selected_workflow_id=?, version=version+1, "
            "updated_at=CURRENT_TIMESTAMP WHERE id=?", (int(workflow_id), int(order_id)),
        )
        return _order_item_row(conn, int(order_id))


def link_order_item_fulfillment_run_record(
    order_id: int,
    workflow_run_id: str,
    *,
    started_event_record: Mapping[str, Any],
    cancellation_event_factory: Callable[[Mapping[str, Any], Mapping[str, Any]], Mapping[str, Any]],
) -> tuple[dict[str, Any], bool]:
    """Bind one selected scenario, including cancellation before linkage."""
    from .db_commerce import _order_item_row, sync_order_fulfillment_aggregate

    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        order = _order_item_row(conn, int(order_id))
        if order is None:
            raise KeyError("Order not found")
        if str(order.get("workflow_run_id") or "") == str(workflow_run_id):
            return order, False
        if order.get("workflow_run_id") is not None:
            raise ValueError("Order is already bound to another workflow run")
        if order["payment_status"] not in {"confirmed", "not_required"}:
            raise ValueError("Order is not financially complete")
        if order["stock_status"] not in {"not_required", "consumed"}:
            raise ValueError("Order stock is not allocated")
        if order["fulfillment_status"] != "queued":
            raise ValueError("Order is not queued for fulfillment")
        run = conn.execute(
            "SELECT * FROM workflow_runs WHERE run_id = ?",
            (str(workflow_run_id),),
        ).fetchone()
        if (
            run is None or run["workflow_id"] != order["fulfillment_selected_workflow_id"]
            or run["trigger_type"] != "payment_confirmation"
            or run["idempotency_key"] != f"order-item:{order['id']}:fulfillment"
            or run["subject_type"] != "order_item"
            or run["actor_user_id"] != int(order["user_id"])
            or json.loads(run["subject_json"]).get("order_item_id") != int(order["id"])
            or json.loads(run["subject_json"]).get("order_id") != int(order["order_id"])
        ):
            raise ValueError("workflow run does not match the Order identity or owner")
        conn.execute(
            """
            UPDATE order_items
            SET workflow_run_id = ?, fulfillment_status = 'running',
                fulfillment_started_at = COALESCE(
                    fulfillment_started_at, CURRENT_TIMESTAMP
                ),
                diagnostic_error_code = NULL, diagnostic_error_detail = NULL,
                version = version + 1, updated_at = CURRENT_TIMESTAMP
            WHERE id = ? AND workflow_run_id IS NULL
              AND fulfillment_status = 'queued'
            """,
            (str(workflow_run_id), int(order_id)),
        )
        if run["status"] == "canceled":
            sync_order_item_fulfillment_terminal_in_transaction(
                conn, run=dict(run), event_factory=cancellation_event_factory,
            )
        else:
            insert_outbox_event_record(dict(started_event_record), conn=conn)
        sync_order_fulfillment_aggregate(conn, order["order_id"])
        result = _order_item_row(conn, int(order_id))
    if result is None:
        raise RuntimeError("Order disappeared after fulfillment binding")
    return result, True


def fail_unconfigured_order_item_fulfillment_record(
    order_id: int,
    *,
    event_record: Mapping[str, Any],
) -> tuple[dict[str, Any], bool]:
    """Fail a queued Order honestly when its immutable snapshot has no workflow."""
    from .db_commerce import _order_item_row, sync_order_fulfillment_aggregate

    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        order = _order_item_row(conn, int(order_id))
        if order is None:
            raise KeyError("Order not found")
        if order["fulfillment_status"] == "failed" and order.get(
            "diagnostic_error_code"
        ) == "fulfillment_workflow_missing":
            return order, False
        if (
            order["fulfillment_status"] != "queued"
            or order["payment_status"] not in {"confirmed", "not_required"}
            or order.get("fulfillment_workflow_revision_id") is not None
        ):
            raise ValueError("Order is not an unconfigured fulfillment candidate")
        conn.execute(
            """
            UPDATE order_items
            SET fulfillment_status = 'failed',
                fulfillment_result_json = '{"reason":"workflow_missing"}',
                diagnostic_error_code = 'fulfillment_workflow_missing',
                diagnostic_error_detail =
                    'The immutable Order snapshot has no fulfillment workflow.',
                fulfillment_completed_at = CURRENT_TIMESTAMP,
                version = version + 1, updated_at = CURRENT_TIMESTAMP
            WHERE id = ? AND fulfillment_status = 'queued'
            """,
            (int(order_id),),
        )
        insert_outbox_event_record(dict(event_record), conn=conn)
        sync_order_fulfillment_aggregate(conn, order["order_id"])
        result = _order_item_row(conn, int(order_id))
    if result is None:
        raise RuntimeError("Order disappeared after fulfillment failure")
    return result, True


def get_order_item_by_workflow_run_record(
    workflow_run_id: str,
) -> dict[str, Any] | None:
    from .db_commerce import _order_item_row, sync_order_fulfillment_aggregate

    with get_db() as conn:
        row = conn.execute(
            "SELECT id FROM order_items WHERE workflow_run_id = ?",
            (str(workflow_run_id),),
        ).fetchone()
        return _order_item_row(conn, int(row["id"])) if row else None


def sync_order_item_fulfillment_record(
    workflow_run_id: str,
    *,
    expected_run_version: int,
    fulfillment_status: str,
    result_json: str,
    error_code: str | None,
    error_detail: str | None,
    event_record: Mapping[str, Any] | None,
    conn: sqlite3.Connection | None = None,
) -> tuple[dict[str, Any] | None, bool]:
    """Mirror a pinned workflow state into its Order and optional event."""
    from .db_commerce import _order_item_row, sync_order_fulfillment_aggregate

    owns_transaction = conn is None
    with (get_db() if owns_transaction else nullcontext(conn)) as conn:
        if owns_transaction:
            conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT id FROM order_items WHERE workflow_run_id = ?",
            (str(workflow_run_id),),
        ).fetchone()
        if row is None:
            return None, False
        order = _order_item_row(conn, int(row["id"]))
        if order is None:
            raise RuntimeError("linked Order disappeared")
        run = conn.execute(
            "SELECT version FROM workflow_runs WHERE run_id = ?", (str(workflow_run_id),),
        ).fetchone()
        if run is None or run["version"] != expected_run_version:
            return order, False
        current = str(order["fulfillment_status"])
        target = str(fulfillment_status)
        if current == target and order["fulfillment_result_json"] == result_json:
            return order, False
        if current in {"completed", "canceled"}:
            return order, False
        conn.execute(
            """
            UPDATE order_items
            SET fulfillment_status = ?, fulfillment_result_json = ?,
                diagnostic_error_code = ?, diagnostic_error_detail = ?,
                fulfillment_completed_at = CASE
                    WHEN ? IN ('completed', 'failed', 'canceled')
                    THEN CURRENT_TIMESTAMP ELSE NULL END,
                version = version + 1, updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (
                target,
                str(result_json),
                error_code,
                error_detail,
                target,
                int(order["id"]),
            ),
        )
        if event_record is not None and current != target:
            insert_outbox_event_record(dict(event_record), conn=conn)
        sync_order_fulfillment_aggregate(conn, order["order_id"])
        result = _order_item_row(conn, int(order["id"]))
    return result, True


def sync_order_item_fulfillment_terminal_in_transaction(
    conn: sqlite3.Connection,
    *,
    run: Mapping[str, Any],
    event_factory: Callable[[Mapping[str, Any], Mapping[str, Any]], Mapping[str, Any]],
) -> bool:
    """Mirror canceled/failed fulfillment and its event in the caller's transaction."""
    from .db_commerce import _order_item_row, sync_order_fulfillment_aggregate

    status = str(run["status"])
    if status not in {"canceled", "failed"}:
        raise ValueError("fulfillment workflow must be canceled or failed first")
    linked = conn.execute(
        "SELECT id FROM order_items WHERE workflow_run_id = ?", (str(run["run_id"]),),
    ).fetchone()
    if linked is None:
        return False
    order = _order_item_row(conn, int(linked["id"]))
    if order is None:
        raise RuntimeError("linked Order disappeared")
    error_code = str(run.get("last_error_code") or "").strip() or None
    result = {
        "workflow_run_id": str(run["run_id"]), "workflow_status": status,
        "current_step_key": run.get("current_step_key"),
        "version": int(run["version"]), "error_code": error_code,
    }
    _, changed = sync_order_item_fulfillment_record(
        str(run["run_id"]), expected_run_version=int(run["version"]), fulfillment_status=status,
        result_json=json.dumps(result, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
        error_code=error_code, error_detail=run.get("last_error_detail"),
        event_record=event_factory(order, run), conn=conn,
    )
    return changed


__all__ = [
    "compensate_quota_operation_record",
    "consume_usage_quota_record",
    "create_access_bundle_record",
    "create_usage_quota_record",
    "expire_due_standalone_quota_records",
    "reset_due_usage_quota_records",
    "fail_unconfigured_order_item_fulfillment_record",
    "get_access_grant_record",
    "get_effective_access_grant_record",
    "get_effective_usage_quota_record",
    "get_order_item_by_workflow_run_record",
    "get_quota_operation_by_idempotency_record",
    "get_usage_quota_record",
    "link_order_item_fulfillment_run_record",
    "list_access_grant_records",
    "list_due_access_lifecycle_records",
    "list_quota_operation_records",
    "list_usage_quota_records",
    "revoke_access_grant_record",
    "select_order_item_fulfillment_workflow_record",
    "sync_order_item_fulfillment_record",
    "sync_order_item_fulfillment_terminal_in_transaction",
    "transition_access_grant_record",
]
