"""Persistence for schedule occurrences and durable background jobs."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Mapping

from .connection import get_db
from .db_events import insert_outbox_event_record


SCHEDULE_STATUSES = frozenset({"active", "paused", "completed", "archived", "error"})
SCHEDULE_OCCURRENCE_STATUSES = frozenset(
    {
        "pending",
        "processing",
        "dispatched",
        "retryable_failed",
        "terminal_failed",
        "canceled",
    }
)
BACKGROUND_JOB_STATES = frozenset(
    {
        "queued",
        "claimed",
        "running",
        "completed",
        "retryable_failed",
        "terminal_failed",
        "canceled",
    }
)


def _utc_text(value: datetime | None = None) -> str:
    current = value or datetime.now(timezone.utc)
    return current.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _future_text(seconds: int) -> str:
    return _utc_text(datetime.now(timezone.utc) + timedelta(seconds=max(0, int(seconds))))


def _row(value: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(value) if value is not None else None


def create_schedule_definition_record(record: Mapping[str, Any]) -> tuple[dict[str, Any], bool]:
    """Insert one normalized definition and return an idempotent existing row."""
    with get_db() as conn:
        try:
            cursor = conn.execute(
                """
                INSERT INTO schedule_definitions (
                    schedule_key, owner_type, owner_id, is_system, is_ephemeral,
                    status, schedule_type, schedule_config_json, timezone,
                    misfire_policy, target_type, target_config_json, next_run_at,
                    created_by_user_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record["schedule_key"],
                    record["owner_type"],
                    record["owner_id"],
                    int(bool(record.get("is_system"))),
                    int(bool(record.get("is_ephemeral"))),
                    record.get("status", "active"),
                    record["schedule_type"],
                    record["schedule_config_json"],
                    record["timezone"],
                    record["misfire_policy"],
                    record["target_type"],
                    record["target_config_json"],
                    record.get("next_run_at"),
                    record.get("created_by_user_id"),
                ),
            )
            created = cursor.rowcount == 1
        except sqlite3.IntegrityError:
            created = False
        row = conn.execute(
            "SELECT * FROM schedule_definitions WHERE schedule_key = ?",
            (record["schedule_key"],),
        ).fetchone()
        if row is None:
            raise RuntimeError("schedule insert failed without an idempotent row")
    return dict(row), created


def get_schedule_definition(schedule_id: int) -> dict[str, Any] | None:
    with get_db() as conn:
        return _row(
            conn.execute(
                "SELECT * FROM schedule_definitions WHERE id = ?",
                (int(schedule_id),),
            ).fetchone()
        )


def get_schedule_definition_by_key(schedule_key: str) -> dict[str, Any] | None:
    with get_db() as conn:
        return _row(
            conn.execute(
                "SELECT * FROM schedule_definitions WHERE schedule_key = ?",
                (str(schedule_key),),
            ).fetchone()
        )


def list_schedule_definitions(
    *,
    status: str = "all",
    owner_type: str | None = None,
    owner_id: str | None = None,
    include_ephemeral: bool = True,
    offset: int = 0,
    limit: int = 50,
    filter_actor: bool = False,
    actor_id: int | None = None,
) -> tuple[list[dict[str, Any]], int]:
    clauses: list[str] = []
    params: list[Any] = []
    if filter_actor:
        clauses.append("created_by_user_id IS ?")
        params.append(actor_id)
    if status != "all":
        clauses.append("status = ?")
        params.append(str(status))
    if owner_type is not None:
        clauses.append("owner_type = ?")
        params.append(str(owner_type))
    if owner_id is not None:
        clauses.append("owner_id = ?")
        params.append(str(owner_id))
    if not include_ephemeral:
        clauses.append("is_ephemeral = 0")
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    bounded_offset = max(0, int(offset))
    bounded_limit = max(1, min(int(limit), 200))
    with get_db() as conn:
        total = int(
            conn.execute(
                f"SELECT COUNT(*) AS count FROM schedule_definitions{where}",
                params,
            ).fetchone()["count"]
        )
        rows = conn.execute(
            f"""
            SELECT * FROM schedule_definitions{where}
            ORDER BY is_system DESC, schedule_key, id
            LIMIT ? OFFSET ?
            """,
            (*params, bounded_limit, bounded_offset),
        ).fetchall()
    return [dict(item) for item in rows], total


def update_schedule_definition_record(
    schedule_id: int,
    *,
    expected_version: int,
    record: Mapping[str, Any],
    replace_generation: bool,
) -> dict[str, Any] | None:
    """Replace a normalized definition with compare-and-set semantics."""
    with get_db() as conn:
        cursor = conn.execute(
            """
            UPDATE schedule_definitions
            SET status = ?, schedule_type = ?, schedule_config_json = ?,
                timezone = ?, misfire_policy = ?, target_type = ?,
                target_config_json = ?, next_run_at = ?,
                generation = generation + ?, version = version + 1,
                last_error_code = NULL, last_error_detail = NULL,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ? AND version = ?
            """,
            (
                record["status"],
                record["schedule_type"],
                record["schedule_config_json"],
                record["timezone"],
                record["misfire_policy"],
                record["target_type"],
                record["target_config_json"],
                record.get("next_run_at"),
                1 if replace_generation else 0,
                int(schedule_id),
                int(expected_version),
            ),
        )
        if cursor.rowcount != 1:
            return None
        if replace_generation:
            conn.execute(
                """
                UPDATE scheduled_jobs
                SET status = 'canceled', version = version + 1,
                    claim_token = NULL, claim_expires_at = NULL,
                    last_error_code = 'schedule_replaced',
                    last_error_detail = 'The schedule definition was replaced.',
                    updated_at = CURRENT_TIMESTAMP
                WHERE schedule_definition_id = ?
                  AND status IN ('pending', 'processing', 'retryable_failed')
                """,
                (int(schedule_id),),
            )
        elif record["status"] in {"paused", "archived", "completed"}:
            conn.execute(
                """
                UPDATE scheduled_jobs
                SET status = 'canceled', version = version + 1,
                    claim_token = NULL, claim_expires_at = NULL,
                    last_error_code = 'schedule_inactive',
                    last_error_detail = 'The schedule is no longer active.',
                    updated_at = CURRENT_TIMESTAMP
                WHERE schedule_definition_id = ?
                  AND status IN ('pending', 'retryable_failed')
                """,
                (int(schedule_id),),
            )
        if replace_generation:
            conn.execute(
                """
                UPDATE background_jobs
                SET cancellation_requested = 1,
                    state = CASE
                        WHEN state IN ('queued', 'retryable_failed') THEN 'canceled'
                        ELSE state
                    END,
                    completed_at = CASE
                        WHEN state IN ('queued', 'retryable_failed') THEN CURRENT_TIMESTAMP
                        ELSE completed_at
                    END,
                    last_error_classification = CASE
                        WHEN state IN ('queued', 'retryable_failed') THEN 'canceled'
                        ELSE last_error_classification
                    END,
                    last_error_code = CASE
                        WHEN state IN ('queued', 'retryable_failed') THEN 'schedule_replaced'
                        ELSE last_error_code
                    END,
                    worker_id = CASE
                        WHEN state IN ('queued', 'retryable_failed') THEN NULL
                        ELSE worker_id
                    END,
                    claim_token = CASE
                        WHEN state IN ('queued', 'retryable_failed') THEN NULL
                        ELSE claim_token
                    END,
                    claim_expires_at = CASE
                        WHEN state IN ('queued', 'retryable_failed') THEN NULL
                        ELSE claim_expires_at
                    END,
                    version = version + 1,
                    updated_at = CURRENT_TIMESTAMP
                WHERE schedule_occurrence_id IN (
                    SELECT occurrence_id FROM scheduled_jobs
                    WHERE schedule_definition_id = ?
                )
                  AND state IN ('queued', 'retryable_failed', 'claimed', 'running')
                """,
                (int(schedule_id),),
            )
        row = conn.execute(
            "SELECT * FROM schedule_definitions WHERE id = ?",
            (int(schedule_id),),
        ).fetchone()
    return _row(row)


def set_schedule_definition_status_record(
    schedule_id: int,
    status: str,
    *,
    expected_version: int,
    next_run_at: str | None = None,
) -> dict[str, Any] | None:
    if status not in SCHEDULE_STATUSES:
        raise ValueError("invalid schedule status")
    with get_db() as conn:
        cursor = conn.execute(
            """
            UPDATE schedule_definitions
            SET status = ?, next_run_at = ?, version = version + 1,
                last_error_code = NULL, last_error_detail = NULL,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ? AND version = ?
            """,
            (str(status), next_run_at, int(schedule_id), int(expected_version)),
        )
        if cursor.rowcount != 1:
            return None
        if status in {"paused", "archived", "completed"}:
            conn.execute(
                """
                UPDATE scheduled_jobs
                SET status = 'canceled', version = version + 1,
                    claim_token = NULL, claim_expires_at = NULL,
                    last_error_code = 'schedule_inactive',
                    last_error_detail = 'The schedule is no longer active.',
                    updated_at = CURRENT_TIMESTAMP
                WHERE schedule_definition_id = ?
                  AND status IN ('pending', 'retryable_failed')
                """,
                (int(schedule_id),),
            )
        row = conn.execute(
            "SELECT * FROM schedule_definitions WHERE id = ?",
            (int(schedule_id),),
        ).fetchone()
    return _row(row)


def list_due_schedule_definitions(
    *,
    limit: int = 100,
    due_at: str | None = None,
) -> list[dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT * FROM schedule_definitions
            WHERE status = 'active' AND next_run_at IS NOT NULL
              AND next_run_at <= COALESCE(?, CURRENT_TIMESTAMP)
            ORDER BY next_run_at, id
            LIMIT ?
            """,
            (due_at, max(1, min(int(limit), 500))),
        ).fetchall()
    return [dict(item) for item in rows]


def materialize_schedule_occurrences_record(
    schedule_id: int,
    *,
    expected_version: int,
    occurrences: list[Mapping[str, str]],
    next_run_at: str | None,
    complete_definition: bool,
    is_catch_up: bool = False,
) -> int:
    """Persist one bounded recovery batch and its final cursor atomically."""
    if not 1 <= len(occurrences) <= 100:
        raise ValueError("schedule occurrence batch is outside its bounded range")
    scheduled_for = str(occurrences[0]["scheduled_for"])
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        definition = conn.execute(
            """
            SELECT * FROM schedule_definitions
            WHERE id = ? AND version = ? AND status = 'active'
              AND next_run_at = ?
            """,
            (int(schedule_id), int(expected_version), str(scheduled_for)),
        ).fetchone()
        if definition is None:
            return 0
        cursor = conn.execute(
            """
            UPDATE schedule_definitions
            SET status = CASE WHEN ? THEN 'completed' ELSE status END,
                next_run_at = ?, last_scheduled_at = ?,
                version = version + 1, updated_at = CURRENT_TIMESTAMP
            WHERE id = ? AND version = ? AND status = 'active'
              AND next_run_at = ?
            """,
            (
                1 if complete_definition else 0,
                next_run_at,
                str(occurrences[-1]["scheduled_for"]),
                int(schedule_id),
                int(expected_version),
                str(scheduled_for),
            ),
        )
        if cursor.rowcount != 1:
            return 0
        conn.executemany(
            """
            INSERT INTO scheduled_jobs (
                occurrence_id, schedule_definition_id, schedule_generation,
                scheduled_for, target_type, target_config_json, is_catch_up, available_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            """,
            [(
                str(item["occurrence_id"]),
                int(schedule_id),
                int(definition["generation"]),
                str(item["scheduled_for"]),
                str(definition["target_type"]),
                str(definition["target_config_json"]),
                int(is_catch_up),
            ) for item in occurrences],
        )
    return len(occurrences)


def create_manual_schedule_occurrence_record(
    schedule_id: int,
    *,
    occurrence_id: str,
    scheduled_for: str,
) -> tuple[dict[str, Any], bool]:
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        definition = conn.execute(
            "SELECT * FROM schedule_definitions WHERE id = ?",
            (int(schedule_id),),
        ).fetchone()
        if definition is None:
            raise KeyError("schedule definition not found")
        if definition["status"] in {"archived", "completed"}:
            raise ValueError("inactive terminal schedule cannot be run manually")
        try:
            cursor = conn.execute(
                """
                INSERT INTO scheduled_jobs (
                    occurrence_id, schedule_definition_id, schedule_generation,
                    scheduled_for, target_type, target_config_json, available_at
                ) VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                """,
                (
                    str(occurrence_id),
                    int(schedule_id),
                    int(definition["generation"]),
                    str(scheduled_for),
                    str(definition["target_type"]),
                    str(definition["target_config_json"]),
                ),
            )
            created = cursor.rowcount == 1
        except sqlite3.IntegrityError:
            created = False
        row = conn.execute(
            "SELECT * FROM scheduled_jobs WHERE occurrence_id = ?",
            (str(occurrence_id),),
        ).fetchone()
        if row is None:
            raise RuntimeError("manual schedule occurrence insert failed")
    return dict(row), created


def get_scheduled_job(occurrence_id: str) -> dict[str, Any] | None:
    with get_db() as conn:
        return _row(
            conn.execute(
                "SELECT * FROM scheduled_jobs WHERE occurrence_id = ?",
                (str(occurrence_id),),
            ).fetchone()
        )


def list_scheduled_jobs(
    *,
    schedule_definition_id: int | None = None,
    statuses: Iterable[str] = (),
    offset: int = 0,
    limit: int = 50,
) -> tuple[list[dict[str, Any]], int]:
    clauses: list[str] = []
    params: list[Any] = []
    if schedule_definition_id is not None:
        clauses.append("schedule_definition_id = ?")
        params.append(int(schedule_definition_id))
    normalized_statuses = tuple(str(item) for item in statuses)
    if normalized_statuses:
        placeholders = ",".join("?" for _ in normalized_statuses)
        clauses.append(f"status IN ({placeholders})")
        params.extend(normalized_statuses)
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    with get_db() as conn:
        total = int(
            conn.execute(
                f"SELECT COUNT(*) AS count FROM scheduled_jobs{where}", params
            ).fetchone()["count"]
        )
        rows = conn.execute(
            f"""
            SELECT * FROM scheduled_jobs{where}
            ORDER BY scheduled_for DESC, occurrence_id DESC
            LIMIT ? OFFSET ?
            """,
            (*params, max(1, min(int(limit), 200)), max(0, int(offset))),
        ).fetchall()
    return [dict(item) for item in rows], total


def list_ready_scheduled_job_ids(*, limit: int = 100) -> list[str]:
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT occurrence_id FROM scheduled_jobs
            WHERE status IN ('pending', 'retryable_failed')
              AND available_at <= CURRENT_TIMESTAMP
            ORDER BY scheduled_for, created_at
            LIMIT ?
            """,
            (max(1, min(int(limit), 500)),),
        ).fetchall()
    return [str(item["occurrence_id"]) for item in rows]


def claim_scheduled_job_record(
    occurrence_id: str,
    *,
    expected_version: int,
    claim_token: str,
    lease_seconds: int,
    pacing_seconds: int = 1,
) -> dict[str, Any] | None:
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        cursor = conn.execute(
            """
            UPDATE scheduled_jobs
            SET status = 'processing', attempts = attempts + 1,
                claim_token = ?, claim_expires_at = ?,
                version = version + 1, updated_at = CURRENT_TIMESTAMP
            WHERE occurrence_id = ? AND version = ?
              AND status IN ('pending', 'retryable_failed')
              AND available_at <= CURRENT_TIMESTAMP
            """,
            (
                str(claim_token),
                _future_text(lease_seconds),
                str(occurrence_id),
                int(expected_version),
            ),
        )
        if cursor.rowcount != 1:
            return None
        row = conn.execute(
            "SELECT * FROM scheduled_jobs WHERE occurrence_id = ?",
            (str(occurrence_id),),
        ).fetchone()
        if row["is_catch_up"]:
            ready_after = _future_text(min(max(int(pacing_seconds), 1), 60))
            conn.execute(
                """
                UPDATE scheduled_jobs
                SET available_at = ?, version = version + 1,
                    updated_at = CURRENT_TIMESTAMP
                WHERE schedule_definition_id = ? AND is_catch_up = 1
                  AND status IN ('pending', 'retryable_failed') AND available_at < ?
                """,
                (ready_after, int(row["schedule_definition_id"]), ready_after),
            )
    return _row(row)


def _insert_background_job(
    conn: sqlite3.Connection,
    record: Mapping[str, Any],
) -> tuple[dict[str, Any], bool]:
    existing = conn.execute(
        """SELECT * FROM background_jobs WHERE job_id = ? OR (
            owner_type = ? AND owner_id = ? AND job_type = ? AND idempotency_key = ?)
            ORDER BY CASE WHEN job_id = ? THEN 0 ELSE 1 END LIMIT 1""",
        (record["job_id"], record["owner_type"], record["owner_id"], record["job_type"], record["idempotency_key"], record["job_id"]),
    ).fetchone()
    if existing is not None:
        if any(str(existing[field]) != str(record[field]) for field in ("owner_type", "owner_id", "job_type", "idempotency_key")):
            raise ValueError("background job identity is already bound to another request")
        return dict(existing), False
    if record.get("workflow_run_id") is not None and conn.execute(
        """SELECT 1 FROM workflow_runs AS run JOIN workflows AS definition ON definition.id = run.workflow_id
           WHERE run.run_id = ? AND run.workflow_revision_id = definition.active_revision_id
             AND run.status IN ('queued', 'running', 'awaiting_user', 'awaiting_admin', 'awaiting_external')""",
        (str(record["workflow_run_id"]),),
    ).fetchone() is None:
        raise ValueError("background job workflow is terminal or configuration changed")
    try:
        cursor = conn.execute(
            """
            INSERT INTO background_jobs (
                job_id, owner_type, owner_id, job_type, payload_version,
                payload_json, state, priority, idempotency_key, max_attempts, initial_max_attempts,
                next_attempt_at, timeout_seconds, owner_concurrency_limit,
                correlation_id, workflow_run_id, workflow_step_key,
                schedule_occurrence_id, execution_json
            ) VALUES (?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                record["job_id"],
                record["owner_type"],
                record["owner_id"],
                record["job_type"],
                int(record.get("payload_version", 1)),
                record["payload_json"],
                int(record.get("priority", 0)),
                record["idempotency_key"],
                int(record["max_attempts"]),
                int(record["max_attempts"]),
                record.get("next_attempt_at") or _utc_text(),
                int(record["timeout_seconds"]),
                int(record["owner_concurrency_limit"]),
                record["correlation_id"],
                record.get("workflow_run_id"),
                record.get("workflow_step_key"),
                record.get("schedule_occurrence_id"),
                record["execution_json"],
            ),
        )
        created = cursor.rowcount == 1
    except sqlite3.IntegrityError:
        created = False
    row = conn.execute(
        """
        SELECT * FROM background_jobs
        WHERE job_id = ? OR (
            owner_type = ? AND owner_id = ? AND job_type = ?
            AND idempotency_key = ?
        )
        ORDER BY CASE WHEN job_id = ? THEN 0 ELSE 1 END
        LIMIT 1
        """,
        (
            record["job_id"],
            record["owner_type"],
            record["owner_id"],
            record["job_type"],
            record["idempotency_key"],
            record["job_id"],
        ),
    ).fetchone()
    if row is None:
        raise RuntimeError("background job insert failed without an idempotent row")
    if any(
        str(row[field]) != str(record[field])
        for field in ("owner_type", "owner_id", "job_type", "idempotency_key")
    ):
        raise ValueError("background job identity is already bound to another request")
    return dict(row), created


def insert_background_job_record(
    record: Mapping[str, Any],
    *,
    conn: sqlite3.Connection | None = None,
) -> tuple[dict[str, Any], bool]:
    if conn is not None:
        return _insert_background_job(conn, record)
    with get_db() as owned:
        owned.execute("BEGIN IMMEDIATE")
        return _insert_background_job(owned, record)


def settle_scheduled_job_record(
    occurrence_id: str,
    *,
    expected_version: int,
    claim_token: str,
    status: str,
    event_records: Iterable[Mapping[str, Any]] = (),
    background_job_record: Mapping[str, Any] | None = None,
    error_code: str | None = None,
    error_detail: str | None = None,
    retry_delay_seconds: int = 0,
) -> dict[str, Any] | None:
    if status not in {"dispatched", "retryable_failed", "terminal_failed", "canceled"}:
        raise ValueError("invalid scheduled job settlement")
    with get_db() as conn:
        inserted_event_ids: list[str] = []
        for record in event_records:
            event, _ = insert_outbox_event_record(dict(record), conn=conn)
            inserted_event_ids.append(str(event["event_id"]))
        job_id: str | None = None
        if background_job_record is not None:
            job, _ = _insert_background_job(conn, background_job_record)
            job_id = str(job["job_id"])
        cursor = conn.execute(
            """
            UPDATE scheduled_jobs
            SET status = ?, available_at = ?, claim_token = NULL,
                claim_expires_at = NULL, trigger_event_id = ?,
                background_job_id = ?, last_error_code = ?,
                last_error_detail = ?, dispatched_at = CASE
                    WHEN ? = 'dispatched' THEN CURRENT_TIMESTAMP ELSE dispatched_at
                END,
                version = version + 1, updated_at = CURRENT_TIMESTAMP
            WHERE occurrence_id = ? AND version = ?
              AND status = 'processing' AND claim_token = ?
            """,
            (
                str(status),
                _future_text(retry_delay_seconds),
                inserted_event_ids[0] if inserted_event_ids else None,
                job_id,
                error_code,
                str(error_detail)[:512] if error_detail else None,
                str(status),
                str(occurrence_id),
                int(expected_version),
                str(claim_token),
            ),
        )
        if cursor.rowcount != 1:
            conn.rollback()
            return None
        row = conn.execute(
            "SELECT * FROM scheduled_jobs WHERE occurrence_id = ?",
            (str(occurrence_id),),
        ).fetchone()
    return _row(row)


def recover_scheduled_job_claims(*, max_attempts: int = 5, limit: int = 100) -> dict[str, int]:
    with get_db() as conn:
        terminal = int(
            conn.execute(
                """
                UPDATE scheduled_jobs
                SET status = 'terminal_failed', claim_token = NULL,
                    claim_expires_at = NULL, last_error_code = 'attempts_exhausted',
                    last_error_detail = 'The scheduler dispatch attempt limit was reached.',
                    version = version + 1, updated_at = CURRENT_TIMESTAMP
                WHERE occurrence_id IN (
                    SELECT occurrence_id FROM scheduled_jobs
                    WHERE status = 'processing' AND claim_expires_at <= CURRENT_TIMESTAMP
                      AND attempts >= ? ORDER BY claim_expires_at, occurrence_id LIMIT ?
                )
                """,
                (max(1, int(max_attempts)), min(max(int(limit), 1), 500)),
            ).rowcount
        )
        retryable = int(
            conn.execute(
                """
                UPDATE scheduled_jobs
                SET status = 'retryable_failed', available_at = CURRENT_TIMESTAMP,
                    claim_token = NULL, claim_expires_at = NULL,
                    last_error_code = 'claim_expired',
                    last_error_detail = 'An interrupted scheduler claim was recovered.',
                    version = version + 1, updated_at = CURRENT_TIMESTAMP
                WHERE occurrence_id IN (
                    SELECT occurrence_id FROM scheduled_jobs
                    WHERE status = 'processing' AND claim_expires_at <= CURRENT_TIMESTAMP
                      AND attempts < ? ORDER BY claim_expires_at, occurrence_id LIMIT ?
                )
                """,
                (max(1, int(max_attempts)), min(max(int(limit), 1), 500)),
            ).rowcount
        )
    return {"retryable": retryable, "terminal": terminal}


def retry_scheduled_job_record(occurrence_id: str) -> dict[str, Any] | None:
    with get_db() as conn:
        cursor = conn.execute(
            """
            UPDATE scheduled_jobs
            SET status = 'pending', attempts = 0, available_at = CURRENT_TIMESTAMP,
                claim_token = NULL, claim_expires_at = NULL,
                last_error_code = NULL, last_error_detail = NULL,
                version = version + 1, updated_at = CURRENT_TIMESTAMP
            WHERE occurrence_id = ?
              AND status IN ('retryable_failed', 'terminal_failed')
            """,
            (str(occurrence_id),),
        )
        if cursor.rowcount != 1:
            return None
        row = conn.execute(
            "SELECT * FROM scheduled_jobs WHERE occurrence_id = ?",
            (str(occurrence_id),),
        ).fetchone()
    return _row(row)


def get_background_job(job_id: str) -> dict[str, Any] | None:
    with get_db() as conn:
        return _row(
            conn.execute(
                "SELECT * FROM background_jobs WHERE job_id = ?", (str(job_id),)
            ).fetchone()
        )


def get_background_job_by_idempotency(
    owner_type: str, owner_id: str, job_type: str, idempotency_key: str,
) -> dict[str, Any] | None:
    with get_db() as conn:
        return _row(conn.execute(
            "SELECT * FROM background_jobs WHERE owner_type=? AND owner_id=? AND job_type=? AND idempotency_key=?",
            (owner_type, owner_id, job_type, idempotency_key),
        ).fetchone())


def list_background_jobs(
    *,
    states: Iterable[str] = (),
    owner_type: str | None = None,
    owner_id: str | None = None,
    workflow_run_id: str | None = None,
    order_id: int | None = None,
    offset: int = 0,
    limit: int = 50,
) -> tuple[list[dict[str, Any]], int]:
    clauses: list[str] = []
    params: list[Any] = []
    normalized_states = tuple(str(item) for item in states)
    if normalized_states:
        placeholders = ",".join("?" for _ in normalized_states)
        clauses.append(f"state IN ({placeholders})")
        params.extend(normalized_states)
    if owner_type is not None:
        clauses.append("owner_type = ?")
        params.append(str(owner_type))
    if owner_id is not None:
        clauses.append("owner_id = ?")
        params.append(str(owner_id))
    if order_id is not None:
        clauses.append("workflow_run_id IN (SELECT workflow_run_id FROM order_items WHERE order_id = ?)")
        params.append(int(order_id))
    if workflow_run_id is not None:
        clauses.append("workflow_run_id = ?")
        params.append(str(workflow_run_id))
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    with get_db() as conn:
        total = int(
            conn.execute(
                f"SELECT COUNT(*) AS count FROM background_jobs{where}", params
            ).fetchone()["count"]
        )
        rows = conn.execute(
            f"""
            SELECT * FROM background_jobs{where}
            ORDER BY created_at DESC, job_id DESC
            LIMIT ? OFFSET ?
            """,
            (*params, max(1, min(int(limit), 200)), max(0, int(offset))),
        ).fetchall()
    return [dict(item) for item in rows], total


def list_background_job_attempts(job_id: str) -> list[dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT * FROM background_job_attempts
            WHERE job_id = ? ORDER BY attempt_number, attempt_id
            """,
            (str(job_id),),
        ).fetchall()
    return [dict(item) for item in rows]


def list_claimable_background_job_ids(*, limit: int = 100) -> list[str]:
    with get_db() as conn:
        rows = conn.execute(
            """
            WITH ready AS (
                SELECT job_id, owner_type, owner_id, owner_concurrency_limit,
                       priority, next_attempt_at, created_at,
                       ROW_NUMBER() OVER (
                           PARTITION BY owner_type, owner_id
                           ORDER BY priority DESC, next_attempt_at, created_at, job_id
                       ) AS owner_rank
                FROM background_jobs
                WHERE state IN ('queued', 'retryable_failed')
                  AND next_attempt_at <= CURRENT_TIMESTAMP
                  AND cancellation_requested = 0
                  AND attempts < max_attempts
            ), busy AS (
                SELECT owner_type, owner_id, COUNT(*) AS busy_count
                FROM background_jobs
                WHERE state IN ('claimed', 'running')
                GROUP BY owner_type, owner_id
            )
            SELECT ready.job_id
            FROM ready
            LEFT JOIN busy
              ON busy.owner_type = ready.owner_type
             AND busy.owner_id = ready.owner_id
            WHERE ready.owner_rank <= (
                ready.owner_concurrency_limit - COALESCE(busy.busy_count, 0)
            )
            ORDER BY ready.priority DESC, ready.next_attempt_at,
                     ready.created_at, ready.job_id
            LIMIT ?
            """,
            (max(1, min(int(limit), 500)),),
        ).fetchall()
    return [str(item["job_id"]) for item in rows]


def claim_background_job_record(
    job_id: str,
    *,
    expected_version: int,
    worker_id: str,
    claim_token: str,
    attempt_id: str,
    lease_seconds: int,
    global_concurrency_limit: int,
) -> dict[str, Any] | None:
    """Atomically claim one ready job and open its immutable attempt number."""
    with get_db() as conn:
        cursor = conn.execute(
            """
            UPDATE background_jobs AS candidate
            SET state = 'claimed', attempts = attempts + 1,
                worker_id = ?, claim_token = ?, claim_expires_at = ?,
                heartbeat_at = CURRENT_TIMESTAMP, version = version + 1,
                updated_at = CURRENT_TIMESTAMP
            WHERE job_id = ? AND version = ?
              AND state IN ('queued', 'retryable_failed')
              AND next_attempt_at <= CURRENT_TIMESTAMP
              AND cancellation_requested = 0
              AND attempts < max_attempts
              AND (workflow_run_id IS NULL OR EXISTS (
                  SELECT 1 FROM workflow_runs AS run JOIN workflows AS definition ON definition.id = run.workflow_id
                  WHERE run.run_id = candidate.workflow_run_id AND run.workflow_revision_id = definition.active_revision_id
                    AND run.status NOT IN ('completed', 'canceled')
              ))
              AND (
                  SELECT COUNT(*) FROM background_jobs AS globally_busy
                  WHERE globally_busy.state IN ('claimed', 'running')
              ) < ?
              AND (
                  SELECT COUNT(*) FROM background_jobs AS busy
                  WHERE busy.owner_type = candidate.owner_type
                    AND busy.owner_id = candidate.owner_id
                    AND busy.state IN ('claimed', 'running')
              ) < candidate.owner_concurrency_limit
            """,
            (
                str(worker_id),
                str(claim_token),
                _future_text(lease_seconds),
                str(job_id),
                int(expected_version),
                max(1, min(int(global_concurrency_limit), 32)),
            ),
        )
        if cursor.rowcount != 1:
            return None
        job = conn.execute(
            "SELECT * FROM background_jobs WHERE job_id = ?", (str(job_id),)
        ).fetchone()
        if job is None:
            raise RuntimeError("claimed background job disappeared")
        conn.execute(
            """
            INSERT INTO background_job_attempts (
                attempt_id, job_id, attempt_number, worker_id, claim_token
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (
                str(attempt_id),
                str(job_id),
                int(job["attempts"]),
                str(worker_id),
                str(claim_token),
            ),
        )
    result = dict(job)
    result["attempt_id"] = str(attempt_id)
    return result


def mark_background_job_running_record(
    job_id: str,
    *,
    claim_token: str,
) -> dict[str, Any] | None:
    with get_db() as conn:
        cursor = conn.execute(
            """
            UPDATE background_jobs
            SET state = 'running', version = version + 1,
                heartbeat_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP
            WHERE job_id = ? AND state = 'claimed' AND claim_token = ?
            """,
            (str(job_id), str(claim_token)),
        )
        if cursor.rowcount != 1:
            return None
        conn.execute(
            """
            UPDATE background_job_attempts
            SET status = 'running', heartbeat_at = CURRENT_TIMESTAMP
            WHERE job_id = ? AND claim_token = ? AND status = 'claimed'
            """,
            (str(job_id), str(claim_token)),
        )
        row = conn.execute(
            "SELECT * FROM background_jobs WHERE job_id = ?", (str(job_id),)
        ).fetchone()
    return _row(row)


def heartbeat_background_job_record(
    job_id: str,
    *,
    claim_token: str,
    lease_seconds: int,
    progress_percent: int | None = None,
    progress_message: str | None = None,
) -> dict[str, Any] | None:
    with get_db() as conn:
        cursor = conn.execute(
            """
            UPDATE background_jobs
            SET heartbeat_at = CURRENT_TIMESTAMP, claim_expires_at = ?,
                progress_percent = COALESCE(?, progress_percent),
                progress_message = CASE WHEN ? THEN ? ELSE progress_message END,
                updated_at = CURRENT_TIMESTAMP
            WHERE job_id = ? AND state IN ('claimed', 'running')
              AND claim_token = ?
            """,
            (
                _future_text(lease_seconds),
                progress_percent,
                1 if progress_message is not None else 0,
                str(progress_message)[:256] if progress_message is not None else None,
                str(job_id),
                str(claim_token),
            ),
        )
        if cursor.rowcount != 1:
            return None
        conn.execute(
            """
            UPDATE background_job_attempts
            SET heartbeat_at = CURRENT_TIMESTAMP,
                progress_percent = COALESCE(?, progress_percent),
                progress_message = CASE WHEN ? THEN ? ELSE progress_message END
            WHERE job_id = ? AND claim_token = ?
              AND status IN ('claimed', 'running')
            """,
            (
                progress_percent,
                1 if progress_message is not None else 0,
                str(progress_message)[:256] if progress_message is not None else None,
                str(job_id),
                str(claim_token),
            ),
        )
        row = conn.execute(
            "SELECT * FROM background_jobs WHERE job_id = ?", (str(job_id),)
        ).fetchone()
    return _row(row)


def settle_background_job_record(
    job_id: str,
    *,
    claim_token: str,
    state: str,
    attempt_status: str,
    result_reference_json: str = "{}",
    error_classification: str | None = None,
    error_code: str | None = None,
    error_detail: str | None = None,
    retry_delay_seconds: int = 0,
    event_record: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    if state not in {"completed", "retryable_failed", "terminal_failed", "canceled"}:
        raise ValueError("invalid background job settlement")
    with get_db() as conn:
        cursor = conn.execute(
            """
            UPDATE background_jobs
            SET state = ?, next_attempt_at = ?,
                result_reference_json = ?, last_error_classification = ?,
                last_error_code = ?, last_error_detail = ?,
                progress_percent = CASE WHEN ? = 'completed' THEN 100 ELSE progress_percent END,
                worker_id = NULL, claim_token = NULL, claim_expires_at = NULL,
                completed_at = CASE
                    WHEN ? IN ('completed', 'terminal_failed', 'canceled')
                    THEN CURRENT_TIMESTAMP ELSE NULL
                END,
                version = version + 1, updated_at = CURRENT_TIMESTAMP
            WHERE job_id = ? AND state IN ('claimed', 'running')
              AND claim_token = ?
            """,
            (
                str(state),
                _future_text(retry_delay_seconds),
                str(result_reference_json),
                error_classification,
                error_code,
                str(error_detail)[:512] if error_detail else None,
                str(state),
                str(state),
                str(job_id),
                str(claim_token),
            ),
        )
        if cursor.rowcount != 1:
            return None
        if event_record is not None:
            insert_outbox_event_record(dict(event_record), conn=conn)
        conn.execute(
            """
            UPDATE background_job_attempts
            SET status = ?, completed_at = CURRENT_TIMESTAMP,
                heartbeat_at = CURRENT_TIMESTAMP,
                progress_percent = CASE WHEN ? = 'completed' THEN 100 ELSE progress_percent END,
                error_classification = ?, error_code = ?, error_detail = ?,
                duration_ms = MAX(0, CAST(
                    (julianday(CURRENT_TIMESTAMP) - julianday(started_at))
                    * 86400000 AS INTEGER
                ))
            WHERE job_id = ? AND claim_token = ?
              AND status IN ('claimed', 'running')
            """,
            (
                str(attempt_status),
                str(attempt_status),
                error_classification,
                error_code,
                str(error_detail)[:512] if error_detail else None,
                str(job_id),
                str(claim_token),
            ),
        )
        row = conn.execute(
            "SELECT * FROM background_jobs WHERE job_id = ?", (str(job_id),)
        ).fetchone()
    return _row(row)


def cancel_background_job_in_transaction(
    conn: sqlite3.Connection,
    current: Mapping[str, Any],
    *,
    event_record: Mapping[str, Any] | None,
) -> bool:
    """Request cancellation without a second transaction or missing event window."""
    if current["state"] in {"completed", "terminal_failed", "canceled"}:
        return False
    immediate = current["state"] in {"queued", "retryable_failed"}
    if immediate and event_record is not None:
        insert_outbox_event_record(dict(event_record), conn=conn)
    conn.execute(
        """
        UPDATE background_jobs SET cancellation_requested = 1,
            state = CASE WHEN state IN ('queued', 'retryable_failed') THEN 'canceled' ELSE state END,
            completed_at = CASE WHEN state IN ('queued', 'retryable_failed') THEN CURRENT_TIMESTAMP ELSE completed_at END,
            last_error_classification = CASE WHEN state IN ('queued', 'retryable_failed') THEN 'canceled' ELSE last_error_classification END,
            last_error_code = CASE WHEN state IN ('queued', 'retryable_failed') THEN 'canceled' ELSE last_error_code END,
            version = version + 1, updated_at = CURRENT_TIMESTAMP
        WHERE job_id = ?
        """, (str(current["job_id"]),),
    )
    return immediate


def request_background_job_cancel_record(
    job_id: str,
    *,
    event_record: Mapping[str, Any] | None = None,
) -> tuple[dict[str, Any] | None, bool]:
    """Request cancellation, immediately settling work that has not started."""
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        current = conn.execute(
            "SELECT * FROM background_jobs WHERE job_id = ?", (str(job_id),)
        ).fetchone()
        if current is None:
            return None, False
        immediate = cancel_background_job_in_transaction(conn, dict(current), event_record=event_record)
        row = conn.execute(
            "SELECT * FROM background_jobs WHERE job_id = ?", (str(job_id),)
        ).fetchone()
    return _row(row), bool(immediate)


def retry_background_job_in_transaction(
    conn: sqlite3.Connection, job_id: str, *, additional_attempts: int = 3,
) -> dict[str, Any] | None:
    """Retry the same job under the caller's write transaction."""
    current = conn.execute(
        "SELECT * FROM background_jobs WHERE job_id = ?", (str(job_id),)
    ).fetchone()
    if current is None or current["state"] not in {
        "retryable_failed",
        "terminal_failed",
    }:
        return None
    if current["workflow_run_id"] is not None and conn.execute(
        """SELECT 1 FROM workflow_runs AS run JOIN workflows AS definition ON definition.id = run.workflow_id
           WHERE run.run_id = ? AND run.workflow_revision_id = definition.active_revision_id
             AND run.status NOT IN ('completed', 'canceled')""",
        (current["workflow_run_id"],),
    ).fetchone() is None:
        raise ValueError("background job workflow is terminal or configuration changed")
    new_limit = min(20, max(int(current["max_attempts"]), int(current["attempts"]) + max(1, int(additional_attempts))))
    if new_limit <= int(current["attempts"]):
        raise ValueError("background job attempt history reached its hard limit")
    conn.execute(
        """
        UPDATE background_jobs
        SET state = 'queued', max_attempts = ?,
            next_attempt_at = CURRENT_TIMESTAMP,
            cancellation_requested = 0, result_reference_json = '{}',
            last_error_classification = NULL, last_error_code = NULL,
            last_error_detail = NULL, completed_at = NULL,
            worker_id = NULL, claim_token = NULL, claim_expires_at = NULL,
            version = version + 1, updated_at = CURRENT_TIMESTAMP
        WHERE job_id = ?
        """,
        (new_limit, str(job_id)),
    )
    row = conn.execute(
        "SELECT * FROM background_jobs WHERE job_id = ?", (str(job_id),)
    ).fetchone()
    return _row(row)


def retry_background_job_record(job_id: str, *, additional_attempts: int = 3) -> dict[str, Any] | None:
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        return retry_background_job_in_transaction(conn, job_id, additional_attempts=additional_attempts)


def list_expired_background_job_claims(*, limit: int = 200) -> list[dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT * FROM background_jobs
            WHERE state IN ('claimed', 'running')
              AND claim_expires_at <= CURRENT_TIMESTAMP
            ORDER BY claim_expires_at, created_at
            LIMIT ?
            """,
            (max(1, min(int(limit), 1000)),),
        ).fetchall()
    return [dict(item) for item in rows]


def recover_background_job_claim_record(
    job_id: str,
    *,
    expected_claim_token: str,
    state: str,
    error_classification: str,
    error_code: str,
    error_detail: str,
    event_record: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    if state not in {"retryable_failed", "terminal_failed", "canceled"}:
        raise ValueError("invalid recovered job state")
    with get_db() as conn:
        cursor = conn.execute(
            """
            UPDATE background_jobs
            SET state = ?, next_attempt_at = CURRENT_TIMESTAMP,
                worker_id = NULL, claim_token = NULL, claim_expires_at = NULL,
                last_error_classification = ?, last_error_code = ?,
                last_error_detail = ?,
                completed_at = CASE WHEN ? IN ('terminal_failed', 'canceled')
                    THEN CURRENT_TIMESTAMP ELSE NULL END,
                version = version + 1, updated_at = CURRENT_TIMESTAMP
            WHERE job_id = ? AND state IN ('claimed', 'running')
              AND claim_token = ? AND claim_expires_at <= CURRENT_TIMESTAMP
            """,
            (
                str(state),
                str(error_classification),
                str(error_code),
                str(error_detail)[:512],
                str(state),
                str(job_id),
                str(expected_claim_token),
            ),
        )
        if cursor.rowcount != 1:
            return None
        if event_record is not None:
            insert_outbox_event_record(dict(event_record), conn=conn)
        conn.execute(
            """
            UPDATE background_job_attempts
            SET status = 'lost', completed_at = CURRENT_TIMESTAMP,
                error_classification = ?, error_code = ?, error_detail = ?,
                duration_ms = MAX(0, CAST(
                    (julianday(CURRENT_TIMESTAMP) - julianday(started_at))
                    * 86400000 AS INTEGER
                ))
            WHERE job_id = ? AND claim_token = ?
              AND status IN ('claimed', 'running')
            """,
            (
                str(error_classification),
                str(error_code),
                str(error_detail)[:512],
                str(job_id),
                str(expected_claim_token),
            ),
        )
        row = conn.execute(
            "SELECT * FROM background_jobs WHERE job_id = ?", (str(job_id),)
        ).fetchone()
    return _row(row)


def background_job_diagnostics() -> dict[str, Any]:
    with get_db() as conn:
        counts = {
            str(row["state"]): int(row["count"])
            for row in conn.execute(
                "SELECT state, COUNT(*) AS count FROM background_jobs GROUP BY state"
            ).fetchall()
        }
        stuck = int(
            conn.execute(
                """
                SELECT COUNT(*) AS count FROM background_jobs
                WHERE state IN ('claimed', 'running')
                  AND claim_expires_at <= CURRENT_TIMESTAMP
                """
            ).fetchone()["count"]
        )
        due_schedules = int(
            conn.execute(
                """
                SELECT COUNT(*) AS count FROM schedule_definitions
                WHERE status = 'active' AND next_run_at <= CURRENT_TIMESTAMP
                """
            ).fetchone()["count"]
        )
        status_row = conn.execute(
            "SELECT value FROM settings WHERE key = 'worker_runtime_status'"
        ).fetchone()
        lease_row = conn.execute(
            "SELECT value FROM settings WHERE key = 'worker_claim_lease_seconds'"
        ).fetchone()
    try:
        worker = json.loads(str(status_row["value"])) if status_row else {}
    except (TypeError, ValueError, json.JSONDecodeError):
        worker = {}
    worker = worker if isinstance(worker, dict) else {}
    try:
        lease_seconds = int(lease_row["value"]) if lease_row else 120
    except (TypeError, ValueError):
        lease_seconds = 120
    stale_after = max(120, max(30, lease_seconds) * 2)
    last_seen = worker.get("last_seen_at")
    is_stale = True
    if last_seen:
        try:
            seen_at = datetime.strptime(
                str(last_seen), "%Y-%m-%d %H:%M:%S"
            ).replace(tzinfo=timezone.utc)
            is_stale = (
                datetime.now(timezone.utc) - seen_at
            ).total_seconds() > stale_after
        except (TypeError, ValueError):
            is_stale = True
    worker["is_stale"] = is_stale
    worker["effective_state"] = (
        "stale"
        if is_stale and worker.get("state") not in {None, "stopped"}
        else worker.get("state", "unknown")
    )
    return {
        "counts": counts,
        "stuck": stuck,
        "due_schedules": due_schedules,
        "worker": worker,
    }


def update_worker_runtime_status(status_json: str) -> None:
    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO settings(key, value) VALUES ('worker_runtime_status', ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (str(status_json),),
        )


def archive_custom_schedules() -> dict[str, int]:
    """Archive customization-owned definitions without deleting runtime history."""
    with get_db() as conn:
        ids = [
            int(row["id"])
            for row in conn.execute(
                """
                SELECT id FROM schedule_definitions
                WHERE is_system = 0 AND is_ephemeral = 0 AND status != 'archived'
                """
            ).fetchall()
        ]
        if not ids:
            return {"definitions": 0, "occurrences": 0, "jobs": 0}
        placeholders = ",".join("?" for _ in ids)
        definitions = int(
            conn.execute(
                f"""
                UPDATE schedule_definitions
                SET status = 'archived', next_run_at = NULL,
                    version = version + 1, updated_at = CURRENT_TIMESTAMP
                WHERE id IN ({placeholders})
                """,
                ids,
            ).rowcount
        )
        occurrences = int(
            conn.execute(
                f"""
                UPDATE scheduled_jobs
                SET status = 'canceled', version = version + 1,
                    claim_token = NULL, claim_expires_at = NULL,
                    last_error_code = 'customization_reset',
                    last_error_detail = 'The custom schedule was archived by reset.',
                    updated_at = CURRENT_TIMESTAMP
                WHERE schedule_definition_id IN ({placeholders})
                  AND status IN ('pending', 'processing', 'retryable_failed')
                """,
                ids,
            ).rowcount
        )
        jobs = int(
            conn.execute(
                f"""
                UPDATE background_jobs
                SET cancellation_requested = 1,
                    state = CASE WHEN state IN ('queued', 'retryable_failed')
                        THEN 'canceled' ELSE state END,
                    completed_at = CASE WHEN state IN ('queued', 'retryable_failed')
                        THEN CURRENT_TIMESTAMP ELSE completed_at END,
                    last_error_classification = CASE
                        WHEN state IN ('queued', 'retryable_failed') THEN 'canceled'
                        ELSE last_error_classification END,
                    last_error_code = CASE
                        WHEN state IN ('queued', 'retryable_failed')
                        THEN 'customization_reset' ELSE last_error_code END,
                    version = version + 1, updated_at = CURRENT_TIMESTAMP
                WHERE schedule_occurrence_id IN (
                    SELECT occurrence_id FROM scheduled_jobs
                    WHERE schedule_definition_id IN ({placeholders})
                )
                  AND state IN ('queued', 'retryable_failed', 'claimed', 'running')
                """,
                ids,
            ).rowcount
        )
    return {"definitions": definitions, "occurrences": occurrences, "jobs": jobs}


__all__ = [
    "BACKGROUND_JOB_STATES",
    "SCHEDULE_OCCURRENCE_STATUSES",
    "SCHEDULE_STATUSES",
    "archive_custom_schedules",
    "background_job_diagnostics",
    "claim_background_job_record",
    "claim_scheduled_job_record",
    "create_manual_schedule_occurrence_record",
    "create_schedule_definition_record",
    "get_background_job",
    "get_background_job_by_idempotency",
    "get_schedule_definition",
    "get_schedule_definition_by_key",
    "get_scheduled_job",
    "heartbeat_background_job_record",
    "insert_background_job_record",
    "list_background_job_attempts",
    "list_background_jobs",
    "list_claimable_background_job_ids",
    "list_due_schedule_definitions",
    "list_expired_background_job_claims",
    "list_ready_scheduled_job_ids",
    "list_schedule_definitions",
    "list_scheduled_jobs",
    "mark_background_job_running_record",
    "materialize_schedule_occurrences_record",
    "recover_background_job_claim_record",
    "recover_scheduled_job_claims",
    "request_background_job_cancel_record",
    "retry_background_job_record",
    "retry_scheduled_job_record",
    "set_schedule_definition_status_record",
    "settle_background_job_record",
    "settle_scheduled_job_record",
    "update_schedule_definition_record",
    "update_worker_runtime_status",
]
