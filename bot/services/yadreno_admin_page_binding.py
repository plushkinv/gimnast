"""Process-local page binding and fresh runtime snapshots for the /yaa lane."""
from __future__ import annotations
from database.requests import get_installation_locale

import copy
import json
import sqlite3
from dataclasses import dataclass, fields, field
from types import SimpleNamespace
from typing import Any

from aiogram.types import InlineKeyboardButton, Message
from bot.application.context import ExecutionContext

from bot.services.page_context import PageContext
from bot.utils.page_flow import can_access_page, parse_registry_names
from bot.utils.page_renderer import (
    build_visible_keyboard_snapshot,
    get_page_stored_data,
    serialize_inline_button_rows,
)
from database.requests import get_page, get_page_route

class YaaPageBindingContextError(RuntimeError):
    """A complete fresh snapshot could not be built for an active binding."""


@dataclass(frozen=True)
class YaaPageBinding:
    """Page/render inputs pinned when an administrator invokes /yaa."""

    page_key: str
    message: Message
    visibility: dict[str, bool] | None
    context: dict[str, Any] | None
    text_replacements: dict[str, Any] | None
    prepend_buttons: list[list[InlineKeyboardButton]] | None
    append_buttons: list[list[InlineKeyboardButton]] | None
    backup_path: str
    attachment: dict[str, str] | None
    route_key: str | None = None
    base_visibility: dict[str, bool] | None = None
    base_context: dict[str, Any] | None = None
    base_text_replacements: dict[str, Any] | None = None
    base_prepend_buttons: list[list[InlineKeyboardButton]] | None = None
    base_append_buttons: list[list[InlineKeyboardButton]] | None = None
    locale: str = field(default_factory=get_installation_locale)
    variant_key: str = 'default'
    media_policy: str = 'page'
    runtime_media: Any = None
    runtime_media_type: str | None = None

    @property
    def effective_visibility(self) -> dict[str, bool] | None:
        return self.visibility

    @property
    def effective_context(self) -> dict[str, Any] | None:
        return self.context

    @property
    def effective_text_replacements(self) -> dict[str, Any] | None:
        return self.text_replacements

    @property
    def effective_prepend_buttons(self) -> list[list[InlineKeyboardButton]] | None:
        return self.prepend_buttons

    @property
    def effective_append_buttons(self) -> list[list[InlineKeyboardButton]] | None:
        return self.append_buttons

    def page_context(self) -> PageContext:
        """Return an isolated PageContext suitable for the existing rerenderers."""
        return PageContext(
            page_key=self.page_key,
            message=self.message,
            visibility=copy.deepcopy(self.visibility),
            context=copy.deepcopy(self.context),
            text_replacements=copy.deepcopy(self.text_replacements),
            prepend_buttons=_copy_button_rows(self.prepend_buttons),
            append_buttons=_copy_button_rows(self.append_buttons),
            route_key=self.route_key,
            base_visibility=copy.deepcopy(self.base_visibility),
            base_context=copy.deepcopy(self.base_context),
            base_text_replacements=copy.deepcopy(self.base_text_replacements),
            base_prepend_buttons=_copy_button_rows(self.base_prepend_buttons),
            base_append_buttons=_copy_button_rows(self.base_append_buttons),
            locale=self.locale,
            variant_key=self.variant_key,
            media_policy=self.media_policy,
            runtime_media=self.runtime_media,
            runtime_media_type=self.runtime_media_type,
        )


_bindings: dict[tuple[int, int], YaaPageBinding] = {}


def _copy_button_rows(
    rows: list[list[InlineKeyboardButton]] | None,
) -> list[list[InlineKeyboardButton]] | None:
    if rows is None:
        return None
    return [list(row) for row in rows]


def remember_yaa_page_binding(
    telegram_id: int,
    topic_id: int,
    page_context: PageContext,
    *,
    backup_path: str,
    attachment: dict[str, str] | None = None,
) -> YaaPageBinding:
    """Replace the process-local binding for one administrator/lane."""
    binding = YaaPageBinding(
        page_key=page_context.page_key,
        message=page_context.message,
        visibility=copy.deepcopy(page_context.visibility),
        context=copy.deepcopy(page_context.context),
        text_replacements=copy.deepcopy(page_context.text_replacements),
        prepend_buttons=_copy_button_rows(page_context.prepend_buttons),
        append_buttons=_copy_button_rows(page_context.append_buttons),
        backup_path=str(backup_path),
        attachment=copy.deepcopy(attachment),
        route_key=getattr(page_context, 'route_key', None),
        base_visibility=copy.deepcopy(
            getattr(page_context, 'base_visibility', page_context.visibility)
        ),
        base_context=copy.deepcopy(
            getattr(page_context, 'base_context', page_context.context)
        ),
        base_text_replacements=copy.deepcopy(
            getattr(
                page_context,
                'base_text_replacements',
                page_context.text_replacements,
            )
        ),
        base_prepend_buttons=_copy_button_rows(
            getattr(
                page_context,
                'base_prepend_buttons',
                page_context.prepend_buttons,
            )
        ),
        base_append_buttons=_copy_button_rows(
            getattr(
                page_context,
                'base_append_buttons',
                page_context.append_buttons,
            )
        ),
        locale=str(getattr(page_context, 'locale', None) or get_installation_locale()),
        variant_key=str(getattr(page_context, 'variant_key', 'default')),
        media_policy=page_context.media_policy,
        runtime_media=page_context.runtime_media,
        runtime_media_type=page_context.runtime_media_type,
    )
    _bindings[(int(telegram_id), int(topic_id))] = binding
    return binding


def get_yaa_page_binding(
    telegram_id: int,
    topic_id: int,
) -> YaaPageBinding | None:
    """Return the active /yaa binding without consulting current navigation."""
    return _bindings.get((int(telegram_id), int(topic_id)))


def clear_yaa_page_binding(telegram_id: int, topic_id: int) -> None:
    """Clear one process-local binding after a successful New Chat."""
    _bindings.pop((int(telegram_id), int(topic_id)), None)


def serialize_yaa_binding(binding: YaaPageBinding) -> dict[str, Any]:
    """Persist bounded render inputs without Bot or Message objects."""
    record = {field.name: getattr(binding, field.name) for field in fields(binding) if field.name != "message"}
    for name in ("prepend_buttons", "append_buttons", "base_prepend_buttons", "base_append_buttons"):
        rows = record[name]
        record[name] = [[button.model_dump(exclude_none=True) for button in row] for row in rows] if rows else None
    record["message"] = {
        "message_id": binding.message.message_id,
        "chat_id": getattr(getattr(binding.message, "chat", None), "id", None),
        "message_thread_id": getattr(binding.message, "message_thread_id", None),
    }
    encoded = json.dumps(record, ensure_ascii=False, separators=(",", ":"), default=str)
    if len(encoded.encode()) > 60000:
        raise YaaPageBindingContextError("page binding exceeds the recovery limit")
    return json.loads(encoded)


def restore_yaa_binding(record: dict[str, Any]) -> YaaPageBinding:
    data = copy.deepcopy(record)
    for name in ("prepend_buttons", "append_buttons", "base_prepend_buttons", "base_append_buttons"):
        rows = data.get(name)
        data[name] = [[InlineKeyboardButton(**button) for button in row] for row in rows] if rows else None
    message = data.pop("message")
    data["message"] = SimpleNamespace(message_id=message["message_id"],
                                      message_thread_id=message.get("message_thread_id"),
                                      chat=SimpleNamespace(id=message.get("chat_id")))
    return YaaPageBinding(**data)


def _build_runtime(binding: YaaPageBinding) -> dict[str, Any]:
    runtime: dict[str, Any] = {}
    visibility = dict(binding.visibility or {})
    context = dict(binding.context or {})
    prepend_buttons = serialize_inline_button_rows(binding.prepend_buttons)
    append_buttons = serialize_inline_button_rows(binding.append_buttons)
    if visibility:
        runtime["visibility"] = visibility
    if context:
        runtime["context"] = context
    if prepend_buttons:
        runtime["prepend_buttons"] = prepend_buttons
    if append_buttons:
        runtime["append_buttons"] = append_buttons
    return runtime


def _build_page_flow(
    page_key: str,
    route_key: str | None,
) -> dict[str, Any]:
    page = get_page(page_key)
    if not page:
        raise YaaPageBindingContextError(
            f"Pinned page {page_key!r} is no longer present in the database"
        )
    flow: dict[str, Any] = {
        "guard_names": parse_registry_names(page.get("guard_names")),
        "hook_names": parse_registry_names(page.get("hook_names")),
    }
    if route_key:
        route = get_page_route(route_key)
        if route and str(route.get('page_key') or '') == page_key:
            flow['route'] = {
                'route_key': route_key,
                'is_enabled': bool(route.get('is_enabled')),
                'guard_names': parse_registry_names(route.get('guard_names')),
                'hook_names': parse_registry_names(route.get('hook_names')),
            }
    return flow


def build_yaa_binding_runtime_context(
    binding: YaaPageBinding, *, execution: ExecutionContext,
) -> dict[str, Any]:
    """Read effective page state and return one complete invocation snapshot."""
    try:
        if not isinstance(execution, ExecutionContext):
            raise TypeError("a trusted snapshot execution is required")
        if not can_access_page(binding.page_key, execution=execution):
            raise YaaPageBindingContextError("The bound page is no longer accessible")
        stored_page = get_page_stored_data(
            binding.page_key,
            locale=binding.locale,
            variant_key=binding.variant_key,
        )
        if stored_page is None:
            raise YaaPageBindingContextError(
                f"Pinned page {binding.page_key!r} has no stored state"
            )
        runtime_context = dict(binding.context or {})
        visible_keyboard = build_visible_keyboard_snapshot(
            buttons=stored_page.get("buttons") or [],
            visibility=binding.visibility,
            context=runtime_context,
            text_replacements=binding.text_replacements,
            prepend_buttons=binding.prepend_buttons,
            append_buttons=binding.append_buttons,
            execution=execution,
        )
        invocation: dict[str, Any] = {
            "source": "yaa",
            "page_key": binding.page_key,
            "locale": binding.locale,
            "variant_key": binding.variant_key,
            "page_flow": _build_page_flow(binding.page_key, binding.route_key),
            "backup": {"created": True, "path": binding.backup_path},
            "stored_page": stored_page,
            "visible_keyboard": visible_keyboard,
            "runtime": _build_runtime(binding),
        }
        if binding.attachment:
            invocation["attachment"] = copy.deepcopy(binding.attachment)
        return {
            "invocation": json.loads(
                json.dumps(
                    invocation,
                    ensure_ascii=False,
                    separators=(",", ":"),
                    default=str,
                )
            )
        }
    except YaaPageBindingContextError:
        raise
    except (KeyError, TypeError, ValueError, OSError, sqlite3.Error) as exc:
        raise YaaPageBindingContextError(
            f"Failed to rebuild pinned page {binding.page_key!r}: {exc}"
        ) from exc


def build_bound_yaa_runtime_context(
    telegram_id: int,
    topic_id: int,
    *, binding: YaaPageBinding | None = None,
) -> dict[str, Any] | None:
    """Build a fresh full snapshot, or return None when no binding is active."""
    binding = binding or get_yaa_page_binding(telegram_id, topic_id)
    if binding is None:
        return None
    from bot.adapters.telegram.context import build_telegram_execution_context
    from database.requests import find_managed_resource

    try:
        chat_id = getattr(getattr(binding.message, 'chat', None), 'id', None)
        resource = find_managed_resource(
            chat_id, int(getattr(binding.message, 'message_thread_id', 0) or 0), include_parent=True,
        ) if chat_id is not None else None
        execution = build_telegram_execution_context(
            telegram_id=telegram_id,
            request_id=f"yaa:page-snapshot:{topic_id}:{binding.message.message_id}",
            resource_id=int(resource['id']) if resource and resource.get('status') == 'active' else None,
        )
    except (KeyError, TypeError, ValueError, OSError, sqlite3.Error) as exc:
        raise YaaPageBindingContextError("Failed to resolve the bound page authority") from exc
    return build_yaa_binding_runtime_context(binding, execution=execution)
