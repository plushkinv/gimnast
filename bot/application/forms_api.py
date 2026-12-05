"""Form authoring and cross-channel sessions over the existing form runtime."""

import json
import uuid

from bot.application.contracts import Page, Identifier, RequestKey, FormSnapshot
from bot.application.errors import _input, _required
from bot.application.domain_base import gate, call, public, page, pagination
from bot.application.forms_contracts import (
    FormDefinition, FormRevision, FormFieldRecord, FormFieldDefinition, FormRevisionInput,
    CreateForm, FormListEntry, StartForm, FormSessionEntry, DefinitionStatus, DeletedResult,
)
from bot.services import form_definitions as definitions
from bot.application import forms as runtime
from database import requests as db


def definition(row):
    revisions = []
    for revision in _required(row)['revisions']:
        fields = tuple(public(FormFieldRecord, {**field, 'allowed_media_types': list(field['allowed_media_types'])}) for field in revision['fields'])
        revisions.append(public(FormRevision, {**revision, 'fields': fields}))
    return public(FormDefinition, {**row, 'revisions': tuple(revisions)})


def form_snapshot(session, execution):
    from bot.application.contracts import FormFieldSnapshot, FormChoice, FormAnswerSnapshot
    localized = lambda value: definitions.resolve_localized_text(value, execution.locale)
    fields = []
    for row in db.get_form_fields(session['form_revision_id']):
        field = definitions.hydrate_form_field(row)
        fields.append(FormFieldSnapshot(key=field['field_key'], label=localized(field['label_json']),
            field_type=field['field_type'], required=bool(field['is_required']),
            options=tuple(FormChoice(value=item['value'], label=localized(item['label'])) for item in field['options']),
            allowed_media_types=field['allowed_media_types'], help_text=localized(field.get('help_text_json') or '{}')))
    return FormSnapshot(form_session_id=session['form_session_id'], order_item_id=session['order_item_id'],
        title=localized(session['title_json']), status=session['status'], version=session['version'],
        fields=tuple(fields), expires_at=session['expires_at'],
        answers=tuple(FormAnswerSnapshot(field_key=row['field_key'], value=json.loads(row['value_json']))
                      for row in db.list_form_answers(session['form_session_id'])))


class FormsAPI:
    def start_admin_form(self, form_id, **values) -> FormSnapshot:
        gate(self.execution, 'core.forms.manage', mutation=True)
        body = _input(StartForm, values)
        identity = uuid.uuid5(uuid.NAMESPACE_URL, f'gimnast:admin-form-start:{self.execution.actor_id}:{body.idempotency_key}').hex
        row = call(runtime.start_form_session, _input(Identifier, form_id), execution=self.execution,
                   form_session_id=identity, started_by='admin', allow_admin_preview=True)
        return self.form(row['form_session_id'])

    def available_forms(self, *, offset=0, limit=25) -> Page[FormListEntry]:
        gate(self.execution)
        return page(FormListEntry, definitions.list_available_forms(audience='user', locale=self.execution.locale,
                                                                    **pagination(offset, limit)))

    def form_sessions(self, *, offset=0, limit=25) -> Page[FormSessionEntry]:
        gate(self.execution)
        return page(FormSessionEntry, db.list_form_sessions(actor_user_id=self.execution.actor_id, **pagination(offset, limit)))

    def start_form(self, form_id, **values) -> FormSnapshot:
        gate(self.execution, mutation=True)
        body = _input(StartForm, values)
        identity = uuid.uuid5(uuid.NAMESPACE_URL, f'gimnast:form-start:{self.execution.actor_id}:{body.idempotency_key}').hex
        row = call(runtime.start_form_session, _input(Identifier, form_id), execution=self.execution, form_session_id=identity)
        return self.form(row['form_session_id'])

    def admin_forms(self, *, offset=0, limit=25) -> Page[FormListEntry]:
        gate(self.execution, 'core.forms.view')
        rows, total = db.list_forms(**pagination(offset, limit))
        return page(FormListEntry, ([{**row, 'title': definitions.resolve_localized_text(row.get('active_title_json'),
                                self.execution.locale, fallback=row['form_key'])} for row in rows], total))

    def form_definition(self, form_id) -> FormDefinition:
        gate(self.execution, 'core.forms.view')
        return definition(definitions.get_form_definition(_input(Identifier, form_id)))

    def create_form(self, **values) -> FormDefinition:
        gate(self.execution, 'core.forms.manage', mutation=True)
        row, _ = call(definitions.create_form, execution=self.execution, **_input(CreateForm, values).model_dump())
        return definition(definitions.get_form_definition(row['id']))

    def clone_form_revision(self, form_id) -> FormDefinition:
        gate(self.execution, 'core.forms.manage', mutation=True)
        call(definitions.create_form_revision, _input(Identifier, form_id), execution=self.execution)
        return definition(definitions.get_form_definition(form_id))

    def update_form_revision(self, revision_id, **values) -> FormDefinition:
        gate(self.execution, 'core.forms.manage', mutation=True)
        revision = call(definitions.update_form_revision, _input(Identifier, revision_id),
                        _input(FormRevisionInput, values).model_dump(), execution=self.execution)
        return definition(definitions.get_form_definition(revision['form_id']))

    def save_form_field(self, revision_id, **values) -> FormFieldRecord:
        gate(self.execution, 'core.forms.manage', mutation=True)
        spec = _input(FormFieldDefinition, values).model_dump()
        if spec['position'] is None:
            del spec['position']
        row = call(definitions.save_form_field, _input(Identifier, revision_id),
                   spec, execution=self.execution)
        return public(FormFieldRecord, {**row, 'allowed_media_types': list(row['allowed_media_types'])})

    def delete_form_field(self, field_id) -> DeletedResult:
        gate(self.execution, 'core.forms.manage', mutation=True)
        return DeletedResult(deleted=call(definitions.delete_form_field, _input(Identifier, field_id), execution=self.execution))

    def publish_form(self, revision_id) -> FormDefinition:
        gate(self.execution, 'core.forms.manage', mutation=True)
        row = call(definitions.publish_form_revision, _input(Identifier, revision_id), execution=self.execution)
        return definition(definitions.get_form_definition(row['form_id']))

    def set_form_status(self, form_id, **values) -> FormDefinition:
        gate(self.execution, 'core.forms.manage', mutation=True)
        call(definitions.change_form_status, _input(Identifier, form_id), _input(DefinitionStatus, values).status, execution=self.execution)
        return definition(definitions.get_form_definition(form_id))

    def admin_form_sessions(self, *, user_id=None, offset=0, limit=25) -> Page[FormSessionEntry]:
        gate(self.execution, 'core.forms.view')
        return page(FormSessionEntry, db.list_form_sessions(actor_user_id=_input(Identifier, user_id) if user_id else None,
                                                           **pagination(offset, limit)))

    def admin_form_answers(self, form_session_id) -> FormSnapshot:
        gate(self.execution, 'core.forms.view')
        return form_snapshot(_required(db.get_form_session(_input(RequestKey, form_session_id))), self.execution)
