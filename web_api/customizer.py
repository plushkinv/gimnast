"""Mini App editor adapter over the shared satellite admission/polling service."""
from __future__ import annotations

import asyncio
from dataclasses import replace
import html
import json
import re
import uuid

import aiohttp
from aiohttp import web
from aiohttp.helpers import content_disposition_header

from bot.services import yadreno_admin as satellite
from bot.services import yadreno_admin_images as images
from bot.services.customizer_uploads import BoundedUploadBuffer, MAX_FILES, save_upload
from bot.services.temp_files import write_temp_bytes, temp_relative_path
from bot.services.web_project import manage_web_project
from database.requests import get_yadreno_admin_api_key, get_yadreno_admin_installation_key_id
from web_tools.paths import publication_lock
from web_tools.project import ProjectStore
from .auth import check_csrf, require_session, session_execution

TOPIC = 1004


class WebCustomizer:
    def __init__(self, application):
        self.application = application
        self.store = ProjectStore(application.project_root)
        self.observers = set()

    def session(self, request, *, mutate=False):
        session = require_session(request, editor=True)
        if mutate:
            check_csrf(request, session, self.application.settings)
        return session

    def admission_path(self):
        return f'private/admissions/{get_yadreno_admin_installation_key_id() or "unconfigured"}.json'

    def admission(self):
        return self.store._read(self.admission_path(), {})

    def save_admission(self, value):
        self.store._write(self.admission_path(), value)

    def update_admission(self, expected, **changes):
        """Fence late completion by installation, dialog, author and submission."""
        key = get_yadreno_admin_installation_key_id()
        if (expected.get('installation_key_id') != key
                or expected.get('web_binding', {}).get('dialog_id') != self.store.dialog(key, TOPIC)):
            return False
        with publication_lock(self.store.runtime):
            current = self.admission()
            if any(current.get(name) != expected.get(name) for name in
                   ('submission_id', 'telegram_id', 'installation_key_id', 'web_binding')):
                return False
            # A failed observer cannot downgrade an already persisted receipt.
            if current.get('status') == 'accepted' and changes.get('status') != 'accepted':
                return False
            self.save_admission({**current, **changes})
        return True

    def observe(self, coroutine):
        from bot.application.ports import presentation_scope
        with presentation_scope(self.application.presentation):
            task = asyncio.create_task(coroutine)
        self.observers.add(task)
        task.add_done_callback(self.observers.discard)
        return task

    async def shutdown(self, application):
        # Hub remains the owner of the task; stopping an observer is not cancel.
        for task in self.observers:
            task.cancel()
        await asyncio.gather(*self.observers, return_exceptions=True)

    async def state(self, request):
        session = self.session(request)
        result = self.store.inspect()
        from web_tools.application import publication_status
        result['publication_task'] = publication_status(self.store.root, result['candidate_id'])
        if result['published']:
            try:
                self.store.candidate(result['published'])
                result['publication_verified'] = True
            except (ValueError, OSError):
                result['publication_verified'] = False
        admission = self.admission()
        key = get_yadreno_admin_api_key()
        if admission.get('status') in {'sending', 'outcome_unknown'}:
            author = admission.get('telegram_id')
            request_id = satellite.get_last_request_id(author, TOPIC)
            context = satellite.get_yadreno_admin_request_context(request_id) if request_id else None
            if (context and satellite.get_yadreno_admin_request_author(request_id) == author
                    and context.get('web_input') == admission['submission_id']
                    and context.get('web') == admission.get('web_binding')):
                self.update_admission(admission, status='accepted', request_id=request_id)
            elif admission.get('status') == 'sending' and not self.observers:
                self.update_admission(admission, status='outcome_unknown')
            admission = self.admission()
        dialog = self.store.dialog(get_yadreno_admin_installation_key_id(), TOPIC)
        if admission.get('web_binding', {}).get('dialog_id') != dialog:
            admission = {}
        active = satellite.get_active_request_id(session['telegram_id'], TOPIC)
        result.update(active=bool(active),
                      request_id=active, status=admission.get('status', 'idle'), accepted=admission.get('status') == 'accepted',
                      submission_id=admission.get('submission_id'), task_target=admission.get('web_binding', {}).get('target'))
        if key and (not admission or admission.get('status') == 'accepted') and (active or satellite.get_last_request_id(session['telegram_id'], TOPIC)):
            try:
                latest = await satellite.fetch_latest_dialog_event(session['telegram_id'], key, topic_id=TOPIC)
                if latest:
                    result.update(request_id=latest.request_id, status=latest.hub_status or latest.event,
                                  resume_allowed=latest.resume_allowed,
                                  local_polling=satellite.is_local_request_active(session['telegram_id'], TOPIC),
                                  text=latest.final.content if latest.final else latest.progress.content if latest.progress else '')
                    if latest.final:
                        result['active'] = False
                        files = latest.final.attachments
                        if files and self.image_binding(session, key, latest.request_id):
                            result['attachments'] = [
                                {'file_id': item.original.file_id, 'filename': item.original.filename,
                                 'size_bytes': item.original.size_bytes, 'url': item.original.download_url,
                                 'preview_url': item.recommended.download_url}
                                for item in files]
                        if latest.final.attachment_errors and self.image_binding(session, key, latest.request_id):
                            result['attachment_errors'] = latest.final.attachment_errors
                    elif latest.resume_allowed and active and not satellite.is_local_request_active(session['telegram_id'], TOPIC):
                        self.observe(self.resume(session['telegram_id'], key))
            except satellite.YadrenoAdminError:
                result['status'] = 'connection_unavailable'
        result['dialog_id'] = dialog
        # A candidate belongs to the shared source revision, not one chat.
        if result['candidate_id']:
            try:
                from web_tools.build import source_version
                metadata, _, _, _ = self.store.candidate(result['candidate_id'])
                if (metadata['revision'] != result['revision']
                        or metadata['compiler_revision'] != source_version(self.store.root)[0]):
                    result['candidate_id'] = None
            except (ValueError, OSError):
                result['candidate_id'] = None
        self.session(request)
        return web.json_response(result)

    def image_binding(self, session, api_key, request_id):
        bound = images.ImageRequest.from_binding(request_id, api_key, TOPIC)
        if bound and bound.author == session['telegram_id']:
            try:
                record = bound.binding()
            except images.ImageError:
                return None
            current_dialog = self.store.dialog(bound.installation, TOPIC)
            if (record.get('active') or record.get('last')) and (record.get('context') or {}).get('web', {}).get('dialog_id') == current_dialog:
                return bound, record
        return None

    async def download_image(self, request):
        session = self.session(request)
        api_key = get_yadreno_admin_api_key()
        request_id = int(request.match_info['request_id'])
        file_id = request.match_info['file_id']
        found = self.image_binding(session, api_key, request_id) if api_key else None
        entry = next((row['image']['original'] for row in found[1].get('final_images', {}).values()
                      if row['image'].get('original', {}).get('file_id') == file_id), None) if found else None
        if not entry:
            raise web.HTTPNotFound()
        bound, record = found
        item = images.HubImage.parse(entry)
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=70)) as client:
                async with bound.download(client, api_key, item) as original:
                    if not self.image_binding(self.session(request), api_key, request_id):
                        raise web.HTTPNotFound()
                    response = web.StreamResponse(headers={
                        'Content-Type': item.mime_type, 'Content-Length': str(item.size_bytes),
                        'Content-Disposition': content_disposition_header('attachment', filename=item.filename),
                        'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff'})
                    await response.prepare(request)
                    with original.open('rb') as stream:
                        while chunk := stream.read(65536):
                            await response.write(chunk)
                    await response.write_eof()
                    return response
        except images.ImageUnavailable:
            raise web.HTTPNotFound() from None
        except (images.ImageError, aiohttp.ClientError, asyncio.TimeoutError):
            raise web.HTTPBadGateway() from None

    async def resume(self, telegram_id, key):
        try:
            await satellite.resume_active_dialog(telegram_id, key, topic_id=TOPIC)
        except (satellite.YadrenoAdminError, ValueError, OSError):
            pass

    async def tasks(self, request):
        session = self.session(request, mutate=True)
        key = get_yadreno_admin_api_key()
        if not key:
            raise web.HTTPServiceUnavailable(reason='Hub is not configured')
        if request.content_type != 'multipart/form-data':
            raise web.HTTPUnsupportedMediaType()
        if self.observers or satellite.is_local_request_active(session['telegram_id'], TOPIC):
            raise web.HTTPConflict(reason='task already observed')
        fields, uploads = {}, []
        reader = await request.multipart()
        async for part in reader:
            if part.name in {'files', 'voice'} and part.filename:
                if len(uploads) >= MAX_FILES or part.name == 'voice' and any(item.audio_kind == 'voice' for item in uploads):
                    raise web.HTTPBadRequest(reason='attachment count limit')
                output = BoundedUploadBuffer()
                try:
                    while chunk := await part.read_chunk(65536):
                        output.write(chunk)
                    uploads.append(save_upload(output.getvalue(), filename=part.filename,
                        content_type=part.headers.get('Content-Type', 'application/octet-stream'),
                        audio_kind='voice' if part.name == 'voice' else 'recording' if part.headers.get('Content-Type', '').startswith('audio/') else None))
                except ValueError:
                    raise web.HTTPBadRequest(reason='invalid upload') from None
            elif part.name in {'text', 'target', 'submission_id', 'dialog_id', 'view'} and not part.filename and part.name not in fields:
                value = bytearray()
                while chunk := await part.read_chunk(8192):
                    value.extend(chunk)
                    if len(value) > 16384:
                        raise web.HTTPBadRequest(reason='text limit')
                try:
                    fields[part.name] = value.decode('utf-8')
                except UnicodeError:
                    raise web.HTTPBadRequest() from None
            else:
                raise web.HTTPBadRequest(reason='unknown or duplicate multipart field')
        identifier = fields.get('submission_id')
        if not isinstance(identifier, str) or not re.fullmatch(r'[a-f0-9]{32}', identifier):
            raise web.HTTPBadRequest(reason='submission identity required')
        text = fields.get('text', '')
        if len(text) > 8192:
            raise web.HTTPBadRequest(reason='text limit')
        if not text.strip() and not uploads:
            raise web.HTTPBadRequest(reason='input required')
        dialog = self.store.dialog(get_yadreno_admin_installation_key_id(), TOPIC)
        if fields.get('dialog_id') != dialog:
            raise web.HTTPConflict(reason='dialog changed; refresh before sending')
        from web_tools.package import digest
        from web_tools.paths import canonical
        from bot.services.customizer_uploads import open_upload
        contents = []
        for upload in uploads:
            with open_upload(upload) as stream:
                contents.append([upload.filename, upload.content_type, upload.audio_kind, digest(stream.read())])
        fingerprint = digest(canonical([fields, contents]))
        previous = self.admission()
        if previous.get('submission_id') == identifier:
            if (previous.get('fingerprint') != fingerprint or previous.get('telegram_id') != session['telegram_id']):
                raise web.HTTPConflict(reason='submission identity reused')
            return web.json_response({'accepted': previous.get('status') == 'accepted', 'submission_id': identifier,
                                      'request_id': previous.get('request_id')}, status=202)
        state = self.store.inspect()
        target = fields.get('target', '')
        targets = [item for category in ('pages', 'scenarios') for item in state['navigation'][category] if item['id'] == target]
        if target and len(targets) != 1:
            raise web.HTTPBadRequest(reason='unknown project target')
        binding = {'dialog_id': dialog,
                   'topic_id': TOPIC, 'target': targets[0] if targets else None}
        if 'view' in fields:
            try:
                view = json.loads(fields['view'])
                if (not isinstance(view, dict) or set(view) != {'candidate_id', 'target', 'path', 'scenario', 'theme'}
                        or not all(isinstance(view[key], str) and len(view[key]) <= 2048 for key in ('target', 'path', 'scenario', 'theme'))
                        or view['theme'] not in {'light', 'dark'} or view['target'] != target):
                    raise ValueError('invalid view')
                candidate_id = view['candidate_id']
                if candidate_id is not None:
                    from web_tools.project import validate_project
                    metadata, _, _, sources = self.store.candidate(candidate_id)
                    navigation = validate_project(sources)
                    page = next((item for item in navigation['pages'] if item['id'] == target), None)
                    if not page or view['path'] != page['path']:
                        raise ValueError('view is not a declared page')
                    if view['scenario'] and not any(item['id'] == view['scenario'] for item in navigation['scenarios']):
                        raise ValueError('unknown scenario')
                    binding.update(target=page, view={**view, 'source_revision': metadata['revision']})
                elif view['scenario'] or view['path'] not in {item['path'] for item in state['navigation']['pages']} and target:
                    raise ValueError('invalid working view')
                else:
                    binding['view'] = {**view, 'source_revision': state['revision']}
            except (ValueError, KeyError, TypeError, OSError):
                raise web.HTTPBadRequest(reason='invalid viewed project context') from None
        # The input buffer is retained with uploads; it is not a local answer/history store.
        buffered = write_temp_bytes('yadreno_uploads', json.dumps({'text': text, 'target': target,
            'files': [temp_relative_path(item.path) for item in uploads]}, ensure_ascii=False).encode(), suffix='.json', prefix='web-input')
        admission = {'submission_id': identifier, 'telegram_id': session['telegram_id'], 'status': 'sending',
                     'fingerprint': fingerprint,
                     'input_path': temp_relative_path(buffered), 'web_binding': binding,
                     'installation_key_id': get_yadreno_admin_installation_key_id()}
        self.save_admission(admission)
        accepted = asyncio.Event()
        async def confirmed(request_id):
            if self.update_admission(admission, status='accepted', request_id=request_id):
                admission.update(status='accepted', request_id=request_id)
            accepted.set()
        async def run():
            try:
                await satellite.run_dialog_with_uploads(session['telegram_id'], key, html.escape(text, quote=False), uploads,
                    topic_id=TOPIC, runtime_context={'web_binding': binding, 'web_input': identifier}, admission_callback=confirmed)
            except asyncio.CancelledError:
                raise
            except satellite.YadrenoAdminError as error:
                state = 'outcome_unknown' if error.kind == 'outcome_unknown' else 'rejected'
                self.update_admission(admission, status=state)
            except Exception:
                self.update_admission(admission, status='outcome_unknown')
            finally:
                accepted.set()
        self.observe(run())
        try:
            await asyncio.wait_for(accepted.wait(), timeout=1)
        except asyncio.TimeoutError:
            pass
        return web.json_response({'accepted': admission['status'] == 'accepted', 'submission_id': identifier,
                                  'request_id': admission.get('request_id')}, status=202)

    async def command(self, request):
        from .app import read_json
        session = self.session(request, mutate=True)
        body = await read_json(request)
        operation = request.match_info['command']
        execution = session_execution(session, request['gimnast_request_id'])
        if operation == 'blank':
            if set(body) != {'operation_id'} or not re.fullmatch(r'[a-f0-9]{32}', str(body['operation_id'])):
                raise web.HTTPBadRequest()
            execution = replace(execution, request_id='web:blank:' + body['operation_id'])
            try:
                return web.json_response(manage_web_project(execution, 'blank', root=self.application.project_root))
            except (ValueError, OSError):
                raise web.HTTPConflict() from None
        if operation == 'enabled':
            if set(body) != {'enabled'} or type(body['enabled']) is not bool:
                raise web.HTTPBadRequest()
            return web.json_response(manage_web_project(execution, 'enabled', enabled=body['enabled'], root=self.application.project_root))
        if operation == 'apply':
            if set(body) != {'candidate_id', 'expected_revision', 'operation_id'} or not re.fullmatch(r'[a-f0-9]{32}', str(body['operation_id'])):
                raise web.HTTPBadRequest()
            execution = replace(execution, request_id='web:apply:' + body['operation_id'])
            try:
                return web.json_response(manage_web_project(execution, 'apply', candidate_id=body['candidate_id'],
                    expected_revision=body['expected_revision'], root=self.application.project_root))
            except (ValueError, OSError):
                raise web.HTTPConflict() from None
        if body:
            raise web.HTTPBadRequest()
        key = get_yadreno_admin_api_key()
        if not key:
            raise web.HTTPServiceUnavailable()
        try:
            if operation == 'cancel':
                result = await satellite.cancel_active_dialog(session['telegram_id'], key, topic_id=TOPIC)
            elif operation == 'resume':
                if not self.observers:
                    self.observe(self.resume(session['telegram_id'], key))
                return web.json_response({'status': 'observing'})
            elif operation == 'new-chat':
                result = await satellite.start_new_chat(session['telegram_id'], key, topic_id=TOPIC)
                if result.status == 'ok':
                    self.save_admission({})
            else:
                raise web.HTTPNotFound()
        except satellite.YadrenoAdminError as error:
            return web.json_response({'error': error.kind}, status=409 if error.kind == 'hub_rejection' else 503)
        if result.status not in {'ok', 'idle', 'cancelled', 'cancel_requested', 'orphan_cleared'}:
            return web.json_response({'status': result.status}, status=409)
        return web.json_response({'status': result.status})

    def install(self, application):
        application.router.add_get('/api/v1/customizer/state', self.state)
        application.router.add_get(r'/api/v1/customizer/requests/{request_id:[0-9]{1,19}}/files/{file_id:[A-Za-z0-9_-]{1,128}}',
                                   self.download_image)
        application.router.add_post('/api/v1/customizer/tasks', self.tasks)
        application.router.add_post('/api/v1/customizer/{command:blank|enabled|apply|cancel|new-chat|resume}', self.command)
        application.on_shutdown.append(self.shutdown)
