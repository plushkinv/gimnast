"""Extension fan-out using the common durable worker and Telegram receipts."""

from collections.abc import Mapping, Sequence
import hashlib

from bot.application.ports import DeliveryError, extension_delivery_scope, send_extension_user
from bot.extensions.registry import _json_mapping, require_capability
from bot.extensions.runtime_context import ensure_mutation_allowed, extension_invocation, require_execution


def delivery_payload(payload: Mapping) -> dict:
    from database.db_extensions import normalize_extension_id

    if set(payload) != {"extension_id", "user_ids", "content"}:
        raise ValueError("invalid extension delivery payload")
    recipients = payload["user_ids"]
    if not isinstance(recipients, (list, tuple)) or not 1 <= len(recipients) <= 1000:
        raise ValueError("delivery batch must contain 1..1000 recipients")
    if any(type(value) is not int or value <= 0 for value in recipients) or len(set(recipients)) != len(recipients):
        raise ValueError("delivery recipients must be distinct internal account IDs")
    content = _json_mapping(payload["content"], "extension delivery content")
    if set(content) - {"page_key", "context", "text", "media", "media_type", "keyboard", "retry_policy"}:
        raise ValueError("unsupported extension delivery content")
    from bot.utils.external_effects import normalize_retry_policy

    if normalize_retry_policy(content.get("retry_policy", "manual")) not in {"manual", "duplicate_ok"}:
        raise ValueError("invalid Telegram delivery retry policy")
    return {"extension_id": normalize_extension_id(payload["extension_id"]), "user_ids": list(recipients), "content": content}


def enqueue_user_delivery(extension_id: str, user_ids: Sequence[int], *, idempotency_key: str, content: Mapping) -> dict:
    from bot.services.background_jobs import enqueue_background_job
    from database.requests import get_user_by_id

    ensure_mutation_allowed("enqueue personal delivery")
    require_capability("telegram.write", extension_id=extension_id)
    require_capability("jobs", extension_id=extension_id)
    execution = require_execution()
    payload = delivery_payload({"extension_id": extension_id, "user_ids": list(user_ids), "content": content})
    for user_id in payload["user_ids"]:
        if not (get_user_by_id(user_id) or {}).get("telegram_id"):
            raise ValueError("delivery recipient has no Telegram identity")
    if not isinstance(idempotency_key, str) or not idempotency_key.strip() or len(idempotency_key) > 128:
        raise ValueError("invalid delivery idempotency key")
    identity = hashlib.sha256(f"{extension_id}:{execution.actor_id}:{idempotency_key}".encode()).hexdigest()
    job, created = enqueue_background_job(
        "core.extension_delivery", payload, execution=execution, idempotency_key=f"delivery:{identity}",
    )
    return {"job_id": job["job_id"], "state": job["state"], "created": created, "recipient_count": len(payload["user_ids"])}


async def run_user_delivery(context) -> dict:
    from bot.worker.runtime import RetryableJobError, TerminalJobError

    payload = delivery_payload(context.payload)
    failures = []
    with extension_delivery_scope(context.execution, surface="worker"), extension_invocation(payload["extension_id"]):
        for user_id in payload["user_ids"]:
            await context.raise_if_cancelled()
            try:
                result = await send_extension_user(
                    payload["extension_id"], user_id,
                    idempotency_key=f"delivery:{context.job['job_id']}:{user_id}", content=payload["content"],
                )
            except DeliveryError as exc:
                if exc.retryable:
                    raise RetryableJobError(exc.code, "Delivery transport is unavailable", retry_after_seconds=exc.retry_after) from exc
                raise TerminalJobError(exc.code, "Delivery transport is unavailable") from exc
            if result.get("retryable") or result.get("reason") == "operation_in_progress":
                raise RetryableJobError("delivery_retryable", "A delivery has not completed", retry_after_seconds=int(result.get("retry_after") or 5))
            if not result.get("ok"):
                failures.append(result.get("operation_id"))
            await context.heartbeat()
    if failures:
        raise TerminalJobError("delivery_requires_review", f"Failed or unknown delivery operations: {len(failures)}; see extension diagnostics")
    return {"recipient_count": len(payload["user_ids"])}
