"""Keep an existing database claim alive while awaiting cooperative work."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import TypeVar


_T = TypeVar("_T")


class ClaimLostError(RuntimeError):
    """The operation no longer owns its persisted claim."""


async def await_with_claim_lease(
    operation: Awaitable[_T],
    *,
    renew: Callable[[], bool],
    interval_seconds: float,
) -> _T:
    task = asyncio.ensure_future(operation)
    try:
        while True:
            done, _ = await asyncio.wait({task}, timeout=interval_seconds)
            if not renew():
                raise ClaimLostError("runtime claim was canceled, expired or replaced")
            if done:
                return await task
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
