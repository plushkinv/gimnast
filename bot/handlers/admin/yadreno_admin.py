"""
Dialogue with the Yadreno Admin agent and the /yaa context command.
"""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.adapters.telegram.context import build_telegram_execution_context
from bot.adapters.telegram.page_delivery import answer_page
from bot.application.context import ExecutionContext
from bot.utils.datetime_format import format_datetime_for_display
from bot.utils.yadreno_admin_pages import yadreno_page_data
from bot.services.installation_build import (
    get_installation_build_status,
    is_core_changes_allowed,
    set_core_changes_allowed,
)
from bot.services.locale import installation_timezone
from bot.services.page_context import PageContext, get_page_context
from bot.services.customizer_uploads import (
    BoundedUploadBuffer, UploadLimitError, safe_filename, save_upload,
    MAX_BYTES as YADRENO_ADMIN_UPLOAD_MAX_BYTES, MAX_FILES as YADRENO_ADMIN_UPLOAD_MAX_FILES,
)
from bot.services.yadreno_admin_page_binding import (
    YaaPageBinding,
    clear_yaa_page_binding,
    get_yaa_page_binding,
    remember_yaa_page_binding,
)
from bot.services.yadreno_admin import (
    YADRENO_ADMIN_BROADCAST_TOPIC_ID,
    YADRENO_ADMIN_CHAT_TOPIC_ID,
    YADRENO_ADMIN_CUSTOMIZATION_TOPIC_ID,
    YADRENO_ADMIN_YAA_TOPIC_ID,
    YadrenoAdminError,
    YadrenoAdminFinal,
    YadrenoAdminLatest,
    YadrenoAdminProgressEvent,
    YadrenoAdminUpload,
    cancel_active_dialog,
    detect_public_server_ip,
    fetch_latest_dialog_event,
    get_active_request_id,
    is_local_request_active,
    normalize_yadreno_admin_api_key,
    run_dialog,
    run_dialog_with_uploads,
    resume_active_dialog,
    start_new_chat,
    yadreno_admin_message_storage_format,
)
from bot.states.admin_states import AdminStates
from bot.utils.admin import (
    can_assign_owner,
    can_customize,
    can_use_yadreno_admin as is_admin,
)
from bot.utils.page_renderer import (
    get_page_data,
    render_page,
)
from bot.utils.text import (
    escape_html,
    get_message_text_for_storage,
)
from bot.utils.yadreno_admin_errors import yadreno_admin_error_page
from bot.utils.yadreno_admin_delivery import (delivery_destination, edit_or_send_yadreno_admin_final,
                                             send_yadreno_admin_final)
from database.requests import (
    create_bot_database_backup,
    get_yadreno_admin_api_key,
    set_yadreno_admin_server_ip,
    set_yadreno_admin_api_key,
)

router = Router()

YADRENO_ADMIN_FSM_TOPIC_KEY = "yadreno_topic_id"
YADRENO_ADMIN_ALLOWED_TOPIC_IDS = frozenset({
    YADRENO_ADMIN_CHAT_TOPIC_ID,
    YADRENO_ADMIN_BROADCAST_TOPIC_ID,
    YADRENO_ADMIN_CUSTOMIZATION_TOPIC_ID,
    YADRENO_ADMIN_YAA_TOPIC_ID,
})
YADRENO_ADMIN_UPLOAD_MAX_MB = 10
YADRENO_ADMIN_ALBUM_DEBOUNCE_SEC = 1.0


@dataclass
class _YadrenoAlbumBuffer:
    """Short-lived Telegram media group buffer for one Yadreno Admin turn."""

    user_id: int
    topic_id: int
    api_key: str
    media_group_id: str
    first_message: Message
    messages: list[Message] = field(default_factory=list)
    flush_task: asyncio.Task | None = None


_yadreno_album_buffers: dict[tuple[int, int, str], _YadrenoAlbumBuffer] = {}
_yadreno_album_locks: dict[tuple[int, int, str], asyncio.Lock] = {}


async def _show_yadreno_error(
    target, error: YadrenoAdminError, admin_id: int, topic_id: int, *,
    execution: ExecutionContext, force_new: bool = False,
    cancelling: bool = False, broadcast: bool = False,
) -> None:
    page_key, detail = yadreno_admin_error_page(error, cancelling=cancelling)
    active = get_active_request_id(admin_id, topic_id=topic_id) is not None
    controls = (
        "chat" if error.kind == "configuration" else "broadcast" if broadcast
        else "agent" if active else "chat"
    )
    await render_page(target, page_key, context={"data": yadreno_page_data(
        topic_id, controls=controls, active_request=active,
        show_api_key_action=error.kind not in {"maintenance", "service_unavailable", "transport", "protocol", "outcome_unknown"},
        **detail,
    )}, force_new=force_new, execution=execution)


async def _show_yadreno_callback_error(callback: CallbackQuery, error: YadrenoAdminError, topic_id: int) -> None:
    execution = build_telegram_execution_context(callback)
    if error.kind == "configuration":
        await _show_yadreno_error(callback, error, callback.from_user.id, topic_id, execution=execution)
        await callback.answer()
        return
    page_key, detail = yadreno_admin_error_page(error)
    await answer_page(callback, page_key, context={"data": yadreno_page_data(topic_id, **detail)}, execution=execution, show_alert=True)


def _build_status_data(status: dict, can_toggle: bool, execution: ExecutionContext) -> dict:
    validation = status.get("last_validation") or {}
    return yadreno_page_data(
        YADRENO_ADMIN_CUSTOMIZATION_TOPIC_ID, controls="build",
        show_core_toggle=can_toggle, core_changes_allowed=bool(status.get("core_changes_allowed")),
        release=str(status.get("release") or ""), commit=str(status.get("short_commit") or ""),
        individual=status.get("mode") == "individual", tracked_core_changed=bool(status.get("tracked_core_changed")),
        base_release=str(status.get("base_release") or ""), base_commit=str(status.get("short_base_commit") or ""),
        commit_count_known=bool(status.get("user_commit_count_known")), commit_count=int(status.get("user_commit_count") or 0),
        validation_status=str(validation.get("status") or ""),
        validation_at=format_datetime_for_display(validation.get("at"), fallback="", timezone_name=execution.timezone),
        rollback_ready=bool(status.get("rollback_ready")),
    )


async def _deliver_final_response(
    message: Message, final: YadrenoAdminFinal, topic_id: int, *,
    execution: ExecutionContext, footer_page: str | None = None,
) -> Message:
    return await edit_or_send_yadreno_admin_final(
        message, final=final, topic_id=topic_id, execution=execution, footer_page=footer_page,
    )


def _callback_topic_id(data: str | None, prefix: str) -> int:
    """Read the explicit lane from a current callback."""
    action, separator, topic = (data or "").partition(":")
    if action != prefix or not separator or topic not in {"0", "1001", "1002", "1003", "1004"}:
        raise ValueError("invalid assistant callback")
    return int(topic)


def _existing_message_html(message: Message) -> str:
    """Return the current message body while preserving Telegram HTML."""
    formatted = (
        getattr(message, "html_text", None)
        or getattr(message, "html_caption", None)
    )
    if formatted:
        return formatted
    plain = getattr(message, "text", None) or getattr(message, "caption", None)
    return escape_html(plain) if plain else ""


async def _show_idle_agent_controls(message: Message, topic_id: int, *, execution: ExecutionContext) -> None:
    """Replace a stale cancel button after the request has already completed."""
    await render_page(message, "yaa_idle", context={"data": yadreno_page_data(topic_id, controls="broadcast" if topic_id == YADRENO_ADMIN_BROADCAST_TOPIC_ID else "agent", active_request=False, body=_existing_message_html(message))}, execution=execution)


def _normalize_yadreno_topic_id(raw_topic_id: Any) -> int:
    """Returns the resolved topic_id of the agent chat."""
    try:
        topic_id = int(raw_topic_id)
    except (TypeError, ValueError):
        return YADRENO_ADMIN_CHAT_TOPIC_ID
    if topic_id in YADRENO_ADMIN_ALLOWED_TOPIC_IDS:
        return topic_id
    return YADRENO_ADMIN_CHAT_TOPIC_ID


async def _activate_yadreno_chat_lane(
    state: FSMContext,
    topic_id: int = YADRENO_ADMIN_CHAT_TOPIC_ID,
) -> int:
    """Transfers the administrator to the agent chat and remembers the active lane."""
    normalized_topic_id = _normalize_yadreno_topic_id(topic_id)
    await state.set_state(AdminStates.yadreno_chat)
    await state.update_data(**{YADRENO_ADMIN_FSM_TOPIC_KEY: normalized_topic_id})
    return normalized_topic_id


async def _current_yadreno_chat_topic_id(state: FSMContext) -> int:
    """Reads the agent's active chat lane from FSM."""
    data = await state.get_data()
    return _normalize_yadreno_topic_id(data.get(YADRENO_ADMIN_FSM_TOPIC_KEY))


class _YadrenoProgressRenderer:
    """Edits intermediate Yadreno Admin events in the current chat."""

    def __init__(self, anchor: Message, topic_id: int = YADRENO_ADMIN_CHAT_TOPIC_ID, *, execution: ExecutionContext):
        self.execution = execution
        self._anchor = anchor
        self._topic_id = topic_id
        self._live_status_message: Message | None = anchor
        self._status_messages: dict[str, Message] = {}
        self._task_message: Message | None = None
        self._last_live_status_content = ""

    @property
    def final_target(self) -> Message:
        """The message to be replaced with the final response."""
        return self._live_status_message or self._anchor

    async def handle(self, event: YadrenoAdminProgressEvent) -> None:
        """Shows status/task_update and continues polling."""
        if event.event == "status":
            await self._show_status(event)
            return
        if event.event == "task_update":
            await self._show_task_update(event)

    async def _show_status(self, event: YadrenoAdminProgressEvent) -> None:
        slot = event.slot or "status"
        is_live_status = slot in {"status", "heartbeat"}

        if is_live_status:
            self._last_live_status_content = event.content
            target = self._live_status_message or self._anchor
            updated = await render_page(target, "yaa_progress", context={"data": yadreno_page_data(self._topic_id, controls="agent", content=event.content)}, execution=self.execution)
            if updated is None:
                return
            self._live_status_message = updated
            self._status_messages[slot] = updated
            if self._task_message is None:
                self._anchor = updated
            return

        target = self._status_messages.get(slot)
        force_new = target is None
        if target is None:
            target = self._live_status_message or self._anchor

        updated = await render_page(target, "yaa_progress", context={"data": yadreno_page_data(self._topic_id, controls="agent", content=event.content)}, execution=self.execution, force_new=force_new)
        if updated is not None:
            self._status_messages[slot] = updated

    async def _show_task_update(self, event: YadrenoAdminProgressEvent) -> None:
        if self._task_message is not None:
            updated = await render_page(self._task_message, "yaa_progress", context={"data": yadreno_page_data(self._topic_id, controls="agent", content=event.content, is_task=True)}, execution=self.execution)
            if updated is not None:
                self._task_message = updated
            return

        target = self._live_status_message or self._anchor
        self._task_message = await render_page(target, "yaa_progress", context={"data": yadreno_page_data(self._topic_id, controls="agent", content=event.content, is_task=True)}, execution=self.execution)
        if self._task_message is None:
            return
        self._anchor = self._task_message
        updated = await render_page(self._task_message, "yaa_progress", context={"data": yadreno_page_data(self._topic_id, controls="agent", content=self._last_live_status_content)}, execution=self.execution, force_new=True)
        if updated is None:
            return
        self._live_status_message = updated
        self._status_messages["status"] = self._live_status_message
        self._status_messages["heartbeat"] = self._live_status_message

    async def delete_progress_messages(self) -> None:
        """Removes all renderer progress messages without crashing the script."""
        messages = [
            self._anchor,
            self._task_message,
            self._live_status_message,
            *self._status_messages.values(),
        ]
        seen: set[int] = set()
        for msg in messages:
            if msg is None:
                continue
            message_id = getattr(msg, "message_id", None)
            key = int(message_id) if message_id is not None else id(msg)
            if key in seen:
                continue
            seen.add(key)
            try:
                await msg.delete()
            except Exception:
                pass


async def _show_yadreno_entry(target: Message | CallbackQuery, state: FSMContext) -> None:
    """Shows the key setup screen or opens chat mode."""
    execution = build_telegram_execution_context(target)
    api_key = get_yadreno_admin_api_key()
    message = target.message if isinstance(target, CallbackQuery) else target
    if not api_key:
        await state.clear()
        await render_page(target, "yaa_no_key", context={"data": yadreno_page_data(0, controls="no_key")}, execution=execution)
        return

    await _activate_yadreno_chat_lane(state, YADRENO_ADMIN_CHAT_TOPIC_ID)
    await render_page(target, "yaa_intro", context={"data": yadreno_page_data(YADRENO_ADMIN_CHAT_TOPIC_ID, controls="chat")}, execution=execution)


async def _show_yadreno_customization_entry(
    target: Message | CallbackQuery,
    state: FSMContext,
) -> None:
    """Open the separate customization lane."""
    execution = build_telegram_execution_context(target)
    api_key = get_yadreno_admin_api_key()
    message = target.message if isinstance(target, CallbackQuery) else target
    if not api_key:
        await state.clear()
        await render_page(target, "yaa_no_key", context={"data": yadreno_page_data(0, controls="no_key")}, execution=execution)
        return

    await _activate_yadreno_chat_lane(state, YADRENO_ADMIN_CUSTOMIZATION_TOPIC_ID)
    owner_can_toggle_core = can_assign_owner(target.from_user.id)
    core_changes_allowed = (
        await asyncio.to_thread(is_core_changes_allowed)
        if owner_can_toggle_core
        else False
    )
    await render_page(target, "yaa_customization", context={"data": yadreno_page_data(YADRENO_ADMIN_CUSTOMIZATION_TOPIC_ID, controls="customization", show_core_toggle=owner_can_toggle_core, core_changes_allowed=core_changes_allowed)}, execution=execution)


@router.callback_query(F.data == "admin_yadreno")
async def show_yadreno_admin(callback: CallbackQuery, state: FSMContext):
    """Opens the Yadreno Admin section."""
    if not is_admin(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return
    await callback.answer()
    await _show_yadreno_entry(callback, state)


@router.callback_query(F.data == "admin_yadreno_customization")
async def show_yadreno_customization(callback: CallbackQuery, state: FSMContext):
    """Open the separate customization section."""
    if not is_admin(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return
    await callback.answer()
    await _show_yadreno_customization_entry(callback, state)


@router.callback_query(F.data == "admin_yadreno_build_status")
async def show_yadreno_build_status(callback: CallbackQuery):
    """Show the compact standard/individual status without private inventory."""
    execution = build_telegram_execution_context(callback)
    if not is_admin(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return
    status = await asyncio.to_thread(get_installation_build_status)
    await render_page(callback.message, "yaa_build_status", context={"data": _build_status_data(status, can_assign_owner(callback.from_user.id), execution)}, execution=execution)
    await callback.answer()


@router.callback_query(F.data == "admin_yadreno_core_toggle")
async def toggle_yadreno_core_permission(callback: CallbackQuery):
    """Disable immediately or require an explicit warning confirmation to enable."""
    execution = build_telegram_execution_context(callback)
    if not (
        can_customize(callback.from_user.id)
        and can_assign_owner(callback.from_user.id)
    ):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return
    status = await asyncio.to_thread(get_installation_build_status)
    if status.get("core_changes_allowed"):
        await asyncio.to_thread(set_core_changes_allowed, False)
        refreshed = await asyncio.to_thread(get_installation_build_status)
        await render_page(callback.message, "yaa_build_status", context={"data": _build_status_data(refreshed, True, execution)}, execution=execution)
        await answer_page(callback, "yaa_core_disabled_notice")
        return
    await render_page(callback.message, "yaa_core_warning", context={"data": yadreno_page_data(YADRENO_ADMIN_CUSTOMIZATION_TOPIC_ID, controls="warning")}, execution=execution)
    await callback.answer()


@router.callback_query(F.data == "admin_yadreno_core_enable_confirm")
async def confirm_yadreno_core_permission(callback: CallbackQuery):
    """Enable future individual core changes after the owner-visible warning."""
    execution = build_telegram_execution_context(callback)
    if not (
        can_customize(callback.from_user.id)
        and can_assign_owner(callback.from_user.id)
    ):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return
    await asyncio.to_thread(set_core_changes_allowed, True)
    status = await asyncio.to_thread(get_installation_build_status)
    await render_page(callback.message, "yaa_build_status", context={"data": _build_status_data(status, True, execution)}, execution=execution)
    await answer_page(callback, "yaa_core_enabled_notice")


@router.callback_query(F.data.regexp(r"^admin_yadreno_new_chat:(?:0|100[1-4])$"))
async def start_yadreno_new_chat(callback: CallbackQuery, state: FSMContext):
    """Opens a new chat if the agent is not currently busy."""
    execution = build_telegram_execution_context(callback)
    if not is_admin(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return

    api_key = get_yadreno_admin_api_key()
    if not api_key:
        await callback.answer()
        await _show_yadreno_entry(callback, state)
        return

    topic_id = _callback_topic_id(callback.data, "admin_yadreno_new_chat")
    try:
        result = await start_new_chat(
            callback.from_user.id,
            api_key,
            topic_id=topic_id,
        )
    except YadrenoAdminError as e:
        await _show_yadreno_callback_error(callback, e, topic_id)
        return

    if result.status != "ok":
        await answer_page(callback, "yaa_busy_notice", context={"data": {"detail": result.response_text}}, show_alert=True)
        return

    if topic_id == YADRENO_ADMIN_YAA_TOPIC_ID:
        clear_yaa_page_binding(callback.from_user.id, topic_id)
    await _activate_yadreno_chat_lane(state, topic_id)
    await render_page(callback.message, "yaa_new_chat", context={"data": yadreno_page_data(topic_id, controls="chat")}, execution=execution)
    await answer_page(callback, "yaa_new_chat_notice")


@router.callback_query(F.data.regexp(r"^admin_yadreno_cancel:(?:0|100[1-4])$"))
async def cancel_yadreno_dialog_button(callback: CallbackQuery):
    """Cancels an active agent request from a button."""
    execution = build_telegram_execution_context(callback)
    if not is_admin(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return

    api_key = get_yadreno_admin_api_key()
    if not api_key:
        await answer_page(callback, "yaa_key_required_notice", show_alert=True)
        return

    topic_id = _callback_topic_id(callback.data, "admin_yadreno_cancel")
    if get_active_request_id(callback.from_user.id, topic_id=topic_id) is None:
        await _show_idle_agent_controls(callback.message, topic_id, execution=execution)
        await answer_page(callback, "yaa_idle_notice", show_alert=False)
        return

    try:
        cancel_result = await cancel_active_dialog(
            callback.from_user.id,
            api_key,
            topic_id=topic_id,
        )
    except YadrenoAdminError as e:
        await _show_yadreno_callback_error(callback, e, topic_id)
        return

    if cancel_result.status == "idle":
        await _show_idle_agent_controls(callback.message, topic_id, execution=execution)
        await answer_page(callback, "yaa_idle_notice", show_alert=False)
        return

    if cancel_result.status == "orphan_cleared":
        await render_page(callback.message, "yaa_orphan_cleared", context={"data": yadreno_page_data(topic_id, controls="chat")}, execution=execution)
        await answer_page(callback, "yaa_orphan_cleared_notice")
        return

    if cancel_result.status == "unsafe_unknown":
        await render_page(callback.message, "yaa_unsafe_unknown", context={"data": yadreno_page_data(topic_id, controls="agent", content=cancel_result.response_text)}, execution=execution)
        await answer_page(callback, "yaa_lock_retained_notice", show_alert=True)
        return

    if cancel_result.status in {"orphan_suspected", "orphan_confirmed"}:
        await render_page(callback.message, "yaa_orphan_check", context={"data": yadreno_page_data(topic_id, controls="agent", content=cancel_result.response_text)}, execution=execution)
        await answer_page(callback, "yaa_cancel_retry_notice", show_alert=True)
        return

    await render_page(callback.message, "yaa_cancelling", context={"data": yadreno_page_data(topic_id, controls="agent")}, execution=execution)
    await answer_page(callback, "yaa_cancel_sent_notice")


@router.callback_query(F.data.regexp(r"^admin_yadreno_nudge:(?:0|100[1-4])$"))
async def nudge_yadreno_dialog(callback: CallbackQuery):
    """Shows the latest snapshot via /latest without consuming polling."""
    execution = build_telegram_execution_context(callback)
    if not is_admin(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return

    api_key = get_yadreno_admin_api_key()
    if not api_key:
        await answer_page(callback, "yaa_key_required_notice", show_alert=True)
        return

    topic_id = _callback_topic_id(callback.data, "admin_yadreno_nudge")
    try:
        latest = await fetch_latest_dialog_event(
            callback.from_user.id,
            api_key,
            topic_id=topic_id,
        )
    except YadrenoAdminError as e:
        await _show_yadreno_callback_error(callback, e, topic_id)
        return

    if latest is None:
        await _show_idle_agent_controls(callback.message, topic_id, execution=execution)
        await answer_page(callback, "yaa_idle_notice", show_alert=False)
        return

    if latest.final is not None:
        await _deliver_final_response(callback.message, latest.final, topic_id, execution=execution)
        await answer_page(callback, "yaa_updated_notice")
        return

    if latest.progress is None:
        active_request_id = get_active_request_id(
            callback.from_user.id,
            topic_id=topic_id,
        )
        if latest.resume_allowed and active_request_id is not None and not is_local_request_active(
            callback.from_user.id,
            topic_id=topic_id,
        ):
            await answer_page(callback, "yaa_recovering_notice")
            progress = _YadrenoProgressRenderer(callback.message, topic_id=topic_id, execution=execution)
            try:
                final = await resume_active_dialog(
                    callback.from_user.id,
                    api_key,
                    topic_id=topic_id,
                    progress_callback=progress.handle,
                    request_id=latest.request_id,
                )
            except YadrenoAdminError as e:
                await _show_yadreno_error(progress.final_target, e, callback.from_user.id, topic_id, execution=execution)
                return
            if final is not None:
                await _deliver_final_response(progress.final_target, final, topic_id, execution=execution)
                return
        await answer_page(callback, "yaa_no_updates_notice", show_alert=False)
        return

    active_request_id = get_active_request_id(
        callback.from_user.id,
        topic_id=topic_id,
    )
    if latest.resume_allowed and latest.final is None and active_request_id is not None and not is_local_request_active(
        callback.from_user.id,
        topic_id=topic_id,
    ):
        await answer_page(callback, "yaa_recovering_notice")
        progress = _YadrenoProgressRenderer(await render_page(callback.message, "yaa_progress", context={"data": yadreno_page_data(topic_id, controls="agent", content=latest.progress.content, is_task=latest.progress.event == "task_update", active_request=active_request_id is not None, is_hub_status=latest.event == "hub_status", orphaned=latest.hub_status in {"orphan_suspected", "orphan_confirmed"}, unsafe=latest.hub_status == "unsafe_unknown")}, execution=execution) or callback.message, topic_id=topic_id, execution=execution)
        try:
            final = await resume_active_dialog(
                callback.from_user.id,
                api_key,
                topic_id=topic_id,
                progress_callback=progress.handle,
                request_id=latest.request_id,
            )
        except YadrenoAdminError as e:
            await _show_yadreno_error(progress.final_target, e, callback.from_user.id, topic_id, execution=execution)
            return
        if final is not None:
            await _deliver_final_response(progress.final_target, final, topic_id, execution=execution)
            return

    await render_page(callback.message, "yaa_progress", context={"data": yadreno_page_data(topic_id, controls="agent", content=latest.progress.content, is_task=latest.progress.event == "task_update", active_request=active_request_id is not None, is_hub_status=latest.event == "hub_status", orphaned=latest.hub_status in {"orphan_suspected", "orphan_confirmed"}, unsafe=latest.hub_status == "unsafe_unknown")}, execution=execution)
    await answer_page(callback, "yaa_updated_notice")


@router.callback_query(F.data == "admin_yadreno_set_key")
async def start_yadreno_key_input(callback: CallbackQuery, state: FSMContext):
    """Switches the administrator to api_key input mode."""
    execution = build_telegram_execution_context(callback)
    if not is_admin(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return

    await state.set_state(AdminStates.yadreno_waiting_api_key)
    await state.update_data(
        yadreno_editing_message=callback.message,
        yadreno_editing_message_id=callback.message.message_id,
    )
    await render_page(callback.message, "yaa_key_prompt", context={"data": yadreno_page_data(0, controls="key")}, execution=execution)
    await callback.answer()


@router.message(AdminStates.yadreno_waiting_api_key, F.text, ~F.text.startswith('/'))
async def save_yadreno_key(message: Message, state: FSMContext):
    """Saves the api_key and returns the administrator to the chat."""
    execution = build_telegram_execution_context(message)
    if not is_admin(message.from_user.id):
        return

    raw_api_key = get_message_text_for_storage(message, 'plain')
    try:
        api_key = normalize_yadreno_admin_api_key(raw_api_key)
    except ValueError:
        api_key = None

    data = await state.get_data()
    editing_message = data.get('yadreno_editing_message')

    try:
        await message.delete()
    except Exception:
        pass

    if api_key is None:
        await render_page(editing_message or message, "yaa_key_invalid", context={"data": yadreno_page_data(0, controls="key")}, execution=execution, force_new=editing_message is None)
        return

    set_yadreno_admin_api_key(api_key)
    server_ip = await detect_public_server_ip(use_cache=False)
    set_yadreno_admin_server_ip(server_ip)

    await _activate_yadreno_chat_lane(state, YADRENO_ADMIN_CHAT_TOPIC_ID)
    target = editing_message or message
    await render_page(target, "yaa_key_saved", context={"data": yadreno_page_data(YADRENO_ADMIN_CHAT_TOPIC_ID, controls="chat", server_ip=server_ip)}, execution=execution, force_new=editing_message is None)


@router.message(Command("cancel"), AdminStates.yadreno_chat)
async def cancel_yadreno_dialog(message: Message, state: FSMContext):
    """Cancels the current agent request."""
    execution = build_telegram_execution_context(message)
    if not is_admin(message.from_user.id):
        return
    topic_id = await _current_yadreno_chat_topic_id(state)
    api_key = get_yadreno_admin_api_key()
    if not api_key:
        await render_page(message, "yaa_no_key", context={"data": yadreno_page_data(0, controls="no_key")}, execution=execution, force_new=True)
        return

    try:
        cancelled = await cancel_active_dialog(
            message.from_user.id,
            api_key,
            topic_id=topic_id,
        )
    except YadrenoAdminError as e:
        await _show_yadreno_error(message, e, message.from_user.id, topic_id, execution=execution, cancelling=True, force_new=True)
        return

    request_active = get_active_request_id(
        message.from_user.id,
        topic_id=topic_id,
    ) is not None
    await render_page(message, "yaa_cancel_state", context={"data": yadreno_page_data(topic_id, controls="agent", active_request=request_active)}, execution=execution, force_new=True)


@router.message(AdminStates.yadreno_chat, F.text, ~F.text.startswith('/'))
async def handle_yadreno_chat_message(message: Message, state: FSMContext):
    """Sends an admin message to the agent and displays the response."""
    execution = build_telegram_execution_context(message)
    if not is_admin(message.from_user.id):
        return

    topic_id = await _current_yadreno_chat_topic_id(state)
    api_key = get_yadreno_admin_api_key()
    if not api_key:
        await render_page(message, "yaa_no_key", context={"data": yadreno_page_data(0, controls="no_key")}, execution=execution, force_new=True)
        return

    text = _message_prompt_text(message, topic_id)
    thinking = await render_page(message, "yaa_thinking", context={"data": yadreno_page_data(topic_id, controls="agent")}, execution=execution, force_new=True)
    progress = _YadrenoProgressRenderer(thinking or message, topic_id=topic_id, execution=execution)
    bound_page, bound_page_before = _capture_bound_yaa_page_state(
        message.from_user.id,
        topic_id,
    )
    try:
        final = await run_dialog(
            message.from_user.id,
            api_key,
            text,
            topic_id=topic_id,
            progress_callback=progress.handle,
            destination=delivery_destination(execution),
        )
        await _complete_telegram_turn(progress, final, message.from_user.id, bound_page, bound_page_before, topic_id,
                                      execution=execution)
    except YadrenoAdminError as e:
        await _show_yadreno_error(progress.final_target, e, message.from_user.id, topic_id, execution=execution)


def _serialize_for_compare(data: Any) -> str:
    """Serializes the page structure for before/after comparison."""
    return json.dumps(data, ensure_ascii=False, sort_keys=True, default=str)


def _get_yaa_editable_state(
    page_key: str,
    *,
    locale: str = 'ru',
    variant_key: str = 'default',
) -> dict[str, Any]:
    """Returns the state, changing which should redraw the /yaa screen."""
    state: dict[str, Any] = {
        'page': get_page_data(page_key, locale=locale, variant_key=variant_key),
        'default_timezone': installation_timezone(),
        'locale': locale,
        'variant_key': variant_key,
    }
    return state


def _capture_bound_yaa_page_state(
    telegram_id: int,
    topic_id: int,
) -> tuple[YaaPageBinding | None, str | None]:
    """Capture editable state only when this lane has an active /yaa binding."""
    binding = get_yaa_page_binding(telegram_id, topic_id)
    if binding is None:
        return None, None
    return (
        binding,
        _serialize_for_compare(_get_yaa_editable_state(
            binding.page_key,
            locale=binding.locale,
            variant_key=binding.variant_key,
        )),
    )


async def _complete_telegram_turn(progress, final, telegram_id, binding, before, topic_id, *, execution, footer_page=None):
    target = progress.final_target
    if await _rerender_bound_yaa_page_if_changed(progress, telegram_id, binding, before, topic_id):
        if getattr(final, "image_request", None):
            await send_yadreno_admin_final(target.bot, chat_id=target.chat.id, final=final,
                                          topic_id=topic_id, execution=execution)
        return
    await _deliver_final_response(target, final, topic_id=topic_id, execution=execution, footer_page=footer_page)


async def _rerender_bound_yaa_page_if_changed(
    progress: _YadrenoProgressRenderer,
    telegram_id: int,
    binding: YaaPageBinding | None,
    before: str | None,
    topic_id: int = YADRENO_ADMIN_YAA_TOPIC_ID,
) -> bool:
    """Rerender the pinned Telegram page once after a completed changed turn."""
    if before is None or binding is None:
        return False
    after_state = (
        _get_yaa_editable_state(
            binding.page_key,
            locale=binding.locale,
            variant_key=binding.variant_key,
        )
    )
    after = _serialize_for_compare(after_state)
    if before == after:
        return False

    await progress.delete_progress_messages()
    page_context = binding.page_context()
    previous_context = get_page_context(telegram_id)
    rendered = await render_page(
        page_context.message,
        page_key=page_context.page_key,
        route_key=page_context.route_key,
        visibility=page_context.base_visibility,
        context=page_context.base_context,
        text_replacements=page_context.base_text_replacements,
        prepend_buttons=page_context.base_prepend_buttons,
        append_buttons=page_context.base_append_buttons,
        locale=page_context.locale,
        variant_key=page_context.variant_key,
        media_policy=page_context.media_policy,
        runtime_media=page_context.runtime_media,
        runtime_media_type=page_context.runtime_media_type,
        execution=progress.execution,
    )
    if rendered is None:
        return False
    return _refresh_yaa_binding_after_rerender(
        telegram_id, topic_id, binding, rendered, previous_context,
    )


def _refresh_yaa_binding_after_rerender(
    telegram_id: int,
    topic_id: int,
    previous: YaaPageBinding,
    rendered: Message,
    previous_context: PageContext | None,
) -> bool:
    """Pins the fresh base/effective snapshot produced by the rerender."""
    latest = get_page_context(telegram_id)
    if (
        latest is None
        or latest is previous_context
        or latest.page_key != previous.page_key
        or latest.route_key != previous.route_key
        or latest.message is not rendered
    ):
        return False
    remember_yaa_page_binding(
        telegram_id,
        topic_id,
        latest,
        backup_path=previous.backup_path,
        attachment=previous.attachment,
    )
    return True


def _safe_upload_filename(raw_name: str | None, fallback: str) -> str:
    """Returns a safe filename without directories."""
    return safe_filename(raw_name, fallback)


def _is_gif_document(document: Any | None) -> bool:
    """Checks if a Telegram document is a GIF animation."""
    if document is None:
        return False
    mime_type = (getattr(document, "mime_type", None) or "").lower()
    file_name = (getattr(document, "file_name", None) or "").lower()
    return mime_type == "image/gif" or file_name.endswith(".gif")


def _is_metadata_only_media(message: Message) -> bool:
    """Returns True for videos/GIFs that are not downloaded by the agent."""
    return bool(message.video or message.animation or _is_gif_document(message.document))


def _message_upload_size(message: Message) -> int | None:
    """Returns the size of an uploadable attachment without a get_file() request."""
    if message.photo:
        return getattr(message.photo[-1], "file_size", None)
    if message.document:
        return getattr(message.document, "file_size", None)
    audio = getattr(message, "voice", None) or getattr(message, "audio", None)
    if audio:
        return getattr(audio, "file_size", None)
    return None


def _ensure_upload_size_allowed(message: Message) -> None:
    """Rejects uploadable files larger than the local limit before get_file()."""
    size_bytes = _message_upload_size(message)
    if size_bytes is None or size_bytes <= YADRENO_ADMIN_UPLOAD_MAX_BYTES:
        return

    raise YadrenoAdminError("Upload exceeds the supported file size", kind="upload_limit", details={"max_mb": YADRENO_ADMIN_UPLOAD_MAX_MB})


def _message_upload_meta(message: Message) -> tuple[str, str, str] | None:
    """Gets file_id, name and MIME only for uploadable photo/document."""
    if message.photo:
        photo = message.photo[-1]
        filename = f"photo_{message.message_id}.jpg"
        return photo.file_id, filename, "image/jpeg"

    document = message.document
    if document:
        if _is_gif_document(document):
            return None
        filename = _safe_upload_filename(
            document.file_name,
            f"document_{message.message_id}",
        )
        content_type = document.mime_type or "application/octet-stream"
        return document.file_id, filename, content_type

    audio = getattr(message, "voice", None) or getattr(message, "audio", None)
    if audio:
        return audio.file_id, safe_filename(getattr(audio, "file_name", None), f"audio_{message.message_id}.ogg"), (audio.mime_type or "audio/ogg")

    return None


async def _download_yadreno_upload(message: Message) -> list[YadrenoAdminUpload]:
    """Downloads the Telegram attachment to a temporary file for the upload API."""
    meta = _message_upload_meta(message)
    if meta is None:
        return []

    file_id, filename, content_type = meta
    _ensure_upload_size_allowed(message)
    try:
        telegram_file = await message.bot.get_file(file_id)
    except TelegramBadRequest as e:
        if "file is too big" in str(e).lower():
            raise YadrenoAdminError("Upload exceeds the supported file size", kind="upload_limit", details={"max_mb": YADRENO_ADMIN_UPLOAD_MAX_MB}) from e
        raise YadrenoAdminError("Telegram file download failed", kind="upload_failed") from e
    if not telegram_file.file_path:
        raise YadrenoAdminError("Telegram returned no file path", kind="upload_missing")
    try:
        with BoundedUploadBuffer() as buffer:
            await message.bot.download_file(telegram_file.file_path, destination=buffer)
            payload = buffer.getvalue()
        return [save_upload(payload, filename=filename, content_type=content_type,
                            audio_kind="voice" if getattr(message, "voice", None) else
                            "recording" if getattr(message, "audio", None) else None)]
    except UploadLimitError as error:
        raise YadrenoAdminError("Upload exceeds the supported file size", kind="upload_limit", details={"max_mb": YADRENO_ADMIN_UPLOAD_MAX_MB}) from error
    except (OSError, ValueError, TelegramBadRequest) as error:
        raise YadrenoAdminError("Telegram file download failed", kind="upload_failed") from error


def _extract_yaa_attachment_data(message: Message) -> dict[str, str] | None:
    """Returns the compact data of a file attached to /yaa."""
    if message.photo:
        photo = message.photo[-1]
        return {
            "media_type": "photo",
            "telegram_file_id": photo.file_id,
            "page_media_type": "photo",
            "usage": "ready_bot_api_file_id",
        }

    if message.video:
        video = message.video
        return {
            "media_type": "video",
            "telegram_file_id": video.file_id,
            "file_name": getattr(video, "file_name", None) or "",
            "mime_type": getattr(video, "mime_type", None) or "",
            "page_media_type": "video",
            "usage": "ready_bot_api_file_id",
            "analysis_supported": "false",
        }

    if message.animation:
        animation = message.animation
        return {
            "media_type": "animation",
            "telegram_file_id": animation.file_id,
            "file_name": getattr(animation, "file_name", None) or "",
            "mime_type": getattr(animation, "mime_type", None) or "",
            "page_media_type": "animation",
            "usage": "ready_bot_api_file_id",
            "analysis_supported": "false",
        }

    document = message.document
    if document and _is_gif_document(document):
        return {
            "media_type": "animation",
            "telegram_file_id": document.file_id,
            "file_name": document.file_name or "",
            "mime_type": document.mime_type or "",
            "page_media_type": "animation",
            "usage": "ready_bot_api_file_id",
            "analysis_supported": "false",
        }

    if document and (document.mime_type or "").startswith("image/"):
        return {
            "media_type": "image_document",
            "telegram_file_id": document.file_id,
            "file_name": document.file_name or "",
            "mime_type": document.mime_type or "",
            "page_media_type": "document",
            "usage": "ready_bot_api_file_id",
        }

    if document:
        return {
            "media_type": "document",
            "telegram_file_id": document.file_id,
            "file_name": document.file_name or "",
            "mime_type": document.mime_type or "",
            "page_media_type": "document",
            "usage": "ready_bot_api_file_id",
        }

    return None


def _extract_chat_attachment_context(message: Message) -> str:
    """Returns the context of a Telegram attachment for a regular Yadreno Admin chat."""
    if message.photo:
        photo = message.photo[-1]
        return (
            "\n\nК сообщению прикреплено изображение Telegram:\n"
            "- media_type: photo\n"
            f"- telegram_file_id: {photo.file_id}\n"
            "- Если пользователь просит поставить или заменить медиа страницы, "
            "можно использовать этот telegram_file_id как значение page_variants.image_custom и записать page_variants.media_type_custom='photo'. "
            "Если пользователь просит анализ, анализируй загруженный файл.\n"
        )

    if message.video:
        video = message.video
        return (
            "\n\nК сообщению прикреплено видео Telegram:\n"
            "- media_type: video\n"
            f"- telegram_file_id: {video.file_id}\n"
            f"- file_name: {getattr(video, 'file_name', None) or ''}\n"
            f"- mime_type: {getattr(video, 'mime_type', None) or ''}\n"
            "- analysis_supported: false\n"
            "- Если пользователь просит поставить или заменить медиа страницы, "
            "можно использовать этот telegram_file_id как значение page_variants.image_custom и записать page_variants.media_type_custom='video'. "
            "Видео не скачивается и не загружается на анализ; если нужен анализ, попроси скриншот или текстовое описание.\n"
        )

    if message.animation:
        animation = message.animation
        return (
            "\n\nК сообщению прикреплена GIF/animation Telegram:\n"
            "- media_type: animation\n"
            f"- telegram_file_id: {animation.file_id}\n"
            f"- file_name: {getattr(animation, 'file_name', None) or ''}\n"
            f"- mime_type: {getattr(animation, 'mime_type', None) or ''}\n"
            "- analysis_supported: false\n"
            "- Если пользователь просит поставить или заменить медиа страницы, "
            "можно использовать этот telegram_file_id как значение page_variants.image_custom и записать page_variants.media_type_custom='animation'. "
            "GIF/animation не скачивается и не загружается на анализ; если нужен анализ, попроси скриншот или текстовое описание.\n"
        )

    document = message.document
    if document and _is_gif_document(document):
        return (
            "\n\nК сообщению прикреплена GIF/animation Telegram как document:\n"
            "- media_type: animation\n"
            f"- telegram_file_id: {document.file_id}\n"
            f"- file_name: {document.file_name or ''}\n"
            f"- mime_type: {document.mime_type or ''}\n"
            "- analysis_supported: false\n"
            "- Если пользователь просит поставить или заменить медиа страницы, "
            "можно использовать этот telegram_file_id как значение page_variants.image_custom и записать page_variants.media_type_custom='animation'. "
            "GIF/animation не скачивается и не загружается на анализ; если нужен анализ, попроси скриншот или текстовое описание.\n"
        )

    if document and (document.mime_type or "").startswith("image/"):
        return (
            "\n\nК сообщению прикреплён image-документ Telegram:\n"
            "- media_type: image_document\n"
            f"- telegram_file_id: {document.file_id}\n"
            f"- file_name: {document.file_name or ''}\n"
            f"- mime_type: {document.mime_type or ''}\n"
            "- Если пользователь просит поставить или заменить медиа страницы, "
            "можно использовать этот telegram_file_id как значение page_variants.image_custom и записать page_variants.media_type_custom='document'. "
            "Если пользователь просит анализ, анализируй загруженный файл.\n"
        )

    if document:
        return (
            "\n\nК сообщению прикреплён документ Telegram:\n"
            "- media_type: document\n"
            f"- telegram_file_id: {document.file_id}\n"
            f"- file_name: {document.file_name or ''}\n"
            f"- mime_type: {document.mime_type or ''}\n"
            "- Для медиа страницы можно использовать этот telegram_file_id как значение "
            "page_variants.image_custom и записать page_variants.media_type_custom='document'. "
            "Если пользователь просит анализ, анализируй загруженный файл.\n"
        )

    return ""


def _yadreno_album_key(message: Message, topic_id: int) -> tuple[int, int, str]:
    """Build a stable key for one Telegram media group in one chat lane."""
    return (
        int(message.from_user.id),
        topic_id,
        str(message.media_group_id),
    )


def _yadreno_album_lock(key: tuple[int, int, str]) -> asyncio.Lock:
    """Return the per-album lock without creating locks outside the event loop."""
    lock = _yadreno_album_locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _yadreno_album_locks[key] = lock
    return lock


def _message_prompt_text(message: Message, topic_id: int) -> str:
    """Return the topic-appropriate prompt or caption from Telegram."""
    return get_message_text_for_storage(
        message,
        yadreno_admin_message_storage_format(topic_id),
    ).strip()


def _build_yadreno_album_prompt(messages: list[Message], topic_id: int) -> str:
    """Build one agent prompt from a Telegram media group."""
    prompt = next(
        (
            text
            for msg in messages
            if (text := _message_prompt_text(msg, topic_id))
        ),
        "",
    )
    if not prompt:
        prompt = "Проанализируй приложенные изображения и файлы."
        if all(_is_metadata_only_media(msg) for msg in messages):
            prompt = (
                "Пользователь прислал медиа без скачивания. "
                "Используй только Telegram metadata ниже; содержимое видео/GIF не анализируется."
            )

    contexts: list[str] = []
    for index, msg in enumerate(messages, 1):
        context = _extract_chat_attachment_context(msg)
        if context:
            contexts.append(f"\n\n--- Attachment {index} ---{context}")
    return f"{prompt}{''.join(contexts)}"


async def _handle_yadreno_chat_album_item(
    message: Message,
    topic_id: int,
    api_key: str,
) -> None:
    """Buffer one media-group item and schedule a single Yadreno Admin turn."""
    key = _yadreno_album_key(message, topic_id)
    lock = _yadreno_album_lock(key)
    async with lock:
        buffer = _yadreno_album_buffers.get(key)
        if buffer is None:
            buffer = _YadrenoAlbumBuffer(
                user_id=message.from_user.id,
                topic_id=topic_id,
                api_key=api_key,
                media_group_id=str(message.media_group_id),
                first_message=message,
            )
            _yadreno_album_buffers[key] = buffer
        buffer.api_key = api_key
        buffer.messages.append(message)
        if buffer.flush_task and not buffer.flush_task.done():
            buffer.flush_task.cancel()
        buffer.flush_task = asyncio.create_task(_flush_yadreno_album_after_delay(key))


async def _flush_yadreno_album_after_delay(key: tuple[int, int, str]) -> None:
    """Flush one buffered Telegram album after the debounce window."""
    try:
        await asyncio.sleep(YADRENO_ADMIN_ALBUM_DEBOUNCE_SEC)
    except asyncio.CancelledError:
        return

    lock = _yadreno_album_locks.get(key)
    if lock is None:
        return
    async with lock:
        buffer = _yadreno_album_buffers.pop(key, None)

    if buffer is None:
        return

    try:
        await _process_yadreno_album_buffer(buffer)
    finally:
        if key not in _yadreno_album_buffers:
            _yadreno_album_locks.pop(key, None)


async def _process_yadreno_album_buffer(buffer: _YadrenoAlbumBuffer) -> None:
    """Download uploadable album files and run one Yadreno Admin request."""
    execution = build_telegram_execution_context(buffer.first_message)
    prompt = _build_yadreno_album_prompt(buffer.messages, buffer.topic_id)
    bound_page, bound_page_before = _capture_bound_yaa_page_state(
        buffer.user_id,
        buffer.topic_id,
    )
    thinking = await render_page(buffer.first_message, "yaa_upload_album", context={"data": yadreno_page_data(buffer.topic_id, controls="agent")}, execution=execution, force_new=True)
    progress = _YadrenoProgressRenderer(thinking or buffer.first_message, topic_id=buffer.topic_id, execution=execution)

    uploads: list[YadrenoAdminUpload] = []
    overflow_count = 0
    download_errors: list[YadrenoAdminError] = []
    metadata_only = any(_is_metadata_only_media(msg) for msg in buffer.messages)

    try:
        for msg in buffer.messages:
            if _message_upload_meta(msg) is None:
                continue
            if len(uploads) >= YADRENO_ADMIN_UPLOAD_MAX_FILES:
                overflow_count += 1
                continue
            try:
                uploads.extend(await _download_yadreno_upload(msg))
            except YadrenoAdminError as e:
                download_errors.append(e)

        if download_errors:
            prompt = (
                f"{prompt}\n\nНекоторые файлы альбома не удалось скачать:\n"
                + "\n".join(f"- {error}" for error in download_errors[:3])
            )
        if overflow_count:
            prompt = (
                f"{prompt}\n\nНе скачано файлов сверх локального лимита: "
                f"{overflow_count}."
            )

        if uploads:
            final = await run_dialog_with_uploads(
                buffer.user_id,
                buffer.api_key,
                prompt,
                uploads,
                topic_id=buffer.topic_id,
                progress_callback=progress.handle,
                destination=delivery_destination(execution),
                overflow_count=overflow_count,
            )
        elif metadata_only:
            final = await run_dialog(
                buffer.user_id,
                buffer.api_key,
                prompt,
                topic_id=buffer.topic_id,
                progress_callback=progress.handle,
                destination=delivery_destination(execution),
            )
        elif download_errors:
            raise download_errors[0]
        else:
            raise YadrenoAdminError("No supported upload found", kind="upload_empty")

        await _complete_telegram_turn(progress, final, buffer.user_id, bound_page, bound_page_before, buffer.topic_id,
                                      execution=execution)
    except YadrenoAdminError as e:
        await _show_yadreno_error(progress.final_target, e, buffer.user_id, buffer.topic_id, execution=execution)


def _extract_yaa_task_html(message: Message, command: CommandObject) -> str:
    """Extracts the command argument, preserving Telegram HTML and custom emoji."""
    formatted_message = get_message_text_for_storage(message, "html")
    command_text = f"{command.prefix}{command.command}"
    if command.mention:
        command_text += f"@{command.mention}"

    if formatted_message.startswith(command_text):
        return formatted_message[len(command_text):].strip()
    return (command.args or "").strip()


async def _handle_broadcast_yaa(
    message: Message,
    state: FSMContext,
    *,
    api_key: str,
    task_html: str,
) -> None:
    """Open a fresh topic-1003 editor session from the broadcast screen."""
    from bot.services.broadcast_editor import (
        ensure_broadcast_editor_stage,
        stage_local_broadcast_photo,
    )
    execution = build_telegram_execution_context(message)
    try:
        uploads = await _download_yadreno_upload(message)
    except YadrenoAdminError as error:
        await _show_yadreno_error(message, error, message.from_user.id, YADRENO_ADMIN_BROADCAST_TOPIC_ID, execution=execution, broadcast=True, force_new=True)
        return
    await asyncio.to_thread(ensure_broadcast_editor_stage, execution)
    if message.photo:
        staged_photo = await asyncio.to_thread(
            stage_local_broadcast_photo,
            execution,
            message.photo[-1].file_id,
        )
        if staged_photo.get("status") != "ok":
            await render_page(message, "yaa_broadcast_photo_conflict", context={"data": yadreno_page_data(YADRENO_ADMIN_BROADCAST_TOPIC_ID, controls="broadcast")}, execution=execution, force_new=True)
            return
    try:
        new_chat = await start_new_chat(
            message.from_user.id,
            api_key,
            topic_id=YADRENO_ADMIN_BROADCAST_TOPIC_ID,
        )
    except YadrenoAdminError as error:
        await _show_yadreno_error(message, error, message.from_user.id, YADRENO_ADMIN_BROADCAST_TOPIC_ID, execution=execution, broadcast=True, force_new=True)
        return
    if new_chat.status != "ok":
        await render_page(message, "yaa_broadcast_busy", context={"data": yadreno_page_data(YADRENO_ADMIN_BROADCAST_TOPIC_ID, controls="broadcast", content=new_chat.response_text)}, execution=execution, force_new=True)
        return

    await _activate_yadreno_chat_lane(state, YADRENO_ADMIN_BROADCAST_TOPIC_ID)
    prompt = (
        "Команда администратора в контекстном редакторе рассылок. "
        "Служебный контекст безопасной поверхности:\n"
        + json.dumps(
            {
                "surface": "admin.broadcast",
                "task_format": "telegram_html",
                "task_html": task_html,
                "changes": "stage_only",
                "send_requires_local_confirmation": True,
                "audience_contract": {
                    "version": 1,
                    "audience": "all_available_users",
                    "available_filters": [],
                    "audience_is_editable": False,
                    "zero_recipients_blocks_launch": True,
                },
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
    )
    status_message = await render_page(message, "yaa_broadcast_preparing", context={"data": yadreno_page_data(YADRENO_ADMIN_BROADCAST_TOPIC_ID, controls="agent")}, execution=execution, force_new=True)
    progress = _YadrenoProgressRenderer(status_message or message, topic_id=YADRENO_ADMIN_BROADCAST_TOPIC_ID, execution=execution)
    try:
        await message.delete()
    except TelegramBadRequest:
        pass
    try:
        if uploads:
            final = await run_dialog_with_uploads(
                message.from_user.id,
                api_key,
                prompt,
                uploads,
                topic_id=YADRENO_ADMIN_BROADCAST_TOPIC_ID,
                progress_callback=progress.handle,
                destination=delivery_destination(execution),
            )
        else:
            final = await run_dialog(
                message.from_user.id,
                api_key,
                prompt,
                topic_id=YADRENO_ADMIN_BROADCAST_TOPIC_ID,
                progress_callback=progress.handle,
                destination=delivery_destination(execution),
            )
    except YadrenoAdminError as error:
        await _show_yadreno_error(progress.final_target, error, message.from_user.id, YADRENO_ADMIN_BROADCAST_TOPIC_ID, execution=execution, broadcast=True)
        return
    await _deliver_final_response(progress.final_target, final, YADRENO_ADMIN_BROADCAST_TOPIC_ID, execution=execution, footer_page="yaa_footer_broadcast")


@router.message(Command("yaa", "yaan"))
async def handle_yaa_command(message: Message, command: CommandObject, state: FSMContext):
    """Administrator context command from a user page."""
    execution = build_telegram_execution_context(message)
    if not is_admin(message.from_user.id):
        return

    get_state = getattr(state, "get_state", None)
    current_state = await get_state() if callable(get_state) else None
    is_broadcast_surface = current_state == AdminStates.broadcast_menu.state
    task_html = _extract_yaa_task_html(message, command)
    if not (command.args or "").strip():
        await render_page(message, "yaa_command_prompt", context={"data": yadreno_page_data(0, controls="none", broadcast_surface=is_broadcast_surface)}, execution=execution, force_new=True)
        return

    api_key = get_yadreno_admin_api_key()
    if not api_key:
        await render_page(message, "yaa_no_key", context={"data": yadreno_page_data(0, controls="no_key")}, execution=execution, force_new=True)
        return

    if is_broadcast_surface:
        await _handle_broadcast_yaa(
            message,
            state,
            api_key=api_key,
            task_html=task_html,
        )
        return

    page_context = get_page_context(message.from_user.id)
    if not page_context:
        await render_page(message, "yaa_page_context_missing", context={"data": yadreno_page_data(0, controls="none")}, execution=execution, force_new=True)
        return

    try:
        uploads = await _download_yadreno_upload(message)
    except YadrenoAdminError as error:
        await _show_yadreno_error(message, error, message.from_user.id, YADRENO_ADMIN_YAA_TOPIC_ID, execution=execution, force_new=True)
        return

    try:
        backup_path = await asyncio.to_thread(create_bot_database_backup)
    except Exception as e:
        await render_page(message, "yaa_backup_failed", context={"data": yadreno_page_data(0, controls="none", detail=str(e))}, execution=execution, force_new=True)
        return

    before = _serialize_for_compare(_get_yaa_editable_state(
        page_context.page_key,
        locale=getattr(page_context, 'locale', 'ru'),
        variant_key=getattr(page_context, 'variant_key', 'default'),
    ))
    attachment = _extract_yaa_attachment_data(message)
    if command.command.casefold() == "yaan":
        try:
            reset = await start_new_chat(message.from_user.id, api_key, topic_id=YADRENO_ADMIN_YAA_TOPIC_ID)
        except YadrenoAdminError as error:
            await _show_yadreno_error(message, error, message.from_user.id, YADRENO_ADMIN_YAA_TOPIC_ID, execution=execution, force_new=True)
            return
        if reset.status != "ok":
            await render_page(message, "yaa_error_request", context={"data": yadreno_page_data(YADRENO_ADMIN_YAA_TOPIC_ID, controls="chat", detail=reset.response_text)}, execution=execution, force_new=True)
            return
        clear_yaa_page_binding(message.from_user.id, YADRENO_ADMIN_YAA_TOPIC_ID)
    binding = remember_yaa_page_binding(
        message.from_user.id,
        YADRENO_ADMIN_YAA_TOPIC_ID,
        page_context,
        backup_path=backup_path,
        attachment=attachment,
    )
    await _activate_yadreno_chat_lane(state, YADRENO_ADMIN_YAA_TOPIC_ID)
    status_message = await render_page(message, "yaa_working", context={"data": yadreno_page_data(YADRENO_ADMIN_YAA_TOPIC_ID, controls="agent")}, execution=execution, force_new=True)
    progress = _YadrenoProgressRenderer(status_message or message, topic_id=YADRENO_ADMIN_YAA_TOPIC_ID, execution=execution)
    try:
        await message.delete()
    except Exception:
        pass

    try:
        if uploads:
            final = await run_dialog_with_uploads(
                message.from_user.id,
                api_key,
                task_html,
                uploads,
                topic_id=YADRENO_ADMIN_YAA_TOPIC_ID,
                progress_callback=progress.handle,
                destination=delivery_destination(execution),
            )
        else:
            final = await run_dialog(
                message.from_user.id,
                api_key,
                task_html,
                topic_id=YADRENO_ADMIN_YAA_TOPIC_ID,
                progress_callback=progress.handle,
                destination=delivery_destination(execution),
            )
    except YadrenoAdminError as e:
        await _show_yadreno_error(progress.final_target, e, message.from_user.id, YADRENO_ADMIN_YAA_TOPIC_ID, execution=execution)
        return

    await _complete_telegram_turn(progress, final, message.from_user.id, binding, before, YADRENO_ADMIN_YAA_TOPIC_ID,
                                  execution=execution, footer_page="yaa_footer_page")


@router.message(AdminStates.yadreno_chat, F.photo | F.document | F.video | F.animation | F.voice | F.audio)
async def handle_yadreno_chat_attachment(message: Message, state: FSMContext):
    """Sends a photo, video, GIF or document to Yadreno Admin."""
    execution = build_telegram_execution_context(message)
    if not is_admin(message.from_user.id):
        return

    topic_id = await _current_yadreno_chat_topic_id(state)
    bound_page, bound_page_before = _capture_bound_yaa_page_state(
        message.from_user.id,
        topic_id,
    )
    if topic_id == YADRENO_ADMIN_BROADCAST_TOPIC_ID and message.photo:
        from bot.services.broadcast_editor import stage_local_broadcast_photo

        staged_photo = await asyncio.to_thread(
            stage_local_broadcast_photo,
            build_telegram_execution_context(message),
            message.photo[-1].file_id,
        )
        if staged_photo.get("status") != "ok":
            await render_page(message, "yaa_broadcast_photo_stale", context={"data": yadreno_page_data(YADRENO_ADMIN_BROADCAST_TOPIC_ID, controls="broadcast")}, execution=execution, force_new=True)
            return
    api_key = get_yadreno_admin_api_key()
    if not api_key:
        await render_page(message, "yaa_no_key", context={"data": yadreno_page_data(0, controls="no_key")}, execution=execution, force_new=True)
        return

    if message.media_group_id:
        await _handle_yadreno_chat_album_item(message, topic_id, api_key)
        return

    raw_prompt = _message_prompt_text(message, topic_id)
    metadata_only = _is_metadata_only_media(message)
    attachment_context = _extract_chat_attachment_context(message)
    if metadata_only and not raw_prompt:
        await render_page(message, "yaa_metadata_task_required", context={"data": yadreno_page_data(topic_id, controls="chat")}, execution=execution, force_new=True)
        return

    prompt = raw_prompt
    if not prompt:
        if topic_id == YADRENO_ADMIN_BROADCAST_TOPIC_ID and message.photo:
            prompt = (
                "Используй приложенное изображение как новое фото рассылки, "
                "проанализируй его и подготовь подходящую подпись."
            )
        else:
            prompt = (
                "Проанализируй приложенное изображение."
                if message.photo
                else "Проанализируй приложенный файл."
            )
    prompt = f"{prompt}{attachment_context}"
    thinking = await render_page(message, "yaa_upload", context={"data": yadreno_page_data(topic_id, controls="agent", metadata_only=metadata_only)}, execution=execution, force_new=True)
    progress = _YadrenoProgressRenderer(thinking or message, topic_id=topic_id, execution=execution)

    uploads: list[YadrenoAdminUpload] = []
    try:
        uploads = await _download_yadreno_upload(message)
        if uploads:
            final = await run_dialog_with_uploads(
                message.from_user.id,
                api_key,
                prompt,
                uploads,
                topic_id=topic_id,
                progress_callback=progress.handle,
                destination=delivery_destination(execution),
            )
        elif metadata_only:
            final = await run_dialog(
                message.from_user.id,
                api_key,
                prompt,
                topic_id=topic_id,
                progress_callback=progress.handle,
                destination=delivery_destination(execution),
            )
        else:
            raise YadrenoAdminError("No supported upload found", kind="upload_empty")
        await _complete_telegram_turn(progress, final, message.from_user.id, bound_page, bound_page_before, topic_id,
                                      execution=execution)
    except YadrenoAdminError as e:
        await _show_yadreno_error(progress.final_target, e, message.from_user.id, topic_id, execution=execution)
