"""Persistence for Extension platform v2 lifecycle and controlled operations."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import uuid
from collections.abc import Mapping, Sequence
from typing import Any

from bot.utils.external_effects import normalize_retry_policy

from .connection import get_db
from .db_extensions import normalize_extension_id


_KEY_RE = re.compile(r"^[a-zA-Z0-9_.:-]{1,128}$")
_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}$")
_OPERATION_STATES = frozenset(
    {"pending", "succeeded", "retryable_failed", "terminal_failed", "unknown"}
)
_INSTALLATION_STATES = frozenset(
    {
        "installed",
        "enabled",
        "disabled",
        "pending",
        "failed",
        "rollback_required",
        "uninstalled",
    }
)
_HEALTH_STATES = frozenset({"unknown", "healthy", "degraded", "failed"})
_SOURCE_KINDS = frozenset({"file", "package"})
_MAX_JSON_BYTES = 1_500_000
_MAX_SECRET_BYTES = 65_536
_PBKDF2_ITERATIONS = 200_000
_UNSET = object()


def extension_runtime_available() -> bool:
    """Return whether migration 7 is present without mutating the database."""
    with get_db() as conn:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master "
            "WHERE type = 'table' AND name = 'extension_installation_state'"
        ).fetchone()
    return row is not None


def _json_object(value: Mapping[str, Any] | None, field: str) -> tuple[dict[str, Any], str]:
    if value is None:
        value = {}
    if not isinstance(value, Mapping):
        raise TypeError(f"{field} must be an object")
    try:
        encoded = json.dumps(
            dict(value),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be JSON-compatible") from exc
    if len(encoded.encode("utf-8")) > _MAX_JSON_BYTES:
        raise ValueError(f"{field} exceeds its bounded size")
    return json.loads(encoded), encoded


def _identifier(value: object, field: str) -> str:
    normalized = str(value or "").strip()
    if not _IDENTIFIER_RE.fullmatch(normalized):
        raise ValueError(f"invalid {field}")
    return normalized


def _key(value: object) -> str:
    normalized = str(value or "").strip()
    if not _KEY_RE.fullmatch(normalized):
        raise ValueError("invalid extension secret key")
    return normalized


def upsert_extension_installation(
    extension_id: str,
    *,
    display_name: str,
    version: str,
    source_kind: str,
    entry_point: str,
    manifest: Mapping[str, Any],
    status: str = "enabled",
    active_fingerprint: str = "",
    candidate_fingerprint: str = "",
    rollback_snapshot: str = "",
    schema_version: int = 0,
    health_status: str = "unknown",
    last_error_code: str | None = None,
    last_error_detail: str | None = None,
    restart_required: bool = False,
    loaded: bool = False,
) -> dict[str, Any]:
    """Create or update the bounded state of one installed extension."""
    ext_id = normalize_extension_id(extension_id)
    source = str(source_kind or "").strip().casefold()
    state = str(status or "").strip().casefold()
    health = str(health_status or "").strip().casefold()
    if source not in _SOURCE_KINDS:
        raise ValueError("unsupported extension source kind")
    if state not in _INSTALLATION_STATES:
        raise ValueError("unsupported extension installation status")
    if health not in _HEALTH_STATES:
        raise ValueError("unsupported extension health status")
    name = str(display_name or "").strip()
    version_text = str(version or "").strip()
    entry = str(entry_point or "").strip()
    if not name or len(name) > 160:
        raise ValueError("extension display name is invalid")
    if not version_text or len(version_text) > 64:
        raise ValueError("extension version is invalid")
    if not entry or len(entry) > 256:
        raise ValueError("extension entry point is invalid")
    schema = int(schema_version)
    if isinstance(schema_version, bool) or schema < 0 or schema > 1_000_000:
        raise ValueError("extension schema version is invalid")
    _, manifest_json = _json_object(manifest, "extension manifest")
    fingerprint = str(active_fingerprint or "")
    candidate = str(candidate_fingerprint or "")
    snapshot = str(rollback_snapshot or "").strip()
    if fingerprint and not re.fullmatch(r"[0-9a-f]{64}", fingerprint):
        raise ValueError("extension fingerprint is invalid")
    if candidate and not re.fullmatch(r"[0-9a-f]{64}", candidate):
        raise ValueError("extension candidate fingerprint is invalid")
    if snapshot and not re.fullmatch(
        r"[0-9]{8}T[0-9]{12}Z_[a-z][a-z0-9_]{0,47}_[0-9a-f]{8}",
        snapshot,
    ):
        raise ValueError("extension rollback snapshot is invalid")
    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO extension_installation_state(
                extension_id, display_name, version, source_kind, entry_point,
                manifest_json, status, active_fingerprint, candidate_fingerprint,
                rollback_snapshot, schema_version, health_status,
                last_error_code, last_error_detail,
                restart_required, activated_at, last_loaded_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                      CASE WHEN ? = 'enabled' THEN CURRENT_TIMESTAMP ELSE NULL END,
                      CASE WHEN ? THEN CURRENT_TIMESTAMP ELSE NULL END,
                      CURRENT_TIMESTAMP)
            ON CONFLICT(extension_id) DO UPDATE SET
                display_name = excluded.display_name,
                version = excluded.version,
                source_kind = excluded.source_kind,
                entry_point = excluded.entry_point,
                manifest_json = excluded.manifest_json,
                status = excluded.status,
                active_fingerprint = excluded.active_fingerprint,
                candidate_fingerprint = excluded.candidate_fingerprint,
                rollback_snapshot = excluded.rollback_snapshot,
                schema_version = excluded.schema_version,
                health_status = excluded.health_status,
                last_error_code = excluded.last_error_code,
                last_error_detail = excluded.last_error_detail,
                restart_required = excluded.restart_required,
                activated_at = CASE
                    WHEN excluded.status = 'enabled' THEN COALESCE(
                        extension_installation_state.activated_at,
                        CURRENT_TIMESTAMP
                    )
                    ELSE extension_installation_state.activated_at
                END,
                last_loaded_at = CASE
                    WHEN ? THEN CURRENT_TIMESTAMP
                    ELSE extension_installation_state.last_loaded_at
                END,
                updated_at = CURRENT_TIMESTAMP
            """,
            (
                ext_id,
                name,
                version_text,
                source,
                entry,
                manifest_json,
                state,
                fingerprint,
                candidate,
                snapshot,
                schema,
                health,
                str(last_error_code or "")[:128] or None,
                str(last_error_detail or "")[:1200] or None,
                int(bool(restart_required)),
                state,
                int(bool(loaded)),
                int(bool(loaded)),
            ),
        )
        row = conn.execute(
            "SELECT * FROM extension_installation_state WHERE extension_id = ?",
            (ext_id,),
        ).fetchone()
    return _hydrate_installation(row)


def set_extension_installation_status(
    extension_id: str,
    status: str,
    *,
    health_status: str | None = None,
    error_code: str | None = None,
    error_detail: str | None = None,
    restart_required: bool | None = None,
    candidate_fingerprint: object = _UNSET,
    rollback_snapshot: object = _UNSET,
) -> dict[str, Any] | None:
    ext_id = normalize_extension_id(extension_id)
    state = str(status or "").strip().casefold()
    if state not in _INSTALLATION_STATES:
        raise ValueError("unsupported extension installation status")
    health = None if health_status is None else str(health_status).strip().casefold()
    if health is not None and health not in _HEALTH_STATES:
        raise ValueError("unsupported extension health status")
    assignments = ["status = ?", "last_error_code = ?", "last_error_detail = ?"]
    params: list[Any] = [
        state,
        str(error_code or "")[:128] or None,
        str(error_detail or "")[:1200] or None,
    ]
    if health is not None:
        assignments.append("health_status = ?")
        params.append(health)
    if restart_required is not None:
        assignments.append("restart_required = ?")
        params.append(int(bool(restart_required)))
    if candidate_fingerprint is not _UNSET:
        candidate = str(candidate_fingerprint or "")
        if candidate and not re.fullmatch(r"[0-9a-f]{64}", candidate):
            raise ValueError("extension candidate fingerprint is invalid")
        assignments.append("candidate_fingerprint = ?")
        params.append(candidate)
    if rollback_snapshot is not _UNSET:
        snapshot = str(rollback_snapshot or "").strip()
        if snapshot and not re.fullmatch(
            r"[0-9]{8}T[0-9]{12}Z_[a-z][a-z0-9_]{0,47}_[0-9a-f]{8}",
            snapshot,
        ):
            raise ValueError("extension rollback snapshot is invalid")
        assignments.append("rollback_snapshot = ?")
        params.append(snapshot)
    assignments.append("updated_at = CURRENT_TIMESTAMP")
    params.append(ext_id)
    with get_db() as conn:
        conn.execute(
            f"UPDATE extension_installation_state SET {', '.join(assignments)} "
            "WHERE extension_id = ?",
            tuple(params),
        )
        row = conn.execute(
            "SELECT * FROM extension_installation_state WHERE extension_id = ?",
            (ext_id,),
        ).fetchone()
    return _hydrate_installation(row) if row else None


def get_extension_installation(extension_id: str) -> dict[str, Any] | None:
    ext_id = normalize_extension_id(extension_id)
    if not extension_runtime_available():
        return None
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM extension_installation_state WHERE extension_id = ?",
            (ext_id,),
        ).fetchone()
    return _hydrate_installation(row) if row else None


def list_extension_installations() -> list[dict[str, Any]]:
    if not extension_runtime_available():
        return []
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM extension_installation_state ORDER BY extension_id"
        ).fetchall()
    return [_hydrate_installation(row) for row in rows]


def _hydrate_installation(row: Mapping[str, Any]) -> dict[str, Any]:
    result = dict(row)
    try:
        manifest = json.loads(str(result.get("manifest_json") or "{}"))
    except (TypeError, ValueError, json.JSONDecodeError):
        manifest = {}
        result["manifest_invalid"] = True
    result["manifest"] = manifest if isinstance(manifest, dict) else {}
    result["restart_required"] = bool(result.get("restart_required"))
    return result


def _expire_unknown_operations(conn, *, operation_id: str | None = None) -> None:
    """Classify interrupted unsafe sends using their persisted send boundary."""
    selector = " AND operation_id=?" if operation_id is not None else ""
    conn.execute(
        """
        UPDATE extension_core_operations
        SET status='unknown',
            result_json=json_object('ok', json('false'), 'reason', 'outcome_unknown',
                'retryable', json('false'), 'operation_id', operation_id),
            error_classification='ambiguous', error_code='outcome_unknown',
            claim_token=NULL, claim_expires_at=NULL,
            completed_at=CURRENT_TIMESTAMP, updated_at=CURRENT_TIMESTAMP
        WHERE status='pending' AND retry_policy='manual'
            AND effect_started_at IS NOT NULL AND claim_expires_at <= CURRENT_TIMESTAMP
        """ + selector,
        (operation_id,) if operation_id is not None else (),
    )


def begin_extension_core_operation(
    extension_id: str,
    *,
    capability: str,
    operation_type: str,
    idempotency_key: str,
    correlation_id: str,
    request: Mapping[str, Any] | None = None,
    resource_id: int | None = None,
    lease_seconds: int = 900,
    retry_policy: str = "manual",
) -> tuple[dict[str, Any], bool]:
    """Claim an idempotent extension-to-core operation."""
    ext_id = normalize_extension_id(extension_id)
    capability_key = _identifier(capability, "extension capability").casefold()
    operation = _identifier(operation_type, "extension operation type").casefold()
    idem = _identifier(idempotency_key, "extension idempotency key")
    correlation = _identifier(correlation_id, "extension correlation id")
    policy = normalize_retry_policy(retry_policy)
    normalized, request_json = _json_object(request, "extension operation request")
    _, fingerprint_json = _json_object(
        {"request": normalized, "retry_policy": policy}, "extension operation identity",
    )
    fingerprint = hashlib.sha256(fingerprint_json.encode("utf-8")).hexdigest()
    operation_id = uuid.uuid5(
        uuid.NAMESPACE_URL,
        f"gimnast:extension-operation:{ext_id}:{operation}:{idem}",
    ).hex
    lease = min(max(int(lease_seconds), 30), 3_600)
    claim_token = uuid.uuid4().hex
    lease_modifier = f"+{lease} seconds"
    with get_db() as conn:
        cursor = conn.execute(
            """
            INSERT OR IGNORE INTO extension_core_operations(
                operation_id, extension_id, capability, operation_type,
                idempotency_key, resource_id, correlation_id,
                request_fingerprint, request_json, retry_policy, status, attempt_count,
                claim_token, claim_expires_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', 1, ?,
                      datetime('now', ?))
            """,
            (
                operation_id,
                ext_id,
                capability_key,
                operation,
                idem,
                int(resource_id) if resource_id is not None else None,
                correlation,
                fingerprint,
                request_json,
                policy,
                claim_token,
                lease_modifier,
            ),
        )
        created = cursor.rowcount > 0
        row = conn.execute(
            "SELECT * FROM extension_core_operations WHERE operation_id = ?",
            (operation_id,),
        ).fetchone()
        if row is None:
            raise RuntimeError("extension operation was not persisted")
        if str(row["request_fingerprint"]) != fingerprint:
            raise ValueError("extension idempotency key was reused with another request")
        claimed = created
        if not created:
            _expire_unknown_operations(conn, operation_id=operation_id)
            cursor = conn.execute(
                """
                UPDATE extension_core_operations
                SET status = 'pending', attempt_count = attempt_count + 1,
                    claim_token = ?, claim_expires_at = datetime('now', ?),
                    effect_started_at = NULL,
                    completed_at = NULL, updated_at = CURRENT_TIMESTAMP
                WHERE operation_id = ? AND (
                    status = 'retryable_failed'
                    OR (
                        status = 'pending'
                        AND claim_expires_at IS NOT NULL
                        AND claim_expires_at <= CURRENT_TIMESTAMP
                    )
                )
                """,
                (claim_token, lease_modifier, operation_id),
            )
            claimed = cursor.rowcount > 0
        row = conn.execute(
            "SELECT * FROM extension_core_operations WHERE operation_id = ?",
            (operation_id,),
        ).fetchone()
    return _hydrate_operation(row), claimed


def mark_extension_core_operation_started(operation_id: str, *, claim_token: str) -> None:
    """Persist the uncertainty boundary before invoking an external effect."""
    with get_db() as conn:
        changed = conn.execute(
            "UPDATE extension_core_operations SET effect_started_at=CURRENT_TIMESTAMP "
            "WHERE operation_id=? AND status='pending' AND claim_token=?",
            (operation_id, claim_token),
        )
        if changed.rowcount != 1:
            raise RuntimeError("extension operation lost its claim before sending")


def retry_unknown_extension_operation_record(operation_id: str, *, expected_attempt: int) -> bool:
    """Reopen the exact reviewed attempt; admission belongs to the admin caller."""
    with get_db() as conn:
        changed = conn.execute(
            """
            UPDATE extension_core_operations
            SET status='retryable_failed', effect_started_at=NULL, completed_at=NULL,
                error_classification='manual_retry', error_code='administrator_authorized_retry',
                result_json='{}', updated_at=CURRENT_TIMESTAMP
            WHERE operation_id=? AND status='unknown' AND attempt_count=?
            """,
            (operation_id, int(expected_attempt)),
        )
        return changed.rowcount == 1


def settle_extension_core_operation(
    operation_id: str,
    *,
    claim_token: str,
    status: str,
    result: Mapping[str, Any] | None = None,
    error_classification: str | None = None,
    error_code: str | None = None,
    error_detail: str | None = None,
) -> dict[str, Any]:
    operation = _identifier(operation_id, "extension operation id")
    claim = _identifier(claim_token, "extension operation claim token")
    state = str(status or "").strip().casefold()
    if state not in _OPERATION_STATES - {"pending"}:
        raise ValueError("unsupported extension operation settlement")
    normalized_result, result_json = _json_object(
        result,
        "extension operation result",
    )
    raw_message_id = normalized_result.get("message_id")
    message_id = (
        int(raw_message_id)
        if isinstance(raw_message_id, int)
        and not isinstance(raw_message_id, bool)
        and raw_message_id > 0
        else None
    )
    with get_db() as conn:
        cursor = conn.execute(
            """
            UPDATE extension_core_operations
            SET status = ?, result_json = ?, message_id = COALESCE(?, message_id),
                error_classification = ?,
                error_code = ?, error_detail = ?, updated_at = CURRENT_TIMESTAMP,
                claim_token = NULL, claim_expires_at = NULL,
                completed_at = CASE
                    WHEN ? IN ('succeeded', 'terminal_failed', 'unknown') THEN CURRENT_TIMESTAMP
                    ELSE NULL
                END
            WHERE operation_id = ? AND status = 'pending' AND claim_token = ?
            """,
            (
                state,
                result_json,
                message_id,
                str(error_classification or "")[:64] or None,
                str(error_code or "")[:128] or None,
                str(error_detail or "")[:1200] or None,
                state,
                operation,
                claim,
            ),
        )
        row = conn.execute(
            "SELECT * FROM extension_core_operations WHERE operation_id = ?",
            (operation,),
        ).fetchone()
    if row is None:
        raise KeyError("extension operation not found")
    if cursor.rowcount == 0 and str(row["claim_token"] or "") != claim:
        raise RuntimeError("extension operation settlement lost its claim")
    if cursor.rowcount == 0 and str(row["status"]) == "pending":
        raise RuntimeError("extension operation settlement lost its claim")
    return _hydrate_operation(row)


def extension_message_reference_exists(
    extension_id: str,
    resource_id: int,
    message_id: int,
) -> bool:
    """Return whether a successful operation bound this message to the extension."""
    ext_id = normalize_extension_id(extension_id)
    resource = int(resource_id)
    message = int(message_id)
    if resource <= 0 or message <= 0 or not extension_runtime_available():
        return False
    with get_db() as conn:
        row = conn.execute(
            """
            SELECT 1
            FROM extension_core_operations
            WHERE extension_id = ? AND resource_id = ? AND message_id = ?
              AND status = 'succeeded'
            LIMIT 1
            """,
            (ext_id, resource, message),
        ).fetchone()
    return row is not None


def get_extension_core_operation(operation_id: str) -> dict[str, Any] | None:
    operation = _identifier(operation_id, "extension operation id")
    if not extension_runtime_available():
        return None
    with get_db() as conn:
        _expire_unknown_operations(conn, operation_id=operation)
        row = conn.execute(
            "SELECT * FROM extension_core_operations WHERE operation_id = ?",
            (operation,),
        ).fetchone()
    return _hydrate_operation(row) if row else None


def list_extension_core_operations(
    extension_id: str | None = None,
    *,
    limit: int = 100,
) -> list[dict[str, Any]]:
    if not extension_runtime_available():
        return []
    bounded = max(1, min(int(limit), 500))
    params: Sequence[Any] = ()
    where = ""
    if extension_id is not None:
        where = "WHERE extension_id = ?"
        params = (normalize_extension_id(extension_id),)
    with get_db() as conn:
        _expire_unknown_operations(conn)
        rows = conn.execute(
            f"SELECT * FROM extension_core_operations {where} "
            "ORDER BY (status='unknown') DESC, created_at DESC, operation_id DESC LIMIT ?",
            (*params, bounded),
        ).fetchall()
    return [_hydrate_operation(row) for row in rows]


def _hydrate_operation(row: Mapping[str, Any]) -> dict[str, Any]:
    result = dict(row)
    for source, target in (("request_json", "request"), ("result_json", "result")):
        try:
            value = json.loads(str(result.get(source) or "{}"))
        except (TypeError, ValueError, json.JSONDecodeError):
            value = {}
            result[f"{target}_invalid"] = True
        result[target] = value if isinstance(value, dict) else {}
    return result


def set_extension_secret(extension_id: str, key: str, value: str) -> None:
    """Store one authenticated encrypted secret in the extension namespace."""
    ext_id = normalize_extension_id(extension_id)
    secret_key = _key(key)
    if not isinstance(value, str):
        raise TypeError("extension secret must be a string")
    plaintext = value.encode("utf-8")
    if len(plaintext) > _MAX_SECRET_BYTES:
        raise ValueError("extension secret exceeds its bounded size")
    salt = os.urandom(16)
    nonce = os.urandom(16)
    derived = _derive_secret_key(ext_id, secret_key, salt)
    ciphertext = _xor_stream(plaintext, derived, nonce)
    tag = hmac.new(
        derived,
        _secret_aad(ext_id, secret_key) + salt + nonce + ciphertext,
        hashlib.sha256,
    ).digest()
    with get_db() as conn:
        conn.execute(
            """
            INSERT OR IGNORE INTO extension_installation_state(
                extension_id, display_name, version, source_kind, entry_point,
                manifest_json, status, health_status
            ) VALUES (?, ?, '0.0.0', 'file', ?, '{}', 'installed', 'unknown')
            """,
            (ext_id, ext_id, f"{ext_id}.py"),
        )
        conn.execute(
            """
            INSERT INTO extension_secrets(
                extension_id, key, salt, nonce, ciphertext,
                authentication_tag, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(extension_id, key) DO UPDATE SET
                salt = excluded.salt,
                nonce = excluded.nonce,
                ciphertext = excluded.ciphertext,
                authentication_tag = excluded.authentication_tag,
                updated_at = CURRENT_TIMESTAMP
            """,
            (ext_id, secret_key, salt, nonce, ciphertext, tag),
        )


def get_extension_secret(
    extension_id: str,
    key: str,
    default: str | None = None,
) -> str | None:
    ext_id = normalize_extension_id(extension_id)
    secret_key = _key(key)
    with get_db() as conn:
        row = conn.execute(
            """
            SELECT salt, nonce, ciphertext, authentication_tag
            FROM extension_secrets WHERE extension_id = ? AND key = ?
            """,
            (ext_id, secret_key),
        ).fetchone()
    if row is None:
        return default
    salt = bytes(row["salt"])
    nonce = bytes(row["nonce"])
    ciphertext = bytes(row["ciphertext"])
    stored_tag = bytes(row["authentication_tag"])
    derived = _derive_secret_key(ext_id, secret_key, salt)
    expected = hmac.new(
        derived,
        _secret_aad(ext_id, secret_key) + salt + nonce + ciphertext,
        hashlib.sha256,
    ).digest()
    if not hmac.compare_digest(stored_tag, expected):
        raise RuntimeError("extension secret authentication failed")
    try:
        return _xor_stream(ciphertext, derived, nonce).decode("utf-8")
    except UnicodeDecodeError as exc:
        raise RuntimeError("extension secret payload is invalid") from exc


def delete_extension_secret(extension_id: str, key: str) -> bool:
    ext_id = normalize_extension_id(extension_id)
    secret_key = _key(key)
    with get_db() as conn:
        cursor = conn.execute(
            "DELETE FROM extension_secrets WHERE extension_id = ? AND key = ?",
            (ext_id, secret_key),
        )
    return cursor.rowcount > 0


def list_extension_secret_keys(extension_id: str) -> tuple[str, ...]:
    ext_id = normalize_extension_id(extension_id)
    if not extension_runtime_available():
        return ()
    with get_db() as conn:
        rows = conn.execute(
            "SELECT key FROM extension_secrets WHERE extension_id = ? ORDER BY key",
            (ext_id,),
        ).fetchall()
    return tuple(str(row["key"]) for row in rows)


def _master_secret_material() -> bytes:
    try:
        import config
    except ImportError as exc:
        raise RuntimeError("local configuration is required for extension secrets") from exc
    configured = str(getattr(config, "EXTENSION_SECRET_KEY", "") or "").strip()
    token = str(getattr(config, "BOT_TOKEN", "") or "").strip()
    material = configured or token
    if not material:
        raise RuntimeError("EXTENSION_SECRET_KEY or BOT_TOKEN is required")
    return hashlib.sha256(material.encode("utf-8")).digest()


def _derive_secret_key(extension_id: str, key: str, salt: bytes) -> bytes:
    return hashlib.pbkdf2_hmac(
        "sha256",
        _master_secret_material() + _secret_aad(extension_id, key),
        salt,
        _PBKDF2_ITERATIONS,
        dklen=32,
    )


def _secret_aad(extension_id: str, key: str) -> bytes:
    return f"gimnast-extension-secret-v1\0{extension_id}\0{key}".encode("utf-8")


def _xor_stream(value: bytes, key: bytes, nonce: bytes) -> bytes:
    output = bytearray(len(value))
    offset = 0
    counter = 0
    while offset < len(value):
        block = hmac.new(
            key,
            b"stream\0" + nonce + counter.to_bytes(8, "big"),
            hashlib.sha256,
        ).digest()
        for item in block:
            if offset >= len(value):
                break
            output[offset] = value[offset] ^ item
            offset += 1
        counter += 1
    return bytes(output)


__all__ = [
    "begin_extension_core_operation",
    "mark_extension_core_operation_started",
    "retry_unknown_extension_operation_record",
    "delete_extension_secret",
    "extension_message_reference_exists",
    "extension_runtime_available",
    "get_extension_core_operation",
    "get_extension_installation",
    "get_extension_secret",
    "list_extension_core_operations",
    "list_extension_installations",
    "list_extension_secret_keys",
    "set_extension_installation_status",
    "set_extension_secret",
    "settle_extension_core_operation",
    "upsert_extension_installation",
]
