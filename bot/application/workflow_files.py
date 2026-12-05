"""Retain a generated artifact with its workflow before channel delivery."""

import mimetypes

from bot.application.files import upload_file
from bot.services.temp_files import resolve_temp_relative_path
from database.db_files import workflow_files


async def retain_workflow_file(context):
    run_id, step_key = context.run['run_id'], context.step['step_key']
    existing = next((row for row in workflow_files(run_id) if row['step_key'] == step_key), None)
    if existing is not None:
        return existing
    relative_path = context.config.get('relative_path')
    if context.config.get('job_step_key'):
        result = (context.context.get('background_jobs') or {}).get(context.config['job_step_key']) or {}
        relative_path = (result.get('result_reference') or {}).get('relative_path')
    path = resolve_temp_relative_path(relative_path)
    with path.open('rb') as source:
        async def chunks():
            while chunk := source.read(65536):
                yield chunk
        return await upload_file(execution=context.execution, media_type='document',
            mime_type=mimetypes.guess_type(path.name)[0] or 'application/octet-stream', file_name=path.name,
            chunks=chunks(), idempotency_key=f'workflow:{run_id}:{step_key}', _workflow=(run_id, step_key))
