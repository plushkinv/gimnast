"""Workflow views and actions with live account and administrator admission."""

import json

from bot.application.contracts import Identifier, RequestKey, Page, FileSnapshot
from bot.application.errors import _input, _required, BusinessError
from bot.application.domain_base import gate, call, acall, public, page, pagination
from bot.application.forms_contracts import DefinitionStatus, DeletedResult
from bot.application.workflows_contracts import (
    WorkflowDefinition, WorkflowRevision, WorkflowStep, WorkflowListEntry, WorkflowRun,
    WorkflowInputState, WorkflowStepState, CreateWorkflow, WorkflowRevisionInput, WorkflowStepInput,
    StartWorkflow, WorkflowInput, WorkflowDecision,
)
from bot.services import workflow_definitions as definitions, workflow_runtime as runtime
from bot.services.form_definitions import resolve_localized_text
from database import requests as db


def definition(row):
    row = _required(row)
    revisions = tuple(public(WorkflowRevision, {**rev, 'steps': tuple(public(WorkflowStep, step) for step in rev['steps'])})
                      for rev in row['revisions'])
    return public(WorkflowDefinition, {**row, 'revisions': revisions})


def run_snapshot(row, execution):
    row = _required(row)
    steps = db.list_workflow_step_runs(row['run_id'])
    current = next((step for step in steps if step['step_key'] == row['current_step_key']), None)
    input_state, form_session_id = None, None
    if current is not None:
        current = db.get_workflow_step_run(row['run_id'], current['step_key'])
        config = json.loads(current['action_config_json'])
        result = json.loads(current['result_json'] or '{}')
        if current['action_type'] == 'await_user' and current['status'] == 'awaiting_user':
            input_state = WorkflowInputState(step_key=current['step_key'], step_version=current['version'], kind=config['input_kind'])
        if current['action_type'] == 'start_form':
            form_session_id = result.get('form_session_id')
    return public(WorkflowRun, {**row, 'title': resolve_localized_text(row['title_json'], execution.locale),
        'input': input_state, 'form_session_id': form_session_id,
        'steps': tuple(public(WorkflowStepState, step) for step in steps),
        'files': tuple(public(FileSnapshot, file) for file in db.workflow_files(row['run_id'])),
        'telegram_delivery_required': bool(current and (current['action_type'] in {'show_page', 'notify_admin'} or
            (current['action_type'] == 'send_generated_file' and config.get('delivery', 'telegram') == 'telegram')))})


class WorkflowsAPI:
    def available_workflows(self, *, offset=0, limit=25) -> Page[WorkflowListEntry]:
        gate(self.execution)
        return page(WorkflowListEntry, definitions.list_available_workflows(audience='user', locale=self.execution.locale,
                                                                          **pagination(offset, limit)))

    def workflow_runs(self, *, offset=0, limit=25) -> Page[WorkflowRun]:
        gate(self.execution)
        rows, total = runtime.list_actor_workflow_runs(self.execution, **pagination(offset, limit))
        for row in rows:
            if row['trigger_type'] == 'admin':
                gate(self.execution, 'core.workflows.view')
        return Page[WorkflowRun](items=tuple(run_snapshot(row, self.execution) for row in rows), total=total)

    def workflow_run(self, run_id) -> WorkflowRun:
        gate(self.execution)
        row = _required(runtime.get_runtime_workflow_run(_input(RequestKey, run_id)))
        if row['actor_user_id'] != self.execution.actor_id:
            raise BusinessError('forbidden')
        if row['trigger_type'] == 'admin':
            gate(self.execution, 'core.workflows.view')
        return run_snapshot(row, self.execution)

    async def start_workflow(self, workflow_key, **values) -> WorkflowRun:
        gate(self.execution, mutation=True)
        body = _input(StartWorkflow, values)
        result = call(runtime.start_workflow_run, _input(RequestKey, workflow_key), trigger_type='manual',
                      execution=self.execution, idempotency_key=f'account:{self.execution.actor_id}:{body.idempotency_key}')
        row = await acall(runtime.execute_workflow_run, result.run['run_id'])
        return run_snapshot(row, self.execution)

    async def workflow_input(self, run_id, **values) -> WorkflowRun:
        gate(self.execution, mutation=True)
        self.workflow_run(run_id)
        body = _input(WorkflowInput, values)
        row = await acall(runtime.handle_workflow_input, run_id, execution=self.execution, **body.model_dump())
        return run_snapshot(row, self.execution)

    async def cancel_workflow(self, run_id) -> WorkflowRun:
        gate(self.execution, mutation=True)
        self.workflow_run(run_id)
        return run_snapshot(await acall(runtime.cancel_workflow_run, run_id, execution=self.execution), self.execution)

    def admin_workflows(self, *, offset=0, limit=25) -> Page[WorkflowListEntry]:
        gate(self.execution, 'core.workflows.view')
        rows, total = db.list_workflows(**pagination(offset, limit))
        return page(WorkflowListEntry, ([{**row, 'title': resolve_localized_text(row.get('active_title_json'),
                                    self.execution.locale, fallback=row['workflow_key'])} for row in rows], total))

    def workflow_definition(self, workflow_id) -> WorkflowDefinition:
        gate(self.execution, 'core.workflows.view')
        return definition(definitions.get_workflow_definition(_input(Identifier, workflow_id)))

    def create_workflow(self, **values) -> WorkflowDefinition:
        gate(self.execution, 'core.workflows.manage', mutation=True)
        row, _ = call(definitions.create_workflow, execution=self.execution, **_input(CreateWorkflow, values).model_dump())
        return definition(definitions.get_workflow_definition(row['id']))

    def clone_workflow_revision(self, workflow_id) -> WorkflowDefinition:
        gate(self.execution, 'core.workflows.manage', mutation=True)
        call(definitions.create_workflow_revision, _input(Identifier, workflow_id), execution=self.execution)
        return definition(definitions.get_workflow_definition(workflow_id))

    def update_workflow_revision(self, revision_id, **values) -> WorkflowDefinition:
        gate(self.execution, 'core.workflows.manage', mutation=True)
        row = call(definitions.update_workflow_revision, _input(Identifier, revision_id),
                   _input(WorkflowRevisionInput, values).model_dump(), execution=self.execution)
        return definition(definitions.get_workflow_definition(row['workflow_id']))

    def save_workflow_step(self, revision_id, **values) -> WorkflowStep:
        gate(self.execution, 'core.workflows.manage', mutation=True)
        return public(WorkflowStep, call(definitions.save_workflow_step, _input(Identifier, revision_id),
                                         _input(WorkflowStepInput, values).model_dump(), execution=self.execution))

    def delete_workflow_step(self, step_id) -> DeletedResult:
        gate(self.execution, 'core.workflows.manage', mutation=True)
        return DeletedResult(deleted=call(definitions.delete_workflow_step, _input(Identifier, step_id), execution=self.execution))

    def publish_workflow(self, revision_id) -> WorkflowDefinition:
        gate(self.execution, 'core.workflows.manage', mutation=True)
        row, _ = call(definitions.publish_workflow_revision, _input(Identifier, revision_id), execution=self.execution)
        return definition(definitions.get_workflow_definition(row['id']))

    def set_workflow_status(self, workflow_id, **values) -> WorkflowDefinition:
        gate(self.execution, 'core.workflows.manage', mutation=True)
        call(definitions.change_workflow_status, _input(Identifier, workflow_id), _input(DefinitionStatus, values).status, execution=self.execution)
        return definition(definitions.get_workflow_definition(workflow_id))

    def admin_workflow_runs(self, *, offset=0, limit=25, user_id=None) -> Page[WorkflowRun]:
        gate(self.execution, 'core.workflows.view')
        rows, total = db.list_workflow_runs(actor_id=_input(Identifier, user_id) if user_id else None, **pagination(offset, limit))
        return Page[WorkflowRun](items=tuple(run_snapshot(row, self.execution) for row in rows), total=total)

    def admin_workflow_run(self, run_id) -> WorkflowRun:
        gate(self.execution, 'core.workflows.view')
        return run_snapshot(runtime.get_runtime_workflow_run(_input(RequestKey, run_id)), self.execution)

    async def admin_start_workflow(self, workflow_key, **values) -> WorkflowRun:
        gate(self.execution, 'core.workflows.manage', mutation=True)
        body = _input(StartWorkflow, values)
        result = call(runtime.start_workflow_run, _input(RequestKey, workflow_key), trigger_type='admin', execution=self.execution,
                      idempotency_key=f'admin:{self.execution.actor_id}:{body.idempotency_key}')
        return run_snapshot(await acall(runtime.execute_workflow_run, result.run['run_id']), self.execution)

    async def admin_cancel_workflow(self, run_id) -> WorkflowRun:
        gate(self.execution, 'core.workflows.manage', mutation=True)
        return run_snapshot(await acall(runtime.cancel_workflow_run, _input(RequestKey, run_id), execution=self.execution), self.execution)

    async def retry_workflow(self, run_id) -> WorkflowRun:
        gate(self.execution, 'core.workflows.manage', mutation=True)
        return run_snapshot(await acall(runtime.retry_workflow_run, _input(RequestKey, run_id), execution=self.execution), self.execution)

    async def decide_workflow(self, run_id, **values) -> WorkflowRun:
        gate(self.execution, 'core.workflows.manage', mutation=True)
        return run_snapshot(await acall(runtime.resume_workflow_admin, _input(RequestKey, run_id), execution=self.execution,
                                         **_input(WorkflowDecision, values).model_dump()), self.execution)
