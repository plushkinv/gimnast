"""Shared HTTP primitives; no business dispatch or caller-selected authority."""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Callable, Literal

from aiohttp import web


class WebInputError(ValueError):
    """Malformed public input, separate from an internal model/projection failure."""


def strict_json(body: bytes):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise WebInputError("duplicate JSON field")
            result[key] = value
        return result

    def nonfinite(_):
        raise WebInputError("nonfinite JSON")

    try:
        return json.loads(body, object_pairs_hook=unique, parse_constant=nonfinite)
    except (ValueError, UnicodeError):
        raise WebInputError("invalid JSON") from None


async def validation_error(exception, context):
    # Pydantic's default errors include input values. They are not public errors.
    return web.json_response({"error": "invalid_request"}, status=400)


@dataclass(frozen=True)
class HttpAccess:
    access: Literal["public", "user", "webhook"]
    verify: Callable | None = None
    retry_policy: str = "manual"
    max_body_bytes: int = 262144
    timeout_seconds: float = 30
    streaming: bool = False


def http_access(access: Literal["public", "user", "webhook"], *, verify=None,
                retry_policy="manual", max_body_bytes=262144, timeout_seconds=30,
                streaming=False):
    """Attach admission metadata to an ordinary aiohttp handler or View.

    A webhook verifier sees the original request and returns its authenticated
    semantic event key. GET callbacks validate their one-use state instead and
    return None. They never enter the operation ledger.
    """
    if access not in {"public", "user", "webhook"}:
        raise ValueError("explicit HTTP access is required")
    if (access == "webhook") != callable(verify):
        raise ValueError("webhook routes require a protocol verifier")
    if retry_policy not in {"manual", "idempotent", "duplicate_ok", "read_only"}:
        raise ValueError("invalid retry policy")
    if type(max_body_bytes) is not int or not 1 <= max_body_bytes <= 21 * 1024 * 1024:
        raise ValueError("invalid HTTP body limit")
    if type(timeout_seconds) not in {int, float} or not 0.1 <= timeout_seconds <= 60:
        raise ValueError("invalid HTTP timeout")
    if type(streaming) is not bool or (streaming and access == "webhook"):
        raise ValueError("invalid streaming policy")
    policy = HttpAccess(access, verify, retry_policy, max_body_bytes, timeout_seconds, streaming)

    def decorate(handler):
        handler.__gimnast_http_access__ = policy
        return handler
    return decorate
