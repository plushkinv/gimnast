"""Core-owned extension invocation context, independent of every transport."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
import inspect
from typing import Any, Callable, Iterator

from bot.application.context import ExecutionContext


CURRENT_EXTENSION: ContextVar[str | None] = ContextVar("extension_id", default=None)
_EXECUTION: ContextVar[ExecutionContext | None] = ContextVar("extension_execution", default=None)
_SURFACE: ContextVar[str | None] = ContextVar("extension_surface", default=None)
_BOT: ContextVar[Any] = ContextVar("extension_delivery_bot", default=None)
READ_ONLY_SURFACES = frozenset({"presentation", "policy"})


def current_execution() -> ExecutionContext | None:
    return _EXECUTION.get()


def require_execution() -> ExecutionContext:
    execution = current_execution()
    if execution is None:
        raise PermissionError("extension operation requires a trusted execution context")
    return execution


def current_surface() -> str | None:
    return _SURFACE.get()


def current_bot() -> Any:
    return _BOT.get()


def ensure_extension_owner(extension_id: str) -> None:
    """Keep cached handles bound to their owner while allowing core callers."""
    current = CURRENT_EXTENSION.get()
    if current is not None and current != extension_id:
        raise PermissionError("extension handle belongs to a different invocation")


def ensure_mutation_allowed(operation: str) -> None:
    """Check at call time, including facades captured before a render or policy."""
    if current_surface() in READ_ONLY_SURFACES:
        raise PermissionError(f"{operation} is unavailable during read-only extension execution")


def ensure_telegram_allowed() -> None:
    if current_surface() in {"business", "policy", "presentation"}:
        raise PermissionError("Telegram effects belong to an adapter invocation")


@contextmanager
def extension_execution_context(
    execution: ExecutionContext | None,
    *,
    bot: Any = None,
    surface: str = "business",
) -> Iterator[None]:
    """Bind adapter-established authority; None deliberately clears inherited state."""
    if execution is not None and not isinstance(execution, ExecutionContext):
        raise TypeError("execution must be a trusted ExecutionContext")
    if surface not in {"business", "telegram", "worker", "presentation", "policy"}:
        raise ValueError("unsupported extension invocation surface")
    execution_token = _EXECUTION.set(execution)
    bot_token = _BOT.set(bot)
    surface_token = _SURFACE.set(surface)
    try:
        yield
    finally:
        _SURFACE.reset(surface_token)
        _BOT.reset(bot_token)
        _EXECUTION.reset(execution_token)


@contextmanager
def extension_invocation(extension_id: str, surface: str | None = None) -> Iterator[None]:
    """Bind registered ownership without deriving authority from callback arguments."""
    extension_token = CURRENT_EXTENSION.set(extension_id)
    # A nested business call must never turn a presentation/policy into a writer.
    inherited_surface = current_surface()
    effective_surface = inherited_surface if inherited_surface in READ_ONLY_SURFACES else surface
    surface_token = _SURFACE.set(effective_surface or inherited_surface)
    try:
        yield
    finally:
        _SURFACE.reset(surface_token)
        CURRENT_EXTENSION.reset(extension_token)


def bind_extension_callable(func: Callable, *, surface: str | None = None) -> Callable:
    """Bind ownership and surface; only the dispatcher supplies execution authority."""
    extension_id = CURRENT_EXTENSION.get()
    if extension_id is None:
        return func

    if inspect.iscoroutinefunction(func):
        @wraps(func)
        async def async_wrapper(*args, **kwargs):
            with extension_invocation(extension_id, surface):
                return await func(*args, **kwargs)
        return async_wrapper

    @wraps(func)
    def wrapper(*args, **kwargs):
        with extension_invocation(extension_id, surface):
            result = func(*args, **kwargs)
        if inspect.isawaitable(result):
            async def awaited():
                with extension_invocation(extension_id, surface):
                    return await result
            return awaited()
        return result
    return wrapper
