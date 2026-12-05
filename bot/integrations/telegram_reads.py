"""Permission-aware, bounded Telegram read facade."""

from __future__ import annotations

import logging
from typing import Any, Mapping

from aiogram.exceptions import (
    TelegramAPIError,
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramMigrateToChat,
    TelegramNetworkError,
    TelegramRetryAfter,
    TelegramServerError,
)

from bot.services.authorization import AuthorizationDenied, require_permission
from bot.adapters.telegram.runtime_context import TelegramRuntimeSnapshot
from database.requests import find_managed_resource, get_managed_resource, get_user_by_id


logger = logging.getLogger(__name__)

_MEMBER_STATUSES = frozenset({"member", "administrator", "creator"})
_ADMIN_STATUSES = frozenset({"administrator", "creator"})


class ControlledTelegramReads:
    """Expose normalized Telegram metadata without leaking a Bot or aiogram model."""

    def __init__(self, bot: Any):
        if bot is None:
            raise ValueError("Telegram bot is required")
        self._bot = bot

    async def inspect_chat(
        self,
        *,
        actor_id: int,
        chat_id: int | str,
        thread_id: int = 0,
        resource_id: int | None = None,
        for_binding: bool = False,
    ) -> dict[str, Any]:
        """Read bounded chat, actor, and bot membership metadata."""
        if for_binding:
            require_permission(actor_id, "core.resources.manage")
        else:
            require_permission(
                actor_id,
                "core.telegram.read",
                resource_id=resource_id,
            )

        return await self._inspect_chat(
            actor_id=actor_id, chat_id=chat_id, thread_id=thread_id,
            resource_id=resource_id, for_binding=for_binding,
        )

    async def inspect_binding_candidate(
        self, *, actor_id: int, chat_id: int | str, thread_id: int = 0,
    ) -> dict[str, Any]:
        """Inspect a user's own binding candidate; admission belongs to the caller."""
        account = get_user_by_id(actor_id)
        if account is None or account.get("is_banned"):
            raise AuthorizationDenied("resource binding requires an active account")
        return await self._inspect_chat(
            actor_id=actor_id, chat_id=chat_id, thread_id=thread_id,
            resource_id=None, for_binding=True,
        )

    async def _inspect_chat(
        self, *, actor_id: int, chat_id: int | str, thread_id: int,
        resource_id: int | None, for_binding: bool,
    ) -> dict[str, Any]:
        normalized_chat_id = _normalize_chat_id(chat_id)
        normalized_thread = max(int(thread_id), 0)

        managed = None
        if resource_id is not None:
            managed = get_managed_resource(resource_id)
            if not managed:
                raise ValueError("managed resource does not exist")
            if isinstance(normalized_chat_id, int) and int(managed["chat_id"]) != normalized_chat_id:
                raise ValueError("chat does not match the managed resource")
            if int(managed["thread_id"]) != normalized_thread:
                raise ValueError("topic does not match the managed resource")
        elif isinstance(normalized_chat_id, int):
            managed = find_managed_resource(
                normalized_chat_id,
                normalized_thread,
                include_parent=True,
            )

        account = get_user_by_id(actor_id)
        actor_telegram_id = account.get("telegram_id") if account else None
        if for_binding and actor_telegram_id is None:
            return _error("actor_has_no_telegram_identity", normalized_chat_id, normalized_thread)

        try:
            chat = await self._bot.get_chat(normalized_chat_id)
            resolved_chat_id = int(chat.id)
            if managed and int(managed["chat_id"]) != resolved_chat_id:
                return _error("resource_mismatch", normalized_chat_id, normalized_thread)
            actor_member = None
            if actor_telegram_id is not None:
                actor_member = await self._bot.get_chat_member(
                    chat_id=resolved_chat_id,
                    user_id=int(actor_telegram_id),
                )
            bot_identity = await self._bot.get_me()
            bot_member = await self._bot.get_chat_member(
                chat_id=resolved_chat_id,
                user_id=int(bot_identity.id),
            )
        except TelegramAPIError as exc:
            reason, details = _classify_telegram_error(exc)
            logger.warning(
                "Controlled Telegram read failed for chat %s (%s): %s",
                normalized_chat_id,
                reason,
                exc,
            )
            return _error(reason, normalized_chat_id, normalized_thread, **details)
        except Exception as exc:
            logger.exception("Unexpected controlled Telegram read failure for chat %s: %s", normalized_chat_id, exc)
            return _error("unexpected_error", normalized_chat_id, normalized_thread)

        actor = _member_snapshot(actor_member)
        bot = _member_snapshot(bot_member)
        chat_type = _enum_value(getattr(chat, "type", "unknown"))
        if chat_type not in {"group", "supergroup", "channel", "private"}:
            chat_type = "unknown"
        actor_can_bind = actor["status"] in _ADMIN_STATUSES
        owner_binding = bool(
            managed and int(managed.get("owner_user_id") or 0) == actor_id
        )
        return {
            "ok": True,
            "reason": "",
            "chat": {
                "id": int(getattr(chat, "id")),
                "type": chat_type,
                "title": _bounded_text(getattr(chat, "title", None), 255),
                "username": _bounded_text(getattr(chat, "username", None), 64),
                "is_forum": bool(getattr(chat, "is_forum", False)),
            },
            "thread_id": normalized_thread,
            "actor_membership": actor,
            "bot_membership": bot,
            "actor_can_bind": actor_can_bind,
            "owner_binding": owner_binding,
            "managed_resource_id": int(managed["id"]) if managed else None,
        }

    async def check_membership(
        self,
        *,
        actor_id: int,
        resource_id: int,
        subject_telegram_id: int,
    ) -> dict[str, Any]:
        """Check one membership only inside an authorized managed resource."""
        if int(subject_telegram_id) <= 0:
            raise ValueError("subject Telegram ID must be positive")
        require_permission(
            actor_id,
            "core.telegram.read",
            resource_id=resource_id,
        )
        resource = get_managed_resource(resource_id)
        if not resource or resource.get("status") != "active":
            raise ValueError("managed resource is unavailable")
        return await self._read_membership(resource, subject_telegram_id)

    async def own_membership(self, *, actor_id: int, resource_id: int) -> dict[str, Any]:
        """Read only the trusted actor's membership, without resource administration."""
        if type(resource_id) is not int or resource_id <= 0:
            raise ValueError("managed resource ID must be positive")
        account = get_user_by_id(actor_id)
        if account is None or account.get("telegram_id") is None:
            return {"ok": False, "reason": "actor_has_no_telegram_identity"}
        resource = get_managed_resource(resource_id)
        if not resource or resource["status"] != "active":
            return {"ok": False, "reason": "resource_unavailable"}
        result = await self._read_membership(resource, int(account["telegram_id"]))
        if not result["ok"]:
            return {key: value for key, value in result.items() if key in {"ok", "reason", "retry_after"}}
        latest = get_managed_resource(resource_id)
        if not latest or latest["status"] != "active" or latest["chat_id"] != resource["chat_id"]:
            return {"ok": False, "reason": "resource_unavailable"}
        return {"ok": True, "reason": "", "is_member": result["membership"]["is_member"]}

    async def _read_membership(self, resource: Mapping[str, Any], subject_telegram_id: int) -> dict[str, Any]:
        resource_id = int(resource["id"])
        try:
            member = await self._bot.get_chat_member(
                chat_id=int(resource["chat_id"]),
                user_id=int(subject_telegram_id),
            )
        except TelegramAPIError as exc:
            reason, details = _classify_telegram_error(exc)
            logger.warning(
                "Controlled membership read failed for resource %s (%s): %s",
                resource_id,
                reason,
                type(exc).__name__,
            )
            return {"ok": False, "reason": reason, **details}
        except Exception as exc:
            logger.warning(
                "Unexpected controlled membership read failure for resource %s: %s",
                resource_id,
                type(exc).__name__,
            )
            return {"ok": False, "reason": "unexpected_error"}
        return {
            "ok": True,
            "reason": "",
            "resource_id": int(resource_id),
            "telegram_id": int(subject_telegram_id),
            "membership": _member_snapshot(member),
        }

    def message_reference_metadata(
        self,
        snapshot: TelegramRuntimeSnapshot | Mapping[str, Any],
        *,
        actor_id: int,
    ) -> dict[str, Any]:
        """Validate and return bounded message-reference metadata from a snapshot."""
        payload = snapshot.to_dict() if isinstance(snapshot, TelegramRuntimeSnapshot) else dict(snapshot)
        chat = payload.get("chat") if isinstance(payload.get("chat"), Mapping) else {}
        message = payload.get("message") if isinstance(payload.get("message"), Mapping) else {}
        resource_id = chat.get("managed_resource_id")
        if resource_id is None:
            raise AuthorizationDenied("managed Telegram resource is required")
        require_permission(
            actor_id,
            "core.telegram.read",
            resource_id=int(resource_id),
        )
        chat_id = int(message["chat_id"])
        message_id = int(message["message_id"])
        thread_id = max(int(message.get("thread_id") or 0), 0)
        if message_id <= 0:
            raise ValueError("message reference must contain a positive message id")
        resource = get_managed_resource(int(resource_id))
        if not resource or int(resource["chat_id"]) != chat_id:
            raise ValueError("message reference does not belong to the managed resource")
        resource_thread = int(resource.get("thread_id") or 0)
        if resource_thread and resource_thread != thread_id:
            raise ValueError("message reference does not belong to the managed topic")
        return {
            "resource_id": int(resource_id),
            "chat_id": chat_id,
            "message_id": message_id,
            "thread_id": thread_id,
            "correlation_id": str(payload.get("correlation_id") or "")[:160],
            "idempotency_key": str(payload.get("idempotency_key") or "")[:200],
        }


def _member_snapshot(member: Any) -> dict[str, Any]:
    status = _enum_value(getattr(member, "status", ""))
    is_member = status in _MEMBER_STATUSES or (
        status == "restricted" and bool(getattr(member, "is_member", False))
    )
    return {
        "status": status,
        "is_member": is_member,
        "is_administrator": status in _ADMIN_STATUSES,
        "is_creator": status == "creator",
        "can_manage_chat": bool(getattr(member, "can_manage_chat", False)),
        "can_post_messages": bool(getattr(member, "can_post_messages", False)),
        "can_edit_messages": bool(getattr(member, "can_edit_messages", False)),
        "can_delete_messages": bool(getattr(member, "can_delete_messages", False)),
        "can_invite_users": bool(getattr(member, "can_invite_users", False)),
        "can_manage_topics": bool(getattr(member, "can_manage_topics", False)),
    }


def _normalize_chat_id(value: Any) -> int | str:
    if isinstance(value, bool):
        raise ValueError("chat id must be an integer or @username")
    if isinstance(value, int):
        return value
    text = str(value or "").strip()
    if not text:
        raise ValueError("chat id is required")
    if text.lstrip("-").isdigit():
        return int(text)
    if text.startswith("@") and 2 <= len(text) <= 65:
        return text
    raise ValueError("chat id must be an integer or @username")


def _enum_value(value: Any) -> str:
    return str(getattr(value, "value", value) or "").casefold()


def _bounded_text(value: Any, limit: int) -> str | None:
    text = str(value or "").strip()
    return text[:limit] or None


def _classify_telegram_error(exc: TelegramAPIError) -> tuple[str, dict[str, int]]:
    if isinstance(exc, TelegramForbiddenError):
        return "bot_has_no_access", {}
    if isinstance(exc, TelegramBadRequest):
        return "bad_request", {}
    if isinstance(exc, TelegramRetryAfter):
        return "rate_limited", {"retry_after": max(int(exc.retry_after), 0)}
    if isinstance(exc, TelegramMigrateToChat):
        return "chat_migrated", {"migrate_to_chat_id": int(exc.migrate_to_chat_id)}
    if isinstance(exc, TelegramServerError):
        return "telegram_server_error", {}
    if isinstance(exc, TelegramNetworkError):
        return "telegram_network_error", {}
    return "telegram_api_error", {}


def _error(
    reason: str,
    chat_id: int | str,
    thread_id: int,
    **details: int,
) -> dict[str, Any]:
    return {
        "ok": False,
        "reason": reason,
        "chat": {"id": chat_id},
        "thread_id": int(thread_id),
        **details,
    }


__all__ = ["ControlledTelegramReads"]
