"""Catalog authoring, Order administration and safe financial projections."""
from typing import Annotated, Literal
from pydantic import Field, JsonValue
from bot.application.contracts import PublicModel, Identifier, RequestKey, Version, QuantityMode, PaymentAttemptSnapshot

Localized = str | dict[str, str]
Currency = Annotated[str, Field(pattern=r'^[A-Z]{3,8}$')]
Money = Annotated[int, Field(ge=0, le=9_000_000_000_000_000)]
CatalogKey = Annotated[str, Field(pattern=r'^[a-z][a-z0-9_]{0,63}$')]


class CatalogFlags(PublicModel):
    sort_order: Annotated[int, Field(ge=-1000000, le=1000000)] = 0
    active: bool = True
    visible: bool = True


class CatalogMedia(PublicModel):
    expected_version: Version
    file_id: Annotated[str, Field(pattern=r'^[a-f0-9]{32}$')] | None


class GroupInput(CatalogFlags):
    name: Localized
    description: Localized = ''


class CreateGroup(GroupInput):
    group_key: CatalogKey


class UpdateGroup(GroupInput):
    expected_version: Version


class GroupAdmin(CreateGroup):
    id: int
    version: int
    is_archived: bool
    is_system: bool
    has_media: bool
    media_file_id: str | None = None


class ProductInput(CatalogFlags):
    group_id: Identifier
    name: Localized
    short_description: Localized = ''
    full_description: Localized = ''
    metadata: dict[str, JsonValue] = Field(default_factory=dict)


class QuickProduct(PublicModel):
    group_id: Identifier
    name: Annotated[str, Field(min_length=1, max_length=160)]
    price: Annotated[str, Field(min_length=1, max_length=32)]
    idempotency_key: RequestKey


class CreateProduct(ProductInput):
    product_key: CatalogKey


class UpdateProduct(ProductInput):
    expected_version: Version


class ProductAdmin(CreateProduct):
    id: int
    version: int
    is_archived: bool
    has_media: bool
    media_file_id: str | None = None


class CatalogMediaResult(PublicModel):
    record: GroupAdmin | ProductAdmin


class OfferGrant(PublicModel):
    key: RequestKey
    scope_key: RequestKey
    duration_seconds: Identifier | None = None
    remaining_uses: Identifier | None = None
    starts_in_seconds: Annotated[int, Field(ge=0, le=315360000)] = 0
    reference: Annotated[str, Field(max_length=256)] | None = None


class OfferQuota(PublicModel):
    key: RequestKey
    feature_key: RequestKey
    access_key: RequestKey | None = None
    limit: Identifier
    period: Literal['lifetime', 'day', 'month', 'term'] = 'lifetime'
    resource_type: Literal['user', 'telegram_resource', 'bounded'] = 'user'
    resource_key: Annotated[str, Field(max_length=256)] = ''


class OfferAccess(PublicModel):
    grants: Annotated[list[OfferGrant], Field(max_length=32)] = Field(default_factory=list)
    quotas: Annotated[list[OfferQuota], Field(max_length=64)] = Field(default_factory=list)


class OfferInput(CatalogFlags):
    product_id: Identifier
    name: Localized
    description: Localized = ''
    price_minor: Money
    currency: Currency
    purchase_limit: Annotated[int, Field(ge=1, le=1000000)] | None = None
    quantity_mode: QuantityMode = 'single'
    pre_payment_form_revision_id: Identifier | None = None
    fulfillment_workflow_revision_id: Identifier | None = None
    access_config: OfferAccess = Field(default_factory=OfferAccess)


class CreateOffer(OfferInput):
    offer_key: CatalogKey


class UpdateOffer(OfferInput):
    expected_version: Version


class OfferAdmin(CreateOffer):
    id: int
    version: int
    is_archived: bool
    stock_enabled: bool
    available_quantity: int | None


class ArchiveCatalog(PublicModel):
    archived: bool
    expected_version: Version


class CatalogSettings(PublicModel):
    enabled: bool


class OrderFilters(PublicModel):
    user_id: Identifier | None = None
    group_id: Identifier | None = None
    product_id: Identifier | None = None
    offer_id: Identifier | None = None
    checkout_status: Literal['awaiting_form', 'awaiting_confirmation', 'completed', 'canceled', 'expired'] | None = None
    payment_status: Literal['not_required', 'pending', 'confirmed', 'canceled', 'failed'] | None = None
    fulfillment_status: Literal['not_started', 'queued', 'running', 'awaiting_user', 'awaiting_admin', 'awaiting_external', 'completed', 'failed', 'canceled'] | None = None
    free_only: bool | None = None
    created_from: str | None = None
    created_before: str | None = None


class BalanceSnapshot(PublicModel):
    currency: str
    balance_minor: int
    operation_count: int
    updated_at: str | None


class BalanceOperation(PublicModel):
    operation_id: str
    operation_type: str
    currency: str
    delta_minor: int
    balance_after_minor: int
    created_at: str


class TopupAmount(PublicModel):
    amount_minor: Annotated[int, Field(gt=0, le=9_000_000_000_000_000)]
    currency: Currency


class StartTopup(TopupAmount):
    provider_id: RequestKey
    idempotency_key: RequestKey


class PaymentSummary(PaymentAttemptSnapshot):
    purpose: str


class PaymentAdmin(PaymentAttemptSnapshot):
    id: int
    user_id: int
    order_id: int | None
    purpose: str
    charge_amount_minor: int
    charge_currency: str
    provider_status: str | None
    last_error_code: str | None


class PaymentEffect(PublicModel):
    effect_key: str
    status: str
    amount_minor: int | None
    currency: str | None
    created_at: str


class PaymentRecovery(PublicModel):
    released_claims: int
    recovered_creations: int
    finalized: int
    checked: int
    failed: int
    expired_orders: int


class MaskedCredential(PublicModel):
    configured: bool
    masked: str


class ProviderConfiguration(PublicModel):
    provider_id: str
    title: str
    configured: bool
    fields: dict[str, str | bool | MaskedCredential]


class ProviderDiagnostic(PublicModel):
    provider_id: str
    title: str
    source: str
    extension_id: str | None
    purposes: tuple[str, ...]
    currencies: tuple[str, ...]
    presentation: str
    enabled: bool
    configured: bool
    configuration: ProviderConfiguration | None


class ConfigureProvider(PublicModel):
    patch: dict[str, Annotated[str, Field(max_length=512)] | bool]
    confirmation: RequestKey | None = None


class ProviderOpenPayment(PublicModel):
    intent_id: str
    order_id: int | None
    status: str
    charge_amount_minor: int
    charge_currency: str


class ProviderReview(PublicModel):
    confirmation: str
    provider_id: str
    total: int
    account_changed: bool
    identity_unknown: bool
    key_rotation: bool
    credentials_removed: bool
    items: tuple[ProviderOpenPayment, ...]
    has_more: bool


class ConfigureProviderResult(PublicModel):
    configuration: ProviderConfiguration | None = None
    review: ProviderReview | None = None
