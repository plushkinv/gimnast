"""Validated enqueue, lifecycle, recovery, and diagnostics for durable jobs."""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

from bot.application.context import ExecutionContext
from bot.application.authorization import require_application_permission

from bot.services.domain_events import create_domain_event
from bot.worker.registry import (
    get_job_handler_definition,
    list_job_handler_definitions,
    normalize_job_type,
)
from database.requests import (
    background_job_diagnostics,
    get_background_job,
    insert_background_job_record,
    list_background_job_attempts,
    list_background_jobs,
    list_expired_background_job_claims,
    recover_background_job_claim_record,
    request_background_job_cancel_record,
    retry_background_job_record,
    settle_background_job_record,
    update_worker_runtime_status,
)


MAX_JOB_PAYLOAD_BYTES = 131_072
MAX_JOB_RESULT_REFERENCE_BYTES = 65_536
_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}$")


def _identifier(value: object, field: str) -> str:
    normalized = str(value or "").strip()
    if not _IDENTIFIER_RE.fullmatch(normalized):
        raise ValueError(f"invalid {field}")
    return normalized


def _mapping_json(value: object, field: str, *, max_bytes: int) -> tuple[dict[str, Any], str]:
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


def _decode_mapping(value: object, field: str) -> dict[str, Any]:
    try:
        decoded = json.loads(str(value or "{}"))
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise ValueError(f"persisted {field} JSON is invalid") from exc
    if not isinstance(decoded, dict):
        raise ValueError(f"persisted {field} JSON is not an object")
    return decoded


def hydrate_background_job(
    record: Mapping[str, Any] | None,
    *,
    tolerate_invalid: bool = False,
) -> dict[str, Any] | None:
    if record is None:
        return None
    result = dict(record)
    try:
        result["payload"] = _decode_mapping(result.get("payload_json"), "job payload")
        result["result_reference"] = _decode_mapping(
            result.get("result_reference_json"), "job result reference"
        )
    except ValueError:
        if not tolerate_invalid:
            raise
        result["payload"] = {}
        result["result_reference"] = {}
        result["invalid_persisted_json"] = True
    return result


def enqueue_background_job(
    job_type: object,
    payload: Mapping[str, Any] | None,
    *,
    execution: ExecutionContext,
    idempotency_key: object,
    correlation_id: object | None = None,
    priority: int = 0,
    timeout_seconds: int | None = None,
    max_attempts: int | None = None,
    workflow_run_id: str | None = None,
    workflow_step_key: str | None = None,
    schedule_occurrence_id: str | None = None,
    job_id: object | None = None,
    _conn=None,
) -> tuple[dict[str, Any], bool]:
    """Validate a registered job and persist one idempotent queue item."""
    normalized_type = normalize_job_type(job_type)
    definition = get_job_handler_definition(normalized_type)
    if definition is None:
        raise ValueError("background job type is not registered")
    raw_payload, _ = _mapping_json(
        payload, "background job payload", max_bytes=MAX_JOB_PAYLOAD_BYTES
    )
    if definition.owner_type == "extension":
        raw_payload = {"contract_version": 1, "payload": raw_payload, "execution": execution.to_record()}
    normalized_payload = definition.payload_validator(raw_payload)
    _, payload_json = _mapping_json(
        normalized_payload,
        "normalized background job payload",
        max_bytes=MAX_JOB_PAYLOAD_BYTES,
    )
    bounded_priority = int(priority)
    if isinstance(priority, bool) or not -100 <= bounded_priority <= 100:
        raise ValueError("background job priority must be between -100 and 100")
    timeout = int(
        definition.default_timeout_seconds
        if timeout_seconds is None
        else timeout_seconds
    )
    attempts = int(
        definition.default_max_attempts if max_attempts is None else max_attempts
    )
    if not 1 <= timeout <= 86400:
        raise ValueError("background job timeout must be between 1 and 86400 seconds")
    if not 1 <= attempts <= 20:
        raise ValueError("background job attempt limit must be between 1 and 20")
    if (workflow_run_id is None) != (workflow_step_key is None):
        raise ValueError("workflow job linkage requires both run and step")
    normalized_idempotency = _identifier(
        idempotency_key, "background job idempotency key"
    )
    default_job_id = uuid.uuid5(
        uuid.NAMESPACE_URL,
        (
            f"gimnast:job:{definition.owner_type}:{definition.owner_id}:"
            f"{definition.job_type}:{normalized_idempotency}"
        ),
    ).hex
    normalized_id = _identifier(
        job_id or default_job_id, "background job id"
    )
    normalized_correlation = _identifier(
        correlation_id or execution.correlation_id, "background job correlation id"
    )
    record = {
        "job_id": normalized_id,
        "owner_type": definition.owner_type,
        "owner_id": definition.owner_id,
        "job_type": definition.job_type,
        "payload_version": definition.payload_version,
        "payload_json": payload_json,
        "execution_json": json.dumps(execution.to_record(), sort_keys=True, allow_nan=False),
        "priority": bounded_priority,
        "idempotency_key": normalized_idempotency,
        "max_attempts": attempts,
        "initial_max_attempts": attempts,
        "timeout_seconds": timeout,
        "owner_concurrency_limit": definition.concurrency_limit,
        "correlation_id": normalized_correlation,
        "workflow_run_id": workflow_run_id,
        "workflow_step_key": workflow_step_key,
        "schedule_occurrence_id": schedule_occurrence_id,
    }
    stored, created = insert_background_job_record(record, conn=_conn)
    semantic_fields = (
        "owner_type",
        "owner_id",
        "job_type",
        "payload_version",
        "priority",
        "idempotency_key",
        "initial_max_attempts",
        "timeout_seconds",
        "workflow_run_id",
        "workflow_step_key",
        "schedule_occurrence_id",
    )
    def request_semantics(value: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        authority = ExecutionContext.from_record(_decode_mapping(value["execution_json"], "job execution")).to_record()
        authority.pop("request_id", None)
        authority.pop("correlation_id", None)
        content = _decode_mapping(value["payload_json"], "job payload")
        if definition.owner_type == "extension":
            # The runtime supplies this envelope; tracing identifiers are not
            # request operands, while actor, source, and delivery scope remain so.
            content = {**content, "execution": authority}
        return authority, content

    if (
        any(str(stored.get(key)) != str(record.get(key)) for key in semantic_fields)
        or request_semantics(stored) != request_semantics(record)
    ):
        raise ValueError("background job idempotency key was reused with another request")
    return hydrate_background_job(stored) or stored, created


def _job_event(
    job: Mapping[str, Any],
    *,
    event_type: str,
    status: str,
    result_reference: Mapping[str, Any] | None = None,
    error_classification: str | None = None,
    error_code: str | None = None,
) -> dict[str, Any] | None:
    # Presentation retries are not domain work and must not trigger workflows.
    if job["job_type"] == "core.interaction_prompt":
        return None
    job_id = str(job["job_id"])
    outcome_key = f"{job_id}:{int(job.get('attempts') or 0)}:{status}:{event_type}"
    execution = ExecutionContext.from_record(_decode_mapping(job["execution_json"], "job execution"))
    event_id = uuid.uuid5(
        uuid.NAMESPACE_URL,
        f"gimnast:background-job:{outcome_key}",
    ).hex
    envelope = create_domain_event(
        event_type,
        source_type="job",
        actor={"kind": "user" if execution.actor_id else "system", "user_id": execution.actor_id},
        chat=execution.event_metadata(),
        subject={"type": "job", "key": job_id, "job_id": job_id, "status": status},
        payload={
            "job_id": job_id,
            "job_type": str(job["job_type"]),
            "owner_type": str(job["owner_type"]),
            "owner_id": str(job["owner_id"]),
            "status": str(status),
            "attempts": int(job.get("attempts") or 0),
            "workflow_run_id": job.get("workflow_run_id"),
            "workflow_step_key": job.get("workflow_step_key"),
            "schedule_occurrence_id": job.get("schedule_occurrence_id"),
            "result_reference": dict(result_reference or {}),
            "error_classification": error_classification,
            "error_code": error_code,
        },
        correlation_id=job["correlation_id"],
        idempotency_key=f"job-outcome:{event_id}",
        event_id=event_id,
    )
    return envelope.to_record()


def settle_background_job(
    job: Mapping[str, Any],
    *,
    claim_token: str,
    state: str,
    result_reference: Mapping[str, Any] | None = None,
    error_classification: str | None = None,
    error_code: str | None = None,
    error_detail: str | None = None,
    retry_delay_seconds: int = 0,
) -> dict[str, Any]:
    normalized_result, result_json = _mapping_json(
        result_reference,
        "background job result reference",
        max_bytes=MAX_JOB_RESULT_REFERENCE_BYTES,
    )
    event_record = None
    if state == "completed":
        event_record = _job_event(
            job,
            event_type="job.completed",
            status=state,
            result_reference=normalized_result,
        )
        attempt_status = "completed"
    elif state == "retryable_failed":
        attempt_status = "retryable_failed"
    elif state == "canceled":
        event_record = _job_event(
            job,
            event_type="job.failed",
            status=state,
            error_classification="canceled",
            error_code=error_code or "canceled",
        )
        attempt_status = "canceled"
    elif state == "terminal_failed":
        event_record = _job_event(
            job,
            event_type="job.failed",
            status=state,
            error_classification=error_classification,
            error_code=error_code,
        )
        attempt_status = (
            "timed_out" if error_classification == "timeout" else "terminal_failed"
        )
    else:
        raise ValueError("unsupported background job settlement state")
    settled = settle_background_job_record(
        str(job["job_id"]),
        claim_token=str(claim_token),
        state=state,
        attempt_status=attempt_status,
        result_reference_json=result_json,
        error_classification=error_classification,
        error_code=error_code,
        error_detail=error_detail,
        retry_delay_seconds=retry_delay_seconds,
        event_record=event_record,
    )
    if settled is None:
        raise RuntimeError("background job settlement lost its claim")
    return hydrate_background_job(settled, tolerate_invalid=True) or settled


def background_job_cancellation_event(job: Mapping[str, Any]) -> dict[str, Any] | None:
    """Build the existing terminal event for an enclosing cancellation transaction."""
    return _job_event(job, event_type="job.failed", status="canceled", error_classification="canceled", error_code="canceled")


def cancel_background_job(job_id: str, *, execution: ExecutionContext) -> tuple[dict[str, Any], bool]:
    require_application_permission(execution, "core.jobs.manage")
    current = get_background_job(str(job_id))
    if current is None:
        raise KeyError("background job not found")
    event = background_job_cancellation_event(current)
    result, immediate = request_background_job_cancel_record(
        str(job_id), event_record=event
    )
    if result is None:
        raise KeyError("background job not found")
    return hydrate_background_job(result, tolerate_invalid=True) or result, immediate


def retry_background_job(job_id: str, *, execution: ExecutionContext) -> dict[str, Any]:
    require_application_permission(execution, "core.jobs.manage")
    result = retry_background_job_record(str(job_id))
    if result is None:
        raise ValueError("background job is not retryable")
    return hydrate_background_job(result, tolerate_invalid=True) or result


def recover_background_job_runtime(*, limit: int = 200) -> dict[str, int]:
    """Recover expired claims without replaying an ambiguous handler."""
    counts = {"retryable": 0, "terminal": 0, "canceled": 0, "lost_race": 0}
    for job in list_expired_background_job_claims(limit=limit):
        try:
            definition = get_job_handler_definition(job["job_type"])
        except ValueError:
            definition = None
        cancellation = bool(job.get("cancellation_requested"))
        retry_safe = definition is not None and definition.replay_safe
        if cancellation:
            state = "canceled"
            classification = "canceled"
            code = "canceled"
            detail = "Cancellation was recovered after the worker lease expired."
            bucket = "canceled"
        elif retry_safe and int(job["attempts"]) < int(job["max_attempts"]):
            state = "retryable_failed"
            classification = "retryable"
            code = "claim_expired"
            detail = "A replay-safe worker claim expired and was requeued."
            bucket = "retryable"
        else:
            state = "terminal_failed"
            classification = (
                "terminal" if definition is None else "ambiguous_external_effect"
            )
            code = "handler_unavailable" if definition is None else "ambiguous_external_effect"
            detail = (
                "The registered handler is unavailable."
                if definition is None
                else "The interrupted job is not safe to replay after restart."
            )
            bucket = "terminal"
        event_record = None
        if state in {"terminal_failed", "canceled"}:
            event_record = _job_event(
                job,
                event_type="job.failed",
                status=state,
                error_classification=classification,
                error_code=code,
            )
        recovered = recover_background_job_claim_record(
            str(job["job_id"]),
            expected_claim_token=str(job["claim_token"]),
            state=state,
            error_classification=classification,
            error_code=code,
            error_detail=detail,
            event_record=event_record,
        )
        if recovered is None:
            counts["lost_race"] += 1
        else:
            counts[bucket] += 1
    return counts


def get_background_job_detail(job_id: str) -> dict[str, Any] | None:
    job = hydrate_background_job(
        get_background_job(str(job_id)), tolerate_invalid=True
    )
    if job is None:
        return None
    job["attempt_records"] = list_background_job_attempts(str(job_id))
    return job


def list_background_job_records(
    *,
    states: tuple[str, ...] = (),
    offset: int = 0,
    limit: int = 50,
) -> tuple[list[dict[str, Any]], int]:
    rows, total = list_background_jobs(states=states, offset=offset, limit=limit)
    return [
        hydrate_background_job(item, tolerate_invalid=True) or item for item in rows
    ], total


def job_runtime_overview() -> dict[str, Any]:
    diagnostics = background_job_diagnostics()
    diagnostics["registered_types"] = [
        {
            "job_type": item.job_type,
            "owner_type": item.owner_type,
            "owner_id": item.owner_id,
            "payload_version": item.payload_version,
            "replay_safe": item.replay_safe,
            "default_timeout_seconds": item.default_timeout_seconds,
            "default_max_attempts": item.default_max_attempts,
            "concurrency_limit": item.concurrency_limit,
        }
        for item in list_job_handler_definitions()
    ]
    return diagnostics


def persist_worker_status(
    *,
    worker_id: str,
    state: str,
    active_jobs: int,
    concurrency: int,
    last_cycle: Mapping[str, Any] | None = None,
) -> None:
    _, encoded = _mapping_json(
        {
            "worker_id": _identifier(worker_id, "worker id"),
            "state": str(state)[:32],
            "active_jobs": max(0, int(active_jobs)),
            "concurrency": max(1, int(concurrency)),
            "last_seen_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
            "last_cycle": dict(last_cycle or {}),
        },
        "worker status",
        max_bytes=16_384,
    )
    update_worker_runtime_status(encoded)


__all__ = [
    "MAX_JOB_PAYLOAD_BYTES",
    "MAX_JOB_RESULT_REFERENCE_BYTES",
    "cancel_background_job",
    "enqueue_background_job",
    "get_background_job_detail",
    "hydrate_background_job",
    "job_runtime_overview",
    "list_background_job_records",
    "persist_worker_status",
    "recover_background_job_runtime",
    "retry_background_job",
    "settle_background_job",
]
