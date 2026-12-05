"""Versioned form definitions and sessions without transport internals."""

from typing import Annotated, Literal
from pydantic import Field
from bot.application.contracts import PublicModel, Identifier, RequestKey, Version

LocalizedText = str | dict[str, str]
Audience = Literal['user', 'admin', 'both']
FieldKind = Literal['text', 'textarea', 'number', 'datetime', 'single_choice', 'multi_choice',
                    'confirmation', 'photo', 'video', 'audio', 'document', 'contact', 'location']


class DefinitionStatus(PublicModel):
    status: Literal['active', 'draft', 'archived']


class FormOption(PublicModel):
    value: str
    label: LocalizedText


class FormFieldDefinition(PublicModel):
    field_key: RequestKey
    field_type: FieldKind
    label: LocalizedText
    position: Annotated[int, Field(ge=0, le=999)] | None = None
    help_text: LocalizedText | None = None
    error_text: LocalizedText | None = None
    is_required: bool = False
    min_length: Annotated[int, Field(ge=0, le=4096)] | None = None
    max_length: Annotated[int, Field(ge=0, le=4096)] | None = None
    min_value: str | None = None
    max_value: str | None = None
    options: Annotated[list[FormOption], Field(max_length=100)] = []
    allowed_media_types: list[str] | None = None
    validation_pattern: str | None = None
    allow_back: bool = True
    allow_cancel: bool = True


class FormFieldRecord(FormFieldDefinition):
    id: int
    position: int


class FormRevisionInput(PublicModel):
    title: LocalizedText
    audience: Audience = 'user'
    description: LocalizedText | None = None
    completion_text: LocalizedText | None = None
    completion_page_key: str | None = None
    notify_admins: bool = False


class CreateForm(FormRevisionInput):
    form_key: RequestKey


class FormRevision(FormRevisionInput):
    id: int
    form_id: int
    revision_number: int
    status: str
    fields: tuple[FormFieldRecord, ...]


class FormDefinition(PublicModel):
    id: int
    form_key: str
    status: str
    active_revision_id: int | None
    revisions: tuple[FormRevision, ...]


class FormListEntry(PublicModel):
    id: int
    form_key: str
    title: str
    status: str
    active_revision_id: int | None


class StartForm(PublicModel):
    idempotency_key: RequestKey


class FormSessionEntry(PublicModel):
    form_session_id: str
    form_id: int
    form_key: str
    actor_user_id: int
    status: str
    version: int
    created_at: str
    expires_at: str


class DeletedResult(PublicModel):
    deleted: bool
