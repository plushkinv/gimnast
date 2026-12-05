"""Closed marketing contracts, independent of providers and runtime state."""
from typing import Annotated, Literal
from pydantic import Field, JsonValue
from bot.application.contracts import PublicModel, Identifier, RequestKey, PromoCode, Version

Percent = Annotated[int, Field(ge=0, le=100)]
Lifetime = Annotated[int, Field(ge=60, le=315360000)]
Scope = Literal['global', 'group', 'product', 'offer']


class PromoInput(PublicModel):
    code: PromoCode
    discount_percent: Percent
    scope_type: Scope = 'global'
    scope_id: Identifier | None = None
    starts_at: str | None = None
    expires_at: str | None = None
    global_limit: Annotated[int, Field(ge=1, le=10000000)] | None = None
    is_active: bool = True


class PromoUpdate(PublicModel):
    expected_version: Version
    discount_percent: Percent
    scope_type: Scope = 'global'
    scope_id: Identifier | None = None
    starts_at: str | None = None
    expires_at: str | None = None
    global_limit: Annotated[int, Field(ge=1, le=10000000)] | None = None
    is_active: bool = True
    is_archived: bool = False


class PromoSnapshot(PromoInput):
    id: int
    version: int
    is_archived: bool


class CouponInput(PublicModel):
    recipient_user_id: Identifier
    idempotency_key: RequestKey
    discount_percent: Percent
    lifetime_seconds: Lifetime
    scope_type: Scope = 'global'
    scope_id: Identifier | None = None


class CouponSnapshot(PublicModel):
    delivery_id: str
    recipient_user_id: int | None
    code: str
    source_type: str
    discount_percent: int
    status: str
    created_at: str
    expires_at: str | None


class CouponBatchInput(PublicModel):
    recipient_user_ids: Annotated[list[Identifier], Field(min_length=1, max_length=1000)]
    idempotency_key: RequestKey
    discount_percent: Percent
    lifetime_seconds: Lifetime
    scope_type: Scope = 'global'
    scope_id: Identifier | None = None


class ReferralCode(PublicModel):
    referral_code: RequestKey


class RewardTotal(PublicModel):
    status: str
    currency: str
    count: int
    amount_minor: int


class ReferralOverview(PublicModel):
    referral_code: str
    direct_referrals: int
    rewards: tuple[RewardTotal, ...]


class ReferralReward(PublicModel):
    id: int
    level: int
    reward_type: str
    reward_amount_minor: int
    currency: str
    status: str
    created_at: str
    applied_at: str | None


class ReferralLevel(PublicModel):
    level: Annotated[int, Field(ge=1, le=3)]
    is_enabled: bool
    reward_type: Literal['balance_percent', 'balance_fixed', 'coupon', 'access_duration', 'access_uses', 'extension']
    coefficient_bps: Annotated[int, Field(ge=0, le=10000)] = 0
    fixed_amount_minor: Annotated[int, Field(ge=1, le=10**15)] | None = None
    coupon_discount_percent: Percent | None = None
    coupon_lifetime_seconds: Lifetime | None = None
    access_scope_key: RequestKey | None = None
    access_duration_seconds: Lifetime | None = None
    access_uses: Annotated[int, Field(ge=1, le=10**9)] | None = None
    extension_policy_key: RequestKey | None = None
    notify_recipient: bool = False
    configuration: dict[str, JsonValue] = Field(default_factory=dict)


class ReferralProgram(PublicModel):
    enabled: bool
    levels: Annotated[list[ReferralLevel], Field(min_length=3, max_length=3)]


class AutomaticCoupons(PublicModel):
    enabled: bool
    discount_percent: Percent
    lifetime_seconds: Lifetime


class LapsedCampaign(PublicModel):
    contract_version: Literal[1] = 1
    enabled: bool
    campaign_key: RequestKey
    scope_key: RequestKey = '*'
    group_id: Identifier | None = None
    delay_seconds: Annotated[int, Field(ge=0, le=315360000)] = 86400
    discount_percent: Percent = 10
    coupon_lifetime_seconds: Lifetime = 604800


class StatusCount(PublicModel):
    status: str
    count: int


class CampaignStats(PublicModel):
    campaign: LapsedCampaign
    deliveries: tuple[StatusCount, ...]
    occurrences: tuple[StatusCount, ...]
    pending: int


class SimpleAudienceFilter(PublicModel):
    type: Literal['all_available', 'has_positive_paid_order', 'never_positive_paid_order', 'completed_order',
                  'unfinished_order', 'fulfillment_failure', 'received_free_order']


class AccessAudienceFilter(PublicModel):
    type: Literal['active_access', 'no_active_access', 'expired_access', 'access_scope']
    scope_key: RequestKey | None = None


class GroupAudienceFilter(PublicModel):
    type: Literal['bought_group']
    group_id: Identifier


class ProductAudienceFilter(PublicModel):
    type: Literal['bought_product', 'did_not_buy_product']
    product_id: Identifier


class OfferAudienceFilter(PublicModel):
    type: Literal['bought_offer', 'did_not_buy_offer']
    offer_id: Identifier


class PeriodAudienceFilter(PublicModel):
    type: Literal['registered_period']
    from_: str | None = Field(default=None, alias='from')
    to: str | None = None


class QuotaAudienceFilter(PublicModel):
    type: Literal['quota_feature']
    feature_key: RequestKey
    resource_key: RequestKey | None = None


class ExtensionAudienceFilter(PublicModel):
    type: Literal['extension']
    predicate: RequestKey
    params: dict[str, JsonValue] = Field(default_factory=dict)


class Audience(PublicModel):
    contract_version: Literal[1] = 1
    filters: Annotated[list[SimpleAudienceFilter | AccessAudienceFilter | GroupAudienceFilter | ProductAudienceFilter
                           | OfferAudienceFilter | PeriodAudienceFilter | QuotaAudienceFilter | ExtensionAudienceFilter],
                       Field(min_length=1, max_length=32)]


class AudiencePreview(PublicModel):
    audience: Audience
    recipient_count: int
