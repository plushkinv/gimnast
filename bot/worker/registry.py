"""Closed stage-6 registry for durable job handlers."""

from __future__ import annotations

import inspect
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any


_JOB_TYPE_RE = re.compile(r"^[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_.-]{0,62})+$")
_OWNER_ID_RE = re.compile(r"^[a-z][a-z0-9_.-]{0,127}$")

JobHandler = Callable[[Any], Any]
PayloadValidator = Callable[[Mapping[str, Any]], Mapping[str, Any]]


@dataclass(frozen=True)
class JobHandlerDefinition:
    job_type: str
    owner_type: str
    owner_id: str
    payload_version: int
    handler: JobHandler
    payload_validator: PayloadValidator
    replay_safe: bool
    default_timeout_seconds: int
    default_max_attempts: int
    concurrency_limit: int


JOB_HANDLERS: dict[str, JobHandlerDefinition] = {}
_CORE_INITIALIZED = False


def normalize_job_type(value: object) -> str:
    normalized = str(value or "").strip().casefold()
    if len(normalized) > 128 or not _JOB_TYPE_RE.fullmatch(normalized):
        raise ValueError("invalid background job type")
    return normalized


def _identity(value: object, field: str) -> str:
    normalized = str(value or "").strip().casefold()
    if not _OWNER_ID_RE.fullmatch(normalized):
        raise ValueError(f"invalid {field}")
    return normalized


def register_core_job_handler(
    job_type: object,
    handler: JobHandler,
    *,
    payload_validator: PayloadValidator,
    owner_id: object = "core.worker",
    payload_version: int = 1,
    replay_safe: bool,
    default_timeout_seconds: int = 300,
    default_max_attempts: int = 3,
    concurrency_limit: int = 4,
    replace: bool = False,
) -> JobHandlerDefinition:
    """Register code-owned work; this is not the public extension API."""
    normalized_type = normalize_job_type(job_type)
    if not normalized_type.startswith("core."):
        raise ValueError("core job types must use the core namespace")
    if not callable(handler) or not callable(payload_validator):
        raise TypeError("job handler and payload validator must be callable")
    if not inspect.iscoroutinefunction(handler):
        raise TypeError("core job handlers must be async functions")
    version = int(payload_version)
    timeout = int(default_timeout_seconds)
    attempts = int(default_max_attempts)
    concurrency = int(concurrency_limit)
    if not 1 <= version <= 1000:
        raise ValueError("invalid job payload version")
    if not 1 <= timeout <= 86400:
        raise ValueError("invalid job timeout")
    if not 1 <= attempts <= 20:
        raise ValueError("invalid job attempt limit")
    if not 1 <= concurrency <= 32:
        raise ValueError("invalid job concurrency limit")
    definition = JobHandlerDefinition(
        job_type=normalized_type,
        owner_type="core",
        owner_id=_identity(owner_id, "job owner"),
        payload_version=version,
        handler=handler,
        payload_validator=payload_validator,
        replay_safe=bool(replay_safe),
        default_timeout_seconds=timeout,
        default_max_attempts=attempts,
        concurrency_limit=concurrency,
    )
    if normalized_type in JOB_HANDLERS and not replace:
        raise ValueError(f"background job handler already registered: {normalized_type}")
    JOB_HANDLERS[normalized_type] = definition
    return definition


def register_extension_job_handler(
    extension_id: object,
    job_name: object,
    handler: JobHandler,
    *,
    payload_validator: PayloadValidator,
    payload_version: int = 1,
    replay_safe: bool,
    default_timeout_seconds: int = 300,
    default_max_attempts: int = 3,
    concurrency_limit: int = 1,
    replace: bool = False,
) -> JobHandlerDefinition:
    """Register a manifest-authorized extension job for the shared worker."""
    from database.db_extensions import normalize_extension_id

    ext_id = normalize_extension_id(str(extension_id or ""))
    local = _identity(job_name, "extension job name")
    job_type = normalize_job_type(f"ext.{ext_id}.{local}")
    if not callable(handler) or not callable(payload_validator):
        raise TypeError("job handler and payload validator must be callable")
    if not inspect.iscoroutinefunction(handler):
        raise TypeError("extension job handlers must be async functions")
    if not isinstance(replay_safe, bool) or not isinstance(replace, bool):
        raise TypeError("extension job flags must be booleans")
    version = int(payload_version)
    timeout = int(default_timeout_seconds)
    attempts = int(default_max_attempts)
    concurrency = int(concurrency_limit)
    if not 1 <= version <= 1000:
        raise ValueError("invalid job payload version")
    if not 1 <= timeout <= 86400:
        raise ValueError("invalid job timeout")
    if not 1 <= attempts <= 20:
        raise ValueError("invalid job attempt limit")
    if not 1 <= concurrency <= 32:
        raise ValueError("invalid job concurrency limit")
    definition = JobHandlerDefinition(
        job_type=job_type,
        owner_type="extension",
        owner_id=ext_id,
        payload_version=version,
        handler=handler,
        payload_validator=payload_validator,
        replay_safe=replay_safe,
        default_timeout_seconds=timeout,
        default_max_attempts=attempts,
        concurrency_limit=concurrency,
    )
    if job_type in JOB_HANDLERS and not replace:
        raise ValueError(f"background job handler already registered: {job_type}")
    JOB_HANDLERS[job_type] = definition
    return definition


def remove_extension_job_handlers(extension_id: object) -> None:
    from database.db_extensions import normalize_extension_id

    ext_id = normalize_extension_id(str(extension_id or ""))
    for job_type, definition in list(JOB_HANDLERS.items()):
        if definition.owner_type == "extension" and definition.owner_id == ext_id:
            JOB_HANDLERS.pop(job_type, None)


def initialize_core_job_handlers() -> None:
    global _CORE_INITIALIZED
    if _CORE_INITIALIZED:
        return
    from bot.worker.core_jobs import register_core_jobs

    register_core_jobs()
    _CORE_INITIALIZED = True


def get_job_handler_definition(job_type: object) -> JobHandlerDefinition | None:
    initialize_core_job_handlers()
    return JOB_HANDLERS.get(normalize_job_type(job_type))


def list_job_handler_definitions() -> tuple[JobHandlerDefinition, ...]:
    initialize_core_job_handlers()
    return tuple(JOB_HANDLERS[key] for key in sorted(JOB_HANDLERS))


__all__ = [
    "JOB_HANDLERS",
    "JobHandlerDefinition",
    "get_job_handler_definition",
    "initialize_core_job_handlers",
    "list_job_handler_definitions",
    "normalize_job_type",
    "register_core_job_handler",
    "register_extension_job_handler",
    "remove_extension_job_handlers",
]
