"""Coordinate confirmed prompts through the existing durable job claim and budget."""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

from bot.application.context import ExecutionContext
from bot.application.ports import DeliveryError, current_presentation
from bot.services.interactions import get_session
from database.requests import get_background_job_by_idempotency, get_form_session_by_interaction, list_interactions_without_prompt_job


logger = logging.getLogger(__name__)


def _generation(session: Mapping[str, Any]) -> int:
    return int(session.get("data", {}).get("prompt_generation", 0))


def _prompt_key(session: Mapping[str, Any]) -> str:
    if session.get("data", {}).get("prompt_resume_key"):
        return str(session["data"]["prompt_resume_key"])
    generation = _generation(session)
    return f"interaction.prompt:{session['session_id']}" + (f":{generation}" if generation else "")


def _active(session: Mapping[str, Any] | None) -> bool:
    return bool(
        session and session["status"] in {"active", "waiting"}
        and (not session.get("expires_at") or str(session["expires_at"]) > datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"))
    )


def _execution(session: Mapping[str, Any]) -> ExecutionContext | None:
    if session["owner_type"] != "core":
        return None
    if session["owner_id"] == "core.forms":
        form = get_form_session_by_interaction(str(session["session_id"]))
        if form is None or form["status"] not in {"active", "queued"}:
            return None
        execution = ExecutionContext.from_record(json.loads(form["execution_json"]))
    elif session["owner_id"] == "core.workflows":
        from bot.services.workflow_runtime import get_runtime_workflow_run, workflow_execution

        run = get_runtime_workflow_run(str(session["data"].get("workflow_run_id") or ""))
        if run is None or run["status"] not in {"running", "awaiting_user"} or run["current_step_key"] != session["data"].get("step_key"):
            return None
        execution = workflow_execution(run)
    else:
        return None
    if execution.actor_id != session["actor_user_id"]:
        raise PermissionError("prompt owner mismatch")
    return execution


def ensure_initial_prompt_job(session_id: str) -> dict[str, Any] | None:
    from bot.services.background_jobs import enqueue_background_job

    session = get_session(session_id)
    if not _active(session) or session.get("current_message_id") is not None:
        return None
    execution = _execution(session)
    if execution is None:
        return None
    existing = get_background_job_by_idempotency(
        "core", "core.interactions", "core.interaction_prompt", _prompt_key(session),
    )
    if existing is not None:
        return existing
    job, _ = enqueue_background_job(
        "core.interaction_prompt", {"session_id": session_id, **({"prompt_generation": _generation(session)} if _generation(session) else {})}, execution=execution,
        idempotency_key=_prompt_key(session),
    )
    return job


def resume_form_prompt(session_id: str, *, execution: ExecutionContext) -> None:
    """An explicit owned resume grants a new bounded delivery attempt batch."""
    from bot.application.forms import get_owned_form_session
    from bot.services.interactions import transition_interaction

    session = get_session(session_id)
    if not _active(session) or session["owner_id"] != "core.forms" or session["current_message_id"] is not None:
        return
    domain = get_form_session_by_interaction(session_id)
    if domain is None:
        return
    get_owned_form_session(str(domain["form_session_id"]), execution=execution)
    if execution.actor_id != session["actor_user_id"]:
        raise PermissionError("prompt owner mismatch")
    job = ensure_initial_prompt_job(session_id)
    if job is None or job["state"] not in {"terminal_failed", "canceled"}:
        return
    request_digest = hashlib.sha256(f"{session_id}\0{execution.request_id}".encode()).hexdigest()
    resume_key = f"interaction.prompt.resume:{request_digest}"
    if get_background_job_by_idempotency("core", "core.interactions", "core.interaction_prompt", resume_key) is not None:
        return
    transition_interaction(
        session_id, expected_version=int(session["version"]), push_history=False,
        data={**session["data"], "prompt_generation": _generation(session) + 1,
              "prompt_resume_key": resume_key},
    )


def discover_initial_prompts(*, limit: int = 100) -> list[str]:
    if current_presentation() is None:
        return []
    result = []
    for session_id in list_interactions_without_prompt_job(limit=limit):
        try:
            job = ensure_initial_prompt_job(session_id)
        except (KeyError, TypeError, ValueError, PermissionError) as exc:
            logger.error("Initial prompt discovery failed: %s", type(exc).__name__)
            continue
        if job is not None:
            result.append(str(job["job_id"]))
    return result


async def deliver_initial_prompt(session_id: str) -> None:
    from bot.worker.runtime import execute_ready_background_job

    job = ensure_initial_prompt_job(session_id)
    if job is not None:
        await execute_ready_background_job(str(job["job_id"]))


async def drain_initial_prompts(*, limit: int = 20) -> None:
    from bot.worker.runtime import execute_ready_background_job

    for job_id in discover_initial_prompts(limit=limit):
        await execute_ready_background_job(job_id)


def prompt_payload(payload: Mapping[str, Any]) -> Mapping[str, Any]:
    value = payload.get("session_id")
    generation = payload.get("prompt_generation", 0)
    if set(payload) - {"session_id", "prompt_generation"} or not isinstance(value, str) or not 1 <= len(value) <= 128 or type(generation) is not int or generation < 0:
        raise ValueError("invalid interaction prompt payload")
    return {"session_id": value, **({"prompt_generation": generation} if generation else {})}


async def run_initial_prompt(context: Any) -> Mapping[str, Any]:
    from bot.worker.runtime import RetryableJobError, TerminalJobError

    session_id = str(context.payload["session_id"])
    session = get_session(session_id)
    if not _active(session):
        return {"status": "inactive"}
    if _generation(session) != context.payload.get("prompt_generation", 0):
        return {"status": "superseded"}
    execution = _execution(session)
    if execution is None:
        return {"status": "inactive"}
    if execution.actor_id != context.execution.actor_id:
        raise TerminalJobError("prompt_owner_mismatch", "Prompt ownership changed.")
    if session.get("current_message_id") is not None:
        return {"status": "delivered"}
    port = current_presentation()
    if port is None:
        raise RetryableJobError("presentation_unavailable", "Prompt transport is unavailable.")
    await context.raise_if_cancelled()
    try:
        await port.deliver_interaction_prompt(session_id, execution=execution)
    except DeliveryError as exc:
        if exc.retryable:
            raise RetryableJobError(exc.code, "Prompt delivery will be retried.", retry_after_seconds=exc.retry_after or 5) from exc
        raise TerminalJobError(exc.code, "Prompt delivery is unavailable.") from exc
    latest = get_session(session_id)
    if not _active(latest):
        return {"status": "inactive"}
    if _generation(latest) != _generation(session):
        return {"status": "superseded"}
    if latest.get("current_message_id") is None:
        raise RetryableJobError("prompt_binding_changed", "Prompt version changed before binding.")
    return {"status": "delivered"}
