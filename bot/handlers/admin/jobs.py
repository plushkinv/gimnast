"""Administrator schedules, durable jobs, worker state, and recovery actions."""
from __future__ import annotations

import json
from collections.abc import Mapping
from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.adapters.telegram.context import build_telegram_execution_context
from bot.adapters.telegram.page_delivery import answer_page
from bot.services.background_jobs import (
    cancel_background_job, get_background_job_detail, job_runtime_overview,
    list_background_job_records, retry_background_job,
)
from bot.services.domain_events import process_pending_domain_events
from bot.services.schedules import (
    create_schedule_definition, get_schedule_detail, list_schedule_records,
    process_scheduled_job, run_schedule_now, set_schedule_status, update_schedule_definition,
    retry_scheduled_job,
)
from bot.services.temp_files import temp_usage
from bot.states.admin_states import AdminStates
from bot.utils.admin import can_manage_jobs, can_view_jobs
from bot.utils.datetime_format import format_datetime_for_display
from bot.utils.page_renderer import render_page
from bot.utils.text import get_message_text_for_storage
from bot.utils.user_pages import pagination_data
from database.requests import get_scheduled_job, list_scheduled_jobs

router = Router()


async def _deny(callback: CallbackQuery) -> None:
    await answer_page(callback, "admin_business_denied", show_alert=True)


@router.callback_query(F.data == "admin_jobs")
async def admin_jobs(callback: CallbackQuery, state: FSMContext) -> None:
    if not can_view_jobs(callback.from_user.id):
        await _deny(callback)
        return
    await state.clear()
    overview = job_runtime_overview()
    counts = overview.get("counts") or {}
    await render_page(callback, "admin_jobs", context={"data": {
        "queued": int(counts.get("queued", 0)),
        "running": int(counts.get("claimed", 0)) + int(counts.get("running", 0)),
        "failed": int(counts.get("retryable_failed", 0)) + int(counts.get("terminal_failed", 0)),
        "stuck": int(overview.get("stuck", 0)),
    }})
    await callback.answer()


@router.callback_query(F.data == "admin_schedules")
@router.callback_query(F.data.startswith("admin_schedules:"))
async def admin_schedules(callback: CallbackQuery, state: FSMContext) -> None:
    if not can_view_jobs(callback.from_user.id):
        await _deny(callback)
        return
    await state.clear()
    raw = str(callback.data).partition(":")[2]
    page = int(raw) if raw.isdigit() else 0
    rows, total = list_schedule_records(status="all", offset=page * 10, limit=10)
    await render_page(callback, "admin_schedules", context={"data": {
        "total": total, **pagination_data(page, total, 10),
        "items": [{key: row[key] for key in ("id", "schedule_key", "status")} for row in rows]}})
    await callback.answer()


async def _show_schedule(callback: CallbackQuery, schedule_id: int) -> None:
    schedule = get_schedule_detail(int(schedule_id))
    if schedule is None:
        await answer_page(callback, "admin_schedule_missing", show_alert=True)
        return
    execution = build_telegram_execution_context(callback)
    await render_page(callback, "admin_schedule", execution=execution, context={"data": {
        **{key: schedule.get(key) for key in ("id", "schedule_key", "status", "schedule_type",
              "timezone", "target_type", "next_run_at", "occurrence_count", "last_error_code")},
        "next_run_at": format_datetime_for_display(schedule.get("next_run_at"), timezone_name=execution.timezone),
        "display_timezone": execution.timezone,
        "can_edit": not schedule.get("is_system") and not schedule.get("is_ephemeral"),
        "can_pause": schedule["status"] == "active",
        "can_activate": schedule["status"] != "active",
    }})


@router.callback_query(F.data.startswith("admin_schedule:"))
async def admin_schedule_detail(callback: CallbackQuery) -> None:
    if not can_view_jobs(callback.from_user.id):
        await _deny(callback)
        return
    await _show_schedule(callback, int(str(callback.data).rsplit(":", 1)[1]))
    await callback.answer()


@router.callback_query(F.data.startswith("admin_schedule_history:"))
async def admin_schedule_history(callback: CallbackQuery) -> None:
    if not can_view_jobs(callback.from_user.id):
        await _deny(callback)
        return
    _, schedule_id, page = str(callback.data).split(":")
    page = max(0, int(page))
    if get_schedule_detail(int(schedule_id)) is None:
        await answer_page(callback, "admin_schedule_missing", show_alert=True)
        return
    rows, total = list_scheduled_jobs(schedule_definition_id=int(schedule_id), offset=page * 10, limit=10)
    execution = build_telegram_execution_context(callback)
    await render_page(callback, "admin_schedule_history", execution=execution, context={"data": {
        "id": int(schedule_id), "page": page, "total": total, "display_timezone": execution.timezone,
        **pagination_data(page, total, 10),
        "items": [{"occurrence_id": row["occurrence_id"], "status": row["status"],
                   "scheduled_for": format_datetime_for_display(row["scheduled_for"], timezone_name=execution.timezone)} for row in rows],
    }})
    await callback.answer()


async def _show_occurrence(callback: CallbackQuery, occurrence_id: str, page: int) -> None:
    occurrence = get_scheduled_job(occurrence_id)
    if occurrence is None:
        await answer_page(callback, "admin_occurrence_missing", show_alert=True)
        return
    execution = build_telegram_execution_context(callback)
    await render_page(callback, "admin_occurrence", execution=execution, context={"data": {
        **{key: occurrence.get(key) for key in ("occurrence_id", "schedule_definition_id", "status", "attempts", "last_error_code")},
        **{key: format_datetime_for_display(occurrence.get(key), timezone_name=execution.timezone)
           for key in ("scheduled_for", "available_at", "updated_at")},
        "display_timezone": execution.timezone, "page": page,
        "can_retry": occurrence["status"] in {"retryable_failed", "terminal_failed"},
    }})


@router.callback_query(F.data.startswith("admin_occurrence:"))
async def admin_occurrence_detail(callback: CallbackQuery) -> None:
    if not can_view_jobs(callback.from_user.id):
        await _deny(callback)
        return
    _, occurrence_id, page = str(callback.data).split(":")
    await _show_occurrence(callback, occurrence_id, max(0, int(page)))
    await callback.answer()


@router.callback_query(F.data.startswith("admin_occurrence_retry:"))
async def admin_occurrence_retry(callback: CallbackQuery) -> None:
    if not can_manage_jobs(callback.from_user.id):
        await _deny(callback)
        return
    _, occurrence_id, page = str(callback.data).split(":")
    try:
        retry_scheduled_job(occurrence_id, execution=build_telegram_execution_context(callback))
    except ValueError:
        await answer_page(callback, "admin_occurrence_retry_unavailable", show_alert=True)
        return
    await _show_occurrence(callback, occurrence_id, max(0, int(page)))
    await answer_page(callback, "admin_occurrence_retried")


@router.callback_query(F.data == "admin_schedule_create")
async def admin_schedule_create(callback: CallbackQuery, state: FSMContext) -> None:
    if not can_manage_jobs(callback.from_user.id):
        await _deny(callback)
        return
    await state.set_state(AdminStates.schedule_create_json)
    await render_page(callback, "admin_schedule_create")
    await callback.answer()


@router.message(AdminStates.schedule_create_json)
async def admin_schedule_create_input(message: Message, state: FSMContext) -> None:
    if not can_manage_jobs(message.from_user.id):
        await state.clear()
        return
    try:
        payload = json.loads(get_message_text_for_storage(message, "plain"))
        if not isinstance(payload, Mapping):
            raise TypeError("json_object_required")
        schedule, _ = create_schedule_definition(
            schedule_key=payload.get("schedule_key"), schedule_type=payload.get("schedule_type"),
            schedule_config=payload.get("schedule_config") or {}, timezone_name=payload.get("timezone", "UTC"),
            misfire_policy=payload.get("misfire_policy", "coalesce"), target_type=payload.get("target_type"),
            target_config=payload.get("target_config") or {}, status=payload.get("status", "active"),
            execution=build_telegram_execution_context(message))
    except (TypeError, ValueError, KeyError, PermissionError):
        await render_page(message, "admin_schedule_save_failed")
        return
    await state.clear()
    await render_page(message, "admin_schedule_created", context={"data": {"id": schedule["id"], "schedule_key": schedule["schedule_key"]}})


@router.callback_query(F.data.startswith("admin_schedule_edit:"))
async def admin_schedule_edit(callback: CallbackQuery, state: FSMContext) -> None:
    if not can_manage_jobs(callback.from_user.id):
        await _deny(callback)
        return
    schedule_id = int(str(callback.data).rsplit(":", 1)[1])
    schedule = get_schedule_detail(schedule_id)
    if schedule is None or bool(schedule.get("is_system")) or bool(schedule.get("is_ephemeral")):
        await answer_page(callback, "admin_schedule_edit_denied", show_alert=True)
        return
    await state.set_state(AdminStates.schedule_update_json)
    await state.update_data(schedule_id=schedule_id)
    await render_page(callback, "admin_schedule_edit", context={"data": {"id": schedule_id}})
    await callback.answer()


@router.message(AdminStates.schedule_update_json)
async def admin_schedule_update_input(message: Message, state: FSMContext) -> None:
    if not can_manage_jobs(message.from_user.id):
        await state.clear()
        return
    data = await state.get_data()
    try:
        patch = json.loads(get_message_text_for_storage(message, "plain"))
        if not isinstance(patch, Mapping):
            raise TypeError("json_object_required")
        schedule = update_schedule_definition(int(data["schedule_id"]), patch, execution=build_telegram_execution_context(message))
    except (TypeError, ValueError, KeyError, PermissionError):
        await render_page(message, "admin_schedule_save_failed")
        return
    await state.clear()
    await render_page(message, "admin_schedule_saved", context={"data": {"id": schedule["id"]}})


@router.callback_query(F.data.startswith("admin_schedule_status:"))
async def admin_schedule_status(callback: CallbackQuery) -> None:
    if not can_manage_jobs(callback.from_user.id):
        await _deny(callback)
        return
    _, schedule_id, status = str(callback.data).rsplit(":", 2)
    schedule = set_schedule_status(int(schedule_id), status, execution=build_telegram_execution_context(callback))
    await _show_schedule(callback, int(schedule["id"]))
    await answer_page(callback, "admin_schedule_status_changed")


@router.callback_query(F.data.startswith("admin_schedule_run:"))
async def admin_schedule_run(callback: CallbackQuery) -> None:
    if not can_manage_jobs(callback.from_user.id):
        await _deny(callback)
        return
    schedule_id = int(str(callback.data).rsplit(":", 1)[1])
    occurrence, _ = run_schedule_now(schedule_id, idempotency_key=f"telegram:{callback.id}:{schedule_id}",
                                     execution=build_telegram_execution_context(callback))
    process_scheduled_job(str(occurrence["occurrence_id"]))
    await process_pending_domain_events(limit=20)
    await _show_schedule(callback, schedule_id)
    await answer_page(callback, "admin_schedule_run_created")


@router.callback_query(F.data == "admin_background_jobs")
@router.callback_query(F.data.startswith("admin_background_jobs:"))
async def admin_background_jobs(callback: CallbackQuery) -> None:
    if not can_view_jobs(callback.from_user.id):
        await _deny(callback)
        return
    raw = str(callback.data).partition(":")[2]
    page = int(raw) if raw.isdigit() else 0
    rows, total = list_background_job_records(offset=page * 10, limit=10)
    await render_page(callback, "admin_background_jobs", context={"data": {
        "total": total, **pagination_data(page, total, 10),
        "items": [{key: row[key] for key in ("job_id", "job_type", "state")} for row in rows]}})
    await callback.answer()


async def _show_job(callback: CallbackQuery, job_id: str) -> None:
    job = get_background_job_detail(job_id)
    if job is None:
        await answer_page(callback, "admin_job_missing", show_alert=True)
        return
    execution = build_telegram_execution_context(callback)
    await render_page(callback, "admin_job", execution=execution, context={"data": {
        **{key: job.get(key) for key in ("job_id", "job_type", "owner_id", "state", "attempts",
              "max_attempts", "progress_percent", "correlation_id", "last_error_code")},
        **{key: format_datetime_for_display(job.get(key), timezone_name=execution.timezone)
           for key in ("created_at", "updated_at", "next_attempt_at", "heartbeat_at")},
        "display_timezone": execution.timezone,
        "can_retry": job["state"] in {"retryable_failed", "terminal_failed"},
        "can_cancel": job["state"] in {"queued", "claimed", "running", "retryable_failed"},
    }})


@router.callback_query(F.data.startswith("admin_job:"))
async def admin_job_detail(callback: CallbackQuery) -> None:
    if not can_view_jobs(callback.from_user.id):
        await _deny(callback)
        return
    await _show_job(callback, str(callback.data).split(":", 1)[1])
    await callback.answer()


@router.callback_query(F.data.startswith("admin_job_attempts:"))
async def admin_job_attempts(callback: CallbackQuery) -> None:
    if not can_view_jobs(callback.from_user.id):
        await _deny(callback)
        return
    _, job_id, page = str(callback.data).split(":")
    job = get_background_job_detail(job_id)
    if job is None:
        await answer_page(callback, "admin_job_missing", show_alert=True)
        return
    page = max(0, int(page))
    attempts = job["attempt_records"]
    execution = build_telegram_execution_context(callback)
    await render_page(callback, "admin_job_attempts", execution=execution, context={"data": {
        "job_id": job_id, "total": len(attempts), "display_timezone": execution.timezone,
        **pagination_data(page, len(attempts), 10),
        "items": [{**{key: row.get(key) for key in ("attempt_number", "status", "error_code")},
                   **{key: format_datetime_for_display(row.get(key), timezone_name=execution.timezone)
                      for key in ("started_at", "completed_at")}} for row in attempts[page * 10:(page + 1) * 10]],
    }})
    await callback.answer()


@router.callback_query(F.data.startswith("admin_job_retry:"))
async def admin_job_retry(callback: CallbackQuery) -> None:
    if not can_manage_jobs(callback.from_user.id):
        await _deny(callback)
        return
    job = retry_background_job(str(callback.data).split(":", 1)[1], execution=build_telegram_execution_context(callback))
    await _show_job(callback, str(job["job_id"]))
    await answer_page(callback, "admin_job_retried")


@router.callback_query(F.data.startswith("admin_job_cancel:"))
async def admin_job_cancel(callback: CallbackQuery) -> None:
    if not can_manage_jobs(callback.from_user.id):
        await _deny(callback)
        return
    job, immediate = cancel_background_job(str(callback.data).split(":", 1)[1], execution=build_telegram_execution_context(callback))
    await _show_job(callback, str(job["job_id"]))
    await answer_page(callback, "admin_job_canceled", context={"data": {"immediate": immediate}})


@router.callback_query(F.data == "admin_worker_status")
async def admin_worker_status(callback: CallbackQuery) -> None:
    if not can_view_jobs(callback.from_user.id):
        await _deny(callback)
        return
    overview = job_runtime_overview()
    worker = overview.get("worker") or {}
    usage = temp_usage()
    execution = build_telegram_execution_context(callback)
    await render_page(callback, "admin_worker_status", execution=execution, context={"data": {
        "state": worker.get("effective_state"),
        "last_seen_at": format_datetime_for_display(worker.get("last_seen_at"), timezone_name=execution.timezone),
        "display_timezone": execution.timezone,
        "active_jobs": int(worker.get("active_jobs") or 0), "stuck": int(overview.get("stuck") or 0),
        "files": usage["files"], "bytes": usage["bytes"], "symlinks": usage["symlinks"],
    }})
    await callback.answer()


__all__ = ["router"]
