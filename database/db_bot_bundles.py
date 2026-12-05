"""Prepare a copied database for a deliberately authored bot bundle."""
from __future__ import annotations

import json
from contextlib import closing
from pathlib import Path
import sqlite3

from .connection import get_db


_LOCAL_SETTINGS = "key GLOB 'yadreno_admin_*' OR key GLOB 'web_verification_*' OR (key GLOB 'payment_provider.*' AND key NOT LIKE '%.enabled')"
_MEDIA_COLUMNS = (
    ("page_variants", "image_default", "media_type_default"),
    ("page_variants", "image_custom", "media_type_custom"),
    ("product_groups", "media_file_id", "media_type"),
    ("products", "media_file_id", "media_type"),
)


def _media_rows(conn):
    # Table and column names are code-owned; the bundle never supplies SQL paths.
    for table, column, type_column in _MEDIA_COLUMNS:
        for row_id, value, kind in conn.execute(
            f"SELECT id,{column},{type_column} FROM {table} WHERE {column} IS NOT NULL AND {column}<>'' ORDER BY id"
        ):
            yield table, "id", row_id, column, None, value, kind or "photo"
    for table, key_column, column, predicate in (
        ("settings", "key", "value", "key='broadcast_message'"),
        ("broadcast_drafts", "draft_id", "content_json", "1=1"),
    ):
        for row_id, raw in conn.execute(f"SELECT {key_column},{column} FROM {table} WHERE {predicate}"):
            data = json.loads(raw) if raw else {}
            if isinstance(data, dict) and data.get("photo_file_id"):
                yield table, key_column, row_id, column, data, data["photo_file_id"], "photo"


def bundle_media_references(path: Path) -> list[tuple[str, str]]:
    """Return distinct authored Core media, including inactive page variants."""
    with closing(sqlite3.connect(path)) as conn:
        return sorted({(row[-2], row[-1]) for row in _media_rows(conn)
                       if not str(row[-2]).startswith('app-file:')})


def validate_bundle_database(path: Path) -> None:
    from .migrations import LATEST_VERSION, _schema_state

    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        try:
            version = _schema_state(conn)
        except (RuntimeError, sqlite3.Error) as exc:
            raise ValueError("bundle_schema_incompatible") from exc
        if version != LATEST_VERSION:
            raise ValueError("bundle_schema_incompatible")


def replace_bundle_media(path: Path, replacements: dict[tuple[str, str], str]) -> None:
    """Rebind known fields only, never arbitrary extension JSON or history."""
    with closing(sqlite3.connect(path)) as conn, conn:
        for table, key_column, row_id, column, data, reference, kind in list(_media_rows(conn)):
            # Common files travel with the database and retain their server ID.
            if reference.startswith('app-file:'):
                continue
            replacement = replacements[(reference, kind)]
            if data is not None:
                data["photo_file_id"] = replacement
                replacement = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
            conn.execute(f"UPDATE {table} SET {column}=? WHERE {key_column}=?", (replacement, row_id))


def prepare_bundle_database(path: Path) -> dict:
    """Remove known installation credentials, without classifying extension data."""
    validate_bundle_database(path)
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("PRAGMA secure_delete=ON")
        version = int(conn.execute("SELECT version FROM schema_version").fetchone()[0])
        conn.execute("DELETE FROM extension_secrets")
        for table in ("web_sessions", "web_login_attempts", "web_auth_proofs", "auth_challenges", "auth_rate_limits", "account_credentials"):
            conn.execute(f"DELETE FROM {table}")
        conn.execute('DELETE FROM account_link_requests WHERE token_hash NOT IN (SELECT link_token_hash FROM account_merges)')
        conn.execute("UPDATE account_link_requests SET session_hash='',telegram_username=NULL,telegram_first_name=NULL,telegram_last_name=NULL")
        # Hub installation identity/credentials and stock provider credentials are
        # local configuration. Extension-owned ordinary values stay as authored.
        conn.execute(f"DELETE FROM settings WHERE {_LOCAL_SETTINGS}")
        conn.execute("UPDATE extension_installation_state SET rollback_snapshot='',restart_required=0")
        # A prepared bundle is configuration for another installation, not a
        # backup granting the source installation's principals new authority.
        conn.execute("DELETE FROM user_roles")
        conn.execute("DELETE FROM resource_permissions")
        conn.execute("DELETE FROM settings WHERE key='identity_bootstrap_completed'")
        conn.execute("UPDATE managed_telegram_resources SET status='archived',last_verified_at=NULL")
        # Startup refreshes stock defaults. Preserve the authored picture as an
        # ordinary override, including a default that had no custom counterpart.
        conn.execute("""UPDATE page_variants SET image_custom=image_default,media_type_custom=media_type_default
                        WHERE image_custom IS NULL AND image_default IS NOT NULL AND image_default<>''""")
        conn.commit()
        # Deleted credentials must not remain in free SQLite pages in the ZIP.
        conn.execute("VACUUM")
    return {"schema_version": version, "identity_policy": "destination_administrator"}


def capture_bundle_destination(actor_id: int) -> dict:
    """Read local credentials and administrator grants before replacing a fresh DB."""
    with get_db() as conn:
        completed = conn.execute("SELECT value FROM settings WHERE key='bot_setup_completed'").fetchone()
        if completed and completed[0] == "1":
            raise ValueError("bundle_requires_initial_setup")
        administrators = []
        users = conn.execute("""
            SELECT DISTINCT u.* FROM users u
            JOIN user_roles ur ON ur.user_id=u.id
            JOIN role_permissions rp ON rp.role_id=ur.role_id
            JOIN permissions p ON p.id=rp.permission_id
            WHERE u.is_banned=0 AND (p.permission_key='core.admin.access' OR u.id=?)
        """, (actor_id,)).fetchall()
        for user in users:
            roles = []
            for role in conn.execute("""SELECT r.* FROM roles r JOIN user_roles ur ON ur.role_id=r.id
                                        WHERE ur.user_id=?""", (user["id"],)):
                permissions = [dict(row) for row in conn.execute("""
                    SELECT p.* FROM permissions p JOIN role_permissions rp ON rp.permission_id=p.id
                    WHERE rp.role_id=?
                """, (role["id"],))]
                roles.append({**dict(role), "permissions": permissions})
            administrators.append({"user": dict(user), "roles": roles})
        if not any(item["user"]["id"] == actor_id for item in administrators):
            raise ValueError("bundle_administrator_unavailable")
        settings = dict(conn.execute(f"SELECT key,value FROM settings WHERE {_LOCAL_SETTINGS}"))
    return {"administrators": administrators, "settings": settings}


def prepare_bundle_import(path: Path, destination: dict, *, fingerprint: str) -> dict:
    """Preserve destination authority by Telegram binding, never by colliding row IDs."""
    from .migrations import LATEST_VERSION, _seed_identity_catalog

    # Reapply the same export boundary even to a manually assembled archive.
    info = prepare_bundle_database(path)
    if info["schema_version"] != LATEST_VERSION:
        raise ValueError("bundle_schema_incompatible")
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        _seed_identity_catalog(conn)
        for principal in destination["administrators"]:
            user = principal["user"]
            existing = conn.execute("SELECT id FROM users WHERE telegram_id=?", (user["telegram_id"],)).fetchone()
            profile = tuple(user[field] for field in ("telegram_id", "username", "first_name", "last_name", "locale", "timezone"))
            if existing:
                user_id = existing["id"]
                conn.execute("""UPDATE users SET telegram_id=?,username=?,first_name=?,last_name=?,locale=?,timezone=?,
                                is_banned=0,is_bot_blocked=0 WHERE id=?""", (*profile, user_id))
            else:
                user_id = conn.execute("""INSERT INTO users(telegram_id,username,first_name,last_name,locale,timezone)
                                          VALUES (?,?,?,?,?,?)""", profile).lastrowid
            for role in principal["roles"]:
                current = conn.execute("SELECT id FROM roles WHERE role_key=?", (role["role_key"],)).fetchone()
                wanted = {p["permission_key"] for p in role["permissions"]}
                if current:
                    role_id = current["id"]
                    actual = {r[0] for r in conn.execute("""SELECT p.permission_key FROM permissions p
                                JOIN role_permissions rp ON rp.permission_id=p.id WHERE rp.role_id=?""", (role_id,))}
                    # Imported role definitions may add extension permissions;
                    # keep them, while retaining every destination admin grant.
                    if not wanted.issubset(actual):
                        raise ValueError("bundle_administrator_role_conflict")
                else:
                    role_id = conn.execute("""INSERT INTO roles(role_key,display_name,description,is_system)
                                              VALUES (?,?,?,?)""", tuple(role[k] for k in (
                                                  "role_key", "display_name", "description", "is_system"))).lastrowid
                    for permission in role["permissions"]:
                        conn.execute("""INSERT OR IGNORE INTO permissions(permission_key,description,is_system)
                                        VALUES (?,?,?)""", tuple(permission[k] for k in (
                                            "permission_key", "description", "is_system")))
                        conn.execute("""INSERT INTO role_permissions(role_id,permission_id)
                                        SELECT ?,id FROM permissions WHERE permission_key=?""", (role_id, permission["permission_key"]))
                conn.execute("INSERT OR IGNORE INTO user_roles(user_id,role_id) VALUES (?,?)", (user_id, role_id))
        settings = {**destination["settings"], "identity_bootstrap_completed": "1", "bot_setup_completed": "1",
                    "bot_template_selection": json.dumps({"kind": "prepared_bot_bundle", "fingerprint": fingerprint})}
        conn.executemany("INSERT OR REPLACE INTO settings(key,value) VALUES (?,?)", settings.items())
        loader = conn.execute("SELECT value FROM settings WHERE key='custom_extensions_enabled'").fetchone()
        return {"enabled": bool(loader and loader[0] == "1"), "states": dict(conn.execute(
            "SELECT extension_id,status FROM extension_installation_state"
        ))}
