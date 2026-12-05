"""Administrative review of the existing extension operation ledger."""

from bot.application.context import ExecutionContext
from bot.services.authorization import require_permission
from database.requests import get_extension_core_operation, retry_unknown_extension_operation_record


def get_operation_for_review(operation_id: str, *, execution: ExecutionContext) -> dict | None:
    require_permission(execution.require_actor(), "core.extensions.manage")
    row = get_extension_core_operation(operation_id)
    if row is None:
        return None
    return {key: row[key] for key in (
        "operation_id", "extension_id", "operation_type", "status", "attempt_count",
        "created_at", "retry_policy", "correlation_id",
    )}


def allow_operation_retry(operation_id: str, *, execution: ExecutionContext, expected_attempt: int) -> bool:
    """Authorize only the reviewed attempt; the original caller retries the same key."""
    require_permission(execution.require_actor(), "core.extensions.manage")
    return retry_unknown_extension_operation_record(operation_id, expected_attempt=expected_attempt)
