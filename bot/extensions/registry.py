"""Capability-gated runtime registries for Extension platform v2."""

from __future__ import annotations

import inspect
import asyncio
import json
import logging
import re
from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from database.db_extensions import normalize_extension_id

from .manifest import ExtensionManifest, ExtensionSource, TELEGRAM_EVENT_TYPES
from bot.application.context import ExecutionContext


logger = logging.getLogger(__name__)

_LOCAL_KEY_RE = re.compile(r"^[a-z][a-z0-9_.-]{0,95}$")



@dataclass(frozen=True)
class TelegramSubscription:
    extension_id: str
    name: str
    event_type: str
    handler: Callable[[Mapping[str, Any]], Any]


@dataclass(frozen=True)
class ExtensionWorkflowAction:
    extension_id: str
    action_key: str
    handler: Callable[[Mapping[str, Any]], Any]
    surface: str = "business"


@dataclass(frozen=True)
class ExtensionAdminSection:
    extension_id: str
    section_key: str
    title: str
    description: str
    renderer: Callable[[Mapping[str, Any]], Any]
    actions: Mapping[str, "ExtensionAdminAction"]


@dataclass(frozen=True)
class ExtensionAdminAction:
    extension_id: str
    section_key: str
    action_key: str
    handler: Callable[[Mapping[str, Any]], Any]
    confirmation: str


@dataclass(frozen=True)
class ExtensionAdminCollection:
    extension_id: str
    section_key: str
    collection_key: str
    title: str
    provider: Callable[[Mapping[str, Any]], Any]
    detail_renderer: Callable[[Mapping[str, Any]], Any] | None
    page_size: int
    searchable: bool
    filters: Mapping[str, tuple[str, ...]]
    select_action: str | None = None


@dataclass(frozen=True)
class ExtensionAdminForm:
    extension_id: str
    section_key: str
    form_key: str
    title: str
    fields: tuple[dict[str, Any], ...]
    submit_handler: Callable[[Mapping[str, Any]], Any]
    initial_provider: Callable[[Mapping[str, Any]], Any] | None
    submit_label: str


@dataclass(frozen=True)
class ExtensionHttpRouter:
    extension_id: str
    route_key: str
    routes: tuple


@dataclass(frozen=True)
class ExtensionCollectionProvider:
    extension_id: str
    collection_key: str
    provider: Callable[[Mapping[str, Any]], Any]


@dataclass(frozen=True)
class ExtensionPaymentProvider:
    extension_id: str
    provider_id: str
    local_key: str
    title: str
    label: str
    purposes: frozenset[str]
    currencies: frozenset[str]
    auto_check_seconds: int | None
    create_handler: Callable[[Mapping[str, Any]], Any]
    check_handler: Callable[[Mapping[str, Any]], Any]


ACTIVE_MANIFESTS: dict[str, ExtensionManifest] = {}
ACTIVE_SOURCES: dict[str, ExtensionSource] = {}
TELEGRAM_SUBSCRIPTIONS: dict[str, TelegramSubscription] = {}
WORKFLOW_ACTIONS: dict[str, ExtensionWorkflowAction] = {}
EVENT_HANDLER_SURFACES: dict[str, str] = {}
ADMIN_SECTIONS: dict[str, ExtensionAdminSection] = {}
ADMIN_COLLECTIONS: dict[str, ExtensionAdminCollection] = {}
ADMIN_FORMS: dict[str, ExtensionAdminForm] = {}
HTTP_ROUTERS: dict[str, ExtensionHttpRouter] = {}
COLLECTION_PROVIDERS: dict[str, ExtensionCollectionProvider] = {}
PAYMENT_PROVIDERS: dict[str, ExtensionPaymentProvider] = {}
HEALTH_CHECKS: dict[str, Callable[[], Any]] = {}


def activate_extension_source(source: ExtensionSource) -> None:
    ext_id = source.manifest.extension_id
    ACTIVE_MANIFESTS[ext_id] = source.manifest
    ACTIVE_SOURCES[ext_id] = source


def get_active_manifest(extension_id: str) -> ExtensionManifest | None:
    return ACTIVE_MANIFESTS.get(normalize_extension_id(extension_id))


def get_active_source(extension_id: str) -> ExtensionSource | None:
    return ACTIVE_SOURCES.get(normalize_extension_id(extension_id))


def require_capability(capability: str, *, extension_id: str | None = None) -> ExtensionManifest:
    from .runtime_context import ensure_extension_owner

    ext_id = normalize_extension_id(extension_id or _current_extension())
    ensure_extension_owner(ext_id)
    manifest = ACTIVE_MANIFESTS.get(ext_id)
    if manifest is None:
        raise RuntimeError("extension manifest is not active")
    normalized = str(capability or "").strip().casefold()
    if normalized not in manifest.capabilities:
        raise PermissionError(
            f"extension {ext_id} did not declare capability {normalized}"
        )
    return manifest


def register_telegram_subscription(
    event_type: str,
    handler: Callable[[Mapping[str, Any]], Any],
    *,
    name: str | None = None,
    replace: bool = False,
) -> str:
    manifest = require_capability("telegram.events")
    event = str(event_type or "").strip().casefold()
    if event not in TELEGRAM_EVENT_TYPES:
        raise ValueError("unsupported Telegram event type")
    if event not in manifest.telegram_subscriptions:
        raise PermissionError("Telegram event is not declared in the extension manifest")
    local_name = _local_key(name or event, "Telegram subscription")
    registration_key = f"{manifest.extension_id}.{local_name}"
    if not callable(handler):
        raise TypeError("Telegram event handler must be callable")
    if registration_key in TELEGRAM_SUBSCRIPTIONS and not replace:
        raise ValueError("Telegram event subscription is already registered")
    TELEGRAM_SUBSCRIPTIONS[registration_key] = TelegramSubscription(
        manifest.extension_id,
        local_name,
        event,
        handler,
    )
    _record("telegram_subscriptions", registration_key)
    return registration_key


async def dispatch_telegram_event(
    event_type: str,
    context: Mapping[str, Any],
    *,
    execution: ExecutionContext,
    bot: Any = None,
) -> list[dict[str, Any]]:
    event = str(event_type or "").strip().casefold()
    if event not in TELEGRAM_EVENT_TYPES:
        return []
    bounded_context = _json_mapping(context, "Telegram extension event context")
    registrations = [
        (key, registration)
        for key, registration in sorted(TELEGRAM_SUBSCRIPTIONS.items())
        if registration.event_type == event
    ]

    async def invoke(
        key: str,
        registration: TelegramSubscription,
    ) -> dict[str, Any]:
        try:
            from .runtime_context import extension_execution_context

            with extension_execution_context(
                execution,
                bot=bot,
                surface="telegram",
            ):
                value = registration.handler(deepcopy(bounded_context))
                if inspect.isawaitable(value):
                    value = await asyncio.wait_for(value, timeout=15.0)
            result = _normalize_handler_result(value)
            return {
                "registration": key,
                "extension_id": registration.extension_id,
                "ok": True,
                "result": result,
            }
        except Exception as exc:
            logger.warning(
                "Extension Telegram event failed safely: extension=%s event=%s error=%s",
                registration.extension_id,
                event,
                type(exc).__name__,
            )
            return {
                "registration": key,
                "extension_id": registration.extension_id,
                "ok": False,
                "error": type(exc).__name__,
            }

    if not registrations:
        return []
    return list(
        await asyncio.gather(
            *(invoke(key, registration) for key, registration in registrations)
        )
    )


def register_workflow_action(
    action_key: str,
    handler: Callable[[Mapping[str, Any]], Any],
    *,
    surface: str = "business",
    replace: bool = False,
) -> str:
    manifest = require_capability("workflows.actions")
    validate_handler_surface(manifest, surface)
    local = _local_key(action_key, "extension workflow action")
    if local not in manifest.workflow_actions:
        raise PermissionError("workflow action is not declared in the extension manifest")
    key = f"{manifest.extension_id}.{local}"
    if not callable(handler):
        raise TypeError("extension workflow action handler must be callable")
    if key in WORKFLOW_ACTIONS and not replace:
        raise ValueError("extension workflow action is already registered")
    WORKFLOW_ACTIONS[key] = ExtensionWorkflowAction(
        manifest.extension_id,
        local,
        handler,
        surface,
    )
    _record("workflow_actions", key)
    return key


async def execute_extension_workflow_action(
    extension_id: str,
    action_key: str,
    context: Mapping[str, Any],
) -> dict[str, Any]:
    ext_id = normalize_extension_id(extension_id)
    local = _local_key(action_key, "extension workflow action")
    registration = WORKFLOW_ACTIONS.get(f"{ext_id}.{local}")
    if registration is None:
        raise KeyError("extension workflow action is unavailable")
    from bot.application.ports import extension_delivery_scope
    from .runtime_context import current_execution, extension_execution_context

    scope = (
        extension_delivery_scope(current_execution(), surface="telegram")
        if registration.surface == "telegram"
        else extension_execution_context(current_execution(), surface="business")
    )
    with scope:
        value = registration.handler(_json_mapping(context, "extension workflow action context"))
        if inspect.isawaitable(value):
            value = await asyncio.wait_for(value, timeout=30.0)
    return _normalize_workflow_result(value)


def validate_handler_surface(manifest: ExtensionManifest, surface: str) -> None:
    if surface not in {"business", "telegram"}:
        raise ValueError("handler surface must be business or telegram")
    if surface == "telegram" and not manifest.capabilities.intersection({"telegram.read", "telegram.write", "telegram.input"}):
        raise PermissionError("Telegram handler surface requires a declared transport capability")


def register_admin_section(
    section_key: str,
    title: str,
    renderer: Callable[[Mapping[str, Any]], Any],
    *,
    description: str = "",
    actions: Mapping[str, Callable[[Mapping[str, Any]], Any]] | None = None,
    replace: bool = False,
) -> str:
    manifest = require_capability("admin.sections")
    local = _local_key(section_key, "extension admin section")
    if local not in manifest.admin_sections:
        raise PermissionError("admin section is not declared in the extension manifest")
    key = f"{manifest.extension_id}.{local}"
    if not callable(renderer):
        raise TypeError("extension admin section renderer must be callable")
    normalized_actions: dict[str, ExtensionAdminAction] = {}
    for action, callback in dict(actions or {}).items():
        action_key = _local_key(action, "extension admin action")
        if not callable(callback):
            raise TypeError("extension admin action must be callable")
        normalized_actions[action_key] = ExtensionAdminAction(
            manifest.extension_id,
            local,
            action_key,
            callback,
            "",
        )
    if key in ADMIN_SECTIONS and not replace:
        raise ValueError("extension admin section is already registered")
    ADMIN_SECTIONS[key] = ExtensionAdminSection(
        manifest.extension_id,
        local,
        _text(title, "extension admin section title", 160),
        _text(description, "extension admin section description", 500, required=False),
        renderer,
        normalized_actions,
    )
    _record("admin_sections", key)
    return key


def register_admin_action(
    section_key: str,
    action_key: str,
    handler: Callable[[Mapping[str, Any]], Any],
    *,
    confirmation: str = "",
    replace: bool = False,
) -> str:
    """Attach one bounded action to an extension-owned admin section."""
    manifest = require_capability("admin.sections")
    section = _admin_section(manifest.extension_id, section_key)
    local = _local_key(action_key, "extension admin action")
    if not callable(handler):
        raise TypeError("extension admin action must be callable")
    if local in section.actions and not replace:
        raise ValueError("extension admin action is already registered")
    action = ExtensionAdminAction(
        manifest.extension_id,
        section.section_key,
        local,
        handler,
        _text(
            confirmation,
            "extension admin action confirmation",
            500,
            required=False,
        ),
    )
    actions = dict(section.actions)
    actions[local] = action
    ADMIN_SECTIONS[f"{manifest.extension_id}.{section.section_key}"] = ExtensionAdminSection(
        section.extension_id,
        section.section_key,
        section.title,
        section.description,
        section.renderer,
        actions,
    )
    key = f"{manifest.extension_id}.{section.section_key}.{local}"
    _record("admin_actions", key)
    return key


def register_admin_collection(
    section_key: str,
    collection_key: str,
    title: str,
    provider: Callable[[Mapping[str, Any]], Any],
    *,
    detail_renderer: Callable[[Mapping[str, Any]], Any] | None = None,
    page_size: int = 10,
    searchable: bool = False,
    filters: Mapping[str, Sequence[str]] | None = None,
    select_action: str | None = None,
    replace: bool = False,
) -> str:
    """Register a paginated, searchable extension admin collection."""
    manifest = require_capability("admin.sections")
    section = _admin_section(manifest.extension_id, section_key)
    local = _local_key(collection_key, "extension admin collection")
    key = f"{manifest.extension_id}.{section.section_key}.{local}"
    if not callable(provider):
        raise TypeError("extension admin collection provider must be callable")
    if detail_renderer is not None and not callable(detail_renderer):
        raise TypeError("extension admin detail renderer must be callable")
    size = int(page_size)
    if not 1 <= size <= 25:
        raise ValueError("extension admin collection page size is invalid")
    if not isinstance(searchable, bool) or not isinstance(replace, bool):
        raise TypeError("extension admin collection flags must be booleans")
    normalized_filters = _normalize_admin_filters(filters)
    if select_action is not None and select_action not in section.actions:
        raise ValueError("collection selection action is not registered in its section")
    if key in ADMIN_COLLECTIONS and not replace:
        raise ValueError("extension admin collection is already registered")
    ADMIN_COLLECTIONS[key] = ExtensionAdminCollection(
        manifest.extension_id,
        section.section_key,
        local,
        _text(title, "extension admin collection title", 160),
        provider,
        detail_renderer,
        size,
        searchable,
        normalized_filters,
        select_action,
    )
    _record("admin_collections", key)
    return key


def register_admin_form(
    section_key: str,
    form_key: str,
    title: str,
    fields: Sequence[Mapping[str, Any]],
    submit_handler: Callable[[Mapping[str, Any]], Any],
    *,
    initial_provider: Callable[[Mapping[str, Any]], Any] | None = None,
    submit_label: str = "Save",
    replace: bool = False,
) -> str:
    """Register a bounded create/edit form rendered by the core admin UI."""
    manifest = require_capability("admin.sections")
    section = _admin_section(manifest.extension_id, section_key)
    local = _local_key(form_key, "extension admin form")
    key = f"{manifest.extension_id}.{section.section_key}.{local}"
    if not callable(submit_handler):
        raise TypeError("extension admin form submit handler must be callable")
    if initial_provider is not None and not callable(initial_provider):
        raise TypeError("extension admin form initial provider must be callable")
    if not isinstance(replace, bool):
        raise TypeError("extension admin form replace must be a boolean")
    normalized_fields = _normalize_admin_form_fields(fields)
    if key in ADMIN_FORMS and not replace:
        raise ValueError("extension admin form is already registered")
    ADMIN_FORMS[key] = ExtensionAdminForm(
        manifest.extension_id,
        section.section_key,
        local,
        _text(title, "extension admin form title", 160),
        normalized_fields,
        submit_handler,
        initial_provider,
        _text(submit_label, "extension admin form submit label", 64),
    )
    _record("admin_forms", key)
    return key


def list_admin_sections(extension_id: str | None = None) -> tuple[ExtensionAdminSection, ...]:
    ext_id = normalize_extension_id(extension_id) if extension_id is not None else None
    return tuple(
        registration
        for key, registration in sorted(ADMIN_SECTIONS.items())
        if ext_id is None or registration.extension_id == ext_id
    )


def list_admin_collections(
    extension_id: str | None = None,
    section_key: str | None = None,
) -> tuple[ExtensionAdminCollection, ...]:
    ext_id = normalize_extension_id(extension_id) if extension_id is not None else None
    section = (
        _local_key(section_key, "extension admin section")
        if section_key is not None
        else None
    )
    return tuple(
        registration
        for key, registration in sorted(ADMIN_COLLECTIONS.items())
        if (ext_id is None or registration.extension_id == ext_id)
        and (section is None or registration.section_key == section)
    )


def list_admin_forms(
    extension_id: str | None = None,
    section_key: str | None = None,
) -> tuple[ExtensionAdminForm, ...]:
    ext_id = normalize_extension_id(extension_id) if extension_id is not None else None
    section = (
        _local_key(section_key, "extension admin section")
        if section_key is not None
        else None
    )
    return tuple(
        registration
        for key, registration in sorted(ADMIN_FORMS.items())
        if (ext_id is None or registration.extension_id == ext_id)
        and (section is None or registration.section_key == section)
    )


def get_admin_collection(
    extension_id: str,
    section_key: str,
    collection_key: str,
) -> ExtensionAdminCollection:
    ext_id = normalize_extension_id(extension_id)
    section = _local_key(section_key, "extension admin section")
    local = _local_key(collection_key, "extension admin collection")
    registration = ADMIN_COLLECTIONS.get(f"{ext_id}.{section}.{local}")
    if registration is None:
        raise KeyError("extension admin collection is unavailable")
    return registration


def get_admin_form(
    extension_id: str,
    section_key: str,
    form_key: str,
) -> ExtensionAdminForm:
    ext_id = normalize_extension_id(extension_id)
    section = _local_key(section_key, "extension admin section")
    local = _local_key(form_key, "extension admin form")
    registration = ADMIN_FORMS.get(f"{ext_id}.{section}.{local}")
    if registration is None:
        raise KeyError("extension admin form is unavailable")
    return registration


async def render_admin_section(
    extension_id: str,
    section_key: str,
    context: Mapping[str, Any],
) -> dict[str, Any]:
    registration = _admin_section(extension_id, section_key)
    value = registration.renderer(_json_mapping(context, "extension admin context"))
    if inspect.isawaitable(value):
        value = await asyncio.wait_for(value, timeout=15.0)
    return _normalize_admin_result(value)


async def execute_admin_action(
    extension_id: str,
    section_key: str,
    action_key: str,
    context: Mapping[str, Any],
) -> dict[str, Any]:
    registration = _admin_section(extension_id, section_key)
    action = _local_key(action_key, "extension admin action")
    registered_action = registration.actions.get(action)
    if registered_action is None:
        raise KeyError("extension admin action is unavailable")
    value = registered_action.handler(
        _json_mapping(context, "extension admin action context")
    )
    if inspect.isawaitable(value):
        value = await asyncio.wait_for(value, timeout=30.0)
    return _normalize_admin_result(value)


async def query_admin_collection(
    extension_id: str,
    section_key: str,
    collection_key: str,
    context: Mapping[str, Any],
) -> dict[str, Any]:
    registration = get_admin_collection(extension_id, section_key, collection_key)
    normalized_context = _json_mapping(context, "extension admin collection context")
    value = registration.provider(normalized_context)
    if inspect.isawaitable(value):
        value = await asyncio.wait_for(value, timeout=20.0)
    return _normalize_admin_collection_result(value, registration.page_size)


async def render_admin_collection_detail(
    extension_id: str,
    section_key: str,
    collection_key: str,
    context: Mapping[str, Any],
) -> dict[str, Any]:
    registration = get_admin_collection(extension_id, section_key, collection_key)
    normalized_context = _json_mapping(context, "extension admin detail context")
    if registration.detail_renderer is None:
        item = normalized_context.get("item")
        if not isinstance(item, Mapping):
            raise TypeError("extension admin detail item is missing")
        return {
            "text": str(item.get("detail") or item.get("subtitle") or item.get("title") or "")[:3500],
            "buttons": [],
            "notice": "",
        }
    value = registration.detail_renderer(normalized_context)
    if inspect.isawaitable(value):
        value = await asyncio.wait_for(value, timeout=15.0)
    return _normalize_admin_result(value)


async def load_admin_form_initial(
    extension_id: str,
    section_key: str,
    form_key: str,
    context: Mapping[str, Any],
) -> dict[str, Any]:
    registration = get_admin_form(extension_id, section_key, form_key)
    normalized_context = _json_mapping(context, "extension admin form initial context")
    if registration.initial_provider is None:
        return {}
    value = registration.initial_provider(normalized_context)
    if inspect.isawaitable(value):
        value = await asyncio.wait_for(value, timeout=15.0)
    if value is None:
        return {}
    return _validate_admin_form_values(registration, value, partial=True)


async def submit_admin_form(
    extension_id: str,
    section_key: str,
    form_key: str,
    values: Mapping[str, Any],
    context: Mapping[str, Any],
) -> dict[str, Any]:
    registration = get_admin_form(extension_id, section_key, form_key)
    normalized_values = _validate_admin_form_values(registration, values)
    normalized_context = _json_mapping(context, "extension admin form context")
    payload = {**normalized_context, "values": normalized_values}
    value = registration.submit_handler(payload)
    if inspect.isawaitable(value):
        value = await asyncio.wait_for(value, timeout=30.0)
    return _normalize_admin_result(value)


def normalize_admin_form_value(
    extension_id: str,
    section_key: str,
    form_key: str,
    field_key: str,
    value: object,
) -> Any:
    registration = get_admin_form(extension_id, section_key, form_key)
    local = _local_key(field_key, "extension admin form field key")
    field = next(
        (item for item in registration.fields if item["key"] == local),
        None,
    )
    if field is None:
        raise KeyError("extension admin form field is unavailable")
    return _normalize_admin_form_value(field, value)


def register_http_routes(route_key: str, routes, *, replace: bool = False) -> str:
    """Register ordinary aiohttp RouteDefs under the extension namespace."""
    from aiohttp import web
    from web_api.protocol import HttpAccess

    manifest = require_capability("http.routes")
    local = _local_key(route_key, "extension HTTP router")
    if local not in manifest.http_routes:
        raise PermissionError("HTTP router is not declared in the extension manifest")
    key = f"{manifest.extension_id}.{local}"
    if key in HTTP_ROUTERS and not replace:
        raise ValueError("extension HTTP router is already registered")
    definitions = tuple(routes)
    if not definitions:
        raise ValueError("HTTP router must contain routes")
    # Let aiohttp check collisions, route names and parameter syntax atomically.
    router = web.UrlDispatcher()
    for existing_key, existing in HTTP_ROUTERS.items():
        if existing_key != key and existing.extension_id == manifest.extension_id:
            router.add_routes(existing.routes)
    for route in definitions:
        if not isinstance(route, web.RouteDef):
            raise TypeError("HTTP routers accept aiohttp RouteDefs")
        if not route.path.startswith("/") or route.path.startswith("//") or ".." in route.path.split("/"):
            raise ValueError("HTTP route must be a local absolute path")
        if not isinstance(getattr(route.handler, "__gimnast_http_access__", None), HttpAccess):
            raise ValueError("HTTP routes require explicit http_access")
    router.add_routes(definitions)
    HTTP_ROUTERS[key] = ExtensionHttpRouter(manifest.extension_id, local, definitions)
    _record("http_routes", key)
    return key


def register_collection_provider(
    collection_key: str,
    provider: Callable[[Mapping[str, Any]], Any],
    *,
    replace: bool = False,
) -> str:
    manifest = require_capability("ui.presentation")
    local = _local_key(collection_key, "extension collection provider")
    key = f"ext.{manifest.extension_id}.{local}"
    if not callable(provider):
        raise TypeError("extension collection provider must be callable")
    if key in COLLECTION_PROVIDERS and not replace:
        raise ValueError("extension collection provider is already registered")
    COLLECTION_PROVIDERS[key] = ExtensionCollectionProvider(
        manifest.extension_id,
        key,
        provider,
    )
    _record("collection_providers", key)
    return key


def register_payment_provider(
    provider_key: str,
    title: str,
    create_handler: Callable[[Mapping[str, Any]], Any],
    check_handler: Callable[[Mapping[str, Any]], Any],
    *,
    label: str | None = None,
    purposes: Sequence[str] = ("order_payment",),
    currencies: Sequence[str] = ("*",),
    auto_check_seconds: int | None = 120,
    replace: bool = False,
) -> str:
    """Register a bounded provider adapter; financial finality stays in Core."""
    manifest = require_capability("payments.providers")
    local = _local_key(provider_key, "extension payment provider")
    if local not in manifest.payment_providers:
        raise PermissionError("payment provider is not declared in the extension manifest")
    provider_id = f"ext.{manifest.extension_id}.{local}"
    if len(provider_id) > 128:
        raise ValueError("extension payment provider id is too long")
    normalized_title = _text(title, "payment provider title", maximum=120)
    normalized_label = _text(
        label or normalized_title, "payment provider label", maximum=64
    )
    normalized_purposes = frozenset(
        str(value or "").strip().casefold() for value in purposes
    )
    if not normalized_purposes or normalized_purposes - {
        "order_payment",
        "balance_topup",
    }:
        raise ValueError("extension payment provider purposes are invalid")
    normalized_currencies = frozenset(
        str(value or "").strip().upper() for value in currencies
    )
    if not normalized_currencies or any(
        value != "*" and not re.fullmatch(r"[A-Z0-9]{3,8}", value)
        for value in normalized_currencies
    ):
        raise ValueError("extension payment provider currencies are invalid")
    if not callable(create_handler) or not callable(check_handler):
        raise TypeError("extension payment provider handlers must be callable")
    interval = None if auto_check_seconds is None else int(auto_check_seconds)
    if interval is not None and not 30 <= interval <= 86_400:
        raise ValueError("extension payment provider auto-check interval is invalid")
    if provider_id in PAYMENT_PROVIDERS and not replace:
        raise ValueError("extension payment provider is already registered")
    PAYMENT_PROVIDERS[provider_id] = ExtensionPaymentProvider(
        manifest.extension_id,
        provider_id,
        local,
        normalized_title,
        normalized_label,
        normalized_purposes,
        normalized_currencies,
        interval,
        create_handler,
        check_handler,
    )
    _record("payment_providers", provider_id)
    return provider_id


def get_payment_provider_registration(
    provider_id: str,
) -> ExtensionPaymentProvider | None:
    return PAYMENT_PROVIDERS.get(str(provider_id or "").strip().casefold())


def list_payment_provider_registrations(
    extension_id: str | None = None,
) -> tuple[ExtensionPaymentProvider, ...]:
    ext_id = normalize_extension_id(extension_id) if extension_id is not None else None
    return tuple(
        registration
        for key, registration in sorted(PAYMENT_PROVIDERS.items())
        if ext_id is None or registration.extension_id == ext_id
    )


def register_health_check(handler: Callable[[], Any], *, replace: bool = False) -> None:
    ext_id = _current_extension()
    manifest = ACTIVE_MANIFESTS.get(ext_id)
    if manifest is None or manifest.healthcheck is None:
        raise PermissionError("healthcheck is not declared in the extension manifest")
    if not callable(handler):
        raise TypeError("extension healthcheck must be callable")
    if ext_id in HEALTH_CHECKS and not replace:
        raise ValueError("extension healthcheck is already registered")
    HEALTH_CHECKS[ext_id] = handler
    _record("health_checks", ext_id)


async def run_health_check(
    extension_id: str, *, allow_live_requests: bool = False,
) -> dict[str, Any]:
    from .http import candidate_http_policy

    ext_id = normalize_extension_id(extension_id)
    handler = HEALTH_CHECKS.get(ext_id)
    if handler is None:
        return {"status": "healthy", "detail": "no explicit healthcheck"}
    if not allow_live_requests:
        return {"status": "degraded", "checked": False, "detail": "healthcheck execution requires explicit live-check authorization"}
    try:
        with candidate_http_policy(allow_live_requests=allow_live_requests):
            value = handler()
            if inspect.isawaitable(value):
                value = await asyncio.wait_for(value, timeout=15.0)
        if value is None:
            value = {"status": "healthy"}
        result = _json_mapping(value, "extension healthcheck result")
        status = str(result.get("status") or "healthy").strip().casefold()
        if status not in {"healthy", "degraded", "failed"}:
            raise ValueError("extension healthcheck status is invalid")
        return {**result, "status": status}
    except Exception as exc:
        logger.warning(
            "Extension healthcheck failed safely: extension=%s error=%s",
            ext_id,
            type(exc).__name__,
        )
        return {"status": "failed", "detail": type(exc).__name__}


def remove_extension_registrations(extension_id: str) -> None:
    from .business import BUSINESS_ACTIONS, BUSINESS_POLICIES
    from .pricing import PRICE_CALCULATORS
    from bot.utils.interaction_inputs import INTERACTION_INPUT_HANDLERS

    ext_id = normalize_extension_id(extension_id)
    for key in list(INTERACTION_INPUT_HANDLERS):
        if key[:2] == ("extension", ext_id):
            INTERACTION_INPUT_HANDLERS.pop(key, None)
    for registry in (
        TELEGRAM_SUBSCRIPTIONS,
        WORKFLOW_ACTIONS,
        ADMIN_SECTIONS,
        ADMIN_COLLECTIONS,
        ADMIN_FORMS,
        HTTP_ROUTERS,
        COLLECTION_PROVIDERS,
        PAYMENT_PROVIDERS,
        BUSINESS_ACTIONS,
        BUSINESS_POLICIES,
        PRICE_CALCULATORS,
    ):
        for key, registration in list(registry.items()):
            if getattr(registration, "extension_id", None) == ext_id:
                registry.pop(key, None)
    HEALTH_CHECKS.pop(ext_id, None)
    for key in list(EVENT_HANDLER_SURFACES):
        if key.startswith(f"ext.{ext_id}."):
            EVENT_HANDLER_SURFACES.pop(key, None)
    ACTIVE_MANIFESTS.pop(ext_id, None)
    ACTIVE_SOURCES.pop(ext_id, None)


def snapshot_registry_state() -> dict[str, Any]:
    from .business import BUSINESS_ACTIONS, BUSINESS_POLICIES
    from .pricing import PRICE_CALCULATORS
    from bot.utils.interaction_inputs import INTERACTION_INPUT_HANDLERS

    return {
        "active_manifests": dict(ACTIVE_MANIFESTS),
        "active_sources": dict(ACTIVE_SOURCES),
        "interaction_inputs": dict(INTERACTION_INPUT_HANDLERS),
        "telegram_subscriptions": dict(TELEGRAM_SUBSCRIPTIONS),
        "workflow_actions": dict(WORKFLOW_ACTIONS),
        "event_handler_surfaces": dict(EVENT_HANDLER_SURFACES),
        "admin_sections": dict(ADMIN_SECTIONS),
        "admin_collections": dict(ADMIN_COLLECTIONS),
        "admin_forms": dict(ADMIN_FORMS),
        "http_routes": dict(HTTP_ROUTERS),
        "collection_providers": dict(COLLECTION_PROVIDERS),
        "payment_providers": dict(PAYMENT_PROVIDERS),
        "health_checks": dict(HEALTH_CHECKS),
        "business_actions": dict(BUSINESS_ACTIONS),
        "business_policies": dict(BUSINESS_POLICIES),
        "price_calculators": dict(PRICE_CALCULATORS),
    }


def restore_registry_state(snapshot: Mapping[str, Any]) -> None:
    from .business import BUSINESS_ACTIONS, BUSINESS_POLICIES
    from .pricing import PRICE_CALCULATORS
    from bot.utils.interaction_inputs import INTERACTION_INPUT_HANDLERS

    mappings = (
        (ACTIVE_MANIFESTS, "active_manifests"),
        (ACTIVE_SOURCES, "active_sources"),
        (INTERACTION_INPUT_HANDLERS, "interaction_inputs"),
        (TELEGRAM_SUBSCRIPTIONS, "telegram_subscriptions"),
        (WORKFLOW_ACTIONS, "workflow_actions"),
        (EVENT_HANDLER_SURFACES, "event_handler_surfaces"),
        (ADMIN_SECTIONS, "admin_sections"),
        (ADMIN_COLLECTIONS, "admin_collections"),
        (ADMIN_FORMS, "admin_forms"),
        (HTTP_ROUTERS, "http_routes"),
        (COLLECTION_PROVIDERS, "collection_providers"),
        (PAYMENT_PROVIDERS, "payment_providers"),
        (HEALTH_CHECKS, "health_checks"),
        (BUSINESS_ACTIONS, "business_actions"),
        (BUSINESS_POLICIES, "business_policies"),
        (PRICE_CALCULATORS, "price_calculators"),
    )
    for registry, key in mappings:
        registry.clear()
        registry.update(dict(snapshot.get(key) or {}))


def registry_diagnostics() -> dict[str, Any]:
    from .business import BUSINESS_ACTIONS, BUSINESS_POLICIES
    from .pricing import PRICE_CALCULATORS
    from bot.services.domain_events import CORE_EVENT_CONSUMERS, EVENT_REACTION_TYPES
    from bot.utils.interaction_inputs import INTERACTION_INPUT_HANDLERS

    return {
        "core_api_version": "2.0.0",
        "manifests": {
            ext_id: manifest.to_dict()
            for ext_id, manifest in sorted(ACTIVE_MANIFESTS.items())
        },
        "sources": {
            ext_id: {
                "kind": source.kind,
                "path": source.path.name,
                "fingerprint": source.fingerprint,
                "files": list(source.files),
            }
            for ext_id, source in sorted(ACTIVE_SOURCES.items())
        },
        "telegram_subscriptions": sorted(TELEGRAM_SUBSCRIPTIONS),
        "input_handlers": sorted(
            f"{owner}.{key}" for kind, owner, key in INTERACTION_INPUT_HANDLERS if kind == "extension"
        ),
        "workflow_actions": sorted(WORKFLOW_ACTIONS),
        "workflow_action_surfaces": {key: value.surface for key, value in sorted(WORKFLOW_ACTIONS.items())},
        "event_handler_surfaces": dict(sorted(EVENT_HANDLER_SURFACES.items())),
        "replaceable_event_reactions": {key: sorted(types) for key, types in EVENT_REACTION_TYPES.items()},
        "event_reaction_handlers": {key: item.reaction_key for key, item in sorted(CORE_EVENT_CONSUMERS.items())
                                    if item.reaction_key is not None},
        "admin_sections": sorted(ADMIN_SECTIONS),
        "admin_collections": sorted(ADMIN_COLLECTIONS),
        "admin_forms": sorted(ADMIN_FORMS),
        "http_routes": sorted(HTTP_ROUTERS),
        "collection_providers": sorted(COLLECTION_PROVIDERS),
        "payment_providers": sorted(PAYMENT_PROVIDERS),
        "health_checks": sorted(HEALTH_CHECKS),
        "business_actions": sorted(BUSINESS_ACTIONS),
        "business_policies": sorted(BUSINESS_POLICIES),
        "price_calculators": sorted(PRICE_CALCULATORS),
        "surfaces": {
            ext_id: {
                "business": sorted(cap for cap in manifest.capabilities if cap.startswith(("business.", "commerce.", "events.", "workflows.", "payments.", "marketing."))),
                "telegram_presentation": sorted(cap for cap in manifest.capabilities if cap.startswith(("telegram.", "ui.", "admin.")) or cap == "authorization.guards"),
                "jobs": sorted(manifest.jobs),
                "future_web": bool(manifest.business_actions or manifest.business_policies or "commerce.pricing" in manifest.capabilities),
            }
            for ext_id, manifest in sorted(ACTIVE_MANIFESTS.items())
        },
    }


def _admin_section(extension_id: str, section_key: str) -> ExtensionAdminSection:
    ext_id = normalize_extension_id(extension_id)
    local = _local_key(section_key, "extension admin section")
    registration = ADMIN_SECTIONS.get(f"{ext_id}.{local}")
    if registration is None:
        raise KeyError("extension admin section is unavailable")
    return registration


def _normalize_handler_result(value: object) -> dict[str, Any]:
    if value is None:
        return {}
    return _json_mapping(value, "extension handler result")


def _normalize_workflow_result(value: object) -> dict[str, Any]:
    result = _normalize_handler_result(value)
    allowed = {
        "status",
        "result",
        "context_patch",
        "subject_patch",
        "error_code",
        "error_detail",
        "retry_delay_seconds",
    }
    unknown = set(result) - allowed
    if unknown:
        raise ValueError(f"unsupported extension workflow result fields: {sorted(unknown)}")
    status = str(result.get("status") or "completed").strip().casefold()
    if status not in {"completed", "awaiting_external", "retryable_failed", "terminal_failed"}:
        raise ValueError("extension workflow result status is invalid")
    normalized = {"status": status}
    for field in ("result", "context_patch", "subject_patch"):
        normalized[field] = _json_mapping(result.get(field) or {}, field)
    if result.get("error_code") is not None:
        normalized["error_code"] = str(result["error_code"])[:128]
    if result.get("error_detail") is not None:
        normalized["error_detail"] = str(result["error_detail"])[:512]
    delay = int(result.get("retry_delay_seconds") or 0)
    if not 0 <= delay <= 86_400:
        raise ValueError("extension workflow retry delay is invalid")
    normalized["retry_delay_seconds"] = delay
    return normalized


def _normalize_admin_result(value: object) -> dict[str, Any]:
    result = _normalize_handler_result(value)
    allowed = {"text", "buttons", "notice"}
    unknown = set(result) - allowed
    if unknown:
        raise ValueError(f"unsupported extension admin result fields: {sorted(unknown)}")
    text = _text(result.get("text") or "", "extension admin text", 3500, required=False)
    notice = _text(result.get("notice") or "", "extension admin notice", 500, required=False)
    buttons_value = result.get("buttons") or []
    if isinstance(buttons_value, (str, bytes)) or not isinstance(buttons_value, Sequence):
        raise TypeError("extension admin buttons must be a list")
    buttons: list[dict[str, str]] = []
    for item in buttons_value:
        if not isinstance(item, Mapping):
            raise TypeError("extension admin button must be an object")
        unknown_button = set(item) - {"label", "action"}
        if unknown_button:
            raise ValueError("unsupported extension admin button fields")
        label = _text(item.get("label"), "extension admin button label", 64)
        action = _local_key(item.get("action"), "extension admin button action")
        buttons.append({"label": label, "action": action})
    return {"text": text, "buttons": buttons, "notice": notice}


def _normalize_admin_collection_result(value: object, page_size: int) -> dict[str, Any]:
    if isinstance(value, Mapping):
        unknown = set(value) - {"items", "total"}
        if unknown:
            raise ValueError("unsupported extension admin collection result fields")
        items_value = value.get("items") or []
        total_value = value.get("total")
    else:
        items_value = value
        total_value = None
    if isinstance(items_value, (str, bytes)) or not isinstance(items_value, Sequence):
        raise TypeError("extension admin collection items must be a list")
    if len(items_value) > page_size:
        raise ValueError("extension admin collection returned too many items")
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in items_value:
        if not isinstance(raw, Mapping):
            raise TypeError("extension admin collection item must be an object")
        unknown = set(raw) - {"id", "title", "subtitle", "detail", "values"}
        if unknown:
            raise ValueError("unsupported extension admin collection item fields")
        item_id = _text(raw.get("id"), "extension admin collection item id", 128)
        if item_id in seen:
            raise ValueError("extension admin collection item ids must be unique")
        seen.add(item_id)
        values = raw.get("values") or {}
        items.append(
            {
                "id": item_id,
                "title": _text(raw.get("title"), "extension admin collection item title", 160),
                "subtitle": _text(
                    raw.get("subtitle") or "",
                    "extension admin collection item subtitle",
                    500,
                    required=False,
                ),
                "detail": _text(
                    raw.get("detail") or "",
                    "extension admin collection item detail",
                    3500,
                    required=False,
                ),
                "values": _json_mapping(values, "extension admin collection item values"),
            }
        )
    total = len(items) if total_value is None else total_value
    if isinstance(total, bool) or not isinstance(total, int) or not len(items) <= total <= 2_147_483_647:
        raise ValueError("extension admin collection total is invalid")
    normalized_result = _json_mapping(
        {"items": items, "total": total},
        "extension admin collection result",
    )
    return normalized_result


def _normalize_admin_filters(
    value: Mapping[str, Sequence[str]] | None,
) -> dict[str, tuple[str, ...]]:
    if value is None:
        return {}
    if not isinstance(value, Mapping) or len(value) > 8:
        raise TypeError("extension admin collection filters must be a bounded object")
    result: dict[str, tuple[str, ...]] = {}
    total_choices = 0
    for key, choices in value.items():
        normalized_key = _local_key(key, "extension admin collection filter")
        if isinstance(choices, (str, bytes)) or not isinstance(choices, Sequence):
            raise TypeError("extension admin collection filter choices must be a list")
        normalized_choices = tuple(
            dict.fromkeys(
                _text(
                    item,
                    "extension admin collection filter choice",
                    64,
                )
                for item in choices
            )
        )
        if not normalized_choices or len(normalized_choices) > 10:
            raise ValueError("extension admin collection filter choices are invalid")
        total_choices += len(normalized_choices)
        result[normalized_key] = normalized_choices
    if total_choices > 32:
        raise ValueError("extension admin collection has too many filter choices")
    return result


def _normalize_admin_form_fields(
    fields: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, Any], ...]:
    if isinstance(fields, (str, bytes)) or not isinstance(fields, Sequence):
        raise TypeError("extension admin form fields must be a list")
    if not 1 <= len(fields) <= 20:
        raise ValueError("extension admin form field count is invalid")
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in fields:
        if not isinstance(raw, Mapping):
            raise TypeError("extension admin form field must be an object")
        unknown = set(raw) - {
            "key",
            "label",
            "type",
            "required",
            "description",
            "default",
            "choices",
        }
        if unknown:
            raise ValueError("unsupported extension admin form field fields")
        key = _local_key(raw.get("key"), "extension admin form field key")
        if key in seen:
            raise ValueError("extension admin form field keys must be unique")
        seen.add(key)
        field_type = str(raw.get("type") or "text").strip().casefold()
        if field_type not in {"text", "textarea", "integer", "number", "bool", "choice"}:
            raise ValueError("extension admin form field type is invalid")
        choices: tuple[dict[str, Any], ...] = ()
        if field_type == "choice":
            raw_choices = raw.get("choices") or []
            if isinstance(raw_choices, (str, bytes)) or not isinstance(raw_choices, Sequence):
                raise TypeError("extension admin form choices must be a list")
            if not 1 <= len(raw_choices) <= 20:
                raise ValueError("extension admin form choices are invalid")
            normalized_choices: list[dict[str, Any]] = []
            for raw_choice in raw_choices:
                if not isinstance(raw_choice, Mapping) or set(raw_choice) != {"value", "label"}:
                    raise TypeError("extension admin form choice must contain value and label")
                choice_value = raw_choice["value"]
                if choice_value is not None and not isinstance(choice_value, (str, int, float, bool)):
                    raise TypeError("extension admin form choice value must be scalar")
                normalized_choices.append(
                    {
                        "value": choice_value,
                        "label": _text(
                            raw_choice["label"],
                            "extension admin form choice label",
                            64,
                        ),
                    }
                )
            choices = tuple(normalized_choices)
        elif raw.get("choices") is not None and raw.get("choices") != ():
            raise ValueError("only choice fields may declare choices")
        required = raw.get("required", False)
        if not isinstance(required, bool):
            raise TypeError("extension admin form required must be a boolean")
        normalized = {
            "key": key,
            "label": _text(raw.get("label"), "extension admin form field label", 160),
            "type": field_type,
            "required": required,
            "description": _text(
                raw.get("description") or "",
                "extension admin form field description",
                500,
                required=False,
            ),
            "choices": choices,
        }
        if "default" in raw:
            normalized["default"] = _normalize_admin_form_value(normalized, raw["default"])
        result.append(normalized)
    return tuple(result)


def _validate_admin_form_values(
    registration: ExtensionAdminForm,
    values: object,
    *,
    partial: bool = False,
) -> dict[str, Any]:
    if not isinstance(values, Mapping):
        raise TypeError("extension admin form values must be an object")
    fields = {str(item["key"]): item for item in registration.fields}
    unknown = set(values) - set(fields)
    if unknown:
        raise ValueError("extension admin form contains unknown values")
    result: dict[str, Any] = {}
    for key, field in fields.items():
        if key in values:
            result[key] = _normalize_admin_form_value(field, values[key])
        elif not partial and "default" in field:
            result[key] = field["default"]
        elif not partial and field["required"]:
            raise ValueError(f"extension admin form field {key} is required")
        elif not partial:
            result[key] = None
    _json_mapping(result, "extension admin form values")
    return result


def _normalize_admin_form_value(field: Mapping[str, Any], value: object) -> Any:
    field_type = str(field["type"])
    if value is None or value == "":
        if field.get("required"):
            raise ValueError(f"extension admin form field {field['key']} is required")
        return None
    if field_type in {"text", "textarea"}:
        if not isinstance(value, str):
            raise TypeError("extension admin form text value must be a string")
        maximum = 4000 if field_type == "textarea" else 1000
        if len(value) > maximum:
            raise ValueError("extension admin form text value exceeds its bounded size")
        return value
    if field_type == "integer":
        if isinstance(value, bool):
            raise TypeError("extension admin form integer value is invalid")
        if isinstance(value, float) and not value.is_integer():
            raise TypeError("extension admin form integer value is invalid")
        try:
            normalized_integer = int(value)
        except (TypeError, ValueError) as exc:
            raise TypeError("extension admin form integer value is invalid") from exc
        if str(value).strip() not in {str(normalized_integer), f"+{normalized_integer}"}:
            raise TypeError("extension admin form integer value is invalid")
        return normalized_integer
    if field_type == "number":
        if isinstance(value, bool):
            raise TypeError("extension admin form number value is invalid")
        try:
            normalized_number = float(value)
        except (TypeError, ValueError) as exc:
            raise TypeError("extension admin form number value is invalid") from exc
        if not -1e308 <= normalized_number <= 1e308:
            raise ValueError("extension admin form number value is invalid")
        return normalized_number
    if field_type == "bool":
        if not isinstance(value, bool):
            raise TypeError("extension admin form bool value must be a boolean")
        return value
    allowed = [item["value"] for item in field.get("choices") or ()]
    if value not in allowed:
        raise ValueError("extension admin form choice value is invalid")
    return value


def _json_mapping(value: object, field: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise TypeError(f"{field} must be an object")
    try:
        encoded = json.dumps(
            dict(value),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be JSON-compatible") from exc
    if len(encoded.encode("utf-8")) > 131_072:
        raise ValueError(f"{field} exceeds its bounded size")
    decoded = json.loads(encoded)
    if not isinstance(decoded, dict):
        raise TypeError(f"{field} must be an object")
    return decoded


def _local_key(value: object, field: str) -> str:
    normalized = str(value or "").strip().casefold()
    if not _LOCAL_KEY_RE.fullmatch(normalized):
        raise ValueError(f"{field} is invalid")
    return normalized


def _text(
    value: object,
    field: str,
    maximum: int,
    *,
    required: bool = True,
) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{field} must be a string")
    normalized = value.strip()
    if required and not normalized:
        raise ValueError(f"{field} is required")
    if len(normalized) > maximum:
        raise ValueError(f"{field} exceeds its bounded size")
    return normalized


def _current_extension() -> str:
    from .registration import require_current_extension

    return require_current_extension()


def _record(kind: str, name: str) -> None:
    from .registration import record_registration

    record_registration(kind, name)


__all__ = [
    "ACTIVE_MANIFESTS",
    "ACTIVE_SOURCES",
    "ADMIN_COLLECTIONS",
    "ADMIN_FORMS",
    "ADMIN_SECTIONS",
    "COLLECTION_PROVIDERS",
    "PAYMENT_PROVIDERS",
    "HEALTH_CHECKS",
    "TELEGRAM_SUBSCRIPTIONS",
    "HTTP_ROUTERS",
    "WORKFLOW_ACTIONS",
    "activate_extension_source",
    "dispatch_telegram_event",
    "execute_admin_action",
    "execute_extension_workflow_action",
    "get_active_manifest",
    "get_active_source",
    "get_admin_collection",
    "get_admin_form",
    "get_payment_provider_registration",
    "list_admin_collections",
    "list_admin_forms",
    "list_admin_sections",
    "list_payment_provider_registrations",
    "load_admin_form_initial",
    "normalize_admin_form_value",
    "query_admin_collection",
    "register_admin_action",
    "register_admin_collection",
    "register_admin_form",
    "register_admin_section",
    "register_collection_provider",
    "register_payment_provider",
    "register_health_check",
    "register_telegram_subscription",
    "register_http_routes",
    "register_workflow_action",
    "registry_diagnostics",
    "remove_extension_registrations",
    "render_admin_collection_detail",
    "render_admin_section",
    "require_capability",
    "restore_registry_state",
    "run_health_check",
    "snapshot_registry_state",
    "submit_admin_form",
]
