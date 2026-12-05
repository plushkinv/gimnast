"""Persistence for installation roles, permissions, and scoped grants."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterable
from contextlib import nullcontext
from typing import Any

from .connection import get_db
from .identity_catalog import BUILTIN_ROLE_KEYS, CORE_PERMISSION_KEYS
from .db_extensions import normalize_extension_id


_KEY_RE = re.compile(r"^[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+$")
_OWNER_RESOURCE_PERMISSIONS = frozenset(
    {"core.resources.view", "core.resources.manage", "core.telegram.read"}
)


def normalize_permission_key(value: Any) -> str:
    key = str(value or "").strip().casefold()
    if len(key) > 96 or not _KEY_RE.fullmatch(key):
        raise ValueError("permission key must be a dotted lowercase identifier")
    return key


def normalize_role_key(value: Any) -> str:
    key = str(value or "").strip().casefold()
    if len(key) > 48 or not re.fullmatch(r"[a-z][a-z0-9_]*", key):
        raise ValueError("role key must be a lowercase identifier")
    return key


def normalize_scope_key(value: Any) -> str:
    scope = str(value or "").strip().casefold()
    if not scope:
        return ""
    if len(scope) > 96 or not _KEY_RE.fullmatch(scope):
        raise ValueError("scope key must be empty or a dotted lowercase identifier")
    return scope


def is_authorization_initialized() -> bool:
    """Report whether the installation's one-time owner bootstrap committed."""
    with get_db() as conn:
        completed = conn.execute(
            "SELECT value FROM settings WHERE key = 'identity_bootstrap_completed'"
        ).fetchone()
    return bool(completed and str(completed["value"]) == "1")


def bootstrap_owner_roles(account_ids: Iterable[int]) -> bool:
    """Assign existing internal accounts as installation owners exactly once."""
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        completed = conn.execute(
            "SELECT value FROM settings WHERE key = 'identity_bootstrap_completed'"
        ).fetchone()
        if completed and str(completed["value"]) == "1":
            return False
        candidates = tuple(account_ids)
        if not candidates or any(type(item) is not int or item <= 0 for item in candidates):
            raise ValueError("owner bootstrap requires positive internal account IDs")
        normalized = sorted(set(candidates))
        owner = conn.execute(
            "SELECT id FROM roles WHERE role_key = 'owner'"
        ).fetchone()
        user_role = conn.execute(
            "SELECT id FROM roles WHERE role_key = 'user'"
        ).fetchone()
        if not owner or not user_role:
            raise RuntimeError("built-in identity catalog is not initialized")

        for user_id in normalized:
            user = conn.execute(
                "SELECT id FROM users WHERE id = ?",
                (user_id,),
            ).fetchone()
            if user is None:
                raise KeyError("unknown bootstrap account")
            conn.execute(
                "INSERT OR IGNORE INTO user_roles(user_id, role_id) VALUES (?, ?)",
                (int(user["id"]), int(user_role["id"])),
            )
            conn.execute(
                "INSERT OR IGNORE INTO user_roles(user_id, role_id) VALUES (?, ?)",
                (int(user["id"]), int(owner["id"])),
            )

        conn.execute(
            """
            INSERT INTO settings(key, value)
            VALUES ('identity_bootstrap_completed', '1')
            ON CONFLICT(key) DO UPDATE SET value = '1'
            """
        )
    return True


def list_roles() -> list[dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT roles.*, COUNT(role_permissions.permission_id) AS permission_count
            FROM roles
            LEFT JOIN role_permissions ON role_permissions.role_id = roles.id
            GROUP BY roles.id
            ORDER BY CASE roles.role_key
                WHEN 'owner' THEN 0 WHEN 'admin' THEN 1 WHEN 'operator' THEN 2
                WHEN 'support' THEN 3 WHEN 'user' THEN 4 ELSE 5 END,
                roles.role_key
            """
        ).fetchall()
    return [dict(row) for row in rows]


def list_permissions() -> list[dict[str, Any]]:
    """Return the registered public permission definitions, including extensions."""
    with get_db() as conn:
        rows = conn.execute(
            "SELECT permission_key, description, is_system FROM permissions ORDER BY permission_key"
        ).fetchall()
    return [dict(row) for row in rows]


def get_role(role_key: str) -> dict[str, Any] | None:
    normalized = normalize_role_key(role_key)
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM roles WHERE role_key = ?",
            (normalized,),
        ).fetchone()
    return dict(row) if row else None


def _role_permission_keys(conn, role_id: int) -> tuple[str, ...]:
    rows = conn.execute(
        "SELECT permission_key FROM permissions JOIN role_permissions "
        "ON role_permissions.permission_id = permissions.id "
        "WHERE role_permissions.role_id = ? ORDER BY permission_key", (role_id,),
    ).fetchall()
    return tuple(str(row["permission_key"]) for row in rows)


def get_role_permission_keys(role_key: str) -> tuple[str, ...]:
    with get_db() as conn:
        role = conn.execute("SELECT id FROM roles WHERE role_key = ?", (normalize_role_key(role_key),)).fetchone()
        if role is None:
            raise ValueError("unknown role")
        return _role_permission_keys(conn, int(role["id"]))


def save_custom_role_record(
    *, role_key: str, display_name: str, description: str,
    permission_keys: list[str], allow_owner_permission: bool,
) -> dict[str, Any]:
    """Replace a custom grant set atomically; the allowance is core-owned authority."""
    key = normalize_role_key(role_key)
    if key in BUILTIN_ROLE_KEYS:
        raise ValueError("built-in roles cannot be changed")
    permissions = tuple(sorted({normalize_permission_key(item) for item in permission_keys}))
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        role = conn.execute("SELECT * FROM roles WHERE role_key = ?", (key,)).fetchone()
        if role is not None and bool(role["is_system"]):
            raise ValueError("system roles cannot be changed")
        known = {row["permission_key"]: int(row["id"]) for row in conn.execute("SELECT id, permission_key FROM permissions")}
        if any(key not in known for key in permissions):
            raise ValueError("unknown permission")
        current = _role_permission_keys(conn, int(role["id"])) if role else ()
        if "core.roles.assign_owner" in set(current) | set(permissions) and not allow_owner_permission:
            raise PermissionError("core.roles.assign_owner")
        if role is None:
            cursor = conn.execute(
                "INSERT INTO roles(role_key, display_name, description, is_system) VALUES (?, ?, ?, 0)",
                (key, display_name, description),
            )
            role_id = int(cursor.lastrowid)
        else:
            role_id = int(role["id"])
            if role["display_name"] != display_name or role["description"] != description or current != permissions:
                conn.execute(
                    "UPDATE roles SET display_name = ?, description = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (display_name, description, role_id),
                )
        for permission in set(current) - set(permissions):
            conn.execute("DELETE FROM role_permissions WHERE role_id = ? AND permission_id = ?", (role_id, known[permission]))
        for permission in set(permissions) - set(current):
            conn.execute("INSERT INTO role_permissions(role_id, permission_id) VALUES (?, ?)", (role_id, known[permission]))
        result = dict(conn.execute("SELECT * FROM roles WHERE id = ?", (role_id,)).fetchone())
        result["permission_keys"] = permissions
    return result


def set_custom_role_assignment_record(
    *, actor_id: int, target_actor_id: int, role_key: str,
    assigned: bool, allow_owner_permission: bool,
) -> bool:
    """Check the current custom grant set while binding or unbinding an account."""
    key = normalize_role_key(role_key)
    if key in BUILTIN_ROLE_KEYS:
        raise ValueError("a custom role is required")
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        role = conn.execute("SELECT id, is_system FROM roles WHERE role_key = ?", (key,)).fetchone()
        if role is None or bool(role["is_system"]):
            raise ValueError("unknown custom role")
        for account_id in (actor_id, target_actor_id):
            if conn.execute("SELECT 1 FROM users WHERE id = ? AND merged_into_user_id IS NULL", (account_id,)).fetchone() is None:
                raise ValueError("unknown account")
        role_id = int(role["id"])
        if "core.roles.assign_owner" in _role_permission_keys(conn, role_id) and not allow_owner_permission:
            raise PermissionError("core.roles.assign_owner")
        if assigned:
            cursor = conn.execute(
                "INSERT OR IGNORE INTO user_roles(user_id, role_id, assigned_by_user_id) VALUES (?, ?, ?)",
                (target_actor_id, role_id, actor_id),
            )
        else:
            cursor = conn.execute("DELETE FROM user_roles WHERE user_id = ? AND role_id = ?", (target_actor_id, role_id))
        return cursor.rowcount > 0


def get_user_roles(user_id: int) -> list[dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT roles.role_key, roles.display_name, roles.description, roles.is_system,
                   user_roles.created_at, assigner.id AS assigned_by_user_id
            FROM users
            JOIN user_roles ON user_roles.user_id = users.id
            JOIN roles ON roles.id = user_roles.role_id
            LEFT JOIN users AS assigner ON assigner.id = user_roles.assigned_by_user_id
            WHERE users.id = ?
            ORDER BY CASE roles.role_key
                WHEN 'owner' THEN 0 WHEN 'admin' THEN 1 WHEN 'operator' THEN 2
                WHEN 'support' THEN 3 WHEN 'user' THEN 4 ELSE 5 END,
                roles.role_key
            """,
            (int(user_id),),
        ).fetchall()
    return [dict(row) for row in rows]


def user_has_role(user_id: int, role_key: str) -> bool:
    normalized = normalize_role_key(role_key)
    with get_db() as conn:
        row = conn.execute(
            """
            SELECT 1
            FROM users
            JOIN user_roles ON user_roles.user_id = users.id
            JOIN roles ON roles.id = user_roles.role_id
            WHERE users.id = ? AND roles.role_key = ?
            """,
            (int(user_id), normalized),
        ).fetchone()
    return row is not None


def count_role_members(role_key: str) -> int:
    normalized = normalize_role_key(role_key)
    with get_db() as conn:
        row = conn.execute(
            """
            SELECT COUNT(*) AS count
            FROM user_roles
            JOIN roles ON roles.id = user_roles.role_id
            WHERE roles.role_key = ?
            """,
            (normalized,),
        ).fetchone()
    return int(row["count"])


def assign_user_role(
    user_id: int,
    role_key: str,
    *,
    assigned_by_user_id: int | None = None,
) -> bool:
    normalized = normalize_role_key(role_key)
    if normalized not in BUILTIN_ROLE_KEYS:
        raise ValueError("unknown built-in role")
    with get_db() as conn:
        target = conn.execute(
            "SELECT id FROM users WHERE id = ? AND merged_into_user_id IS NULL",
            (int(user_id),),
        ).fetchone()
        role = conn.execute(
            "SELECT id FROM roles WHERE role_key = ?",
            (normalized,),
        ).fetchone()
        if not target or not role:
            return False
        assigner_id = None
        if assigned_by_user_id is not None:
            assigner = conn.execute(
                "SELECT id FROM users WHERE id = ?",
                (int(assigned_by_user_id),),
            ).fetchone()
            if not assigner:
                return False
            assigner_id = int(assigner["id"])
        cursor = conn.execute(
            """
            INSERT OR IGNORE INTO user_roles(user_id, role_id, assigned_by_user_id)
            VALUES (?, ?, ?)
            """,
            (int(target["id"]), int(role["id"]), assigner_id),
        )
    return cursor.rowcount > 0


def revoke_user_role(user_id: int, role_key: str) -> bool:
    normalized = normalize_role_key(role_key)
    if normalized == "user":
        raise ValueError("the ordinary user role is mandatory")
    with get_db() as conn:
        cursor = conn.execute(
            """
            DELETE FROM user_roles
            WHERE user_id = (SELECT id FROM users WHERE id = ?)
              AND role_id = (SELECT id FROM roles WHERE role_key = ?)
            """,
            (int(user_id), normalized),
        )
    return cursor.rowcount > 0


def has_permission(
    user_id: int,
    permission_key: str,
    *,
    resource_id: int | None = None,
    scope_key: str = "",
    conn: sqlite3.Connection | None = None,
) -> bool:
    permission = normalize_permission_key(permission_key)
    scope = normalize_scope_key(scope_key)
    with (get_db() if conn is None else nullcontext(conn)) as conn:
        user = conn.execute(
            "SELECT id FROM users WHERE id = ? AND merged_into_user_id IS NULL",
            (int(user_id),),
        ).fetchone()
        if not user:
            return False
        user_id = int(user["id"])

        global_grant = conn.execute(
            """
            SELECT 1
            FROM user_roles
            JOIN role_permissions ON role_permissions.role_id = user_roles.role_id
            JOIN permissions ON permissions.id = role_permissions.permission_id
            WHERE user_roles.user_id = ? AND permissions.permission_key = ?
            LIMIT 1
            """,
            (user_id, permission),
        ).fetchone()
        if global_grant:
            return True
        if resource_id is None:
            return False

        resource = conn.execute(
            """
            SELECT owner_user_id, status
            FROM managed_telegram_resources
            WHERE id = ?
            """,
            (int(resource_id),),
        ).fetchone()
        if not resource or resource["status"] != "active":
            return False
        if int(resource["owner_user_id"]) == user_id and permission in _OWNER_RESOURCE_PERMISSIONS:
            return True

        scoped_grant = conn.execute(
            """
            SELECT 1
            FROM resource_permissions AS grants
            JOIN permissions ON permissions.id = grants.permission_id
            WHERE grants.resource_id = ?
              AND permissions.permission_key = ?
              AND (grants.scope_key = '' OR grants.scope_key = ?)
              AND (
                  grants.principal_user_id = ?
                  OR grants.principal_role_id IN (
                      SELECT role_id FROM user_roles WHERE user_id = ?
                  )
              )
            LIMIT 1
            """,
            (int(resource_id), permission, scope, user_id, user_id),
        ).fetchone()
    return scoped_grant is not None


def get_effective_permissions(
    user_id: int,
    *,
    resource_id: int | None = None,
    scope_key: str = "",
) -> tuple[str, ...]:
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT DISTINCT permissions.permission_key
            FROM users
            JOIN user_roles ON user_roles.user_id = users.id
            JOIN role_permissions ON role_permissions.role_id = user_roles.role_id
            JOIN permissions ON permissions.id = role_permissions.permission_id
            WHERE users.id = ? AND users.merged_into_user_id IS NULL
            """,
            (int(user_id),),
        ).fetchall()
        available = {str(row["permission_key"]) for row in rows}

    if resource_id is not None:
        candidates = set(CORE_PERMISSION_KEYS)
        with get_db() as conn:
            candidates.update(
                str(row["permission_key"])
                for row in conn.execute(
                    """
                    SELECT DISTINCT permissions.permission_key
                    FROM resource_permissions
                    JOIN permissions ON permissions.id = resource_permissions.permission_id
                    WHERE resource_permissions.resource_id = ?
                    """,
                    (int(resource_id),),
                ).fetchall()
            )
        available.update(
            permission
            for permission in candidates
            if has_permission(
                user_id,
                permission,
                resource_id=resource_id,
                scope_key=scope_key,
            )
        )
    return tuple(sorted(available))


def list_users_with_permission(permission_key: str) -> list[int]:
    permission = normalize_permission_key(permission_key)
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT DISTINCT users.id AS user_id
            FROM users
            JOIN user_roles ON user_roles.user_id = users.id
            JOIN role_permissions ON role_permissions.role_id = user_roles.role_id
            JOIN permissions ON permissions.id = role_permissions.permission_id
            WHERE permissions.permission_key = ? AND users.is_banned = 0
            ORDER BY users.id
            """,
            (permission,),
        ).fetchall()
    return [int(row["user_id"]) for row in rows]


def grant_resource_permission(
    resource_id: int,
    permission_key: str,
    *,
    principal_user_id: int | None = None,
    principal_role_key: str | None = None,
    scope_key: str = "",
    granted_by_user_id: int | None = None,
) -> bool:
    if (principal_user_id is None) == (principal_role_key is None):
        raise ValueError("exactly one resource permission principal is required")
    permission = normalize_permission_key(permission_key)
    scope = normalize_scope_key(scope_key)
    with get_db() as conn:
        permission_row = conn.execute(
            "SELECT id FROM permissions WHERE permission_key = ?",
            (permission,),
        ).fetchone()
        resource = conn.execute(
            "SELECT id FROM managed_telegram_resources WHERE id = ?",
            (int(resource_id),),
        ).fetchone()
        if not permission_row or not resource:
            return False

        user_id = None
        role_id = None
        if principal_user_id is not None:
            row = conn.execute(
                "SELECT id FROM users WHERE id = ?",
                (int(principal_user_id),),
            ).fetchone()
            if not row:
                return False
            user_id = int(row["id"])
        else:
            role = conn.execute(
                "SELECT id FROM roles WHERE role_key = ?",
                (normalize_role_key(principal_role_key),),
            ).fetchone()
            if not role:
                return False
            role_id = int(role["id"])

        grantor_id = None
        if granted_by_user_id is not None:
            grantor = conn.execute(
                "SELECT id FROM users WHERE id = ?",
                (int(granted_by_user_id),),
            ).fetchone()
            if not grantor:
                return False
            grantor_id = int(grantor["id"])

        cursor = conn.execute(
            """
            INSERT OR IGNORE INTO resource_permissions(
                resource_id, permission_id, principal_user_id, principal_role_id,
                scope_key, granted_by_user_id
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                int(resource_id),
                int(permission_row["id"]),
                user_id,
                role_id,
                scope,
                grantor_id,
            ),
        )
    return cursor.rowcount > 0


def revoke_resource_permission(
    resource_id: int,
    permission_key: str,
    *,
    principal_user_id: int | None = None,
    principal_role_key: str | None = None,
    scope_key: str = "",
) -> bool:
    if (principal_user_id is None) == (principal_role_key is None):
        raise ValueError("exactly one resource permission principal is required")
    permission = normalize_permission_key(permission_key)
    scope = normalize_scope_key(scope_key)
    with get_db() as conn:
        if principal_user_id is not None:
            cursor = conn.execute(
                """
                DELETE FROM resource_permissions
                WHERE resource_id = ? AND scope_key = ?
                  AND permission_id = (
                      SELECT id FROM permissions WHERE permission_key = ?
                  )
                  AND principal_user_id = (
                      SELECT id FROM users WHERE id = ?
                  )
                """,
                (int(resource_id), scope, permission, int(principal_user_id)),
            )
        else:
            cursor = conn.execute(
                """
                DELETE FROM resource_permissions
                WHERE resource_id = ? AND scope_key = ?
                  AND permission_id = (
                      SELECT id FROM permissions WHERE permission_key = ?
                  )
                  AND principal_role_id = (
                      SELECT id FROM roles WHERE role_key = ?
                  )
                """,
                (int(resource_id), scope, permission, normalize_role_key(principal_role_key)),
            )
    return cursor.rowcount > 0


def list_resource_permissions(resource_id: int) -> list[dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT grants.id, grants.resource_id, permissions.permission_key,
                   users.id AS principal_user_id,
                   roles.role_key AS principal_role_key,
                   grants.scope_key, grantor.id AS granted_by_user_id,
                   grants.created_at
            FROM resource_permissions AS grants
            JOIN permissions ON permissions.id = grants.permission_id
            LEFT JOIN users ON users.id = grants.principal_user_id
            LEFT JOIN roles ON roles.id = grants.principal_role_id
            LEFT JOIN users AS grantor ON grantor.id = grants.granted_by_user_id
            WHERE grants.resource_id = ?
            ORDER BY permissions.permission_key, grants.scope_key, grants.id
            """,
            (int(resource_id),),
        ).fetchall()
    return [dict(row) for row in rows]


def sync_extension_permissions(
    extension_id: str,
    definitions: Iterable[dict[str, str]],
) -> tuple[str, ...]:
    """Persist one extension's namespaced permissions and owner/admin grants."""
    ext_id = normalize_extension_id(extension_id)
    prefix = f"{ext_id}."
    normalized: dict[str, str] = {}
    for definition in definitions:
        if not isinstance(definition, dict):
            raise TypeError("extension permission definition must be an object")
        raw_key = str(definition.get("key") or "").strip().casefold()
        key = raw_key if raw_key.startswith(prefix) else f"{prefix}{raw_key}"
        key = normalize_permission_key(key)
        if not key.startswith(prefix):
            raise ValueError("extension permission must use its own namespace")
        description = str(definition.get("description") or "").strip()
        if not description or len(description) > 500:
            raise ValueError("extension permission description is invalid")
        normalized[key] = description

    with get_db() as conn:
        existing = {
            str(row["permission_key"])
            for row in conn.execute(
                "SELECT permission_key FROM permissions "
                "WHERE permission_key LIKE ? ESCAPE '\\'",
                (prefix.replace("_", r"\_") + "%",),
            ).fetchall()
        }
        for key, description in sorted(normalized.items()):
            conn.execute(
                """
                INSERT INTO permissions(permission_key, description, is_system)
                VALUES (?, ?, 0)
                ON CONFLICT(permission_key) DO UPDATE SET
                    description = excluded.description,
                    is_system = 0,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (key, description),
            )
            conn.execute(
                """
                INSERT OR IGNORE INTO role_permissions(role_id, permission_id)
                SELECT roles.id, permissions.id
                FROM roles, permissions
                WHERE roles.role_key IN ('owner', 'admin')
                  AND permissions.permission_key = ?
                """,
                (key,),
            )
        obsolete = existing - set(normalized)
        if obsolete:
            placeholders = ", ".join("?" for _ in obsolete)
            conn.execute(
                f"DELETE FROM permissions WHERE permission_key IN ({placeholders})",
                tuple(sorted(obsolete)),
            )
    return tuple(sorted(normalized))


def list_extension_permissions(extension_id: str) -> list[dict[str, Any]]:
    ext_id = normalize_extension_id(extension_id)
    prefix = f"{ext_id}."
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT permission_key, description, is_system, created_at, updated_at
            FROM permissions
            WHERE permission_key LIKE ? ESCAPE '\\'
            ORDER BY permission_key
            """,
            (prefix.replace("_", r"\_") + "%",),
        ).fetchall()
    return [dict(row) for row in rows]


__all__ = [
    "assign_user_role",
    "bootstrap_owner_roles",
    "count_role_members",
    "get_effective_permissions",
    "get_role",
    "get_role_permission_keys",
    "get_user_roles",
    "grant_resource_permission",
    "has_permission",
    "is_authorization_initialized",
    "list_roles",
    "list_permissions",
    "list_resource_permissions",
    "list_extension_permissions",
    "list_users_with_permission",
    "normalize_permission_key",
    "normalize_role_key",
    "normalize_scope_key",
    "revoke_user_role",
    "revoke_resource_permission",
    "save_custom_role_record",
    "set_custom_role_assignment_record",
    "sync_extension_permissions",
    "user_has_role",
]
