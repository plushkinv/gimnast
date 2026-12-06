"""Account-owned support state and authorization, independent of message delivery."""

from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Any

from bot.application.context import ExecutionContext
from bot.services.authorization import AuthorizationDenied, actor_has_permission, require_permission
from database import requests as persistence
from bot.extensions.runtime_context import ensure_mutation_allowed


@dataclass(frozen=True)
class SupportContent:
    """Channel-neutral content referring only to Core-owned files."""

    text_html: str
    file_ids: tuple[str, ...] = ()


def require_user_support_access(execution: ExecutionContext) -> int:
    actor_id = execution.require_actor()
    if persistence.get_user_by_id(actor_id) is None or persistence.is_account_banned(actor_id):
        raise AuthorizationDenied("support account is unavailable")
    return actor_id


def create_support_thread(
    execution: ExecutionContext, *, user_id: int | None = None, order_id: int | None = None,
    content: SupportContent | None = None, idempotency_key: str | None = None,
) -> dict[str, Any] | None:
    """Open an owned user thread or an explicitly authorized administrator thread."""
    actor_id = execution.require_actor()
    ensure_mutation_allowed('support.create')
    if user_id is None:
        user_id = require_user_support_access(execution)
        initiator_type, admin_id = "user", None
    else:
        require_permission(actor_id, "core.support.manage")
        initiator_type, admin_id = "admin", actor_id
    return persistence.create_support_thread(
        user_id, initiator_type=initiator_type, initiator_admin_id=admin_id,
        assigned_admin_id=admin_id, order_id=order_id, execution=execution,
        content=asdict(content) if content else None, idempotency_key=idempotency_key or execution.request_id,
    )


def get_support_thread(execution: ExecutionContext, thread_id: int) -> dict[str, Any] | None:
    actor_id = execution.require_actor()
    thread = persistence.get_support_thread(thread_id)
    if thread is None:
        return None
    if actor_has_permission(actor_id, "core.support.manage"):
        return thread
    if int(thread["user_id"]) == actor_id:
        require_user_support_access(execution)
        return thread
    require_permission(actor_id, "core.support.manage")
    return thread


def list_support_threads(
    execution: ExecutionContext, *, user_id: int | None = None, public_order_id: str | None = None, offset: int = 0, limit: int = 50,
) -> tuple[list[dict[str, Any]], int]:
    actor_id = execution.require_actor()
    if not actor_has_permission(actor_id, "core.support.manage"):
        require_user_support_access(execution)
        if user_id is not None and user_id != actor_id:
            raise AuthorizationDenied("support thread belongs to another account")
        user_id = actor_id
    return persistence.list_support_threads(user_id=user_id, public_order_id=public_order_id, offset=offset, limit=limit)


def claim_support_thread(execution: ExecutionContext, thread_id: int) -> str:
    ensure_mutation_allowed('support.claim')
    actor_id = execution.require_actor()
    require_permission(actor_id, "core.support.manage")
    return persistence.claim_support_thread(thread_id, actor_id)


def get_support_thread_claim_status(execution: ExecutionContext, thread_id: int) -> str:
    actor_id = execution.require_actor()
    require_permission(actor_id, "core.support.manage")
    return persistence.get_support_thread_claim_status(thread_id, actor_id)


def release_support_thread_assignment(execution: ExecutionContext, thread_id: int) -> bool:
    """Release only this actor's claim after failed outbound delivery."""
    actor_id = execution.require_actor()
    ensure_mutation_allowed('support.release')
    require_permission(actor_id, "core.support.manage")
    return persistence.release_support_thread_assignment(thread_id, actor_id)


def require_admin_reply(execution: ExecutionContext, thread_id: int) -> dict[str, Any]:
    actor_id = execution.require_actor()
    require_permission(actor_id, "core.support.manage")
    thread = persistence.get_support_thread(thread_id)
    if thread is None:
        raise ValueError("support thread does not exist")
    if thread.get("assigned_admin_id") != actor_id:
        raise AuthorizationDenied("support reply requires this administrator's claim")
    return thread


def record_support_message(
    execution: ExecutionContext, thread_id: int, content: SupportContent, *, as_admin: bool = False,
    idempotency_key: str | None = None,
) -> int:
    actor_id = execution.require_actor()
    ensure_mutation_allowed('support.message')
    thread = (
        require_admin_reply(execution, thread_id)
        if as_admin else get_support_thread(execution, thread_id)
    )
    if thread is None:
        raise ValueError("support thread does not exist")
    if as_admin:
        recipient_id = int(thread["user_id"])
    else:
        require_user_support_access(execution)
        if int(thread["user_id"]) != actor_id:
            raise AuthorizationDenied("support thread belongs to another account")
        recipient_id = thread.get("assigned_admin_id")
    return persistence.record_support_message(
        thread_id, sender_type="admin" if as_admin else "user", sender_user_id=actor_id,
        recipient_user_id=recipient_id, text_html=content.text_html,
        file_ids=content.file_ids, execution=execution,
        idempotency_key=idempotency_key or execution.request_id,
    )


def list_support_messages(execution, thread_id, *, offset=0, limit=50):
    if get_support_thread(execution, thread_id) is None:
        raise ValueError('support thread does not exist')
    return persistence.list_support_messages(thread_id, offset=offset, limit=limit)


def set_support_thread_status(execution, thread_id, *, status, expected_status):
    ensure_mutation_allowed('support.status')
    require_user_support_access(execution)
    return persistence.set_support_thread_status(thread_id, actor_id=execution.actor_id,
                                                 status=status, expected_status=expected_status)


def notification_recipients(envelope):
    from bot.services.authorization import permission_recipients

    message = persistence.get_support_message(envelope.payload.get('message_id'))
    if message is None or str(message['thread_id']) != envelope.subject.get('key'):
        raise ValueError('support notification does not match its message')
    thread = persistence.get_support_thread(message['thread_id'])
    if message['sender_type'] == 'admin':
        return [thread['user_id']]
    recipients = permission_recipients('core.support.manage')
    assigned = thread['assigned_admin_id']
    return [assigned] if assigned in recipients else recipients


async def consume_notification(context):
    from bot.application.ports import deliver_event
    from bot.services.domain_events import EventConsumerResult

    recipient_id = int(context.consumer_key.removeprefix('core.support_notifications.'))
    user = persistence.get_user_by_id(recipient_id)
    if (recipient_id not in notification_recipients(context.envelope) or not user
            or user['is_banned'] or user.get('telegram_id') is None):
        return EventConsumerResult('skipped')
    return await deliver_event(context)


__all__ = [
    "SupportContent", "claim_support_thread", "create_support_thread", "get_support_thread",
    "get_support_thread_claim_status",
    "list_support_threads", "record_support_message", "release_support_thread_assignment",
    "require_user_support_access",
    "require_admin_reply",
    "list_support_messages", "set_support_thread_status",
]
