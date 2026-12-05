"""Public data models; importing this module performs no application I/O."""
from typing import Annotated, Literal
from pydantic import Field
from bot.application.contracts import PublicModel, AccountSnapshot, Identifier, RequestKey, Page, Pagination, FileSnapshot

class AccessSnapshot(PublicModel):
    grant_id: str
    user_id: int
    scope_key: str
    state: str
    starts_at: str
    expires_at: str | None
    remaining_uses: int | None
    is_effective: bool
    source_order_id: int | None


class QuotaSnapshot(PublicModel):
    quota_id: str
    user_id: int
    feature_key: str
    resource_type: str
    resource_key: str
    quota_limit: int
    used: int
    remaining: int
    period: str
    reset_at: str | None
    expires_at: str | None
    state: str


class QuotaOperation(PublicModel):
    operation_id: str
    operation_type: str
    amount: int
    used_before: int
    used_after: int
    created_at: str


class QuotaResult(PublicModel):
    quota: QuotaSnapshot
    operation: QuotaOperation
    changed: bool


class ConsumeQuota(PublicModel):
    feature_key: RequestKey
    resource_type: Literal['user', 'telegram_resource', 'bounded'] = 'user'
    resource_key: str = ''
    amount: Identifier = 1
    idempotency_key: RequestKey


class ConsumeAccess(PublicModel):
    scope_key: RequestKey
    amount: Identifier = 1
    idempotency_key: RequestKey


class GrantAccess(PublicModel):
    recipient_id: Identifier
    scope_key: RequestKey
    idempotency_key: RequestKey
    duration_seconds: Identifier | None = None
    remaining_uses: Identifier | None = None


class ProvisionQuota(PublicModel):
    recipient_id: Identifier
    feature_key: RequestKey
    limit: Identifier
    period: Literal['lifetime', 'day', 'month', 'term'] = 'lifetime'
    idempotency_key: RequestKey
    resource_type: Literal['user', 'telegram_resource', 'bounded'] = 'user'
    resource_key: str = ''
    duration_seconds: Identifier | None = None


class IdempotentAction(PublicModel):
    idempotency_key: RequestKey


