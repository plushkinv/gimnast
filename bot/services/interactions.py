"""Persistent interaction sessions, input ownership, and short action references."""

from __future__ import annotations

import json
import re
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Literal, Mapping

from database.requests import (
    activate_next_queued_interaction,
    bind_interaction_render as bind_interaction_render_record,
    consume_interaction_action_ref,
    find_input_interaction_session,
    get_interaction_session,
    get_or_create_user,
    insert_interaction_action_ref,
    start_interaction_session_record,
    update_interaction_session_record,
)


InteractionScope = Literal["user_in_chat_topic", "chat_topic"]
ConflictPolicy = Literal["reject", "replace", "queue"]

ACTION_CALLBACK_PREFIX = "a:"
MAX_SESSION_DATA_BYTES = 65_536
MAX_ACTION_PARAMS_BYTES = 8_192
MAX_HISTORY_ENTRIES = 50
DEFAULT_SESSION_TTL_SECONDS = 86_400
DEFAULT_ACTION_TTL_SECONDS = 3_600

_IDENTIFIER_RE = re.compile(r"^[a-z][a-z0-9_.-]{0,127}$")
_ACTION_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{12,32}$")
_UNSET = object()


class InteractionError(RuntimeError):
    """Base class for controlled interaction runtime failures."""


class InteractionConflict(InteractionError):
    """The session changed since the caller loaded it."""


@dataclass(frozen=True)
class InteractionStartResult:
    outcome: str
    session: dict[str, Any] | None

    @property
    def started(self) -> bool:
        return self.outcome in {"started", "replaced", "queued"}


@dataclass(frozen=True)
class ActionReference:
    token: str
    callback_data: str
    session_id: str
    session_version: int


@dataclass(frozen=True)
class ActionResolution:
    status: str
    session: dict[str, Any] | None = None
    action_key: str | None = None
    params: dict[str, Any] | None = None

    @property
    def ready(self) -> bool:
        return self.status == "ready"


def _identifier(value: object, field: str) -> str:
    normalized = str(value or "").strip().casefold()
    if not _IDENTIFIER_RE.fullmatch(normalized):
        raise ValueError(f"invalid {field}")
    return normalized


def _json_dump(value: Any, *, max_bytes: int, field: str) -> str:
    try:
        encoded = json.dumps(
            value,
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise TypeError(f"{field} must be JSON-compatible") from exc
    if len(encoded.encode("utf-8")) > max_bytes:
        raise ValueError(f"{field} exceeds {max_bytes} bytes")
    return encoded


def _json_object(value: Any, *, max_bytes: int, field: str) -> str:
    if not isinstance(value, Mapping):
        raise TypeError(f"{field} must be an object")
    return _json_dump(dict(value), max_bytes=max_bytes, field=field)


def _allowed_actions(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, (list, tuple, set, frozenset)):
        raise TypeError("allowed_actions must be a collection")
    return tuple(dict.fromkeys(_identifier(item, "action key") for item in value))


def _utc_timestamp(*, ttl_seconds: int) -> str:
    bounded = min(max(int(ttl_seconds), 1), 31_536_000)
    return (datetime.now(timezone.utc) + timedelta(seconds=bounded)).strftime(
        "%Y-%m-%d %H:%M:%S"
    )


def _decode_json(raw: Any, fallback: Any) -> Any:
    try:
        return json.loads(raw) if raw is not None else fallback
    except (TypeError, json.JSONDecodeError):
        return fallback


def hydrate_session(record: dict[str, Any] | None) -> dict[str, Any] | None:
    if record is None:
        return None
    session = dict(record)
    session["data"] = _decode_json(session.get("data_json"), {})
    session["history"] = _decode_json(session.get("history_json"), [])
    session["expected_input"] = _decode_json(session.get("expected_input_json"), None)
    session["allowed_actions"] = tuple(
        _decode_json(session.get("allowed_actions_json"), [])
    )
    return session


def interaction_scope_key(
    *,
    scope_type: InteractionScope,
    actor_telegram_id: int,
    chat_id: int,
    thread_id: int = 0,
) -> str:
    thread = max(int(thread_id), 0)
    base = f"telegram:{int(chat_id)}:topic:{thread}"
    if scope_type == "user_in_chat_topic":
        return f"{base}:user:{int(actor_telegram_id)}"
    if scope_type == "chat_topic":
        return base
    raise ValueError("unsupported interaction scope")


def start_interaction(
    *,
    actor_telegram_id: int,
    chat_id: int,
    thread_id: int = 0,
    owner_type: Literal["core", "extension"] = "core",
    owner_id: str,
    interaction_key: str,
    step: str,
    revision: int = 1,
    scope_type: InteractionScope = "user_in_chat_topic",
    data: Mapping[str, Any] | None = None,
    expected_input: Mapping[str, Any] | None = None,
    allowed_actions: Any = (),
    conflict_policy: ConflictPolicy = "reject",
    expected_replacement: str | None = None,
    ttl_seconds: int = DEFAULT_SESSION_TTL_SECONDS,
    continuation_key: str | None = None,
) -> InteractionStartResult:
    """Start a persistent session without routing one update to two owners."""
    if owner_type not in {"core", "extension"}:
        raise ValueError("unsupported interaction owner type")
    if conflict_policy not in {"reject", "replace", "queue"}:
        raise ValueError("unsupported interaction conflict policy")
    if expected_replacement is not None and (
        conflict_policy != "replace" or not re.fullmatch(r"[0-9a-f]{32}", expected_replacement)
    ):
        raise ValueError("invalid expected replacement state")
    owner = _identifier(owner_id, "owner id")
    interaction = _identifier(interaction_key, "interaction key")
    normalized_step = _identifier(step, "interaction step")
    normalized_revision = int(revision)
    if normalized_revision < 1:
        raise ValueError("interaction revision must be positive")
    actor_id = int(actor_telegram_id)
    get_or_create_user(actor_id)
    scope_key = interaction_scope_key(
        scope_type=scope_type,
        actor_telegram_id=actor_id,
        chat_id=int(chat_id),
        thread_id=thread_id,
    )
    actions = _allowed_actions(allowed_actions)
    session_data = dict(data or {})
    normalized_continuation = (
        _identifier(continuation_key, "continuation key")
        if continuation_key is not None
        else None
    )
    if normalized_continuation is not None:
        if "_continuation_key" in session_data:
            raise ValueError("session data contains a reserved continuation key")
        session_data["_continuation_key"] = normalized_continuation
    record = {
        "session_id": uuid.uuid4().hex,
        "scope_type": scope_type,
        "scope_key": scope_key,
        "actor_telegram_id": actor_id,
        "chat_id": int(chat_id),
        "thread_id": max(int(thread_id), 0),
        "owner_type": owner_type,
        "owner_id": owner,
        "interaction_key": interaction,
        "revision": normalized_revision,
        "step": normalized_step,
        "data_json": _json_object(
            session_data, max_bytes=MAX_SESSION_DATA_BYTES, field="session data"
        ),
        "continuation_key": normalized_continuation,
        "history_json": "[]",
        "expected_input_json": (
            _json_object(
                expected_input,
                max_bytes=MAX_ACTION_PARAMS_BYTES,
                field="expected input",
            )
            if expected_input is not None
            else None
        ),
        "allowed_actions_json": _json_dump(
            actions, max_bytes=MAX_ACTION_PARAMS_BYTES, field="allowed actions"
        ),
        "status": "waiting" if expected_input is not None else "active",
        "expires_at": _utc_timestamp(ttl_seconds=ttl_seconds),
    }
    outcome, raw = start_interaction_session_record(
        record, conflict_policy=conflict_policy, expected_replacement=expected_replacement,
    )
    session_id = raw.get("session_id") if raw else None
    return InteractionStartResult(
        outcome,
        hydrate_session(get_interaction_session(session_id)) if session_id else None,
    )


def get_session(session_id: str) -> dict[str, Any] | None:
    return hydrate_session(get_interaction_session(str(session_id)))


def get_expected_input_session(
    *,
    actor_telegram_id: int,
    chat_id: int,
    thread_id: int = 0,
) -> dict[str, Any] | None:
    user_scope = interaction_scope_key(
        scope_type="user_in_chat_topic",
        actor_telegram_id=actor_telegram_id,
        chat_id=chat_id,
        thread_id=thread_id,
    )
    chat_scope = interaction_scope_key(
        scope_type="chat_topic",
        actor_telegram_id=actor_telegram_id,
        chat_id=chat_id,
        thread_id=thread_id,
    )
    return hydrate_session(
        find_input_interaction_session(
            user_scope_key=user_scope,
            chat_scope_key=chat_scope,
        )
    )


def transition_interaction(
    session_id: str,
    *,
    expected_version: int,
    step: object | None = None,
    data: Mapping[str, Any] | None = None,
    expected_input: Mapping[str, Any] | None | object = _UNSET,
    allowed_actions: Any | object = _UNSET,
    status: str | None = None,
    push_history: bool = True,
) -> dict[str, Any]:
    """Apply one versioned transition and preserve a bounded Back stack."""
    current = get_session(session_id)
    if current is None:
        raise KeyError("interaction session not found")
    if int(current["version"]) != int(expected_version):
        raise InteractionConflict("interaction session version changed")
    if current["status"] not in {"active", "waiting"} and not (
        current["status"] == "queued" and status in {"completed", "canceled", "error"}
    ):
        raise InteractionConflict("interaction session is not active")
    updates: dict[str, Any] = {}
    if step is not None:
        updates["step"] = _identifier(step, "interaction step")
    if data is not None:
        updates["data_json"] = _json_object(
            data, max_bytes=MAX_SESSION_DATA_BYTES, field="session data"
        )
    if expected_input is not _UNSET:
        updates["expected_input_json"] = (
            None
            if expected_input is None
            else _json_object(
                expected_input,
                max_bytes=MAX_ACTION_PARAMS_BYTES,
                field="expected input",
            )
        )
    if allowed_actions is not _UNSET:
        updates["allowed_actions_json"] = _json_dump(
            _allowed_actions(allowed_actions),
            max_bytes=MAX_ACTION_PARAMS_BYTES,
            field="allowed actions",
        )
    if status is not None:
        if status not in {
            "active",
            "waiting",
            "completed",
            "canceled",
            "expired",
            "error",
        }:
            raise ValueError("unsupported interaction status")
        updates["status"] = status
    elif expected_input is not _UNSET:
        updates["status"] = "waiting" if expected_input is not None else "active"
    if push_history:
        history = list(current["history"])[-(MAX_HISTORY_ENTRIES - 1) :]
        history.append(
            {
                "step": current["step"],
                "data": current["data"],
                "expected_input": current["expected_input"],
                "allowed_actions": list(current["allowed_actions"]),
            }
        )
        updates["history_json"] = _json_dump(
            history, max_bytes=MAX_SESSION_DATA_BYTES, field="interaction history"
        )
    updated = update_interaction_session_record(
        session_id,
        expected_version=expected_version,
        updates=updates,
    )
    if updated is None:
        raise InteractionConflict("interaction transition lost a concurrent update")
    return hydrate_session(updated) or {}


def go_back(session_id: str, *, expected_version: int) -> dict[str, Any]:
    current = get_session(session_id)
    if current is None:
        raise KeyError("interaction session not found")
    if int(current["version"]) != int(expected_version):
        raise InteractionConflict("interaction session version changed")
    history = list(current["history"])
    if not history:
        raise InteractionError("interaction has no previous step")
    previous = history.pop()
    updates = {
        "step": _identifier(previous.get("step"), "interaction step"),
        "data_json": _json_object(
            previous.get("data") or {},
            max_bytes=MAX_SESSION_DATA_BYTES,
            field="session data",
        ),
        "history_json": _json_dump(
            history, max_bytes=MAX_SESSION_DATA_BYTES, field="interaction history"
        ),
        "expected_input_json": (
            _json_object(
                previous["expected_input"],
                max_bytes=MAX_ACTION_PARAMS_BYTES,
                field="expected input",
            )
            if previous.get("expected_input") is not None
            else None
        ),
        "allowed_actions_json": _json_dump(
            _allowed_actions(previous.get("allowed_actions") or ()),
            max_bytes=MAX_ACTION_PARAMS_BYTES,
            field="allowed actions",
        ),
        "status": "waiting" if previous.get("expected_input") is not None else "active",
    }
    updated = update_interaction_session_record(
        session_id,
        expected_version=expected_version,
        updates=updates,
    )
    if updated is None:
        raise InteractionConflict("interaction Back lost a concurrent update")
    return hydrate_session(updated) or {}


def finish_interaction(
    session_id: str,
    *,
    expected_version: int,
    status: Literal["completed", "canceled", "error"] = "completed",
) -> dict[str, Any]:
    finished = transition_interaction(
        session_id,
        expected_version=expected_version,
        status=status,
        expected_input=None,
        allowed_actions=(),
        push_history=False,
    )
    activate_next_queued_interaction(str(finished["scope_key"]))
    return finished


def complete_interaction_input(
    session_id: str, *, expected_version: int, expected_message_id: int, input_message_id: int,
) -> dict[str, Any]:
    """Claim one answer against the current prompt and durable input watermark."""
    updated = update_interaction_session_record(
        session_id, expected_version=expected_version,
        expected_message_id=expected_message_id, input_message_id=input_message_id,
        updates={"status": "completed", "expected_input_json": None, "allowed_actions_json": "[]"},
    )
    if updated is None:
        raise InteractionConflict("interaction input lost its confirmed prompt")
    finished = hydrate_session(updated) or {}
    activate_next_queued_interaction(str(finished["scope_key"]))
    return finished


def build_interaction_render_context(session: Mapping[str, Any]) -> dict[str, Any]:
    """Return the reserved renderer binding without exposing session state as callbacks."""
    return {
        "interaction": {
            "session_id": str(session["session_id"]),
            "version": int(session["version"]),
            "actor_telegram_id": int(session["actor_telegram_id"]),
            "chat_id": int(session["chat_id"]),
            "thread_id": int(session.get("thread_id") or 0),
        }
    }


def create_action_reference(
    *,
    session_id: str,
    session_version: int,
    action_key: str,
    params: Mapping[str, Any] | None = None,
    message_id: int | None = None,
    ttl_seconds: int = DEFAULT_ACTION_TTL_SECONDS,
) -> ActionReference:
    """Persist state server-side and return Telegram-safe ``a:<token>`` data."""
    action = _identifier(action_key, "action key")
    session = get_session(session_id)
    if session is None:
        raise KeyError("interaction session not found")
    if int(session["version"]) != int(session_version):
        raise InteractionConflict("interaction session version changed")
    if action not in session["allowed_actions"]:
        raise PermissionError("action is not allowed for the current interaction step")
    params_json = _json_object(
        params or {}, max_bytes=MAX_ACTION_PARAMS_BYTES, field="action params"
    )
    for _ in range(5):
        token = secrets.token_urlsafe(12)
        if not _ACTION_TOKEN_RE.fullmatch(token):
            continue
        try:
            insert_interaction_action_ref(
                {
                    "token": token,
                    "session_id": session_id,
                    "session_version": int(session_version),
                    "message_id": int(message_id) if message_id is not None else None,
                    "action_key": action,
                    "params_json": params_json,
                    "expires_at": _utc_timestamp(ttl_seconds=ttl_seconds),
                }
            )
        except Exception as exc:
            if "UNIQUE constraint failed" in str(exc):
                continue
            raise
        callback_data = f"{ACTION_CALLBACK_PREFIX}{token}"
        if len(callback_data.encode("utf-8")) > 64:
            raise RuntimeError("generated action reference exceeds Telegram callback limit")
        return ActionReference(token, callback_data, session_id, int(session_version))
    raise RuntimeError("failed to allocate a unique interaction action token")


def bind_interaction_render(
    *,
    session_id: str,
    session_version: int,
    message_id: int,
    tokens: tuple[str, ...] | list[str],
) -> bool:
    return bind_interaction_render_record(
        session_id=session_id,
        session_version=session_version,
        message_id=message_id,
        tokens=tokens,
    )


def parse_action_callback(callback_data: object) -> str | None:
    if not isinstance(callback_data, str) or not callback_data.startswith(
        ACTION_CALLBACK_PREFIX
    ):
        return None
    token = callback_data[len(ACTION_CALLBACK_PREFIX) :]
    return token if _ACTION_TOKEN_RE.fullmatch(token) else None


def resolve_action_reference(
    callback_data: object,
    *,
    actor_telegram_id: int,
    chat_id: int,
    thread_id: int,
    message_id: int,
) -> ActionResolution:
    token = parse_action_callback(callback_data)
    if token is None:
        return ActionResolution("malformed")
    status, record = consume_interaction_action_ref(
        token,
        actor_telegram_id=actor_telegram_id,
        chat_id=chat_id,
        thread_id=thread_id,
        message_id=message_id,
    )
    if status != "ready" or record is None:
        return ActionResolution(status)
    session = get_session(str(record["session_id"]))
    if session is None:
        return ActionResolution("inactive_session")
    action = str(record["action_key"])
    if action not in session["allowed_actions"]:
        return ActionResolution("action_forbidden")
    params = _decode_json(record.get("params_json"), {})
    if not isinstance(params, dict):
        return ActionResolution("malformed")
    return ActionResolution("ready", session, action, params)


__all__ = [
    "ACTION_CALLBACK_PREFIX",
    "ActionReference",
    "ActionResolution",
    "ConflictPolicy",
    "InteractionConflict",
    "InteractionError",
    "InteractionScope",
    "InteractionStartResult",
    "bind_interaction_render",
    "build_interaction_render_context",
    "complete_interaction_input",
    "create_action_reference",
    "finish_interaction",
    "get_expected_input_session",
    "get_session",
    "go_back",
    "hydrate_session",
    "interaction_scope_key",
    "parse_action_callback",
    "resolve_action_reference",
    "start_interaction",
    "transition_interaction",
]
