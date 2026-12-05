"""Form-specific bindings over the shared application file store."""

from bot.application.authorization import require_account_action
from bot.application.context import ExecutionContext
from bot.application.files import read_file, upload_file
from bot.application.forms import get_owned_form_session
from bot.services.form_definitions import hydrate_form_field
from database.requests import create_form_attachment_record, get_form_attachment_record, get_form_fields


async def upload_form_attachment(*, execution: ExecutionContext, form_session_id: str, field_key: str,
                                 expected_version: int, media_type: str, mime_type: str, file_name: str, chunks):
    session = get_owned_form_session(form_session_id, execution=execution)
    require_account_action(execution)
    if session['status'] != 'active' or session['version'] != expected_version:
        raise ValueError('attachment form is unavailable or changed')
    field = next((hydrate_form_field(row) for row in get_form_fields(session['form_revision_id']) if row['field_key'] == field_key), None)
    if field is None or field['field_type'] not in {'photo', 'video', 'audio', 'document'}:
        raise ValueError('unsupported attachment field or type')
    stored = await upload_file(execution=execution, media_type=media_type, mime_type=mime_type, file_name=file_name,
                               chunks=chunks, allowed_types=field['allowed_media_types'])
    # Failure here leaves an unclaimed immutable upload for recovery/cleanup.
    return create_form_attachment_record({'attachment_id': stored['file_id'], 'user_id': execution.require_actor(),
        'form_session_id': form_session_id, 'field_key': field_key, 'answer_version': expected_version})


def read_form_attachment(attachment_id: str, *, execution: ExecutionContext):
    binding = get_form_attachment_record(attachment_id)
    if binding is None:
        raise KeyError('attachment not found')
    return {**binding, 'content': read_file(attachment_id, execution=execution)['content']}


def attachment_answer(attachment_id: str, *, execution: ExecutionContext):
    row = get_form_attachment_record(attachment_id)
    if row is None or row['user_id'] != execution.require_actor():
        raise PermissionError('attachment is unavailable')
    return {'media_type': row['media_type'], 'reference': {'provider': 'core', 'token': attachment_id},
            'file_name': row['file_name'], 'mime_type': row['mime_type'], 'file_size': row['size_bytes']}
