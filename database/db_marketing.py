"""Typed marketing audiences, coupons, referrals, and broadcast history."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import uuid
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, Mapping, Sequence
from bot.utils.numbers import normalize_integer

if TYPE_CHECKING:
    from bot.application.context import ExecutionContext

from .connection import get_db
from .db_access import EFFECTIVE_ACCESS_GRANT_SQL, QUOTA_AVAILABLE_SQL, QUOTA_REMAINING_SQL


AUDIENCE_CONTRACT_VERSION = 1
DEFAULT_AUDIENCE_CONTRACT: dict[str, Any] = {
    "contract_version": AUDIENCE_CONTRACT_VERSION,
    "filters": [{"type": "all_available"}],
}
AUDIENCE_FILTER_TYPES = frozenset(
    {
        "all_available",
        "has_positive_paid_order",
        "never_positive_paid_order",
        "completed_order",
        "unfinished_order",
        "fulfillment_failure",
        "active_access",
        "no_active_access",
        "expired_access",
        "bought_group",
        "bought_product",
        "bought_offer",
        "did_not_buy_product",
        "did_not_buy_offer",
        "received_free_order",
        "registered_period",
        "access_scope",
        "quota_feature",
        "extension",
    }
)
_KEY_RE = re.compile(r"^[a-z][a-z0-9_.-]{0,127}$")
_COUPON_SOURCE_TYPES = frozenset(
    {"manual", "batch", "positive_payment", "lapsed_access", "referral"}
)
_REFERRAL_REWARD_TYPES = frozenset(
    {
        "balance_percent",
        "balance_fixed",
        "coupon",
        "access_duration",
        "access_uses",
        "extension",
    }
)


def _json_dumps(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _utc_text(value: datetime | None = None) -> str:
    current = value or datetime.now(timezone.utc)
    return current.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _setting(conn: sqlite3.Connection, key: str, default: str = "") -> str:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (str(key),)).fetchone()
    return str(row["value"]) if row and row["value"] is not None else str(default)


def _setting_bool(conn: sqlite3.Connection, key: str, default: bool = False) -> bool:
    return _setting(conn, key, "1" if default else "0").strip().casefold() in {
        "1",
        "true",
        "yes",
        "on",
        "enabled",
    }


def _bounded_int(
    value: Any,
    field: str,
    *,
    minimum: int,
    maximum: int,
) -> int:
    result = normalize_integer(value, field=field)
    if not minimum <= result <= maximum:
        raise ValueError(f"{field} is outside its supported range")
    return result


def _key(value: Any, field: str) -> str:
    normalized = str(value or "").strip().casefold()
    if not _KEY_RE.fullmatch(normalized):
        raise ValueError(f"{field} is invalid")
    return normalized


def _json_object(value: Any, field: str, *, maximum_bytes: int = 16_384) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise TypeError(f"{field} must be an object")
    encoded = _json_dumps(dict(value))
    if len(encoded.encode("utf-8")) > maximum_bytes:
        raise ValueError(f"{field} exceeds its bounded size")
    decoded = json.loads(encoded)
    if not isinstance(decoded, dict):
        raise TypeError(f"{field} must be an object")
    return decoded


def _timestamp(value: Any, field: str) -> str:
    raw = str(value or "").strip()
    if not raw:
        raise ValueError(f"{field} is required")
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{field} must be an ISO timestamp") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return _utc_text(parsed)


def normalize_audience_contract(value: Any) -> dict[str, Any]:
    """Validate the closed audience DSL; arbitrary SQL is never accepted."""
    if value is None:
        value = DEFAULT_AUDIENCE_CONTRACT
    if not isinstance(value, Mapping):
        raise TypeError("audience contract must be an object")
    if set(value) != {"contract_version", "filters"}:
        raise ValueError("audience contract contains unsupported fields")
    if value.get("contract_version") != AUDIENCE_CONTRACT_VERSION:
        raise ValueError("audience contract version is unsupported")
    filters = value.get("filters")
    if isinstance(filters, (str, bytes)) or not isinstance(filters, Sequence):
        raise TypeError("audience filters must be a list")
    if not 1 <= len(filters) <= 32:
        raise ValueError("audience filter count is invalid")
    normalized: list[dict[str, Any]] = []
    for raw in filters:
        if not isinstance(raw, Mapping):
            raise TypeError("audience filter must be an object")
        filter_type = str(raw.get("type") or "").strip().casefold()
        if filter_type not in AUDIENCE_FILTER_TYPES:
            raise ValueError(f"unsupported audience filter: {filter_type or '<empty>'}")
        item: dict[str, Any] = {"type": filter_type}
        expected = {"type"}
        if filter_type in {"bought_group"}:
            expected.add("group_id")
            item["group_id"] = _bounded_int(raw.get("group_id"), "group_id", minimum=1, maximum=2**63 - 1)
        elif filter_type in {"bought_product", "did_not_buy_product"}:
            expected.add("product_id")
            item["product_id"] = _bounded_int(raw.get("product_id"), "product_id", minimum=1, maximum=2**63 - 1)
        elif filter_type in {"bought_offer", "did_not_buy_offer"}:
            expected.add("offer_id")
            item["offer_id"] = _bounded_int(raw.get("offer_id"), "offer_id", minimum=1, maximum=2**63 - 1)
        elif filter_type in {"active_access", "no_active_access", "expired_access"}:
            expected.add("scope_key")
            scope = raw.get("scope_key")
            item["scope_key"] = None if scope in {None, "", "*"} else _key(scope, "scope_key")
        elif filter_type == "access_scope":
            expected.add("scope_key")
            item["scope_key"] = _key(raw.get("scope_key"), "scope_key")
        elif filter_type == "quota_feature":
            expected.update({"feature_key", "resource_key"})
            item["feature_key"] = _key(raw.get("feature_key"), "feature_key")
            resource_key = raw.get("resource_key")
            item["resource_key"] = None if resource_key in {None, "", "*"} else str(resource_key)[:256]
        elif filter_type == "registered_period":
            expected.update({"from", "to"})
            if raw.get("from") is None and raw.get("to") is None:
                raise ValueError("registered_period requires from or to")
            if raw.get("from") is not None:
                item["from"] = _timestamp(raw.get("from"), "from")
            if raw.get("to") is not None:
                item["to"] = _timestamp(raw.get("to"), "to")
            if item.get("from") and item.get("to") and item["from"] >= item["to"]:
                raise ValueError("registered_period from must precede to")
        elif filter_type == "extension":
            expected.update({"predicate", "params"})
            item["predicate"] = _key(raw.get("predicate"), "predicate")
            item["params"] = _json_object(raw.get("params") or {}, "params", maximum_bytes=4096)
        unknown = set(raw) - expected
        if unknown:
            raise ValueError(f"unsupported {filter_type} filter fields: {sorted(unknown)}")
        normalized.append(item)
    encoded = _json_dumps({"contract_version": 1, "filters": normalized})
    if len(encoded.encode("utf-8")) > 32_768:
        raise ValueError("audience contract exceeds its bounded size")
    return json.loads(encoded)


def get_broadcast_audience_contract() -> dict[str, Any]:
    with get_db() as conn:
        raw = _setting(conn, "broadcast_audience_json", _json_dumps(DEFAULT_AUDIENCE_CONTRACT))
    try:
        return normalize_audience_contract(json.loads(raw))
    except (TypeError, ValueError, json.JSONDecodeError):
        return normalize_audience_contract(DEFAULT_AUDIENCE_CONTRACT)


def set_broadcast_audience_contract(value: Any) -> dict[str, Any]:
    contract = normalize_audience_contract(value)
    encoded = _json_dumps(contract)
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        revision = _bounded_int(
            _setting(conn, "broadcast_config_revision", "0"),
            "broadcast_config_revision",
            minimum=0,
            maximum=2**63 - 2,
        ) + 1
        conn.execute(
            "INSERT INTO settings(key, value) VALUES ('broadcast_audience_json', ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (encoded,),
        )
        conn.execute(
            "INSERT INTO settings(key, value) VALUES ('broadcast_config_revision', ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (str(revision),),
        )
        conn.execute("DELETE FROM settings WHERE key LIKE 'broadcast_confirm:%'")
    return {"contract": contract, "config_revision": revision}


def _audience_query(
    contract: Mapping[str, Any], *, has_created_at: bool = True
) -> tuple[str, list[Any], list[dict[str, Any]]]:
    clauses = ["u.is_banned = 0"]
    params: list[Any] = []
    extension_filters: list[dict[str, Any]] = []
    paid = "o.payment_status = 'confirmed' AND o.payable_amount_minor > 0"
    completed_payment = "o.payment_status IN ('confirmed', 'not_required')"
    for item in contract["filters"]:
        filter_type = item["type"]
        if filter_type == "all_available":
            continue
        if filter_type == "has_positive_paid_order":
            clauses.append(f"EXISTS (SELECT 1 FROM orders o WHERE o.user_id=u.id AND {paid})")
        elif filter_type == "never_positive_paid_order":
            clauses.append(f"NOT EXISTS (SELECT 1 FROM orders o WHERE o.user_id=u.id AND {paid})")
        elif filter_type == "completed_order":
            clauses.append("EXISTS (SELECT 1 FROM orders o WHERE o.user_id=u.id AND o.checkout_status='completed' AND o.fulfillment_status='completed')")
        elif filter_type == "unfinished_order":
            clauses.append("EXISTS (SELECT 1 FROM orders o WHERE o.user_id=u.id AND o.checkout_status='completed' AND o.fulfillment_status NOT IN ('completed','canceled'))")
        elif filter_type == "fulfillment_failure":
            clauses.append("EXISTS (SELECT 1 FROM orders o WHERE o.user_id=u.id AND o.fulfillment_status='failed')")
        elif filter_type in {"active_access", "no_active_access"}:
            scope_clause = ""
            if item.get("scope_key"):
                scope_clause = " AND grant.scope_key = ?"
                params.append(item["scope_key"])
            exists = (
                "EXISTS (SELECT 1 FROM access_grants AS grant WHERE grant.user_id=u.id "
                f"AND {EFFECTIVE_ACCESS_GRANT_SQL}" + scope_clause + ")"
            )
            clauses.append(exists if filter_type == "active_access" else "NOT " + exists)
        elif filter_type == "expired_access":
            scope_clause = ""
            if item.get("scope_key"):
                scope_clause = " AND a.scope_key = ?"
                params.append(item["scope_key"])
            clauses.append("EXISTS (SELECT 1 FROM access_grants a WHERE a.user_id=u.id AND a.state='expired'" + scope_clause + ")")
        elif filter_type == "access_scope":
            clauses.append(f"EXISTS (SELECT 1 FROM access_grants AS grant WHERE grant.user_id=u.id AND grant.scope_key=? AND {EFFECTIVE_ACCESS_GRANT_SQL})")
            params.append(item["scope_key"])
        elif filter_type in {"bought_group", "bought_product", "bought_offer"}:
            column = {"bought_group": "group_id", "bought_product": "product_id", "bought_offer": "offer_id"}[filter_type]
            clauses.append(f"EXISTS (SELECT 1 FROM orders o JOIN order_items AS item ON item.order_id=o.id WHERE o.user_id=u.id AND {completed_payment} AND item.{column}=?)")
            params.append(item[column])
        elif filter_type in {"did_not_buy_product", "did_not_buy_offer"}:
            column = "product_id" if filter_type == "did_not_buy_product" else "offer_id"
            clauses.append(f"NOT EXISTS (SELECT 1 FROM orders o JOIN order_items AS item ON item.order_id=o.id WHERE o.user_id=u.id AND {completed_payment} AND item.{column}=?)")
            params.append(item[column])
        elif filter_type == "received_free_order":
            clauses.append("EXISTS (SELECT 1 FROM orders o WHERE o.user_id=u.id AND o.checkout_status='completed' AND o.payment_status='not_required' AND o.payable_amount_minor=0)")
        elif filter_type == "registered_period":
            if not has_created_at:
                raise ValueError(
                    "registered_period requires users.created_at in the database schema"
                )
            if item.get("from"):
                clauses.append("u.created_at >= ?")
                params.append(item["from"])
            if item.get("to"):
                clauses.append("u.created_at < ?")
                params.append(item["to"])
        elif filter_type == "quota_feature":
            resource = ""
            params.append(item["feature_key"])
            if item.get("resource_key"):
                resource = " AND quota.resource_key = ?"
                params.append(item["resource_key"])
            clauses.append("EXISTS (SELECT 1 FROM usage_quotas AS quota WHERE quota.user_id=u.id AND quota.feature_key=? "
                           f"AND {QUOTA_AVAILABLE_SQL} "
                           f"AND ({QUOTA_REMAINING_SQL}) > 0" + resource + ")")
        elif filter_type == "extension":
            extension_filters.append(dict(item))
    created_at_select = "u.created_at" if has_created_at else "'' AS created_at"
    query = (
        f"SELECT u.id, {created_at_select} FROM users u WHERE "
        + " AND ".join(f"({clause})" for clause in clauses)
        + " ORDER BY u.id"
    )
    return query, params, extension_filters


def resolve_broadcast_audience(value: Any = None, *, execution: ExecutionContext) -> list[dict[str, Any]]:
    contract = get_broadcast_audience_contract() if value is None else normalize_audience_contract(value)
    with get_db() as conn:
        user_columns = {
            str(row[1]) for row in conn.execute("PRAGMA table_info(users)").fetchall()
        }
        query, params, extension_filters = _audience_query(
            contract,
            has_created_at="created_at" in user_columns,
        )
        rows = [dict(row) for row in conn.execute(query, params).fetchall()]
    if extension_filters:
        from bot.services.marketing_extensions import evaluate_audience_predicate

        for audience_filter in extension_filters:
            rows = [
                row
                for row in rows
                if evaluate_audience_predicate(
                    audience_filter["predicate"],
                    {
                        "contract_version": 1,
                        "user": {
                            "user_id": int(row["id"]),
                            "registered_at": str(row["created_at"]),
                        },
                        "params": dict(audience_filter.get("params") or {}),
                    },
                    execution=execution,
                )
            ]
    return rows


def get_users_for_typed_broadcast(value: Any = None, *, execution: ExecutionContext) -> list[int]:
    account_ids = [int(row["id"]) for row in resolve_broadcast_audience(value, execution=execution)]
    if not account_ids:
        return []
    with get_db() as conn:
        bindings = {
            int(row["id"]): int(row["telegram_id"])
            for row in conn.execute(
                "SELECT id, telegram_id FROM users WHERE telegram_id IS NOT NULL AND is_bot_blocked=0"
            ).fetchall()
        }
    return [bindings[user_id] for user_id in account_ids if user_id in bindings]


def count_users_for_typed_broadcast(value: Any = None, *, execution: ExecutionContext) -> int:
    return len(get_users_for_typed_broadcast(value, execution=execution))


def audience_hash(value: Any = None) -> str:
    contract = get_broadcast_audience_contract() if value is None else normalize_audience_contract(value)
    return hashlib.sha256(_json_dumps(contract).encode("utf-8")).hexdigest()


def recipient_ids_hash(recipient_ids: Sequence[int]) -> str:
    normalized = [int(value) for value in recipient_ids]
    return hashlib.sha256(_json_dumps(normalized).encode("utf-8")).hexdigest()


def save_broadcast_draft_snapshot(
    *,
    draft_id: str,
    content: Mapping[str, Any],
    style: Mapping[str, Any],
    audience: Any,
    created_by_user_id: int | None = None,
    status: str = "draft",
) -> dict[str, Any]:
    normalized_id = _key(draft_id, "draft_id")
    if status not in {"draft", "ready", "archived"}:
        raise ValueError("broadcast draft status is invalid")
    content_json = _json_dumps(_json_object(content, "content", maximum_bytes=131_072))
    style_json = _json_dumps(_json_object(style, "style", maximum_bytes=16_384))
    audience_json = _json_dumps(normalize_audience_contract(audience))
    with get_db() as conn:
        owner = None
        if created_by_user_id is not None:
            row = conn.execute("SELECT id FROM users WHERE id=?", (int(created_by_user_id),)).fetchone()
            owner = int(row["id"]) if row else None
        conn.execute(
            """
            INSERT INTO broadcast_drafts(
                draft_id, created_by_user_id, content_json, style_json,
                audience_json, status
            ) VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(draft_id) DO UPDATE SET
                content_json=excluded.content_json,
                style_json=excluded.style_json,
                audience_json=excluded.audience_json,
                status=excluded.status,
                revision=broadcast_drafts.revision + 1,
                updated_at=CURRENT_TIMESTAMP
            """,
            (normalized_id, owner, content_json, style_json, audience_json, status),
        )
        row = conn.execute("SELECT * FROM broadcast_drafts WHERE draft_id=?", (normalized_id,)).fetchone()
    return dict(row)


def create_broadcast_run_record(
    *,
    content: Mapping[str, Any],
    style: Mapping[str, Any],
    audience: Any,
    recipient_ids: Sequence[int],
    material_hash: str,
    config_revision: int,
    launched_by_user_id: int | None,
    draft_id: str | None = None,
    run_id: str | None = None,
) -> dict[str, Any]:
    recipients = [int(value) for value in recipient_ids]
    if not recipients:
        raise ValueError("zero-recipient broadcast cannot create a run")
    normalized_audience = normalize_audience_contract(audience)
    content_value = _json_object(content, "content", maximum_bytes=131_072)
    style_value = _json_object(style, "style", maximum_bytes=16_384)
    material = str(material_hash)
    if not re.fullmatch(r"[0-9a-f]{64}", material):
        raise ValueError("broadcast material hash is invalid")
    run_id = run_id or f"broadcast_{uuid.uuid4().hex}"
    if not re.fullmatch(r'broadcast_[0-9a-f]{32}', run_id):
        raise ValueError('invalid broadcast run identity')
    with get_db() as conn:
        actor = None
        if launched_by_user_id is not None:
            row = conn.execute("SELECT id FROM users WHERE id=?", (int(launched_by_user_id),)).fetchone()
            actor = int(row["id"]) if row else None
        cursor = conn.execute(
            """
            INSERT INTO broadcast_runs(
                run_id, draft_id, launched_by_user_id, config_revision,
                content_json, style_json, audience_json, material_hash,
                audience_hash, recipient_ids_hash, recipient_count
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                _key(draft_id, "draft_id") if draft_id else None,
                actor,
                max(int(config_revision), 0),
                _json_dumps(content_value),
                _json_dumps(style_value),
                _json_dumps(normalized_audience),
                material,
                audience_hash(normalized_audience),
                recipient_ids_hash(recipients),
                len(recipients),
            ),
        )
        row = conn.execute("SELECT * FROM broadcast_runs WHERE id=?", (int(cursor.lastrowid),)).fetchone()
    return dict(row)


def record_broadcast_delivery(run_id: str, outcome: str) -> dict[str, Any]:
    columns = {"sent": "sent_count", "failed": "failed_count", "blocked": "blocked_count"}
    column = columns.get(str(outcome))
    if column is None:
        raise ValueError("broadcast delivery outcome is invalid")
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        cursor = conn.execute(
            f"""
            UPDATE broadcast_runs SET {column}={column}+1,
                updated_at=CURRENT_TIMESTAMP
            WHERE run_id=? AND status='running'
              AND sent_count + failed_count + blocked_count < recipient_count
            """,
            (str(run_id),),
        )
        if cursor.rowcount != 1:
            raise ValueError("broadcast run is unavailable or already complete")
        row = conn.execute("SELECT * FROM broadcast_runs WHERE run_id=?", (str(run_id),)).fetchone()
    return dict(row)


def finish_broadcast_run_record(
    run_id: str,
    *,
    status: str,
    report: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    if status not in {"completed", "stopped", "failed"}:
        raise ValueError("broadcast final status is invalid")
    report_json = _json_dumps(_json_object(report or {}, "report", maximum_bytes=32_768))
    with get_db() as conn:
        conn.execute(
            """
            UPDATE broadcast_runs SET status=?, report_json=?,
                finished_at=CURRENT_TIMESTAMP, updated_at=CURRENT_TIMESTAMP
            WHERE run_id=? AND status='running'
            """,
            (status, report_json, str(run_id)),
        )
        row = conn.execute("SELECT * FROM broadcast_runs WHERE run_id=?", (str(run_id),)).fetchone()
    if row is None:
        raise KeyError("broadcast run not found")
    return dict(row)


def get_broadcast_run_record(run_id: str) -> dict[str, Any] | None:
    with get_db() as conn:
        row = conn.execute("SELECT * FROM broadcast_runs WHERE run_id=?", (str(run_id),)).fetchone()
    return dict(row) if row else None


def has_running_broadcast_runs() -> bool:
    """Report unfinished runs even if their legacy runtime flags were cleared."""
    with get_db() as conn:
        row = conn.execute("SELECT 1 FROM broadcast_runs WHERE status='running' LIMIT 1").fetchone()
    return row is not None


def stop_interrupted_broadcast_runs() -> int:
    """Close orphan runs after the caller has excluded a live sending loop."""
    report_json = _json_dumps({"reason": "interrupted_broadcast_reset"})
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        cursor = conn.execute(
            """
            UPDATE broadcast_runs SET status='stopped', report_json=?,
                finished_at=CURRENT_TIMESTAMP, updated_at=CURRENT_TIMESTAMP
            WHERE status='running'
            """,
            (report_json,),
        )
        return int(cursor.rowcount)


_EFFECTIVE_COUPON_STATUS = "CASE WHEN delivery.status='issued' AND delivery.expires_at IS NOT NULL AND delivery.expires_at<=CURRENT_TIMESTAMP THEN 'expired' ELSE delivery.status END"


def _coupon_projection(row):
    if row is None:
        return None
    result = dict(row)
    result['status'] = result.pop('effective_status')
    return result


def _coupon_row(conn: sqlite3.Connection, delivery_id: str) -> dict[str, Any] | None:
    row = conn.execute(
        f"""
        SELECT delivery.*, promo.code, {_EFFECTIVE_COUPON_STATUS} AS effective_status
        FROM coupon_deliveries delivery
        JOIN promo_codes promo ON promo.id=delivery.promo_code_id
        WHERE delivery.delivery_id=?
        """,
        (str(delivery_id),),
    ).fetchone()
    return _coupon_projection(row)


def _expire_issued_coupons(conn: sqlite3.Connection) -> int:
    cursor = conn.execute(
        """
        UPDATE coupon_deliveries
        SET status='expired', updated_at=CURRENT_TIMESTAMP
        WHERE status='issued' AND expires_at IS NOT NULL
          AND expires_at <= CURRENT_TIMESTAMP
        """
    )
    return max(int(cursor.rowcount), 0)


def expire_coupon_deliveries(*, limit=500):
    """Persist a bounded expiry batch during worker maintenance, never a read."""
    with get_db() as conn:
        conn.execute('BEGIN IMMEDIATE')
        cursor = conn.execute("UPDATE coupon_deliveries SET status='expired', updated_at=CURRENT_TIMESTAMP "
            "WHERE id IN (SELECT id FROM coupon_deliveries WHERE status='issued' AND expires_at<=CURRENT_TIMESTAMP "
            "ORDER BY expires_at, id LIMIT ?)", (min(max(int(limit), 1), 500),))
        return cursor.rowcount


def _marketing_execution(
    conn: sqlite3.Connection, *, recipient_user_id: int, fallback_id: str,
    source_order_id: int | None = None, execution: ExecutionContext | None = None,
) -> ExecutionContext:
    """Restore core-owned provenance and resolve the actual reward recipient."""
    from bot.application.context import ExecutionContext
    from bot.services.locale import recipient_execution_context

    if conn.execute("SELECT 1 FROM users WHERE id=?", (recipient_user_id,)).fetchone() is None:
        raise KeyError("marketing recipient not found")
    if source_order_id is not None:
        order = conn.execute(
            "SELECT execution_json, correlation_id FROM orders WHERE id=?", (source_order_id,),
        ).fetchone()
        if order is None:
            raise KeyError("marketing source Order not found")
        origin = ExecutionContext.from_record(json.loads(order["execution_json"]))
        origin = replace(
            origin, source=execution.source if execution is not None else origin.source,
            correlation_id=str(order["correlation_id"]),
        )
    else:
        origin = execution or ExecutionContext(
            actor_id=None, source="system", request_id=fallback_id, correlation_id=fallback_id,
        )
    return recipient_execution_context(origin, recipient_user_id)


def _issue_coupon_conn(
    conn: sqlite3.Connection,
    *,
    recipient_user_id: int | None,
    source_type: str,
    source_key: str,
    discount_percent: int,
    lifetime_seconds: int | None,
    scope_type: str = "global",
    scope_id: int | None = None,
    source_order_id: int | None = None,
    source_access_grant_id: int | None = None,
    campaign_key: str | None = None,
    code: str | None = None,
    metadata: Mapping[str, Any] | None = None,
    execution: ExecutionContext | None = None,
) -> tuple[dict[str, Any], bool]:
    source = str(source_type)
    if source not in _COUPON_SOURCE_TYPES:
        raise ValueError("coupon source type is invalid")
    normalized_source_key = str(source_key or "").strip()
    if not 1 <= len(normalized_source_key) <= 256:
        raise ValueError("coupon source key is invalid")
    discount = _bounded_int(discount_percent, "discount_percent", minimum=0, maximum=100)
    if scope_type not in {"global", "group", "product", "offer"}:
        raise ValueError("coupon scope type is invalid")
    normalized_scope_id = None if scope_type == "global" else _bounded_int(scope_id, "scope_id", minimum=1, maximum=2**63 - 1)
    if lifetime_seconds is not None:
        lifetime = _bounded_int(lifetime_seconds, "lifetime_seconds", minimum=60, maximum=10 * 365 * 86400)
        expires_at = _utc_text(datetime.now(timezone.utc) + timedelta(seconds=lifetime))
    else:
        lifetime = None
        expires_at = None
    metadata_value = _json_object(metadata or {}, "metadata", maximum_bytes=4096)
    existing = conn.execute(
        "SELECT delivery_id FROM coupon_deliveries WHERE source_type=? AND source_key=?",
        (source, normalized_source_key),
    ).fetchone()
    if existing:
        current = _coupon_row(conn, str(existing["delivery_id"]))
        if current is None:
            raise RuntimeError("idempotent coupon delivery disappeared")
        replay_fields = {
            "recipient_user_id": int(recipient_user_id) if recipient_user_id is not None else None,
            "source_order_id": int(source_order_id) if source_order_id is not None else None,
            "source_access_grant_id": int(source_access_grant_id) if source_access_grant_id is not None else None,
            "campaign_key": campaign_key,
            "discount_percent": discount,
            "scope_type": scope_type,
            "scope_id": normalized_scope_id,
            "lifetime_seconds": lifetime,
            "metadata_json": _json_dumps(metadata_value),
        }
        if any(current.get(field) != expected for field, expected in replay_fields.items()):
            raise ValueError("coupon idempotency key is bound to another request")
        if code and str(current.get("code") or "").upper() != str(code).strip().upper():
            raise ValueError("coupon idempotency key is bound to another code")
        return current, False
    normalized_code = str(code or "").strip().upper()
    if normalized_code and not re.fullmatch(r"[A-Z0-9][A-Z0-9_-]{3,63}", normalized_code):
        raise ValueError("coupon code is invalid")
    promo_id: int | None = None
    for _ in range(8):
        candidate = normalized_code or f"C-{uuid.uuid4().hex[:16].upper()}"
        try:
            cursor = conn.execute(
                """
                INSERT INTO promo_codes(
                    code, discount_percent, scope_type, scope_id,
                    expires_at, global_limit, is_active, is_archived
                ) VALUES (?, ?, ?, ?, ?, 1, 1, 0)
                """,
                (candidate, discount, scope_type, normalized_scope_id, expires_at),
            )
            promo_id = int(cursor.lastrowid)
            normalized_code = candidate
            break
        except sqlite3.IntegrityError:
            if code:
                raise
    if promo_id is None:
        raise RuntimeError("could not allocate a unique coupon code")
    delivery_id = f"coupon_{uuid.uuid4().hex}"
    cursor = conn.execute(
        """
        INSERT INTO coupon_deliveries(
            delivery_id, promo_code_id, recipient_user_id,
            source_type, source_key, source_order_id,
            source_access_grant_id, campaign_key, discount_percent,
            scope_type, scope_id, lifetime_seconds, expires_at, metadata_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            delivery_id,
            promo_id,
            recipient_user_id,
            source,
            normalized_source_key,
            source_order_id,
            source_access_grant_id,
            campaign_key,
            discount,
            scope_type,
            normalized_scope_id,
            lifetime,
            expires_at,
            _json_dumps(metadata_value),
        ),
    )
    del cursor
    current = _coupon_row(conn, delivery_id)
    if current is None:
        raise RuntimeError("created coupon delivery disappeared")
    if recipient_user_id is not None:
        recipient = conn.execute(
            "SELECT id FROM users WHERE id=?",
            (int(recipient_user_id),),
        ).fetchone()
        if recipient is not None:
            from bot.services.domain_events import create_domain_event
            from .db_events import insert_outbox_event_record

            continuation = _marketing_execution(
                conn, recipient_user_id=int(recipient_user_id), fallback_id=delivery_id,
                source_order_id=source_order_id, execution=execution,
            )
            event = create_domain_event(
                "coupon.issued",
                source_type="domain",
                chat=continuation.event_metadata(),
                actor={
                    "kind": "user",
                    "user_id": int(recipient_user_id),
                },
                subject={
                    "type": "coupon_delivery",
                    "key": delivery_id,
                    "status": "issued",
                },
                payload={
                    "delivery_id": delivery_id,
                    "code": normalized_code,
                    "discount_percent": discount,
                    "expires_at": expires_at,
                    "source_type": source,
                },
                correlation_id=continuation.correlation_id,
                idempotency_key=f"coupon.issued:{delivery_id}",
            )
            insert_outbox_event_record(event.to_record(), conn=conn)
    return current, True


def issue_coupon(
    *,
    recipient_user_id: int | None = None,
    source_type: str = "manual",
    source_key: str | None = None,
    discount_percent: int,
    lifetime_seconds: int | None = None,
    scope_type: str = "global",
    scope_id: int | None = None,
    code: str | None = None,
    metadata: Mapping[str, Any] | None = None,
    execution: ExecutionContext | None = None,
) -> tuple[dict[str, Any], bool]:
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        user_id = None if recipient_user_id is None else _bounded_int(
            recipient_user_id, "recipient_user_id", minimum=1, maximum=2**63 - 1,
        )
        if user_id is not None:
            row = conn.execute("SELECT 1 FROM users WHERE id=?", (int(user_id),)).fetchone()
            if row is None:
                raise KeyError("coupon recipient not found")
        return _issue_coupon_conn(
            conn,
            recipient_user_id=int(user_id) if user_id is not None else None,
            source_type=source_type,
            source_key=source_key or uuid.uuid4().hex,
            discount_percent=discount_percent,
            lifetime_seconds=lifetime_seconds,
            scope_type=scope_type,
            scope_id=scope_id,
            code=code,
            metadata=metadata,
            execution=execution,
        )


def issue_coupon_batch(
    recipient_user_ids: Sequence[int],
    *,
    batch_key: str,
    discount_percent: int,
    lifetime_seconds: int | None = None,
    scope_type: str = "global",
    scope_id: int | None = None,
    execution: ExecutionContext | None = None,
) -> list[dict[str, Any]]:
    normalized_batch = _key(batch_key, "batch_key")
    recipients = list(dict.fromkeys(
        _bounded_int(value, "recipient_user_id", minimum=1, maximum=2**63 - 1)
        for value in recipient_user_ids
    ))
    if not 1 <= len(recipients) <= 10_000:
        raise ValueError("coupon batch size is invalid")
    results: list[dict[str, Any]] = []
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        receipt = None
        if execution is not None:
            from .operation_receipts import OperationReceipt
            receipt = OperationReceipt(conn, 'coupons.batch', execution.require_actor(), normalized_batch,
                {'recipients': recipients, 'discount_percent': discount_percent, 'lifetime_seconds': lifetime_seconds,
                 'scope_type': scope_type, 'scope_id': scope_id})
            if receipt.replayed:
                return [{**row, 'created': False} for row in receipt.result]
        placeholders = ",".join("?" for _ in recipients)
        rows = conn.execute(
            f"SELECT id FROM users WHERE id IN ({placeholders})",
            recipients,
        ).fetchall()
        resolved_ids = {int(row["id"]) for row in rows}
        if len(resolved_ids) != len(recipients):
            raise KeyError("one or more coupon recipients were not found")
        for user_id in recipients:
            delivery, created = _issue_coupon_conn(
                conn,
                recipient_user_id=user_id,
                source_type="batch",
                execution=execution,
                source_key=f"{normalized_batch}:{user_id}",
                discount_percent=discount_percent,
                lifetime_seconds=lifetime_seconds,
                scope_type=scope_type,
                scope_id=scope_id,
                metadata={"batch_key": normalized_batch},
            )
            results.append({**delivery, "created": created})
        if receipt:
            receipt.complete(results)
    return results


def validate_coupon_reservation(
    conn: sqlite3.Connection,
    *,
    promo_code_id: int,
    user_id: int,
) -> dict[str, Any] | None:
    from .commerce_errors import PromoUnavailable
    _expire_issued_coupons(conn)
    row = conn.execute(
        "SELECT * FROM coupon_deliveries WHERE promo_code_id=?",
        (int(promo_code_id),),
    ).fetchone()
    if row is None:
        return None
    delivery = dict(row)
    if delivery.get("recipient_user_id") is not None and int(delivery["recipient_user_id"]) != int(user_id):
        raise PromoUnavailable("coupon is issued to another user")
    if delivery["status"] == "expired":
        raise PromoUnavailable("coupon has expired")
    if delivery["status"] != "issued":
        raise PromoUnavailable("coupon is not available")
    return delivery


def mark_coupon_reserved(conn: sqlite3.Connection, *, promo_code_id: int, order_id: int) -> None:
    conn.execute(
        """
        UPDATE coupon_deliveries SET status='reserved', reserved_order_id=?,
            reserved_at=CURRENT_TIMESTAMP, updated_at=CURRENT_TIMESTAMP
        WHERE promo_code_id=? AND status='issued'
        """,
        (int(order_id), int(promo_code_id)),
    )


def mark_coupon_redeemed(conn: sqlite3.Connection, *, order_id: int) -> None:
    conn.execute(
        """
        UPDATE coupon_deliveries SET status='redeemed', redeemed_order_id=?,
            redeemed_at=CURRENT_TIMESTAMP, updated_at=CURRENT_TIMESTAMP
        WHERE reserved_order_id=? AND status='reserved'
        """,
        (int(order_id), int(order_id)),
    )


def mark_coupon_released(conn: sqlite3.Connection, *, order_id: int) -> None:
    conn.execute(
        """
        UPDATE coupon_deliveries SET status='issued', reserved_order_id=NULL,
            reserved_at=NULL, updated_at=CURRENT_TIMESTAMP
        WHERE reserved_order_id=? AND status='reserved'
        """,
        (int(order_id),),
    )


def get_coupon_delivery(delivery_id: str) -> dict[str, Any] | None:
    with get_db() as conn:
        return _coupon_row(conn, delivery_id)


def list_coupon_deliveries(
    *,
    recipient_user_id: int | None = None,
    source_type: str | None = None,
    status: str | None = None,
    offset: int = 0,
    limit: int = 50,
) -> tuple[list[dict[str, Any]], int]:
    clauses: list[str] = []
    params: list[Any] = []
    if recipient_user_id is not None:
        clauses.append("delivery.recipient_user_id=?")
        params.append(int(recipient_user_id))
    if source_type is not None:
        if source_type not in _COUPON_SOURCE_TYPES:
            raise ValueError("coupon source type is invalid")
        clauses.append("delivery.source_type=?")
        params.append(source_type)
    if status is not None:
        if status not in {"issued", "reserved", "redeemed", "expired", "canceled"}:
            raise ValueError("coupon status is invalid")
        clauses.append(f"({_EFFECTIVE_COUPON_STATUS})=?")
        params.append(status)
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    safe_limit = min(max(int(limit), 1), 100)
    safe_offset = max(int(offset), 0)
    with get_db() as conn:
        conn.execute('BEGIN')
        total = int(conn.execute("SELECT COUNT(*) AS count FROM coupon_deliveries delivery" + where, params).fetchone()["count"])
        rows = conn.execute(
            f"SELECT delivery.*, promo.code, {_EFFECTIVE_COUPON_STATUS} AS effective_status FROM coupon_deliveries delivery JOIN promo_codes promo ON promo.id=delivery.promo_code_id"
            + where
            + " ORDER BY delivery.id DESC LIMIT ? OFFSET ?",
            (*params, safe_limit, safe_offset),
        ).fetchall()
    return [_coupon_projection(row) for row in rows], total


def ensure_referral_code(user_id: int) -> str:
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT id, referral_code FROM users WHERE id=?", (int(user_id),)).fetchone()
        if row is None:
            raise KeyError("referral user not found")
        if row["referral_code"]:
            return str(row["referral_code"])
        for _ in range(8):
            code = uuid.uuid4().hex[:16]
            try:
                conn.execute("UPDATE users SET referral_code=?, updated_at=CURRENT_TIMESTAMP WHERE id=? AND referral_code IS NULL", (code, int(row["id"])))
                return code
            except sqlite3.IntegrityError:
                continue
    raise RuntimeError("could not allocate a referral code")


def bind_referral(user_id: int, referral_code: str) -> tuple[dict[str, Any], bool]:
    code = str(referral_code or "").strip().casefold()
    if not re.fullmatch(r"[a-z0-9]{8,32}", code):
        raise ValueError("referral code is invalid")
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        user = conn.execute("SELECT * FROM users WHERE id=?", (int(user_id),)).fetchone()
        referrer = conn.execute("SELECT * FROM users WHERE referral_code=? COLLATE NOCASE", (code,)).fetchone()
        if referrer and referrer['merged_into_user_id'] is not None:
            from .db_account_merge import resolve_account_with_conn
            referrer = conn.execute('SELECT * FROM users WHERE id=?',
                (resolve_account_with_conn(conn, referrer['id']),)).fetchone()
        if user is None or referrer is None:
            raise KeyError("referral user or code not found")
        if int(user["id"]) == int(referrer["id"]):
            raise ValueError("self-referral is forbidden")
        if user["referred_by_user_id"] is not None:
            return dict(user), False
        if conn.execute(
            "SELECT 1 FROM orders WHERE user_id=? AND payment_status IN ('confirmed','not_required') LIMIT 1",
            (int(user["id"]),),
        ).fetchone():
            raise ValueError("referral cannot be bound after a completed purchase")
        cycle = conn.execute(
            """
            WITH RECURSIVE ancestors(user_id) AS (
                VALUES (?)
                UNION
                SELECT parent.referred_by_user_id
                FROM users parent
                JOIN ancestors current ON parent.id=current.user_id
                WHERE parent.referred_by_user_id IS NOT NULL
            )
            SELECT 1 FROM ancestors WHERE user_id=? LIMIT 1
            """,
            (int(referrer["id"]), int(user["id"])),
        ).fetchone()
        if cycle is not None:
            raise ValueError("referral cycle is forbidden")
        conn.execute(
            "UPDATE users SET referred_by_user_id=?, referral_bound_at=CURRENT_TIMESTAMP, updated_at=CURRENT_TIMESTAMP WHERE id=? AND referred_by_user_id IS NULL",
            (int(referrer["id"]), int(user["id"])),
        )
        result = conn.execute("SELECT * FROM users WHERE id=?", (int(user["id"]),)).fetchone()
    return dict(result), True


def list_referral_levels() -> list[dict[str, Any]]:
    with get_db() as conn:
        return [dict(row) for row in conn.execute("SELECT * FROM referral_levels ORDER BY level").fetchall()]


def _normalize_referral_level_update(
    level: int,
    values: Mapping[str, Any],
    current: Mapping[str, Any],
) -> dict[str, Any]:
    normalized_level = _bounded_int(level, "level", minimum=1, maximum=3)
    if not isinstance(values, Mapping):
        raise TypeError("referral level configuration must be an object")
    allowed = {
        "is_enabled",
        "reward_type",
        "coefficient_bps",
        "fixed_amount_minor",
        "coupon_discount_percent",
        "coupon_lifetime_seconds",
        "access_scope_key",
        "access_duration_seconds",
        "access_uses",
        "extension_policy_key",
        "notify_recipient",
        "configuration",
    }
    unknown = set(values) - allowed
    if unknown:
        raise ValueError(f"unsupported referral level fields: {sorted(unknown)}")
    reward_type = str(values.get("reward_type", current["reward_type"]))
    if reward_type not in _REFERRAL_REWARD_TYPES:
        raise ValueError("referral reward type is invalid")
    enabled_value = values.get("is_enabled", bool(current["is_enabled"]))
    notify_value = values.get(
        "notify_recipient", bool(current["notify_recipient"])
    )
    if not isinstance(enabled_value, bool):
        raise TypeError("is_enabled must be a boolean")
    if not isinstance(notify_value, bool):
        raise TypeError("notify_recipient must be a boolean")
    enabled = int(enabled_value)
    notify = int(notify_value)
    coefficient = _bounded_int(values.get("coefficient_bps", current["coefficient_bps"]), "coefficient_bps", minimum=0, maximum=10000)
    fixed = values.get("fixed_amount_minor", current["fixed_amount_minor"])
    fixed = None if fixed is None else _bounded_int(fixed, "fixed_amount_minor", minimum=1, maximum=10**15)
    coupon_discount = values.get("coupon_discount_percent", current["coupon_discount_percent"])
    coupon_discount = None if coupon_discount is None else _bounded_int(coupon_discount, "coupon_discount_percent", minimum=0, maximum=100)
    coupon_lifetime = values.get("coupon_lifetime_seconds", current["coupon_lifetime_seconds"])
    coupon_lifetime = None if coupon_lifetime is None else _bounded_int(coupon_lifetime, "coupon_lifetime_seconds", minimum=60, maximum=10 * 365 * 86400)
    access_scope = values.get("access_scope_key", current["access_scope_key"])
    access_scope = None if access_scope in {None, ""} else _key(access_scope, "access_scope_key")
    duration = values.get("access_duration_seconds", current["access_duration_seconds"])
    duration = None if duration is None else _bounded_int(duration, "access_duration_seconds", minimum=60, maximum=10 * 365 * 86400)
    uses = values.get("access_uses", current["access_uses"])
    uses = None if uses is None else _bounded_int(uses, "access_uses", minimum=1, maximum=10**9)
    policy = values.get("extension_policy_key", current["extension_policy_key"])
    policy = None if policy in {None, ""} else _key(policy, "extension_policy_key")
    configuration = _json_object(values.get("configuration", json.loads(current["configuration_json"])), "configuration", maximum_bytes=4096)
    required = {
        "balance_percent": coefficient > 0,
        "balance_fixed": fixed is not None,
        "coupon": coupon_discount is not None and coupon_lifetime is not None,
        "access_duration": access_scope is not None and duration is not None,
        "access_uses": access_scope is not None and uses is not None,
        "extension": policy is not None,
    }[reward_type]
    if enabled and not required:
        raise ValueError("enabled referral level has incomplete reward configuration")
    return {
        "level": normalized_level,
        "is_enabled": enabled,
        "reward_type": reward_type,
        "coefficient_bps": coefficient,
        "fixed_amount_minor": fixed,
        "coupon_discount_percent": coupon_discount,
        "coupon_lifetime_seconds": coupon_lifetime,
        "access_scope_key": access_scope,
        "access_duration_seconds": duration,
        "access_uses": uses,
        "extension_policy_key": policy,
        "notify_recipient": notify,
        "configuration_json": _json_dumps(configuration),
    }


def _update_referral_level(
    conn: sqlite3.Connection, normalized: Mapping[str, Any]
) -> None:
    conn.execute(
        """
        UPDATE referral_levels SET is_enabled=?, reward_type=?,
            coefficient_bps=?, fixed_amount_minor=?,
            coupon_discount_percent=?, coupon_lifetime_seconds=?,
            access_scope_key=?, access_duration_seconds=?, access_uses=?,
            extension_policy_key=?, notify_recipient=?, configuration_json=?,
            version=version+1, updated_at=CURRENT_TIMESTAMP
        WHERE level=?
        """,
        (
            normalized["is_enabled"],
            normalized["reward_type"],
            normalized["coefficient_bps"],
            normalized["fixed_amount_minor"],
            normalized["coupon_discount_percent"],
            normalized["coupon_lifetime_seconds"],
            normalized["access_scope_key"],
            normalized["access_duration_seconds"],
            normalized["access_uses"],
            normalized["extension_policy_key"],
            normalized["notify_recipient"],
            normalized["configuration_json"],
            normalized["level"],
        ),
    )


def configure_referral_level(level: int, values: Mapping[str, Any]) -> dict[str, Any]:
    normalized_level = _bounded_int(level, "level", minimum=1, maximum=3)
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        current = conn.execute(
            "SELECT * FROM referral_levels WHERE level=?", (normalized_level,)
        ).fetchone()
        if current is None:
            raise KeyError("referral level not found")
        normalized = _normalize_referral_level_update(
            normalized_level, values, dict(current)
        )
        _update_referral_level(conn, normalized)
        row = conn.execute("SELECT * FROM referral_levels WHERE level=?", (normalized_level,)).fetchone()
    return dict(row)


def configure_referral_program(
    *,
    enabled: bool,
    levels: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Atomically validate and replace the complete three-level program."""
    if not isinstance(enabled, bool):
        raise TypeError("program_enabled must be a boolean")
    if isinstance(levels, (str, bytes)) or not isinstance(levels, Sequence):
        raise TypeError("levels must be a list")
    by_level: dict[int, Mapping[str, Any]] = {}
    for raw in levels:
        if not isinstance(raw, Mapping):
            raise TypeError("referral level configuration must be an object")
        level = _bounded_int(raw.get("level"), "level", minimum=1, maximum=3)
        if level in by_level:
            raise ValueError("referral levels must be unique")
        by_level[level] = {key: value for key, value in raw.items() if key != "level"}
    if set(by_level) != {1, 2, 3}:
        raise ValueError("levels must configure levels 1, 2, and 3 exactly once")

    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        current_rows = {
            int(row["level"]): dict(row)
            for row in conn.execute(
                "SELECT * FROM referral_levels ORDER BY level"
            ).fetchall()
        }
        if set(current_rows) != {1, 2, 3}:
            raise RuntimeError("referral level catalog is incomplete")
        normalized = [
            _normalize_referral_level_update(
                level, by_level[level], current_rows[level]
            )
            for level in (1, 2, 3)
        ]
        for item in normalized:
            _update_referral_level(conn, item)
        conn.execute(
            """
            INSERT INTO settings(key, value)
            VALUES ('referral_program_enabled', ?)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value
            """,
            ("1" if enabled else "0",),
        )
        rows = [
            dict(row)
            for row in conn.execute(
                "SELECT * FROM referral_levels ORDER BY level"
            ).fetchall()
        ]
    return {"program_enabled": enabled, "levels": rows}


def _append_referral_balance(
    conn: sqlite3.Connection,
    *,
    user_id: int,
    currency: str,
    amount_minor: int,
    order_id: int,
    level: int,
) -> tuple[dict[str, Any], bool]:
    key = f"referral:{order_id}:{user_id}:{level}"
    existing = conn.execute(
        "SELECT * FROM balance_operations WHERE user_id=? AND currency=? AND idempotency_key=?",
        (int(user_id), str(currency), key),
    ).fetchone()
    if existing:
        return dict(existing), False
    current = int(
        conn.execute(
            "SELECT COALESCE(SUM(delta_minor),0) AS balance FROM balance_operations WHERE user_id=? AND currency=?",
            (int(user_id), str(currency)),
        ).fetchone()["balance"]
        or 0
    )
    cursor = conn.execute(
        """
        INSERT INTO balance_operations(
            operation_id, user_id, operation_type, currency, delta_minor,
            balance_after_minor, reference_type, reference_id, idempotency_key,
            metadata_json
        ) VALUES (?, ?, 'referral_reward', ?, ?, ?, 'order', ?, ?, ?)
        """,
        (
            f"bal_{uuid.uuid4().hex}",
            int(user_id),
            str(currency),
            int(amount_minor),
            current + int(amount_minor),
            str(order_id),
            key,
            _json_dumps({"level": int(level)}),
        ),
    )
    row = conn.execute("SELECT * FROM balance_operations WHERE id=?", (int(cursor.lastrowid),)).fetchone()
    return dict(row), True


def _create_referral_access(
    conn: sqlite3.Connection,
    *,
    beneficiary_user_id: int,
    order: Mapping[str, Any],
    level: int,
    scope_key: str,
    duration_seconds: int | None,
    uses: int | None,
) -> tuple[dict[str, Any], bool]:
    from bot.application.context import ExecutionContext
    from bot.services.access import _prepare_access_bundle
    from .db_access import create_access_bundle_record

    order_id = int(order["id"])
    grant, quotas, event = _prepare_access_bundle(
        execution=ExecutionContext.from_record(json.loads(order["execution_json"])),
        user_id=int(beneficiary_user_id), scope_key=scope_key,
        idempotency_key=f"referral:{order_id}:{beneficiary_user_id}:{level}",
        duration_seconds=duration_seconds, remaining_uses=uses,
        reference=f"referral-level-{level}", source_order_id=order_id,
        correlation_id=str(order["correlation_id"]),
        configuration={"source": "referral", "source_order_id": order_id, "level": int(level)},
    )
    record, _quotas, created = create_access_bundle_record(
        grant, quotas, granted_event_record=event, conn=conn,
    )
    return record, created


def _emit_referral_reward(
    conn: sqlite3.Connection, reward: Mapping[str, Any], *, execution: ExecutionContext | None = None,
) -> None:
    from bot.services.domain_events import create_domain_event
    from .db_events import insert_outbox_event_record

    continuation = _marketing_execution(
        conn, recipient_user_id=int(reward["beneficiary_user_id"]),
        source_order_id=int(reward["source_order_id"]),
        fallback_id=f"referral:{reward['id']}", execution=execution,
    )
    event = create_domain_event(
        "referral.rewarded", source_type="domain", chat=continuation.event_metadata(),
        actor={"kind": "user", "user_id": continuation.actor_id},
        subject={"type": "referral_reward", "key": str(reward["id"]), "status": "applied"},
        payload={
            "reward_id": int(reward["id"]), "level": int(reward["level"]),
            "reward_type": str(reward["reward_type"]), "amount_minor": reward["reward_amount_minor"],
            "currency": str(reward["currency"]),
            "notify_recipient": bool(json.loads(reward["metadata_json"])["notify_recipient"]),
        },
        correlation_id=continuation.correlation_id,
        idempotency_key=f"referral.rewarded:{int(reward['id'])}",
    )
    insert_outbox_event_record(event.to_record(), conn=conn)


def apply_paid_order_marketing_effects(
    conn: sqlite3.Connection,
    *,
    payment_intent_id: int,
    order_id: int,
) -> dict[str, Any]:
    """Apply auto-coupon and referral effects inside payment finalization."""
    order = conn.execute("SELECT * FROM orders WHERE id=?", (int(order_id),)).fetchone()
    if order is None or int(order["payable_amount_minor"]) <= 0:
        return {"auto_coupon": None, "referral_rewards": []}
    auto_coupon: dict[str, Any] | None = None
    if _setting_bool(conn, "auto_coupon_enabled"):
        discount = _bounded_int(_setting(conn, "auto_coupon_discount_percent", "10"), "auto_coupon_discount_percent", minimum=0, maximum=100)
        lifetime = _bounded_int(_setting(conn, "auto_coupon_lifetime_seconds", "2592000"), "auto_coupon_lifetime_seconds", minimum=60, maximum=10 * 365 * 86400)
        auto_coupon, created = _issue_coupon_conn(
            conn,
            recipient_user_id=int(order["user_id"]),
            source_type="positive_payment",
            source_key=f"order:{int(order_id)}",
            source_order_id=int(order_id),
            discount_percent=discount,
            lifetime_seconds=lifetime,
            metadata={"payment_intent_id": int(payment_intent_id)},
        )
        conn.execute(
            """
            INSERT OR IGNORE INTO payment_effects(
                payment_intent_id, effect_key, status, reference_type,
                reference_id, metadata_json
            ) VALUES (?, 'automatic_coupon', ?, 'coupon_delivery', ?, ?)
            """,
            (
                int(payment_intent_id),
                "applied" if created else "skipped",
                str(auto_coupon["delivery_id"]),
                _json_dumps({"reason": "created" if created else "already_created"}),
            ),
        )
    else:
        conn.execute(
            "INSERT OR IGNORE INTO payment_effects(payment_intent_id,effect_key,status,metadata_json) VALUES (?, 'automatic_coupon','skipped','{\"reason\":\"disabled\"}')",
            (int(payment_intent_id),),
        )

    rewards: list[dict[str, Any]] = []
    if not _setting_bool(conn, "referral_program_enabled"):
        return {"auto_coupon": auto_coupon, "referral_rewards": rewards}
    buyer = conn.execute("SELECT id, referred_by_user_id FROM users WHERE id=?", (int(order["user_id"]),)).fetchone()
    beneficiary_id = int(buyer["referred_by_user_id"]) if buyer and buyer["referred_by_user_id"] is not None else None
    visited = {int(order["user_id"])}
    for level in range(1, 4):
        if beneficiary_id is None or beneficiary_id in visited:
            break
        visited.add(beneficiary_id)
        level_row = conn.execute("SELECT * FROM referral_levels WHERE level=?", (level,)).fetchone()
        beneficiary = conn.execute("SELECT id, referred_by_user_id FROM users WHERE id=?", (beneficiary_id,)).fetchone()
        if level_row is None or beneficiary is None:
            break
        if int(level_row["is_enabled"]) != 1:
            beneficiary_id = int(beneficiary["referred_by_user_id"]) if beneficiary["referred_by_user_id"] is not None else None
            continue
        existing = conn.execute(
            "SELECT * FROM referral_stats WHERE source_order_id=? AND beneficiary_user_id=? AND level=?",
            (int(order_id), beneficiary_id, level),
        ).fetchone()
        if existing:
            rewards.append(dict(existing))
            beneficiary_id = int(beneficiary["referred_by_user_id"]) if beneficiary["referred_by_user_id"] is not None else None
            continue
        reward_type = str(level_row["reward_type"])
        amount: int | None = None
        status = "applied"
        reference_type: str | None = None
        reference_id: str | None = None
        error_code: str | None = None
        if reward_type == "balance_percent":
            amount = (int(order["payable_amount_minor"]) * int(level_row["coefficient_bps"])) // 10000
            if amount <= 0:
                status, error_code = "skipped", "zero_reward"
            else:
                operation, _ = _append_referral_balance(conn, user_id=beneficiary_id, currency=str(order["currency"]), amount_minor=amount, order_id=int(order_id), level=level)
                reference_type, reference_id = "balance_operation", str(operation["operation_id"])
        elif reward_type == "balance_fixed":
            amount = int(level_row["fixed_amount_minor"] or 0)
            if amount <= 0:
                status, error_code = "skipped", "invalid_configuration"
            else:
                operation, _ = _append_referral_balance(conn, user_id=beneficiary_id, currency=str(order["currency"]), amount_minor=amount, order_id=int(order_id), level=level)
                reference_type, reference_id = "balance_operation", str(operation["operation_id"])
        elif reward_type == "coupon":
            if level_row["coupon_discount_percent"] is None or level_row["coupon_lifetime_seconds"] is None:
                status, error_code = "skipped", "invalid_configuration"
            else:
                delivery, _ = _issue_coupon_conn(
                    conn,
                    recipient_user_id=beneficiary_id,
                    source_type="referral",
                    source_key=f"order:{int(order_id)}:user:{beneficiary_id}:level:{level}",
                    source_order_id=int(order_id),
                    discount_percent=int(level_row["coupon_discount_percent"]),
                    lifetime_seconds=int(level_row["coupon_lifetime_seconds"]),
                    metadata={"level": level, "referred_user_id": int(order["user_id"])},
                )
                reference_type, reference_id = "coupon_delivery", str(delivery["delivery_id"])
        elif reward_type in {"access_duration", "access_uses"}:
            scope = str(level_row["access_scope_key"] or "")
            duration = int(level_row["access_duration_seconds"]) if level_row["access_duration_seconds"] is not None else None
            uses = int(level_row["access_uses"]) if level_row["access_uses"] is not None else None
            if not scope or (reward_type == "access_duration" and duration is None) or (reward_type == "access_uses" and uses is None):
                status, error_code = "skipped", "invalid_configuration"
            else:
                grant, _ = _create_referral_access(conn, beneficiary_user_id=beneficiary_id, order=dict(order), level=level, scope_key=scope, duration_seconds=duration if reward_type == "access_duration" else None, uses=uses if reward_type == "access_uses" else None)
                reference_type, reference_id = "access_grant", str(grant["grant_id"])
        else:
            status = "pending"
            reference_type = "extension_policy"
            reference_id = str(level_row["extension_policy_key"] or "")
            if not reference_id:
                status, error_code = "skipped", "invalid_configuration"
        cursor = conn.execute(
            """
            INSERT INTO referral_stats(
                source_order_id, source_payment_intent_id, referred_user_id,
                beneficiary_user_id, level, reward_type, coefficient_bps,
                source_amount_minor, reward_amount_minor, currency, status,
                reference_type, reference_id, error_code, metadata_json,
                applied_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                      CASE WHEN ?='applied' THEN CURRENT_TIMESTAMP ELSE NULL END)
            """,
            (
                int(order_id),
                int(payment_intent_id),
                int(order["user_id"]),
                beneficiary_id,
                level,
                reward_type,
                int(level_row["coefficient_bps"]),
                int(order["payable_amount_minor"]),
                amount,
                str(order["currency"]),
                status,
                reference_type,
                reference_id,
                error_code,
                _json_dumps({"notify_recipient": bool(level_row["notify_recipient"])}),
                status,
            ),
        )
        stat = conn.execute("SELECT * FROM referral_stats WHERE id=?", (int(cursor.lastrowid),)).fetchone()
        rewards.append(dict(stat))
        if status == "applied":
            _emit_referral_reward(conn, dict(stat))
        conn.execute(
            """
            INSERT OR IGNORE INTO payment_effects(
                payment_intent_id, effect_key, status, amount_minor,
                currency, reference_type, reference_id, metadata_json
            ) VALUES (?, ?, ?, ?, ?, 'referral_stat', ?, ?)
            """,
            (
                int(payment_intent_id),
                f"referral_level_{level}",
                status if status in {"applied", "skipped", "failed"} else "applied",
                amount,
                str(order["currency"]),
                str(stat["id"]),
                _json_dumps({"reward_status": status}),
            ),
        )
        beneficiary_id = int(beneficiary["referred_by_user_id"]) if beneficiary["referred_by_user_id"] is not None else None
    return {"auto_coupon": auto_coupon, "referral_rewards": rewards}


def list_pending_referral_rewards(*, limit: int = 100) -> list[dict[str, Any]]:
    """Skip live/unknown invocations so they do not block later rewards."""
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT reward.* FROM referral_stats AS reward
            LEFT JOIN extension_core_operations AS operation
              ON operation.operation_id=json_extract(reward.metadata_json, '$.extension_operation_id')
            WHERE reward.status='pending' AND (
                operation.operation_id IS NULL
                OR operation.status IN ('succeeded','terminal_failed','retryable_failed')
                OR (operation.status='pending' AND operation.claim_expires_at <= CURRENT_TIMESTAMP)
            )
            ORDER BY reward.id LIMIT ?
            """,
            (min(max(int(limit), 1), 500),),
        ).fetchall()
    return [dict(row) for row in rows]


def referral_reward_execution(reward: Mapping[str, Any], *, execution: ExecutionContext) -> ExecutionContext:
    with get_db() as conn:
        return _marketing_execution(
            conn, recipient_user_id=int(reward["beneficiary_user_id"]),
            source_order_id=int(reward["source_order_id"]),
            fallback_id=f"referral:{reward['id']}", execution=execution,
        )


def record_referral_operation(reward_id: int, operation_id: str) -> None:
    with get_db() as conn:
        conn.execute(
            "UPDATE referral_stats SET metadata_json=json_set(metadata_json, "
            "'$.extension_operation_id', ?), updated_at=CURRENT_TIMESTAMP "
            "WHERE id=? AND status='pending'",
            (operation_id, int(reward_id)),
        )


def settle_referral_reward(reward_id: int, response: Mapping[str, Any], *,
                           execution: ExecutionContext, status: str) -> bool:
    """Finalize history and its success fact together, or retain an unknown outcome."""
    if status not in {"succeeded", "terminal_failed", "unknown"}:
        raise ValueError("invalid referral operation outcome")
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        saved = conn.execute("SELECT * FROM referral_stats WHERE id=?", (int(reward_id),)).fetchone()
        if saved is None or saved["status"] != "pending":
            return False
        row = dict(saved)
        if status != "succeeded":
            conn.execute(
                "UPDATE referral_stats SET status=?,error_code=?,updated_at=CURRENT_TIMESTAMP WHERE id=?",
                ("pending" if status == "unknown" else "failed",
                 "outcome_unknown" if status == "unknown" else str(response.get("reason") or "extension_failed")[:128],
                 int(reward_id)),
            )
            return status == "terminal_failed"
        metadata = json.loads(row["metadata_json"])
        metadata["extension_result"] = dict(response.get("metadata") or {})
        reference = str(response.get("reference") or row.get("reference_id") or "")[:256]
        conn.execute(
            "UPDATE referral_stats SET status='applied',reference_type='extension_reward',"
            "reference_id=?,metadata_json=?,error_code=NULL,applied_at=CURRENT_TIMESTAMP,"
            "updated_at=CURRENT_TIMESTAMP WHERE id=?",
            (reference, _json_dumps(metadata), int(reward_id)),
        )
        _emit_referral_reward(conn, row, execution=execution)
    return True


def list_referral_rewards(*, beneficiary_user_id: int | None = None,
                          offset: int = 0, limit: int = 50) -> tuple[list[dict[str, Any]], int]:
    """Page existing reward history without exposing extension result payloads."""
    where = "beneficiary_user_id=?" if beneficiary_user_id is not None else "1=1"
    params = (int(beneficiary_user_id),) if beneficiary_user_id is not None else ()
    with get_db() as conn:
        total = conn.execute(f"SELECT COUNT(*) FROM referral_stats WHERE {where}", params).fetchone()[0]
        rows = conn.execute(
            "SELECT id,source_order_id,beneficiary_user_id,level,reward_type,reward_amount_minor,"
            f"currency,status,created_at,applied_at,error_code FROM referral_stats WHERE {where} "
            "ORDER BY id DESC LIMIT ? OFFSET ?",
            (*params, min(max(int(limit), 1), 100), max(int(offset), 0)),
        ).fetchall()
    return [dict(row) for row in rows], int(total)


def get_referral_overview(user_id: int) -> dict[str, Any]:
    with get_db() as conn:
        user = conn.execute(
            "SELECT * FROM users WHERE id=?",
            (int(user_id),),
        ).fetchone()
        if user is None:
            raise KeyError("referral user not found")
        direct = int(conn.execute("SELECT COUNT(*) AS count FROM users WHERE referred_by_user_id=?", (int(user["id"]),)).fetchone()["count"])
        reward_rows = conn.execute(
            "SELECT status, currency, COUNT(*) AS count, COALESCE(SUM(reward_amount_minor),0) AS amount_minor FROM referral_stats WHERE beneficiary_user_id=? GROUP BY status,currency ORDER BY status,currency",
            (int(user["id"]),),
        ).fetchall()
    return {
        "referral_code": str(user["referral_code"] or ""),
        "referrer_user_id": user["referred_by_user_id"],
        "direct_referrals": direct,
        "rewards": [dict(row) for row in reward_rows],
    }


def normalize_lapsed_campaign(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise TypeError("lapsed access campaign must be an object")
    allowed = {
        "contract_version",
        "enabled",
        "campaign_key",
        "scope_key",
        "group_id",
        "delay_seconds",
        "discount_percent",
        "coupon_lifetime_seconds",
    }
    if set(value) - allowed:
        raise ValueError("lapsed access campaign contains unsupported fields")
    if value.get("contract_version") != 1:
        raise ValueError("lapsed access campaign version is unsupported")
    enabled = value.get("enabled", False)
    if not isinstance(enabled, bool):
        raise TypeError("lapsed access enabled must be a boolean")
    scope_raw = value.get("scope_key", "*")
    scope = "*" if scope_raw in {None, "", "*"} else _key(scope_raw, "scope_key")
    group = value.get("group_id")
    group_id = None if group is None else _bounded_int(group, "group_id", minimum=1, maximum=2**63 - 1)
    return {
        "contract_version": 1,
        "enabled": enabled,
        "campaign_key": _key(value.get("campaign_key") or "default", "campaign_key"),
        "scope_key": scope,
        "group_id": group_id,
        "delay_seconds": _bounded_int(value.get("delay_seconds", 86400), "delay_seconds", minimum=0, maximum=10 * 365 * 86400),
        "discount_percent": _bounded_int(value.get("discount_percent", 10), "discount_percent", minimum=0, maximum=100),
        "coupon_lifetime_seconds": _bounded_int(value.get("coupon_lifetime_seconds", 604800), "coupon_lifetime_seconds", minimum=60, maximum=10 * 365 * 86400),
    }


def get_lapsed_access_campaign() -> dict[str, Any]:
    fallback = {
        "contract_version": 1,
        "enabled": False,
        "campaign_key": "default",
        "scope_key": "*",
        "group_id": None,
        "delay_seconds": 86400,
        "discount_percent": 10,
        "coupon_lifetime_seconds": 604800,
    }
    with get_db() as conn:
        raw = _setting(conn, "lapsed_access_campaign_json", _json_dumps(fallback))
    try:
        return normalize_lapsed_campaign(json.loads(raw))
    except (TypeError, ValueError, json.JSONDecodeError):
        return normalize_lapsed_campaign(fallback)


def set_lapsed_access_campaign(value: Any) -> dict[str, Any]:
    campaign = normalize_lapsed_campaign(value)
    with get_db() as conn:
        conn.execute(
            "INSERT INTO settings(key,value) VALUES ('lapsed_access_campaign_json',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (_json_dumps(campaign),),
        )
    return campaign


def _lapsed_candidate_query(
    campaign: Mapping[str, Any],
) -> tuple[str, list[Any]]:
    clauses = [
        "grant.state='expired'",
        "grant.expires_at IS NOT NULL",
        "grant.expires_at <= datetime('now', ?)",
        "occurrence.event_id IS NULL",
    ]
    params: list[Any] = [f"-{int(campaign['delay_seconds'])} seconds"]
    if campaign["scope_key"] != "*":
        clauses.append("grant.scope_key=?")
        params.append(campaign["scope_key"])
    if campaign.get("group_id") is not None:
        clauses.append("item.group_id=?")
        params.append(int(campaign["group_id"]))
    query = (
        """
        FROM access_grants grant
        LEFT JOIN order_items AS item ON item.id=grant.source_order_item_id
        LEFT JOIN domain_event_outbox occurrence
          ON occurrence.event_type='marketing.lapsed_access_due'
         AND occurrence.idempotency_key=? || ':' || grant.id
        WHERE """
        + " AND ".join(clauses)
    )
    return query, [str(campaign["campaign_key"]), *params]


def _lapsed_candidates(conn: sqlite3.Connection, campaign: Mapping[str, Any], limit: int) -> list[sqlite3.Row]:
    query, params = _lapsed_candidate_query(campaign)
    return conn.execute(
        "SELECT grant.*, item.group_id "
        + query
        + " ORDER BY grant.expires_at, grant.id LIMIT ?",
        (*params, int(limit)),
    ).fetchall()


def _count_lapsed_candidates(
    conn: sqlite3.Connection, campaign: Mapping[str, Any]
) -> int:
    query, params = _lapsed_candidate_query(campaign)
    row = conn.execute("SELECT COUNT(*) AS count " + query, params).fetchone()
    return int(row["count"] or 0)


def _has_replacement_access(conn: sqlite3.Connection, candidate: Mapping[str, Any], campaign: Mapping[str, Any]) -> bool:
    clauses = [
        "user_id=?",
        "state='active'",
        "starts_at <= CURRENT_TIMESTAMP",
        "(expires_at IS NULL OR expires_at > CURRENT_TIMESTAMP)",
        "(remaining_uses IS NULL OR remaining_uses > 0)",
    ]
    params: list[Any] = [int(candidate["user_id"])]
    if campaign["scope_key"] != "*":
        clauses.append("scope_key=?")
        params.append(campaign["scope_key"])
    else:
        clauses.append("scope_key=?")
        params.append(str(candidate["scope_key"]))
    return conn.execute("SELECT 1 FROM access_grants WHERE " + " AND ".join(clauses) + " LIMIT 1", params).fetchone() is not None


def process_lapsed_access_campaign(*, limit: int = 100) -> dict[str, int]:
    """Record due occurrences independently of any coupon or selected reaction."""
    from bot.services.domain_events import create_domain_event
    from .db_events import insert_outbox_event_record

    campaign = get_lapsed_access_campaign()
    result = {"examined": 0, "queued": 0, "pending": 0}
    if not campaign["enabled"]:
        return result
    safe_limit = min(max(int(limit), 1), 500)
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        candidates = _lapsed_candidates(conn, campaign, safe_limit)
        result["examined"] = len(candidates)
        for raw in candidates:
            candidate = dict(raw)
            occurrence_key = f"{campaign['campaign_key']}:{int(candidate['id'])}"
            continuation = _marketing_execution(
                conn, recipient_user_id=int(candidate["user_id"]), fallback_id=occurrence_key,
                source_order_id=candidate.get("source_order_id"),
            )
            event = create_domain_event(
                "marketing.lapsed_access_due", source_type="scheduler",
                actor={"kind": "user", "user_id": int(candidate["user_id"])},
                chat=continuation.event_metadata(),
                subject={"type": "access_grant", "key": candidate["grant_id"]},
                payload={"access_id": int(candidate["id"]), "campaign": campaign},
                correlation_id=continuation.correlation_id, idempotency_key=occurrence_key,
            )
            _, created = insert_outbox_event_record(event.to_record(), conn=conn)
            result["queued"] += int(created)
        result["pending"] = _count_lapsed_candidates(conn, campaign)
    return result


def issue_lapsed_access_coupon(
    access_id: int, campaign: Mapping[str, Any], *, execution: ExecutionContext,
) -> tuple[dict[str, Any], bool] | None:
    """Check eligibility and assign the stock coupon in one transaction."""
    current_campaign = get_lapsed_access_campaign()
    if not current_campaign["enabled"] or current_campaign["campaign_key"] != campaign["campaign_key"]:
        return None
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT grant.* FROM access_grants grant JOIN users recipient ON recipient.id=grant.user_id "
            "WHERE grant.id=? AND grant.state='expired' AND recipient.is_banned=0 AND recipient.is_bot_blocked=0",
            (int(access_id),),
        ).fetchone()
        if row is None or _has_replacement_access(conn, row, campaign):
            return None
        return _issue_coupon_conn(
            conn, recipient_user_id=int(row["user_id"]), source_type="lapsed_access",
            source_key=f"{campaign['campaign_key']}:{int(row['id'])}", source_access_grant_id=int(row["id"]),
            campaign_key=campaign["campaign_key"], discount_percent=int(campaign["discount_percent"]),
            lifetime_seconds=int(campaign["coupon_lifetime_seconds"]),
            scope_type="group" if campaign.get("group_id") is not None else "global", scope_id=campaign.get("group_id"),
            metadata={"scope_key": row["scope_key"]}, execution=execution,
        )


def list_payment_coupon_notices(order_id: int) -> list[dict[str, Any]]:
    """Read the bounded coupons created by one newly finalized payment."""
    with get_db() as conn:
        rows = conn.execute(
            "SELECT delivery.*, promo.code FROM coupon_deliveries delivery "
            "JOIN promo_codes promo ON promo.id=delivery.promo_code_id "
            "WHERE delivery.source_order_id=? AND delivery.source_type IN ('positive_payment','referral') "
            "ORDER BY delivery.id", (int(order_id),),
        ).fetchall()
    return [dict(row) for row in rows]


def get_lapsed_campaign_stats() -> dict[str, Any]:
    campaign = get_lapsed_access_campaign()
    with get_db() as conn:
        conn.execute('BEGIN')
        rows = conn.execute(
            f"SELECT {_EFFECTIVE_COUPON_STATUS} AS effective_status, COUNT(*) AS count FROM coupon_deliveries delivery WHERE source_type='lapsed_access' AND campaign_key=? GROUP BY effective_status ORDER BY effective_status",
            (campaign["campaign_key"],),
        ).fetchall()
        pending = _count_lapsed_candidates(conn, campaign) if campaign["enabled"] else 0
        occurrences = conn.execute(
            "SELECT COALESCE(delivery.status,'pending') AS status, COUNT(*) AS count "
            "FROM domain_event_outbox event LEFT JOIN domain_event_deliveries delivery "
            "ON delivery.event_origin='outbox' AND delivery.event_id=event.event_id "
            "AND delivery.consumer_key='core.lapsed_access_campaign' "
            "WHERE event.event_type='marketing.lapsed_access_due' "
            "AND json_extract(event.payload_json,'$.campaign.campaign_key')=? "
            "GROUP BY COALESCE(delivery.status,'pending') ORDER BY status", (campaign["campaign_key"],),
        ).fetchall()
    return {"campaign": campaign, "deliveries": [_coupon_projection(row) for row in rows],
            "occurrences": [dict(row) for row in occurrences], "pending": pending}


__all__ = [
    'expire_coupon_deliveries',
    "AUDIENCE_CONTRACT_VERSION",
    "AUDIENCE_FILTER_TYPES",
    "DEFAULT_AUDIENCE_CONTRACT",
    "apply_paid_order_marketing_effects",
    "audience_hash",
    "bind_referral",
    "configure_referral_level",
    "configure_referral_program",
    "count_users_for_typed_broadcast",
    "create_broadcast_run_record",
    "ensure_referral_code",
    "finish_broadcast_run_record",
    "get_broadcast_audience_contract",
    "get_broadcast_run_record",
    "get_lapsed_access_campaign",
    "get_lapsed_campaign_stats",
    "get_referral_overview",
    "get_users_for_typed_broadcast",
    "has_running_broadcast_runs",
    "issue_coupon",
    "issue_coupon_batch",
    "list_coupon_deliveries",
    "get_coupon_delivery",
    "list_referral_levels",
    "list_referral_rewards",
    "mark_coupon_redeemed",
    "mark_coupon_released",
    "mark_coupon_reserved",
    "normalize_audience_contract",
    "normalize_lapsed_campaign",
    "process_lapsed_access_campaign",
    "list_pending_referral_rewards",
    "referral_reward_execution",
    "record_referral_operation",
    "settle_referral_reward",
    "recipient_ids_hash",
    "record_broadcast_delivery",
    "resolve_broadcast_audience",
    "save_broadcast_draft_snapshot",
    "set_broadcast_audience_contract",
    "set_lapsed_access_campaign",
    "stop_interrupted_broadcast_runs",
    "validate_coupon_reservation",
]
