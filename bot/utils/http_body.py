"""Bounded HTTP body reads shared by inbound and outbound integrations."""

from __future__ import annotations

from typing import Any


async def read_limited_body(stream: Any, limit: int) -> bytes:
    """Read through EOF or one byte beyond the limit; the caller owns timeout."""
    if limit < 0:
        raise ValueError("HTTP body limit must not be negative")
    body = bytearray()
    while len(body) <= limit:
        chunk = await stream.read(min(65_536, limit + 1 - len(body)))
        if not chunk:
            break
        body.extend(chunk)
    return bytes(body)
