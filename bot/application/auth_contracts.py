"""Public authentication models; private credentials never appear in projections."""
from typing import Annotated, Literal
from pydantic import Field
from .contracts import PublicModel

Phone = Annotated[str, Field(min_length=3, max_length=64)]
Password = Annotated[str, Field(min_length=8, max_length=128, repr=False)]
Proof = Annotated[str, Field(min_length=32, max_length=128)]
ChallengeId = Annotated[str, Field(min_length=1, max_length=64, pattern=r'^[A-Za-z0-9_-]+$')]
VerificationMethod = Literal['ucaller', 'smsaero_mobile', 'smsaero_sms']


class AuthSettings(PublicModel):
    phone_format: Literal['E.164'] = 'E.164'
    verification_available: bool
    verification_required: bool
    verification_method: VerificationMethod | None
    password_recovery_available: bool
    unverified_phone_warning_required: bool
    telegram_login_available: bool = False


class RegisterCredentials(PublicModel):
    phone: Phone
    password: Password
    proof: Proof | None = Field(default=None, repr=False)


class LoginCredentials(PublicModel):
    phone: Phone
    password: Annotated[str, Field(min_length=1, max_length=128, repr=False)]


class ChangeCredentials(RegisterCredentials):
    current_password: Annotated[str, Field(max_length=128)] | None = Field(default=None, repr=False)


class ResetPassword(PublicModel):
    phone: Phone
    password: Password
    proof: Proof = Field(repr=False)


class AuthenticationResult(PublicModel):
    authenticated: Literal[True] = True
    account_id: int
    csrf_token: str


class AuthenticationDone(PublicModel):
    completed: Literal[True] = True


class CredentialProfile(PublicModel):
    has_password: bool
    phone: str | None
    phone_verified: bool
    telegram_linked: bool


class VerificationRequest(PublicModel):
    phone: Phone
    purpose: Literal['register', 'reset', 'credentials']


class VerificationCode(PublicModel):
    code: Annotated[str, Field(min_length=1, max_length=32)] | None = Field(default=None, repr=False)


class VerificationSnapshot(PublicModel):
    challenge_id: ChallengeId
    method: VerificationMethod
    state: Literal['expired', 'verified', 'failed', 'code_required', 'unknown', 'waiting', 'confirmed']
    send_state: Literal['sent', 'failed', 'unknown']
    expires_at: int
    resend_at: int
    code_length: int | None
    proof: str | None = Field(default=None, repr=False)


class VerificationConfiguration(PublicModel):
    enabled: bool
    method: VerificationMethod
    fields: dict[str, Annotated[str, Field(max_length=512)]] = Field(default_factory=dict, repr=False)


class VerificationConfigurationState(PublicModel):
    enabled: bool
    method: VerificationMethod | None
    configured: bool
    available: bool
    fields: dict[str, bool]


LinkToken = Annotated[str, Field(min_length=32, max_length=32, pattern=r'^[A-Za-z0-9_-]{32}$')]


class TelegramLinkStarted(PublicModel):
    token: LinkToken = Field(repr=False)
    telegram_url: str
    expires_at: int


class TelegramLinkSnapshot(PublicModel):
    account_id: int
    target_account_id: int
    phone: str | None
    merge: bool
    replaces_credentials: bool
    expires_at: int
    state: Literal['pending', 'confirmed']
    telegram_id: int | None
    username: str | None
    first_name: str | None
    last_name: str | None


class TelegramLinkFinish(PublicModel):
    telegram_id: Annotated[int, Field(gt=0, strict=True)]
    target_account_id: Annotated[int, Field(gt=0, strict=True)]

