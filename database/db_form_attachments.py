"""Form answer links over the common immutable file metadata."""

import json
import sqlite3
from typing import Any, Mapping

from .connection import get_db


_JOIN = 'form_attachments AS attachment JOIN application_files AS file ON file.file_id = attachment.attachment_id'
_SELECT = 'attachment.*, file.user_id, file.media_type, file.file_name, file.mime_type, file.size_bytes, file.sha256, file.created_at'


def create_form_attachment_record(record: Mapping[str, Any]) -> dict[str, Any]:
    with get_db() as conn:
        conn.execute('BEGIN IMMEDIATE')
        session = conn.execute('SELECT *, expires_at > CURRENT_TIMESTAMP AS not_expired FROM form_sessions WHERE form_session_id = ?', (record['form_session_id'],)).fetchone()
        if (session is None or session['actor_user_id'] != record['user_id']
                or session['status'] != 'active' or not session['not_expired'] or session['version'] != record['answer_version']):
            raise ValueError('attachment form is unavailable or changed')
        field = conn.execute('SELECT field_type FROM form_fields WHERE form_revision_id = ? AND field_key = ?',
                             (session['form_revision_id'], record['field_key'])).fetchone()
        if field is None or field['field_type'] not in {'photo', 'video', 'audio', 'document'}:
            raise ValueError('attachment field is unavailable')
        columns = ('attachment_id', 'form_session_id', 'field_key', 'answer_version')
        conn.execute(f'INSERT INTO form_attachments({", ".join(columns)}) VALUES (?, ?, ?, ?)', tuple(record[key] for key in columns))
        return dict(conn.execute(f'SELECT {_SELECT} FROM {_JOIN} WHERE attachment_id = ?', (record['attachment_id'],)).fetchone())


def get_form_attachment_record(attachment_id: str) -> dict[str, Any] | None:
    with get_db() as conn:
        row = conn.execute(f'SELECT {_SELECT} FROM {_JOIN} WHERE attachment_id = ?', (attachment_id,)).fetchone()
        return dict(row) if row else None


def bind_form_attachment_in_transaction(conn: sqlite3.Connection, record: Mapping[str, Any], answer_id: int) -> None:
    session = conn.execute('SELECT actor_user_id FROM form_sessions WHERE form_session_id = ?', (record['form_session_id'],)).fetchone()
    if record['answer_kind'] != 'media':
        return
    value = json.loads(record['value_json'])
    reference = value.get('reference') or {}
    if reference.get('provider') != 'core' or set(reference) != {'provider', 'token'}:
        raise ValueError('form requires a stored attachment')
    row = conn.execute(f'SELECT {_SELECT} FROM {_JOIN} WHERE attachment_id = ?', (reference.get('token'),)).fetchone()
    if (row is None or row['user_id'] != session['actor_user_id'] or row['form_session_id'] != record['form_session_id']
            or row['field_key'] != record['field_key'] or row['answer_version'] != record['expected_form_version']
            or row['bound_answer_id'] is not None or row['media_type'] != value.get('media_type')):
        raise ValueError('attachment ownership or answer version mismatch')
    conn.execute('UPDATE application_files SET unclaimed_since = CURRENT_TIMESTAMP WHERE file_id IN '
                 '(SELECT attachment_id FROM form_attachments WHERE bound_answer_id = ?)', (answer_id,))
    conn.execute('UPDATE form_attachments SET bound_answer_id = NULL, bound_at = NULL WHERE bound_answer_id = ?', (answer_id,))
    conn.execute('UPDATE form_attachments SET bound_answer_id = ?, bound_at = CURRENT_TIMESTAMP WHERE attachment_id = ?', (answer_id, row['attachment_id']))


def validate_form_attachment_integrity(conn: sqlite3.Connection) -> None:
    """Check account/field/version references independently of file bytes."""
    invalid = conn.execute("""SELECT 1 FROM form_attachments AS attachment
        JOIN application_files AS file ON file.file_id = attachment.attachment_id
        JOIN form_sessions AS session ON session.form_session_id = attachment.form_session_id
        LEFT JOIN form_answers AS answer ON answer.id = attachment.bound_answer_id
        WHERE file.user_id != session.actor_user_id
           OR (attachment.bound_answer_id IS NOT NULL AND (answer.id IS NULL
               OR answer.form_session_id != attachment.form_session_id OR answer.field_key != attachment.field_key
               OR answer.answer_version != attachment.answer_version
               OR json_extract(answer.value_json, '$.reference.provider') IS NOT 'core'
               OR json_extract(answer.value_json, '$.reference.token') IS NOT attachment.attachment_id)) LIMIT 1""").fetchone()
    if invalid:
        raise ValueError('form attachment ownership integrity failed')


__all__ = ['create_form_attachment_record', 'get_form_attachment_record']
