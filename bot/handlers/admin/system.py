"""
Handlers for the “Bot Settings” section.

Manage updating, stopping the bot and editing texts.
"""
import asyncio
import logging
import os
import secrets
import sys
import time
from datetime import datetime
from pathlib import Path
from aiogram import Router, F
from aiogram.types import CallbackQuery, Message, FSInputFile
from aiogram.fsm.context import FSMContext
from aiogram.filters import Command

from config import GITHUB_REPO_URL
from bot.adapters.telegram.page_delivery import answer_page
from bot.utils.page_renderer import render_page
from bot.utils.yadreno_admin_pages import render_screen
from bot.utils.datetime_format import format_datetime_for_display
from bot.application.context import ExecutionContext
from bot.adapters.telegram.context import build_telegram_execution_context
from bot.extensions.runtime_context import extension_execution_context
from bot.utils.admin import (
    can_customize,
    can_manage_extensions,
    can_manage_system as is_admin,
    can_manage_updates,
    can_use_yadreno_admin,
    can_view_system,
)
from bot.utils.git_utils import (
    get_current_branch,
    get_remote_url,
    set_remote_url,
    check_for_updates,
    get_last_commit_info,
    get_previous_commits_info,
)
from bot.version import BOT_COMMIT, BOT_RELEASE
from bot.utils.yadreno_admin_pages import yadreno_page_data
from bot.services.yadreno_admin import (
    YADRENO_ADMIN_CUSTOMIZATION_TOPIC_ID,
    YadrenoAdminError,
    YadrenoAdminUpload,
    run_dialog_with_uploads,
)
from bot.services.update_rollback import (
    SchedulingResult,
    UpdateRollbackError,
    get_current_version_identity,
    get_installation_update_policy,
    get_rollback_point,
    list_rollback_points,
    schedule_admin_update,
    schedule_admin_rollback,
)
from bot.states.admin_states import AdminStates
from database.requests import get_yadreno_admin_api_key, set_setting

logger = logging.getLogger(__name__)

from bot.utils.text import get_message_text_for_storage
from bot.utils.update_block import (
    get_blocked_message,
    is_update_blocked,
    try_unblock,
)

router = Router()


def _can_open_bot_settings(telegram_id: int) -> bool:
    return any(
        check(telegram_id)
        for check in (can_use_yadreno_admin, is_admin, can_manage_updates, can_customize, can_view_system, can_manage_extensions)
    )


def _can_send_logs_to_yadreno(telegram_id: int) -> bool:
    return can_view_system(telegram_id) and can_use_yadreno_admin(telegram_id)


_EXTENSION_UI_TOKENS: dict[str, dict[str, object]] = {}
_EXTENSION_UI_TOKEN_TTL_SECONDS = 3600.0


# ============================================================================
# MAIN SETTINGS MENU
# ============================================================================

@router.callback_query(F.data == "admin_bot_settings")
async def show_bot_settings(callback: CallbackQuery, state: FSMContext):
    """Shows the bot settings menu."""
    if not _can_open_bot_settings(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return

    await render_page(callback, "admin_bot_settings", execution=build_telegram_execution_context(callback))
    await callback.answer()




@router.callback_query(F.data == "admin_extensions_diagnostics")
async def show_extensions_diagnostics(callback: CallbackQuery, state: FSMContext):
    """Shows diagnostics and loader controls for custom extensions."""
    if not can_manage_extensions(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return

    await _render_extensions_diagnostics_screen(callback)
    await callback.answer()


@router.callback_query(F.data.in_({"admin_extensions_set:0", "admin_extensions_set:1"}))
async def set_extensions_loading(callback: CallbackQuery, state: FSMContext):
    """Persists the custom extension loader state for the next bot start."""
    if not can_manage_extensions(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return

    target_enabled = callback.data.rsplit(':', 1)[1] == '1'
    from bot.utils.custom_extensions import CUSTOM_EXTENSIONS_ENABLED_SETTING

    set_setting(CUSTOM_EXTENSIONS_ENABLED_SETTING, '1' if target_enabled else '0')
    logger.info(
        "Custom extension loading %s by admin %s; applies on next bot start",
        'enabled' if target_enabled else 'disabled',
        callback.from_user.id,
    )
    await _render_extensions_diagnostics_screen(callback)
    await answer_page(callback, "extension_loading_saved")


async def _render_extensions_diagnostics_screen(target) -> None:
    """Project bounded diagnostics into the editable administrator page."""
    from bot.utils.custom_extensions import get_custom_extensions_diagnostics

    from bot.services.installation_build import is_core_changes_allowed

    data = _extensions_diagnostics_data(get_custom_extensions_diagnostics())
    data["core_changes_allowed"] = is_core_changes_allowed()
    await render_page(
        target, "admin_extensions_diagnostics",
        context={"data": data},
        execution=build_telegram_execution_context(target),
    )


@router.callback_query(F.data.startswith("admin_ext_op_review:"))
async def review_extension_operation(callback: CallbackQuery):
    if not can_manage_extensions(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return
    from bot.extensions.operations import get_operation_for_review

    execution = build_telegram_execution_context(callback)
    try:
        operation = get_operation_for_review(callback.data.split(":", 1)[1], execution=execution)
    except ValueError:
        operation = None
    if operation is None:
        await answer_page(callback, "system_action_unavailable", show_alert=True)
        return
    await render_page(callback, "admin_extension_operation_review", execution=execution,
                      context={"data": {**operation, "unknown": operation["status"] == "unknown"}})
    await callback.answer()


@router.callback_query(F.data.startswith("admin_ext_op_retry:"))
async def retry_reviewed_extension_operation(callback: CallbackQuery):
    if not can_manage_extensions(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return
    from bot.extensions.operations import allow_operation_retry

    try:
        _, operation_id, attempt = callback.data.split(":")
        changed = allow_operation_retry(operation_id, expected_attempt=int(attempt),
                                        execution=build_telegram_execution_context(callback))
    except (TypeError, ValueError):
        changed = False
    await _render_extensions_diagnostics_screen(callback)
    await answer_page(callback, "extension_operation_retry_allowed" if changed else "system_action_unavailable", show_alert=True)


def _extensions_diagnostics_data(diagnostics: dict) -> dict:
    from bot.extensions.registry import list_admin_sections

    last_load = dict(diagnostics.get("last_load") or {})
    reason = str(last_load.get("reason") or "")
    skipped = bool(last_load.get("skipped"))
    loaded = list(last_load.get("loaded") or [])
    failed = sorted(dict(last_load.get("failed") or {}).items())
    files = list(diagnostics.get("files") or [])
    installations = list(diagnostics.get("installations") or [])
    registrations = sorted(dict(diagnostics.get("registrations") or {}).items())
    runtime = dict(diagnostics.get("page_flow_runtime") or {})
    unhealthy = [item for item in runtime.get("items") or [] if item.get("status") in {"degraded", "open", "half_open"}]
    directory_status = str(diagnostics.get("directory_status") or "")
    return {
        "enabled": bool(diagnostics.get("enabled")),
        "directory": Path(str(diagnostics.get("directory") or "custom_extensions")).name,
        "directory_ok": directory_status == "ok",
        "directory_missing": directory_status == "directory_missing",
        "directory_invalid": directory_status == "not_directory",
        "directory_unknown": directory_status not in {"ok", "directory_missing", "not_directory"},
        "loaded_now": not skipped,
        "not_loaded": skipped and reason == "not_loaded",
        "disabled": skipped and reason == "disabled",
        "load_directory_missing": skipped and reason == "directory_missing",
        "load_directory_invalid": skipped and reason == "not_directory",
        "load_reason_other": reason if skipped and reason not in {"not_loaded", "disabled", "directory_missing", "not_directory"} else "",
        "file_count": len(files),
        "candidates": sum(item.get("status") == "candidate" for item in files),
        "invalid": sum(item.get("status") in {"invalid", "invalid_filename"} for item in files),
        "ignored": sum(item.get("status") == "ignored_private" for item in files),
        "loaded_count": len(loaded), "failed_count": len(failed),
        "has_loaded": bool(loaded), "loaded": [{"name": name} for name in loaded[:8]], "loaded_more": max(len(loaded) - 8, 0),
        "has_installations": bool(installations), "installations": [{
            key: str(item.get(key) or "unknown")
            for key in ("extension_id", "version", "status", "health_status")
        } for item in installations[:8]], "installations_more": max(len(installations) - 8, 0),
        "has_failed": bool(failed), "failed": [{"name": name, "error": str(error)[:180]} for name, error in failed[:6]],
        "failed_more": max(len(failed) - 6, 0),
        "has_registrations": bool(registrations), "registrations": [{
            "name": name, "counts": [{"key": key, "count": len(values)} for key, values in items.items() if values],
        } for name, items in registrations[:8]], "registrations_more": max(len(registrations) - 8, 0),
        "has_totals": bool(diagnostics.get("registry_totals")),
        "totals": [{"key": key, "count": count} for key, count in dict(diagnostics.get("registry_totals") or {}).items()],
        "flow_totals": dict(runtime.get("totals") or {}),
        "has_unhealthy": bool(unhealthy), "unhealthy": [{
            "name": str(item.get("name") or "unknown"), "kind": str(item.get("kind") or "flow"),
            "status": str(item.get("status") or "unknown"),
            "consecutive_failures": int(item.get("consecutive_failures") or 0),
            "disabled_for_seconds": int(item.get("disabled_for_seconds") or 0),
            "last_failure_kind": str(item.get("last_failure_kind") or "failure"),
            "last_error": str(item.get("last_error") or "")[:120],
        } for item in unhealthy[:6]], "unhealthy_more": max(len(unhealthy) - 6, 0),
        "settings": [{
            "title": extension_id, "token": _extension_ui_token("extension", extension_id),
        } for extension_id, fields in sorted(dict(diagnostics.get("settings") or {}).items()) if fields],
        "sections": [{
            "title": section.title, "token": _extension_ui_token("admin_section", section.extension_id, section.section_key),
        } for section in list_admin_sections()],
        "unknown_operations": [{
            key: item.get(key) for key in ("operation_id", "extension_id", "operation_type")
        } for item in diagnostics.get("recent_operations", []) if item.get("status") == "unknown"],
    }


@router.callback_query(F.data.startswith("admin_ext_section:"))
async def show_extension_admin_section(callback: CallbackQuery, state: FSMContext):
    """Render one bounded extension-owned administrator section."""
    if not can_manage_extensions(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return
    token_data = _resolve_extension_ui_token(callback, 'admin_section')
    if token_data is None:
        await answer_page(callback, "extension_refresh", show_alert=True)
        return
    await state.clear()
    await _render_extension_admin_section(
        callback.message,
        str(token_data['extension_id']),
        str(token_data['field_key']),
        build_telegram_execution_context(callback),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("admin_ext_action:"))
async def execute_extension_admin_action(callback: CallbackQuery, state: FSMContext):
    """Execute a registered declarative admin action and rerender its section."""
    if not can_manage_extensions(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return
    token_data = _resolve_extension_ui_token(
        callback,
        'admin_action',
        consume=True,
    )
    if token_data is None:
        await answer_page(callback, "extension_refresh_section", show_alert=True)
        return
    extension_id = str(token_data['extension_id'])
    section_key, separator, action_key = str(token_data['field_key']).partition('|')
    if not separator:
        await answer_page(callback, "extension_action_invalid", show_alert=True)
        return
    from bot.extensions.registry import execute_admin_action, list_admin_sections

    section = next(
        (
            item
            for item in list_admin_sections(extension_id)
            if item.section_key == section_key
        ),
        None,
    )
    registered_action = section.actions.get(action_key) if section is not None else None
    if registered_action is None:
        await answer_page(callback, "extension_action_missing", show_alert=True)
        return
    action_value = (
        dict(token_data.get('value'))
        if isinstance(token_data.get('value'), dict)
        else {}
    )
    if registered_action.confirmation and not action_value.get('confirmed'):
        confirmed_token = _extension_ui_token(
            'admin_action',
            extension_id,
            f'{section_key}|{action_key}',
            {**action_value, 'confirmed': True},
        )
        back_token = _extension_ui_token(
            'admin_section', extension_id, section_key
        )
        await render_page(callback, "admin_extension_confirm", context={"data": {
            "confirmed_token": confirmed_token, "back_token": back_token,
            "confirmation": registered_action.confirmation,
        }}, execution=build_telegram_execution_context(callback))
        await callback.answer()
        return


    try:
        execution = build_telegram_execution_context(callback)
        with extension_execution_context(execution, surface="business"):
            result = await execute_admin_action(
                extension_id,
                section_key,
                action_key,
                {
                    'actor_id': execution.actor_id,
                    'extension_id': extension_id,
                    'section_key': section_key,
                    'action_key': action_key,
                    'confirmed': bool(registered_action.confirmation),
                    'item_id': action_value.get('item_id'),
                },
            )
    except Exception as exc:
        logger.warning(
            "Extension admin action failed safely: extension=%s section=%s action=%s error=%s",
            extension_id,
            section_key,
            action_key,
            type(exc).__name__,
        )
        from bot.extensions.presentation import SelectionUnavailable

        if isinstance(exc, SelectionUnavailable) and action_value.get("collection_key"):
            await _render_extension_admin_collection(
                callback.message, extension_id, section_key, action_value["collection_key"],
                execution, action_value.get("navigation", {}),
            )
            await answer_page(callback, "extension_refresh_section", show_alert=True)
            return
        await answer_page(callback, "extension_action_failed", show_alert=True)
        return
    await _render_extension_admin_section(
        callback.message,
        extension_id,
        section_key,
        execution,
    )
    await answer_page(callback, "extension_action_done", context={"data": {"notice": str(result.get("notice") or "")[:180]}})


async def _render_extension_admin_section(
    target: Message, extension_id: str, section_key: str, execution: ExecutionContext,
) -> None:
    from bot.extensions.registry import list_admin_collections, list_admin_forms, list_admin_sections, render_admin_section

    section = next((item for item in list_admin_sections(extension_id) if item.section_key == section_key), None)
    if section is None:
        await render_page(target, "extension_action_missing", execution=execution)
        return
    unavailable = False
    try:
        with extension_execution_context(execution, surface="presentation"):
            rendered = await render_admin_section(extension_id, section_key, {
                "actor_id": execution.actor_id, "extension_id": extension_id, "section_key": section_key,
            })
    except Exception as exc:
        logger.warning("Extension admin section failed safely: extension=%s section=%s error=%s", extension_id, section_key, type(exc).__name__)
        rendered = {"buttons": []}
        unavailable = True
    actions = [{
        "label": _short_button_label(str(button.get("label") or button["action"])),
        "token": _extension_ui_token("admin_action", extension_id, f'{section_key}|{button["action"]}'),
    } for button in rendered.get("buttons") or [] if str(button.get("action") or "") in section.actions]
    await render_page(target, "admin_extension_section", context={"data": {
        "title": section.title, "body": str(rendered.get("text") or section.description or ""), "unavailable": unavailable,
        "actions": actions,
        "collections": [{
            "title": _short_button_label(collection.title),
            "token": _extension_ui_token("admin_collection", extension_id, f"{section_key}|{collection.collection_key}", {"page": 0, "search": "", "filters": {}}),
        } for collection in list_admin_collections(extension_id, section_key)],
        "forms": [{
            "title": _short_button_label(form.title),
            "token": _extension_ui_token("admin_form", extension_id, f"{section_key}|{form.form_key}", {"item_id": None, "initial": {}}),
        } for form in list_admin_forms(extension_id, section_key)],
    }}, execution=execution)


@router.callback_query(F.data.startswith("admin_ext_collection:"))
async def show_extension_admin_collection(callback: CallbackQuery, state: FSMContext):
    """Render one core-bounded extension collection page."""
    if not can_manage_extensions(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return
    token_data = _resolve_extension_ui_token(callback, 'admin_collection')
    if token_data is None:
        await answer_page(callback, "extension_refresh_section", show_alert=True)
        return
    section_key, separator, collection_key = str(token_data['field_key']).partition('|')
    if not separator:
        await answer_page(callback, "extension_collection_invalid", show_alert=True)
        return
    await state.clear()
    await _render_extension_admin_collection(
        callback.message,
        str(token_data['extension_id']),
        section_key,
        collection_key,
        build_telegram_execution_context(callback),
        token_data.get('value'),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("admin_ext_collection_search:"))
async def start_extension_admin_collection_search(callback: CallbackQuery, state: FSMContext):
    """Request a bounded search query for one extension collection."""
    if not can_manage_extensions(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return
    token_data = _resolve_extension_ui_token(callback, 'admin_collection_search')
    if token_data is None:
        await answer_page(callback, "extension_refresh_section", show_alert=True)
        return
    section_key, separator, collection_key = str(token_data['field_key']).partition('|')
    if not separator:
        await answer_page(callback, "extension_collection_invalid", show_alert=True)
        return
    await state.set_state(AdminStates.extension_admin_collection_search)
    await state.update_data(
        extension_id=str(token_data['extension_id']),
        section_key=section_key,
        collection_key=collection_key,
        collection_context=dict(token_data.get('value') or {}),
        editing_message=callback.message,
    )
    back_token = _extension_ui_token(
        'admin_collection',
        str(token_data['extension_id']),
        f'{section_key}|{collection_key}',
        token_data.get('value'),
    )
    await render_page(callback, "admin_extension_collection_search", context={"data": {
        "back_token": back_token,
    }}, execution=build_telegram_execution_context(callback))
    await callback.answer()


@router.message(AdminStates.extension_admin_collection_search, ~F.text.startswith('/'))
async def save_extension_admin_collection_search(message: Message, state: FSMContext):
    if not can_manage_extensions(message.from_user.id):
        await state.clear()
        return
    data = await state.get_data()
    query = get_message_text_for_storage(message, 'plain').strip()
    if query == '-':
        query = ''
    if len(query) > 128:
        await render_page(message, "extension_search_long", force_new=True, execution=build_telegram_execution_context(message))
        return
    context = dict(data.get('collection_context') or {})
    context.update({'page': 0, 'search': query})
    target = data.get('editing_message') or message
    await state.clear()
    await _render_extension_admin_collection(
        target,
        str(data.get('extension_id') or ''),
        str(data.get('section_key') or ''),
        str(data.get('collection_key') or ''),
        build_telegram_execution_context(message),
        context,
    )


@router.callback_query(F.data.startswith("admin_ext_collection_item:"))
async def show_extension_admin_collection_item(callback: CallbackQuery, state: FSMContext):
    """Render a bounded collection detail without exposing Telegram objects."""
    if not can_manage_extensions(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return
    token_data = _resolve_extension_ui_token(callback, 'admin_collection_item')
    if token_data is None:
        await answer_page(callback, "extension_refresh_section", show_alert=True)
        return
    section_key, separator, collection_key = str(token_data['field_key']).partition('|')
    value = token_data.get('value')
    item = value.get('item') if isinstance(value, dict) else None
    if not separator or not isinstance(item, dict):
        await answer_page(callback, "extension_item_missing", show_alert=True)
        return
    await state.clear()
    await _render_extension_admin_collection_item(
        callback.message,
        str(token_data['extension_id']),
        section_key,
        collection_key,
        build_telegram_execution_context(callback),
        item,
        dict(value.get('navigation') or {}),
    )
    await callback.answer()


async def _render_extension_admin_collection(
    target: Message,
    extension_id: str,
    section_key: str,
    collection_key: str,
    execution: ExecutionContext,
    raw_context: object,
) -> None:
    from bot.extensions.registry import get_admin_collection, query_admin_collection

    registration = get_admin_collection(extension_id, section_key, collection_key)
    source = dict(raw_context) if isinstance(raw_context, dict) else {}
    page = min(max(int(source.get('page') or 0), 0), 1_000_000)
    search = str(source.get('search') or '')[:128] if registration.searchable else ''
    source_filters = source.get('filters')
    source_filters = dict(source_filters) if isinstance(source_filters, dict) else {}
    filters = {
        key: str(source_filters[key])
        for key, choices in registration.filters.items()
        if key in source_filters and str(source_filters[key]) in choices
    }

    async def query(current_page: int) -> dict:
        with extension_execution_context(execution, surface="presentation"):
            return await query_admin_collection(
                extension_id,
                section_key,
                collection_key,
                {
                    'actor_id': execution.actor_id,
                    'extension_id': extension_id,
                    'section_key': section_key,
                    'collection_key': collection_key,
                    'page': current_page,
                    'offset': current_page * registration.page_size,
                    'limit': registration.page_size,
                    'search': search,
                    'filters': filters,
                },
            )

    try:
        result = await query(page)
        total = int(result['total'])
        last_page = max((total - 1) // registration.page_size, 0)
        if page > last_page:
            page = last_page
            result = await query(page)
            total = int(result['total'])
    except Exception as exc:
        logger.warning(
            "Extension admin collection failed safely: extension=%s collection=%s error=%s",
            extension_id,
            collection_key,
            type(exc).__name__,
        )
        result = {'items': [], 'total': 0}
        total = 0
        last_page = 0

    navigation = {"page": page, "search": search, "filters": filters}
    def item_callback(item):
        if registration.select_action is not None:
            token = _extension_ui_token(
                "admin_action", extension_id, f"{section_key}|{registration.select_action}",
                {"item_id": item["id"], "collection_key": collection_key, "navigation": navigation},
            )
            return f"admin_ext_action:{token}"
        token = _extension_ui_token(
            "admin_collection_item", extension_id, f"{section_key}|{collection_key}",
            {"item": item, "navigation": navigation},
        )
        return f"admin_ext_collection_item:{token}"

    items = [{
        "title": str(item["title"]), "short_title": _short_button_label(str(item["title"])),
        "subtitle": str(item.get("subtitle") or ""),
        "callback": item_callback(item),
    } for item in result["items"]]
    filter_actions = []
    for key, choices in registration.filters.items():
        cycle = ("", *choices)
        current = filters.get(key, "")
        index = cycle.index(current) if current in cycle else 0
        next_value = cycle[(index + 1) % len(cycle)]
        next_filters = dict(filters)
        if next_value:
            next_filters[key] = next_value
        else:
            next_filters.pop(key, None)
        filter_actions.append({
            "key": key, "current": current,
            "token": _extension_ui_token("admin_collection", extension_id, f"{section_key}|{collection_key}", {"page": 0, "search": search, "filters": next_filters}),
        })
    await render_page(target, "admin_extension_collection", context={"data": {
        "title": registration.title, "total": total, "page": page + 1, "total_pages": last_page + 1, "search": search,
        "filters": [{"key": key, "value": value} for key, value in sorted(filters.items())],
        "items": items, "filter_actions": filter_actions,
        "previous_token": _extension_ui_token("admin_collection", extension_id, f"{section_key}|{collection_key}", {**navigation, "page": page - 1}) if page > 0 else None,
        "next_token": _extension_ui_token("admin_collection", extension_id, f"{section_key}|{collection_key}", {**navigation, "page": page + 1}) if page < last_page else None,
        "search_token": _extension_ui_token("admin_collection_search", extension_id, f"{section_key}|{collection_key}", navigation) if registration.searchable else None,
        "back_token": _extension_ui_token("admin_section", extension_id, section_key),
    }}, execution=execution)


async def _render_extension_admin_collection_item(
    target: Message, extension_id: str, section_key: str, collection_key: str,
    execution: ExecutionContext, item: dict, navigation: dict,
) -> None:
    from bot.extensions.registry import list_admin_forms, list_admin_sections, render_admin_collection_detail

    with extension_execution_context(execution, surface="presentation"):
        rendered = await render_admin_collection_detail(extension_id, section_key, collection_key, {
            "actor_id": execution.actor_id, "extension_id": extension_id, "section_key": section_key,
            "collection_key": collection_key, "item": item,
        })
    section = next((entry for entry in list_admin_sections(extension_id) if entry.section_key == section_key), None)
    await render_page(target, "admin_extension_item", context={"data": {
        "title": str(item["title"]), "body": str(rendered.get("text") or item.get("detail") or item.get("subtitle") or ""),
        "actions": [{
            "label": _short_button_label(str(button.get("label") or button["action"])),
            "token": _extension_ui_token("admin_action", extension_id, f'{section_key}|{button["action"]}', {"item_id": item["id"]}),
        } for button in rendered.get("buttons") or [] if section is not None and str(button.get("action") or "") in section.actions],
        "forms": [{
            "title": _short_button_label(form.title),
            "token": _extension_ui_token("admin_form", extension_id, f"{section_key}|{form.form_key}", {"item_id": item["id"], "initial": dict(item.get("values") or {})}),
        } for form in list_admin_forms(extension_id, section_key)],
        "back_token": _extension_ui_token("admin_collection", extension_id, f"{section_key}|{collection_key}", navigation),
    }}, execution=execution)


@router.callback_query(F.data.startswith("admin_ext_form:"))
async def start_extension_admin_form(callback: CallbackQuery, state: FSMContext):
    """Start a core-owned field-by-field extension admin form."""
    if not can_manage_extensions(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return
    token_data = _resolve_extension_ui_token(callback, 'admin_form')
    if token_data is None:
        await answer_page(callback, "extension_refresh_section", show_alert=True)
        return
    extension_id = str(token_data['extension_id'])
    section_key, separator, form_key = str(token_data['field_key']).partition('|')
    raw = token_data.get('value')
    raw = dict(raw) if isinstance(raw, dict) else {}
    if not separator:
        await answer_page(callback, "extension_form_invalid", show_alert=True)
        return
    from bot.extensions.registry import (
        get_admin_form,
        load_admin_form_initial,
        normalize_admin_form_value,
    )

    registration = get_admin_form(extension_id, section_key, form_key)
    values = {
        str(field['key']): field['default']
        for field in registration.fields
        if 'default' in field
    }
    supplied = raw.get('initial')
    if isinstance(supplied, dict):
        for field in registration.fields:
            key = str(field['key'])
            if key in supplied:
                values[key] = normalize_admin_form_value(
                    extension_id, section_key, form_key, key, supplied[key]
                )
    try:
        execution = build_telegram_execution_context(callback)
        with extension_execution_context(execution, surface="presentation"):
            loaded = await load_admin_form_initial(
                extension_id,
                section_key,
                form_key,
                {
                    'actor_id': execution.actor_id,
                    'extension_id': extension_id,
                    'section_key': section_key,
                    'form_key': form_key,
                    'item_id': raw.get('item_id'),
                },
            )
        values.update(loaded)
    except Exception as exc:
        logger.warning(
            "Extension admin form initial load failed safely: extension=%s form=%s error=%s",
            extension_id,
            form_key,
            type(exc).__name__,
        )
        await answer_page(callback, "extension_form_unavailable", show_alert=True)
        return
    await state.set_state(AdminStates.extension_admin_form_value)
    await state.update_data(
        extension_id=extension_id,
        section_key=section_key,
        form_key=form_key,
        form_nonce=secrets.token_urlsafe(8),
        item_id=raw.get('item_id'),
        form_values=values,
        form_index=0,
        editing_message=callback.message,
    )
    await _prompt_extension_admin_form_field(callback.message, state, execution=build_telegram_execution_context(callback))
    await callback.answer()


@router.callback_query(F.data.startswith("admin_ext_form_value:"))
async def choose_extension_admin_form_value(callback: CallbackQuery, state: FSMContext):
    if not can_manage_extensions(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return
    token_data = _resolve_extension_ui_token(
        callback,
        'admin_form_value',
        consume=True,
    )
    if token_data is None:
        await answer_page(callback, "extension_form_refresh", show_alert=True)
        return
    try:
        token_parts = str(token_data.get('field_key') or '').split('|')
        if len(token_parts) != 4:
            raise ValueError("extension admin form token is invalid")
        await _save_extension_admin_form_value(
            state,
            callback.message,
            token_data.get('value'),
            execution=build_telegram_execution_context(callback),
            expected_form_context='|'.join(token_parts[:3]),
            expected_field_key=token_parts[3],
        )
    except (KeyError, TypeError, ValueError) as exc:
        await answer_page(callback, "extension_invalid_value", context={"data": {"detail": str(exc)[:180]}}, show_alert=True)
        return
    await callback.answer()


@router.callback_query(F.data.startswith("admin_ext_form_skip:"))
async def skip_extension_admin_form_value(callback: CallbackQuery, state: FSMContext):
    if not can_manage_extensions(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return
    token_data = _resolve_extension_ui_token(
        callback,
        'admin_form_skip',
        consume=True,
    )
    if token_data is None:
        await answer_page(callback, "extension_form_refresh", show_alert=True)
        return
    try:
        token_parts = str(token_data.get('field_key') or '').split('|')
        if len(token_parts) != 4:
            raise ValueError("extension admin form token is invalid")
        await _save_extension_admin_form_value(
            state,
            callback.message,
            None,
            execution=build_telegram_execution_context(callback),
            expected_form_context='|'.join(token_parts[:3]),
            expected_field_key=token_parts[3],
        )
    except (KeyError, TypeError, ValueError) as exc:
        await answer_page(callback, "extension_invalid_value", context={"data": {"detail": str(exc)[:180]}}, show_alert=True)
        return
    await callback.answer()


@router.message(AdminStates.extension_admin_form_value, ~F.text.startswith('/'))
async def save_extension_admin_form_value(message: Message, state: FSMContext):
    if not can_manage_extensions(message.from_user.id):
        await state.clear()
        return
    data = await state.get_data()
    from bot.extensions.registry import get_admin_form

    registration = get_admin_form(
        str(data.get('extension_id') or ''),
        str(data.get('section_key') or ''),
        str(data.get('form_key') or ''),
    )
    index = int(data.get('form_index') or 0)
    if index >= len(registration.fields):
        return
    field = registration.fields[index]
    if field['type'] in {'bool', 'choice'}:
        await render_page(message, "extension_choose_button", force_new=True, execution=build_telegram_execution_context(message))
        return
    raw = get_message_text_for_storage(message, 'plain')
    if field['type'] == 'number':
        raw = raw.replace(',', '.')
    try:
        await _save_extension_admin_form_value(state, message, raw, execution=build_telegram_execution_context(message))
    except (KeyError, TypeError, ValueError) as exc:
        await render_page(message, "extension_invalid_value", context={"data": {"detail": str(exc)[:300]}}, force_new=True, execution=build_telegram_execution_context(message))


async def _save_extension_admin_form_value(
    state: FSMContext,
    target: Message,
    value: object,
    *,
    execution: ExecutionContext,
    expected_form_context: str | None = None,
    expected_field_key: str | None = None,
) -> None:
    data = await state.get_data()
    from bot.extensions.registry import get_admin_form, normalize_admin_form_value

    extension_id = str(data.get('extension_id') or '')
    section_key = str(data.get('section_key') or '')
    form_key = str(data.get('form_key') or '')
    form_nonce = str(data.get('form_nonce') or '')
    if (
        expected_form_context is not None
        and expected_form_context != f'{section_key}|{form_key}|{form_nonce}'
    ):
        raise ValueError("extension admin form context changed")
    registration = get_admin_form(extension_id, section_key, form_key)
    index = int(data.get('form_index') or 0)
    if index >= len(registration.fields):
        raise ValueError("extension admin form is already complete")
    field = registration.fields[index]
    if expected_field_key is not None and str(field['key']) != expected_field_key:
        raise ValueError("extension admin form field changed")
    normalized = normalize_admin_form_value(
        extension_id, section_key, form_key, str(field['key']), value
    )
    values = dict(data.get('form_values') or {})
    values[str(field['key'])] = normalized
    await state.update_data(form_values=values, form_index=index + 1)
    await _prompt_extension_admin_form_field(data.get('editing_message') or target, state, execution=execution)


async def _prompt_extension_admin_form_field(
    target: Message, state: FSMContext, *, execution: ExecutionContext,
) -> None:
    data = await state.get_data()
    from bot.extensions.registry import get_admin_form

    extension_id = str(data.get("extension_id") or "")
    section_key = str(data.get("section_key") or "")
    form_key = str(data.get("form_key") or "")
    form_nonce = str(data.get("form_nonce") or "")
    if not form_nonce:
        raise ValueError("extension admin form context is unavailable")
    registration = get_admin_form(extension_id, section_key, form_key)
    index = int(data.get("form_index") or 0)
    complete = index >= len(registration.fields)
    form_context = f"{section_key}|{form_key}|{form_nonce}"
    page_data = {
        "title": registration.title, "complete": complete,
        "index": index + 1, "count": len(registration.fields),
        "back_token": _extension_ui_token("admin_section", extension_id, section_key),
    }
    if complete:
        values = dict(data.get("form_values") or {})
        page_data.update({
            "values": [{"label": str(field["label"]), "value": str(values.get(str(field["key"])))[:160]} for field in registration.fields],
            "submit_label": _short_button_label(registration.submit_label),
            "submit_token": _extension_ui_token("admin_form_submit", extension_id, form_context),
        })
    else:
        field = registration.fields[index]
        field_context = f'{form_context}|{field["key"]}'
        page_data.update({
            "label": str(field["label"]), "description": str(field.get("description") or ""),
            "message_input": field["type"] not in {"bool", "choice"},
            "true_token": _extension_ui_token("admin_form_value", extension_id, field_context, True) if field["type"] == "bool" else None,
            "false_token": _extension_ui_token("admin_form_value", extension_id, field_context, False) if field["type"] == "bool" else None,
            "choices": [{
                "label": _short_button_label(str(choice["label"])),
                "token": _extension_ui_token("admin_form_value", extension_id, field_context, choice["value"]),
            } for choice in field["choices"]] if field["type"] == "choice" else [],
            "skip_token": _extension_ui_token("admin_form_skip", extension_id, field_context) if not field["required"] else None,
        })
    await render_page(target, "admin_extension_form", context={"data": page_data}, execution=execution)


@router.callback_query(F.data.startswith("admin_ext_form_submit:"))
async def submit_extension_admin_form(callback: CallbackQuery, state: FSMContext):
    if not can_manage_extensions(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return
    token_data = _resolve_extension_ui_token(
        callback,
        'admin_form_submit',
        consume=True,
    )
    data = await state.get_data()
    if token_data is None or not data:
        await answer_page(callback, "extension_form_refresh", show_alert=True)
        return
    extension_id = str(data.get('extension_id') or '')
    section_key = str(data.get('section_key') or '')
    form_key = str(data.get('form_key') or '')
    form_nonce = str(data.get('form_nonce') or '')
    if (
        extension_id != str(token_data.get('extension_id') or '')
        or f'{section_key}|{form_key}|{form_nonce}'
        != str(token_data.get('field_key') or '')
    ):
        await answer_page(callback, "extension_form_changed", show_alert=True)
        return
    from bot.extensions.registry import submit_admin_form

    try:
        execution = build_telegram_execution_context(callback)
        with extension_execution_context(execution, surface="business"):
            result = await submit_admin_form(
                extension_id,
                section_key,
                form_key,
                dict(data.get('form_values') or {}),
                {
                    'actor_id': execution.actor_id,
                    'extension_id': extension_id,
                    'section_key': section_key,
                    'form_key': form_key,
                    'item_id': data.get('item_id'),
                },
            )
    except Exception as exc:
        logger.warning(
            "Extension admin form failed safely: extension=%s form=%s error=%s",
            extension_id,
            form_key,
            type(exc).__name__,
        )
        await answer_page(callback, "extension_form_failed", show_alert=True)
        return
    await state.clear()
    await _render_extension_admin_section(
        callback.message, extension_id, section_key, execution
    )
    await answer_page(callback, "extension_form_saved", context={"data": {"notice": str(result.get("notice") or "")[:180]}})


@router.callback_query(F.data.startswith("admin_ext_settings:"))
async def show_extension_settings(callback: CallbackQuery, state: FSMContext):
    """Shows settings of one custom extension."""
    if not can_manage_extensions(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return

    token_data = _resolve_extension_ui_token(callback, 'extension')
    if token_data is None:
        await answer_page(callback, "extension_refresh", show_alert=True)
        return
    await state.clear()
    extension_id = str(token_data['extension_id'])
    await _render_extension_settings_screen(callback, extension_id, execution=build_telegram_execution_context(callback))
    await callback.answer()


@router.callback_query(F.data.startswith("admin_ext_edit:"))
async def edit_extension_setting(callback: CallbackQuery, state: FSMContext):
    """Starts FSM editing for one extension setting."""
    if not can_manage_extensions(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return

    token_data = _resolve_extension_ui_token(callback, 'field')
    if token_data is None:
        await answer_page(callback, "extension_refresh", show_alert=True)
        return

    extension_id = str(token_data['extension_id'])
    field_key = str(token_data['field_key'])
    from bot.utils.extension_settings import get_extension_setting_field

    field = get_extension_setting_field(extension_id, field_key)
    if field['type'] == 'choice':
        await render_page(
            callback, "admin_extension_choice", context={"data": _extension_choice_data(extension_id, field)},
            execution=build_telegram_execution_context(callback),
        )
        await callback.answer()
        return
    if field['type'] == 'bool':
        await answer_page(callback, "extension_use_toggle", show_alert=True)
        return

    await state.set_state(AdminStates.extension_setting_value)
    await state.update_data(
        extension_id=extension_id,
        field_key=field_key,
        editing_message=callback.message,
    )
    await render_page(
        callback, "admin_extension_setting_edit",
        context={"data": _extension_setting_edit_data(extension_id, field)},
        execution=build_telegram_execution_context(callback),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("admin_ext_set:"))
async def set_extension_setting(callback: CallbackQuery, state: FSMContext):
    """Saves a quick setting value from button callbacks."""
    if not can_manage_extensions(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return

    token_data = _resolve_extension_ui_token(callback, 'set')
    if token_data is None:
        await answer_page(callback, "extension_refresh", show_alert=True)
        return
    extension_id = str(token_data['extension_id'])
    field_key = str(token_data['field_key'])
    value = token_data['value']
    from bot.utils.extension_settings import save_extension_setting

    try:
        save_extension_setting(extension_id, field_key, value)
    except ValueError as exc:
        await answer_page(callback, "extension_invalid_value", context={"data": {"detail": str(exc)[:180]}}, show_alert=True)
        return

    await state.clear()
    await _render_extension_settings_screen(callback, extension_id, execution=build_telegram_execution_context(callback))
    await answer_page(callback, "system_saved")


@router.callback_query(F.data.startswith("admin_ext_clear:"))
async def clear_extension_setting(callback: CallbackQuery, state: FSMContext):
    """Clears a saved extension setting value."""
    if not can_manage_extensions(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return

    token_data = _resolve_extension_ui_token(callback, 'field')
    if token_data is None:
        await answer_page(callback, "extension_refresh", show_alert=True)
        return
    extension_id = str(token_data['extension_id'])
    field_key = str(token_data['field_key'])
    from bot.utils.extension_settings import clear_extension_setting

    clear_extension_setting(extension_id, field_key)
    await state.clear()
    await _render_extension_settings_screen(callback, extension_id, execution=build_telegram_execution_context(callback))
    await answer_page(callback, "system_cleared")


@router.message(AdminStates.extension_setting_value, ~F.text.startswith('/'))
async def save_extension_setting_from_message(message: Message, state: FSMContext):
    """Saves an extension setting from admin plain text input."""
    if not can_manage_extensions(message.from_user.id):
        return

    data = await state.get_data()
    extension_id = data.get('extension_id')
    field_key = data.get('field_key')
    editing_message = data.get('editing_message')
    if not extension_id or not field_key:
        await state.clear()
        await render_page(message, "system_state_error", force_new=True, execution=build_telegram_execution_context(message))
        return

    from bot.utils.extension_settings import (
        get_extension_setting_field,
        parse_extension_setting_input,
        save_extension_setting,
    )

    field = get_extension_setting_field(str(extension_id), str(field_key))
    raw_value = get_message_text_for_storage(message, 'plain')
    try:
        value = parse_extension_setting_input(field, raw_value)
        save_extension_setting(str(extension_id), str(field_key), value)
    except ValueError as exc:
        target = editing_message or message
        await render_page(
            target, "admin_extension_setting_edit",
            context={"data": _extension_setting_edit_data(str(extension_id), field, error=str(exc))},
            force_new=editing_message is None, execution=build_telegram_execution_context(message),
        )
        return

    try:
        await message.delete()
    except Exception:
        pass
    await state.clear()

    if editing_message:
        await _render_extension_settings_screen(editing_message, str(extension_id), execution=build_telegram_execution_context(message))
    else:
        await _render_extension_settings_screen(message, str(extension_id), execution=build_telegram_execution_context(message), force_new=True)


def _extension_settings_data(extension_id: str) -> dict:
    from bot.utils.extension_settings import get_extension_settings_state

    fields = []
    for item in get_extension_settings_state(extension_id):
        field = item["field"]
        key = field["key"]
        label = str(field.get("label") or key)
        fields.append({
            "label": label, "short_label": _short_button_label(label),
            "display": dict(item["display"]),
            "invalid": bool(item.get("is_saved_invalid")), "help": str(field.get("help") or "").strip(),
            "is_bool": field["type"] == "bool", "is_choice": field["type"] == "choice",
            "is_secret": field["type"] == "secret", "is_text": field["type"] not in {"bool", "choice", "secret"},
            "current": bool(item.get("value")), "token": _extension_ui_token("field", extension_id, key),
            "true_token": _extension_ui_token("set", extension_id, key, True) if field["type"] == "bool" else None,
            "false_token": _extension_ui_token("set", extension_id, key, False) if field["type"] == "bool" else None,
        })
    return {"extension_id": extension_id, "fields": fields}


def _extension_choice_data(extension_id: str, field: dict) -> dict:
    from bot.utils.extension_settings import get_extension_config

    current = get_extension_config(extension_id).get(field["key"])
    return {
        "extension_id": extension_id, "label": str(field.get("label") or field["key"]),
        "choices": [{
            "label": str(choice["label"]), "selected": choice["value"] == current,
            "token": _extension_ui_token("set", extension_id, field["key"], choice["value"]),
        } for choice in field.get("choices") or []],
        "back_token": _extension_ui_token("extension", extension_id),
    }


def _extension_setting_edit_data(extension_id: str, field: dict, *, error: str = "") -> dict:
    from bot.utils.extension_settings import extension_setting_display_data, get_extension_settings_state

    setting = next((item for item in get_extension_settings_state(extension_id) if item["field"]["key"] == field["key"]), None)
    return {
        "extension_id": extension_id, "label": str(field.get("label") or field["key"]),
        "display": dict(setting["display"]) if setting else extension_setting_display_data(field, field.get("default", "")),
        "help": str(field.get("help") or "").strip(), "placeholder": str(field.get("placeholder") or "").strip(),
        "error": error, "back_token": _extension_ui_token("extension", extension_id),
    }


async def _render_extension_settings_screen(
    target, extension_id: str, *, execution: ExecutionContext, force_new: bool = False,
) -> None:
    await render_page(
        target, "admin_extension_settings", context={"data": _extension_settings_data(extension_id)},
        execution=execution, force_new=force_new,
    )


def _extension_ui_token(kind: str, extension_id: str, field_key: str = '', value: object = None) -> str:
    token = secrets.token_urlsafe(10)
    while token in _EXTENSION_UI_TOKENS:
        token = secrets.token_urlsafe(10)
    if len(_EXTENSION_UI_TOKENS) >= 2048:
        _EXTENSION_UI_TOKENS.pop(next(iter(_EXTENSION_UI_TOKENS)))
    _EXTENSION_UI_TOKENS[token] = {
        'kind': kind,
        'extension_id': extension_id,
        'field_key': field_key,
        'value': value,
        'created_monotonic': time.monotonic(),
    }
    return token


def _resolve_extension_ui_token(
    callback: CallbackQuery,
    expected_kind: str,
    *,
    consume: bool = False,
) -> dict[str, object] | None:
    data_text = str(callback.data or '')
    token = data_text.split(':', 1)[1] if ':' in data_text else ''
    data = _EXTENSION_UI_TOKENS.get(token)
    if not data or data.get('kind') != expected_kind:
        return None
    created = data.get('created_monotonic')
    if (
        not isinstance(created, (int, float))
        or isinstance(created, bool)
        or time.monotonic() - float(created) > _EXTENSION_UI_TOKEN_TTL_SECONDS
    ):
        _EXTENSION_UI_TOKENS.pop(token, None)
        return None
    if consume:
        _EXTENSION_UI_TOKENS.pop(token, None)
    return data


def _short_button_label(label: str, limit: int = 34) -> str:
    text = label.strip()
    if len(text) <= limit:
        return text
    return text[:limit - 1].rstrip() + '…'



# ============================================================================
# MANUAL UPDATE OF THE BOT (COMMAND /UPDATE)
# ============================================================================

def _scheduling_result_data(result: SchedulingResult) -> dict:
    return {
        "reference": result.reference,
        "detail": result.detail,
        "errors": {result.error_code: True} if result.error_code else {},
    }


@router.message(Command("update"))
async def admin_update_cmd(message: Message, state: FSMContext):
    """Run the existing emergency update path with a stored presentation."""
    if not can_manage_updates(message.from_user.id):
        return
    current_remote = (await asyncio.to_thread(get_remote_url))
    if current_remote != GITHUB_REPO_URL and GITHUB_REPO_URL:
        await asyncio.to_thread(set_remote_url, GITHUB_REPO_URL)
    execution = build_telegram_execution_context(message)
    await render_page(message, "admin_update_emergency", execution=execution)
    result = await asyncio.to_thread(
        schedule_admin_update, update_mode="admin_emergency",
        target=f"origin/{(await asyncio.to_thread(get_current_branch)) or 'main'}", strategy="pull",
        admin_id=message.from_user.id, actor=f"telegram_admin:{message.from_user.id}",
    )
    if not result.success:
        await render_page(message, "admin_update_emergency_error", context={"data": _scheduling_result_data(result)}, execution=execution)
        return
    logger.info("Managed /update scheduled by administrator %s", message.from_user.id)
    await render_page(message, "admin_update_emergency_started", context={"data": _scheduling_result_data(result)}, force_new=True, execution=execution)
    await state.clear()


@router.callback_query(F.data == "admin_update_bot")
async def show_update_confirm(callback: CallbackQuery, state: FSMContext):
    if not can_manage_updates(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return
    execution = build_telegram_execution_context(callback)
    try:
        rollback_points = await asyncio.to_thread(list_rollback_points)
    except Exception as exc:
        logger.warning("Cannot list update rollback points: %s", exc)
        rollback_points = []
    navigation = {"has_rollback_points": bool(rollback_points), "back_callback": "admin_bot_settings"}
    try:
        update_policy = await asyncio.to_thread(get_installation_update_policy)
    except Exception as exc:
        await render_page(callback, "admin_update_policy_error", context={"data": {**navigation, "detail": str(exc)}}, execution=execution)
        await callback.answer()
        return
    individual_build = bool(update_policy.get("individual"))
    if not GITHUB_REPO_URL:
        await render_page(callback, "admin_update_github_missing", context={"data": navigation}, execution=execution)
        await callback.answer()
        return
    if (await asyncio.to_thread(get_remote_url)) != GITHUB_REPO_URL:
        await asyncio.to_thread(set_remote_url, GITHUB_REPO_URL)
    await asyncio.to_thread(try_unblock)
    if is_update_blocked():
        await render_page(callback, "admin_update_blocked", context={"data": {
            **navigation, "authored_message": get_blocked_message(),
        }}, execution=execution)
        await callback.answer()
        return
    await render_page(callback, "admin_update_checking", execution=execution)
    success, commits_behind, change_data, has_blocking, blocking_commit, is_beta_only = await asyncio.to_thread(check_for_updates)
    if not success:
        await render_page(callback, "admin_update_check_error", context={"data": {
            **navigation, "pending_commits_unavailable": change_data["error_code"] == "pending_commits_unavailable",
        }}, execution=execution)
        await callback.answer()
        return
    target_rev = f"origin/{(await asyncio.to_thread(get_current_branch)) or 'main'}" if commits_behind > 0 else "HEAD"
    last_commit = await asyncio.to_thread(get_last_commit_info, target_rev)
    previous_commits = await asyncio.to_thread(get_previous_commits_info, 5, target_rev)
    await state.update_data(has_blocking=has_blocking, blocking_commit=blocking_commit)
    blocking = commits_behind > 0 and bool(has_blocking and blocking_commit)
    beta = commits_behind > 0 and not blocking and bool(is_beta_only)
    await render_page(callback, "admin_update_status", context={"data": {
        **navigation, "no_updates": commits_behind == 0, "blocking": blocking, "beta": beta,
        "regular": commits_behind > 0 and not blocking and not beta,
        "commits_behind": commits_behind, "release": BOT_RELEASE, "commit": BOT_COMMIT,
        "last_commit": last_commit, "previous_commits": previous_commits,
        "individual_build": individual_build, "can_update": commits_behind > 0 and not individual_build,
        "policy_reasons": "; ".join(str(item) for item in update_policy.get("reasons") or []),
        "status_preview": ", ".join(str(item) for item in update_policy.get("status_preview") or []),
        "blocking_hash": str(blocking_commit["hash"])[:8] if blocking else "",
        "blocking_message": str(blocking_commit["message"]).lstrip("!") if blocking else "",
    }}, execution=execution)
    await callback.answer()


def _rollback_point_data(point, *, timezone_name: str | None = None) -> dict:
    created = datetime.fromisoformat(format_datetime_for_display(point.created_at, timezone_name=timezone_name))
    return {
        "snapshot_id": point.snapshot_id,
        "release": point.source_release if point.source_release != "unknown" else "",
        "commit": point.source_short_commit,
        "created_short": created.strftime("%d.%m %H:%M"),
        "created_at": created.strftime("%d.%m.%Y %H:%M:%S"),
    }


@router.callback_query(F.data == "admin_update_rollback")
async def show_update_rollback_points(callback: CallbackQuery):
    if not can_manage_updates(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return
    execution = build_telegram_execution_context(callback)
    try:
        points = await asyncio.to_thread(list_rollback_points)
    except Exception as exc:
        logger.exception("Cannot load update rollback points")
        await render_page(callback, "admin_update_rollback_error", context={"data": {
            "detail": str(exc), "back_callback": "admin_update_bot",
        }}, execution=execution)
        await callback.answer()
        return
    await render_page(callback, "admin_update_rollback_points", context={"data": {
        "has_points": bool(points), "points": [_rollback_point_data(point, timezone_name=execution.timezone) for point in points],
    }}, execution=execution)
    await callback.answer()


@router.callback_query(F.data.startswith("admin_rb_pick:"))
async def show_update_rollback_confirmation(callback: CallbackQuery):
    if not can_manage_updates(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return
    execution = build_telegram_execution_context(callback)
    snapshot_id = callback.data.split(":", 1)[1]
    try:
        point = await asyncio.to_thread(get_rollback_point, snapshot_id)
        current_release, _, current_short = await asyncio.to_thread(get_current_version_identity)
    except UpdateRollbackError as exc:
        await render_page(callback, "admin_update_rollback_missing", context={"data": {
            "detail": str(exc), "back_callback": "admin_update_rollback",
        }}, execution=execution)
        await callback.answer()
        return
    await render_page(callback, "admin_update_rollback_confirm", context={"data": {
        **_rollback_point_data(point, timezone_name=execution.timezone),
        "current_release": current_release if current_release != "unknown" else "",
        "current_commit": current_short,
    }}, execution=execution)
    await callback.answer()


@router.callback_query(F.data.startswith("admin_rb_go:"))
async def start_update_rollback(callback: CallbackQuery, state: FSMContext):
    if not can_manage_updates(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return
    execution = build_telegram_execution_context(callback)
    snapshot_id = callback.data.split(":", 1)[1]
    try:
        point = await asyncio.to_thread(get_rollback_point, snapshot_id)
    except UpdateRollbackError as exc:
        await render_page(callback, "admin_update_rollback_missing", context={"data": {
            "detail": str(exc), "back_callback": "admin_update_rollback",
        }}, execution=execution)
        await callback.answer()
        return
    await render_page(callback, "admin_update_rollback_starting", context={"data": _rollback_point_data(point, timezone_name=execution.timezone)}, execution=execution)
    result = await asyncio.to_thread(schedule_admin_rollback, snapshot_id, callback.from_user.id)
    if not result.success:
        await render_page(callback, "admin_update_rollback_failed", context={"data": {
            **_scheduling_result_data(result), "back_callback": "admin_update_rollback",
        }}, execution=execution)
        await callback.answer()
        return
    await state.clear()
    await answer_page(callback, "update_rollback_started", show_alert=True)


@router.callback_query(F.data.startswith("admin_rb_files:"))
async def show_rollback_files_help(callback: CallbackQuery):
    if not can_manage_updates(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return
    execution = build_telegram_execution_context(callback)
    snapshot_id = callback.data.split(":", 1)[1]
    try:
        point = await asyncio.to_thread(get_rollback_point, snapshot_id)
    except UpdateRollbackError:
        await answer_page(callback, "extension_refresh_section", show_alert=True)
        return
    await render_page(callback, "admin_rollback_files_help", execution=execution,
                      context={"data": _rollback_point_data(point, timezone_name=execution.timezone)})
    await callback.answer()


@router.callback_query(F.data == "admin_update_bot_confirm")
async def update_bot_confirmed(callback: CallbackQuery, state: FSMContext):
    if not can_manage_updates(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return
    if (await asyncio.to_thread(get_remote_url)) != GITHUB_REPO_URL:
        await asyncio.to_thread(set_remote_url, GITHUB_REPO_URL)
    data = await state.get_data()
    has_blocking = data.get("has_blocking", False)
    blocking_commit = data.get("blocking_commit")
    execution = build_telegram_execution_context(callback)
    await render_page(callback, "admin_update_preparing", context={"data": {
        "blocking_hash": str(blocking_commit["hash"])[:8] if has_blocking and blocking_commit else "",
    }}, execution=execution)
    if has_blocking and blocking_commit:
        target, strategy, update_mode = blocking_commit["hash"], "reset", "admin_blocking"
    else:
        target, strategy, update_mode = f"origin/{(await asyncio.to_thread(get_current_branch)) or 'main'}", "pull", "admin_regular"
    result = await asyncio.to_thread(
        schedule_admin_update, update_mode=update_mode, target=target, strategy=strategy,
        admin_id=callback.from_user.id, actor=f"telegram_admin:{callback.from_user.id}", block_updates=bool(has_blocking),
    )
    if not result.success:
        await render_page(callback, "admin_update_not_started", context={"data": {
            **_scheduling_result_data(result), "back_callback": "admin_bot_settings",
        }}, execution=execution)
        await callback.answer()
        return
    await render_page(callback, "admin_update_started", context={"data": _scheduling_result_data(result)}, execution=execution)
    await answer_page(callback, "update_started_notice", show_alert=True)
    await state.clear()


@router.callback_query(F.data == "admin_force_overwrite")
async def show_force_overwrite(callback: CallbackQuery, state: FSMContext):
    if not can_manage_updates(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return
    if await _reject_blocked_force_overwrite(callback):
        return
    execution = build_telegram_execution_context(callback)
    if not GITHUB_REPO_URL:
        await render_page(callback, "admin_update_github_missing", context={"data": {"back_callback": "admin_bot_settings"}}, execution=execution)
        await callback.answer()
        return
    try:
        update_policy = await asyncio.to_thread(get_installation_update_policy)
    except Exception as exc:
        await render_page(callback, "admin_update_overwrite_cancelled", context={"data": {
            "detail": str(exc), "back_callback": "admin_bot_settings",
        }}, execution=execution)
        await callback.answer()
        return
    await render_page(callback, "admin_update_overwrite_confirm", context={"data": {
        "repository": GITHUB_REPO_URL, "individual_build": bool(update_policy.get("individual")),
        "policy_reasons": "; ".join(str(item) for item in update_policy.get("reasons") or []),
        "status_preview": ", ".join(str(item) for item in update_policy.get("status_preview") or []),
    }}, execution=execution)
    await callback.answer()


async def _reject_blocked_force_overwrite(callback: CallbackQuery) -> bool:
    await asyncio.to_thread(try_unblock)
    if not is_update_blocked():
        return False
    await render_page(callback, "admin_update_blocked", context={"data": {
        "authored_message": get_blocked_message(),
    }}, execution=build_telegram_execution_context(callback))
    await answer_page(callback, "update_paused_notice", show_alert=True)
    return True


@router.callback_query(F.data == "admin_force_overwrite_confirm")
async def force_overwrite_confirmed(callback: CallbackQuery, state: FSMContext):
    if not can_manage_updates(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return
    if await _reject_blocked_force_overwrite(callback):
        return
    if (await asyncio.to_thread(get_remote_url)) != GITHUB_REPO_URL and GITHUB_REPO_URL:
        await asyncio.to_thread(set_remote_url, GITHUB_REPO_URL)
    execution = build_telegram_execution_context(callback)
    await render_page(callback, "admin_update_overwrite_preparing", execution=execution)
    result = await asyncio.to_thread(
        schedule_admin_update, update_mode="admin_force", target=f"origin/{(await asyncio.to_thread(get_current_branch)) or 'main'}",
        strategy="reset", admin_id=callback.from_user.id, actor=f"telegram_admin:{callback.from_user.id}",
        clean_untracked=True, allow_individual_overwrite=True,
    )
    if not result.success:
        await render_page(callback, "admin_update_overwrite_error", context={"data": {
            **_scheduling_result_data(result), "back_callback": "admin_bot_settings",
        }}, execution=execution)
        await callback.answer()
        return
    logger.info("Managed destructive overwrite scheduled by %s", callback.from_user.id)
    await render_page(callback, "admin_update_overwrite_started", context={"data": _scheduling_result_data(result)}, execution=execution)
    await answer_page(callback, "update_overwrite_started_notice", show_alert=True)
    await state.clear()


# ============================================================================
# CHANGING TEXTS
# ============================================================================

@router.callback_query((F.data == "admin_edit_texts") | F.data.startswith("admin_edit_texts:"))
async def edit_texts_menu(callback: CallbackQuery, state: FSMContext):
    if not can_customize(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return
    from database.requests import get_page_keys

    try:
        page = max(int(callback.data.split(":", 1)[1]), 1) if ":" in callback.data else 1
    except ValueError:
        await answer_page(callback, "system_invalid_request", show_alert=True)
        return
    keys = sorted(get_page_keys())
    total_pages = max((len(keys) + 19) // 20, 1)
    page = min(page, total_pages)
    page_keys = keys[(page - 1) * 20:page * 20]
    nonce = secrets.token_urlsafe(8)
    await state.update_data(page_editor_keys=page_keys, page_editor_nonce=nonce, page_editor_page=page)
    await render_page(callback, "admin_page_texts", context={"data": {
        "pages": [{"key": key, "index": index} for index, key in enumerate(page_keys)],
        "nonce": nonce, "page": page, "total_pages": total_pages,
        "previous_page": page - 1 if page > 1 else None,
        "next_page": page + 1 if page < total_pages else None,
    }}, execution=build_telegram_execution_context(callback))
    await callback.answer()


@router.callback_query(F.data.startswith("edit_page:"))
async def edit_text_start(callback: CallbackQuery, state: FSMContext):
    if not can_customize(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return
    from bot.handlers.admin.message_editor import show_message_editor
    from database.requests import get_page_keys

    data = await state.get_data()
    try:
        _, nonce, raw_index = callback.data.split(":", 2)
        index = int(raw_index)
        keys = data.get("page_editor_keys") or []
        if nonce != data.get("page_editor_nonce") or not 0 <= index < len(keys):
            raise ValueError("stale editor selection")
        key = keys[index]
    except (TypeError, ValueError):
        await answer_page(callback, "system_invalid_request", show_alert=True)
        return
    if key not in get_page_keys():
        await answer_page(callback, "system_invalid_parameter", show_alert=True)
        return
    await show_message_editor(
        callback, state, key=key,
        back_callback=f'admin_edit_texts:{int(data.get("page_editor_page") or 1)}',
        execution=build_telegram_execution_context(callback),
    )
    await callback.answer()


# ============================================================================
# EDITING LINK BUTTONS (NEWS, SUPPORT) in JSON help pages
# ============================================================================

import json

def _get_help_button(btn_id: str) -> dict:
    from database.requests import get_page_variant
    from bot.utils.page_renderer import _merge_buttons_by_id
    row = get_page_variant('help', include_disabled=True)
    if not row:
        return {}
    for btn in _merge_buttons_by_id(row['buttons_default'], row['buttons_custom']):
        if btn.get('id') == btn_id:
            return btn
    return {}

def _update_help_button(btn_id: str, updates: dict) -> None:
    from database.requests import get_page_variant, apply_page_custom_patch
    row = get_page_variant('help', include_disabled=True)
    if not row:
        raise ValueError("Help page is missing")
    buttons = json.loads(row['buttons_custom'] or '[]')
    if not isinstance(buttons, list) or not all(isinstance(button, dict) for button in buttons):
        raise ValueError("Invalid help page buttons")
    current_button = _get_help_button(btn_id)
    if not current_button:
        raise ValueError("Help page button is missing")
    updated_button = {**current_button, **updates}
    for index, button in enumerate(buttons):
        if button.get('id') == btn_id:
            buttons[index] = updated_button
            break
    else:
        buttons.append(updated_button)
    apply_page_custom_patch('help', {'buttons_custom': buttons})


def _link_editor_data(link_type: str) -> dict:
    button = _get_help_button(f"btn_{link_type}")
    label = str(button.get("label") or "")
    return {
        "link_type": link_type, "is_news": link_type == "news",
        "url": str(button.get("action_value") or ""), "hidden": bool(button.get("is_hidden")),
        "label": label, "short_label": _short_button_label(label),
    }


@router.callback_query(F.data.startswith("edit_link:"))
async def edit_link_menu(callback: CallbackQuery, state: FSMContext):
    if not can_customize(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return
    link_type = callback.data.split(":", 1)[1]
    if link_type not in ("news", "support"):
        await answer_page(callback, "system_invalid_parameter", show_alert=True)
        return
    await render_page(callback, "admin_link_editor", context={"data": _link_editor_data(link_type)}, execution=build_telegram_execution_context(callback))
    await callback.answer()


@router.callback_query(F.data.startswith("edit_link_url:"))
async def edit_link_url_start(callback: CallbackQuery, state: FSMContext):
    if not can_customize(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return
    link_type = callback.data.split(":", 1)[1]
    if link_type not in ("news", "support"):
        await answer_page(callback, "system_invalid_parameter", show_alert=True)
        return
    await state.set_state(AdminStates.waiting_for_link_url)
    await state.update_data(editing_btn_id=f"btn_{link_type}", return_to=f"edit_link:{link_type}", editing_message=callback.message)
    await render_page(callback, "admin_link_url_prompt", context={"data": _link_editor_data(link_type)}, execution=build_telegram_execution_context(callback))
    await callback.answer()


@router.message(AdminStates.waiting_for_link_url, ~F.text.startswith("/"))
async def edit_link_url_save(message: Message, state: FSMContext):
    if not can_customize(message.from_user.id):
        return
    data = await state.get_data()
    btn_id = data.get("editing_btn_id")
    return_to = data.get("return_to", "admin_edit_texts")
    editing_message = data.get("editing_message")
    execution = build_telegram_execution_context(message)
    if not btn_id:
        await state.clear()
        await render_page(message, "system_state_error", force_new=True, execution=execution)
        return
    new_value = get_message_text_for_storage(message, "plain")
    page_data = {"value": new_value, "back_callback": return_to}
    if not new_value.startswith(("http://", "https://")):
        await render_page(message, "admin_link_url_invalid", context={"data": page_data}, execution=execution)
        return
    try:
        await message.delete()
    except Exception:
        pass
    try:
        _update_help_button(btn_id, {"action_type": "url", "action_value": new_value})
    except Exception:
        logger.exception("Cannot update help page URL")
        await render_page(message, "system_operation_error", force_new=True, execution=execution)
        return
    await state.clear()
    if editing_message:
        try:
            await render_page(editing_message, "admin_link_url_saved", context={"data": page_data}, execution=execution)
            return
        except Exception:
            pass
    await render_page(message, "admin_link_url_saved", context={"data": page_data}, force_new=True, execution=execution)


@router.callback_query(F.data.startswith("toggle_link_hidden:"))
async def toggle_link_hidden(callback: CallbackQuery, state: FSMContext):
    if not can_customize(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return
    link_type = callback.data.split(":", 1)[1]
    if link_type not in ("news", "support"):
        await answer_page(callback, "system_invalid_parameter", show_alert=True)
        return
    btn_id = f"btn_{link_type}"
    btn_data = _get_help_button(btn_id)
    try:
        _update_help_button(btn_id, {"is_hidden": not btn_data.get("is_hidden", False)})
    except Exception:
        logger.exception("Cannot update help page visibility")
        await answer_page(callback, "system_operation_error", show_alert=True)
        return
    await edit_link_menu(callback, state)


@router.callback_query(F.data.startswith("edit_link_name:"))
async def edit_link_name_start(callback: CallbackQuery, state: FSMContext):
    if not can_customize(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return
    link_type = callback.data.split(":", 1)[1]
    if link_type not in ("news", "support"):
        await answer_page(callback, "system_invalid_parameter", show_alert=True)
        return
    await state.set_state(AdminStates.waiting_for_link_button_name)
    await state.update_data(editing_btn_id=f"btn_{link_type}", link_type=link_type)
    await render_page(callback, "admin_link_name_prompt", context={"data": _link_editor_data(link_type)}, execution=build_telegram_execution_context(callback))
    await callback.answer()


@router.message(AdminStates.waiting_for_link_button_name)
async def edit_link_name_save(message: Message, state: FSMContext):
    if not message.from_user or not can_customize(message.from_user.id):
        return
    data = await state.get_data()
    btn_id, link_type = data.get("editing_btn_id"), data.get("link_type")
    execution = build_telegram_execution_context(message)
    if not btn_id:
        await state.clear()
        await render_page(message, "system_state_error", force_new=True, execution=execution)
        return
    back_callback = f"edit_link:{link_type}" if link_type else "admin_edit_texts"
    new_name = get_message_text_for_storage(message, "plain")[:30]
    if not new_name:
        await render_page(message, "admin_link_name_invalid", context={"data": {"back_callback": back_callback}}, execution=execution)
        return
    try:
        _update_help_button(btn_id, {"label": new_name})
    except Exception:
        logger.exception("Cannot update help page label")
        await render_page(message, "system_operation_error", force_new=True, execution=execution)
        return
    await state.clear()
    await render_page(message, "admin_link_name_saved", context={"data": {
        "value": new_name, "back_callback": back_callback,
    }}, force_new=True, execution=execution)


# ============================================================================
# STOP BOT
# ============================================================================

@router.callback_query(F.data == "admin_stop_bot")
async def show_stop_bot_confirm(callback: CallbackQuery, state: FSMContext):
    """Shows a confirmation window for stopping the bot."""
    if not is_admin(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return
    
    await render_page(callback, "admin_stop_confirm", execution=build_telegram_execution_context(callback))
    await callback.answer()


@router.callback_query(F.data == "admin_stop_bot_confirm")
async def stop_bot_confirmed(callback: CallbackQuery, state: FSMContext):
    """Bot stop confirmation - stops polling."""
    if not is_admin(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return
    
    await render_page(callback, "admin_stopping", execution=build_telegram_execution_context(callback))
    await answer_page(callback, "system_stopping_notice", show_alert=True)
    
    logger.info(f"🛑 Бот остановлен администратором {callback.from_user.id}")
    
    # We give time to send the message
    await asyncio.sleep(1)
    
    # Finishing the script
    sys.exit(0)


# ============================================================================
# DOWNLOADING LOGS
# ============================================================================

@router.callback_query(F.data == "admin_logs_menu")
async def show_logs_menu(callback: CallbackQuery, state: FSMContext):
    """Log download menu."""
    if not can_view_system(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return
        
    await render_page(callback, "admin_logs", execution=build_telegram_execution_context(callback))
    await callback.answer()

@router.callback_query(F.data == "admin_download_log_full")
async def download_log_full(callback: CallbackQuery, state: FSMContext):
    """Download the full log."""
    if not can_view_system(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return
    
    log_path = "logs/bot.log"
    if not os.path.exists(log_path):
        await answer_page(callback, "system_log_missing", show_alert=True)
        return
    
    # We respond to the callback before sending the file to avoid a timeout
    await callback.answer()
    
    await render_page(
        callback, "admin_log_full_document", media_policy="runtime",
        runtime_media=FSInputFile(log_path, filename="bot.log"), runtime_media_type="document",
        force_new=True, execution=build_telegram_execution_context(callback),
    )

@router.callback_query(F.data == "admin_download_log_errors")
async def download_log_errors(callback: CallbackQuery, state: FSMContext):
    """Downloading a log with errors."""
    if not can_view_system(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return
    
    log_path = "logs/bot.log"
    error_log_path = "logs/errors.log"
    
    if not os.path.exists(log_path):
        await answer_page(callback, "system_log_missing", show_alert=True)
        return
    
    try:
        with open(log_path, 'r', encoding='utf-8') as f_in, open(error_log_path, 'w', encoding='utf-8') as f_out:
            capturing = False
            for line in f_in:
                # Start of a new entry in the log format [2026-...
                if line.startswith('['):
                    if ' [ERROR] ' in line or ' [WARNING] ' in line or ' [CRITICAL] ' in line or ' [EXCEPTION] ' in line:
                        capturing = True
                        f_out.write(line)
                    else:
                        capturing = False
                elif capturing:
                    # Traceback lines
                    f_out.write(line)
    except Exception as e:
        logger.error(f"Ошибка при формировании лога ошибок: {e}")
        await answer_page(callback, "system_log_error", show_alert=True)
        return
    
    if not os.path.exists(error_log_path) or os.path.getsize(error_log_path) == 0:
        await answer_page(callback, "system_log_empty", show_alert=True)
        return
    
    # We respond to the callback before sending the file to avoid a timeout
    await callback.answer()
        
    await render_page(
        callback, "admin_log_errors_document", media_policy="runtime",
        runtime_media=FSInputFile(error_log_path, filename="errors.log"), runtime_media_type="document",
        force_new=True, execution=build_telegram_execution_context(callback),
    )


@router.callback_query(F.data == "admin_send_log_to_yadreno")
async def send_log_to_yadreno_admin(callback: CallbackQuery, state: FSMContext):
    """Sends bot.log to Yadreno Admin for analysis."""
    execution = build_telegram_execution_context(callback)
    if not _can_send_logs_to_yadreno(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return

    api_key = get_yadreno_admin_api_key()
    if not api_key:
        await callback.answer()
        await render_screen(callback, "yaa_no_key", context={"data": yadreno_page_data(controls="no_key")}, execution=execution)
        return

    log_path = Path("logs/bot.log")
    if not log_path.exists():
        await answer_page(callback, "system_log_missing", show_alert=True)
        return

    await callback.answer()
    from bot.utils.yadreno_admin_delivery import delivery_destination
    from bot.handlers.admin.yadreno_admin import (
        _YadrenoProgressRenderer,
        _activate_yadreno_chat_lane,
        _deliver_final_response,
        _show_yadreno_error,
    )

    await _activate_yadreno_chat_lane(state, YADRENO_ADMIN_CUSTOMIZATION_TOPIC_ID)
    status_message = await render_screen(callback, "yaa_log_upload", context={"data": yadreno_page_data(YADRENO_ADMIN_CUSTOMIZATION_TOPIC_ID)}, execution=execution)

    progress = _YadrenoProgressRenderer(
        status_message or callback.message,
        topic_id=YADRENO_ADMIN_CUSTOMIZATION_TOPIC_ID,
        execution=execution,
    )
    try:
        final = await run_dialog_with_uploads(
            callback.from_user.id,
            api_key,
            (
                "Проанализируй приложенный полный лог bot.log. "
                "Найди ошибки, предупреждения, вероятные причины и предложи конкретные действия."
            ),
            [YadrenoAdminUpload(log_path, "bot.log", "text/plain")],
            topic_id=YADRENO_ADMIN_CUSTOMIZATION_TOPIC_ID,
            progress_callback=progress.handle,
            destination=delivery_destination(execution),
        )
        await _deliver_final_response(
            progress.final_target,
            final,
            YADRENO_ADMIN_CUSTOMIZATION_TOPIC_ID,
            execution=execution,
        )
    except YadrenoAdminError as e:
        await _show_yadreno_error(progress.final_target, e, callback.from_user.id, YADRENO_ADMIN_CUSTOMIZATION_TOPIC_ID, execution=execution)


@router.callback_query(F.data == "admin_clear_logs_confirm")
async def confirm_clear_logs(callback: CallbackQuery, state: FSMContext):
    """Shows a warning before clearing logs."""
    if not is_admin(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return
    
    await render_page(callback, "admin_logs_clear_confirm", execution=build_telegram_execution_context(callback))
    await callback.answer()

@router.callback_query(F.data == "admin_clear_logs_do")
async def do_clear_logs(callback: CallbackQuery, state: FSMContext):
    """Clears log files."""
    if not is_admin(callback.from_user.id):
        await answer_page(callback, "system_access_denied", show_alert=True)
        return
    
    try:
        import glob
        
        # Clearing current files
        for log_path in ["logs/bot.log", "logs/errors.log"]:
            if os.path.exists(log_path):
                with open(log_path, 'w', encoding='utf-8') as f:
                    f.write("") 
                    
        # Delete old log files (bot.log.1, bot.log.2, etc.)
        for old_log in glob.glob("logs/bot.log.*"):
            if os.path.exists(old_log):
                try:
                    os.remove(old_log)
                except Exception as e:
                    logger.error(f"Не удалось удалить старый лог {old_log}: {e}")
                
        await answer_page(callback, "system_logs_cleared", show_alert=True)
    except Exception as e:
        logger.error(f"Ошибка при очистке логов: {e}")
        await answer_page(callback, "system_operation_error", context={"data": {"detail": str(e)[:180]}}, show_alert=True)
    
    await show_logs_menu(callback, state)
