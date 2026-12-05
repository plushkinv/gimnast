"""Controlled outbound HTTP and native namespaced routes for extensions."""

from __future__ import annotations

import asyncio
import hashlib
import base64
import ipaddress
import inspect
import json
import logging
import socket
import time
import uuid
import re
from collections import defaultdict, deque
from collections.abc import Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import aiohttp
from aiohttp import web
from aiohttp.abc import AbstractResolver

from bot.utils.http_body import read_limited_body
from bot.utils.external_effects import normalize_retry_policy, unknown_operation_result

from database.requests import (
    begin_extension_core_operation,
    get_extension_secret,
    mark_extension_core_operation_started,
    settle_extension_core_operation,
)

from .registry import HTTP_ROUTERS, require_capability


logger = logging.getLogger(__name__)

MAX_HTTP_REQUEST_BYTES = 1_048_576
MAX_HTTP_RESPONSE_BYTES = 1_048_576
_SAFE_RESPONSE_HEADERS = frozenset(
    {"content-type", "retry-after", "x-request-id", "x-correlation-id", "etag"}
)
_CIRCUITS: dict[tuple[str, str], dict[str, float]] = {}
_OUTBOUND_RATE: dict[tuple[str, str], deque[float]] = defaultdict(deque)
_WEBHOOK_RATE: dict[tuple[str, str, str], deque[float]] = defaultdict(deque)
_IDEMPOTENCY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}$")
_VALIDATION_LIVE_REQUESTS: ContextVar[bool | None] = ContextVar("candidate_live_requests", default=None)


class CandidateHttpNotAuthorized(PermissionError):
    """The administrator has not authorized external effects for this check."""


@contextmanager
def candidate_http_policy(*, allow_live_requests: bool):
    """Scope an explicit administrator decision to one candidate check."""
    if type(allow_live_requests) is not bool:
        raise TypeError("allow_live_requests must be bool")
    token = _VALIDATION_LIVE_REQUESTS.set(allow_live_requests)
    try:
        yield
    finally:
        _VALIDATION_LIVE_REQUESTS.reset(token)


class _StaticResolver(AbstractResolver):
    def __init__(self, host: str, addresses: tuple[str, ...]) -> None:
        self.host = host
        self.addresses = addresses

    async def resolve(
        self,
        host: str,
        port: int = 0,
        family: int = socket.AF_UNSPEC,
    ) -> list[dict[str, Any]]:
        if host.casefold().rstrip(".") != self.host:
            raise OSError("HTTP resolver received an unexpected host")
        result = []
        for address in self.addresses:
            ip = ipaddress.ip_address(address)
            if family not in {socket.AF_UNSPEC, socket.AF_INET if ip.version == 4 else socket.AF_INET6}:
                continue
            result.append(
                {
                    "hostname": host,
                    "host": address,
                    "port": port,
                    "family": socket.AF_INET if ip.version == 4 else socket.AF_INET6,
                    "proto": socket.IPPROTO_TCP,
                    "flags": socket.AI_NUMERICHOST,
                }
            )
        return result

    async def close(self) -> None:
        return None


@dataclass(frozen=True, slots=True)
class ControlledExtensionHttp:
    """Outbound client with SSRF, timeout, retry, rate, and circuit controls."""

    extension_id: str

    def __post_init__(self) -> None:
        manifest = require_capability("http.outbound", extension_id=self.extension_id)
        object.__setattr__(self, "extension_id", manifest.extension_id)

    async def request(
        self,
        method: str,
        url: str,
        *,
        idempotency_key: str,
        correlation_id: str | None = None,
        headers: Mapping[str, str] | None = None,
        json_body: Mapping[str, Any] | None = None,
        text_body: str | None = None,
        secret_key: str | None = None,
        secret_header: str = "Authorization",
        secret_prefix: str = "Bearer ",
        timeout_seconds: float = 15.0,
        max_attempts: int = 3,
        retry_policy: str = "manual",
    ) -> dict[str, Any]:
        if _VALIDATION_LIVE_REQUESTS.get() is False:
            raise CandidateHttpNotAuthorized("candidate HTTP requires explicit administrator authorization")
        policy = normalize_retry_policy(retry_policy)
        may_repeat = policy != "manual"
        manifest = require_capability(
            "http.outbound", extension_id=self.extension_id
        )
        verb = str(method or "").strip().upper()
        if verb not in {"GET", "HEAD"}:
            from .runtime_context import ensure_mutation_allowed

            ensure_mutation_allowed("http.write")
        if verb not in {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"}:
            raise ValueError("unsupported extension HTTP method")
        parsed = urlsplit(str(url or "").strip())
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError("extension HTTP URL must use credential-free HTTPS")
        if parsed.fragment:
            raise ValueError("extension HTTP URL must not include a fragment")
        host = parsed.hostname.casefold().rstrip(".")
        if not _host_allowed(host, manifest.outbound_hosts):
            raise PermissionError("HTTP host is not declared in the extension manifest")
        circuit_key = (self.extension_id, host)
        circuit = _CIRCUITS.setdefault(circuit_key, {"failures": 0.0, "open_until": 0.0})

        request_headers = _headers(headers)
        normalized_idempotency = _idempotency_key(idempotency_key)
        request_headers = {
            key: value
            for key, value in request_headers.items()
            if key.casefold() != "idempotency-key"
        }
        request_headers["Idempotency-Key"] = normalized_idempotency
        secret_name: str | None = None
        secret_header_name: str | None = None
        secret_prefix_value = _secret_prefix(secret_prefix)
        if secret_key is not None:
            secret_name = str(secret_key).strip().casefold()
            if secret_name not in manifest.secrets:
                raise PermissionError("HTTP secret is not declared in the extension manifest")
            secret_header_name = _secret_header(secret_header)
        if json_body is not None and text_body is not None:
            raise ValueError("extension HTTP request accepts one body kind")
        request_json = None
        request_data = None
        body_fingerprint = ""
        if json_body is not None:
            request_json, encoded = _json_object(json_body, "extension HTTP JSON body")
            if len(encoded) > MAX_HTTP_REQUEST_BYTES:
                raise ValueError("extension HTTP request body is too large")
            body_fingerprint = hashlib.sha256(encoded).hexdigest()
        elif text_body is not None:
            if not isinstance(text_body, str):
                raise TypeError("extension HTTP text body must be a string")
            encoded = text_body.encode("utf-8")
            if len(encoded) > MAX_HTTP_REQUEST_BYTES:
                raise ValueError("extension HTTP request body is too large")
            request_data = encoded
            body_fingerprint = hashlib.sha256(encoded).hexdigest()
        timeout = float(timeout_seconds)
        attempts = int(max_attempts)
        if not 0.1 <= timeout <= 60.0:
            raise ValueError("extension HTTP timeout is invalid")
        if not 1 <= attempts <= 5:
            raise ValueError("extension HTTP attempt limit is invalid")
        correlation = str(correlation_id or uuid.uuid4().hex)
        operation, claimed = begin_extension_core_operation(
            self.extension_id,
            capability="http.outbound",
            operation_type=f"http.{verb.casefold()}",
            idempotency_key=normalized_idempotency,
            correlation_id=correlation,
            retry_policy=policy,
            request={
                "method": verb,
                "scheme": parsed.scheme,
                "host": host,
                "port": parsed.port or 443,
                "path_sha256": hashlib.sha256(
                    (parsed.path + ("?" + parsed.query if parsed.query else "")).encode("utf-8")
                ).hexdigest(),
                "body_sha256": body_fingerprint,
                "has_secret": secret_key is not None,
                "headers_sha256": hashlib.sha256(
                    json.dumps(
                        sorted(request_headers.items()),
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ).encode("utf-8")
                ).hexdigest(),
                "secret_key": secret_name or "",
                "secret_header": secret_header_name or "",
                "secret_prefix_sha256": hashlib.sha256(
                    secret_prefix_value.encode("utf-8")
                ).hexdigest(),
            },
        )
        if not claimed:
            if operation["status"] in {"succeeded", "terminal_failed"}:
                return dict(operation["result"])
            if operation["status"] == "unknown":
                return unknown_operation_result(operation["operation_id"])
            return {
                "ok": False,
                "reason": "operation_in_progress",
                "operation_id": operation["operation_id"],
            }

        if circuit["open_until"] > time.monotonic():
            final_result = {
                "ok": False,
                "reason": "circuit_open",
                "retryable": True,
                "operation_id": operation["operation_id"],
            }
            settle_extension_core_operation(
                operation["operation_id"],
                claim_token=str(operation["claim_token"]),
                status="retryable_failed",
                result=final_result,
                error_classification="retryable",
                error_code="circuit_open",
            )
            return final_result

        try:
            addresses = await _resolve_public_addresses(host, parsed.port or 443)
            _check_rate(
                self.extension_id,
                host,
                _OUTBOUND_RATE,
                limit=60,
                window=60.0,
            )
            if secret_name is not None and secret_header_name is not None:
                secret = get_extension_secret(self.extension_id, secret_name)
                if secret is None:
                    raise RuntimeError("extension HTTP secret is not configured")
                request_headers[secret_header_name] = _credential_header_value(
                    secret_prefix_value,
                    secret,
                )
        except PermissionError:
            final_result = {
                "ok": False,
                "reason": "target_denied",
                "retryable": False,
                "operation_id": operation["operation_id"],
            }
        except RuntimeError as exc:
            rate_limited = "rate limit" in str(exc).casefold()
            final_result = {
                "ok": False,
                "reason": "rate_limited" if rate_limited else "configuration_error",
                "retryable": rate_limited,
                "operation_id": operation["operation_id"],
            }
        except (OSError, socket.gaierror):
            final_result = {
                "ok": False,
                "reason": "network_error",
                "retryable": True,
                "operation_id": operation["operation_id"],
            }
        else:
            final_result = None

        started = False
        if final_result is None:
            resolver = _StaticResolver(host, addresses)
            connector = aiohttp.TCPConnector(resolver=resolver, use_dns_cache=False)
            try:
                async with aiohttp.ClientSession(
                    connector=connector,
                    timeout=aiohttp.ClientTimeout(total=timeout),
                    trust_env=False,
                    auto_decompress=True,
                ) as session:
                    for attempt in range(1, attempts + 1):
                        try:
                            mark_extension_core_operation_started(
                                operation["operation_id"], claim_token=str(operation["claim_token"]),
                            )
                            started = True
                            async with session.request(
                                verb,
                                url,
                                headers=request_headers,
                                json=request_json,
                                data=request_data,
                                allow_redirects=False,
                            ) as response:
                                body = await read_limited_body(response.content, MAX_HTTP_RESPONSE_BYTES)
                                if len(body) > MAX_HTTP_RESPONSE_BYTES:
                                    raise ValueError("extension HTTP response is too large")
                                final_result = _http_result(
                                    response.status,
                                    response.headers,
                                    body,
                                    operation["operation_id"],
                                    attempt,
                                )
                                if response.status >= 500 and not may_repeat:
                                    final_result = unknown_operation_result(operation["operation_id"])
                                    break
                                retryable = response.status == 429 or (response.status >= 500 and may_repeat)
                                if retryable and attempt < attempts:
                                    await asyncio.sleep(min(2 ** (attempt - 1), 4))
                                    continue
                                break
                        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                            if not may_repeat and not isinstance(exc, aiohttp.ClientConnectorError):
                                final_result = unknown_operation_result(operation["operation_id"])
                                break
                            final_result = {
                                "ok": False,
                                "reason": "network_error" if isinstance(exc, aiohttp.ClientError) else "timeout",
                                "retryable": True,
                                "attempt": attempt,
                                "operation_id": operation["operation_id"],
                            }
                            if attempt < attempts:
                                await asyncio.sleep(min(2 ** (attempt - 1), 4))
                                continue
                            break
            except asyncio.CancelledError:
                if started:
                    result = unknown_operation_result(operation["operation_id"])
                    if may_repeat:
                        result = {**result, "reason": "interrupted", "retryable": True}
                    settle_extension_core_operation(
                        operation["operation_id"], claim_token=str(operation["claim_token"]),
                        status="retryable_failed" if may_repeat else "unknown", result=result,
                        error_classification="retryable" if may_repeat else "ambiguous",
                        error_code=result["reason"],
                    )
                raise
            except ValueError:
                final_result = unknown_operation_result(operation["operation_id"]) if started and not may_repeat else {
                    "ok": False,
                    "reason": "invalid_response",
                    "retryable": False,
                    "operation_id": operation["operation_id"],
                }
            except Exception as exc:
                logger.warning(
                    "Extension HTTP request failed safely: extension=%s host=%s error=%s",
                    self.extension_id,
                    host,
                    type(exc).__name__,
                )
                final_result = unknown_operation_result(operation["operation_id"]) if started and not may_repeat else {
                    "ok": False,
                    "reason": "network_error",
                    "retryable": True,
                    "operation_id": operation["operation_id"],
                }
            finally:
                await resolver.close()

        if final_result is None:
            final_result = {
                "ok": False,
                "reason": "network_error",
                "retryable": True,
                "operation_id": operation["operation_id"],
            }
        retryable_failure = not final_result.get("ok") and bool(final_result.get("retryable"))
        if retryable_failure:
            circuit["failures"] += 1
            if circuit["failures"] >= 3:
                circuit["open_until"] = time.monotonic() + 30.0
        else:
            circuit["failures"] = 0.0
            circuit["open_until"] = 0.0
        settle_extension_core_operation(
            operation["operation_id"],
            claim_token=str(operation["claim_token"]),
            status=(
                "succeeded"
                if final_result.get("ok")
                else "unknown"
                if final_result.get("reason") == "outcome_unknown"
                else "retryable_failed"
                if retryable_failure
                else "terminal_failed"
            ),
            result=final_result,
            error_classification=("ambiguous" if final_result.get("reason") == "outcome_unknown"
                                  else "retryable" if retryable_failure else None),
            error_code=None if final_result.get("ok") else str(final_result.get("reason")),
        )
        return final_result


class ExtensionHttpServer:
    """Shared aiohttp listener with readiness admission and extension routes."""

    def __init__(self, *, bot: Any = None, extension_routes: bool = True) -> None:
        self.bot = bot
        self.extension_routes = extension_routes
        self._runner: web.AppRunner | None = None
        self._site: web.BaseSite | None = None
        self._admitted = False
        self.host = ""
        self.port = 0
        self._routes = {}

    @property
    def running(self) -> bool:
        return self._runner is not None

    async def prepare(self, host: str, port: int, *, configure_application: Any = None,
                      client_max_size: int = MAX_HTTP_REQUEST_BYTES) -> None:
        if self.running:
            return
        bind_host = str(host or "").strip()
        bind_port = int(port)
        if not bind_host or not 1 <= bind_port <= 65535:
            raise ValueError("extension HTTP bind address is invalid")
        application = web.Application(client_max_size=client_max_size, middlewares=[self._admission])
        if self.extension_routes:
            self.install_routes(application)
        if configure_application is not None:
            configure_application(application)
        runner = web.AppRunner(application, access_log=None)
        try:
            await runner.setup()
            site = web.TCPSite(runner, bind_host, bind_port)
            await site.start()
        except BaseException:
            await runner.cleanup()
            raise
        self._runner = runner
        self._site = site
        self.host = bind_host
        self.port = bind_port

    def admit(self) -> None:
        """Open the prepared listener only after shared runtime acceptance."""
        if not self.running:
            raise RuntimeError("HTTP listener is not prepared")
        self._admitted = True

    @web.middleware
    async def _admission(self, request: web.Request, handler):
        if not self._admitted:
            return web.json_response(
                {"error": "startup_pending"}, status=503,
                headers={"Cache-Control": "no-store", "Retry-After": "1"},
            )
        return await handler(request)

    async def stop(self) -> None:
        self._admitted = False
        runner = self._runner
        self._runner = None
        self._site = None
        if runner is not None:
            await runner.cleanup()

    def install_routes(self, application: web.Application) -> None:
        """Mount standard route definitions before the listener is frozen."""
        application.middlewares.append(self._extension_request)
        application.on_response_prepare.append(self._response_headers)
        for registration in HTTP_ROUTERS.values():
            for route in registration.routes:
                kwargs = dict(route.kwargs)
                if kwargs.get("name"):
                    kwargs["name"] = f"{registration.extension_id}.{kwargs['name']}"
                definition = web.RouteDef(route.method, f"/extensions/{registration.extension_id}{route.path}", route.handler, kwargs)
                for installed in application.router.add_routes([definition]):
                    self._routes[installed] = registration

    async def _response_headers(self, request, response):
        if request.match_info.route in self._routes:
            response.headers.update({"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})
            policy = request.match_info.handler.__gimnast_http_access__
            if policy.access != "webhook" and request.app.get("gimnast_web") is not None:
                from web_api.auth import session_from_request
                session = session_from_request(request)
                response.headers["X-Gimnast-Account"] = str(session["user_id"]) if session else "anonymous"

    @web.middleware
    async def _extension_request(self, request, handler):
        registration = self._routes.get(request.match_info.route)
        if registration is None:
            return await handler(request)
        from bot.application.context import ExecutionContext
        from bot.application.api import BusinessError
        from database.operation_receipts import OperationConflict
        from web_api.body import limited_request
        from .runtime_context import extension_execution_context, extension_invocation

        policy = request.match_info.handler.__gimnast_http_access__
        correlation = "http:" + uuid.uuid4().hex
        try:
            _check_rate(registration.extension_id, registration.route_key + ":" + str(request.remote),
                        _WEBHOOK_RATE, limit=60, window=60)
        except RuntimeError:
            raise web.HTTPTooManyRequests() from None
        try:
            request = limited_request(request, policy)
            if len(request.query_string.encode()) > 8192:
                raise web.HTTPBadRequest()
            execution = ExecutionContext(None, "web", correlation, correlation)
            adapter = request.app.get("gimnast_web")
            if policy.access != "webhook":
                if adapter is not None:
                    execution = adapter.admit_http(request, policy.access, correlation)
                elif policy.access == "user" or request.method not in {"GET", "HEAD", "OPTIONS"}:
                    raise web.HTTPServiceUnavailable()
            request["gimnast_execution"] = execution
            surface = "presentation" if request.method in {"GET", "HEAD", "OPTIONS"} and policy.access != "webhook" else "business"
            with extension_execution_context(execution, bot=self.bot, surface=surface), extension_invocation(registration.extension_id):
                require_capability("http.routes", extension_id=registration.extension_id)
                if policy.access == "webhook":
                    return await asyncio.wait_for(self._webhook(registration, policy, request, handler), policy.timeout_seconds)
                if policy.streaming:
                    return await handler(request)
                return await asyncio.wait_for(handler(request), policy.timeout_seconds)
        except web.HTTPException:
            raise
        except BusinessError as error:
            return web.json_response({"error": error.code}, status={"forbidden": 403, "not_found": 404, "invalid_request": 400}.get(error.code, 409))
        except OperationConflict:
            return web.json_response({'error': 'conflict'}, status=409)
        except PermissionError:
            return web.json_response({"error": "forbidden"}, status=403)
        except asyncio.TimeoutError:
            return web.json_response({"error": "request_timeout"}, status=504)
        except Exception as error:
            logger.warning("Extension HTTP failed extension=%s router=%s class=%s", registration.extension_id, registration.route_key, type(error).__name__)
            return web.json_response({"error": "internal_error", "request_id": correlation}, status=500)

    async def _webhook(self, registration, policy, request, handler):
        from bot.application.context import ExecutionContext
        from .runtime_context import extension_execution_context
        body = await request.read()
        event_key = policy.verify(request)
        if inspect.isawaitable(event_key):
            event_key = await event_key
        if request.method in {"GET", "HEAD"}:
            # OAuth callbacks validate and consume provider state in their verifier.
            # Their credentials and redirect responses never enter the journal.
            if event_key is not None:
                raise ValueError("browser callback verifier must return None")
            return await handler(request)
        if not isinstance(event_key, str) or not event_key.strip() or len(event_key.encode()) > 512:
            raise web.HTTPBadRequest(text="verified event identity required")
        event_id = "event:" + hashlib.sha256(event_key.encode()).hexdigest()
        route_id = hashlib.sha256((request.method + ":" + request.match_info.route.resource.canonical).encode()).hexdigest()[:24]
        correlation = request["gimnast_execution"].correlation_id
        try:
            operation, claimed = begin_extension_core_operation(
                registration.extension_id, capability="http.routes",
                operation_type=f"webhook.{registration.route_key}.{route_id}", idempotency_key=event_id,
                correlation_id=correlation, retry_policy=policy.retry_policy,
                request={"method": request.method, "path": request.rel_url.raw_path,
                         "query_sha256": hashlib.sha256(request.rel_url.raw_query_string.encode()).hexdigest(),
                         "body_sha256": hashlib.sha256(body).hexdigest(), "content_type": request.content_type[:128]},
            )
        except ValueError:
            raise web.HTTPConflict(text="event identity conflict") from None
        if not claimed:
            if operation["status"] in {"succeeded", "terminal_failed"}:
                return _receipt_response(operation["result"])
            raise web.HTTPConflict(text="event in progress or outcome unknown")
        try:
            mark_extension_core_operation_started(operation["operation_id"], claim_token=str(operation["claim_token"]))
            execution = ExecutionContext(None, "web", event_id, correlation)
            request["gimnast_execution"] = execution
            with extension_execution_context(execution, bot=self.bot, surface="business"):
                try:
                    response = await handler(request)
                except web.HTTPException as error:
                    response = error
            receipt = _response_receipt(response)
            if response.status >= 500:
                raise RuntimeError("provider_handler_failed")
        except BaseException as error:
            if not isinstance(error, (Exception, asyncio.CancelledError)):
                raise
            unknown = policy.retry_policy == "manual"
            receipt = _response_receipt(web.json_response({"error": "outcome_unknown" if unknown else "callback_failed"}, status=409 if unknown else 503))
            settle_extension_core_operation(operation["operation_id"], claim_token=str(operation["claim_token"]),
                status="unknown" if unknown else "retryable_failed", result=receipt,
                error_classification="ambiguous" if unknown else "retryable", error_code="outcome_unknown" if unknown else "callback_failed")
            if isinstance(error, asyncio.CancelledError):
                raise
            logger.warning("Extension callback failed extension=%s router=%s class=%s", registration.extension_id, registration.route_key, type(error).__name__)
            return _receipt_response(receipt)
        settle_extension_core_operation(operation["operation_id"], claim_token=str(operation["claim_token"]), status="succeeded", result=receipt)
        return response



def extension_http_configuration() -> tuple[bool, str, int]:
    try:
        import config
    except ImportError:
        return False, "127.0.0.1", 8080
    enabled = bool(getattr(config, "EXTENSION_HTTP_ENABLED", False))
    host = str(getattr(config, "EXTENSION_HTTP_HOST", "127.0.0.1"))
    port = int(getattr(config, "EXTENSION_HTTP_PORT", 8080))
    return enabled, host, port


async def prepare_extension_http_server(bot: Any) -> ExtensionHttpServer | None:
    enabled, host, port = extension_http_configuration()
    if not enabled:
        return None
    server = ExtensionHttpServer(bot=bot)
    await server.prepare(host, port)
    return server


async def _resolve_public_addresses(host: str, port: int) -> tuple[str, ...]:
    try:
        literal = ipaddress.ip_address(host)
        addresses = (str(literal),)
    except ValueError:
        loop = asyncio.get_running_loop()
        records = await loop.getaddrinfo(
            host,
            port,
            family=socket.AF_UNSPEC,
            type=socket.SOCK_STREAM,
            proto=socket.IPPROTO_TCP,
        )
        addresses = tuple(sorted({str(record[4][0]) for record in records}))
    if not addresses:
        raise ValueError("extension HTTP host could not be resolved")
    for address in addresses:
        ip = ipaddress.ip_address(address)
        if not ip.is_global:
            raise PermissionError("extension HTTP target resolves to a non-public address")
    return addresses


def _host_allowed(host: str, declared: tuple[str, ...]) -> bool:
    for pattern in declared:
        if pattern.startswith("*."):
            suffix = pattern[1:]
            if host.endswith(suffix) and host != suffix[1:]:
                return True
        elif host == pattern:
            return True
    return False


def _check_rate(
    extension_id: str,
    target: str,
    registry: Mapping[Any, deque[float]],
    *,
    limit: int,
    window: float,
) -> None:
    key = (extension_id, target) if registry is _OUTBOUND_RATE else (extension_id, target, "in")
    values = registry[key]  # type: ignore[index]
    now = time.monotonic()
    while values and values[0] <= now - window:
        values.popleft()
    if len(values) >= limit:
        raise RuntimeError("extension HTTP rate limit exceeded")
    values.append(now)


def _headers(value: Mapping[str, str] | None) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, Mapping) or len(value) > 32:
        raise TypeError("extension HTTP headers must be a bounded object")
    result: dict[str, str] = {}
    for key, raw in value.items():
        name = str(key).strip()
        lowered = name.casefold()
        if lowered in {"authorization", "cookie", "proxy-authorization", "host"}:
            raise PermissionError("sensitive HTTP headers require the secret API")
        header_value = str(raw)
        if not name or any(character in name for character in "\r\n:"):
            raise ValueError("extension HTTP header name is invalid")
        if len(header_value) > 4096 or any(character in header_value for character in "\r\n"):
            raise ValueError("extension HTTP header value is invalid")
        result[name] = header_value
    return result


def _secret_header(value: str) -> str:
    name = str(value or "").strip()
    lowered = name.casefold()
    if lowered != "authorization" and not lowered.startswith("x-"):
        raise ValueError("extension secret header must be Authorization or X-*")
    if any(character in name for character in "\r\n:"):
        raise ValueError("extension secret header is invalid")
    return name


def _secret_prefix(value: object) -> str:
    prefix = str(value)
    if len(prefix) > 32 or any(ord(character) < 32 for character in prefix):
        raise ValueError("extension secret prefix is invalid")
    return prefix


def _credential_header_value(prefix: str, secret: str) -> str:
    value = prefix + secret
    if len(value.encode("utf-8")) > 8192 or any(
        character in value for character in "\r\n"
    ):
        raise RuntimeError("extension HTTP secret is invalid for a header")
    return value


def _json_object(value: Mapping[str, Any], field: str) -> tuple[dict[str, Any], bytes]:
    if not isinstance(value, Mapping):
        raise TypeError(f"{field} must be an object")
    try:
        encoded = json.dumps(
            dict(value),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be JSON-compatible") from exc
    return json.loads(encoded), encoded


def _http_result(
    status: int,
    headers: Mapping[str, str],
    body: bytes,
    operation_id: str,
    attempt: int,
) -> dict[str, Any]:
    content_type = str(headers.get("Content-Type") or "").casefold()
    parsed: Any = None
    text = ""
    if "json" in content_type and body:
        try:
            parsed = json.loads(body.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError):
            text = body.decode("utf-8", errors="replace")
    elif body:
        text = body.decode("utf-8", errors="replace")
    retryable = status == 429 or status >= 500
    return {
        "ok": 200 <= status < 300,
        "reason": "" if 200 <= status < 300 else "http_error",
        "retryable": retryable,
        "status": int(status),
        "headers": {
            key.casefold(): str(value)[:2048]
            for key, value in headers.items()
            if key.casefold() in _SAFE_RESPONSE_HEADERS
        },
        "json": parsed,
        "text": text,
        "attempt": attempt,
        "operation_id": operation_id,
    }


def _idempotency_key(value: object) -> str:
    normalized = str(value or "").strip()
    if not _IDEMPOTENCY_RE.fullmatch(normalized):
        raise ValueError("extension HTTP idempotency key is invalid")
    return normalized


def _response_receipt(response: web.Response) -> dict:
    if not isinstance(response, web.Response) or response.prepared or not isinstance(response.body, (bytes, type(None))):
        raise TypeError("durable callbacks require an unprepared buffered aiohttp Response")
    body = response.body or b""
    if len(body) > MAX_HTTP_RESPONSE_BYTES or len(response.headers) > 32:
        raise ValueError("callback response exceeds receipt bounds")
    headers = list(response.headers.items())
    if any(key.lower() in {"set-cookie", "authorization", "proxy-authenticate"} for key, _ in headers) or response.cookies:
        raise ValueError("callback receipts cannot retain credentials")
    if any(len(value.encode()) > 4096 or "\r" in key + value or "\n" in key + value for key, value in headers):
        raise ValueError("callback response headers exceed receipt bounds")
    if not 200 <= response.status <= 599:
        raise ValueError("callback response must be final")
    receipt = {"status": response.status, "headers": headers, "body_base64": base64.b64encode(body).decode("ascii")}
    # Base64 and header metadata must fit the existing 1.5 MB persistence bound.
    if len(json.dumps(receipt, ensure_ascii=False, separators=(",", ":")).encode()) > 1_450_000:
        raise ValueError("callback response exceeds receipt bounds")
    return receipt


def _receipt_response(receipt: Mapping[str, Any]) -> web.Response:
    return web.Response(status=receipt["status"], headers=receipt["headers"], body=base64.b64decode(receipt["body_base64"]))


__all__ = [
    "ControlledExtensionHttp",
    "ExtensionHttpServer",
    "extension_http_configuration",
    "prepare_extension_http_server",
]
