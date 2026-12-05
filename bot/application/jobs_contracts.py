"""Bounded job, schedule and event diagnostics without leases or private payloads."""
from typing import Annotated, Literal
from pydantic import Field, JsonValue
from bot.application.contracts import PublicModel, Identifier, RequestKey, Version


class JobSnapshot(PublicModel):
    job_id: str
    job_type: str
    owner_type: str
    owner_id: str
    state: str
    attempts: int
    max_attempts: int
    progress_percent: int
    cancellation_requested: bool
    last_error_code: str | None
    created_at: str
    updated_at: str


class JobAttempt(PublicModel):
    attempt_number: int
    status: str
    started_at: str
    completed_at: str | None
    error_code: str | None


class JobDetail(JobSnapshot):
    attempt_records: tuple[JobAttempt, ...]


class EnqueueJob(PublicModel):
    job_type: RequestKey
    payload: dict[str, JsonValue] = Field(default_factory=dict)
    idempotency_key: RequestKey
    priority: Annotated[int, Field(ge=-100, le=100)] = 0


class JobType(PublicModel):
    job_type: str
    owner_type: str
    owner_id: str
    replay_safe: bool
    default_timeout_seconds: int
    default_max_attempts: int


class JobOverview(PublicModel):
    counts: dict[str, int]
    stuck: int
    registered_types: tuple[JobType, ...]


class OnceSchedule(PublicModel):
    run_at: Annotated[str, Field(max_length=64)]


class DelaySchedule(PublicModel):
    delay_seconds: Annotated[int, Field(ge=0, le=31536000)]


class IntervalSchedule(PublicModel):
    every_seconds: Annotated[int, Field(ge=1, le=31536000)]
    start_at: Annotated[str, Field(max_length=64)] | None = None


class CronSchedule(PublicModel):
    expression: Annotated[str, Field(max_length=128)]


class ScheduledActor(PublicModel):
    user_id: Identifier | None = None


class ScheduledJobTarget(PublicModel):
    job_type: RequestKey
    payload: dict[str, JsonValue] = Field(default_factory=dict)
    priority: Annotated[int, Field(ge=-100, le=100)] = 0
    timeout_seconds: Annotated[int, Field(ge=1, le=86400)] = 300
    max_attempts: Annotated[int, Field(ge=1, le=20)] = 3


class ScheduledWorkflowTarget(PublicModel):
    workflow_key: RequestKey
    actor: ScheduledActor = Field(default_factory=ScheduledActor)
    subject: dict[str, JsonValue] = Field(default_factory=dict)
    context: dict[str, JsonValue] = Field(default_factory=dict)


class ScheduledEventTarget(PublicModel):
    event_type: RequestKey
    actor: ScheduledActor = Field(default_factory=ScheduledActor)
    subject: dict[str, JsonValue] = Field(default_factory=dict)
    payload: dict[str, JsonValue] = Field(default_factory=dict)


class ScheduleInput(PublicModel):
    schedule_type: Literal['once', 'delay', 'interval', 'cron']
    schedule_config: OnceSchedule | DelaySchedule | IntervalSchedule | CronSchedule
    timezone: Annotated[str, Field(min_length=1, max_length=128)] = 'UTC'
    misfire_policy: Literal['coalesce', 'catch_up'] = 'coalesce'
    target_type: Literal['job', 'workflow', 'event']
    target_config: ScheduledJobTarget | ScheduledWorkflowTarget | ScheduledEventTarget
    status: Literal['active', 'paused'] = 'active'


class CreateSchedule(ScheduleInput):
    schedule_key: RequestKey


class UpdateSchedule(ScheduleInput):
    expected_version: Version


class ScheduleSnapshot(PublicModel):
    id: int
    schedule_key: str
    version: int
    status: str
    schedule_type: str
    schedule_config: dict[str, JsonValue]
    timezone: str
    misfire_policy: str
    target_type: str
    target_config: ScheduledJobTarget | ScheduledWorkflowTarget | ScheduledEventTarget
    is_system: bool
    is_ephemeral: bool
    next_run_at: str | None
    last_error_code: str | None


class ScheduleStatus(PublicModel):
    expected_version: Version
    status: Literal['active', 'paused', 'archived']


class OccurrenceSnapshot(PublicModel):
    occurrence_id: str
    schedule_definition_id: int
    status: str
    scheduled_for: str
    attempts: int
    last_error_code: str | None


class EventSnapshot(PublicModel):
    event_origin: Literal['inbox', 'outbox']
    event_ref: str
    event_id: str
    event_type: str
    status: str
    attempts: int
    occurred_at: str
    last_error_code: str | None


class EventDelivery(PublicModel):
    consumer_key: str
    status: str
    attempts: int
    last_error_code: str | None


class EventDetail(EventSnapshot):
    deliveries: tuple[EventDelivery, ...]
