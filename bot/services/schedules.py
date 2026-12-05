"""Timezone-aware schedule definitions, occurrence recovery, and dispatch."""

from __future__ import annotations
from bot.application.context import ExecutionContext
from bot.application.authorization import require_application_permission

import json
import re
import sqlite3
import uuid
from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from bot.services.domain_events import create_domain_event, normalize_event_type
from bot.services.workflow_definitions import normalize_workflow_key
from bot.worker.registry import get_job_handler_definition, normalize_job_type
from database.requests import (
    claim_scheduled_job_record,
    create_manual_schedule_occurrence_record,
    create_schedule_definition_record,
    get_schedule_definition,
    get_setting,
    get_scheduled_job,
    get_workflow_by_key,
    list_due_schedule_definitions,
    list_ready_scheduled_job_ids,
    list_schedule_definitions,
    list_scheduled_jobs,
    materialize_schedule_occurrences_record,
    recover_scheduled_job_claims,
    retry_scheduled_job_record,
    set_schedule_definition_status_record,
    settle_scheduled_job_record,
    update_schedule_definition_record,
)


MAX_SCHEDULE_JSON_BYTES = 131_072
DEFAULT_SCHEDULE_CATCH_UP = 20
SCHEDULE_DISPATCH_MAX_ATTEMPTS = 5
SCHEDULE_LEASE_SECONDS = 120

_SCHEDULE_KEY_RE = re.compile(r"^[a-z][a-z0-9_.-]{0,127}$")
_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}$")


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _aware_utc(value: datetime, field: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field} must be timezone-aware")
    return value.astimezone(timezone.utc).replace(microsecond=0)


def _utc_text(value: datetime) -> str:
    return _aware_utc(value, "UTC timestamp").strftime("%Y-%m-%d %H:%M:%S")


def _parse_persisted_utc(value: object) -> datetime:
    raw = str(value or "").strip()
    parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).replace(microsecond=0)


def normalize_schedule_key(value: object) -> str:
    normalized = str(value or "").strip().casefold()
    if not _SCHEDULE_KEY_RE.fullmatch(normalized):
        raise ValueError("invalid schedule_key")
    return normalized


def _identifier(value: object, field: str) -> str:
    normalized = str(value or "").strip()
    if not _IDENTIFIER_RE.fullmatch(normalized):
        raise ValueError(f"invalid {field}")
    return normalized


def _json_object(value: object, field: str, *, max_bytes: int = MAX_SCHEDULE_JSON_BYTES) -> tuple[dict[str, Any], str]:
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
    if len(encoded.encode("utf-8")) > max_bytes:
        raise ValueError(f"{field} exceeds its bounded size")
    decoded = json.loads(encoded)
    if not isinstance(decoded, dict):
        raise TypeError(f"{field} must be an object")
    return decoded, encoded


def _decode(value: object, field: str) -> dict[str, Any]:
    try:
        decoded = json.loads(str(value or "{}"))
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise ValueError(f"persisted {field} JSON is invalid") from exc
    if not isinstance(decoded, dict):
        raise ValueError(f"persisted {field} JSON is not an object")
    return decoded


def _timezone(value: object) -> str:
    normalized = str(value or "UTC").strip()
    if len(normalized) > 128:
        raise ValueError("schedule timezone is too long")
    try:
        ZoneInfo(normalized)
    except (ValueError, ZoneInfoNotFoundError) as exc:
        raise ValueError("schedule timezone must be a valid IANA name") from exc
    return normalized


def _parse_wall_datetime(value: object, timezone_name: str) -> datetime:
    raw = str(value or "").strip()
    if not raw or len(raw) > 64:
        raise ValueError("schedule datetime is required")
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("schedule datetime must use ISO 8601") from exc
    if parsed.tzinfo is None:
        zone = ZoneInfo(timezone_name)
        candidate = parsed.replace(tzinfo=zone, fold=0)
        round_trip = candidate.astimezone(timezone.utc).astimezone(zone).replace(tzinfo=None)
        if round_trip != parsed:
            raise ValueError("schedule datetime falls into a missing local-time interval")
        parsed = candidate
    return parsed.astimezone(timezone.utc).replace(microsecond=0)


def _cron_value(token: str, minimum: int, maximum: int, *, sunday_alias: bool = False) -> frozenset[int]:
    values: set[int] = set()
    for component in token.split(","):
        component = component.strip()
        if not component:
            raise ValueError("cron field contains an empty component")
        base, separator, step_raw = component.partition("/")
        step = int(step_raw) if separator else 1
        if step < 1 or step > maximum - minimum + 1:
            raise ValueError("cron step is outside its field range")
        if base == "*":
            start, end = minimum, maximum
        elif "-" in base:
            left, right = base.split("-", 1)
            start, end = int(left), int(right)
        else:
            start = end = int(base)
        allowed_max = 7 if sunday_alias else maximum
        if start < minimum or end > allowed_max or start > end:
            raise ValueError("cron value is outside its field range")
        for item in range(start, end + 1, step):
            values.add(0 if sunday_alias and item == 7 else item)
    if not values:
        raise ValueError("cron field selects no values")
    return frozenset(values)


def parse_cron_expression(value: object) -> dict[str, Any]:
    expression = " ".join(str(value or "").strip().split())
    parts = expression.split(" ")
    if len(parts) != 5 or len(expression) > 128:
        raise ValueError("cron expression must contain five bounded fields")
    minute, hour, day_of_month, month, day_of_week = parts
    return {
        "expression": expression,
        "minute": _cron_value(minute, 0, 59),
        "hour": _cron_value(hour, 0, 23),
        "day_of_month": _cron_value(day_of_month, 1, 31),
        "month": _cron_value(month, 1, 12),
        "day_of_week": _cron_value(day_of_week, 0, 6, sunday_alias=True),
        "day_of_month_wildcard": day_of_month == "*",
        "day_of_week_wildcard": day_of_week == "*",
    }


def _cron_matches(local: datetime, contract: Mapping[str, Any]) -> bool:
    if local.minute not in contract["minute"] or local.hour not in contract["hour"]:
        return False
    if local.month not in contract["month"]:
        return False
    day_match = local.day in contract["day_of_month"]
    cron_weekday = (local.weekday() + 1) % 7
    weekday_match = cron_weekday in contract["day_of_week"]
    if contract["day_of_month_wildcard"]:
        date_match = weekday_match
    elif contract["day_of_week_wildcard"]:
        date_match = day_match
    else:
        date_match = day_match or weekday_match
    return date_match


def next_cron_occurrence(
    expression: object,
    timezone_name: object,
    *,
    after: datetime,
) -> datetime:
    """Return the next matching UTC minute; DST gaps skip and folds repeat."""
    contract = parse_cron_expression(expression)
    zone = ZoneInfo(_timezone(timezone_name))
    cursor = _aware_utc(after, "cron cursor").replace(second=0) + timedelta(minutes=1)
    limit = cursor + timedelta(days=366 * 5)
    while cursor <= limit:
        if _cron_matches(cursor.astimezone(zone), contract):
            return cursor
        cursor += timedelta(minutes=1)
    raise ValueError("cron expression has no occurrence in the bounded horizon")


def normalize_schedule_contract(
    schedule_type: object,
    config: object,
    timezone_name: object,
    *,
    now: datetime | None = None,
) -> tuple[str, dict[str, Any], str, datetime]:
    kind = str(schedule_type or "").strip().casefold()
    if kind not in {"once", "delay", "interval", "cron"}:
        raise ValueError("unsupported schedule type")
    zone_name = _timezone(timezone_name)
    raw, _ = _json_object(config, "schedule config", max_bytes=16_384)
    current = _aware_utc(now, "schedule clock") if now is not None else _utc_now()
    if kind == "once":
        if set(raw) != {"run_at"}:
            raise ValueError("once schedule requires only run_at")
        run_at = _parse_wall_datetime(raw["run_at"], zone_name)
        normalized = {"run_at": run_at.isoformat()}
        next_run = max(run_at, current)
    elif kind == "delay":
        if set(raw) != {"delay_seconds"}:
            raise ValueError("delay schedule requires only delay_seconds")
        delay = raw["delay_seconds"]
        if isinstance(delay, bool) or not isinstance(delay, int) or not 0 <= delay <= 31_536_000:
            raise ValueError("schedule delay must be between 0 and 31536000 seconds")
        normalized = {"delay_seconds": int(delay)}
        next_run = current + timedelta(seconds=int(delay))
    elif kind == "interval":
        unknown = set(raw) - {"every_seconds", "start_at"}
        if unknown or "every_seconds" not in raw:
            raise ValueError("interval schedule requires every_seconds and optional start_at")
        every = raw["every_seconds"]
        if isinstance(every, bool) or not isinstance(every, int) or not 1 <= every <= 31_536_000:
            raise ValueError("schedule interval must be between 1 and 31536000 seconds")
        anchor = (
            _parse_wall_datetime(raw["start_at"], zone_name)
            if raw.get("start_at") is not None
            else current
        )
        normalized = {"every_seconds": int(every), "start_at": anchor.isoformat()}
        next_run = _next_interval(anchor, int(every), current - timedelta(seconds=1))
    else:
        if set(raw) != {"expression"}:
            raise ValueError("cron schedule requires only expression")
        contract = parse_cron_expression(raw["expression"])
        normalized = {"expression": contract["expression"]}
        next_run = next_cron_occurrence(
            contract["expression"], zone_name, after=current - timedelta(minutes=1)
        )
    return kind, normalized, zone_name, next_run


def _next_interval(anchor: datetime, seconds: int, after: datetime) -> datetime:
    anchor_utc = _aware_utc(anchor, "schedule anchor")
    after_utc = _aware_utc(after, "schedule cursor")
    if anchor_utc > after_utc:
        return anchor_utc
    elapsed = int((after_utc - anchor_utc).total_seconds())
    return anchor_utc + timedelta(seconds=(elapsed // seconds + 1) * seconds)


def next_schedule_occurrence(
    schedule_type: str,
    config: Mapping[str, Any],
    timezone_name: str,
    *,
    after: datetime,
) -> datetime | None:
    if schedule_type in {"once", "delay"}:
        return None
    if schedule_type == "interval":
        anchor = _parse_persisted_utc(config["start_at"])
        return _next_interval(anchor, int(config["every_seconds"]), after)
    if schedule_type == "cron":
        return next_cron_occurrence(config["expression"], timezone_name, after=after)
    raise ValueError("persisted schedule type is invalid")


def _normalize_target(target_type: object, config: object, *, execution: ExecutionContext, preserve_execution: bool = False) -> tuple[str, dict[str, Any], str]:
    kind = str(target_type or "").strip().casefold()
    raw, _ = _json_object(config, "schedule target")
    # Authorship authorizes configuration, never the later target execution.
    if not preserve_execution and execution.source not in {"worker", "system"}:
        from bot.services.locale import resolve_locale_context

        actor = raw.get("actor") or {}
        if not isinstance(actor, Mapping):
            raise TypeError("scheduled actor must be an object")
        actor_id = actor.get("user_id")
        if actor_id is not None:
            from database.requests import get_user_by_id

            if type(actor_id) is not int or actor_id <= 0 or get_user_by_id(actor_id) is None:
                raise ValueError("scheduled account is unavailable")
        preferences = resolve_locale_context(actor_id=actor_id)
        execution = ExecutionContext(
            actor_id, "system", "schedule.target", str(raw.get("correlation_id") or "schedule.target"),
            locale=preferences.locale, timezone=preferences.timezone,
            source_metadata=raw.get("chat") or {},
        )
    elif kind in {"workflow", "event"}:
        actor = raw.get("actor") or {}
        if not isinstance(actor, Mapping):
            raise TypeError("scheduled actor must be an object")
        execution = replace(execution, actor_id=actor.get("user_id"))
    if kind == "workflow":
        unknown = set(raw) - {
            "workflow_key",
            "actor",
            "chat",
            "subject",
            "context",
            "correlation_id",
        }
        if unknown:
            raise ValueError(f"unknown workflow schedule fields: {sorted(unknown)}")
        workflow_key = normalize_workflow_key(raw.get("workflow_key"))
        workflow = get_workflow_by_key(workflow_key)
        if workflow is None or workflow.get("status") != "active" or not workflow.get("active_revision_id"):
            raise ValueError("scheduled workflow is unavailable")
        actor, _ = _json_object(raw.get("actor"), "scheduled workflow actor", max_bytes=65_536)
        chat, _ = _json_object(raw.get("chat"), "scheduled workflow chat", max_bytes=65_536)
        subject, _ = _json_object(raw.get("subject"), "scheduled workflow subject", max_bytes=65_536)
        context, _ = _json_object(raw.get("context"), "scheduled workflow context", max_bytes=65_536)
        normalized = {
            "workflow_id": int(workflow["id"]),
            "workflow_key": workflow_key,
            "actor": actor,
            "chat": chat,
            "subject": subject,
            "context": context,
            "correlation_id": (
                _identifier(raw["correlation_id"], "schedule correlation id")
                if raw.get("correlation_id")
                else None
            ),
        }
    elif kind == "job":
        unknown = set(raw) - {
            "job_type",
            "payload",
            "priority",
            "timeout_seconds",
            "max_attempts",
            "correlation_id",
        }
        if unknown:
            raise ValueError(f"unknown job schedule fields: {sorted(unknown)}")
        job_type = normalize_job_type(raw.get("job_type"))
        definition = get_job_handler_definition(job_type)
        if definition is None:
            raise ValueError("scheduled background job type is unavailable")
        payload, _ = _json_object(raw.get("payload"), "scheduled job payload")
        if definition.owner_type == "extension":
            checked = definition.payload_validator({"contract_version": 1, "payload": payload, "execution": execution.to_record()})
            payload = dict(checked["payload"])
        else:
            payload = dict(definition.payload_validator(payload))
        priority = raw.get("priority", 0)
        timeout_seconds = raw.get("timeout_seconds", definition.default_timeout_seconds)
        max_attempts = raw.get("max_attempts", definition.default_max_attempts)
        if isinstance(priority, bool) or not isinstance(priority, int) or not -100 <= priority <= 100:
            raise ValueError("scheduled job priority is invalid")
        if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, int) or not 1 <= timeout_seconds <= 86400:
            raise ValueError("scheduled job timeout is invalid")
        if isinstance(max_attempts, bool) or not isinstance(max_attempts, int) or not 1 <= max_attempts <= 20:
            raise ValueError("scheduled job attempt limit is invalid")
        normalized = {
            "job_type": job_type,
            "payload": payload,
            "priority": int(priority),
            "timeout_seconds": int(timeout_seconds),
            "max_attempts": int(max_attempts),
            "correlation_id": (
                _identifier(raw["correlation_id"], "schedule correlation id")
                if raw.get("correlation_id")
                else None
            ),
        }
    elif kind == "event":
        unknown = set(raw) - {
            "event_type",
            "actor",
            "chat",
            "subject",
            "payload",
            "correlation_id",
        }
        if unknown:
            raise ValueError(f"unknown event schedule fields: {sorted(unknown)}")
        event_type = normalize_event_type(raw.get("event_type"))
        actor, _ = _json_object(raw.get("actor"), "scheduled event actor", max_bytes=65_536)
        chat, _ = _json_object(raw.get("chat"), "scheduled event chat", max_bytes=65_536)
        subject, _ = _json_object(raw.get("subject"), "scheduled event subject", max_bytes=65_536)
        payload, _ = _json_object(raw.get("payload"), "scheduled event payload")
        normalized = {
            "event_type": event_type,
            "actor": actor,
            "chat": chat,
            "subject": subject,
            "payload": payload,
            "correlation_id": (
                _identifier(raw["correlation_id"], "schedule correlation id")
                if raw.get("correlation_id")
                else None
            ),
        }
    else:
        raise ValueError("unsupported schedule target type")
    normalized["execution"] = execution.to_record()
    if kind in {"workflow", "event"}:
        normalized["actor"] = {"kind": "user" if execution.actor_id else "system", "user_id": execution.actor_id}
        normalized["chat"] = execution.event_metadata()
    _, encoded = _json_object(normalized, "normalized schedule target")
    return kind, normalized, encoded


def hydrate_schedule_definition(record: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if record is None:
        return None
    result = dict(record)
    result["schedule_config"] = _decode(result.get("schedule_config_json"), "schedule config")
    result["target_config"] = _decode(result.get("target_config_json"), "schedule target")
    return result


def hydrate_scheduled_job(record: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if record is None:
        return None
    result = dict(record)
    result["target_config"] = _decode(result.get("target_config_json"), "scheduled target")
    return result


def _authorize_schedule(execution: ExecutionContext, extension_owner: str | None, current=None) -> None:
    if extension_owner is None:
        require_application_permission(execution, "core.jobs.manage")
        return
    from bot.extensions.registry import require_capability
    from bot.extensions.runtime_context import CURRENT_EXTENSION, ensure_mutation_allowed, require_execution

    ensure_mutation_allowed("extension schedule")
    require_capability("jobs", extension_id=extension_owner)
    if CURRENT_EXTENSION.get() != extension_owner or require_execution() != execution:
        raise PermissionError("extension schedule requires its trusted invocation")
    if current is not None and (
        current["owner_type"] != "extension" or current["owner_id"] != extension_owner
        or current["created_by_user_id"] != execution.actor_id or current["is_system"]
    ):
        raise PermissionError("schedule belongs to another extension or actor")


def _extension_schedule_target(extension_owner: str | None, target_type, target_config) -> None:
    if extension_owner is None:
        return
    definition = get_job_handler_definition(str(target_config.get("job_type") or ""))
    if target_type != "job" or definition is None or definition.owner_type != "extension" or definition.owner_id != extension_owner:
        raise PermissionError("extension schedule must invoke its own registered job")


def create_schedule_definition(
    *,
    schedule_key: object,
    schedule_type: object,
    schedule_config: Mapping[str, Any],
    timezone_name: object = "UTC",
    misfire_policy: object = "coalesce",
    target_type: object,
    target_config: Mapping[str, Any],
    owner_type: str = "core",
    owner_id: str = "core.scheduler",
    is_system: bool = False,
    is_ephemeral: bool = False,
    status: str = "active",
    execution: ExecutionContext,
    now: datetime | None = None,
    _extension_owner: str | None = None,
) -> tuple[dict[str, Any], bool]:
    _authorize_schedule(execution, _extension_owner)
    if _extension_owner is not None and (owner_type != "extension" or owner_id != _extension_owner or is_system):
        raise PermissionError("invalid extension schedule owner")
    _extension_schedule_target(_extension_owner, target_type, target_config)
    normalized_key = normalize_schedule_key(schedule_key)
    normalized_owner_type = str(owner_type).strip().casefold()
    if normalized_owner_type not in {"core", "extension"}:
        raise ValueError("invalid schedule owner type")
    normalized_owner_id = normalize_schedule_key(owner_id)
    normalized_status = str(status).strip().casefold()
    if normalized_status not in {"active", "paused"}:
        raise ValueError("new schedule status must be active or paused")
    misfire = str(misfire_policy or "coalesce").strip().casefold()
    if misfire not in {"coalesce", "catch_up"}:
        raise ValueError("unsupported schedule misfire policy")
    kind, normalized_config, zone_name, next_run = normalize_schedule_contract(
        schedule_type, schedule_config, timezone_name, now=now
    )
    target_kind, _, target_json = _normalize_target(target_type, target_config, execution=execution, preserve_execution=_extension_owner is not None)
    _, config_json = _json_object(normalized_config, "normalized schedule config", max_bytes=16_384)
    created_by_user_id = execution.actor_id
    record = {
        "schedule_key": normalized_key,
        "owner_type": normalized_owner_type,
        "owner_id": normalized_owner_id,
        "is_system": bool(is_system),
        "is_ephemeral": bool(is_ephemeral),
        "status": normalized_status,
        "schedule_type": kind,
        "schedule_config_json": config_json,
        "timezone": zone_name,
        "misfire_policy": misfire,
        "target_type": target_kind,
        "target_config_json": target_json,
        "next_run_at": _utc_text(next_run) if normalized_status == "active" else None,
        "created_by_user_id": created_by_user_id,
    }
    stored, created = create_schedule_definition_record(record)
    if not created and kind == "interval" and not schedule_config.get("start_at") and stored["schedule_type"] == "interval":
        # An omitted anchor means the first creation time, including concurrent
        # creation and replay on a later day; it is not a request to move it.
        previous_config = json.loads(stored["schedule_config_json"])
        _, record["schedule_config_json"] = _json_object(
            {**normalized_config, "start_at": previous_config["start_at"]}, "normalized schedule config", max_bytes=16_384,
        )
    semantic = (
        "owner_type",
        "owner_id",
        "schedule_type",
        "schedule_config_json",
        "timezone",
        "misfire_policy",
        "target_type",
    )
    def target_semantics(value: Mapping[str, Any]) -> dict[str, Any]:
        target = json.loads(str(value["target_config_json"]))
        authority = ExecutionContext.from_record(target["execution"]).to_record()
        if target.get('actor', {}).get('user_id') is not None:
            from database.requests import resolve_account_id
            target['actor'] = {**target['actor'], 'user_id': resolve_account_id(target['actor']['user_id'])}
        authority.pop("request_id", None)
        authority.pop("correlation_id", None)
        if authority.get("resource_id") is None:
            # An incoming message is request identity unless it names a managed target.
            metadata = dict(authority.get("source_metadata") or {})
            metadata.pop("message_id", None)
            authority["source_metadata"] = metadata
        return {**target, "execution": authority}

    if (
        any(str(stored.get(key)) != str(record.get(key)) for key in semantic)
        or target_semantics(stored) != target_semantics(record)
        or bool(stored.get("is_system")) != bool(record.get("is_system"))
        or bool(stored.get("is_ephemeral")) != bool(record.get("is_ephemeral"))
    ):
        raise ValueError("schedule_key is already bound to another definition")
    return hydrate_schedule_definition(stored) or stored, created


def update_schedule_definition(
    schedule_id: int,
    patch: Mapping[str, Any],
    *,
    execution: ExecutionContext,
    now: datetime | None = None,
    _extension_owner: str | None = None,
    expected_version: int | None = None,
) -> dict[str, Any]:
    _authorize_schedule(execution, _extension_owner)
    if not isinstance(patch, Mapping):
        raise TypeError("schedule patch must be an object")
    current = hydrate_schedule_definition(get_schedule_definition(int(schedule_id)))
    if current is None:
        raise KeyError("schedule definition not found")
    if expected_version is not None and current['version'] != expected_version:
        raise RuntimeError('schedule definition changed concurrently')
    _authorize_schedule(execution, _extension_owner, current)
    _extension_schedule_target(_extension_owner, patch.get("target_type", current["target_type"]), patch.get("target_config", current["target_config"]))
    unknown = set(patch) - {
        "schedule_type",
        "schedule_config",
        "timezone",
        "misfire_policy",
        "target_type",
        "target_config",
        "status",
    }
    if unknown:
        raise ValueError(f"unknown schedule patch fields: {sorted(unknown)}")
    status = str(patch.get("status", current["status"])).strip().casefold()
    if status not in {"active", "paused", "archived"}:
        raise ValueError("unsupported schedule status")
    misfire = str(patch.get("misfire_policy", current["misfire_policy"])).strip().casefold()
    if misfire not in {"coalesce", "catch_up"}:
        raise ValueError("unsupported schedule misfire policy")
    kind, config, zone_name, next_run = normalize_schedule_contract(
        patch.get("schedule_type", current["schedule_type"]),
        patch.get("schedule_config", current["schedule_config"]),
        patch.get("timezone", current["timezone"]),
        now=now,
    )
    if "target_type" not in patch and "target_config" not in patch:
        target_kind, target_json = current["target_type"], current["target_config_json"]
    else:
        target_kind, _, target_json = _normalize_target(
            patch.get("target_type", current["target_type"]),
            patch.get("target_config", {key: value for key, value in current["target_config"].items() if key not in {"execution", "workflow_id"}}),
            execution=execution,
            preserve_execution=_extension_owner is not None,
        )
    _, config_json = _json_object(config, "normalized schedule config", max_bytes=16_384)
    semantic_changed = any(
        (
            kind != current["schedule_type"],
            config_json != current["schedule_config_json"],
            zone_name != current["timezone"],
            misfire != current["misfire_policy"],
            target_kind != current["target_type"],
            target_json != current["target_config_json"],
        )
    )
    record = {
        "status": status,
        "schedule_type": kind,
        "schedule_config_json": config_json,
        "timezone": zone_name,
        "misfire_policy": misfire,
        "target_type": target_kind,
        "target_config_json": target_json,
        "next_run_at": _utc_text(next_run) if status == "active" else None,
    }
    updated = update_schedule_definition_record(
        int(schedule_id),
        expected_version=int(current["version"]),
        record=record,
        replace_generation=semantic_changed,
    )
    if updated is None:
        raise RuntimeError("schedule definition changed concurrently")
    return hydrate_schedule_definition(updated) or updated


def set_schedule_status(
    schedule_id: int,
    status: str,
    *,
    execution: ExecutionContext,
    now: datetime | None = None,
    _extension_owner: str | None = None,
    expected_version: int | None = None,
) -> dict[str, Any]:
    _authorize_schedule(execution, _extension_owner)
    current = hydrate_schedule_definition(get_schedule_definition(int(schedule_id)))
    if current is None:
        raise KeyError("schedule definition not found")
    if expected_version is not None and current['version'] != expected_version:
        raise RuntimeError('schedule definition changed concurrently')
    _authorize_schedule(execution, _extension_owner, current)
    normalized = str(status).strip().casefold()
    if normalized not in {"active", "paused", "archived"}:
        raise ValueError("unsupported schedule status")
    next_run = None
    if normalized == "active":
        _, _, _, calculated = normalize_schedule_contract(
            current["schedule_type"],
            current["schedule_config"],
            current["timezone"],
            now=now,
        )
        next_run = _utc_text(calculated)
    updated = set_schedule_definition_status_record(
        int(schedule_id),
        normalized,
        expected_version=int(current["version"]),
        next_run_at=next_run,
    )
    if updated is None:
        raise RuntimeError("schedule definition changed concurrently")
    return hydrate_schedule_definition(updated) or updated


def list_schedule_records(
    *,
    status: str = "all",
    include_ephemeral: bool = True,
    offset: int = 0,
    limit: int = 50,
) -> tuple[list[dict[str, Any]], int]:
    rows, total = list_schedule_definitions(
        status=status,
        include_ephemeral=include_ephemeral,
        offset=offset,
        limit=limit,
    )
    return [hydrate_schedule_definition(item) or item for item in rows], total


def get_schedule_detail(schedule_id: int) -> dict[str, Any] | None:
    result = hydrate_schedule_definition(get_schedule_definition(int(schedule_id)))
    if result is None:
        return None
    occurrences, total = list_scheduled_jobs(
        schedule_definition_id=int(schedule_id), offset=0, limit=50
    )
    result["occurrences"] = [hydrate_scheduled_job(item) or item for item in occurrences]
    result["occurrence_count"] = total
    return result


def materialize_due_schedules(*, limit: int = 100, now: datetime | None = None) -> dict[str, int]:
    current = _aware_utc(now, "scheduler clock") if now is not None else _utc_now()
    counts = {"examined": 0, "created": 0, "lost_race": 0}
    remaining = max(1, min(int(limit), 500))
    catch_up_limit = _scheduler_setting("scheduler_catch_up_limit", DEFAULT_SCHEDULE_CATCH_UP, 100)
    for raw in list_due_schedule_definitions(limit=remaining, due_at=_utc_text(current)):
        if remaining <= 0:
            break
        counts["examined"] += 1
        definition = hydrate_schedule_definition(raw) or raw
        scheduled_for = _parse_persisted_utc(definition["next_run_at"])
        complete = definition["schedule_type"] in {"once", "delay"}
        catching_up = definition["misfire_policy"] == "catch_up" and scheduled_for < current
        batch_limit = catch_up_limit if catching_up and not complete else 1
        occurrences: list[dict[str, str]] = []
        while scheduled_for is not None and scheduled_for <= current:
            occurrences.append({
                "occurrence_id": uuid.uuid5(
                    uuid.NAMESPACE_URL,
                    f"gimnast:schedule:{definition['id']}:{definition['generation']}:{_utc_text(scheduled_for)}",
                ).hex,
                "scheduled_for": _utc_text(scheduled_for),
            })
            next_run = next_schedule_occurrence(
                str(definition["schedule_type"]), definition["schedule_config"],
                str(definition["timezone"]),
                after=current if len(occurrences) >= batch_limit else scheduled_for,
            )
            scheduled_for = next_run
        created = materialize_schedule_occurrences_record(
            int(definition["id"]), expected_version=int(definition["version"]),
            occurrences=occurrences,
            next_run_at=_utc_text(next_run) if next_run is not None else None,
            complete_definition=complete, is_catch_up=catching_up,
        )
        remaining -= max(created, 1)
        counts["created"] += created
        counts["lost_race"] += int(created == 0)
    return counts


def _scheduler_setting(key: str, default: int, maximum: int) -> int:
    try:
        value = int(get_setting(key, str(default)))
    except (TypeError, ValueError):
        return default
    return min(max(value, 1), maximum)


def _schedule_trigger_event(
    occurrence: Mapping[str, Any],
    definition: Mapping[str, Any],
    target: Mapping[str, Any],
) -> dict[str, Any]:
    occurrence_id = str(occurrence["occurrence_id"])
    correlation = target.get("correlation_id") or occurrence_id
    payload: dict[str, Any] = {
        "schedule_definition_id": int(definition["id"]),
        "schedule_key": str(definition["schedule_key"]),
        "schedule_occurrence_id": occurrence_id,
        "scheduled_for": str(occurrence["scheduled_for"]),
        "target_type": str(occurrence["target_type"]),
    }
    if occurrence["target_type"] == "workflow":
        payload.update(
            {
                "target_workflow_id": int(target["workflow_id"]),
                "target_workflow_key": str(target["workflow_key"]),
                "workflow_context": dict(target.get("context") or {}),
            }
        )
    envelope = create_domain_event(
        "schedule.triggered",
        source_type="scheduler",
        actor=target.get("actor"),
        chat=target.get("chat"),
        subject=target.get("subject")
        or {
            "type": "bounded",
            "key": occurrence_id,
        },
        payload=payload,
        correlation_id=correlation,
        idempotency_key=f"schedule.triggered:{occurrence_id}",
        event_id=uuid.uuid5(
            uuid.NAMESPACE_URL, f"gimnast:schedule-event:{occurrence_id}"
        ).hex,
        occurred_at=str(occurrence["scheduled_for"]),
    )
    return envelope.to_record()


def _scheduled_background_job_record(
    occurrence: Mapping[str, Any],
    target: Mapping[str, Any],
) -> dict[str, Any]:
    definition = get_job_handler_definition(target["job_type"])
    if definition is None:
        raise ValueError("scheduled job handler is unavailable")
    raw_payload, _ = _json_object(target.get("payload"), "scheduled job payload")
    execution = ExecutionContext.from_record(target["execution"])
    if definition.owner_type == "extension":
        raw_payload = {"contract_version": 1, "payload": raw_payload, "execution": execution.to_record()}
    normalized_payload = definition.payload_validator(raw_payload)
    _, payload_json = _json_object(normalized_payload, "scheduled job payload")
    occurrence_id = str(occurrence["occurrence_id"])
    job_id = uuid.uuid5(
        uuid.NAMESPACE_URL,
        f"gimnast:scheduled-job:{occurrence_id}:{definition.job_type}",
    ).hex
    return {
        "job_id": job_id,
        "owner_type": definition.owner_type,
        "owner_id": definition.owner_id,
        "job_type": definition.job_type,
        "payload_version": definition.payload_version,
        "payload_json": payload_json,
        "execution_json": json.dumps(execution.to_record(), sort_keys=True, allow_nan=False),
        "priority": int(target["priority"]),
        "idempotency_key": f"schedule:{occurrence_id}:{definition.job_type}",
        "max_attempts": int(target["max_attempts"]),
        "timeout_seconds": int(target["timeout_seconds"]),
        "owner_concurrency_limit": definition.concurrency_limit,
        "correlation_id": target.get("correlation_id") or execution.correlation_id,
        "schedule_occurrence_id": occurrence_id,
    }


def _scheduled_target_event(
    occurrence: Mapping[str, Any],
    target: Mapping[str, Any],
) -> dict[str, Any]:
    occurrence_id = str(occurrence["occurrence_id"])
    event_type = str(target["event_type"])
    envelope = create_domain_event(
        event_type,
        source_type="scheduler",
        actor=target.get("actor"),
        chat=target.get("chat"),
        subject=target.get("subject"),
        payload={
            **dict(target.get("payload") or {}),
            "schedule_occurrence_id": occurrence_id,
        },
        correlation_id=target.get("correlation_id") or occurrence_id,
        idempotency_key=f"schedule:{occurrence_id}:event:{event_type}",
        event_id=uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"gimnast:scheduled-domain-event:{occurrence_id}:{event_type}",
        ).hex,
        occurred_at=str(occurrence["scheduled_for"]),
    )
    return envelope.to_record()


def process_scheduled_job(occurrence_id: str) -> dict[str, Any] | None:
    current = hydrate_scheduled_job(get_scheduled_job(str(occurrence_id)))
    if current is None or current["status"] in {"dispatched", "terminal_failed", "canceled"}:
        return current
    token = uuid.uuid4().hex
    claimed_raw = claim_scheduled_job_record(
        str(occurrence_id),
        expected_version=int(current["version"]),
        claim_token=token,
        lease_seconds=SCHEDULE_LEASE_SECONDS,
        pacing_seconds=_scheduler_setting("worker_poll_interval_seconds", 1, 60),
    )
    if claimed_raw is None:
        return hydrate_scheduled_job(get_scheduled_job(str(occurrence_id)))
    claimed = hydrate_scheduled_job(claimed_raw) or claimed_raw
    definition = hydrate_schedule_definition(
        get_schedule_definition(int(claimed["schedule_definition_id"]))
    )
    if definition is None:
        raise RuntimeError("scheduled definition disappeared")
    try:
        try:
            target = claimed["target_config"]
            events = [_schedule_trigger_event(claimed, definition, target)]
            job_record = None
            if claimed["target_type"] == "job":
                job_record = _scheduled_background_job_record(claimed, target)
            elif claimed["target_type"] == "event":
                events.append(_scheduled_target_event(claimed, target))
            elif claimed["target_type"] != "workflow":
                raise ValueError("scheduled target type is invalid")
        except (OSError, sqlite3.OperationalError):
            raise
        except Exception as exc:
            # No target effect exists yet; a validator failure is terminal input failure.
            failed = settle_scheduled_job_record(
                str(occurrence_id),
                expected_version=int(claimed["version"]),
                claim_token=token,
                status="terminal_failed",
                error_code="invalid_schedule_target",
                error_detail=type(exc).__name__,
            )
            return hydrate_scheduled_job(failed) if failed else None
        settled = settle_scheduled_job_record(
            str(occurrence_id),
            expected_version=int(claimed["version"]),
            claim_token=token,
            status="dispatched",
            event_records=events,
            background_job_record=job_record,
        )
    except (OSError, sqlite3.OperationalError) as exc:
        terminal = int(claimed["attempts"]) >= SCHEDULE_DISPATCH_MAX_ATTEMPTS
        settled = settle_scheduled_job_record(
            str(occurrence_id),
            expected_version=int(claimed["version"]),
            claim_token=token,
            status="terminal_failed" if terminal else "retryable_failed",
            error_code="schedule_dispatch_failed",
            error_detail=type(exc).__name__,
            retry_delay_seconds=min(2 ** int(claimed["attempts"]), 300),
        )
    return hydrate_scheduled_job(settled) if settled else None


def process_ready_schedules(*, limit: int = 100, now: datetime | None = None) -> dict[str, Any]:
    materialized = materialize_due_schedules(limit=limit, now=now)
    counts = {"examined": 0, "dispatched": 0, "retryable_failed": 0, "terminal_failed": 0}
    for occurrence_id in list_ready_scheduled_job_ids(limit=limit):
        counts["examined"] += 1
        result = process_scheduled_job(occurrence_id)
        if result and result.get("status") in counts:
            counts[str(result["status"])] += 1
    return {"materialized": materialized, "dispatch": counts}


def recover_schedule_runtime(*, limit: int = 100) -> dict[str, Any]:
    recovered = recover_scheduled_job_claims(
        max_attempts=SCHEDULE_DISPATCH_MAX_ATTEMPTS, limit=limit,
    )
    processed = process_ready_schedules(limit=limit)
    return {"recovered": recovered, "processed": processed}


def retry_scheduled_job(occurrence_id: str, *, execution: ExecutionContext) -> dict[str, Any]:
    require_application_permission(execution, "core.jobs.manage")
    updated = retry_scheduled_job_record(str(occurrence_id))
    if updated is None:
        raise ValueError("scheduled occurrence is not retryable")
    return hydrate_scheduled_job(updated) or updated


def run_schedule_now(
    schedule_id: int,
    *,
    execution: ExecutionContext,
    idempotency_key: object,
    now: datetime | None = None,
) -> tuple[dict[str, Any], bool]:
    require_application_permission(execution, "core.jobs.manage")
    definition = get_schedule_definition(int(schedule_id))
    if definition is None:
        raise KeyError("schedule definition not found")
    if definition["status"] in {"archived", "completed"}:
        raise ValueError("inactive terminal schedule cannot be run manually")
    key = _identifier(idempotency_key, "manual schedule idempotency key")
    occurrence_id = uuid.uuid5(
        uuid.NAMESPACE_URL,
        f"gimnast:manual-schedule:{schedule_id}:{key}",
    ).hex
    stored, created = create_manual_schedule_occurrence_record(
        int(schedule_id),
        occurrence_id=occurrence_id,
        scheduled_for=_utc_text(now or _utc_now()),
    )
    return hydrate_scheduled_job(stored) or stored, created


def schedule_workflow_once(
    workflow_key: object,
    *,
    delay_seconds: int,
    idempotency_key: object,
    execution: ExecutionContext,
    subject: Mapping[str, Any] | None = None,
    context: Mapping[str, Any] | None = None,
) -> tuple[dict[str, Any], bool]:
    require_application_permission(execution, "core.jobs.manage")
    normalized_idempotency = _identifier(
        idempotency_key, "workflow schedule idempotency key"
    )
    key_hash = uuid.uuid5(
        uuid.NAMESPACE_URL,
        f"gimnast:workflow-schedule:{normalized_idempotency}",
    ).hex
    return create_schedule_definition(
        execution=replace(execution, source="system"),
        schedule_key=f"runtime.workflow.{key_hash}",
        schedule_type="delay",
        schedule_config={"delay_seconds": int(delay_seconds)},
        timezone_name="UTC",
        misfire_policy="coalesce",
        target_type="workflow",
        target_config={
            "workflow_key": normalize_workflow_key(workflow_key),
            "actor": {"kind": "user" if execution.actor_id else "system", "user_id": execution.actor_id},
            "chat": execution.event_metadata(),
            "subject": dict(subject or {}),
            "context": dict(context or {}),
            "correlation_id": execution.correlation_id,
        },
        owner_type="core",
        owner_id="core.workflows",
        is_system=True,
        is_ephemeral=True,
    )


__all__ = [
    "DEFAULT_SCHEDULE_CATCH_UP",
    "SCHEDULE_DISPATCH_MAX_ATTEMPTS",
    "SCHEDULE_LEASE_SECONDS",
    "create_schedule_definition",
    "get_schedule_detail",
    "hydrate_schedule_definition",
    "hydrate_scheduled_job",
    "list_schedule_records",
    "materialize_due_schedules",
    "next_cron_occurrence",
    "next_schedule_occurrence",
    "normalize_schedule_contract",
    "normalize_schedule_key",
    "parse_cron_expression",
    "process_ready_schedules",
    "process_scheduled_job",
    "recover_schedule_runtime",
    "retry_scheduled_job",
    "run_schedule_now",
    "schedule_workflow_once",
    "set_schedule_status",
    "update_schedule_definition",
]
