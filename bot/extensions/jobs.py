"""Manifest-declared job authority, shared by extension facades and registration."""

from __future__ import annotations

from collections.abc import Sequence

from bot.application.context import ExecutionContext
from .runtime_context import require_execution


def declared_local(value: str, declarations: Sequence[str], field: str) -> str:
    normalized = str(value or "").strip().casefold()
    if normalized not in declarations:
        raise PermissionError(f"{field} is not declared in the manifest")
    return normalized


def job_execution_context(
    *,
    extension_id: str,
    resource_id: int | None,
    message_id: int | None,
) -> ExecutionContext:
    execution = require_execution()
    actor = execution.actor_id
    current_resource = execution.resource_id
    current_message = execution.source_metadata.get("message_id")
    resource = (
        current_resource
        if resource_id is None
        else _positive_runtime_id(resource_id, "managed resource id")
    )
    if resource is not None and resource != current_resource:
        if actor is None:
            raise PermissionError(
                "an actorless extension job can inherit only its current resource"
            )
        from database.requests import get_managed_resource, has_permission

        managed = get_managed_resource(resource)
        if not managed or managed.get("status") != "active":
            raise ValueError("managed Telegram resource is unavailable")
        if not (
            has_permission(actor, "core.resources.manage", resource_id=resource)
            or has_permission(
                actor,
                f"{extension_id}.telegram_write",
                resource_id=resource,
            )
        ):
            raise PermissionError(
                "extension job resource authorization was denied"
            )
    if message_id is None:
        message = current_message if resource is not None and resource == current_resource else None
    else:
        message = _positive_runtime_id(message_id, "Telegram message id")
    if message is not None:
        if resource is None:
            raise ValueError("a job message reference requires a managed resource")
        if not (resource == current_resource and message == current_message):
            from database.requests import extension_message_reference_exists

            if not extension_message_reference_exists(
                extension_id,
                resource,
                message,
            ):
                raise PermissionError(
                    "extension job message reference is not owned by the extension"
                )
    record = execution.to_record()
    record["resource_id"] = resource
    metadata = dict(record["source_metadata"])
    metadata.pop("message_id", None)
    if message is not None:
        metadata["message_id"] = message
    record["source_metadata"] = metadata
    return ExecutionContext.from_record(record)


def _positive_runtime_id(value: object, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{field} must be positive")
    return value
