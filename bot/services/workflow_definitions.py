"""Validated immutable workflow definitions and publication policy."""

from __future__ import annotations
from bot.application.context import ExecutionContext
from bot.application.authorization import require_application_permission

import hashlib
import json
import re
from collections.abc import Mapping
from typing import Any

from bot.services.domain_events import normalize_event_type
from bot.services.form_definitions import (
    decode_localized_text,
    normalize_localized_text,
    resolve_localized_text,
)
from bot.services.workflow_actions import normalize_workflow_action_config
from bot.services.workflow_conditions import normalize_workflow_condition, workflow_form_answer_steps
from database.requests import (
    clone_workflow_revision_record,
    create_workflow_record,
    delete_workflow_step_record,
    get_workflow,
    get_workflow_by_key,
    get_workflow_revision,
    get_workflow_step,
    get_workflow_steps,
    list_workflow_revisions,
    list_workflows,
    publish_workflow_revision_record,
    set_workflow_status,
    update_workflow_revision_record,
    upsert_workflow_step_record,
)


WORKFLOW_TRIGGER_TYPES = frozenset(
    {
        "manual",
        "telegram_action",
        "form_completed",
        "payment_confirmation",
        "event",
        "schedule",
        "background_job",
    }
)
MAX_WORKFLOW_STEPS = 200

_WORKFLOW_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_OWNER_RE = re.compile(r"^[a-z][a-z0-9_.-]{0,127}$")
_STEP_KEY_RE = re.compile(r"^[a-z][a-z0-9_.-]{0,127}$")


def normalize_workflow_key(value: object, *, field: str = "workflow_key") -> str:
    normalized = str(value or "").strip().casefold()
    if not _WORKFLOW_KEY_RE.fullmatch(normalized):
        raise ValueError(f"invalid {field}")
    return normalized


def _owner_id(value: object) -> str:
    normalized = str(value or "").strip().casefold()
    if not _OWNER_RE.fullmatch(normalized):
        raise ValueError("invalid workflow owner_id")
    return normalized


def _step_key(value: object, field: str, *, required: bool = True) -> str | None:
    normalized = str(value or "").strip().casefold()
    if not normalized and not required:
        return None
    if not _STEP_KEY_RE.fullmatch(normalized):
        raise ValueError(f"invalid {field}")
    return normalized


def _json_object(value: object, field: str, *, max_bytes: int = 65_536) -> str:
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
    return encoded


def _decode(value: object, fallback: Any) -> Any:
    try:
        decoded = json.loads(str(value)) if isinstance(value, str) else value
    except (TypeError, ValueError, json.JSONDecodeError):
        return fallback
    return decoded


def normalize_workflow_trigger(
    trigger_type: object,
    config: object,
) -> tuple[str, str]:
    trigger = str(trigger_type or "manual").strip().casefold()
    if trigger not in WORKFLOW_TRIGGER_TYPES:
        raise ValueError("unsupported workflow trigger type")
    raw = dict(_decode(_json_object(config, "workflow trigger config"), {}))
    normalized: dict[str, Any]
    if trigger in {"manual", "telegram_action"}:
        if raw:
            raise ValueError(f"{trigger} trigger does not accept configuration")
        normalized = {}
    elif trigger == "form_completed":
        unknown = set(raw) - {"form_key", "form_id"}
        if unknown:
            raise ValueError(f"unknown form trigger fields: {sorted(unknown)}")
        normalized = {}
        if raw.get("form_key") is not None:
            normalized["form_key"] = normalize_workflow_key(
                raw["form_key"], field="trigger form_key"
            )
        if raw.get("form_id") is not None:
            if isinstance(raw["form_id"], bool) or int(raw["form_id"]) < 1:
                raise ValueError("trigger form_id must be positive")
            normalized["form_id"] = int(raw["form_id"])
    elif trigger == "event":
        unknown = set(raw) - {"event_type", "event_types"}
        if unknown:
            raise ValueError(f"unknown event trigger fields: {sorted(unknown)}")
        values: list[object] = []
        if raw.get("event_type") is not None:
            values.append(raw["event_type"])
        if raw.get("event_types") is not None:
            if not isinstance(raw["event_types"], list):
                raise TypeError("event_types must be a list")
            values.extend(raw["event_types"])
        event_types = sorted({normalize_event_type(item) for item in values})
        if not event_types or len(event_types) > 50:
            raise ValueError("event trigger requires 1..50 event types")
        normalized = {"event_types": event_types}
    elif trigger == "schedule":
        unknown = set(raw) - {"key", "schedule_key"}
        if unknown:
            raise ValueError(f"unknown schedule trigger fields: {sorted(unknown)}")
        if raw.get("key") is not None and raw.get("schedule_key") is not None:
            raise ValueError("schedule trigger accepts only one schedule key field")
        schedule_key = str(raw.get("schedule_key") or raw.get("key") or "").strip().casefold()
        if schedule_key and not re.fullmatch(r"[a-z][a-z0-9_.-]{0,127}", schedule_key):
            raise ValueError("invalid trigger schedule_key")
        normalized = {"schedule_key": schedule_key} if schedule_key else {}
    elif trigger == "background_job":
        unknown = set(raw) - {"job_type", "status"}
        if unknown:
            raise ValueError(f"unknown background job trigger fields: {sorted(unknown)}")
        normalized = {}
        if raw.get("job_type") is not None:
            job_type = str(raw["job_type"]).strip().casefold()
            if not re.fullmatch(r"[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_.-]{0,62})+", job_type):
                raise ValueError("invalid trigger job_type")
            normalized["job_type"] = job_type
        status = str(raw.get("status") or "completed").strip().casefold()
        if status not in {"completed", "failed", "any"}:
            raise ValueError("background job trigger status is invalid")
        normalized["status"] = status
    else:
        # Payment fulfillment keeps its existing declarative trigger contract.
        allowed = {"key", "event_type", "source"}
        unknown = set(raw) - allowed
        if unknown:
            raise ValueError(f"unknown {trigger} trigger fields: {sorted(unknown)}")
        normalized = {
            str(key): str(value).strip()[:256]
            for key, value in raw.items()
            if value is not None and str(value).strip()
        }
        if "event_type" in normalized:
            normalized["event_type"] = normalize_event_type(
                normalized["event_type"]
            )
    return trigger, _json_object(normalized, "workflow trigger config")


def hydrate_workflow_step(record: Mapping[str, Any]) -> dict[str, Any]:
    result = dict(record)
    result["action_config"] = _decode(result.get("action_config_json"), {})
    result["condition"] = _decode(result.get("condition_json"), None)
    return result


def hydrate_workflow_revision(record: Mapping[str, Any]) -> dict[str, Any]:
    result = dict(record)
    result["title"] = decode_localized_text(result.get("title_json"))
    result["description"] = decode_localized_text(result.get("description_json"))
    result["trigger_config"] = _decode(result.get("trigger_config_json"), {})
    result["steps"] = [
        hydrate_workflow_step(row)
        for row in get_workflow_steps(int(result["id"]))
    ]
    return result


def get_workflow_definition(workflow_id: int) -> dict[str, Any] | None:
    workflow = get_workflow(int(workflow_id))
    if workflow is None:
        return None
    result = dict(workflow)
    result["revisions"] = [
        hydrate_workflow_revision(row)
        for row in list_workflow_revisions(int(workflow_id))
    ]
    return result


def get_workflow_definition_by_key(workflow_key: object) -> dict[str, Any] | None:
    workflow = get_workflow_by_key(normalize_workflow_key(workflow_key))
    return get_workflow_definition(int(workflow["id"])) if workflow else None


def create_workflow(
    *,
    workflow_key: object,
    title: object,
    audience: str = "user",
    description: object = None,
    trigger_type: object = "manual",
    trigger_config: object = None,
    owner_type: str = "core",
    owner_id: object = "core.workflows",
    is_system: bool = False,
    execution: ExecutionContext,
) -> tuple[dict[str, Any], dict[str, Any]]:
    require_application_permission(execution, "core.workflows.manage")
    normalized_owner_type = str(owner_type).strip().casefold()
    if normalized_owner_type not in {"core", "extension"}:
        raise ValueError("unsupported workflow owner type")
    normalized_audience = str(audience).strip().casefold()
    if normalized_audience not in {"user", "admin", "both"}:
        raise ValueError("unsupported workflow audience")
    trigger, trigger_json = normalize_workflow_trigger(trigger_type, trigger_config)
    workflow, revision = create_workflow_record(
        {
            "workflow_key": normalize_workflow_key(workflow_key),
            "owner_type": normalized_owner_type,
            "owner_id": _owner_id(owner_id),
            "is_system": bool(is_system),
            "created_by_user_id": execution.actor_id,
            "audience": normalized_audience,
            "title_json": normalize_localized_text(
                title,
                field="workflow title",
                max_length=256,
                required=True,
            ),
            "description_json": normalize_localized_text(
                description,
                field="workflow description",
                max_length=2000,
            ),
            "trigger_type": trigger,
            "trigger_config_json": trigger_json,
        }
    )
    return workflow, hydrate_workflow_revision(revision)


def create_workflow_revision(
    workflow_id: int,
    *,
    source_revision_id: int | None = None,
    execution: ExecutionContext,
) -> dict[str, Any]:
    require_application_permission(execution, "core.workflows.manage")
    return hydrate_workflow_revision(
        clone_workflow_revision_record(
            int(workflow_id),
            source_revision_id=source_revision_id,
            created_by_user_id=execution.actor_id,
        )
    )


def update_workflow_revision(
    revision_id: int,
    patch: Mapping[str, Any],
    *, execution: ExecutionContext,
) -> dict[str, Any]:
    require_application_permission(execution, "core.workflows.manage")
    if not isinstance(patch, Mapping):
        raise TypeError("workflow revision patch must be an object")
    allowed = {"audience", "title", "description", "trigger_type", "trigger_config"}
    unknown = set(patch) - allowed
    if unknown:
        raise ValueError(f"unknown workflow revision fields: {sorted(unknown)}")
    current = get_workflow_revision(int(revision_id))
    if current is None:
        raise KeyError("workflow revision not found")
    updates: dict[str, Any] = {}
    if "audience" in patch:
        audience = str(patch["audience"]).strip().casefold()
        if audience not in {"user", "admin", "both"}:
            raise ValueError("unsupported workflow audience")
        updates["audience"] = audience
    if "title" in patch:
        updates["title_json"] = normalize_localized_text(
            patch["title"], field="workflow title", max_length=256, required=True
        )
    if "description" in patch:
        updates["description_json"] = normalize_localized_text(
            patch["description"], field="workflow description", max_length=2000
        )
    if "trigger_type" in patch or "trigger_config" in patch:
        trigger, config = normalize_workflow_trigger(
            patch.get("trigger_type", current["trigger_type"]),
            patch.get(
                "trigger_config",
                _decode(current.get("trigger_config_json"), {}),
            ),
        )
        updates["trigger_type"] = trigger
        updates["trigger_config_json"] = config
    return hydrate_workflow_revision(
        update_workflow_revision_record(int(revision_id), updates)
    )


def save_workflow_step(
    revision_id: int,
    spec: Mapping[str, Any],
    *,
    execution: ExecutionContext,
    step_id: int | None = None,
) -> dict[str, Any]:
    require_application_permission(execution, "core.workflows.manage")
    if not isinstance(spec, Mapping):
        raise TypeError("workflow step must be an object")
    allowed = {
        "step_key",
        "position",
        "action_type",
        "action_config",
        "condition",
        "next_step_key",
        "false_step_key",
        "failure_step_key",
        "max_attempts",
    }
    unknown = set(spec) - allowed
    if unknown:
        raise ValueError(f"unknown workflow step fields: {sorted(unknown)}")
    current = get_workflow_step(int(step_id)) if step_id is not None else None
    merged = {**(hydrate_workflow_step(current) if current else {}), **dict(spec)}
    position = merged.get("position", 0)
    if isinstance(position, bool) or not isinstance(position, int) or not 0 <= position < MAX_WORKFLOW_STEPS:
        raise ValueError("workflow step position is invalid")
    attempts = merged.get("max_attempts", 3)
    if isinstance(attempts, bool) or not isinstance(attempts, int) or not 1 <= attempts <= 20:
        raise ValueError("workflow max_attempts must be 1..20")
    action_type = str(merged.get("action_type") or "").strip().casefold()
    action_config = normalize_workflow_action_config(
        action_type, merged.get("action_config")
    )
    condition = normalize_workflow_condition(merged.get("condition"))
    record = {
        "step_key": _step_key(merged.get("step_key"), "workflow step_key"),
        "position": position,
        "action_type": action_type,
        "action_config_json": _json_object(action_config, "workflow action config"),
        "condition_json": (
            _json_object(condition, "workflow condition")
            if condition is not None
            else None
        ),
        "next_step_key": _step_key(
            merged.get("next_step_key"), "next_step_key", required=False
        ),
        "false_step_key": _step_key(
            merged.get("false_step_key"), "false_step_key", required=False
        ),
        "failure_step_key": _step_key(
            merged.get("failure_step_key"), "failure_step_key", required=False
        ),
        "max_attempts": attempts,
    }
    return hydrate_workflow_step(
        upsert_workflow_step_record(
            int(revision_id), record, step_id=step_id
        )
    )


def delete_workflow_step(step_id: int, *, execution: ExecutionContext) -> bool:
    require_application_permission(execution, "core.workflows.manage")
    step = get_workflow_step(int(step_id))
    if step is None:
        raise KeyError("workflow step not found")
    return delete_workflow_step_record(int(step_id))


def _effective_edges(steps: list[dict[str, Any]]) -> dict[str, set[str]]:
    keys = {str(step["step_key"]) for step in steps}
    result: dict[str, set[str]] = {}
    for index, step in enumerate(steps):
        default_next = str(steps[index + 1]["step_key"]) if index + 1 < len(steps) else None
        success = step.get("next_step_key") or default_next
        false = step.get("false_step_key") or default_next
        failure = step.get("failure_step_key")
        references = {
            str(value)
            for value in (success, false, failure)
            if value is not None
        }
        unknown = references - keys
        if unknown:
            raise ValueError(
                f"workflow step {step['step_key']} references unknown steps: {sorted(unknown)}"
            )
        result[str(step["step_key"])] = references
    return result


def _validate_graph(steps: list[dict[str, Any]]) -> None:
    edges = _effective_edges(steps)
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(key: str) -> None:
        if key in visiting:
            raise ValueError("workflow graph contains a cycle")
        if key in visited:
            return
        visiting.add(key)
        for child in edges[key]:
            visit(child)
        visiting.remove(key)
        visited.add(key)

    visit(str(steps[0]["step_key"]))
    unreachable = set(edges) - visited
    if unreachable:
        raise ValueError(f"workflow has unreachable steps: {sorted(unreachable)}")


def _fingerprint(revision: Mapping[str, Any], steps: list[dict[str, Any]]) -> str:
    payload = {
        "audience": revision["audience"],
        "title": decode_localized_text(revision["title_json"]),
        "description": decode_localized_text(revision["description_json"]),
        "trigger_type": revision["trigger_type"],
        "trigger_config": _decode(revision["trigger_config_json"], {}),
        "steps": [
            {
                key: step.get(key)
                for key in (
                    "step_key",
                    "position",
                    "action_type",
                    "action_config",
                    "condition",
                    "next_step_key",
                    "false_step_key",
                    "failure_step_key",
                    "max_attempts",
                )
            }
            for step in steps
        ],
    }
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def publish_workflow_revision(revision_id: int, *, execution: ExecutionContext) -> tuple[dict[str, Any], dict[str, Any]]:
    from bot.application.configuration_events import configuration_change_event
    from bot.services.background_jobs import background_job_cancellation_event
    from bot.services.fulfillment import build_order_fulfillment_terminal_event

    require_application_permission(execution, "core.workflows.manage")
    revision = get_workflow_revision(int(revision_id))
    if revision is None:
        raise KeyError("workflow revision not found")
    normalize_workflow_trigger(revision["trigger_type"], _decode(revision.get("trigger_config_json"), {}))
    step_records = get_workflow_steps(int(revision_id))
    steps = [hydrate_workflow_step(row) for row in step_records]
    if not steps:
        raise ValueError("a workflow requires at least one step")
    if len(steps) > MAX_WORKFLOW_STEPS:
        raise ValueError("workflow has too many steps")
    _validate_graph(steps)
    by_key = {str(step["step_key"]): step for step in steps}
    for step in steps:
        form_sources = set(workflow_form_answer_steps(step.get("condition")))
        if step["action_config"].get("form_step_key"):
            form_sources.add(step["action_config"]["form_step_key"])
        for source_key in form_sources:
            source = by_key.get(source_key)
            if source is None or source["action_type"] != "start_form":
                raise ValueError("form_answer must select a start_form step in this workflow")
    workflow, published = publish_workflow_revision_record(
        int(revision_id), schema_fingerprint=_fingerprint(revision, steps),
        expected_revision=revision,
        expected_steps=step_records,
        cancellation_event_factory=lambda row, current: configuration_change_event("workflow", row, current),
        job_cancellation_event_factory=background_job_cancellation_event,
        order_cancellation_event_factory=build_order_fulfillment_terminal_event,
    )
    return workflow, hydrate_workflow_revision(published)


def change_workflow_status(workflow_id: int, status: str, *, execution: ExecutionContext) -> dict[str, Any]:
    require_application_permission(execution, "core.workflows.manage")
    return set_workflow_status(int(workflow_id), status)


def list_available_workflows(
    *,
    audience: str,
    locale: str,
    offset: int = 0,
    limit: int = 50,
) -> tuple[list[dict[str, Any]], int]:
    rows, total = list_workflows(
        status="active",
        audience=audience,
        trigger_types=("manual", "telegram_action"),
        offset=offset,
        limit=limit,
    )
    return [
        {
            **row,
            "title": resolve_localized_text(
                row.get("active_title_json"), locale, fallback=str(row["workflow_key"])
            ),
        }
        for row in rows
    ], total


__all__ = [
    "MAX_WORKFLOW_STEPS",
    "WORKFLOW_TRIGGER_TYPES",
    "change_workflow_status",
    "create_workflow",
    "create_workflow_revision",
    "delete_workflow_step",
    "get_workflow_definition",
    "get_workflow_definition_by_key",
    "hydrate_workflow_revision",
    "hydrate_workflow_step",
    "list_available_workflows",
    "normalize_workflow_key",
    "normalize_workflow_trigger",
    "publish_workflow_revision",
    "save_workflow_step",
    "update_workflow_revision",
]
