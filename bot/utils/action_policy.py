"""Bounded semantic-action policy registry retained for extensions."""

from __future__ import annotations

import inspect
import logging
import re
from collections.abc import Mapping, Sequence
from contextvars import ContextVar
from types import MappingProxyType
from typing import Any, Callable

from bot.application.context import ExecutionContext


logger = logging.getLogger(__name__)

SUPPORTED_CORE_ACTIONS = frozenset({"support.open"})
ACTION_POLICIES: dict[str, dict[str, Any]] = {}
_POLICY_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+$")
_ACTION_POLICY_ACTIVE: ContextVar[bool] = ContextVar(
    "action_policy_active", default=False
)


def normalize_core_action(action: Any) -> str:
    value = str(action or "").strip().casefold()
    if value not in SUPPORTED_CORE_ACTIONS:
        raise ValueError(f"unsupported core action: {value or action!r}")
    return value


def normalize_core_action_params(
    action: Any,
    params: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    normalize_core_action(action)
    if params is None:
        return {}
    if not isinstance(params, Mapping) or params:
        raise ValueError("stage-1 core actions do not accept parameters")
    return {}


def normalize_action_policy_name(name: Any) -> str:
    value = str(name or "").strip().casefold()
    if not _POLICY_NAME_RE.fullmatch(value):
        raise ValueError("policy name must be a dotted lowercase identifier")
    return value


def normalize_action_policy_actions(actions: Sequence[str]) -> tuple[str, ...]:
    if isinstance(actions, (str, bytes)) or not isinstance(actions, Sequence):
        raise ValueError("actions must be a sequence")
    normalized = tuple(normalize_core_action(action) for action in actions)
    if not normalized or len(normalized) != len(set(normalized)):
        raise ValueError("actions must be non-empty and unique")
    return normalized


def register_action_policy(
    extension_id: str,
    name: str,
    *,
    actions: Sequence[str],
    handler: Callable,
    replace: bool = False,
) -> None:
    owner = str(extension_id or "").strip().casefold()
    policy_name = normalize_action_policy_name(name)
    if not owner or not policy_name.startswith(f"{owner}."):
        raise ValueError("policy name must use the extension namespace")
    if not callable(handler):
        raise ValueError("policy handler must be callable")
    if policy_name in ACTION_POLICIES and not replace:
        raise ValueError(f"action policy {policy_name!r} is already registered")
    ACTION_POLICIES[policy_name] = {
        "extension_id": owner,
        "actions": normalize_action_policy_actions(actions),
        "handler": handler,
    }


def remove_action_policies(names: set[str] | Sequence[str]) -> None:
    for name in set(names):
        ACTION_POLICIES.pop(str(name), None)


def ensure_action_policy_read_only(value: Any) -> Any:
    """Recursively expose immutable context containers to extension policies."""
    if isinstance(value, Mapping):
        return MappingProxyType(
            {str(key): ensure_action_policy_read_only(item) for key, item in value.items()}
        )
    if isinstance(value, list):
        return tuple(ensure_action_policy_read_only(item) for item in value)
    if isinstance(value, tuple):
        return tuple(ensure_action_policy_read_only(item) for item in value)
    if isinstance(value, set):
        return frozenset(ensure_action_policy_read_only(item) for item in value)
    return value


def ensure_action_policy_mutation_allowed(operation: str) -> None:
    """Reject extension mutations while a declarative policy is running."""
    from bot.extensions.runtime_context import ensure_mutation_allowed

    ensure_mutation_allowed(operation)
    if _ACTION_POLICY_ACTIVE.get():
        raise RuntimeError(f"{operation} is not allowed inside an action policy")


def normalize_action_policy_decision(raw: Mapping[str, Any] | None) -> dict[str, Any]:
    if raw is None:
        return {"decision": "continue"}
    if not isinstance(raw, Mapping):
        raise ValueError("policy result must be a mapping or None")
    result = dict(raw)
    decision = str(result.get("decision") or "continue").strip().casefold()
    if decision not in {"continue", "deny", "redirect"}:
        raise ValueError("unsupported policy decision")
    normalized: dict[str, Any] = {"decision": decision}
    if "label" in result:
        if not isinstance(result["label"], str):
            raise ValueError("label must be a string")
        normalized["label"] = result["label"]
    if decision == "continue":
        if set(result) - {"decision", "label"}:
            raise ValueError("continue decision contains unsupported fields")
        return normalized
    if decision == "deny":
        allowed = {"decision", "label", "message", "show_alert"}
        if set(result) - allowed:
            raise ValueError("deny decision contains unsupported fields")
        message = result.get("message")
        if message is not None and not isinstance(message, str):
            raise ValueError("message must be a string")
        normalized["message"] = message or ""
        normalized["show_alert"] = bool(result.get("show_alert", True))
        return normalized

    target = str(result.get("target") or "").strip().casefold()
    normalized["target"] = target
    if target == "core_action":
        normalized["action"] = normalize_core_action(result.get("action"))
        normalized["params"] = normalize_core_action_params(
            normalized["action"], result.get("params")
        )
        allowed = {"decision", "label", "target", "action", "params"}
    elif target == "extension_action":
        action = str(result.get("action") or "").strip()
        if not action:
            raise ValueError("extension action is required")
        normalized["action"] = action
        normalized["context"] = dict(result.get("context") or {})
        allowed = {"decision", "label", "target", "action", "context"}
    elif target in {"page", "route"}:
        field = "page_key" if target == "page" else "route_key"
        value = str(result.get(field) or "").strip()
        if not value:
            raise ValueError(f"{field} is required")
        normalized[field] = value
        normalized["context"] = dict(result.get("context") or {})
        allowed = {"decision", "label", "target", field, "context"}
    else:
        raise ValueError("unsupported redirect target")
    if set(result) - allowed:
        raise ValueError("redirect decision contains unsupported fields")
    return normalized


async def run_action_policies(
    action: str,
    params: Mapping[str, Any] | None,
    *,
    execution: ExecutionContext | None,
    source: str,
    phase: str,
    context: Mapping[str, Any] | None = None,
    bot: Any = None,
) -> dict[str, Any]:
    action_name = normalize_core_action(action)
    normalized_params = normalize_core_action_params(action_name, params)
    if source not in {"button", "callback", "extension"}:
        raise ValueError("unsupported policy source")
    if phase not in {"preview", "execute"}:
        raise ValueError("unsupported policy phase")
    if execution is not None and not isinstance(execution, ExecutionContext):
        raise TypeError("policy execution must be a trusted ExecutionContext")
    telegram_id = None
    if ACTION_POLICIES and execution is not None and execution.actor_id is not None:
        from database.requests import get_user_by_id

        account = get_user_by_id(execution.actor_id)
        telegram_id = account.get("telegram_id") if account else None
    accumulated: dict[str, Any] = {"decision": "continue"}
    for registration in ACTION_POLICIES.values():
        if action_name not in registration["actions"]:
            continue
        payload = ensure_action_policy_read_only(
            {
                "action": action_name,
                "params": normalized_params,
                "actor_id": execution.actor_id if execution else None,
                "telegram_id": telegram_id,
                "source": source,
                "phase": phase,
                "context": dict(context or {}),
                "bot_available": bot is not None,
            }
        )
        policy_token = _ACTION_POLICY_ACTIVE.set(True)
        try:
            from bot.extensions.runtime_context import extension_execution_context, extension_invocation

            with extension_execution_context(execution, surface="presentation"), extension_invocation(registration["extension_id"], "policy"):
                raw = registration["handler"](payload)
                if inspect.isawaitable(raw):
                    raw = await raw
                decision = normalize_action_policy_decision(raw)
        except Exception as exc:
            logger.exception("Action policy failed: %s", exc)
            if phase == "preview":
                continue
            return {"decision": "deny", "message": "", "show_alert": True}
        finally:
            _ACTION_POLICY_ACTIVE.reset(policy_token)
        if decision.get("label") is not None:
            accumulated["label"] = decision["label"]
        if decision["decision"] != "continue":
            decision["_extension_id"] = registration["extension_id"]
            if "label" in accumulated and "label" not in decision:
                decision["label"] = accumulated["label"]
            return decision
    return accumulated


__all__ = [
    "ACTION_POLICIES",
    "SUPPORTED_CORE_ACTIONS",
    "ensure_action_policy_read_only",
    "ensure_action_policy_mutation_allowed",
    "normalize_action_policy_actions",
    "normalize_action_policy_decision",
    "normalize_action_policy_name",
    "normalize_core_action",
    "normalize_core_action_params",
    "register_action_policy",
    "remove_action_policies",
    "run_action_policies",
]
