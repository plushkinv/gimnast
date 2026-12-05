"""Trusted execution identity supplied by an adapter, never by request payloads."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Mapping


SOURCES = frozenset({"telegram", "web", "worker", "system"})


@dataclass(frozen=True)
class ExecutionContext:
    actor_id: int | None
    source: str
    request_id: str
    correlation_id: str
    locale: str = "ru"
    timezone: str = "UTC"
    resource_id: int | None = None
    source_metadata: Mapping[str, Any] = field(default_factory=dict)
    origin_source: str | None = None

    def __post_init__(self) -> None:
        for name in ("actor_id", "resource_id"):
            value = getattr(self, name)
            if value is not None and (type(value) is not int or value <= 0):
                raise ValueError(f"{name} must be a positive internal identifier")
        if self.source not in SOURCES:
            raise ValueError("unsupported execution source")
        if self.origin_source is None:
            object.__setattr__(self, "origin_source", self.source)
        elif self.origin_source not in SOURCES:
            raise ValueError("unsupported original execution source")
        for name in ("request_id", "correlation_id"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip() or len(value) > 255:
                raise ValueError(f"{name} must be a bounded non-empty identifier")
        if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]*", self.correlation_id) is None:
            raise ValueError("correlation_id must use the durable event identifier alphabet")
        if not isinstance(self.source_metadata, Mapping):
            raise TypeError("source metadata must be an object")
        encoded = json.dumps(dict(self.source_metadata), allow_nan=False)
        if len(encoded.encode("utf-8")) > 16_384:
            raise ValueError("source metadata exceeds its bounded size")
        # A detached value prevents the caller's dictionary from changing authority.
        object.__setattr__(self, "source_metadata", MappingProxyType(json.loads(encoded)))

    def require_actor(self) -> int:
        if self.actor_id is None:
            raise PermissionError("this operation requires an account")
        return self.actor_id

    def to_record(self) -> dict[str, Any]:
        """Serialize trusted context only at a core-owned durable boundary."""
        return {
            "actor_id": self.actor_id,
            "source": self.source,
            "origin_source": self.origin_source,
            "request_id": self.request_id,
            "correlation_id": self.correlation_id,
            "locale": self.locale,
            "timezone": self.timezone,
            "resource_id": self.resource_id,
            "source_metadata": json.loads(json.dumps(dict(self.source_metadata))),
        }

    def event_metadata(self) -> dict[str, Any]:
        """Keep neutral preferences and scoped resource identity across events."""
        return {
            **json.loads(json.dumps(dict(self.source_metadata))),
            "locale": self.locale,
            "timezone": self.timezone,
            "managed_resource_id": self.resource_id,
            "origin_source": self.origin_source,
        }

    @classmethod
    def from_record(cls, record: Mapping[str, Any]) -> "ExecutionContext":
        """Restore a core-persisted record; adapters must not accept client records."""
        from database.requests import resolve_account_id
        restored = cls(**dict(record))
        if restored.actor_id is None:
            return restored
        from dataclasses import replace
        return replace(restored, actor_id=resolve_account_id(restored.actor_id))
