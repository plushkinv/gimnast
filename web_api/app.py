"""Compose web adapters into the existing aiohttp extension listener."""
from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import time
import uuid
from collections import OrderedDict, deque
from pathlib import Path

import aiohttp
from aiohttp import web

from bot.application.api import BusinessError
from bot.application.authentication_errors import AuthenticationError
from bot.extensions.http import ExtensionHttpServer, extension_http_configuration, prepare_extension_http_server
from database.requests import delete_web_session, get_user_by_id
from bot.services.authorization import actor_has_permission
from .auth import (COOKIE, TelegramLogin, check_csrf, digest, establish_session, require_session,
                   session_execution, session_from_request, verify_init_data)
from .protocol import WebInputError, strict_json
from .routes import routes, Session, Modules
from .settings import PROJECT_ROOT, WebSettings, load_settings

logger = logging.getLogger(__name__)
MAX_JSON_BYTES = 65536
MAX_UPLOAD_BYTES = 5 * 10 * 1024 * 1024 + MAX_JSON_BYTES


async def read_json(request: web.Request) -> dict:
    if request.content_type != "application/json":
        raise web.HTTPUnsupportedMediaType()
    body = await request.read()
    if len(body) > MAX_JSON_BYTES:
        raise web.HTTPRequestEntityTooLarge(max_size=MAX_JSON_BYTES, actual_size=len(body))
    result = strict_json(body)
    if not isinstance(result, dict):
        raise WebInputError("JSON object required")
    return result


class WebApplication:
    def __init__(self, settings: WebSettings, *, bot_token: str, client_id: str = "", client_secret: str = "", project_root: Path = PROJECT_ROOT, presentation=None):
        self.settings, self.bot_token, self.project_root = settings, bot_token, project_root
        self.login = TelegramLogin(settings, client_id, client_secret)
        self._rates: OrderedDict[str, deque] = OrderedDict()
        self.presentation = presentation

    def check_transport(self, request: web.Request) -> None:
        try:
            peer = ipaddress.ip_address(request.remote or "")
            trusted = any(peer in ipaddress.ip_network(value) for value in self.settings.trusted_proxies)
        except ValueError:
            trusted = False
        if not trusted or request.headers.get("X-Forwarded-Proto") != "https":
            raise web.HTTPForbidden(reason="trusted HTTPS proxy required")
        if request.headers.get("X-Forwarded-Host") != self.settings.origin.removeprefix("https://"):
            raise web.HTTPForbidden(reason="public origin mismatch")

    def check_rate(self, request: web.Request) -> None:
        # Proxy routing contract overwrites this value with the actual client IP.
        client = request.headers.get("X-Forwarded-For", request.remote or "")[:128]
        key = ("auth:" if "/auth/" in request.path else "api:") + client
        now = time.monotonic()
        entries = self._rates.setdefault(key, deque())
        while entries and entries[0] <= now - 60:
            entries.popleft()
        limit = 20 if key.startswith("auth:") else 240
        if len(entries) >= limit:
            raise web.HTTPTooManyRequests(headers={"Retry-After": "60"})
        entries.append(now)
        self._rates.move_to_end(key)
        while len(self._rates) > 4096:
            self._rates.popitem(last=False)

    def admit_http(self, request, access, request_id):
        """Shared session/CSRF/context integration for ordinary HTTP routes."""
        self.check_transport(request)
        publication = request.headers.get('X-Gimnast-Application')
        if publication:
            from web_tools.project import ProjectStore
            from web_tools.application import require_backend
            store = ProjectStore(self.project_root)
            try:
                metadata, _, _, _ = store.candidate(publication)
                require_backend(store, metadata['backend'])
            except (OSError, ValueError):
                raise BusinessError('application_version_changed') from None
        session = require_session(request) if access == "user" else session_from_request(request)
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            if session is not None:
                check_csrf(request, session, self.settings)
            elif request.headers.get("Origin") != self.settings.origin:
                raise web.HTTPForbidden()
        return session_execution(session, request_id)

    @web.middleware
    async def security(self, request: web.Request, handler):
        if not request.path.startswith("/api/v1/"):
            return await handler(request)
        request["gimnast_request_id"] = "web:" + uuid.uuid4().hex
        try:
            self.check_transport(request)
            self.check_rate(request)
            if request.content_type == "application/json":
                # Authentication and customizer JSON share the same small bound;
                # the listener's larger limit belongs only to multipart uploads.
                request = request.clone(client_max_size=MAX_JSON_BYTES)
            policy = getattr(request.match_info.handler, "__gimnast_http_access__", None)
            if policy is not None:
                from .body import limited_request
                request = limited_request(request, policy)
                execution = self.admit_http(request, policy.access, request["gimnast_request_id"])
                if request.method not in {"GET", "HEAD", "OPTIONS"}:
                    # Cache the bounded, strictly decoded body for Pydantic's parser.
                    if request.match_info.route.name not in {"forms.upload", "files.upload"}:
                        await read_json(request)
                schema = self.openapi["paths"][request.match_info.route.resource.canonical][request.method.lower()]
                allowed = {p["name"] for p in schema.get("parameters", []) if p["in"] == "query"}
                if set(request.query) - allowed or len(request.query) != len(set(request.query)):
                    raise WebInputError("unknown or duplicate query operand")
                request["gimnast_execution"] = execution
            response = await asyncio.wait_for(handler(request), timeout=policy.timeout_seconds if policy is not None else 30)
        except web.HTTPException as error:
            response = web.json_response({"error": "http_" + str(error.status)}, status=error.status)
            if error.status == 429:
                response.headers["Retry-After"] = "60"
        except AuthenticationError as error:
            status = (429 if error.code == 'rate_limited' else 503 if error.retryable or error.code == 'verification_unavailable'
                      else 401 if error.code in {'authentication_failed', 'authentication_required', 'reauthentication_required'}
                      else 409 if error.code in {'phone_in_use', 'credentials_changed', 'credentials_already_exist'} else 400)
            response = web.json_response({'error': error.code}, status=status)
            if status == 429:
                response.headers['Retry-After'] = '60'
        except BusinessError as error:
            response = web.json_response({"error": error.code}, status={"forbidden": 403, "not_found": 404, "invalid_request": 400}.get(error.code, 409))
        except PermissionError:
            response = web.json_response({"error": "authentication_rejected"}, status=403)
        except WebInputError:
            response = web.json_response({"error": "invalid_request"}, status=400)
        except (asyncio.TimeoutError, aiohttp.ClientError):
            response = web.json_response({"error": "upstream_unavailable"}, status=503)
        except Exception as error:
            logger.error("Web operation failed request=%s class=%s", request["gimnast_request_id"], type(error).__name__)
            response = web.json_response({"error": "internal_error", "request_id": request["gimnast_request_id"]}, status=500)
        response.headers.update({"Cache-Control": "no-store", "Pragma": "no-cache", "Vary": "Cookie",
                                 "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"})
        if not request.path.startswith('/api/v1/auth/') and request.match_info.route.name not in {'account.telegram_link.finish', 'auth.credentials.change'}:
            current = session_from_request(request)
            response.headers['X-Gimnast-Account'] = str(current['user_id']) if current else 'anonymous'
        return response

    def install(self, application: web.Application) -> None:
        application.middlewares.append(self.security)
        router = application.router
        router.add_get("/api/v1/health", self.health)
        router.add_post("/api/v1/auth/mini-app", self.mini_app)
        router.add_get("/api/v1/auth/telegram", self.login_begin)
        router.add_get("/api/v1/auth/telegram/callback", self.login.callback)
        router.add_post("/api/v1/auth/logout", self.logout)
        router.add_post('/api/v1/auth/verification/smsaero/callback', self.phone_verification_callback)
        application["gimnast_web"] = self
        async def close_authentication(application):
            from bot.application.passwords import close_password_workers
            await close_password_workers()
        application.on_cleanup.append(close_authentication)
        if self.presentation is not None:
            async def close_broadcasts(application):
                await self.presentation.close_broadcasts()
            application.on_cleanup.append(close_broadcasts)
        application.add_routes(routes)
        from .openapi import application_schema
        self.openapi = application_schema(application)
        router.add_get("/api/v1/openapi.json", self.schema)
        from .customizer import WebCustomizer
        self.customizer = WebCustomizer(self)
        self.customizer.install(application)
        from .static import StaticInterface
        self.static = StaticInterface(self)
        router.add_post('/api/v1/customizer/preview', self.static.create_preview)
        router.add_route("*", "/api/v1/{unmatched:.*}", self.not_found)
        self.static.install(router)

    async def not_found(self, request):
        raise web.HTTPNotFound()

    async def phone_verification_callback(self, request):
        # The unsigned callback is only a bounded hint. Authentication remains
        # in the provider status read; no browser session or CSRF is appropriate.
        from bot.application.phone_verification import receive_mobile_callback
        receive_mobile_callback(await read_json(request))
        return web.json_response({'accepted': True})

    async def health(self, request):
        from web_tools.project import ProjectStore
        project = ProjectStore(self.project_root).inspect()
        return web.json_response({"application": "gimnast", "api_version": 1,
                                  "installation_id": self.settings.installation_id, "infrastructure_ready": load_settings(self.project_root).ready,
                                  **{key: project[key] for key in ('project_exists', 'published', 'enabled')}})

    async def session(self, request):
        session = session_from_request(request)
        if session is None:
            return web.json_response(Session(authenticated=False, editor_allowed=False).model_dump(mode="json"))
        account = get_user_by_id(session["user_id"])
        editor = bool(session["auth_kind"] == "mini_app" and account and not account["is_banned"]
                      and actor_has_permission(session["user_id"], "core.admin.access"))
        from bot.utils.telegram_links import build_telegram_link
        username = getattr(getattr(self.presentation, 'bot', None), 'my_username', '')
        return web.json_response(Session(authenticated=True, account_id=session["user_id"],
                                  telegram_bot_url=build_telegram_link(username) if username else None,
                                  auth_kind=session["auth_kind"], csrf_token=session["csrf_token"], editor_allowed=editor).model_dump(mode="json"))

    async def mini_app(self, request):
        if request.headers.get("Origin") != self.settings.origin:
            raise web.HTTPForbidden()
        body = await read_json(request)
        if set(body) != {"init_data"}:
            raise WebInputError("only init_data is accepted")
        previous = session_from_request(request)
        session_proof = previous['proof_hash'] if previous and previous['auth_kind'] == 'mini_app' else None
        return establish_session(request, verify_init_data(body["init_data"], self.bot_token, session_proof=session_proof))

    async def login_begin(self, request):
        return self.login.begin(request)

    async def logout(self, request):
        session = require_session(request)
        check_csrf(request, session, self.settings)
        delete_web_session(digest(request.cookies[COOKIE]))
        response = web.json_response({"authenticated": False})
        response.del_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="None")
        return response

    async def modules(self, request):
        from .modules import module_catalog
        return web.json_response(Modules(modules=tuple(module_catalog())).model_dump(mode="json"))

    async def schema(self, request):
        return web.json_response(self.openapi)


async def prepare_application_http_server(bot) -> ExtensionHttpServer | None:
    from .setup_apply import recover_interrupted_setup
    recover_interrupted_setup(startup=True)
    from web_tools.project import ProjectStore
    from web_tools.paths import publication_lock
    store = ProjectStore()
    if (store.runtime / 'transaction.json').exists():
        with publication_lock(store.runtime):
            store.recover()
    settings = load_settings()
    if not settings.enabled:
        return await prepare_extension_http_server(bot)
    enabled, host, port = extension_http_configuration()
    if enabled and (host != settings.bind or port != settings.port):
        raise RuntimeError("web and extension routes must use the same internal listener address")
    import config
    from bot.adapters.telegram.workflows import TelegramPresentation
    adapter = WebApplication(settings, bot_token=config.BOT_TOKEN,
                             client_id=str(getattr(config, "TELEGRAM_LOGIN_CLIENT_ID", "")),
                             client_secret=str(getattr(config, "TELEGRAM_LOGIN_CLIENT_SECRET", "")),
                             presentation=TelegramPresentation(bot))
    server = ExtensionHttpServer(bot=bot, extension_routes=enabled)
    await server.prepare(settings.bind, settings.port, configure_application=adapter.install,
                         client_max_size=MAX_UPLOAD_BYTES)
    return server
