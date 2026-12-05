"""Atomic persistence primitives for interaction sessions and action references."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from typing import Any, Iterable

from .connection import get_db
from .errors import ConfigurationChangedError


OPEN_INTERACTION_STATUSES = frozenset({"active", "waiting"})
TERMINAL_INTERACTION_STATUSES = frozenset(
    {"completed", "canceled", "expired", "error"}
)
_SESSION_UPDATE_FIELDS = frozenset(
    {
        "step",
        "data_json",
        "history_json",
        "expected_input_json",
        "allowed_actions_json",
        "status",
        "current_message_id",
        "expires_at",
    }
)


def _expire_and_activate_scopes(
    conn: sqlite3.Connection,
    scope_keys: Iterable[str],
) -> None:
    """Make expiry and queued ownership current inside an existing write transaction."""
    scopes = tuple(dict.fromkeys(str(scope) for scope in scope_keys if str(scope)))
    if not scopes:
        return
    placeholders = ",".join("?" for _ in scopes)
    conn.execute(
        f"""
        UPDATE interaction_sessions
        SET status = 'expired', version = version + 1,
            updated_at = CURRENT_TIMESTAMP
        WHERE scope_key IN ({placeholders})
          AND status IN ('active', 'waiting', 'queued')
          AND expires_at IS NOT NULL AND expires_at <= CURRENT_TIMESTAMP
        """,
        scopes,
    )
    conn.execute(
        f"""
        UPDATE interaction_action_refs
        SET status = 'revoked'
        WHERE status = 'active' AND session_id IN (
            SELECT session_id FROM interaction_sessions
            WHERE scope_key IN ({placeholders})
              AND status NOT IN ('active', 'waiting')
        )
        """,
        scopes,
    )
    for scope_key in scopes:
        active = conn.execute(
            """
            SELECT 1 FROM interaction_sessions
            WHERE scope_key = ? AND status IN ('active', 'waiting')
            LIMIT 1
            """,
            (scope_key,),
        ).fetchone()
        if active is not None:
            continue
        queued = conn.execute(
            """
            SELECT session_id, expected_input_json
            FROM interaction_sessions
            WHERE scope_key = ? AND status = 'queued'
              AND (expires_at IS NULL OR expires_at > CURRENT_TIMESTAMP)
            ORDER BY created_at, session_id
            LIMIT 1
            """,
            (scope_key,),
        ).fetchone()
        if queued is None:
            continue
        next_status = (
            "waiting" if queued["expected_input_json"] is not None else "active"
        )
        conn.execute(
            """
            UPDATE interaction_sessions
            SET status = ?, version = version + 1,
                updated_at = CURRENT_TIMESTAMP
            WHERE session_id = ? AND status = 'queued'
            """,
            (next_status, queued["session_id"]),
        )


def cancel_interaction_sessions_in_transaction(
    conn: sqlite3.Connection, session_ids: Iterable[str]
) -> None:
    """Release input and revoke controls together with a domain cancellation."""
    scopes: set[str] = set()
    for session_id in dict.fromkeys(str(value) for value in session_ids if value):
        row = conn.execute(
            "SELECT scope_key FROM interaction_sessions WHERE session_id = ?",
            (session_id,),
        ).fetchone()
        if row is None:
            continue
        scopes.add(str(row["scope_key"]))
        conn.execute(
            """
            UPDATE interaction_sessions SET status = 'canceled', version = version + 1,
                expected_input_json = NULL, allowed_actions_json = '[]',
                updated_at = CURRENT_TIMESTAMP
            WHERE session_id = ? AND status IN ('active', 'waiting', 'queued')
            """, (session_id,),
        )
        conn.execute(
            "UPDATE interaction_action_refs SET status = 'revoked' WHERE session_id = ? AND status = 'active'",
            (session_id,),
        )
    _expire_and_activate_scopes(conn, scopes)


def get_interaction_session(session_id: str) -> dict[str, Any] | None:
    with get_db() as conn:
        row = conn.execute(
            """
            SELECT session.*, users.telegram_id AS actor_telegram_id
            FROM interaction_sessions AS session
            JOIN users ON users.id = session.actor_user_id
            WHERE session.session_id = ?
            """,
            (str(session_id),),
        ).fetchone()
    return dict(row) if row else None


def list_interactions_without_prompt_job(*, limit: int = 100) -> list[str]:
    """Find first prompts without ever recreating an exhausted delivery job."""
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT session.session_id FROM interaction_sessions AS session
            WHERE session.owner_type = 'core'
              AND session.owner_id IN ('core.forms', 'core.workflows')
              AND session.status IN ('active', 'waiting')
              AND session.current_message_id IS NULL
              AND (session.expires_at IS NULL OR session.expires_at > CURRENT_TIMESTAMP)
              AND (
                EXISTS (SELECT 1 FROM form_sessions AS form
                        WHERE form.interaction_session_id = session.session_id
                          AND form.status IN ('active', 'queued'))
                OR EXISTS (SELECT 1 FROM workflow_runs AS run
                           WHERE run.run_id = json_extract(session.data_json, '$.workflow_run_id')
                             AND run.current_step_key = json_extract(session.data_json, '$.step_key')
                             AND run.status IN ('running', 'awaiting_user'))
              )
              AND NOT EXISTS (
                SELECT 1 FROM background_jobs AS job
                WHERE job.job_type = 'core.interaction_prompt'
                  AND job.idempotency_key = COALESCE(json_extract(session.data_json, '$.prompt_resume_key'),
                    'interaction.prompt:' || session.session_id ||
                    CASE WHEN COALESCE(json_extract(session.data_json, '$.prompt_generation'), 0) > 0
                         THEN ':' || json_extract(session.data_json, '$.prompt_generation') ELSE '' END)
              )
            ORDER BY session.created_at, session.session_id LIMIT ?
            """,
            (min(max(int(limit), 1), 500),),
        ).fetchall()
    return [str(row["session_id"]) for row in rows]


def record_ignored_interaction_message(session_id: str, *, expected_version: int, message_id: int) -> None:
    """Do not let an input observed before prompt confirmation become a later answer."""
    with get_db() as conn:
        conn.execute(
            """UPDATE interaction_sessions
               SET data_json = json_set(data_json, '$.last_input_message_id',
                   MAX(COALESCE(json_extract(data_json, '$.last_input_message_id'), 0), ?))
               WHERE session_id = ? AND version = ? AND status IN ('active', 'waiting')
                 AND ((owner_type = 'core' AND owner_id = 'core.forms') OR
                      (owner_type = 'extension' AND json_extract(expected_input_json, '$.kind') = 'extension_input'))""",
            (int(message_id), str(session_id), int(expected_version)),
        )


def list_scope_interaction_sessions(
    scope_key: str,
    *,
    statuses: Iterable[str] = OPEN_INTERACTION_STATUSES,
) -> list[dict[str, Any]]:
    normalized_statuses = tuple(dict.fromkeys(str(item) for item in statuses))
    if not normalized_statuses:
        return []
    placeholders = ",".join("?" for _ in normalized_statuses)
    with get_db() as conn:
        rows = conn.execute(
            f"""
            SELECT session.*, users.telegram_id AS actor_telegram_id
            FROM interaction_sessions AS session
            JOIN users ON users.id = session.actor_user_id
            WHERE session.scope_key = ? AND session.status IN ({placeholders})
            ORDER BY session.updated_at DESC, session.created_at DESC
            """,
            (str(scope_key), *normalized_statuses),
        ).fetchall()
    return [dict(row) for row in rows]


def find_input_interaction_session(
    *,
    user_scope_key: str,
    chat_scope_key: str,
) -> dict[str, Any] | None:
    """Resolve a user-isolated input owner before an optional shared chat owner."""
    with get_db() as conn:
        scopes = (str(user_scope_key), str(chat_scope_key))
        placeholders = ",".join("?" for _ in scopes)
        needs_maintenance = conn.execute(
            f"""
            SELECT 1 FROM interaction_sessions AS candidate
            WHERE candidate.scope_key IN ({placeholders})
              AND (
                  (candidate.status IN ('active', 'waiting', 'queued')
                   AND candidate.expires_at IS NOT NULL
                   AND candidate.expires_at <= CURRENT_TIMESTAMP)
                  OR (
                      candidate.status = 'queued'
                      AND (candidate.expires_at IS NULL
                           OR candidate.expires_at > CURRENT_TIMESTAMP)
                      AND NOT EXISTS (
                          SELECT 1 FROM interaction_sessions AS active
                          WHERE active.scope_key = candidate.scope_key
                            AND active.status IN ('active', 'waiting')
                            AND (active.expires_at IS NULL
                                 OR active.expires_at > CURRENT_TIMESTAMP)
                      )
                  )
              )
            LIMIT 1
            """,
            scopes,
        ).fetchone()
        if needs_maintenance is not None:
            conn.execute("BEGIN IMMEDIATE")
            _expire_and_activate_scopes(conn, scopes)
        row = conn.execute(
            """
            SELECT session.*, users.telegram_id AS actor_telegram_id
            FROM interaction_sessions AS session
            JOIN users ON users.id = session.actor_user_id
            WHERE session.scope_key IN (?, ?)
              AND session.status IN ('active', 'waiting')
              AND session.expected_input_json IS NOT NULL
              AND (session.expires_at IS NULL OR session.expires_at > CURRENT_TIMESTAMP)
            ORDER BY CASE WHEN session.scope_key = ? THEN 0 ELSE 1 END,
                     session.updated_at DESC
            LIMIT 1
            """,
            (str(user_scope_key), str(chat_scope_key), str(user_scope_key)),
        ).fetchone()
    return dict(row) if row else None


def interaction_replacement_fingerprint(session: Any) -> str:
    """Bind a short callback to an exact session version, without granting access."""
    identity = f"{session['session_id']}:{int(session['version'])}"
    return hashlib.sha256(identity.encode("ascii")).hexdigest()[:32]


def start_interaction_session_record(
    record: dict[str, Any],
    *,
    conflict_policy: str,
    expected_replacement: str | None = None,
) -> tuple[str, dict[str, Any] | None]:
    """Start, continue, reject, replace, or queue one session in a transaction."""
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if record["owner_type"] == "core" and record["owner_id"] in {"core.forms", "core.workflows"}:
            table = "forms" if record["owner_id"] == "core.forms" else "workflows"
            if conn.execute(
                f"SELECT 1 FROM {table} WHERE active_revision_id = ? AND status = 'active'",
                (int(record["revision"]),),
            ).fetchone() is None:
                raise ConfigurationChangedError("interaction configuration changed")
            data = json.loads(record["data_json"])
            run_id = data.get("workflow_run_id")
            if run_id is not None and conn.execute(
                """SELECT 1 FROM workflow_runs AS run JOIN workflows AS definition ON definition.id = run.workflow_id
                   WHERE run.run_id = ? AND run.workflow_revision_id = definition.active_revision_id
                     AND run.status IN ('queued', 'running', 'awaiting_user', 'awaiting_admin', 'awaiting_external')""",
                (str(run_id),),
            ).fetchone() is None:
                parent = conn.execute("SELECT last_error_code FROM workflow_runs WHERE run_id = ?", (str(run_id),)).fetchone()
                if parent is not None and parent["last_error_code"] == "configuration_changed":
                    raise ConfigurationChangedError("workflow configuration changed")
                raise ValueError("workflow interaction run is terminal or changed")
        _expire_and_activate_scopes(conn, (record["scope_key"],))
        actor = conn.execute(
            "SELECT id FROM users WHERE telegram_id = ?",
            (int(record["actor_telegram_id"]),),
        ).fetchone()
        if actor is None:
            raise ValueError("interaction actor must be a known user")
        candidate_rows = conn.execute(
            """
            SELECT * FROM interaction_sessions
            WHERE scope_key = ? AND status IN ('active', 'waiting', 'queued')
            ORDER BY updated_at DESC, created_at DESC
            """,
            (record["scope_key"],),
        ).fetchall()
        continuation_key = record.get("continuation_key")

        def _is_compatible(row: sqlite3.Row) -> bool:
            if not (
                int(row["actor_user_id"]) == int(actor["id"])
                and row["owner_type"] == record["owner_type"]
                and row["owner_id"] == record["owner_id"]
                and row["interaction_key"] == record["interaction_key"]
                and int(row["revision"]) == int(record["revision"])
            ):
                return False
            if continuation_key is None:
                return True
            try:
                candidate_data = json.loads(str(row["data_json"] or "{}"))
            except (TypeError, ValueError, json.JSONDecodeError):
                return False
            return (
                isinstance(candidate_data, dict)
                and candidate_data.get("_continuation_key") == continuation_key
            )

        compatible = next(
            (
                row
                for row in candidate_rows
                if _is_compatible(row)
            ),
            None,
        )
        if compatible is not None:
            return "continued", dict(compatible)
        existing_rows = [
            row for row in candidate_rows if row["status"] in OPEN_INTERACTION_STATUSES
        ]
        if expected_replacement is not None and (
            len(existing_rows) != 1
            or interaction_replacement_fingerprint(existing_rows[0]) != expected_replacement
        ):
            return "conflict", dict(existing_rows[0]) if existing_rows else None
        if existing_rows and conflict_policy == "reject":
            return "conflict", dict(existing_rows[0])
        status = record["status"]
        outcome = "started"
        if existing_rows and conflict_policy == "queue":
            status = "queued"
            outcome = "queued"
        elif existing_rows and conflict_policy == "replace":
            conn.execute(
                """
                UPDATE interaction_sessions
                SET status = 'canceled', version = version + 1,
                    updated_at = CURRENT_TIMESTAMP
                WHERE scope_key = ? AND status IN ('active', 'waiting')
                """,
                (record["scope_key"],),
            )
            conn.execute(
                """
                UPDATE interaction_action_refs
                SET status = 'revoked'
                WHERE session_id IN (
                    SELECT session_id FROM interaction_sessions
                    WHERE scope_key = ? AND status = 'canceled'
                ) AND status = 'active'
                """,
                (record["scope_key"],),
            )
            outcome = "replaced"
        try:
            conn.execute(
                """
                INSERT INTO interaction_sessions(
                    session_id, scope_type, scope_key, actor_user_id,
                    chat_id, thread_id, owner_type, owner_id, interaction_key,
                    revision, step, data_json, history_json,
                    expected_input_json, allowed_actions_json, status,
                    version, current_message_id, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, NULL, ?)
                """,
                (
                    record["session_id"],
                    record["scope_type"],
                    record["scope_key"],
                    int(actor["id"]),
                    int(record["chat_id"]),
                    int(record["thread_id"]),
                    record["owner_type"],
                    record["owner_id"],
                    record["interaction_key"],
                    int(record["revision"]),
                    record["step"],
                    record["data_json"],
                    record["history_json"],
                    record["expected_input_json"],
                    record["allowed_actions_json"],
                    status,
                    record["expires_at"],
                ),
            )
        except sqlite3.IntegrityError:
            conflict = conn.execute(
                """
                SELECT * FROM interaction_sessions
                WHERE scope_key = ? AND status IN ('active', 'waiting')
                ORDER BY updated_at DESC LIMIT 1
                """,
                (record["scope_key"],),
            ).fetchone()
            if conflict is not None:
                return "conflict", dict(conflict)
            raise
        created = conn.execute(
            "SELECT * FROM interaction_sessions WHERE session_id = ?",
            (record["session_id"],),
        ).fetchone()
    return outcome, dict(created) if created else None


def update_interaction_session_record(
    session_id: str,
    *,
    expected_version: int,
    updates: dict[str, Any],
    expected_message_id: int | None = None,
    input_message_id: int | None = None,
) -> dict[str, Any] | None:
    """Compare-and-set mutable session fields and advance its version once."""
    if (expected_message_id is None) != (input_message_id is None):
        raise ValueError("input completion requires both prompt and answer message IDs")
    if not updates:
        return get_interaction_session(session_id)
    unknown = sorted(set(updates) - _SESSION_UPDATE_FIELDS)
    if unknown:
        raise ValueError(f"unsupported interaction session fields: {unknown}")
    statuses = "'active', 'waiting', 'queued'" if updates.get("status") in TERMINAL_INTERACTION_STATUSES else "'active', 'waiting'"
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        current = conn.execute("SELECT * FROM interaction_sessions WHERE session_id = ?", (str(session_id),)).fetchone()
        updates = dict(updates)
        if input_message_id is not None:
            if (
                current is None or expected_message_id is None or current["current_message_id"] != expected_message_id
                or current["expected_input_json"] is None
                or input_message_id <= expected_message_id
                or input_message_id <= int(json.loads(current["data_json"]).get("last_input_message_id", 0))
            ):
                return None
        if current is not None and current["owner_type"] == "core" and current["owner_id"] == "core.forms":
            previous_data = json.loads(current["data_json"])
            data = json.loads(updates.get("data_json", current["data_json"]))
            # Back restores the field draft, never the delivery/input watermark.
            data["last_input_message_id"] = max(int(previous_data.get("last_input_message_id", 0)), int(data.get("last_input_message_id", 0)))
            data["prompt_generation"] = max(int(previous_data.get("prompt_generation", 0)), int(data.get("prompt_generation", 0)))
            if updates.get("status") not in TERMINAL_INTERACTION_STATUSES:
                if current["current_message_id"] is not None:
                    data["prompt_generation"] += 1
                    data.pop("prompt_resume_key", None)
                updates["current_message_id"] = None
            updates["data_json"] = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        assignments = [f"{field} = ?" for field in updates]
        values = [updates[field] for field in updates]
        cursor = conn.execute(
            f"""
            UPDATE interaction_sessions
            SET {', '.join(assignments)}, version = version + 1,
                updated_at = CURRENT_TIMESTAMP
            WHERE session_id = ? AND version = ?
              AND status IN ({statuses})
              AND (expires_at IS NULL OR expires_at > CURRENT_TIMESTAMP)
            """,
            (*values, str(session_id), int(expected_version)),
        )
        if cursor.rowcount == 0:
            return None
        conn.execute(
            """
            UPDATE interaction_action_refs
            SET status = 'revoked'
            WHERE session_id = ? AND status = 'active'
            """,
            (str(session_id),),
        )
        row = conn.execute(
            """
            SELECT session.*, users.telegram_id AS actor_telegram_id
            FROM interaction_sessions AS session
            JOIN users ON users.id = session.actor_user_id
            WHERE session.session_id = ?
            """,
            (str(session_id),),
        ).fetchone()
    return dict(row) if row else None


def activate_next_queued_interaction(scope_key: str) -> dict[str, Any] | None:
    """Activate the oldest non-expired queued session when the scope is free."""
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        active = conn.execute(
            """
            SELECT 1 FROM interaction_sessions
            WHERE scope_key = ? AND status IN ('active', 'waiting')
            LIMIT 1
            """,
            (str(scope_key),),
        ).fetchone()
        if active is not None:
            return None
        queued = conn.execute(
            """
            SELECT session_id, expected_input_json
            FROM interaction_sessions
            WHERE scope_key = ? AND status = 'queued'
              AND (expires_at IS NULL OR expires_at > CURRENT_TIMESTAMP)
            ORDER BY created_at, session_id
            LIMIT 1
            """,
            (str(scope_key),),
        ).fetchone()
        if queued is None:
            return None
        status = "waiting" if queued["expected_input_json"] is not None else "active"
        conn.execute(
            """
            UPDATE interaction_sessions
            SET status = ?, version = version + 1,
                updated_at = CURRENT_TIMESTAMP
            WHERE session_id = ? AND status = 'queued'
            """,
            (status, queued["session_id"]),
        )
        row = conn.execute(
            """
            SELECT session.*, users.telegram_id AS actor_telegram_id
            FROM interaction_sessions AS session
            JOIN users ON users.id = session.actor_user_id
            WHERE session.session_id = ?
            """,
            (queued["session_id"],),
        ).fetchone()
    return dict(row) if row else None


def insert_interaction_action_ref(record: dict[str, Any]) -> None:
    with get_db() as conn:
        session = conn.execute(
            """
            SELECT actor_user_id, chat_id, thread_id, version, status,
                   allowed_actions_json,
                   (expires_at IS NOT NULL AND expires_at <= CURRENT_TIMESTAMP)
                       AS is_expired
            FROM interaction_sessions WHERE session_id = ?
            """,
            (record["session_id"],),
        ).fetchone()
        if session is None:
            raise KeyError("interaction session not found")
        if session["status"] not in OPEN_INTERACTION_STATUSES:
            raise ValueError("interaction session is not active")
        if bool(session["is_expired"]):
            raise ValueError("interaction session is expired")
        if int(session["version"]) != int(record["session_version"]):
            raise ValueError("interaction session version is stale")
        conn.execute(
            """
            INSERT INTO interaction_action_refs(
                token, session_id, session_version, actor_user_id,
                chat_id, thread_id, message_id, action_key,
                params_json, expires_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                record["token"],
                record["session_id"],
                int(record["session_version"]),
                int(session["actor_user_id"]),
                int(session["chat_id"]),
                int(session["thread_id"]),
                record.get("message_id"),
                record["action_key"],
                record["params_json"],
                record["expires_at"],
            ),
        )


def bind_interaction_render(
    *,
    session_id: str,
    session_version: int,
    message_id: int,
    tokens: Iterable[str],
) -> bool:
    """Bind one rendered keyboard and revoke every older active keyboard atomically."""
    normalized_tokens = tuple(dict.fromkeys(str(token) for token in tokens))
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        session = conn.execute(
            """
            SELECT version, status,
                   (expires_at IS NOT NULL AND expires_at <= CURRENT_TIMESTAMP)
                       AS is_expired
            FROM interaction_sessions WHERE session_id = ?
            """,
            (str(session_id),),
        ).fetchone()
        if (
            session is None
            or session["status"] not in OPEN_INTERACTION_STATUSES
            or bool(session["is_expired"])
            or int(session["version"]) != int(session_version)
        ):
            if normalized_tokens:
                placeholders = ",".join("?" for _ in normalized_tokens)
                conn.execute(
                    f"UPDATE interaction_action_refs SET status = 'revoked' "
                    f"WHERE token IN ({placeholders}) AND status = 'active'",
                    normalized_tokens,
                )
            return False
        conn.execute(
            """
            UPDATE interaction_action_refs
            SET status = 'revoked'
            WHERE session_id = ? AND status = 'active'
            """,
            (str(session_id),),
        )
        if normalized_tokens:
            placeholders = ",".join("?" for _ in normalized_tokens)
            rebound = conn.execute(
                f"""
                UPDATE interaction_action_refs
                SET status = 'active', message_id = ?
                WHERE session_id = ? AND session_version = ?
                  AND token IN ({placeholders})
                  AND status = 'revoked'
                  AND consumed_at IS NULL
                  AND expires_at > CURRENT_TIMESTAMP
                """,
                (
                    int(message_id),
                    str(session_id),
                    int(session_version),
                    *normalized_tokens,
                ),
            )
            if rebound.rowcount != len(normalized_tokens):
                conn.execute(
                    f"""
                    UPDATE interaction_action_refs
                    SET status = 'revoked'
                    WHERE token IN ({placeholders}) AND status = 'active'
                    """,
                    normalized_tokens,
                )
                return False
        conn.execute(
            """
            UPDATE interaction_sessions
            SET current_message_id = ?, updated_at = CURRENT_TIMESTAMP
            WHERE session_id = ? AND version = ?
            """,
            (int(message_id), str(session_id), int(session_version)),
        )
    return True


def consume_interaction_action_ref(
    token: str,
    *,
    actor_telegram_id: int,
    chat_id: int,
    thread_id: int,
    message_id: int,
) -> tuple[str, dict[str, Any] | None]:
    """Validate every binding and consume the short reference in one write lock."""
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            """
            SELECT ref.*, session.version AS current_session_version,
                   session.status AS session_status,
                   session.current_message_id,
                   session.expires_at AS session_expires_at,
                   session.allowed_actions_json,
                   users.telegram_id AS actor_telegram_id
            FROM interaction_action_refs AS ref
            JOIN interaction_sessions AS session
              ON session.session_id = ref.session_id
            JOIN users ON users.id = ref.actor_user_id
            WHERE ref.token = ?
            """,
            (str(token),),
        ).fetchone()
        if row is None:
            return "missing", None
        payload = dict(row)
        if payload["status"] != "active":
            return "stale", payload
        expired = conn.execute(
            "SELECT ? <= CURRENT_TIMESTAMP AS expired",
            (payload["expires_at"],),
        ).fetchone()["expired"]
        if expired:
            conn.execute(
                "UPDATE interaction_action_refs SET status = 'expired' WHERE token = ?",
                (str(token),),
            )
            return "expired", payload
        session_expired = conn.execute(
            "SELECT ? IS NOT NULL AND ? <= CURRENT_TIMESTAMP AS expired",
            (payload["session_expires_at"], payload["session_expires_at"]),
        ).fetchone()["expired"]
        if session_expired:
            conn.execute(
                """
                UPDATE interaction_sessions
                SET status = 'expired', version = version + 1,
                    updated_at = CURRENT_TIMESTAMP
                WHERE session_id = ? AND status IN ('active', 'waiting')
                """,
                (payload["session_id"],),
            )
            conn.execute(
                """
                UPDATE interaction_action_refs SET status = 'revoked'
                WHERE session_id = ? AND status = 'active'
                """,
                (payload["session_id"],),
            )
            return "inactive_session", payload
        if payload["actor_telegram_id"] is None or int(payload["actor_telegram_id"]) != int(actor_telegram_id):
            return "actor_mismatch", payload
        if int(payload["chat_id"]) != int(chat_id) or int(payload["thread_id"]) != max(
            int(thread_id), 0
        ):
            return "context_mismatch", payload
        if payload["message_id"] is None or int(payload["message_id"]) != int(message_id):
            return "message_mismatch", payload
        if payload["session_status"] not in OPEN_INTERACTION_STATUSES:
            return "inactive_session", payload
        if int(payload["session_version"]) != int(payload["current_session_version"]):
            return "stale_version", payload
        if (
            payload["current_message_id"] is None
            or int(payload["current_message_id"]) != int(message_id)
        ):
            return "message_mismatch", payload
        try:
            allowed_actions = json.loads(payload["allowed_actions_json"])
        except (TypeError, json.JSONDecodeError):
            return "action_forbidden", payload
        if (
            not isinstance(allowed_actions, list)
            or payload["action_key"] not in allowed_actions
        ):
            return "action_forbidden", payload
        cursor = conn.execute(
            """
            UPDATE interaction_action_refs
            SET status = 'consumed', consumed_at = CURRENT_TIMESTAMP
            WHERE token = ? AND status = 'active'
            """,
            (str(token),),
        )
        if cursor.rowcount == 0:
            return "stale", payload
    payload["status"] = "consumed"
    return "ready", payload


def expire_interaction_runtime() -> tuple[int, int]:
    """Expire overdue sessions and refs; safe to call repeatedly from startup or jobs."""
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        sessions = conn.execute(
            """
            UPDATE interaction_sessions
            SET status = 'expired', version = version + 1,
                updated_at = CURRENT_TIMESTAMP
            WHERE status IN ('active', 'waiting', 'queued')
              AND expires_at IS NOT NULL AND expires_at <= CURRENT_TIMESTAMP
            """
        ).rowcount
        refs = conn.execute(
            """
            UPDATE interaction_action_refs
            SET status = 'expired'
            WHERE status = 'active' AND expires_at <= CURRENT_TIMESTAMP
            """
        ).rowcount
        conn.execute(
            """
            UPDATE interaction_action_refs
            SET status = 'revoked'
            WHERE status = 'active' AND session_id IN (
                SELECT session_id FROM interaction_sessions
                WHERE status NOT IN ('active', 'waiting')
            )
            """
        )
    with get_db() as conn:
        queued_scopes = [
            str(row["scope_key"])
            for row in conn.execute(
                """
                SELECT DISTINCT scope_key FROM interaction_sessions
                WHERE status = 'queued'
                """
            ).fetchall()
        ]
    for scope_key in queued_scopes:
        activate_next_queued_interaction(scope_key)
    return int(sessions), int(refs)


__all__ = [
    "OPEN_INTERACTION_STATUSES",
    "TERMINAL_INTERACTION_STATUSES",
    "activate_next_queued_interaction",
    "bind_interaction_render",
    "consume_interaction_action_ref",
    "expire_interaction_runtime",
    "find_input_interaction_session",
    "get_interaction_session",
    "list_interactions_without_prompt_job",
    "record_ignored_interaction_message",
    "insert_interaction_action_ref",
    "interaction_replacement_fingerprint",
    "list_scope_interaction_sessions",
    "start_interaction_session_record",
    "update_interaction_session_record",
]
