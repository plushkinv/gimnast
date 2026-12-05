"""Closed built-in workflow action catalog for the durable core runtime."""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from bot.application.context import ExecutionContext

from bot.services.domain_events import create_domain_event, normalize_event_type
from bot.services.form_definitions import get_form_definition_by_key
from bot.services.temp_files import normalize_temp_namespace



WORKFLOW_ACTION_TYPES = (
    "show_page",
    "send_generated_file",
    "start_form",
    "notify_admin",
    "await_admin",
    "await_user",
    "emit_event",
    "grant_access",
    "revoke_access",
    "consume_quota",
    "ensure_initial_quota",
    "schedule_workflow",
    "enqueue_job",
    "complete_subject",
    "extension_action",
)

MAX_ACTION_CONFIG_BYTES = 65_536
_KEY_RE = re.compile(r"^[a-z][a-z0-9_.-]{0,127}$")
_PAGE_RE = re.compile(r"^[a-z][a-z0-9_]{0,127}$")


def _object(value: object, field_name: str) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise TypeError(f"{field_name} must be an object")
    try:
        encoded = json.dumps(
            dict(value),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} must be JSON-compatible") from exc
    if len(encoded.encode("utf-8")) > MAX_ACTION_CONFIG_BYTES:
        raise ValueError(f"{field_name} exceeds its bounded size")
    decoded = json.loads(encoded)
    if not isinstance(decoded, dict):
        raise TypeError(f"{field_name} must be an object")
    return decoded


def _key(value: object, field_name: str) -> str:
    normalized = str(value or "").strip().casefold()
    if not _KEY_RE.fullmatch(normalized):
        raise ValueError(f"invalid {field_name}")
    return normalized


def _page_key(value: object) -> str:
    normalized = str(value or "").strip().casefold()
    if not _PAGE_RE.fullmatch(normalized):
        raise ValueError("invalid workflow page_key")
    return normalized


def _bool(value: object, field_name: str, *, default: bool = False) -> bool:
    if value is None:
        return default
    if not isinstance(value, bool):
        raise TypeError(f"{field_name} must be bool")
    return value


def _unknown(config: Mapping[str, Any], allowed: set[str]) -> None:
    unknown = set(config) - allowed
    if unknown:
        raise ValueError(f"unknown workflow action fields: {sorted(unknown)}")


def _page_config(config: Mapping[str, Any], *, default: str | None = None) -> dict[str, Any]:
    return {
        "page_key": _page_key(config.get("page_key") or default),
        "form_step_key": _key(config["form_step_key"], "form source step") if config.get("form_step_key") else None,
    }


def normalize_workflow_action_config(
    action_type: object,
    value: object,
) -> dict[str, Any]:
    """Validate one action without allowing imports, SQL, or arbitrary callables."""
    action = str(action_type or "").strip().casefold()
    if action not in WORKFLOW_ACTION_TYPES:
        raise ValueError("unsupported workflow action type")
    config = _object(value, "workflow action config")
    if action == "show_page":
        _unknown(config, {"page_key", "force_new", "form_step_key"})
        return {
            **_page_config(config),
            "force_new": _bool(config.get("force_new"), "force_new"),
        }
    if action == "send_generated_file":
        _unknown(config, {"relative_path", "job_step_key", "page_key", "form_step_key", "delivery"})
        delivery = config.get('delivery', 'telegram')
        if delivery not in {'telegram', 'application'}:
            raise ValueError('unsupported generated file delivery')
        raw_path = str(config.get("relative_path") or "").replace("\\", "/").strip()
        job_step_key = (
            _key(config.get("job_step_key"), "job result step key")
            if config.get("job_step_key") is not None
            else None
        )
        if bool(raw_path) == bool(job_step_key):
            raise ValueError("generated file requires exactly one path source")
        if raw_path:
            parts = raw_path.split("/")
            if (
                len(parts) < 3
                or parts[0] != "tmp"
                or any(part in {"", ".", ".."} for part in parts)
                or len(raw_path) > 512
            ):
                raise ValueError("generated files must use a bounded tmp/ relative path")
            normalize_temp_namespace(parts[1])
        return {
            "relative_path": raw_path or None,
            "job_step_key": job_step_key,
            "delivery": delivery,
            **_page_config(config, default="workflow_generated_file"),
        }
    if action == "start_form":
        _unknown(config, {"form_key", "conflict_policy"})
        form_key = str(config.get("form_key") or "").strip().casefold()
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", form_key):
            raise ValueError("invalid workflow form_key")
        conflict = str(config.get("conflict_policy") or "queue").strip().casefold()
        if conflict not in {"reject", "replace", "queue"}:
            raise ValueError("unsupported form conflict policy")
        return {"form_key": form_key, "conflict_policy": conflict}
    if action == "notify_admin":
        _unknown(config, {"permission_key", "page_key", "form_step_key"})
        permission = _key(config.get("permission_key") or "core.workflows.view", "permission key")
        if not permission.startswith("core."):
            raise ValueError("admin notification requires a core permission")
        return {"permission_key": permission, **_page_config(config)}
    if action == "await_admin":
        _unknown(config, {"permission_key"})
        permission = _key(config.get("permission_key") or "core.workflows.manage", "permission key")
        if not permission.startswith("core."):
            raise ValueError("administrator wait requires a core permission")
        return {
            "permission_key": permission,
        }
    if action == "await_user":
        _unknown(config, {"page_key", "form_step_key", "input_key", "input_kind", "conflict_policy"})
        kind = str(config.get("input_kind") or "text").strip().casefold()
        if kind not in {"text", "html", "number", "confirmation"}:
            raise ValueError("unsupported workflow input kind")
        conflict = str(config.get("conflict_policy") or "queue").strip().casefold()
        if conflict not in {"reject", "replace", "queue"}:
            raise ValueError("unsupported workflow input conflict policy")
        return {
            **_page_config(config, default="workflow_awaiting_user"),
            "input_key": _key(config.get("input_key") or "user_input", "workflow input key"),
            "input_kind": kind,
            "conflict_policy": conflict,
        }
    if action == "emit_event":
        _unknown(config, {"event_type", "payload"})
        return {
            "event_type": normalize_event_type(config.get("event_type")),
            "payload": _object(config.get("payload"), "workflow event payload"),
        }
    if action == "grant_access":
        _unknown(
            config,
            {
                "config_key",
                "scope_key",
                "access_kind",
                "reference",
                "duration_seconds",
                "remaining_uses",
                "starts_in_seconds",
            },
        )
        config_key = (
            _key(config.get("config_key"), "access config key")
            if config.get("config_key") is not None
            else None
        )
        scope_value = config.get("scope_key", config.get("access_kind"))
        scope_key = (
            _key(scope_value, "access scope key")
            if scope_value is not None
            else None
        )
        if bool(config_key) == bool(scope_key):
            raise ValueError(
                "grant_access requires exactly one config_key or scope_key"
            )
        duration = config.get("duration_seconds")
        remaining = config.get("remaining_uses")
        starts_in = config.get("starts_in_seconds", 0)
        for value, field_name, minimum, maximum in (
            (duration, "duration_seconds", 1, 316_224_000),
            (remaining, "remaining_uses", 1, 1_000_000_000),
            (starts_in, "starts_in_seconds", 0, 316_224_000),
        ):
            if value is None and field_name != "starts_in_seconds":
                continue
            if (
                isinstance(value, bool)
                or not isinstance(value, int)
                or not minimum <= value <= maximum
            ):
                raise ValueError(f"access {field_name} is invalid")
        if config_key and (
            any(
                value is not None
                for value in (duration, remaining, config.get("reference"))
            )
            or int(starts_in) != 0
        ):
            raise ValueError(
                "Offer access config owns duration, uses, start, and reference"
            )
        return {
            "config_key": config_key,
            "scope_key": scope_key,
            "reference": str(config.get("reference") or "").strip()[:256]
            or None,
            "duration_seconds": duration,
            "remaining_uses": remaining,
            "starts_in_seconds": int(starts_in),
        }
    if action == "revoke_access":
        _unknown(config, {"grant_id", "scope_key", "access_kind", "reference"})
        grant_id = str(config.get("grant_id") or "").strip() or None
        if grant_id is not None and len(grant_id) > 128:
            raise ValueError("access grant_id is too long")
        scope_value = config.get("scope_key", config.get("access_kind"))
        scope_key = (
            _key(scope_value, "access scope key")
            if scope_value is not None
            else None
        )
        if bool(grant_id) == bool(scope_key):
            raise ValueError(
                "revoke_access requires exactly one grant_id or scope_key"
            )
        return {
            "grant_id": grant_id,
            "scope_key": scope_key,
            "reference": str(config.get("reference") or "").strip()[:256]
            or None,
        }
    if action == "ensure_initial_quota":
        from bot.services.access import normalize_quota_terms

        _unknown(config, {"feature_key", "limit", "period", "duration_seconds"})
        return normalize_quota_terms(
            feature_key=config.get("feature_key"), limit=config.get("limit"),
            period=config.get("period", "lifetime"), duration_seconds=config.get("duration_seconds"),
        )
    if action == "consume_quota":
        _unknown(
            config,
            {"quota_key", "feature_key", "amount", "resource_type", "resource_key"},
        )
        amount = config.get("amount", 1)
        if (
            isinstance(amount, bool)
            or not isinstance(amount, int)
            or not 1 <= amount <= 1_000_000_000
        ):
            raise ValueError("quota amount must be a positive integer")
        feature_value = config.get("feature_key", config.get("quota_key"))
        resource_type = str(config.get("resource_type") or "user").strip().casefold()
        if resource_type not in {"user", "telegram_resource", "bounded"}:
            raise ValueError("unsupported quota resource_type")
        resource_key = str(config.get("resource_key") or "").strip()
        if resource_type == "user" and resource_key:
            raise ValueError("user quota must not declare resource_key")
        if resource_type != "user" and not resource_key:
            raise ValueError("resource-scoped quota requires resource_key")
        if len(resource_key) > 256:
            raise ValueError("quota resource_key is too long")
        return {
            "feature_key": _key(feature_value, "quota feature key"),
            "amount": amount,
            "resource_type": resource_type,
            "resource_key": resource_key,
        }
    if action == "schedule_workflow":
        _unknown(config, {"workflow_key", "delay_seconds"})
        delay = config.get("delay_seconds", 0)
        if isinstance(delay, bool) or not isinstance(delay, int) or not 0 <= delay <= 31_536_000:
            raise ValueError("workflow schedule delay is invalid")
        return {"workflow_key": _key(config.get("workflow_key"), "workflow key"), "delay_seconds": delay}
    if action == "enqueue_job":
        _unknown(
            config,
            {"job_type", "payload", "priority", "timeout_seconds", "max_attempts"},
        )
        priority = config.get("priority", 0)
        timeout = config.get("timeout_seconds")
        attempts = config.get("max_attempts")
        if isinstance(priority, bool) or not isinstance(priority, int) or not -100 <= priority <= 100:
            raise ValueError("job priority must be between -100 and 100")
        if timeout is not None and (
            isinstance(timeout, bool) or not isinstance(timeout, int) or not 1 <= timeout <= 86400
        ):
            raise ValueError("job timeout must be between 1 and 86400 seconds")
        if attempts is not None and (
            isinstance(attempts, bool) or not isinstance(attempts, int) or not 1 <= attempts <= 20
        ):
            raise ValueError("job attempt limit must be between 1 and 20")
        return {
            "job_type": _key(config.get("job_type"), "job type"),
            "payload": _object(config.get("payload"), "job payload"),
            "priority": int(priority),
            "timeout_seconds": timeout,
            "max_attempts": attempts,
        }
    if action == "complete_subject":
        _unknown(config, {"status"})
        status = _key(config.get("status") or "completed", "subject status")
        return {"status": status}
    if action == "extension_action":
        _unknown(config, {"extension_id", "action_key", "payload"})
        return {
            "extension_id": _key(config.get("extension_id"), "extension id"),
            "action_key": _key(config.get("action_key"), "extension action key"),
            "payload": _object(config.get("payload"), "extension action payload"),
        }
    raise AssertionError("workflow action catalog is incomplete")


@dataclass(frozen=True)
class WorkflowActionContext:
    run: Mapping[str, Any]
    step: Mapping[str, Any]
    step_run: Mapping[str, Any]
    config: Mapping[str, Any]
    subject: Mapping[str, Any]
    context: Mapping[str, Any]
    actor: Mapping[str, Any]
    chat: Mapping[str, Any]
    locale: str
    execution: ExecutionContext


@dataclass(frozen=True)
class WorkflowActionResult:
    status: str = "completed"
    result: Mapping[str, Any] = field(default_factory=dict)
    context_patch: Mapping[str, Any] = field(default_factory=dict)
    subject_patch: Mapping[str, Any] = field(default_factory=dict)
    emitted_events: tuple[dict[str, Any], ...] = ()
    interaction_session_id: str | None = None
    error_code: str | None = None
    error_detail: str | None = None
    retry_delay_seconds: int = 0


async def execute_workflow_action(context: WorkflowActionContext) -> WorkflowActionResult:
    """Execute application actions; presentation is implemented by an outbound port."""
    action = str(context.step["action_type"])
    config = normalize_workflow_action_config(action, context.config)
    if action == "start_form":
        from bot.application.forms import start_form_session
        from bot.application.ports import present_workflow

        definition = get_form_definition_by_key(str(config["form_key"]))
        if definition is None:
            return WorkflowActionResult(status="terminal_failed", error_code="form_unavailable", error_detail="Configured form is unavailable.")
        domain = start_form_session(
            int(definition["id"]), execution=context.execution, started_by="workflow",
            workflow_run_id=str(context.run["run_id"]), workflow_step_key=str(context.step["step_key"]),
        )
        delivery = await present_workflow(replace(context, context={**dict(context.context), "active_form_session": domain}), optional=True)
        return delivery or WorkflowActionResult(status="awaiting_user", result={"form_session_id": domain["form_session_id"]})
    if action == "await_user":
        from bot.application.ports import present_workflow

        context.execution.require_actor()
        delivery = await present_workflow(context, optional=True)
        return delivery or WorkflowActionResult(status="awaiting_user", result={"input_key": config["input_key"], "input_kind": config["input_kind"]})
    if action == 'send_generated_file':
        from bot.application.workflow_files import retain_workflow_file
        from bot.application.ports import present_workflow

        stored = await retain_workflow_file(context)
        if config['delivery'] == 'application':
            return WorkflowActionResult(result={'file_id': stored['file_id'], 'file_name': stored['file_name']})
        return await present_workflow(context)
    if action in {"show_page", "notify_admin"}:
        from bot.application.ports import present_workflow

        return await present_workflow(context)
    if action == "await_admin":
        return WorkflowActionResult(status="awaiting_admin", result={"permission_key": config["permission_key"]})
    if action == "emit_event":
        event_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"gimnast:workflow-event:{context.run['run_id']}:{context.step['step_key']}:{config['event_type']}",
        ).hex
        envelope = create_domain_event(
            config["event_type"],
            source_type="workflow",
            actor=context.actor,
            chat=context.execution.event_metadata(),
            subject=context.subject,
            payload={**dict(config["payload"]), "workflow_run_id": context.run["run_id"], "workflow_step_key": context.step["step_key"]},
            correlation_id=context.run["correlation_id"],
            idempotency_key=f"workflow:{context.run['run_id']}:{context.step['step_key']}:{config['event_type']}",
            event_id=event_id,
        )
        return WorkflowActionResult(result={"event_id": event_id}, emitted_events=(envelope.to_record(),))
    if action == "complete_subject":
        return WorkflowActionResult(result={"subject_status": config["status"]}, subject_patch={"status": config["status"]})
    if action == "schedule_workflow":
        from bot.services.schedules import schedule_workflow_once

        scheduled, created = schedule_workflow_once(
            config["workflow_key"],
            execution=replace(context.execution, source="system"),
            delay_seconds=int(config["delay_seconds"]),
            idempotency_key=(
                f"workflow:{context.run['run_id']}:"
                f"{context.step['step_key']}:schedule"
            ),
            subject=context.subject,
            context=context.context,
        )
        return WorkflowActionResult(
            result={
                "schedule_definition_id": int(scheduled["id"]),
                "schedule_key": str(scheduled["schedule_key"]),
                "created": created,
            }
        )
    if action == "enqueue_job":
        from bot.services.background_jobs import enqueue_background_job

        job_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            (
                f"gimnast:workflow-job:{context.run['run_id']}:"
                f"{context.step['step_key']}:{config['job_type']}"
            ),
        ).hex
        job, created = enqueue_background_job(
            config["job_type"],
            config["payload"],
            execution=context.execution,
            idempotency_key=(
                f"workflow:{context.run['run_id']}:"
                f"{context.step['step_key']}:job"
            ),
            correlation_id=context.run["correlation_id"],
            priority=int(config["priority"]),
            timeout_seconds=config.get("timeout_seconds"),
            max_attempts=config.get("max_attempts"),
            workflow_run_id=str(context.run["run_id"]),
            workflow_step_key=str(context.step["step_key"]),
            job_id=job_id,
        )
        return WorkflowActionResult(
            status="awaiting_external",
            result={
                "job_id": str(job["job_id"]),
                "job_type": str(job["job_type"]),
                "created": created,
            },
        )
    if action == "extension_action":
        from bot.extensions.registry import execute_extension_workflow_action
        from bot.extensions.runtime_context import extension_execution_context

        extension_context = {
            "extension_id": config["extension_id"],
            "action_key": config["action_key"],
            "payload": dict(config["payload"]),
            "workflow": {
                "run_id": str(context.run["run_id"]),
                "workflow_key": str(context.run["workflow_key"]),
                "revision_id": int(context.run["workflow_revision_id"]),
                "step_key": str(context.step["step_key"]),
                "correlation_id": str(context.run["correlation_id"]),
            },
            "actor": dict(context.actor),
            "chat": dict(context.chat),
            "subject": dict(context.subject),
            "context": dict(context.context),
            "locale": context.locale,
        }
        try:
            with extension_execution_context(context.execution):
                result = await execute_extension_workflow_action(
                    str(config["extension_id"]),
                    str(config["action_key"]),
                    extension_context,
                )
        except KeyError:
            return WorkflowActionResult(
                status="terminal_failed",
                error_code="extension_action_unavailable",
                error_detail="The configured extension action is unavailable.",
            )
        except Exception as exc:
            return WorkflowActionResult(
                status="terminal_failed",
                error_code="extension_action_failed",
                error_detail=type(exc).__name__,
            )
        return WorkflowActionResult(
            status=str(result.get("status") or "completed"),
            result=dict(result.get("result") or {}),
            context_patch=dict(result.get("context_patch") or {}),
            subject_patch=dict(result.get("subject_patch") or {}),
            error_code=result.get("error_code"),
            error_detail=result.get("error_detail"),
            retry_delay_seconds=int(result.get("retry_delay_seconds") or 0),
        )
    if action == "grant_access":
        from bot.services.access import grant_access, grant_access_from_order_item_config

        actor_id = context.execution.actor_id
        if actor_id is None:
            return WorkflowActionResult(
                status="terminal_failed",
                error_code="access_recipient_missing",
                error_detail="grant_access requires a workflow user actor.",
            )
        semantic_key = (
            f"workflow:{context.run['run_id']}:{context.step['step_key']}:grant"
        )
        try:
            if config.get("config_key"):
                order_item_id = context.subject.get("order_item_id")
                if order_item_id is None:
                    return WorkflowActionResult(
                        status="terminal_failed",
                        error_code="access_order_missing",
                        error_detail="Offer access config requires an OrderItem subject.",
                    )
                granted = grant_access_from_order_item_config(
                    execution=replace(context.execution, source="system"),
                    order_item_id=int(order_item_id),
                    config_key=config["config_key"],
                    workflow_run_id=str(context.run["run_id"]),
                    workflow_step_key=str(context.step["step_key"]),
                    idempotency_key=semantic_key,
                    correlation_id=str(context.run["correlation_id"]),
                )
            else:
                granted = grant_access(
                    execution=replace(context.execution, source="system"),
                    scope_key=config["scope_key"],
                    duration_seconds=config.get("duration_seconds"),
                    remaining_uses=config.get("remaining_uses"),
                    starts_in_seconds=int(config.get("starts_in_seconds") or 0),
                    reference=config.get("reference"),
                    source_order_id=context.subject.get("order_id"),
                    source_order_item_id=context.subject.get("order_item_id"),
                    source_workflow_run_id=str(context.run["run_id"]),
                    source_workflow_step_key=str(context.step["step_key"]),
                    idempotency_key=semantic_key,
                    correlation_id=str(context.run["correlation_id"]),
                )
        except (KeyError, TypeError, ValueError, RuntimeError) as exc:
            return WorkflowActionResult(
                status="terminal_failed",
                error_code="access_grant_failed",
                error_detail=type(exc).__name__,
            )
        return WorkflowActionResult(
            result={
                "access_grant_id": str(granted.access["grant_id"]),
                "scope_key": str(granted.access["scope_key"]),
                "state": str(granted.access["state"]),
                "quota_ids": [str(item["quota_id"]) for item in granted.quotas],
                "created": granted.created,
            },
            context_patch={
                "access": {
                    "status": str(granted.access["state"]),
                    "kind": str(granted.access["scope_key"]),
                    "scope_key": str(granted.access["scope_key"]),
                    "starts_at": granted.access.get("starts_at"),
                    "expires_at": granted.access.get("expires_at"),
                }
            },
            subject_patch={
                "access_grant_id": str(granted.access["grant_id"])
            },
        )
    if action == "revoke_access":
        from bot.services.access import revoke_access

        actor_id = context.execution.actor_id
        if actor_id is None:
            return WorkflowActionResult(
                status="terminal_failed",
                error_code="access_recipient_missing",
                error_detail="revoke_access requires a workflow user actor.",
            )
        try:
            access, changed = revoke_access(
                execution=replace(context.execution, source="system"),
                source_workflow_run_id=str(context.run["run_id"]),
                source_workflow_step_key=str(context.step["step_key"]),
                grant_id=config.get("grant_id"),
                scope_key=config.get("scope_key"),
                source_order_id=context.subject.get("order_id"),
                source_order_item_id=context.subject.get("order_item_id"),
                idempotency_key=(
                    f"workflow:{context.run['run_id']}:"
                    f"{context.step['step_key']}:revoke"
                ),
                correlation_id=str(context.run["correlation_id"]),
            )
        except (KeyError, TypeError, ValueError, RuntimeError) as exc:
            return WorkflowActionResult(
                status="terminal_failed",
                error_code="access_revoke_failed",
                error_detail=type(exc).__name__,
            )
        return WorkflowActionResult(
            result={
                "access_grant_id": str(access["grant_id"]),
                "scope_key": str(access["scope_key"]),
                "state": str(access["state"]),
                "changed": changed,
            },
            context_patch={
                "access": {
                    "status": str(access["state"]),
                    "kind": str(access["scope_key"]),
                    "scope_key": str(access["scope_key"]),
                }
            },
        )
    if action == "ensure_initial_quota":
        from bot.services.access import provision_usage_quota

        if context.execution.actor_id is None:
            return WorkflowActionResult(status="terminal_failed", error_code="quota_recipient_missing")
        try:
            quota, created = provision_usage_quota(
                execution=replace(context.execution, source="system"), **config,
                idempotency_key=f"initial-quota:{config['feature_key']}",
                source_workflow_run_id=str(context.run["run_id"]),
                source_workflow_step_key=str(context.step["step_key"]),
            )
        except (KeyError, TypeError, ValueError, RuntimeError) as exc:
            return WorkflowActionResult(
                status="terminal_failed", error_code="initial_quota_failed", error_detail=type(exc).__name__,
            )
        return WorkflowActionResult(result={
            "quota_id": str(quota["quota_id"]), "feature_key": str(quota["feature_key"]),
            "remaining": int(quota["remaining"]), "created": created,
        })
    if action == "consume_quota":
        from bot.services.access import (
            QuotaExceededError,
            QuotaUnavailableError,
            consume_quota,
        )

        actor_id = context.execution.actor_id
        if actor_id is None:
            return WorkflowActionResult(
                status="terminal_failed",
                error_code="quota_recipient_missing",
                error_detail="consume_quota requires a workflow user actor.",
            )
        try:
            consumed = consume_quota(
                execution=context.execution,
                source_workflow_run_id=str(context.run["run_id"]),
                source_workflow_step_key=str(context.step["step_key"]),
                feature_key=config["feature_key"],
                amount=int(config["amount"]),
                resource_type=str(config["resource_type"]),
                resource_key=str(config["resource_key"]),
                idempotency_key=(
                    f"workflow:{context.run['run_id']}:"
                    f"{context.step['step_key']}:quota"
                ),
                correlation_id=str(context.run["correlation_id"]),
            )
        except QuotaExceededError:
            return WorkflowActionResult(
                status="terminal_failed",
                error_code="quota_exhausted",
                error_detail="The requested quota is exhausted.",
            )
        except QuotaUnavailableError:
            return WorkflowActionResult(
                status="terminal_failed",
                error_code="quota_unavailable",
                error_detail="No active quota entitlement is available.",
            )
        except (KeyError, TypeError, ValueError, RuntimeError) as exc:
            return WorkflowActionResult(
                status="terminal_failed",
                error_code="quota_consume_failed",
                error_detail=type(exc).__name__,
            )
        quota = consumed.quota
        return WorkflowActionResult(
            result={
                "quota_id": str(quota["quota_id"]),
                "feature_key": str(quota["feature_key"]),
                "amount": int(config["amount"]),
                "remaining": int(quota["remaining"]),
                "operation_id": str(consumed.operation["operation_id"]),
                "changed": consumed.changed,
            },
            context_patch={
                "quota": {
                    "status": str(quota["state"]),
                    "feature_key": str(quota["feature_key"]),
                    "limit": int(quota["quota_limit"]),
                    "used": int(quota["used"]),
                    "remaining": int(quota["remaining"]),
                }
            },
        )
    raise AssertionError("workflow action catalog is incomplete")


__all__ = [
    "MAX_ACTION_CONFIG_BYTES",
    "WORKFLOW_ACTION_TYPES",
    "WorkflowActionContext",
    "WorkflowActionResult",
    "execute_workflow_action",
    "normalize_workflow_action_config",
]
