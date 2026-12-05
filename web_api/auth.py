"""Verified Telegram identities and server-owned, revocable browser sessions."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qsl, urlencode

import aiohttp
import jwt
from aiohttp import web

from bot.application.context import ExecutionContext
from bot.services.authorization import actor_has_permission
from bot.services.locale import resolve_locale_context
from database.requests import (
    consume_web_login_attempt, create_web_login_attempt, create_web_session,
    delete_web_session, get_or_create_user, get_user_by_id, get_web_session,
)
from .settings import WebSettings

COOKIE = "__Host-gimnast-session"
LOGIN_COOKIE = "__Host-gimnast-login"
SESSION_SECONDS = 8 * 3600
AUTH_MAX_AGE = 300
AUTH_FUTURE_SKEW = 30
OIDC_ISSUER = "https://oauth.telegram.org"


def digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class VerifiedTelegramIdentity:
    telegram_id: int
    auth_kind: str
    proof_hash: str
    username: str | None = None
    first_name: str | None = None
    last_name: str | None = None


def _identity(user: dict, kind: str, proof: str) -> VerifiedTelegramIdentity:
    identifier = user.get("id")
    if type(identifier) is not int or not 0 < identifier < 2**53:
        raise PermissionError("invalid Telegram identity")
    def bounded(key: str) -> str | None:
        value = user.get(key)
        return value[:256] if isinstance(value, str) else None
    return VerifiedTelegramIdentity(identifier, kind, proof, bounded("username"), bounded("first_name"), bounded("last_name"))


def verify_init_data(raw: str, bot_token: str, *, now: int | None = None, session_proof: str | None = None) -> VerifiedTelegramIdentity:
    if not isinstance(raw, str) or not raw or len(raw.encode()) > 16384 or not bot_token:
        raise PermissionError("invalid Mini App proof")
    try:
        pairs = parse_qsl(raw, keep_blank_values=True, strict_parsing=True, max_num_fields=32)
        values = dict(pairs)
        if len(values) != len(pairs):
            raise ValueError("duplicate initData field")
        signature = values.pop("hash")
        check = "\n".join(f"{key}={value}" for key, value in sorted(values.items()))
        secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
        expected = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(signature, expected):
            raise ValueError("invalid signature")
        clock = int(time.time()) if now is None else now
        auth_date = int(values["auth_date"])
        # A reload may reuse the proof of its still-valid server session. This
        # cannot open or extend a session, or authenticate a different proof.
        if auth_date > clock + AUTH_FUTURE_SKEW or clock - auth_date > AUTH_MAX_AGE and digest(expected) != session_proof:
            raise ValueError("expired initData")
        user = json.loads(values["user"])
        if not isinstance(user, dict) or user.get("is_bot"):
            raise ValueError("invalid user")
        return _identity(user, "mini_app", digest(expected))
    except (ValueError, KeyError, TypeError, UnicodeError):
        raise PermissionError("invalid or expired Mini App proof") from None


def session_from_request(request: web.Request) -> dict[str, Any] | None:
    token = request.cookies.get(COOKIE, "")
    if not token or len(token) > 128:
        return None
    return get_web_session(digest(token), now=int(time.time()))


def session_execution(session: dict[str, Any] | None, request_id: str) -> ExecutionContext:
    actor = int(session["user_id"]) if session else None
    locale = resolve_locale_context(actor_id=actor)
    return ExecutionContext(actor, "web", request_id, request_id, locale.locale, locale.timezone)


def require_session(request: web.Request, *, editor: bool = False) -> dict[str, Any]:
    session = session_from_request(request)
    if session is None:
        raise web.HTTPUnauthorized()
    if editor:
        account = get_user_by_id(session["user_id"])
        if (session["auth_kind"] != "mini_app" or not account or account["is_banned"]
                or not actor_has_permission(session["user_id"], "core.admin.access")):
            raise web.HTTPForbidden()
    return session


def check_csrf(request: web.Request, session: dict[str, Any], settings: WebSettings) -> None:
    if request.headers.get("Origin") != settings.origin:
        raise web.HTTPForbidden(reason="origin rejected")
    if not hmac.compare_digest(request.headers.get("X-Gimnast-CSRF", ""), session["csrf_token"]):
        raise web.HTTPForbidden(reason="CSRF rejected")


def establish_session(request: web.Request, identity: VerifiedTelegramIdentity) -> web.Response:
    previous = session_from_request(request)
    if previous and previous["proof_hash"] == identity.proof_hash:
        return web.json_response({"authenticated": True, "csrf_token": previous["csrf_token"]})
    account, _ = get_or_create_user(identity.telegram_id, username=identity.username,
                                     first_name=identity.first_name, last_name=identity.last_name)
    token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    now = int(time.time())
    create_web_session(token_hash=digest(token), user_id=account["id"], telegram_id=identity.telegram_id,
                       auth_kind=identity.auth_kind, csrf_token=csrf, proof_hash=identity.proof_hash,
                       now=now, expires_at=now + SESSION_SECONDS,
                       # Proof validation includes its last integer second; pruning does not.
                       proof_expires_at=now + AUTH_MAX_AGE + AUTH_FUTURE_SKEW + 1,
                       previous_token_hash=digest(request.cookies[COOKIE]) if COOKIE in request.cookies else None)
    response = web.json_response({"authenticated": True, "csrf_token": csrf})
    response.set_cookie(COOKIE, token, max_age=SESSION_SECONDS, secure=True, httponly=True, samesite="None", path="/")
    return response


class TelegramLogin:
    """OIDC Authorization Code + PKCE; no client-supplied tokens or principals."""

    def __init__(self, settings: WebSettings, client_id: str, client_secret: str):
        self.settings, self.client_id, self.client_secret = settings, client_id, client_secret
        self._keys: dict[str, Any] = {}
        self._keys_until = 0.0

    def begin(self, request: web.Request) -> web.Response:
        if not self.client_id or not self.client_secret:
            raise web.HTTPServiceUnavailable(reason="Telegram Login is not configured")
        state, browser, nonce, verifier = (secrets.token_urlsafe(32) for _ in range(4))
        now = int(time.time())
        create_web_login_attempt(state_hash=digest(state), browser_hash=digest(browser), nonce=nonce,
                                 verifier=verifier, now=now, expires_at=now + AUTH_MAX_AGE)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        authorization_url = OIDC_ISSUER + "/auth?" + urlencode({
            "client_id": self.client_id, "redirect_uri": self.settings.callback_url,
            "response_type": "code", "scope": "openid profile", "state": state,
            "nonce": nonce, "code_challenge": challenge, "code_challenge_method": "S256",
        })
        response = web.Response(status=302, headers={"Location": authorization_url})
        response.set_cookie(LOGIN_COOKIE, browser, secure=True, httponly=True, samesite="Lax", path="/", max_age=AUTH_MAX_AGE)
        return response

    async def _json(self, session: aiohttp.ClientSession, method: str, url: str, **kwargs) -> dict:
        async with session.request(method, url, allow_redirects=False, **kwargs) as response:
            if response.status != 200:
                raise PermissionError("Telegram authentication endpoint rejected the request")
            body = bytearray()
            async for part in response.content.iter_chunked(8192):
                body.extend(part)
                if len(body) > 65536:
                    raise PermissionError("oversized authentication response")
            data = json.loads(body)
            if not isinstance(data, dict):
                raise PermissionError("invalid authentication response")
            return data

    async def verify_token(self, token: str, nonce: str, session: aiohttp.ClientSession) -> VerifiedTelegramIdentity:
        try:
            if not isinstance(token, str) or len(token) > 16384:
                raise ValueError("invalid ID token")
            header = jwt.get_unverified_header(token)
            if header.get("alg") != "RS256" or not isinstance(header.get("kid"), str):
                raise ValueError("unsupported ID token algorithm")
            kid = header["kid"]
            if time.monotonic() >= self._keys_until or kid not in self._keys:
                data = await self._json(session, "GET", OIDC_ISSUER + "/.well-known/jwks.json")
                keys = data.get("keys")
                if not isinstance(keys, list) or len(keys) > 32:
                    raise ValueError("invalid JWKS")
                self._keys = {key["kid"]: key for key in keys if isinstance(key, dict) and key.get("kty") == "RSA"
                              and key.get("use", "sig") == "sig" and key.get("alg", "RS256") == "RS256" and isinstance(key.get("kid"), str)}
                self._keys_until = time.monotonic() + 300
            key = jwt.PyJWK.from_dict(self._keys[kid], algorithm="RS256").key
            claims = jwt.decode(token, key, algorithms=["RS256"], issuer=OIDC_ISSUER, audience=self.client_id,
                                leeway=30, options={"require": ["iss", "aud", "iat", "exp", "sub", "nonce", "id"]})
            if not isinstance(claims["nonce"], str) or not hmac.compare_digest(claims["nonce"], nonce):
                raise ValueError("nonce mismatch")
            if int(time.time()) - claims["iat"] > AUTH_MAX_AGE:
                raise ValueError("stale ID token")
            # Telegram can encode its signed profile ID as a decimal string.
            profile_id = claims["id"]
            if isinstance(profile_id, str):
                if re.fullmatch(r"[1-9][0-9]{0,15}", profile_id) is None:
                    raise ValueError("invalid Telegram profile ID")
                profile_id = int(profile_id)
            return _identity({"id": profile_id, "username": claims.get("preferred_username"),
                              "first_name": claims.get("given_name", claims.get("name")),
                              "last_name": claims.get("family_name")}, "oidc", digest(token))
        except (jwt.InvalidTokenError, jwt.PyJWKError, ValueError, KeyError, TypeError):
            raise PermissionError("invalid Telegram ID token") from None

    async def callback(self, request: web.Request) -> web.Response:
        state, code = request.query.get("state", ""), request.query.get("code", "")
        browser = request.cookies.get(LOGIN_COOKIE, "")
        if not state or not code or not browser or len(state) > 128 or len(code) > 4096:
            raise web.HTTPUnauthorized()
        attempt = consume_web_login_attempt(digest(state), digest(browser), now=int(time.time()))
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
            tokens = await self._json(session, "POST", OIDC_ISSUER + "/token",
                auth=aiohttp.BasicAuth(self.client_id, self.client_secret), data={
                    "grant_type": "authorization_code", "code": code, "redirect_uri": self.settings.callback_url,
                    "client_id": self.client_id, "code_verifier": attempt["verifier"],
                })
            identity = await self.verify_token(tokens.get("id_token"), attempt["nonce"], session)
        response = establish_session(request, identity)
        response.set_status(303)
        response.headers["Location"] = "/"
        response.del_cookie(LOGIN_COOKIE, path="/", secure=True, httponly=True, samesite="Lax")
        return response
