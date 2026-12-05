"""Administrator builder, run recovery, and bounded event diagnostics."""
from __future__ import annotations

import json
import uuid
from collections.abc import Mapping

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.adapters.telegram.context import build_telegram_execution_context
from bot.adapters.telegram.page_delivery import answer_page
from bot.services.authorization import AuthorizationDenied
from bot.services.form_definitions import resolve_localized_text
from bot.services.fulfillment_templates import create_stock_fulfillment_template
from bot.services.workflow_definitions import (
    change_workflow_status, create_workflow, create_workflow_revision, delete_workflow_step,
    publish_workflow_revision, save_workflow_step, update_workflow_revision,
)
from bot.services.workflow_runtime import (
    cancel_workflow_run, execute_workflow_run, hydrate_workflow_run, resume_workflow_admin,
    retry_workflow_run, start_workflow_run,
)
from bot.states.admin_states import AdminStates
from bot.utils.admin import (
    can_manage_events, can_manage_workflows, can_view_events, can_view_forms,
    can_view_jobs, can_view_workflows,
)
from bot.utils.page_renderer import render_page
from bot.utils.text import get_message_text_for_storage
from bot.utils.user_pages import pagination_data
from database.requests import (
    get_event_record, get_workflow, get_workflow_revision, get_workflow_run, get_workflow_step,
    get_workflow_steps, get_workflow_step_run, list_workflow_step_runs,
    list_background_jobs, list_workflow_revision_records,
    list_domain_event_records, list_event_delivery_records, list_workflow_runs,
    list_workflows, retry_event_record,
)

router = Router()


def _denied(user_id: int, *, manage: bool = False, events: bool = False) -> bool:
    if events:
        return not (can_manage_events(user_id) if manage else can_view_events(user_id))
    return not (can_manage_workflows(user_id) if manage else can_view_workflows(user_id))


async def _answer_denied(callback: CallbackQuery) -> None:
    await answer_page(callback, "admin_business_denied", show_alert=True)


def _title(value: object, fallback: str, *, locale: str) -> str:
    return resolve_localized_text(value, locale, fallback=fallback)


@router.callback_query(F.data == "admin_scenarios")
async def admin_scenarios(callback: CallbackQuery, state: FSMContext) -> None:
    if not any(check(callback.from_user.id) for check in (
        can_view_forms, can_view_workflows, can_view_events, can_view_jobs,
    )):
        await _answer_denied(callback)
        return
    await state.clear()
    await render_page(callback, "admin_scenarios")
    await callback.answer()


@router.callback_query(F.data == "admin_workflows")
@router.callback_query(F.data.startswith("admin_workflows:"))
async def admin_workflows(callback: CallbackQuery, state: FSMContext) -> None:
    if _denied(callback.from_user.id):
        await _answer_denied(callback)
        return
    await state.clear()
    raw = str(callback.data).partition(":")[2]
    page = int(raw) if raw.isdigit() else 0
    rows, total = list_workflows(status="all", offset=page * 10, limit=10)
    execution = build_telegram_execution_context(callback)
    await render_page(callback, "admin_workflows", execution=execution, context={"data": {
        "total": total, **pagination_data(page, total, 10),
        "items": [{"id": row["id"], "status": row["status"],
                   "title": _title(row.get("active_title_json"), str(row["workflow_key"]), locale=execution.locale)} for row in rows]}})
    await callback.answer()


async def _show_workflow(callback: CallbackQuery, workflow_id: int) -> None:
    definition = get_workflow(int(workflow_id))
    if definition is None:
        await answer_page(callback, "admin_workflow_missing", show_alert=True)
        return
    active = get_workflow_revision(int(definition["active_revision_id"])) if definition.get("active_revision_id") else None
    draft_id = definition.get("draft_revision_id")
    _, revision_count = list_workflow_revision_records(workflow_id, limit=1)
    archived = definition["status"] == "archived"
    execution = build_telegram_execution_context(callback)
    await render_page(callback, "admin_workflow", execution=execution, context={"data": {
        "id": workflow_id, "workflow_key": definition["workflow_key"], "status": definition["status"],
        "title": _title(active.get("title_json") if active else None, str(definition["workflow_key"]), locale=execution.locale),
        "revision_number": active["revision_number"] if active else None,
        "trigger_type": active["trigger_type"] if active else None, "revision_count": revision_count,
        "has_active": bool(active), "can_edit": bool(draft_id),
        "draft_id": draft_id, "can_clone": not draft_id,
        "archived": archived, "target_status": "active" if archived else "archived",
    }})


@router.callback_query(F.data.startswith("admin_workflow:"))
async def admin_workflow_detail(callback: CallbackQuery) -> None:
    if _denied(callback.from_user.id):
        await _answer_denied(callback)
        return
    raw = str(callback.data).split(":", 1)[1]
    if raw.isdigit():
        await _show_workflow(callback, int(raw))
    await callback.answer()


@router.callback_query(F.data == "admin_workflow_create")
async def admin_workflow_create(callback: CallbackQuery, state: FSMContext) -> None:
    if _denied(callback.from_user.id, manage=True):
        await _answer_denied(callback)
        return
    await state.set_state(AdminStates.workflow_create_json)
    await render_page(callback, "admin_workflow_create")
    await callback.answer()


@router.message(AdminStates.workflow_create_json)
async def admin_workflow_create_input(message: Message, state: FSMContext) -> None:
    if _denied(message.from_user.id, manage=True):
        await state.clear()
        return
    try:
        payload = json.loads(get_message_text_for_storage(message, "plain"))
        if not isinstance(payload, Mapping):
            raise TypeError("json_object_required")
        workflow, _ = create_workflow(
            workflow_key=payload.get("workflow_key"), title=payload.get("title"),
            audience=payload.get("audience", "user"), description=payload.get("description"),
            trigger_type=payload.get("trigger_type", "manual"), trigger_config=payload.get("trigger_config"),
            execution=build_telegram_execution_context(message))
    except (TypeError, ValueError, KeyError, PermissionError):
        await render_page(message, "admin_workflow_save_failed")
        return
    await state.clear()
    await render_page(message, "admin_workflow_created",
                      context={"data": {"id": workflow["id"], "workflow_key": workflow["workflow_key"]}})


@router.callback_query(F.data == "admin_fulfillment_template_create")
async def admin_fulfillment_template_create(callback: CallbackQuery, state: FSMContext) -> None:
    if _denied(callback.from_user.id, manage=True):
        await _answer_denied(callback)
        return
    await state.set_state(AdminStates.fulfillment_template_json)
    await render_page(callback, "admin_fulfillment_template_create")
    await callback.answer()


@router.message(AdminStates.fulfillment_template_json)
async def admin_fulfillment_template_input(message: Message, state: FSMContext) -> None:
    if _denied(message.from_user.id, manage=True):
        await state.clear()
        return
    try:
        payload = json.loads(get_message_text_for_storage(message, "plain"))
        if not isinstance(payload, Mapping):
            raise TypeError("json_object_required")
        unknown = set(payload) - {"template_key", "workflow_key", "title", "offer_id", "configuration"}
        if unknown:
            raise ValueError(f"unknown template fields: {sorted(unknown)}")
        result = create_stock_fulfillment_template(
            template_key=payload.get("template_key"), workflow_key=payload.get("workflow_key"),
            title=payload.get("title"), configuration=payload.get("configuration"), offer_id=payload.get("offer_id"),
            execution=build_telegram_execution_context(message))
    except (TypeError, ValueError, KeyError, PermissionError):
        await render_page(message, "admin_workflow_save_failed")
        return
    await state.clear()
    await render_page(message, "admin_fulfillment_template_created",
                      context={"data": {"id": result.workflow["id"], "has_offer": result.offer is not None}})


@router.callback_query(F.data.startswith("admin_workflow_clone:"))
async def admin_workflow_clone(callback: CallbackQuery) -> None:
    if _denied(callback.from_user.id, manage=True):
        await _answer_denied(callback)
        return
    workflow_id = int(str(callback.data).rsplit(":", 1)[1])
    create_workflow_revision(workflow_id, execution=build_telegram_execution_context(callback))
    await _show_workflow(callback, workflow_id)
    await answer_page(callback, "admin_workflow_revision_created")


@router.callback_query(F.data.startswith("admin_workflow_revision_edit:"))
async def admin_workflow_revision_edit(callback: CallbackQuery, state: FSMContext) -> None:
    if _denied(callback.from_user.id, manage=True):
        await _answer_denied(callback)
        return
    revision_id = int(str(callback.data).rsplit(":", 1)[1])
    revision = get_workflow_revision(revision_id)
    if revision is None:
        await answer_page(callback, "admin_workflow_revision_missing", show_alert=True)
        return
    await state.set_state(AdminStates.workflow_revision_json)
    await state.update_data(workflow_revision_id=revision_id, workflow_id=int(revision["workflow_id"]))
    await render_page(callback, "admin_workflow_revision_edit", context={"data": {"workflow_id": revision["workflow_id"]}})
    await callback.answer()


@router.message(AdminStates.workflow_revision_json)
async def admin_workflow_revision_input(message: Message, state: FSMContext) -> None:
    if _denied(message.from_user.id, manage=True):
        await state.clear()
        return
    data = await state.get_data()
    try:
        patch = json.loads(get_message_text_for_storage(message, "plain"))
        update_workflow_revision(int(data["workflow_revision_id"]), patch, execution=build_telegram_execution_context(message))
    except (TypeError, ValueError, KeyError, PermissionError):
        await render_page(message, "admin_workflow_save_failed")
        return
    await state.clear()
    await render_page(message, "admin_workflow_revision_saved", context={"data": {"id": data["workflow_id"]}})


async def _show_steps(callback: CallbackQuery, revision_id: int, page: int = 0) -> None:
    revision = get_workflow_revision(revision_id)
    if revision is None:
        await answer_page(callback, "admin_workflow_revision_missing", show_alert=True)
        return
    steps = get_workflow_steps(revision_id)  # A revision is bounded to 200 steps.
    await render_page(callback, "admin_workflow_steps", context={"data": {
        "revision_id": revision_id, "workflow_id": revision["workflow_id"], "revision_number": revision["revision_number"],
        "total": len(steps), **pagination_data(page, len(steps), 10), "is_draft": revision["status"] == "draft",
        "items": [{"id": step["id"], "position": int(step["position"]) + 1,
                   "step_key": step["step_key"], "action_type": step["action_type"]} for step in steps[page * 10:(page + 1) * 10]]} })


@router.callback_query(F.data.startswith("admin_workflow_steps:"))
async def admin_workflow_steps(callback: CallbackQuery) -> None:
    if _denied(callback.from_user.id):
        await _answer_denied(callback)
        return
    raw, _, raw_page = str(callback.data).partition(":")[2].partition(":")
    if not raw.isdigit():
        await answer_page(callback, "action_unavailable", show_alert=True)
        return
    await _show_steps(callback, int(raw), int(raw_page) if raw_page.isdigit() else 0)
    await callback.answer()


@router.callback_query(F.data.startswith("admin_workflow_revisions:"))
async def admin_workflow_revisions(callback: CallbackQuery) -> None:
    if _denied(callback.from_user.id):
        await _answer_denied(callback)
        return
    raw, _, raw_page = str(callback.data).partition(":")[2].partition(":")
    if not raw.isdigit():
        await answer_page(callback, "action_unavailable", show_alert=True)
        return
    page = int(raw_page) if raw_page.isdigit() else 0
    rows, total = list_workflow_revision_records(int(raw), offset=page * 10, limit=10)
    await render_page(callback, "admin_workflow_revisions", context={"data": {
        "workflow_id": int(raw), "total": total, **pagination_data(page, total, 10),
        "items": [{key: row[key] for key in ("id", "revision_number", "status")} for row in rows],
    }})
    await callback.answer()


@router.callback_query(F.data.startswith("admin_workflow_step:"))
async def admin_workflow_step_detail(callback: CallbackQuery) -> None:
    if _denied(callback.from_user.id):
        await _answer_denied(callback)
        return
    raw = str(callback.data).partition(":")[2]
    step = get_workflow_step(int(raw)) if raw.isdigit() else None
    if step is None:
        await answer_page(callback, "admin_workflow_step_missing", show_alert=True)
        return
    revision = get_workflow_revision(int(step["workflow_revision_id"]))
    await render_page(callback, "admin_workflow_step", context={"data": {
        **{key: step.get(key) for key in ("id", "workflow_revision_id", "step_key", "action_type", "max_attempts",
                                        "next_step_key", "false_step_key", "failure_step_key")},
        "is_draft": revision["status"] == "draft",
    }})
    await callback.answer()


async def _start_step_editor(callback: CallbackQuery, state: FSMContext, revision_id: int, step_id: int | None) -> None:
    await state.set_state(AdminStates.workflow_step_json)
    await state.update_data(workflow_revision_id=revision_id, workflow_step_id=step_id)
    await render_page(callback, "admin_workflow_step_edit", context={"data": {"revision_id": revision_id, "step_id": step_id}})


@router.callback_query(F.data.startswith("admin_workflow_step_add:"))
async def admin_workflow_step_add(callback: CallbackQuery, state: FSMContext) -> None:
    if _denied(callback.from_user.id, manage=True):
        await _answer_denied(callback)
        return
    await _start_step_editor(callback, state, int(str(callback.data).rsplit(":", 1)[1]), None)
    await callback.answer()


@router.callback_query(F.data.startswith("admin_workflow_step_edit:"))
async def admin_workflow_step_edit(callback: CallbackQuery, state: FSMContext) -> None:
    if _denied(callback.from_user.id, manage=True):
        await _answer_denied(callback)
        return
    step_id = int(str(callback.data).rsplit(":", 1)[1])
    step = get_workflow_step(step_id)
    if step is None:
        await answer_page(callback, "admin_workflow_step_missing", show_alert=True)
        return
    await _start_step_editor(callback, state, int(step["workflow_revision_id"]), step_id)
    await callback.answer()


@router.message(AdminStates.workflow_step_json)
async def admin_workflow_step_input(message: Message, state: FSMContext) -> None:
    if _denied(message.from_user.id, manage=True):
        await state.clear()
        return
    data = await state.get_data()
    try:
        spec = json.loads(get_message_text_for_storage(message, "plain"))
        save_workflow_step(int(data["workflow_revision_id"]), spec, execution=build_telegram_execution_context(message),
                           step_id=int(data["workflow_step_id"]) if data.get("workflow_step_id") else None)
    except (TypeError, ValueError, KeyError, PermissionError):
        await render_page(message, "admin_workflow_save_failed")
        return
    await state.clear()
    await render_page(message, "admin_workflow_step_saved", context={"data": {"revision_id": data["workflow_revision_id"]}})


@router.callback_query(F.data.startswith("admin_workflow_step_delete:"))
async def admin_workflow_step_delete(callback: CallbackQuery, state: FSMContext) -> None:
    if _denied(callback.from_user.id, manage=True):
        await _answer_denied(callback)
        return
    step_id = int(str(callback.data).rsplit(":", 1)[1])
    step = get_workflow_step(step_id)
    if step:
        delete_workflow_step(step_id, execution=build_telegram_execution_context(callback))
        await state.clear()
        await _show_steps(callback, int(step["workflow_revision_id"]))
    await answer_page(callback, "admin_workflow_step_deleted")


@router.callback_query(F.data.startswith("admin_workflow_publish:"))
async def admin_workflow_publish(callback: CallbackQuery) -> None:
    if _denied(callback.from_user.id, manage=True):
        await _answer_denied(callback)
        return
    revision_id = int(str(callback.data).rsplit(":", 1)[1])
    try:
        workflow, _ = publish_workflow_revision(revision_id, execution=build_telegram_execution_context(callback))
    except (TypeError, ValueError, KeyError):
        await answer_page(callback, "admin_workflow_publish_failed", show_alert=True)
        return
    await _show_workflow(callback, int(workflow["id"]))
    await answer_page(callback, "admin_workflow_published")


@router.callback_query(F.data.startswith("admin_workflow_status:"))
async def admin_workflow_status(callback: CallbackQuery) -> None:
    if _denied(callback.from_user.id, manage=True):
        await _answer_denied(callback)
        return
    _, workflow_id, status = str(callback.data).rsplit(":", 2)
    change_workflow_status(int(workflow_id), status, execution=build_telegram_execution_context(callback))
    await _show_workflow(callback, int(workflow_id))
    await answer_page(callback, "admin_workflow_status_changed")


@router.callback_query(F.data.startswith("admin_workflow_run:"))
async def admin_workflow_run(callback: CallbackQuery) -> None:
    if _denied(callback.from_user.id, manage=True):
        await _answer_denied(callback)
        return
    workflow_id = int(str(callback.data).rsplit(":", 1)[1])
    key = f"admin:{uuid.uuid5(uuid.NAMESPACE_URL, f'{callback.id}:{workflow_id}').hex}"
    execution = build_telegram_execution_context(callback, correlation_id=key)
    started = start_workflow_run(workflow_id, execution=execution, trigger_type="admin",
                                 subject={"type": "user", "key": str(execution.actor_id), "user_id": execution.actor_id},
                                 idempotency_key=key)
    run = await execute_workflow_run(str(started.run["run_id"]))
    await _show_run(callback, run)
    await callback.answer()


async def _show_runs(callback: CallbackQuery, workflow_id: int, page: int = 0) -> None:
    rows, total = list_workflow_runs(workflow_id=workflow_id, offset=page * 10, limit=10)
    await render_page(callback, "admin_workflow_runs", context={"data": {
        "total": total, **pagination_data(page, total, 10), "workflow_id": workflow_id, "items": [
            {"status": row["status"], "run_id": row["run_id"], "short_id": str(row["run_id"])[:10]} for row in rows]}})


@router.callback_query(F.data.startswith("admin_workflow_runs:"))
async def admin_workflow_runs(callback: CallbackQuery) -> None:
    if _denied(callback.from_user.id):
        await _answer_denied(callback)
        return
    raw, _, raw_page = str(callback.data).partition(":")[2].partition(":")
    if not raw.isdigit():
        await answer_page(callback, "action_unavailable", show_alert=True)
        return
    await _show_runs(callback, int(raw), int(raw_page) if raw_page.isdigit() else 0)
    await callback.answer()


async def _show_run(callback: CallbackQuery, raw_run: Mapping[str, object]) -> None:
    run = hydrate_workflow_run(raw_run) or dict(raw_run)
    step = get_workflow_step_run(str(run["run_id"]), str(run["current_step_key"])) if run.get("current_step_key") else None
    await render_page(callback, "admin_workflow_run", context={"data": {
        **{key: run.get(key) for key in ("run_id", "version", "workflow_id", "workflow_key", "revision_number", "status", "current_step_key", "last_error_code")},
        "can_resume": run["status"] == "awaiting_admin",
        "can_retry": run["status"] in {"failed", "awaiting_external"},
        "can_cancel": run["status"] not in {"completed", "failed", "canceled"},
        "workflow_revision_id": run["workflow_revision_id"],
        "current_step_id": step["workflow_step_id"] if step else None,
    }})


@router.callback_query(F.data.startswith("admin_workflow_history:"))
async def admin_workflow_history(callback: CallbackQuery) -> None:
    if _denied(callback.from_user.id):
        await _answer_denied(callback)
        return
    run_id, _, raw_page = str(callback.data).partition(":")[2].partition(":")
    page = int(raw_page) if raw_page.isdigit() else 0
    rows = list_workflow_step_runs(run_id)  # At most 200 persisted step states.
    await render_page(callback, "admin_workflow_history", context={"data": {
        "run_id": run_id, "total": len(rows), **pagination_data(page, len(rows), 3),
        "items": [{key: row.get(key) for key in ("workflow_step_id", "step_key", "status", "attempts", "last_error_code")}
                  for row in rows[page * 3:(page + 1) * 3]],
    }})
    await callback.answer()


@router.callback_query(F.data.startswith("admin_workflow_jobs:"))
async def admin_workflow_jobs(callback: CallbackQuery) -> None:
    if _denied(callback.from_user.id) or not can_view_jobs(callback.from_user.id):
        await _answer_denied(callback)
        return
    run_id, _, raw_page = str(callback.data).partition(":")[2].partition(":")
    page = int(raw_page) if raw_page.isdigit() else 0
    rows, total = list_background_jobs(workflow_run_id=run_id, offset=page * 10, limit=10)
    await render_page(callback, "admin_workflow_jobs", context={"data": {
        "run_id": run_id, "total": total, **pagination_data(page, total, 10),
        "items": [{key: row[key] for key in ("job_id", "job_type", "state")} for row in rows],
    }})
    await callback.answer()


@router.callback_query(F.data.startswith("admin_workflow_run_detail:"))
async def admin_workflow_run_detail(callback: CallbackQuery) -> None:
    if _denied(callback.from_user.id):
        await _answer_denied(callback)
        return
    run = get_workflow_run(str(callback.data).split(":", 1)[1])
    if run:
        await _show_run(callback, run)
    await callback.answer()


@router.callback_query(F.data.startswith("wf_resume:"))
async def admin_workflow_run_resume(callback: CallbackQuery) -> None:
    if _denied(callback.from_user.id, manage=True):
        await _answer_denied(callback)
        return
    try:
        _, run_id, version = str(callback.data).split(":")
        run = await resume_workflow_admin(
            run_id, execution=build_telegram_execution_context(callback), expected_run_version=int(version),
        )
    except (AuthorizationDenied, ValueError, RuntimeError):
        await answer_page(callback, "action_unavailable", show_alert=True)
        return
    await _show_run(callback, run)
    await answer_page(callback, "admin_workflow_run_resumed")


@router.callback_query(F.data.startswith("admin_workflow_run_retry:"))
async def admin_workflow_run_retry(callback: CallbackQuery) -> None:
    if _denied(callback.from_user.id, manage=True):
        await _answer_denied(callback)
        return
    run = await retry_workflow_run(str(callback.data).split(":", 1)[1], execution=build_telegram_execution_context(callback))
    await _show_run(callback, run)
    await answer_page(callback, "admin_workflow_run_retried")


@router.callback_query(F.data.startswith("admin_workflow_run_cancel:"))
async def admin_workflow_run_cancel(callback: CallbackQuery) -> None:
    if _denied(callback.from_user.id, manage=True):
        await _answer_denied(callback)
        return
    run = await cancel_workflow_run(str(callback.data).split(":", 1)[1], execution=build_telegram_execution_context(callback))
    await _show_run(callback, run)
    await answer_page(callback, "admin_workflow_run_canceled")


@router.callback_query(F.data == "admin_events")
@router.callback_query(F.data.startswith("admin_events:"))
async def admin_events(callback: CallbackQuery) -> None:
    if _denied(callback.from_user.id, events=True):
        await _answer_denied(callback)
        return
    raw = str(callback.data).partition(":")[2]
    page = int(raw) if raw.isdigit() else 0
    rows, total = list_domain_event_records(offset=page * 10, limit=10)
    await render_page(callback, "admin_events", context={"data": {
        "total": total, **pagination_data(page, total, 10),
        "items": [{key: row[key] for key in ("event_type", "status", "event_origin", "event_ref")} for row in rows]}})
    await callback.answer()


@router.callback_query(F.data.startswith("admin_event:"))
async def admin_event_detail(callback: CallbackQuery) -> None:
    if _denied(callback.from_user.id, events=True):
        await _answer_denied(callback)
        return
    _, origin, event_ref = str(callback.data).split(":", 2)
    await _show_event(callback, origin, event_ref)
    await callback.answer()


async def _show_event(callback: CallbackQuery, origin: str, event_ref: str) -> None:
    event = get_event_record(origin, event_ref)
    if event is None:
        await answer_page(callback, "admin_event_missing", show_alert=True)
        return
    deliveries = list_event_delivery_records(origin, event_ref)
    await render_page(callback, "admin_event", context={"data": {
        **{key: event.get(key) for key in ("event_id", "event_type", "source_type", "status", "attempts", "correlation_id", "last_error_code")},
        "delivery_count": len(deliveries), "origin": origin, "event_ref": event_ref,
        "can_retry": event["status"] in {"retryable_failed", "terminal_failed"},
    }})


@router.callback_query(F.data.startswith("admin_event_retry:"))
async def admin_event_retry(callback: CallbackQuery) -> None:
    if _denied(callback.from_user.id, manage=True, events=True):
        await _answer_denied(callback)
        return
    _, origin, event_ref = str(callback.data).split(":", 2)
    from bot.services.domain_events import retry_domain_event
    retry_domain_event(origin, event_ref, execution=build_telegram_execution_context(callback))
    from bot.services.domain_events import process_domain_event
    await process_domain_event(origin, event_ref)
    await _show_event(callback, origin, event_ref)
    await answer_page(callback, "admin_event_processed")


__all__ = ["router"]
