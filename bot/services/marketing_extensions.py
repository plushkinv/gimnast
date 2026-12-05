"""Bounded extension points for marketing audiences and referral rewards."""

from __future__ import annotations

import asyncio
import inspect
import json
import re
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from bot.application.context import ExecutionContext
from bot.extensions.runtime_context import (
    ensure_mutation_allowed, extension_execution_context, extension_invocation,
)


_LOCAL_KEY_RE = re.compile(r"^[a-z][a-z0-9_.-]{0,95}$")


@dataclass(frozen=True)
class MarketingExtensionRegistration:
    extension_id: str
    key: str
    handler: Callable[[Mapping[str, Any]], Any]


AUDIENCE_PREDICATES: dict[str, MarketingExtensionRegistration] = {}
REFERRAL_REWARD_POLICIES: dict[str, MarketingExtensionRegistration] = {}


def _key(extension_id: str, local_key: str, field: str) -> str:
    normalized_extension = str(extension_id or "").strip().casefold()
    normalized_local = str(local_key or "").strip().casefold()
    if not _LOCAL_KEY_RE.fullmatch(normalized_local):
        raise ValueError(f"{field} is invalid")
    return f"{normalized_extension}.{normalized_local}"


def _register(
    registry: dict[str, MarketingExtensionRegistration],
    *,
    extension_id: str,
    local_key: str,
    handler: Callable[[Mapping[str, Any]], Any],
    field: str,
    replace: bool,
) -> str:
    if not callable(handler):
        raise TypeError(f"{field} handler must be callable")
    if field == "audience predicate" and inspect.iscoroutinefunction(handler):
        raise TypeError(f"{field} handler must be synchronous")
    if not isinstance(replace, bool):
        raise TypeError("replace must be a boolean")
    key = _key(extension_id, local_key, field)
    if key in registry and not replace:
        raise ValueError(f"{field} is already registered")
    registry[key] = MarketingExtensionRegistration(
        extension_id=str(extension_id).strip().casefold(),
        key=key,
        handler=handler,
    )
    return key


def register_audience_predicate(
    extension_id: str,
    predicate_key: str,
    handler: Callable[[Mapping[str, Any]], Any],
    *,
    replace: bool = False,
) -> str:
    """Register a synchronous boolean predicate over a bounded user envelope."""
    return _register(
        AUDIENCE_PREDICATES,
        extension_id=extension_id,
        local_key=predicate_key,
        handler=handler,
        field="audience predicate",
        replace=bool(replace),
    )


def register_referral_reward_policy(
    extension_id: str,
    policy_key: str,
    handler: Callable[[Mapping[str, Any]], Any],
    *,
    replace: bool = False,
) -> str:
    """Register a bounded reward policy that receives a stable idempotency key."""
    return _register(
        REFERRAL_REWARD_POLICIES,
        extension_id=extension_id,
        local_key=policy_key,
        handler=handler,
        field="referral reward policy",
        replace=bool(replace),
    )


def evaluate_audience_predicate(
    key: str, envelope: Mapping[str, Any], *, execution: ExecutionContext,
) -> bool:
    registration = AUDIENCE_PREDICATES.get(str(key).strip().casefold())
    if registration is None:
        raise ValueError("extension audience predicate is unavailable")
    from bot.extensions.registry import _json_mapping
    from bot.utils.action_policy import ensure_action_policy_read_only

    bounded = ensure_action_policy_read_only(_json_mapping(envelope, "audience predicate input"))
    with extension_execution_context(execution, surface="policy"):
        with extension_invocation(registration.extension_id):
            value = registration.handler(bounded)
    if not isinstance(value, bool):
        raise TypeError("extension audience predicate must return a boolean")
    return value


async def execute_referral_reward_policy(
    key: str, envelope: Mapping[str, Any], *, execution: ExecutionContext,
) -> dict[str, Any]:
    ensure_mutation_allowed("execute_referral_reward_policy")
    registration = REFERRAL_REWARD_POLICIES.get(str(key).strip().casefold())
    if registration is None:
        raise ValueError("extension referral reward policy is unavailable")
    from bot.extensions.registry import _json_mapping

    with extension_execution_context(execution, surface="business"):
        with extension_invocation(registration.extension_id):
            value = registration.handler(_json_mapping(envelope, "referral reward input"))
            if inspect.isawaitable(value):
                value = await asyncio.wait_for(value, timeout=300.0)
    if value is None:
        value = {}
    if not isinstance(value, Mapping):
        raise TypeError("extension referral reward policy must return an object")
    if "ok" in value:
        # A controlled request owns its retry budget and external outcome. Do not
        # turn a failed/unknown receipt into a successful referral notification.
        from database.requests import get_extension_core_operation

        receipt = get_extension_core_operation(str(value.get("operation_id") or ""))
        if receipt is None or receipt["extension_id"] != registration.extension_id:
            raise ValueError("referral result requires its own controlled operation")
        if receipt["status"] != "succeeded":
            return {
                "ok": False, "operation_id": receipt["operation_id"],
                "reason": "outcome_unknown" if receipt["status"] in {"unknown", "pending"} else "external_operation_failed",
            }
        value = {"reference": receipt["operation_id"]}
    unknown = set(value) - {"reference", "metadata"}
    if unknown:
        raise ValueError("extension referral reward policy returned unsupported fields")
    reference = str(value.get("reference") or "").strip()
    if len(reference) > 256:
        raise ValueError("extension referral reward reference is too long")
    metadata = value.get("metadata") or {}
    if not isinstance(metadata, Mapping):
        raise TypeError("extension referral reward metadata must be an object")
    encoded = json.dumps(
        dict(metadata),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    if len(encoded.encode("utf-8")) > 4096:
        raise ValueError("extension referral reward metadata is too large")
    return {"ok": True, "reference": reference, "metadata": json.loads(encoded)}


def remove_marketing_extension_registrations(extension_id: str) -> None:
    normalized = str(extension_id or "").strip().casefold()
    for registry in (AUDIENCE_PREDICATES, REFERRAL_REWARD_POLICIES):
        for key, registration in list(registry.items()):
            if registration.extension_id == normalized:
                registry.pop(key, None)


def snapshot_marketing_extension_registries() -> dict[str, Any]:
    return {
        "audience_predicates": dict(AUDIENCE_PREDICATES),
        "referral_reward_policies": dict(REFERRAL_REWARD_POLICIES),
    }


def restore_marketing_extension_registries(snapshot: Mapping[str, Any]) -> None:
    AUDIENCE_PREDICATES.clear()
    AUDIENCE_PREDICATES.update(dict(snapshot.get("audience_predicates") or {}))
    REFERRAL_REWARD_POLICIES.clear()
    REFERRAL_REWARD_POLICIES.update(dict(snapshot.get("referral_reward_policies") or {}))


__all__ = [
    "AUDIENCE_PREDICATES",
    "REFERRAL_REWARD_POLICIES",
    "evaluate_audience_predicate",
    "execute_referral_reward_policy",
    "register_audience_predicate",
    "register_referral_reward_policy",
    "remove_marketing_extension_registrations",
    "restore_marketing_extension_registries",
    "snapshot_marketing_extension_registries",
]
