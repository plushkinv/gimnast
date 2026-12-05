"""Common bounded streaming upload and domain-authorized file download."""

from __future__ import annotations

import asyncio
import hashlib
import os
import tempfile
import uuid
from pathlib import Path

from bot.application.authorization import require_account_action
from bot.application.file_types import validate_file_metadata
from bot.extensions.runtime_context import ensure_mutation_allowed
from bot.services.authorization import actor_has_permission
from database.db_files import delete_unbound_file_record, file_read_permissions, get_file_record, publish_file_record
from database.file_storage import MAX_FILE_BYTES, file_store_root, read_file_content


async def upload_file(*, execution, media_type, mime_type, file_name, chunks,
                      max_bytes=MAX_FILE_BYTES, allowed_types=None, idempotency_key=None, _workflow=None):
    ensure_mutation_allowed('files.upload')
    require_account_action(execution, workflow_run_id=_workflow[0] if _workflow else None)
    if type(max_bytes) is not int or not 1 <= max_bytes <= MAX_FILE_BYTES:
        raise ValueError('invalid file size policy')
    if allowed_types is not None and media_type not in allowed_types:
        raise ValueError('unsupported attachment field or type')
    root = file_store_root()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor, filename = tempfile.mkstemp(prefix='upload-', suffix='.part', dir=root)
    staged = Path(filename)
    try:
        digest, size, head = hashlib.sha256(), 0, b''
        with os.fdopen(descriptor, 'wb') as target:
            async for chunk in chunks:
                if not isinstance(chunk, bytes):
                    raise TypeError('attachment chunks must be bytes')
                size += len(chunk)
                if size > max_bytes:
                    raise ValueError('attachment exceeds 20 MiB' if max_bytes == MAX_FILE_BYTES else 'attachment exceeds application limit')
                digest.update(chunk)
                head = (head + chunk[:32])[:32]
                write = asyncio.create_task(asyncio.to_thread(target.write, chunk))
                try:
                    await asyncio.shield(write)
                except asyncio.CancelledError:
                    await write
                    raise
            if not size:
                raise ValueError('attachment is empty')
            target.flush()
            os.fsync(target.fileno())
        name, mime = validate_file_metadata(media_type=media_type, mime_type=mime_type, file_name=file_name, head=head)
        record = {'file_id': uuid.uuid4().hex, 'user_id': execution.require_actor(), 'media_type': media_type,
                  'mime_type': mime, 'file_name': name, 'size_bytes': size, 'sha256': digest.hexdigest()}
        return publish_file_record(record, staged, idempotency_key=idempotency_key, workflow=_workflow)
    finally:
        staged.unlink(missing_ok=True)


def read_file(file_id, *, execution):
    require_account_action(execution)
    record = get_file_record(file_id)
    if record is None:
        raise KeyError('attachment not found')
    if record['user_id'] != execution.require_actor():
        owned, permissions = file_read_permissions(file_id, execution.actor_id)
        if not owned and not any(actor_has_permission(execution.actor_id, permission) for permission in permissions):
            raise PermissionError('file is unavailable')
    return {**record, 'content': read_file_content(record)}


def delete_file(file_id, *, execution):
    ensure_mutation_allowed('files.delete')
    require_account_action(execution)
    return delete_unbound_file_record(file_id, execution.require_actor())
