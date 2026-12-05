"""Strict declarative presentation-access metadata, independent of transport."""

from __future__ import annotations

import json
from typing import Any

from .db_authorization import normalize_permission_key, normalize_scope_key


_POLICY_KEYS = frozenset({"permissions", "any_permissions", "resource_scoped", "scope_key"})


def normalize_access_policy(value: object) -> dict[str, Any]:
    """Validate an object without interpreting templates or resolving grants."""
    if not isinstance(value, dict):
        raise TypeError("access_policy must be an object")
    if set(value) - _POLICY_KEYS:
        raise ValueError("access_policy contains unknown fields")
    normalized: dict[str, Any] = {}
    for key in ("permissions", "any_permissions"):
        if key not in value:
            continue
        permissions = value[key]
        if key == "permissions" and isinstance(permissions, str):
            permissions = [permissions]
        if not isinstance(permissions, list):
            raise TypeError(f"access_policy.{key} must be an array")
        if any(not isinstance(item, str) for item in permissions):
            raise ValueError(f"access_policy.{key} contains an invalid permission")
        normalized[key] = list(dict.fromkeys(normalize_permission_key(item) for item in permissions))
    if "resource_scoped" in value:
        if not isinstance(value["resource_scoped"], bool):
            raise TypeError("access_policy.resource_scoped must be bool")
        normalized["resource_scoped"] = value["resource_scoped"]
    if "scope_key" in value:
        scope = value["scope_key"]
        if not isinstance(scope, str):
            raise ValueError("access_policy.scope_key must be a literal string")
        normalized["scope_key"] = normalize_scope_key(scope)
    return normalized


def serialize_access_policy(value: object) -> str:
    return json.dumps(normalize_access_policy(value), ensure_ascii=False, separators=(",", ":"))
