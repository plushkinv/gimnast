"""Explicit replay contracts for controlled external operations."""

RETRY_POLICIES = frozenset({"manual", "duplicate_ok", "idempotent", "read_only"})


def normalize_retry_policy(value: str) -> str:
    if not isinstance(value, str) or value not in RETRY_POLICIES:
        raise ValueError("unsupported external operation retry policy")
    return value


def unknown_operation_result(operation_id: str) -> dict:
    return {
        "ok": False, "reason": "outcome_unknown", "retryable": False,
        "operation_id": operation_id,
    }
