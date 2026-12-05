"""Job, schedule and event routes; leases and finalizers remain internal."""
from __future__ import annotations
from typing import Literal
from aiohttp_pydantic.oas.typing import r200
from bot.application.contracts import Identifier, RequestKey, Offset, Limit, Page
from bot.application.access_contracts import IdempotentAction
from bot.application.jobs_contracts import (
    JobSnapshot, JobDetail, EnqueueJob, JobOverview, ScheduleSnapshot, CreateSchedule,
    UpdateSchedule, ScheduleStatus, OccurrenceSnapshot, EventSnapshot, EventDetail,
)
from .protocol import http_access
from .routes_common import routes, typed, api, response, EmptyInput


@routes.get("/api/v1/admin/jobs", name="jobs.jobs")
@typed
@http_access("user")
async def jobs(request, offset: Offset = 0, limit: Limit = 25) -> r200[Page[JobSnapshot]]:
    """Jobs using the existing worker lifecycle.

    Tags: jobs
    """
    return response(api(request).jobs(offset=offset, limit=limit))


@routes.get("/api/v1/admin/jobs/overview", name="jobs.overview")
@typed
@http_access("user")
async def overview(request) -> r200[JobOverview]:
    """Overview using the existing worker lifecycle.

    Tags: jobs
    """
    return response(api(request).job_overview())


@routes.post("/api/v1/admin/jobs", name="jobs.enqueue")
@typed
@http_access("user")
async def enqueue(request, body: EnqueueJob) -> r200[JobSnapshot]:
    """Enqueue using the existing worker lifecycle.

    Tags: jobs
    """
    return response(api(request).enqueue_job(**body.model_dump()))


@routes.get("/api/v1/admin/jobs/{job_id}", name="jobs.job")
@typed
@http_access("user")
async def job(request, job_id: RequestKey, /) -> r200[JobDetail]:
    """Job using the existing worker lifecycle.

    Tags: jobs
    """
    return response(api(request).job(job_id))


@routes.post("/api/v1/admin/jobs/{job_id}/cancel", name="jobs.cancel")
@typed
@http_access("user")
async def cancel(request, job_id: RequestKey, /, body: EmptyInput) -> r200[JobSnapshot]:
    """Cancel using the existing worker lifecycle.

    Tags: jobs
    """
    return response(api(request).cancel_job(job_id))


@routes.post("/api/v1/admin/jobs/{job_id}/retry", name="jobs.retry")
@typed
@http_access("user")
async def retry(request, job_id: RequestKey, /, body: EmptyInput) -> r200[JobSnapshot]:
    """Retry using the existing worker lifecycle.

    Tags: jobs
    """
    return response(api(request).retry_job(job_id))


@routes.get("/api/v1/admin/schedules", name="jobs.schedules")
@typed
@http_access("user")
async def schedules(request, offset: Offset = 0, limit: Limit = 25) -> r200[Page[ScheduleSnapshot]]:
    """Schedules using the existing worker lifecycle.

    Tags: jobs
    """
    return response(api(request).schedules(offset=offset, limit=limit))


@routes.post("/api/v1/admin/schedules", name="jobs.schedule_create")
@typed
@http_access("user")
async def schedule_create(request, body: CreateSchedule) -> r200[ScheduleSnapshot]:
    """Schedule create using the existing worker lifecycle.

    Tags: jobs
    """
    return response(api(request).create_schedule(**body.model_dump()))


@routes.get("/api/v1/admin/schedules/{schedule_id}", name="jobs.schedule")
@typed
@http_access("user")
async def schedule(request, schedule_id: Identifier, /) -> r200[ScheduleSnapshot]:
    """Schedule using the existing worker lifecycle.

    Tags: jobs
    """
    return response(api(request).schedule(schedule_id))


@routes.put("/api/v1/admin/schedules/{schedule_id}", name="jobs.schedule_update")
@typed
@http_access("user")
async def schedule_update(request, schedule_id: Identifier, /, body: UpdateSchedule) -> r200[ScheduleSnapshot]:
    """Schedule update using the existing worker lifecycle.

    Tags: jobs
    """
    return response(api(request).update_schedule(schedule_id, **body.model_dump()))


@routes.put("/api/v1/admin/schedules/{schedule_id}/status", name="jobs.schedule_status")
@typed
@http_access("user")
async def schedule_status(request, schedule_id: Identifier, /, body: ScheduleStatus) -> r200[ScheduleSnapshot]:
    """Schedule status using the existing worker lifecycle.

    Tags: jobs
    """
    return response(api(request).set_schedule_status(schedule_id, **body.model_dump()))


@routes.get("/api/v1/admin/schedules/{schedule_id}/history", name="jobs.schedule_history")
@typed
@http_access("user")
async def schedule_history(request, schedule_id: Identifier, /, offset: Offset = 0, limit: Limit = 25) -> r200[Page[OccurrenceSnapshot]]:
    """Schedule history using the existing worker lifecycle.

    Tags: jobs
    """
    return response(api(request).schedule_history(schedule_id, offset=offset, limit=limit))


@routes.post("/api/v1/admin/schedules/{schedule_id}/run", name="jobs.schedule_run")
@typed
@http_access("user")
async def schedule_run(request, schedule_id: Identifier, /, body: IdempotentAction) -> r200[OccurrenceSnapshot]:
    """Schedule run using the existing worker lifecycle.

    Tags: jobs
    """
    return response(api(request).run_schedule(schedule_id, **body.model_dump()))


@routes.post("/api/v1/admin/schedule-occurrences/{occurrence_id}/retry", name="jobs.occurrence_retry")
@typed
@http_access("user")
async def occurrence_retry(request, occurrence_id: RequestKey, /, body: EmptyInput) -> r200[OccurrenceSnapshot]:
    """Occurrence retry using the existing worker lifecycle.

    Tags: jobs
    """
    return response(api(request).retry_occurrence(occurrence_id))


@routes.get("/api/v1/admin/events", name="events.list")
@typed
@http_access("user")
async def events(request, offset: Offset = 0, limit: Limit = 25) -> r200[Page[EventSnapshot]]:
    """Events using the existing worker lifecycle.

    Tags: jobs
    """
    return response(api(request).events(offset=offset, limit=limit))


@routes.get("/api/v1/admin/events/{origin}/{event_ref}", name="events.get")
@typed
@http_access("user")
async def event(request, origin: Literal["inbox", "outbox"], event_ref: RequestKey, /) -> r200[EventDetail]:
    """Event using the existing worker lifecycle.

    Tags: jobs
    """
    return response(api(request).event(origin, event_ref))


@routes.post("/api/v1/admin/events/{origin}/{event_ref}/retry", name="events.retry")
@typed
@http_access("user")
async def event_retry(request, origin: Literal["inbox", "outbox"], event_ref: RequestKey, /, body: EmptyInput) -> r200[EventSnapshot]:
    """Event retry using the existing worker lifecycle.

    Tags: jobs
    """
    return response(api(request).retry_event(origin, event_ref))
