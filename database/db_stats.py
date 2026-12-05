"""Recipient queries for the current typed broadcast audience."""

from __future__ import annotations

from bot.application.context import ExecutionContext


def get_users_for_broadcast(*, execution: ExecutionContext) -> list[int]:
    """Return the current audience under the caller's explicit trusted execution."""
    from .db_marketing import get_users_for_typed_broadcast

    return get_users_for_typed_broadcast(execution=execution)


def count_users_for_broadcast(*, execution: ExecutionContext) -> int:
    from .db_marketing import count_users_for_typed_broadcast

    return count_users_for_typed_broadcast(execution=execution)


__all__ = ["count_users_for_broadcast", "get_users_for_broadcast"]
