"""Recoverable revision-pinned workflow execution over durable step records."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from bot.application.context import ExecutionContext
from bot.application.ports import DeliveryError
from bot.utils.claim_lease import ClaimLostError, await_with_claim_lease

from bot.services.domain_events import (
    EventConsumerResult,
    EventDeliveryContext,
)
from bot.services.form_definitions import resolve_localized_text
from bot.services.interactions import InteractionConflict, finish_interaction, get_session
from bot.services.workflow_actions import (
    WorkflowActionContext,
    WorkflowActionResult,
    execute_workflow_action,
)
from bot.services.workflow_conditions import (
    evaluate_workflow_condition,
    workflow_condition_requirements,
    workflow_form_answer_fields,
)
from bot.services.workflow_definitions import (
    hydrate_workflow_step,
    normalize_workflow_key,
)

from database.requests import (
    cancel_workflow_run_record,
    claim_workflow_run_record,
    claim_workflow_step_run_record,
    create_workflow_run_record,
    ensure_workflow_step_run_record,
    fail_waiting_workflow_step_record,
    get_workflow,
    get_workflow_by_key,
    get_workflow_revision,
    get_workflow_run,
    get_workflow_run_by_idempotency,
    get_workflow_step_run,
    get_workflow_steps,
    heartbeat_workflow_run_record,
    get_form_session,
    list_failed_workflow_form_waits,
    list_ready_workflow_run_ids,
    list_terminal_workflow_job_ids,
    list_workflow_step_runs,
    list_workflow_runs,
    list_workflows,
    recover_workflow_claims,
    resume_waiting_workflow_step_record,
    retry_workflow_run_record,
    settle_workflow_step_record,
)


logger = logging.getLogger(__name__)

MAX_WORKFLOW_CONTEXT_BYTES = 131_072
MAX_EXECUTION_STEPS = 200
WORKFLOW_LEASE_SECONDS = 120

_IDEMPOTENCY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}$")
_RUN_LOCKS: dict[str, asyncio.Lock] = {}


@dataclass(frozen=True)
class WorkflowStartResult:
    run: Mapping[str, Any]
    created: bool


def _decode(value: object, fallback: Any) -> Any:
    try:
        decoded = json.loads(str(value)) if isinstance(value, str) else value
    except (TypeError, ValueError, json.JSONDecodeError):
        return fallback
    return decoded


def _json_object(value: object, field: str, *, max_bytes: int = MAX_WORKFLOW_CONTEXT_BYTES) -> str:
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


def _idempotency(value: object, field: str) -> str:
    normalized = str(value or "").strip()
    if not _IDEMPOTENCY_RE.fullmatch(normalized):
        raise ValueError(f"invalid {field}")
    return normalized


def hydrate_workflow_run(record: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if record is None:
        return None
    result = dict(record)
    for source, target in (
        ("actor_json", "actor"),
        ("chat_json", "chat"),
        ("subject_json", "subject"),
        ("context_json", "context"),
        ("title_json", "title"),
        ("description_json", "description"),
        ("trigger_config_json", "trigger_config"),
    ):
        result[target] = _decode(result.get(source), {})
    return result


def get_runtime_workflow_run(run_id: str) -> dict[str, Any] | None:
    return hydrate_workflow_run(get_workflow_run(str(run_id)))


def workflow_execution(run: Mapping[str, Any]) -> ExecutionContext:
    actor = run.get("actor") or _decode(run.get("actor_json"), {})
    execution = ExecutionContext.from_record(actor["execution"])
    if execution.actor_id != run.get("actor_user_id"):
        raise RuntimeError("workflow execution identity is inconsistent")
    return execution


def _normalize_subject(subject: Mapping[str, Any] | None) -> tuple[str, str | None, dict[str, Any]]:
    raw = dict(subject or {})
    subject_type = str(raw.get("type") or "none").strip().casefold()
    if subject_type not in {
        "none",
        "order",
        "order_item",
        "user",
        "resource",
        "form_session",
        "access_grant",
        "job",
        "extension",
        "bounded",
    }:
        raise ValueError("unsupported workflow subject type")
    allowed = {
        "type",
        "key",
        "status",
        "user_id",
        "chat_id",
        "resource_id",
        "form_session_id",
        "order_id",
        "order_item_id",
        "quantity",
        "access_grant_id",
        "job_id",
        "extension_id",
        "entity_id",
        "attributes",
    }
    unknown = set(raw) - allowed
    if unknown:
        raise ValueError(f"unknown workflow subject fields: {sorted(unknown)}")
    key = str(raw.get("key") or "").strip() or None
    if subject_type != "none" and (not key or len(key) > 256):
        raise ValueError("workflow subject key is required and bounded")
    attributes = raw.get("attributes")
    if attributes is not None:
        if not isinstance(attributes, Mapping) or len(attributes) > 50:
            raise ValueError("workflow subject attributes must be a bounded object")
        for attribute_key, attribute_value in attributes.items():
            if (
                not isinstance(attribute_key, str)
                or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", attribute_key)
                or attribute_value is not None
                and not isinstance(attribute_value, (str, int, float, bool))
            ):
                raise ValueError("workflow subject attributes must be bounded scalars")
    normalized = {**raw, "type": subject_type}
    if key is not None:
        normalized["key"] = key
    _json_object(normalized, "workflow subject", max_bytes=65_536)
    return subject_type, key, normalized


def _first_step(revision_id: int) -> dict[str, Any]:
    rows = [hydrate_workflow_step(row) for row in get_workflow_steps(int(revision_id))]
    if not rows:
        raise ValueError("published workflow has no steps")
    return rows[0]


def start_workflow_run(
    workflow: int | str | Mapping[str, Any],
    *,
    trigger_type: str,
    execution: ExecutionContext,
    subject: Mapping[str, Any] | None = None,
    context: Mapping[str, Any] | None = None,
    idempotency_key: object,
    trigger_event_id: str | None = None,
    allow_inactive: bool = False,
    workflow_revision_id: int | None = None,
) -> WorkflowStartResult:
    """Create one idempotent run using the current authorized definition."""
    if isinstance(workflow, Mapping):
        definition = get_workflow(int(workflow["id"]))
    elif isinstance(workflow, int):
        definition = get_workflow(int(workflow))
    else:
        definition = get_workflow_by_key(normalize_workflow_key(workflow))
    if definition is None:
        raise KeyError("workflow not found")
    idempotency = _idempotency(idempotency_key, "workflow idempotency key")
    existing = get_workflow_run_by_idempotency(int(definition["id"]), idempotency)
    if existing is not None:
        if existing.get("actor_user_id") != execution.actor_id:
            raise PermissionError("workflow idempotency belongs to another account")
        return WorkflowStartResult(hydrate_workflow_run(existing), False)
    if not allow_inactive and definition.get("status") != "active":
        raise ValueError("workflow is not active")
    revision_id = (
        int(workflow_revision_id)
        if workflow_revision_id is not None
        else definition.get("active_revision_id")
    )
    if revision_id is None:
        raise ValueError("workflow has no published revision")
    revision = get_workflow_revision(int(revision_id))
    if (
        revision is None
        or int(revision["workflow_id"]) != int(definition["id"])
        or revision.get("status") != "published"
    ):
        raise ValueError("workflow active revision is unavailable")
    if (
        workflow_revision_id is not None
        and int(definition.get("active_revision_id") or 0) != int(revision_id)
    ):
        raise ValueError("workflow revision is not the active published revision")
    normalized_trigger = str(trigger_type or "").strip().casefold()
    if normalized_trigger not in {
        "manual",
        "telegram_action",
        "form_completed",
        "payment_confirmation",
        "event",
        "schedule",
        "background_job",
        "admin",
    }:
        raise ValueError("unsupported workflow run trigger")
    if execution.actor_id is not None and normalized_trigger != "admin":
        from bot.application.authorization import require_account_action
        from database.requests import get_order_item_record

        order = (
            get_order_item_record(int(subject["order_item_id"]))
            if normalized_trigger == "payment_confirmation" and execution.source in {"system", "worker"}
            and subject and subject.get("order_item_id") is not None else None
        )
        accepted_order = (
            order is not None and int(order["user_id"]) == execution.actor_id
            and order["checkout_status"] == "completed"
            and order["payment_status"] in {"confirmed", "not_required"}
            and order["stock_status"] in {"not_required", "consumed"}
            and idempotency == f"order-item:{order['id']}:fulfillment"
            and subject.get("order_id") == order["order_id"] and subject.get("type") == "order_item"
        )
        if accepted_order:
            accepted_order = order.get("fulfillment_selected_workflow_id") == int(definition["id"])
        if not accepted_order:
            require_account_action(execution)
    if execution.source not in {"system", "worker"}:
        from bot.services.authorization import require_permission
        from database.requests import get_user_by_id

        account = get_user_by_id(execution.require_actor())
        if account is None or (account.get("is_banned") and normalized_trigger != "admin"):
            raise PermissionError("workflow account unavailable")
        if normalized_trigger == "admin" or allow_inactive:
            require_permission(execution.actor_id, "core.workflows.manage")
        elif normalized_trigger in {"manual", "telegram_action"}:
            if revision["audience"] not in {"user", "both"} or revision["trigger_type"] not in {"manual", "telegram_action"}:
                raise PermissionError("workflow launch is unavailable")
        else:
            require_permission(execution.actor_id, "core.workflows.manage")
    subject_type, subject_key, normalized_subject = _normalize_subject(subject)
    normalized_actor = {"kind": "user" if execution.actor_id else "system", "user_id": execution.actor_id, "execution": execution.to_record()}
    normalized_chat = execution.event_metadata()
    first = _first_step(int(revision_id))
    run_id = uuid.uuid4().hex
    correlation = _idempotency(execution.correlation_id, "workflow correlation id")
    row, created = create_workflow_run_record(
        {
            "run_id": run_id,
            "workflow_id": int(definition["id"]),
            "workflow_revision_id": int(revision_id),
            "trigger_type": normalized_trigger,
            "trigger_event_id": trigger_event_id,
            "actor_user_id": execution.actor_id,
            "actor_json": _json_object(normalized_actor, "workflow actor", max_bytes=65_536),
            "chat_id": None,
            "thread_id": 0,
            "chat_json": _json_object(normalized_chat, "workflow chat", max_bytes=65_536),
            "subject_type": subject_type,
            "subject_key": subject_key,
            "subject_json": _json_object(normalized_subject, "workflow subject", max_bytes=65_536),
            "context_json": _json_object(context, "workflow context"),
            "current_step_key": first["step_key"],
            "correlation_id": correlation,
            "idempotency_key": idempotency,
        }
    )
    hydrated = hydrate_workflow_run(row)
    if hydrated is None:
        raise RuntimeError("workflow run disappeared")
    return WorkflowStartResult(hydrated, created)


def _sync_linked_order(run: Mapping[str, Any]) -> dict[str, Any]:
    from bot.services.fulfillment import sync_order_fulfillment_from_workflow

    hydrated = dict(run)
    sync_order_fulfillment_from_workflow(hydrated)
    return hydrated


def _steps(run: Mapping[str, Any]) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    ordered = [
        hydrate_workflow_step(row)
        for row in get_workflow_steps(int(run["workflow_revision_id"]))
    ]
    return ordered, {str(step["step_key"]): step for step in ordered}


def _default_next(ordered: list[dict[str, Any]], step: Mapping[str, Any]) -> str | None:
    for index, item in enumerate(ordered):
        if str(item["step_key"]) == str(step["step_key"]):
            return str(ordered[index + 1]["step_key"]) if index + 1 < len(ordered) else None
    raise RuntimeError("workflow current step is outside its pinned revision")


def _form_answers(
    run: Mapping[str, Any], condition: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Read completed answers only from explicitly selected steps of this run."""
    from bot.application.forms import read_form_answers

    result: dict[str, Any] = {}
    for step_key, fields in workflow_form_answer_fields(condition).items():
        try:
            answers = read_form_answers(
                fields, execution=workflow_execution(run),
                workflow_run_id=run["run_id"], workflow_step_key=step_key,
            )
        except PermissionError:
            continue
        if answers:
            result[step_key] = {key: answer.value for key, answer in answers.items()}
    return result


def _merge(base: Mapping[str, Any], patch: Mapping[str, Any]) -> dict[str, Any]:
    result = dict(base)
    for key, value in patch.items():
        normalized = str(key)
        if not normalized or len(normalized) > 128:
            raise ValueError("workflow patch key is invalid")
        result[normalized] = value
    _json_object(result, "workflow merged state")
    return result


def _action_exception_result(exc: Exception, attempts: int, max_attempts: int) -> WorkflowActionResult:
    retryable = isinstance(exc, DeliveryError) and exc.retryable
    delay = int(getattr(exc, "retry_after", 0) or 0)
    if retryable and attempts < max_attempts:
        return WorkflowActionResult(
            status="retryable_failed",
            error_code=exc.code,
            error_detail=type(exc).__name__,
            retry_delay_seconds=max(delay, min(2**attempts, 300)),
        )
    if isinstance(exc, (DeliveryError, FileNotFoundError, ValueError, TypeError)):
        code = exc.code if isinstance(exc, DeliveryError) else "action_invalid"
    else:
        code = "action_failed"
    return WorkflowActionResult(
        status="terminal_failed",
        error_code=code,
        error_detail=type(exc).__name__,
    )


async def execute_workflow_run(
    run_id: str,
    *,
    max_steps: int = MAX_EXECUTION_STEPS,
) -> dict[str, Any]:
    """Advance a run until it waits or reaches a terminal state."""
    lock = _RUN_LOCKS.setdefault(str(run_id), asyncio.Lock())
    async with lock:
        for _ in range(min(max(int(max_steps), 1), MAX_EXECUTION_STEPS)):
            current = get_runtime_workflow_run(str(run_id))
            if current is None:
                raise KeyError("workflow run not found")
            if current["status"] in {
                "awaiting_user",
                "awaiting_admin",
                "awaiting_external",
                "completed",
                "failed",
                "canceled",
            }:
                return _sync_linked_order(current)
            if current["status"] != "queued":
                return _sync_linked_order(current)
            claim_token = uuid.uuid4().hex
            claimed_raw = claim_workflow_run_record(
                str(run_id),
                expected_version=int(current["version"]),
                claim_token=claim_token,
                lease_seconds=WORKFLOW_LEASE_SECONDS,
            )
            claimed = hydrate_workflow_run(claimed_raw)
            if claimed is None:
                latest = get_runtime_workflow_run(str(run_id))
                if latest is None:
                    raise KeyError("workflow run disappeared while claiming")
                return _sync_linked_order(latest)
            ordered, by_key = _steps(claimed)
            step_key = str(claimed.get("current_step_key") or "")
            step = by_key.get(step_key)
            if step is None:
                raise RuntimeError("workflow run points to an unknown pinned step")
            step_run = ensure_workflow_step_run_record(str(run_id), step)
            if step_run is None:
                return _sync_linked_order(get_runtime_workflow_run(str(run_id)) or claimed)
            claimed_step = claim_workflow_step_run_record(
                str(run_id),
                step_key,
                expected_version=int(step_run["version"]),
                run_claim_token=claim_token,
            )
            if claimed_step is None:
                # A concurrent execution or a recovery-required record owns the step.
                return _sync_linked_order(
                    get_runtime_workflow_run(str(run_id)) or claimed
                )
            default_next = _default_next(ordered, step)
            try:
                execution = workflow_execution(claimed)
                # Project current verified ownership without rewriting the
                # historical actor snapshot retained by the run.
                actor = {**(claimed.get("actor") or {}), "user_id": execution.actor_id,
                         "execution": execution.to_record()}
                condition = step.get("condition")
                form_answers = _form_answers(claimed, condition)
                access_state = (claimed.get("context") or {}).get("access") or {}
                quota_state = (claimed.get("context") or {}).get("quota") or {}
                access_keys, quota_keys = workflow_condition_requirements(condition)
                if access_keys or quota_keys:
                    from bot.services.access import access_condition_state

                    live_access, live_quota = access_condition_state(
                        execution, access_keys=access_keys, quota_keys=quota_keys,
                    )
                    access_state = {**dict(access_state), **live_access}
                    quota_state = {**dict(quota_state), **live_quota}
                condition_matches = evaluate_workflow_condition(
                    condition, run=claimed, subject=claimed.get("subject") or {},
                    actor=actor, chat=claimed.get("chat") or {},
                    form_answers=form_answers, access=access_state, quota=quota_state,
                )
                if not condition_matches:
                    action_result = WorkflowActionResult(status="skipped", result={"condition": False})
                else:
                    action_context = WorkflowActionContext(
                        run=claimed, step=step, step_run=claimed_step,
                        config=step.get("action_config") or {},
                        subject=claimed.get("subject") or {}, context=claimed.get("context") or {},
                        actor=actor, chat=claimed.get("chat") or {},
                        locale=execution.locale, execution=execution,
                    )
                    if execution.actor_id is not None and claimed["trigger_type"] != "admin":
                        from bot.application.authorization import require_account_action

                        require_account_action(execution, workflow_run_id=str(run_id))
                    action_result = await await_with_claim_lease(
                        execute_workflow_action(action_context),
                        renew=lambda: heartbeat_workflow_run_record(
                            str(run_id), claim_token=claim_token,
                            lease_seconds=WORKFLOW_LEASE_SECONDS,
                        ),
                        interval_seconds=WORKFLOW_LEASE_SECONDS / 3,
                    )
            except ClaimLostError:
                return _sync_linked_order(get_runtime_workflow_run(str(run_id)) or claimed)
            except Exception as exc:
                action_result = _action_exception_result(
                    exc,
                    int(claimed_step["attempts"]),
                    int(step["max_attempts"]),
                )
                logger.warning(
                    "Workflow action failed safely: run_id=%s step=%s action=%s attempt=%s error=%s",
                    run_id,
                    step_key,
                    step["action_type"],
                    claimed_step["attempts"],
                    type(exc).__name__,
                )
            context_state = _merge(
                claimed.get("context") or {}, action_result.context_patch
            )
            subject_state = _merge(
                claimed.get("subject") or {}, action_result.subject_patch
            )
            status = action_result.status
            if status in {"completed", "skipped"}:
                edge = "false_step_key" if status == "skipped" else "next_step_key"
                next_key = step.get(edge) or default_next
                run_status = "queued" if next_key is not None else "completed"
                step_status = status
            elif status in {"awaiting_user", "awaiting_admin", "awaiting_external"}:
                next_key = step.get("next_step_key") or default_next
                run_status = step_status = status
            elif status == "retryable_failed":
                if int(claimed_step["attempts"]) >= int(step["max_attempts"]):
                    status = "terminal_failed"
                else:
                    next_key = step_key
                    run_status = "queued"
                    step_status = "retryable_failed"
            if status == "terminal_failed":
                failure_key = step.get("failure_step_key")
                next_key = failure_key or step_key
                run_status = "queued" if failure_key else "failed"
                step_status = "terminal_failed"
            result_payload = {
                **dict(action_result.result),
                "action_type": step["action_type"],
                "attempt": int(claimed_step["attempts"]),
            }
            settled, _ = settle_workflow_step_record(
                str(run_id),
                step_key,
                expected_run_version=int(claimed["version"]),
                run_claim_token=claim_token,
                expected_step_version=int(claimed_step["version"]),
                step_status=step_status,
                run_status=run_status,
                next_step_key=next_key,
                result_json=_json_object(result_payload, "workflow step result"),
                context_json=_json_object(context_state, "workflow context"),
                subject_json=_json_object(subject_state, "workflow subject"),
                interaction_session_id=action_result.interaction_session_id,
                error_code=action_result.error_code,
                error_detail=action_result.error_detail,
                retry_delay_seconds=action_result.retry_delay_seconds,
                emitted_events=action_result.emitted_events,
            )
            hydrated = hydrate_workflow_run(settled) or settled
            if hydrated["status"] == "awaiting_external" and step["action_type"] == "enqueue_job":
                reconcile_linked_job(str(action_result.result["job_id"]))
                hydrated = get_runtime_workflow_run(str(run_id)) or hydrated
            if hydrated["status"] != "queued":
                return _sync_linked_order(hydrated)
        raise RuntimeError("workflow exceeded the bounded execution step limit")


def _waiting_result(step_run: Mapping[str, Any]) -> dict[str, Any]:
    value = _decode(step_run.get("result_json"), {})
    return dict(value) if isinstance(value, Mapping) else {}


async def handle_workflow_input(run_id: str, value: Any, *, execution: ExecutionContext, step_key: str, expected_step_version: int, interaction_version: int | None = None) -> dict[str, Any]:
    run = get_runtime_workflow_run(run_id)
    if run is None or run.get("status") != "awaiting_user":
        raise RuntimeError("workflow is no longer awaiting user input")
    if int(run.get("actor_user_id") or 0) != execution.require_actor():
        raise PermissionError("workflow input actor mismatch")
    from bot.application.authorization import require_account_action

    if run["trigger_type"] != "admin":
        require_account_action(execution, workflow_run_id=run_id)
    step_run = get_workflow_step_run(run_id, step_key)
    if step_run is None or step_run.get("status") != "awaiting_user":
        raise RuntimeError("workflow step is no longer awaiting input")
    if int(step_run["version"]) != expected_step_version or str(run.get("current_step_key")) != step_key:
        raise RuntimeError("workflow input is stale")
    if step_run["action_type"] != "await_user":
        raise ValueError("this workflow step does not accept direct input")
    config = _decode(step_run["action_config_json"], {})
    input_key = str(config["input_key"])
    input_kind = str(config["input_kind"])
    session = get_session(str(run["interaction_session_id"])) if run.get("interaction_session_id") else None
    if execution.source == 'telegram' and run.get("interaction_session_id") and (session is None or session.get("current_message_id") is None):
        raise RuntimeError("workflow prompt has not been delivered")
    if session is not None and ((execution.source == 'telegram' and interaction_version != int(session["version"])) or session["status"] not in {"active", "waiting"}):
        raise RuntimeError("workflow interaction changed concurrently")
    value = str(value if value is not None else "").strip()
    if input_kind == "number":
        try:
            value = float(str(value).replace(",", "."))
        except ValueError as exc:
            raise ValueError("workflow input must be a number") from exc
    elif input_kind == "confirmation":
        normalized = str(value).strip().casefold()
        if normalized not in {"да", "нет", "yes", "no", "true", "false", "1", "0"}:
            raise ValueError("workflow input must be a confirmation")
        value = normalized in {"да", "yes", "true", "1"}
    elif not value:
        raise ValueError("workflow input must not be empty")
    context = dict(run.get("context") or {})
    inputs = dict(context.get("inputs") or {})
    inputs[input_key] = value
    context["inputs"] = inputs
    result = {**_waiting_result(step_run), "input_key": input_key, "accepted": True}
    resumed, changed = resume_waiting_workflow_step_record(
        run_id,
        step_key,
        expected_wait_status="awaiting_user",
        expected_run_version=int(run["version"]),
        expected_step_version=int(step_run["version"]),
        expected_interaction_version=int(session["version"]) if session is not None else None,
        result_json=_json_object(result, "workflow input result"),
        context_json=_json_object(context, "workflow context"),
    )
    if changed and session is not None:
        try:
            finish_interaction(
                str(session["session_id"]),
                expected_version=int(session["version"]),
                status="completed",
            )
        except InteractionConflict:
            current = get_session(str(session["session_id"]))
            if current and current.get("status") not in {"completed", "canceled", "expired"}:
                raise
    return await execute_workflow_run(run_id, )


async def resume_workflow_admin(
    run_id: str,
    *,
    execution: ExecutionContext,
    expected_run_version: int,
    note: str = "",
) -> dict[str, Any]:
    from bot.services.authorization import require_permission

    require_permission(execution.require_actor(), "core.workflows.manage")
    return await _resume_admin_step(run_id, execution=execution, expected_run_version=expected_run_version, note=note)


async def _resume_admin_step(run_id: str, *, execution: ExecutionContext, expected_run_version: int, note: str = "") -> dict[str, Any]:
    from bot.services.authorization import require_permission

    run = get_runtime_workflow_run(run_id)
    if run is None or run.get("status") != "awaiting_admin":
        raise ValueError("workflow is not awaiting administrator")
    if type(expected_run_version) is not int or run["version"] != expected_run_version:
        raise RuntimeError("workflow administrator decision is stale")
    step_key = str(run["current_step_key"])
    step_run = get_workflow_step_run(run_id, step_key)
    if step_run is None:
        raise RuntimeError("workflow administrator step is missing")
    _, steps = _steps(run)
    step = steps.get(step_key)
    if step is None or step["action_type"] != "await_admin":
        raise RuntimeError("workflow administrator step is outside its pinned revision")
    require_permission(execution.require_actor(), step["action_config"]["permission_key"])
    context = dict(run.get("context") or {})
    decisions = dict(context.get("admin_decisions") or {})
    decisions[step_key] = {
        "actor_id": execution.require_actor(),
        "note": str(note or "").strip()[:1000],
    }
    context["admin_decisions"] = decisions
    resume_waiting_workflow_step_record(
        run_id,
        step_key,
        expected_wait_status="awaiting_admin",
        expected_run_version=int(run["version"]),
        expected_step_version=int(step_run["version"]),
        result_json=_json_object(decisions[step_key], "workflow admin result"),
        context_json=_json_object(context, "workflow context"),
    )
    return await execute_workflow_run(run_id, )


async def resume_workflow_extension(
    run_id: str,
    *,
    execution: ExecutionContext,
    extension_id: str,
    idempotency_key: object,
    step_key: str | None = None,
    result: Mapping[str, Any] | None = None,
    context_patch: Mapping[str, Any] | None = None,
    subject_patch: Mapping[str, Any] | None = None,
) -> tuple[dict[str, Any], bool]:
    """Resume an extension's wait without crossing the caller's account boundary."""
    from database.db_extensions import normalize_extension_id

    ext_id = normalize_extension_id(extension_id)
    resume_key = _idempotency(idempotency_key, "extension workflow resume idempotency key")
    if subject_patch:
        raise ValueError("extension workflow resume cannot patch subject state")
    normalized_result = _json_object(result, "extension workflow resume result")
    normalized_context_patch = _json_object(
        context_patch, "extension workflow resume context patch"
    )
    request_fingerprint = hashlib.sha256(
        _json_object(
            {
                "result": _decode(normalized_result, {}),
                "context_patch": _decode(normalized_context_patch, {}),
            },
            "extension workflow resume request",
        ).encode("utf-8")
    ).hexdigest()
    run = get_runtime_workflow_run(str(run_id))
    if run is None:
        raise KeyError("workflow run not found")

    if (
        execution.actor_id is not None and run.get("actor_user_id") is not None
        and execution.actor_id != int(run["actor_user_id"])
    ):
        raise PermissionError("workflow run belongs to another account")

    selected_step_key = str(step_key or "").strip()
    for candidate in reversed(list_workflow_step_runs(str(run_id))):
        prior = _waiting_result(candidate).get("extension_resume") or {}
        if (
            isinstance(prior, Mapping) and prior.get("extension_id") == ext_id
            and prior.get("idempotency_key") == resume_key
        ):
            if prior.get("request_fingerprint") != request_fingerprint:
                raise ValueError("workflow resume idempotency key belongs to another request")
            if selected_step_key and selected_step_key != candidate["step_key"]:
                raise ValueError("workflow resume idempotency key belongs to another step")
            return run, False
    if execution.actor_id is not None and run["trigger_type"] != "admin":
        from bot.application.authorization import require_account_action

        require_account_action(execution, workflow_run_id=str(run_id))
    if not selected_step_key and run.get("status") == "awaiting_external":
        selected_step_key = str(run.get("current_step_key") or "")
    if not selected_step_key:
        raise ValueError("workflow is not awaiting this extension")

    step_run = get_workflow_step_run(str(run_id), selected_step_key)
    if step_run is None:
        raise KeyError("workflow step is unavailable")
    config = _decode(step_run.get("action_config_json"), {})
    if (
        step_run.get("action_type") != "extension_action"
        or not isinstance(config, Mapping)
        or str(config.get("extension_id") or "").strip().casefold() != ext_id
    ):
        raise PermissionError("workflow wait is not owned by this extension")

    previous = _waiting_result(step_run)
    if step_run.get("status") == "completed":
        raise RuntimeError("workflow extension wait was already settled differently")
    if (
        run.get("status") != "awaiting_external"
        or str(run.get("current_step_key") or "") != selected_step_key
        or step_run.get("status") != "awaiting_external"
    ):
        raise RuntimeError("workflow extension wait state changed concurrently")

    context_state = _merge(
        run.get("context") or {}, _decode(normalized_context_patch, {})
    )
    settled_result = {
        **previous,
        "extension_result": _decode(normalized_result, {}),
        "extension_resume": {
            "extension_id": ext_id,
            "idempotency_key": resume_key,
            "request_fingerprint": request_fingerprint,
        },
        "completed": True,
    }
    _, changed = resume_waiting_workflow_step_record(
        str(run_id),
        selected_step_key,
        expected_wait_status="awaiting_external",
        expected_run_version=int(run["version"]),
        expected_step_version=int(step_run["version"]),
        result_json=_json_object(settled_result, "extension workflow resume record"),
        context_json=_json_object(context_state, "workflow context"),
    )
    if not changed:
        concurrent_step = get_workflow_step_run(str(run_id), selected_step_key)
        concurrent_resume = (
            _waiting_result(concurrent_step or {}).get("extension_resume") or {}
        )
        if (
            not isinstance(concurrent_resume, Mapping)
            or concurrent_resume.get("extension_id") != ext_id
            or concurrent_resume.get("idempotency_key") != resume_key
            or concurrent_resume.get("request_fingerprint") != request_fingerprint
        ):
            raise RuntimeError("workflow extension wait was settled concurrently")
    resumed = await execute_workflow_run(str(run_id), )
    return resumed, changed


async def cancel_workflow_run(
    run_id: str,
    *,
    execution: ExecutionContext,
) -> dict[str, Any]:
    run = get_runtime_workflow_run(run_id)
    if run is None:
        raise KeyError("workflow run not found")
    if execution.source not in {"system", "worker"} and int(run.get("actor_user_id") or 0) != execution.require_actor():
        from bot.services.authorization import require_permission

        require_permission(execution.require_actor(), "core.workflows.manage")
    from bot.services.background_jobs import background_job_cancellation_event

    canceled, _ = cancel_workflow_run_record(run_id, job_cancellation_event_factory=background_job_cancellation_event)
    from database.requests import sync_form_session_statuses

    sync_form_session_statuses()
    return _sync_linked_order(hydrate_workflow_run(canceled) or canceled)


async def retry_workflow_run(
    run_id: str,
    *,
    execution: ExecutionContext,
) -> dict[str, Any]:
    from bot.services.authorization import require_permission

    require_permission(execution.require_actor(), "core.workflows.manage")
    retry_workflow_run_record(run_id)
    return await execute_workflow_run(run_id, )


def _trigger_matches(revision: Mapping[str, Any], event: Any) -> bool:
    trigger_type = str(revision["trigger_type"])
    config = _decode(revision.get("trigger_config_json"), {})
    if trigger_type == "form_completed":
        if event.event_type != "form.completed":
            return False
        if config.get("form_key") and config["form_key"] != event.payload.get("form_key"):
            return False
        if config.get("form_id") and int(config["form_id"]) != int(event.payload.get("form_id") or 0):
            return False
        return True
    if trigger_type == "event":
        return event.event_type in set(config.get("event_types") or ())
    if trigger_type == "schedule":
        if event.event_type != "schedule.triggered":
            return False
        expected = str(config.get("schedule_key") or "")
        return not expected or expected == str(event.payload.get("schedule_key") or "")
    if trigger_type == "background_job":
        if event.event_type not in {"job.completed", "job.failed"}:
            return False
        if config.get("job_type") and config["job_type"] != event.payload.get("job_type"):
            return False
        expected_status = str(config.get("status") or "completed")
        return (
            expected_status == "any"
            or (expected_status == "completed" and event.event_type == "job.completed")
            or (expected_status == "failed" and event.event_type == "job.failed")
        )
    return False


async def _resume_linked_form(context: EventDeliveryContext) -> None:
    event = context.envelope
    if event.event_type != "form.completed":
        return
    run_id = event.payload.get("workflow_run_id")
    step_key = event.payload.get("workflow_step_key")
    form_session_id = event.payload.get("form_session_id")
    if not run_id or not step_key or not form_session_id:
        return
    from database.requests import get_form_session

    form = get_form_session(str(form_session_id))
    if form is None or form["status"] != "completed" or form.get("workflow_run_id") != run_id or form.get("workflow_step_key") != step_key:
        raise RuntimeError("form completion does not match durable form state")
    run = get_runtime_workflow_run(str(run_id))
    if run is None:
        raise RuntimeError("linked workflow run is missing")
    step_run = get_workflow_step_run(str(run_id), str(step_key))
    if step_run is None:
        raise RuntimeError("linked workflow step is missing")
    if step_run.get("status") in {
        "completed",
        "skipped",
        "terminal_failed",
        "canceled",
    }:
        return
    waiting = _waiting_result(step_run)
    if str(waiting.get("form_session_id") or "") != str(form_session_id):
        raise RuntimeError("form completion does not match the waiting workflow step")
    context_state = dict(run.get("context") or {})
    completed_forms = dict(context_state.get("completed_forms") or {})
    completed_forms[str(step_key)] = str(form_session_id)
    context_state["completed_forms"] = completed_forms
    resume_waiting_workflow_step_record(
        str(run_id),
        str(step_key),
        expected_wait_status="awaiting_user",
        expected_run_version=int(run["version"]),
        expected_step_version=int(step_run["version"]),
        result_json=_json_object(
            {**waiting, "form_session_id": str(form_session_id), "completed": True},
            "workflow form result",
        ),
        context_json=_json_object(context_state, "workflow context"),
    )
    await execute_workflow_run(str(run_id))


def reconcile_linked_job(
    job_id: str, *, expected_outcome: tuple[int, str] | None = None,
) -> dict[str, Any] | None:
    """Settle a durable wait from its current job, including a missed early event."""
    from bot.services.background_jobs import hydrate_background_job
    from bot.services.fulfillment import build_order_fulfillment_terminal_event
    from database.requests import get_background_job

    job = hydrate_background_job(get_background_job(job_id), tolerate_invalid=True)
    if job is None or job["state"] not in {"completed", "terminal_failed", "canceled"}:
        return None
    outcome = (int(job["attempts"]), str(job["state"]))
    if expected_outcome is not None and expected_outcome != outcome:
        return None
    run_id, step_key = job.get("workflow_run_id"), job.get("workflow_step_key")
    if not run_id or not step_key:
        return None
    run = get_runtime_workflow_run(str(run_id))
    step_run = get_workflow_step_run(str(run_id), str(step_key))
    if (
        run is None or step_run is None or run["status"] != "awaiting_external"
        or step_run["status"] != "awaiting_external" or run["current_step_key"] != step_key
        or step_run["action_type"] != "enqueue_job"
    ):
        return None
    waiting = _waiting_result(step_run)
    if str(waiting.get("job_id") or "") != str(job_id):
        return None
    context_state = dict(run.get("context") or {})
    completed_jobs = dict(context_state.get("background_jobs") or {})
    job_result = {
        "job_id": str(job_id), "job_type": job["job_type"], "status": job["state"],
        "result_reference": dict(job.get("result_reference") or {}),
        "error_classification": job.get("last_error_classification"),
        "error_code": job.get("last_error_code"),
    }
    completed_jobs[str(step_key)] = job_result
    context_state["background_jobs"] = completed_jobs
    settlement = {
        "expected_wait_status": "awaiting_external",
        "expected_run_version": int(run["version"]),
        "expected_step_version": int(step_run["version"]),
        "expected_job_outcome": (str(job_id), *outcome),
        "result_json": _json_object(
            {**waiting, **job_result, "completed": job["state"] == "completed"},
            "workflow job result",
        ),
        "context_json": _json_object(context_state, "workflow context"),
    }
    if job["state"] == "completed":
        updated, changed = resume_waiting_workflow_step_record(str(run_id), str(step_key), **settlement)
    else:
        _, by_key = _steps(run)
        step = by_key.get(str(step_key))
        if step is None:
            raise RuntimeError("linked workflow definition step is missing")
        updated, changed = fail_waiting_workflow_step_record(
            str(run_id), str(step_key), **settlement,
            failure_step_key=step.get("failure_step_key"),
            error_code=str(job.get("last_error_code") or "background_job_failed"),
            error_detail="The linked background job did not complete successfully.",
            order_terminal_event_factory=build_order_fulfillment_terminal_event,
        )
    return _sync_linked_order(hydrate_workflow_run(updated) or updated) if changed else None


async def _resume_linked_job(context: EventDeliveryContext) -> None:
    event = context.envelope
    if event.event_type not in {"job.completed", "job.failed"}:
        return
    job_id = event.payload.get("job_id")
    state = str(event.payload.get("status") or "")
    if not job_id or state not in {"completed", "terminal_failed", "canceled"}:
        return
    updated = reconcile_linked_job(
        str(job_id), expected_outcome=(int(event.payload.get("attempts") or 0), state),
    )
    if updated is not None and updated["status"] == "queued":
        await execute_workflow_run(str(updated["run_id"]))


async def consume_workflow_event(context: EventDeliveryContext) -> EventConsumerResult:
    """Idempotently resume linked runs and start matching active revisions."""
    await _resume_linked_form(context)
    await _resume_linked_job(context)
    event = context.envelope
    targeted_workflow_id = (
        int(event.payload["target_workflow_id"])
        if event.event_type == "schedule.triggered"
        and event.payload.get("target_workflow_id") is not None
        else None
    )

    async def start_for(workflow: Mapping[str, Any], *, targeted: bool) -> None:

        if event.event_type == "form.completed":
            runtime_trigger = "form_completed"
        elif event.event_type == "schedule.triggered":
            runtime_trigger = "schedule"
        elif event.event_type in {"job.completed", "job.failed"}:
            runtime_trigger = "background_job"
        else:
            runtime_trigger = "event"
        trigger_fields = {
            key: event.payload.get(key)
            for key in (
                "form_session_id",
                "form_id",
                "form_key",
                "form_revision_id",
                "order_id",
        "order_item_id",
        "quantity",
                "schedule_definition_id",
                "schedule_key",
                "schedule_occurrence_id",
                "job_id",
                "job_type",
                "status",
                "result_reference",
            )
            if event.payload.get(key) is not None
        }
        scheduled_context = (
            dict(event.payload.get("workflow_context") or {})
            if targeted and event.event_type == "schedule.triggered"
            else {}
        )
        started = start_workflow_run(
            workflow,
            trigger_type=runtime_trigger,
            execution=context.execution,
            subject=event.subject,
            context={
                **scheduled_context,
                "trigger_event": {
                    "event_id": event.event_id,
                    "event_type": event.event_type,
                    **trigger_fields,
                },
            },
            idempotency_key=f"event:{event.event_id}:workflow:{workflow['id']}",
            trigger_event_id=event.event_id,
        )
        await execute_workflow_run(str(started.run["run_id"]))

    if targeted_workflow_id is not None:
        targeted_workflow = get_workflow(targeted_workflow_id)
        if targeted_workflow is None or targeted_workflow.get("status") != "active":
            raise RuntimeError("scheduled target workflow is unavailable")
        await start_for(targeted_workflow, targeted=True)

    offset = 0
    while True:
        rows, total = list_workflows(
            status="active",
            trigger_types=("form_completed", "event", "schedule", "background_job"),
            offset=offset,
            limit=100,
        )
        for workflow in rows:
            if targeted_workflow_id == int(workflow["id"]):
                continue
            revision = get_workflow_revision(int(workflow["active_revision_id"]))
            if revision is None or not _trigger_matches(revision, event):
                continue
            await start_for(workflow, targeted=False)
        offset += len(rows)
        if not rows or offset >= total:
            break
    return EventConsumerResult("delivered")


async def recover_workflow_runtime(
    *,
    limit: int = 100,
) -> dict[str, Any]:
    recovered = recover_workflow_claims(limit=limit)
    processed = await process_ready_workflow_runs(limit=limit)
    return {"recovered": recovered, "processed": processed}


def reconcile_failed_form_waits(*, limit: int = 100) -> int:
    """Settle canceled, replaced, or expired forms using the pinned failure edge."""
    from database.requests import sync_form_session_statuses
    from bot.services.fulfillment import build_order_fulfillment_terminal_event

    sync_form_session_statuses()
    settled = 0
    for form in list_failed_workflow_form_waits(limit=limit):
        run_id, step_key = str(form["workflow_run_id"]), str(form["workflow_step_key"])
        run = get_runtime_workflow_run(run_id)
        step_run = get_workflow_step_run(run_id, step_key)
        if run is None or step_run is None:
            continue
        _, by_key = _steps(run)
        step = by_key.get(step_key)
        waiting = _waiting_result(step_run)
        if step is None or waiting.get("form_session_id") != form["form_session_id"]:
            continue
        try:
            _, changed = fail_waiting_workflow_step_record(
                run_id, step_key, expected_wait_status="awaiting_user",
                expected_run_version=int(run["version"]),
                expected_step_version=int(step_run["version"]),
                result_json=_json_object(
                    {**waiting, "completed": False, "form_status": form["form_status"]},
                    "workflow form failure",
                ),
                context_json=_json_object(run.get("context") or {}, "workflow context"),
                failure_step_key=step.get("failure_step_key"),
                error_code=f"form_{form['form_status']}",
                error_detail="The linked form did not complete successfully.",
                order_terminal_event_factory=build_order_fulfillment_terminal_event,
            )
        except RuntimeError:
            # Another worker or an explicit cancellation settled this wait first.
            current = get_workflow_step_run(run_id, step_key)
            if current is None or current["status"] == "awaiting_user":
                raise
            continue
        settled += int(changed)
    return settled


async def process_ready_workflow_runs(
    *,
    limit: int = 100,
) -> int:
    """Advance a bounded ready batch without reclaiming live process leases."""
    from bot.services.fulfillment import reconcile_order_fulfillment

    reconcile_failed_form_waits(limit=limit)
    processed = 0
    for job_id in list_terminal_workflow_job_ids(limit=limit):
        processed += int(reconcile_linked_job(job_id) is not None)
    for run_id in list_ready_workflow_run_ids(limit=limit):
        await execute_workflow_run(run_id)
        processed += 1
    return processed + reconcile_order_fulfillment(limit=limit)


def list_actor_workflow_runs(
    execution: ExecutionContext,
    *,
    statuses: tuple[str, ...] = (),
    offset: int = 0,
    limit: int = 50,
) -> tuple[list[dict[str, Any]], int]:
    rows, total = list_workflow_runs(
        actor_id=execution.require_actor(),
        statuses=statuses,
        offset=offset,
        limit=limit,
    )
    return [hydrate_workflow_run(row) or row for row in rows], total


def workflow_run_display(run: Mapping[str, Any], locale: str = "ru") -> dict[str, Any]:
    hydrated = hydrate_workflow_run(run) if "context" not in run else dict(run)
    if hydrated is None:
        return {}
    return {
        **hydrated,
        "display_title": resolve_localized_text(
            hydrated.get("title_json") or hydrated.get("title"),
            locale,
            fallback=str(hydrated.get("workflow_key") or "workflow"),
        ),
    }


__all__ = [
    "MAX_EXECUTION_STEPS",
    "WorkflowStartResult",
    "cancel_workflow_run",
    "consume_workflow_event",
    "execute_workflow_run",
    "get_runtime_workflow_run",
    "handle_workflow_input",
    "hydrate_workflow_run",
    "list_actor_workflow_runs",
    "process_ready_workflow_runs",
    "recover_workflow_runtime",
    "resume_workflow_admin",
    "resume_workflow_extension",
    "retry_workflow_run",
    "start_workflow_run",
    "workflow_run_display",
]
