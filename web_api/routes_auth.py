"""Typed credential routes; trusted sessions and provider callbacks remain Core-owned."""
import ipaddress

from aiohttp import web
from aiohttp_pydantic.oas.typing import r200

from bot.application.auth_contracts import (
    AuthSettings, RegisterCredentials, LoginCredentials, ChangeCredentials, ResetPassword,
    AuthenticationResult, AuthenticationDone, CredentialProfile, VerificationRequest,
    ChallengeId, VerificationCode, VerificationSnapshot,
    VerificationConfiguration, VerificationConfigurationState,
    LinkToken, TelegramLinkStarted, TelegramLinkSnapshot, TelegramLinkFinish,
)
from .protocol import http_access
from .routes_common import routes, typed, response, api, EmptyInput


def client_ip(request):
    # The transport gate has already established the configured proxy. It must
    # overwrite X-Forwarded-For; never use an unbounded user-supplied bucket key.
    value = request.headers.get('X-Forwarded-For', request.remote or '')
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        return request.remote or 'unknown'


def current_session(request):
    from .auth import session_from_request
    return session_from_request(request)


def previous_token(request):
    from .auth import COOKIE, digest
    value = request.cookies.get(COOKIE)
    return digest(value) if value and len(value) <= 128 else None


def session_response(result):
    from .auth import COOKIE, SESSION_SECONDS
    reply = response(AuthenticationResult(account_id=result.account_id, csrf_token=result.csrf_token))
    reply.set_cookie(COOKIE, result.token, max_age=SESSION_SECONDS, secure=True, httponly=True,
                     samesite='None' if result.auth_kind == 'mini_app' else 'Lax', path='/')
    return reply


@routes.get('/api/v1/auth/settings', name='auth.settings')
@typed
@http_access('public')
async def auth_settings(request) -> r200[AuthSettings]:
    """Read phone verification availability, without credentials or effects.

    Tags: authentication
    """
    from bot.application.phone_settings import public_auth_settings
    login = request.app['gimnast_web'].login
    return response(AuthSettings(**public_auth_settings(), telegram_login_available=bool(login.client_id and login.client_secret)))


@routes.post('/api/v1/auth/register', name='auth.register')
@typed
@http_access('public')
async def register(request, body: RegisterCredentials) -> r200[AuthenticationResult]:
    """Create an account without Telegram and issue an ordinary browser session.

    Tags: authentication
    """
    from bot.application.authentication import register
    return session_response(await register(**body.model_dump(), ip=client_ip(request), previous_token_hash=previous_token(request)))


@routes.post('/api/v1/auth/login', name='auth.login')
@typed
@http_access('public')
async def login(request, body: LoginCredentials) -> r200[AuthenticationResult]:
    """Authenticate phone and password; Mini App editor admission is separate.

    Tags: authentication
    """
    from bot.application.authentication import login
    return session_response(await login(**body.model_dump(), ip=client_ip(request), previous_token_hash=previous_token(request)))


@routes.get('/api/v1/account/credentials', name='auth.credentials')
@typed
@http_access('user')
async def credentials(request) -> r200[CredentialProfile]:
    """Read only the current account's credential availability.

    Tags: account
    """
    return response(api(request).credential_profile())


@routes.put('/api/v1/account/credentials', name='auth.credentials.change')
@typed
@http_access('user')
async def change_credentials(request, body: ChangeCredentials) -> r200[AuthenticationResult]:
    """Change credentials after reauthentication and revoke older sessions.

    Tags: authentication
    """
    from bot.application.authentication import set_credentials
    return session_response(await set_credentials(**body.model_dump(), session=current_session(request), ip=client_ip(request)))


@routes.post('/api/v1/auth/password/reset', name='auth.password.reset')
@typed
@http_access('public')
async def reset_password(request, body: ResetPassword) -> r200[AuthenticationDone]:
    """Consume a phone proof, change the password and revoke every old session.

    Tags: authentication
    """
    from bot.application.authentication import reset_password
    await reset_password(**body.model_dump(), ip=client_ip(request))
    return response(AuthenticationDone())


@routes.post('/api/v1/auth/verification', name='auth.verification.start')
@typed
@http_access('public')
async def request_verification(request, body: VerificationRequest) -> r200[VerificationSnapshot]:
    """Request one bounded phone challenge; unknown delivery is never resent automatically.

    Tags: authentication
    """
    from bot.application.phone_verification import request_verification
    adapter = request.app['gimnast_web']
    result = await request_verification(**body.model_dump(), ip=client_ip(request), session=current_session(request),
                                        public_origin=adapter.settings.origin)
    return response(VerificationSnapshot(**result))


@routes.get('/api/v1/auth/verification/{challenge_id}', name='auth.verification.read')
@typed
@http_access('public')
async def verification_status(request, challenge_id: ChallengeId, /) -> r200[VerificationSnapshot]:
    """Read a challenge without polling a provider or modifying its state.

    Tags: authentication
    """
    from bot.application.phone_verification import verification_status
    return response(VerificationSnapshot(**verification_status(challenge_id=challenge_id, session=current_session(request))))


@routes.post('/api/v1/auth/verification/{challenge_id}/check', name='auth.verification.check')
@typed
@http_access('public')
async def check_verification(request, challenge_id: ChallengeId, /, body: EmptyInput) -> r200[VerificationSnapshot]:
    """Refresh Mobile ID state through an authenticated provider status request.

    Tags: authentication
    """
    from bot.application.phone_verification import check_verification
    return response(VerificationSnapshot(**await check_verification(challenge_id=challenge_id,
        ip=client_ip(request), session=current_session(request))))


@routes.post('/api/v1/auth/verification/{challenge_id}/verify', name='auth.verification.verify')
@typed
@http_access('public')
async def verify_verification(request, challenge_id: ChallengeId, /, body: VerificationCode) -> r200[VerificationSnapshot]:
    """Verify a code or operator-confirmed Mobile ID and return one short-lived proof.

    Tags: authentication
    """
    from bot.application.phone_verification import verify_verification
    return response(VerificationSnapshot(**await verify_verification(challenge_id=challenge_id, **body.model_dump(),
        ip=client_ip(request), session=current_session(request))))


@routes.get('/api/v1/admin/auth/verification', name='auth.verification.configuration')
@typed
@http_access('user')
async def verification_configuration(request) -> r200[VerificationConfigurationState]:
    """Read masked provider configuration with current system-management authority.

    Tags: account
    """
    return response(api(request).phone_verification_configuration())


@routes.put('/api/v1/admin/auth/verification', name='auth.verification.configure')
@typed
@http_access('user')
async def configure_verification(request, body: VerificationConfiguration) -> r200[VerificationConfigurationState]:
    """Configure one explicit method; failures never disable required verification.

    Tags: account
    """
    return response(api(request).configure_phone_verification(**body.model_dump()))


def bot_identity(request):
    adapter = request.app['gimnast_web']
    return int(adapter.bot_token.partition(':')[0]), getattr(getattr(adapter.presentation, 'bot', None), 'my_username', '')


@routes.post('/api/v1/account/telegram-links', name='account.telegram_link.start')
@typed
@http_access('user')
async def start_telegram_link(request, body: EmptyInput) -> r200[TelegramLinkStarted]:
    """Begin explicit linking in this browser; the bot must confirm independently.

    Tags: account
    """
    from bot.application.account_links import start_link
    bot_id, username = bot_identity(request)
    return response(TelegramLinkStarted(**start_link(current_session(request), bot_id=bot_id, bot_username=username)))


@routes.get('/api/v1/account/telegram-links/{token}', name='account.telegram_link.read')
@typed
@http_access('user')
async def telegram_link_status(request, token: LinkToken, /) -> r200[TelegramLinkSnapshot]:
    """Read both-party status without confirming or creating any identity.

    Tags: account
    """
    from bot.application.account_links import link_status
    return response(TelegramLinkSnapshot(**link_status(current_session(request), token, bot_id=bot_identity(request)[0])))


@routes.post('/api/v1/account/telegram-links/{token}/confirm', name='account.telegram_link.finish')
@typed
@http_access('user')
async def confirm_telegram_link(request, token: LinkToken, /, body: TelegramLinkFinish) -> r200[AuthenticationResult]:
    """Confirm the displayed Telegram identity and atomically retain both accounts' data.

    Tags: account
    """
    from bot.application.account_links import finish_link
    return session_response(finish_link(current_session(request), token, bot_id=bot_identity(request)[0], **body.model_dump()))

