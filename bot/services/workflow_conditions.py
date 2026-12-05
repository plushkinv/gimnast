"""Closed declarative condition language for workflow steps."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal, InvalidOperation
from typing import Any


WORKFLOW_CONDITION_OPERATORS = frozenset(
    {
        "equals",
        "not_equals",
        "exists",
        "in",
        "greater_than",
        "less_than",
        "status",
    }
)

_SOURCE_FIELDS: dict[str, frozenset[str] | None] = {
    "subject": frozenset(
        {
            "type",
            "key",
            "status",
            "user_id",
            "chat_id",
            "resource_id",
            "form_session_id",
            "order_id", "order_item_id", "quantity",
            "access_grant_id",
            "job_id",
            "extension_id",
            "entity_id",
        }
    ),
    "actor": frozenset({"kind", "user_id"}),
    "chat": frozenset({"chat_id", "thread_id", "resource_id", "type"}),
    "run": frozenset({"status", "workflow_key", "trigger_type"}),
    "form_answer": None,
    "access": frozenset(
        {
            "status",
            "state",
            "kind",
            "scope_key",
            "starts_at",
            "expires_at",
            "remaining_uses",
        }
    ),
    "quota": frozenset(
        {
            "status",
            "state",
            "feature_key",
            "limit",
            "used",
            "remaining",
            "reset_at",
        }
    ),
}


def _scalar(value: Any, field: str) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        result = list(value)
        if len(result) > 100 or any(
            item is not None and not isinstance(item, (str, int, float, bool))
            for item in result
        ):
            raise ValueError(f"{field} must contain bounded scalar values")
        return result
    raise ValueError(f"{field} must be a scalar or bounded scalar list")


def _field(source: str, value: object) -> str:
    normalized = str(value or "").strip().casefold()
    if not normalized or len(normalized) > 128:
        raise ValueError("condition field is invalid")
    allowed = _SOURCE_FIELDS[source]
    if allowed is None:
        if not normalized[0].isalpha() or any(
            character not in "abcdefghijklmnopqrstuvwxyz0123456789_.-"
            for character in normalized
        ):
            raise ValueError("form answer field is invalid")
    elif normalized not in allowed:
        raise ValueError(f"condition field is not allowed for {source}")
    return normalized


def normalize_workflow_condition(
    value: object,
    *,
    _depth: int = 0,
    _budget: list[int] | None = None,
) -> dict[str, Any] | None:
    """Validate one non-executable condition tree and return a clean copy."""
    if value is None or value == {}:
        return None
    if not isinstance(value, Mapping):
        raise TypeError("workflow condition must be an object")
    if _depth > 6:
        raise ValueError("workflow condition nesting is too deep")
    budget = _budget if _budget is not None else [0]
    budget[0] += 1
    if budget[0] > 50:
        raise ValueError("workflow condition has too many nodes")
    item = dict(value)
    combinators = [key for key in ("all", "any", "not") if key in item]
    if combinators:
        if len(combinators) != 1 or set(item) != {combinators[0]}:
            raise ValueError("condition combinators cannot contain extra fields")
        key = combinators[0]
        if key == "not":
            child = normalize_workflow_condition(
                item[key], _depth=_depth + 1, _budget=budget
            )
            if child is None:
                raise ValueError("not condition cannot be empty")
            return {"not": child}
        raw_children = item[key]
        if not isinstance(raw_children, Sequence) or isinstance(
            raw_children, (str, bytes, bytearray)
        ):
            raise TypeError(f"{key} condition must be a list")
        if not 1 <= len(raw_children) <= 20:
            raise ValueError(f"{key} condition must contain 1..20 items")
        children = [
            normalize_workflow_condition(
                child, _depth=_depth + 1, _budget=budget
            )
            for child in raw_children
        ]
        if any(child is None for child in children):
            raise ValueError("condition list cannot contain empty items")
        return {key: children}

    allowed_keys = {"operator", "source", "field", "value", "key", "step_key"}
    unknown = set(item) - allowed_keys
    if unknown:
        raise ValueError(f"unknown workflow condition fields: {sorted(unknown)}")
    operator = str(item.get("operator") or "").strip().casefold()
    if operator not in WORKFLOW_CONDITION_OPERATORS:
        raise ValueError("unsupported workflow condition operator")
    source = str(item.get("source") or "").strip().casefold()
    if source not in _SOURCE_FIELDS:
        raise ValueError("unsupported workflow condition source")
    if source == "form_answer":
        from bot.services.form_definitions import normalize_form_key

        field = normalize_form_key(item.get("field"), field="form answer field")
    else:
        field = _field(source, item.get("field"))
    normalized: dict[str, Any] = {
        "operator": operator,
        "source": source,
        "field": field,
    }
    if source == "form_answer":
        normalized["step_key"] = _field("form_answer", item.get("step_key"))
    elif "step_key" in item:
        raise ValueError("condition step_key is supported only for form_answer")
    if source in {"access", "quota"}:
        selector = str(item.get("key") or "").strip().casefold()
        if selector:
            if (
                len(selector) > 128
                or not selector[0].isalpha()
                or any(
                    character
                    not in "abcdefghijklmnopqrstuvwxyz0123456789_.:-"
                    for character in selector
                )
            ):
                raise ValueError(f"condition {source} key is invalid")
            normalized["key"] = selector
    elif "key" in item:
        raise ValueError(f"condition key selector is not supported for {source}")
    if operator != "exists":
        if "value" not in item:
            raise ValueError("workflow condition value is required")
        expected = _scalar(item.get("value"), "condition value")
        if operator == "in" and not isinstance(expected, list):
            raise ValueError("in condition value must be a list")
        normalized["value"] = expected
    elif "value" in item:
        raise ValueError("exists condition does not accept a value")
    return normalized


def _source_value(
    condition: Mapping[str, Any],
    *,
    run: Mapping[str, Any],
    subject: Mapping[str, Any],
    actor: Mapping[str, Any],
    chat: Mapping[str, Any],
    form_answers: Mapping[str, Any],
    access: Mapping[str, Any],
    quota: Mapping[str, Any],
) -> Any:
    sources = {
        "subject": subject,
        "actor": actor,
        "chat": chat,
        "run": run,
        "form_answer": form_answers,
        "access": access,
        "quota": quota,
    }
    source = str(condition["source"])
    selected = sources[source]
    selector = condition.get("step_key") if source == "form_answer" else condition.get("key")
    if selector is not None:
        candidate = selected.get(str(selector))
        selected = candidate if isinstance(candidate, Mapping) else {}
    return selected.get(str(condition["field"]))


def workflow_form_answer_fields(condition: Mapping[str, Any] | None) -> dict[str, tuple[str, ...]]:
    """Return only the explicit step/field selectors used by this condition."""
    normalized = normalize_workflow_condition(condition)
    keys: dict[str, set[str]] = {}

    def visit(node: Mapping[str, Any]) -> None:
        for combinator in ("all", "any"):
            if combinator in node:
                for child in node[combinator]:
                    visit(child)
                return
        if "not" in node:
            visit(node["not"])
        elif node.get("source") == "form_answer":
            keys.setdefault(str(node["step_key"]), set()).add(str(node["field"]))

    if normalized is not None:
        visit(normalized)
    return {key: tuple(sorted(fields)) for key, fields in sorted(keys.items())}


def workflow_form_answer_steps(condition: Mapping[str, Any] | None) -> tuple[str, ...]:
    return tuple(workflow_form_answer_fields(condition))


def workflow_condition_requirements(
    condition: Mapping[str, Any] | None,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return bounded access/quota selectors declared by one condition tree."""
    normalized = normalize_workflow_condition(condition)
    access: set[str] = set()
    quota: set[str] = set()

    def visit(node: Mapping[str, Any]) -> None:
        for combinator in ("all", "any"):
            if combinator in node:
                for child in node[combinator]:
                    visit(child)
                return
        if "not" in node:
            visit(node["not"])
            return
        selector = node.get("key")
        if selector and node.get("source") == "access":
            access.add(str(selector))
        if selector and node.get("source") == "quota":
            quota.add(str(selector))

    if normalized is not None:
        visit(normalized)
    return tuple(sorted(access)), tuple(sorted(quota))


def _decimal(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() else None


def evaluate_workflow_condition(
    condition: Mapping[str, Any] | None,
    *,
    run: Mapping[str, Any],
    subject: Mapping[str, Any],
    actor: Mapping[str, Any],
    chat: Mapping[str, Any],
    form_answers: Mapping[str, Any] | None = None,
    access: Mapping[str, Any] | None = None,
    quota: Mapping[str, Any] | None = None,
) -> bool:
    """Evaluate only normalized mappings; no reflection, imports, SQL, or eval."""
    if condition is None:
        return True
    normalized = normalize_workflow_condition(condition)
    if normalized is None:
        return True
    common = {
        "run": run,
        "subject": subject,
        "actor": actor,
        "chat": chat,
        "form_answers": form_answers or {},
        "access": access or {},
        "quota": quota or {},
    }
    if "all" in normalized:
        return all(
            evaluate_workflow_condition(child, **common)
            for child in normalized["all"]
        )
    if "any" in normalized:
        return any(
            evaluate_workflow_condition(child, **common)
            for child in normalized["any"]
        )
    if "not" in normalized:
        return not evaluate_workflow_condition(normalized["not"], **common)

    actual = _source_value(normalized, **common)
    operator = str(normalized["operator"])
    if operator == "exists":
        return actual is not None and actual != "" and actual != []
    expected = normalized.get("value")
    if operator in {"equals", "status"}:
        return actual == expected
    if operator == "not_equals":
        return actual != expected
    if operator == "in":
        return actual in expected
    left = _decimal(actual)
    right = _decimal(expected)
    if left is None or right is None:
        return False
    if operator == "greater_than":
        return left > right
    if operator == "less_than":
        return left < right
    return False


__all__ = [
    "WORKFLOW_CONDITION_OPERATORS",
    "evaluate_workflow_condition",
    "normalize_workflow_condition",
    "workflow_condition_requirements",
    "workflow_form_answer_steps",
    "workflow_form_answer_fields",
]
