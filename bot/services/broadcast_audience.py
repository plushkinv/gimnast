"""Administrator-facing summaries for the typed broadcast audience."""

from __future__ import annotations

from typing import Any

from database.requests import (
    audience_hash,
    get_broadcast_audience_contract,
    normalize_audience_contract,
)


def _contract(value: Any = None) -> dict[str, Any]:
    return (
        get_broadcast_audience_contract()
        if value is None
        else normalize_audience_contract(value)
    )


def broadcast_audience_state(recipient_count: int, value: Any = None) -> dict[str, Any]:
    """Expose the typed audience snapshot to the contextual editor."""
    count = max(0, int(recipient_count))
    contract = _contract(value)
    return {
        "contract_version": 1,
        "audience": contract,
        "audience_hash": audience_hash(contract),
        "recipient_count": count,
        "launch_blocker": "empty_audience" if count == 0 else None,
    }


__all__ = ["broadcast_audience_state"]
