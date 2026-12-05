"""Read-only database projections for private installation inspection."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager, nullcontext
from typing import Any

from .connection import get_db, read_only_database
from .db_extensions import extension_table_prefix, normalize_extension_id


_STOCK_ROUTE_KEYS = ("profile", "help", "support", "show_id")


def _window(offset: int, limit: int) -> tuple[int, int]:
    safe_offset = max(int(offset), 0)
    safe_limit = min(max(int(limit), 1), 50)
    return safe_offset, safe_limit


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    return bool(
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (table_name,),
        ).fetchone()
    )


@read_only_database()
def has_installation_settings() -> bool:
    """Check whether stored build facts can be read, without initializing them."""
    with get_db() as conn:
        return _table_exists(conn, "settings")


@contextmanager
def installation_inspection_database():
    """Prevent file/schema initialization while preserving initialized behavior."""
    with nullcontext() if has_installation_settings() else read_only_database():
        yield


def get_installation_database_health() -> dict[str, Any]:
    """Return schema identity and bounded SQLite integrity diagnostics."""
    with get_db() as conn:
        version_row = (
            conn.execute(
                "SELECT MAX(version) AS version FROM schema_version"
            ).fetchone()
            if _table_exists(conn, "schema_version")
            else None
        )
        table_count = int(
            conn.execute(
                """
                SELECT COUNT(*) AS count
                FROM sqlite_master
                WHERE type='table' AND name NOT LIKE 'sqlite_%'
                """
            ).fetchone()["count"]
        )
        quick_row = conn.execute("PRAGMA quick_check(1)").fetchone()
        foreign_key_rows = conn.execute("PRAGMA foreign_key_check").fetchmany(101)
    return {
        "schema_version": int(version_row["version"] or 0) if version_row else 0,
        "table_count": table_count,
        "quick_check": str(quick_row[0]) if quick_row else "unavailable",
        "foreign_key_issue_count": min(len(foreign_key_rows), 100),
        "foreign_key_issue_count_truncated": len(foreign_key_rows) > 100,
    }


def list_custom_page_inspection(
    *, offset: int = 0, limit: int = 20
) -> tuple[list[dict[str, Any]], int]:
    """List custom page identities without returning stored presentation content."""
    safe_offset, safe_limit = _window(offset, limit)
    where = "page.page_key LIKE 'custom_%' AND page.page_key != 'custom_profile'"
    with get_db() as conn:
        if not _table_exists(conn, "pages"):
            return [], 0
        total = int(
            conn.execute(
                f"SELECT COUNT(*) AS count FROM pages AS page WHERE {where}"
            ).fetchone()["count"]
        )
        if _table_exists(conn, "page_variants"):
            rows = conn.execute(
                f"""
                SELECT page.page_key, page.guard_names, page.hook_names,
                       page.updated_at,
                       COUNT(variant.id) AS variant_count,
                       COALESCE(SUM(CASE WHEN variant.is_enabled=1 THEN 1 ELSE 0 END), 0)
                           AS enabled_variant_count,
                       COALESCE(SUM(CASE WHEN
                           variant.text_custom IS NOT NULL
                           OR variant.image_custom IS NOT NULL
                           OR variant.media_type_custom IS NOT NULL
                           OR variant.buttons_custom IS NOT NULL
                       THEN 1 ELSE 0 END), 0) AS overridden_variant_count
                FROM pages AS page
                LEFT JOIN page_variants AS variant ON variant.page_key=page.page_key
                WHERE {where}
                GROUP BY page.page_key
                ORDER BY page.page_key
                LIMIT ? OFFSET ?
                """,
                (safe_limit, safe_offset),
            ).fetchall()
        else:
            rows = conn.execute(
                f"""
                SELECT page.page_key, page.guard_names, page.hook_names,
                       page.updated_at, 0 AS variant_count,
                       0 AS enabled_variant_count,
                       0 AS overridden_variant_count
                FROM pages AS page
                WHERE {where}
                ORDER BY page.page_key
                LIMIT ? OFFSET ?
                """,
                (safe_limit, safe_offset),
            ).fetchall()
    return [dict(row) for row in rows], total


def list_custom_route_inspection(
    *, offset: int = 0, limit: int = 20
) -> tuple[list[dict[str, Any]], int]:
    """List non-stock route identities without page content."""
    safe_offset, safe_limit = _window(offset, limit)
    placeholders = ",".join("?" for _ in _STOCK_ROUTE_KEYS)
    where = f"route_key NOT IN ({placeholders})"
    with get_db() as conn:
        if not _table_exists(conn, "page_routes"):
            return [], 0
        total = int(
            conn.execute(
                f"SELECT COUNT(*) AS count FROM page_routes WHERE {where}",
                _STOCK_ROUTE_KEYS,
            ).fetchone()["count"]
        )
        rows = conn.execute(
            f"""
            SELECT route_key, page_key, guard_names, hook_names, is_enabled,
                   created_at, updated_at
            FROM page_routes
            WHERE {where}
            ORDER BY route_key
            LIMIT ? OFFSET ?
            """,
            (*_STOCK_ROUTE_KEYS, safe_limit, safe_offset),
        ).fetchall()
    return [dict(row) for row in rows], total


def list_form_definition_inspection(
    *,
    owner_type: str | None = None,
    owner_id: str | None = None,
    offset: int = 0,
    limit: int = 20,
) -> tuple[list[dict[str, Any]], int]:
    """List form definitions and active revision identity, never sessions/answers."""
    safe_offset, safe_limit = _window(offset, limit)
    conditions: list[str] = []
    params: list[Any] = []
    if owner_type is not None:
        normalized_owner = str(owner_type).strip().casefold()
        if normalized_owner not in {"core", "extension"}:
            raise ValueError("form inspection owner_type is invalid")
        conditions.append("form.owner_type=?")
        params.append(normalized_owner)
    if owner_id is not None:
        conditions.append("form.owner_id=?")
        params.append(str(owner_id))
    where = " AND ".join(conditions) or "1=1"
    with get_db() as conn:
        if not (
            _table_exists(conn, "forms")
            and _table_exists(conn, "form_revisions")
        ):
            return [], 0
        total = int(
            conn.execute(
                f"SELECT COUNT(*) AS count FROM forms AS form WHERE {where}",
                params,
            ).fetchone()["count"]
        )
        rows = conn.execute(
            f"""
            SELECT form.id, form.form_key, form.owner_type, form.owner_id,
                   form.is_system, form.status, form.active_revision_id,
                   active.revision_number AS active_revision_number,
                   active.status AS active_revision_status,
                   active.schema_fingerprint AS active_schema_fingerprint,
                   form.created_at, form.updated_at
            FROM forms AS form
            LEFT JOIN form_revisions AS active ON active.id=form.active_revision_id
            WHERE {where}
            ORDER BY form.form_key
            LIMIT ? OFFSET ?
            """,
            (*params, safe_limit, safe_offset),
        ).fetchall()
    return [dict(row) for row in rows], total


def list_workflow_definition_inspection(
    *,
    owner_type: str | None = None,
    owner_id: str | None = None,
    offset: int = 0,
    limit: int = 20,
) -> tuple[list[dict[str, Any]], int]:
    """List workflow definitions and active revision identity, never runs/payloads."""
    safe_offset, safe_limit = _window(offset, limit)
    conditions: list[str] = []
    params: list[Any] = []
    if owner_type is not None:
        normalized_owner = str(owner_type).strip().casefold()
        if normalized_owner not in {"core", "extension"}:
            raise ValueError("workflow inspection owner_type is invalid")
        conditions.append("workflow.owner_type=?")
        params.append(normalized_owner)
    if owner_id is not None:
        conditions.append("workflow.owner_id=?")
        params.append(str(owner_id))
    where = " AND ".join(conditions) or "1=1"
    with get_db() as conn:
        if not (
            _table_exists(conn, "workflows")
            and _table_exists(conn, "workflow_revisions")
        ):
            return [], 0
        total = int(
            conn.execute(
                f"SELECT COUNT(*) AS count FROM workflows AS workflow WHERE {where}",
                params,
            ).fetchone()["count"]
        )
        rows = conn.execute(
            f"""
            SELECT workflow.id, workflow.workflow_key, workflow.owner_type,
                   workflow.owner_id, workflow.is_system, workflow.status,
                   workflow.active_revision_id,
                   active.revision_number AS active_revision_number,
                   active.status AS active_revision_status,
                   active.schema_fingerprint AS active_schema_fingerprint,
                   workflow.created_at, workflow.updated_at
            FROM workflows AS workflow
            LEFT JOIN workflow_revisions AS active
              ON active.id=workflow.active_revision_id
            WHERE {where}
            ORDER BY workflow.workflow_key
            LIMIT ? OFFSET ?
            """,
            (*params, safe_limit, safe_offset),
        ).fetchall()
    return [dict(row) for row in rows], total


def get_extension_persistence_inspection(extension_id: str) -> dict[str, Any]:
    """Return names and masked configuration state for one extension namespace."""
    ext_id = normalize_extension_id(extension_id)
    prefix = extension_table_prefix(ext_id)
    with get_db() as conn:
        schema_row = (
            conn.execute(
                "SELECT version, updated_at FROM extension_schema_versions "
                "WHERE extension_id=?",
                (ext_id,),
            ).fetchone()
            if _table_exists(conn, "extension_schema_versions")
            else None
        )
        table_count = int(
            conn.execute(
                """
                SELECT COUNT(*) AS count FROM sqlite_master
                WHERE type='table' AND substr(name, 1, length(?))=?
                """,
                (prefix, prefix),
            ).fetchone()["count"]
        )
        setting_rows = (
            conn.execute(
                """
                SELECT key FROM extension_storage
                WHERE extension_id=? AND substr(key, 1, 9)='settings.'
                ORDER BY key
                """,
                (ext_id,),
            ).fetchall()
            if _table_exists(conn, "extension_storage")
            else []
        )
        secret_rows = (
            conn.execute(
                "SELECT key FROM extension_secrets WHERE extension_id=? ORDER BY key",
                (ext_id,),
            ).fetchall()
            if _table_exists(conn, "extension_secrets")
            else []
        )
    return {
        "schema_version": int(schema_row["version"]) if schema_row else 0,
        "schema_updated_at": schema_row["updated_at"] if schema_row else None,
        "table_count": table_count,
        "configured_setting_names": [
            str(row["key"])[len("settings.") :] for row in setting_rows
        ],
        "configured_secret_names": [str(row["key"]) for row in secret_rows],
    }


def list_extension_table_inspection(
    extension_id: str, *, offset: int = 0, limit: int = 20
) -> tuple[list[dict[str, Any]], int]:
    """List extension-owned physical table names without schema SQL or row data."""
    ext_id = normalize_extension_id(extension_id)
    safe_offset, safe_limit = _window(offset, limit)
    prefix = extension_table_prefix(ext_id)
    with get_db() as conn:
        total = int(
            conn.execute(
                """
                SELECT COUNT(*) AS count FROM sqlite_master
                WHERE type='table' AND substr(name, 1, length(?))=?
                """,
                (prefix, prefix),
            ).fetchone()["count"]
        )
        rows = conn.execute(
            """
            SELECT name FROM sqlite_master
            WHERE type='table' AND substr(name, 1, length(?))=?
            ORDER BY name LIMIT ? OFFSET ?
            """,
            (prefix, prefix, safe_limit, safe_offset),
        ).fetchall()
    return [{"name": str(row["name"])} for row in rows], total


def describe_extension_tables(extension_id: str) -> list[dict[str, Any]]:
    """Read only declared schema/ownership, never rows or raw schema SQL."""
    tables, total = list_extension_table_inspection(extension_id, limit=50)
    if total > 100:
        raise ValueError('application entity inspection exceeds limit')
    if total > 50:
        tables.extend(list_extension_table_inspection(extension_id, offset=50, limit=50)[0])
    with get_db() as conn:
        for table in tables:
            name = table['name'].replace('"', '""')
            table['columns'] = [{key: row[key] for key in ('name', 'type', 'notnull', 'pk')}
                                for row in conn.execute(f'PRAGMA table_info("{name}")')]
            table['relations'] = [{key: row[key] for key in ('table', 'from', 'to', 'on_delete')}
                                  for row in conn.execute(f'PRAGMA foreign_key_list("{name}")')]
            table['indexes'] = []
            for index in conn.execute(f'PRAGMA index_list("{name}")'):
                safe = str(index['name']).replace('"', '""')
                table['indexes'].append({'unique': bool(index['unique']), 'columns':
                    [row['name'] for row in conn.execute(f'PRAGMA index_info("{safe}")')]})
            owner = conn.execute('SELECT owner_field FROM extension_account_owners WHERE table_name=?', (table['name'],)).fetchone()
            table['account_field'] = owner['owner_field'] if owner else None
    return tables


__all__ = [
    'describe_extension_tables',
    "get_extension_persistence_inspection",
    "get_installation_database_health",
    "has_installation_settings",
    "installation_inspection_database",
    "list_custom_page_inspection",
    "list_custom_route_inspection",
    "list_extension_table_inspection",
    "list_form_definition_inspection",
    "list_workflow_definition_inspection",
]
