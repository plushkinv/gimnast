"""Bounded workflow authoring and execution views for all application channels."""

from typing import Annotated, Literal
from pydantic import Field, JsonValue
from bot.application.contracts import PublicModel, RequestKey, Identifier, FileSnapshot
from bot.application.forms_contracts import LocalizedText, Audience


class WorkflowRevisionInput(PublicModel):
    title: LocalizedText
    description: LocalizedText | None = None
    audience: Audience = 'user'
    trigger_type: Literal['manual', 'telegram_action', 'form_completed', 'payment_confirmation', 'event', 'schedule', 'background_job'] = 'manual'
    trigger_config: dict[str, JsonValue] = {}


class CreateWorkflow(WorkflowRevisionInput):
    workflow_key: RequestKey


class WorkflowStepInput(PublicModel):
    step_key: RequestKey
    position: Annotated[int, Field(ge=0, le=199)]
    action_type: RequestKey
    action_config: dict[str, JsonValue] = {}
    condition: dict[str, JsonValue] | None = None
    next_step_key: RequestKey | None = None
    false_step_key: RequestKey | None = None
    failure_step_key: RequestKey | None = None
    max_attempts: Annotated[int, Field(ge=1, le=20)] = 3


class WorkflowStep(WorkflowStepInput):
    id: int


class WorkflowRevision(WorkflowRevisionInput):
    id: int
    workflow_id: int
    revision_number: int
    status: str
    steps: tuple[WorkflowStep, ...]


class WorkflowDefinition(PublicModel):
    id: int
    workflow_key: str
    status: str
    active_revision_id: int | None
    revisions: tuple[WorkflowRevision, ...]


class WorkflowListEntry(PublicModel):
    id: int
    workflow_key: str
    title: str
    status: str
    active_revision_id: int | None


class WorkflowStepState(PublicModel):
    step_key: str
    action_type: str
    status: str
    version: int
    attempts: int
    last_error_code: str | None


class WorkflowInputState(PublicModel):
    step_key: str
    step_version: int
    kind: Literal['text', 'html', 'number', 'confirmation']


class WorkflowRun(PublicModel):
    run_id: str
    workflow_key: str
    title: str
    status: str
    version: int
    current_step_key: str | None
    created_at: str
    updated_at: str
    last_error_code: str | None
    input: WorkflowInputState | None
    form_session_id: str | None
    steps: tuple[WorkflowStepState, ...]
    telegram_delivery_required: bool
    files: tuple[FileSnapshot, ...]


class StartWorkflow(PublicModel):
    idempotency_key: RequestKey


class WorkflowInput(PublicModel):
    step_key: RequestKey
    expected_step_version: Identifier
    value: Annotated[str, Field(max_length=4096)] | int | float | bool


class WorkflowDecision(PublicModel):
    expected_run_version: Identifier
    note: Annotated[str, Field(max_length=2000)] = ''
