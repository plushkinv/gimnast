"""
Yadreno Admin satellite protocol client.

The service takes care of the full request cycle:
process → poll → tool_result → final, as well as local execution of tool_call.
"""
from __future__ import annotations
from localization.yadreno_admin import agent_text

import asyncio
import json
import logging
import math
import os
import re
import signal
import shutil
import sqlite3
import uuid
from urllib.parse import urlsplit, urlunsplit
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable, Literal, Optional

import aiohttp

from bot.services.yadreno_admin_file_edits import edit_files
from bot.services import yadreno_admin_images as hub_images
from bot.services import yadreno_admin_image_tools as image_tools
from database import db_yadreno_images as image_receipts
from bot.services.customizer_uploads import (
    CustomizerUpload as YadrenoAdminUpload, attachment_sources, open_upload, UploadLimitError,
)

from bot.services.yadreno_admin_core_guard import (
    CoreGuardError,
    finalize_core_guard,
    finalize_core_guards_for_request,
    interrupted_tool_result,
    run_with_core_guard,
    run_with_individual_core_tracking,
    wait_for_tool_completion,
)
from bot.services.yadreno_admin_page_binding import (
    YaaPageBindingContextError,
    build_bound_yaa_runtime_context,
    get_yaa_page_binding,
    serialize_yaa_binding, restore_yaa_binding,
)
from bot.services.yadreno_admin_customization_tools import (
    CUSTOMIZATION_TOOL_NAMES,
    execute_customization_tool,
)
from bot.services.installation_inspection import _execute_installation_inspection_tool
from bot.services.yadreno_admin_hub_contract import (
    KNOWLEDGE_VERSION, YADRENO_ADMIN_BROADCAST_TOPIC_ID, YADRENO_ADMIN_CUSTOMIZATION_TOPIC_ID,
    YADRENO_ADMIN_WEB_TOPIC_ID, YADRENO_ADMIN_YAA_TOPIC_ID,
)
from bot.version import BOT_COMMIT, BOT_RELEASE
from config import RETRY_CONFIG
from database.requests import (
    clear_yadreno_admin_active_request_id,
    clear_yadreno_admin_last_request_id,
    clear_yadreno_admin_tool_call_started,
    clear_yadreno_admin_tool_runtime,
    get_yadreno_admin_active_request_id,
    get_yadreno_admin_api_key,
    get_yadreno_admin_application_id,
    bind_yadreno_admin_request,
    get_yadreno_admin_installation_key_id,
    get_yadreno_admin_request_author,
    get_yadreno_admin_request_context,
    set_yadreno_admin_request_context,
    get_yadreno_admin_last_request_id,
    get_yadreno_admin_server_ip,
    is_yadreno_admin_core_changes_enabled,
    list_yadreno_admin_active_requests,
    list_yadreno_admin_tool_runtime,
    mark_yadreno_admin_tool_call_started,
    set_yadreno_admin_active_request_id,
    set_yadreno_admin_last_request_id,
    set_yadreno_admin_server_ip,
    set_yadreno_admin_tool_runtime,
)

logger = logging.getLogger(__name__)

HUB_URL = "https://admin.yadreno.ru"
HUB_BACKUP_URL = "https://admin-en.yadreno.ru"
_preferred_hub: str | None = None
PROJECT_ROOT = Path(__file__).resolve().parents[2]
TMP_DIR = PROJECT_ROOT / "tmp"
UPLOAD_TMP_DIR = TMP_DIR / "yadreno_uploads"
YADRENO_ADMIN_CUSTOMIZATION_SKILL_ID = "gimnast_customization"
YADRENO_ADMIN_BROADCAST_SKILL_ID = "gimnast_broadcast"
YADRENO_ADMIN_SATELLITE_TYPE = "gimnast"
PROGRESS_EVENTS_CAPABILITY = "progress_events"
BROADCAST_EDITOR_CAPABILITY = "broadcast_editor_v1"
RICH_MESSAGES_CAPABILITY = "rich_messages_v1"
RUNTIME_CONTEXT_CAPABILITY = "runtime_context_v1"
KNOWLEDGE_VERSION_CAPABILITY = "knowledge_version_v1"
FILE_EDITS_CAPABILITY = "file_edits_v1"
SECRET_INPUTS_CAPABILITY = "secret_inputs_v1"
CUSTOMIZATION_TOOLS_CAPABILITY = "customization_tools_v3"
YADRENO_ADMIN_TELEGRAM_HTML_TASK_FORMAT = "telegram_html"
SATELLITE_PROTOCOL_VERSION = "v1"
SATELLITE_CAPABILITIES: tuple[str, ...] = (
    PROGRESS_EVENTS_CAPABILITY,
    RICH_MESSAGES_CAPABILITY,
    KNOWLEDGE_VERSION_CAPABILITY,
)
_YADRENO_ADMIN_API_KEY_RE = re.compile(
    r"[A-Za-z0-9\-._~+/]+=*",
    flags=re.ASCII,
)
_SECRET_ENV_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*", flags=re.ASCII)
PUBLIC_IP_URLS = (
    "https://api.ipify.org",
    "https://ifconfig.me/ip",
)

_server_ip_cache: Optional[str] = None
_dangerous_shell_patterns: tuple[tuple[str, str], ...] = (
    (
        r"(^|[;&|]\s*)(sudo\s+)?rm\s+([^\n;&|]*\s)?-(?=[^\s\n;&|]*r)(?=[^\s\n;&|]*f)[^\s\n;&|]*\s+(?:-[^\s\n;&|]+\s+)*(--\s+)?(/|\*/|/\*|~|\$HOME)(\s|$)",
        "опасное рекурсивное удаление",
    ),
    (
        r"\bmkfs(\.[a-z0-9_-]+)?\b",
        "форматирование файловой системы",
    ),
    (
        r"\bdd\b[^\n;&|]*\bof\s*=\s*/dev/",
        "прямая запись dd в /dev",
    ),
    (
        r":\s*\(\s*\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;?\s*:",
        "fork bomb",
    ),
    (
        r"\b(chmod|chown|chgrp)\b[^\n;&|]*\s-[^\n;&|]*R[^\n;&|]*(\s/|\s/\*)",
        "рекурсивная смена прав/владельца от корня",
    ),
    (
        r"\b(curl|wget)\b[^\n]*(\|\s*(sudo\s+)?(ba)?sh\b)",
        "pipe curl/wget в shell",
    ),
)
_guard_integrity_shell_patterns: tuple[tuple[str, str], ...] = (
    (
        r"(^|[;&|]\s*)(?:sudo\s+)?git\s+"
        r"(?:add|commit|checkout|switch|restore|reset|clean|pull|fetch|merge|rebase|"
        r"cherry-pick|revert|apply|am|stash|worktree|update-index|read-tree|write-tree|"
        r"commit-tree|update-ref|symbolic-ref|gc|prune)\b",
        "mutating Git command",
    ),
    (
        r"(^|[;&|]\s*)(?:sudo\s+)?git\s+(?:branch|tag|remote|config)\b[^\n;&|]*"
        r"(?:\s-[dDmMcf]\b|\b(?:add|delete|remove|rename|set-url|unset|replace-all)\b)",
        "mutating Git metadata command",
    ),
    (r"\b(?:GIT_DIR|GIT_WORK_TREE|GIT_INDEX_FILE)\s*=", "Git control environment override"),
    (
        r"(?:\brm\b|\bmv\b|\bcp\b|\btouch\b|\bmkdir\b|\bchmod\b|\bchown\b|"
        r"\btee\b|>|>>)\s*[^\n;&|]*\.git(?:[/\\]|\b)",
        "direct .git mutation",
    ),
)
_individual_integrity_shell_patterns: tuple[tuple[str, str], ...] = (
    (
        r"(^|[;&|]\s*)(?:sudo\s+)?git\s+"
        r"(?:checkout|switch|restore|reset|clean|pull|fetch|merge|rebase|"
        r"cherry-pick|revert|apply|am|stash|worktree|update-index|read-tree|"
        r"write-tree|commit-tree|update-ref|symbolic-ref|gc|prune)\b",
        "destructive Git operation would invalidate the individual checkpoint",
    ),
    (r"\b(?:GIT_DIR|GIT_WORK_TREE|GIT_INDEX_FILE)\s*=", "Git control environment override"),
    (
        r"(?:\brm\b|\bmv\b|\bcp\b|\btouch\b|\bmkdir\b|\bchmod\b|\bchown\b|"
        r"\btee\b|>|>>)\s*[^\n;&|]*\.git(?:[/\\]|\b)",
        "direct .git mutation",
    ),
)

_SELF_RESTART_RE = re.compile(
    r"^\s*(?:sudo\s+)?(?:"
    r"systemctl\s+(?:restart|try-restart)\s+gimnast(?:\.service)?"
    r"|service\s+gimnast\s+restart"
    r")\s*$",
    flags=re.IGNORECASE,
)


def is_yadreno_admin_customization_topic(topic_id: int) -> bool:
    """Return True for Yadreno Admin lanes that use the customization skill."""
    return int(topic_id) in {
        YADRENO_ADMIN_YAA_TOPIC_ID,
        YADRENO_ADMIN_CUSTOMIZATION_TOPIC_ID,
        YADRENO_ADMIN_WEB_TOPIC_ID,
    }


def yadreno_admin_message_storage_format(
    topic_id: int,
) -> Literal["html", "plain"]:
    """Return the Telegram message representation sent to the Hub."""
    return "html" if is_yadreno_admin_customization_topic(topic_id) else "plain"


def yadreno_admin_task_format_for_topic(topic_id: int) -> str | None:
    """Return runtime metadata for the current user message, when required."""
    if yadreno_admin_message_storage_format(topic_id) == "html":
        return YADRENO_ADMIN_TELEGRAM_HTML_TASK_FORMAT
    return None


def is_yadreno_admin_broadcast_topic(topic_id: int) -> bool:
    """Return True only for the structured broadcast editor lane."""
    return int(topic_id) == YADRENO_ADMIN_BROADCAST_TOPIC_ID


def _capabilities_for_skill(
    skill_id: str,
    *,
    runtime_context_supported: bool = False,
    customization_tools_supported: bool = False,
    file_edits_supported: bool = False,
    secret_inputs_supported: bool = False,
    image_files_supported: bool = False,
) -> list[str]:
    """Confirm common inputs independently of skill-specific tool grants."""
    capabilities = list(SATELLITE_CAPABILITIES)
    if image_files_supported:
        capabilities.append(hub_images.CAPABILITY)
    if secret_inputs_supported:
        capabilities.append(SECRET_INPUTS_CAPABILITY)
    if skill_id == YADRENO_ADMIN_BROADCAST_SKILL_ID:
        capabilities.append(BROADCAST_EDITOR_CAPABILITY)
    else:
        if file_edits_supported:
            capabilities.append(FILE_EDITS_CAPABILITY)
        if runtime_context_supported:
            capabilities.append(RUNTIME_CONTEXT_CAPABILITY)
            if (
                skill_id == YADRENO_ADMIN_CUSTOMIZATION_SKILL_ID
                and customization_tools_supported
                and CUSTOMIZATION_TOOL_NAMES
                == {
                    'satellite_customization_inspect',
                    'satellite_customization_apply',
                    'satellite_customization_replace',
                }
            ):
                capabilities.append(CUSTOMIZATION_TOOLS_CAPABILITY)
    return capabilities


def yadreno_admin_skill_id_for_topic(
    topic_id: int,
    requested_skill_id: Optional[str] = None,
) -> str:
    """Resolve the skill id sent to the hub for a local Yadreno Admin lane."""
    if is_yadreno_admin_broadcast_topic(topic_id):
        skill = YADRENO_ADMIN_BROADCAST_SKILL_ID
    elif is_yadreno_admin_customization_topic(topic_id):
        skill = YADRENO_ADMIN_CUSTOMIZATION_SKILL_ID
    else:
        raise YadrenoAdminError("unsupported assistant topic", kind="protocol")
    if requested_skill_id and requested_skill_id != skill:
        raise YadrenoAdminError("assistant topic requires its registered skill", kind="protocol")
    return skill


def _core_policy_for_skill(skill_id: str) -> Optional[bool]:
    """Return the core-change policy payload for customization skill calls."""
    if skill_id != YADRENO_ADMIN_CUSTOMIZATION_SKILL_ID:
        return None
    return is_yadreno_admin_core_changes_enabled()


def build_agent_env_context() -> dict[str, Any]:
    """Return compact environment context for the remote agent prompt."""
    try:
        from database.migrations import LATEST_VERSION, get_current_version

        db_version: int | None = get_current_version()
        latest_db_version = LATEST_VERSION
    except Exception as e:
        logger.warning("Не удалось собрать версию БД для Yadreno Admin context: %s", e)
        from database.migrations import LATEST_VERSION

        db_version = None
        latest_db_version = LATEST_VERSION

    try:
        from bot.utils.custom_extensions import is_custom_extensions_enabled

        custom_extensions_loader_enabled = is_custom_extensions_enabled()
    except Exception as e:
        logger.warning("Не удалось собрать статус custom extensions для Yadreno Admin context: %s", e)
        custom_extensions_loader_enabled = False

    return {
        "db_version": db_version,
        "latest_db_version": latest_db_version,
        "custom_extensions_loader_enabled": bool(custom_extensions_loader_enabled),
    }


def build_agent_runtime_context(
    extra_context: Optional[dict[str, Any]] = None,
    *,
    task_format: str | None = None,
) -> dict[str, Any]:
    """Build request-scoped structured runtime data."""
    from database.requests import get_language_inventory
    context: dict[str, Any] = {
        "localization": {**get_language_inventory(), 'project_catalogs': 'ui_project/locales/*.json',
                         'project_translation_helper': 'ui_project/i18n.ts',
                         'editing_policy': 'Edit one actual locale unless the administrator requests more translations.'},
        "bot_release": BOT_RELEASE,
        "bot_commit": BOT_COMMIT,
        "environment": build_agent_env_context(),
    }
    if task_format is not None:
        context["task_format"] = task_format
    if extra_context:
        for key, value in extra_context.items():
            if key not in context and key != "task_format":
                context[key] = value
    return context


def _runtime_context_factory_for_turn(
    telegram_id: int,
    topic_id: int,
    extra_context: Optional[dict[str, Any]],
    *,
    saved_context: dict[str, Any] | None = None,
) -> Callable[[], dict[str, Any]]:
    """Return a builder that prefers the active pinned /yaa page snapshot."""
    task_format = yadreno_admin_task_format_for_topic(topic_id)
    web_context = None
    if is_yadreno_admin_customization_topic(topic_id):
        from web_tools.customization import context_for_topic
        web_context = (saved_context or {}).get("web") or (extra_context or {}).get("web_binding") or context_for_topic(
            topic_id, target=(extra_context or {}).get("web_target") if topic_id == 1004 else None)
    web_input = (saved_context or {}).get("web_input") or (extra_context or {}).get("web_input")
    public_web_context = {key: value for key, value in web_context.items() if key != 'dialog_id'} if web_context else web_context
    binding = (restore_yaa_binding(saved_context["yaa_binding"]) if saved_context and saved_context.get("yaa_binding")
               else get_yaa_page_binding(telegram_id, topic_id))
    if topic_id == YADRENO_ADMIN_YAA_TOPIC_ID and binding is not None:
        def build_bound() -> dict[str, Any]:
            context = build_bound_yaa_runtime_context(telegram_id, topic_id, binding=binding)
            if context is None:
                raise YaaPageBindingContextError(
                    "The active /yaa binding disappeared during the request"
                )
            result = build_agent_runtime_context(
                context,
                task_format=task_format,
            )
            result["web_project"] = public_web_context
            return result

        build_bound.recovery_context = {"yaa_binding": serialize_yaa_binding(binding), "web": web_context}
        return build_bound

    def build_unbound() -> dict[str, Any]:
        if is_yadreno_admin_customization_topic(topic_id):
            result = build_agent_runtime_context(task_format=task_format)
            result["web_project"] = public_web_context
        else:
            result = build_agent_runtime_context(
                extra_context,
                task_format=task_format,
            )
        return result

    if web_context is not None:
        build_unbound.recovery_context = {"web": web_context}
        if web_input:
            build_unbound.recovery_context["web_input"] = web_input
    return build_unbound


def _build_runtime_context_or_error(
    factory: Callable[[], dict[str, Any]],
) -> dict[str, Any]:
    """Build a complete new-turn snapshot or expose a local retryable error."""
    try:
        return factory()
    except YaaPageBindingContextError as exc:
        raise YadrenoAdminError(
            f"Failed to build active /yaa page context: {exc}",
            kind="runtime_context",
        ) from exc


def normalize_yadreno_admin_api_key(api_key: str) -> str:
    """Return a normalized HTTP-safe Bearer token without exposing its value."""
    if not isinstance(api_key, str):
        raise ValueError("invalid api_key format")

    normalized = api_key.strip()
    if not normalized:
        raise ValueError("invalid api_key format")
    if any(
        char.isspace() or ord(char) < 0x20 or ord(char) == 0x7F
        for char in normalized
    ):
        raise ValueError("invalid api_key format")
    if _YADRENO_ADMIN_API_KEY_RE.fullmatch(normalized) is None:
        raise ValueError("invalid api_key format")
    return normalized


def _hub_headers(api_key: str) -> dict[str, str]:
    """Build authentication and version headers for every hub request."""
    try:
        normalized_api_key = normalize_yadreno_admin_api_key(api_key)
    except ValueError:
        logger.warning(
            "Yadreno Admin request rejected locally: invalid api_key format"
        )
        raise YadrenoAdminError(
            "Yadreno Admin request rejected locally: invalid api_key format",
            kind="configuration",
        ) from None
    return {
        "Authorization": f"Bearer {normalized_api_key}",
        "X-Yadreno-Satellite-Protocol-Version": SATELLITE_PROTOCOL_VERSION,
    }


class YadrenoAdminError(RuntimeError):
    """Classified failure of a Yadreno Admin request."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        user_message: str | None = None,
        details: dict[str, int] | None = None,
        kind: Literal[
            "transport",
            "authentication",
            "configuration",
            "hub_rejection",
            "maintenance",
            "service_unavailable",
            "protocol",
            "local",
            "runtime_context", "broadcast_contract", "customization_contract",
            "upload_limit", "upload_missing", "upload_failed", "upload_empty",
            "outcome_unknown",
        ] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.user_message = user_message
        self.details = dict(details or {})
        if kind is None:
            if status_code in {401, 403}:
                kind = "authentication"
            elif status_code in {400, 422}:
                kind = "protocol"
            elif user_message is not None:
                kind = "local"
            else:
                kind = "transport"
        self.kind = kind


class DangerousShellCommandError(ValueError):
    """The command was rejected by the local deny-list."""


@dataclass
class YadrenoAdminFinal:
    """Agent's final response."""

    content: str
    viewer_url: Optional[str] = None
    request_id: Optional[int] = None
    rich_markdown: Optional[str] = None
    attachments: tuple[hub_images.ImageAttachment, ...] = ()
    image_request: hub_images.ImageRequest | None = None
    attachment_errors: int = 0


@dataclass
class YadrenoAdminProgressEvent:
    """Intermediate user event from the hub."""

    event: str
    content: str
    slot: str = ""


@dataclass
class YadrenoAdminLatest:
    """Latest non-destructive snapshot of the request."""

    request_id: int
    event: str = ""
    final: Optional[YadrenoAdminFinal] = None
    progress: Optional[YadrenoAdminProgressEvent] = None
    resume_allowed: bool = True
    hub_status: str = ""


@dataclass
class YadrenoAdminNewChatResult:
    """Result of a new chat request on the hub."""

    status: str
    response_text: str = ""
    closed_session_id: Optional[int] = None


@dataclass
class YadrenoAdminHubStatus:
    """Request/lane status according to hub /status."""

    status: str
    response_text: str = ""
    request_id: Optional[int] = None
    retry_after_sec: Optional[float] = None
    local_tool_running: bool = False
    local_tool_call_id: Optional[str] = None
    resume_allowed: bool = False


@dataclass
class YadrenoAdminCancelResult:
    """Result of smart cancellation request/lane."""

    status: str
    response_text: str = ""
    request_id: Optional[int] = None
    retry_after_sec: Optional[float] = None


ProgressCallback = Callable[[YadrenoAdminProgressEvent], Awaitable[None]]
RequestLaneKey = tuple[str, int]


class _AdmissionLock(asyncio.Lock):
    """Prevent duplicate local pollers without queuing a user's next task."""

    async def acquire(self) -> bool:
        if self.locked():
            raise YadrenoAdminError("Hub lane is already being observed", kind="hub_rejection")
        return await super().acquire()

_request_locks: dict[RequestLaneKey, asyncio.Lock] = defaultdict(_AdmissionLock)
_active_requests: dict[RequestLaneKey, int] = {}
_last_requests: dict[RequestLaneKey, int] = {}
_running_tool_calls: dict[tuple[int, str], dict[str, Any]] = {}
_startup_observers: set[asyncio.Task] = set()


def _lane_key(
    telegram_id: int,
    topic_id: int = YADRENO_ADMIN_CUSTOMIZATION_TOPIC_ID,
) -> RequestLaneKey:
    return get_yadreno_admin_installation_key_id(), int(topic_id)


def get_active_request_id(
    telegram_id: int,
    topic_id: int = YADRENO_ADMIN_CUSTOMIZATION_TOPIC_ID,
) -> Optional[int]:
    """Returns the active request_id of the administrator, if any."""
    key = _lane_key(telegram_id, topic_id)
    return _active_requests.get(key) or get_yadreno_admin_active_request_id(
        telegram_id,
        topic_id,
    )


def get_last_request_id(
    telegram_id: int,
    topic_id: int = YADRENO_ADMIN_CUSTOMIZATION_TOPIC_ID,
) -> Optional[int]:
    """Returns the last request_id for manual recovery."""
    key = _lane_key(telegram_id, topic_id)
    return _last_requests.get(key) or get_yadreno_admin_last_request_id(
        telegram_id,
        topic_id,
    )


def is_local_request_active(
    telegram_id: int,
    topic_id: int = YADRENO_ADMIN_CUSTOMIZATION_TOPIC_ID,
) -> bool:
    """Checks whether the current process is polling for lane."""
    return _lane_key(telegram_id, topic_id) in _active_requests


def _remember_request(
    telegram_id: int,
    topic_id: int,
    request_id: int,
    *,
    active: bool,
) -> None:
    """Saves request_id in memory and settings for restoration after restart."""
    key = _lane_key(telegram_id, topic_id)
    _last_requests[key] = request_id
    set_yadreno_admin_last_request_id(telegram_id, topic_id, request_id)
    if active:
        _active_requests[key] = request_id
        set_yadreno_admin_active_request_id(telegram_id, topic_id, request_id)


def _clear_active_request(telegram_id: int, topic_id: int, request_id: int | None = None) -> None:
    """Clears active request_id in memory and settings."""
    key = _lane_key(telegram_id, topic_id)
    if request_id is None or _active_requests.get(key) == request_id:
        _active_requests.pop(key, None)
    clear_yadreno_admin_active_request_id(telegram_id, topic_id, request_id)


def _clear_last_request(telegram_id: int, topic_id: int, request_id: int | None = None) -> None:
    """Clears last request_id in memory and settings."""
    key = _lane_key(telegram_id, topic_id)
    if request_id is None or _last_requests.get(key) == request_id:
        _last_requests.pop(key, None)
    clear_yadreno_admin_last_request_id(telegram_id, topic_id, request_id)


@dataclass(frozen=True)
class _ToolRuntimeContext:
    request_id: int
    topic_id: int
    tool_call_id: str
    tool: str


def _runtime_context_from_event(
    event: dict[str, Any],
    *,
    topic_id: int,
) -> Optional[_ToolRuntimeContext]:
    tool_call_id = str(event.get("tool_call_id") or "")
    if not tool_call_id:
        return None
    try:
        request_id = int(event.get("request_id") or 0)
    except (TypeError, ValueError):
        request_id = 0
    if request_id <= 0:
        return None
    return _ToolRuntimeContext(
        request_id=request_id,
        topic_id=int(topic_id),
        tool_call_id=tool_call_id,
        tool=str(event.get("tool") or ""),
    )


def _remember_tool_runtime(
    runtime: Optional[_ToolRuntimeContext],
    *,
    pid: Optional[int] = None,
) -> None:
    """Saves the runtime state of a locally running tool_call."""
    if runtime is None:
        return
    payload = {
        "request_id": runtime.request_id,
        "topic_id": runtime.topic_id,
        "tool_call_id": runtime.tool_call_id,
        "tool": runtime.tool,
        "pid": int(pid) if pid is not None else None,
    }
    _running_tool_calls[(runtime.request_id, runtime.tool_call_id)] = payload
    set_yadreno_admin_tool_runtime(
        runtime.request_id,
        runtime.tool_call_id,
        runtime.tool,
        topic_id=runtime.topic_id,
        pid=pid,
    )


def _clear_tool_runtime(request_id: int, tool_call_id: str) -> None:
    """Removes the runtime state of a completed local tool_call."""
    _running_tool_calls.pop((int(request_id), str(tool_call_id)), None)
    clear_yadreno_admin_tool_runtime(request_id, tool_call_id)


def _pid_is_running(pid: Any) -> bool:
    """Best-effort check for liveness of local subprocess by pid."""
    try:
        value = int(pid)
    except (TypeError, ValueError):
        return False
    if value <= 0:
        return False
    if os.name == "nt":
        return _windows_pid_is_running(value)
    try:
        os.kill(value, 0)
        return True
    except OSError:
        return False
    except Exception:
        return False


def _windows_pid_is_running(pid: int) -> bool:
    """Dev-only fuse: on Windows os.kill(pid, 0) sends CTRL+C."""
    try:
        import ctypes
        from ctypes import wintypes

        process_query_limited_information = 0x1000
        still_active = 259
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(
            process_query_limited_information,
            False,
            int(pid),
        )
        if not handle:
            return False

        exit_code = wintypes.DWORD()
        try:
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return False
            return int(exit_code.value) == still_active
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return False


def get_local_tool_diagnostics(
    request_id: Optional[int],
    topic_id: int = YADRENO_ADMIN_CUSTOMIZATION_TOPIC_ID,
) -> dict[str, Any]:
    """Returns local diagnostics running tool_call for hub /cancel."""
    if request_id is None:
        return {
            "local_checked": True,
            "local_tool_running": False,
            "local_tool_call_id": None,
        }

    for payload in list(_running_tool_calls.values()):
        if (
            int(payload.get("request_id") or 0) == int(request_id)
            and int(payload.get("topic_id") or 0) == int(topic_id)
        ):
            return {
                "local_checked": True,
                "local_tool_running": True,
                "local_tool_call_id": str(payload.get("tool_call_id") or ""),
            }

    for payload in list_yadreno_admin_tool_runtime(request_id, topic_id):
        tool_call_id = str(payload.get("tool_call_id") or "")
        if _pid_is_running(payload.get("pid")):
            return {
                "local_checked": True,
                "local_tool_running": True,
                "local_tool_call_id": tool_call_id,
            }
        if tool_call_id:
            clear_yadreno_admin_tool_runtime(request_id, tool_call_id)

    return {
        "local_checked": True,
        "local_tool_running": False,
        "local_tool_call_id": None,
    }


def _reject_dangerous_shell(command: str) -> None:
    """Rejects catastrophically dangerous shell commands before subprocess."""
    for pattern, reason in _dangerous_shell_patterns:
        if re.search(pattern, command, flags=re.IGNORECASE | re.MULTILINE):
            raise DangerousShellCommandError(
                f"dangerous shell command rejected: {reason}"
            )


def _resolve_tool_path(raw_path: str) -> Path:
    """Converts the tool_call path to an absolute path on the local server."""
    path = Path(raw_path).expanduser()
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    return path.resolve()


def _is_inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def _core_guard_enabled(topic_id: int) -> bool:
    return (
        is_yadreno_admin_customization_topic(topic_id)
        and not is_yadreno_admin_core_changes_enabled()
    )


def _individual_core_tracking_enabled(topic_id: int) -> bool:
    return (
        is_yadreno_admin_customization_topic(topic_id)
        and is_yadreno_admin_core_changes_enabled()
    )


def _individual_core_integrity_error(command: str) -> Optional[str]:
    """Keep the durable checkpoint intact while allowing git add/commit."""
    for pattern, reason in _individual_integrity_shell_patterns:
        if re.search(pattern, command, flags=re.IGNORECASE | re.MULTILINE):
            return f"individual core checkpoint integrity check rejected: {reason}"
    return None


def _core_guard_integrity_error(command: str) -> Optional[str]:
    """Protect only the Git checkpoint machinery, not customization capabilities."""
    for pattern, reason in _guard_integrity_shell_patterns:
        if re.search(pattern, command, flags=re.IGNORECASE | re.MULTILINE):
            return f"core protection integrity check rejected: {reason}"
    return None


def _is_deferred_self_restart(tool: str, args: dict[str, Any]) -> bool:
    """Recognize only a standalone restart of the current satellite service."""
    if tool == "satellite_execute":
        command = str(args.get("command", ""))
    elif tool == "satellite_run_script":
        command = str(args.get("script_body", ""))
    else:
        return False
    return bool(_SELF_RESTART_RE.fullmatch(command))


def _get_timeout(args: dict[str, Any], default: int = 60) -> int:
    """Reads timeout from tool_call arguments with safe default."""
    try:
        timeout = int(args.get("timeout", default) or default)
    except (TypeError, ValueError):
        timeout = default
    return max(1, timeout)


async def _detect_public_server_ip_with_session(
    session: aiohttp.ClientSession,
    *,
    use_cache: bool = True,
) -> str:
    """Best-effort determines the public IP of the server through external services."""
    global _server_ip_cache
    if use_cache and _server_ip_cache is not None:
        return _server_ip_cache

    for url in PUBLIC_IP_URLS:
        try:
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=5)) as response:
                if response.status >= 400:
                    continue
                ip = (await response.text()).strip()
                if ip and len(ip) <= 64:
                    _server_ip_cache = ip
                    return ip
        except Exception as e:
            logger.debug("Не удалось определить публичный IP через %s: %s", url, e)

    return ""


async def detect_public_server_ip(*, use_cache: bool = True) -> str:
    """Determines the public IP of the server without accessing config.py."""
    timeout = aiohttp.ClientTimeout(total=12)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        return await _detect_public_server_ip_with_session(
            session,
            use_cache=use_cache,
        )


async def _get_server_ip(session: aiohttp.ClientSession) -> str:
    """Returns the public IP of the satellite: settings → autodetect → ''."""
    saved_ip = get_yadreno_admin_server_ip().strip()
    if saved_ip:
        return saved_ip

    detected_ip = await _detect_public_server_ip_with_session(session)
    if detected_ip:
        try:
            set_yadreno_admin_server_ip(detected_ip)
        except Exception as e:
            logger.warning("Не удалось сохранить публичный IP Yadreno Admin: %s", e)
    return detected_ip


def _is_retryable_hub_error(error: Exception) -> bool:
    """Return whether repeating the same HTTP operation may recover."""
    if not isinstance(error, YadrenoAdminError):
        return True
    if error.kind in {
        "authentication",
        "configuration",
        "hub_rejection",
        "maintenance",
        "service_unavailable",
        "protocol",
        "local",
        "runtime_context", "broadcast_contract", "customization_contract",
        "upload_limit", "upload_missing", "upload_failed", "upload_empty",
        "outcome_unknown",
    }:
        return False
    status_code = error.status_code
    return (
        status_code is None
        or status_code in {408, 429}
        or status_code >= 500
    )


def _classify_hub_send_error(error: Exception, *, may_repeat: bool) -> Exception:
    """Do not infer remote deduplication from an HTTP method or local request ID."""
    if may_repeat or isinstance(error, aiohttp.ClientConnectorError):
        return error
    if isinstance(error, YadrenoAdminError):
        if error.status_code is not None and 400 <= error.status_code < 500 and error.status_code != 408:
            return error
        if error.kind not in {"transport", "protocol"}:
            return error
    return YadrenoAdminError(
        "Hub request outcome is unknown; automatic retry was stopped",
        kind="outcome_unknown",
    )


def _hub_origins() -> tuple[str, ...]:
    """Only the two installation-owned origins may receive the API key."""
    return tuple(dict.fromkeys((HUB_URL, HUB_BACKUP_URL)))


def _hub_attempts() -> tuple[str, ...]:
    origins = _hub_origins()
    first = origins.index(_preferred_hub) if _preferred_hub in origins else 0
    count = max(len(origins), RETRY_CONFIG.get("max_attempts", 3))
    return tuple(origins[(first + offset) % len(origins)] for offset in range(count))


def _hub_response(data: dict, origin: str) -> hub_images.HubEvent:
    global _preferred_hub
    _preferred_hub = origin
    viewer = data.get("viewer_url")
    if isinstance(viewer, str):
        try:
            parts = urlsplit(viewer)
            if urlunsplit((parts.scheme, parts.netloc, "", "", "")) in _hub_origins():
                target = urlsplit(origin)
                data = {**data, "viewer_url": urlunsplit((target.scheme, target.netloc, parts.path, parts.query, parts.fragment))}
        except ValueError:
            pass
    return hub_images.HubEvent(data, origin)


async def _request_json(
    session: aiohttp.ClientSession,
    api_key: str,
    method: str,
    path: str,
    *,
    json_payload: Optional[dict] = None,
    allow_no_content: bool = False,
    retry_policy: str = "manual",
) -> tuple[int, Optional[dict]]:
    """
    Makes an HTTP request to the hub with retry and returns status + JSON.

    204 is processed separately, because long-polling is a standard response.
    """
    headers = _hub_headers(api_key)
    from bot.utils.external_effects import normalize_retry_policy

    may_repeat = normalize_retry_policy(retry_policy) != "manual"
    delays = RETRY_CONFIG.get("delays", [1, 3, 9])
    origins = _hub_attempts()
    max_attempts = len(origins)
    last_error: Optional[Exception] = None

    for attempt, origin in enumerate(origins, 1):
        try:
            async with session.request(
                method,
                f"{origin}{path}",
                headers=headers,
                json=json_payload,
                allow_redirects=False,
            ) as response:
                if allow_no_content and response.status == 204:
                    global _preferred_hub
                    _preferred_hub = origin
                    return response.status, None
                if response.status >= 300:
                    await response.text()
                    raise YadrenoAdminError(
                        f"Hub returned HTTP {response.status}",
                        status_code=response.status,
                    )
                try:
                    data = await response.json()
                except json.JSONDecodeError as exc:
                    raise YadrenoAdminError(
                        "Hub returned invalid JSON",
                        kind="protocol",
                    ) from exc
                if not isinstance(data, dict):
                    raise YadrenoAdminError(
                        "Hub returned a non-object JSON response",
                        kind="protocol",
                    )
                return response.status, _hub_response(data, origin)
        except (aiohttp.ClientError, asyncio.TimeoutError, YadrenoAdminError) as e:
            classified = _classify_hub_send_error(e, may_repeat=may_repeat)
            if classified is not e:
                raise classified from e
            last_error = e
            if not _is_retryable_hub_error(e):
                raise
            if attempt >= max_attempts:
                break
            delay = delays[min(attempt - 1, len(delays) - 1)]
            logger.warning(
                "Ошибка запроса к Yadreno Admin (%s %s), попытка %s/%s: %s",
                method,
                path,
                attempt,
                max_attempts,
                e,
            )
            await asyncio.sleep(delay)

    if isinstance(last_error, YadrenoAdminError):
        raise last_error
    raise YadrenoAdminError(
        f"Could not reach the Yadreno Admin hub: {last_error}",
    ) from last_error


def _incompatible_broadcast_hub(detail: str) -> YadrenoAdminError:
    """Build a stable user-facing error for a missing safe editor contract."""
    return YadrenoAdminError(
        f"incompatible broadcast editor hub: {detail}",
        kind="broadcast_contract",
    )


def _incompatible_customization_hub(detail: str) -> YadrenoAdminError:
    """Build a stable error when /yaa cannot prove its specialized contract."""
    return YadrenoAdminError(
        f"incompatible customization hub: {detail}",
        kind="customization_contract",
    )


def _incompatible_hub(
    skill_id: str,
    detail: str,
) -> YadrenoAdminError:
    """Build the lane-specific fail-closed negotiation error."""
    if skill_id == YADRENO_ADMIN_BROADCAST_SKILL_ID:
        return _incompatible_broadcast_hub(detail)
    if skill_id == YADRENO_ADMIN_CUSTOMIZATION_SKILL_ID:
        return _incompatible_customization_hub(detail)
    return YadrenoAdminError(f"unsupported Hub task contract: {detail}", kind="protocol")


def _is_temporary_hub_unavailability(error: YadrenoAdminError) -> bool:
    """Return True for discovery failures consistent with a hub restart."""
    if error.kind == "protocol":
        return error.status_code is None
    if error.kind != "transport":
        return False
    return (
        error.status_code is None
        or error.status_code in {408, 429}
        or error.status_code >= 500
    )


def _temporary_hub_unavailable(
    error: YadrenoAdminError,
    operation: str,
) -> YadrenoAdminError:
    """Build a calm user-facing error after retryable discovery has failed."""
    detail = error.status_code or "network_or_protocol"
    return YadrenoAdminError(
        f"Hub temporarily unavailable during {operation} ({detail})",
        status_code=error.status_code,
        kind="service_unavailable",
    )


def _raise_for_capability_status(data: dict[str, Any]) -> None:
    """Stop a new task when the authenticated hub reports maintenance."""
    if data.get("status") != "maintenance":
        return
    response_text = data.get("response_text")
    raise YadrenoAdminError(
        "Hub reported maintenance during capability discovery",
        user_message=response_text.strip() if isinstance(response_text, str) else None,
        kind="maintenance",
    )


async def _ensure_broadcast_hub_support(
    session: aiohttp.ClientSession,
    api_key: str,
    skill_id: str,
) -> set[str]:
    """Negotiate the broadcast capability before any agent request starts."""
    if skill_id != YADRENO_ADMIN_BROADCAST_SKILL_ID:
        return set()
    try:
        _, data = await _request_json(
            session,
            api_key,
            "GET",
            "/api/v1/satellite/capabilities",
            retry_policy="read_only",
        )
    except YadrenoAdminError as error:
        if error.kind in {"authentication", "configuration"}:
            raise
        if _is_temporary_hub_unavailability(error):
            raise _temporary_hub_unavailable(
                error,
                "broadcast capability discovery",
            ) from error
        raise _incompatible_broadcast_hub(
            f"capability discovery failed ({error.status_code or 'network'})"
        ) from error
    if not isinstance(data, dict):
        raise _incompatible_broadcast_hub("empty capability response")
    _raise_for_capability_status(data)
    capabilities = data.get("capabilities")
    allowed_skills = data.get("allowed_skill_ids")
    if data.get("satellite_type") != YADRENO_ADMIN_SATELLITE_TYPE:
        raise _incompatible_broadcast_hub("wrong satellite_type")
    if not isinstance(capabilities, list) or BROADCAST_EDITOR_CAPABILITY not in capabilities:
        raise _incompatible_broadcast_hub("broadcast_editor_v1 is absent")
    if KNOWLEDGE_VERSION_CAPABILITY not in capabilities:
        raise _incompatible_broadcast_hub("knowledge_version_v1 is absent")
    if not isinstance(allowed_skills, list) or skill_id not in allowed_skills:
        raise _incompatible_broadcast_hub("broadcast skill is not allowed")
    if data.get("protocol_version") != SATELLITE_PROTOCOL_VERSION:
        raise _incompatible_broadcast_hub("wrong protocol_version")
    return {item for item in capabilities if isinstance(item, str)}


async def _negotiate_runtime_context_support(
    session: aiohttp.ClientSession,
    api_key: str,
    skill_id: str,
    negotiated_capabilities: set[str] | None = None,
) -> bool:
    """Require the current structured or broadcast contract before submission."""
    if skill_id == YADRENO_ADMIN_BROADCAST_SKILL_ID:
        advertised = await _ensure_broadcast_hub_support(session, api_key, skill_id)
        if negotiated_capabilities is not None:
            negotiated_capabilities.update(advertised)
        return False
    try:
        _, data = await _request_json(
            session,
            api_key,
            "GET",
            "/api/v1/satellite/capabilities",
            retry_policy="read_only",
        )
    except YadrenoAdminError as error:
        if error.kind in {"authentication", "configuration"}:
            raise
        if _is_temporary_hub_unavailability(error):
            raise _temporary_hub_unavailable(
                error,
                "capability discovery",
            ) from error
        raise _incompatible_hub(skill_id,
            f"capability discovery failed ({error.status_code or 'network'})") from error
    if not isinstance(data, dict):
        raise _incompatible_hub(skill_id, "empty capability response")
    _raise_for_capability_status(data)
    capabilities = data.get("capabilities")
    allowed_skills = data.get("allowed_skill_ids")
    identity_supported = bool(
        data.get("protocol_version") == SATELLITE_PROTOCOL_VERSION
        and data.get("satellite_type") == YADRENO_ADMIN_SATELLITE_TYPE
        and isinstance(capabilities, list)
        and isinstance(allowed_skills, list)
        and skill_id in allowed_skills
    )
    if not identity_supported:
        raise _incompatible_hub(skill_id, "capability response mismatch")
    advertised = {item for item in capabilities if isinstance(item, str)}
    required = {RUNTIME_CONTEXT_CAPABILITY, KNOWLEDGE_VERSION_CAPABILITY, CUSTOMIZATION_TOOLS_CAPABILITY}
    missing = sorted(required - advertised)
    if missing:
        raise _incompatible_hub(skill_id, f"missing required capabilities: {', '.join(missing)}")
    if negotiated_capabilities is not None:
        negotiated_capabilities.update(advertised)
    return True


def _validate_specialized_hub_response(data: dict[str, Any], skill_id: str) -> None:
    """Reject fallback after customization or broadcast negotiation."""
    if data.get("satellite_type") != YADRENO_ADMIN_SATELLITE_TYPE:
        raise _incompatible_hub(
            skill_id,
            "response satellite_type mismatch",
        )
    if data.get("skill_id") != skill_id:
        raise _incompatible_hub(skill_id, "response skill_id mismatch")


def _raise_for_hub_rejection(data: dict[str, Any], operation: str) -> None:
    """Expose a well-formed business rejection using the hub-owned text."""
    status = data.get("status")
    if status == "accepted":
        return
    if not isinstance(status, str) or not status:
        raise YadrenoAdminError(
            f"Hub returned an invalid {operation} status",
            kind="protocol",
        )
    response_text = data.get("response_text")
    if not isinstance(response_text, str) or not response_text.strip():
        raise YadrenoAdminError(
            f"Hub rejected {operation} without response_text (status={status})",
            kind="protocol",
        )
    raise YadrenoAdminError(
        f"Hub rejected {operation} (status={status})",
        user_message=response_text.strip(),
        kind="maintenance" if status == "maintenance" else "hub_rejection",
    )


def _accepted_request_id(data: dict[str, Any], operation: str) -> int:
    """Validate the polling identifier of an accepted protocol response."""
    request_id = data.get("request_id")
    if (
        isinstance(request_id, bool)
        or not isinstance(request_id, int)
        or request_id <= 0
    ):
        raise YadrenoAdminError(
            f"Hub accepted {operation} without a valid request_id",
            kind="protocol",
        )
    return request_id


async def _request_multipart(
    session: aiohttp.ClientSession,
    api_key: str,
    path: str,
    *,
    fields: dict[str, Any],
    uploads: list[YadrenoAdminUpload],
    file_field: str,
    voice_upload: YadrenoAdminUpload | None = None,
) -> tuple[int, Optional[dict]]:
    """Retry only a proven rejection before an upload could have been accepted."""
    headers = _hub_headers(api_key)
    delays = RETRY_CONFIG.get("delays", [1, 3, 9])
    origins = _hub_attempts()
    max_attempts = len(origins)
    last_error: Optional[Exception] = None

    for attempt, origin in enumerate(origins, 1):
        handles = []
        try:
            form = aiohttp.FormData()
            for key, value in fields.items():
                if value is not None:
                    form.add_field(key, str(value))
            for upload in [*uploads, *([voice_upload] if voice_upload is not None else [])]:
                handle = open_upload(upload)
                handles.append(handle)
                form.add_field(
                    "voice" if upload is voice_upload else file_field,
                    handle,
                    filename=upload.filename,
                    content_type=upload.content_type or "application/octet-stream",
                )
            async with session.post(
                f"{origin}{path}",
                headers=headers,
                data=form,
                allow_redirects=False,
            ) as response:
                if response.status >= 300:
                    await response.text()
                    raise YadrenoAdminError(
                        f"Hub returned HTTP {response.status}",
                        status_code=response.status,
                    )
                try:
                    data = await response.json()
                except json.JSONDecodeError as exc:
                    raise YadrenoAdminError(
                        "Hub returned invalid JSON",
                        kind="protocol",
                    ) from exc
                if not isinstance(data, dict):
                    raise YadrenoAdminError(
                        "Hub returned a non-object JSON response",
                        kind="protocol",
                    )
                return response.status, _hub_response(data, origin)
        except (aiohttp.ClientError, asyncio.TimeoutError, YadrenoAdminError) as e:
            classified = _classify_hub_send_error(e, may_repeat=False)
            if classified is not e:
                raise classified from e
            last_error = e
            if not _is_retryable_hub_error(e):
                raise
            if attempt >= max_attempts:
                break
            delay = delays[min(attempt - 1, len(delays) - 1)]
            logger.warning(
                "Ошибка upload-запроса к Yadreno Admin (%s), попытка %s/%s: %s",
                path,
                attempt,
                max_attempts,
                e,
            )
            await asyncio.sleep(delay)
        finally:
            for handle in handles:
                try:
                    handle.close()
                except Exception:
                    pass

    if isinstance(last_error, YadrenoAdminError):
        raise last_error
    raise YadrenoAdminError(
        f"Could not upload a file to the Yadreno Admin hub: {last_error}",
    ) from last_error


def _tool_group_running(process_group: int) -> bool:
    """Ignore dead Linux descendants awaiting their external parent's reap."""
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            fields = (entry / "stat").read_text().rsplit(")", 1)[1].split()
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
        if int(fields[2]) == process_group and fields[0] not in {"Z", "X"}:
            return True
    return False


async def _stop_tool_process(process: asyncio.subprocess.Process) -> None:
    try:
        if os.name == "nt":
            if process.returncode is None:
                process.kill()
        else:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        await asyncio.wait_for(process.communicate(), timeout=5)
        if os.name != "nt" and Path("/proc").is_dir():
            deadline = asyncio.get_running_loop().time() + 5
            while _tool_group_running(process.pid):
                if asyncio.get_running_loop().time() >= deadline:
                    raise TimeoutError("tool process group did not stop")
                await asyncio.sleep(0.02)
    except Exception as exc:
        raise CoreGuardError(
            stage="tool.process_cleanup", repository=PROJECT_ROOT,
            command=["stop-tool-group", str(process.pid)], returncode=process.returncode,
            stderr=f"Tool termination could not be verified: {type(exc).__name__}",
        ) from exc


async def _start_tool_process(factory, *command, **options):
    started = asyncio.create_task(factory(*command, **options))
    try:
        return await asyncio.shield(started)
    except asyncio.CancelledError:
        async def cleanup_started() -> None:
            try:
                process = await started
            except Exception:
                return
            await _stop_tool_process(process)
        await wait_for_tool_completion(cleanup_started())
        raise


async def _finish_tool_process(process, *, completed: bool, runtime: Optional[_ToolRuntimeContext]) -> None:
    # A normal server-admin command may deliberately leave a background service.
    # Customizer commands must settle their children before Git reconciliation.
    if process is not None and (
        not completed or runtime is not None and is_yadreno_admin_customization_topic(runtime.topic_id)
    ):
        await wait_for_tool_completion(_stop_tool_process(process))


def _validated_secret_env(args: dict[str, Any]) -> dict[str, str]:
    """Copy resolved inputs without interpreting values or exposing them in errors."""
    if "secret_env" not in args:
        return {}
    values = args["secret_env"]
    if not isinstance(values, dict):
        raise ValueError("secret_env must be an object of variable names and strings")
    if any(not isinstance(name, str) or not _SECRET_ENV_NAME_RE.fullmatch(name) for name in values):
        raise ValueError("secret_env names must match [A-Za-z_][A-Za-z0-9_]*")
    if any(not isinstance(value, str) or "\x00" in value for value in values.values()):
        raise ValueError("secret_env values must be strings without NUL")
    return dict(values)


def _tool_process_environment(args: dict[str, Any]) -> dict[str, str]:
    """Build an environment owned by one subprocess, never by the bot."""
    return {**os.environ, **_validated_secret_env(args)}


def _runtime_tool_failure(message: str, *, retryable: bool = False) -> dict[str, Any]:
    return {"result": "", "error": message, "failure_kind": "tool_runtime_failed", "retryable": retryable}


def _wire_tool_outcome(result: dict[str, Any], tool: str) -> dict[str, Any]:
    """A tool rejection is terminal unless its executor identifies a safe retry."""
    error = result.get("error")
    if not error and tool in (*CUSTOMIZATION_TOOL_NAMES, "satellite_broadcast_editor") and isinstance(result.get("result"), str):
        try:
            domain = json.loads(result["result"])
        except ValueError:
            domain = None
        if isinstance(domain, dict) and domain.get("ok") is False and isinstance(domain.get("error"), str):
            error = domain["error"]
    if error:
        return {"outcome_schema_version": 1, "error": str(error),
                "failure_kind": result.get("failure_kind", "operation_failed"),
                "retryable": result.get("retryable", False)}
    return {"outcome_schema_version": 1, "result": result["result"], "error": None}


async def _execute_shell(
    args: dict[str, Any],
    runtime: Optional[_ToolRuntimeContext] = None,
) -> dict[str, Optional[str]]:
    """Executes satellite_execute on the server where the bot is running."""
    command = str(args.get("command", "")).strip()
    if not command:
        return {"result": "", "error": "empty command"}

    timeout = _get_timeout(args)
    try:
        _reject_dangerous_shell(command)
        environment = _tool_process_environment(args)
    except ValueError as e:
        return {"result": "", "error": str(e)}

    process = None
    completed = False
    try:
        if os.name == "nt":
            process = await _start_tool_process(asyncio.create_subprocess_shell,
                command,
                env=environment,
                cwd=str(PROJECT_ROOT),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        else:
            process = await _start_tool_process(asyncio.create_subprocess_exec,
                "/bin/bash",
                "-c",
                command,
                env=environment,
                start_new_session=True,
                cwd=str(PROJECT_ROOT),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        _remember_tool_runtime(runtime, pid=process.pid)
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=timeout)
        completed = process.returncode == 0
        output = (stdout or b"").decode("utf-8", errors="replace")
        output += (stderr or b"").decode("utf-8", errors="replace")
        output += f"\n[exit_code={process.returncode}]"
        if not completed:
            return {"result": "", "error": output}
        return {"result": output, "error": None}
    except CoreGuardError:
        raise
    except asyncio.TimeoutError:
        return _runtime_tool_failure(f"command timed out after {timeout}s")
    except Exception as e:
        return _runtime_tool_failure(str(e))
    finally:
        await _finish_tool_process(process, completed=completed, runtime=runtime)


async def _write_file(args: dict[str, Any]) -> dict[str, Optional[str]]:
    """Executes satellite_write_file: writes content to the explicitly passed path."""
    raw_path = str(args.get("path", "")).strip()
    if not raw_path:
        return {"result": "", "error": "empty path"}

    content = args.get("content")
    if not isinstance(content, str):
        return {"result": "", "error": "a text write requires string content"}

    try:
        path = _resolve_tool_path(raw_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        await wait_for_tool_completion(asyncio.to_thread(path.write_text, content, encoding="utf-8"))
        return {"result": f"File {path} written successfully.", "error": None}
    except Exception as e:
        return _runtime_tool_failure(str(e))


async def _run_script(
    args: dict[str, Any],
    runtime: Optional[_ToolRuntimeContext] = None,
) -> dict[str, Optional[str]]:
    """Executes satellite_run_script via a temporary .sh in tmp/."""
    script_body = str(args.get("script_body", "")).strip()
    if not script_body:
        return {"result": "", "error": "empty script_body"}

    timeout = _get_timeout(args)
    try:
        _reject_dangerous_shell(script_body)
        environment = _tool_process_environment(args)
    except ValueError as e:
        return {"result": "", "error": str(e)}

    script_path: Optional[Path] = None
    process = None
    completed = False
    try:
        TMP_DIR.mkdir(parents=True, exist_ok=True)
        script_path = TMP_DIR / f"agent_job_{uuid.uuid4().hex}.sh"
        safe_script = f"#!/bin/bash\nset -euo pipefail\n\n{script_body}\n"
        await wait_for_tool_completion(asyncio.to_thread(script_path.write_text, safe_script, encoding="utf-8"))
        script_path.chmod(0o700)

        runner = [str(script_path)]
        if os.name == "nt":
            bash = shutil.which("bash")
            if not bash:
                return {"result": "", "error": "bash is not installed or not in PATH"}
            runner = [bash, str(script_path)]

        process = await _start_tool_process(asyncio.create_subprocess_exec,
            *runner,
            env=environment,
            start_new_session=os.name != "nt",
            cwd=str(PROJECT_ROOT),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _remember_tool_runtime(runtime, pid=process.pid)
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=timeout)
        completed = process.returncode == 0
        output = (stdout or b"").decode("utf-8", errors="replace")
        output += (stderr or b"").decode("utf-8", errors="replace")
        output += f"\n[exit_code={process.returncode}]"
        if not completed:
            return {"result": "", "error": output}
        return {"result": output, "error": None}
    except CoreGuardError:
        raise
    except asyncio.TimeoutError:
        return _runtime_tool_failure(f"script timed out after {timeout}s")
    except Exception as e:
        return _runtime_tool_failure(str(e))
    finally:
        try:
            await _finish_tool_process(process, completed=completed, runtime=runtime)
        finally:
            if script_path:
                try:
                    script_path.unlink(missing_ok=True)
                except Exception as e:
                    logger.warning("Не удалось удалить временный скрипт %s: %s", script_path, e)


def _format_sql_rows(rows: list[sqlite3.Row] | list[tuple[Any, ...]], columns: list[str]) -> str:
    """Formats a tabular SQL response into compact text."""
    if not rows:
        return "(0 rows)"
    lines = [" | ".join(columns)]
    for row in rows:
        values = list(row)
        lines.append(" | ".join(str(value) for value in values))
    return "\n".join(lines)


def _validated_sqlite_params(args: dict[str, Any]) -> dict[str, Any] | None:
    """Validate wire scalars; placeholder matching belongs to Hub and SQLite."""
    if "params" not in args:
        return None
    params = args["params"]
    if not isinstance(params, dict) or any(not isinstance(name, str) for name in params):
        raise ValueError("params must be an object of named scalar values")
    for value in params.values():
        if type(value) not in (str, int, float, bool, type(None)):
            raise ValueError("params values must be strings, finite numbers, booleans or null")
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError("params numbers must be finite")
    return dict(params)


async def _execute_sqlite(
    args: dict[str, Any],
    runtime: Optional[_ToolRuntimeContext] = None,
) -> dict[str, Any]:
    """Executes an sqlite query using db_path/db_name."""
    db_path = str(args.get("db_path") or args.get("db_name") or "").strip()
    if not db_path:
        return {"result": "", "error": "sqlite requires db_path or db_name"}

    path = Path(db_path).expanduser()
    if not path.is_absolute():
        path = (PROJECT_ROOT / path).resolve()

    query = str(args.get("query", ""))
    if not query.strip():
        return {"result": "", "error": "empty query"}
    try:
        params = _validated_sqlite_params(args)
    except ValueError as exc:
        return {"result": "", "error": str(exc)}

    def _run() -> dict[str, Any]:
        statement_match = re.match(r"^\s*([A-Za-z]+)", query)
        statement_type = (
            statement_match.group(1).upper() if statement_match else "UNKNOWN"
        )
        touched_tables: set[str] = set()
        authorizer_actions: set[str] = set()
        action_names = {
            sqlite3.SQLITE_READ: "read",
            sqlite3.SQLITE_INSERT: "insert",
            sqlite3.SQLITE_UPDATE: "update",
            sqlite3.SQLITE_DELETE: "delete",
        }

        def _authorizer(
            action_code: int,
            first_argument: Optional[str],
            _second_argument: Optional[str],
            _database_name: Optional[str],
            _trigger_name: Optional[str],
        ) -> int:
            action_name = action_names.get(action_code)
            if action_name:
                authorizer_actions.add(action_name)
                if first_argument and first_argument != "sqlite_master":
                    touched_tables.add(str(first_argument))
            return sqlite3.SQLITE_OK

        audit = {
            "db_path": str(path),
            "statement_type": statement_type,
            "actions": [],
            "tables": [],
        }
        try:
            from contextlib import closing
            with closing(sqlite3.connect(path)) as conn, conn:
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA foreign_keys = ON")
                foreign_keys_row = conn.execute("PRAGMA foreign_keys").fetchone()
                if not foreign_keys_row or int(foreign_keys_row[0]) != 1:
                    raise RuntimeError("sqlite foreign_keys could not be enabled")
                conn.set_authorizer(_authorizer)
                cursor = conn.execute(query) if params is None else conn.execute(query, params)
                if cursor.description:
                    columns = [item[0] for item in cursor.description]
                    rows = cursor.fetchall()
                    audit["actions"] = sorted(authorizer_actions)
                    audit["tables"] = sorted(touched_tables)[:20]
                    return {
                        "result": _format_sql_rows(rows, columns),
                        "error": None,
                        "_audit": audit,
                    }
                conn.commit()
                audit["actions"] = sorted(authorizer_actions)
                audit["tables"] = sorted(touched_tables)[:20]
                audit["rows_affected"] = cursor.rowcount
                return {
                    "result": f"OK, rows_affected={cursor.rowcount}",
                    "error": None,
                    "_audit": audit,
                }
        except Exception as e:
            audit["actions"] = sorted(authorizer_actions)
            audit["tables"] = sorted(touched_tables)[:20]
            return {"result": "", "error": str(e), "_audit": audit}

    return await wait_for_tool_completion(asyncio.to_thread(_run))


async def _execute_sql_cli(
    args: dict[str, Any],
    binary_name: str,
    command_args: list[str],
    runtime: Optional[_ToolRuntimeContext] = None,
) -> dict[str, Optional[str]]:
    """
    Executes SQL via local CLI.

    Credentials are deliberately not stored in the code: mysql/psql use it themselves
    environment and local process user configs.
    """
    if "params" in args:
        return {"result": "", "error": "SQL CLI accepts a Hub-prepared query without wire params"}
    binary = shutil.which(binary_name)
    if not binary:
        return _runtime_tool_failure(f"{binary_name} is not installed or not in PATH")

    query = str(args.get("query", ""))
    if not query.strip():
        return {"result": "", "error": "empty query"}

    timeout = _get_timeout(args)
    process = None
    completed = False
    try:
        process = await _start_tool_process(asyncio.create_subprocess_exec,
            binary,
            *command_args,
            start_new_session=os.name != "nt",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _remember_tool_runtime(runtime, pid=process.pid)
        stdout, stderr = await asyncio.wait_for(
            process.communicate(query.encode("utf-8")),
            timeout=timeout,
        )
        output = (stdout or b"").decode("utf-8", errors="replace")
        completed = process.returncode == 0
        error = (stderr or b"").decode("utf-8", errors="replace")
        if process.returncode:
            return {"result": output, "error": error or f"exit_code={process.returncode}"}
        return {"result": output or "OK", "error": None}
    except CoreGuardError:
        raise
    except asyncio.TimeoutError:
        return _runtime_tool_failure(f"sql command timed out after {timeout}s")
    except Exception as e:
        return _runtime_tool_failure(str(e))
    finally:
        await _finish_tool_process(process, completed=completed, runtime=runtime)


async def _execute_sql(
    args: dict[str, Any],
    runtime: Optional[_ToolRuntimeContext] = None,
) -> dict[str, Any]:
    """Executes satellite_sql for sqlite/mysql/postgres."""
    db_type = str(args.get("db_type", "")).strip().lower()
    db_name = str(args.get("db_name", "")).strip()

    if db_type == "sqlite":
        return await _execute_sqlite(args, runtime=runtime)
    if db_type == "mysql":
        command_args = ["--batch", "--raw", "--skip-force"]
        if db_name:
            command_args.append(db_name)
        return await _execute_sql_cli(args, "mysql", command_args, runtime=runtime)
    if db_type in {"postgres", "postgresql"}:
        command_args = ["--tuples-only", "--no-align", "--set=ON_ERROR_STOP=1"]
        if db_name:
            command_args.extend(["--dbname", db_name])
        return await _execute_sql_cli(args, "psql", command_args, runtime=runtime)
    return {"result": "", "error": f"unsupported db_type {db_type}"}


def _log_tool_audit(event: dict[str, Any], tool_result: dict[str, Any]) -> None:
    """Writes an audit log for a locally executed tool_call."""
    args = event.get("args") or {}
    tool = str(event.get("tool") or "")
    result = tool_result.get("result") or ""
    error = tool_result.get("error") or ""
    audit = tool_result.pop("_audit", None)
    status = "error" if error else "ok"
    details = ""

    if tool == "satellite_write_file":
        details = f" path={args.get('path') or ''}"
    elif tool == "satellite_run_script":
        details = f" tmp_dir={TMP_DIR}"
    elif tool == "satellite_sql" and isinstance(audit, dict):
        details = (
            f" db_path={audit.get('db_path') or ''}"
            f" statement_type={audit.get('statement_type') or 'UNKNOWN'}"
            f" actions={audit.get('actions') or []}"
            f" tables={audit.get('tables') or []}"
            f" rows_affected={audit.get('rows_affected')}"
        )

    if tool in {"satellite_execute", "satellite_run_script", "satellite_sql"}:
        logger.info(
            "Yadreno Admin tool audit: request_id=%s tool_call_id=%s tool=%s "
            "status=%s result_len=%s error_len=%s%s",
            event.get("request_id"),
            event.get("tool_call_id"),
            tool,
            status,
            len(result),
            len(error),
            details,
        )
    else:
        logger.info(
            "Yadreno Admin tool audit: request_id=%s tool_call_id=%s tool=%s "
            "status=%s result_len=%s error_len=%s error_preview=%r%s",
            event.get("request_id"),
            event.get("tool_call_id"),
            tool,
            status,
            len(result),
            len(error),
            error[:200],
            details,
        )


def _core_guard_integrity_error_for_tool(
    tool: str,
    args: dict[str, Any],
    *,
    topic_id: int,
) -> Optional[str]:
    standard_guard = _core_guard_enabled(topic_id)
    individual_tracking = _individual_core_tracking_enabled(topic_id)
    if not standard_guard and not individual_tracking:
        return None
    if tool == "satellite_write_file":
        raw_path = str(args.get("path", "")).strip()
        if not raw_path:
            return None
        try:
            path = _resolve_tool_path(raw_path)
        except (OSError, RuntimeError, ValueError) as e:
            return f"core protection integrity check rejected invalid path: {e}"
        if _is_inside(path, PROJECT_ROOT / ".git"):
            prefix = (
                "core protection"
                if standard_guard
                else "individual core checkpoint"
            )
            return f"{prefix} integrity check rejected: direct .git mutation"
        return None
    if tool == "satellite_execute":
        command = str(args.get("command", "")).strip()
        return (
            _core_guard_integrity_error(command)
            if standard_guard
            else _individual_core_integrity_error(command)
        )
    if tool == "satellite_run_script":
        command = str(args.get("script_body", "")).strip()
        return (
            _core_guard_integrity_error(command)
            if standard_guard
            else _individual_core_integrity_error(command)
        )
    return None


async def _run_tool_call(
    event: dict[str, Any],
    *,
    topic_id: int = YADRENO_ADMIN_CUSTOMIZATION_TOPIC_ID,
    telegram_id: int = 0,
    hub_authenticated: bool = False,
    expected_skill_id: str | None = None,
    image_request: hub_images.ImageRequest | None = None,
    session: aiohttp.ClientSession | None = None,
    api_key: str = '',
) -> dict[str, Any]:
    """Executes one tool_call of the hub."""
    tool = str(event.get("tool") or "")
    raw_args = event.get("args")
    args = raw_args or {}
    try:
        registered_skill = yadreno_admin_skill_id_for_topic(topic_id, expected_skill_id)
        if event.get("skill_id", registered_skill) != registered_skill:
            raise YadrenoAdminError("tool call skill does not match the assistant topic", kind="protocol")
    except YadrenoAdminError as exc:
        return {"result": "", "error": str(exc)}
    if hub_authenticated:
        from bot.utils.admin import can_use_yadreno_admin

        if not can_use_yadreno_admin(telegram_id):
            return {"result": "", "error": "task author no longer has administrator access"}
    image_call = image_tools.uses_image(tool, args)
    if image_call and (not hub_authenticated or image_request is None or session is None
                       or image_request.author != telegram_id or image_request.topic != topic_id
                       or expected_skill_id != registered_skill):
        return {"result": "", "error": "generated image was not negotiated for this request"}

    async def image_outcome(operation):
        try:
            value = await operation
            return {'result': value if isinstance(value, str) else json.dumps(value), 'error': None}
        except (hub_images.ImageError, ValueError, PermissionError) as exc:
            return {'result': '', 'error': str(exc)}
        except Exception as exc:
            logger.warning('Image operation failed tool=%s kind=%s', tool, type(exc).__name__)
            return _runtime_tool_failure('image operation failed')
    installation_inspect = tool == 'satellite_customization_inspect' and isinstance(args, dict) and args.get('scope') == 'installation'
    if installation_inspect or tool == 'satellite_edit_files':
        request_id = event.get('request_id')
        binding = image_receipts.get_image_binding(get_yadreno_admin_installation_key_id(), request_id) if type(request_id) is int else None
        authorized = (
            hub_authenticated and binding and binding.get('active') and binding.get('telegram_id') == telegram_id
            and binding.get('topic_id') == topic_id and binding.get('skill_id') == expected_skill_id
            and expected_skill_id == YADRENO_ADMIN_CUSTOMIZATION_SKILL_ID
            and event.get('satellite_type') == YADRENO_ADMIN_SATELLITE_TYPE
        )
        if tool == 'satellite_edit_files' and (not authorized or FILE_EDITS_CAPABILITY not in binding.get('capabilities', ())):
            return {"result": "", "error": "File edits were not authorized for this request"}
    if installation_inspect:
        if not authorized:
            result = {
                "result": "",
                "error": "installation inspection authorization rejected",
            }
        elif not isinstance(args.get("section"), str):
            result = {
                "result": "",
                "error": "invalid installation inspection arguments",
            }
        else:
            try:
                result = {
                    "result": await asyncio.to_thread(
                        _execute_installation_inspection_tool,
                        {**{k: v for k, v in args.items() if k not in {'scope', 'section', 'detail'}},
                         'scope': args['section'], **({'section': args['detail']} if 'detail' in args else {})},
                    ),
                    "error": None,
                }
            except (KeyError, TypeError, ValueError) as exc:
                result = {
                    "result": "",
                    "error": f"installation inspection rejected: {exc}",
                }
            except Exception:
                logger.exception("Installation inspection failed safely")
                result = _runtime_tool_failure("installation inspection failed", retryable=True)
        _log_tool_audit(event, result)
        return result
    if is_yadreno_admin_broadcast_topic(topic_id):
        runtime = _runtime_context_from_event(event, topic_id=topic_id)
        if tool != "satellite_broadcast_editor":
            result = {
                "result": "",
                "error": f"tool {tool} is forbidden in broadcast topic 1003",
            }
        elif not isinstance(args, dict) or type(telegram_id) is not int or telegram_id <= 0 or runtime is None:
            result = {
                "result": "",
                "error": "invalid local broadcast editor context",
            }
        else:
            from bot.services.broadcast_editor import execute_broadcast_editor_action
            from bot.adapters.telegram.context import build_telegram_execution_context

            execution = build_telegram_execution_context(
                telegram_id=telegram_id,
                request_id=f"yaa:{runtime.request_id}:{runtime.tool_call_id}",
                correlation_id=f"yaa:{runtime.request_id}",
            )

            if image_call:
                result = await image_outcome(image_tools.stage_image(
                    image_request, session, api_key, args, execution, runtime.tool_call_id))
            else:
                result = {"result": await asyncio.to_thread(execute_broadcast_editor_action, execution, args),
                          "error": None}
        _log_tool_audit(event, result)
        return result
    if tool == "satellite_broadcast_editor":
        result = {
            "result": "",
            "error": "satellite_broadcast_editor is allowed only in topic 1003",
        }
        _log_tool_audit(event, result)
        return result
    if tool in {"satellite_execute", "satellite_run_script"}:
        try:
            _validated_secret_env(args)
        except ValueError as exc:
            result = {"result": "", "error": str(exc)}
            _log_tool_audit(event, result)
            return result

    runtime = _runtime_context_from_event(event, topic_id=topic_id)
    _remember_tool_runtime(runtime)

    async def execute_tool() -> dict[str, Any]:
        if _is_deferred_self_restart(tool, args):
            return {
                "result": (
                    "gimnast service restart queued. It will run only after the "
                    "tool result is delivered to the agent."
                ),
                "error": None,
                "_deferred_restart": True,
            }
        if tool == "satellite_execute":
            return await _execute_shell(args, runtime=runtime)
        if tool == "satellite_edit_files":
            try:
                edited = await wait_for_tool_completion(asyncio.to_thread(edit_files, args, PROJECT_ROOT))
                return {"result": json.dumps(edited), "error": None}
            except ValueError as error:
                return {"result": "", "error": str(error)}
            except OSError:
                return _runtime_tool_failure("File edit I/O failed")
        if tool == "satellite_write_file":
            if image_call:
                return await image_outcome(image_tools.write_image(image_request, session, api_key, args))
            return await _write_file(args)
        if tool == "satellite_run_script":
            return await _run_script(args, runtime=runtime)
        if tool == "satellite_sql":
            return await _execute_sql(args, runtime=runtime)
        if tool in CUSTOMIZATION_TOOL_NAMES:
            if not isinstance(args, dict):
                return {"result": "", "error": "invalid customization tool arguments"}
            if type(telegram_id) is not int or telegram_id <= 0 or runtime is None:
                return {"result": "", "error": "customization tool requires a trusted administrator and request"}
            from bot.adapters.telegram.context import build_telegram_execution_context

            execution = build_telegram_execution_context(
                telegram_id=telegram_id,
                request_id=f"yaa:{runtime.request_id}:{runtime.tool_call_id}",
                correlation_id=f"yaa:{runtime.request_id}",
            )
            web_context = (get_yadreno_admin_request_context(runtime.request_id) or {}).get('web')
            if image_call:
                return await image_outcome(image_tools.apply_image(
                    image_request, session, api_key, args, execution, web_context))
            if web_context and args.get('operation') == 'web.asset.write':
                binding = image_receipts.get_image_binding(get_yadreno_admin_installation_key_id(), runtime.request_id) or {}
                web_context = {**web_context, 'source_paths': binding.get('transfer', {}).get('source_paths', [])}
            return {
                "result": await wait_for_tool_completion(asyncio.to_thread(
                    execute_customization_tool,
                    tool,
                    args,
                    execution=execution,
                    web_context=web_context,
                )),
                "error": None,
            }
        return {"result": "", "error": f"unknown tool {tool}"}

    guard_error = _core_guard_integrity_error_for_tool(tool, args, topic_id=topic_id)
    if guard_error:
        result: dict[str, Any] = {"result": "", "error": guard_error}
    elif _core_guard_enabled(topic_id):
        if runtime is None:
            result = {
                "result": "",
                "error": (
                    "Core Git protection could not start because request_id or "
                    "tool_call_id is missing; the tool was NOT executed."
                ),
            }
        else:
            result = await run_with_core_guard(
                repository=PROJECT_ROOT,
                request_id=runtime.request_id,
                tool_call_id=runtime.tool_call_id,
                topic_id=runtime.topic_id,
                executor=execute_tool,
            )
    elif (
        _individual_core_tracking_enabled(topic_id)
        and tool in {"satellite_execute", "satellite_write_file", "satellite_edit_files", "satellite_run_script"}
    ):
        result = await run_with_individual_core_tracking(
            repository=PROJECT_ROOT,
            executor=execute_tool,
        )
    else:
        result = await execute_tool()

    _log_tool_audit(event, result)
    return result


async def _notify_progress(
    event: dict[str, Any],
    progress_callback: Optional[ProgressCallback],
) -> None:
    """Passes status/task_update to the UI layer and does not drop the agent loop."""
    if progress_callback is None:
        return

    progress_event = YadrenoAdminProgressEvent(
        event=str(event.get("event") or ""),
        content=str(event.get("content") or ""),
        slot=str(event.get("slot") or ""),
    )
    try:
        await progress_callback(progress_event)
    except Exception as e:
        logger.warning(
            "Не удалось показать progress-событие Yadreno Admin: event=%s slot=%s error=%s",
            progress_event.event,
            progress_event.slot,
            e,
        )


async def _schedule_deferred_self_restart(*, secret_env: dict[str, str]) -> None:
    """Launch a detached self-restart after the hub accepted the tool result."""
    if os.name == "nt":
        logger.warning("Deferred gimnast self-restart is unavailable on Windows")
        return
    try:
        environment = _tool_process_environment({"secret_env": secret_env})
        await asyncio.create_subprocess_exec(
            "/bin/bash",
            "-c",
            "sleep 1; systemctl restart gimnast.service",
            env=environment,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True,
        )
        logger.info("gimnast self-restart scheduled after tool_result delivery")
    except (OSError, ValueError) as exc:
        logger.error("Failed to schedule deferred gimnast self-restart: %s", type(exc).__name__)


async def _poll_until_final(
    session: aiohttp.ClientSession,
    api_key: str,
    *,
    telegram_id: int,
    topic_id: int,
    request_id: int,
    satellite_type: str | None = None,
    server_ip: str = "",
    progress_callback: Optional[ProgressCallback] = None,
    runtime_context_supported: bool = False,
    runtime_context_factory: Callable[[], dict[str, Any]] | None = None,
    skill_id: str | None = None,
) -> YadrenoAdminFinal:
    """Single poll/tool/final loop for text and upload requests."""
    telegram_id = get_yadreno_admin_request_author(request_id) or telegram_id
    _remember_request(telegram_id, topic_id, request_id, active=True)
    recovery_context = getattr(runtime_context_factory, "recovery_context", None)
    if recovery_context is not None:
        set_yadreno_admin_request_context(request_id, recovery_context)
    logger.info(
        "Yadreno Admin request accepted: admin=%s topic=%s request_id=%s satellite_type=%s server_ip=%s",
        telegram_id,
        topic_id,
        request_id,
        satellite_type,
        server_ip,
    )
    final_received = False
    installation_key = get_yadreno_admin_installation_key_id()
    try:
        while True:
            status_code, event = await _request_json(
                session,
                api_key,
                "GET",
                f"/api/v1/satellite/poll?request_id={request_id}&timeout=30",
                retry_policy="read_only",
                allow_no_content=True,
            )
            if get_yadreno_admin_installation_key_id() != installation_key:
                raise YadrenoAdminError('installation key changed while observing task', kind='outcome_unknown')
            if status_code == 204:
                continue
            if not event:
                raise YadrenoAdminError(agent_text('runtime.9ac210b01203'))

            if event.get("event") == "tool_call":
                if "request_id" in event and (type(event["request_id"]) is not int or event["request_id"] != request_id):
                    raise YadrenoAdminError("Tool call belongs to a different request", kind="protocol")
                image_request = None
                saved_result = None
                if (image_tools.uses_image(event.get('tool'), event.get('args'))
                        and event.get('satellite_type') == YADRENO_ADMIN_SATELLITE_TYPE
                        and event.get('skill_id', skill_id) == skill_id):
                    image_request = hub_images.ImageRequest.from_event(event, request_id, api_key, topic_id)
                    if (image_request and event.get('tool') == 'satellite_broadcast_editor'
                            and is_yadreno_admin_broadcast_topic(topic_id)):
                        from bot.utils.admin import can_use_yadreno_admin
                        if can_use_yadreno_admin(telegram_id):
                            saved_result = image_tools.stage_receipt(image_request, event)
                event = {**event, "request_id": request_id}
                tool_call_id = str(event.get("tool_call_id") or "")
                tool_started_here = False
                logger.info(
                    "Yadreno Admin tool_call: admin=%s topic=%s request_id=%s tool_call_id=%s tool=%s",
                    telegram_id,
                    topic_id,
                    request_id,
                    tool_call_id,
                    event.get("tool"),
                )
                if not tool_call_id:
                    tool_result = {
                        "result": "",
                        "error": "tool_call without tool_call_id",
                    }
                elif saved_result is not None:
                    tool_result = saved_result
                elif not mark_yadreno_admin_tool_call_started(request_id, tool_call_id):
                    tool_result = interrupted_tool_result(request_id, tool_call_id) or _runtime_tool_failure(agent_text('runtime.6a230a90c255'))
                else:
                    tool_started_here = True
                try:
                    if tool_started_here:
                        image_context = (dict(image_request=image_request, session=session, api_key=api_key)
                                         if image_request else {})
                        try:
                            tool_result = await _run_tool_call(
                                event, topic_id=topic_id, telegram_id=telegram_id,
                                hub_authenticated=True, expected_skill_id=skill_id, **image_context)
                        except (PermissionError, ValueError) as error:
                            tool_result = {"result": "", "error": str(error)}
                        except (OSError, RuntimeError) as error:
                            logger.warning("Local tool failed tool=%s kind=%s", event.get("tool"), type(error).__name__)
                            tool_result = _runtime_tool_failure("Local tool execution failed")
                    deferred_restart = bool(tool_result.pop("_deferred_restart", False))
                    tool_result_payload: dict[str, Any] = {
                        "request_id": request_id,
                        "tool_call_id": tool_call_id,
                        **_wire_tool_outcome(tool_result, event.get("tool", "")),
                    }
                    if runtime_context_supported and runtime_context_factory:
                        try:
                            tool_result_payload["runtime_context"] = (
                                runtime_context_factory()
                            )
                        except YaaPageBindingContextError as exc:
                            logger.warning(
                                "Omitting post-tool runtime_context for request %s "
                                "tool_call %s: %s",
                                request_id,
                                tool_call_id,
                                exc,
                            )
                    await _request_json(
                        session,
                        api_key,
                        "POST",
                        "/api/v1/satellite/tool_result",
                        json_payload=tool_result_payload,
                    )
                    guard_finalized = await finalize_core_guard(request_id, tool_call_id)
                    if tool_call_id:
                        clear_yadreno_admin_tool_call_started(request_id, tool_call_id)
                    if deferred_restart and guard_finalized:
                        await _schedule_deferred_self_restart(
                            secret_env=_validated_secret_env(event.get("args") or {}),
                        )
                finally:
                    if tool_started_here:
                        _clear_tool_runtime(request_id, tool_call_id)
                continue

            event_type = event.get("event")
            if event_type in {"status", "task_update"}:
                await _notify_progress(event, progress_callback)
                continue

            if event_type == "final":
                final = _final_from_event(request_id, event, api_key, topic_id)
                await finalize_core_guards_for_request(request_id)
                final_received = True
                return final

            raise YadrenoAdminError(agent_text('runtime.b6e00e336ce5', p0=f'{event}'))
    finally:
        if final_received:
            _clear_active_request(telegram_id, topic_id, request_id)


def _pin_dialog_context(topic_id, context):
    if not is_yadreno_admin_customization_topic(topic_id):
        return context
    from web_tools.customization import context_for_topic
    result = dict(context or {})
    result.setdefault('web_binding', context_for_topic(topic_id, target=result.get('web_target') if topic_id == 1004 else None))
    return result


def _check_dialog_generation(topic_id, context):
    if not is_yadreno_admin_customization_topic(topic_id):
        return
    from web_tools.project import ProjectStore
    current = ProjectStore().dialog(get_yadreno_admin_installation_key_id(), topic_id)
    if not context or context.get('web', {}).get('dialog_id') != current:
        raise YadrenoAdminError('The input belongs to a closed dialog', kind='hub_rejection')


async def _submit_dialog(send, *, telegram_id, api_key, topic_id, skill_id, context_factory,
                         admission_callback, capabilities, destination, sources=()):
    installation_key = get_yadreno_admin_installation_key_id()
    context = getattr(context_factory, 'recovery_context', None)
    _check_dialog_generation(topic_id, context)
    submission = {'telegram_id': telegram_id, 'topic_id': topic_id, 'context': context,
                  'capabilities': list(capabilities), 'skill_id': skill_id}
    images = hub_images.CAPABILITY in capabilities
    if images or sources:
        transfer = {'images': images, 'origin': HUB_URL, 'source_paths': [item['source_path'] for item in sources],
                    'destination': None if topic_id == YADRENO_ADMIN_WEB_TOPIC_ID else list(destination or (telegram_id, None))}
        if images and is_yadreno_admin_broadcast_topic(topic_id):
            from bot.adapters.telegram.context import build_telegram_execution_context
            from bot.services.broadcast_editor import ensure_broadcast_editor_stage
            execution = build_telegram_execution_context(telegram_id=telegram_id, request_id=uuid.uuid4().hex)
            stage, _ = ensure_broadcast_editor_stage(execution)
            transfer['generation'] = stage['generation']
        submission['transfer'] = transfer
    _, data = await send()
    if get_yadreno_admin_installation_key_id() != installation_key:
        raise YadrenoAdminError('installation key changed during admission', kind='outcome_unknown')
    _check_dialog_generation(topic_id, context)
    if not isinstance(data, dict):
        raise YadrenoAdminError('Hub task admission was not confirmed', kind='outcome_unknown')
    _validate_specialized_hub_response(data, skill_id)
    _raise_for_hub_rejection(data, 'task submission')
    request_id = _accepted_request_id(data, 'task submission')
    if 'transfer' in submission:
        submission['transfer']['origin'] = getattr(data, 'origin', HUB_URL)
    bind_yadreno_admin_request(topic_id, submission, request_id, installation_key_id=installation_key)
    lane = _lane_key(telegram_id, topic_id)
    _last_requests[lane] = _active_requests[lane] = request_id
    if admission_callback is not None:
        await admission_callback(request_id)
    return data


async def run_dialog(
    telegram_id: int,
    api_key: str,
    message: str,
    *,
    topic_id: int = YADRENO_ADMIN_CUSTOMIZATION_TOPIC_ID,
    skill_id: Optional[str] = None,
    runtime_context: Optional[dict[str, Any]] = None,
    progress_callback: Optional[ProgressCallback] = None,
    admission_callback: Callable[[int], Awaitable[None]] | None = None,
    destination: tuple[int, int | None] | None = None,
) -> YadrenoAdminFinal:
    """
    Performs a full cycle of dialogue with the Yadreno Admin agent.

    One installation/topic has one local observer. Hub owns task admission;
    a second local call fails immediately instead of waiting in a queue.
    """
    runtime_context = _pin_dialog_context(topic_id, runtime_context)
    key = _lane_key(telegram_id, topic_id)
    async with _request_locks[key]:
        timeout = aiohttp.ClientTimeout(total=70)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            effective_skill_id = yadreno_admin_skill_id_for_topic(topic_id, skill_id)
            negotiated_capabilities: set[str] = set()
            runtime_context_supported = await _negotiate_runtime_context_support(
                session,
                api_key,
                effective_skill_id,
                negotiated_capabilities,
            )
            server_ip = await _get_server_ip(session)
            core_changes_allowed = _core_policy_for_skill(effective_skill_id)
            runtime_context_factory = _runtime_context_factory_for_turn(
                telegram_id,
                topic_id,
                runtime_context,
            )
            agent_runtime_context = (
                None
                if effective_skill_id == YADRENO_ADMIN_BROADCAST_SKILL_ID
                else _build_runtime_context_or_error(runtime_context_factory)
            )
            payload: dict[str, Any] = {
                "message": message,
                "knowledge_version": KNOWLEDGE_VERSION,
                "server_ip": server_ip,
                "topic_id": topic_id,
                "skill_id": effective_skill_id,
                "capabilities": _capabilities_for_skill(
                    effective_skill_id,
                    runtime_context_supported=runtime_context_supported,
                    customization_tools_supported=(
                        CUSTOMIZATION_TOOLS_CAPABILITY in negotiated_capabilities
                    ),
                    file_edits_supported=FILE_EDITS_CAPABILITY in negotiated_capabilities,
                    secret_inputs_supported=SECRET_INPUTS_CAPABILITY in negotiated_capabilities,
                    image_files_supported=hub_images.CAPABILITY in negotiated_capabilities,
                ),
            }
            if CUSTOMIZATION_TOOLS_CAPABILITY in payload['capabilities']:
                payload['application_id'] = get_yadreno_admin_application_id()
            if runtime_context_supported:
                if agent_runtime_context is None:
                    raise YadrenoAdminError(
                        "Hub runtime-context negotiation invariant failed"
                    )
                payload["runtime_context"] = agent_runtime_context
            if core_changes_allowed is not None:
                payload["core_changes_allowed"] = core_changes_allowed
            process_data = await _submit_dialog(
                lambda: _request_json(session, api_key, 'POST', '/api/v1/satellite/process', json_payload=payload),
                telegram_id=telegram_id, api_key=api_key, topic_id=topic_id, skill_id=effective_skill_id,
                context_factory=runtime_context_factory, admission_callback=admission_callback,
                capabilities=payload['capabilities'], destination=destination,
            )
            if not process_data:
                raise YadrenoAdminError(agent_text('runtime.5c6f1cb09fb5'))

            _validate_specialized_hub_response(process_data, effective_skill_id)
            _raise_for_hub_rejection(process_data, "process request")

            request_id = _accepted_request_id(process_data, "process request")
            return await _poll_until_final(
                session,
                api_key,
                telegram_id=telegram_id,
                topic_id=topic_id,
                request_id=request_id,
                satellite_type=process_data.get("satellite_type"),
                server_ip=server_ip,
                progress_callback=progress_callback,
                runtime_context_supported=runtime_context_supported,
                runtime_context_factory=(
                    runtime_context_factory
                    if effective_skill_id != YADRENO_ADMIN_BROADCAST_SKILL_ID
                    else None
                ),
                skill_id=effective_skill_id,
            )


async def run_dialog_with_uploads(
    telegram_id: int,
    api_key: str,
    message: str,
    uploads: list[YadrenoAdminUpload],
    *,
    topic_id: int = YADRENO_ADMIN_CUSTOMIZATION_TOPIC_ID,
    skill_id: Optional[str] = None,
    runtime_context: Optional[dict[str, Any]] = None,
    progress_callback: Optional[ProgressCallback] = None,
    overflow_count: int = 0,
    admission_callback: Callable[[int], Awaitable[None]] | None = None,
    destination: tuple[int, int | None] | None = None,
) -> YadrenoAdminFinal:
    """Sends files to Yadreno Admin and waits for the final response from the agent."""
    if not uploads:
        return await run_dialog(
            telegram_id,
            api_key,
            message,
            topic_id=topic_id,
            skill_id=skill_id,
            runtime_context=runtime_context,
            progress_callback=progress_callback,
            admission_callback=admission_callback, destination=destination,
        )

    voices = [upload for upload in uploads if upload.audio_kind == "voice"]
    if len(voices) > 1:
        raise YadrenoAdminError("Only one voice command is allowed", kind="protocol")
    voice_upload = voices[0] if len(uploads) > 1 and voices else None
    ordered_uploads = [upload for upload in uploads if upload is not voice_upload]
    if voice_upload:
        ordered_uploads.append(voice_upload)
    try:
        sources = attachment_sources(ordered_uploads)
    except UploadLimitError as error:
        raise YadrenoAdminError("Upload limit exceeded", kind="upload_limit", details={"max_mb": 10}) from error
    except (ValueError, OSError) as error:
        raise YadrenoAdminError("Upload source unavailable", kind="upload_missing") from error

    runtime_context = _pin_dialog_context(topic_id, runtime_context)
    key = _lane_key(telegram_id, topic_id)
    async with _request_locks[key]:
        timeout = aiohttp.ClientTimeout(total=70)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            effective_skill_id = yadreno_admin_skill_id_for_topic(topic_id, skill_id)
            negotiated_capabilities: set[str] = set()
            runtime_context_supported = await _negotiate_runtime_context_support(
                session,
                api_key,
                effective_skill_id,
                negotiated_capabilities,
            )
            server_ip = await _get_server_ip(session)
            core_changes_allowed = _core_policy_for_skill(effective_skill_id)
            runtime_context_factory = _runtime_context_factory_for_turn(
                telegram_id,
                topic_id,
                runtime_context,
            )
            agent_runtime_context = (
                None
                if effective_skill_id == YADRENO_ADMIN_BROADCAST_SKILL_ID
                else _build_runtime_context_or_error(runtime_context_factory)
            )
            is_batch = len(uploads) > 1
            path = (
                "/api/v1/satellite/upload_batch"
                if is_batch
                else "/api/v1/satellite/upload"
            )
            fields: dict[str, str | int] = {
                "message": message,
                "knowledge_version": KNOWLEDGE_VERSION,
                "topic_id": topic_id,
                "server_ip": server_ip,
                "skill_id": effective_skill_id,
                "capabilities": ",".join(_capabilities_for_skill(
                    effective_skill_id,
                    runtime_context_supported=runtime_context_supported,
                    customization_tools_supported=(
                        CUSTOMIZATION_TOOLS_CAPABILITY in negotiated_capabilities
                    ),
                    file_edits_supported=FILE_EDITS_CAPABILITY in negotiated_capabilities,
                    secret_inputs_supported=SECRET_INPUTS_CAPABILITY in negotiated_capabilities,
                    image_files_supported=hub_images.CAPABILITY in negotiated_capabilities,
                )),
            }
            if CUSTOMIZATION_TOOLS_CAPABILITY in fields["capabilities"].split(","):
                fields['application_id'] = get_yadreno_admin_application_id()
            if runtime_context_supported:
                if agent_runtime_context is None:
                    raise YadrenoAdminError(
                        "Hub runtime-context negotiation invariant failed"
                    )
                fields["runtime_context"] = json.dumps(
                    agent_runtime_context,
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
            if core_changes_allowed is not None:
                fields["core_changes_allowed"] = "true" if core_changes_allowed else "false"
            if is_batch:
                fields["overflow_count"] = overflow_count
            elif uploads[0].audio_kind is not None:
                fields["audio_kind"] = uploads[0].audio_kind
            fields["attachment_sources"] = json.dumps(sources, ensure_ascii=False, separators=(",", ":"))
            upload_data = await _submit_dialog(
                lambda: _request_multipart(
                    session, api_key, path, fields=fields,
                    uploads=[upload for upload in uploads if upload is not voice_upload],
                    file_field='files' if is_batch else 'file',
                    **({'voice_upload': voice_upload} if voice_upload else {}),
                ),
                telegram_id=telegram_id, api_key=api_key, topic_id=topic_id, skill_id=effective_skill_id,
                context_factory=runtime_context_factory, admission_callback=admission_callback,
                capabilities=fields['capabilities'].split(','), destination=destination, sources=sources,
            )
            if not upload_data:
                raise YadrenoAdminError(agent_text('runtime.5f26aa5dc78f'))

            _validate_specialized_hub_response(upload_data, effective_skill_id)
            _raise_for_hub_rejection(upload_data, "upload request")

            request_id = _accepted_request_id(upload_data, "upload request")
            return await _poll_until_final(
                session,
                api_key,
                telegram_id=telegram_id,
                topic_id=topic_id,
                request_id=request_id,
                satellite_type=upload_data.get("satellite_type"),
                server_ip=server_ip,
                progress_callback=progress_callback,
                runtime_context_supported=runtime_context_supported,
                runtime_context_factory=(
                    runtime_context_factory
                    if effective_skill_id != YADRENO_ADMIN_BROADCAST_SKILL_ID
                    else None
                ),
                skill_id=effective_skill_id,
            )


async def resume_active_dialog(
    telegram_id: int,
    api_key: str,
    *,
    topic_id: int = YADRENO_ADMIN_CUSTOMIZATION_TOPIC_ID,
    progress_callback: Optional[ProgressCallback] = None,
    request_id: int | None = None,
) -> Optional[YadrenoAdminFinal]:
    """Restores polling of an active request after a local bot restart."""
    request_id = request_id or get_active_request_id(telegram_id, topic_id)
    if request_id is None:
        return None

    key = _lane_key(telegram_id, topic_id)
    async with _request_locks[key]:
        telegram_id = get_yadreno_admin_request_author(request_id) or telegram_id
        timeout = aiohttp.ClientTimeout(total=70)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            server_ip = await _get_server_ip(session)
            hub_status = await fetch_dialog_status(
                telegram_id,
                api_key,
                topic_id=topic_id,
                request_id=request_id,
            )
            if hub_status is None:
                return None
            if hub_status.status in {"idle", "completed"}:
                latest = await fetch_latest_dialog_event(telegram_id, api_key, topic_id=topic_id, request_id=request_id)
                return latest.final if latest else None
            if not hub_status.resume_allowed:
                raise YadrenoAdminError(
                    hub_status.response_text
                    or agent_text('runtime.4439c33e1420')
                )
            skill_id = yadreno_admin_skill_id_for_topic(topic_id)
            binding = image_receipts.get_image_binding(hub_images.key_id(api_key), request_id) or {}
            supported = RUNTIME_CONTEXT_CAPABILITY in binding.get("capabilities", ())
            context_factory = _runtime_context_factory_for_turn(
                telegram_id, topic_id, None,
                saved_context=get_yadreno_admin_request_context(request_id),
            )
            return await _poll_until_final(
                session,
                api_key,
                telegram_id=telegram_id,
                topic_id=topic_id,
                request_id=request_id,
                server_ip=server_ip,
                progress_callback=progress_callback,
                skill_id=skill_id,
                runtime_context_supported=supported,
                runtime_context_factory=context_factory if skill_id != YADRENO_ADMIN_BROADCAST_SKILL_ID else None,
            )


def _final_from_event(request_id, event, api_key, topic_id):
    if 'request_id' in event and (type(event['request_id']) is not int or event['request_id'] != request_id):
        raise YadrenoAdminError('final belongs to another request', kind='protocol')
    request, files, errors = hub_images.final_attachments(event, request_id, api_key, topic_id)
    return YadrenoAdminFinal(content=str(event.get('content') or ''), rich_markdown=event.get('rich_markdown'),
                             viewer_url=event.get('viewer_url'), request_id=request_id, attachments=files,
                             image_request=request, attachment_errors=errors)


def _latest_from_event(request_id: int, event: Optional[dict[str, Any]], *, api_key='', topic_id=YADRENO_ADMIN_CUSTOMIZATION_TOPIC_ID) -> YadrenoAdminLatest:
    """Converts a hub snapshot into a local structure without tool_call."""
    if not event:
        return YadrenoAdminLatest(request_id=request_id)

    event_type = str(event.get("event") or "")
    if event_type == "final":
        return YadrenoAdminLatest(
            request_id=request_id,
            event=event_type,
            final=_final_from_event(request_id, event, api_key, topic_id),
        )
    if event_type in {"status", "task_update"}:
        return YadrenoAdminLatest(
            request_id=request_id,
            event=event_type,
            progress=YadrenoAdminProgressEvent(
                event=event_type,
                content=str(event.get("content") or ""),
                slot=str(event.get("slot") or ""),
            ),
        )

    logger.warning(
        "Yadreno Admin latest ignored unsupported event: admin_request_id=%s event=%s",
        request_id,
        event_type,
    )
    return YadrenoAdminLatest(request_id=request_id)


def _status_from_data(
    request_id: Optional[int],
    data: Optional[dict[str, Any]],
) -> YadrenoAdminHubStatus:
    """Converts the hub /status response to a local structure."""
    if not data:
        return YadrenoAdminHubStatus(status="unsafe_unknown", request_id=request_id)
    status = str(data.get("status") or "unsafe_unknown")
    return YadrenoAdminHubStatus(
        status=status,
        response_text=str(data.get("response_text") or ""),
        request_id=data.get("request_id") or request_id,
        retry_after_sec=data.get("retry_after_sec"),
        local_tool_running=bool(data.get("local_tool_running")),
        local_tool_call_id=data.get("local_tool_call_id"),
        resume_allowed=status in {
            "running",
            "cancel_requested",
            "accepted_running",
        },
    )


def _latest_from_hub_status(
    request_id: int,
    hub_status: YadrenoAdminHubStatus,
) -> YadrenoAdminLatest:
    """Shows read-only /status as a progress event without running /poll."""
    return YadrenoAdminLatest(
        request_id=request_id,
        event="hub_status",
        progress=YadrenoAdminProgressEvent(
            event="status",
            content=hub_status.response_text,
            slot="hub_status",
        ),
        resume_allowed=hub_status.resume_allowed,
        hub_status=hub_status.status,
    )


async def fetch_dialog_status(
    telegram_id: int,
    api_key: str,
    *,
    topic_id: int = YADRENO_ADMIN_CUSTOMIZATION_TOPIC_ID,
    request_id: Optional[int] = None,
) -> Optional[YadrenoAdminHubStatus]:
    """Reads hub /status and applies secure local cleanup solutions."""
    installation_key = get_yadreno_admin_installation_key_id()
    request_id = request_id or get_active_request_id(telegram_id, topic_id) or get_last_request_id(
        telegram_id,
        topic_id,
    )
    if request_id is None:
        return None

    timeout = aiohttp.ClientTimeout(total=20)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        _, data = await _request_json(
            session,
            api_key,
            "GET",
            f"/api/v1/satellite/status?topic_id={topic_id}&request_id={request_id}",
            retry_policy="read_only",
        )
    if get_yadreno_admin_installation_key_id() != installation_key:
        raise YadrenoAdminError('installation key changed while reading task status', kind='outcome_unknown')
    hub_status = _status_from_data(request_id, data)
    if hub_status.status == "idle":
        _clear_active_request(telegram_id, topic_id, request_id)
    return hub_status


async def fetch_latest_dialog_event(
    telegram_id: int,
    api_key: str,
    *,
    topic_id: int = YADRENO_ADMIN_CUSTOMIZATION_TOPIC_ID,
    request_id: int | None = None,
) -> Optional[YadrenoAdminLatest]:
    """Reads the latest snapshot via /latest, without consuming /poll."""
    installation_key = get_yadreno_admin_installation_key_id()
    request_id = request_id or get_active_request_id(telegram_id, topic_id) or get_last_request_id(
        telegram_id,
        topic_id,
    )
    if request_id is None:
        return None

    hub_status = await fetch_dialog_status(
        telegram_id,
        api_key,
        topic_id=topic_id,
        request_id=request_id,
    )

    timeout = aiohttp.ClientTimeout(total=20)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        try:
            status_code, event = await _request_json(
                session,
                api_key,
                "GET",
                f"/api/v1/satellite/latest?request_id={request_id}",
                retry_policy="read_only",
                allow_no_content=True,
            )
        except YadrenoAdminError as exc:
            if exc.status_code != 404 or hub_status is None or hub_status.status != "idle":
                raise
            if get_yadreno_admin_installation_key_id() != installation_key:
                raise YadrenoAdminError("installation key changed while reading latest event", kind="outcome_unknown") from exc
            _clear_last_request(telegram_id, topic_id, request_id)
            return None
    if get_yadreno_admin_installation_key_id() != installation_key:
        raise YadrenoAdminError('installation key changed while reading latest event', kind='outcome_unknown')
    if status_code == 204:
        if hub_status is not None and hub_status.status == "idle":
            _clear_last_request(telegram_id, topic_id, request_id)
            return None
        if hub_status is not None and not hub_status.resume_allowed:
            return _latest_from_hub_status(request_id, hub_status)
        return YadrenoAdminLatest(
            request_id=request_id,
            resume_allowed=hub_status.resume_allowed if hub_status else True,
        )
    latest = _latest_from_event(request_id, event, api_key=api_key, topic_id=topic_id)
    if hub_status is not None and hub_status.status == "idle" and latest.final is None:
        _clear_last_request(telegram_id, topic_id, request_id)
        return None
    if hub_status is not None:
        latest.resume_allowed = hub_status.resume_allowed
    if latest.final is not None:
        _clear_active_request(telegram_id, topic_id, request_id)
    return latest


async def start_new_chat(
    telegram_id: int,
    api_key: str,
    *,
    topic_id: int = YADRENO_ADMIN_CUSTOMIZATION_TOPIC_ID,
    skill_id: Optional[str] = None,
) -> YadrenoAdminNewChatResult:
    """Asks the hub to close the active satellite session if the lane is free."""
    installation_key = get_yadreno_admin_installation_key_id()
    timeout = aiohttp.ClientTimeout(total=20)
    effective_skill_id = yadreno_admin_skill_id_for_topic(topic_id, skill_id)
    closing_dialog = None
    if is_yadreno_admin_customization_topic(topic_id):
        from web_tools.project import ProjectStore
        closing_dialog = ProjectStore().dialog(installation_key, topic_id)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        await _negotiate_runtime_context_support(session, api_key, effective_skill_id)
        payload: dict[str, Any] = {
            "topic_id": topic_id,
            "skill_id": effective_skill_id,
        }
        if effective_skill_id == YADRENO_ADMIN_BROADCAST_SKILL_ID:
            payload["capabilities"] = _capabilities_for_skill(effective_skill_id)
        _, data = await _request_json(
            session,
            api_key,
            "POST",
            "/api/v1/satellite/new_chat",
            json_payload=payload,
        )
    if get_yadreno_admin_installation_key_id() != installation_key:
        raise YadrenoAdminError('installation key changed during new chat', kind='outcome_unknown')
    if not data:
        raise YadrenoAdminError(agent_text('runtime.f7472c260b1c'))

    _validate_specialized_hub_response(data, effective_skill_id)
    result = YadrenoAdminNewChatResult(
        status=str(data.get("status") or ""),
        response_text=str(data.get("response_text") or ""),
        closed_session_id=data.get("closed_session_id"),
    )
    if result.status == "ok":
        if closing_dialog is not None and ProjectStore().dialog(installation_key, topic_id) != closing_dialog:
            return result
        _clear_active_request(telegram_id, topic_id)
        _clear_last_request(telegram_id, topic_id)
        if is_yadreno_admin_customization_topic(topic_id):
            from web_tools.project import ProjectStore
            ProjectStore().dialog(installation_key, topic_id, new=True, expected=closing_dialog)
    return result


async def cancel_active_dialog(
    telegram_id: int,
    api_key: str,
    *,
    topic_id: int = YADRENO_ADMIN_CUSTOMIZATION_TOPIC_ID,
) -> YadrenoAdminCancelResult:
    """Cancels an active admin request, if any."""
    installation_key = get_yadreno_admin_installation_key_id()
    request_id = get_active_request_id(telegram_id, topic_id)
    if request_id is None:
        return YadrenoAdminCancelResult(
            status="idle",
            response_text=agent_text('runtime.f3c5dba7b42e'),
        )

    local_diag = get_local_tool_diagnostics(request_id, topic_id)
    timeout = aiohttp.ClientTimeout(total=20)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        _, data = await _request_json(
            session,
            api_key,
            "POST",
            "/api/v1/satellite/cancel",
            json_payload={
                "request_id": request_id,
                "topic_id": topic_id,
                **local_diag,
            },
        )
    if get_yadreno_admin_installation_key_id() != installation_key:
        raise YadrenoAdminError('installation key changed during cancellation', kind='outcome_unknown')
    hub_status = _status_from_data(request_id, data)
    logger.info(
        "Yadreno Admin cancel result: admin=%s topic=%s request_id=%s status=%s",
        telegram_id,
        topic_id,
        request_id,
        hub_status.status,
    )
    if hub_status.status in {"orphan_cleared", "idle"}:
        _clear_active_request(telegram_id, topic_id)
        _clear_last_request(telegram_id, topic_id)
    return YadrenoAdminCancelResult(
        status=hub_status.status,
        response_text=hub_status.response_text,
        request_id=request_id,
        retry_after_sec=hub_status.retry_after_sec,
    )


async def _recover_one_active_dialog_on_startup(
    bot: Any,
    api_key: str,
    *,
    telegram_id: int,
    topic_id: int,
    request_id: int,
) -> None:
    """Checks one active request after restart and continues only live tasks."""
    from bot.utils.yadreno_admin_delivery import send_yadreno_admin_final
    from bot.adapters.telegram.context import build_telegram_execution_context
    from dataclasses import replace

    execution = build_telegram_execution_context(
        telegram_id=telegram_id, request_id=f"yaa:recovery:{topic_id}:{request_id}",
    )
    binding = image_receipts.get_image_binding(hub_images.key_id(api_key), request_id) or {}
    chat_id, thread_id = (binding.get('transfer', {}).get('destination') or (telegram_id, None))
    execution = replace(execution, source_metadata={**dict(execution.source_metadata), "chat_id": chat_id, "thread_id": thread_id or 0})
    try:
        hub_status = await fetch_dialog_status(
            telegram_id,
            api_key,
            topic_id=topic_id,
            request_id=request_id,
        )
        if hub_status is None or not hub_status.resume_allowed:
            if hub_status is not None and hub_status.status in {"idle", "completed"}:
                latest = await fetch_latest_dialog_event(
                    telegram_id,
                    api_key,
                    topic_id=topic_id,
                    request_id=request_id,
                )
                if latest is not None and latest.final is not None and topic_id != YADRENO_ADMIN_WEB_TOPIC_ID:
                    await send_yadreno_admin_final(bot, chat_id=chat_id, final=latest.final, topic_id=topic_id, execution=execution)
            logger.info(
                "Yadreno Admin startup recovery skipped: admin=%s topic=%s request_id=%s status=%s",
                telegram_id,
                topic_id,
                request_id,
                hub_status.status if hub_status else None,
            )
            return

        final = await resume_active_dialog(
            telegram_id,
            api_key,
            topic_id=topic_id,
            progress_callback=None,
            request_id=request_id,
        )
        if final is None or topic_id == YADRENO_ADMIN_WEB_TOPIC_ID:
            return
        await send_yadreno_admin_final(bot, chat_id=chat_id, final=final, topic_id=topic_id, execution=execution)
    except Exception as e:
        logger.warning(
            "Yadreno Admin startup recovery failed: admin=%s topic=%s request_id=%s error=%s",
            telegram_id,
            topic_id,
            request_id,
            e,
        )


def _start_recovery(coroutine):
    task = asyncio.create_task(coroutine)
    _startup_observers.add(task)
    task.add_done_callback(_startup_observers.discard)


async def recover_active_dialogs_on_startup(bot: Any) -> None:
    """Runs best-effort recovery of live Yadreno Admin tasks after a restart."""
    api_key = get_yadreno_admin_api_key()
    if not api_key:
        return
    active_requests = []
    for item in list_yadreno_admin_active_requests():
        topic = item["topic_id"]
        if is_yadreno_admin_customization_topic(topic) or is_yadreno_admin_broadcast_topic(topic):
            active_requests.append(item)
        else:
            clear_yadreno_admin_active_request_id(item["telegram_id"], topic, item["request_id"])
    installation = hub_images.key_id(api_key)
    for saved in image_receipts.pending_image_requests(installation):
        try:
            yadreno_admin_skill_id_for_topic(saved['topic_id'], saved['skill_id'])
        except YadrenoAdminError:
            continue
        request_id = saved['request_id']
        for file_id, entry in saved['final_images'].items():
            if entry['state'] == 'sending':
                image_receipts.transition_image_delivery(installation, request_id, file_id, 'sending', 'unknown')
        request = hub_images.ImageRequest.from_binding(request_id, api_key, saved['topic_id'])
        if request and any(entry['state'] == 'pending' for entry in saved['final_images'].values()):
            files = [hub_images.ImageAttachment.parse(entry['image']) for entry in saved['final_images'].values()]
            _start_recovery(hub_images.deliver_documents(bot, request, api_key, files))
    if not active_requests:
        return

    try:
        _hub_headers(api_key)
    except YadrenoAdminError as error:
        if error.kind != "configuration":
            raise
        from bot.adapters.telegram.context import build_telegram_execution_context
        from bot.utils.admin import can_use_yadreno_admin
        from bot.utils.text import send_media_or_text
        from bot.utils.yadreno_admin_pages import prepare_screen
        from bot.utils.yadreno_admin_pages import yadreno_page_data

        for telegram_id in sorted({
            int(item["telegram_id"])
            for item in active_requests
        }):
            try:
                if not can_use_yadreno_admin(telegram_id):
                    continue
                execution = build_telegram_execution_context(telegram_id=telegram_id, request_id=f"yaa:configuration:{telegram_id}")
                screen = prepare_screen("yaa_error_configuration", execution=execution,
                                        context={"data": yadreno_page_data(controls="chat")})
                await send_media_or_text(bot, chat_id=telegram_id, text=screen.text, reply_markup=screen.reply_markup)
            except Exception as delivery_error:
                logger.warning(
                    "Yadreno Admin configuration notice delivery failed: "
                    "admin=%s error=%s",
                    telegram_id,
                    delivery_error,
                )
        return

    for item in active_requests:
        _start_recovery(
            _recover_one_active_dialog_on_startup(
                bot,
                api_key,
                telegram_id=int(item["telegram_id"]),
                topic_id=int(item["topic_id"]),
                request_id=int(item["request_id"]),
            )
        )
