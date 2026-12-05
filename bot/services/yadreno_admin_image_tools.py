"""Adapt a verified original to the existing satellite operations."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import stat
import tempfile
from pathlib import Path

from bot.services.yadreno_admin_core_guard import wait_for_tool_completion
from bot.services.yadreno_admin_images import HubImage, ImageError


def uses_image(tool, args):
    if not isinstance(args, dict):
        return False
    if tool == 'satellite_broadcast_editor':
        return args.get('media_action') == 'replace' or 'image' in args or 'image_file_id' in args
    if tool == 'satellite_write_file':
        return 'image' in args or 'image_file_id' in args
    if tool == 'satellite_customization_apply':
        patch = args.get('patch')
        return ('image' in args or 'image_file_id' in args
                or isinstance(patch, dict) and ('image' in patch or 'image_file_id' in patch))
    return False


def _fingerprint(args):
    return hashlib.sha256(json.dumps(args, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def stage_receipt(request, event):
    record = request.binding().get('image_results', {}).get(event.get('tool_call_id'))
    if record is None:
        return None
    if record['fingerprint'] != _fingerprint(event.get('args')):
        return {'result': '', 'error': 'draft operation identity conflict'}
    return {'result': json.dumps(record['result']), 'error': None}


async def stage_image(request, session, api_key, args, execution, call_id):
    from bot.application.files import upload_file
    from bot.services import broadcast_editor as editor
    from bot.services.authorization import require_permission
    from database.db_files import delete_unbound_file_record

    actor = execution.require_actor()
    require_permission(actor, 'core.admin.access')
    expected = args.get('expected_stage_revision')
    if (args.get('action') != 'stage_message' or args.get('media_action') != 'replace'
            or type(expected) is not int or expected < 0
            or set(args) - {'action', 'media_action', 'expected_stage_revision', 'expected_generation', 'image', 'message_text'}
            or 'message_text' in args and not isinstance(args['message_text'], str)):
        raise ImageError('invalid draft image arguments')
    binding = request.active_binding()
    generation = binding['transfer']['generation']
    state = editor.get_broadcast_editor_state(execution)
    if (not state['stage_exists'] or state['stage_expired'] or state['stage_revision'] != expected
            or generation != state['generation'] or args.get('expected_generation', generation) != generation):
        return {**state, 'status': 'conflict'}
    if state['config_conflict']:
        return {**state, 'status': 'config_conflict'}
    if 'message_text' in args:
        editor.validate_broadcast_message(args['message_text'], has_photo=True)
    image = HubImage.parse(args.get('image'))
    async with request.download(session, api_key, image) as original:
        async def chunks():
            with original.open('rb') as stream:
                while chunk := stream.read(65536):
                    yield chunk
        require_permission(actor, 'core.admin.access')
        stored = await upload_file(execution=execution, media_type='photo', mime_type=image.mime_type,
                                   file_name=image.filename, chunks=chunks())
    file_id = stored['file_id']
    try:
        request.active_binding()
        require_permission(actor, 'core.admin.access')
        result = editor.stage_broadcast_file(execution, file_id=file_id, expected_stage_revision=expected,
            expected_generation=generation, message_text=args.get('message_text'),
            image_receipt=(request.installation, request.request_id, call_id, _fingerprint(args)))
    except Exception:
        delete_unbound_file_record(file_id, actor)
        raise
    if result['status'] != 'ok':
        delete_unbound_file_record(file_id, actor)
    return result


def _copy_original(source, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    target = tempfile.NamedTemporaryFile(dir=destination.parent, delete=False)
    temporary = Path(target.name)
    try:
        with target, source.open('rb') as original:
            shutil.copyfileobj(original, target)
            target.flush()
            os.fsync(target.fileno())
        if destination.exists():
            os.chmod(temporary, stat.S_IMODE(destination.stat().st_mode))
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


async def write_image(request, session, api_key, args):
    from bot.services.yadreno_admin import _resolve_tool_path
    from bot.utils.admin import can_use_yadreno_admin
    if set(args) != {'path', 'image'} or not isinstance(args['path'], str) or not args['path'].strip():
        raise ImageError('an image write requires exactly path and image')
    request.active_binding()
    destination = _resolve_tool_path(args['path'].strip())
    image = HubImage.parse(args['image'])
    async with request.download(session, api_key, image) as source:
        request.active_binding()
        if not can_use_yadreno_admin(request.author) or _resolve_tool_path(args['path'].strip()) != destination:
            raise ImageError('file write authorization changed')
        await wait_for_tool_completion(asyncio.to_thread(_copy_original, source, destination))
    return f'File {destination} written successfully.'


async def apply_image(request, session, api_key, args, execution, web_context):
    from bot.services.authorization import require_permission
    from bot.services.temp_files import temp_relative_path
    from bot.services.yadreno_admin_customization_tools import apply_customization
    from bot.adapters.telegram.media_assets import upload_page_photo

    actor = execution.require_actor()
    require_permission(actor, 'core.customization.manage')
    binding = request.active_binding()
    operation = args.get('operation')
    if operation == 'page.update':
        patch = args.get('patch')
        if (not isinstance(patch, dict) or 'image' not in patch or 'image_file_id' in patch
                or 'image_custom' in patch or patch.get('media_type_custom', 'photo') != 'photo'
                or set(args) - {'operation', 'page_key', 'patch', 'locale', 'variant_key'}):
            raise ImageError('invalid generated page image patch')
        pinned = (binding.get('context') or {}).get('yaa_binding')
        if pinned and request.topic == 1001:
            for name in ('page_key', 'locale', 'variant_key'):
                if args.get(name, pinned[name]) != pinned[name]:
                    raise ImageError('page image target differs from the accepted page')
            args = {**args, **{name: pinned[name] for name in ('page_key', 'locale', 'variant_key')}}
        from database.db_pages import get_page, normalize_page_custom_patch
        if not isinstance(args.get('page_key'), str) or not get_page(args['page_key']):
            raise ImageError('unknown image target page')
        changes = dict(patch)
        image = HubImage.parse(changes.pop('image'))
        changes['media_type_custom'] = 'photo'
        normalize_page_custom_patch(changes)
    elif operation == 'web.asset.write':
        if set(args) != {'operation', 'image', 'path', 'expected_revision'} or not web_context:
            raise ImageError('an image asset requires path and expected_revision')
        image = HubImage.parse(args['image'])
    else:
        raise ImageError('unsupported generated image operation')
    async with request.download(session, api_key, image) as original:
        request.active_binding()
        require_permission(actor, 'core.admin.access')
        require_permission(actor, 'core.customization.manage')
        if operation == 'page.update':
            changes['image_custom'] = await upload_page_photo(original, image.filename, request.author)
            args = {**args, 'patch': changes}
        else:
            source = temp_relative_path(original)
            args = {**args, 'source_path': source}
            del args['image']
            web_context = {**web_context, 'source_paths': [source]}
        request.active_binding()
        return await wait_for_tool_completion(asyncio.to_thread(
            apply_customization, args, execution=execution, web_context=web_context))
