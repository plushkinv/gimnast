"""Authorized administrator surface for form definitions and submissions."""
from __future__ import annotations

import json
from typing import Any, Mapping

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.utils.admin_navigation import (
    history_back_callback, history_list_data, parse_history_list, remember_history_list,
)

from bot.adapters.telegram.context import build_telegram_execution_context
from bot.adapters.telegram.forms import render_form_session, start_form_session
from bot.adapters.telegram.page_delivery import answer_page
from bot.services.form_definitions import (
    change_form_status, create_form, create_form_revision, delete_form_field,
    publish_form_revision, resolve_localized_text, save_form_field, update_form_revision,
)
from bot.states.admin_states import AdminStates
from bot.utils.admin import can_manage_forms, can_view_forms
from bot.utils.datetime_format import format_datetime_for_display
from bot.utils.page_renderer import render_page
from bot.utils.text import get_message_text_for_storage
from bot.utils.user_pages import detail_pages, pagination_data
from database.requests import (
    get_form, get_form_field, get_form_fields, get_form_revision, get_form_session,
    list_form_answers, list_form_revisions, list_form_sessions, list_forms,
)

router = Router()
ADMIN_FORM_PAGE_SIZE = 10


def _denied(user_id: int, *, manage: bool = False) -> bool:
    return not (can_manage_forms(user_id) if manage else can_view_forms(user_id))


async def _answer_denied(callback: CallbackQuery) -> None:
    await answer_page(callback, "admin_business_denied", show_alert=True)


def _form_data(form: Mapping[str, Any], *, locale: str) -> dict[str, Any]:
    draft = form.get("draft_revision_id")
    active = form.get("active_revision_id")
    archived = form["status"] == "archived"
    return {
        **{key: form.get(key) for key in (
            "id", "form_key", "status", "owner_type", "owner_id", "active_revision_number", "draft_revision_id")},
        "title": resolve_localized_text(form.get("active_title_json"), locale, fallback=str(form["form_key"])),
        "can_start": form["status"] == "active", "can_edit": bool(draft),
        "can_clone": not draft and bool(active),
        "can_activate": archived and bool(active),
        "can_archive": not archived,
    }


async def _show_form(callback: CallbackQuery, form_id: int) -> None:
    form = get_form(int(form_id))
    if form is None:
        await answer_page(callback, "admin_form_missing", show_alert=True)
        return
    execution = build_telegram_execution_context(callback)
    await render_page(callback, "admin_form", execution=execution, context={"data": _form_data(
        form, locale=execution.locale)})


async def _show_fields(callback: CallbackQuery, revision: Mapping[str, Any]) -> None:
    execution = build_telegram_execution_context(callback)
    fields = get_form_fields(int(revision["id"]))
    await render_page(callback, "admin_form_fields", execution=execution, context={"data": {
        "revision_id": revision["id"], "form_id": revision["form_id"], "count": len(fields),
        "fields": [{"id": field["id"], "position": int(field["position"]) + 1,
                    "label": resolve_localized_text(field.get("label_json"), execution.locale, fallback=field["field_key"])}
                   for field in fields],
    }})


@router.callback_query((F.data == "admin_forms") | F.data.startswith("admin_forms_page:"))
async def admin_forms(callback: CallbackQuery, state: FSMContext) -> None:
    if _denied(callback.from_user.id):
        await _answer_denied(callback)
        return
    await state.set_state(AdminStates.admin_menu)
    raw_page = str(callback.data or "").partition(":")[2]
    page = int(raw_page) if raw_page.isdigit() else 0
    rows, total = list_forms(status="all", offset=page * ADMIN_FORM_PAGE_SIZE, limit=ADMIN_FORM_PAGE_SIZE)
    execution = build_telegram_execution_context(callback)
    await render_page(callback, "admin_forms", execution=execution, context={"data": {
        "total": total, **pagination_data(page, total, ADMIN_FORM_PAGE_SIZE),
        "items": [_form_data(row, locale=execution.locale) for row in rows]}})
    await callback.answer()


@router.callback_query(F.data.startswith("admin_form:"))
async def admin_form_detail(callback: CallbackQuery) -> None:
    if _denied(callback.from_user.id):
        await _answer_denied(callback)
        return
    raw = str(callback.data or "").partition(":")[2]
    if not raw.isdigit():
        await answer_page(callback, "admin_form_missing", show_alert=True)
        return
    await _show_form(callback, int(raw))
    await callback.answer()


@router.callback_query(F.data == "admin_form_create")
async def admin_form_create(callback: CallbackQuery, state: FSMContext) -> None:
    if _denied(callback.from_user.id, manage=True):
        await _answer_denied(callback)
        return
    await state.set_state(AdminStates.form_create_json)
    await render_page(callback, "admin_form_create")
    await callback.answer()


def _json_payload(message: Message) -> dict[str, Any]:
    value = json.loads(get_message_text_for_storage(message, "plain"))
    if not isinstance(value, dict):
        raise ValueError("json_object_required")
    return value


@router.message(AdminStates.form_create_json)
async def admin_form_create_input(message: Message, state: FSMContext) -> None:
    if _denied(message.from_user.id, manage=True):
        await state.clear()
        return
    try:
        payload = _json_payload(message)
        form, _revision = create_form(
            form_key=payload.get("form_key"), title=payload.get("title"),
            audience=payload.get("audience", "user"), description=payload.get("description"),
            completion_text=payload.get("completion_text"), completion_page_key=payload.get("completion_page_key"),
            notify_admins=payload.get("notify_admins", False), execution=build_telegram_execution_context(message))
    except (TypeError, ValueError, KeyError, json.JSONDecodeError):
        await render_page(message, "admin_form_create_failed", force_new=True)
        return
    await state.set_state(AdminStates.admin_menu)
    await render_page(message, "admin_form_created", context={"data": {"id": form["id"]}}, force_new=True)


@router.callback_query(F.data.startswith("admin_form_clone:"))
async def admin_form_clone(callback: CallbackQuery) -> None:
    if _denied(callback.from_user.id, manage=True):
        await _answer_denied(callback)
        return
    raw = str(callback.data or "").partition(":")[2]
    try:
        form_id = int(raw)
        create_form_revision(form_id, execution=build_telegram_execution_context(callback))
    except (TypeError, ValueError, KeyError):
        await answer_page(callback, "admin_form_change_failed", show_alert=True)
        return
    await _show_form(callback, form_id)
    await answer_page(callback, "admin_form_draft_created")


@router.callback_query(F.data.startswith("admin_form_revision_edit:"))
async def admin_form_revision_edit(callback: CallbackQuery, state: FSMContext) -> None:
    if _denied(callback.from_user.id, manage=True):
        await _answer_denied(callback)
        return
    raw = str(callback.data or "").partition(":")[2]
    revision = get_form_revision(int(raw)) if raw.isdigit() else None
    if not revision or revision.get("status") != "draft":
        await answer_page(callback, "admin_form_draft_missing", show_alert=True)
        return
    await state.set_state(AdminStates.form_revision_json)
    await state.update_data(form_revision_id=int(revision["id"]), form_id=int(revision["form_id"]))
    await render_page(callback, "admin_form_revision_edit", context={"data": {"form_id": revision["form_id"]}})
    await callback.answer()


@router.message(AdminStates.form_revision_json)
async def admin_form_revision_input(message: Message, state: FSMContext) -> None:
    if _denied(message.from_user.id, manage=True):
        await state.clear()
        return
    data = await state.get_data()
    try:
        update_form_revision(int(data["form_revision_id"]), _json_payload(message), execution=build_telegram_execution_context(message))
    except (TypeError, ValueError, KeyError, json.JSONDecodeError):
        await render_page(message, "admin_form_change_failed", force_new=True)
        return
    await state.set_state(AdminStates.admin_menu)
    await render_page(message, "admin_form_revision_saved", context={"data": {"form_id": data["form_id"]}}, force_new=True)


@router.callback_query(F.data.startswith("admin_form_fields:"))
async def admin_form_fields(callback: CallbackQuery) -> None:
    if _denied(callback.from_user.id, manage=True):
        await _answer_denied(callback)
        return
    raw = str(callback.data or "").partition(":")[2]
    revision = get_form_revision(int(raw)) if raw.isdigit() else None
    if not revision or revision.get("status") != "draft":
        await answer_page(callback, "admin_form_draft_missing", show_alert=True)
        return
    await _show_fields(callback, revision)
    await callback.answer()


async def _start_field_editor(callback: CallbackQuery, state: FSMContext, *, revision_id: int, field_id: int | None) -> None:
    await state.set_state(AdminStates.form_field_json)
    await state.update_data(form_revision_id=revision_id, form_field_id=field_id)
    await render_page(callback, "admin_form_field_edit", context={"data": {"revision_id": revision_id}})


@router.callback_query(F.data.startswith("admin_form_field_add:"))
async def admin_form_field_add(callback: CallbackQuery, state: FSMContext) -> None:
    if _denied(callback.from_user.id, manage=True):
        await _answer_denied(callback)
        return
    raw = str(callback.data or "").partition(":")[2]
    revision = get_form_revision(int(raw)) if raw.isdigit() else None
    if not revision or revision.get("status") != "draft":
        await answer_page(callback, "admin_form_draft_missing", show_alert=True)
        return
    await _start_field_editor(callback, state, revision_id=int(raw), field_id=None)
    await callback.answer()


@router.callback_query(F.data.startswith("admin_form_field_edit:"))
async def admin_form_field_edit(callback: CallbackQuery, state: FSMContext) -> None:
    if _denied(callback.from_user.id, manage=True):
        await _answer_denied(callback)
        return
    raw = str(callback.data or "").partition(":")[2]
    field = get_form_field(int(raw)) if raw.isdigit() else None
    if not field or field.get("revision_status") != "draft":
        await answer_page(callback, "admin_form_field_missing", show_alert=True)
        return
    await _start_field_editor(callback, state, revision_id=int(field["form_revision_id"]), field_id=int(field["id"]))
    await callback.answer()


@router.message(AdminStates.form_field_json)
async def admin_form_field_input(message: Message, state: FSMContext) -> None:
    if _denied(message.from_user.id, manage=True):
        await state.clear()
        return
    data = await state.get_data()
    try:
        save_form_field(int(data["form_revision_id"]), _json_payload(message),
                        execution=build_telegram_execution_context(message),
                        field_id=int(data["form_field_id"]) if data.get("form_field_id") else None)
    except (TypeError, ValueError, KeyError, json.JSONDecodeError):
        await render_page(message, "admin_form_field_save_failed", force_new=True)
        return
    await state.set_state(AdminStates.admin_menu)
    await render_page(message, "admin_form_field_saved",
                      context={"data": {"revision_id": data["form_revision_id"]}}, force_new=True)


@router.callback_query(F.data.startswith("admin_form_field_delete:"))
async def admin_form_field_delete(callback: CallbackQuery) -> None:
    if _denied(callback.from_user.id, manage=True):
        await _answer_denied(callback)
        return
    raw = str(callback.data or "").partition(":")[2]
    field = get_form_field(int(raw)) if raw.isdigit() else None
    if not field:
        await answer_page(callback, "admin_form_field_missing", show_alert=True)
        return
    try:
        delete_form_field(int(field["id"]), execution=build_telegram_execution_context(callback))
    except (ValueError, KeyError):
        await answer_page(callback, "admin_form_change_failed", show_alert=True)
        return
    await _show_fields(callback, get_form_revision(int(field["form_revision_id"])))
    await answer_page(callback, "admin_form_field_deleted")


@router.callback_query(F.data.startswith("admin_form_publish:"))
async def admin_form_publish(callback: CallbackQuery) -> None:
    if _denied(callback.from_user.id, manage=True):
        await _answer_denied(callback)
        return
    raw = str(callback.data or "").partition(":")[2]
    revision = get_form_revision(int(raw)) if raw.isdigit() else None
    if not revision:
        await answer_page(callback, "admin_form_revision_missing", show_alert=True)
        return
    try:
        publish_form_revision(int(revision["id"]), execution=build_telegram_execution_context(callback))
    except (TypeError, ValueError, KeyError):
        await answer_page(callback, "admin_form_publish_failed", show_alert=True)
        return
    await _show_form(callback, int(revision["form_id"]))
    await answer_page(callback, "admin_form_published")


@router.callback_query(F.data.startswith("admin_form_status:"))
async def admin_form_status(callback: CallbackQuery) -> None:
    if _denied(callback.from_user.id, manage=True):
        await _answer_denied(callback)
        return
    parts = str(callback.data or "").split(":")
    if len(parts) != 3 or not parts[1].isdigit() or parts[2] not in {"active", "archived"}:
        await answer_page(callback, "admin_business_invalid_request", show_alert=True)
        return
    try:
        change_form_status(int(parts[1]), parts[2], execution=build_telegram_execution_context(callback))
    except (TypeError, ValueError, KeyError):
        await answer_page(callback, "admin_form_change_failed", show_alert=True)
        return
    await _show_form(callback, int(parts[1]))
    await answer_page(callback, "admin_form_status_changed")


@router.callback_query(F.data.startswith("admin_form_revisions:"))
async def admin_form_revisions(callback: CallbackQuery) -> None:
    if _denied(callback.from_user.id):
        await _answer_denied(callback)
        return
    raw = str(callback.data or "").partition(":")[2]
    form = get_form(int(raw)) if raw.isdigit() else None
    if not form:
        await answer_page(callback, "admin_form_missing", show_alert=True)
        return
    revisions = list_form_revisions(int(form["id"]))
    await render_page(callback, "admin_form_revisions", context={"data": {
        "form_id": form["id"], "items": [{
            "number": row["revision_number"], "status": row["status"], "audience": row["audience"],
            "fingerprint": str(row.get("schema_fingerprint") or "")[:12]} for row in revisions]}})
    await callback.answer()


@router.callback_query(F.data.startswith("admin_form_submissions:"))
async def admin_form_submissions(callback: CallbackQuery, state: FSMContext | None = None) -> None:
    if _denied(callback.from_user.id):
        await _answer_denied(callback)
        return
    parts = str(callback.data or "").split(":")
    raw = parts[1] if len(parts) in {2, 3, 4} else ""
    try:
        page, user_id = parse_history_list(callback.data, start=2)
    except ValueError:
        await answer_page(callback, "system_invalid_request", show_alert=True)
        return
    form = get_form(int(raw)) if raw.isdigit() else None
    if not form and not (raw == "0" and user_id is not None):
        await answer_page(callback, "admin_form_missing", show_alert=True)
        return
    form_id = int(form["id"]) if form else None
    sessions, total = list_form_sessions(form_id=form_id, actor_user_id=user_id, offset=page * 20, limit=20)
    execution = build_telegram_execution_context(callback)
    navigation = history_list_data(user_id, f"admin_form:{form_id}")
    await remember_history_list(state, "forms", user_id, f"admin_form_submissions:{form_id or 0}:{page}{navigation['user_suffix']}")
    await render_page(callback, "admin_form_submissions", execution=execution, context={"data": {
        **navigation, "form_id": form_id or 0, "total": total, **pagination_data(page, total, 20), "items": [{
            "session_id": item["form_session_id"], "status": item["status"], "user_id": item["actor_user_id"],
            "form_key": item["form_key"],
            "created_at": format_datetime_for_display(item["created_at"], timezone_name=execution.timezone)[:16]}
            for item in sessions]}})
    await callback.answer()


@router.callback_query(F.data.startswith("admin_form_submission:"))
async def admin_form_submission(callback: CallbackQuery, state: FSMContext | None = None) -> None:
    if _denied(callback.from_user.id):
        await _answer_denied(callback)
        return
    parts = str(callback.data or "").split(":")
    session_id = parts[1] if len(parts) in {2, 3} else ""
    page = int(parts[2]) if len(parts) == 3 and parts[2].isdigit() else 0
    session = get_form_session(session_id)
    if session is None:
        await answer_page(callback, "admin_form_submission_missing", show_alert=True)
        return
    answers = list_form_answers(session_id)
    execution = build_telegram_execution_context(callback)
    projection = detail_pages([{
        "label": resolve_localized_text(answer.get("label_json"), execution.locale, fallback=answer["field_key"]),
        "value": json.dumps(json.loads(answer["value_json"]), ensure_ascii=False, separators=(",", ":")),
        "attachment_id": (json.loads(answer["value_json"]).get("reference", {}).get("token")
                          if answer["answer_kind"] == "media" and json.loads(answer["value_json"]).get("reference", {}).get("provider") == "core" else None),
    } for answer in answers], page)
    await render_page(callback, "admin_form_submission", execution=execution, context={"data": {
        "session_id": session_id, "status": session["status"], "user_id": session["actor_user_id"],
        "attachments": [item for item in projection["items"] if item.get("attachment_id")],
        "back_callback": await history_back_callback(state, "forms", int(session["actor_user_id"]), f"admin_form_submissions:{session['form_id']}"),
        "form_id": session["form_id"], **projection, "answers": projection["items"]}})
    await callback.answer()


@router.callback_query(F.data.startswith("admin_form_start:"))
async def admin_form_start(callback: CallbackQuery) -> None:
    if _denied(callback.from_user.id):
        await _answer_denied(callback)
        return
    raw = str(callback.data or "").partition(":")[2]
    if not raw.isdigit():
        await answer_page(callback, "admin_form_missing", show_alert=True)
        return
    result = start_form_session(
        int(raw), actor_telegram_id=callback.from_user.id, chat_id=callback.message.chat.id,
        execution=build_telegram_execution_context(callback),
        thread_id=getattr(callback.message, "message_thread_id", None) or 0,
        started_by="admin", conflict_policy="reject", allow_admin_preview=can_manage_forms(callback.from_user.id))
    if not result.ready or not result.interaction:
        await answer_page(callback, "admin_form_start_failed", show_alert=True)
        return
    await render_form_session(callback, str(result.interaction["session_id"]))
    await callback.answer()


__all__ = ["router"]
