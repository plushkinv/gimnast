"""Capability- and ownership-checked Telegram operations for extensions."""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import logging
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from aiogram.exceptions import (
    TelegramAPIError,
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramMigrateToChat,
    TelegramNetworkError,
    TelegramRetryAfter,
    TelegramServerError,
)
from aiogram.types import FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup

from bot.integrations.telegram_reads import ControlledTelegramReads
from bot.services.authorization import AuthorizationDenied
from bot.services.temp_files import MAX_TEMP_WRITE_BYTES, resolve_temp_relative_path
from bot.utils.external_effects import normalize_retry_policy, unknown_operation_result
from database.requests import (
    begin_extension_core_operation,
    extension_message_reference_exists,
    get_managed_resource,
    has_permission,
    mark_extension_core_operation_started,
    settle_extension_core_operation,
)
from database.db_extensions import normalize_extension_id

from .registry import get_active_source, require_capability
from .runtime_context import (
    CURRENT_EXTENSION, current_bot, current_execution, ensure_mutation_allowed,
    ensure_telegram_allowed,
)


logger = logging.getLogger(__name__)

_MEDIA_TYPES = frozenset({"photo", "video", "animation", "audio"})


def get_telegram_api() -> "ControlledExtensionTelegram":
    ensure_mutation_allowed("Telegram API")
    extension_id = CURRENT_EXTENSION.get()
    if extension_id is None:
        raise PermissionError("Telegram API requires an active extension")
    return ControlledExtensionTelegram(extension_id)


def get_telegram_bot() -> Any:
    """Full aiogram access for trusted code, without controlled-operation receipts."""
    ensure_mutation_allowed("raw Telegram API")
    require_capability("telegram.write")
    from .http import CandidateHttpNotAuthorized, _VALIDATION_LIVE_REQUESTS

    if _VALIDATION_LIVE_REQUESTS.get() is False:
        raise CandidateHttpNotAuthorized("candidate Telegram requires explicit live-check authorization")
    return _bot()


@dataclass(frozen=True, slots=True)
class ControlledExtensionTelegram:
    """Bounded Telegram facade; raw ``Bot`` and aiogram models never escape it."""

    extension_id: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "extension_id", normalize_extension_id(self.extension_id))

    async def request_input(
        self, name: str, *, page_key: str, input_type: str = "text",
        payload: Mapping[str, Any] | None = None,
        context: Mapping[str, Any] | None = None, permission: str | None = None,
    ) -> dict[str, Any]:
        """Ask the current participant for one value without creating a Form."""
        from bot.adapters.telegram.extension_inputs import request_extension_input
        from .http import CandidateHttpNotAuthorized, _VALIDATION_LIVE_REQUESTS
        from .runtime_context import require_execution

        ensure_mutation_allowed("telegram.request_input")
        ensure_telegram_allowed()
        require_capability("telegram.input", extension_id=self.extension_id)
        if _VALIDATION_LIVE_REQUESTS.get() is False:
            raise CandidateHttpNotAuthorized("candidate input prompts require live-check authorization")
        return await request_extension_input(
            self.extension_id, name, page_key=page_key, input_type=input_type,
            payload=payload, context=context, permission=permission,
            execution=require_execution(), bot=_bot(),
        )

    async def bind_resource(self, reference: str) -> dict[str, Any]:
        """Connect the current actor's chat without installation-wide permissions."""
        from bot.services.telegram_resources import bind_owned_resource, parse_resource_reference
        from .runtime_context import require_execution

        ensure_telegram_allowed()
        ensure_mutation_allowed("telegram.bind_resource")
        require_capability("telegram.write", extension_id=self.extension_id)
        resource = await bind_owned_resource(
            ControlledTelegramReads(_bot()), execution=require_execution(),
            reference=parse_resource_reference(reference),
        )
        return {key: resource.get(key) for key in (
            "id", "resource_key", "chat_id", "thread_id", "resource_type", "title",
            "username", "status", "owner_user_id", "bound_by_user_id",
        )}

    async def inspect_chat(self, **kwargs: Any) -> dict[str, Any]:
        ensure_telegram_allowed()
        require_capability("telegram.read", extension_id=self.extension_id)
        if "actor_id" in kwargs or "actor_telegram_id" in kwargs:
            raise TypeError("extension Telegram actor is provided by the runtime")
        actor = _actor_id(None)
        return await ControlledTelegramReads(_bot()).inspect_chat(
            actor_id=actor,
            **kwargs,
        )

    async def check_membership(self, **kwargs: Any) -> dict[str, Any]:
        ensure_telegram_allowed()
        require_capability("telegram.read", extension_id=self.extension_id)
        if "actor_id" in kwargs or "actor_telegram_id" in kwargs:
            raise TypeError("extension Telegram actor is provided by the runtime")
        actor = _actor_id(None)
        return await ControlledTelegramReads(_bot()).check_membership(
            actor_id=actor,
            **kwargs,
        )

    def message_reference_metadata(
        self,
        snapshot: Mapping[str, Any],
    ) -> dict[str, Any]:
        ensure_telegram_allowed()
        require_capability("telegram.read", extension_id=self.extension_id)
        actor = _actor_id(None)
        return ControlledTelegramReads(_bot()).message_reference_metadata(
            snapshot,
            actor_id=actor,
        )

    async def send_text(
        self,
        *,
        resource_id: int,
        text: str,
        idempotency_key: str,
        correlation_id: str | None = None,
        retry_policy: str = "manual",
        keyboard: Sequence[Sequence[Mapping[str, Any]]] | None = None,
        disable_web_page_preview: bool = False,
    ) -> dict[str, Any]:
        resource = self._managed_target(resource_id, "send_text")
        if not isinstance(disable_web_page_preview, bool):
            raise TypeError("disable_web_page_preview must be a boolean")
        message_text = _text(text, "Telegram text", 4096)
        reply_markup = _keyboard(keyboard, self.extension_id)
        return await self._operate(
            "telegram.send_text",
            idempotency_key=idempotency_key,
            correlation_id=correlation_id,
            retry_policy=retry_policy,
            resource=resource,
            request={
                "resource_id": int(resource["id"]),
                "text_sha256": _hash(message_text),
                "text_bytes": len(message_text.encode("utf-8")),
                "keyboard_sha256": _keyboard_hash(reply_markup),
                "disable_web_page_preview": disable_web_page_preview,
                "thread_id": _thread(resource),
            },
            call=lambda bot: bot.send_message(
                int(resource["chat_id"]),
                message_text,
                message_thread_id=_thread(resource),
                reply_markup=reply_markup,
                parse_mode="HTML",
                disable_web_page_preview=disable_web_page_preview,
            ),
        )

    async def answer_user(
        self,
        *,
        text: str,
        idempotency_key: str,
        correlation_id: str | None = None,
        retry_policy: str = "manual",
        telegram_id: int | None = None,
        keyboard: Sequence[Sequence[Mapping[str, Any]]] | None = None,
    ) -> dict[str, Any]:
        require_capability("telegram.write", extension_id=self.extension_id)
        current_actor = _actor_id(None)
        from database.requests import get_user_by_id

        account = get_user_by_id(current_actor)
        recipient = (account or {}).get("telegram_id")
        if type(recipient) is not int or recipient <= 0:
            raise AuthorizationDenied("current account has no Telegram identity")
        target = recipient if telegram_id is None else _positive_id(
            telegram_id, "Telegram user id"
        )
        if target != recipient:
            raise AuthorizationDenied("extensions may answer only the current user")
        message_text = _text(text, "Telegram text", 4096)
        reply_markup = _keyboard(keyboard, self.extension_id)
        return await self._operate(
            "telegram.answer_user",
            idempotency_key=idempotency_key,
            correlation_id=correlation_id,
            retry_policy=retry_policy,
            resource=None,
            request={
                "telegram_id": target,
                "text_sha256": _hash(message_text),
                "text_bytes": len(message_text.encode("utf-8")),
                "keyboard_sha256": _keyboard_hash(reply_markup),
            },
            call=lambda bot: bot.send_message(
                target,
                message_text,
                reply_markup=reply_markup,
                parse_mode="HTML",
            ),
        )

    async def send_user(
        self, user_id: int, *, idempotency_key: str, page_key: str | None = None,
        context: Mapping[str, Any] | None = None, text: str | None = None,
        media: str | None = None, media_type: str | None = None,
        keyboard: Sequence[Sequence[Mapping[str, Any]]] | None = None,
        retry_policy: str = "manual",
    ) -> dict[str, Any]:
        """Deliver to a known account without adopting the recipient's authority."""
        from dataclasses import replace
        from bot.adapters.telegram.locale import recipient_execution_context
        from bot.utils.page_renderer import PreparedPageRender, prepare_page_render
        from bot.utils.text import send_media_or_text
        from database.requests import get_user_by_id
        from .registry import _json_mapping
        from .runtime_context import require_execution

        ensure_mutation_allowed("telegram.send_user")
        require_capability("telegram.write", extension_id=self.extension_id)
        execution = require_execution()
        recipient = get_user_by_id(_positive_id(user_id, "recipient account id"))
        telegram_id = (recipient or {}).get("telegram_id")
        if type(telegram_id) is not int or telegram_id <= 0:
            raise ValueError("recipient has no Telegram identity")
        if page_key is not None and (text is not None or media is not None or keyboard is not None):
            raise ValueError("choose a stored page or authored content")
        if page_key is None and text is None and media is None:
            raise ValueError("delivery content is required")
        values = _json_mapping(context or {}, "delivery page context")
        plain_text = _text(text or "", "delivery text", 1024 if media else 4096, required=False)
        media_value, reference = _media_reference(self.extension_id, media) if media is not None else (None, None)
        if media is not None and media_type not in {"photo", "video", "animation", "document"}:
            raise ValueError("unsupported delivery media type")
        reply_markup = _keyboard(keyboard, self.extension_id)
        prepared = None

        async def prepare(bot):
            nonlocal prepared
            content, attachment, kind, controls = plain_text, None, media_type, reply_markup
            if page_key is not None:
                # The renderer evaluates recipient visibility; business authority
                # remains the initiating invocation and is never replaced.
                render_execution = recipient_execution_context(replace(execution, source="system"), telegram_id)
                prepared = await prepare_page_render(bot, page_key, context=values, execution=render_execution)
                if not isinstance(prepared, PreparedPageRender) or prepared.page_key != page_key:
                    raise AuthorizationDenied("delivery page is unavailable for the recipient")
                content, attachment, kind, controls = prepared.text, prepared.media, prepared.media_type, prepared.reply_markup
            elif media_value is not None:
                attachment = _media_input(self.extension_id, media_value)
            return lambda active_bot: send_media_or_text(
                active_bot, chat_id=telegram_id, text=content, media=attachment,
                media_type=kind, reply_markup=controls,
            )

        def bind_sent_page(result):
            if type(result.get("message_id")) is not int or result["message_id"] <= 0:
                raise RuntimeError("personal delivery has no confirmed Telegram message")
            if prepared is not None and prepared.interaction_session_id:
                from bot.services.interactions import bind_interaction_render

                bound = bind_interaction_render(
                    session_id=prepared.interaction_session_id, session_version=prepared.interaction_session_version,
                    message_id=result["message_id"], tokens=prepared.action_ref_tokens,
                )
                if not bound:
                    raise RuntimeError("delivered interaction could not be bound")

        return await self._operate(
            "telegram.send_user", idempotency_key=idempotency_key,
            correlation_id=execution.correlation_id, retry_policy=retry_policy, resource=None,
            request={
                "actor_id": execution.actor_id, "user_id": user_id, "telegram_id": telegram_id,
                "page_key": page_key, "context_sha256": _hash(json.dumps(values, sort_keys=True, ensure_ascii=False)),
                "text_sha256": _hash(plain_text), "media_reference": reference,
                "media_type": media_type, "keyboard_sha256": _keyboard_hash(reply_markup),
            },
            call=None, prepare_call=prepare, after_send=bind_sent_page,
        )

    def enqueue_users(self, user_ids: Sequence[int], *, idempotency_key: str, **content: Any) -> dict[str, Any]:
        """Freeze recipients and content in the existing durable job queue."""
        from .delivery import enqueue_user_delivery

        return enqueue_user_delivery(self.extension_id, user_ids, idempotency_key=idempotency_key, content=content)

    async def send_media(
        self,
        *,
        resource_id: int,
        media_type: str,
        media: str,
        idempotency_key: str,
        correlation_id: str | None = None,
        retry_policy: str = "manual",
        caption: str = "",
        keyboard: Sequence[Sequence[Mapping[str, Any]]] | None = None,
    ) -> dict[str, Any]:
        resource = self._managed_target(resource_id, "send_media")
        kind = str(media_type or "").strip().casefold()
        if kind not in _MEDIA_TYPES:
            raise ValueError("unsupported Telegram media type")
        media_value, media_reference = _media_reference(self.extension_id, media)
        caption_text = _text(caption, "Telegram media caption", 1024, required=False)
        reply_markup = _keyboard(keyboard, self.extension_id)
        method_name = f"send_{kind}"
        return await self._operate(
            f"telegram.{method_name}",
            idempotency_key=idempotency_key,
            correlation_id=correlation_id,
            retry_policy=retry_policy,
            resource=resource,
            request={
                "resource_id": int(resource["id"]),
                "media_type": kind,
                "media_reference": media_reference,
                "caption_sha256": _hash(caption_text),
                "keyboard_sha256": _keyboard_hash(reply_markup),
                "thread_id": _thread(resource),
            },
            call=lambda bot: getattr(bot, method_name)(
                int(resource["chat_id"]),
                _media_input(self.extension_id, media_value),
                caption=caption_text or None,
                message_thread_id=_thread(resource),
                reply_markup=reply_markup,
                parse_mode="HTML",
            ),
        )

    async def send_document(
        self,
        *,
        resource_id: int,
        document: str,
        idempotency_key: str,
        correlation_id: str | None = None,
        retry_policy: str = "manual",
        caption: str = "",
        keyboard: Sequence[Sequence[Mapping[str, Any]]] | None = None,
    ) -> dict[str, Any]:
        resource = self._managed_target(resource_id, "send_document")
        document_value, reference = _media_reference(self.extension_id, document)
        caption_text = _text(caption, "Telegram document caption", 1024, required=False)
        reply_markup = _keyboard(keyboard, self.extension_id)
        return await self._operate(
            "telegram.send_document",
            idempotency_key=idempotency_key,
            correlation_id=correlation_id,
            retry_policy=retry_policy,
            resource=resource,
            request={
                "resource_id": int(resource["id"]),
                "document_reference": reference,
                "caption_sha256": _hash(caption_text),
                "keyboard_sha256": _keyboard_hash(reply_markup),
                "thread_id": _thread(resource),
            },
            call=lambda bot: bot.send_document(
                int(resource["chat_id"]),
                _media_input(self.extension_id, document_value),
                caption=caption_text or None,
                message_thread_id=_thread(resource),
                reply_markup=reply_markup,
                parse_mode="HTML",
            ),
        )

    async def edit_text(
        self,
        *,
        resource_id: int,
        message_id: int,
        text: str,
        idempotency_key: str,
        correlation_id: str | None = None,
        retry_policy: str = "manual",
        keyboard: Sequence[Sequence[Mapping[str, Any]]] | None = None,
    ) -> dict[str, Any]:
        resource = self._managed_target(resource_id, "edit_text")
        message = _positive_id(message_id, "Telegram message id")
        _require_message_reference(self.extension_id, int(resource["id"]), message)
        message_text = _text(text, "Telegram text", 4096)
        reply_markup = _keyboard(keyboard, self.extension_id)
        return await self._operate(
            "telegram.edit_text",
            idempotency_key=idempotency_key,
            correlation_id=correlation_id,
            retry_policy=retry_policy,
            resource=resource,
            request={
                "resource_id": int(resource["id"]),
                "message_id": message,
                "text_sha256": _hash(message_text),
                "keyboard_sha256": _keyboard_hash(reply_markup),
            },
            call=lambda bot: bot.edit_message_text(
                message_text,
                chat_id=int(resource["chat_id"]),
                message_id=message,
                reply_markup=reply_markup,
                parse_mode="HTML",
            ),
        )

    async def edit_caption(
        self,
        *,
        resource_id: int,
        message_id: int,
        caption: str,
        idempotency_key: str,
        correlation_id: str | None = None,
        retry_policy: str = "manual",
        keyboard: Sequence[Sequence[Mapping[str, Any]]] | None = None,
    ) -> dict[str, Any]:
        resource = self._managed_target(resource_id, "edit_caption")
        message = _positive_id(message_id, "Telegram message id")
        _require_message_reference(self.extension_id, int(resource["id"]), message)
        caption_text = _text(caption, "Telegram caption", 1024, required=False)
        reply_markup = _keyboard(keyboard, self.extension_id)
        return await self._operate(
            "telegram.edit_caption",
            idempotency_key=idempotency_key,
            correlation_id=correlation_id,
            retry_policy=retry_policy,
            resource=resource,
            request={
                "resource_id": int(resource["id"]),
                "message_id": message,
                "caption_sha256": _hash(caption_text),
                "keyboard_sha256": _keyboard_hash(reply_markup),
            },
            call=lambda bot: bot.edit_message_caption(
                chat_id=int(resource["chat_id"]),
                message_id=message,
                caption=caption_text or None,
                reply_markup=reply_markup,
                parse_mode="HTML",
            ),
        )

    async def edit_keyboard(
        self,
        *,
        resource_id: int,
        message_id: int,
        keyboard: Sequence[Sequence[Mapping[str, Any]]] | None,
        idempotency_key: str,
        correlation_id: str | None = None,
        retry_policy: str = "manual",
    ) -> dict[str, Any]:
        resource = self._managed_target(resource_id, "edit_keyboard")
        message = _positive_id(message_id, "Telegram message id")
        _require_message_reference(self.extension_id, int(resource["id"]), message)
        reply_markup = _keyboard(keyboard, self.extension_id)
        return await self._operate(
            "telegram.edit_keyboard",
            idempotency_key=idempotency_key,
            correlation_id=correlation_id,
            retry_policy=retry_policy,
            resource=resource,
            request={
                "resource_id": int(resource["id"]),
                "message_id": message,
                "keyboard_sha256": _keyboard_hash(reply_markup),
            },
            call=lambda bot: bot.edit_message_reply_markup(
                chat_id=int(resource["chat_id"]),
                message_id=message,
                reply_markup=reply_markup,
            ),
        )

    async def delete_message(
        self,
        *,
        resource_id: int,
        message_id: int,
        idempotency_key: str,
        correlation_id: str | None = None,
        retry_policy: str = "manual",
    ) -> dict[str, Any]:
        resource = self._managed_target(resource_id, "delete_message")
        message = _positive_id(message_id, "Telegram message id")
        _require_message_reference(self.extension_id, int(resource["id"]), message)
        return await self._operate(
            "telegram.delete_message",
            idempotency_key=idempotency_key,
            correlation_id=correlation_id,
            retry_policy=retry_policy,
            resource=resource,
            request={"resource_id": int(resource["id"]), "message_id": message},
            call=lambda bot: bot.delete_message(int(resource["chat_id"]), message),
        )

    async def create_invite_link(
        self,
        *,
        resource_id: int,
        idempotency_key: str,
        correlation_id: str | None = None,
        retry_policy: str = "manual",
        name: str = "",
        expire_date: int | None = None,
        member_limit: int | None = None,
    ) -> dict[str, Any]:
        resource = self._managed_target(resource_id, "create_invite_link")
        link_name = _text(name, "invite link name", 32, required=False)
        limit = None if member_limit is None else _positive_id(
            member_limit, "invite link member_limit"
        )
        if limit is not None and not 1 <= limit <= 99_999:
            raise ValueError("invite link member_limit is invalid")
        expires = None if expire_date is None else _positive_id(
            expire_date, "invite link expire_date"
        )
        if expires is not None and expires > 2_147_483_647:
            raise ValueError("invite link expire_date is invalid")
        return await self._operate(
            "telegram.create_invite_link",
            idempotency_key=idempotency_key,
            correlation_id=correlation_id,
            retry_policy=retry_policy,
            resource=resource,
            request={
                "resource_id": int(resource["id"]),
                "name": link_name,
                "expire_date": expires,
                "member_limit": limit,
            },
            call=lambda bot: bot.create_chat_invite_link(
                int(resource["chat_id"]),
                name=link_name or None,
                expire_date=expires,
                member_limit=limit,
            ),
        )

    def _managed_target(
        self,
        resource_id: int,
        operation: str,
    ) -> dict[str, Any]:
        ensure_telegram_allowed()
        ensure_mutation_allowed("telegram.write")
        require_capability("telegram.write", extension_id=self.extension_id)
        actor = _actor_id(None, required=False)
        context_resource_id = _resource_id()
        target_resource_id = _positive_id(resource_id, "managed resource id")
        resource = get_managed_resource(target_resource_id)
        if not resource or resource.get("status") != "active":
            raise ValueError("managed Telegram resource is unavailable")
        declared_permission = f"{self.extension_id}.telegram_write"
        actor_authorized = actor is not None and (
            has_permission(actor, "core.resources.manage", resource_id=target_resource_id)
            or has_permission(actor, declared_permission, resource_id=target_resource_id)
        )
        scoped_runtime_authorized = (
            actor is None
            and context_resource_id is not None
            and context_resource_id == target_resource_id
        )
        if not (actor_authorized or scoped_runtime_authorized):
            raise AuthorizationDenied(
                f"Telegram extension operation is not authorized: {operation}"
            )
        return resource

    async def _check_bot_rights(
        self, bot: Any, resource: Mapping[str, Any], operation: str,
    ) -> None:
        identity = await bot.get_me()
        member = await bot.get_chat_member(
            int(resource["chat_id"]), int(identity.id)
        )
        status = str(getattr(getattr(member, "status", ""), "value", getattr(member, "status", ""))).casefold()
        if status not in {"administrator", "creator", "member"}:
            raise AuthorizationDenied("the bot is not a member of the managed resource")
        if status == "creator":
            return
        if operation.startswith("telegram.send_") and resource.get("resource_type") == "channel" and not bool(
            getattr(member, "can_post_messages", status == "creator")
        ):
            raise AuthorizationDenied("the bot cannot post to the managed channel")
        if (
            operation.startswith("telegram.edit_")
            and resource.get("resource_type") == "channel"
            and not bool(getattr(member, "can_edit_messages", status == "creator"))
        ):
            raise AuthorizationDenied("the bot cannot edit messages in the managed resource")
        if operation == "telegram.delete_message" and not bool(
            getattr(member, "can_delete_messages", status == "creator")
        ):
            raise AuthorizationDenied("the bot cannot delete messages in the managed resource")
        if operation == "telegram.create_invite_link" and not bool(getattr(member, "can_invite_users", False)):
            raise AuthorizationDenied("the bot cannot create invite links")

    async def _operate(
        self,
        operation_type: str,
        *,
        idempotency_key: str,
        correlation_id: str | None,
        resource: Mapping[str, Any] | None,
        request: Mapping[str, Any],
        call: Any,
        retry_policy: str = "manual",
        prepare_call: Any = None,
        after_send: Any = None,
    ) -> dict[str, Any]:
        if operation_type != "telegram.send_user":
            ensure_telegram_allowed()
        ensure_mutation_allowed("telegram.write")
        require_capability("telegram.write", extension_id=self.extension_id)
        policy = normalize_retry_policy(retry_policy)
        if policy not in {"manual", "duplicate_ok"}:
            raise ValueError("Telegram effects support manual review or explicitly acceptable duplicates")
        correlation = str(correlation_id or uuid.uuid4().hex)
        resource_id = int(resource["id"]) if resource is not None else None
        if resource is not None:
            request = {**request, "chat_id": int(resource["chat_id"])}
        operation, claimed = begin_extension_core_operation(
            self.extension_id,
            capability="telegram.write",
            operation_type=operation_type,
            idempotency_key=idempotency_key,
            correlation_id=correlation,
            request=request,
            resource_id=resource_id,
            retry_policy=policy,
        )
        if not claimed:
            if operation["status"] in {"succeeded", "terminal_failed", "unknown"}:
                return dict(operation["result"])
            return {
                "ok": False,
                "reason": "operation_in_progress",
                "operation_id": operation["operation_id"],
            }
        started = False
        pending = None
        try:
            bot = _bot()
            if resource is not None:
                await self._check_bot_rights(bot, resource, operation_type)
            if prepare_call is not None:
                call = await prepare_call(bot)
            # These Core-owned call builders validate local files before returning
            # the aiogram coroutine. No request is sent until it is awaited.
            pending = call(bot)
            mark_extension_core_operation_started(
                operation["operation_id"], claim_token=str(operation["claim_token"]),
            )
            started = True
            response = await pending
            result = _telegram_result(response, operation["operation_id"])
            if after_send is not None:
                after_send(result)
            status, reason = "succeeded", None
        except asyncio.CancelledError:
            if not started and inspect.iscoroutine(pending):
                pending.close()
            unknown = started and policy == "manual"
            result = unknown_operation_result(operation["operation_id"]) if unknown else {
                "ok": False, "reason": "interrupted", "retryable": True, "operation_id": operation["operation_id"],
            }
            settle_extension_core_operation(
                operation["operation_id"], claim_token=str(operation["claim_token"]),
                status="unknown" if unknown else "retryable_failed", result=result,
                error_classification="ambiguous" if unknown else "retryable", error_code=result["reason"],
            )
            raise
        except (TelegramAPIError, AuthorizationDenied) as exc:
            reason, retryable, details = (
                _classify(exc) if isinstance(exc, TelegramAPIError)
                else ("bot_has_no_access", False, {})
            )
            rejected = isinstance(exc, (TelegramRetryAfter, TelegramBadRequest, TelegramForbiddenError, TelegramMigrateToChat, AuthorizationDenied))
            unknown = started and not rejected and policy == "manual"
            result = unknown_operation_result(operation["operation_id"]) if unknown else {
                "ok": False, "reason": reason, "retryable": retryable,
                "operation_id": operation["operation_id"], **details,
            }
            status = "unknown" if unknown else "retryable_failed" if retryable else "terminal_failed"
            logger.warning(
                "Controlled extension Telegram operation failed: extension=%s operation=%s reason=%s",
                self.extension_id,
                operation_type,
                reason,
            )
        except Exception as exc:
            if not started and inspect.iscoroutine(pending):
                pending.close()
            unknown = started and policy == "manual"
            retryable = started and policy == "duplicate_ok"
            result = unknown_operation_result(operation["operation_id"]) if unknown else {
                "ok": False, "reason": "unexpected_error", "retryable": retryable,
                "operation_id": operation["operation_id"],
            }
            status = "unknown" if unknown else "retryable_failed" if retryable else "terminal_failed"
            logger.warning(
                "Controlled extension Telegram operation failed unexpectedly: extension=%s operation=%s error=%s",
                self.extension_id,
                operation_type,
                type(exc).__name__,
            )
        # Persistence failure after an external success leaves the started claim
        # intact; it must not be reclassified as a proven failed send.
        settle_extension_core_operation(
            operation["operation_id"], claim_token=str(operation["claim_token"]),
            status=status, result=result,
            error_classification=("ambiguous" if status == "unknown" else "retryable" if status == "retryable_failed" else None),
            error_code=None if result.get("ok") else str(result.get("reason")),
        )
        return result


def _bot() -> Any:
    bot = current_bot()
    if bot is None:
        from bot.application.ports import current_presentation

        bot = getattr(current_presentation(), "bot", None)
    if bot is None:
        raise RuntimeError("Telegram operation has no active bot context")
    return bot


def _actor_id(value: int | None, *, required: bool = True) -> int | None:
    execution = current_execution()
    actor = execution.actor_id if execution is not None else None
    if actor is None and not required:
        return None
    if isinstance(actor, bool) or not isinstance(actor, int) or actor <= 0:
        raise AuthorizationDenied("Telegram operation has no authorized actor")
    return actor


def _resource_id() -> int | None:
    execution = current_execution()
    resource = execution.resource_id if execution is not None else None
    if (
        isinstance(resource, bool)
        or not isinstance(resource, int)
        or resource <= 0
    ):
        return None
    return resource


def _message_id() -> int | None:
    execution = current_execution()
    message = execution.source_metadata.get("message_id") if execution is not None else None
    if (
        isinstance(message, bool)
        or not isinstance(message, int)
        or message <= 0
    ):
        return None
    return message


def _require_message_reference(
    extension_id: str,
    resource_id: int,
    message_id: int,
) -> None:
    current_resource = _resource_id()
    current_message = _message_id()
    current_reference = (
        current_resource == resource_id and current_message == message_id
    )
    if current_reference or extension_message_reference_exists(
        extension_id,
        resource_id,
        message_id,
    ):
        return
    raise AuthorizationDenied(
        "Telegram message is not bound to the current extension operation"
    )


def _thread(resource: Mapping[str, Any]) -> int | None:
    value = int(resource.get("thread_id") or 0)
    return value or None


def _positive_id(value: object, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field} must be positive")
    normalized = value
    if normalized <= 0:
        raise ValueError(f"{field} must be positive")
    return normalized


def _text(value: object, field: str, maximum: int, *, required: bool = True) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{field} must be a string")
    if required and not value:
        raise ValueError(f"{field} is required")
    if len(value.encode("utf-8")) > maximum * 4 or len(value) > maximum:
        raise ValueError(f"{field} exceeds Telegram's limit")
    return value


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _media_reference(extension_id: str, value: str) -> tuple[str, str]:
    """Identify a request without opening files needed only for a new send."""
    raw = str(value or "").strip()
    if not raw or len(raw) > 1024:
        raise ValueError("Telegram media reference is invalid")
    normalized = raw.replace("\\", "/")
    if normalized.startswith(("tmp/", "data/")):
        parts = normalized.split("/")
        if any(part in {"", ".", ".."} for part in parts):
            raise ValueError("Telegram media path is invalid")
        if parts[0] == "tmp" and (len(parts) < 3 or parts[1] != extension_id):
            raise PermissionError("extension can send only its own temporary files")
        return normalized, f"{parts[0]}:{_hash(normalized)}"
    if any(ord(character) < 32 for character in raw):
        raise ValueError("Telegram file_id is invalid")
    return raw, f"telegram_file_id:{_hash(raw)}"


def _media_input(extension_id: str, value: str) -> str | FSInputFile:
    normalized = value
    if normalized.startswith("tmp/"):
        parts = Path(normalized).parts
        if len(parts) < 3 or parts[0] != "tmp" or parts[1] != extension_id:
            raise PermissionError("extension can send only its own temporary files")
        path = resolve_temp_relative_path(normalized)
        if path.stat().st_size > MAX_TEMP_WRITE_BYTES:
            raise ValueError("extension temporary media exceeds its bounded size")
        return FSInputFile(path)
    if normalized.startswith("data/"):
        source = get_active_source(extension_id)
        if source is None or source.kind != "package":
            raise ValueError("persistent extension data requires a package extension")
        root = (source.path / "data").resolve()
        unresolved = source.path / normalized
        current = source.path
        for part in Path(normalized).parts:
            current = current / part
            if current.exists() and current.is_symlink():
                raise ValueError("extension data file is unavailable or unsafe")
        candidate = unresolved.resolve()
        if root not in candidate.parents or not candidate.is_file():
            raise ValueError("extension data file is unavailable or unsafe")
        from .files import MAX_DATA_FILE_BYTES

        if candidate.stat().st_size > MAX_DATA_FILE_BYTES:
            raise ValueError("extension data media exceeds its bounded size")
        return FSInputFile(candidate)
    return value


def _keyboard_hash(markup: InlineKeyboardMarkup | None) -> str:
    value = markup.model_dump(mode="json", exclude_none=True) if markup else None
    return _hash(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")))


def _keyboard(
    value: Sequence[Sequence[Mapping[str, Any]]] | None,
    extension_id: str,
) -> InlineKeyboardMarkup | None:
    if value is None:
        return None
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise TypeError("Telegram keyboard must be a list of rows")
    rows: list[list[InlineKeyboardButton]] = []
    total = 0
    for row in value:
        if isinstance(row, (str, bytes)) or not isinstance(row, Sequence) or not row:
            raise TypeError("Telegram keyboard row must be a non-empty list")
        buttons: list[InlineKeyboardButton] = []
        for item in row:
            if not isinstance(item, Mapping):
                raise TypeError("Telegram keyboard button must be an object")
            unknown = set(item) - {"label", "callback_data", "url"}
            if unknown:
                raise ValueError("unsupported Telegram keyboard button fields")
            label = _text(item.get("label"), "Telegram button label", 64)
            callback_data = item.get("callback_data")
            url = item.get("url")
            if bool(callback_data) == bool(url):
                raise ValueError("Telegram button requires callback_data or url")
            if callback_data:
                callback = str(callback_data)
                expected_prefix = f"ext:{extension_id}."
                if not callback.startswith(expected_prefix) or len(callback.encode("utf-8")) > 64:
                    raise ValueError("Telegram callback must use the extension namespace")
                buttons.append(InlineKeyboardButton(text=label, callback_data=callback))
            else:
                link = str(url or "").strip()
                if not link.startswith(("https://", "tg://")) or len(link) > 2048:
                    raise ValueError("Telegram button URL is invalid")
                buttons.append(InlineKeyboardButton(text=label, url=link))
            total += 1
            if total > 100:
                raise ValueError("Telegram keyboard exceeds its bounded size")
        rows.append(buttons)
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _telegram_result(value: Any, operation_id: str) -> dict[str, Any]:
    result: dict[str, Any] = {
        "ok": True,
        "reason": "",
        "operation_id": operation_id,
    }
    message_id = getattr(value, "message_id", None)
    chat = getattr(value, "chat", None)
    if isinstance(message_id, int):
        result["message_id"] = message_id
    if isinstance(getattr(chat, "id", None), int):
        result["chat_id"] = int(chat.id)
    invite_link = getattr(value, "invite_link", None)
    if isinstance(invite_link, str):
        result["invite_link"] = invite_link
    if isinstance(value, bool):
        result["accepted"] = value
    for attribute in ("photo", "video", "animation", "audio", "document"):
        media = getattr(value, attribute, None)
        if isinstance(media, list) and media:
            media = media[-1]
        file_id = getattr(media, "file_id", None)
        if isinstance(file_id, str):
            result["file_id"] = file_id
            result["media_type"] = attribute
            break
    return result


def _classify(exc: TelegramAPIError) -> tuple[str, bool, dict[str, Any]]:
    if isinstance(exc, TelegramRetryAfter):
        return "rate_limited", True, {"retry_after": max(int(exc.retry_after), 0)}
    if isinstance(exc, (TelegramNetworkError, TelegramServerError)):
        return "telegram_unavailable", True, {}
    if isinstance(exc, TelegramForbiddenError):
        return "bot_has_no_access", False, {}
    if isinstance(exc, TelegramMigrateToChat):
        return "chat_migrated", False, {"migrate_to_chat_id": int(exc.migrate_to_chat_id)}
    if isinstance(exc, TelegramBadRequest):
        return "bad_request", False, {}
    return "telegram_api_error", False, {}


__all__ = ["ControlledExtensionTelegram"]
