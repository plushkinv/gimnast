"""Composition-owned outbound ports; application code never imports an adapter."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Iterator, Protocol


class DeliveryError(RuntimeError):
    def __init__(self, code: str, *, retryable: bool, retry_after: int = 0):
        super().__init__(code)
        self.code = code
        self.retryable = retryable
        self.retry_after = max(int(retry_after), 0)


class PresentationPort(Protocol):
    async def manage_resource(self, operation: str, *, execution: Any, reference: str | None = None, resource_id: int | None = None) -> Any: ...
    async def own_membership(self, resource_id: int, *, execution: Any) -> Any: ...
    async def deliver_interaction_prompt(self, session_id: str, *, execution: Any) -> Any: ...
    async def execute_workflow_presentation(self, context: Any) -> Any: ...
    async def deliver_event(self, context: Any) -> Any: ...
    async def deliver_coupon(self, coupon: Any, *, execution: Any) -> Any: ...
    async def send_extension_user(self, extension_id: str, user_id: int, *, idempotency_key: str, content: Any) -> Any: ...
    def extension_scope(self, execution: Any, *, surface: str) -> Any: ...
    def validate_broadcast_delivery(self, content: Any, *, execution: Any) -> None: ...
    def dispatch_broadcast(self, launch: Any, *, execution: Any) -> None: ...


_PRESENTATION: ContextVar[PresentationPort | None] = ContextVar(
    "application_presentation", default=None
)


def current_presentation() -> PresentationPort | None:
    """Expose the composition-bound port to trusted adapter integration only."""
    return _PRESENTATION.get()


@contextmanager
def presentation_scope(port: PresentationPort | None) -> Iterator[None]:
    """Bind delivery at the request/worker composition root, including no delivery."""
    token = _PRESENTATION.set(port)
    try:
        yield
    finally:
        _PRESENTATION.reset(token)


async def present_workflow(context: Any, *, optional: bool = False) -> Any:
    port = _PRESENTATION.get()
    if port is None:
        if optional:
            return None
        raise DeliveryError("presentation_unavailable", retryable=True)
    return await port.execute_workflow_presentation(context)


async def deliver_event(context: Any) -> Any:
    port = _PRESENTATION.get()
    if port is None:
        raise DeliveryError("notification_delivery_unavailable", retryable=True)
    return await port.deliver_event(context)


async def deliver_coupon(coupon: Any, *, execution: Any) -> Any:
    port = _PRESENTATION.get()
    if port is None:
        raise DeliveryError("notification_delivery_unavailable", retryable=False)
    return await port.deliver_coupon(coupon, execution=execution)


@contextmanager
def extension_delivery_scope(execution: Any, *, surface: str) -> Iterator[None]:
    from bot.extensions.runtime_context import extension_execution_context

    port = _PRESENTATION.get()
    scope = (
        port.extension_scope(execution, surface=surface)
        if port is not None
        else extension_execution_context(execution, surface=surface)
    )
    with scope:
        yield


async def send_extension_user(extension_id: str, user_id: int, *, idempotency_key: str, content: Any) -> Any:
    port = _PRESENTATION.get()
    if port is None:
        raise DeliveryError("notification_delivery_unavailable", retryable=True)
    return await port.send_extension_user(extension_id, user_id, idempotency_key=idempotency_key, content=content)
