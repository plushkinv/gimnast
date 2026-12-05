"""Persistence primitives for immutable form definitions and durable submissions."""

from __future__ import annotations

import json
from typing import Any, Callable, Iterable

from .connection import get_db
from .db_events import insert_outbox_event_record
from .errors import ConfigurationChangedError


FORM_STATUSES = frozenset({"draft", "active", "archived"})
FORM_SESSION_STATUSES = frozenset(
    {"active", "queued", "completed", "canceled", "expired", "error"}
)
_REVISION_UPDATE_FIELDS = frozenset(
    {
        "audience",
        "title_json",
        "description_json",
        "completion_text_json",
        "completion_page_key",
        "notify_admins",
    }
)
_FIELD_WRITE_FIELDS = (
    "field_key",
    "field_type",
    "position",
    "label_json",
    "help_text_json",
    "error_text_json",
    "is_required",
    "min_length",
    "max_length",
    "min_value",
    "max_value",
    "options_json",
    "allowed_media_types_json",
    "validation_pattern",
    "allow_back",
    "allow_cancel",
)


def _known_user_id(conn, telegram_id: int | None) -> int | None:
    if telegram_id is None:
        return None
    row = conn.execute(
        "SELECT id FROM users WHERE telegram_id = ?",
        (int(telegram_id),),
    ).fetchone()
    if row is None:
        raise ValueError("form actor must be a known user")
    return int(row["id"])


def _form_select(where: str) -> str:
    return f"""
        SELECT form.*,
               creator.telegram_id AS created_by_telegram_id,
               active.revision_number AS active_revision_number,
               active.audience AS active_audience,
               active.title_json AS active_title_json,
               active.schema_fingerprint AS active_schema_fingerprint,
               (
                   SELECT draft.id FROM form_revisions AS draft
                   WHERE draft.form_id = form.id AND draft.status = 'draft'
                   LIMIT 1
               ) AS draft_revision_id
        FROM forms AS form
        LEFT JOIN users AS creator ON creator.id = form.created_by_user_id
        LEFT JOIN form_revisions AS active ON active.id = form.active_revision_id
        WHERE {where}
    """


def get_form(form_id: int) -> dict[str, Any] | None:
    with get_db() as conn:
        row = conn.execute(_form_select("form.id = ?"), (int(form_id),)).fetchone()
    return dict(row) if row else None


def get_form_by_key(form_key: str) -> dict[str, Any] | None:
    with get_db() as conn:
        row = conn.execute(
            _form_select("form.form_key = ?"),
            (str(form_key),),
        ).fetchone()
    return dict(row) if row else None


def list_forms(
    *,
    status: str = "all",
    audience: str | None = None,
    owner_type: str | None = None,
    offset: int = 0,
    limit: int = 50,
) -> tuple[list[dict[str, Any]], int]:
    normalized_status = str(status or "all").strip().casefold()
    if normalized_status not in FORM_STATUSES | {"all"}:
        raise ValueError("unsupported form status")
    normalized_audience = (
        str(audience).strip().casefold() if audience is not None else None
    )
    if normalized_audience not in {None, "user", "admin", "both"}:
        raise ValueError("unsupported form audience")
    normalized_owner = (
        str(owner_type).strip().casefold() if owner_type is not None else None
    )
    if normalized_owner not in {None, "core", "extension"}:
        raise ValueError("unsupported form owner type")
    conditions: list[str] = []
    params: list[Any] = []
    if normalized_status != "all":
        conditions.append("form.status = ?")
        params.append(normalized_status)
    if normalized_audience is not None:
        conditions.append("active.audience IN (?, 'both')")
        params.append(normalized_audience)
    if normalized_owner is not None:
        conditions.append("form.owner_type = ?")
        params.append(normalized_owner)
    where = " AND ".join(conditions) or "1 = 1"
    safe_offset = max(int(offset), 0)
    safe_limit = min(max(int(limit), 1), 100)
    with get_db() as conn:
        total = conn.execute(
            f"""
            SELECT COUNT(*) AS count
            FROM forms AS form
            LEFT JOIN form_revisions AS active ON active.id = form.active_revision_id
            WHERE {where}
            """,
            params,
        ).fetchone()
        rows = conn.execute(
            f"""
            SELECT form.*,
                   active.revision_number AS active_revision_number,
                   active.audience AS active_audience,
                   active.title_json AS active_title_json,
                   active.schema_fingerprint AS active_schema_fingerprint,
                   (
                       SELECT draft.id FROM form_revisions AS draft
                       WHERE draft.form_id = form.id AND draft.status = 'draft'
                       LIMIT 1
                   ) AS draft_revision_id
            FROM forms AS form
            LEFT JOIN form_revisions AS active ON active.id = form.active_revision_id
            WHERE {where}
            ORDER BY form.updated_at DESC, form.id DESC
            LIMIT ? OFFSET ?
            """,
            (*params, safe_limit, safe_offset),
        ).fetchall()
    return [dict(row) for row in rows], int(total["count"])


def create_form_record(record: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Create one stable form identity and its first draft revision atomically."""
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        creator_id = record.get("created_by_user_id")
        cursor = conn.execute(
            """
            INSERT INTO forms(
                form_key, owner_type, owner_id, is_system, status,
                created_by_user_id
            ) VALUES (?, ?, ?, ?, 'draft', ?)
            """,
            (
                record["form_key"],
                record["owner_type"],
                record["owner_id"],
                int(bool(record.get("is_system"))),
                creator_id,
            ),
        )
        form_id = int(cursor.lastrowid)
        revision_cursor = conn.execute(
            """
            INSERT INTO form_revisions(
                form_id, revision_number, status, audience,
                title_json, description_json, completion_text_json,
                completion_page_key, notify_admins, created_by_user_id
            ) VALUES (?, 1, 'draft', ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                form_id,
                record["audience"],
                record["title_json"],
                record["description_json"],
                record["completion_text_json"],
                record.get("completion_page_key"),
                int(bool(record.get("notify_admins"))),
                creator_id,
            ),
        )
        revision_id = int(revision_cursor.lastrowid)
        form_row = conn.execute(
            "SELECT * FROM forms WHERE id = ?", (form_id,)
        ).fetchone()
        revision_row = conn.execute(
            "SELECT * FROM form_revisions WHERE id = ?", (revision_id,)
        ).fetchone()
    return dict(form_row), dict(revision_row)


def get_form_revision(revision_id: int) -> dict[str, Any] | None:
    with get_db() as conn:
        row = conn.execute(
            """
            SELECT revision.*, form.form_key, form.status AS form_status,
                   form.owner_type, form.owner_id, form.active_revision_id
            FROM form_revisions AS revision
            JOIN forms AS form ON form.id = revision.form_id
            WHERE revision.id = ?
            """,
            (int(revision_id),),
        ).fetchone()
    return dict(row) if row else None


def list_form_revisions(form_id: int) -> list[dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT * FROM form_revisions
            WHERE form_id = ?
            ORDER BY revision_number DESC
            """,
            (int(form_id),),
        ).fetchall()
    return [dict(row) for row in rows]


def get_form_fields(revision_id: int) -> list[dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT * FROM form_fields
            WHERE form_revision_id = ?
            ORDER BY position, id
            """,
            (int(revision_id),),
        ).fetchall()
    return [dict(row) for row in rows]


def get_form_field(field_id: int) -> dict[str, Any] | None:
    with get_db() as conn:
        row = conn.execute(
            """
            SELECT field.*, revision.status AS revision_status,
                   revision.form_id
            FROM form_fields AS field
            JOIN form_revisions AS revision
              ON revision.id = field.form_revision_id
            WHERE field.id = ?
            """,
            (int(field_id),),
        ).fetchone()
    return dict(row) if row else None


def clone_form_revision_record(
    form_id: int,
    *,
    created_by_user_id: int | None,
    source_revision_id: int | None = None,
) -> dict[str, Any]:
    """Clone a pinned revision into the form's single editable draft."""
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        form = conn.execute(
            "SELECT * FROM forms WHERE id = ?", (int(form_id),)
        ).fetchone()
        if form is None:
            raise KeyError("form not found")
        existing = conn.execute(
            "SELECT id FROM form_revisions WHERE form_id = ? AND status = 'draft'",
            (int(form_id),),
        ).fetchone()
        if existing is not None:
            row = conn.execute(
                "SELECT * FROM form_revisions WHERE id = ?", (existing["id"],)
            ).fetchone()
            return dict(row)
        source_id = source_revision_id or form["active_revision_id"]
        if source_id is None:
            raise ValueError("form has no source revision")
        source = conn.execute(
            "SELECT * FROM form_revisions WHERE id = ? AND form_id = ?",
            (int(source_id), int(form_id)),
        ).fetchone()
        if source is None:
            raise KeyError("source form revision not found")
        next_number = int(
            conn.execute(
                "SELECT COALESCE(MAX(revision_number), 0) + 1 AS number "
                "FROM form_revisions WHERE form_id = ?",
                (int(form_id),),
            ).fetchone()["number"]
        )
        creator_id = created_by_user_id
        cursor = conn.execute(
            """
            INSERT INTO form_revisions(
                form_id, revision_number, status, audience,
                title_json, description_json, completion_text_json,
                completion_page_key, notify_admins, created_by_user_id
            ) VALUES (?, ?, 'draft', ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                int(form_id),
                next_number,
                source["audience"],
                source["title_json"],
                source["description_json"],
                source["completion_text_json"],
                source["completion_page_key"],
                int(source["notify_admins"]),
                creator_id,
            ),
        )
        revision_id = int(cursor.lastrowid)
        conn.execute(
            """
            INSERT INTO form_fields(
                form_revision_id, field_key, field_type, position,
                label_json, help_text_json, error_text_json, is_required,
                min_length, max_length, min_value, max_value, options_json,
                allowed_media_types_json, validation_pattern,
                allow_back, allow_cancel
            )
            SELECT ?, field_key, field_type, position,
                   label_json, help_text_json, error_text_json, is_required,
                   min_length, max_length, min_value, max_value, options_json,
                   allowed_media_types_json, validation_pattern,
                   allow_back, allow_cancel
            FROM form_fields
            WHERE form_revision_id = ?
            ORDER BY position, id
            """,
            (revision_id, int(source_id)),
        )
        row = conn.execute(
            "SELECT * FROM form_revisions WHERE id = ?", (revision_id,)
        ).fetchone()
    return dict(row)


def update_form_revision_record(
    revision_id: int,
    updates: dict[str, Any],
) -> dict[str, Any] | None:
    unknown = sorted(set(updates) - _REVISION_UPDATE_FIELDS)
    if unknown:
        raise ValueError(f"unsupported form revision fields: {unknown}")
    if not updates:
        return get_form_revision(revision_id)
    assignments = [f"{field} = ?" for field in updates]
    values = [updates[field] for field in updates]
    with get_db() as conn:
        cursor = conn.execute(
            f"UPDATE form_revisions SET {', '.join(assignments)} "
            "WHERE id = ? AND status = 'draft'",
            (*values, int(revision_id)),
        )
        if cursor.rowcount == 0:
            return None
        row = conn.execute(
            "SELECT * FROM form_revisions WHERE id = ?", (int(revision_id),)
        ).fetchone()
    return dict(row) if row else None


def upsert_form_field_record(
    revision_id: int,
    record: dict[str, Any],
    *,
    field_id: int | None = None,
) -> dict[str, Any]:
    values = [record[field] for field in _FIELD_WRITE_FIELDS]
    with get_db() as conn:
        conn.execute('BEGIN IMMEDIATE')
        revision = conn.execute(
            "SELECT status FROM form_revisions WHERE id = ?",
            (int(revision_id),),
        ).fetchone()
        if revision is None:
            raise KeyError("form revision not found")
        if revision["status"] != "draft":
            raise ValueError("published form revision is immutable")
        if conn.execute('SELECT 1 FROM form_fields WHERE form_revision_id=? AND id<>? '
                        'AND (position=? OR field_key=?)',
                        (revision_id, field_id or 0, record['position'], record['field_key'])).fetchone():
            raise ValueError('form field key or position is already occupied')
        if field_id is None:
            placeholders = ",".join("?" for _ in _FIELD_WRITE_FIELDS)
            cursor = conn.execute(
                f"INSERT INTO form_fields(form_revision_id, {', '.join(_FIELD_WRITE_FIELDS)}) "
                f"VALUES (?, {placeholders})",
                (int(revision_id), *values),
            )
            normalized_id = int(cursor.lastrowid)
        else:
            assignments = ", ".join(f"{field} = ?" for field in _FIELD_WRITE_FIELDS)
            cursor = conn.execute(
                f"UPDATE form_fields SET {assignments}, updated_at = CURRENT_TIMESTAMP "
                "WHERE id = ? AND form_revision_id = ?",
                (*values, int(field_id), int(revision_id)),
            )
            if cursor.rowcount == 0:
                raise KeyError("form field not found")
            normalized_id = int(field_id)
        row = conn.execute(
            "SELECT * FROM form_fields WHERE id = ?", (normalized_id,)
        ).fetchone()
    return dict(row)


def delete_form_field_record(field_id: int) -> bool:
    with get_db() as conn:
        cursor = conn.execute(
            """
            DELETE FROM form_fields
            WHERE id = ? AND form_revision_id IN (
                SELECT id FROM form_revisions WHERE status = 'draft'
            )
            """,
            (int(field_id),),
        )
    return cursor.rowcount > 0


def publish_form_revision_record(
    revision_id: int,
    *,
    schema_fingerprint: str,
    expected_revision: dict[str, Any],
    expected_fields: list[dict[str, Any]],
    cancellation_event_factory: Callable[[dict[str, Any], int], dict[str, Any]],
) -> dict[str, Any]:
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        revision = conn.execute(
            "SELECT * FROM form_revisions WHERE id = ?",
            (int(revision_id),),
        ).fetchone()
        if revision is None:
            raise KeyError("form revision not found")
        if revision["status"] != "draft":
            raise ValueError("only a draft form revision can be published")
        fields = [dict(row) for row in conn.execute(
            "SELECT * FROM form_fields WHERE form_revision_id = ? ORDER BY position, id",
            (int(revision_id),),
        ).fetchall()]
        if any(revision[key] != expected_revision.get(key) for key in revision.keys()) or fields != expected_fields:
            raise ValueError("form draft changed during publication; validate and retry")
        if not fields:
            raise ValueError("form revision must contain at least one field")
        conn.execute(
            """
            UPDATE form_revisions SET status = 'superseded'
            WHERE form_id = ? AND status = 'published'
            """,
            (int(revision["form_id"]),),
        )
        conn.execute(
            """
            UPDATE form_revisions
            SET status = 'published', schema_fingerprint = ?,
                published_at = CURRENT_TIMESTAMP
            WHERE id = ? AND status = 'draft'
            """,
            (str(schema_fingerprint), int(revision_id)),
        )
        conn.execute(
            """
            UPDATE forms
            SET active_revision_id = ?, status = 'active',
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (int(revision_id), int(revision["form_id"])),
        )
        canceled = conn.execute(
            "SELECT * FROM form_sessions WHERE form_id = ? AND form_revision_id != ? AND status IN ('active', 'queued')",
            (int(revision["form_id"]), int(revision_id)),
        ).fetchall()
        conn.execute(
            """
            UPDATE form_sessions SET status = 'canceled', termination_reason = 'configuration_changed',
                version = version + 1, updated_at = CURRENT_TIMESTAMP
            WHERE form_id = ? AND form_revision_id != ? AND status IN ('active', 'queued')
            """, (int(revision["form_id"]), int(revision_id)),
        )
        # Include input acquired immediately before the domain INSERT; publication
        # must not leave an orphan old-revision interaction owning the scope.
        interactions = conn.execute(
            """
            SELECT session_id FROM interaction_sessions WHERE owner_type = 'core'
              AND owner_id = 'core.forms' AND revision IN (
                  SELECT id FROM form_revisions WHERE form_id = ? AND id != ?
              ) AND status IN ('active', 'waiting', 'queued')
            """, (int(revision["form_id"]), int(revision_id)),
        ).fetchall()
        from .db_interactions import cancel_interaction_sessions_in_transaction

        cancel_interaction_sessions_in_transaction(conn, (row["session_id"] for row in interactions))
        for session in canceled:
            from .db_commerce import cancel_order_for_terminal_form_in_transaction

            cancel_order_for_terminal_form_in_transaction(conn, form_session_id=str(session["form_session_id"]))
            insert_outbox_event_record(cancellation_event_factory(dict(session), int(revision_id)), conn=conn)
        row = conn.execute(
            "SELECT * FROM form_revisions WHERE id = ?", (int(revision_id),)
        ).fetchone()
    return dict(row)


def set_form_status(form_id: int, status: str) -> bool:
    normalized = str(status).strip().casefold()
    if normalized not in FORM_STATUSES:
        raise ValueError("unsupported form status")
    with get_db() as conn:
        cursor = conn.execute(
            """
            UPDATE forms SET status = ?, updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (normalized, int(form_id)),
        )
    return cursor.rowcount > 0


def create_form_session_record(record: dict[str, Any]) -> dict[str, Any]:
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        current = conn.execute(
            "SELECT active_revision_id FROM forms WHERE id = ? AND status = 'active'",
            (int(record["form_id"]),),
        ).fetchone()
        if current is None or current["active_revision_id"] != int(record["form_revision_id"]):
            raise ConfigurationChangedError("form configuration changed")
        if record.get("workflow_run_id") is not None:
            parent = conn.execute(
                """SELECT run.run_id FROM workflow_runs AS run JOIN workflows AS definition ON definition.id = run.workflow_id
                   WHERE run.run_id = ? AND run.actor_user_id = ? AND run.workflow_revision_id = definition.active_revision_id
                     AND run.status IN ('queued', 'running', 'awaiting_user', 'awaiting_admin', 'awaiting_external')""",
                (record["workflow_run_id"], int(record["actor_user_id"])),
            ).fetchone()
            if parent is None:
                stale_parent = conn.execute("SELECT last_error_code FROM workflow_runs WHERE run_id = ?", (record["workflow_run_id"],)).fetchone()
                if stale_parent is not None and stale_parent["last_error_code"] == "configuration_changed":
                    raise ConfigurationChangedError("workflow configuration changed")
                raise ValueError("workflow configuration changed or run is terminal")
        existing = conn.execute("SELECT * FROM form_sessions WHERE form_session_id = ?", (record["form_session_id"],)).fetchone()
        if existing is not None:
            if any(existing[key] != record.get(key) for key in ("actor_user_id", "form_id", "order_id", "order_item_id", "workflow_run_id", "workflow_step_key")):
                raise ValueError("form identity belongs to another request")
            return dict(existing)
        if record.get("order_item_id") is not None:
            item = conn.execute("SELECT item.id FROM order_items AS item JOIN orders ON orders.id = item.order_id WHERE item.id = ? AND orders.checkout_status = 'awaiting_form' AND item.form_session_id IS NULL",
                                (record["order_item_id"],)).fetchone()
            if item is None:
                raise ValueError("Order item form is unavailable")
        actor_id = int(record["actor_user_id"])
        conn.execute(
            """
            INSERT INTO form_sessions(
                form_session_id, form_id, form_revision_id,
                interaction_session_id, actor_user_id, chat_id, thread_id,
                started_by, order_id, order_item_id, workflow_run_id, workflow_step_key,
                status, execution_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                record["form_session_id"],
                int(record["form_id"]),
                int(record["form_revision_id"]),
                record.get("interaction_session_id"),
                actor_id,
                record.get("chat_id"),
                max(int(record.get("thread_id") or 0), 0),
                record["started_by"],
                record.get("order_id"),
                record.get("order_item_id"),
                record.get("workflow_run_id"),
                record.get("workflow_step_key"),
                record["status"],
                record["execution_json"],
            ),
        )
        if record.get("order_item_id") is not None:
            conn.execute("UPDATE order_items SET form_session_id = ?, version = version + 1 WHERE id = ?", (record["form_session_id"], record["order_item_id"]))
        row = conn.execute(
            "SELECT * FROM form_sessions WHERE form_session_id = ?",
            (record["form_session_id"],),
        ).fetchone()
    return dict(row)


def _form_session_select(where: str) -> str:
    return f"""
        SELECT session.*, users.telegram_id AS actor_telegram_id,
               form.form_key, form.status AS form_status,
               revision.revision_number, revision.status AS revision_status,
               revision.audience, revision.title_json,
               revision.description_json, revision.completion_text_json,
               revision.completion_page_key, revision.notify_admins,
               interaction.status AS interaction_status,
               interaction.version AS interaction_version,
               interaction.step AS interaction_step,
               interaction.data_json AS interaction_data_json,
               interaction.expected_input_json AS interaction_expected_input_json
        FROM form_sessions AS session
        JOIN users ON users.id = session.actor_user_id
        JOIN forms AS form ON form.id = session.form_id
        JOIN form_revisions AS revision ON revision.id = session.form_revision_id
        LEFT JOIN interaction_sessions AS interaction
          ON interaction.session_id = session.interaction_session_id
        WHERE {where}
    """


def get_form_session(form_session_id: str) -> dict[str, Any] | None:
    with get_db() as conn:
        row = conn.execute(
            _form_session_select("session.form_session_id = ?"),
            (str(form_session_id),),
        ).fetchone()
    return dict(row) if row else None


def bind_form_interaction(form_session_id: str, interaction_session_id: str) -> dict[str, Any]:
    """Bind a transport interaction only to the same account and pinned revision."""
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        domain = conn.execute(
            "SELECT *, expires_at > CURRENT_TIMESTAMP AS not_expired FROM form_sessions WHERE form_session_id = ?",
            (form_session_id,),
        ).fetchone()
        interaction = conn.execute("SELECT * FROM interaction_sessions WHERE session_id = ?", (interaction_session_id,)).fetchone()
        if domain is None or interaction is None or domain["actor_user_id"] != interaction["actor_user_id"] or domain["form_revision_id"] != interaction["revision"]:
            raise ValueError("form interaction contract mismatch")
        if domain["termination_reason"] in {"configuration_changed", "workflow_configuration_changed"}:
            raise ConfigurationChangedError("form configuration changed")
        if domain["interaction_session_id"] not in (None, interaction_session_id):
            raise RuntimeError("form is already bound to another interaction")
        if interaction["status"] not in {"active", "waiting", "queued"}:
            raise ValueError("form interaction is no longer active")
        if not domain["not_expired"]:
            raise ValueError("form session has expired")
        updated = conn.execute("UPDATE form_sessions SET interaction_session_id = ?, chat_id = ?, thread_id = ?, status = ? WHERE form_session_id = ? AND status IN ('active', 'queued')", (interaction_session_id, interaction["chat_id"], interaction["thread_id"], "queued" if interaction["status"] == "queued" else "active", form_session_id))
        if updated.rowcount != 1:
            raise ValueError("form session is no longer active")
        # Domain creation owns the deadline; late transport binding cannot renew it.
        conn.execute("UPDATE interaction_sessions SET expires_at = ? WHERE session_id = ?",
                     (domain["expires_at"], interaction_session_id))
        row = conn.execute(_form_session_select("session.form_session_id = ?"), (form_session_id,)).fetchone()
    return dict(row)


def get_form_session_by_interaction(
    interaction_session_id: str,
) -> dict[str, Any] | None:
    with get_db() as conn:
        row = conn.execute(
            _form_session_select("session.interaction_session_id = ?"),
            (str(interaction_session_id),),
        ).fetchone()
    return dict(row) if row else None


def list_form_sessions(
    *,
    form_id: int | None = None,
    actor_user_id: int | None = None,
    actor_telegram_id: int | None = None,
    order_id: int | None = None,
    statuses: Iterable[str] | None = None,
    offset: int = 0,
    limit: int = 50,
) -> tuple[list[dict[str, Any]], int]:
    normalized_statuses = tuple(
        dict.fromkeys(str(item).strip().casefold() for item in (statuses or ()))
    )
    if any(item not in FORM_SESSION_STATUSES for item in normalized_statuses):
        raise ValueError("unsupported form session status")
    conditions: list[str] = []
    params: list[Any] = []
    if form_id is not None:
        conditions.append("session.form_id = ?")
        params.append(int(form_id))
    if actor_user_id is not None:
        conditions.append("session.actor_user_id = ?")
        params.append(int(actor_user_id))
    if actor_telegram_id is not None:
        conditions.append("users.telegram_id = ?")
        params.append(int(actor_telegram_id))
    if order_id is not None:
        conditions.append("(session.order_id = ? OR session.workflow_run_id IN (SELECT workflow_run_id FROM order_items WHERE order_id = ?))")
        params.extend((int(order_id), int(order_id)))
    if normalized_statuses:
        placeholders = ",".join("?" for _ in normalized_statuses)
        conditions.append(f"session.status IN ({placeholders})")
        params.extend(normalized_statuses)
    where = " AND ".join(conditions) or "1 = 1"
    safe_offset = max(int(offset), 0)
    safe_limit = min(max(int(limit), 1), 100)
    with get_db() as conn:
        total = conn.execute(
            f"""
            SELECT COUNT(*) AS count
            FROM form_sessions AS session
            JOIN users ON users.id = session.actor_user_id
            WHERE {where}
            """,
            params,
        ).fetchone()
        rows = conn.execute(
            f"""
            SELECT session.*, users.telegram_id AS actor_telegram_id,
                   form.form_key, revision.revision_number,
                   revision.title_json
            FROM form_sessions AS session
            JOIN users ON users.id = session.actor_user_id
            JOIN forms AS form ON form.id = session.form_id
            JOIN form_revisions AS revision ON revision.id = session.form_revision_id
            WHERE {where}
            ORDER BY session.updated_at DESC, session.form_session_id DESC
            LIMIT ? OFFSET ?
            """,
            (*params, safe_limit, safe_offset),
        ).fetchall()
    return [dict(row) for row in rows], int(total["count"])


def upsert_form_answer_record(record: dict[str, Any]) -> dict[str, Any]:
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        session = conn.execute(
            """
            SELECT domain.form_revision_id, domain.status, domain.version, domain.interaction_session_id,
                   domain.expires_at > CURRENT_TIMESTAMP AS domain_not_expired,
                   domain.last_answer_interaction_version,
                   interaction.version AS interaction_version,
                   interaction.status AS interaction_status,
                   (interaction.expires_at IS NULL OR interaction.expires_at > CURRENT_TIMESTAMP)
                       AS interaction_not_expired,
                   interaction.current_message_id, interaction.data_json
            FROM form_sessions AS domain
            LEFT JOIN interaction_sessions AS interaction
              ON interaction.session_id = domain.interaction_session_id
            WHERE domain.form_session_id = ?
            """,
            (record["form_session_id"],),
        ).fetchone()
        if session is None:
            raise KeyError("form session not found")
        if session["status"] != "active":
            raise ValueError("form session is not active")
        if not session["domain_not_expired"]:
            raise RuntimeError("form session has expired")
        if session["interaction_session_id"] is not None and not record.get("detach_interaction") and (
            session["interaction_status"] not in {"active", "waiting"}
            or not session["interaction_not_expired"]
            or session["current_message_id"] is None
            or record.get("expected_interaction_version") is None
            or int(session["interaction_version"])
            != int(record["expected_interaction_version"])
        ):
            raise RuntimeError("form interaction changed concurrently")
        field = conn.execute(
            """
            SELECT id, field_key FROM form_fields
            WHERE id = ? AND form_revision_id = ?
            """,
            (int(record["form_field_id"]), int(session["form_revision_id"])),
        ).fetchone()
        if field is None or str(field["field_key"]) != str(record["field_key"]):
            raise ValueError("form field does not belong to the pinned revision")
        if record.get("expected_interaction_version") is not None and session["last_answer_interaction_version"] is not None and int(
            session["last_answer_interaction_version"]
        ) == int(record["expected_interaction_version"]):
            existing = conn.execute(
                """
                SELECT * FROM form_answers
                WHERE form_session_id = ? AND field_key = ? AND form_field_id = ?
                """,
                (
                    record["form_session_id"],
                    str(field["field_key"]),
                    int(field["id"]),
                ),
            ).fetchone()
            if existing is None:
                raise RuntimeError("form interaction version already accepted another answer")
            result = dict(existing)
            result["already_accepted"] = True
            return result
        if int(session["version"]) != int(record["expected_form_version"]):
            existing = conn.execute("SELECT * FROM form_answers WHERE form_session_id = ? AND field_key = ? AND answer_version = ?",
                                    (record["form_session_id"], record["field_key"], record["expected_form_version"])).fetchone()
            if existing is not None and existing["value_json"] == record["value_json"] and existing["answer_kind"] == record["answer_kind"]:
                return {**dict(existing), "already_accepted": True}
            raise RuntimeError("form session changed concurrently")
        if session["interaction_session_id"] is not None and record.get("detach_interaction"):
            from .db_interactions import cancel_interaction_sessions_in_transaction
            cancel_interaction_sessions_in_transaction(conn, [session["interaction_session_id"]])
            conn.execute("UPDATE form_sessions SET interaction_session_id = NULL WHERE form_session_id = ?", (record["form_session_id"],))
        if session["interaction_session_id"] is not None and record.get("input_message_id") is not None:
            data = json.loads(session["data_json"])
            if int(record["input_message_id"]) <= max(int(data.get("last_input_message_id", 0)), int(session["current_message_id"])):
                raise RuntimeError("form input was already consumed")
            data["last_input_message_id"] = int(record["input_message_id"])
            conn.execute("UPDATE interaction_sessions SET data_json = ? WHERE session_id = ?",
                         (json.dumps(data, ensure_ascii=False, separators=(",", ":")), session["interaction_session_id"]))
        conn.execute(
            """
            INSERT INTO form_answers(
                form_session_id, form_revision_id, form_field_id,
                field_key, answer_kind, value_json, answer_version
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(form_session_id, field_key) DO UPDATE SET
                form_field_id = excluded.form_field_id,
                answer_kind = excluded.answer_kind,
                value_json = excluded.value_json,
                answer_version = excluded.answer_version,
                updated_at = CURRENT_TIMESTAMP
            """,
            (
                record["form_session_id"],
                int(session["form_revision_id"]),
                int(field["id"]),
                str(field["field_key"]),
                record["answer_kind"],
                record["value_json"],
                record["expected_form_version"],
            ),
        )
        updated = conn.execute(
            """
            UPDATE form_sessions
            SET version = version + 1,
                last_answer_interaction_version = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE form_session_id = ? AND status = 'active' AND version = ?
            """,
            (
                int(record["expected_interaction_version"]) if record.get("expected_interaction_version") is not None else None,
                record["form_session_id"],
                int(record["expected_form_version"]),
            ),
        )
        if updated.rowcount == 0:
            raise RuntimeError("form answer lost a concurrent update")
        row = conn.execute(
            """
            SELECT * FROM form_answers
            WHERE form_session_id = ? AND field_key = ?
            """,
            (record["form_session_id"], str(field["field_key"])),
        ).fetchone()
        from .db_form_attachments import bind_form_attachment_in_transaction
        bind_form_attachment_in_transaction(conn, record, row["id"])
    return dict(row)


def list_form_answers(form_session_id: str) -> list[dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT answer.*, field.field_type, field.position,
                   field.label_json, field.options_json
            FROM form_answers AS answer
            JOIN form_fields AS field ON field.id = answer.form_field_id
            WHERE answer.form_session_id = ?
            ORDER BY field.position, field.id
            """,
            (str(form_session_id),),
        ).fetchall()
    return [dict(row) for row in rows]


def get_form_answer(answer_id: int) -> dict[str, Any] | None:
    with get_db() as conn:
        row = conn.execute(
            """
            SELECT answer.*, field.field_type, field.label_json,
                   users.telegram_id AS actor_telegram_id
            FROM form_answers AS answer
            JOIN form_fields AS field ON field.id = answer.form_field_id
            JOIN form_sessions AS session
              ON session.form_session_id = answer.form_session_id
            JOIN users ON users.id = session.actor_user_id
            WHERE answer.id = ?
            """,
            (int(answer_id),),
        ).fetchone()
    return dict(row) if row else None


def complete_form_session_record(
    form_session_id: str,
    *,
    expected_version: int,
    completion_event_id: str,
    completion_event_record: dict[str, Any] | None = None,
    detach_interaction: bool = False,
) -> tuple[dict[str, Any], bool]:
    """Complete once and append ``form.completed`` in the same transaction."""
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        current = conn.execute(
            "SELECT *, expires_at > CURRENT_TIMESTAMP AS not_expired FROM form_sessions WHERE form_session_id = ?",
            (str(form_session_id),),
        ).fetchone()
        if current is None:
            raise KeyError("form session not found")
        if current["status"] == "completed":
            result = dict(current)
            result.pop("not_expired")
            return result, False
        if not current["not_expired"]:
            raise RuntimeError("form session has expired")
        if current["interaction_session_id"] is not None and not detach_interaction and conn.execute(
            """SELECT 1 FROM interaction_sessions
               WHERE session_id = ? AND actor_user_id = ? AND status IN ('active', 'waiting')
                 AND current_message_id IS NOT NULL
                 AND (expires_at IS NULL OR expires_at > CURRENT_TIMESTAMP)""",
            (current["interaction_session_id"], current["actor_user_id"]),
        ).fetchone() is None:
            raise RuntimeError("bound form interaction is not active")
        if completion_event_record is None:
            raise ValueError("a durable form completion envelope is required")
        if str(completion_event_record.get("event_id")) != str(completion_event_id):
            raise ValueError("form completion event identity does not match")
        cursor = conn.execute(
            """
            UPDATE form_sessions
            SET status = 'completed', version = version + 1,
                completion_event_id = ?, completed_at = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE form_session_id = ? AND status = 'active' AND version = ?
            """,
            (
                str(completion_event_id),
                str(completion_event_record["occurred_at"]),
                str(form_session_id),
                int(expected_version),
            ),
        )
        if cursor.rowcount == 0:
            raise RuntimeError("form session changed concurrently")
        if current["interaction_session_id"] is not None and detach_interaction:
            from .db_interactions import cancel_interaction_sessions_in_transaction

            cancel_interaction_sessions_in_transaction(conn, [current["interaction_session_id"]])
            conn.execute("UPDATE form_sessions SET interaction_session_id = NULL WHERE form_session_id = ?", (form_session_id,))
        insert_outbox_event_record(completion_event_record, conn=conn)
        row = conn.execute(
            "SELECT * FROM form_sessions WHERE form_session_id = ?",
            (str(form_session_id),),
        ).fetchone()
    return dict(row), True


def set_form_session_status_record(
    form_session_id: str,
    *,
    status: str,
    expected_version: int | None = None,
) -> dict[str, Any] | None:
    normalized = str(status).strip().casefold()
    if normalized not in {"canceled", "expired", "error"}:
        raise ValueError("unsupported terminal form session status")
    conditions = "form_session_id = ? AND status IN ('active', 'queued')"
    params: list[Any] = [str(form_session_id)]
    if expected_version is not None:
        conditions += " AND version = ?"
        params.append(int(expected_version))
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        cursor = conn.execute(
            f"""
            UPDATE form_sessions
            SET status = ?, version = version + 1,
                updated_at = CURRENT_TIMESTAMP
            WHERE {conditions}
            """,
            (normalized, *params),
        )
        from .db_commerce import cancel_order_for_terminal_form_in_transaction

        cancel_order_for_terminal_form_in_transaction(conn, form_session_id=form_session_id)
        if cursor.rowcount == 0:
            return None
        row = conn.execute(
            "SELECT * FROM form_sessions WHERE form_session_id = ?",
            (str(form_session_id),),
        ).fetchone()
    return dict(row) if row else None


def sync_form_session_statuses() -> dict[str, int]:
    """Reconcile terminal state in either direction and release owned input scopes."""
    counts = {
        "activated": 0,
        "completed_interactions": 0,
        "terminated_interactions": 0,
        "canceled": 0,
        "expired": 0,
        "error": 0,
    }
    completed_scopes: list[str] = []
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        counts["expired"] = conn.execute(
            """UPDATE form_sessions SET status = 'expired', version = version + 1,
                      updated_at = CURRENT_TIMESTAMP
               WHERE status IN ('active', 'queued') AND expires_at <= CURRENT_TIMESTAMP""",
        ).rowcount
        completed_scopes = [
            str(row["scope_key"])
            for row in conn.execute(
                """
                SELECT DISTINCT interaction.scope_key
                FROM form_sessions AS form
                JOIN interaction_sessions AS interaction
                  ON interaction.session_id = form.interaction_session_id
                WHERE form.status IN ('completed', 'canceled', 'expired', 'error')
                  AND interaction.status IN ('active', 'waiting', 'queued')
                """
            ).fetchall()
        ]
        counts["completed_interactions"] = int(
            conn.execute(
                """
                UPDATE interaction_sessions
                SET status = 'completed', version = version + 1,
                    expected_input_json = NULL, allowed_actions_json = '[]',
                    updated_at = CURRENT_TIMESTAMP
                WHERE status IN ('active', 'waiting', 'queued')
                  AND session_id IN (
                      SELECT interaction_session_id FROM form_sessions
                      WHERE status = 'completed'
                  )
                """
            ).rowcount
        )
        for terminal in ("canceled", "expired", "error"):
            counts["terminated_interactions"] += int(conn.execute(
                """
                UPDATE interaction_sessions
                SET status = ?, version = version + 1,
                    expected_input_json = NULL, allowed_actions_json = '[]',
                    updated_at = CURRENT_TIMESTAMP
                WHERE status IN ('active', 'waiting', 'queued') AND session_id IN (
                    SELECT interaction_session_id FROM form_sessions WHERE status = ?
                )
                """,
                (terminal, terminal),
            ).rowcount)
        conn.execute(
            """
            UPDATE interaction_action_refs SET status = 'revoked'
            WHERE status = 'active' AND session_id IN (
                SELECT interaction_session_id FROM form_sessions
                WHERE status IN ('completed', 'canceled', 'expired', 'error')
            )
            """
        )
        for terminal in ("canceled", "expired", "error"):
            counts[terminal] += int(
                conn.execute(
                    """
                    UPDATE form_sessions
                    SET status = ?, version = version + 1,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE status IN ('active', 'queued')
                      AND interaction_session_id IN (
                          SELECT session_id FROM interaction_sessions
                          WHERE status = ?
                      )
                    """,
                    (terminal, terminal),
                ).rowcount
            )
        from .db_commerce import cancel_order_for_terminal_form_in_transaction

        for row in conn.execute(
            """SELECT form.form_session_id FROM form_sessions AS form
               JOIN orders ON orders.id = form.order_id
               WHERE form.status IN ('canceled', 'expired', 'error')
                 AND orders.checkout_status = 'awaiting_form'"""
        ).fetchall():
            cancel_order_for_terminal_form_in_transaction(
                conn, form_session_id=str(row["form_session_id"]),
            )
    if completed_scopes:
        from .db_interactions import activate_next_queued_interaction

        for scope_key in completed_scopes:
            activate_next_queued_interaction(scope_key)
    with get_db() as conn:
        counts["activated"] = int(
            conn.execute(
                """
                UPDATE form_sessions SET status = 'active', version = version + 1,
                    updated_at = CURRENT_TIMESTAMP
                WHERE status = 'queued' AND interaction_session_id IN (
                    SELECT session_id FROM interaction_sessions
                    WHERE status IN ('active', 'waiting')
                )
                """
            ).rowcount
        )
    return counts


def archive_custom_forms() -> int:
    """Disable non-system form definitions without deleting revisions or answers."""
    with get_db() as conn:
        cursor = conn.execute(
            """
            UPDATE forms SET status = 'archived', updated_at = CURRENT_TIMESTAMP
            WHERE is_system = 0 AND status != 'archived'
            """
        )
    return int(cursor.rowcount)


__all__ = [
    "bind_form_interaction",
    "FORM_SESSION_STATUSES",
    "FORM_STATUSES",
    "archive_custom_forms",
    "clone_form_revision_record",
    "complete_form_session_record",
    "create_form_record",
    "create_form_session_record",
    "delete_form_field_record",
    "get_form",
    "get_form_answer",
    "get_form_by_key",
    "get_form_field",
    "get_form_fields",
    "get_form_revision",
    "get_form_session",
    "get_form_session_by_interaction",
    "list_form_answers",
    "list_form_revisions",
    "list_form_sessions",
    "list_forms",
    "publish_form_revision_record",
    "set_form_session_status_record",
    "set_form_status",
    "sync_form_session_statuses",
    "update_form_revision_record",
    "upsert_form_answer_record",
    "upsert_form_field_record",
]
