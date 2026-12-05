"""Persistence for immutable workflow definitions and recoverable executions."""

from __future__ import annotations

import sqlite3
import json
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterable, Mapping

from .connection import get_db
from .db_events import insert_outbox_event_record


WORKFLOW_STATUSES = frozenset({"draft", "active", "archived"})
WORKFLOW_RUN_STATUSES = frozenset(
    {
        "queued",
        "running",
        "awaiting_user",
        "awaiting_admin",
        "awaiting_external",
        "completed",
        "failed",
        "canceled",
    }
)
WORKFLOW_STEP_RUN_STATUSES = frozenset(
    {
        "pending",
        "running",
        "awaiting_user",
        "awaiting_admin",
        "awaiting_external",
        "completed",
        "retryable_failed",
        "terminal_failed",
        "skipped",
        "canceled",
    }
)

_REVISION_FIELDS = frozenset(
    {
        "audience",
        "title_json",
        "description_json",
        "trigger_type",
        "trigger_config_json",
    }
)
_STEP_FIELDS = (
    "step_key",
    "position",
    "action_type",
    "action_config_json",
    "condition_json",
    "next_step_key",
    "false_step_key",
    "failure_step_key",
    "max_attempts",
)


def _utc_text(*, delay_seconds: int = 0) -> str:
    value = datetime.now(timezone.utc) + timedelta(seconds=max(int(delay_seconds), 0))
    return value.strftime("%Y-%m-%d %H:%M:%S")


def _known_user_id(conn: sqlite3.Connection, telegram_id: int | None) -> int | None:
    if telegram_id is None:
        return None
    row = conn.execute(
        "SELECT id FROM users WHERE telegram_id = ?", (int(telegram_id),)
    ).fetchone()
    if row is None:
        raise ValueError("workflow actor must be a known user")
    return int(row["id"])


def _workflow_select(where: str) -> str:
    return f"""
        SELECT workflow.*,
               creator.telegram_id AS created_by_telegram_id,
               active.revision_number AS active_revision_number,
               active.audience AS active_audience,
               active.title_json AS active_title_json,
               active.trigger_type AS active_trigger_type,
               active.trigger_config_json AS active_trigger_config_json,
               active.schema_fingerprint AS active_schema_fingerprint,
               (
                   SELECT draft.id FROM workflow_revisions AS draft
                   WHERE draft.workflow_id = workflow.id AND draft.status = 'draft'
                   LIMIT 1
               ) AS draft_revision_id
        FROM workflows AS workflow
        LEFT JOIN users AS creator ON creator.id = workflow.created_by_user_id
        LEFT JOIN workflow_revisions AS active
          ON active.id = workflow.active_revision_id
        WHERE {where}
    """


def get_workflow(workflow_id: int) -> dict[str, Any] | None:
    with get_db() as conn:
        row = conn.execute(
            _workflow_select("workflow.id = ?"), (int(workflow_id),)
        ).fetchone()
    return dict(row) if row else None


def get_workflow_by_key(workflow_key: str) -> dict[str, Any] | None:
    with get_db() as conn:
        row = conn.execute(
            _workflow_select("workflow.workflow_key = ?"),
            (str(workflow_key),),
        ).fetchone()
    return dict(row) if row else None


def list_workflows(
    *,
    status: str = "all",
    audience: str | None = None,
    trigger_types: Iterable[str] | None = None,
    owner_type: str | None = None,
    offset: int = 0,
    limit: int = 50,
) -> tuple[list[dict[str, Any]], int]:
    normalized_status = str(status or "all").strip().casefold()
    if normalized_status not in WORKFLOW_STATUSES | {"all"}:
        raise ValueError("unsupported workflow status")
    normalized_audience = str(audience).strip().casefold() if audience else None
    if normalized_audience not in {None, "user", "admin", "both"}:
        raise ValueError("unsupported workflow audience")
    normalized_triggers = tuple(
        dict.fromkeys(str(item).strip().casefold() for item in (trigger_types or ()))
    )
    normalized_owner = str(owner_type).strip().casefold() if owner_type else None
    if normalized_owner not in {None, "core", "extension"}:
        raise ValueError("unsupported workflow owner type")
    conditions: list[str] = []
    params: list[Any] = []
    if normalized_status != "all":
        conditions.append("workflow.status = ?")
        params.append(normalized_status)
    if normalized_audience:
        conditions.append("active.audience IN (?, 'both')")
        params.append(normalized_audience)
    if normalized_triggers:
        placeholders = ",".join("?" for _ in normalized_triggers)
        conditions.append(f"active.trigger_type IN ({placeholders})")
        params.extend(normalized_triggers)
    if normalized_owner:
        conditions.append("workflow.owner_type = ?")
        params.append(normalized_owner)
    where = " AND ".join(conditions) or "1 = 1"
    safe_offset = max(int(offset), 0)
    safe_limit = min(max(int(limit), 1), 100)
    with get_db() as conn:
        total = conn.execute(
            f"""
            SELECT COUNT(*) AS count
            FROM workflows AS workflow
            LEFT JOIN workflow_revisions AS active
              ON active.id = workflow.active_revision_id
            WHERE {where}
            """,
            params,
        ).fetchone()
        rows = conn.execute(
            _workflow_select(where)
            + " ORDER BY workflow.updated_at DESC, workflow.id DESC LIMIT ? OFFSET ?",
            (*params, safe_limit, safe_offset),
        ).fetchall()
    return [dict(row) for row in rows], int(total["count"])


def create_workflow_record(record: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        creator_id = record.get("created_by_user_id")
        cursor = conn.execute(
            """
            INSERT INTO workflows(
                workflow_key, owner_type, owner_id, is_system,
                created_by_user_id
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (
                record["workflow_key"],
                record["owner_type"],
                record["owner_id"],
                int(bool(record.get("is_system"))),
                creator_id,
            ),
        )
        workflow_id = int(cursor.lastrowid)
        revision_cursor = conn.execute(
            """
            INSERT INTO workflow_revisions(
                workflow_id, revision_number, audience, title_json,
                description_json, trigger_type, trigger_config_json,
                created_by_user_id
            ) VALUES (?, 1, ?, ?, ?, ?, ?, ?)
            """,
            (
                workflow_id,
                record["audience"],
                record["title_json"],
                record["description_json"],
                record["trigger_type"],
                record["trigger_config_json"],
                creator_id,
            ),
        )
        workflow = conn.execute(
            "SELECT * FROM workflows WHERE id = ?", (workflow_id,)
        ).fetchone()
        revision = conn.execute(
            "SELECT * FROM workflow_revisions WHERE id = ?",
            (int(revision_cursor.lastrowid),),
        ).fetchone()
    return dict(workflow), dict(revision)


def get_workflow_revision(revision_id: int) -> dict[str, Any] | None:
    with get_db() as conn:
        row = conn.execute(
            """
            SELECT revision.*, workflow.workflow_key,
                   creator.telegram_id AS created_by_telegram_id
            FROM workflow_revisions AS revision
            JOIN workflows AS workflow ON workflow.id = revision.workflow_id
            LEFT JOIN users AS creator ON creator.id = revision.created_by_user_id
            WHERE revision.id = ?
            """,
            (int(revision_id),),
        ).fetchone()
    return dict(row) if row else None


def list_workflow_revision_records(
    workflow_id: int, *, offset: int = 0, limit: int | None = 10,
) -> tuple[list[dict[str, Any]], int]:
    with get_db() as conn:
        total = int(conn.execute(
            "SELECT COUNT(*) FROM workflow_revisions WHERE workflow_id = ?", (int(workflow_id),),
        ).fetchone()[0])
        paging = " LIMIT ? OFFSET ?" if limit is not None else ""
        params = (int(workflow_id),)
        if limit is not None:
            params += (min(max(int(limit), 1), 100), max(int(offset), 0))
        rows = conn.execute(
            """
            SELECT revision.*, creator.telegram_id AS created_by_telegram_id
            FROM workflow_revisions AS revision
            LEFT JOIN users AS creator ON creator.id = revision.created_by_user_id
            WHERE revision.workflow_id = ?
            ORDER BY revision.revision_number DESC
            """ + paging,
            params,
        ).fetchall()
    return [dict(row) for row in rows], total


def list_workflow_revisions(workflow_id: int) -> list[dict[str, Any]]:
    return list_workflow_revision_records(workflow_id, limit=None)[0]


def clone_workflow_revision_record(
    workflow_id: int,
    *,
    source_revision_id: int | None = None,
    created_by_user_id: int | None = None,
) -> dict[str, Any]:
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute(
            "SELECT id FROM workflow_revisions WHERE workflow_id = ? AND status = 'draft'",
            (int(workflow_id),),
        ).fetchone()
        if existing:
            raise ValueError("workflow already has a draft revision")
        if source_revision_id is None:
            source = conn.execute(
                """
                SELECT * FROM workflow_revisions
                WHERE workflow_id = ?
                ORDER BY CASE status WHEN 'published' THEN 0 WHEN 'superseded' THEN 1 ELSE 2 END,
                         revision_number DESC
                LIMIT 1
                """,
                (int(workflow_id),),
            ).fetchone()
        else:
            source = conn.execute(
                "SELECT * FROM workflow_revisions WHERE id = ? AND workflow_id = ?",
                (int(source_revision_id), int(workflow_id)),
            ).fetchone()
        if source is None:
            raise KeyError("workflow revision not found")
        creator_id = created_by_user_id
        number = int(
            conn.execute(
                "SELECT COALESCE(MAX(revision_number), 0) + 1 AS value "
                "FROM workflow_revisions WHERE workflow_id = ?",
                (int(workflow_id),),
            ).fetchone()["value"]
        )
        cursor = conn.execute(
            """
            INSERT INTO workflow_revisions(
                workflow_id, revision_number, audience, title_json,
                description_json, trigger_type, trigger_config_json,
                created_by_user_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                int(workflow_id),
                number,
                source["audience"],
                source["title_json"],
                source["description_json"],
                source["trigger_type"],
                source["trigger_config_json"],
                creator_id,
            ),
        )
        revision_id = int(cursor.lastrowid)
        conn.execute(
            """
            INSERT INTO workflow_steps(
                workflow_revision_id, step_key, position, action_type,
                action_config_json, condition_json, next_step_key,
                false_step_key, failure_step_key, max_attempts
            )
            SELECT ?, step_key, position, action_type, action_config_json,
                   condition_json, next_step_key, false_step_key,
                   failure_step_key, max_attempts
            FROM workflow_steps WHERE workflow_revision_id = ?
            ORDER BY position, id
            """,
            (revision_id, int(source["id"])),
        )
        row = conn.execute(
            "SELECT * FROM workflow_revisions WHERE id = ?", (revision_id,)
        ).fetchone()
    return dict(row)


def update_workflow_revision_record(
    revision_id: int,
    updates: Mapping[str, Any],
) -> dict[str, Any]:
    unknown = set(updates) - _REVISION_FIELDS
    if unknown:
        raise ValueError(f"unsupported workflow revision fields: {sorted(unknown)}")
    if not updates:
        row = get_workflow_revision(revision_id)
        if row is None:
            raise KeyError("workflow revision not found")
        return row
    with get_db() as conn:
        current = conn.execute(
            "SELECT status FROM workflow_revisions WHERE id = ?",
            (int(revision_id),),
        ).fetchone()
        if current is None:
            raise KeyError("workflow revision not found")
        if current["status"] != "draft":
            raise ValueError("only a draft workflow revision can be changed")
        assignments = ", ".join(f"{field} = ?" for field in updates)
        conn.execute(
            f"UPDATE workflow_revisions SET {assignments} WHERE id = ?",
            (*updates.values(), int(revision_id)),
        )
    row = get_workflow_revision(revision_id)
    if row is None:
        raise RuntimeError("workflow revision disappeared")
    return row


def get_workflow_step(step_id: int) -> dict[str, Any] | None:
    with get_db() as conn:
        row = conn.execute(
            """
            SELECT step.*, revision.workflow_id, revision.status AS revision_status
            FROM workflow_steps AS step
            JOIN workflow_revisions AS revision
              ON revision.id = step.workflow_revision_id
            WHERE step.id = ?
            """,
            (int(step_id),),
        ).fetchone()
    return dict(row) if row else None


def get_workflow_steps(revision_id: int) -> list[dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT * FROM workflow_steps
            WHERE workflow_revision_id = ?
            ORDER BY position, id
            """,
            (int(revision_id),),
        ).fetchall()
    return [dict(row) for row in rows]


def upsert_workflow_step_record(
    revision_id: int,
    record: Mapping[str, Any],
    *,
    step_id: int | None = None,
) -> dict[str, Any]:
    with get_db() as conn:
        revision = conn.execute(
            "SELECT status FROM workflow_revisions WHERE id = ?", (int(revision_id),)
        ).fetchone()
        if revision is None:
            raise KeyError("workflow revision not found")
        if revision["status"] != "draft":
            raise ValueError("workflow steps require a draft revision")
        values = tuple(record.get(field) for field in _STEP_FIELDS)
        if step_id is None:
            cursor = conn.execute(
                """
                INSERT INTO workflow_steps(
                    workflow_revision_id, step_key, position, action_type,
                    action_config_json, condition_json, next_step_key,
                    false_step_key, failure_step_key, max_attempts
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (int(revision_id), *values),
            )
            resolved_id = int(cursor.lastrowid)
        else:
            cursor = conn.execute(
                """
                UPDATE workflow_steps SET
                    step_key = ?, position = ?, action_type = ?,
                    action_config_json = ?, condition_json = ?,
                    next_step_key = ?, false_step_key = ?, failure_step_key = ?,
                    max_attempts = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id = ? AND workflow_revision_id = ?
                """,
                (*values, int(step_id), int(revision_id)),
            )
            if cursor.rowcount == 0:
                raise KeyError("workflow step not found")
            resolved_id = int(step_id)
        row = conn.execute(
            "SELECT * FROM workflow_steps WHERE id = ?", (resolved_id,)
        ).fetchone()
    return dict(row)


def delete_workflow_step_record(step_id: int) -> bool:
    with get_db() as conn:
        cursor = conn.execute("DELETE FROM workflow_steps WHERE id = ?", (int(step_id),))
    return cursor.rowcount > 0


def publish_workflow_revision_record(
    revision_id: int,
    *,
    schema_fingerprint: str,
    expected_revision: dict[str, Any],
    expected_steps: list[dict[str, Any]],
    cancellation_event_factory: Callable[[dict[str, Any], int], dict[str, Any]],
    job_cancellation_event_factory: Callable[[dict[str, Any]], dict[str, Any]],
    order_cancellation_event_factory: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any]]:
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        revision = conn.execute(
            "SELECT * FROM workflow_revisions WHERE id = ?", (int(revision_id),)
        ).fetchone()
        if revision is None:
            raise KeyError("workflow revision not found")
        if revision["status"] != "draft":
            raise ValueError("only a draft workflow revision can be published")
        steps = [dict(row) for row in conn.execute(
            "SELECT * FROM workflow_steps WHERE workflow_revision_id = ? ORDER BY position, id",
            (int(revision_id),),
        ).fetchall()]
        if any(revision[key] != expected_revision.get(key) for key in revision.keys()) or steps != expected_steps:
            raise ValueError("workflow draft changed during publication; validate and retry")
        if not steps:
            raise ValueError("a workflow requires at least one step")
        workflow = conn.execute(
            "SELECT * FROM workflows WHERE id = ?", (int(revision["workflow_id"]),)
        ).fetchone()
        if workflow is None:
            raise RuntimeError("workflow disappeared")
        active_id = workflow["active_revision_id"]
        if active_id is not None:
            conn.execute(
                """
                UPDATE workflow_revisions SET status = 'superseded'
                WHERE id = ? AND status = 'published'
                """,
                (int(active_id),),
            )
        conn.execute(
            """
            UPDATE workflow_revisions
            SET status = 'published', schema_fingerprint = ?,
                published_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (str(schema_fingerprint), int(revision_id)),
        )
        conn.execute(
            """
            UPDATE workflows SET active_revision_id = ?, status = 'active',
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (int(revision_id), int(revision["workflow_id"])),
        )
        runs = conn.execute(
            "SELECT * FROM workflow_runs WHERE workflow_id = ? AND workflow_revision_id != ? AND status NOT IN ('completed', 'failed', 'canceled')",
            (int(revision["workflow_id"]), int(revision_id)),
        ).fetchall()
        for run in runs:
            canceled = _cancel_workflow_run_in_transaction(
                conn, dict(run), reason="configuration_changed",
                job_cancellation_event_factory=job_cancellation_event_factory,
            )
            from .db_access import sync_order_item_fulfillment_terminal_in_transaction

            sync_order_item_fulfillment_terminal_in_transaction(conn, run=canceled, event_factory=order_cancellation_event_factory)
            insert_outbox_event_record(cancellation_event_factory(canceled, int(revision_id)), conn=conn)
        # An await_user action may have acquired input before its run link settles.
        from .db_interactions import cancel_interaction_sessions_in_transaction

        orphan_inputs = conn.execute(
            """SELECT session_id FROM interaction_sessions WHERE owner_type = 'core' AND owner_id = 'core.workflows'
               AND revision IN (SELECT id FROM workflow_revisions WHERE workflow_id = ? AND id != ?)
               AND status IN ('active', 'waiting', 'queued')""",
            (int(revision["workflow_id"]), int(revision_id)),
        ).fetchall()
        cancel_interaction_sessions_in_transaction(conn, (row["session_id"] for row in orphan_inputs))
        published = conn.execute(
            "SELECT * FROM workflow_revisions WHERE id = ?", (int(revision_id),)
        ).fetchone()
        updated_workflow = conn.execute(
            "SELECT * FROM workflows WHERE id = ?", (int(revision["workflow_id"]),)
        ).fetchone()
    return dict(updated_workflow), dict(published)


def set_workflow_status(workflow_id: int, status: str) -> dict[str, Any]:
    normalized = str(status).strip().casefold()
    if normalized not in WORKFLOW_STATUSES:
        raise ValueError("unsupported workflow status")
    with get_db() as conn:
        current = conn.execute(
            "SELECT active_revision_id FROM workflows WHERE id = ?", (int(workflow_id),)
        ).fetchone()
        if current is None:
            raise KeyError("workflow not found")
        if normalized == "active" and current["active_revision_id"] is None:
            raise ValueError("a workflow without a published revision cannot be active")
        conn.execute(
            "UPDATE workflows SET status = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (normalized, int(workflow_id)),
        )
    row = get_workflow(workflow_id)
    if row is None:
        raise RuntimeError("workflow disappeared")
    return row


def _run_select(where: str) -> str:
    return f"""
        SELECT run.*, workflow.workflow_key, workflow.owner_type,
               workflow.owner_id, revision.revision_number,
               revision.audience, revision.title_json,
               revision.description_json, revision.trigger_config_json,
               users.telegram_id AS actor_telegram_id
        FROM workflow_runs AS run
        JOIN workflows AS workflow ON workflow.id = run.workflow_id
        JOIN workflow_revisions AS revision
          ON revision.id = run.workflow_revision_id
        LEFT JOIN users ON users.id = run.actor_user_id
        WHERE {where}
    """


def create_workflow_run_record(record: Mapping[str, Any]) -> tuple[dict[str, Any], bool]:
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        actor_id = record.get("actor_user_id")
        if actor_id is not None and conn.execute("SELECT id FROM users WHERE id = ?", (int(actor_id),)).fetchone() is None:
            raise KeyError("workflow account not found")
        existing = conn.execute(
            _run_select("run.workflow_id = ? AND run.idempotency_key = ?"),
            (int(record["workflow_id"]), str(record["idempotency_key"])),
        ).fetchone()
        if existing is not None:
            if existing["actor_user_id"] != actor_id:
                raise PermissionError("workflow idempotency belongs to another account")
            return dict(existing), False
        if conn.execute(
            "SELECT 1 FROM workflows WHERE id = ? AND active_revision_id = ?",
            (int(record["workflow_id"]), int(record["workflow_revision_id"])),
        ).fetchone() is None:
            raise ValueError("workflow configuration changed")
        try:
            cursor = conn.execute(
                """
                INSERT INTO workflow_runs(
                    run_id, workflow_id, workflow_revision_id, trigger_type,
                    trigger_event_id, actor_user_id, actor_json, chat_id,
                    thread_id, chat_json, subject_type, subject_key,
                    subject_json, context_json, current_step_key,
                    correlation_id, idempotency_key, available_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record["run_id"],
                    int(record["workflow_id"]),
                    int(record["workflow_revision_id"]),
                    record["trigger_type"],
                    record.get("trigger_event_id"),
                    actor_id,
                    record["actor_json"],
                    record.get("chat_id"),
                    max(int(record.get("thread_id") or 0), 0),
                    record["chat_json"],
                    record["subject_type"],
                    record.get("subject_key"),
                    record["subject_json"],
                    record["context_json"],
                    record.get("current_step_key"),
                    record["correlation_id"],
                    record["idempotency_key"],
                    record.get("available_at") or _utc_text(),
                ),
            )
            created = cursor.rowcount == 1
        except sqlite3.IntegrityError:
            created = False
        row = conn.execute(
            _run_select(
                "run.run_id = ? OR (run.workflow_id = ? AND run.idempotency_key = ?)"
            )
            + " ORDER BY CASE WHEN run.run_id = ? THEN 0 ELSE 1 END LIMIT 1",
            (
                record["run_id"],
                int(record["workflow_id"]),
                record["idempotency_key"],
                record["run_id"],
            ),
        ).fetchone()
        if row is None:
            raise RuntimeError("workflow run insert failed without an idempotent record")
        if (
            int(row["workflow_id"]) != int(record["workflow_id"])
            or str(row["idempotency_key"]) != str(record["idempotency_key"])
        ):
            raise ValueError("workflow run identity is already bound to another request")
        if row["actor_user_id"] != actor_id:
            raise PermissionError("workflow idempotency belongs to another account")
    return dict(row), created


def get_workflow_run(run_id: str) -> dict[str, Any] | None:
    with get_db() as conn:
        row = conn.execute(
            _run_select("run.run_id = ?"), (str(run_id),)
        ).fetchone()
    return dict(row) if row else None


def get_workflow_run_by_idempotency(workflow_id: int, idempotency_key: str) -> dict[str, Any] | None:
    with get_db() as conn:
        row = conn.execute(
            _run_select("run.workflow_id = ? AND run.idempotency_key = ?"),
            (int(workflow_id), str(idempotency_key)),
        ).fetchone()
    return dict(row) if row else None


def list_workflow_runs(
    *,
    workflow_id: int | None = None,
    actor_id: int | None = None,
    statuses: Iterable[str] | None = None,
    offset: int = 0,
    limit: int = 50,
) -> tuple[list[dict[str, Any]], int]:
    normalized = tuple(
        dict.fromkeys(str(item).strip().casefold() for item in (statuses or ()))
    )
    if any(item not in WORKFLOW_RUN_STATUSES for item in normalized):
        raise ValueError("unsupported workflow run status")
    conditions: list[str] = []
    params: list[Any] = []
    if workflow_id is not None:
        conditions.append("run.workflow_id = ?")
        params.append(int(workflow_id))
    if actor_id is not None:
        conditions.append("run.actor_user_id = ?")
        params.append(int(actor_id))
    if normalized:
        placeholders = ",".join("?" for _ in normalized)
        conditions.append(f"run.status IN ({placeholders})")
        params.extend(normalized)
    where = " AND ".join(conditions) or "1 = 1"
    safe_offset = max(int(offset), 0)
    safe_limit = min(max(int(limit), 1), 100)
    with get_db() as conn:
        total = conn.execute(
            f"""
            SELECT COUNT(*) AS count FROM workflow_runs AS run
            LEFT JOIN users ON users.id = run.actor_user_id
            WHERE {where}
            """,
            params,
        ).fetchone()
        rows = conn.execute(
            _run_select(where)
            + " ORDER BY run.updated_at DESC, run.created_at DESC, run.run_id DESC LIMIT ? OFFSET ?",
            (*params, safe_limit, safe_offset),
        ).fetchall()
    return [dict(row) for row in rows], int(total["count"])


def get_workflow_step_run(run_id: str, step_key: str) -> dict[str, Any] | None:
    with get_db() as conn:
        row = conn.execute(
            """
            SELECT step_run.*, step.action_type, step.action_config_json,
                   step.condition_json, step.false_step_key,
                   step.failure_step_key, step.max_attempts
            FROM workflow_step_runs AS step_run
            JOIN workflow_steps AS step ON step.id = step_run.workflow_step_id
            WHERE step_run.workflow_run_id = ? AND step_run.step_key = ?
            """,
            (str(run_id), str(step_key)),
        ).fetchone()
    return dict(row) if row else None


def list_workflow_step_runs(run_id: str) -> list[dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT step_run.*, step.action_type, step.position
            FROM workflow_step_runs AS step_run
            JOIN workflow_steps AS step ON step.id = step_run.workflow_step_id
            WHERE step_run.workflow_run_id = ?
            ORDER BY step.position, step.id
            """,
            (str(run_id),),
        ).fetchall()
    return [dict(row) for row in rows]


def ensure_workflow_step_run_record(
    run_id: str,
    step: Mapping[str, Any],
) -> dict[str, Any] | None:
    idempotency_key = f"workflow:{run_id}:step:{step['step_key']}"
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute(
            """SELECT 1 FROM workflow_runs AS run JOIN workflows AS definition ON definition.id = run.workflow_id
               WHERE run.run_id = ? AND run.status = 'running' AND run.workflow_revision_id = definition.active_revision_id""",
            (str(run_id),),
        ).fetchone() is None:
            return None
        conn.execute(
            """
            INSERT OR IGNORE INTO workflow_step_runs(
                workflow_run_id, workflow_revision_id, workflow_step_id,
                step_key, idempotency_key
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (
                str(run_id),
                int(step["workflow_revision_id"]),
                int(step["id"]),
                str(step["step_key"]),
                idempotency_key,
            ),
        )
        row = conn.execute(
            """
            SELECT * FROM workflow_step_runs
            WHERE workflow_run_id = ? AND step_key = ?
            """,
            (str(run_id), str(step["step_key"])),
        ).fetchone()
    if row is None:
        raise RuntimeError("workflow step-run disappeared")
    return dict(row)


def claim_workflow_run_record(
    run_id: str,
    *,
    expected_version: int,
    claim_token: str,
    lease_seconds: int = 120,
) -> dict[str, Any] | None:
    with get_db() as conn:
        cursor = conn.execute(
            """
            UPDATE workflow_runs
            SET status = 'running', version = version + 1,
                claim_token = ?, claim_expires_at = ?,
                updated_at = CURRENT_TIMESTAMP,
                last_error_code = NULL, last_error_detail = NULL
            WHERE run_id = ? AND version = ? AND status = 'queued'
              AND workflow_revision_id = (SELECT active_revision_id FROM workflows WHERE id = workflow_runs.workflow_id)
              AND (trigger_type != 'payment_confirmation' OR subject_type != 'order_item' OR EXISTS (
                  SELECT 1 FROM order_items AS item JOIN orders ON orders.id = item.order_id WHERE item.workflow_run_id = workflow_runs.run_id
                    AND item.id = json_extract(workflow_runs.subject_json, '$.order_item_id')
                    AND orders.user_id = workflow_runs.actor_user_id
                    AND orders.id = json_extract(workflow_runs.subject_json, '$.order_id')
              ))
              AND available_at <= CURRENT_TIMESTAMP
              AND (claim_token IS NULL OR claim_expires_at <= CURRENT_TIMESTAMP)
            """,
            (
                str(claim_token),
                _utc_text(delay_seconds=lease_seconds),
                str(run_id),
                int(expected_version),
            ),
        )
        if cursor.rowcount == 0:
            return None
    return get_workflow_run(run_id)


def heartbeat_workflow_run_record(
    run_id: str, *, claim_token: str, lease_seconds: int = 120,
) -> bool:
    with get_db() as conn:
        cursor = conn.execute(
            """UPDATE workflow_runs SET claim_expires_at = ?, updated_at = CURRENT_TIMESTAMP
               WHERE run_id = ? AND status = 'running' AND claim_token = ?
                 AND claim_expires_at > CURRENT_TIMESTAMP""",
            (_utc_text(delay_seconds=lease_seconds), str(run_id), str(claim_token)),
        )
    return cursor.rowcount == 1


def claim_workflow_step_run_record(
    run_id: str,
    step_key: str,
    *,
    expected_version: int,
    run_claim_token: str,
) -> dict[str, Any] | None:
    with get_db() as conn:
        cursor = conn.execute(
            """
            UPDATE workflow_step_runs
            SET status = 'running', version = version + 1,
                attempts = attempts + 1, started_at = CURRENT_TIMESTAMP,
                updated_at = CURRENT_TIMESTAMP,
                last_error_code = NULL, last_error_detail = NULL
            WHERE workflow_run_id = ? AND step_key = ? AND version = ?
              AND status IN ('pending', 'retryable_failed')
              AND EXISTS (SELECT 1 FROM workflow_runs AS run JOIN workflows AS definition ON definition.id = run.workflow_id
                  WHERE run.run_id = workflow_step_runs.workflow_run_id AND run.status = 'running'
                    AND run.claim_token = ? AND run.claim_expires_at > CURRENT_TIMESTAMP
                    AND run.workflow_revision_id = definition.active_revision_id)
              AND attempts < (
                  SELECT max_attempts FROM workflow_steps
                  WHERE id = workflow_step_runs.workflow_step_id
              )
            """,
            (str(run_id), str(step_key), int(expected_version), str(run_claim_token)),
        )
        if cursor.rowcount == 0:
            return None
        row = conn.execute(
            "SELECT * FROM workflow_step_runs WHERE workflow_run_id = ? AND step_key = ?",
            (str(run_id), str(step_key)),
        ).fetchone()
    return dict(row) if row else None


def settle_workflow_step_record(
    run_id: str,
    step_key: str,
    *,
    expected_run_version: int,
    run_claim_token: str,
    expected_step_version: int,
    step_status: str,
    run_status: str,
    next_step_key: str | None,
    result_json: str,
    context_json: str,
    subject_json: str,
    interaction_session_id: str | None = None,
    error_code: str | None = None,
    error_detail: str | None = None,
    retry_delay_seconds: int = 0,
    emitted_events: Iterable[Mapping[str, Any]] = (),
) -> tuple[dict[str, Any], dict[str, Any]]:
    if step_status not in WORKFLOW_STEP_RUN_STATUSES - {"pending", "running"}:
        raise ValueError("unsupported workflow step settlement status")
    if run_status not in WORKFLOW_RUN_STATUSES - {"running"}:
        raise ValueError("unsupported workflow run settlement status")
    run_step_key = (
        str(step_key)
        if run_status in {"awaiting_user", "awaiting_admin", "awaiting_external"}
        else next_step_key
    )
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        current = conn.execute(_run_select("run.run_id = ?"), (str(run_id),)).fetchone()
        if current is not None and current["status"] == "canceled":
            canceled_step = conn.execute(
                "SELECT * FROM workflow_step_runs WHERE workflow_run_id = ? AND step_key = ?", (str(run_id), str(step_key)),
            ).fetchone()
            if canceled_step is not None:
                return dict(current), dict(canceled_step)
        step_cursor = conn.execute(
            """
            UPDATE workflow_step_runs
            SET status = ?, version = version + 1, next_step_key = ?,
                result_json = ?, last_error_code = ?, last_error_detail = ?,
                completed_at = CASE
                    WHEN ? IN ('completed', 'skipped', 'terminal_failed', 'canceled')
                    THEN CURRENT_TIMESTAMP ELSE completed_at END,
                updated_at = CURRENT_TIMESTAMP
            WHERE workflow_run_id = ? AND step_key = ?
              AND version = ? AND status = 'running'
            """,
            (
                step_status,
                next_step_key,
                result_json,
                str(error_code)[:128] if error_code else None,
                str(error_detail)[:512] if error_detail else None,
                step_status,
                str(run_id),
                str(step_key),
                int(expected_step_version),
            ),
        )
        if step_cursor.rowcount == 0:
            raise RuntimeError("workflow step settlement lost a concurrent update")
        run_cursor = conn.execute(
            """
            UPDATE workflow_runs
            SET status = ?, current_step_key = ?, context_json = ?,
                subject_json = ?, interaction_session_id = ?,
                version = version + 1, available_at = ?,
                claim_token = NULL, claim_expires_at = NULL,
                last_error_code = ?, last_error_detail = ?,
                completed_at = CASE WHEN ? = 'completed'
                    THEN CURRENT_TIMESTAMP ELSE completed_at END,
                updated_at = CURRENT_TIMESTAMP
            WHERE run_id = ? AND version = ? AND status = 'running'
              AND claim_token = ?
            """,
            (
                run_status,
                run_step_key,
                context_json,
                subject_json,
                interaction_session_id,
                _utc_text(delay_seconds=retry_delay_seconds),
                str(error_code)[:128] if error_code else None,
                str(error_detail)[:512] if error_detail else None,
                run_status,
                str(run_id),
                int(expected_run_version),
                str(run_claim_token),
            ),
        )
        if run_cursor.rowcount == 0:
            raise RuntimeError("workflow run settlement lost its claim")
        for event in emitted_events:
            insert_outbox_event_record(dict(event), conn=conn)
        run_row = conn.execute(
            _run_select("run.run_id = ?"), (str(run_id),)
        ).fetchone()
        step_row = conn.execute(
            "SELECT * FROM workflow_step_runs WHERE workflow_run_id = ? AND step_key = ?",
            (str(run_id), str(step_key)),
        ).fetchone()
    return dict(run_row), dict(step_row)


def bind_waiting_workflow_interaction(run_id: str, step_key: str, session_id: str, *, actor_id: int,
                                     expected_run_version: int, expected_step_version: int) -> None:
    """Attach a Telegram input owner without restarting or advancing the wait."""
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("""SELECT run.interaction_session_id FROM workflow_runs run
            JOIN workflow_step_runs step ON step.workflow_run_id=run.run_id AND step.step_key=run.current_step_key
            JOIN workflows definition ON definition.id=run.workflow_id AND definition.active_revision_id=run.workflow_revision_id
            JOIN interaction_sessions input ON input.session_id=? AND input.actor_user_id=run.actor_user_id
            WHERE run.run_id=? AND run.actor_user_id=? AND run.version=? AND step.version=?
              AND run.status='awaiting_user' AND step.status='awaiting_user' AND step.step_key=?
              AND input.owner_type='core' AND input.owner_id='core.workflows'
              AND input.status IN ('active','waiting','queued')
              AND json_extract(input.data_json,'$.workflow_run_id')=run.run_id
              AND json_extract(input.data_json,'$.step_key')=step.step_key
              AND (input.expires_at IS NULL OR input.expires_at>CURRENT_TIMESTAMP)""",
            (session_id, run_id, actor_id, expected_run_version, expected_step_version, step_key)).fetchone()
        if row is None:
            raise RuntimeError("workflow wait state changed concurrently")
        if row['interaction_session_id'] not in (None, session_id):
            raise RuntimeError("workflow input interaction changed concurrently")
        if row['interaction_session_id'] is None:
            conn.execute("UPDATE workflow_runs SET interaction_session_id=?, version=version+1 WHERE run_id=?",
                         (session_id, run_id))


def _job_outcome_matches(
    conn: sqlite3.Connection, run_id: str, step_key: str,
    expected: tuple[str, int, str] | None,
) -> bool:
    if expected is None:
        return True
    job_id, attempts, state = expected
    return conn.execute(
        """SELECT 1 FROM background_jobs WHERE job_id = ? AND workflow_run_id = ?
             AND workflow_step_key = ? AND attempts = ? AND state = ?""",
        (job_id, run_id, step_key, attempts, state),
    ).fetchone() is not None


def resume_waiting_workflow_step_record(
    run_id: str,
    step_key: str,
    *,
    expected_wait_status: str,
    expected_run_version: int,
    expected_step_version: int,
    result_json: str,
    context_json: str,
    expected_job_outcome: tuple[str, int, str] | None = None,
    expected_interaction_version: int | None = None,
) -> tuple[dict[str, Any], bool]:
    if expected_wait_status not in {"awaiting_user", "awaiting_admin", "awaiting_external"}:
        raise ValueError("unsupported workflow wait status")
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        step = conn.execute(
            "SELECT * FROM workflow_step_runs WHERE workflow_run_id = ? AND step_key = ?",
            (str(run_id), str(step_key)),
        ).fetchone()
        run = conn.execute(
            "SELECT * FROM workflow_runs WHERE run_id = ?", (str(run_id),)
        ).fetchone()
        if step is None or run is None:
            raise KeyError("workflow wait state not found")
        if run["status"] == "canceled":
            return dict(conn.execute(_run_select("run.run_id = ?"), (str(run_id),)).fetchone()), False
        if expected_job_outcome is not None and (
            run["version"] != expected_run_version or step["version"] != expected_step_version
            or not _job_outcome_matches(conn, run_id, step_key, expected_job_outcome)
        ):
            return dict(conn.execute(_run_select("run.run_id = ?"), (run_id,)).fetchone()), False
        if conn.execute("SELECT 1 FROM workflows WHERE id = ? AND active_revision_id = ?", (run["workflow_id"], run["workflow_revision_id"])).fetchone() is None:
            raise ValueError("workflow configuration changed")
        if step["status"] in {"completed", "skipped"}:
            row = conn.execute(_run_select("run.run_id = ?"), (str(run_id),)).fetchone()
            return dict(row), False
        if step["status"] != expected_wait_status or run["status"] != expected_wait_status:
            raise RuntimeError("workflow wait state changed concurrently")
        if run["version"] != expected_run_version or step["version"] != expected_step_version:
            raise RuntimeError("workflow wait state changed concurrently")
        if expected_interaction_version is not None and conn.execute(
            """SELECT 1 FROM interaction_sessions WHERE session_id = ? AND version = ?
                 AND current_message_id IS NOT NULL AND status IN ('active', 'waiting')
                 AND (expires_at IS NULL OR expires_at > CURRENT_TIMESTAMP)""",
            (run["interaction_session_id"], expected_interaction_version),
        ).fetchone() is None:
            raise RuntimeError("workflow input interaction changed concurrently")
        conn.execute(
            """
            UPDATE workflow_step_runs
            SET status = 'completed', version = version + 1,
                result_json = ?, completed_at = CURRENT_TIMESTAMP,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ? AND version = ?
            """,
            (result_json, int(step["id"]), int(step["version"])),
        )
        conn.execute(
            """
            UPDATE workflow_runs
            SET status = ?, current_step_key = ?, context_json = ?,
                interaction_session_id = NULL, version = version + 1,
                available_at = CURRENT_TIMESTAMP, last_error_code = NULL,
                last_error_detail = NULL, updated_at = CURRENT_TIMESTAMP,
                completed_at = CASE WHEN ? = 'completed'
                    THEN CURRENT_TIMESTAMP ELSE completed_at END
            WHERE run_id = ? AND version = ?
            """,
            (
                "completed" if step["next_step_key"] is None else "queued",
                step["next_step_key"],
                context_json,
                "completed" if step["next_step_key"] is None else "queued",
                str(run_id),
                int(run["version"]),
            ),
        )
        row = conn.execute(_run_select("run.run_id = ?"), (str(run_id),)).fetchone()
    return dict(row), True


def fail_waiting_workflow_step_record(
    run_id: str,
    step_key: str,
    *,
    expected_wait_status: str,
    expected_run_version: int,
    expected_step_version: int,
    result_json: str,
    context_json: str,
    failure_step_key: str | None,
    error_code: str,
    error_detail: str,
    order_terminal_event_factory: Callable[[dict[str, Any], dict[str, Any]], Mapping[str, Any]],
    expected_job_outcome: tuple[str, int, str] | None = None,
) -> tuple[dict[str, Any], bool]:
    """Terminally settle an external wait and follow its declared failure edge."""
    if expected_wait_status not in {"awaiting_user", "awaiting_admin", "awaiting_external"}:
        raise ValueError("unsupported workflow wait status")
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        step = conn.execute(
            "SELECT * FROM workflow_step_runs WHERE workflow_run_id = ? AND step_key = ?",
            (str(run_id), str(step_key)),
        ).fetchone()
        run = conn.execute(
            "SELECT * FROM workflow_runs WHERE run_id = ?", (str(run_id),)
        ).fetchone()
        if step is None or run is None:
            raise KeyError("workflow wait state not found")
        if run["status"] == "canceled":
            return dict(conn.execute(_run_select("run.run_id = ?"), (str(run_id),)).fetchone()), False
        if expected_job_outcome is not None and (
            run["version"] != expected_run_version or step["version"] != expected_step_version
            or not _job_outcome_matches(conn, run_id, step_key, expected_job_outcome)
        ):
            return dict(conn.execute(_run_select("run.run_id = ?"), (run_id,)).fetchone()), False
        if conn.execute("SELECT 1 FROM workflows WHERE id = ? AND active_revision_id = ?", (run["workflow_id"], run["workflow_revision_id"])).fetchone() is None:
            raise ValueError("workflow configuration changed")
        if step["status"] == "terminal_failed" and run["status"] in {"queued", "failed"}:
            row = conn.execute(_run_select("run.run_id = ?"), (str(run_id),)).fetchone()
            return dict(row), False
        if step["status"] != expected_wait_status or run["status"] != expected_wait_status:
            raise RuntimeError("workflow wait state changed concurrently")
        if run["version"] != expected_run_version or step["version"] != expected_step_version:
            raise RuntimeError("workflow wait state changed concurrently")
        conn.execute(
            """
            UPDATE workflow_step_runs
            SET status = 'terminal_failed', version = version + 1,
                result_json = ?, last_error_code = ?, last_error_detail = ?,
                completed_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP
            WHERE id = ? AND version = ?
            """,
            (
                result_json,
                str(error_code)[:128],
                str(error_detail)[:512],
                int(step["id"]),
                int(step["version"]),
            ),
        )
        run_status = "queued" if failure_step_key else "failed"
        conn.execute(
            """
            UPDATE workflow_runs
            SET status = ?, current_step_key = ?, context_json = ?,
                interaction_session_id = NULL, version = version + 1,
                available_at = CURRENT_TIMESTAMP, last_error_code = ?,
                last_error_detail = ?, updated_at = CURRENT_TIMESTAMP
            WHERE run_id = ? AND version = ?
            """,
            (
                run_status,
                failure_step_key or str(step_key),
                context_json,
                str(error_code)[:128],
                str(error_detail)[:512],
                str(run_id),
                int(run["version"]),
            ),
        )
        row = conn.execute(_run_select("run.run_id = ?"), (str(run_id),)).fetchone()
        if row["status"] == "failed":
            from .db_access import sync_order_item_fulfillment_terminal_in_transaction

            sync_order_item_fulfillment_terminal_in_transaction(conn, run=dict(row), event_factory=order_terminal_event_factory)
    return dict(row), True


def _cancel_workflow_run_in_transaction(
    conn: sqlite3.Connection,
    run: dict[str, Any],
    *,
    job_cancellation_event_factory: Callable[[dict[str, Any]], dict[str, Any]],
    reason: str | None = None,
) -> dict[str, Any]:
    from .db_interactions import cancel_interaction_sessions_in_transaction
    from .db_jobs import cancel_background_job_in_transaction

    run_id = str(run["run_id"])
    interactions = [str(row["interaction_session_id"]) for row in conn.execute(
        "SELECT interaction_session_id FROM form_sessions WHERE workflow_run_id = ? AND status IN ('active', 'queued') AND interaction_session_id IS NOT NULL",
        (run_id,),
    ).fetchall()]
    if run.get("interaction_session_id"):
        interactions.append(str(run["interaction_session_id"]))
    # Also cover an acquired workflow input not yet persisted on its parent run.
    interactions.extend(str(row["session_id"]) for row in conn.execute(
        """SELECT session_id FROM interaction_sessions WHERE owner_type = 'core' AND owner_id IN ('core.forms', 'core.workflows')
           AND json_extract(data_json, '$.workflow_run_id') = ? AND status IN ('active', 'waiting', 'queued')""", (run_id,),
    ).fetchall())
    conn.execute(
        """UPDATE form_sessions SET status = 'canceled', version = version + 1,
           termination_reason = ?, updated_at = CURRENT_TIMESTAMP
           WHERE workflow_run_id = ? AND status IN ('active', 'queued')""",
        ("workflow_configuration_changed" if reason else None, run_id),
    )
    conn.execute(
        """UPDATE workflow_step_runs SET status = 'canceled', version = version + 1,
           last_error_code = COALESCE(?, last_error_code), completed_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP
           WHERE workflow_run_id = ? AND status IN ('pending', 'running', 'awaiting_user', 'awaiting_admin', 'awaiting_external', 'retryable_failed')""",
        (reason, run_id),
    )
    conn.execute(
        """UPDATE workflow_runs SET status = 'canceled', version = version + 1,
           claim_token = NULL, claim_expires_at = NULL, last_error_code = COALESCE(?, last_error_code),
           completed_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP WHERE run_id = ?""",
        (reason, run_id),
    )
    cancel_interaction_sessions_in_transaction(conn, interactions)
    for job in conn.execute(
        "SELECT * FROM background_jobs WHERE workflow_run_id = ? AND state IN ('queued', 'claimed', 'running', 'retryable_failed')", (run_id,),
    ).fetchall():
        cancel_background_job_in_transaction(conn, dict(job), event_record=job_cancellation_event_factory(dict(job)))
    return dict(conn.execute(_run_select("run.run_id = ?"), (run_id,)).fetchone())


def cancel_workflow_run_record(
    run_id: str, *, job_cancellation_event_factory: Callable[[dict[str, Any]], dict[str, Any]]
) -> tuple[dict[str, Any], bool]:
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        run = conn.execute(
            "SELECT * FROM workflow_runs WHERE run_id = ?", (str(run_id),)
        ).fetchone()
        if run is None:
            raise KeyError("workflow run not found")
        if run["status"] in {"completed", "failed", "canceled"}:
            row = conn.execute(_run_select("run.run_id = ?"), (str(run_id),)).fetchone()
            return dict(row), False
        row = _cancel_workflow_run_in_transaction(conn, dict(run), job_cancellation_event_factory=job_cancellation_event_factory)
    return row, True


def retry_workflow_run_record(run_id: str) -> dict[str, Any]:
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        run = conn.execute(
            "SELECT * FROM workflow_runs WHERE run_id = ?", (str(run_id),)
        ).fetchone()
        if run is None:
            raise KeyError("workflow run not found")
        if run["status"] not in {"failed", "awaiting_external"}:
            raise ValueError("only a failed/external workflow can be retried")
        if conn.execute("SELECT 1 FROM workflows WHERE id = ? AND active_revision_id = ?", (run["workflow_id"], run["workflow_revision_id"])).fetchone() is None:
            raise ValueError("workflow configuration changed")
        step = conn.execute(
            """
            SELECT * FROM workflow_step_runs
            WHERE workflow_run_id = ? AND step_key = ?
            """,
            (str(run_id), run["current_step_key"]),
        ).fetchone()
        if step is None or step["status"] not in {
            "terminal_failed",
            "retryable_failed",
            "awaiting_external",
        }:
            raise ValueError("workflow has no retryable current step")
        from .db_jobs import retry_background_job_in_transaction

        job = conn.execute(
            """SELECT job.* FROM background_jobs AS job
               JOIN workflow_steps AS definition ON definition.id = ?
               WHERE job.workflow_run_id = ? AND job.workflow_step_key = ?
                 AND definition.action_type = 'enqueue_job'""",
            (step["workflow_step_id"], run_id, run["current_step_key"]),
        ).fetchone()
        if job is not None:
            if job["state"] == "canceled":
                raise ValueError("the linked background job was canceled")
            if job["state"] in {"terminal_failed", "retryable_failed"}:
                retry_background_job_in_transaction(conn, str(job["job_id"]))
        conn.execute(
            """
            UPDATE workflow_step_runs
            SET status = 'retryable_failed', version = version + 1,
                attempts = 0,
                last_error_code = NULL, last_error_detail = NULL,
                completed_at = NULL, updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (int(step["id"]),),
        )
        conn.execute(
            """
            UPDATE workflow_runs SET status = 'queued', version = version + 1,
                available_at = CURRENT_TIMESTAMP, claim_token = NULL,
                claim_expires_at = NULL, last_error_code = NULL,
                last_error_detail = NULL, updated_at = CURRENT_TIMESTAMP
            WHERE run_id = ?
            """,
            (str(run_id),),
        )
        row = conn.execute(_run_select("run.run_id = ?"), (str(run_id),)).fetchone()
    return dict(row)


def recover_workflow_claims(*, limit: int = 100) -> dict[str, int]:
    """Recover expired claims without replaying ambiguous Telegram side effects."""
    replay_safe_actions = {
        "start_form",
        "await_user",
        "await_admin",
        "emit_event",
        "complete_subject",
        "grant_access",
        "revoke_access",
        "consume_quota",
        "ensure_initial_quota",
        "schedule_workflow",
        "enqueue_job",
        "extension_action",
    }
    counts = {"requeued": 0, "ambiguous_failed": 0, "orphan_runs": 0}
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute(
            """
            SELECT run.run_id, run.current_step_key, run.version AS run_version,
                   step_run.id AS step_run_id, step_run.version AS step_version,
                   step_run.status AS step_status,
                   step.action_type, step.action_config_json, step.max_attempts, step_run.attempts
            FROM workflow_runs AS run
            LEFT JOIN workflow_step_runs AS step_run
              ON step_run.workflow_run_id = run.run_id
             AND step_run.step_key = run.current_step_key
            LEFT JOIN workflow_steps AS step ON step.id = step_run.workflow_step_id
            WHERE run.status = 'running'
              AND (run.claim_expires_at IS NULL OR run.claim_expires_at <= CURRENT_TIMESTAMP)
            ORDER BY run.claim_expires_at, run.run_id LIMIT ?
            """,
            (min(max(int(limit), 1), 500),),
        ).fetchall()
        for row in rows:
            if row["step_run_id"] is None or row["step_status"] in {"pending", "retryable_failed"}:
                conn.execute(
                    """
                    UPDATE workflow_runs SET status = 'queued', version = version + 1,
                        claim_token = NULL, claim_expires_at = NULL,
                        available_at = CURRENT_TIMESTAMP,
                        last_error_code = 'process_restarted',
                        last_error_detail = 'Run claim recovered before step claim.',
                        updated_at = CURRENT_TIMESTAMP
                    WHERE run_id = ? AND version = ?
                    """,
                    (row["run_id"], int(row["run_version"])),
                )
                counts["orphan_runs"] += 1
                continue
            replay_safe = str(row['action_type']) in replay_safe_actions or (
                row['action_type'] == 'send_generated_file' and
                json.loads(row['action_config_json']).get('delivery', 'telegram') == 'application')
            if (
                replay_safe
                and int(row["attempts"]) < int(row["max_attempts"])
            ):
                conn.execute(
                    """
                    UPDATE workflow_step_runs
                    SET status = 'retryable_failed', version = version + 1,
                        last_error_code = 'process_restarted',
                        last_error_detail = 'Replay-safe step claim recovered.',
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = ? AND version = ? AND status = 'running'
                    """,
                    (int(row["step_run_id"]), int(row["step_version"])),
                )
                conn.execute(
                    """
                    UPDATE workflow_runs SET status = 'queued', version = version + 1,
                        claim_token = NULL, claim_expires_at = NULL,
                        available_at = CURRENT_TIMESTAMP,
                        last_error_code = 'process_restarted',
                        last_error_detail = 'Replay-safe step is queued for recovery.',
                        updated_at = CURRENT_TIMESTAMP
                    WHERE run_id = ? AND version = ?
                    """,
                    (row["run_id"], int(row["run_version"])),
                )
                counts["requeued"] += 1
            elif replay_safe:
                conn.execute(
                    """
                    UPDATE workflow_step_runs
                    SET status = 'terminal_failed', version = version + 1,
                        last_error_code = 'attempts_exhausted',
                        last_error_detail = 'Interrupted step exhausted its retry budget.',
                        completed_at = CURRENT_TIMESTAMP,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = ? AND version = ? AND status = 'running'
                    """,
                    (int(row["step_run_id"]), int(row["step_version"])),
                )
                conn.execute(
                    """
                    UPDATE workflow_runs SET status = 'failed', version = version + 1,
                        claim_token = NULL, claim_expires_at = NULL,
                        last_error_code = 'attempts_exhausted',
                        last_error_detail = 'Interrupted step exhausted its retry budget.',
                        updated_at = CURRENT_TIMESTAMP
                    WHERE run_id = ? AND version = ?
                    """,
                    (row["run_id"], int(row["run_version"])),
                )
                counts["ambiguous_failed"] += 1
            else:
                conn.execute(
                    """
                    UPDATE workflow_step_runs
                    SET status = 'terminal_failed', version = version + 1,
                        last_error_code = 'ambiguous_external_effect',
                        last_error_detail = 'Interrupted external delivery was not replayed.',
                        completed_at = CURRENT_TIMESTAMP,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = ? AND version = ? AND status = 'running'
                    """,
                    (int(row["step_run_id"]), int(row["step_version"])),
                )
                conn.execute(
                    """
                    UPDATE workflow_runs SET status = 'failed', version = version + 1,
                        claim_token = NULL, claim_expires_at = NULL,
                        last_error_code = 'ambiguous_external_effect',
                        last_error_detail = 'Manual review prevents duplicate delivery.',
                        updated_at = CURRENT_TIMESTAMP
                    WHERE run_id = ? AND version = ?
                    """,
                    (row["run_id"], int(row["run_version"])),
                )
                counts["ambiguous_failed"] += 1
    return counts


def list_failed_workflow_form_waits(*, limit: int = 100) -> list[dict[str, Any]]:
    """Find terminal linked forms whose workflow still awaits a user response."""
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT form.form_session_id, form.workflow_run_id, form.workflow_step_key,
                   form.status AS form_status
            FROM form_sessions AS form
            JOIN workflow_runs AS run ON run.run_id = form.workflow_run_id
            JOIN workflow_step_runs AS step
              ON step.workflow_run_id = run.run_id
             AND step.step_key = form.workflow_step_key
            WHERE form.status IN ('canceled', 'expired', 'error')
              AND run.status = 'awaiting_user'
              AND step.status = 'awaiting_user'
              AND run.current_step_key = step.step_key
              AND json_extract(step.result_json, '$.form_session_id') = form.form_session_id
            ORDER BY form.updated_at, form.form_session_id
            LIMIT ?
            """,
            (min(max(int(limit), 1), 500),),
        ).fetchall()
    return [dict(row) for row in rows]


def list_terminal_workflow_job_ids(*, limit: int = 100) -> list[str]:
    with get_db() as conn:
        rows = conn.execute(
            """SELECT job.job_id FROM background_jobs AS job
               JOIN workflow_runs AS run ON run.run_id = job.workflow_run_id
               JOIN workflow_step_runs AS step ON step.workflow_run_id = run.run_id
                 AND step.step_key = job.workflow_step_key
               JOIN workflow_steps AS definition ON definition.id = step.workflow_step_id
               WHERE run.status = 'awaiting_external' AND step.status = 'awaiting_external'
                 AND step.step_key = run.current_step_key AND definition.action_type = 'enqueue_job'
                 AND json_extract(step.result_json, '$.job_id') = job.job_id
                 AND job.state IN ('completed', 'terminal_failed', 'canceled')
               ORDER BY job.updated_at, job.job_id LIMIT ?""",
            (min(max(int(limit), 1), 500),),
        ).fetchall()
    return [str(row["job_id"]) for row in rows]


def list_unsynced_order_workflow_runs(*, limit: int = 100) -> list[dict[str, Any]]:
    """Find durable Order mirrors left behind without reexecuting their effects."""
    with get_db() as conn:
        rows = conn.execute(
            """SELECT run.* FROM workflow_runs AS run
               JOIN order_items AS related ON related.workflow_run_id = run.run_id
               WHERE related.fulfillment_status NOT IN ('completed', 'canceled')
                 AND json_extract(related.fulfillment_result_json, '$.version') IS NOT run.version
               ORDER BY run.updated_at, run.run_id LIMIT ?""",
            (min(max(int(limit), 1), 500),),
        ).fetchall()
    return [dict(row) for row in rows]


def list_ready_workflow_run_ids(*, limit: int = 50) -> list[str]:
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT run_id FROM workflow_runs
            WHERE status = 'queued' AND available_at <= CURRENT_TIMESTAMP
            ORDER BY available_at, created_at, run_id
            LIMIT ?
            """,
            (min(max(int(limit), 1), 500),),
        ).fetchall()
    return [str(row["run_id"]) for row in rows]


def archive_custom_workflows() -> int:
    with get_db() as conn:
        cursor = conn.execute(
            """
            UPDATE workflows SET status = 'archived', updated_at = CURRENT_TIMESTAMP
            WHERE is_system = 0 AND status != 'archived'
            """
        )
    return int(cursor.rowcount)


__all__ = [
    "WORKFLOW_RUN_STATUSES",
    "WORKFLOW_STATUSES",
    "WORKFLOW_STEP_RUN_STATUSES",
    "archive_custom_workflows",
    "cancel_workflow_run_record",
    "claim_workflow_run_record",
    "claim_workflow_step_run_record",
    "clone_workflow_revision_record",
    "create_workflow_record",
    "create_workflow_run_record",
    "delete_workflow_step_record",
    "ensure_workflow_step_run_record",
    "fail_waiting_workflow_step_record",
    "get_workflow",
    "get_workflow_by_key",
    "get_workflow_revision",
    "get_workflow_run",
    "get_workflow_run_by_idempotency",
    "get_workflow_step",
    "get_workflow_step_run",
    "get_workflow_steps",
    "heartbeat_workflow_run_record",
    "list_ready_workflow_run_ids",
    "list_terminal_workflow_job_ids",
    "list_unsynced_order_workflow_runs",
    "list_failed_workflow_form_waits",
    "list_workflow_revisions",
    "list_workflow_revision_records",
    "list_workflow_runs",
    "list_workflow_step_runs",
    "list_workflows",
    "publish_workflow_revision_record",
    "recover_workflow_claims",
    "resume_waiting_workflow_step_record",
    "bind_waiting_workflow_interaction",
    "retry_workflow_run_record",
    "set_workflow_status",
    "settle_workflow_step_record",
    "update_workflow_revision_record",
    "upsert_workflow_step_record",
]


def require_live_workflow_step(
    conn: sqlite3.Connection,
    *,
    user_id: int,
    run_id: str | None,
    step_key: str | None,
) -> None:
    """Fence a new workflow effect in the same transaction as its write."""
    if run_id is None and step_key is None:
        return
    if not run_id or not step_key:
        raise ValueError("access workflow run and step are required together")
    active_step = conn.execute(
        """
        SELECT 1 FROM workflow_runs AS run
        JOIN workflows AS definition ON definition.id = run.workflow_id
        JOIN workflow_step_runs AS step ON step.workflow_run_id = run.run_id
        WHERE run.run_id = ? AND run.actor_user_id = ?
          AND run.status = 'running' AND step.step_key = ? AND step.status = 'running'
          AND run.workflow_revision_id = definition.active_revision_id
        """,
        (str(run_id), int(user_id), str(step_key)),
    ).fetchone()
    if active_step is None:
        raise ValueError("access workflow configuration is no longer active")
