"""Public application models shared by Python, HTTP and generated clients."""
from __future__ import annotations

from typing import Annotated, Generic, Literal, TypeVar

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, JsonValue

T = TypeVar("T")


def _integer(value: object) -> int:
    # Query strings and Python/JSON operands have the same bounded integer meaning.
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 16:
        value = int(value)
    if type(value) is not int:
        raise ValueError("integer required")
    return value


Identifier = Annotated[int, BeforeValidator(_integer), Field(gt=0, le=2**53 - 1)]
Offset = Annotated[int, BeforeValidator(_integer), Field(ge=0, le=100000)]
Limit = Annotated[int, BeforeValidator(_integer), Field(ge=1, le=50)]
RequestKey = Annotated[str, Field(min_length=1, max_length=128, pattern=r".*\S.*", strict=True)]
PromoCode = Annotated[str, Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9_-]+$", strict=True)]


class PublicModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    @classmethod
    def model_parametrized_name(cls, params: tuple[type, ...]) -> str:
        # OpenAPI component identifiers cannot contain Pydantic's default brackets.
        return cls.__name__ + "_" + "_".join(p.__name__ for p in params)


class Pagination(PublicModel):
    offset: Offset = 0
    limit: Limit = 50


Quantity = Annotated[int, BeforeValidator(_integer), Field(ge=1, le=1_000_000)]
Version = Annotated[int, BeforeValidator(_integer), Field(ge=0, le=2**53 - 1)]
QuantityMode = Literal["single", "workflow", "access_duration", "access_capacity"]


class CheckoutItemById(PublicModel):
    offer_id: Identifier
    quantity: Quantity = 1


class CheckoutItemByKey(PublicModel):
    offer_key: RequestKey
    quantity: Quantity = 1


class StartCheckout(PublicModel):
    idempotency_key: RequestKey
    items: Annotated[list[CheckoutItemById | CheckoutItemByKey], Field(min_length=1, max_length=100)]
    promo_code: PromoCode | None = None


class ConfirmCheckout(PublicModel):
    quote_version: Identifier


class ApplyPromo(ConfirmCheckout):
    promo_code: PromoCode


class CartMutation(PublicModel):
    expected_version: Version
    idempotency_key: RequestKey


class AddCartItem(CartMutation):
    offer_id: Identifier
    quantity: Quantity = 1


class SetCartItem(CartMutation):
    quantity: Quantity


class CartCheckout(CartMutation):
    promo_code: PromoCode | None = None
    restart: bool = False


class FormVersion(PublicModel):
    expected_version: Identifier


class SaveFormAnswer(FormVersion):
    value: JsonValue


class StartPayment(PublicModel):
    provider_id: RequestKey
    idempotency_key: RequestKey
    expected_attempt_number: Version


class ErrorResponse(PublicModel):
    error: str
    request_id: str | None = None


class Page(PublicModel, Generic[T]):
    items: tuple[T, ...]
    total: int


class AccountSnapshot(PublicModel):
    id: int
    username: str | None
    first_name: str | None
    last_name: str | None
    locale: str | None
    timezone: str | None
    is_banned: bool


class GroupSnapshot(PublicModel):
    id: int
    key: str
    name: str
    description: str
    media_url: str | None = None
    media_type: str | None = None


class ProductSnapshot(PublicModel):
    sold_out: bool = False
    min_price_minor: int | None = None
    price_currency: str | None = None
    price_varies: bool = False
    id: int
    group_id: int
    key: str
    name: str
    short_description: str
    full_description: str
    media_url: str | None = None
    media_type: str | None = None


class OfferSnapshot(PublicModel):
    product_name: str = ""
    id: int
    product_id: int
    group_id: int
    key: str
    name: str
    description: str
    price_minor: int
    currency: str
    purchase_limit: int | None
    quantity_mode: QuantityMode
    requires_form: bool
    stock_enabled: bool
    available_quantity: int | None


class StockSnapshot(PublicModel):
    offer_id: int
    enabled: bool
    on_hand: int
    reserved: int
    available: int | None
    version: int


class InventoryAccess(PublicModel):
    can_view: bool
    can_manage: bool
    can_view_orders: bool
    can_allocate: bool


class InventoryOffer(PublicModel):
    offer: OfferSnapshot
    archived: bool
    stock: StockSnapshot


class UpdateStock(CartMutation):
    enabled: bool
    on_hand: Annotated[int, BeforeValidator(_integer), Field(ge=0, le=1_000_000_000)]
    reason: Annotated[str, Field(min_length=1, max_length=500, pattern=r".*\S.*")]


class StockMovement(PublicModel):
    id: int
    offer_id: int
    kind: Literal["adjustment", "reserved", "released", "consumed"]
    delta_on_hand: int
    delta_reserved: int
    actor_id: int | None
    reason: str
    created_at: str


class StockPolicy(PublicModel):
    reservation_seconds: Annotated[int, BeforeValidator(_integer), Field(ge=300, le=86400)]


class UpdateStockPolicy(StockPolicy):
    expected_seconds: Annotated[int, BeforeValidator(_integer), Field(ge=300, le=86400)]


class AllocateStock(PublicModel):
    expected_version: Version


class CartItemSnapshot(PublicModel):
    id: int
    offer_id: int
    quantity: int
    version: int
    offer: OfferSnapshot | None


class CartSnapshot(PublicModel):
    checkout_issue: Literal["unavailable", "mixed_currency"] | None = None
    checkout_public_order_id: str | None
    checkout_status: str | None
    version: int
    items: tuple[CartItemSnapshot, ...]


class OrderItemSnapshot(PublicModel):
    id: int
    position: int
    group_id: int
    product_id: int
    offer_id: int
    group_name: str
    product_name: str
    offer_name: str
    description: str
    quantity: int
    quantity_mode: QuantityMode
    unit_amount_minor: int
    original_amount_minor: int
    promo_allowed: bool
    discount_amount_minor: int
    payable_amount_minor: int
    requires_form: bool
    form_session_id: str | None
    form_status: str | None
    workflow_run_id: str | None
    fulfillment_status: str
    stock_required: bool


class OrderSnapshot(PublicModel):
    can_fulfill_manually: bool = False
    public_order_id: str
    user_id: int
    items: tuple[OrderItemSnapshot, ...]
    quote_version: int
    version: int
    stock_status: Literal["not_required", "reserved", "released", "consumed", "shortage"]
    stock_expires_at: str | None
    original_amount_minor: int
    discount_percent: int
    discount_amount_minor: int
    payable_amount_minor: int
    currency: str
    promo_code: str | None
    checkout_status: str
    payment_status: str
    fulfillment_status: str
    fulfilled_item_count: int
    partially_fulfilled: bool
    payment_attempt_count: int
    latest_payment_attempt: int
    created_at: str
    updated_at: str
    expires_at: str | None
    checkout_completed_at: str | None


class FormChoice(PublicModel):
    value: str
    label: str


class FormFieldSnapshot(PublicModel):
    key: str
    label: str
    field_type: str
    required: bool
    options: tuple[FormChoice, ...]
    allowed_media_types: tuple[str, ...]
    help_text: str


class FormAnswerSnapshot(PublicModel):
    field_key: str
    value: JsonValue


class FormSnapshot(PublicModel):
    form_session_id: str
    order_item_id: int | None
    title: str
    status: str
    version: int
    fields: tuple[FormFieldSnapshot, ...]
    answers: tuple[FormAnswerSnapshot, ...]
    expires_at: str


class AttachmentSnapshot(PublicModel):
    attachment_id: str
    file_name: str
    mime_type: str
    media_type: str
    size_bytes: int


class FileSnapshot(PublicModel):
    file_id: str
    file_name: str
    mime_type: str
    media_type: str
    size_bytes: int


class FileContent(PublicModel):
    metadata: FileSnapshot
    content: bytes


class FileDeleteResult(PublicModel):
    deleted: bool


class PaymentMethodSnapshot(PublicModel):
    provider_id: str
    title: str
    label: str
    presentation: str


class PaymentAttemptSnapshot(PublicModel):
    public_intent_id: str
    provider_id: str
    status: str
    attempt_number: int
    amount_minor: int
    currency: str
    payment_url: str | None
    created_at: str


class PaymentStartResult(PublicModel):
    intent: PaymentAttemptSnapshot
    created: bool
    confirmed: bool


class StartCheckoutResult(PublicModel):
    order: OrderSnapshot
    created: bool
    requires_form: bool


class CheckoutResult(PublicModel):
    order: OrderSnapshot
    changed: bool
    payment_required: bool
    fulfillment_queued: bool


