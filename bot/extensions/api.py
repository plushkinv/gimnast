"""Stable bounded public API exposed to local extensions."""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from bot.services.domain_events import (
    EventConsumerResult,
    register_extension_event_consumer,
)
from bot.worker.registry import register_extension_job_handler
from database.requests import (
    get_extension_storage,
)

from .registry import (
    register_admin_action as _register_admin_action,
    register_admin_collection as _register_admin_collection,
    register_admin_form as _register_admin_form,
    register_admin_section as _register_admin_section,
    register_collection_provider as _register_collection_provider,
    register_payment_provider as _register_payment_provider,
    register_health_check as _register_health_check,
    register_telegram_subscription as _register_telegram_subscription,
    register_http_routes as _register_http_routes,
    register_workflow_action as _register_workflow_action,
    require_capability,
)


from .business import get_business_api
from .jobs import declared_local
from bot.application.context import ExecutionContext
from .runtime_context import extension_execution_context, require_execution

@dataclass(frozen=True)
class ExtensionJobContext:
    """Safe worker context exposed without the raw bot or persistence record."""

    job_id: str
    job_type: str
    payload: Mapping[str, Any]
    attempt: int
    max_attempts: int
    correlation_id: str
    execution: ExecutionContext
    _runtime: Any = field(repr=False, compare=False)

    async def progress(self, percent: int, message: str | None = None) -> None:
        await self._runtime.progress(percent, message)

    async def heartbeat(self) -> None:
        await self._runtime.heartbeat()

    async def raise_if_cancelled(self) -> None:
        await self._runtime.raise_if_cancelled()


def register_input_handler(
    name: str, handler: Callable[[Mapping[str, Any]], Any], *, replace: bool = False,
) -> str:
    """Register a one-value prompt callback under this extension's namespace."""
    manifest = require_capability("telegram.input")
    from bot.utils.extension_callbacks import normalize_extension_action_name
    from bot.utils.interaction_inputs import register_interaction_input_handler

    local = normalize_extension_action_name(name)
    register_interaction_input_handler(
        owner_type="extension", owner_id=manifest.extension_id, interaction_key=local,
        handler=_bind(handler, surface="telegram"), replace=replace,
    )
    registration = f"{manifest.extension_id}.{local}"
    _record("input_handlers", registration)
    return registration


def register_telegram_event_handler(
    event_type: str,
    handler: Callable[[Mapping[str, Any]], Any],
    *,
    name: str | None = None,
    replace: bool = False,
) -> str:
    return _register_telegram_subscription(
        event_type,
        _bind(handler, surface="telegram"),
        name=name,
        replace=replace,
    )


def register_event_handler(
    name: str,
    event_types: Sequence[str],
    handler: Callable[[Mapping[str, Any]], Any],
    *,
    surface: str = "business",
    replace: bool = False,
    reaction: str | None = None,
) -> str:
    manifest = require_capability("events.replace" if reaction is not None else "events.subscribe")
    from .registry import EVENT_HANDLER_SURFACES, validate_handler_surface

    validate_handler_surface(manifest, surface)
    if isinstance(event_types, (str, bytes)) or not isinstance(event_types, Sequence):
        raise TypeError("extension event types must be a list")
    normalized = tuple(str(item or "").strip().casefold() for item in event_types)
    if reaction is not None:
        if reaction not in manifest.event_reactions:
            raise PermissionError("core reaction is not declared in the manifest")
        if reaction == "order.fulfillment" and surface != "business":
            raise ValueError("fulfillment selection is a business decision; put effects in the selected workflow")
    else:
        allowed = set(manifest.event_subscriptions)
        if not normalized or any(item not in allowed and "*" not in allowed for item in normalized):
            raise PermissionError("event subscription is not declared in the manifest")
    bound = _bind(handler, surface=surface)

    async def adapter(context: Any) -> EventConsumerResult:
        envelope = context.envelope
        payload = {
            "event_id": envelope.event_id,
            "event_type": envelope.event_type,
            "contract_version": envelope.contract_version,
            "occurred_at": envelope.occurred_at,
            "source_type": envelope.source_type,
            "actor": dict(envelope.actor),
            "chat": dict(envelope.chat),
            "subject": dict(envelope.subject),
            "payload": dict(envelope.payload),
            "correlation_id": envelope.correlation_id,
            "idempotency_key": envelope.idempotency_key,
            "delivery": {
                "delivery_id": context.delivery_id,
                "consumer_key": context.consumer_key,
                "attempt": context.attempt,
                "origin": context.origin,
            },
            "reaction": reaction,
        }
        if reaction == "form.completed.notification":
            payload["recipient_user_id"] = int(context.consumer_key.removeprefix("core.form_notifications."))
        from bot.application.ports import extension_delivery_scope

        if reaction == "order.fulfillment":
            scope = extension_execution_context(context.execution, surface="policy")
        elif surface == "telegram":
            scope = extension_delivery_scope(context.execution, surface="telegram")
        else:
            scope = extension_execution_context(context.execution, surface="business")
        with scope:
            value = bound(payload)
            if inspect.isawaitable(value):
                value = await asyncio.wait_for(value, timeout=30.0)
        if reaction == "order.fulfillment":
            if not isinstance(value, Mapping) or set(value) != {"workflow_key"}:
                raise ValueError("fulfillment reaction must select one workflow_key")
            from bot.services.workflow_definitions import normalize_workflow_key

            return EventConsumerResult(workflow_key=normalize_workflow_key(value["workflow_key"]))
        if value is None:
            return EventConsumerResult()
        if not isinstance(value, Mapping):
            raise TypeError("extension event handler must return an object or None")
        status = str(value.get("status") or "delivered").strip().casefold()
        if status not in {"delivered", "skipped"}:
            raise ValueError("extension event handler status is invalid")
        return EventConsumerResult(status=status)

    registration = register_extension_event_consumer(
        manifest.extension_id,
        name,
        normalized,
        _bind(adapter, surface=surface),
        replace=replace,
        reaction_key=reaction,
    )
    _record("event_handlers", registration)
    EVENT_HANDLER_SURFACES[registration] = surface
    return registration


def register_job_event_handler(
    name: str,
    handler: Callable[[Mapping[str, Any]], Any],
    *,
    include_completed: bool = True,
    include_failed: bool = True,
    surface: str = "business",
    replace: bool = False,
) -> str:
    """Register a convenience subscription for durable job outcomes."""
    event_types: list[str] = []
    if include_completed:
        event_types.append("job.completed")
    if include_failed:
        event_types.append("job.failed")
    if not event_types:
        raise ValueError("at least one job outcome must be selected")
    return register_event_handler(
        name,
        event_types,
        handler,
        surface=surface,
        replace=replace,
    )


def emit_extension_event(
    event_type: str,
    payload: Mapping[str, Any] | None = None,
    *,
    subject: Mapping[str, Any] | None = None,
    idempotency_key: str,
    correlation_id: str | None = None,
) -> dict[str, Any]:
    return get_business_api().publish_event(
        event_type,
        payload,
        subject=subject,
        idempotency_key=idempotency_key,
        correlation_id=correlation_id,
    )


def register_workflow_action(
    action_key: str,
    handler: Callable[[Mapping[str, Any]], Any],
    *,
    surface: str = "business",
    replace: bool = False,
) -> str:
    return _register_workflow_action(
        action_key,
        _bind(handler, surface=surface),
        surface=surface,
        replace=replace,
    )


def register_job_handler(
    job_name: str,
    handler: Callable[[Any], Any],
    *,
    payload_validator: Callable[[Mapping[str, Any]], Mapping[str, Any]] | None = None,
    payload_version: int = 1,
    replay_safe: bool,
    default_timeout_seconds: int = 300,
    default_max_attempts: int = 3,
    concurrency_limit: int = 1,
    replace: bool = False,
) -> str:
    manifest = require_capability("jobs")
    local = declared_local(job_name, manifest.jobs, "extension job")
    user_handler = handler
    user_validator = payload_validator or _default_payload_validator
    if not callable(user_handler) or not callable(user_validator):
        raise TypeError("extension job handler and payload validator must be callable")
    if inspect.iscoroutinefunction(user_validator):
        raise TypeError("extension job payload validator must be synchronous")

    def validate_envelope(value: Mapping[str, Any]) -> Mapping[str, Any]:
        envelope = _normalize_job_payload_envelope(value)
        normalized = user_validator(envelope["payload"])
        if inspect.isawaitable(normalized):
            close = getattr(normalized, "close", None)
            if callable(close):
                close()
            raise TypeError("extension job payload validator must be synchronous")
        if not isinstance(normalized, Mapping):
            raise TypeError("extension job payload validator must return an object")
        return {
            "contract_version": 1,
            "payload": dict(normalized),
            "execution": dict(envelope["execution"]),
        }

    async def execute(context: Any) -> Mapping[str, Any]:
        envelope = _normalize_job_payload_envelope(context.payload)
        public_context = ExtensionJobContext(
            job_id=str(context.job["job_id"]),
            job_type=str(context.job["job_type"]),
            payload=dict(envelope["payload"]),
            attempt=int(context.job.get("attempts") or 0),
            max_attempts=int(context.job.get("max_attempts") or 1),
            correlation_id=str(context.job["correlation_id"]),
            execution=ExecutionContext.from_record(envelope["execution"]),
            _runtime=context,
        )
        from bot.application.ports import extension_delivery_scope

        with extension_delivery_scope(public_context.execution, surface="worker"):
            value = user_handler(public_context)
            if inspect.isawaitable(value):
                value = await value
        if value is None:
            return {}
        if not isinstance(value, Mapping):
            raise TypeError("extension job handler must return an object or None")
        return dict(value)

    definition = register_extension_job_handler(
        manifest.extension_id,
        local,
        _bind(execute, surface="worker"),
        payload_validator=_bind(validate_envelope, surface="policy"),
        payload_version=payload_version,
        replay_safe=replay_safe,
        default_timeout_seconds=default_timeout_seconds,
        default_max_attempts=default_max_attempts,
        concurrency_limit=concurrency_limit,
        replace=replace,
    )
    _record("jobs", definition.job_type)
    return definition.job_type


def enqueue_extension_job(
    job_name: str,
    payload: Mapping[str, Any] | None = None,
    *,
    idempotency_key: str,
    correlation_id: str | None = None,
    priority: int = 0,
    timeout_seconds: int | None = None,
    max_attempts: int | None = None,
    resource_id: int | None = None,
    message_id: int | None = None,
) -> dict[str, Any]:
    return get_business_api().enqueue_job(
        job_name,
        payload,
        idempotency_key=idempotency_key,
        correlation_id=correlation_id,
        priority=priority,
        timeout_seconds=timeout_seconds,
        max_attempts=max_attempts,
        resource_id=resource_id,
        message_id=message_id,
    )


async def resume_workflow(
    run_id: str,
    *,
    idempotency_key: str,
    step_key: str | None = None,
    result: Mapping[str, Any] | None = None,
    context_patch: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    return await get_business_api().resume_workflow(
        run_id,
        idempotency_key=idempotency_key,
        step_key=step_key,
        result=result,
        context_patch=context_patch,
    )


def register_admin_section(
    section_key: str,
    title: str,
    renderer: Callable[[Mapping[str, Any]], Any],
    *,
    description: str = "",
    actions: Mapping[str, Callable[[Mapping[str, Any]], Any]] | None = None,
    replace: bool = False,
) -> str:
    bound_actions = {
        key: _bind(callback) for key, callback in dict(actions or {}).items()
    }
    return _register_admin_section(
        section_key,
        title,
        _bind(renderer, surface="presentation"),
        description=description,
        actions=bound_actions,
        replace=replace,
    )


def register_admin_action(
    section_key: str,
    action_key: str,
    handler: Callable[[Mapping[str, Any]], Any],
    *,
    confirmation: str = "",
    surface: str = "business",
    replace: bool = False,
) -> str:
    from .registry import validate_handler_surface

    validate_handler_surface(require_capability("admin.sections"), surface)
    return _register_admin_action(
        section_key,
        action_key,
        _bind(handler, surface=surface),
        confirmation=confirmation,
        replace=replace,
    )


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
    return _register_admin_collection(
        section_key,
        collection_key,
        title,
        _bind(provider, surface="presentation"),
        detail_renderer=_bind(detail_renderer, surface="presentation") if detail_renderer is not None else None,
        page_size=page_size,
        searchable=searchable,
        filters=filters,
        select_action=select_action,
        replace=replace,
    )


def register_admin_selector(
    section_key: str, collection_key: str, title: str, on_select: Callable,
    *, kind: str, scope: str = "accessible", page_size: int = 10, replace: bool = False,
) -> str:
    """Reuse collection search/pagination and actions for a current entity choice."""
    from .presentation import SelectionUnavailable, get_presentation_api

    if kind not in {"user", "chat", "channel"} or scope not in {"owned", "accessible"}:
        raise ValueError("invalid selector source")
    if kind == "user" and scope != "accessible":
        raise ValueError("user selection requires accessible scope")
    require_capability("ui.presentation")
    if not callable(on_select):
        raise TypeError("selector handler must be callable")
    action_key = f"{collection_key}.select"

    def provider(context):
        return get_presentation_api().selection_items(
            kind, scope=scope, search=context.get("search", ""),
            offset=context.get("offset", 0), limit=context.get("limit", page_size),
        )

    async def select(context):
        selected_id = int(context["item_id"])
        # A rendered button is not proof of current existence or authority.
        current = get_presentation_api().selection_items(kind, scope=scope, selected_id=selected_id)
        if not current["items"]:
            raise SelectionUnavailable("selected entity is unavailable; refresh the collection")
        value = on_select({**context, "selected_id": selected_id, "item": current["items"][0]})
        return await value if inspect.isawaitable(value) else value

    register_admin_action(section_key, action_key, select, replace=replace)
    return register_admin_collection(
        section_key, collection_key, title, provider, page_size=page_size,
        searchable=True, select_action=action_key, replace=replace,
    )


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
    return _register_admin_form(
        section_key,
        form_key,
        title,
        fields,
        _bind(submit_handler),
        initial_provider=(
            _bind(initial_provider, surface="presentation") if initial_provider is not None else None
        ),
        submit_label=submit_label,
        replace=replace,
    )


def register_http_routes(route_key: str, routes, *, replace: bool = False) -> str:
    return _register_http_routes(route_key, routes, replace=replace)


def register_collection_provider(
    collection_key: str,
    provider: Callable[[Mapping[str, Any]], Any],
    *,
    replace: bool = False,
) -> str:
    if inspect.iscoroutinefunction(provider):
        raise TypeError("presentation collection providers must be synchronous")
    bound = _bind(provider, surface="presentation")
    key = _register_collection_provider(
        collection_key,
        bound,
        replace=replace,
    )
    from bot.utils.action_registry import SYSTEM_COLLECTIONS

    def resolve(context: dict[str, Any]) -> list[dict[str, Any]]:
        value = bound(context)
        if not isinstance(value, list):
            raise TypeError("extension collection provider must return a list")
        return value

    SYSTEM_COLLECTIONS[key] = resolve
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
    return _register_payment_provider(
        provider_key,
        title,
        _bind(create_handler),
        _bind(check_handler),
        label=label,
        purposes=purposes,
        currencies=currencies,
        auto_check_seconds=auto_check_seconds,
        replace=replace,
    )


def register_audience_predicate(
    predicate_key: str,
    handler: Callable[[Mapping[str, Any]], Any],
    *,
    replace: bool = False,
) -> str:
    """Register a closed, synchronous audience predicate."""
    extension_id = _current_extension()
    require_capability("marketing.audience", extension_id=extension_id)
    from bot.services.marketing_extensions import register_audience_predicate as register

    key = register(
        extension_id,
        predicate_key,
        _bind(handler),
        replace=replace,
    )
    _record("audience_predicates", key)
    return key


def register_referral_reward_policy(
    policy_key: str,
    handler: Callable[[Mapping[str, Any]], Any],
    *,
    replace: bool = False,
) -> str:
    """Register an idempotency-keyed bounded referral reward policy."""
    extension_id = _current_extension()
    require_capability("marketing.referrals", extension_id=extension_id)
    from bot.services.marketing_extensions import register_referral_reward_policy as register

    key = register(
        extension_id,
        policy_key,
        _bind(handler),
        replace=replace,
    )
    _record("referral_reward_policies", key)
    return key


def get_extension_repository(extension_id: str | None = None) -> Any:
    """Return the caller's namespaced repository; foreign namespaces are rejected."""
    current = _current_extension()
    requested = current if extension_id is None else str(extension_id)
    if requested.strip().casefold() != current:
        raise PermissionError("extensions cannot access a foreign repository")
    require_capability("storage", extension_id=current)
    return get_extension_storage(current)


def register_health_check(
    handler: Callable[[], Any], *, replace: bool = False
) -> None:
    _register_health_check(_bind(handler), replace=replace)


def _default_payload_validator(value: Mapping[str, Any]) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise TypeError("extension job payload must be an object")
    return dict(value)


def _normalize_job_payload_envelope(value: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise TypeError("extension job payload envelope must be an object")
    if set(value) != {"contract_version", "payload", "execution"} or value.get("contract_version") != 1:
        raise ValueError("extension job payload envelope is invalid")
    if not isinstance(value["payload"], Mapping) or not isinstance(value["execution"], Mapping):
        raise TypeError("extension job payload envelope is invalid")
    execution = ExecutionContext.from_record(value["execution"])
    return {"contract_version": 1, "payload": dict(value["payload"]), "execution": execution.to_record()}


def _current_extension() -> str:
    from .registration import require_current_extension

    return require_current_extension()


def _bind(handler: Callable[..., Any], *, surface: str = "business") -> Callable[..., Any]:
    from .runtime_context import ensure_mutation_allowed

    ensure_mutation_allowed("register_extension_handler")
    if not callable(handler):
        raise TypeError("extension handler must be callable")
    from .runtime_context import bind_extension_callable

    return bind_extension_callable(handler, surface=surface)


def _record(kind: str, name: str) -> None:
    from .registration import record_registration

    record_registration(kind, name)


__all__ = [
    "ExtensionJobContext",
    "emit_extension_event",
    "enqueue_extension_job",
    "get_business_api",
    "get_extension_repository",
    "register_admin_action",
    "register_admin_collection",
    "register_admin_selector",
    "register_admin_form",
    "register_admin_section",
    "register_collection_provider",
    "register_audience_predicate",
    "register_payment_provider",
    "register_referral_reward_policy",
    "register_event_handler",
    "register_health_check",
    "register_input_handler",
    "register_job_event_handler",
    "register_job_handler",
    "register_telegram_event_handler",
    "register_http_routes",
    "register_workflow_action",
    "resume_workflow",
]
