"""Authorized job and schedule controls over the existing worker and outbox."""
import hashlib
from bot.application.contracts import Identifier, Page, RequestKey
from bot.application.access_contracts import IdempotentAction
from bot.application.errors import _input, _required, BusinessError
from bot.application.domain_base import gate, call, public, page, pagination
from bot.application.jobs_contracts import (
    JobSnapshot, JobDetail, JobAttempt, EnqueueJob, JobType, JobOverview, ScheduleSnapshot,
    ScheduledJobTarget, ScheduledWorkflowTarget, ScheduledEventTarget, CreateSchedule, UpdateSchedule,
    ScheduleStatus, OccurrenceSnapshot, EventSnapshot, EventDetail, EventDelivery,
)
from bot.services import background_jobs as jobs, schedules
from database import requests as records


def schedule_snapshot(row):
    row = _required(row)
    target_model = {'job': ScheduledJobTarget, 'workflow': ScheduledWorkflowTarget, 'event': ScheduledEventTarget}[row['target_type']]
    target = {k: v for k, v in row['target_config'].items() if k in target_model.model_fields}
    if 'actor' in target:
        target['actor'] = {'user_id': target['actor'].get('user_id')}
    return public(ScheduleSnapshot, {**row, 'target_config': _input(target_model, target)})


def scheduling(operation, *args, **kwargs):
    try:
        return call(operation, *args, **kwargs)
    except RuntimeError as exc:
        if str(exc) != 'schedule definition changed concurrently':
            raise
        raise BusinessError('conflict') from None


class JobsAPI:
    def jobs(self, *, offset=0, limit=25) -> Page[JobSnapshot]:
        gate(self.execution, 'core.jobs.view')
        return page(JobSnapshot, jobs.list_background_job_records(**pagination(offset, limit)))

    def job(self, job_id) -> JobDetail:
        gate(self.execution, 'core.jobs.view')
        row = _required(jobs.get_background_job_detail(_input(RequestKey, job_id)))
        return public(JobDetail, {**row, 'attempt_records': tuple(public(JobAttempt, item) for item in row['attempt_records'])})

    def job_overview(self) -> JobOverview:
        gate(self.execution, 'core.jobs.view')
        row = jobs.job_runtime_overview()
        return JobOverview(counts=row['counts'], stuck=row['stuck'],
                           registered_types=tuple(public(JobType, item) for item in row['registered_types']))

    def enqueue_job(self, **values) -> JobSnapshot:
        gate(self.execution, 'core.jobs.manage', mutation=True)
        body = _input(EnqueueJob, values)
        stable = 'application.' + hashlib.sha256(f'{self.execution.actor_id}:{body.idempotency_key}'.encode()).hexdigest()
        row, _ = call(jobs.enqueue_background_job, execution=self.execution, **body.model_dump(exclude={'idempotency_key'}), idempotency_key=stable)
        return public(JobSnapshot, row)

    def cancel_job(self, job_id) -> JobSnapshot:
        gate(self.execution, 'core.jobs.manage', mutation=True)
        return public(JobSnapshot, call(jobs.cancel_background_job, _input(RequestKey, job_id), execution=self.execution)[0])

    def retry_job(self, job_id) -> JobSnapshot:
        gate(self.execution, 'core.jobs.manage', mutation=True)
        return public(JobSnapshot, call(jobs.retry_background_job, _input(RequestKey, job_id), execution=self.execution))

    def schedules(self, *, offset=0, limit=25) -> Page[ScheduleSnapshot]:
        gate(self.execution, 'core.jobs.view')
        rows, total = schedules.list_schedule_records(**pagination(offset, limit))
        return Page[ScheduleSnapshot](items=tuple(schedule_snapshot(row) for row in rows), total=total)

    def schedule(self, schedule_id) -> ScheduleSnapshot:
        gate(self.execution, 'core.jobs.view')
        return schedule_snapshot(schedules.get_schedule_detail(_input(Identifier, schedule_id)))

    def create_schedule(self, **values) -> ScheduleSnapshot:
        gate(self.execution, 'core.jobs.manage', mutation=True)
        body = _input(CreateSchedule, values).model_dump(exclude_none=True)
        body['timezone_name'] = body.pop('timezone')
        row, _ = call(schedules.create_schedule_definition, execution=self.execution, **body)
        return schedule_snapshot(row)

    def update_schedule(self, schedule_id, **values) -> ScheduleSnapshot:
        gate(self.execution, 'core.jobs.manage', mutation=True)
        body = _input(UpdateSchedule, values)
        current = _required(schedules.get_schedule_detail(_input(Identifier, schedule_id)))
        if current['is_system'] or current['is_ephemeral']:
            raise BusinessError('forbidden')
        return schedule_snapshot(scheduling(schedules.update_schedule_definition, schedule_id,
            body.model_dump(exclude={'expected_version'}, exclude_none=True), execution=self.execution, expected_version=body.expected_version))

    def set_schedule_status(self, schedule_id, **values) -> ScheduleSnapshot:
        gate(self.execution, 'core.jobs.manage', mutation=True)
        return schedule_snapshot(scheduling(schedules.set_schedule_status, _input(Identifier, schedule_id),
            execution=self.execution, **_input(ScheduleStatus, values).model_dump()))

    def run_schedule(self, schedule_id, **values) -> OccurrenceSnapshot:
        gate(self.execution, 'core.jobs.manage', mutation=True)
        body = _input(IdempotentAction, values)
        stable = 'application.' + hashlib.sha256(f'{self.execution.actor_id}:{body.idempotency_key}'.encode()).hexdigest()
        return public(OccurrenceSnapshot, call(schedules.run_schedule_now, _input(Identifier, schedule_id),
            execution=self.execution, idempotency_key=stable)[0])

    def schedule_history(self, schedule_id, *, offset=0, limit=25) -> Page[OccurrenceSnapshot]:
        gate(self.execution, 'core.jobs.view')
        _required(records.get_schedule_definition(_input(Identifier, schedule_id)))
        return page(OccurrenceSnapshot, records.list_scheduled_jobs(schedule_definition_id=schedule_id, **pagination(offset, limit)))

    def retry_occurrence(self, occurrence_id) -> OccurrenceSnapshot:
        gate(self.execution, 'core.jobs.manage', mutation=True)
        return public(OccurrenceSnapshot, call(schedules.retry_scheduled_job, _input(RequestKey, occurrence_id), execution=self.execution))

    def events(self, *, offset=0, limit=25) -> Page[EventSnapshot]:
        gate(self.execution, 'core.events.view')
        return page(EventSnapshot, records.list_domain_event_records(**pagination(offset, limit)))

    def event(self, origin, event_ref) -> EventDetail:
        gate(self.execution, 'core.events.view')
        if origin not in {'inbox', 'outbox'}:
            raise BusinessError('invalid_request')
        row = _required(records.get_event_record(origin, _input(RequestKey, event_ref)))
        return public(EventDetail, {**row, 'event_origin': origin, 'event_ref': event_ref,
            'deliveries': tuple(public(EventDelivery, item) for item in records.list_event_delivery_records(origin, event_ref))})

    def retry_event(self, origin, event_ref) -> EventSnapshot:
        gate(self.execution, 'core.events.manage', mutation=True)
        from bot.services.domain_events import retry_domain_event
        if origin not in {'inbox', 'outbox'}:
            raise BusinessError('invalid_request')
        row = call(retry_domain_event, origin, _input(RequestKey, event_ref), execution=self.execution)
        return public(EventSnapshot, {**row, 'event_origin': origin, 'event_ref': event_ref})
