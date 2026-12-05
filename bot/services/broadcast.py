"""Authorized broadcast draft changes, launch claims and run lifecycle."""

from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import dataclass
from typing import Any

from bot.application.context import ExecutionContext
from bot.services.authorization import AuthorizationDenied, require_permission
from bot.services.broadcast_content import load_broadcast_content, save_broadcast_content, save_message_content
from bot.services.broadcast_editor import (
    broadcast_material_hash, consume_valid_broadcast_confirmation, load_broadcast_style_profile,
)
from database.requests import (
    audience_hash, create_broadcast_run_record, finish_broadcast_run_record,
    get_broadcast_audience_contract, get_broadcast_run_record, get_setting,
    get_users_for_broadcast, has_running_broadcast_runs, recipient_ids_hash,
    record_broadcast_delivery, set_broadcast_audience_contract, set_setting,
    stop_interrupted_broadcast_runs,
)

logger = logging.getLogger(__name__)
BROADCAST_IN_PROGRESS_KEY = "broadcast_in_progress"
BROADCAST_STOP_REQUESTED_KEY = "broadcast_stop_requested"
BROADCAST_STOP_REQUESTED = "stop_requested"
BROADCAST_STALE_RESET = "stale_reset"
BROADCAST_IDLE = "idle"
_broadcast_runtime_active = False
_broadcast_state_lock = asyncio.Lock()


class BroadcastAlreadyRunning(ValueError):
    """A live or interrupted run must finish before another launch."""


class BroadcastConfirmationExpired(ValueError):
    """The one-time confirmation no longer matches the current material/audience."""


@dataclass(frozen=True)
class BroadcastLaunch:
    """A persisted launch and its frozen destination snapshot for delivery."""

    run_id: str
    content: dict[str, Any]
    recipient_ids: tuple[int, ...]


def require_broadcast_permission(execution: ExecutionContext) -> int:
    actor_id = execution.require_actor()
    require_permission(actor_id, "core.marketing.broadcast")
    return actor_id


def save_content(execution: ExecutionContext, content: dict[str, Any]) -> None:
    require_broadcast_permission(execution)
    save_broadcast_content(content)


def save_message(execution: ExecutionContext, text: str, photo_file_id: str | None = None) -> None:
    require_broadcast_permission(execution)
    save_message_content(text, photo_file_id)


def save_audience(execution: ExecutionContext, audience: Any) -> dict[str, Any]:
    require_broadcast_permission(execution)
    return set_broadcast_audience_contract(audience)


def is_broadcast_in_progress() -> bool:
    return get_setting(BROADCAST_IN_PROGRESS_KEY, "0") == "1" or has_running_broadcast_runs()


def is_broadcast_stop_requested() -> bool:
    return get_setting(BROADCAST_STOP_REQUESTED_KEY, "0") == "1"


def is_broadcast_runtime_active() -> bool:
    return _broadcast_runtime_active


def _set_broadcast_runtime_active(value: bool) -> None:
    global _broadcast_runtime_active
    _broadcast_runtime_active = value


def _set_broadcast_in_progress(value: bool) -> None:
    set_setting(BROADCAST_IN_PROGRESS_KEY, "1" if value else "0")


def _set_broadcast_stop_requested(value: bool) -> None:
    set_setting(BROADCAST_STOP_REQUESTED_KEY, "1" if value else "0")


def _reset_broadcast_state() -> None:
    _set_broadcast_in_progress(False)
    _set_broadcast_stop_requested(False)


async def start_broadcast(execution: ExecutionContext, token: str) -> BroadcastLaunch:
    """Consume confirmation and reserve one launch before any delivery I/O."""
    actor_id = require_broadcast_permission(execution)
    async with _broadcast_state_lock:
        if is_broadcast_runtime_active() or is_broadcast_in_progress():
            raise BroadcastAlreadyRunning("broadcast is already running")
        confirmation = consume_valid_broadcast_confirmation(execution, token) if token else None
        if confirmation is None:
            raise BroadcastConfirmationExpired("broadcast confirmation is expired")
        content = load_broadcast_content()
        recipients = get_users_for_broadcast(execution=execution)
        audience = get_broadcast_audience_contract()
        try:
            revision = int(get_setting("broadcast_config_revision", "0") or 0)
        except (TypeError, ValueError):
            revision = 0
        current = {
            "recipient_count": len(recipients), "config_revision": revision,
            "material_hash": broadcast_material_hash(content or {}),
            "audience_hash": audience_hash(audience),
            "recipient_ids_hash": recipient_ids_hash(recipients),
        }
        if not content or not recipients or any(confirmation.get(key) != value for key, value in current.items()):
            raise BroadcastConfirmationExpired("broadcast confirmation is expired")
        run = create_broadcast_run_record(
            content=content, style=load_broadcast_style_profile(), audience=audience,
            recipient_ids=recipients, material_hash=current["material_hash"],
            config_revision=revision, launched_by_user_id=actor_id,
            run_id=broadcast_run_identity(actor_id, token),
        )
        _set_broadcast_in_progress(True)
        _set_broadcast_stop_requested(False)
        _set_broadcast_runtime_active(True)
        return BroadcastLaunch(str(run["run_id"]), content, tuple(recipients))


def broadcast_run_identity(actor_id: int, token: str) -> str:
    return 'broadcast_' + uuid.uuid5(uuid.NAMESPACE_URL, f'gimnast:broadcast:{actor_id}:{token}').hex


def _require_run_owner(execution: ExecutionContext, run_id: str) -> dict[str, Any]:
    """A started actor may settle its run even if permissions change in flight."""
    actor_id = execution.require_actor()
    run = get_broadcast_run_record(run_id)
    if run is None or run.get("launched_by_user_id") != actor_id:
        raise AuthorizationDenied("broadcast run belongs to another account")
    return run


def record_delivery(execution: ExecutionContext, run_id: str, outcome: str) -> dict[str, Any]:
    _require_run_owner(execution, run_id)
    return record_broadcast_delivery(run_id, outcome)


async def finish_broadcast(
    execution: ExecutionContext, run_id: str, *, status: str, report: dict[str, Any],
) -> None:
    async with _broadcast_state_lock:
        run = _require_run_owner(execution, run_id)
        if run["status"] != "running":
            return
        try:
            finish_broadcast_run_record(run_id, status=status, report=report)
        except Exception:
            logger.exception("Could not finalize durable broadcast run %s", run_id)
        finally:
            _set_broadcast_runtime_active(False)
            _reset_broadcast_state()


async def request_broadcast_stop_or_reset(execution: ExecutionContext) -> str:
    """Stop a live loop cooperatively or close interrupted durable runs."""
    require_broadcast_permission(execution)
    async with _broadcast_state_lock:
        if is_broadcast_runtime_active():
            _set_broadcast_stop_requested(True)
            return BROADCAST_STOP_REQUESTED
        if is_broadcast_in_progress() or is_broadcast_stop_requested():
            stop_interrupted_broadcast_runs()
            _reset_broadcast_state()
            return BROADCAST_STALE_RESET
        return BROADCAST_IDLE
