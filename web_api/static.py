"""Serve verified public UI and opaque-origin previews without a Node server."""
from __future__ import annotations

import html
import mimetypes
import re
import secrets
import time

from aiohttp import web

from bot.services.authorization import actor_has_permission
from database.requests import get_user_by_id, get_installation_locale
from web_tools.distribution import verify_release
from web_tools.editor_files import read_regular
from web_tools.paths import relative_name
from web_tools.project import ProjectStore
from .auth import check_csrf, require_session

TELEGRAM_FRAME_ANCESTORS = ' https://web.telegram.org https://*.telegram.org'


def localized_html(content):
    """Render the installation language in a verified HTML document."""
    language = html.escape(get_installation_locale(), quote=True)
    content = re.sub(rb'(<html\b[^>]*?)\s+lang="[^"]*"', rb'\1', content, count=1)
    return content.replace(b'<html', ('<html lang="' + language + '" data-gimnast-language="' + language + '"').encode(), 1)


class StaticInterface:
    def __init__(self, application):
        self.application = application
        self.store = ProjectStore(application.project_root)
        self.previews = {}

    async def create_preview(self, request):
        from .app import read_json
        session = require_session(request, editor=True)
        check_csrf(request, session, self.application.settings)
        args = await read_json(request)
        if set(args) != {'candidate_id'}:
            raise web.HTTPBadRequest()
        try:
            metadata, _, _, _ = self.store.candidate(args['candidate_id'])
        except (ValueError, OSError):
            raise web.HTTPConflict() from None
        now = time.monotonic()
        self.previews = {key: value for key, value in self.previews.items() if value['expires'] > now}
        if len(self.previews) >= 100:
            raise web.HTTPTooManyRequests()
        token = secrets.token_urlsafe(32)
        from .preview import public_snapshot
        self.previews[token] = {'candidate_id': args['candidate_id'], 'actor_id': session['user_id'], 'expires': now + 600,
                                'public_data': public_snapshot()}
        return web.json_response({'url': '/__preview__/' + token + '/preview.html', 'revision': metadata['revision']})

    async def preview(self, request):
        self.application.check_transport(request)
        record = self.previews.get(request.match_info['token'])
        if not record or record['expires'] <= time.monotonic():
            raise web.HTTPNotFound()
        account = get_user_by_id(record['actor_id'])
        if not account or account['is_banned'] or not actor_has_permission(record['actor_id'], 'core.admin.access'):
            raise web.HTTPForbidden()
        name = request.match_info['path']
        try:
            relative_name(name)
            _, _, files, _ = self.store.candidate(record['candidate_id'])
        except (ValueError, OSError):
            raise web.HTTPNotFound() from None
        if name not in files or name in {'index.html', 'application.html'}:
            raise web.HTTPNotFound()
        origin = self.application.settings.origin
        from .preview import preview_html
        content = preview_html(files[name], record['public_data']) if name == 'preview.html' else files[name]
        response = self.response(name, content)
        response.headers.update({'Access-Control-Allow-Origin': '*', 'Cache-Control': 'no-store',
            'Content-Security-Policy': "sandbox allow-scripts; default-src 'none'; script-src " + origin +
                "; style-src " + origin + " 'unsafe-inline'; img-src " + origin +
                " data: blob:; font-src " + origin + "; connect-src 'none'; form-action 'none'; base-uri 'none'; frame-src 'none'; frame-ancestors " + origin + TELEGRAM_FRAME_ANCESTORS})
        return response

    @staticmethod
    def response(name, content):
        if name.endswith('.html'):
            content = localized_html(content)
        kind = mimetypes.guess_type(name)[0] or 'application/octet-stream'
        response = web.Response(body=content, content_type=kind)
        response.headers.update({'X-Content-Type-Options': 'nosniff', 'Referrer-Policy': 'no-referrer',
                                 'Cache-Control': 'no-store'})
        return response

    async def public(self, request):
        self.application.check_transport(request)
        name = request.match_info['path']
        if name.startswith(('api/', '__preview__/')):
            raise web.HTTPNotFound()
        service = name == '__gimnast__' or name.startswith('__gimnast__/')
        state = self.store.state()
        if not service and not state['published']:
            return web.Response(status=302, headers={'Location': '/__gimnast__/', 'Cache-Control': 'no-store'})
        if service:
            name = name.removeprefix('__gimnast__').lstrip('/') or 'index.html'
            if name == 'account':
                name = 'index.html'
            manifest = verify_release(self.application.project_root)
            if name not in manifest['files'] or name == 'preview.html':
                raise web.HTTPNotFound()
            content = read_regular(self.application.project_root / 'web/prebuilt', name)
        else:
            version = state['published']
            if name.startswith('__ui__/'):
                parts = name.split('/', 2)
                if len(parts) != 3 or not re.fullmatch(r'[a-f0-9]{32}', parts[1]):
                    raise web.HTTPNotFound()
                accepted = {item['result']['published'] for item in state['receipts'].values()}
                if parts[1] not in accepted:
                    raise web.HTTPNotFound()
                version, name = parts[1], parts[2]
            try:
                _, _, files, _ = self.store.candidate(version)
            except (OSError, ValueError):
                raise web.HTTPServiceUnavailable(reason='publication verification failed') from None
            if name == 'preview.html':
                raise web.HTTPNotFound()
            if name not in files:
                if '.' in name.rsplit('/', 1)[-1]:
                    raise web.HTTPNotFound()
                name = 'index.html'
            content = files[name]
            if name in {'index.html', 'application.html'}:
                content = published_html(content, version)
        response = self.response(name, content)
        # No shared personal cache and no permissive CORS on application APIs.
        response.headers['Content-Security-Policy'] = ("default-src 'self'; script-src 'self' https://telegram.org; "
            "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob: https:; font-src 'self'; "
            "media-src 'self' blob:; connect-src 'self'; object-src 'none'; base-uri 'self'; form-action 'self'; "
            "frame-src 'self'; frame-ancestors 'self'" + TELEGRAM_FRAME_ANCESTORS)
        if name.startswith('assets/'):
            # Only immutable public build assets are readable by the opaque frame.
            response.headers['Access-Control-Allow-Origin'] = '*'
        if name == 'application.html':
            origin = self.application.settings.origin
            # JS form submit events must run; native HTTP submission remains blocked.
            response.headers['Content-Security-Policy'] = ("sandbox allow-scripts allow-forms; default-src 'none'; script-src " + origin
                + "; style-src " + origin + " 'unsafe-inline'; img-src " + origin + " data: blob: https:; font-src " + origin
                + "; connect-src 'none'; form-action 'none'; base-uri 'none'; frame-src 'none'; frame-ancestors " + origin + TELEGRAM_FRAME_ANCESTORS)
        return response

    def install(self, router):
        router.add_get('/__preview__/{token}/{path:.*}', self.preview)
        router.add_get('/{path:.*}', self.public)


def published_html(content, version):
    """Pin entry assets to the verified publication, including deep SPA routes."""
    return content.replace(b'"./assets/', ('"/__ui__/' + version + '/assets/').encode()).replace(
        b'<html', ('<html data-gimnast-publication="' + version + '"').encode(), 1)
