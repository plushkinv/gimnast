"""Managed Telegram resource lifecycle and ownership verification."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from bot.application.context import ExecutionContext
from bot.services.authorization import actor_has_permission, require_permission
from database.requests import (
    bind_managed_resource,
    get_managed_resource,
    list_managed_resources,
    refresh_managed_resource,
    set_managed_resource_status,
)


@dataclass(frozen=True)
class ResourceReference:
    chat_id: int | str
    thread_id: int = 0


class TelegramResourceReads(Protocol):
    """Bounded external metadata needed for resource verification."""

    async def inspect_chat(
        self,
        *,
        actor_id: int,
        chat_id: int | str,
        thread_id: int = 0,
        resource_id: int | None = None,
        for_binding: bool = False,
    ) -> dict[str, Any]: ...

    async def inspect_binding_candidate(
        self, *, actor_id: int, chat_id: int | str, thread_id: int = 0,
    ) -> dict[str, Any]: ...


def parse_resource_reference(value: str) -> ResourceReference:
    """Parse ``chat_id``, ``@username``, or ``chat_id:thread_id`` input."""
    text = str(value or "").strip()
    if not text:
        raise ValueError("resource reference is required")
    if text.startswith("@"):
        if ":" in text or not 2 <= len(text) <= 65:
            raise ValueError("invalid Telegram username")
        return ResourceReference(text, 0)
    parts = text.split(":")
    if len(parts) not in {1, 2} or not parts[0].lstrip("-").isdigit():
        raise ValueError("use chat_id, @username, or chat_id:thread_id")
    chat_id = int(parts[0])
    thread_id = 0
    if len(parts) == 2:
        if not parts[1].isdigit() or int(parts[1]) <= 0:
            raise ValueError("thread id must be a positive integer")
        thread_id = int(parts[1])
    return ResourceReference(chat_id, thread_id)


async def bind_resource(
    reads: TelegramResourceReads,
    *,
    actor_id: int,
    reference: ResourceReference,
) -> dict[str, Any]:
    """Verify Telegram administration and create an owner binding."""
    require_permission(actor_id, "core.resources.manage")
    inspection = await reads.inspect_chat(
        actor_id=actor_id,
        chat_id=reference.chat_id,
        thread_id=reference.thread_id,
        for_binding=True,
    )
    return _bind_verified_resource(
        inspection, actor_id=actor_id, reference=reference,
        allow_owner_transfer=actor_has_permission(actor_id, "core.roles.assign_owner"),
    )


async def bind_owned_resource(
    reads: TelegramResourceReads, *, execution: ExecutionContext, reference: ResourceReference,
) -> dict[str, Any]:
    """Bind an actor's Telegram resource for an installation-authored feature."""
    actor_id = execution.require_actor()
    inspection = await reads.inspect_binding_candidate(
        actor_id=actor_id, chat_id=reference.chat_id, thread_id=reference.thread_id,
    )
    return _bind_verified_resource(inspection, actor_id=actor_id, reference=reference)


def _bind_verified_resource(
    inspection: dict[str, Any], *, actor_id: int, reference: ResourceReference,
    allow_owner_transfer: bool = False,
) -> dict[str, Any]:
    if not inspection.get("ok"):
        raise ValueError(f"Telegram resource verification failed: {inspection.get('reason')}")
    chat = inspection["chat"]
    chat_type = str(chat.get("type") or "unknown")
    if chat_type not in {"group", "supergroup", "channel"}:
        raise ValueError("only groups, supergroups, channels, and topics can be managed")
    if reference.thread_id and chat_type != "supergroup":
        raise ValueError("topics are supported only inside supergroups")
    if not bool(inspection.get("actor_can_bind")):
        raise ValueError("the actor must be a Telegram administrator of the resource")
    if not bool(inspection.get("bot_membership", {}).get("is_member")):
        raise ValueError("the bot must be a member of the resource")

    numeric_chat_id = int(chat["id"])
    return bind_managed_resource(
        chat_id=numeric_chat_id,
        thread_id=reference.thread_id,
        resource_type="topic" if reference.thread_id else chat_type,
        title=chat.get("title"),
        username=chat.get("username"),
        owner_user_id=actor_id,
        bound_by_user_id=actor_id,
        allow_owner_transfer=allow_owner_transfer,
    )


async def verify_resource(
    reads: TelegramResourceReads,
    *,
    actor_id: int,
    resource_id: int,
) -> dict[str, Any]:
    """Refresh bounded Telegram metadata and availability state."""
    resource = get_managed_resource(resource_id)
    if not resource:
        raise ValueError("managed resource does not exist")
    if resource.get("status") == "archived":
        raise ValueError("managed resource is archived; bind it again to reactivate")
    require_permission(
        actor_id,
        "core.resources.manage",
        resource_id=resource_id,
    )
    inspection = await reads.inspect_chat(
        actor_id=actor_id,
        chat_id=int(resource["chat_id"]),
        thread_id=int(resource["thread_id"]),
        resource_id=resource_id,
    )
    require_permission(actor_id, "core.resources.manage", resource_id=resource_id)
    chat = inspection["chat"] if inspection.get("ok") else resource
    refreshed = refresh_managed_resource(
        resource_id,
        actor_id=actor_id,
        expected_resource=resource,
        title=chat.get("title"),
        username=chat.get("username"),
        status="active" if inspection.get("ok") else "unavailable",
    )
    if not refreshed:
        raise ValueError("managed resource changed during verification")
    return {**inspection, "resource": get_managed_resource(resource_id)}


def archive_resource(*, actor_id: int, resource_id: int) -> bool:
    require_permission(
        actor_id,
        "core.resources.manage",
        resource_id=resource_id,
    )
    return set_managed_resource_status(resource_id, "archived")


def resource_list(
    *,
    status: str = "active",
    owner_user_id: int | None = None,
) -> tuple[list[dict[str, Any]], int]:
    return list_managed_resources(
        status=status,
        owner_user_id=owner_user_id,
    )


__all__ = [
    "ResourceReference",
    "TelegramResourceReads",
    "archive_resource",
    "bind_resource",
    "bind_owned_resource",
    "parse_resource_reference",
    "resource_list",
    "verify_resource",
]
